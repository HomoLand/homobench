"""Main BillingService façade exporting all v1 and v2 LedgerCore entry points."""

from collections.abc import Sequence
from datetime import date
from fractions import Fraction
from typing import Any

from ..billing.credit_notes import CreditNoteEngine
from ..billing.cycle import cycle_end
from ..billing.invoicing import InvoicingEngine
from ..billing.ledger import Ledger
from ..billing.proration import PlanChangeResult, ProrationEngine
from ..catalog.coupons import Coupon
from ..catalog.overrides import OverrideRegistry, RateOverride
from ..catalog.plans import PlanCatalog
from ..models.credit_note import CreditNote
from ..models.invoice import Invoice
from ..models.ledger_entry import LedgerEntry
from ..models.plan import Plan, PriceTier
from ..models.subscription import Subscription
from ..models.tenant import Tenant
from ..models.webhook import WebhookEvent
from ..storage.repository import InMemoryRepository
from ..tax.calculator import TaxCalculator
from ..tax.jurisdiction import Jurisdiction
from ..tax.rules import TaxRule
from ..utils.errors import NotFoundError, ValidationError
from .webhooks import WebhookDispatcher

__all__ = ["BillingService", "PlanChangeResult"]


class BillingService:
    """Unified façade over LedgerCore storage, catalog, tax, billing, ledger, and webhooks."""

    def __init__(self, repo: InMemoryRepository | None = None) -> None:
        self.repo = repo or InMemoryRepository()
        self.plans = PlanCatalog(self.repo)
        self.overrides = OverrideRegistry(self.repo)
        self.tax = TaxCalculator(self.repo)
        self.ledger = Ledger(self.repo)
        self.invoicing = InvoicingEngine(self.repo, self.tax, self.ledger, self.overrides)
        self.proration = ProrationEngine(self.repo, self.tax, self.ledger, self.overrides)
        self.credit_notes = CreditNoteEngine(self.repo, self.ledger)
        self.webhooks = WebhookDispatcher(self.repo)
        self._register_default_webhook_handlers()

    def _register_default_webhook_handlers(self) -> None:
        self.webhooks.register_handler("invoice.create", self._wh_create_invoice)
        self.webhooks.register_handler("invoice.void", self._wh_void_invoice)
        self.webhooks.register_handler("credit_note.issue", self._wh_issue_credit_note)
        self.webhooks.register_handler("credit_note.void", self._wh_void_credit_note)
        self.webhooks.register_handler("subscription.change_plan", self._wh_change_plan)

    def _wh_create_invoice(self, event: WebhookEvent) -> dict[str, Any]:
        payload = event.payload
        sub_id = str(payload["subscription_id"])
        sub = self.get_subscription(sub_id)
        if sub.tenant_id != event.tenant_id:
            raise ValidationError("Webhook tenant_id does not match subscription tenant")
        issue_date = (
            date.fromisoformat(str(payload["issue_date"]))
            if payload.get("issue_date")
            else event.received_date
        )
        inv = self.generate_recurring_invoice(
            sub_id,
            issue_date=issue_date,
            coupon_code=payload.get("coupon_code"),
        )
        return {
            "event_type": event.event_type,
            "invoice_id": inv.invoice_id,
            "total_cents": inv.total_cents,
            "currency": inv.currency,
        }

    def _wh_void_invoice(self, event: WebhookEvent) -> dict[str, Any]:
        payload = event.payload
        inv_id = str(payload["invoice_id"])
        inv = self.get_invoice(inv_id)
        if inv.tenant_id != event.tenant_id:
            raise ValidationError("Webhook tenant_id does not match invoice tenant")
        void_date = (
            date.fromisoformat(str(payload["void_date"]))
            if payload.get("void_date")
            else event.received_date
        )
        inv = self.void_invoice(inv_id, void_date=void_date)
        return {"event_type": event.event_type, "invoice_id": inv.invoice_id, "status": inv.status}

    def _wh_issue_credit_note(self, event: WebhookEvent) -> dict[str, Any]:
        payload = event.payload
        inv_id = str(payload["invoice_id"])
        inv = self.get_invoice(inv_id)
        if inv.tenant_id != event.tenant_id:
            raise ValidationError("Webhook tenant_id does not match invoice tenant")
        issue_date = (
            date.fromisoformat(str(payload["issue_date"]))
            if payload.get("issue_date")
            else event.received_date
        )
        cn = self.issue_credit_note(
            inv_id,
            issue_date=issue_date,
            amount_cents=payload.get("amount_cents"),
            line_ids=payload.get("line_ids"),
            reason=str(payload.get("reason", "")),
            settled=bool(payload.get("settled", False)),
        )
        return {
            "event_type": event.event_type,
            "credit_note_id": cn.credit_note_id,
            "invoice_id": cn.invoice_id,
            "net_cents": cn.net_cents,
            "tax_cents": cn.tax_cents,
            "total_cents": cn.total_cents,
            "currency": cn.currency,
        }

    def _wh_void_credit_note(self, event: WebhookEvent) -> dict[str, Any]:
        payload = event.payload
        cn_id = str(payload["credit_note_id"])
        cn = self.get_credit_note(cn_id)
        if cn.tenant_id != event.tenant_id:
            raise ValidationError("Webhook tenant_id does not match credit note tenant")
        void_date = (
            date.fromisoformat(str(payload["void_date"]))
            if payload.get("void_date")
            else event.received_date
        )
        cn = self.void_credit_note(cn_id, void_date=void_date)
        return {"event_type": event.event_type, "credit_note_id": cn.credit_note_id, "status": cn.status}

    def _wh_change_plan(self, event: WebhookEvent) -> dict[str, Any]:
        payload = event.payload
        sub_id = str(payload["subscription_id"])
        sub = self.get_subscription(sub_id)
        if sub.tenant_id != event.tenant_id:
            raise ValidationError("Webhook tenant_id does not match subscription tenant")
        effective_date = (
            date.fromisoformat(str(payload["effective_date"]))
            if payload.get("effective_date")
            else event.received_date
        )
        result = self.change_subscription_plan(
            sub_id,
            str(payload["new_plan_id"]),
            effective_date,
            new_quantity=payload.get("new_quantity"),
            immediate=bool(payload.get("immediate", True)),
            coupon_code=payload.get("coupon_code"),
        )
        return {
            "event_type": event.event_type,
            "subscription_id": result.subscription.subscription_id,
            "invoice_id": result.invoice.invoice_id if result.invoice else None,
            "scheduled": result.scheduled,
            "total_cents": result.total_cents,
        }

    # --- Setup & Catalog ---

    def register_tenant(
        self,
        tenant_id: str,
        name: str,
        jurisdiction: str,
        *,
        currency: str = "USD",
        tax_exempt: bool = False,
        metadata: dict[str, str] | None = None,
    ) -> Tenant:
        tenant = Tenant(
            tenant_id=tenant_id,
            name=name,
            jurisdiction=jurisdiction,
            currency=currency,
            tax_exempt=tax_exempt,
            metadata=dict(metadata or {}),
        )
        with self.repo.lock:
            self.repo.tenants[tenant.tenant_id] = tenant
        return tenant

    def register_plan(
        self,
        plan_id: str,
        name: str,
        currency: str,
        billing_period: str,
        unit_amount_cents: int,
        *,
        tiers: Sequence[PriceTier] = (),
        promo_unit_amount_cents: int | None = None,
        promo_effective_from: date | None = None,
        promo_effective_until: date | None = None,
    ) -> Plan:
        plan = Plan(
            plan_id=plan_id,
            name=name,
            currency=currency,
            billing_period=billing_period,
            unit_amount_cents=unit_amount_cents,
            tiers=tuple(tiers),
            promo_unit_amount_cents=promo_unit_amount_cents,
            promo_effective_from=promo_effective_from,
            promo_effective_until=promo_effective_until,
        )
        return self.plans.register(plan)

    def register_jurisdiction(
        self,
        code: str,
        name: str,
        default_rate: Fraction | int | str = Fraction(0, 1),
    ) -> Jurisdiction:
        jur = Jurisdiction(code=code, name=name, default_rate=default_rate)
        with self.repo.lock:
            self.repo.jurisdictions[jur.code] = jur
        return jur

    def register_tax_rule(
        self,
        rule_id: str,
        jurisdiction: str,
        rate: Fraction | int | str,
        effective_from: date,
        effective_until: date | None = None,
        description: str = "",
    ) -> TaxRule:
        rule = TaxRule(
            rule_id=rule_id,
            jurisdiction=jurisdiction,
            rate=rate,
            effective_from=effective_from,
            effective_until=effective_until,
            description=description,
        )
        with self.repo.lock:
            self.repo.tax_rules[rule.rule_id] = rule
        return rule

    def register_coupon(
        self,
        code: str,
        discount_type: str,
        value: Fraction | int | str,
        *,
        currency: str | None = None,
        expires_on: date | None = None,
        max_redemptions: int | None = None,
        single_use_per_tenant: bool = False,
    ) -> Coupon:
        coupon = Coupon(
            code=code,
            discount_type=discount_type,
            value=value,
            currency=currency,
            expires_on=expires_on,
            max_redemptions=max_redemptions,
            single_use_per_tenant=single_use_per_tenant,
        )
        with self.repo.lock:
            self.repo.coupons[coupon.code] = coupon
        return coupon

    # --- Feature 3: Tenant-Scoped Rate-Plan Overrides ---

    def register_rate_override(
        self,
        tenant_id: str,
        plan_id: str,
        effective_from: date,
        effective_until: date,
        *,
        unit_amount_cents: int | None = None,
        tiers: Sequence[PriceTier] = (),
        currency: str | None = None,
        reason: str = "",
    ) -> RateOverride:
        return self.overrides.register_rate_override(
            tenant_id=tenant_id,
            plan_id=plan_id,
            effective_from=effective_from,
            effective_until=effective_until,
            unit_amount_cents=unit_amount_cents,
            tiers=tiers,
            currency=currency,
            reason=reason,
        )

    def list_rate_overrides(
        self,
        tenant_id: str,
        plan_id: str | None = None,
    ) -> list[RateOverride]:
        return self.overrides.list_for_tenant(tenant_id, plan_id=plan_id)

    # --- Subscriptions & Legacy Invoicing ---

    def create_subscription(
        self,
        tenant_id: str,
        plan_id: str,
        start_date: date,
        *,
        quantity: int = 1,
        anchor_day: int | None = None,
        metadata: dict[str, str] | None = None,
    ) -> Subscription:
        with self.repo.lock:
            tenant = self.repo.tenants.get(tenant_id)
            if tenant is None:
                raise NotFoundError(f"Unknown tenant: {tenant_id}")
            plan = self.plans.get(plan_id)
            effective_anchor = anchor_day if anchor_day is not None else start_date.day
            period_end = cycle_end(start_date, plan.billing_period, anchor_day=effective_anchor)
            sub_id = self.repo.next_id("sub")
            sub = Subscription(
                subscription_id=sub_id,
                tenant_id=tenant.tenant_id,
                plan_id=plan.plan_id,
                quantity=quantity,
                currency=plan.currency,
                status="active",
                current_period_start=start_date,
                current_period_end=period_end,
                billing_anchor_day=effective_anchor,
                metadata=dict(metadata or {}),
            )
            self.repo.subscriptions[sub_id] = sub
            return sub

    def get_subscription(self, subscription_id: str) -> Subscription:
        with self.repo.lock:
            sub = self.repo.subscriptions.get(subscription_id)
            if sub is None:
                raise NotFoundError(f"Unknown subscription: {subscription_id}")
            return sub

    def generate_recurring_invoice(
        self,
        subscription_id: str,
        *,
        issue_date: date | None = None,
        coupon_code: str | None = None,
    ) -> Invoice:
        return self.invoicing.generate_recurring_invoice(
            subscription_id,
            issue_date=issue_date,
            coupon_code=coupon_code,
        )

    def get_invoice(self, invoice_id: str) -> Invoice:
        with self.repo.lock:
            inv = self.repo.invoices.get(invoice_id)
            if inv is None:
                raise NotFoundError(f"Unknown invoice: {invoice_id}")
            return inv

    def void_invoice(self, invoice_id: str, *, void_date: date | None = None) -> Invoice:
        return self.invoicing.void_invoice(invoice_id, void_date=void_date)

    def get_credit_balance(self, tenant_id: str, currency: str) -> int:
        return self.repo.get_credit_balance(tenant_id, currency)

    # --- Feature 1: Mid-Cycle Proration ---

    def change_subscription_plan(
        self,
        subscription_id: str,
        new_plan_id: str,
        effective_date: date,
        *,
        new_quantity: int | None = None,
        immediate: bool = True,
        coupon_code: str | None = None,
    ) -> PlanChangeResult:
        return self.proration.change_subscription_plan(
            subscription_id=subscription_id,
            new_plan_id=new_plan_id,
            effective_date=effective_date,
            new_quantity=new_quantity,
            immediate=immediate,
            coupon_code=coupon_code,
        )

    # --- Feature 2: Retroactive Credit Notes ---

    def issue_credit_note(
        self,
        invoice_id: str,
        *,
        issue_date: date | None = None,
        amount_cents: int | None = None,
        line_ids: Sequence[str] | None = None,
        reason: str = "",
        settled: bool = False,
    ) -> CreditNote:
        return self.credit_notes.issue_credit_note(
            invoice_id=invoice_id,
            issue_date=issue_date,
            amount_cents=amount_cents,
            line_ids=line_ids,
            reason=reason,
            settled=settled,
        )

    def void_credit_note(
        self,
        credit_note_id: str,
        *,
        void_date: date | None = None,
    ) -> CreditNote:
        return self.credit_notes.void_credit_note(
            credit_note_id=credit_note_id,
            void_date=void_date,
        )

    def get_credit_note(self, credit_note_id: str) -> CreditNote:
        with self.repo.lock:
            cn = self.repo.credit_notes.get(credit_note_id)
            if cn is None:
                raise NotFoundError(f"Unknown credit note: {credit_note_id}")
            return cn

    # --- Feature 4: Atomic Tenant-Scoped Webhooks ---

    def process_webhook_event(self, event: WebhookEvent) -> dict[str, Any]:
        return self.webhooks.process_event(event)

    # --- Ledger & Audit ---

    def get_ledger_entries(
        self,
        *,
        reference_id: str | None = None,
        tenant_id: str | None = None,
    ) -> list[LedgerEntry]:
        return self.ledger.entries(reference_id=reference_id, tenant_id=tenant_id)

    def audit_ledger_zero_sum(self) -> bool:
        return self.ledger.audit_zero_sum()

    def trial_balance(
        self,
        *,
        tenant_id: str | None = None,
        currency: str | None = None,
    ) -> dict[str, dict[str, int]]:
        return self.ledger.trial_balance(tenant_id=tenant_id, currency=currency)

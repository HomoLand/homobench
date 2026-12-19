"""Mid-cycle prorated upgrades and downgrades with exact calendar and override splitting."""

from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from ..catalog.overrides import OverrideRegistry, RateOverride
from ..catalog.rates import resolve_rate
from ..models.invoice import Invoice, InvoiceLine
from ..models.plan import Plan
from ..models.subscription import Subscription
from ..storage.audit_schema import build_audit_event
from ..storage.repository import InMemoryRepository
from ..tax.calculator import TaxCalculator
from ..utils.errors import (
    CurrencyMismatchError,
    InvalidCycleError,
    NotFoundError,
    ValidationError,
)
from ..utils.rounding import allocate_largest_remainder, allocate_proportional
from .cycle import cycle_total_days, split_interval_by_dates
from .ledger import Ledger


@dataclass(frozen=True)
class PlanChangeResult:
    """Outcome of ``change_subscription_plan``."""

    subscription: Subscription
    invoice: Invoice | None
    scheduled: bool
    net_subtotal_cents: int
    discount_cents: int
    tax_cents: int
    total_cents: int
    credit_balance_delta_cents: int
    lines: tuple[InvoiceLine, ...]


def _collect_boundaries(
    old_plan: Plan,
    new_plan: Plan,
    old_overrides: list[RateOverride],
    new_overrides: list[RateOverride],
) -> list[date]:
    boundaries: list[date] = []
    for ovr in (*old_overrides, *new_overrides):
        boundaries.append(ovr.effective_from)
        boundaries.append(ovr.effective_until)
    for plan in (old_plan, new_plan):
        if plan.promo_effective_from is not None:
            boundaries.append(plan.promo_effective_from)
        if plan.promo_effective_until is not None:
            boundaries.append(plan.promo_effective_until)
    return boundaries


class ProrationEngine:
    """Exact rational mid-cycle proration engine supporting override splits and coupons."""

    def __init__(
        self,
        repo: InMemoryRepository,
        tax_calculator: TaxCalculator,
        ledger: Ledger,
        override_registry: OverrideRegistry,
    ) -> None:
        self._repo = repo
        self._tax = tax_calculator
        self._ledger = ledger
        self._overrides = override_registry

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
        with self._repo.transaction():
            sub = self._repo.subscriptions.get(subscription_id)
            if sub is None:
                raise NotFoundError(f"Unknown subscription: {subscription_id}")
            if sub.status != "active":
                raise ValidationError(f"Subscription {subscription_id} must be active, got {sub.status!r}")
            tenant = self._repo.tenants.get(sub.tenant_id)
            if tenant is None:
                raise NotFoundError(f"Unknown tenant: {sub.tenant_id}")
            old_plan = self._repo.plans.get(sub.plan_id)
            if old_plan is None:
                raise NotFoundError(f"Unknown plan: {sub.plan_id}")
            new_plan = self._repo.plans.get(new_plan_id)
            if new_plan is None:
                raise NotFoundError(f"Unknown plan: {new_plan_id}")

            target_qty = sub.quantity if new_quantity is None else new_quantity
            if isinstance(target_qty, bool) or not isinstance(target_qty, int) or target_qty <= 0:
                raise ValidationError("new_quantity must be a positive integer")

            if (
                tenant.currency != sub.currency
                or old_plan.currency != sub.currency
                or new_plan.currency != sub.currency
            ):
                raise CurrencyMismatchError("Tenant, plans, and subscription currencies must match")

            if not (sub.current_period_start <= effective_date < sub.current_period_end):
                raise InvalidCycleError(
                    f"effective_date {effective_date} outside cycle "
                    f"[{sub.current_period_start}, {sub.current_period_end})"
                )

            total_days = cycle_total_days(sub.current_period_start, sub.current_period_end)
            old_overrides = self._overrides.list_for_tenant(tenant.tenant_id, old_plan.plan_id)
            new_overrides = self._overrides.list_for_tenant(tenant.tenant_id, new_plan.plan_id)
            boundaries = _collect_boundaries(old_plan, new_plan, old_overrides, new_overrides)
            segments = split_interval_by_dates(effective_date, sub.current_period_end, boundaries)

            credit_targets: list[tuple[str, Fraction]] = []
            credit_meta: dict[str, tuple[date, date, int, str]] = {}
            charge_targets: list[tuple[str, Fraction]] = []
            charge_meta: dict[str, tuple[date, date, int, str]] = {}

            for seg_start, seg_end in segments:
                seg_days = (seg_end - seg_start).days
                fraction_of_cycle = Fraction(seg_days, total_days)

                old_res = resolve_rate(old_plan, old_overrides, tenant.tenant_id, seg_start)
                old_full_cents = old_res.compute_full_cycle_cents(sub.quantity)
                credit_line_id = f"credit:{old_plan.plan_id}:{seg_start.isoformat()}:{seg_end.isoformat()}"
                credit_targets.append((credit_line_id, Fraction(old_full_cents, 1) * fraction_of_cycle))
                credit_meta[credit_line_id] = (seg_start, seg_end, sub.quantity, old_res.source)

                new_res = resolve_rate(new_plan, new_overrides, tenant.tenant_id, seg_start)
                new_full_cents = new_res.compute_full_cycle_cents(target_qty)
                charge_line_id = f"charge:{new_plan.plan_id}:{seg_start.isoformat()}:{seg_end.isoformat()}"
                charge_targets.append((charge_line_id, Fraction(new_full_cents, 1) * fraction_of_cycle))
                charge_meta[charge_line_id] = (seg_start, seg_end, target_qty, new_res.source)

            credit_alloc = allocate_largest_remainder(credit_targets)
            charge_alloc = allocate_largest_remainder(charge_targets)

            credit_total_cents = sum(credit_alloc.values())
            charge_total_cents = sum(charge_alloc.values())
            net_subtotal_cents = charge_total_cents - credit_total_cents

            base_lines: list[InvoiceLine] = []
            for line_id, _ in sorted(credit_targets, key=lambda item: item[0]):
                seg_start, seg_end, qty, source = credit_meta[line_id]
                base_lines.append(
                    InvoiceLine(
                        line_id=line_id,
                        description=f"Unused {old_plan.name} [{seg_start}..{seg_end})",
                        amount_cents=-credit_alloc[line_id],
                        tax_cents=0,
                        quantity=qty,
                        plan_id=old_plan.plan_id,
                        period_start=seg_start,
                        period_end=seg_end,
                        line_type="proration_credit",
                        metadata={"rate_source": source},
                    )
                )
            for line_id, _ in sorted(charge_targets, key=lambda item: item[0]):
                seg_start, seg_end, qty, source = charge_meta[line_id]
                base_lines.append(
                    InvoiceLine(
                        line_id=line_id,
                        description=f"Remaining {new_plan.name} [{seg_start}..{seg_end})",
                        amount_cents=charge_alloc[line_id],
                        tax_cents=0,
                        quantity=qty,
                        plan_id=new_plan.plan_id,
                        period_start=seg_start,
                        period_end=seg_end,
                        line_type="proration_charge",
                        metadata={"rate_source": source},
                    )
                )

            # Downgrade scheduled for next cycle start
            if net_subtotal_cents < 0 and not immediate:
                sub.pending_plan_id = new_plan.plan_id
                sub.pending_quantity = target_qty
                sub.pending_effective_date = sub.current_period_end
                self._repo.audit_events.append(
                    build_audit_event(
                        event_id=self._repo.next_id("aud"),
                        event_type="subscription.downgrade_scheduled",
                        tenant_id=tenant.tenant_id,
                        entity_type="subscription",
                        entity_id=sub.subscription_id,
                        effective_date=sub.current_period_end,
                        details={"new_plan_id": new_plan.plan_id, "new_quantity": target_qty},
                    )
                )
                return PlanChangeResult(
                    subscription=sub,
                    invoice=None,
                    scheduled=True,
                    net_subtotal_cents=net_subtotal_cents,
                    discount_cents=0,
                    tax_cents=0,
                    total_cents=0,
                    credit_balance_delta_cents=0,
                    lines=tuple(base_lines),
                )

            # Zero net delta: switch plan with no invoice
            if net_subtotal_cents == 0:
                sub.plan_id = new_plan.plan_id
                sub.quantity = target_qty
                sub.pending_plan_id = None
                sub.pending_quantity = None
                sub.pending_effective_date = None
                return PlanChangeResult(
                    subscription=sub,
                    invoice=None,
                    scheduled=False,
                    net_subtotal_cents=0,
                    discount_cents=0,
                    tax_cents=0,
                    total_cents=0,
                    credit_balance_delta_cents=0,
                    lines=tuple(base_lines),
                )

            # Upgrade (positive net delta)
            if net_subtotal_cents > 0:
                discount_cents = 0
                applied_coupon_code: str | None = None
                if coupon_code is not None:
                    code = coupon_code.strip().upper()
                    coupon = self._repo.coupons.get(code)
                    if coupon is None:
                        raise NotFoundError(f"Unknown coupon: {code}")
                    used_by = self._repo.coupon_redemptions.setdefault(code, set())
                    coupon.validate_for(
                        tenant_id=tenant.tenant_id,
                        currency=sub.currency,
                        effective_date=effective_date,
                        tenant_redemptions=used_by,
                    )
                    discount_cents = coupon.compute_discount_cents(net_subtotal_cents)
                    if discount_cents > 0:
                        coupon.redemptions_used += 1
                        used_by.add(tenant.tenant_id)
                        applied_coupon_code = code

                taxable_net = net_subtotal_cents - discount_cents
                tax_snapshot = self._tax.snapshot_for(
                    tenant.jurisdiction,
                    effective_date,
                    tax_exempt=tenant.tax_exempt,
                )
                tax_cents = self._tax.compute_tax_cents(taxable_net, tax_snapshot)
                total_cents = taxable_net + tax_cents

                positive_weights = [
                    (line.line_id, line.amount_cents)
                    for line in base_lines
                    if line.line_type == "proration_charge" and line.amount_cents > 0
                ]
                tax_alloc = (
                    allocate_proportional(tax_cents, positive_weights)
                    if tax_cents > 0 and positive_weights
                    else {}
                )
                final_lines: list[InvoiceLine] = [
                    InvoiceLine(
                        line_id=line.line_id,
                        description=line.description,
                        amount_cents=line.amount_cents,
                        tax_cents=tax_alloc.get(line.line_id, 0),
                        quantity=line.quantity,
                        plan_id=line.plan_id,
                        period_start=line.period_start,
                        period_end=line.period_end,
                        line_type=line.line_type,
                        metadata=dict(line.metadata),
                    )
                    for line in base_lines
                ]
                if discount_cents > 0 and applied_coupon_code is not None:
                    final_lines.append(
                        InvoiceLine(
                            line_id=f"discount:{applied_coupon_code}",
                            description=f"Coupon discount {applied_coupon_code}",
                            amount_cents=-discount_cents,
                            tax_cents=0,
                            quantity=1,
                            plan_id=new_plan.plan_id,
                            period_start=effective_date,
                            period_end=sub.current_period_end,
                            line_type="discount",
                        )
                    )

                invoice_id = self._repo.next_id("inv")
                invoice = Invoice(
                    invoice_id=invoice_id,
                    tenant_id=tenant.tenant_id,
                    subscription_id=sub.subscription_id,
                    currency=sub.currency,
                    status="finalized",
                    issue_date=effective_date,
                    period_start=effective_date,
                    period_end=sub.current_period_end,
                    lines=tuple(final_lines),
                    subtotal_cents=net_subtotal_cents,
                    discount_cents=discount_cents,
                    tax_cents=tax_cents,
                    total_cents=total_cents,
                    tax_snapshot=tax_snapshot,
                    coupon_code=applied_coupon_code,
                    kind="proration_upgrade",
                )
                self._repo.invoices[invoice_id] = invoice
                self._ledger.post_journal(
                    tx_id=self._repo.next_id("tx"),
                    tenant_id=tenant.tenant_id,
                    currency=sub.currency,
                    effective_date=effective_date,
                    reference_type="proration_upgrade",
                    reference_id=invoice_id,
                    postings=[
                        ("accounts_receivable", "debit", total_cents, f"Upgrade invoice {invoice_id}"),
                        ("discount_expense", "debit", discount_cents, f"Upgrade discount {invoice_id}"),
                        ("revenue", "credit", net_subtotal_cents, f"Upgrade revenue {invoice_id}"),
                        ("tax_payable", "credit", tax_cents, f"Upgrade tax {invoice_id}"),
                    ],
                )
                sub.plan_id = new_plan.plan_id
                sub.quantity = target_qty
                sub.pending_plan_id = None
                sub.pending_quantity = None
                sub.pending_effective_date = None
                self._repo.audit_events.append(
                    build_audit_event(
                        event_id=self._repo.next_id("aud"),
                        event_type="subscription.upgraded",
                        tenant_id=tenant.tenant_id,
                        entity_type="invoice",
                        entity_id=invoice_id,
                        effective_date=effective_date,
                        details={"total_cents": total_cents, "new_plan_id": new_plan.plan_id},
                    )
                )
                return PlanChangeResult(
                    subscription=sub,
                    invoice=invoice,
                    scheduled=False,
                    net_subtotal_cents=net_subtotal_cents,
                    discount_cents=discount_cents,
                    tax_cents=tax_cents,
                    total_cents=total_cents,
                    credit_balance_delta_cents=0,
                    lines=tuple(final_lines),
                )

            # Immediate downgrade (negative net delta)
            tax_snapshot = self._tax.snapshot_for(
                tenant.jurisdiction,
                effective_date,
                tax_exempt=tenant.tax_exempt,
            )
            tax_cents = self._tax.compute_tax_cents(net_subtotal_cents, tax_snapshot)
            total_cents = net_subtotal_cents + tax_cents
            credit_delta = -total_cents

            credit_weights = [
                (line.line_id, -line.amount_cents)
                for line in base_lines
                if line.line_type == "proration_credit" and line.amount_cents < 0
            ]
            tax_alloc_pos = (
                allocate_proportional(-tax_cents, credit_weights)
                if tax_cents < 0 and credit_weights
                else {}
            )
            final_lines = [
                InvoiceLine(
                    line_id=line.line_id,
                    description=line.description,
                    amount_cents=line.amount_cents,
                    tax_cents=-tax_alloc_pos.get(line.line_id, 0),
                    quantity=line.quantity,
                    plan_id=line.plan_id,
                    period_start=line.period_start,
                    period_end=line.period_end,
                    line_type=line.line_type,
                    metadata=dict(line.metadata),
                )
                for line in base_lines
            ]

            invoice_id = self._repo.next_id("inv")
            invoice = Invoice(
                invoice_id=invoice_id,
                tenant_id=tenant.tenant_id,
                subscription_id=sub.subscription_id,
                currency=sub.currency,
                status="finalized",
                issue_date=effective_date,
                period_start=effective_date,
                period_end=sub.current_period_end,
                lines=tuple(final_lines),
                subtotal_cents=net_subtotal_cents,
                discount_cents=0,
                tax_cents=tax_cents,
                total_cents=total_cents,
                tax_snapshot=tax_snapshot,
                kind="proration_downgrade",
            )
            self._repo.invoices[invoice_id] = invoice
            self._repo.adjust_credit_balance(tenant.tenant_id, sub.currency, credit_delta)
            self._ledger.post_journal(
                tx_id=self._repo.next_id("tx"),
                tenant_id=tenant.tenant_id,
                currency=sub.currency,
                effective_date=effective_date,
                reference_type="proration_downgrade",
                reference_id=invoice_id,
                postings=[
                    ("revenue", "debit", -net_subtotal_cents, f"Downgrade credit {invoice_id}"),
                    ("tax_payable", "debit", -tax_cents, f"Downgrade tax reversal {invoice_id}"),
                    ("customer_credit_balance", "credit", credit_delta, f"Tenant credit balance {invoice_id}"),
                ],
            )
            sub.plan_id = new_plan.plan_id
            sub.quantity = target_qty
            sub.pending_plan_id = None
            sub.pending_quantity = None
            sub.pending_effective_date = None
            self._repo.audit_events.append(
                build_audit_event(
                    event_id=self._repo.next_id("aud"),
                    event_type="subscription.downgraded_immediate",
                    tenant_id=tenant.tenant_id,
                    entity_type="invoice",
                    entity_id=invoice_id,
                    effective_date=effective_date,
                    details={"credit_balance_delta_cents": credit_delta, "new_plan_id": new_plan.plan_id},
                )
            )
            return PlanChangeResult(
                subscription=sub,
                invoice=invoice,
                scheduled=False,
                net_subtotal_cents=net_subtotal_cents,
                discount_cents=0,
                tax_cents=tax_cents,
                total_cents=total_cents,
                credit_balance_delta_cents=credit_delta,
                lines=tuple(final_lines),
            )

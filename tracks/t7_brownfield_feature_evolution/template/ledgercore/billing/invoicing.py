"""Recurring invoicing and voiding engine."""

from datetime import date

from ..catalog.overrides import OverrideRegistry
from ..catalog.rates import resolve_rate
from ..models.invoice import Invoice, InvoiceLine
from ..storage.audit_schema import build_audit_event
from ..storage.repository import InMemoryRepository
from ..tax.calculator import TaxCalculator
from ..utils.errors import (
    CurrencyMismatchError,
    InvoiceStateError,
    NotFoundError,
)
from .ledger import Ledger


class InvoicingEngine:
    """Generates finalized recurring invoices and posts balanced ledger journals."""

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

    def generate_recurring_invoice(
        self,
        subscription_id: str,
        *,
        issue_date: date | None = None,
        coupon_code: str | None = None,
    ) -> Invoice:
        with self._repo.transaction():
            sub = self._repo.subscriptions.get(subscription_id)
            if sub is None:
                raise NotFoundError(f"Unknown subscription: {subscription_id}")
            tenant = self._repo.tenants.get(sub.tenant_id)
            if tenant is None:
                raise NotFoundError(f"Unknown tenant: {sub.tenant_id}")
            plan = self._repo.plans.get(sub.plan_id)
            if plan is None:
                raise NotFoundError(f"Unknown plan: {sub.plan_id}")
            if plan.currency != sub.currency or tenant.currency != sub.currency:
                raise CurrencyMismatchError("Tenant, plan, and subscription currencies must match")

            effective_issue = issue_date or sub.current_period_start
            overrides = self._overrides.list_for_tenant(tenant.tenant_id, plan.plan_id)
            rate_res = resolve_rate(plan, overrides, tenant.tenant_id, sub.current_period_start)
            subtotal_cents = rate_res.compute_full_cycle_cents(sub.quantity)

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
                    effective_date=effective_issue,
                    tenant_redemptions=used_by,
                )
                discount_cents = coupon.compute_discount_cents(subtotal_cents)
                if discount_cents > 0:
                    coupon.redemptions_used += 1
                    used_by.add(tenant.tenant_id)
                    applied_coupon_code = code

            taxable_net = subtotal_cents - discount_cents
            tax_snapshot = self._tax.snapshot_for(
                tenant.jurisdiction,
                effective_issue,
                tax_exempt=tenant.tax_exempt,
            )
            tax_cents = self._tax.compute_tax_cents(taxable_net, tax_snapshot)
            total_cents = taxable_net + tax_cents

            charge_line_id = f"charge:{plan.plan_id}:{sub.current_period_start.isoformat()}:{sub.current_period_end.isoformat()}"
            lines: list[InvoiceLine] = [
                InvoiceLine(
                    line_id=charge_line_id,
                    description=f"{plan.name} ({sub.quantity} seats) [{sub.current_period_start}..{sub.current_period_end})",
                    amount_cents=subtotal_cents,
                    tax_cents=tax_cents,
                    quantity=sub.quantity,
                    plan_id=plan.plan_id,
                    period_start=sub.current_period_start,
                    period_end=sub.current_period_end,
                    line_type="charge",
                    metadata={"rate_source": rate_res.source},
                )
            ]
            if discount_cents > 0 and applied_coupon_code is not None:
                lines.append(
                    InvoiceLine(
                        line_id=f"discount:{applied_coupon_code}",
                        description=f"Coupon discount {applied_coupon_code}",
                        amount_cents=-discount_cents,
                        tax_cents=0,
                        quantity=1,
                        plan_id=plan.plan_id,
                        period_start=sub.current_period_start,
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
                issue_date=effective_issue,
                period_start=sub.current_period_start,
                period_end=sub.current_period_end,
                lines=tuple(lines),
                subtotal_cents=subtotal_cents,
                discount_cents=discount_cents,
                tax_cents=tax_cents,
                total_cents=total_cents,
                tax_snapshot=tax_snapshot,
                coupon_code=applied_coupon_code,
                kind="recurring",
            )
            self._repo.invoices[invoice_id] = invoice

            postings = [
                ("accounts_receivable", "debit", total_cents, f"Invoice {invoice_id} receivable"),
                ("discount_expense", "debit", discount_cents, f"Invoice {invoice_id} discount"),
                ("revenue", "credit", subtotal_cents, f"Invoice {invoice_id} revenue"),
                ("tax_payable", "credit", tax_cents, f"Invoice {invoice_id} tax"),
            ]
            self._ledger.post_journal(
                tx_id=self._repo.next_id("tx"),
                tenant_id=tenant.tenant_id,
                currency=sub.currency,
                effective_date=effective_issue,
                reference_type="invoice",
                reference_id=invoice_id,
                postings=postings,
            )

            self._repo.audit_events.append(
                build_audit_event(
                    event_id=self._repo.next_id("aud"),
                    event_type="invoice.finalized",
                    tenant_id=tenant.tenant_id,
                    entity_type="invoice",
                    entity_id=invoice_id,
                    effective_date=effective_issue,
                    details={"total_cents": total_cents, "currency": sub.currency},
                )
            )
            return invoice

    def void_invoice(self, invoice_id: str, *, void_date: date | None = None) -> Invoice:
        with self._repo.transaction():
            invoice = self._repo.invoices.get(invoice_id)
            if invoice is None:
                raise NotFoundError(f"Unknown invoice: {invoice_id}")
            if invoice.status != "finalized":
                raise InvoiceStateError(f"Cannot void invoice {invoice_id} in status {invoice.status!r}")
            if invoice.credited_cents > 0:
                raise InvoiceStateError(f"Cannot void invoice {invoice_id} with existing credit notes")
            effective = void_date or invoice.issue_date
            invoice.status = "void"
            if invoice.total_cents > 0 or invoice.discount_cents > 0:
                postings = [
                    ("revenue", "debit", invoice.subtotal_cents, f"Void invoice {invoice_id} revenue"),
                    ("tax_payable", "debit", invoice.tax_cents, f"Void invoice {invoice_id} tax"),
                    ("accounts_receivable", "credit", invoice.total_cents, f"Void invoice {invoice_id} receivable"),
                    ("discount_expense", "credit", invoice.discount_cents, f"Void invoice {invoice_id} discount"),
                ]
                self._ledger.post_journal(
                    tx_id=self._repo.next_id("tx"),
                    tenant_id=invoice.tenant_id,
                    currency=invoice.currency,
                    effective_date=effective,
                    reference_type="invoice_void",
                    reference_id=invoice_id,
                    postings=postings,
                )
            self._repo.audit_events.append(
                build_audit_event(
                    event_id=self._repo.next_id("aud"),
                    event_type="invoice.voided",
                    tenant_id=invoice.tenant_id,
                    entity_type="invoice",
                    entity_id=invoice_id,
                    effective_date=effective,
                    details={"total_cents": invoice.total_cents},
                )
            )
            return invoice

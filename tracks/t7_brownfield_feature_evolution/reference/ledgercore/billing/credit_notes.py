"""Retroactive credit notes with locked historical tax snapshots and exact penny reconciliation."""

from collections.abc import Sequence
from datetime import date
from fractions import Fraction

from ..models.credit_note import CreditNote, CreditNoteLine
from ..models.invoice import Invoice
from ..storage.audit_schema import build_audit_event
from ..storage.repository import InMemoryRepository
from ..utils.errors import (
    CreditNoteLockedError,
    InvoiceStateError,
    NotFoundError,
    OverRefundError,
    ValidationError,
)
from ..utils.rounding import allocate_proportional, round_half_even
from .ledger import Ledger


def _invoice_line_buckets(invoice: Invoice) -> tuple[dict[str, int], dict[str, int]]:
    """Compute exact per-line net and tax refundable totals for positive invoice lines."""
    pos_lines = [
        line
        for line in invoice.lines
        if line.line_type in ("charge", "proration_charge") and line.amount_cents > 0
    ]
    if not pos_lines:
        raise InvoiceStateError(f"Invoice {invoice.invoice_id} has no refundable positive lines")
    net_buckets = allocate_proportional(
        invoice.net_cents,
        [(line.line_id, line.amount_cents) for line in pos_lines],
    )
    tax_buckets = {line.line_id: line.tax_cents for line in pos_lines}
    return net_buckets, tax_buckets


def _allocate_capped(total_cents: int, caps: dict[str, int]) -> dict[str, int]:
    """Allocate ``total_cents`` proportionally across non-negative ``caps`` without exceeding any cap."""
    result = {line_id: 0 for line_id in caps}
    remaining = total_cents
    available = {line_id: cap for line_id, cap in caps.items() if cap > 0}
    if remaining < 0 or remaining > sum(available.values()):
        raise OverRefundError("Requested credit allocation exceeds remaining line balances")

    while remaining > 0:
        if remaining == sum(available.values()):
            for line_id, cap in available.items():
                result[line_id] += cap
            break
        weights = sorted(available.items(), key=lambda item: item[0])
        shares = allocate_proportional(remaining, weights)
        overflow = 0
        next_available: dict[str, int] = {}
        for line_id, share in shares.items():
            cap = available[line_id]
            if share >= cap:
                result[line_id] += cap
                overflow += share - cap
            else:
                result[line_id] += share
                next_available[line_id] = cap - share
        remaining = overflow
        available = next_available
    return result


class CreditNoteEngine:
    """Issues and voids retroactive credit notes against finalized invoices."""

    def __init__(self, repo: InMemoryRepository, ledger: Ledger) -> None:
        self._repo = repo
        self._ledger = ledger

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
        if amount_cents is not None and line_ids is not None:
            raise ValidationError("Specify either amount_cents or line_ids, not both")

        with self._repo.transaction():
            invoice = self._repo.invoices.get(invoice_id)
            if invoice is None:
                raise NotFoundError(f"Unknown invoice: {invoice_id}")
            if invoice.status not in ("finalized", "credited"):
                raise InvoiceStateError(
                    f"Cannot issue credit note for invoice {invoice_id} in status {invoice.status!r}"
                )
            if invoice.total_cents <= 0:
                raise InvoiceStateError(
                    f"Cannot issue credit note against non-positive invoice {invoice_id}"
                )
            if invoice.refundable_total_cents <= 0:
                raise OverRefundError(f"Invoice {invoice_id} has no remaining refundable balance")

            net_buckets, tax_buckets = _invoice_line_buckets(invoice)
            rem_net = {
                lid: net_buckets[lid] - invoice.line_credited_net.get(lid, 0)
                for lid in sorted(net_buckets)
            }
            rem_tax = {
                lid: tax_buckets[lid] - invoice.line_credited_tax.get(lid, 0)
                for lid in sorted(tax_buckets)
            }

            effective_date = issue_date or invoice.issue_date
            cn_id = self._repo.next_id("cn")
            cn_lines: list[CreditNoteLine] = []

            if line_ids is not None:
                if not line_ids:
                    raise ValidationError("line_ids must not be empty")
                if len(set(line_ids)) != len(line_ids):
                    raise ValidationError("Duplicate line_id in credit note request")
                for lid in line_ids:
                    if lid not in net_buckets:
                        raise ValidationError(f"Unknown or non-refundable invoice line: {lid}")
                alloc_net: dict[str, int] = {}
                alloc_tax: dict[str, int] = {}
                for lid in sorted(line_ids):
                    if rem_net[lid] + rem_tax[lid] > 0:
                        alloc_net[lid] = rem_net[lid]
                        alloc_tax[lid] = rem_tax[lid]
                cn_net = sum(alloc_net.values())
                cn_tax = sum(alloc_tax.values())
                cn_total = cn_net + cn_tax
                if cn_total <= 0:
                    raise OverRefundError(f"Selected lines on {invoice_id} are already fully credited")
            elif amount_cents is None:
                # Full refund of exact remaining net and tax
                alloc_net = {lid: v for lid, v in rem_net.items() if v > 0 or rem_tax[lid] > 0}
                alloc_tax = {lid: rem_tax[lid] for lid in alloc_net}
                cn_net = invoice.refundable_net_cents
                cn_tax = invoice.refundable_tax_cents
                cn_total = cn_net + cn_tax
            else:
                if isinstance(amount_cents, bool) or not isinstance(amount_cents, int) or amount_cents <= 0:
                    raise ValidationError("amount_cents must be a positive integer")
                if amount_cents > invoice.refundable_total_cents:
                    raise OverRefundError(
                        f"Requested refund {amount_cents} exceeds remaining balance "
                        f"{invoice.refundable_total_cents} on invoice {invoice_id}"
                    )
                if amount_cents == invoice.refundable_total_cents:
                    # Exact penny reconciliation tail rule
                    cn_net = invoice.refundable_net_cents
                    cn_tax = invoice.refundable_tax_cents
                    alloc_net = dict(rem_net)
                    alloc_tax = dict(rem_tax)
                else:
                    raw_net = Fraction(amount_cents * invoice.net_cents, invoice.total_cents)
                    cn_net = round_half_even(raw_net)
                    cn_tax = amount_cents - cn_net
                    if cn_net > invoice.refundable_net_cents:
                        overflow = cn_net - invoice.refundable_net_cents
                        cn_net -= overflow
                        cn_tax += overflow
                    elif cn_tax > invoice.refundable_tax_cents:
                        overflow = cn_tax - invoice.refundable_tax_cents
                        cn_tax -= overflow
                        cn_net += overflow
                    if cn_net < 0:
                        cn_tax += cn_net
                        cn_net = 0
                    elif cn_tax < 0:
                        cn_net += cn_tax
                        cn_tax = 0
                    alloc_net = _allocate_capped(cn_net, rem_net)
                    alloc_tax = _allocate_capped(cn_tax, rem_tax)
                cn_total = cn_net + cn_tax

            for lid in sorted(set(alloc_net) | set(alloc_tax)):
                l_net = alloc_net.get(lid, 0)
                l_tax = alloc_tax.get(lid, 0)
                if l_net == 0 and l_tax == 0:
                    continue
                cn_lines.append(
                    CreditNoteLine(
                        line_id=f"{cn_id}:{lid}",
                        invoice_line_id=lid,
                        net_cents=l_net,
                        tax_cents=l_tax,
                        description=reason or f"Credit against {lid}",
                    )
                )
                invoice.line_credited_net[lid] = invoice.line_credited_net.get(lid, 0) + l_net
                invoice.line_credited_tax[lid] = invoice.line_credited_tax.get(lid, 0) + l_tax

            invoice.credited_net_cents += cn_net
            invoice.credited_tax_cents += cn_tax
            invoice.credited_cents += cn_total
            if invoice.refundable_total_cents == 0:
                invoice.status = "credited"

            credit_note = CreditNote(
                credit_note_id=cn_id,
                invoice_id=invoice.invoice_id,
                tenant_id=invoice.tenant_id,
                currency=invoice.currency,
                issue_date=effective_date,
                lines=tuple(cn_lines),
                net_cents=cn_net,
                tax_cents=cn_tax,
                total_cents=cn_total,
                tax_snapshot=invoice.tax_snapshot,
                reason=reason,
                status="issued",
                settled=bool(settled),
            )
            self._repo.credit_notes[cn_id] = credit_note

            self._ledger.post_journal(
                tx_id=self._repo.next_id("tx"),
                tenant_id=invoice.tenant_id,
                currency=invoice.currency,
                effective_date=effective_date,
                reference_type="credit_note",
                reference_id=cn_id,
                postings=[
                    ("sales_returns", "debit", cn_net, f"Credit note {cn_id} net reversal"),
                    ("tax_payable", "debit", cn_tax, f"Credit note {cn_id} tax reversal"),
                    ("accounts_receivable", "credit", cn_total, f"Credit note {cn_id} receivable"),
                ],
            )
            self._repo.audit_events.append(
                build_audit_event(
                    event_id=self._repo.next_id("aud"),
                    event_type="credit_note.issued",
                    tenant_id=invoice.tenant_id,
                    entity_type="credit_note",
                    entity_id=cn_id,
                    effective_date=effective_date,
                    details={
                        "invoice_id": invoice.invoice_id,
                        "net_cents": cn_net,
                        "tax_cents": cn_tax,
                        "total_cents": cn_total,
                    },
                )
            )
            return credit_note

    def void_credit_note(
        self,
        credit_note_id: str,
        *,
        void_date: date | None = None,
    ) -> CreditNote:
        with self._repo.transaction():
            cn = self._repo.credit_notes.get(credit_note_id)
            if cn is None:
                raise NotFoundError(f"Unknown credit note: {credit_note_id}")
            if cn.status != "issued":
                raise ValidationError(f"Credit note {credit_note_id} is already {cn.status}")
            if cn.settled:
                raise CreditNoteLockedError(
                    f"Credit note {credit_note_id} is settled and cannot be voided"
                )
            invoice = self._repo.invoices.get(cn.invoice_id)
            if invoice is None:
                raise NotFoundError(f"Unknown invoice: {cn.invoice_id}")

            effective_date = void_date or cn.issue_date
            cn.status = "voided"

            for line in cn.lines:
                invoice.line_credited_net[line.invoice_line_id] -= line.net_cents
                invoice.line_credited_tax[line.invoice_line_id] -= line.tax_cents
            invoice.credited_net_cents -= cn.net_cents
            invoice.credited_tax_cents -= cn.tax_cents
            invoice.credited_cents -= cn.total_cents
            if invoice.status == "credited" and invoice.refundable_total_cents > 0:
                invoice.status = "finalized"

            self._ledger.post_journal(
                tx_id=self._repo.next_id("tx"),
                tenant_id=cn.tenant_id,
                currency=cn.currency,
                effective_date=effective_date,
                reference_type="credit_note_void",
                reference_id=cn.credit_note_id,
                postings=[
                    ("accounts_receivable", "debit", cn.total_cents, f"Void credit note {credit_note_id}"),
                    ("sales_returns", "credit", cn.net_cents, f"Void credit note {credit_note_id} net"),
                    ("tax_payable", "credit", cn.tax_cents, f"Void credit note {credit_note_id} tax"),
                ],
            )
            self._repo.audit_events.append(
                build_audit_event(
                    event_id=self._repo.next_id("aud"),
                    event_type="credit_note.voided",
                    tenant_id=cn.tenant_id,
                    entity_type="credit_note",
                    entity_id=cn.credit_note_id,
                    effective_date=effective_date,
                    details={"invoice_id": cn.invoice_id, "total_cents": cn.total_cents},
                )
            )
            return cn

"""Exports finalized or draft invoices into double-entry accounting journal rows."""

from __future__ import annotations

from dataclasses import dataclass

from .models import Invoice


@dataclass(frozen=True)
class JournalEntry:
    """Single immutable debit/credit line in the accounting export."""

    invoice_id: str
    account: str
    debit_minor: int
    credit_minor: int
    currency: str


def export_invoice_journal(invoice: Invoice) -> list[JournalEntry]:
    """Build balanced journal entries (AR debit == revenue credit + tax credit)."""
    entries: list[JournalEntry] = []
    if invoice.total_minor == 0:
        return entries

    entries.append(
        JournalEntry(
            invoice_id=invoice.invoice_id,
            account="accounts_receivable",
            debit_minor=invoice.total_minor,
            credit_minor=0,
            currency=invoice.currency,
        )
    )
    if invoice.subtotal_minor > 0:
        entries.append(
            JournalEntry(
                invoice_id=invoice.invoice_id,
                account="usage_revenue",
                debit_minor=0,
                credit_minor=invoice.subtotal_minor,
                currency=invoice.currency,
            )
        )
    if invoice.tax_minor > 0:
        entries.append(
            JournalEntry(
                invoice_id=invoice.invoice_id,
                account="tax_payable",
                debit_minor=0,
                credit_minor=invoice.tax_minor,
                currency=invoice.currency,
            )
        )
    return entries

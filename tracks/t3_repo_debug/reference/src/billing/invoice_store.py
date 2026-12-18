"""In-memory invoice repository with optimistic versioning and idempotency tracking."""

from __future__ import annotations

from datetime import datetime
from threading import Lock

from ..common.errors import InvoiceNotFoundError
from .models import Invoice, LineItem


class InvoiceStore:
    """Stores invoices keyed by invoice_id and tracks applied usage events."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._invoices: dict[str, Invoice] = {}

    def get(self, invoice_id: str) -> Invoice | None:
        with self._lock:
            return self._invoices.get(invoice_id)

    def require(self, invoice_id: str) -> Invoice:
        invoice = self.get(invoice_id)
        if invoice is None:
            raise InvoiceNotFoundError(f"Invoice not found: {invoice_id}")
        return invoice

    def get_or_create(
        self,
        *,
        invoice_id: str,
        tenant_id: str,
        billing_period: str,
        currency: str,
        region: str,
        tax_exempt: bool,
    ) -> tuple[Invoice, bool]:
        """Return (invoice, created)."""
        with self._lock:
            existing = self._invoices.get(invoice_id)
            if existing is not None:
                return existing, False
            invoice = Invoice(
                invoice_id=invoice_id,
                tenant_id=tenant_id,
                billing_period=billing_period,
                currency=currency,
                region=region,
                tax_exempt=tax_exempt,
            )
            self._invoices[invoice_id] = invoice
            return invoice, True

    def has_applied(self, invoice: Invoice, tenant_id: str, event_id: str, idempotency_key: str) -> bool:
        """Check whether a usage event has already been billed onto this invoice."""
        key = (tenant_id.strip().lower(), idempotency_key.strip())
        with self._lock:
            return key in invoice.applied_keys

    def record_line_item(
        self,
        invoice: Invoice,
        line_item: LineItem,
        *,
        updated_at: datetime,
    ) -> bool:
        """Append a line item if not already applied. Returns True if applied."""
        key = (invoice.tenant_id.strip().lower(), line_item.idempotency_key.strip())
        with self._lock:
            if key in invoice.applied_keys:
                return False
            invoice.applied_keys.add(key)
            invoice.line_items.append(line_item)
            invoice.version += 1
            invoice.updated_at = updated_at
            return True

    def list_for_tenant(self, tenant_id: str) -> list[Invoice]:
        clean = tenant_id.strip().lower()
        with self._lock:
            return [inv for inv in self._invoices.values() if inv.tenant_id == clean]

    def all_invoices(self) -> list[Invoice]:
        with self._lock:
            return list(self._invoices.values())

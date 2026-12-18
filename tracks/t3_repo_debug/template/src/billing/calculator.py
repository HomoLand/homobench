"""Line-item and invoice total calculations using exact Decimal arithmetic."""

from __future__ import annotations

from decimal import Decimal

from ..common.errors import CurrencyError
from ..common.ids import line_item_id
from ..common.money import round_minor_units
from ..ingest.models import NormalizedUsageEvent
from .models import Invoice, LineItem
from .pricing import PriceBook
from .tax import compute_tax_minor


class InvoiceCalculator:
    """Computes line items and recalculates invoice subtotal, tax, and total."""

    def __init__(self, price_book: PriceBook) -> None:
        self._price_book = price_book

    def compute_line_item(self, invoice_id: str, event: NormalizedUsageEvent) -> LineItem:
        """Convert a NormalizedUsageEvent into a priced LineItem."""
        if event.unit_price_override_minor is not None:
            unit_price_minor = event.unit_price_override_minor
            billable_qty = event.quantity
        else:
            rule = self._price_book.resolve(event.metric, event.currency, event.tier)
            unit_price_minor = rule.unit_price_minor
            billable_qty = max(Decimal("0"), event.quantity - rule.included_quantity)

        raw_amount = billable_qty * Decimal(unit_price_minor)
        amount_minor = round_minor_units(raw_amount)
        li_id = line_item_id(invoice_id, event.idempotency_key)
        return LineItem(
            line_item_id=li_id,
            idempotency_key=event.idempotency_key,
            event_id=event.event_id,
            metric=event.metric,
            quantity=event.quantity,
            unit_price_minor=unit_price_minor,
            amount_minor=amount_minor,
            currency=event.currency,
            occurred_at=event.occurred_at,
        )

    def recalculate(self, invoice: Invoice) -> None:
        """Recompute subtotal, tax, and grand total from all line items."""
        subtotal = 0
        for item in invoice.line_items:
            if item.currency != invoice.currency:
                raise CurrencyError(
                    f"Line item currency {item.currency} does not match invoice {invoice.currency}"
                )
            subtotal += item.amount_minor
        invoice.subtotal_minor = subtotal
        invoice.tax_minor = compute_tax_minor(
            subtotal_minor=subtotal,
            region=invoice.region,
            tax_exempt=invoice.tax_exempt,
        )
        invoice.total_minor = invoice.subtotal_minor + invoice.tax_minor

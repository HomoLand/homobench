"""Billing orchestration service applying normalized events to invoices."""

from __future__ import annotations

from collections.abc import Iterable

from ..common.clock import Clock, SystemClock
from ..common.ids import invoice_id_for_period
from ..common.metrics import MetricsRegistry
from ..ingest.models import NormalizedUsageEvent
from .calculator import InvoiceCalculator
from .event_bus import EventBus
from .invoice_store import InvoiceStore
from .models import BillingEvent, Invoice, InvoiceStatus
from .pricing import PriceBook


class BillingService:
    """Applies normalized usage events into tenant invoices and emits events."""

    def __init__(
        self,
        *,
        price_book: PriceBook | None = None,
        invoice_store: InvoiceStore | None = None,
        event_bus: EventBus | None = None,
        clock: Clock | None = None,
        metrics: MetricsRegistry | None = None,
    ) -> None:
        self._price_book = price_book if price_book is not None else PriceBook()
        self._calculator = InvoiceCalculator(self._price_book)
        self._store = invoice_store if invoice_store is not None else InvoiceStore()
        self._event_bus = event_bus if event_bus is not None else EventBus()
        self._clock = clock if clock is not None else SystemClock()
        self._metrics = metrics if metrics is not None else MetricsRegistry()

    @property
    def invoice_store(self) -> InvoiceStore:
        return self._store

    @property
    def event_bus(self) -> EventBus:
        return self._event_bus

    @property
    def price_book(self) -> PriceBook:
        return self._price_book

    def apply_events(self, events: Iterable[NormalizedUsageEvent]) -> list[BillingEvent]:
        """Apply normalized events to invoices and publish resulting billing events."""
        emitted: list[BillingEvent] = []
        now = self._clock.now()

        for event in events:
            inv_id = invoice_id_for_period(
                event.tenant_id, event.billing_period, event.currency
            )
            invoice, created = self._store.get_or_create(
                invoice_id=inv_id,
                tenant_id=event.tenant_id,
                billing_period=event.billing_period,
                currency=event.currency,
                region=event.region,
                tax_exempt=event.tax_exempt,
            )

            if self._store.has_applied(
                invoice, event.tenant_id, event.event_id, event.idempotency_key
            ):
                self._metrics.increment("billing.duplicate_skipped")
                continue

            line_item = self._calculator.compute_line_item(inv_id, event)
            applied = self._store.record_line_item(invoice, line_item, updated_at=now)
            if not applied:
                self._metrics.increment("billing.duplicate_skipped")
                continue

            self._calculator.recalculate(invoice)
            event_type = "invoice.created" if created else "invoice.updated"
            billing_event = self._event_bus.publish(
                event_type=event_type,
                tenant_id=invoice.tenant_id,
                invoice_id=invoice.invoice_id,
                occurred_at=now,
                payload={
                    "invoice_id": invoice.invoice_id,
                    "billing_period": invoice.billing_period,
                    "currency": invoice.currency,
                    "subtotal_minor": invoice.subtotal_minor,
                    "tax_minor": invoice.tax_minor,
                    "total_minor": invoice.total_minor,
                    "version": invoice.version,
                },
            )
            emitted.append(billing_event)
            self._metrics.increment("billing.line_item_applied")

        return emitted

    def finalize_invoice(self, invoice_id: str) -> BillingEvent:
        """Mark an invoice as finalized and emit an invoice.finalized event."""
        invoice = self._store.require(invoice_id)
        now = self._clock.now()
        if invoice.status == InvoiceStatus.FINALIZED:
            raise ValueError(f"Invoice already finalized: {invoice_id}")
        invoice.status = InvoiceStatus.FINALIZED
        invoice.version += 1
        invoice.updated_at = now
        self._metrics.increment("billing.invoice_finalized")
        return self._event_bus.publish(
            event_type="invoice.finalized",
            tenant_id=invoice.tenant_id,
            invoice_id=invoice.invoice_id,
            occurred_at=now,
            payload={
                "invoice_id": invoice.invoice_id,
                "billing_period": invoice.billing_period,
                "currency": invoice.currency,
                "subtotal_minor": invoice.subtotal_minor,
                "tax_minor": invoice.tax_minor,
                "total_minor": invoice.total_minor,
                "version": invoice.version,
            },
        )

    def get_invoice(self, invoice_id: str) -> Invoice | None:
        return self._store.get(invoice_id)

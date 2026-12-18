"""High-level facade composing ingestion, billing, and webhook notification subsystems."""

from __future__ import annotations

from collections.abc import Iterable

from .billing import BillingEvent, BillingService, EventBus, Invoice, InvoiceStore, PriceBook
from .common import Clock, MetricsRegistry, ServiceConfig, SystemClock
from .ingest import IngestBatchResult, IngestPipeline, RawUsageEvent, TenantProfile
from .notify import (
    DeadLetterStore,
    DispatchSummary,
    EndpointRegistry,
    NotificationDispatcher,
    RetryQueue,
    ScriptedTransport,
    WebhookEndpoint,
    WebhookTransport,
)


class MeterFlowApp:
    """Wires MeterFlow subsystems together for end-to-end processing."""

    def __init__(
        self,
        *,
        config: ServiceConfig | None = None,
        clock: Clock | None = None,
        transport: WebhookTransport | None = None,
        metrics: MetricsRegistry | None = None,
    ) -> None:
        self.config = config if config is not None else ServiceConfig()
        self.clock = clock if clock is not None else SystemClock()
        self.metrics = metrics if metrics is not None else MetricsRegistry()

        self.ingest = IngestPipeline(config=self.config, metrics=self.metrics)
        self.price_book = PriceBook()
        self.invoice_store = InvoiceStore()
        self.event_bus = EventBus()
        self.billing = BillingService(
            price_book=self.price_book,
            invoice_store=self.invoice_store,
            event_bus=self.event_bus,
            clock=self.clock,
            metrics=self.metrics,
        )

        self.endpoints = EndpointRegistry()
        self.transport: WebhookTransport = transport if transport is not None else ScriptedTransport()
        self.retry_queue = RetryQueue(
            max_attempts=self.config.max_delivery_attempts,
            backoff_seconds=self.config.retry_backoff_seconds,
        )
        self.dead_letters = DeadLetterStore()
        self.dispatcher = NotificationDispatcher(
            event_bus=self.event_bus,
            endpoints=self.endpoints,
            transport=self.transport,
            config=self.config,
            clock=self.clock,
            retry_queue=self.retry_queue,
            dead_letters=self.dead_letters,
            metrics=self.metrics,
        )

    def register_tenant(
        self,
        tenant_id: str,
        *,
        region: str = "US-CA",
        tier: str = "standard",
        tax_exempt: bool = False,
    ) -> None:
        self.ingest.enricher.register_profile(
            TenantProfile(
                tenant_id=tenant_id,
                region=region,
                tier=tier,
                tax_exempt=tax_exempt,
            )
        )

    def register_webhook(self, endpoint: WebhookEndpoint) -> None:
        self.endpoints.register(endpoint)

    def ingest_and_bill(
        self,
        events: Iterable[RawUsageEvent],
        *,
        batch_id: str | None = None,
    ) -> tuple[IngestBatchResult, list[BillingEvent]]:
        ingest_result = self.ingest.ingest_batch(events, batch_id=batch_id)
        billing_events = self.billing.apply_events(ingest_result.accepted)
        return ingest_result, billing_events

    def process_notifications(self, limit: int | None = None) -> DispatchSummary:
        return self.dispatcher.dispatch_pending(limit=limit)

    def process_retries(self) -> DispatchSummary:
        return self.dispatcher.process_retries()

    def get_invoice(self, invoice_id: str) -> Invoice | None:
        return self.billing.get_invoice(invoice_id)

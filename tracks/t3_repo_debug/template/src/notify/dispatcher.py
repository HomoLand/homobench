"""Dispatcher consuming billing events and delivering signed webhooks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from ..billing.event_bus import EventBus
from ..billing.models import BillingEvent
from ..common.clock import Clock, SystemClock
from ..common.config import ServiceConfig
from ..common.errors import DeliveryError
from ..common.ids import notification_id_for_event
from ..common.metrics import MetricsRegistry
from .dead_letter import DeadLetterStore
from .endpoints import EndpointRegistry
from .models import (
    DeadLetterEntry,
    DeliveryAttempt,
    NotificationRecord,
    NotificationStatus,
    WebhookEndpoint,
)
from .retry_queue import RetryQueue
from .signer import payload_digest, sign_payload
from .templates import build_webhook_payload
from .transport import WebhookTransport


@dataclass
class DispatchSummary:
    """Counts produced by a single dispatch or retry pass."""

    events_polled: int = 0
    delivered: int = 0
    scheduled_retry: int = 0
    dead_lettered: int = 0
    skipped_existing: int = 0


class NotificationDispatcher:
    """Consumes billing events from EventBus and manages webhook delivery lifecycle."""

    def __init__(
        self,
        *,
        event_bus: EventBus,
        endpoints: EndpointRegistry,
        transport: WebhookTransport,
        config: ServiceConfig | None = None,
        clock: Clock | None = None,
        retry_queue: RetryQueue | None = None,
        dead_letters: DeadLetterStore | None = None,
        metrics: MetricsRegistry | None = None,
    ) -> None:
        self._event_bus = event_bus
        self._endpoints = endpoints
        self._transport = transport
        self._config = config if config is not None else ServiceConfig()
        self._clock = clock if clock is not None else SystemClock()
        self._retry_queue = (
            retry_queue
            if retry_queue is not None
            else RetryQueue(
                max_attempts=self._config.max_delivery_attempts,
                backoff_seconds=self._config.retry_backoff_seconds,
            )
        )
        self._dead_letters = dead_letters if dead_letters is not None else DeadLetterStore()
        self._metrics = metrics if metrics is not None else MetricsRegistry()
        self._records: dict[str, NotificationRecord] = {}
        self._cursor: int = 0

    @property
    def cursor(self) -> int:
        return self._cursor

    @property
    def retry_queue(self) -> RetryQueue:
        return self._retry_queue

    @property
    def dead_letters(self) -> DeadLetterStore:
        return self._dead_letters

    def get_record(self, notification_id: str) -> NotificationRecord | None:
        return self._records.get(notification_id)

    def records_for_invoice(self, invoice_id: str) -> list[NotificationRecord]:
        return [
            rec
            for rec in self._records.values()
            if rec.payload.get("invoice_id") == invoice_id
        ]

    def dispatch_pending(self, limit: int | None = None) -> DispatchSummary:
        """Poll unread billing events and attempt initial webhook delivery."""
        poll_limit = limit if limit is not None else self._config.event_bus_poll_limit
        events = self._event_bus.poll(after_seq=self._cursor, limit=poll_limit)
        summary = DispatchSummary(events_polled=len(events))
        now = self._clock.now()

        for event in events:
            self._dispatch_event(event, now, summary)
            self._cursor = max(self._cursor, event.seq)

        return summary

    def process_retries(self) -> DispatchSummary:
        """Attempt delivery for all retry items due at the current clock time."""
        now = self._clock.now()
        due_items = self._retry_queue.pop_due(now)
        summary = DispatchSummary()

        for item in due_items:
            record = self._records.get(item.notification_id)
            if record is None:
                continue
            if record.status in (NotificationStatus.DELIVERED, NotificationStatus.DEAD_LETTER):
                summary.skipped_existing += 1
                continue
            endpoint = self._endpoints.get(record.endpoint_id)
            if endpoint is None or not endpoint.enabled:
                self._move_to_dead_letter(record, "Endpoint missing or disabled", now)
                summary.dead_lettered += 1
                continue
            self._attempt_delivery(record, endpoint, now, summary)

        return summary

    def _dispatch_event(
        self,
        event: BillingEvent,
        now: datetime,
        summary: DispatchSummary,
    ) -> None:
        endpoints = self._endpoints.matching(event.tenant_id, event.event_type)
        for endpoint in endpoints:
            notif_id = notification_id_for_event(event.event_id, endpoint.endpoint_id)
            existing = self._records.get(notif_id)
            if existing is not None:
                summary.skipped_existing += 1
                continue

            payload = build_webhook_payload(event)
            record = NotificationRecord(
                notification_id=notif_id,
                event_id=event.event_id,
                event_type=event.event_type,
                tenant_id=event.tenant_id,
                endpoint_id=endpoint.endpoint_id,
                url=endpoint.url,
                payload=payload,
            )
            self._records[notif_id] = record
            self._attempt_delivery(record, endpoint, now, summary)

    def _attempt_delivery(
        self,
        record: NotificationRecord,
        endpoint: WebhookEndpoint,
        now: datetime,
        summary: DispatchSummary,
    ) -> None:
        record.attempts += 1
        ts = int(now.timestamp())
        headers = {
            "Content-Type": "application/json",
            "X-MeterFlow-Event": record.event_type,
            "X-MeterFlow-Delivery": record.notification_id,
            "X-MeterFlow-Attempt": str(record.attempts),
            "X-MeterFlow-Dispatched-At": now.isoformat(),
            "X-MeterFlow-Digest": payload_digest(record.payload, endpoint.secret),
            "X-MeterFlow-Signature": sign_payload(
                record.payload, endpoint.secret, timestamp=ts
            ),
        }

        try:
            response = self._transport.send(
                endpoint.url,
                record.payload,
                headers,
                timeout_seconds=self._config.webhook_timeout_seconds,
            )
        except DeliveryError as exc:
            record.last_error = str(exc)
            record.history.append(
                DeliveryAttempt(
                    attempt_number=record.attempts,
                    attempted_at=now,
                    success=False,
                    status_code=exc.status_code,
                    error=str(exc),
                )
            )
            if not exc.retryable or self._retry_queue.should_dead_letter(record.attempts):
                self._move_to_dead_letter(record, str(exc), now)
                summary.dead_lettered += 1
            else:
                next_at = self._retry_queue.next_retry_time(now, record.attempts)
                record.status = NotificationStatus.RETRYING
                record.next_attempt_at = next_at
                self._retry_queue.enqueue(record.notification_id, next_at)
                summary.scheduled_retry += 1
                self._metrics.increment("notify.retry_scheduled")
            return

        record.status = NotificationStatus.DELIVERED
        record.delivered_at = now
        record.next_attempt_at = None
        record.last_error = None
        record.history.append(
            DeliveryAttempt(
                attempt_number=record.attempts,
                attempted_at=now,
                success=True,
                status_code=response.status_code,
            )
        )
        summary.delivered += 1
        self._metrics.increment("notify.delivered")

    def _move_to_dead_letter(
        self,
        record: NotificationRecord,
        reason: str,
        now: datetime,
    ) -> None:
        record.status = NotificationStatus.DEAD_LETTER
        record.next_attempt_at = None
        record.last_error = reason
        self._dead_letters.record(
            DeadLetterEntry(
                notification_id=record.notification_id,
                event_id=record.event_id,
                tenant_id=record.tenant_id,
                endpoint_id=record.endpoint_id,
                attempts=record.attempts,
                reason=reason,
                dead_lettered_at=now,
                payload=dict(record.payload),
            )
        )
        self._metrics.increment("notify.dead_lettered")

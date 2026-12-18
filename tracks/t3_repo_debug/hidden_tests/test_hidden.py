"""Hidden verification suite for MeterFlow cross-layer bugs and intentional quirks."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import unittest

from src import MeterFlowApp
from src.billing import EventBus, compute_tax_minor
from src.common import DeliveryError, ManualClock, ServiceConfig
from src.ingest import EventEnricher, IngestPipeline, RawUsageEvent, normalize_event
from src.notify import (
    NotificationStatus,
    RetryQueue,
    ScriptedTransport,
    WebhookEndpoint,
    sign_payload,
    verify_signature,
)


class MultiCurrencyAndIdempotencyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = ManualClock(datetime(2026, 3, 1, 12, 0, 0, tzinfo=timezone.utc))
        self.transport = ScriptedTransport()
        self.app = MeterFlowApp(clock=self.clock, transport=self.transport)
        self.app.register_tenant("tokyo_co", region="JP-TK")
        self.app.register_tenant("seoul_co", region="KR-SL")
        self.app.register_tenant("gulf_co", region="BH-MN")
        self.app.register_tenant("kuwait_co", region="KW-KW")
        self.app.register_tenant("acme", region="US-CA")

    def test_jpy_zero_decimal_unit_price_override(self) -> None:
        _, emitted = self.app.ingest_and_bill(
            [
                RawUsageEvent(
                    tenant_id="tokyo_co",
                    metric="compute_min",
                    quantity=3,
                    timestamp="2026-03-01T10:00:00Z",
                    idempotency_key="jp-1",
                    currency="JPY",
                    unit_price_override=Decimal("1500"),
                )
            ]
        )
        inv = self.app.get_invoice(emitted[0].invoice_id)
        assert inv is not None
        self.assertEqual(inv.line_items[0].unit_price_minor, 1500)
        self.assertEqual(inv.subtotal_minor, 4500)
        self.assertEqual(inv.tax_minor, 450)
        self.assertEqual(inv.total_minor, 4950)

    def test_krw_zero_decimal_normalization(self) -> None:
        enricher = EventEnricher(default_region="KR-SL")
        norm = normalize_event(
            RawUsageEvent(
                tenant_id="seoul_co",
                metric="storage_mb",
                quantity=10,
                timestamp="2026-03-01T10:00:00Z",
                idempotency_key="kr-1",
                currency="krw",
                unit_price_override="2500",
            ),
            batch_id="batch_kr_1",
            enricher=enricher,
        )
        self.assertEqual(norm.currency, "KRW")
        self.assertEqual(norm.unit_price_override_minor, 2500)

    def test_bhd_three_decimal_unit_price_override(self) -> None:
        _, emitted = self.app.ingest_and_bill(
            [
                RawUsageEvent(
                    tenant_id="gulf_co",
                    metric="compute_min",
                    quantity=4,
                    timestamp="2026-03-01T11:00:00Z",
                    idempotency_key="bh-1",
                    currency="BHD",
                    unit_price_override=Decimal("1.235"),
                )
            ]
        )
        inv = self.app.get_invoice(emitted[0].invoice_id)
        assert inv is not None
        self.assertEqual(inv.line_items[0].unit_price_minor, 1235)
        self.assertEqual(inv.subtotal_minor, 4940)
        self.assertEqual(inv.tax_minor, 494)
        self.assertEqual(inv.total_minor, 5434)

    def test_kwd_three_decimal_half_up_override(self) -> None:
        enricher = EventEnricher(default_region="KW-KW")
        norm = normalize_event(
            RawUsageEvent(
                tenant_id="kuwait_co",
                metric="api_calls",
                quantity=1,
                timestamp="2026-03-01T11:00:00Z",
                idempotency_key="kw-1",
                currency="KWD",
                unit_price_override=Decimal("0.1235"),
            ),
            batch_id="batch_kw_1",
            enricher=enricher,
        )
        self.assertEqual(norm.unit_price_override_minor, 124)

    def test_replay_with_new_batch_id_does_not_double_charge(self) -> None:
        raw = RawUsageEvent(
            tenant_id="acme",
            metric="api_calls",
            quantity=100,
            timestamp="2026-03-01T08:00:00Z",
            idempotency_key="replay-key-42",
            currency="USD",
            unit_price_override=Decimal("0.10"),
        )
        _, emitted_1 = self.app.ingest_and_bill([raw], batch_id="batch_001")
        self.assertEqual(len(emitted_1), 1)
        inv_id = emitted_1[0].invoice_id

        # Simulate ingest restart / cache eviction + retry batch with new batch_id
        self.app.ingest.dedup_store.clear()
        _, emitted_2 = self.app.ingest_and_bill([raw], batch_id="batch_002")

        inv = self.app.get_invoice(inv_id)
        assert inv is not None
        self.assertEqual(len(emitted_2), 0)
        self.assertEqual(inv.item_count, 1)
        self.assertEqual(inv.subtotal_minor, 1000)

    def test_replay_with_second_pipeline_and_different_tz_offset(self) -> None:
        raw_1 = RawUsageEvent(
            tenant_id="Acme",
            metric="api_calls",
            quantity=50,
            timestamp="2026-03-01T05:00:00Z",
            idempotency_key="tz-key-99",
            currency="USD",
            unit_price_override=Decimal("0.20"),
        )
        raw_2 = RawUsageEvent(
            tenant_id="acme ",
            metric="api_calls",
            quantity=50,
            timestamp="2026-03-01T00:00:00-05:00",
            idempotency_key=" tz-key-99 ",
            currency="usd",
            unit_price_override=Decimal("0.20"),
        )
        _, emitted_1 = self.app.ingest_and_bill([raw_1], batch_id="batch_a")
        inv_id = emitted_1[0].invoice_id

        second_pipeline = IngestPipeline(config=self.app.config)
        res_2 = second_pipeline.ingest_batch([raw_2], batch_id="batch_b")
        emitted_2 = self.app.billing.apply_events(res_2.accepted)

        inv = self.app.get_invoice(inv_id)
        assert inv is not None
        self.assertEqual(len(emitted_2), 0)
        self.assertEqual(inv.item_count, 1)
        self.assertEqual(inv.subtotal_minor, 1000)

    def test_same_idempotency_key_across_distinct_tenants_both_billed(self) -> None:
        raw_a = RawUsageEvent(
            tenant_id="acme",
            metric="api_calls",
            quantity=10,
            timestamp="2026-03-01T09:00:00Z",
            idempotency_key="shared-seq-1",
            currency="USD",
            unit_price_override=Decimal("1.00"),
        )
        raw_b = RawUsageEvent(
            tenant_id="tokyo_co",
            metric="api_calls",
            quantity=10,
            timestamp="2026-03-01T09:00:00Z",
            idempotency_key="shared-seq-1",
            currency="JPY",
            unit_price_override=Decimal("100"),
        )
        _, emitted = self.app.ingest_and_bill([raw_a, raw_b])
        self.assertEqual(len(emitted), 2)
        inv_a = self.app.get_invoice(emitted[0].invoice_id)
        inv_b = self.app.get_invoice(emitted[1].invoice_id)
        assert inv_a is not None and inv_b is not None
        self.assertEqual(inv_a.subtotal_minor, 1000)
        self.assertEqual(inv_b.subtotal_minor, 1000)


class EventBusAndRetryQueueTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = ManualClock(datetime(2026, 4, 1, 12, 0, 0, tzinfo=timezone.utc))

    def test_event_bus_poll_after_partial_compaction(self) -> None:
        bus = EventBus()
        for i in range(5):
            bus.publish(
                event_type="invoice.created",
                tenant_id="acme",
                invoice_id=f"inv_{i}",
                occurred_at=self.clock.now(),
            )
        page1 = bus.poll(after_seq=0, limit=3)
        self.assertEqual([e.seq for e in page1], [1, 2, 3])
        dropped = bus.compact(keep_last=2)
        self.assertEqual(dropped, 3)

        page2 = bus.poll(after_seq=3, limit=10)
        self.assertEqual([e.seq for e in page2], [4, 5])

        bus.publish(
            event_type="invoice.finalized",
            tenant_id="acme",
            invoice_id="inv_5",
            occurred_at=self.clock.now(),
        )
        page3 = bus.poll(after_seq=5, limit=10)
        self.assertEqual([e.seq for e in page3], [6])

    def test_event_bus_poll_after_full_compaction_and_new_publish(self) -> None:
        bus = EventBus()
        for i in range(3):
            bus.publish(
                event_type="invoice.updated",
                tenant_id="acme",
                invoice_id=f"inv_{i}",
                occurred_at=self.clock.now(),
            )
        bus.compact(keep_last=0)
        self.assertEqual(bus.poll(after_seq=3, limit=10), [])
        bus.publish(
            event_type="invoice.finalized",
            tenant_id="acme",
            invoice_id="inv_99",
            occurred_at=self.clock.now(),
        )
        polled = bus.poll(after_seq=3, limit=10)
        self.assertEqual([e.seq for e in polled], [4])

    def test_dispatcher_delivers_events_after_bus_compaction(self) -> None:
        transport = ScriptedTransport()
        app = MeterFlowApp(clock=self.clock, transport=transport)
        app.register_tenant("acme", region="US-CA")
        app.register_webhook(
            WebhookEndpoint(
                endpoint_id="ep_1",
                tenant_id="acme",
                url="https://hooks.acme.example/events",
                secret="whsec_compact",
            )
        )
        app.ingest_and_bill(
            [
                RawUsageEvent(
                    tenant_id="acme",
                    metric="api_calls",
                    quantity=10,
                    timestamp="2026-04-01T11:00:00Z",
                    idempotency_key=f"c-{i}",
                    currency="USD",
                )
                for i in range(3)
            ]
        )
        s1 = app.process_notifications()
        self.assertEqual(s1.delivered, 3)
        self.assertEqual(app.dispatcher.cursor, 3)

        app.event_bus.compact(keep_last=0)
        app.ingest_and_bill(
            [
                RawUsageEvent(
                    tenant_id="acme",
                    metric="api_calls",
                    quantity=20,
                    timestamp="2026-04-01T11:30:00Z",
                    idempotency_key="c-after",
                    currency="USD",
                )
            ]
        )
        s2 = app.process_notifications()
        self.assertEqual(s2.events_polled, 1)
        self.assertEqual(s2.delivered, 1)
        self.assertEqual(len(transport.delivered), 4)

    def test_retry_queue_dead_letter_boundary(self) -> None:
        rq = RetryQueue(max_attempts=3, backoff_seconds=(10, 30, 90))
        self.assertFalse(rq.should_dead_letter(1))
        self.assertFalse(rq.should_dead_letter(2))
        self.assertTrue(rq.should_dead_letter(3))
        self.assertTrue(rq.should_dead_letter(4))

    def test_retry_queue_exact_deadline_boundary(self) -> None:
        rq = RetryQueue(max_attempts=3, backoff_seconds=(10, 30, 90))
        t0 = self.clock.now()
        due_at = t0 + timedelta(seconds=10)
        rq.enqueue("ntf_1", due_at)

        self.assertEqual(rq.pop_due(t0 + timedelta(seconds=9)), [])
        due = rq.pop_due(due_at)
        self.assertEqual([item.notification_id for item in due], ["ntf_1"])

    def test_retry_queue_deduplicates_enqueue(self) -> None:
        rq = RetryQueue(max_attempts=3, backoff_seconds=(10, 30, 90))
        t0 = self.clock.now()
        self.assertTrue(rq.enqueue("ntf_dup", t0 + timedelta(seconds=10)))
        self.assertFalse(rq.enqueue("ntf_dup", t0 + timedelta(seconds=20)))
        self.assertEqual(len(rq), 1)
        due = rq.pop_due(t0 + timedelta(seconds=30))
        self.assertEqual(len(due), 1)
        self.assertEqual(due[0].notification_id, "ntf_dup")

    def test_transient_failures_recover_on_third_attempt_at_exact_backoff(self) -> None:
        transport = ScriptedTransport()
        url = "https://hooks.flaky.example/wh"
        transport.enqueue_transient_failures(url, count=2, status_code=503)

        config = ServiceConfig(max_delivery_attempts=3, retry_backoff_seconds=(10, 30, 90))
        app = MeterFlowApp(config=config, clock=self.clock, transport=transport)
        app.register_tenant("flaky", region="US-OR")
        app.register_webhook(
            WebhookEndpoint(
                endpoint_id="ep_flaky",
                tenant_id="flaky",
                url=url,
                secret="whsec_flaky",
            )
        )
        _, emitted = app.ingest_and_bill(
            [
                RawUsageEvent(
                    tenant_id="flaky",
                    metric="api_calls",
                    quantity=5,
                    timestamp="2026-04-01T12:00:00Z",
                    idempotency_key="flaky-1",
                    currency="USD",
                )
            ]
        )

        # Attempt 1 fails -> queued for retry at +10s
        s1 = app.process_notifications()
        self.assertEqual(s1.scheduled_retry, 1)
        self.assertEqual(s1.dead_lettered, 0)
        self.assertEqual(len(app.dead_letters), 0)

        # Exact backoff deadline +10s: Attempt 2 fails -> queued for retry at +30s (NOT dead-lettered!)
        self.clock.advance(seconds=10)
        s2 = app.process_retries()
        self.assertEqual(s2.scheduled_retry, 1)
        self.assertEqual(s2.dead_lettered, 0)
        self.assertEqual(len(app.dead_letters), 0)

        # Exact backoff deadline +30s: Attempt 3 succeeds!
        self.clock.advance(seconds=30)
        s3 = app.process_retries()
        self.assertEqual(s3.delivered, 1)
        self.assertEqual(s3.dead_lettered, 0)
        self.assertEqual(len(transport.attempts), 3)
        self.assertEqual(len(transport.delivered), 1)
        records = app.dispatcher.records_for_invoice(emitted[0].invoice_id)
        self.assertEqual(records[0].status, NotificationStatus.DELIVERED)
        self.assertEqual(records[0].attempts, 3)

    def test_exhausted_retries_dead_letter_after_full_three_attempts(self) -> None:
        transport = ScriptedTransport()
        url = "https://hooks.down.example/wh"
        transport.enqueue_transient_failures(url, count=5, status_code=500)

        config = ServiceConfig(max_delivery_attempts=3, retry_backoff_seconds=(10, 30, 90))
        app = MeterFlowApp(config=config, clock=self.clock, transport=transport)
        app.register_tenant("down", region="US-OR")
        app.register_webhook(
            WebhookEndpoint(
                endpoint_id="ep_down",
                tenant_id="down",
                url=url,
                secret="whsec_down",
            )
        )
        _, emitted = app.ingest_and_bill(
            [
                RawUsageEvent(
                    tenant_id="down",
                    metric="api_calls",
                    quantity=5,
                    timestamp="2026-04-01T12:00:00Z",
                    idempotency_key="down-1",
                    currency="USD",
                )
            ]
        )

        app.process_notifications()
        self.clock.advance(seconds=10)
        app.process_retries()
        self.assertEqual(len(app.dead_letters), 0)
        self.clock.advance(seconds=30)
        s3 = app.process_retries()
        self.assertEqual(s3.dead_lettered, 1)
        self.assertEqual(len(transport.attempts), 3)
        self.assertEqual(len(app.dead_letters), 1)
        records = app.dispatcher.records_for_invoice(emitted[0].invoice_id)
        self.assertEqual(records[0].status, NotificationStatus.DEAD_LETTER)
        self.assertEqual(records[0].attempts, 3)


class IntentionalQuirkRegressionTests(unittest.TestCase):
    def test_tax_uses_round_down_and_respects_exemption(self) -> None:
        # 105 * 0.0825 = 8.6625 -> MUST truncate down to 8 (not round half up to 9)
        self.assertEqual(compute_tax_minor(105, "US-CA", tax_exempt=False), 8)
        # Tax-exempt B2B reverse-charge yields 0 even for EU-DE (19%)
        self.assertEqual(compute_tax_minor(10000, "EU-DE", tax_exempt=True), 0)

    def test_webhook_retry_signature_and_digest_remain_stable(self) -> None:
        clock = ManualClock(datetime(2026, 4, 2, 10, 0, 0, tzinfo=timezone.utc))
        transport = ScriptedTransport()
        url = "https://hooks.sig.example/wh"
        transport.enqueue_failure(url, DeliveryError("temp", status_code=503, retryable=True))

        app = MeterFlowApp(
            config=ServiceConfig(max_delivery_attempts=3, retry_backoff_seconds=(10, 30)),
            clock=clock,
            transport=transport,
        )
        app.register_tenant("sigco", region="US-OR")
        app.register_webhook(
            WebhookEndpoint(
                endpoint_id="ep_sig",
                tenant_id="sigco",
                url=url,
                secret="whsec_sig",
            )
        )
        app.ingest_and_bill(
            [
                RawUsageEvent(
                    tenant_id="sigco",
                    metric="api_calls",
                    quantity=1,
                    timestamp="2026-04-02T10:00:00Z",
                    idempotency_key="sig-1",
                    currency="USD",
                )
            ]
        )
        app.process_notifications()
        clock.advance(seconds=11)
        app.process_retries()

        self.assertEqual(len(transport.attempts), 2)
        first, second = transport.attempts[0], transport.attempts[1]
        self.assertEqual(
            first.headers["X-MeterFlow-Digest"],
            second.headers["X-MeterFlow-Digest"],
        )
        # Archived verification with max_skew_seconds=0 must succeed; nonzero skew rejects stale ts
        ts = 1_700_000_000
        hdr = sign_payload(first.payload, "whsec_sig", timestamp=ts)
        self.assertTrue(
            verify_signature(
                first.payload,
                "whsec_sig",
                hdr,
                now_timestamp=ts + 10_000,
                max_skew_seconds=0,
            )
        )
        self.assertFalse(
            verify_signature(
                first.payload,
                "whsec_sig",
                hdr,
                now_timestamp=ts + 10_000,
                max_skew_seconds=300,
            )
        )
        tampered = dict(first.payload)
        tampered["event_type"] = "invoice.tampered"
        self.assertFalse(
            verify_signature(
                tampered,
                "whsec_sig",
                hdr,
                now_timestamp=ts,
                max_skew_seconds=0,
            )
        )


if __name__ == "__main__":
    unittest.main()

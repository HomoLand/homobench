"""Baseline smoke tests for MeterFlow end-to-end USD billing and webhook delivery."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import unittest

from src import MeterFlowApp
from src.billing import export_invoice_journal
from src.common import ManualClock
from src.ingest import RawUsageEvent
from src.notify import NotificationStatus, ScriptedTransport, WebhookEndpoint


class SmokeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = ManualClock(datetime(2026, 2, 10, 9, 0, 0, tzinfo=timezone.utc))
        self.transport = ScriptedTransport()
        self.app = MeterFlowApp(clock=self.clock, transport=self.transport)
        self.app.register_tenant("acme", region="US-CA", tier="standard")
        self.app.register_webhook(
            WebhookEndpoint(
                endpoint_id="ep_acme",
                tenant_id="acme",
                url="https://hooks.acme.example/meterflow",
                secret="whsec_smoke_secret",
            )
        )

    def test_usd_happy_path_and_webhook_delivery(self) -> None:
        ingest_res, emitted = self.app.ingest_and_bill(
            [
                RawUsageEvent(
                    tenant_id="acme",
                    metric="api_calls",
                    quantity=100,
                    timestamp="2026-02-10T08:30:00Z",
                    idempotency_key="evt-usd-1",
                    currency="USD",
                    unit_price_override=Decimal("0.05"),
                )
            ]
        )
        self.assertEqual(len(ingest_res.accepted), 1)
        self.assertEqual(len(emitted), 1)

        inv = self.app.get_invoice(emitted[0].invoice_id)
        self.assertIsNotNone(inv)
        assert inv is not None
        self.assertEqual(inv.subtotal_minor, 500)
        self.assertEqual(inv.tax_minor, 41)
        self.assertEqual(inv.total_minor, 541)

        summary = self.app.process_notifications()
        self.assertEqual(summary.delivered, 1)
        self.assertEqual(len(self.transport.delivered), 1)
        records = self.app.dispatcher.records_for_invoice(inv.invoice_id)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].status, NotificationStatus.DELIVERED)

    def test_journal_entries_balance(self) -> None:
        _, emitted = self.app.ingest_and_bill(
            [
                RawUsageEvent(
                    tenant_id="acme",
                    metric="storage_mb",
                    quantity=200,
                    timestamp="2026-02-10T08:45:00Z",
                    idempotency_key="evt-usd-2",
                    currency="USD",
                )
            ]
        )
        inv = self.app.get_invoice(emitted[0].invoice_id)
        assert inv is not None
        entries = export_invoice_journal(inv)
        debits = sum(e.debit_minor for e in entries)
        credits = sum(e.credit_minor for e in entries)
        self.assertEqual(debits, credits)
        self.assertGreater(debits, 0)

    def test_same_batch_deduplication(self) -> None:
        raw = RawUsageEvent(
            tenant_id="acme",
            metric="api_calls",
            quantity=10,
            timestamp="2026-02-10T08:50:00Z",
            idempotency_key="evt-dup-1",
            currency="USD",
        )
        ingest_res, emitted = self.app.ingest_and_bill([raw, raw])
        self.assertEqual(len(ingest_res.accepted), 1)
        self.assertEqual(len(ingest_res.duplicates), 1)
        self.assertEqual(len(emitted), 1)


if __name__ == "__main__":
    unittest.main()

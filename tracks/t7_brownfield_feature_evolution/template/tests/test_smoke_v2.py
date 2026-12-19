"""FROZEN public smoke tests for LedgerCore v2 features (fail on template, pass on reference)."""

from datetime import date
from fractions import Fraction
import unittest

from ledgercore.api.v2_service import BillingService
from ledgercore.models.webhook import WebhookEvent
from ledgercore.utils.errors import OverrideOverlapError


def _setup() -> BillingService:
    svc = BillingService()
    svc.register_jurisdiction("US-CA", "California", Fraction(1, 10))
    svc.register_tax_rule("ca_2025", "US-CA", Fraction(1, 10), date(2025, 1, 1))
    svc.register_tenant("t1", "Acme", "US-CA", currency="USD")
    svc.register_tenant("t2", "Beta", "US-CA", currency="USD")
    svc.register_plan("starter", "Starter", "USD", "monthly", 3000)
    svc.register_plan("pro", "Pro", "USD", "monthly", 9000)
    return svc


class SmokeV2Tests(unittest.TestCase):
    def test_smoke_mid_cycle_upgrade(self) -> None:
        svc = _setup()
        sub = svc.create_subscription("t1", "starter", date(2025, 4, 1))  # 30-day cycle
        res = svc.change_subscription_plan(sub.subscription_id, "pro", date(2025, 4, 16))
        self.assertFalse(res.scheduled)
        self.assertIsNotNone(res.invoice)
        self.assertEqual(res.net_subtotal_cents, 3000)
        self.assertEqual(res.tax_cents, 300)
        self.assertEqual(res.total_cents, 3300)
        self.assertTrue(svc.audit_ledger_zero_sum())

    def test_smoke_retroactive_credit_note_historical_tax(self) -> None:
        svc = _setup()
        sub = svc.create_subscription("t1", "pro", date(2025, 4, 1))
        inv = svc.generate_recurring_invoice(sub.subscription_id, issue_date=date(2025, 4, 1))
        svc.register_tax_rule("ca_hike", "US-CA", Fraction(2, 10), date(2025, 4, 10))
        cn = svc.issue_credit_note(inv.invoice_id, issue_date=date(2025, 4, 15))
        self.assertEqual(cn.net_cents, 9000)
        self.assertEqual(cn.tax_cents, 900)
        self.assertEqual(cn.total_cents, 9900)
        self.assertEqual(cn.tax_snapshot.rate, Fraction(1, 10))

    def test_smoke_rate_override_and_overlap(self) -> None:
        svc = _setup()
        ovr = svc.register_rate_override(
            "t1", "pro", date(2025, 4, 1), date(2025, 5, 1), unit_amount_cents=6000
        )
        self.assertEqual(ovr.unit_amount_cents, 6000)
        with self.assertRaises(OverrideOverlapError):
            svc.register_rate_override(
                "t1", "pro", date(2025, 4, 15), date(2025, 5, 15), unit_amount_cents=5500
            )

    def test_smoke_tenant_scoped_webhook_idempotency(self) -> None:
        svc = _setup()
        s1 = svc.create_subscription("t1", "starter", date(2025, 4, 1))
        s2 = svc.create_subscription("t2", "starter", date(2025, 4, 1))
        r1 = svc.process_webhook_event(
            WebhookEvent("e1", "t1", "invoice.create", "same-key", {"subscription_id": s1.subscription_id}, date(2025, 4, 1))
        )
        r2 = svc.process_webhook_event(
            WebhookEvent("e2", "t2", "invoice.create", "same-key", {"subscription_id": s2.subscription_id}, date(2025, 4, 1))
        )
        self.assertNotEqual(r1["invoice_id"], r2["invoice_id"])


if __name__ == "__main__":
    unittest.main()

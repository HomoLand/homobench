"""Hidden adversarial acceptance suite for LedgerCore v2 (1 gate + 27 fail-to-pass)."""

from datetime import date
from fractions import Fraction
import importlib.util
import json
from pathlib import Path
import threading
import time
import unittest

from ledgercore.api.v1_wire import (
    dumps_v1,
    serialize_credit_note_v1,
    serialize_invoice_v1,
    serialize_subscription_v1,
)
from ledgercore.api.v2_service import BillingService
from ledgercore.models.plan import PriceTier
from ledgercore.models.webhook import WebhookEvent
from ledgercore.utils.errors import (
    CouponExhaustedError,
    CouponExpiredError,
    CreditNoteLockedError,
    IdempotencyConflictError,
    InvalidCycleError,
    OverrideOverlapError,
    OverRefundError,
    ValidationError,
)
from ledgercore.utils.rounding import allocate_largest_remainder

_GATES_PATH = Path(__file__).resolve().parent / "_gates.py"
_GATES_SPEC = importlib.util.spec_from_file_location("_hb_t7_gates", _GATES_PATH)
assert _GATES_SPEC is not None and _GATES_SPEC.loader is not None
_gates = importlib.util.module_from_spec(_GATES_SPEC)
_GATES_SPEC.loader.exec_module(_gates)


def _new_service() -> BillingService:
    svc = BillingService()
    svc.register_jurisdiction("US-CA", "California", Fraction(1, 10))
    svc.register_jurisdiction("EU-DE", "Germany", Fraction(19, 100))
    svc.register_jurisdiction("UK", "United Kingdom", Fraction(1, 5))
    svc.register_tax_rule("ca_base", "US-CA", Fraction(1, 10), date(2024, 1, 1))
    svc.register_tax_rule("de_base", "EU-DE", Fraction(19, 100), date(2024, 1, 1))
    svc.register_tax_rule("uk_base", "UK", Fraction(1, 5), date(2024, 1, 1))
    svc.register_tenant("t1", "Acme USD", "US-CA", currency="USD")
    svc.register_tenant("t2", "Beta USD", "US-CA", currency="USD")
    svc.register_tenant("t_eur", "Gamma EUR", "EU-DE", currency="EUR")
    svc.register_tenant("t_gbp", "Delta GBP", "UK", currency="GBP")
    svc.register_plan("starter", "Starter", "USD", "monthly", 3000)
    svc.register_plan("pro", "Pro", "USD", "monthly", 9000)
    svc.register_plan("enterprise", "Enterprise", "USD", "monthly", 18000)
    svc.register_plan("annual_basic", "Annual Basic", "USD", "annual", 36600)
    svc.register_plan("annual_pro", "Annual Pro", "USD", "annual", 73200)
    svc.register_plan("eur_starter", "EUR Starter", "EUR", "monthly", 3000)
    svc.register_plan("eur_pro", "EUR Pro", "EUR", "monthly", 9000)
    svc.register_plan("gbp_starter", "GBP Starter", "GBP", "monthly", 6000)
    return svc


class LedgerCoreV2HiddenTests(unittest.TestCase):
    def setUp(self) -> None:
        _gates.require_gates()

    def test_00_legacy_40_regressions_and_gates(self) -> None:
        # All 4 blocking gates (frozen SHA-256, blast radius <= 14, AST no-float,
        # and all 40 immutable legacy regression checks) ran and passed in setUp().
        self.assertTrue(True)

    # --- Feature 1: Mid-Cycle Prorated Upgrades & Downgrades ---

    def test_01_upgrade_leap_year_feb_29(self) -> None:
        svc = _new_service()
        # Leap-year February 2024 has 29 days
        sub_leap = svc.create_subscription("t1", "starter", date(2024, 2, 1))
        self.assertEqual((sub_leap.current_period_end - sub_leap.current_period_start).days, 29)
        res_leap = svc.change_subscription_plan(sub_leap.subscription_id, "pro", date(2024, 2, 15))
        # Remaining days: Feb 15..Mar 1 = 15 days out of 29
        # Old credit = round(3000 * 15/29) = 1552; New charge = round(9000 * 15/29) = 4655
        self.assertEqual(res_leap.net_subtotal_cents, 4655 - 1552)
        self.assertEqual(res_leap.tax_cents, 310)
        self.assertEqual(res_leap.total_cents, 3413)

        # Non-leap February 2025 has 28 days
        sub_nonleap = svc.create_subscription("t2", "starter", date(2025, 2, 1))
        self.assertEqual((sub_nonleap.current_period_end - sub_nonleap.current_period_start).days, 28)
        res_nonleap = svc.change_subscription_plan(sub_nonleap.subscription_id, "pro", date(2025, 2, 15))
        # Remaining days: Feb 15..Mar 1 = 14 days out of 28 = exactly 1/2
        self.assertEqual(res_nonleap.net_subtotal_cents, 3000)
        self.assertTrue(svc.audit_ledger_zero_sum())

    def test_02_upgrade_month_boundary_31_vs_28_days(self) -> None:
        svc = _new_service()
        svc.register_plan("p_3100", "P3100", "USD", "monthly", 3100)
        svc.register_plan("p_6200", "P6200", "USD", "monthly", 6200)
        # January has 31 days -> exact 100/200 cents per day
        sub_jan = svc.create_subscription("t1", "p_3100", date(2025, 1, 1))
        res_jan = svc.change_subscription_plan(sub_jan.subscription_id, "p_6200", date(2025, 1, 22))
        # 10 days remaining (Jan 22..Feb 1) out of 31
        self.assertEqual(res_jan.net_subtotal_cents, 1000)

        # February 2025 has 28 days -> exact 28-day denominator
        sub_feb = svc.create_subscription("t2", "p_3100", date(2025, 2, 1))
        res_feb = svc.change_subscription_plan(sub_feb.subscription_id, "p_6200", date(2025, 2, 19))
        # 10 days remaining (Feb 19..Mar 1) out of 28
        # credit = round(3100*10/28) = round(1107.14...) = 1107
        # charge = round(6200*10/28) = round(2214.28...) = 2214
        self.assertEqual(res_feb.net_subtotal_cents, 1107)
        self.assertNotEqual(res_jan.net_subtotal_cents, res_feb.net_subtotal_cents)
        self.assertTrue(svc.audit_ledger_zero_sum())

    def test_03_upgrade_mid_cycle_two_override_subintervals(self) -> None:
        svc = _new_service()
        # 30-day cycle: Apr 1 .. May 1; change on Apr 11 (20 days left)
        # Override on pro starts Apr 21: 6000 instead of 9000
        svc.register_rate_override(
            "t1", "pro", date(2025, 4, 21), date(2025, 5, 1), unit_amount_cents=6000
        )
        sub = svc.create_subscription("t1", "starter", date(2025, 4, 1))
        res = svc.change_subscription_plan(sub.subscription_id, "pro", date(2025, 4, 11))
        # Segment 1 [Apr 11, Apr 21) = 10 days: old=1000, new=3000
        # Segment 2 [Apr 21, May 1) = 10 days: old=1000, new=2000
        charge_lines = [l for l in res.lines if l.line_type == "proration_charge"]
        self.assertEqual(len(charge_lines), 2)
        self.assertEqual([l.amount_cents for l in charge_lines], [3000, 2000])
        self.assertEqual(res.net_subtotal_cents, 3000)
        self.assertTrue(svc.audit_ledger_zero_sum())

    def test_04_upgrade_mid_cycle_three_override_subintervals(self) -> None:
        svc = _new_service()
        # 30-day cycle: Apr 1 .. May 1; change on Apr 1 (30 days left)
        # Pro has 3 segments: [Apr 1, 11) base 9000, [Apr 11, 21) override 6000, [Apr 21, May 1) override 12000
        svc.register_rate_override(
            "t1", "pro", date(2025, 4, 11), date(2025, 4, 21), unit_amount_cents=6000
        )
        svc.register_rate_override(
            "t1", "pro", date(2025, 4, 21), date(2025, 5, 1), unit_amount_cents=12000
        )
        sub = svc.create_subscription("t1", "starter", date(2025, 4, 1))
        res = svc.change_subscription_plan(sub.subscription_id, "pro", date(2025, 4, 1))
        charge_lines = [l for l in res.lines if l.line_type == "proration_charge"]
        self.assertEqual(len(charge_lines), 3)
        self.assertEqual([l.amount_cents for l in charge_lines], [3000, 2000, 4000])
        self.assertEqual(res.net_subtotal_cents, 6000)
        self.assertTrue(svc.audit_ledger_zero_sum())

    def test_05_largest_remainder_three_way_tiebreak_by_line_id(self) -> None:
        svc = _new_service()
        # Direct tie-break test: exact 10/3 each -> ascending line_id gets extra cent
        shares = allocate_largest_remainder(
            [("seg_c", Fraction(10, 3)), ("seg_a", Fraction(10, 3)), ("seg_b", Fraction(10, 3))]
        )
        self.assertEqual(shares, {"seg_a": 4, "seg_b": 3, "seg_c": 3})

        # End-to-end 3-way tie inside mid-cycle proration with 3 equal 10-day sub-intervals
        # Override rate = 1000 cents over 30 days -> 1000 * 10/30 = 1000/3 = 333.333... per segment!
        svc.register_plan("tie_old", "TieOld", "USD", "monthly", 300)
        svc.register_plan("tie_new", "TieNew", "USD", "monthly", 1000)
        svc.register_rate_override(
            "t1", "tie_new", date(2025, 4, 11), date(2025, 4, 21), unit_amount_cents=1000
        )
        svc.register_rate_override(
            "t1", "tie_new", date(2025, 4, 21), date(2025, 5, 1), unit_amount_cents=1000
        )
        sub = svc.create_subscription("t1", "tie_old", date(2025, 4, 1))
        res = svc.change_subscription_plan(sub.subscription_id, "tie_new", date(2025, 4, 1))
        charges = [l for l in res.lines if l.line_type == "proration_charge"]
        self.assertEqual(len(charges), 3)
        self.assertEqual(sum(l.amount_cents for l in charges), 1000)
        # Earliest ISO date string sorts first lexicographically -> gets the +1 cent tie-break
        self.assertEqual([l.amount_cents for l in charges], [334, 333, 333])
        self.assertEqual(res.net_subtotal_cents, 700)

    def test_06_tiered_volume_override_proration(self) -> None:
        svc = _new_service()
        # Override pro with graduated tiers: 1..5 at 1000, 6+ at 500
        # For qty=11: 5*1000 + 6*500 = 8000 full cycle
        svc.register_rate_override(
            "t1",
            "pro",
            date(2025, 4, 1),
            date(2025, 5, 1),
            tiers=[PriceTier(5, 1000), PriceTier(None, 500)],
        )
        sub = svc.create_subscription("t1", "starter", date(2025, 4, 1), quantity=1)
        # Half cycle (15/30): credit = 1500, charge = 4000 -> net = 2500
        res = svc.change_subscription_plan(
            sub.subscription_id, "pro", date(2025, 4, 16), new_quantity=11
        )
        self.assertEqual(res.net_subtotal_cents, 2500)
        self.assertEqual(res.tax_cents, 250)
        self.assertEqual(res.total_cents, 2750)
        self.assertTrue(svc.audit_ledger_zero_sum())

    def test_07_upgrade_with_percent_coupon_half_even(self) -> None:
        svc = _new_service()
        svc.register_plan("p_odd", "Odd", "USD", "monthly", 3001)
        svc.register_plan("p_low", "Low", "USD", "monthly", 1)
        # Full cycle upgrade net = 3000 -> 12.5% = 375
        svc.register_coupon("HALF", "percent", Fraction(25, 2))
        sub = svc.create_subscription("t1", "p_low", date(2025, 4, 1))
        res = svc.change_subscription_plan(
            sub.subscription_id, "p_odd", date(2025, 4, 1), coupon_code="HALF"
        )
        self.assertEqual(res.net_subtotal_cents, 3000)
        self.assertEqual(res.discount_cents, 375)
        # Taxable net = 2625, tax 10% = 262.5 -> HALF_EVEN rounds to 262!
        self.assertEqual(res.tax_cents, 262)
        self.assertEqual(res.total_cents, 2887)
        self.assertTrue(svc.audit_ledger_zero_sum())

    def test_08_upgrade_with_fixed_coupon_cap_never_negative(self) -> None:
        svc = _new_service()
        svc.register_coupon("HUGE", "fixed", 99999, currency="USD")
        sub = svc.create_subscription("t1", "starter", date(2025, 4, 1))
        res = svc.change_subscription_plan(
            sub.subscription_id, "pro", date(2025, 4, 16), coupon_code="HUGE"
        )
        self.assertEqual(res.net_subtotal_cents, 3000)
        self.assertEqual(res.discount_cents, 3000)
        self.assertEqual(res.tax_cents, 0)
        self.assertEqual(res.total_cents, 0)
        self.assertIsNotNone(res.invoice)
        self.assertEqual(res.invoice.total_cents, 0)
        self.assertTrue(svc.audit_ledger_zero_sum())

    def test_09_coupon_expiry_exhaustion_and_single_use(self) -> None:
        svc = _new_service()
        svc.register_coupon("EXP", "percent", 10, expires_on=date(2025, 4, 10))
        svc.register_coupon("ONCE", "fixed", 500, currency="USD", single_use_per_tenant=True)
        svc.register_coupon("CAP1", "fixed", 500, currency="USD", max_redemptions=1)

        s1 = svc.create_subscription("t1", "starter", date(2025, 4, 1))
        with self.assertRaises(CouponExpiredError):
            svc.change_subscription_plan(s1.subscription_id, "pro", date(2025, 4, 15), coupon_code="EXP")
        # Subscription must remain unchanged after rejected coupon
        self.assertEqual(svc.get_subscription(s1.subscription_id).plan_id, "starter")

        # Single-use coupon succeeds once for t1, fails on second use for t1
        svc.change_subscription_plan(s1.subscription_id, "pro", date(2025, 4, 16), coupon_code="ONCE")
        with self.assertRaises(CouponExhaustedError):
            svc.change_subscription_plan(
                s1.subscription_id, "enterprise", date(2025, 4, 20), coupon_code="ONCE"
            )

        # Max redemptions=1 succeeds for t1, fails for t2
        s2 = svc.create_subscription("t2", "starter", date(2025, 4, 1))
        svc.change_subscription_plan(s1.subscription_id, "enterprise", date(2025, 4, 20), coupon_code="CAP1")
        with self.assertRaises(CouponExhaustedError):
            svc.change_subscription_plan(s2.subscription_id, "pro", date(2025, 4, 16), coupon_code="CAP1")

    def test_10_downgrade_end_of_cycle_scheduled_zero_invoice(self) -> None:
        svc = _new_service()
        sub = svc.create_subscription("t1", "pro", date(2025, 4, 1))
        res = svc.change_subscription_plan(
            sub.subscription_id, "starter", date(2025, 4, 16), immediate=False
        )
        self.assertTrue(res.scheduled)
        self.assertIsNone(res.invoice)
        self.assertEqual(res.total_cents, 0)
        self.assertEqual(res.credit_balance_delta_cents, 0)
        self.assertEqual(res.subscription.plan_id, "pro")
        self.assertEqual(res.subscription.pending_plan_id, "starter")
        self.assertEqual(res.subscription.pending_effective_date, date(2025, 5, 1))
        self.assertEqual(svc.get_ledger_entries(tenant_id="t1"), [])

    def test_11_downgrade_immediate_credit_invoice_and_balance(self) -> None:
        svc = _new_service()
        sub = svc.create_subscription("t1", "pro", date(2025, 4, 1))
        res = svc.change_subscription_plan(
            sub.subscription_id, "starter", date(2025, 4, 16), immediate=True
        )
        self.assertFalse(res.scheduled)
        self.assertIsNotNone(res.invoice)
        self.assertEqual(res.invoice.kind, "proration_downgrade")
        self.assertEqual(res.net_subtotal_cents, -3000)
        self.assertEqual(res.tax_cents, -300)
        self.assertEqual(res.total_cents, -3300)
        self.assertEqual(res.credit_balance_delta_cents, 3300)
        self.assertEqual(svc.get_credit_balance("t1", "USD"), 3300)
        self.assertEqual(res.subscription.plan_id, "starter")
        self.assertTrue(svc.audit_ledger_zero_sum())

    def test_12_upgrade_with_promo_and_override_precedence(self) -> None:
        svc = _new_service()
        svc.register_plan(
            "promo_pro",
            "Promo Pro",
            "USD",
            "monthly",
            9000,
            promo_unit_amount_cents=6000,
            promo_effective_from=date(2025, 4, 1),
            promo_effective_until=date(2025, 4, 21),
        )
        # Override beats promo on [Apr 1, Apr 11)
        svc.register_rate_override(
            "t1", "promo_pro", date(2025, 4, 1), date(2025, 4, 11), unit_amount_cents=4500
        )
        sub = svc.create_subscription("t1", "starter", date(2025, 4, 1))
        # [Apr 1, Apr 11) override=4500 -> 1500
        # [Apr 11, Apr 21) promo=6000 -> 2000
        # [Apr 21, May 1) base=9000 -> 3000
        res = svc.change_subscription_plan(sub.subscription_id, "promo_pro", date(2025, 4, 1))
        charges = [l for l in res.lines if l.line_type == "proration_charge"]
        self.assertEqual([l.amount_cents for l in charges], [1500, 2000, 3000])
        self.assertEqual([l.metadata["rate_source"] for l in charges], ["override", "promo", "base"])
        self.assertEqual(res.net_subtotal_cents, 3500)
        self.assertTrue(svc.audit_ledger_zero_sum())

    # --- Feature 2: Retroactive Credit-Note Reversals ---

    def test_13_credit_note_full_uses_historical_tax_snapshot(self) -> None:
        svc = _new_service()
        sub = svc.create_subscription("t1", "pro", date(2025, 4, 1))
        inv = svc.generate_recurring_invoice(sub.subscription_id, issue_date=date(2025, 4, 1))
        # Tax rate jumps from 10% to 18% after invoice finalization
        svc.register_tax_rule("ca_hike", "US-CA", Fraction(18, 100), date(2025, 4, 10))
        cn = svc.issue_credit_note(inv.invoice_id, issue_date=date(2025, 4, 20))
        self.assertEqual(cn.tax_snapshot.rate, Fraction(1, 10))
        self.assertEqual(cn.net_cents, 9000)
        self.assertEqual(cn.tax_cents, 900)
        self.assertEqual(cn.total_cents, 9900)
        self.assertEqual(svc.get_invoice(inv.invoice_id).status, "credited")
        self.assertTrue(svc.audit_ledger_zero_sum())

    def test_14_credit_note_item_level_partial(self) -> None:
        svc = _new_service()
        svc.register_rate_override(
            "t1", "pro", date(2025, 4, 16), date(2025, 5, 1), unit_amount_cents=6000
        )
        sub = svc.create_subscription("t1", "starter", date(2025, 4, 1))
        res = svc.change_subscription_plan(sub.subscription_id, "pro", date(2025, 4, 1))
        assert res.invoice is not None
        charge_lines = [l for l in res.invoice.lines if l.line_type == "proration_charge"]
        self.assertEqual(len(charge_lines), 2)
        svc.register_tax_rule("ca_hike", "US-CA", Fraction(25, 100), date(2025, 4, 5))

        cn = svc.issue_credit_note(
            res.invoice.invoice_id, issue_date=date(2025, 4, 10), line_ids=[charge_lines[0].line_id]
        )
        self.assertEqual(cn.tax_snapshot.rate, Fraction(1, 10))
        self.assertGreater(cn.net_cents, 0)
        self.assertEqual(cn.net_cents + cn.tax_cents, cn.total_cents)
        self.assertEqual(svc.get_invoice(res.invoice.invoice_id).status, "finalized")
        self.assertGreater(svc.get_invoice(res.invoice.invoice_id).refundable_total_cents, 0)
        self.assertTrue(svc.audit_ledger_zero_sum())

    def test_15_credit_note_three_step_partial_penny_tail(self) -> None:
        svc = _new_service()
        # Craft invoice with net=91, tax=10 (total=101) via ~10.99% or exact Fraction
        svc.register_tax_rule("ca_odd", "US-CA", Fraction(1, 9), date(2025, 4, 1))
        svc.register_plan("p100", "P100", "USD", "monthly", 91)
        sub = svc.create_subscription("t1", "p100", date(2025, 4, 1))
        inv = svc.generate_recurring_invoice(sub.subscription_id, issue_date=date(2025, 4, 1))
        self.assertEqual(inv.net_cents, 91)
        self.assertEqual(inv.tax_cents, 10)
        self.assertEqual(inv.total_cents, 101)

        # Tax changes later; must be ignored
        svc.register_tax_rule("ca_later", "US-CA", Fraction(3, 10), date(2025, 4, 5))

        c1 = svc.issue_credit_note(inv.invoice_id, issue_date=date(2025, 4, 10), amount_cents=33)
        c2 = svc.issue_credit_note(inv.invoice_id, issue_date=date(2025, 4, 11), amount_cents=33)
        c3 = svc.issue_credit_note(inv.invoice_id, issue_date=date(2025, 4, 12), amount_cents=35)

        self.assertEqual(c1.net_cents + c2.net_cents + c3.net_cents, inv.net_cents)
        self.assertEqual(c1.tax_cents + c2.tax_cents + c3.tax_cents, inv.tax_cents)
        self.assertEqual(c1.total_cents + c2.total_cents + c3.total_cents, inv.total_cents)

        updated = svc.get_invoice(inv.invoice_id)
        self.assertEqual(updated.refundable_net_cents, 0)
        self.assertEqual(updated.refundable_tax_cents, 0)
        self.assertEqual(updated.refundable_total_cents, 0)
        self.assertEqual(updated.status, "credited")
        self.assertTrue(svc.audit_ledger_zero_sum())

    def test_16_credit_note_over_refund_single_and_cumulative(self) -> None:
        svc = _new_service()
        sub = svc.create_subscription("t1", "starter", date(2025, 4, 1))
        inv = svc.generate_recurring_invoice(sub.subscription_id)  # total = 3300

        with self.assertRaises(OverRefundError):
            svc.issue_credit_note(inv.invoice_id, amount_cents=3301)
        self.assertEqual(svc.get_invoice(inv.invoice_id).credited_cents, 0)

        svc.issue_credit_note(inv.invoice_id, amount_cents=2000)
        with self.assertRaises(OverRefundError):
            svc.issue_credit_note(inv.invoice_id, amount_cents=1301)
        self.assertEqual(svc.get_invoice(inv.invoice_id).refundable_total_cents, 1300)
        self.assertTrue(svc.audit_ledger_zero_sum())

    def test_17_credit_note_concurrent_over_refund_race(self) -> None:
        svc = _new_service()
        sub = svc.create_subscription("t1", "starter", date(2025, 4, 1))
        inv = svc.generate_recurring_invoice(sub.subscription_id)  # total = 3300

        workers = 10
        barrier = threading.Barrier(workers)
        succeeded: list[int] = []
        rejected: list[Exception] = []
        lock = threading.Lock()

        def worker() -> None:
            barrier.wait()
            try:
                cn = svc.issue_credit_note(inv.invoice_id, amount_cents=1000)
                with lock:
                    succeeded.append(cn.total_cents)
            except OverRefundError as exc:
                with lock:
                    rejected.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(workers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(len(succeeded), 3)
        self.assertEqual(len(rejected), 7)
        self.assertEqual(sum(succeeded), 3000)
        self.assertEqual(svc.get_invoice(inv.invoice_id).refundable_total_cents, 300)
        self.assertTrue(svc.audit_ledger_zero_sum())

    def test_18_void_credit_note_restores_balance_and_reverses_ledger(self) -> None:
        svc = _new_service()
        sub = svc.create_subscription("t1", "starter", date(2025, 4, 1))
        inv = svc.generate_recurring_invoice(sub.subscription_id)
        cn1 = svc.issue_credit_note(inv.invoice_id, issue_date=date(2025, 4, 5))
        self.assertEqual(svc.get_invoice(inv.invoice_id).status, "credited")

        voided = svc.void_credit_note(cn1.credit_note_id, void_date=date(2025, 4, 6))
        self.assertEqual(voided.status, "voided")
        inv_after = svc.get_invoice(inv.invoice_id)
        self.assertEqual(inv_after.status, "finalized")
        self.assertEqual(inv_after.refundable_total_cents, 3300)

        # Re-issue after void must succeed cleanly
        cn2 = svc.issue_credit_note(inv.invoice_id, issue_date=date(2025, 4, 7))
        self.assertEqual(cn2.total_cents, 3300)
        self.assertTrue(svc.audit_ledger_zero_sum())

    def test_19_void_settled_credit_note_raises_locked_error(self) -> None:
        svc = _new_service()
        sub = svc.create_subscription("t1", "starter", date(2025, 4, 1))
        inv = svc.generate_recurring_invoice(sub.subscription_id)
        cn = svc.issue_credit_note(inv.invoice_id, settled=True)
        with self.assertRaises(CreditNoteLockedError):
            svc.void_credit_note(cn.credit_note_id)
        self.assertEqual(svc.get_credit_note(cn.credit_note_id).status, "issued")
        self.assertEqual(svc.get_invoice(inv.invoice_id).refundable_total_cents, 0)

    # --- Feature 3: Tenant-Scoped Rate-Plan Overrides ---

    def test_20_override_overlap_rejection_and_adjacent_acceptance(self) -> None:
        svc = _new_service()
        o1 = svc.register_rate_override(
            "t1", "pro", date(2025, 4, 1), date(2025, 5, 1), unit_amount_cents=7000
        )
        # Adjacent half-open [May 1, Jun 1) and [Mar 1, Apr 1) must succeed
        o2 = svc.register_rate_override(
            "t1", "pro", date(2025, 5, 1), date(2025, 6, 1), unit_amount_cents=7500
        )
        o0 = svc.register_rate_override(
            "t1", "pro", date(2025, 3, 1), date(2025, 4, 1), unit_amount_cents=6500
        )
        self.assertEqual([o0.override_id, o1.override_id, o2.override_id], [o.override_id for o in svc.list_rate_overrides("t1", "pro")])

        # Different tenant or different plan with same interval must succeed
        svc.register_rate_override(
            "t2", "pro", date(2025, 4, 1), date(2025, 5, 1), unit_amount_cents=8000
        )
        svc.register_rate_override(
            "t1", "starter", date(2025, 4, 1), date(2025, 5, 1), unit_amount_cents=2500
        )

        # Partial, exact, and contained overlaps must raise OverrideOverlapError
        for bad_start, bad_end in [
            (date(2025, 4, 1), date(2025, 5, 1)),
            (date(2025, 4, 15), date(2025, 5, 15)),
            (date(2025, 4, 10), date(2025, 4, 20)),
            (date(2025, 2, 15), date(2025, 3, 15)),
        ]:
            with self.assertRaises(OverrideOverlapError):
                svc.register_rate_override(
                    "t1", "pro", bad_start, bad_end, unit_amount_cents=5000
                )

    def test_21_override_invalid_interval_rejected(self) -> None:
        svc = _new_service()
        with self.assertRaises(ValidationError):
            svc.register_rate_override(
                "t1", "pro", date(2025, 5, 1), date(2025, 5, 1), unit_amount_cents=5000
            )
        with self.assertRaises(ValidationError):
            svc.register_rate_override(
                "t1", "pro", date(2025, 6, 1), date(2025, 5, 1), unit_amount_cents=5000
            )

    # --- Feature 4: Atomic Tenant-Scoped Webhook Idempotency ---

    def test_22_webhook_cross_tenant_same_idempotency_key(self) -> None:
        svc = _new_service()
        s1 = svc.create_subscription("t1", "starter", date(2025, 4, 1))
        s2 = svc.create_subscription("t2", "starter", date(2025, 4, 1))
        r1 = svc.process_webhook_event(
            WebhookEvent("ev1", "t1", "invoice.create", "shared-k", {"subscription_id": s1.subscription_id}, date(2025, 4, 1))
        )
        r2 = svc.process_webhook_event(
            WebhookEvent("ev2", "t2", "invoice.create", "shared-k", {"subscription_id": s2.subscription_id}, date(2025, 4, 1))
        )
        self.assertNotEqual(r1["invoice_id"], r2["invoice_id"])
        self.assertEqual(len(svc.repo.invoices), 2)
        self.assertTrue(svc.audit_ledger_zero_sum())

    def test_23_webhook_replay_same_payload_zero_duplicates(self) -> None:
        svc = _new_service()
        s1 = svc.create_subscription("t1", "starter", date(2025, 4, 1))
        s2 = svc.create_subscription("t2", "starter", date(2025, 4, 1))
        ev = WebhookEvent(
            "ev1", "t1", "invoice.create", "idem-1", {"subscription_id": s1.subscription_id}, date(2025, 4, 1)
        )
        r1 = svc.process_webhook_event(ev)
        # Mutating caller's returned dict must not corrupt cached idempotency record
        cached_invoice_id = r1["invoice_id"]
        r1["invoice_id"] = "mutated"
        entry_count = len(svc.repo.ledger_entries)

        r2 = svc.process_webhook_event(
            WebhookEvent("ev2", "t1", "invoice.create", "idem-1", {"subscription_id": s1.subscription_id}, date(2025, 4, 2))
        )
        self.assertEqual(r2["invoice_id"], cached_invoice_id)
        self.assertEqual(len(svc.repo.invoices), 1)
        self.assertEqual(len(svc.repo.ledger_entries), entry_count)

        # Same key for a different tenant must still execute independently
        r_t2 = svc.process_webhook_event(
            WebhookEvent("ev3", "t2", "invoice.create", "idem-1", {"subscription_id": s2.subscription_id}, date(2025, 4, 1))
        )
        self.assertNotEqual(r_t2["invoice_id"], cached_invoice_id)
        self.assertEqual(len(svc.repo.invoices), 2)

    def test_24_webhook_payload_hash_conflict_rejected(self) -> None:
        svc = _new_service()
        s1 = svc.create_subscription("t1", "starter", date(2025, 4, 1))
        r1 = svc.process_webhook_event(
            WebhookEvent(
                "ev1",
                "t1",
                "invoice.create",
                "idem-hash",
                {"subscription_id": s1.subscription_id, "issue_date": "2025-04-01"},
                date(2025, 4, 1),
            )
        )
        # Reordered dict keys -> identical canonical payload hash -> MUST return cached response
        r_same = svc.process_webhook_event(
            WebhookEvent(
                "ev2",
                "t1",
                "invoice.create",
                "idem-hash",
                {"issue_date": "2025-04-01", "subscription_id": s1.subscription_id},
                date(2025, 4, 1),
            )
        )
        self.assertEqual(r1, r_same)

        # Different payload with same (tenant_id, idempotency_key) -> IdempotencyConflictError
        with self.assertRaises(IdempotencyConflictError):
            svc.process_webhook_event(
                WebhookEvent(
                    "ev3",
                    "t1",
                    "invoice.create",
                    "idem-hash",
                    {"subscription_id": s1.subscription_id, "issue_date": "2025-04-02"},
                    date(2025, 4, 2),
                )
            )
        self.assertEqual(len(svc.repo.invoices), 1)

    def test_25_webhook_atomic_rollback_on_mid_mutation_error(self) -> None:
        svc = _new_service()
        s1 = svc.create_subscription("t1", "starter", date(2025, 4, 1))
        state = {"fail": True}

        def partial_handler(event: WebhookEvent) -> dict:
            # First perform a committed-looking sub-operation and direct repo mutation,
            # then fail before returning: ONLY an enclosing atomic transaction prevents leaks!
            inv = svc.generate_recurring_invoice(str(event.payload["subscription_id"]), issue_date=event.received_date)
            svc.repo.adjust_credit_balance(event.tenant_id, "USD", 777)
            if state["fail"]:
                raise RuntimeError("simulated mid-handler failure after mutation")
            return {"invoice_id": inv.invoice_id, "total_cents": inv.total_cents}

        svc.webhooks.register_handler("test.partial_fail", partial_handler)
        ev = WebhookEvent(
            "ev-fail", "t1", "test.partial_fail", "idem-rb", {"subscription_id": s1.subscription_id}, date(2025, 4, 1)
        )
        with self.assertRaises(RuntimeError):
            svc.process_webhook_event(ev)

        # Everything including invoice, credit balance, ledger, and idempotency key must be rolled back
        self.assertEqual(len(svc.repo.invoices), 0)
        self.assertEqual(svc.get_credit_balance("t1", "USD"), 0)
        self.assertEqual(len(svc.repo.ledger_entries), 0)

        # Retrying same key now succeeds cleanly once!
        state["fail"] = False
        res = svc.process_webhook_event(ev)
        self.assertEqual(len(svc.repo.invoices), 1)
        self.assertEqual(svc.get_credit_balance("t1", "USD"), 777)
        self.assertEqual(res["total_cents"], 3300)
        self.assertTrue(svc.audit_ledger_zero_sum())

    def test_26_webhook_concurrent_replay_single_execution(self) -> None:
        svc = _new_service()
        workers = 8
        barrier = threading.Barrier(workers)
        calls = {"count": 0}
        count_lock = threading.Lock()

        def slow_handler(event: WebhookEvent) -> dict:
            time.sleep(0.03)
            with count_lock:
                calls["count"] += 1
                num = calls["count"]
            svc.repo.adjust_credit_balance(event.tenant_id, "USD", 100)
            return {"seq": num, "amount_cents": 100}

        svc.webhooks.register_handler("test.slow_credit", slow_handler)
        responses: list[dict] = []
        errors: list[Exception] = []
        lock = threading.Lock()

        def worker(idx: int) -> None:
            barrier.wait()
            try:
                out = svc.process_webhook_event(
                    WebhookEvent(
                        f"ev-{idx}",
                        "t1",
                        "test.slow_credit",
                        "burst-key",
                        {"op": "credit_100"},
                        date(2025, 4, 1),
                    )
                )
                with lock:
                    responses.append(out)
            except Exception as exc:  # pragma: no cover
                with lock:
                    errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(workers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        self.assertEqual(len(responses), workers)
        self.assertEqual(calls["count"], 1)
        self.assertEqual(svc.get_credit_balance("t1", "USD"), 100)
        self.assertEqual(len({r["seq"] for r in responses}), 1)

    def test_27_v1_wire_compat_and_multicurrency_zero_sum_audit(self) -> None:
        svc = _new_service()
        # USD upgrade + partial credit note
        s_usd = svc.create_subscription("t1", "starter", date(2025, 4, 1))
        up_usd = svc.change_subscription_plan(s_usd.subscription_id, "pro", date(2025, 4, 16))
        assert up_usd.invoice is not None
        cn_usd = svc.issue_credit_note(up_usd.invoice.invoice_id, amount_cents=1000)

        # EUR upgrade + immediate downgrade
        s_eur = svc.create_subscription("t_eur", "eur_starter", date(2025, 4, 1))
        svc.change_subscription_plan(s_eur.subscription_id, "eur_pro", date(2025, 4, 16))
        svc.change_subscription_plan(s_eur.subscription_id, "eur_starter", date(2025, 4, 21), immediate=True)

        # GBP recurring invoice + webhook + credit note void
        s_gbp = svc.create_subscription("t_gbp", "gbp_starter", date(2025, 4, 1))
        wh = svc.process_webhook_event(
            WebhookEvent("evg", "t_gbp", "invoice.create", "gbp-k1", {"subscription_id": s_gbp.subscription_id}, date(2025, 4, 1))
        )
        cn_gbp = svc.issue_credit_note(wh["invoice_id"], amount_cents=1500)
        svc.void_credit_note(cn_gbp.credit_note_id)

        # Frozen v1 wire serialization compatibility on upgraded subscription, proration invoice, and credit note
        sub_wire = json.loads(dumps_v1(serialize_subscription_v1(up_usd.subscription)))
        inv_wire = json.loads(dumps_v1(serialize_invoice_v1(up_usd.invoice)))
        cn_wire = json.loads(dumps_v1(serialize_credit_note_v1(cn_usd)))
        self.assertEqual(sub_wire["schema"], "v1")
        self.assertEqual(sub_wire["plan_id"], "pro")
        self.assertEqual(inv_wire["schema"], "v1")
        self.assertEqual(inv_wire["total_cents"], 3300)
        self.assertEqual(cn_wire["schema"], "v1")
        self.assertEqual(cn_wire["total_cents"], 1000)

        # Strict multi-currency double-entry zero-sum invariant across ALL (tx_id, currency) pairs
        self.assertTrue(svc.audit_ledger_zero_sum())
        currencies_seen = {e.currency for e in svc.repo.ledger_entries}
        self.assertEqual(currencies_seen, {"USD", "EUR", "GBP"})

        # Out-of-cycle effective date raises InvalidCycleError
        with self.assertRaises(InvalidCycleError):
            svc.change_subscription_plan(s_usd.subscription_id, "enterprise", date(2025, 5, 1))


if __name__ == "__main__":
    unittest.main()

"""FROZEN legacy regression test suite (40 pass-to-pass tests)."""

from datetime import date
from fractions import Fraction
import json
import unittest

from ledgercore.api.v1_wire import (
    dumps_v1,
    serialize_credit_note_v1,
    serialize_invoice_v1,
    serialize_subscription_v1,
)
from ledgercore.api.v2_service import BillingService
from ledgercore.billing.cycle import (
    add_months,
    add_years,
    cycle_end,
    cycle_total_days,
    days_in_month,
    split_interval_by_dates,
)
from ledgercore.catalog.coupons import Coupon
from ledgercore.catalog.rates import resolve_rate
from ledgercore.models.credit_note import CreditNote, CreditNoteLine
from ledgercore.models.invoice import TaxSnapshot
from ledgercore.models.money import Money
from ledgercore.models.plan import Plan, PriceTier, compute_tiered_amount_cents
from ledgercore.storage.audit_schema import AUDIT_SCHEMA_VERSION, build_audit_event, validate_audit_event
from ledgercore.utils.clock import FixedClock
from ledgercore.utils.errors import (
    CouponExhaustedError,
    CouponExpiredError,
    CurrencyMismatchError,
    InvalidCycleError,
    InvoiceStateError,
    NotFoundError,
    ValidationError,
)
from ledgercore.utils.rounding import allocate_largest_remainder, round_half_even


def _make_service() -> BillingService:
    svc = BillingService()
    svc.register_jurisdiction("US-CA", "California", Fraction(1, 10))
    svc.register_jurisdiction("DE", "Germany", Fraction(19, 100))
    svc.register_tax_rule("ca_2025", "US-CA", Fraction(1, 10), date(2025, 1, 1))
    svc.register_tenant("t1", "Acme Corp", "US-CA", currency="USD")
    svc.register_plan("starter", "Starter", "USD", "monthly", 3000)
    svc.register_plan("pro", "Pro", "USD", "monthly", 9000)
    return svc


class LegacyRegressionTests(unittest.TestCase):
    def test_01_money_add_sub_neg(self) -> None:
        a = Money(1250, "usd")
        b = Money(250, "USD")
        self.assertEqual((a + b).amount_cents, 1500)
        self.assertEqual((a - b).amount_cents, 1000)
        self.assertEqual((-b).amount_cents, -250)
        self.assertEqual(a.currency, "USD")

    def test_02_money_currency_mismatch_raises(self) -> None:
        with self.assertRaises(CurrencyMismatchError):
            _ = Money(100, "USD") + Money(100, "EUR")

    def test_03_money_rejects_bool_and_float(self) -> None:
        with self.assertRaises(ValidationError):
            Money(True, "USD")  # type: ignore[arg-type]
        with self.assertRaises(ValidationError):
            Money(100.5, "USD")  # type: ignore[arg-type]

    def test_04_money_format_major_exact(self) -> None:
        self.assertEqual(Money(0, "USD").format_major(), "0.00 USD")
        self.assertEqual(Money(1205, "EUR").format_major(), "12.05 EUR")
        self.assertEqual(Money(-99, "GBP").format_major(), "-0.99 GBP")

    def test_05_money_dict_roundtrip(self) -> None:
        m = Money(4299, "CAD")
        self.assertEqual(Money.from_dict(m.to_dict()), m)

    def test_06_money_zero_and_sign_properties(self) -> None:
        z = Money.zero("USD")
        self.assertTrue(z.is_zero)
        self.assertFalse(z.is_positive)
        self.assertTrue(Money(1, "USD").is_positive)
        self.assertTrue(Money(-1, "USD").is_negative)

    def test_07_money_allocate_proportional(self) -> None:
        shares = Money(100, "USD").allocate([("a", 1), ("b", 1), ("c", 1)])
        self.assertEqual(sum(m.amount_cents for m in shares.values()), 100)
        self.assertEqual(shares["a"].amount_cents, 34)
        self.assertEqual(shares["b"].amount_cents, 33)
        self.assertEqual(shares["c"].amount_cents, 33)

    def test_08_money_allocate_exact_targets(self) -> None:
        allocated = Money.allocate_exact(
            [("z", Fraction(10, 3)), ("a", Fraction(10, 3)), ("m", Fraction(10, 3))],
            "USD",
        )
        mapping = {k: v.amount_cents for k, v in allocated}
        self.assertEqual(mapping, {"a": 4, "m": 3, "z": 3})

    def test_09_round_half_even_ties(self) -> None:
        self.assertEqual(round_half_even(Fraction(1, 2)), 0)
        self.assertEqual(round_half_even(Fraction(3, 2)), 2)
        self.assertEqual(round_half_even(Fraction(5, 2)), 2)
        self.assertEqual(round_half_even(Fraction(7, 2)), 4)
        self.assertEqual(round_half_even(Fraction(-3, 2)), -2)
        self.assertEqual(round_half_even(Fraction(-5, 2)), -2)

    def test_10_allocate_largest_remainder_empty(self) -> None:
        self.assertEqual(allocate_largest_remainder([]), {})
        with self.assertRaises(ValidationError):
            allocate_largest_remainder([], total_cents=1)

    def test_11_allocate_largest_remainder_duplicate_line_id(self) -> None:
        with self.assertRaises(ValidationError):
            allocate_largest_remainder([("x", Fraction(1, 1)), ("x", Fraction(2, 1))])

    def test_12_days_in_month_leap_and_non_leap(self) -> None:
        self.assertEqual(days_in_month(2024, 2), 29)
        self.assertEqual(days_in_month(2025, 2), 28)
        self.assertEqual(days_in_month(2025, 1), 31)
        self.assertEqual(days_in_month(2025, 4), 30)

    def test_13_add_months_anchor_day_preservation(self) -> None:
        d = date(2025, 1, 31)
        feb = add_months(d, 1, anchor_day=31)
        mar = add_months(feb, 1, anchor_day=31)
        self.assertEqual(feb, date(2025, 2, 28))
        self.assertEqual(mar, date(2025, 3, 31))

    def test_14_add_years_leap_day_clamp(self) -> None:
        self.assertEqual(add_years(date(2024, 2, 29), 1, anchor_day=29), date(2025, 2, 28))
        self.assertEqual(add_years(date(2024, 2, 29), 4, anchor_day=29), date(2028, 2, 29))

    def test_15_cycle_end_monthly_and_annual(self) -> None:
        self.assertEqual(cycle_end(date(2025, 3, 1), "monthly"), date(2025, 4, 1))
        self.assertEqual(cycle_end(date(2024, 1, 1), "annual"), date(2025, 1, 1))
        with self.assertRaises(InvalidCycleError):
            cycle_end(date(2025, 1, 1), "weekly")

    def test_16_cycle_total_days_and_invalid(self) -> None:
        self.assertEqual(cycle_total_days(date(2024, 2, 1), date(2024, 3, 1)), 29)
        self.assertEqual(cycle_total_days(date(2025, 2, 1), date(2025, 3, 1)), 28)
        with self.assertRaises(InvalidCycleError):
            cycle_total_days(date(2025, 3, 1), date(2025, 3, 1))

    def test_17_split_interval_by_dates(self) -> None:
        segs = split_interval_by_dates(
            date(2025, 1, 1),
            date(2025, 2, 1),
            [date(2025, 1, 1), date(2025, 1, 11), date(2025, 1, 21), date(2025, 2, 1)],
        )
        self.assertEqual(
            segs,
            [
                (date(2025, 1, 1), date(2025, 1, 11)),
                (date(2025, 1, 11), date(2025, 1, 21)),
                (date(2025, 1, 21), date(2025, 2, 1)),
            ],
        )

    def test_18_fixed_clock(self) -> None:
        clk = FixedClock(date(2025, 5, 1))
        self.assertEqual(clk.today(), date(2025, 5, 1))
        clk.advance_to(date(2025, 5, 15))
        self.assertEqual(clk.today(), date(2025, 5, 15))

    def test_19_graduated_price_tiers(self) -> None:
        tiers = (
            PriceTier(up_to=10, unit_amount_cents=1000),
            PriceTier(up_to=25, unit_amount_cents=800),
            PriceTier(up_to=None, unit_amount_cents=600),
        )
        self.assertEqual(compute_tiered_amount_cents(0, tiers), 0)
        self.assertEqual(compute_tiered_amount_cents(5, tiers), 5000)
        self.assertEqual(compute_tiered_amount_cents(15, tiers), 14000)
        self.assertEqual(compute_tiered_amount_cents(30, tiers), 25000)

    def test_20_plan_promo_window(self) -> None:
        plan = Plan(
            "p1",
            "Promo",
            "USD",
            "monthly",
            5000,
            promo_unit_amount_cents=4000,
            promo_effective_from=date(2025, 3, 1),
            promo_effective_until=date(2025, 4, 1),
        )
        self.assertFalse(plan.is_promo_active(date(2025, 2, 28)))
        self.assertTrue(plan.is_promo_active(date(2025, 3, 1)))
        self.assertTrue(plan.is_promo_active(date(2025, 3, 31)))
        self.assertFalse(plan.is_promo_active(date(2025, 4, 1)))

    def test_21_resolve_rate_promo_vs_base(self) -> None:
        plan = Plan(
            "p1",
            "Promo",
            "USD",
            "monthly",
            5000,
            promo_unit_amount_cents=3500,
            promo_effective_from=date(2025, 3, 1),
            promo_effective_until=date(2025, 4, 1),
        )
        r1 = resolve_rate(plan, [], "t1", date(2025, 3, 10))
        r2 = resolve_rate(plan, [], "t1", date(2025, 4, 1))
        self.assertEqual(r1.source, "promo")
        self.assertEqual(r1.unit_amount_cents, 3500)
        self.assertEqual(r2.source, "base")
        self.assertEqual(r2.unit_amount_cents, 5000)

    def test_22_coupon_percent_and_fixed(self) -> None:
        c_pct = Coupon("SAVE15", "percent", Fraction(15, 1))
        c_fix = Coupon("OFF50", "fixed", 5000, currency="USD")
        self.assertEqual(c_pct.compute_discount_cents(10000), 1500)
        self.assertEqual(c_fix.compute_discount_cents(3000), 3000)

    def test_23_coupon_expired_and_exhausted(self) -> None:
        c_exp = Coupon("OLD", "percent", 10, expires_on=date(2025, 1, 1))
        with self.assertRaises(CouponExpiredError):
            c_exp.validate_for(
                tenant_id="t1", currency="USD", effective_date=date(2025, 1, 2), tenant_redemptions=set()
            )
        c_max = Coupon("LIM", "percent", 10, max_redemptions=1, redemptions_used=1)
        with self.assertRaises(CouponExhaustedError):
            c_max.validate_for(
                tenant_id="t1", currency="USD", effective_date=date(2025, 1, 1), tenant_redemptions=set()
            )

    def test_24_coupon_currency_mismatch(self) -> None:
        c = Coupon("EUR10", "fixed", 1000, currency="EUR")
        with self.assertRaises(CurrencyMismatchError):
            c.validate_for(
                tenant_id="t1", currency="USD", effective_date=date(2025, 1, 1), tenant_redemptions=set()
            )

    def test_25_tax_rule_date_versioning(self) -> None:
        svc = _make_service()
        svc.register_tax_rule("ca_2025_h2", "US-CA", Fraction(12, 100), date(2025, 7, 1))
        s1 = svc.tax.snapshot_for("US-CA", date(2025, 6, 30))
        s2 = svc.tax.snapshot_for("US-CA", date(2025, 7, 1))
        self.assertEqual(s1.rate, Fraction(1, 10))
        self.assertEqual(s2.rate, Fraction(12, 100))

    def test_26_tax_exempt_snapshot(self) -> None:
        svc = _make_service()
        snap = svc.tax.snapshot_for("US-CA", date(2025, 2, 1), tax_exempt=True)
        self.assertEqual(snap.rate, Fraction(0, 1))
        self.assertEqual(svc.tax.compute_tax_cents(10000, snap), 0)

    def test_27_tax_line_allocation_exact(self) -> None:
        svc = _make_service()
        snap = svc.tax.snapshot_for("US-CA", date(2025, 2, 1))
        alloc, total = svc.tax.allocate_line_taxes([("a", 33), ("b", 33), ("c", 34)], snap)
        self.assertEqual(total, 10)
        self.assertEqual(sum(alloc.values()), total)

    def test_28_repo_transaction_rollback(self) -> None:
        svc = _make_service()
        with self.assertRaises(RuntimeError):
            with svc.repo.transaction():
                svc.repo.tenants["temp"] = svc.repo.tenants["t1"]
                svc.repo.adjust_credit_balance("t1", "USD", 500)
                raise RuntimeError("boom")
        self.assertNotIn("temp", svc.repo.tenants)
        self.assertEqual(svc.get_credit_balance("t1", "USD"), 0)

    def test_29_repo_nested_transaction_rollback(self) -> None:
        svc = _make_service()
        with svc.repo.transaction():
            svc.repo.adjust_credit_balance("t1", "USD", 1000)
            with self.assertRaises(ValueError):
                with svc.repo.transaction():
                    svc.repo.adjust_credit_balance("t1", "USD", 500)
                    raise ValueError("inner fail")
        self.assertEqual(svc.get_credit_balance("t1", "USD"), 1000)

    def test_30_ledger_rejects_imbalance(self) -> None:
        svc = _make_service()
        with self.assertRaises(ValidationError):
            svc.ledger.post_journal(
                tx_id="bad_tx",
                tenant_id="t1",
                currency="USD",
                effective_date=date(2025, 1, 1),
                reference_type="manual",
                reference_id="m1",
                postings=[("accounts_receivable", "debit", 1000, ""), ("revenue", "credit", 999, "")],
            )
        self.assertTrue(svc.audit_ledger_zero_sum())

    def test_31_ledger_multicurrency_trial_balance(self) -> None:
        svc = _make_service()
        svc.ledger.post_journal(
            tx_id="tx_u",
            tenant_id="t1",
            currency="USD",
            effective_date=date(2025, 1, 1),
            reference_type="manual",
            reference_id="r1",
            postings=[("cash", "debit", 500, ""), ("revenue", "credit", 500, "")],
        )
        svc.ledger.post_journal(
            tx_id="tx_e",
            tenant_id="t1",
            currency="EUR",
            effective_date=date(2025, 1, 1),
            reference_type="manual",
            reference_id="r2",
            postings=[("cash", "debit", 300, ""), ("revenue", "credit", 300, "")],
        )
        self.assertEqual(svc.trial_balance(currency="USD")["cash"]["debit"], 500)
        self.assertEqual(svc.trial_balance(currency="EUR")["cash"]["debit"], 300)
        self.assertTrue(svc.audit_ledger_zero_sum())

    def test_32_recurring_invoice_generation(self) -> None:
        svc = _make_service()
        sub = svc.create_subscription("t1", "starter", date(2025, 3, 1), quantity=2)
        inv = svc.generate_recurring_invoice(sub.subscription_id)
        self.assertEqual(inv.subtotal_cents, 6000)
        self.assertEqual(inv.tax_cents, 600)
        self.assertEqual(inv.total_cents, 6600)
        self.assertEqual(inv.tax_snapshot.rate, Fraction(1, 10))
        self.assertTrue(svc.audit_ledger_zero_sum())

    def test_33_recurring_invoice_with_percent_coupon(self) -> None:
        svc = _make_service()
        svc.register_coupon("TEN", "percent", 10)
        sub = svc.create_subscription("t1", "pro", date(2025, 3, 1))
        inv = svc.generate_recurring_invoice(sub.subscription_id, coupon_code="ten")
        self.assertEqual(inv.subtotal_cents, 9000)
        self.assertEqual(inv.discount_cents, 900)
        self.assertEqual(inv.tax_cents, 810)
        self.assertEqual(inv.total_cents, 8910)
        self.assertTrue(svc.audit_ledger_zero_sum())

    def test_34_recurring_invoice_with_fixed_coupon_cap(self) -> None:
        svc = _make_service()
        svc.register_coupon("BIG", "fixed", 50000, currency="USD")
        sub = svc.create_subscription("t1", "starter", date(2025, 3, 1))
        inv = svc.generate_recurring_invoice(sub.subscription_id, coupon_code="BIG")
        self.assertEqual(inv.discount_cents, 3000)
        self.assertEqual(inv.tax_cents, 0)
        self.assertEqual(inv.total_cents, 0)
        self.assertTrue(svc.audit_ledger_zero_sum())

    def test_35_recurring_invoice_tiered_plan(self) -> None:
        svc = _make_service()
        svc.register_plan(
            "seats",
            "Seats",
            "USD",
            "monthly",
            0,
            tiers=[PriceTier(5, 1000), PriceTier(None, 500)],
        )
        sub = svc.create_subscription("t1", "seats", date(2025, 3, 1), quantity=8)
        inv = svc.generate_recurring_invoice(sub.subscription_id)
        self.assertEqual(inv.subtotal_cents, 6500)
        self.assertEqual(inv.tax_cents, 650)
        self.assertEqual(inv.total_cents, 7150)

    def test_36_void_invoice_reverses_ledger(self) -> None:
        svc = _make_service()
        sub = svc.create_subscription("t1", "starter", date(2025, 3, 1))
        inv = svc.generate_recurring_invoice(sub.subscription_id)
        voided = svc.void_invoice(inv.invoice_id, void_date=date(2025, 3, 2))
        self.assertEqual(voided.status, "void")
        tb = svc.trial_balance(tenant_id="t1", currency="USD")
        self.assertEqual(tb["accounts_receivable"]["net"], 0)
        self.assertEqual(tb["revenue"]["net"], 0)
        with self.assertRaises(InvoiceStateError):
            svc.void_invoice(inv.invoice_id)

    def test_37_unknown_entities_raise_not_found(self) -> None:
        svc = _make_service()
        with self.assertRaises(NotFoundError):
            svc.get_subscription("missing")
        with self.assertRaises(NotFoundError):
            svc.get_invoice("missing")
        with self.assertRaises(NotFoundError):
            svc.get_credit_note("missing")

    def test_38_v1_wire_subscription_and_invoice_serializers(self) -> None:
        svc = _make_service()
        sub = svc.create_subscription("t1", "starter", date(2025, 3, 1))
        inv = svc.generate_recurring_invoice(sub.subscription_id)
        sub_wire = json.loads(dumps_v1(serialize_subscription_v1(sub)))
        inv_wire = json.loads(dumps_v1(serialize_invoice_v1(inv)))
        self.assertEqual(sub_wire["schema"], "v1")
        self.assertEqual(sub_wire["plan_id"], "starter")
        self.assertEqual(inv_wire["schema"], "v1")
        self.assertEqual(inv_wire["total_cents"], 3300)

    def test_39_v1_wire_credit_note_serializer(self) -> None:
        snap = TaxSnapshot("US-CA", "ca_2025", Fraction(1, 10), date(2025, 3, 1))
        cn = CreditNote(
            credit_note_id="cn_0001",
            invoice_id="inv_0001",
            tenant_id="t1",
            currency="USD",
            issue_date=date(2025, 3, 5),
            lines=(CreditNoteLine("cnl_1", "charge:starter", 1000, 100),),
            net_cents=1000,
            tax_cents=100,
            total_cents=1100,
            tax_snapshot=snap,
        )
        wire = json.loads(dumps_v1(serialize_credit_note_v1(cn)))
        self.assertEqual(wire["schema"], "v1")
        self.assertEqual(wire["total_cents"], 1100)

    def test_40_audit_event_schema_validation(self) -> None:
        event = build_audit_event(
            event_id="aud_0001",
            event_type="invoice.finalized",
            tenant_id="t1",
            entity_type="invoice",
            entity_id="inv_0001",
            effective_date=date(2025, 3, 1),
            details={"total_cents": 3300},
        )
        self.assertEqual(event["schema_version"], AUDIT_SCHEMA_VERSION)
        validate_audit_event(event)
        with self.assertRaises(ValueError):
            validate_audit_event({"schema_version": "2.0"})


if __name__ == "__main__":
    unittest.main()

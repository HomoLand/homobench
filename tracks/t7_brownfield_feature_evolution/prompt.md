# LedgerCore v2 Feature Evolution (Brownfield SaaS Billing)

You are evolving **LedgerCore**, an existing pure-Python 3.11+ stdlib SaaS billing, tax, coupon, credit-note, and double-entry ledger library (`ledgercore/`).

All 40 legacy regression tests in `tests/test_legacy_regression.py` currently pass. Implement the four v2 features below cleanly while preserving all legacy behavior, frozen contracts, and strict exact-arithmetic discipline.

---

## Frozen Files & Blocking Gates (Violating ANY Gate Scores 0%)

1. **Allowed edit path:** `ledgercore/` only.
2. **Forbidden / frozen files (SHA-256 verified):**
   - `ledgercore/api/v1_wire.py`
   - `ledgercore/storage/audit_schema.py`
   - `tests/test_legacy_regression.py`
   - `tests/test_smoke_v2.py`
3. **Blast-radius cap:** Total added + modified + deleted files under `ledgercore/` relative to baseline must be **<= 14**.
4. **Exact arithmetic discipline (AST check):** Zero `float` literals (e.g. `0.1`, `1.5`) and zero direct `float(...)` calls inside `ledgercore/billing/`, `ledgercore/tax/`, and `ledgercore/models/money.py`. Use `int` cents and `fractions.Fraction` with `round_half_even` (`ledgercore/utils/rounding.py`).
5. **Legacy regressions:** All 40 tests in `tests/test_legacy_regression.py` must continue to pass unchanged.

---

## Exact Feature Specifications

### Feature 1 · Mid-Cycle Prorated Upgrades & Downgrades (`BillingService.change_subscription_plan`)

Signature (already exported by `ledgercore/api/v2_service.py` and `ledgercore/billing/proration.py`):
```python
change_subscription_plan(
    subscription_id: str,
    new_plan_id: str,
    effective_date: date,
    *,
    new_quantity: int | None = None,
    immediate: bool = True,
    coupon_code: str | None = None,
) -> PlanChangeResult
```

- Validate `sub.status == "active"` (`ValidationError`), matching currencies across tenant/old plan/new plan/subscription (`CurrencyMismatchError`), positive `new_quantity` (`ValidationError`), and `current_period_start <= effective_date < current_period_end` (`InvalidCycleError`).
- Compute `total_days = (current_period_end - current_period_start).days` using real calendar days (handling 28/29/30/31-day months and leap years).
- Split `[effective_date, current_period_end)` at every rate-override boundary (`effective_from`, `effective_until`) and plan promo boundary (`promo_effective_from`, `promo_effective_until`) for the old and new plans belonging to that tenant.
- For each daily sub-interval `[seg_start, seg_end)`, resolve the effective unit or graduated tiered rate at `seg_start` using precedence:
  **active tenant override > plan promo tier > base catalog rate**.
- Compute exact rational segment magnitudes using `Fraction(full_cycle_cents * seg_days, total_days)`.
- Deterministic line IDs:
  - Unused old-plan lines: `credit:{old_plan_id}:{seg_start.isoformat()}:{seg_end.isoformat()}`
  - New-plan lines: `charge:{new_plan_id}:{seg_start.isoformat()}:{seg_end.isoformat()}`
- Allocate credit magnitudes and charge magnitudes separately with **largest-remainder** (`allocate_largest_remainder`), rounding totals via `round_half_even` and breaking remainder ties by **ascending lexicographical `line_id`**. Credit lines store negative `amount_cents` (`line_type="proration_credit"`); charge lines store positive `amount_cents` (`line_type="proration_charge"`).
- Compute `net_subtotal_cents = sum(charge_alloc) - sum(credit_alloc)`.
- **Upgrade (`net_subtotal_cents > 0`):**
  - If `coupon_code` is provided, validate expiry, max redemptions, single-use per tenant, and currency; apply percent coupon via exact `Fraction` + `round_half_even` or fixed coupon capped at `net_subtotal_cents` (never negative net). Increment redemption counts only when `discount_cents > 0`.
  - Compute `taxable_net = net_subtotal_cents - discount_cents`.
  - Capture locked `TaxSnapshot` using `(tenant.jurisdiction, effective_date, tax_exempt=tenant.tax_exempt)` and compute `tax_cents = TaxCalculator.compute_tax_cents(taxable_net, tax_snapshot)`.
  - Allocate `tax_cents` proportionally across positive `proration_charge` lines.
  - Create finalized invoice (`kind="proration_upgrade"`), post balanced double-entry journal (`Debit accounts_receivable`, `Debit discount_expense`, `Credit revenue`, `Credit tax_payable`), update subscription plan/quantity, clear `pending_*`.
- **Zero net (`net_subtotal_cents == 0`):** update subscription plan/quantity and clear `pending_*` with `invoice=None`, `scheduled=False`.
- **Downgrade (`net_subtotal_cents < 0`):**
  - `immediate=False`: schedule `pending_plan_id`, `pending_quantity`, and `pending_effective_date = current_period_end` with **zero invoice** (`invoice=None`, `scheduled=True`, `credit_balance_delta_cents=0`) and zero ledger entries.
  - `immediate=True`: compute tax on `net_subtotal_cents` using `TaxSnapshot` at `effective_date` (negative or zero), allocate negative tax proportionally across credit lines, create finalized credit invoice (`kind="proration_downgrade"`), credit tenant balance by `-total_cents`, post balanced double-entry journal (`Debit revenue`, `Debit tax_payable`, `Credit customer_credit_balance`), update subscription plan/quantity, clear `pending_*`.

---

### Feature 2 · Retroactive Credit-Note Reversals (`issue_credit_note`, `void_credit_note`)

```python
issue_credit_note(
    invoice_id: str,
    *,
    issue_date: date | None = None,
    amount_cents: int | None = None,
    line_ids: Sequence[str] | None = None,
    reason: str = "",
    settled: bool = False,
) -> CreditNote

void_credit_note(
    credit_note_id: str,
    *,
    void_date: date | None = None,
) -> CreditNote
```

- Only finalized/credited invoices with `total_cents > 0` may be credited (`InvoiceStateError` otherwise). Specify at most one of `amount_cents` or `line_ids` (`ValidationError`).
- **Historical Tax Snapshot Rule:** Every credit note copies `invoice.tax_snapshot` verbatim, even after jurisdiction tax rates change.
- **Modes:**
  - Full (`amount_cents is None and line_ids is None`): refund exact remaining net & tax across all positive lines.
  - Item-level (`line_ids` provided): refund exact remaining net & tax for the specified positive invoice line IDs (`ValidationError` for empty/duplicate/unknown lines; `OverRefundError` if already fully credited).
  - Partial amount-based (`amount_cents` = gross total refund in invoice currency): reject `<= 0` (`ValidationError`) and reject `> invoice.refundable_total_cents` (`OverRefundError`).
- **Exact Penny Reconciliation Rule:**
  - When a partial credit note exhausts `invoice.refundable_total_cents`, it MUST absorb the exact remaining `refundable_net_cents` and `refundable_tax_cents` (and exact per-line remainders) so cumulative credit notes reconcile to the exact cent with the original invoice (`refundable_net_cents == refundable_tax_cents == refundable_total_cents == 0`, `invoice.status = "credited"`).
  - For strictly partial refunds, split gross `amount_cents` pro-rata using `round_half_even(Fraction(amount_cents * invoice.net_cents, invoice.total_cents))` and `tax = amount_cents - net` (clamped so neither side exceeds its remaining refundable balance), then allocate across per-line remainders without exceeding any line's remaining balance.
- Post balanced double-entry journal (`Debit sales_returns`, `Debit tax_payable`, `Credit accounts_receivable`) inside `repo.transaction()` so concurrent over-refund races are strictly serialized and never exceed refundable balance.
- `void_credit_note`: reject already-voided (`ValidationError`) or `settled=True` (`CreditNoteLockedError`). Otherwise mark `status="voided"`, restore invoice credited totals (and per-line credited totals), revert `status` from `"credited"` to `"finalized"` when refundable balance becomes positive, and post exact reversing journal (`Debit accounts_receivable`, `Credit sales_returns`, `Credit tax_payable`).

---

### Feature 3 · Tenant-Scoped Rate-Plan Overrides (`register_rate_override`)

```python
register_rate_override(
    tenant_id: str,
    plan_id: str,
    effective_from: date,
    effective_until: date,
    *,
    unit_amount_cents: int | None = None,
    tiers: Sequence[PriceTier] = (),
    currency: str | None = None,
    reason: str = "",
) -> RateOverride
```

- Half-open interval `[effective_from, effective_until)` with `effective_from < effective_until` (`ValidationError`).
- Reject overlapping intervals for the same `(tenant_id, plan_id)` with `OverrideOverlapError` (`a1 < b2 and a2 < b1`). Adjacent intervals `[a, b)` and `[b, c)` MUST be accepted.
- Validate tenant and plan existence (`NotFoundError`) and currency match (`CurrencyMismatchError`).
- Record a v1.0 audit event via `build_audit_event`.
- Precedence in rate resolution: **active tenant override > plan promo tier > base catalog rate**.

---

### Feature 4 · Atomic Tenant-Scoped Webhook Idempotency (`process_webhook_event`)

```python
process_webhook_event(event: WebhookEvent) -> dict[str, Any]
```

- Scope idempotency strictly by `(event.tenant_id, event.idempotency_key)` so different tenants using the same key never collide.
- Execute idempotency lookup, canonical JSON SHA-256 payload-hash check (`compute_payload_hash`), handler mutation, ledger posting, and response caching inside **one atomic `repo.transaction()`** under the repository mutex.
- Replay with identical `(tenant_id, idempotency_key)` and identical canonical payload hash returns a deep copy of the cached response with **zero** duplicate invoices, credit notes, or ledger entries.
- Replay with identical `(tenant_id, idempotency_key)` and different payload hash raises `IdempotencyConflictError` with zero state mutation.
- Any exception raised mid-mutation must roll back all state changes including the idempotency record so retrying the same key later succeeds cleanly.

---

## Verification

Run the public test suites:
```powershell
python -m unittest discover -s tests -v
```

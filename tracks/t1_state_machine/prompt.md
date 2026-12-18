# Task: Fix Double-Entry Ledger & Idempotent Hold Settlement Engine

You are working on an in-memory double-entry ledger and hold/capture/void settlement engine under `src/`.
The baseline smoke tests pass, but the engine has multiple tightly-coupled correctness, concurrency, idempotency, expiration, and invariant bugs across `src/accounts.py`, `src/holds.py`, `src/ledger.py`, and `src/engine.py`.

## Scope & Guardrails
- **Allowed paths:** `src` (only modify files under `src/`).
- **Forbidden paths:** `tests/test_smoke.py` (do NOT modify or delete).
- **Python 3.11+ stdlib only** — zero external dependencies.
- **Preserve `src/models.py` dataclass contracts:** Do NOT rename or reorder existing fields on `Account`, `Hold`, `Posting`, or `JournalEntry`.
- Run smoke tests with:
  ```bash
  python -m unittest discover -s tests -v
  ```

## Public Contract & Required Behavior

### 1. Double-Entry Ledger & Balances (`src/models.py`, `src/accounts.py`, `src/ledger.py`)
- All amounts are integer cents (`amount_cents: int`). Positive postings increase an account's `posted_cents`; negative postings decrease it.
- An account's `available_cents` is always `posted_cents - held_cents`.
- Every `JournalEntry` MUST:
  - contain non-empty `postings`,
  - use a single matching `currency` across the entry and all of its postings,
  - satisfy `sum(p.amount_cents for p in entry.postings) == 0`.
- Attempting to append an unbalanced, empty, or mismatched-currency entry in `LedgerStore.append_entry` MUST raise `InvariantViolationError` without advancing sequence counters or mutating the log.
- Sequence monotonicity:
  - `JournalEntry.seq` starts at `1` and increments strictly by `1` (`1, 2, 3, ...`) for every committed entry.
  - `Posting.seq` starts at `1` and increments strictly by `1` (`1, 2, 3, ...`) globally across all committed postings.
- `Account.held_cents` must never become negative.
- For accounts with `allow_overdraft=False`, neither `available_cents` nor `posted_cents` may drop below `0` on holds or transfers. Accounts with `allow_overdraft=True` (such as funding/system accounts) may go negative.
- `verify_invariants()` (and `LedgerStore.verify_conservation(...)`) MUST check and raise `InvariantViolationError` if any of the following fail:
  - Per-entry posting sum `== 0` and currency matches entry currency.
  - Global posting sum `== 0` (and per-currency posting sum `== 0`).
  - Every `Account.posted_cents` equals the exact sum of its committed postings.
  - `JournalEntry.seq` is strictly contiguous `1..N` and `Posting.seq` is strictly contiguous `1..M`.
  - No account has `held_cents < 0`.
  - No non-overdraft account has `available_cents < 0`.

### 2. Hold, Partial Capture, Void & Expiration (`src/holds.py`, `src/engine.py`)
- `create_hold(source_account_id, destination_account_id, amount_cents, *, idempotency_key, ttl_seconds, metadata=None)`:
  - Validates `amount_cents > 0`, `ttl_seconds > 0`, non-empty `idempotency_key`, matching currencies, and existing accounts.
  - Reclaims expired holds first (see expiration rule below).
  - Reserves `amount_cents` from the source account's `available_cents` (incrementing `held_cents`).
  - Sets `expires_at = created_at + ttl_seconds`.
  - Fails with `InsufficientFundsError` if source lacks sufficient `available_cents` (unless `allow_overdraft=True`).
- `fund(account_id, amount_cents, *, funding_account_id="system", idempotency_key=None, metadata=None)`:
  - Validates `amount_cents > 0`, existing `account_id`, non-empty `idempotency_key` (if not `None`), and matching currency.
  - If `funding_account_id == "system"` and does not exist yet, auto-creates `"system"` with the target account's currency and `allow_overdraft=True`. Any other missing `funding_account_id` raises `AccountNotFoundError`.
- `transfer(source_account_id, destination_account_id, amount_cents, *, idempotency_key=None, metadata=None)`:
  - Validates `amount_cents > 0`, matching currencies, and existing accounts.
  - Reclaims expired holds first.
  - Checks `available_cents >= amount_cents` (NOT `posted_cents`) so held funds cannot be spent by transfers.
- `capture_hold(hold_id, amount_cents=None, *, metadata=None)`:
  - If `hold_id` does not exist, raises `HoldNotFoundError`.
  - If the hold is `ACTIVE` and `now >= hold.expires_at`, transitions it to `EXPIRED`, releases its held funds, and raises `InvalidHoldStateError`.
  - If the hold is not `ACTIVE`, raises `InvalidHoldStateError`.
  - `amount_cents` defaults to `hold.amount_cents` when `None`. Must satisfy `0 < amount_cents <= hold.amount_cents`; otherwise raises `ValidationError`.
  - On partial or full capture, releases the **entire** original `hold.amount_cents` from `source.held_cents`, posts a balanced `CAPTURE` `JournalEntry` for `amount_cents` (`source: -amount_cents`, `destination: +amount_cents`), sets `hold.captured_cents = amount_cents`, and marks `hold.status = HoldStatus.CAPTURED`.
- `void_hold(hold_id)`:
  - If `hold_id` does not exist, raises `HoldNotFoundError`.
  - If the hold is `ACTIVE` and `now >= hold.expires_at`, transitions it to `EXPIRED`, releases its held funds, and raises `InvalidHoldStateError`.
  - If the hold is not `ACTIVE`, raises `InvalidHoldStateError`.
  - Releases the entire `hold.amount_cents` from `source.held_cents`, marks `hold.status = HoldStatus.VOIDED`, and returns a snapshot copy.
- Expiration boundary & reclamation:
  - A hold is expired iff `hold.status == HoldStatus.ACTIVE` and `now >= hold.expires_at` (inclusive `>=`, NOT strict `>`).
  - `reclaim_expired()` transitions all expired active holds to `EXPIRED`, releases their held funds back to `available_cents`, and returns snapshot copies of the newly expired holds.
  - `create_hold`, `transfer`, `capture_hold`, and `void_hold` proactively enforce expiration before checking balances or executing state transitions.
  - `get_hold`, `get_hold_by_idempotency_key`, and `get_account` are pure read snapshots with no side effects.

### 3. Idempotency Key Lifecycle & Defensive Copying (`src/holds.py`, `src/engine.py`)
- For `create_hold`:
  - If `idempotency_key` maps to an `ACTIVE` (non-expired) or `CAPTURED` hold, return a snapshot of the **original** hold **without** mutating its `amount_cents`, `metadata`, accounts, or timestamps, and without reserving additional funds.
  - If `idempotency_key` maps to a `VOIDED` or `EXPIRED` hold (including one expired right now because `now >= expires_at`), allow creating a **new** hold with that same `idempotency_key`. `get_hold_by_idempotency_key(key)` returns the newest hold for that key, while `get_hold(old_hold_id)` still returns the preserved historical hold.
- For `fund` and `transfer`:
  - When `idempotency_key` is provided and already exists on a committed entry of the same kind, return a snapshot of the original `JournalEntry` without double-posting or mutating metadata.
  - When `idempotency_key` is reused with a different `TransactionKind` (e.g., `fund` key reused in `transfer`), raise `IdempotencyConflictError`.
  - Empty-string `idempotency_key` (when not `None`) raises `ValidationError`.
- Copy all `metadata` dicts on ingest and on read so external caller mutations cannot corrupt internal state.

### 4. Thread-Safety & Atomicity (`src/engine.py`, `src/accounts.py`, `src/holds.py`, `src/ledger.py`)
- All compound operations on `SettlementEngine` (`create_account`, `get_account`, `fund`, `transfer`, `create_hold`, `capture_hold`, `void_hold`, `reclaim_expired`, `get_hold`, `get_hold_by_idempotency_key`, `get_audit_log`, `verify_invariants`) MUST execute under a single shared `threading.RLock()`.
- Account balance mutations (`AccountStore.reserve`, `AccountStore.release`, `AccountStore.apply_posted_delta`) MUST enforce non-overdraft and non-negative `held_cents` invariants themselves so no race or direct misuse can silently corrupt balances.
- Failed operations MUST be atomic: no partial balance updates, no dangling holds, no bumped sequence counters, and no partial journal entries.

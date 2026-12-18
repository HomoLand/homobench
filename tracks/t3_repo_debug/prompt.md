# Incident Report: MeterFlow Billing & Webhook Delivery Regressions

## Overview
Production monitoring and enterprise customer escalations surfaced two distinct incident clusters in **MeterFlow** (a multi-currency usage metering, invoicing, and webhook notification service under `src/`):

### Incident 1 — Incorrect Multi-Currency Amounts & Duplicate Charges on Batch Retry
1. **Non-USD currencies with explicit unit price overrides are mis-billed.**
   - Customers billed in zero-decimal currencies (e.g. `JPY`, `KRW`) with an explicit `unit_price_override` are being charged **100×** the intended amount.
   - Customers billed in three-decimal currencies (e.g. `BHD`, `KWD`) with an explicit `unit_price_override` are being charged roughly **10× less** than intended and losing sub-cent precision.
   - Two-decimal currencies (`USD`, `EUR`, `GBP`) appear unaffected.
2. **Replayed usage batches produce duplicate line items / double charges.**
   - When an upstream producer replays events carrying the same `(tenant_id, idempotency_key)` in a new batch (e.g. after a worker restart or retry with a fresh `batch_id`), the invoice accumulates duplicate charges instead of ignoring the already-applied usage event.

### Incident 2 — Missing Post-Compaction Webhooks & Premature/Duplicate Retries
1. **Notifications vanish after event log compaction.**
   - After compacting older retained billing events to bound memory, newly published events are silently skipped when the notification dispatcher polls for pending work.
2. **Webhook retry and dead-letter handling violates the configured policy.**
   - With `max_delivery_attempts = 3`, transiently failing webhooks are moved to dead-letter after only **2** failed attempts instead of receiving the full 3 attempts.
   - Retries scheduled to run at an exact backoff deadline (`now == next_attempt_at`) are not picked up when the worker ticks at that timestamp.
   - Re-enqueueing an already-queued notification creates duplicate queue entries and can emit duplicate deliveries when the endpoint recovers.

## Important Constraints
- Investigate the call chains across `src/ingest`, `src/billing`, and `src/notify` before editing.
- Keep your fix **minimal and surgical** — do not refactor unrelated modules or alter intentional behavior.
- Some existing behaviors are **intentional** (for example, tax rounding/exemption rules and webhook retry signature stability). Preserve documented intentional rules.
- Only modify files inside `src/`. Do **not** modify `tests/test_smoke.py`.
- Python 3.11+ standard library only (zero external dependencies).

## Verification
Run the existing smoke test suite:

```bash
python -m unittest discover -s tests -v
```

"""Thread-safe in-memory repository with atomic snapshot/rollback transactions."""

from collections.abc import Iterator
from contextlib import contextmanager
import copy
import threading
from typing import Any


class InMemoryRepository:
    """Stores LedgerCore entities with an RLock and atomic rollback transactions."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self._tx_depth = 0
        self._counters: dict[str, int] = {}

        self.tenants: dict[str, Any] = {}
        self.plans: dict[str, Any] = {}
        self.subscriptions: dict[str, Any] = {}
        self.invoices: dict[str, Any] = {}
        self.credit_notes: dict[str, Any] = {}
        self.ledger_entries: list[Any] = []
        self.jurisdictions: dict[str, Any] = {}
        self.tax_rules: dict[str, Any] = {}
        self.coupons: dict[str, Any] = {}
        self.coupon_redemptions: dict[str, set[str]] = {}
        self.rate_overrides: dict[str, Any] = {}
        self.webhook_records: dict[tuple[str, str], Any] = {}
        self.legacy_webhook_keys: dict[str, Any] = {}
        self.credit_balances: dict[tuple[str, str], int] = {}
        self.audit_events: list[dict[str, Any]] = []

    def next_id(self, prefix: str) -> str:
        with self.lock:
            seq = self._counters.get(prefix, 0) + 1
            self._counters[prefix] = seq
            return f"{prefix}_{seq:04d}"

    def _snapshot(self) -> dict[str, Any]:
        return {
            "_counters": copy.deepcopy(self._counters),
            "tenants": copy.deepcopy(self.tenants),
            "plans": copy.deepcopy(self.plans),
            "subscriptions": copy.deepcopy(self.subscriptions),
            "invoices": copy.deepcopy(self.invoices),
            "credit_notes": copy.deepcopy(self.credit_notes),
            "ledger_entries": copy.deepcopy(self.ledger_entries),
            "jurisdictions": copy.deepcopy(self.jurisdictions),
            "tax_rules": copy.deepcopy(self.tax_rules),
            "coupons": copy.deepcopy(self.coupons),
            "coupon_redemptions": copy.deepcopy(self.coupon_redemptions),
            "rate_overrides": copy.deepcopy(self.rate_overrides),
            "webhook_records": copy.deepcopy(self.webhook_records),
            "legacy_webhook_keys": copy.deepcopy(self.legacy_webhook_keys),
            "credit_balances": copy.deepcopy(self.credit_balances),
            "audit_events": copy.deepcopy(self.audit_events),
        }

    def _restore(self, state: dict[str, Any]) -> None:
        for attr, value in state.items():
            setattr(self, attr, value)

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Acquire repository mutex and atomically roll back all state on exception."""
        with self.lock:
            savepoint = self._snapshot()
            self._tx_depth += 1
            try:
                yield
            except BaseException:
                self._restore(savepoint)
                raise
            finally:
                self._tx_depth -= 1

    def get_credit_balance(self, tenant_id: str, currency: str) -> int:
        with self.lock:
            return self.credit_balances.get((tenant_id, currency.upper()), 0)

    def adjust_credit_balance(self, tenant_id: str, currency: str, delta_cents: int) -> int:
        key = (tenant_id, currency.upper())
        with self.lock:
            updated = self.credit_balances.get(key, 0) + delta_cents
            self.credit_balances[key] = updated
            return updated

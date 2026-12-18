"""High-level settlement engine coordinating accounts, holds, and ledger."""

from __future__ import annotations

import threading
import time
from typing import Callable

from .accounts import AccountStore
from .holds import HoldStore
from .ledger import LedgerStore
from .models import (
    Account,
    Hold,
    HoldStatus,
    IdempotencyConflictError,
    InsufficientFundsError,
    InvalidHoldStateError,
    JournalEntry,
    TransactionKind,
    ValidationError,
)


class SettlementEngine:
    """Thread-safe in-memory settlement engine for fund, transfer, hold, capture, and void."""

    def __init__(self, *, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock if clock is not None else time.time
        self._accounts = AccountStore()
        self._holds = HoldStore()
        self._ledger = LedgerStore()
        self._lock = threading.RLock()

    def _reclaim_expired_locked(self, now: float) -> list[Hold]:
        expired = self._holds.find_expired(now)
        reclaimed: list[Hold] = []
        for hold in expired:
            updated = self._holds.mark_status(hold.hold_id, HoldStatus.EXPIRED)
            self._accounts.release(hold.source_account_id, hold.amount_cents)
            reclaimed.append(updated)
        return reclaimed

    def create_account(
        self,
        account_id: str,
        currency: str = "USD",
        *,
        allow_overdraft: bool = False,
    ) -> Account:
        with self._lock:
            return self._accounts.create_account(
                account_id,
                currency,
                allow_overdraft=allow_overdraft,
            )

    def get_account(self, account_id: str) -> Account:
        with self._lock:
            return self._accounts.get_account(account_id)

    def fund(
        self,
        account_id: str,
        amount_cents: int,
        *,
        funding_account_id: str = "system",
        idempotency_key: str | None = None,
        metadata: dict[str, str] | None = None,
    ) -> JournalEntry:
        if isinstance(amount_cents, bool) or not isinstance(amount_cents, int) or amount_cents <= 0:
            raise ValidationError("amount_cents must be a positive integer")
        if idempotency_key == "":
            raise ValidationError("idempotency_key must not be empty")

        with self._lock:
            if idempotency_key is not None:
                existing = self._ledger.get_by_idempotency_key(idempotency_key)
                if existing is not None:
                    if existing.kind != TransactionKind.FUND:
                        raise IdempotencyConflictError(
                            f"Idempotency key already used for {existing.kind.value}"
                        )
                    return existing

            target = self._accounts.get_account(account_id)
            if funding_account_id == "system" and not self._accounts.has_account("system"):
                self._accounts.create_account(
                    "system",
                    target.currency,
                    allow_overdraft=True,
                )
            funder = self._accounts.get_account(funding_account_id)
            if funder.currency != target.currency:
                raise ValidationError("Currency mismatch between funding and target account")
            if not funder.allow_overdraft and funder.available_cents < amount_cents:
                raise InsufficientFundsError(f"Insufficient funds in account: {funding_account_id}")

            now = self._clock()
            entry = self._ledger.append_entry(
                kind=TransactionKind.FUND,
                currency=target.currency,
                created_at=now,
                legs=[(funding_account_id, -amount_cents), (account_id, amount_cents)],
                idempotency_key=idempotency_key,
                metadata=metadata,
            )
            self._accounts.apply_posted_delta(funding_account_id, -amount_cents)
            self._accounts.apply_posted_delta(account_id, amount_cents)
            return entry

    def transfer(
        self,
        source_account_id: str,
        destination_account_id: str,
        amount_cents: int,
        *,
        idempotency_key: str | None = None,
        metadata: dict[str, str] | None = None,
    ) -> JournalEntry:
        if isinstance(amount_cents, bool) or not isinstance(amount_cents, int) or amount_cents <= 0:
            raise ValidationError("amount_cents must be a positive integer")
        if idempotency_key == "":
            raise ValidationError("idempotency_key must not be empty")

        with self._lock:
            now = self._clock()
            self._reclaim_expired_locked(now)

            if idempotency_key is not None:
                existing = self._ledger.get_by_idempotency_key(idempotency_key)
                if existing is not None:
                    if existing.kind != TransactionKind.TRANSFER:
                        raise IdempotencyConflictError(
                            f"Idempotency key already used for {existing.kind.value}"
                        )
                    return existing

            source = self._accounts.get_account(source_account_id)
            dest = self._accounts.get_account(destination_account_id)
            if source.currency != dest.currency:
                raise ValidationError("Currency mismatch between source and destination account")
            if not source.allow_overdraft and source.available_cents < amount_cents:
                raise InsufficientFundsError(f"Insufficient funds in account: {source_account_id}")

            entry = self._ledger.append_entry(
                kind=TransactionKind.TRANSFER,
                currency=source.currency,
                created_at=now,
                legs=[(source_account_id, -amount_cents), (destination_account_id, amount_cents)],
                idempotency_key=idempotency_key,
                metadata=metadata,
            )
            self._accounts.apply_posted_delta(source_account_id, -amount_cents)
            self._accounts.apply_posted_delta(destination_account_id, amount_cents)
            return entry

    def create_hold(
        self,
        source_account_id: str,
        destination_account_id: str,
        amount_cents: int,
        *,
        idempotency_key: str,
        ttl_seconds: float,
        metadata: dict[str, str] | None = None,
    ) -> Hold:
        if isinstance(amount_cents, bool) or not isinstance(amount_cents, int) or amount_cents <= 0:
            raise ValidationError("amount_cents must be a positive integer")
        if isinstance(ttl_seconds, bool) or ttl_seconds <= 0:
            raise ValidationError("ttl_seconds must be positive")
        if not idempotency_key or not isinstance(idempotency_key, str):
            raise ValidationError("idempotency_key must be a non-empty string")

        with self._lock:
            now = self._clock()
            self._reclaim_expired_locked(now)

            source = self._accounts.get_account(source_account_id)
            dest = self._accounts.get_account(destination_account_id)
            if source.currency != dest.currency:
                raise ValidationError("Currency mismatch between source and destination account")

            existing = self._holds.get_by_idempotency_key(idempotency_key)
            if existing is not None and existing.status in (HoldStatus.ACTIVE, HoldStatus.CAPTURED):
                return existing

            if not source.allow_overdraft and source.available_cents < amount_cents:
                raise InsufficientFundsError(f"Insufficient available funds: {source_account_id}")

            self._accounts.reserve(source_account_id, amount_cents)
            hold = self._holds.create_hold(
                idempotency_key=idempotency_key,
                source_account_id=source_account_id,
                destination_account_id=destination_account_id,
                currency=source.currency,
                amount_cents=amount_cents,
                created_at=now,
                expires_at=now + ttl_seconds,
                metadata=metadata,
            )
            return hold

    def capture_hold(
        self,
        hold_id: str,
        amount_cents: int | None = None,
        *,
        metadata: dict[str, str] | None = None,
    ) -> JournalEntry:
        with self._lock:
            now = self._clock()
            hold = self._holds.get_hold(hold_id)
            if hold.status == HoldStatus.ACTIVE and now >= hold.expires_at:
                self._holds.mark_status(hold.hold_id, HoldStatus.EXPIRED)
                self._accounts.release(hold.source_account_id, hold.amount_cents)
                raise InvalidHoldStateError(f"Hold has expired: {hold.hold_id}")
            if hold.status != HoldStatus.ACTIVE:
                raise InvalidHoldStateError(f"Cannot capture hold in state {hold.status.value}")

            capture_amount = hold.amount_cents if amount_cents is None else amount_cents
            if (
                isinstance(capture_amount, bool)
                or not isinstance(capture_amount, int)
                or capture_amount <= 0
            ):
                raise ValidationError("capture amount_cents must be a positive integer")
            if capture_amount > hold.amount_cents:
                raise ValidationError(
                    f"Capture amount {capture_amount} exceeds hold amount {hold.amount_cents}"
                )

            source = self._accounts.get_account(hold.source_account_id)
            if not source.allow_overdraft and (
                source.available_cents + hold.amount_cents - capture_amount < 0
                or source.posted_cents - capture_amount < 0
            ):
                raise InsufficientFundsError(
                    f"Insufficient funds in account: {hold.source_account_id}"
                )

            entry = self._ledger.append_entry(
                kind=TransactionKind.CAPTURE,
                currency=hold.currency,
                created_at=now,
                legs=[
                    (hold.source_account_id, -capture_amount),
                    (hold.destination_account_id, capture_amount),
                ],
                hold_id=hold.hold_id,
                metadata=metadata,
            )
            # Release the full original hold amount so partial captures free the remainder.
            self._accounts.release(hold.source_account_id, hold.amount_cents)
            self._accounts.apply_posted_delta(hold.source_account_id, -capture_amount)
            self._accounts.apply_posted_delta(hold.destination_account_id, capture_amount)
            self._holds.mark_captured(hold.hold_id, capture_amount)
            return entry

    def void_hold(self, hold_id: str) -> Hold:
        with self._lock:
            now = self._clock()
            hold = self._holds.get_hold(hold_id)
            if hold.status == HoldStatus.ACTIVE and now >= hold.expires_at:
                self._holds.mark_status(hold.hold_id, HoldStatus.EXPIRED)
                self._accounts.release(hold.source_account_id, hold.amount_cents)
                raise InvalidHoldStateError(f"Hold has expired: {hold.hold_id}")
            if hold.status != HoldStatus.ACTIVE:
                raise InvalidHoldStateError(f"Cannot void hold in state {hold.status.value}")
            self._accounts.release(hold.source_account_id, hold.amount_cents)
            return self._holds.mark_status(hold.hold_id, HoldStatus.VOIDED)

    def reclaim_expired(self) -> list[Hold]:
        with self._lock:
            now = self._clock()
            return self._reclaim_expired_locked(now)

    def get_hold(self, hold_id: str) -> Hold:
        with self._lock:
            return self._holds.get_hold(hold_id)

    def get_hold_by_idempotency_key(self, idempotency_key: str) -> Hold | None:
        with self._lock:
            return self._holds.get_by_idempotency_key(idempotency_key)

    def get_audit_log(self) -> list[JournalEntry]:
        with self._lock:
            return self._ledger.entries()

    def verify_invariants(self) -> bool:
        with self._lock:
            return self._ledger.verify_conservation(self._accounts.list_accounts())

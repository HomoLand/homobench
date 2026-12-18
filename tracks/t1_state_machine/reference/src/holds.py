"""Hold storage and idempotency key indexing."""

from __future__ import annotations

from .models import (
    Hold,
    HoldNotFoundError,
    HoldStatus,
    InvalidHoldStateError,
)


class HoldStore:
    """In-memory store for holds and idempotency key mappings."""

    def __init__(self) -> None:
        self._holds: dict[str, Hold] = {}
        self._by_idempotency_key: dict[str, str] = {}
        self._next_id: int = 1

    def get_hold(self, hold_id: str) -> Hold:
        hold = self._holds.get(hold_id)
        if hold is None:
            raise HoldNotFoundError(f"Hold not found: {hold_id}")
        return hold.copy()

    def get_by_idempotency_key(self, idempotency_key: str) -> Hold | None:
        hold_id = self._by_idempotency_key.get(idempotency_key)
        if hold_id is None:
            return None
        hold = self._holds.get(hold_id)
        return hold.copy() if hold is not None else None

    def list_holds(self) -> list[Hold]:
        return [h.copy() for h in self._holds.values()]

    def create_hold(
        self,
        *,
        idempotency_key: str,
        source_account_id: str,
        destination_account_id: str,
        currency: str,
        amount_cents: int,
        created_at: float,
        expires_at: float,
        metadata: dict[str, str] | None = None,
    ) -> Hold:
        existing_id = self._by_idempotency_key.get(idempotency_key)
        if existing_id is not None:
            existing = self._holds[existing_id]
            # Active or captured holds are returned untouched without mutating fields.
            if existing.status in (HoldStatus.ACTIVE, HoldStatus.CAPTURED):
                return existing.copy()
            # Voided or expired holds allow re-creation under the same key.

        hold_id = f"hold_{self._next_id:06d}"
        self._next_id += 1
        hold = Hold(
            hold_id=hold_id,
            idempotency_key=idempotency_key,
            source_account_id=source_account_id,
            destination_account_id=destination_account_id,
            currency=currency,
            amount_cents=amount_cents,
            captured_cents=0,
            status=HoldStatus.ACTIVE,
            created_at=created_at,
            expires_at=expires_at,
            metadata=dict(metadata) if metadata is not None else {},
        )
        self._holds[hold_id] = hold
        self._by_idempotency_key[idempotency_key] = hold_id
        return hold.copy()

    def mark_captured(self, hold_id: str, captured_cents: int) -> Hold:
        hold = self._holds.get(hold_id)
        if hold is None:
            raise HoldNotFoundError(f"Hold not found: {hold_id}")
        if hold.status != HoldStatus.ACTIVE:
            raise InvalidHoldStateError(f"Cannot capture hold in state {hold.status.value}")
        hold.captured_cents = captured_cents
        hold.status = HoldStatus.CAPTURED
        return hold.copy()

    def mark_status(self, hold_id: str, status: HoldStatus) -> Hold:
        hold = self._holds.get(hold_id)
        if hold is None:
            raise HoldNotFoundError(f"Hold not found: {hold_id}")
        if hold.status != HoldStatus.ACTIVE:
            raise InvalidHoldStateError(
                f"Cannot transition hold from {hold.status.value} to {status.value}"
            )
        hold.status = status
        return hold.copy()

    def find_expired(self, now: float) -> list[Hold]:
        return [
            hold.copy()
            for hold in self._holds.values()
            if hold.status == HoldStatus.ACTIVE and now >= hold.expires_at
        ]

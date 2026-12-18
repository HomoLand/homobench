"""Append-only double-entry journal ledger."""

from __future__ import annotations

from .models import (
    Account,
    InvariantViolationError,
    JournalEntry,
    Posting,
    TransactionKind,
)


class LedgerStore:
    """In-memory double-entry journal and posting log."""

    def __init__(self) -> None:
        self._entries: list[JournalEntry] = []
        self._postings: list[Posting] = []
        self._by_idempotency_key: dict[str, JournalEntry] = {}

    def get_by_idempotency_key(self, idempotency_key: str) -> JournalEntry | None:
        entry = self._by_idempotency_key.get(idempotency_key)
        return entry.copy() if entry is not None else None

    def append_entry(
        self,
        *,
        kind: TransactionKind,
        currency: str,
        created_at: float,
        legs: list[tuple[str, int]],
        idempotency_key: str | None = None,
        hold_id: str | None = None,
        metadata: dict[str, str] | None = None,
    ) -> JournalEntry:
        # BUG: does not validate non-empty legs, zero-sum conservation, or currency.
        entry_seq = len(self._entries) + 1
        entry_id = f"entry_{entry_seq:06d}"

        # BUG: posting seq resets per entry (0, 1, ...) instead of global monotonic 1..M.
        postings = tuple(
            Posting(
                seq=idx,
                entry_id=entry_id,
                account_id=account_id,
                amount_cents=amount_cents,
                currency=currency,
            )
            for idx, (account_id, amount_cents) in enumerate(legs)
        )
        entry = JournalEntry(
            entry_id=entry_id,
            seq=entry_seq,
            kind=kind,
            idempotency_key=idempotency_key,
            hold_id=hold_id,
            created_at=created_at,
            currency=currency,
            postings=postings,
            # BUG: stores caller dict directly without copying.
            metadata=metadata if metadata is not None else {},
        )
        self._entries.append(entry)
        self._postings.extend(postings)
        if idempotency_key is not None:
            self._by_idempotency_key[idempotency_key] = entry
        return entry.copy()

    def entries(self) -> list[JournalEntry]:
        return [entry.copy() for entry in self._entries]

    def postings(self) -> list[Posting]:
        return list(self._postings)

    def account_posted_total(self, account_id: str) -> int:
        return sum(p.amount_cents for p in self._postings if p.account_id == account_id)

    def verify_conservation(self, accounts: list[Account]) -> bool:
        # BUG: only checks global posting sum == 0; skips per-entry, per-currency,
        # per-account reconciliation, sequence monotonicity, held_cents >= 0,
        # and non-overdraft checks.
        total = sum(p.amount_cents for p in self._postings)
        if total != 0:
            raise InvariantViolationError(f"Global posting sum is non-zero: {total}")
        return True

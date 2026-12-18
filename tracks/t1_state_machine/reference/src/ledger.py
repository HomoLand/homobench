"""Append-only double-entry journal ledger."""

from __future__ import annotations

from .models import (
    Account,
    IdempotencyConflictError,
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
        self._next_entry_seq: int = 1
        self._next_posting_seq: int = 1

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
        if not currency or not isinstance(currency, str):
            raise InvariantViolationError("currency must be a non-empty string")
        if not legs:
            raise InvariantViolationError("Journal entry must contain at least one posting")

        total = 0
        for account_id, amount_cents in legs:
            if not account_id or not isinstance(account_id, str):
                raise InvariantViolationError("Posting account_id must be a non-empty string")
            if isinstance(amount_cents, bool) or not isinstance(amount_cents, int):
                raise InvariantViolationError("Posting amount_cents must be an integer")
            total += amount_cents
        if total != 0:
            raise InvariantViolationError(f"Journal entry postings must sum to 0, got {total}")

        if idempotency_key is not None and idempotency_key in self._by_idempotency_key:
            raise IdempotencyConflictError(
                f"Duplicate ledger idempotency key: {idempotency_key}"
            )

        entry_seq = self._next_entry_seq
        entry_id = f"entry_{entry_seq:06d}"

        posting_seq = self._next_posting_seq
        postings_list: list[Posting] = []
        for account_id, amount_cents in legs:
            postings_list.append(
                Posting(
                    seq=posting_seq,
                    entry_id=entry_id,
                    account_id=account_id,
                    amount_cents=amount_cents,
                    currency=currency,
                )
            )
            posting_seq += 1
        postings = tuple(postings_list)

        entry = JournalEntry(
            entry_id=entry_id,
            seq=entry_seq,
            kind=kind,
            idempotency_key=idempotency_key,
            hold_id=hold_id,
            created_at=created_at,
            currency=currency,
            postings=postings,
            metadata=dict(metadata) if metadata is not None else {},
        )

        self._next_entry_seq = entry_seq + 1
        self._next_posting_seq = posting_seq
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
        expected_posting_seq = 1
        flattened_postings: list[Posting] = []
        per_currency_totals: dict[str, int] = {}
        per_account_totals: dict[str, int] = {}

        for expected_entry_seq, entry in enumerate(self._entries, start=1):
            if entry.seq != expected_entry_seq:
                raise InvariantViolationError(
                    f"Entry sequence gap/mismatch: expected {expected_entry_seq}, got {entry.seq}"
                )
            if not entry.postings:
                raise InvariantViolationError(f"Entry {entry.entry_id} has no postings")

            entry_total = 0
            for posting in entry.postings:
                if posting.seq != expected_posting_seq:
                    raise InvariantViolationError(
                        f"Posting sequence gap/mismatch: expected {expected_posting_seq}, "
                        f"got {posting.seq}"
                    )
                if posting.entry_id != entry.entry_id:
                    raise InvariantViolationError(
                        f"Posting {posting.seq} entry_id {posting.entry_id} != {entry.entry_id}"
                    )
                if posting.currency != entry.currency:
                    raise InvariantViolationError(
                        f"Posting {posting.seq} currency {posting.currency} != {entry.currency}"
                    )
                entry_total += posting.amount_cents
                per_currency_totals[posting.currency] = (
                    per_currency_totals.get(posting.currency, 0) + posting.amount_cents
                )
                per_account_totals[posting.account_id] = (
                    per_account_totals.get(posting.account_id, 0) + posting.amount_cents
                )
                flattened_postings.append(posting)
                expected_posting_seq += 1

            if entry_total != 0:
                raise InvariantViolationError(
                    f"Entry {entry.entry_id} postings sum to {entry_total}, expected 0"
                )

        if flattened_postings != self._postings:
            raise InvariantViolationError("Ledger postings log diverges from journal entries")

        global_total = sum(p.amount_cents for p in self._postings)
        if global_total != 0:
            raise InvariantViolationError(f"Global posting sum is non-zero: {global_total}")

        for cur, cur_total in per_currency_totals.items():
            if cur_total != 0:
                raise InvariantViolationError(
                    f"Currency {cur} posting sum is non-zero: {cur_total}"
                )

        account_map = {acc.account_id: acc for acc in accounts}
        for posting in self._postings:
            acc = account_map.get(posting.account_id)
            if acc is None:
                raise InvariantViolationError(
                    f"Posting {posting.seq} references unknown account {posting.account_id}"
                )
            if acc.currency != posting.currency:
                raise InvariantViolationError(
                    f"Posting {posting.seq} currency {posting.currency} mismatches "
                    f"account {acc.account_id} currency {acc.currency}"
                )

        for acc in accounts:
            if acc.held_cents < 0:
                raise InvariantViolationError(
                    f"Account {acc.account_id} has negative held_cents: {acc.held_cents}"
                )
            if not acc.allow_overdraft and (acc.available_cents < 0 or acc.posted_cents < 0):
                raise InvariantViolationError(
                    f"Non-overdraft account {acc.account_id} overdrawn: "
                    f"posted={acc.posted_cents}, held={acc.held_cents}"
                )
            expected_posted = per_account_totals.get(acc.account_id, 0)
            if acc.posted_cents != expected_posted:
                raise InvariantViolationError(
                    f"Account {acc.account_id} posted_cents={acc.posted_cents} "
                    f"!= ledger total={expected_posted}"
                )

        return True

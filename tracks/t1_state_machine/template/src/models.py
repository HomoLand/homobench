"""Core data models, enums, and domain exceptions.

NOTE: Do NOT rename or reorder existing dataclass fields on Account, Hold,
Posting, or JournalEntry.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class HoldStatus(Enum):
    """Lifecycle states of a reservation hold."""

    ACTIVE = "active"
    CAPTURED = "captured"
    VOIDED = "voided"
    EXPIRED = "expired"


class TransactionKind(Enum):
    """Kinds of committed double-entry journal entries."""

    FUND = "fund"
    TRANSFER = "transfer"
    CAPTURE = "capture"


class LedgerError(Exception):
    """Base exception for ledger and settlement errors."""


class ValidationError(LedgerError):
    """Raised when inputs violate domain validation rules."""


class AccountNotFoundError(LedgerError):
    """Raised when an account ID does not exist."""


class DuplicateAccountError(LedgerError):
    """Raised when creating an account ID that already exists."""


class InsufficientFundsError(LedgerError):
    """Raised when an account lacks sufficient funds for an operation."""


class HoldNotFoundError(LedgerError):
    """Raised when a hold ID does not exist."""


class InvalidHoldStateError(LedgerError):
    """Raised when a hold transition is illegal for its current state."""


class IdempotencyConflictError(LedgerError):
    """Raised on conflicting idempotency key usage."""


class InvariantViolationError(LedgerError):
    """Raised when a double-entry or balance invariant is violated."""


@dataclass
class Account:
    """Ledger account tracking posted and reserved (held) integer cents."""

    account_id: str
    currency: str
    allow_overdraft: bool = False
    posted_cents: int = 0
    held_cents: int = 0

    @property
    def available_cents(self) -> int:
        return self.posted_cents - self.held_cents

    def copy(self) -> Account:
        return Account(
            account_id=self.account_id,
            currency=self.currency,
            allow_overdraft=self.allow_overdraft,
            posted_cents=self.posted_cents,
            held_cents=self.held_cents,
        )


@dataclass
class Hold:
    """Reservation hold placed against a source account for a destination account."""

    hold_id: str
    idempotency_key: str
    source_account_id: str
    destination_account_id: str
    currency: str
    amount_cents: int
    captured_cents: int
    status: HoldStatus
    created_at: float
    expires_at: float
    metadata: dict[str, str] = field(default_factory=dict)

    def copy(self) -> Hold:
        return Hold(
            hold_id=self.hold_id,
            idempotency_key=self.idempotency_key,
            source_account_id=self.source_account_id,
            destination_account_id=self.destination_account_id,
            currency=self.currency,
            amount_cents=self.amount_cents,
            captured_cents=self.captured_cents,
            status=self.status,
            created_at=self.created_at,
            expires_at=self.expires_at,
            metadata=dict(self.metadata),
        )


@dataclass(frozen=True)
class Posting:
    """Single leg of a double-entry journal entry."""

    seq: int
    entry_id: str
    account_id: str
    amount_cents: int
    currency: str


@dataclass(frozen=True)
class JournalEntry:
    """Immutable double-entry journal entry composed of balanced postings."""

    entry_id: str
    seq: int
    kind: TransactionKind
    idempotency_key: str | None
    hold_id: str | None
    created_at: float
    currency: str
    postings: tuple[Posting, ...]
    metadata: dict[str, str] = field(default_factory=dict)

    def copy(self) -> JournalEntry:
        return JournalEntry(
            entry_id=self.entry_id,
            seq=self.seq,
            kind=self.kind,
            idempotency_key=self.idempotency_key,
            hold_id=self.hold_id,
            created_at=self.created_at,
            currency=self.currency,
            postings=self.postings,
            metadata=dict(self.metadata),
        )

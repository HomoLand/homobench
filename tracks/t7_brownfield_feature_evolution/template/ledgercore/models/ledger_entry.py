"""Double-entry ledger entry model."""

from dataclasses import dataclass
from datetime import date

from ..utils.errors import ValidationError

VALID_LEDGER_SIDES = ("debit", "credit")


@dataclass(frozen=True)
class LedgerEntry:
    """Single debit or credit posting within a balanced double-entry transaction."""

    entry_id: str
    tx_id: str
    tenant_id: str
    account: str
    side: str
    amount_cents: int
    currency: str
    effective_date: date
    reference_type: str
    reference_id: str
    description: str = ""

    def __post_init__(self) -> None:
        if self.side not in VALID_LEDGER_SIDES:
            raise ValidationError(f"LedgerEntry.side must be debit or credit, got {self.side!r}")
        if isinstance(self.amount_cents, bool) or not isinstance(self.amount_cents, int) or self.amount_cents <= 0:
            raise ValidationError("LedgerEntry.amount_cents must be a positive integer")
        if not self.account or not self.account.strip():
            raise ValidationError("LedgerEntry.account must be non-empty")
        object.__setattr__(self, "currency", self.currency.strip().upper())

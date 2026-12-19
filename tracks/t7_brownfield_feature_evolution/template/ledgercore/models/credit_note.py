"""Credit note domain models."""

from dataclasses import dataclass
from datetime import date

from ..utils.errors import ValidationError
from .invoice import TaxSnapshot

VALID_CREDIT_NOTE_STATUSES = ("issued", "voided")


@dataclass(frozen=True)
class CreditNoteLine:
    """Line item belonging to a CreditNote, linked to an original invoice line."""

    line_id: str
    invoice_line_id: str
    net_cents: int
    tax_cents: int
    description: str = ""

    def __post_init__(self) -> None:
        if isinstance(self.net_cents, bool) or self.net_cents < 0:
            raise ValidationError("CreditNoteLine.net_cents must be non-negative int")
        if isinstance(self.tax_cents, bool) or self.tax_cents < 0:
            raise ValidationError("CreditNoteLine.tax_cents must be non-negative int")

    @property
    def total_cents(self) -> int:
        return self.net_cents + self.tax_cents


@dataclass
class CreditNote:
    """Represents a retroactive full, item-level, or partial credit note."""

    credit_note_id: str
    invoice_id: str
    tenant_id: str
    currency: str
    issue_date: date
    lines: tuple[CreditNoteLine, ...]
    net_cents: int
    tax_cents: int
    total_cents: int
    tax_snapshot: TaxSnapshot
    reason: str = ""
    status: str = "issued"
    settled: bool = False

    def __post_init__(self) -> None:
        if self.status not in VALID_CREDIT_NOTE_STATUSES:
            raise ValidationError(f"Invalid credit note status: {self.status!r}")
        if self.net_cents < 0 or self.tax_cents < 0 or self.total_cents < 0:
            raise ValidationError("CreditNote amounts must be non-negative")
        if self.net_cents + self.tax_cents != self.total_cents:
            raise ValidationError("CreditNote total_cents must equal net_cents + tax_cents")
        self.currency = self.currency.strip().upper()
        self.lines = tuple(self.lines)

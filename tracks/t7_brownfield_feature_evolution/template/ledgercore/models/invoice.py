"""Invoice, InvoiceLine, and locked TaxSnapshot models."""

from dataclasses import dataclass, field
from datetime import date
from fractions import Fraction

from ..utils.errors import ValidationError

VALID_INVOICE_STATUSES = ("draft", "finalized", "void", "credited")
VALID_INVOICE_KINDS = ("recurring", "proration_upgrade", "proration_downgrade")


@dataclass(frozen=True)
class TaxSnapshot:
    """Immutable snapshot of the tax rate locked onto an invoice at issuance."""

    jurisdiction: str
    rule_id: str
    rate: Fraction
    effective_date: date
    tax_exempt: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.rate, Fraction):
            raise ValidationError("TaxSnapshot.rate must be a Fraction")
        if self.rate < 0:
            raise ValidationError("TaxSnapshot.rate must be non-negative")

    @property
    def rate_str(self) -> str:
        return f"{self.rate.numerator}/{self.rate.denominator}"

    def to_dict(self) -> dict[str, str | bool]:
        return {
            "jurisdiction": self.jurisdiction,
            "rule_id": self.rule_id,
            "rate": self.rate_str,
            "effective_date": self.effective_date.isoformat(),
            "tax_exempt": self.tax_exempt,
        }

    @classmethod
    def from_dict(cls, data: dict[str, str | bool]) -> "TaxSnapshot":
        return cls(
            jurisdiction=str(data["jurisdiction"]),
            rule_id=str(data["rule_id"]),
            rate=Fraction(str(data["rate"])),
            effective_date=date.fromisoformat(str(data["effective_date"])),
            tax_exempt=bool(data.get("tax_exempt", False)),
        )


@dataclass(frozen=True)
class InvoiceLine:
    """Immutable line item attached to an Invoice."""

    line_id: str
    description: str
    amount_cents: int
    tax_cents: int
    quantity: int = 1
    plan_id: str = ""
    period_start: date | None = None
    period_end: date | None = None
    line_type: str = "charge"
    metadata: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if isinstance(self.amount_cents, bool) or not isinstance(self.amount_cents, int):
            raise ValidationError("InvoiceLine.amount_cents must be an integer")
        if isinstance(self.tax_cents, bool) or not isinstance(self.tax_cents, int):
            raise ValidationError("InvoiceLine.tax_cents must be an integer")


@dataclass
class Invoice:
    """Represents a recurring or proration invoice with locked tax snapshot."""

    invoice_id: str
    tenant_id: str
    subscription_id: str
    currency: str
    status: str
    issue_date: date
    period_start: date
    period_end: date
    lines: tuple[InvoiceLine, ...]
    subtotal_cents: int
    discount_cents: int
    tax_cents: int
    total_cents: int
    tax_snapshot: TaxSnapshot
    coupon_code: str | None = None
    credited_cents: int = 0
    credited_net_cents: int = 0
    credited_tax_cents: int = 0
    line_credited_net: dict[str, int] = field(default_factory=dict)
    line_credited_tax: dict[str, int] = field(default_factory=dict)
    kind: str = "recurring"
    metadata: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.status not in VALID_INVOICE_STATUSES:
            raise ValidationError(f"Invalid invoice status: {self.status!r}")
        if self.kind not in VALID_INVOICE_KINDS:
            raise ValidationError(f"Invalid invoice kind: {self.kind!r}")
        self.currency = self.currency.strip().upper()
        self.lines = tuple(self.lines)

    @property
    def net_cents(self) -> int:
        return self.subtotal_cents - self.discount_cents

    @property
    def refundable_net_cents(self) -> int:
        return self.net_cents - self.credited_net_cents

    @property
    def refundable_tax_cents(self) -> int:
        return self.tax_cents - self.credited_tax_cents

    @property
    def refundable_total_cents(self) -> int:
        return self.total_cents - self.credited_cents

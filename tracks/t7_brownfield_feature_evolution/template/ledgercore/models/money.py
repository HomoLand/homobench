"""Exact integer-cent Money value object with rational allocation."""

from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction

from ..utils.errors import CurrencyMismatchError, ValidationError
from ..utils.rounding import allocate_largest_remainder, allocate_proportional


@dataclass(frozen=True)
class Money:
    """Immutable monetary amount represented as exact integer minor units (cents)."""

    amount_cents: int
    currency: str

    def __post_init__(self) -> None:
        if isinstance(self.amount_cents, bool) or not isinstance(self.amount_cents, int):
            raise ValidationError("Money amount_cents must be an integer")
        if not isinstance(self.currency, str) or len(self.currency.strip()) != 3:
            raise ValidationError(f"Currency must be a 3-letter ISO code: {self.currency!r}")
        object.__setattr__(self, "currency", self.currency.strip().upper())

    @classmethod
    def zero(cls, currency: str) -> "Money":
        return cls(0, currency)

    def assert_same_currency(self, other: "Money") -> None:
        if self.currency != other.currency:
            raise CurrencyMismatchError(
                f"Currency mismatch: {self.currency} vs {other.currency}"
            )

    def __add__(self, other: "Money") -> "Money":
        self.assert_same_currency(other)
        return Money(self.amount_cents + other.amount_cents, self.currency)

    def __sub__(self, other: "Money") -> "Money":
        self.assert_same_currency(other)
        return Money(self.amount_cents - other.amount_cents, self.currency)

    def __neg__(self) -> "Money":
        return Money(-self.amount_cents, self.currency)

    @property
    def is_zero(self) -> bool:
        return self.amount_cents == 0

    @property
    def is_positive(self) -> bool:
        return self.amount_cents > 0

    @property
    def is_negative(self) -> bool:
        return self.amount_cents < 0

    def allocate(self, weights: Sequence[tuple[str, Fraction | int]]) -> dict[str, "Money"]:
        """Allocate this Money amount proportionally using largest-remainder."""
        shares = allocate_proportional(self.amount_cents, weights)
        return {line_id: Money(cents, self.currency) for line_id, cents in shares.items()}

    @staticmethod
    def allocate_exact(
        targets: Sequence[tuple[str, Fraction]],
        currency: str,
        total_cents: int | None = None,
    ) -> list[tuple[str, "Money"]]:
        """Allocate exact rational targets into Money values summing to total_cents."""
        shares = allocate_largest_remainder(targets, total_cents=total_cents)
        return [(line_id, Money(shares[line_id], currency)) for line_id, _ in targets]

    def format_major(self) -> str:
        """Render exact integer-cent value as major currency string without floats."""
        sign = "-" if self.amount_cents < 0 else ""
        abs_cents = -self.amount_cents if self.amount_cents < 0 else self.amount_cents
        whole, frac = divmod(abs_cents, 100)
        return f"{sign}{whole}.{frac:02d} {self.currency}"

    def to_dict(self) -> dict[str, int | str]:
        return {"amount_cents": self.amount_cents, "currency": self.currency}

    @classmethod
    def from_dict(cls, data: dict[str, int | str]) -> "Money":
        return cls(amount_cents=int(data["amount_cents"]), currency=str(data["currency"]))

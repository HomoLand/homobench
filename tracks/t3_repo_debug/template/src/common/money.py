"""Currency metadata and exact minor-unit conversion helpers."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from .errors import CurrencyError

CURRENCY_DECIMALS: dict[str, int] = {
    "USD": 2,
    "EUR": 2,
    "GBP": 2,
    "JPY": 0,
    "KRW": 0,
    "BHD": 3,
    "KWD": 3,
}


def currency_decimals(currency: str) -> int:
    """Return the ISO-4217 minor-unit exponent for a currency code."""
    code = currency.strip().upper()
    if code not in CURRENCY_DECIMALS:
        raise CurrencyError(f"Unsupported currency: {currency!r}")
    return CURRENCY_DECIMALS[code]


def to_minor_units(amount: Decimal | int | str, currency: str) -> int:
    """Convert a major-unit amount into integer minor units using ROUND_HALF_UP."""
    decimals = currency_decimals(currency)
    try:
        dec = amount if isinstance(amount, Decimal) else Decimal(str(amount))
    except InvalidOperation as exc:
        raise CurrencyError(f"Invalid monetary amount: {amount!r}") from exc
    scale = Decimal(10) ** decimals
    quantized = (dec * scale).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return int(quantized)


def from_minor_units(amount_minor: int, currency: str) -> Decimal:
    """Convert integer minor units into a quantized Decimal in major units."""
    decimals = currency_decimals(currency)
    scale = Decimal(10) ** decimals
    quant = Decimal(1) if decimals == 0 else Decimal(1).scaleb(-decimals)
    return (Decimal(amount_minor) / scale).quantize(quant, rounding=ROUND_HALF_UP)


def round_minor_units(value: Decimal) -> int:
    """Round a fractional minor-unit Decimal value to the nearest integer."""
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


@dataclass(frozen=True)
class Money:
    """Immutable monetary value stored strictly in currency minor units."""

    amount_minor: int
    currency: str

    def __post_init__(self) -> None:
        code = self.currency.strip().upper()
        currency_decimals(code)
        object.__setattr__(self, "currency", code)
        if not isinstance(self.amount_minor, int):
            raise CurrencyError("Money.amount_minor must be an int")

    def to_decimal(self) -> Decimal:
        return from_minor_units(self.amount_minor, self.currency)

    def __add__(self, other: Money) -> Money:
        if self.currency != other.currency:
            raise CurrencyError(f"Cannot add {self.currency} and {other.currency}")
        return Money(self.amount_minor + other.amount_minor, self.currency)

    def format(self) -> str:
        return f"{self.currency} {self.to_decimal()}"

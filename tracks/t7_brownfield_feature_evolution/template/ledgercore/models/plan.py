"""Plan and graduated price tier domain models."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from ..utils.errors import ValidationError

VALID_BILLING_PERIODS = ("monthly", "annual")


@dataclass(frozen=True)
class PriceTier:
    """Graduated pricing tier: units up to ``up_to`` billed at ``unit_amount_cents``.

    ``up_to=None`` denotes the unbounded final tier.
    """

    up_to: int | None
    unit_amount_cents: int

    def __post_init__(self) -> None:
        if self.up_to is not None and (isinstance(self.up_to, bool) or self.up_to <= 0):
            raise ValidationError("PriceTier.up_to must be a positive integer or None")
        if isinstance(self.unit_amount_cents, bool) or self.unit_amount_cents < 0:
            raise ValidationError("PriceTier.unit_amount_cents must be a non-negative integer")


def compute_tiered_amount_cents(quantity: int, tiers: Sequence[PriceTier]) -> int:
    """Compute total integer-cent charge for ``quantity`` under graduated ``tiers``."""
    if isinstance(quantity, bool) or quantity < 0:
        raise ValidationError("quantity must be a non-negative integer")
    if quantity == 0:
        return 0
    if not tiers:
        raise ValidationError("tiers must not be empty")

    previous_cap = 0
    remaining = quantity
    total = 0
    for tier in tiers:
        if tier.up_to is None:
            total += remaining * tier.unit_amount_cents
            remaining = 0
            break
        if tier.up_to <= previous_cap:
            raise ValidationError("PriceTier.up_to values must be strictly increasing")
        band_capacity = tier.up_to - previous_cap
        units_in_band = min(remaining, band_capacity)
        total += units_in_band * tier.unit_amount_cents
        remaining -= units_in_band
        previous_cap = tier.up_to
        if remaining == 0:
            break

    if remaining > 0:
        raise ValidationError("Graduated tiers do not cover requested quantity")
    return total


@dataclass(frozen=True)
class Plan:
    """Catalog subscription plan with optional promo pricing window."""

    plan_id: str
    name: str
    currency: str
    billing_period: str
    unit_amount_cents: int
    tiers: tuple[PriceTier, ...] = ()
    promo_unit_amount_cents: int | None = None
    promo_effective_from: date | None = None
    promo_effective_until: date | None = None

    def __post_init__(self) -> None:
        if not self.plan_id or not self.plan_id.strip():
            raise ValidationError("plan_id must be non-empty")
        if self.billing_period not in VALID_BILLING_PERIODS:
            raise ValidationError(
                f"billing_period must be one of {VALID_BILLING_PERIODS}, got {self.billing_period!r}"
            )
        if len(self.currency.strip()) != 3:
            raise ValidationError(f"Invalid currency: {self.currency!r}")
        if isinstance(self.unit_amount_cents, bool) or self.unit_amount_cents < 0:
            raise ValidationError("unit_amount_cents must be a non-negative integer")
        if self.promo_unit_amount_cents is not None:
            if isinstance(self.promo_unit_amount_cents, bool) or self.promo_unit_amount_cents < 0:
                raise ValidationError("promo_unit_amount_cents must be non-negative")
            if self.promo_effective_from is None or self.promo_effective_until is None:
                raise ValidationError("Promo window requires both effective_from and effective_until")
            if self.promo_effective_from >= self.promo_effective_until:
                raise ValidationError("Promo effective_from must be strictly before effective_until")
        object.__setattr__(self, "currency", self.currency.strip().upper())
        object.__setattr__(self, "tiers", tuple(self.tiers))

    def is_promo_active(self, target_date: date) -> bool:
        """Return True when the plan promo window [from, until) covers ``target_date``."""
        if (
            self.promo_unit_amount_cents is None
            or self.promo_effective_from is None
            or self.promo_effective_until is None
        ):
            return False
        return self.promo_effective_from <= target_date < self.promo_effective_until

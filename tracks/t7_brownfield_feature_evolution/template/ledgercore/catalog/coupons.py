"""Coupon model and exact rational discount evaluation."""

from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from ..utils.errors import (
    CouponExhaustedError,
    CouponExpiredError,
    CurrencyMismatchError,
    ValidationError,
)
from ..utils.rounding import round_half_even, to_fraction

VALID_DISCOUNT_TYPES = ("percent", "fixed")


@dataclass
class Coupon:
    """Percent or fixed-amount coupon with optional expiry and redemption caps."""

    code: str
    discount_type: str
    value: Fraction | int
    currency: str | None = None
    expires_on: date | None = None
    max_redemptions: int | None = None
    redemptions_used: int = 0
    single_use_per_tenant: bool = False

    def __post_init__(self) -> None:
        if not self.code or not self.code.strip():
            raise ValidationError("Coupon code must be non-empty")
        self.code = self.code.strip().upper()
        if self.discount_type not in VALID_DISCOUNT_TYPES:
            raise ValidationError(f"Invalid discount_type: {self.discount_type!r}")
        if self.discount_type == "percent":
            frac = to_fraction(self.value)
            if frac < 0 or frac > 100:
                raise ValidationError("Percent coupon value must be between 0 and 100")
            self.value = frac
        else:
            if isinstance(self.value, bool) or not isinstance(self.value, int) or self.value < 0:
                raise ValidationError("Fixed coupon value must be a non-negative integer cents")
            if not self.currency or len(self.currency.strip()) != 3:
                raise ValidationError("Fixed coupon requires a 3-letter currency code")
            self.currency = self.currency.strip().upper()
        if self.max_redemptions is not None and (
            isinstance(self.max_redemptions, bool) or self.max_redemptions < 0
        ):
            raise ValidationError("max_redemptions must be a non-negative integer")

    def validate_for(
        self,
        *,
        tenant_id: str,
        currency: str,
        effective_date: date,
        tenant_redemptions: set[str],
    ) -> None:
        if self.expires_on is not None and effective_date > self.expires_on:
            raise CouponExpiredError(
                f"Coupon {self.code} expired on {self.expires_on.isoformat()}"
            )
        if self.max_redemptions is not None and self.redemptions_used >= self.max_redemptions:
            raise CouponExhaustedError(f"Coupon {self.code} has reached max redemptions")
        if self.single_use_per_tenant and tenant_id in tenant_redemptions:
            raise CouponExhaustedError(
                f"Coupon {self.code} has already been redeemed by tenant {tenant_id}"
            )
        if self.discount_type == "fixed" and self.currency != currency.upper():
            raise CurrencyMismatchError(
                f"Coupon {self.code} currency {self.currency} does not match {currency.upper()}"
            )

    def compute_discount_cents(self, positive_subtotal_cents: int) -> int:
        """Compute non-negative discount cents capped at ``positive_subtotal_cents``."""
        if positive_subtotal_cents <= 0:
            return 0
        if self.discount_type == "percent":
            assert isinstance(self.value, Fraction)
            raw = Fraction(positive_subtotal_cents, 1) * self.value / Fraction(100, 1)
            return min(positive_subtotal_cents, round_half_even(raw))
        assert isinstance(self.value, int)
        return min(positive_subtotal_cents, self.value)

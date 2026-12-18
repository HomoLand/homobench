"""Schema and business-rule validation for inbound raw usage events."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from ..common.config import ServiceConfig
from ..common.errors import CurrencyError, ValidationError
from ..common.money import currency_decimals
from .models import RawUsageEvent
from .time_utils import parse_utc


def parse_quantity(value: Decimal | int | float | str) -> Decimal:
    """Parse a raw quantity into a non-negative Decimal."""
    if isinstance(value, bool):
        raise ValidationError("Quantity cannot be a boolean")
    try:
        qty = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation as exc:
        raise ValidationError(f"Invalid quantity value: {value!r}") from exc
    if qty.is_nan() or qty.is_infinite():
        raise ValidationError(f"Quantity must be finite: {value!r}")
    if qty < 0:
        raise ValidationError(f"Quantity must be non-negative: {qty}")
    return qty


def validate_raw_event(raw: RawUsageEvent, config: ServiceConfig) -> None:
    """Validate mandatory fields, currency support, quantity, and timestamp."""
    if not raw.tenant_id or not raw.tenant_id.strip():
        raise ValidationError("tenant_id must not be empty")
    if not raw.metric or not raw.metric.strip():
        raise ValidationError("metric must not be empty")
    if not raw.idempotency_key or not raw.idempotency_key.strip():
        raise ValidationError("idempotency_key must not be empty")

    code = raw.currency.strip().upper()
    if code not in config.supported_currencies:
        raise CurrencyError(f"Unsupported currency code: {raw.currency!r}")
    currency_decimals(code)

    parse_quantity(raw.quantity)
    parse_utc(raw.timestamp)

    if raw.unit_price_override is not None:
        if isinstance(raw.unit_price_override, bool):
            raise ValidationError("unit_price_override cannot be a boolean")
        try:
            override = (
                raw.unit_price_override
                if isinstance(raw.unit_price_override, Decimal)
                else Decimal(str(raw.unit_price_override))
            )
        except InvalidOperation as exc:
            raise ValidationError(
                f"Invalid unit_price_override: {raw.unit_price_override!r}"
            ) from exc
        if override < 0:
            raise ValidationError(f"unit_price_override must be non-negative: {override}")

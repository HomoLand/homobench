"""Regional tax rate table and statutory tax calculation helpers."""

from __future__ import annotations

from decimal import ROUND_DOWN, Decimal

_REGION_TAX_RATES: dict[str, Decimal] = {
    "US-CA": Decimal("0.0825"),
    "US-NY": Decimal("0.08875"),
    "US-OR": Decimal("0.00"),
    "EU-DE": Decimal("0.19"),
    "EU-FR": Decimal("0.20"),
    "GB-LN": Decimal("0.20"),
    "JP-TK": Decimal("0.10"),
    "KR-SL": Decimal("0.10"),
    "BH-MN": Decimal("0.10"),
    "KW-KW": Decimal("0.00"),
}


def tax_rate_for_region(region: str) -> Decimal:
    """Return the configured statutory tax rate fraction for a region code."""
    return _REGION_TAX_RATES.get(region.strip().upper(), Decimal("0.00"))


def compute_tax_minor(subtotal_minor: int, region: str, tax_exempt: bool = False) -> int:
    """Compute statutory tax in integer minor units.

    NOTE: Intentionally uses ROUND_DOWN (truncation toward zero) rather than
    ROUND_HALF_UP per statutory consumption-tax and finance rounding policy.
    B2B reverse-charge / tax-exempt tenants always yield 0 tax even when the
    tenant's region has a non-zero VAT rate configured. Do not change this to
    ROUND_HALF_UP or bypass the exemption short-circuit.
    """
    if tax_exempt or subtotal_minor <= 0:
        return 0
    rate = tax_rate_for_region(region)
    if rate <= 0:
        return 0
    tax_decimal = Decimal(subtotal_minor) * rate
    return int(tax_decimal.quantize(Decimal("1"), rounding=ROUND_DOWN))

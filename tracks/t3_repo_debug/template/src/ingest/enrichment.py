"""Tenant metadata enrichment and metric unit scaling."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

_UNIT_SCALE_FACTORS: dict[str, Decimal] = {
    "units": Decimal("1"),
    "thousands": Decimal("1000"),
    "mb": Decimal("1"),
    "gb": Decimal("1024"),
    "minutes": Decimal("1"),
    "hours": Decimal("60"),
}


@dataclass(frozen=True)
class TenantProfile:
    """Account-level enrichment attributes for billing and taxation."""

    tenant_id: str
    region: str = "US-CA"
    tier: str = "standard"
    tax_exempt: bool = False


class EventEnricher:
    """Looks up tenant attributes and normalizes metric unit scales."""

    def __init__(self, default_region: str = "US-CA") -> None:
        self._default_region = default_region
        self._profiles: dict[str, TenantProfile] = {}

    def register_profile(self, profile: TenantProfile) -> None:
        self._profiles[profile.tenant_id.strip().lower()] = profile

    def profile_for(self, tenant_id: str) -> TenantProfile:
        key = tenant_id.strip().lower()
        return self._profiles.get(
            key, TenantProfile(tenant_id=key, region=self._default_region)
        )

    def scale_quantity(self, quantity: Decimal, unit: str) -> Decimal:
        factor = _UNIT_SCALE_FACTORS.get(unit.strip().lower(), Decimal("1"))
        return quantity * factor

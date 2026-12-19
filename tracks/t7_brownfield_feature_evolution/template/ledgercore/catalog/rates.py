"""Effective-date rate resolution across tenant overrides, promo tiers, and base catalog."""

from dataclasses import dataclass
from datetime import date

from ..models.plan import Plan, PriceTier, compute_tiered_amount_cents
from .overrides import RateOverride


@dataclass(frozen=True)
class RateResolution:
    """Resolved pricing source for a (tenant, plan, date) tuple."""

    source: str  # "override" | "promo" | "base_tiered" | "base"
    unit_amount_cents: int | None
    tiers: tuple[PriceTier, ...] = ()
    override_id: str | None = None

    def compute_full_cycle_cents(self, quantity: int) -> int:
        if self.tiers:
            return compute_tiered_amount_cents(quantity, self.tiers)
        assert self.unit_amount_cents is not None
        return self.unit_amount_cents * quantity


def resolve_rate(
    plan: Plan,
    overrides: list[RateOverride],
    tenant_id: str,
    target_date: date,
) -> RateResolution:
    """Resolve effective rate with precedence: tenant override > plan promo > base rate."""
    for ovr in overrides:
        if ovr.matches(tenant_id, plan.plan_id, target_date):
            return RateResolution(
                source="override",
                unit_amount_cents=ovr.unit_amount_cents,
                tiers=ovr.tiers,
                override_id=ovr.override_id,
            )

    if plan.is_promo_active(target_date):
        return RateResolution(
            source="promo",
            unit_amount_cents=plan.promo_unit_amount_cents,
            tiers=(),
        )

    if plan.tiers:
        return RateResolution(
            source="base_tiered",
            unit_amount_cents=None,
            tiers=plan.tiers,
        )

    return RateResolution(
        source="base",
        unit_amount_cents=plan.unit_amount_cents,
        tiers=(),
    )

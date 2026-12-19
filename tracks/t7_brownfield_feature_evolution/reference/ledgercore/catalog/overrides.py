"""Tenant-scoped rate-plan override models and overlap-checked v2 registry."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from ..models.plan import PriceTier
from ..storage.audit_schema import build_audit_event
from ..storage.repository import InMemoryRepository
from ..utils.errors import (
    CurrencyMismatchError,
    NotFoundError,
    OverrideOverlapError,
    ValidationError,
)


@dataclass(frozen=True)
class RateOverride:
    """Tenant-specific price override active on half-open interval [effective_from, effective_until)."""

    override_id: str
    tenant_id: str
    plan_id: str
    effective_from: date
    effective_until: date
    unit_amount_cents: int | None = None
    tiers: tuple[PriceTier, ...] = ()
    currency: str | None = None
    reason: str = ""

    def __post_init__(self) -> None:
        if not self.tenant_id or not self.tenant_id.strip():
            raise ValidationError("RateOverride.tenant_id must be non-empty")
        if not self.plan_id or not self.plan_id.strip():
            raise ValidationError("RateOverride.plan_id must be non-empty")
        if self.effective_from >= self.effective_until:
            raise ValidationError("effective_from must be strictly before effective_until")
        if self.unit_amount_cents is None and not self.tiers:
            raise ValidationError("RateOverride requires either unit_amount_cents or tiers")
        if self.unit_amount_cents is not None and (
            isinstance(self.unit_amount_cents, bool) or self.unit_amount_cents < 0
        ):
            raise ValidationError("unit_amount_cents must be a non-negative integer")
        object.__setattr__(self, "tiers", tuple(self.tiers))
        if self.currency is not None:
            object.__setattr__(self, "currency", self.currency.strip().upper())

    def matches(self, tenant_id: str, plan_id: str, target_date: date) -> bool:
        return (
            self.tenant_id == tenant_id
            and self.plan_id == plan_id
            and self.effective_from <= target_date < self.effective_until
        )

    def overlaps(self, other: "RateOverride") -> bool:
        """Return True when two half-open intervals overlap for the same (tenant_id, plan_id)."""
        if self.tenant_id != other.tenant_id or self.plan_id != other.plan_id:
            return False
        return self.effective_from < other.effective_until and other.effective_from < self.effective_until


class OverrideRegistry:
    """Thread-safe registry enforcing non-overlapping half-open tenant rate overrides."""

    def __init__(self, repo: InMemoryRepository) -> None:
        self._repo = repo

    def register_rate_override(
        self,
        tenant_id: str,
        plan_id: str,
        effective_from: date,
        effective_until: date,
        *,
        unit_amount_cents: int | None = None,
        tiers: Sequence[PriceTier] = (),
        currency: str | None = None,
        reason: str = "",
    ) -> RateOverride:
        with self._repo.transaction():
            tenant = self._repo.tenants.get(tenant_id)
            if tenant is None:
                raise NotFoundError(f"Unknown tenant: {tenant_id}")
            plan = self._repo.plans.get(plan_id)
            if plan is None:
                raise NotFoundError(f"Unknown plan: {plan_id}")
            effective_currency = currency.strip().upper() if currency is not None else plan.currency
            if effective_currency != plan.currency:
                raise CurrencyMismatchError(
                    f"Override currency {effective_currency} does not match plan currency {plan.currency}"
                )

            candidate = RateOverride(
                override_id=self._repo.next_id("ovr"),
                tenant_id=tenant_id,
                plan_id=plan_id,
                effective_from=effective_from,
                effective_until=effective_until,
                unit_amount_cents=unit_amount_cents,
                tiers=tuple(tiers),
                currency=effective_currency,
                reason=reason,
            )

            for existing in self._repo.rate_overrides.values():
                if candidate.overlaps(existing):
                    raise OverrideOverlapError(
                        f"Override [{effective_from}, {effective_until}) overlaps existing "
                        f"{existing.override_id} [{existing.effective_from}, {existing.effective_until}) "
                        f"for tenant={tenant_id}, plan={plan_id}"
                    )

            self._repo.rate_overrides[candidate.override_id] = candidate
            self._repo.audit_events.append(
                build_audit_event(
                    event_id=self._repo.next_id("aud"),
                    event_type="rate_override.registered",
                    tenant_id=tenant_id,
                    entity_type="rate_override",
                    entity_id=candidate.override_id,
                    effective_date=effective_from,
                    details={
                        "plan_id": plan_id,
                        "effective_from": effective_from.isoformat(),
                        "effective_until": effective_until.isoformat(),
                    },
                )
            )
            return candidate

    def list_for_tenant(self, tenant_id: str, plan_id: str | None = None) -> list[RateOverride]:
        with self._repo.lock:
            items = [
                ovr
                for ovr in self._repo.rate_overrides.values()
                if ovr.tenant_id == tenant_id and (plan_id is None or ovr.plan_id == plan_id)
            ]
            items.sort(key=lambda o: (o.plan_id, o.effective_from, o.override_id))
            return items

    def list_all(self) -> list[RateOverride]:
        with self._repo.lock:
            items = list(self._repo.rate_overrides.values())
            items.sort(key=lambda o: (o.tenant_id, o.plan_id, o.effective_from, o.override_id))
            return items

"""Event normalization converting validated raw payloads into canonical events."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from ..common.ids import event_fingerprint
from .enrichment import EventEnricher
from .models import NormalizedUsageEvent, RawUsageEvent
from .time_utils import billing_period_for_timestamp, parse_utc
from .validator import parse_quantity


def _override_to_minor_units(amount: Decimal | int | float | str) -> int:
    dec = amount if isinstance(amount, Decimal) else Decimal(str(amount))
    return int((dec * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def normalize_event(
    raw: RawUsageEvent,
    *,
    batch_id: str,
    enricher: EventEnricher,
) -> NormalizedUsageEvent:
    """Produce a canonical NormalizedUsageEvent for downstream billing."""
    tenant_id = raw.tenant_id.strip().lower()
    metric = raw.metric.strip().lower()
    currency = raw.currency.strip().upper()
    idempotency_key = raw.idempotency_key.strip()

    occurred_at = parse_utc(raw.timestamp)
    period = billing_period_for_timestamp(occurred_at)

    raw_qty = parse_quantity(raw.quantity)
    quantity = enricher.scale_quantity(raw_qty, raw.unit)

    profile = enricher.profile_for(tenant_id)
    region = raw.region.strip().upper() if raw.region else profile.region

    override_minor: int | None = None
    if raw.unit_price_override is not None:
        override_minor = _override_to_minor_units(raw.unit_price_override)

    evt_id = event_fingerprint(tenant_id, idempotency_key, batch_id)
    return NormalizedUsageEvent(
        event_id=evt_id,
        batch_id=batch_id,
        tenant_id=tenant_id,
        metric=metric,
        quantity=quantity,
        occurred_at=occurred_at,
        billing_period=period,
        idempotency_key=idempotency_key,
        currency=currency,
        unit_price_override_minor=override_minor,
        region=region,
        tier=profile.tier,
        tax_exempt=profile.tax_exempt,
        metadata=dict(raw.metadata),
    )

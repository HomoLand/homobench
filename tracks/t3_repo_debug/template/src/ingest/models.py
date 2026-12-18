"""Data models for raw, rejected, and normalized usage events."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any


@dataclass(frozen=True)
class RawUsageEvent:
    """Inbound usage record submitted by upstream producers."""

    tenant_id: str
    metric: str
    quantity: Decimal | int | float | str
    timestamp: str | datetime
    idempotency_key: str
    currency: str = "USD"
    unit_price_override: Decimal | int | float | str | None = None
    region: str | None = None
    unit: str = "units"
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class NormalizedUsageEvent:
    """Validated, enriched, and normalized event passed to billing."""

    event_id: str
    batch_id: str
    tenant_id: str
    metric: str
    quantity: Decimal
    occurred_at: datetime
    billing_period: str
    idempotency_key: str
    currency: str
    unit_price_override_minor: int | None
    region: str
    tier: str
    tax_exempt: bool
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RejectedEvent:
    """Represents a raw event rejected during ingestion."""

    idempotency_key: str
    tenant_id: str
    reason: str


@dataclass
class IngestBatchResult:
    """Summary of processing a single ingestion batch."""

    batch_id: str
    accepted: list[NormalizedUsageEvent] = field(default_factory=list)
    duplicates: list[str] = field(default_factory=list)
    rejected: list[RejectedEvent] = field(default_factory=list)

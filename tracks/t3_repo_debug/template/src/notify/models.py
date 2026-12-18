"""Domain models for webhook endpoints, notifications, retries, and dead letters."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any


class NotificationStatus(str, Enum):
    """Lifecycle states of a webhook notification."""

    PENDING = "pending"
    RETRYING = "retrying"
    DELIVERED = "delivered"
    DEAD_LETTER = "dead_letter"


@dataclass(frozen=True)
class WebhookEndpoint:
    """Tenant webhook subscription configuration."""

    endpoint_id: str
    tenant_id: str
    url: str
    secret: str
    event_types: frozenset[str] = field(
        default_factory=lambda: frozenset(
            {"invoice.created", "invoice.updated", "invoice.finalized"}
        )
    )
    enabled: bool = True


@dataclass(frozen=True)
class DeliveryAttempt:
    """Immutable audit record of a single webhook delivery attempt."""

    attempt_number: int
    attempted_at: datetime
    success: bool
    status_code: int | None
    error: str | None = None


@dataclass
class NotificationRecord:
    """Tracks delivery state and attempt history for one event/endpoint pair."""

    notification_id: str
    event_id: str
    event_type: str
    tenant_id: str
    endpoint_id: str
    url: str
    payload: dict[str, Any]
    status: NotificationStatus = NotificationStatus.PENDING
    attempts: int = 0
    last_error: str | None = None
    next_attempt_at: datetime | None = None
    delivered_at: datetime | None = None
    history: list[DeliveryAttempt] = field(default_factory=list)


@dataclass(frozen=True)
class DeadLetterEntry:
    """Record stored when a notification permanently exhausts retries."""

    notification_id: str
    event_id: str
    tenant_id: str
    endpoint_id: str
    attempts: int
    reason: str
    dead_lettered_at: datetime
    payload: dict[str, Any]

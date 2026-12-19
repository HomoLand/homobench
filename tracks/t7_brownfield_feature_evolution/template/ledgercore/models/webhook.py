"""Webhook event and idempotency record models."""

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from ..utils.errors import ValidationError


@dataclass(frozen=True)
class WebhookEvent:
    """Inbound webhook event scoped to a tenant with an idempotency key."""

    event_id: str
    tenant_id: str
    event_type: str
    idempotency_key: str
    payload: dict[str, Any]
    received_date: date

    def __post_init__(self) -> None:
        if not self.tenant_id or not self.tenant_id.strip():
            raise ValidationError("WebhookEvent.tenant_id must be non-empty")
        if not self.idempotency_key or not self.idempotency_key.strip():
            raise ValidationError("WebhookEvent.idempotency_key must be non-empty")
        if not self.event_type or not self.event_type.strip():
            raise ValidationError("WebhookEvent.event_type must be non-empty")


@dataclass(frozen=True)
class WebhookRecord:
    """Persisted idempotency outcome keyed by (tenant_id, idempotency_key)."""

    tenant_id: str
    idempotency_key: str
    payload_hash: str
    event_type: str
    event_id: str
    response: dict[str, Any] = field(default_factory=dict)

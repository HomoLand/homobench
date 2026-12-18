"""Deterministic webhook JSON payload builders for billing events."""

from __future__ import annotations

from typing import Any

from ..billing.models import BillingEvent


def build_webhook_payload(event: BillingEvent) -> dict[str, Any]:
    """Build the canonical, retry-stable webhook payload for a billing event."""
    return {
        "event_id": event.event_id,
        "event_type": event.event_type,
        "seq": event.seq,
        "tenant_id": event.tenant_id,
        "invoice_id": event.invoice_id,
        "occurred_at": event.occurred_at.isoformat(),
        "data": dict(event.payload),
    }

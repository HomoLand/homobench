"""Deterministic identifiers and event fingerprinting helpers."""

from __future__ import annotations

import hashlib


def _short_digest(raw: str, length: int = 16) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:length]


def event_fingerprint(tenant_id: str, idempotency_key: str, batch_id: str = "") -> str:
    """Build a trace ID for an ingested event within its batch context."""
    material = f"{tenant_id.strip()}|{idempotency_key.strip()}|{batch_id.strip()}"
    return f"evt_{_short_digest(material, 16)}"


def invoice_id_for_period(tenant_id: str, period: str, currency: str) -> str:
    """Derive a stable invoice identifier for a tenant, billing period, and currency."""
    clean_tenant = tenant_id.strip().lower()
    clean_period = period.strip()
    clean_currency = currency.strip().upper()
    return f"inv_{clean_tenant}_{clean_period}_{clean_currency.lower()}"


def line_item_id(invoice_id: str, idempotency_key: str) -> str:
    """Derive a stable line-item identifier."""
    return f"li_{_short_digest(f'{invoice_id}|{idempotency_key}', 12)}"


def notification_id_for_event(billing_event_id: str, endpoint_id: str) -> str:
    """Derive a stable notification identifier for an event/endpoint pair."""
    return f"ntf_{_short_digest(f'{billing_event_id}|{endpoint_id}', 16)}"


def correlation_id(prefix: str, seed: str) -> str:
    """Generate a deterministic correlation identifier."""
    return f"{prefix}_{_short_digest(seed, 12)}"

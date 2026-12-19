"""FROZEN audit event schema (v1.0). Do NOT modify."""

from datetime import date
from typing import Any

AUDIT_SCHEMA_VERSION = "1.0"

REQUIRED_AUDIT_FIELDS: frozenset[str] = frozenset(
    {
        "schema_version",
        "event_id",
        "event_type",
        "tenant_id",
        "entity_type",
        "entity_id",
        "effective_date",
        "details",
    }
)


def build_audit_event(
    *,
    event_id: str,
    event_type: str,
    tenant_id: str,
    entity_type: str,
    entity_id: str,
    effective_date: date,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Construct a schema-conformant v1.0 audit event dictionary."""
    event = {
        "schema_version": AUDIT_SCHEMA_VERSION,
        "event_id": str(event_id),
        "event_type": str(event_type),
        "tenant_id": str(tenant_id),
        "entity_type": str(entity_type),
        "entity_id": str(entity_id),
        "effective_date": effective_date.isoformat(),
        "details": dict(details or {}),
    }
    validate_audit_event(event)
    return event


def validate_audit_event(event: dict[str, Any]) -> None:
    """Validate that an audit event matches the frozen v1.0 contract."""
    if not isinstance(event, dict):
        raise ValueError("Audit event must be a dict")
    if event.get("schema_version") != AUDIT_SCHEMA_VERSION:
        raise ValueError(f"Unsupported audit schema_version: {event.get('schema_version')!r}")
    missing = REQUIRED_AUDIT_FIELDS - set(event.keys())
    if missing:
        raise ValueError(f"Audit event missing required fields: {sorted(missing)}")
    if not isinstance(event["details"], dict):
        raise ValueError("Audit event details must be a dict")
    for field_name in ("event_id", "event_type", "tenant_id", "entity_type", "entity_id", "effective_date"):
        if not isinstance(event[field_name], str) or not event[field_name]:
            raise ValueError(f"Audit event field {field_name!r} must be a non-empty string")

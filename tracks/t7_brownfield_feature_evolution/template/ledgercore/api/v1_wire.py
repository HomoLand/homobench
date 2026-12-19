"""FROZEN legacy v1 JSON wire serializers. Do NOT modify."""

import json
from typing import Any

from ..models.credit_note import CreditNote
from ..models.invoice import Invoice
from ..models.subscription import Subscription

WIRE_SCHEMA_VERSION = "v1"


def serialize_subscription_v1(sub: Subscription) -> dict[str, Any]:
    """Serialize a Subscription into the frozen v1 wire schema."""
    return {
        "schema": WIRE_SCHEMA_VERSION,
        "subscription_id": sub.subscription_id,
        "tenant_id": sub.tenant_id,
        "plan_id": sub.plan_id,
        "quantity": sub.quantity,
        "currency": sub.currency,
        "status": sub.status,
        "current_period_start": sub.current_period_start.isoformat(),
        "current_period_end": sub.current_period_end.isoformat(),
        "billing_anchor_day": sub.billing_anchor_day,
    }


def serialize_invoice_v1(inv: Invoice) -> dict[str, Any]:
    """Serialize an Invoice into the frozen v1 wire schema."""
    return {
        "schema": WIRE_SCHEMA_VERSION,
        "invoice_id": inv.invoice_id,
        "tenant_id": inv.tenant_id,
        "subscription_id": inv.subscription_id,
        "currency": inv.currency,
        "status": inv.status,
        "issue_date": inv.issue_date.isoformat(),
        "period_start": inv.period_start.isoformat(),
        "period_end": inv.period_end.isoformat(),
        "subtotal_cents": inv.subtotal_cents,
        "discount_cents": inv.discount_cents,
        "tax_cents": inv.tax_cents,
        "total_cents": inv.total_cents,
        "line_count": len(inv.lines),
    }


def serialize_credit_note_v1(cn: CreditNote) -> dict[str, Any]:
    """Serialize a CreditNote into the frozen v1 wire schema."""
    return {
        "schema": WIRE_SCHEMA_VERSION,
        "credit_note_id": cn.credit_note_id,
        "invoice_id": cn.invoice_id,
        "tenant_id": cn.tenant_id,
        "currency": cn.currency,
        "status": cn.status,
        "issue_date": cn.issue_date.isoformat(),
        "net_cents": cn.net_cents,
        "tax_cents": cn.tax_cents,
        "total_cents": cn.total_cents,
        "settled": cn.settled,
    }


def dumps_v1(payload: dict[str, Any]) -> str:
    """Emit canonical JSON string for frozen v1 wire payloads."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))

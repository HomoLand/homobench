"""Domain models for pricing, invoices, line items, and billing events."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any


class InvoiceStatus(str, Enum):
    """Lifecycle states of a tenant invoice."""

    DRAFT = "draft"
    FINALIZED = "finalized"
    VOID = "void"


@dataclass(frozen=True)
class PriceRule:
    """Unit price definition in currency minor units for a metric."""

    metric: str
    currency: str
    unit_price_minor: int
    tier: str = "standard"
    included_quantity: Decimal = Decimal("0")


@dataclass(frozen=True)
class LineItem:
    """Computed invoice line item produced from a single normalized usage event."""

    line_item_id: str
    idempotency_key: str
    event_id: str
    metric: str
    quantity: Decimal
    unit_price_minor: int
    amount_minor: int
    currency: str
    occurred_at: datetime


@dataclass
class Invoice:
    """Mutable draft/finalized invoice aggregate for a tenant billing period."""

    invoice_id: str
    tenant_id: str
    billing_period: str
    currency: str
    region: str
    tax_exempt: bool
    status: InvoiceStatus = InvoiceStatus.DRAFT
    version: int = 0
    line_items: list[LineItem] = field(default_factory=list)
    subtotal_minor: int = 0
    tax_minor: int = 0
    total_minor: int = 0
    updated_at: datetime | None = None
    applied_keys: set[tuple[str, str]] = field(default_factory=set)

    @property
    def item_count(self) -> int:
        return len(self.line_items)


@dataclass(frozen=True)
class BillingEvent:
    """Immutable domain event emitted on invoice state changes."""

    event_id: str
    seq: int
    event_type: str
    tenant_id: str
    invoice_id: str
    occurred_at: datetime
    payload: dict[str, Any] = field(default_factory=dict)

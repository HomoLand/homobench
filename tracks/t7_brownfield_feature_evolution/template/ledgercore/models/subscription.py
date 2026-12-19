"""Subscription domain model."""

from dataclasses import dataclass, field
from datetime import date

from ..utils.errors import InvalidCycleError, ValidationError

VALID_SUBSCRIPTION_STATUSES = ("active", "canceled", "past_due")


@dataclass
class Subscription:
    """Represents a tenant's active or historical subscription to a catalog plan."""

    subscription_id: str
    tenant_id: str
    plan_id: str
    quantity: int
    currency: str
    status: str
    current_period_start: date
    current_period_end: date
    billing_anchor_day: int
    pending_plan_id: str | None = None
    pending_quantity: int | None = None
    pending_effective_date: date | None = None
    metadata: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if isinstance(self.quantity, bool) or self.quantity <= 0:
            raise ValidationError("Subscription quantity must be a positive integer")
        if self.status not in VALID_SUBSCRIPTION_STATUSES:
            raise ValidationError(f"Invalid subscription status: {self.status!r}")
        if self.current_period_start >= self.current_period_end:
            raise InvalidCycleError("current_period_start must be before current_period_end")
        if not 1 <= self.billing_anchor_day <= 31:
            raise ValidationError("billing_anchor_day must be between 1 and 31")
        self.currency = self.currency.strip().upper()

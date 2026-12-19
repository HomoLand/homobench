"""Tenant domain model."""

from dataclasses import dataclass, field

from ..utils.errors import ValidationError


@dataclass
class Tenant:
    """Represents a SaaS billing customer/tenant."""

    tenant_id: str
    name: str
    jurisdiction: str
    currency: str = "USD"
    tax_exempt: bool = False
    metadata: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.tenant_id or not self.tenant_id.strip():
            raise ValidationError("tenant_id must be non-empty")
        if not self.jurisdiction or not self.jurisdiction.strip():
            raise ValidationError("jurisdiction must be non-empty")
        if len(self.currency.strip()) != 3:
            raise ValidationError(f"Invalid currency: {self.currency!r}")
        self.currency = self.currency.strip().upper()
        self.jurisdiction = self.jurisdiction.strip().upper()

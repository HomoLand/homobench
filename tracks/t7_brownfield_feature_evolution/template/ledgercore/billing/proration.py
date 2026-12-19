"""Legacy stub for mid-cycle prorated plan upgrades and downgrades."""

from dataclasses import dataclass
from datetime import date

from ..catalog.overrides import OverrideRegistry
from ..models.invoice import Invoice, InvoiceLine
from ..models.subscription import Subscription
from ..storage.repository import InMemoryRepository
from ..tax.calculator import TaxCalculator
from .ledger import Ledger


@dataclass(frozen=True)
class PlanChangeResult:
    """Outcome of ``change_subscription_plan``."""

    subscription: Subscription
    invoice: Invoice | None
    scheduled: bool
    net_subtotal_cents: int
    discount_cents: int
    tax_cents: int
    total_cents: int
    credit_balance_delta_cents: int
    lines: tuple[InvoiceLine, ...]


class ProrationEngine:
    """Legacy stub: mid-cycle proration is not implemented in v1."""

    def __init__(
        self,
        repo: InMemoryRepository,
        tax_calculator: TaxCalculator,
        ledger: Ledger,
        override_registry: OverrideRegistry,
    ) -> None:
        self._repo = repo
        self._tax = tax_calculator
        self._ledger = ledger
        self._overrides = override_registry

    def change_subscription_plan(
        self,
        subscription_id: str,
        new_plan_id: str,
        effective_date: date,
        *,
        new_quantity: int | None = None,
        immediate: bool = True,
        coupon_code: str | None = None,
    ) -> PlanChangeResult:
        raise NotImplementedError("Mid-cycle proration is not implemented in v1")

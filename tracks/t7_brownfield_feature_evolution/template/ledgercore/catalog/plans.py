"""Subscription plan catalog helpers."""

from ..models.plan import Plan
from ..storage.repository import InMemoryRepository
from ..utils.errors import NotFoundError


class PlanCatalog:
    """Repository-backed registry of catalog subscription plans."""

    def __init__(self, repo: InMemoryRepository) -> None:
        self._repo = repo

    def register(self, plan: Plan) -> Plan:
        with self._repo.lock:
            self._repo.plans[plan.plan_id] = plan
            return plan

    def get(self, plan_id: str) -> Plan:
        with self._repo.lock:
            plan = self._repo.plans.get(plan_id)
            if plan is None:
                raise NotFoundError(f"Unknown plan: {plan_id}")
            return plan

    def list_all(self) -> list[Plan]:
        with self._repo.lock:
            return [self._repo.plans[k] for k in sorted(self._repo.plans)]

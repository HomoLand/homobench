"""Exact rational tax snapshot capture and per-line tax allocation."""

from collections.abc import Sequence
from datetime import date
from fractions import Fraction

from ..models.invoice import TaxSnapshot
from ..storage.repository import InMemoryRepository
from ..utils.errors import NotFoundError
from ..utils.rounding import allocate_largest_remainder, round_half_even
from .rules import select_effective_rule


class TaxCalculator:
    """Resolves date-versioned tax rates and produces locked TaxSnapshots."""

    def __init__(self, repo: InMemoryRepository) -> None:
        self._repo = repo

    def snapshot_for(
        self,
        jurisdiction: str,
        target_date: date,
        *,
        tax_exempt: bool = False,
    ) -> TaxSnapshot:
        code = jurisdiction.strip().upper()
        if tax_exempt:
            return TaxSnapshot(
                jurisdiction=code,
                rule_id="tax_exempt",
                rate=Fraction(0, 1),
                effective_date=target_date,
                tax_exempt=True,
            )
        with self._repo.lock:
            rule = select_effective_rule(list(self._repo.tax_rules.values()), code, target_date)
            if rule is not None:
                return TaxSnapshot(
                    jurisdiction=code,
                    rule_id=rule.rule_id,
                    rate=rule.rate,
                    effective_date=target_date,
                    tax_exempt=False,
                )
            jur = self._repo.jurisdictions.get(code)
            if jur is None:
                raise NotFoundError(f"Unknown tax jurisdiction: {code}")
            return TaxSnapshot(
                jurisdiction=code,
                rule_id=f"default:{code}",
                rate=jur.default_rate,
                effective_date=target_date,
                tax_exempt=False,
            )

    @staticmethod
    def compute_tax_cents(net_cents: int, snapshot: TaxSnapshot) -> int:
        if snapshot.tax_exempt or snapshot.rate == 0 or net_cents == 0:
            return 0
        return round_half_even(Fraction(net_cents, 1) * snapshot.rate)

    @classmethod
    def allocate_line_taxes(
        cls,
        lines: Sequence[tuple[str, int]],
        snapshot: TaxSnapshot,
    ) -> tuple[dict[str, int], int]:
        """Compute total tax on sum of line nets and allocate across lines via largest-remainder."""
        if not lines:
            return {}, 0
        total_net = sum(amount for _, amount in lines)
        total_tax = cls.compute_tax_cents(total_net, snapshot)
        if snapshot.tax_exempt or snapshot.rate == 0 or total_tax == 0:
            return {line_id: 0 for line_id, _ in lines}, 0
        targets = [(line_id, Fraction(amount, 1) * snapshot.rate) for line_id, amount in lines]
        allocated = allocate_largest_remainder(targets, total_cents=total_tax)
        return allocated, total_tax

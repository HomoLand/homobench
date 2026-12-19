"""Date-versioned tax rate rules."""

from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from ..utils.errors import ValidationError
from ..utils.rounding import to_fraction


@dataclass(frozen=True)
class TaxRule:
    """Effective-dated tax rate rule for a jurisdiction on [effective_from, effective_until)."""

    rule_id: str
    jurisdiction: str
    rate: Fraction
    effective_from: date
    effective_until: date | None = None
    description: str = ""

    def __post_init__(self) -> None:
        if not self.rule_id or not self.rule_id.strip():
            raise ValidationError("TaxRule.rule_id must be non-empty")
        if not self.jurisdiction or not self.jurisdiction.strip():
            raise ValidationError("TaxRule.jurisdiction must be non-empty")
        rate = to_fraction(self.rate)
        if rate < 0:
            raise ValidationError("TaxRule.rate must be non-negative")
        if self.effective_until is not None and self.effective_from >= self.effective_until:
            raise ValidationError("TaxRule effective_from must be before effective_until")
        object.__setattr__(self, "jurisdiction", self.jurisdiction.strip().upper())
        object.__setattr__(self, "rate", rate)

    def is_effective_on(self, target_date: date) -> bool:
        if target_date < self.effective_from:
            return False
        if self.effective_until is not None and target_date >= self.effective_until:
            return False
        return True


def select_effective_rule(
    rules: list[TaxRule],
    jurisdiction: str,
    target_date: date,
) -> TaxRule | None:
    """Return the active tax rule for ``jurisdiction`` on ``target_date`` (latest effective_from wins)."""
    code = jurisdiction.strip().upper()
    matching = [
        rule
        for rule in rules
        if rule.jurisdiction == code and rule.is_effective_on(target_date)
    ]
    if not matching:
        return None
    matching.sort(key=lambda r: (r.effective_from, r.rule_id), reverse=True)
    return matching[0]

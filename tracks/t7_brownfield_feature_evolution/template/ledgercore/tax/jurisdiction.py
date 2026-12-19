"""Tax jurisdiction metadata."""

from dataclasses import dataclass
from fractions import Fraction

from ..utils.errors import ValidationError
from ..utils.rounding import to_fraction


@dataclass(frozen=True)
class Jurisdiction:
    """Represents a tax jurisdiction and its default fallback tax rate."""

    code: str
    name: str
    default_rate: Fraction = Fraction(0, 1)

    def __post_init__(self) -> None:
        if not self.code or not self.code.strip():
            raise ValidationError("Jurisdiction code must be non-empty")
        rate = to_fraction(self.default_rate)
        if rate < 0:
            raise ValidationError("Jurisdiction default_rate must be non-negative")
        object.__setattr__(self, "code", self.code.strip().upper())
        object.__setattr__(self, "default_rate", rate)

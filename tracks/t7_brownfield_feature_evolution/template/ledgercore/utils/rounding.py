"""Exact rational rounding and largest-remainder allocation helpers."""

from collections.abc import Sequence
from fractions import Fraction
import math

from .errors import ValidationError


def to_fraction(value: Fraction | int | str) -> Fraction:
    """Convert an exact scalar (int, Fraction, or decimal/rational string) to Fraction."""
    if isinstance(value, bool):
        raise ValidationError("Boolean values are not valid numeric quantities")
    if isinstance(value, Fraction):
        return value
    if isinstance(value, int):
        return Fraction(value, 1)
    if isinstance(value, str):
        return Fraction(value.strip())
    raise ValidationError(f"Unsupported exact numeric type: {type(value).__name__}")


def round_half_even(value: Fraction | int) -> int:
    """Round an exact rational number to the nearest integer using HALF_EVEN."""
    if isinstance(value, bool):
        raise ValidationError("Boolean values cannot be rounded")
    frac = value if isinstance(value, Fraction) else Fraction(value, 1)
    negative = frac.numerator < 0
    num = -frac.numerator if negative else frac.numerator
    den = frac.denominator
    quotient, remainder = divmod(num, den)
    twice_rem = remainder * 2
    if twice_rem > den or (twice_rem == den and quotient % 2 == 1):
        quotient += 1
    return -quotient if negative else quotient


def allocate_largest_remainder(
    targets: Sequence[tuple[str, Fraction]],
    total_cents: int | None = None,
) -> dict[str, int]:
    """Allocate exact rational amounts to integer cents via largest-remainder.

    Tie-breaker: ascending lexicographical ``line_id`` order.
    Guarantees that the returned integer values sum exactly to ``total_cents``
    (or ``round_half_even(sum(targets))`` when ``total_cents`` is omitted).
    """
    if not targets:
        if total_cents not in (None, 0):
            raise ValidationError("Cannot allocate non-zero total across empty targets")
        return {}
    seen: set[str] = set()
    normalized: list[tuple[str, Fraction]] = []
    exact_sum = Fraction(0, 1)
    for line_id, value in targets:
        if line_id in seen:
            raise ValidationError(f"Duplicate line_id in allocation: {line_id}")
        seen.add(line_id)
        frac = to_fraction(value)
        normalized.append((line_id, frac))
        exact_sum += frac

    if total_cents is None:
        target_total = round_half_even(exact_sum)
    else:
        if isinstance(total_cents, bool) or not isinstance(total_cents, int):
            raise ValidationError("total_cents must be an integer")
        target_total = total_cents

    floors: dict[str, int] = {}
    remainders: list[tuple[Fraction, str]] = []
    floor_sum = 0
    for line_id, frac in normalized:
        floored = math.floor(frac)
        floors[line_id] = floored
        floor_sum += floored
        remainders.append((frac - floored, line_id))

    shortfall = target_total - floor_sum
    if shortfall > 0:
        remainders.sort(key=lambda item: (-item[0], item[1]))
        count = len(remainders)
        for idx in range(shortfall):
            _, line_id = remainders[idx % count]
            floors[line_id] += 1
    elif shortfall < 0:
        remainders.sort(key=lambda item: (item[0], item[1]))
        count = len(remainders)
        for idx in range(-shortfall):
            _, line_id = remainders[idx % count]
            floors[line_id] -= 1

    return floors


def allocate_proportional(
    total_cents: int,
    weights: Sequence[tuple[str, Fraction | int]],
) -> dict[str, int]:
    """Allocate ``total_cents`` proportionally to non-negative weights."""
    if isinstance(total_cents, bool) or not isinstance(total_cents, int):
        raise ValidationError("total_cents must be an integer")
    if not weights:
        if total_cents != 0:
            raise ValidationError("Cannot allocate non-zero total with empty weights")
        return {}
    frac_weights = [(line_id, to_fraction(w)) for line_id, w in weights]
    if any(w < 0 for _, w in frac_weights):
        raise ValidationError("Allocation weights must be non-negative")
    weight_sum = sum((w for _, w in frac_weights), Fraction(0, 1))
    if weight_sum == 0:
        if total_cents != 0:
            raise ValidationError("Cannot allocate non-zero total with zero weight sum")
        return {line_id: 0 for line_id, _ in frac_weights}
    targets = [(line_id, Fraction(total_cents, 1) * w / weight_sum) for line_id, w in frac_weights]
    return allocate_largest_remainder(targets, total_cents=total_cents)

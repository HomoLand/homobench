"""Calendar billing cycle math handling 28/29/30/31-day months and leap years."""

import calendar
from collections.abc import Iterable
from datetime import date

from ..utils.errors import InvalidCycleError, ValidationError


def days_in_month(year: int, month: int) -> int:
    """Return exact calendar day count for ``(year, month)``."""
    return calendar.monthrange(year, month)[1]


def add_months(start: date, months: int, anchor_day: int | None = None) -> date:
    """Advance ``start`` by ``months`` calendar months, clamping to month-end using ``anchor_day``."""
    if isinstance(months, bool) or months < 0:
        raise ValidationError("months must be a non-negative integer")
    target_day = anchor_day if anchor_day is not None else start.day
    if not 1 <= target_day <= 31:
        raise ValidationError("anchor_day must be between 1 and 31")
    total_months = (start.month - 1) + months
    year = start.year + total_months // 12
    month = (total_months % 12) + 1
    day = min(target_day, days_in_month(year, month))
    return date(year, month, day)


def add_years(start: date, years: int, anchor_day: int | None = None) -> date:
    """Advance ``start`` by ``years`` calendar years, clamping Feb 29 -> Feb 28 in non-leap years."""
    if isinstance(years, bool) or years < 0:
        raise ValidationError("years must be a non-negative integer")
    target_day = anchor_day if anchor_day is not None else start.day
    year = start.year + years
    day = min(target_day, days_in_month(year, start.month))
    return date(year, start.month, day)


def cycle_end(start: date, billing_period: str, anchor_day: int | None = None) -> date:
    """Compute exclusive end date of one billing cycle starting at ``start``."""
    if billing_period == "monthly":
        return add_months(start, 1, anchor_day=anchor_day)
    if billing_period == "annual":
        return add_years(start, 1, anchor_day=anchor_day)
    raise InvalidCycleError(f"Unsupported billing_period: {billing_period!r}")


def cycle_total_days(period_start: date, period_end: date) -> int:
    """Return exact calendar day count for half-open interval [period_start, period_end)."""
    delta = (period_end - period_start).days
    if delta <= 0:
        raise InvalidCycleError(
            f"Cycle period_start ({period_start}) must be before period_end ({period_end})"
        )
    return delta


def split_interval_by_dates(
    start: date,
    end: date,
    boundaries: Iterable[date],
) -> list[tuple[date, date]]:
    """Split half-open interval [start, end) at any boundary date strictly inside (start, end)."""
    if start >= end:
        raise InvalidCycleError(f"Invalid interval [{start}, {end})")
    cuts = sorted({d for d in boundaries if start < d < end})
    points = [start, *cuts, end]
    return [(points[i], points[i + 1]) for i in range(len(points) - 1)]

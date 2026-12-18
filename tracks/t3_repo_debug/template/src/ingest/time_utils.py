"""ISO-8601 timestamp parsing and UTC billing period helpers."""

from __future__ import annotations

from datetime import datetime, timezone

from ..common.errors import ValidationError


def parse_utc(value: str | datetime) -> datetime:
    """Parse an ISO-8601 timestamp string or datetime into UTC."""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValidationError("Timestamp must not be empty")
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError as exc:
            raise ValidationError(f"Invalid ISO-8601 timestamp: {value!r}") from exc
    else:
        raise ValidationError(f"Unsupported timestamp type: {type(value).__name__}")

    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def billing_period_for_timestamp(ts: datetime) -> str:
    """Return YYYY-MM billing period string in UTC for a timestamp."""
    utc_ts = parse_utc(ts)
    return f"{utc_ts.year:04d}-{utc_ts.month:02d}"

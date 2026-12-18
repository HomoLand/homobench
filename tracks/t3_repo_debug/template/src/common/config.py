"""Service configuration defaults for MeterFlow."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ServiceConfig:
    """Central runtime configuration shared across subsystems."""

    default_currency: str = "USD"
    max_batch_size: int = 500
    max_delivery_attempts: int = 3
    retry_backoff_seconds: tuple[int, ...] = (10, 30, 90)
    event_bus_poll_limit: int = 100
    webhook_timeout_seconds: int = 5
    webhook_max_skew_seconds: int = 300
    default_tax_region: str = "US-CA"
    supported_currencies: frozenset[str] = field(
        default_factory=lambda: frozenset(
            {"USD", "EUR", "GBP", "JPY", "KRW", "BHD", "KWD"}
        )
    )

    def backoff_delay_for_attempt(self, attempt_number: int) -> int:
        """Return backoff delay in seconds after the given 1-based attempt number."""
        if attempt_number <= 0:
            return self.retry_backoff_seconds[0]
        index = min(attempt_number - 1, len(self.retry_backoff_seconds) - 1)
        return self.retry_backoff_seconds[index]

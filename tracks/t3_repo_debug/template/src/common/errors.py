"""Domain exception hierarchy for MeterFlow."""

from __future__ import annotations


class MeterFlowError(Exception):
    """Base exception for all MeterFlow errors."""


class ValidationError(MeterFlowError):
    """Raised when an incoming usage event or payload fails schema validation."""


class CurrencyError(MeterFlowError):
    """Raised when an unsupported or mismatched currency code is encountered."""


class DuplicateEventError(MeterFlowError):
    """Raised when a duplicate event is rejected by strict deduplication."""


class InvoiceNotFoundError(MeterFlowError):
    """Raised when an invoice lookup fails."""


class DeliveryError(MeterFlowError):
    """Raised on transient or permanent webhook delivery failures."""

    def __init__(self, message: str, *, status_code: int | None = None, retryable: bool = True) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


class NotificationStateError(MeterFlowError):
    """Raised when an invalid notification lifecycle transition is attempted."""

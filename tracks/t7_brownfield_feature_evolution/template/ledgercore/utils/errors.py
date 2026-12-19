"""Typed domain exceptions for LedgerCore."""


class LedgerCoreError(Exception):
    """Base exception for all LedgerCore domain errors."""


class NotFoundError(LedgerCoreError):
    """Raised when a requested domain entity does not exist."""


class ValidationError(LedgerCoreError):
    """Raised when an input value violates domain invariants."""


class CurrencyMismatchError(LedgerCoreError):
    """Raised when money or ledger operations mix currencies."""


class InvalidCycleError(LedgerCoreError):
    """Raised when billing cycle dates or effective dates are invalid."""


class OverRefundError(LedgerCoreError):
    """Raised when credit notes would exceed an invoice's refundable balance."""


class CreditNoteLockedError(LedgerCoreError):
    """Raised when attempting to void a settled credit note."""


class OverrideOverlapError(LedgerCoreError):
    """Raised when tenant rate overrides overlap for the same tenant and plan."""


class IdempotencyConflictError(LedgerCoreError):
    """Raised when a webhook idempotency key is reused with a different payload hash."""


class CouponExpiredError(LedgerCoreError):
    """Raised when a coupon is expired relative to the effective billing date."""


class CouponExhaustedError(LedgerCoreError):
    """Raised when a coupon has reached its redemption limit."""


class InvoiceStateError(LedgerCoreError):
    """Raised when an operation is illegal for the invoice's current state."""

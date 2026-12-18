"""Account storage and balance mutation primitives."""

from __future__ import annotations

from .models import (
    Account,
    AccountNotFoundError,
    DuplicateAccountError,
    InsufficientFundsError,
    InvariantViolationError,
    ValidationError,
)


class AccountStore:
    """In-memory store for ledger accounts."""

    def __init__(self) -> None:
        self._accounts: dict[str, Account] = {}

    def create_account(
        self,
        account_id: str,
        currency: str = "USD",
        *,
        allow_overdraft: bool = False,
    ) -> Account:
        if not account_id or not isinstance(account_id, str):
            raise ValidationError("account_id must be a non-empty string")
        if not currency or not isinstance(currency, str):
            raise ValidationError("currency must be a non-empty string")
        if account_id in self._accounts:
            raise DuplicateAccountError(f"Account already exists: {account_id}")
        account = Account(
            account_id=account_id,
            currency=currency,
            allow_overdraft=allow_overdraft,
        )
        self._accounts[account_id] = account
        return account.copy()

    def get_account(self, account_id: str) -> Account:
        account = self._accounts.get(account_id)
        if account is None:
            raise AccountNotFoundError(f"Account not found: {account_id}")
        return account.copy()

    def has_account(self, account_id: str) -> bool:
        return account_id in self._accounts

    def list_accounts(self) -> list[Account]:
        return [acc.copy() for acc in self._accounts.values()]

    def reserve(self, account_id: str, amount_cents: int) -> Account:
        if isinstance(amount_cents, bool) or not isinstance(amount_cents, int) or amount_cents <= 0:
            raise ValidationError("amount_cents must be a positive integer")
        account = self._accounts.get(account_id)
        if account is None:
            raise AccountNotFoundError(f"Account not found: {account_id}")
        if not account.allow_overdraft and account.available_cents < amount_cents:
            raise InsufficientFundsError(f"Insufficient available funds: {account_id}")
        account.held_cents += amount_cents
        return account.copy()

    def release(self, account_id: str, amount_cents: int) -> Account:
        if isinstance(amount_cents, bool) or not isinstance(amount_cents, int) or amount_cents < 0:
            raise ValidationError("amount_cents must be a non-negative integer")
        account = self._accounts.get(account_id)
        if account is None:
            raise AccountNotFoundError(f"Account not found: {account_id}")
        if account.held_cents < amount_cents:
            raise InvariantViolationError(
                f"Cannot release {amount_cents} cents from {account_id} "
                f"with held_cents={account.held_cents}"
            )
        account.held_cents -= amount_cents
        return account.copy()

    def apply_posted_delta(self, account_id: str, delta_cents: int) -> Account:
        if isinstance(delta_cents, bool) or not isinstance(delta_cents, int):
            raise ValidationError("delta_cents must be an integer")
        account = self._accounts.get(account_id)
        if account is None:
            raise AccountNotFoundError(f"Account not found: {account_id}")
        new_posted = account.posted_cents + delta_cents
        new_available = new_posted - account.held_cents
        if not account.allow_overdraft and (new_posted < 0 or new_available < 0):
            raise InsufficientFundsError(f"Insufficient funds in account: {account_id}")
        account.posted_cents = new_posted
        return account.copy()

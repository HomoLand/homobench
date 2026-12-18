"""Account storage and balance mutation primitives."""

from __future__ import annotations

from .models import (
    Account,
    AccountNotFoundError,
    DuplicateAccountError,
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
        if amount_cents <= 0:
            raise ValidationError("amount_cents must be positive")
        account = self._accounts.get(account_id)
        if account is None:
            raise AccountNotFoundError(f"Account not found: {account_id}")
        # BUG: does not enforce non-overdraft check when reserving funds.
        account.held_cents += amount_cents
        return account.copy()

    def release(self, account_id: str, amount_cents: int) -> Account:
        if amount_cents < 0:
            raise ValidationError("amount_cents cannot be negative")
        account = self._accounts.get(account_id)
        if account is None:
            raise AccountNotFoundError(f"Account not found: {account_id}")
        # BUG: does not prevent held_cents from going negative.
        account.held_cents -= amount_cents
        return account.copy()

    def apply_posted_delta(self, account_id: str, delta_cents: int) -> Account:
        account = self._accounts.get(account_id)
        if account is None:
            raise AccountNotFoundError(f"Account not found: {account_id}")
        # BUG: does not enforce non-overdraft check on debiting available balance.
        account.posted_cents += delta_cents
        return account.copy()

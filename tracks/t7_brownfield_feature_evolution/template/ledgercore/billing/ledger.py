"""Double-entry ledger enforcing strict per-transaction, per-currency zero-sum invariant."""

from collections import defaultdict
from collections.abc import Sequence
from datetime import date

from ..models.ledger_entry import LedgerEntry
from ..storage.repository import InMemoryRepository
from ..utils.errors import ValidationError


class Ledger:
    """Repository-backed double-entry journal."""

    def __init__(self, repo: InMemoryRepository) -> None:
        self._repo = repo

    def post_journal(
        self,
        *,
        tx_id: str,
        tenant_id: str,
        currency: str,
        effective_date: date,
        reference_type: str,
        reference_id: str,
        postings: Sequence[tuple[str, str, int, str]],
    ) -> list[LedgerEntry]:
        """Atomically record balanced debit/credit postings for one currency.

        Each posting tuple is ``(account, side, amount_cents, description)``.
        Zero-amount postings are skipped; negative amounts raise ``ValidationError``.
        """
        norm_currency = currency.strip().upper()
        debit_total = 0
        credit_total = 0
        nonzero: list[tuple[str, str, int, str]] = []

        for account, side, amount_cents, description in postings:
            if isinstance(amount_cents, bool) or not isinstance(amount_cents, int) or amount_cents < 0:
                raise ValidationError(f"Posting amount_cents must be non-negative int, got {amount_cents!r}")
            if amount_cents == 0:
                continue
            if side == "debit":
                debit_total += amount_cents
            elif side == "credit":
                credit_total += amount_cents
            else:
                raise ValidationError(f"Invalid ledger side: {side!r}")
            nonzero.append((account, side, amount_cents, description))

        if debit_total != credit_total:
            raise ValidationError(
                f"Unbalanced journal {tx_id} ({norm_currency}): debits={debit_total} credits={credit_total}"
            )
        if not nonzero:
            return []

        created: list[LedgerEntry] = []
        with self._repo.lock:
            for account, side, amount_cents, description in nonzero:
                entry = LedgerEntry(
                    entry_id=self._repo.next_id("le"),
                    tx_id=tx_id,
                    tenant_id=tenant_id,
                    account=account,
                    side=side,
                    amount_cents=amount_cents,
                    currency=norm_currency,
                    effective_date=effective_date,
                    reference_type=reference_type,
                    reference_id=reference_id,
                    description=description,
                )
                self._repo.ledger_entries.append(entry)
                created.append(entry)
        return created

    def entries(
        self,
        *,
        reference_id: str | None = None,
        tenant_id: str | None = None,
    ) -> list[LedgerEntry]:
        with self._repo.lock:
            return [
                entry
                for entry in self._repo.ledger_entries
                if (reference_id is None or entry.reference_id == reference_id)
                and (tenant_id is None or entry.tenant_id == tenant_id)
            ]

    def audit_zero_sum(self) -> bool:
        """Verify sum(debits) == sum(credits) for EVERY (tx_id, currency) pair."""
        totals: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
        with self._repo.lock:
            for entry in self._repo.ledger_entries:
                bucket = totals[(entry.tx_id, entry.currency)]
                if entry.side == "debit":
                    bucket[0] += entry.amount_cents
                else:
                    bucket[1] += entry.amount_cents
        return all(debits == credits for debits, credits in totals.values())

    def assert_balanced(self) -> None:
        if not self.audit_zero_sum():
            raise ValidationError("Double-entry ledger zero-sum invariant violated")

    def trial_balance(
        self,
        *,
        tenant_id: str | None = None,
        currency: str | None = None,
    ) -> dict[str, dict[str, int]]:
        """Aggregate debit/credit totals per account (and optional tenant/currency filter)."""
        norm_currency = currency.strip().upper() if currency else None
        result: dict[str, dict[str, int]] = {}
        with self._repo.lock:
            for entry in self._repo.ledger_entries:
                if tenant_id is not None and entry.tenant_id != tenant_id:
                    continue
                if norm_currency is not None and entry.currency != norm_currency:
                    continue
                acct = result.setdefault(entry.account, {"debit": 0, "credit": 0, "net": 0})
                acct[entry.side] += entry.amount_cents
                acct["net"] = acct["debit"] - acct["credit"]
        return result

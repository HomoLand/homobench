"""Legacy stub for retroactive credit notes and credit note voiding."""

from collections.abc import Sequence
from datetime import date

from ..models.credit_note import CreditNote
from ..storage.repository import InMemoryRepository
from .ledger import Ledger


class CreditNoteEngine:
    """Legacy stub: retroactive credit notes are not implemented in v1."""

    def __init__(self, repo: InMemoryRepository, ledger: Ledger) -> None:
        self._repo = repo
        self._ledger = ledger

    def issue_credit_note(
        self,
        invoice_id: str,
        *,
        issue_date: date | None = None,
        amount_cents: int | None = None,
        line_ids: Sequence[str] | None = None,
        reason: str = "",
        settled: bool = False,
    ) -> CreditNote:
        raise NotImplementedError("Retroactive credit notes are not implemented in v1")

    def void_credit_note(
        self,
        credit_note_id: str,
        *,
        void_date: date | None = None,
    ) -> CreditNote:
        raise NotImplementedError("Credit note voiding is not implemented in v1")

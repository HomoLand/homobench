"""Hidden evaluation tests for the double-entry ledger & hold settlement engine."""

from __future__ import annotations

import dataclasses
import threading
import unittest

from src.accounts import AccountStore
from src.engine import SettlementEngine
from src.holds import HoldStore
from src.ledger import LedgerStore
from src.models import (
    Account,
    AccountNotFoundError,
    DuplicateAccountError,
    Hold,
    HoldNotFoundError,
    HoldStatus,
    IdempotencyConflictError,
    InsufficientFundsError,
    InvalidHoldStateError,
    InvariantViolationError,
    JournalEntry,
    Posting,
    TransactionKind,
    ValidationError,
)


class _FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class TestSettlementContracts(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = _FakeClock(100.0)
        self.engine = SettlementEngine(clock=self.clock)
        self.engine.create_account("alice", "USD")
        self.engine.create_account("merchant", "USD")
        self.engine.create_account("bob", "USD")

    def test_models_dataclass_field_order_preserved(self) -> None:
        self.assertEqual(
            [f.name for f in dataclasses.fields(Account)],
            ["account_id", "currency", "allow_overdraft", "posted_cents", "held_cents"],
        )
        self.assertEqual(
            [f.name for f in dataclasses.fields(Hold)],
            [
                "hold_id",
                "idempotency_key",
                "source_account_id",
                "destination_account_id",
                "currency",
                "amount_cents",
                "captured_cents",
                "status",
                "created_at",
                "expires_at",
                "metadata",
            ],
        )
        self.assertEqual(
            [f.name for f in dataclasses.fields(Posting)],
            ["seq", "entry_id", "account_id", "amount_cents", "currency"],
        )
        self.assertEqual(
            [f.name for f in dataclasses.fields(JournalEntry)],
            [
                "entry_id",
                "seq",
                "kind",
                "idempotency_key",
                "hold_id",
                "created_at",
                "currency",
                "postings",
                "metadata",
            ],
        )

    def test_transfer_cannot_spend_held_funds(self) -> None:
        self.engine.fund("alice", 1000)
        self.engine.create_hold(
            "alice", "merchant", 700, idempotency_key="h1", ttl_seconds=60
        )
        with self.assertRaises(InsufficientFundsError):
            self.engine.transfer("alice", "bob", 400)

        alice = self.engine.get_account("alice")
        self.assertEqual(alice.posted_cents, 1000)
        self.assertEqual(alice.held_cents, 700)
        self.assertEqual(alice.available_cents, 300)
        self.assertEqual(len(self.engine.get_audit_log()), 1)

        # Spending within available_cents succeeds.
        self.engine.transfer("alice", "bob", 300)
        self.assertEqual(self.engine.get_account("alice").available_cents, 0)
        self.assertEqual(self.engine.get_account("bob").posted_cents, 300)
        self.assertTrue(self.engine.verify_invariants())

    def test_account_store_enforces_overdraft_and_non_negative_held(self) -> None:
        store = AccountStore()
        store.create_account("user", "USD", allow_overdraft=False)
        store.create_account("sys", "USD", allow_overdraft=True)
        store.apply_posted_delta("user", 500)

        with self.assertRaises(InsufficientFundsError):
            store.reserve("user", 600)
        store.reserve("user", 300)
        with self.assertRaises(InsufficientFundsError):
            store.apply_posted_delta("user", -250)
        with self.assertRaises(InvariantViolationError):
            store.release("user", 400)

        # Overdraft account may go negative.
        store.apply_posted_delta("sys", -1000)
        self.assertEqual(store.get_account("sys").posted_cents, -1000)

    def test_partial_capture_releases_entire_hold_remainder(self) -> None:
        self.engine.fund("alice", 1000)
        hold = self.engine.create_hold(
            "alice", "merchant", 600, idempotency_key="partial-1", ttl_seconds=60
        )
        entry = self.engine.capture_hold(
            hold.hold_id, 250, metadata={"reason": "partial"}
        )
        self.assertEqual(entry.kind, TransactionKind.CAPTURE)
        self.assertEqual(entry.hold_id, hold.hold_id)

        alice = self.engine.get_account("alice")
        merchant = self.engine.get_account("merchant")
        updated = self.engine.get_hold(hold.hold_id)
        self.assertEqual(alice.posted_cents, 750)
        self.assertEqual(alice.held_cents, 0)
        self.assertEqual(alice.available_cents, 750)
        self.assertEqual(merchant.posted_cents, 250)
        self.assertEqual(updated.status, HoldStatus.CAPTURED)
        self.assertEqual(updated.captured_cents, 250)
        self.assertTrue(self.engine.verify_invariants())

    def test_capture_validation_and_invalid_state_guards(self) -> None:
        self.engine.fund("alice", 1000)
        hold = self.engine.create_hold(
            "alice", "merchant", 400, idempotency_key="cap-val", ttl_seconds=60
        )
        with self.assertRaises(ValidationError):
            self.engine.capture_hold(hold.hold_id, 401)
        with self.assertRaises(ValidationError):
            self.engine.capture_hold(hold.hold_id, 0)
        with self.assertRaises(ValidationError):
            self.engine.capture_hold(hold.hold_id, -10)

        # Hold remains untouched after failed captures.
        self.assertEqual(self.engine.get_hold(hold.hold_id).status, HoldStatus.ACTIVE)
        self.assertEqual(self.engine.get_account("alice").held_cents, 400)
        self.assertEqual(len(self.engine.get_audit_log()), 1)

        # Double capture rejected.
        self.engine.capture_hold(hold.hold_id, 400)
        with self.assertRaises(InvalidHoldStateError):
            self.engine.capture_hold(hold.hold_id, 100)
        with self.assertRaises(InvalidHoldStateError):
            self.engine.void_hold(hold.hold_id)

        # Capture voided hold rejected.
        hold2 = self.engine.create_hold(
            "alice", "merchant", 100, idempotency_key="cap-void", ttl_seconds=60
        )
        self.engine.void_hold(hold2.hold_id)
        with self.assertRaises(InvalidHoldStateError):
            self.engine.capture_hold(hold2.hold_id, 50)
        with self.assertRaises(InvalidHoldStateError):
            self.engine.void_hold(hold2.hold_id)
        self.assertTrue(self.engine.verify_invariants())

    def test_expired_hold_inclusive_boundary_reclamation(self) -> None:
        self.engine.fund("alice", 1000)
        hold = self.engine.create_hold(
            "alice", "merchant", 500, idempotency_key="exp-1", ttl_seconds=60
        )
        self.assertEqual(hold.expires_at, 160.0)

        # Just before boundary: still active.
        self.clock.now = 159.999
        self.assertEqual(self.engine.reclaim_expired(), [])
        self.assertEqual(self.engine.get_hold(hold.hold_id).status, HoldStatus.ACTIVE)
        self.assertEqual(self.engine.get_account("alice").held_cents, 500)

        # Exactly at boundary (now == expires_at): must reclaim.
        self.clock.now = 160.0
        reclaimed = self.engine.reclaim_expired()
        self.assertEqual([h.hold_id for h in reclaimed], [hold.hold_id])
        self.assertEqual(reclaimed[0].status, HoldStatus.EXPIRED)
        self.assertEqual(self.engine.get_hold(hold.hold_id).status, HoldStatus.EXPIRED)
        self.assertEqual(self.engine.get_account("alice").held_cents, 0)
        self.assertEqual(self.engine.get_account("alice").available_cents, 1000)

        # Calling again is a no-op.
        self.assertEqual(self.engine.reclaim_expired(), [])

    def test_capture_and_void_on_expired_hold_expire_and_raise(self) -> None:
        self.engine.fund("alice", 1000)
        h_cap = self.engine.create_hold(
            "alice", "merchant", 300, idempotency_key="exp-cap", ttl_seconds=10
        )
        h_void = self.engine.create_hold(
            "alice", "merchant", 200, idempotency_key="exp-void", ttl_seconds=10
        )
        self.clock.advance(10.0)

        with self.assertRaises(InvalidHoldStateError):
            self.engine.capture_hold(h_cap.hold_id)
        self.assertEqual(self.engine.get_hold(h_cap.hold_id).status, HoldStatus.EXPIRED)

        with self.assertRaises(InvalidHoldStateError):
            self.engine.void_hold(h_void.hold_id)
        self.assertEqual(self.engine.get_hold(h_void.hold_id).status, HoldStatus.EXPIRED)

        alice = self.engine.get_account("alice")
        self.assertEqual(alice.held_cents, 0)
        self.assertEqual(alice.available_cents, 1000)
        self.assertEqual(len(self.engine.get_audit_log()), 1)
        self.assertTrue(self.engine.verify_invariants())

    def test_lazy_reclaim_unblocks_new_hold_and_transfer(self) -> None:
        self.engine.fund("alice", 1000)
        h1 = self.engine.create_hold(
            "alice", "merchant", 900, idempotency_key="lazy-1", ttl_seconds=10
        )
        self.clock.advance(10.0)

        # Without calling reclaim_expired explicitly, a new hold succeeds.
        h2 = self.engine.create_hold(
            "alice", "merchant", 800, idempotency_key="lazy-2", ttl_seconds=30
        )
        self.assertEqual(self.engine.get_hold(h1.hold_id).status, HoldStatus.EXPIRED)
        self.assertEqual(h2.status, HoldStatus.ACTIVE)
        self.assertEqual(self.engine.get_account("alice").held_cents, 800)

        # And after h2 expires, transfer succeeds without explicit reclaim.
        self.clock.advance(30.0)
        self.engine.transfer("alice", "bob", 1000)
        self.assertEqual(self.engine.get_hold(h2.hold_id).status, HoldStatus.EXPIRED)
        self.assertEqual(self.engine.get_account("bob").posted_cents, 1000)
        self.assertEqual(self.engine.get_account("alice").held_cents, 0)
        self.assertTrue(self.engine.verify_invariants())

    def test_idempotency_active_and_captured_never_mutate(self) -> None:
        self.engine.fund("alice", 1000)
        meta = {"order": "A"}
        h1 = self.engine.create_hold(
            "alice",
            "merchant",
            1000,
            idempotency_key="idem-keep",
            ttl_seconds=60,
            metadata=meta,
        )
        meta["order"] = "MUTATED_BY_CALLER"
        h1.metadata["injected"] = "yes"

        # Retry with different amount/metadata while available_cents == 0.
        retry_active = self.engine.create_hold(
            "alice",
            "merchant",
            250,
            idempotency_key="idem-keep",
            ttl_seconds=120,
            metadata={"order": "B"},
        )
        self.assertEqual(retry_active.hold_id, h1.hold_id)
        self.assertEqual(retry_active.amount_cents, 1000)
        self.assertEqual(retry_active.metadata, {"order": "A"})
        self.assertEqual(retry_active.expires_at, h1.expires_at)
        self.assertEqual(self.engine.get_account("alice").held_cents, 1000)

        # Capture and retry again.
        self.engine.capture_hold(h1.hold_id, 400)
        retry_captured = self.engine.create_hold(
            "alice",
            "merchant",
            999,
            idempotency_key="idem-keep",
            ttl_seconds=60,
            metadata={"order": "C"},
        )
        self.assertEqual(retry_captured.hold_id, h1.hold_id)
        self.assertEqual(retry_captured.status, HoldStatus.CAPTURED)
        self.assertEqual(retry_captured.amount_cents, 1000)
        self.assertEqual(retry_captured.captured_cents, 400)
        self.assertEqual(retry_captured.metadata, {"order": "A"})
        self.assertEqual(self.engine.get_account("alice").held_cents, 0)
        self.assertTrue(self.engine.verify_invariants())

    def test_idempotency_voided_allows_recreation(self) -> None:
        self.engine.fund("alice", 1000)
        h1 = self.engine.create_hold(
            "alice",
            "merchant",
            300,
            idempotency_key="idem-reuse",
            ttl_seconds=60,
            metadata={"attempt": "1"},
        )
        self.engine.void_hold(h1.hold_id)

        h2 = self.engine.create_hold(
            "alice",
            "merchant",
            450,
            idempotency_key="idem-reuse",
            ttl_seconds=60,
            metadata={"attempt": "2"},
        )
        self.assertNotEqual(h2.hold_id, h1.hold_id)
        self.assertEqual(h2.status, HoldStatus.ACTIVE)
        self.assertEqual(h2.amount_cents, 450)
        self.assertEqual(h2.metadata, {"attempt": "2"})
        self.assertEqual(
            self.engine.get_hold_by_idempotency_key("idem-reuse").hold_id, h2.hold_id
        )
        self.assertEqual(self.engine.get_hold(h1.hold_id).status, HoldStatus.VOIDED)
        self.assertEqual(self.engine.get_account("alice").held_cents, 450)
        self.assertTrue(self.engine.verify_invariants())

    def test_idempotency_expired_allows_recreation(self) -> None:
        self.engine.fund("alice", 1000)
        h1 = self.engine.create_hold(
            "alice",
            "merchant",
            600,
            idempotency_key="idem-exp",
            ttl_seconds=5,
            metadata={"gen": "1"},
        )
        self.clock.advance(5.0)
        h2 = self.engine.create_hold(
            "alice",
            "merchant",
            700,
            idempotency_key="idem-exp",
            ttl_seconds=30,
            metadata={"gen": "2"},
        )
        self.assertNotEqual(h2.hold_id, h1.hold_id)
        self.assertEqual(self.engine.get_hold(h1.hold_id).status, HoldStatus.EXPIRED)
        self.assertEqual(h2.status, HoldStatus.ACTIVE)
        self.assertEqual(h2.amount_cents, 700)
        self.assertEqual(h2.metadata, {"gen": "2"})
        self.assertEqual(self.engine.get_account("alice").held_cents, 700)
        self.assertEqual(
            self.engine.get_hold_by_idempotency_key("idem-exp").hold_id, h2.hold_id
        )
        self.assertTrue(self.engine.verify_invariants())

    def test_fund_and_transfer_idempotency_and_metadata_isolation(self) -> None:
        f_meta = {"src": "bank"}
        e1 = self.engine.fund("alice", 1000, idempotency_key="fund-1", metadata=f_meta)
        f_meta["src"] = "hacked"
        e1.metadata["extra"] = "bad"

        e1_retry = self.engine.fund("alice", 5000, idempotency_key="fund-1", metadata={"src": "other"})
        self.assertEqual(e1_retry.entry_id, e1.entry_id)
        self.assertEqual(e1_retry.metadata, {"src": "bank"})
        self.assertEqual(self.engine.get_account("alice").posted_cents, 1000)

        with self.assertRaises(IdempotencyConflictError):
            self.engine.transfer("alice", "bob", 100, idempotency_key="fund-1")

        t_meta = {"note": "pay"}
        t1 = self.engine.transfer("alice", "bob", 200, idempotency_key="tx-1", metadata=t_meta)
        t_meta["note"] = "tampered"
        t1_retry = self.engine.transfer("alice", "bob", 999, idempotency_key="tx-1", metadata={"note": "new"})
        self.assertEqual(t1_retry.entry_id, t1.entry_id)
        self.assertEqual(t1_retry.metadata, {"note": "pay"})
        self.assertEqual(self.engine.get_account("alice").posted_cents, 800)
        self.assertEqual(self.engine.get_account("bob").posted_cents, 200)

        with self.assertRaises(IdempotencyConflictError):
            self.engine.fund("alice", 100, idempotency_key="tx-1")
        self.assertTrue(self.engine.verify_invariants())

    def test_ledger_conservation_and_strict_monotonic_sequences(self) -> None:
        ledger = LedgerStore()
        with self.assertRaises(InvariantViolationError):
            ledger.append_entry(
                kind=TransactionKind.TRANSFER,
                currency="USD",
                created_at=1.0,
                legs=[],
            )
        with self.assertRaises(InvariantViolationError):
            ledger.append_entry(
                kind=TransactionKind.TRANSFER,
                currency="USD",
                created_at=1.0,
                legs=[("a", -100), ("b", 90)],
            )
        self.assertEqual(ledger.entries(), [])

        e1 = ledger.append_entry(
            kind=TransactionKind.FUND,
            currency="USD",
            created_at=1.0,
            legs=[("system", -1000), ("a", 1000)],
        )
        e2 = ledger.append_entry(
            kind=TransactionKind.TRANSFER,
            currency="USD",
            created_at=2.0,
            legs=[("a", -300), ("b", 200), ("c", 100)],
        )
        self.assertEqual([e1.seq, e2.seq], [1, 2])
        all_postings = ledger.postings()
        self.assertEqual([p.seq for p in all_postings], [1, 2, 3, 4, 5])

        # Engine-level mixed sequence verification.
        self.engine.fund("alice", 1000)
        self.engine.transfer("alice", "bob", 100)
        h = self.engine.create_hold("alice", "merchant", 300, idempotency_key="s1", ttl_seconds=60)
        self.engine.capture_hold(h.hold_id, 120)
        h2 = self.engine.create_hold("alice", "merchant", 200, idempotency_key="s2", ttl_seconds=5)
        self.clock.advance(5.0)
        self.engine.reclaim_expired()
        self.assertEqual(self.engine.get_hold(h2.hold_id).status, HoldStatus.EXPIRED)

        log = self.engine.get_audit_log()
        self.assertEqual([e.seq for e in log], [1, 2, 3])
        posting_seqs = [p.seq for e in log for p in e.postings]
        self.assertEqual(posting_seqs, [1, 2, 3, 4, 5, 6])
        for entry in log:
            self.assertEqual(sum(p.amount_cents for p in entry.postings), 0)
        self.assertTrue(self.engine.verify_invariants())

    def test_verify_invariants_detects_tampering(self) -> None:
        ledger = LedgerStore()
        ledger.append_entry(
            kind=TransactionKind.FUND,
            currency="USD",
            created_at=1.0,
            legs=[("system", -500), ("alice", 500)],
        )
        sys_acc = Account("system", "USD", allow_overdraft=True, posted_cents=-500, held_cents=0)
        alice_acc = Account("alice", "USD", allow_overdraft=False, posted_cents=500, held_cents=0)
        self.assertTrue(ledger.verify_conservation([sys_acc, alice_acc]))

        # Balance drift detected.
        drifted = Account("alice", "USD", allow_overdraft=False, posted_cents=499, held_cents=0)
        with self.assertRaises(InvariantViolationError):
            ledger.verify_conservation([sys_acc, drifted])

        # Negative held_cents detected.
        neg_held = Account("alice", "USD", allow_overdraft=False, posted_cents=500, held_cents=-1)
        with self.assertRaises(InvariantViolationError):
            ledger.verify_conservation([sys_acc, neg_held])

        # Non-overdraft available_cents < 0 detected.
        overheld = Account("alice", "USD", allow_overdraft=False, posted_cents=500, held_cents=501)
        with self.assertRaises(InvariantViolationError):
            ledger.verify_conservation([sys_acc, overheld])

    def test_currency_and_input_validations(self) -> None:
        self.engine.create_account("eur_user", "EUR")
        self.engine.fund("alice", 500)
        with self.assertRaises(DuplicateAccountError):
            self.engine.create_account("alice", "USD")
        with self.assertRaises(AccountNotFoundError):
            self.engine.get_account("missing")
        with self.assertRaises(HoldNotFoundError):
            self.engine.get_hold("missing_hold")
        with self.assertRaises(ValidationError):
            self.engine.transfer("alice", "eur_user", 100)
        with self.assertRaises(ValidationError):
            self.engine.create_hold(
                "alice", "eur_user", 100, idempotency_key="bad-cur", ttl_seconds=10
            )
        with self.assertRaises(ValidationError):
            self.engine.create_hold(
                "alice", "merchant", 100, idempotency_key="bad-ttl", ttl_seconds=0
            )
        with self.assertRaises(ValidationError):
            self.engine.create_hold(
                "alice", "merchant", 100, idempotency_key="", ttl_seconds=10
            )
        with self.assertRaises(ValidationError):
            self.engine.fund("alice", 100, idempotency_key="")
        with self.assertRaises(ValidationError):
            self.engine.transfer("alice", "bob", 0)
        self.assertTrue(self.engine.verify_invariants())

    def test_hold_store_direct_state_guards(self) -> None:
        store = HoldStore()
        h = store.create_hold(
            idempotency_key="direct-1",
            source_account_id="a",
            destination_account_id="b",
            currency="USD",
            amount_cents=100,
            created_at=10.0,
            expires_at=20.0,
            metadata={"k": "v"},
        )
        self.assertEqual(len(store.find_expired(19.9)), 0)
        self.assertEqual(len(store.find_expired(20.0)), 1)
        store.mark_status(h.hold_id, HoldStatus.VOIDED)
        with self.assertRaises(InvalidHoldStateError):
            store.mark_captured(h.hold_id, 100)

    def test_concurrent_holds_no_overdraft_race(self) -> None:
        self.engine.fund("alice", 1000)
        num_threads = 12
        barrier = threading.Barrier(num_threads, timeout=5.0)
        successes: list[str] = []
        failures: list[Exception] = []
        lock = threading.Lock()

        def worker(idx: int) -> None:
            barrier.wait()
            try:
                h = self.engine.create_hold(
                    "alice",
                    "merchant",
                    200,
                    idempotency_key=f"race-{idx}",
                    ttl_seconds=60,
                )
                with lock:
                    successes.append(h.hold_id)
            except InsufficientFundsError as exc:
                with lock:
                    failures.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(num_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)

        self.assertEqual(len(successes), 5)
        self.assertEqual(len(failures), 7)
        alice = self.engine.get_account("alice")
        self.assertEqual(alice.held_cents, 1000)
        self.assertEqual(alice.available_cents, 0)
        self.assertTrue(self.engine.verify_invariants())

    def test_concurrent_capture_void_and_idempotent_create(self) -> None:
        self.engine.fund("alice", 5000)

        # Concurrent idempotent create_hold sharing the exact same key.
        same_key_threads = 8
        barrier1 = threading.Barrier(same_key_threads, timeout=5.0)
        hold_ids: list[str] = []
        unexpected_errors: list[Exception] = []
        lock = threading.Lock()

        def create_worker() -> None:
            try:
                barrier1.wait()
                h = self.engine.create_hold(
                    "alice",
                    "merchant",
                    300,
                    idempotency_key="shared-concurrent",
                    ttl_seconds=60,
                    metadata={"k": "v"},
                )
                with lock:
                    hold_ids.append(h.hold_id)
            except Exception as exc:
                with lock:
                    unexpected_errors.append(exc)

        threads = [threading.Thread(target=create_worker) for _ in range(same_key_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)

        self.assertEqual(unexpected_errors, [])
        self.assertEqual(len(set(hold_ids)), 1)
        self.assertEqual(self.engine.get_account("alice").held_cents, 300)
        self.engine.void_hold(hold_ids[0])

        # Race capture vs void across 20 holds: exactly one terminal transition wins.
        captured_total = 0
        for i in range(20):
            h = self.engine.create_hold(
                "alice",
                "merchant",
                100,
                idempotency_key=f"life-{i}",
                ttl_seconds=60,
            )
            b = threading.Barrier(2, timeout=5.0)
            outcomes: list[str] = []

            def do_capture(hid: str = h.hold_id) -> None:
                try:
                    b.wait()
                    self.engine.capture_hold(hid, 60)
                    with lock:
                        outcomes.append("captured")
                except InvalidHoldStateError:
                    pass
                except Exception as exc:
                    with lock:
                        unexpected_errors.append(exc)

            def do_void(hid: str = h.hold_id) -> None:
                try:
                    b.wait()
                    self.engine.void_hold(hid)
                    with lock:
                        outcomes.append("voided")
                except InvalidHoldStateError:
                    pass
                except Exception as exc:
                    with lock:
                        unexpected_errors.append(exc)

            tc = threading.Thread(target=do_capture)
            tv = threading.Thread(target=do_void)
            tc.start()
            tv.start()
            tc.join(timeout=5.0)
            tv.join(timeout=5.0)

            self.assertEqual(unexpected_errors, [])
            self.assertEqual(len(outcomes), 1)
            if outcomes[0] == "captured":
                captured_total += 60
                self.assertEqual(self.engine.get_hold(h.hold_id).status, HoldStatus.CAPTURED)
            else:
                self.assertEqual(self.engine.get_hold(h.hold_id).status, HoldStatus.VOIDED)

        self.assertEqual(self.engine.get_account("alice").held_cents, 0)
        self.assertEqual(self.engine.get_account("alice").posted_cents, 5000 - captured_total)
        self.assertEqual(self.engine.get_account("merchant").posted_cents, captured_total)
        log = self.engine.get_audit_log()
        self.assertEqual([e.seq for e in log], list(range(1, len(log) + 1)))
        posting_seqs = [p.seq for e in log for p in e.postings]
        self.assertEqual(posting_seqs, list(range(1, len(posting_seqs) + 1)))
        self.assertTrue(self.engine.verify_invariants())


if __name__ == "__main__":
    unittest.main()

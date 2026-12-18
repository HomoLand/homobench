"""Baseline smoke tests for the settlement engine."""

import unittest

from src.engine import SettlementEngine
from src.models import HoldStatus


class _FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


class TestSmoke(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = _FakeClock()
        self.engine = SettlementEngine(clock=self.clock)
        self.engine.create_account("alice", "USD")
        self.engine.create_account("merchant", "USD")

    def test_create_account_and_fund(self) -> None:
        self.engine.fund("alice", 1000)
        alice = self.engine.get_account("alice")
        self.assertEqual(alice.posted_cents, 1000)
        self.assertEqual(alice.held_cents, 0)
        self.assertEqual(alice.available_cents, 1000)

    def test_basic_transfer(self) -> None:
        self.engine.fund("alice", 1000)
        self.engine.transfer("alice", "merchant", 300)
        self.assertEqual(self.engine.get_account("alice").posted_cents, 700)
        self.assertEqual(self.engine.get_account("merchant").posted_cents, 300)
        self.assertEqual(len(self.engine.get_audit_log()), 2)

    def test_basic_full_hold_and_capture(self) -> None:
        self.engine.fund("alice", 1000)
        hold = self.engine.create_hold(
            "alice",
            "merchant",
            400,
            idempotency_key="hold-1",
            ttl_seconds=60,
        )
        self.assertEqual(hold.status, HoldStatus.ACTIVE)
        self.assertEqual(self.engine.get_account("alice").held_cents, 400)
        self.assertEqual(self.engine.get_account("alice").available_cents, 600)

        entry = self.engine.capture_hold(hold.hold_id)
        self.assertEqual(entry.hold_id, hold.hold_id)
        self.assertEqual(self.engine.get_hold(hold.hold_id).status, HoldStatus.CAPTURED)
        self.assertEqual(self.engine.get_account("alice").posted_cents, 600)
        self.assertEqual(self.engine.get_account("alice").held_cents, 0)
        self.assertEqual(self.engine.get_account("merchant").posted_cents, 400)

    def test_basic_void_hold(self) -> None:
        self.engine.fund("alice", 500)
        hold = self.engine.create_hold(
            "alice",
            "merchant",
            200,
            idempotency_key="hold-2",
            ttl_seconds=60,
        )
        voided = self.engine.void_hold(hold.hold_id)
        self.assertEqual(voided.status, HoldStatus.VOIDED)
        self.assertEqual(self.engine.get_account("alice").held_cents, 0)
        self.assertEqual(self.engine.get_account("alice").available_cents, 500)

    def test_basic_audit_log_and_invariants(self) -> None:
        self.engine.fund("alice", 1000)
        self.engine.transfer("alice", "merchant", 250)
        self.assertEqual(len(self.engine.get_audit_log()), 2)
        self.assertTrue(self.engine.verify_invariants())


if __name__ == "__main__":
    unittest.main()

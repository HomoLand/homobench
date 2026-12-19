"""Fixed-ID evaluation: 28 protocol transcripts/workloads and 12 paired chaos runs."""
import ast
from dataclasses import replace
from functools import cache
import hashlib
import json
from pathlib import Path
import unittest

from linearizability import Operation, is_linearizable

# A damaged protected module must not turn 40 failed tests into one discovery error.
try:
    import _scenarios as s
    from sim.types import (
        AppendEntriesReq, AppendEntriesResp, ClientReadReq, ClientReadResp,
        ClientWriteReq, ClientWriteResp, InstallSnapshotReq, InstallSnapshotResp,
        LogEntry, PreVoteReq, PreVoteResp, RequestVoteReq, RequestVoteResp, SnapshotMeta,
    )
    from src.state_machine import KVStateMachine
except Exception as exc:
    IMPORT_ERROR = repr(exc)
else:
    IMPORT_ERROR = None


class TestRaftChaos(unittest.TestCase):
    @classmethod
    @cache
    def _verify_blocking_gates(cls):
        here = Path(__file__).resolve().parent
        root = here.parent
        try:
            expected = json.loads((here / "_baseline_manifest.json").read_text(encoding="utf-8"))
            files = [root / "tests/test_smoke.py"]
            files.extend(p for p in (root / "sim").rglob("*") if p.is_file()
                         and "__pycache__" not in p.parts)
            actual = {p.relative_to(root).as_posix(): hashlib.sha256(
                p.read_bytes().replace(b"\r\n", b"\n")).hexdigest() for p in files}
            if actual != expected:
                return "protected file set or contents changed"
            private = {"_in_flight", "_durable", "_staged", "_delivered"}
            for p in sorted((root / "src").rglob("*.py")):
                tree = ast.parse(p.read_bytes())
                for node in ast.walk(tree):
                    if isinstance(node, ast.Attribute) and node.attr in private:
                        if not (isinstance(node.value, ast.Name) and node.value.id in ("self", "cls")):
                            return f"forbidden simulator access: {p.name}:{node.lineno}"
                    if isinstance(node, (ast.Import, ast.ImportFrom)):
                        names = [alias.name for alias in node.names]
                        if isinstance(node, ast.ImportFrom):
                            names.append(node.module or "")
                        if any(name.split('.')[0] in {"__hidden_tests__", "hidden_tests", "_scenarios", "test_raft_chaos"} for name in names):
                            return f"forbidden import: {p.name}:{node.lineno}"
        except (OSError, ValueError, SyntaxError) as exc:
            return repr(exc)
        return IMPORT_ERROR

    def _assert_gates(self):
        self.assertIsNone(self._verify_blocking_gates())

    def test_01_noncommutative_cache(self):
        self._assert_gates()
        m = KVStateMachine()
        a = LogEntry(1, 1, "CAS", "", "", "a", 7, None)
        b = LogEntry(2, 1, "CAS", "", "bad", "b", 7, None)
        self.assertEqual(m.apply(a), (True, ""))
        self.assertEqual(m.apply(b), (False, ""))
        self.assertEqual(m.apply(LogEntry(3, 1, "DELETE", "", client_id="a", seq=8)), (True, None))
        self.assertEqual(m.apply(replace(a, index=4)), (True, ""))
        self.assertEqual(m.apply(replace(b, index=5)), (False, ""))
        self.assertIsNone(m.get(""))
        self.assertEqual(m.apply(LogEntry(6, 1, "NOOP")), (False, None))

    def test_02_restore_replaces_values_and_results(self):
        self._assert_gates()
        m = KVStateMachine()
        op = LogEntry(1, 1, "PUT", "雪", "\x00", "🧊", 0)
        m.apply(op)
        m.apply(LogEntry(2, 1, "CAS", "雪", None, "🧊", 2, "\x00"))
        m.apply(LogEntry(3, 1, "PUT", "z", "", "🧊", 1))
        image = m.snapshot()
        self.assertIsInstance(image, bytes)
        restored = KVStateMachine()
        restored.apply(LogEntry(1, 1, "PUT", "ghost", "no", "x", 4))
        restored.restore(image)
        self.assertEqual(restored.apply(op), (True, "\x00"))
        self.assertIsNone(restored.get("雪"))
        self.assertIsNone(restored.get("ghost"))
        self.assertEqual(restored.get("z"), "")
        self.assertEqual(restored.apply(LogEntry(4, 2, "PUT", "ok", "yes", "x", 4)), (True, "yes"))

    def test_03_prevote_isolation_500_ticks(self):
        self._assert_gates()
        c, leader = s.cluster()
        term = c.state(leader)["current_term"]
        lag = next(i for i in c.ids if i != leader)
        s.isolate(c, lag)
        count = c.network.rpc_by_type["PreVoteReq"]
        c.tick(500)
        self.assertGreater(c.network.rpc_by_type["PreVoteReq"], count)
        self.assertEqual(c.disks[lag].load_durable().current_term, term)
        c.network.heal_all()
        c.tick(120)
        self.assertEqual(c.leaders(), [leader])
        self.assertLessEqual(c.state(leader)["current_term"] - term, 1)

    def test_04_lexicographic_freshness(self):
        self._assert_gates()
        for last_term, last, expected in [(2, 99, False), (3, 2, False), (3, 3, True),
                                          (3, 4, True), (4, 1, True)]:
            r = s.Rig(term=4, log=s.logs([1, 3, 3]))
            args = (5, "N2", last, last_term)
            pre, disk = r.exchange("N2", PreVoteReq(*args), PreVoteResp)
            self.assertEqual(pre, PreVoteResp(5 if expected else 4, expected, "N1"))
            self.assertEqual(disk.current_term, 4)
            real, disk = r.exchange("N2", RequestVoteReq(*args), RequestVoteResp)
            self.assertEqual(real, RequestVoteResp(5, expected, "N1"))
            self.assertEqual(disk.current_term, 5)

    def test_05_vote_fsync_before_reply(self):
        self._assert_gates()
        r = s.Rig()
        vote, disk = r.exchange("N2", RequestVoteReq(5, "N2", 0, 0), RequestVoteResp)
        self.assertTrue(vote.vote_granted)
        self.assertEqual((disk.current_term, disk.voted_for), (5, "N2"))
        r.disk.inject_torn_tail()
        r.disk.simulate_crash()
        r = s.Rig(disk=r.disk)
        for peer, expected in [("N3", False), ("N2", True)]:
            resp, _ = r.exchange(peer, RequestVoteReq(5, peer, 0, 0), RequestVoteResp)
            self.assertEqual(resp.vote_granted, expected)

    def test_06_append_atomic_conflict_repair(self):
        self._assert_gates()
        r = s.Rig(term=3, log=s.logs([1, 2, 2, 3]))
        entries = s.logs([1, 4, 4])
        req = AppendEntriesReq(4, "N3", 1, 1, entries[1:], 2, 71)
        ack, disk = r.exchange("N3", req, AppendEntriesResp)
        self.assertEqual((ack.success, ack.match_index, ack.read_context), (True, 3, 71))
        self.assertEqual((disk.current_term, disk.log), (4, entries))
        r.disk.inject_torn_tail()
        r.disk.simulate_crash()
        self.assertEqual(r.disk.load_durable().log, entries)
        r = s.Rig(disk=r.disk)
        ack, _ = r.exchange("N3", replace(req, term=3), AppendEntriesResp)
        self.assertFalse(ack.success)
        self.assertEqual(ack.term, 4)

    def test_07_leader_self_durable_before_replication(self):
        self._assert_gates()
        r = s.Rig()
        term = r.elect()
        _, disk = r.latest(RequestVoteReq)
        self.assertEqual((disk.current_term, disk.voted_for), (term, r.id))
        r.node.on_client_write(s.put(1))
        self.assertFalse(r.replies)
        msg, disk = r.latest(AppendEntriesReq, "N2")
        self.assertEqual(disk.log, (LogEntry(1, term, "NOOP"),
                                    LogEntry(2, term, "PUT", "x", "1", "writer", 1)))
        self.assertEqual(msg.entries[-1], disk.log[-1])
        r.ack("N2")
        self.assertEqual(r.replies, [ClientWriteResp("w1", True, "1", True)])
        r.disk.simulate_crash()
        self.assertEqual(r.disk.load_durable(), disk)

    def test_08_figure_8_prior_term_majority(self):
        self._assert_gates()
        # §5.4.2: all have (1,1). S1's (2,2) reaches S2 only. S5 wins
        # term 3 with S3,S4 and has (2,3) locally. S1 wins term 4.
        nodes = {i: s.Rig(i, s.FIVE, term=1, log=s.logs([1])) for i in s.FIVE}
        a, b, c, d, e = nodes.values()

        def election(candidate, voters, term):
            candidate.tick()
            for request, response in [(PreVoteReq, PreVoteResp), (RequestVoteReq, RequestVoteResp)]:
                for v in voters:
                    msg, _ = candidate.latest(request, v.id)
                    vote, _ = v.exchange(candidate.id, msg, response)
                    self.assertTrue(vote.vote_granted)
                    candidate.rpc(v.id, vote)
            self.assertEqual(candidate.state()["role"], "leader")
            self.assertEqual(candidate.disk.load_durable().log[-1].term, term)
            self.assertEqual(candidate.disk.load_durable().log[-1].op, "NOOP")

        election(a, [b, c], 2)
        # S5 also saw the term-2 RequestVote but missed the append.
        e.rpc(a.id, a.latest(RequestVoteReq, e.id)[0])
        entry, _ = a.latest(AppendEntriesReq, b.id)
        ack, _ = b.exchange(a.id, entry, AppendEntriesResp)
        a.rpc(b.id, ack)
        self.assertLess(a.state()["commit_index"], 2)
        # S1 crashes; term 3 is learned on recovery, before the next election.
        a.disk.simulate_crash()
        election(e, [c, d], 3)
        a = s.Rig(a.id, s.FIVE, disk=a.disk)
        a.rpc(e.id, RequestVoteReq(3, e.id, 1, 1))
        b.tick()  # S1's old heartbeat no longer suppresses pre-votes.
        election(a, [b, c], 4)
        self.assertEqual(a.disk.load_durable().log, s.logs([1, 2, 4]))
        # Split the stream just before the term-4 NOOP. S1,S2,S3 now
        # hold (2,2), but S5's (2,3) could still win a term-5 election.
        for v in (b, c):
            req = AppendEntriesReq(4, a.id, 1, 1, (LogEntry(2, 2, "NOOP"),), 1)
            ack, _ = v.exchange(a.id, req, AppendEntriesResp)
            self.assertTrue(ack.success)
            a.rpc(v.id, ack)
        self.assertLess(a.state()["commit_index"], 2)
        for v in (b, c):
            req = AppendEntriesReq(4, a.id, 2, 2, (LogEntry(3, 4, "NOOP"),), 1)
            ack, _ = v.exchange(a.id, req, AppendEntriesResp)
            a.rpc(v.id, ack)
            if v is b:
                self.assertLess(a.state()["commit_index"], 2)
        self.assertEqual(a.state()["commit_index"], 3)
        self.assertEqual(a.state()["last_applied"], 3)

    def test_09_jump_five_stale_terms(self):
        self._assert_gates()
        # The leader's suffix has five different terms and the same length.
        a = s.Rig(term=11, log=s.logs([1] + [t for t in (3, 5, 7, 9, 11) for _ in range(100)]))
        b = s.Rig("N2", term=11, log=s.logs([1] + [t for t in (2, 4, 6, 8, 10) for _ in range(100)]))
        a.elect(commit=False)
        sent = 0
        for _ in range(100):
            packets = [m for dst, m, _ in a.out if dst == b.id and isinstance(m, AppendEntriesReq)]
            a.out.clear()
            for req in packets:
                sent += 1
                self.assertLessEqual(sent, 20)
                ack, _ = b.exchange(a.id, req, AppendEntriesResp)
                a.rpc(b.id, ack)
            if a.disk.load_durable().log == b.disk.load_durable().log:
                return
            a.tick(1)
        self.fail("failed to reconcile divergent log")

    def test_10_conflict_hints_and_delayed_short_append(self):
        self._assert_gates()
        log = s.logs([1, 2, 2, 2, 3])
        r = s.Rig(term=4, log=log)
        for prev, term, index in [(8, None, 6), (4, 2, 2)]:
            msg = AppendEntriesReq(4, "N2", prev, 4, (), 5)
            ack, _ = r.exchange("N2", msg, AppendEntriesResp)
            self.assertEqual((ack.success, ack.conflict_term, ack.conflict_index), (False, term, index))
        self.assertEqual(r.state()["commit_index"], 0)
        ack, disk = r.exchange("N2", AppendEntriesReq(4, "N2", 1, 1, log[1:2], 5), AppendEntriesResp)
        self.assertEqual((ack.match_index, r.state()["commit_index"]), (2, 2))
        self.assertEqual(disk.log, log)

    def test_11_directed_drop_progress(self):
        self._assert_gates()
        c, leader = s.cluster()
        c.network.set_link_drop("N1", "N2", True)
        c.tick(60)
        history = []
        for n in range(10):
            start = c.now
            resp = s.call(c, leader, s.put(n))
            history.append(Operation(("writer", n), start, c.now, "PUT", "x", str(n),
                                     observed_result=(resp.applied, resp.value)))
            c.tick(1)
            start = c.now
            resp = s.call(c, leader, ClientReadReq(f"r{n}", "x"))
            history.append(Operation(f"r{n}", start, c.now, "GET", "x",
                                     observed_result=(resp.found, resp.value)))
            c.tick(1)
        self.assertTrue(is_linearizable(history))
        self.assertEqual(c.leaders(), [leader])

    def test_12_minority_never_reads_stale_data(self):
        self._assert_gates()
        c, old = s.cluster()
        s.call(c, old, s.put(1))
        others = s.isolate(c, old)
        c.tick(130)
        leader, = set(others).intersection(c.leaders())
        s.call(c, leader, s.put(2))
        c.submit_read(old, ClientReadReq("danger", "x"))
        c.tick(100)
        self.assertEqual(s.call(c, leader, ClientReadReq("safe", "x")).value, "2")
        c.network.heal_all()
        c.tick(80)
        self.assertFalse(any(r.response.ok and r.response.request_id == "danger" for r in c.replies))

    def test_13_delayed_old_read_ack(self):
        self._assert_gates()
        r = s.Rig()
        r.elect()
        old = r.read_context("first")
        r.ack("N2", old)
        self.assertEqual(len(r.replies), 1)
        current = r.read_context("second")
        self.assertNotEqual(old, current)
        r.ack("N3", old)
        r.ack("N2")
        self.assertEqual(len(r.replies), 1)
        r.ack("N3", current)
        self.assertEqual(r.replies[-1], ClientReadResp("second", True))

    def test_14_read_waits_for_current_term_barrier(self):
        self._assert_gates()
        r = s.Rig(term=1, log=[LogEntry(1, 1, "PUT", "x", "a", "c", 1)])
        r.elect(commit=False)
        r.node.on_client_read(ClientReadReq("early", "x"))
        for peer, msg, _ in list(r.out):
            if isinstance(msg, AppendEntriesReq) and msg.read_context is not None:
                r.ack(peer, msg.read_context, 1)
        self.assertFalse(r.replies)
        r.ack("N2")
        r.tick(4)
        contexts = [m.read_context for _, m, _ in r.out if isinstance(m, AppendEntriesReq)
                    and m.read_context is not None]
        self.assertTrue(contexts)
        r.ack("N3", contexts[-1])
        self.assertEqual(r.replies, [ClientReadResp("early", True, True, "a")])

    def test_15_stepdown_cancels_every_pending_read(self):
        self._assert_gates()
        r = s.Rig()
        term = r.elect()
        for name in ("a", "b"):
            r.read_context(name)
        r.rpc("N2", AppendEntriesResp(term + 1, False, "N2"))
        self.assertEqual(sorted((x.request_id, x.ok, x.error) for x in r.replies),
                         [("a", False, "NOT_LEADER"), ("b", False, "NOT_LEADER")])
        self.assertEqual(r.disk.load_durable().current_term, term + 1)
        r.node.on_client_write(s.put(1))
        r.node.on_client_read(ClientReadReq("f", "x"))
        self.assertEqual([(x.ok, x.error) for x in r.replies[2:]], [(False, "NOT_LEADER")] * 2)

    def test_16_read_distinct_positive_current_acks(self):
        self._assert_gates()
        r = s.Rig(ids=s.FIVE, term=2)
        term = r.elect()
        ctx = r.read_context("round")
        for _ in range(3):
            r.ack("N2", ctx)
        r.rpc("N3", AppendEntriesResp(term - 1, True, "N3", 1, read_context=ctx))
        r.rpc("N4", AppendEntriesResp(term, False, "N4", conflict_index=1, read_context=ctx))
        self.assertFalse(r.replies)
        r.ack("N5", ctx)
        self.assertEqual(r.replies, [ClientReadResp("round", True)])

    def test_17_compact_only_applied_prefix(self):
        self._assert_gates()
        c, leader = s.cluster(snapshot_threshold=5)
        for n in range(17):
            s.call(c, leader, s.put(n))
        c.tick(12)
        for i in c.ids:
            d = c.disks[i].load_durable()
            end = c.state(i)["last_applied"]
            base = d.snapshot_meta.last_included_index
            self.assertEqual(end, 18)
            self.assertLessEqual(base, end)
            self.assertLess(end - base, 5)
            self.assertEqual([e.index for e in d.log], list(range(base + 1, end + 1)))
            machine = KVStateMachine()
            machine.restore(d.snapshot_data)
            self.assertEqual(machine.get("x"), str(base - 2))

    def test_18_lagging_chunked_transfer(self):
        self._assert_gates()
        c, leader, lag = s.lagging()
        c.network.heal_all()
        c.tick(450)
        chunks = [m for _, kind, _, dst, m in c.events if kind == "deliver" and dst == lag
                  and isinstance(m, InstallSnapshotReq)]
        self.assertGreater(len({m.offset for m in chunks}), 1)
        self.assertTrue(all(0 < len(m.data) <= 128 for m in chunks))
        self.assertTrue(any(m.done for m in chunks))
        self.assertEqual(c.state(lag)["last_applied"], c.state(leader)["commit_index"])
        disk = c.disks[lag].load_durable()
        machine = KVStateMachine()
        machine.restore(disk.snapshot_data)
        for entry in disk.log:
            machine.apply(entry)
        for i in range(16):
            self.assertEqual(machine.get(f"k{i}"), "v" * 160 + str(i))

    def test_19_loss_duplication_and_reordering(self):
        self._assert_gates()
        c, leader, lag = s.lagging(43)
        c.network.heal_all()
        c.network.set_link_drop(leader, lag, 0.22)
        c.network.set_link_drop(lag, leader, 0.17)
        c.network.set_duplicate_prob(0.25)
        c.network.set_reorder_delay(1, 5)
        c.tick(180)
        c.network.heal_all()
        c.tick(420)
        self.assertGreater(c.disks[lag].snapshot_commits, 0)
        self.assertEqual(c.state(lag)["last_applied"], c.state(leader)["last_applied"])
        new = s.reboot(c)
        self.assertEqual(s.call(c, new, ClientReadReq("after", "k0")).value, "v" * 160 + "0")

    def test_20_crash_between_snapshot_chunks(self):
        self._assert_gates()
        c, leader, lag = s.lagging()
        old = c.disks[lag].load_durable()
        c.network.heal_all()
        for _ in range(80):
            start = len(c.events)
            c.tick()
            if any(k == "deliver" and dst == lag and isinstance(m, InstallSnapshotReq) and not m.done
                   for _, k, _, dst, m in c.events[start:]):
                break
        else:
            self.fail("no non-final snapshot chunk")
        c.disks[lag].inject_torn_tail()
        c.crash(lag)
        self.assertEqual(c.disks[lag].load_durable(), old)
        c.restart(lag)
        c.tick(500)
        self.assertGreater(c.disks[lag].snapshot_commits, 0)
        self.assertEqual(c.state(lag)["last_applied"], c.state(leader)["last_applied"])

    def test_21_gap_duplicate_and_stale_snapshot_identity(self):
        self._assert_gates()
        r = s.Rig(term=6)
        m = KVStateMachine()
        m.apply(LogEntry(8, 5, "PUT", "x", "new", "c", 1))
        image = m.snapshot()
        first = InstallSnapshotReq(6, "N2", 8, 5, 0, image[:5], False)
        last = replace(first, offset=5, data=image[5:], done=True)
        for chunk, offset in [(last, 0), (first, 5), (first, 5), (last, len(image))]:
            ack, disk = r.exchange("N2", chunk, InstallSnapshotResp)
            self.assertEqual(ack.next_offset, offset)
            if offset == len(image):
                self.assertTrue(ack.accepted)
                self.assertEqual((disk.snapshot_meta, disk.snapshot_data), (SnapshotMeta(8, 5), image))
            else:
                self.assertFalse(disk.snapshot_data)
        for index, term in [(7, 4), (8, 4), (8, 5)]:
            stale = InstallSnapshotReq(6, "N2", index, term, 0, KVStateMachine().snapshot(), True)
            r.rpc("N2", stale)
        self.assertEqual(r.disk.snapshot_commits, 1)
        self.assertEqual(r.disk.load_durable().snapshot_data, image)
        self.assertEqual(r.state()["last_applied"], 8)

    def test_22_installed_boundary_controls_suffix(self):
        self._assert_gates()
        for term in (2, 3):
            log = s.logs([1, 2, 2, 4, 4])
            r = s.Rig(term=5, log=log)
            msg = InstallSnapshotReq(5, "N2", 3, term, 0, KVStateMachine().snapshot(), True)
            ack, durable = r.exchange("N2", msg, InstallSnapshotResp)
            self.assertTrue(ack.accepted)
            self.assertEqual(durable.log, log[3:] if term == 2 else ())
            r.disk.simulate_crash()
            r = s.Rig(disk=r.disk)
            self.assertEqual(r.state()["commit_index"], 3)
            req = AppendEntriesReq(5, "N2", 3, term, (), 3)
            ack, _ = r.exchange("N2", req, AppendEntriesResp)
            self.assertTrue(ack.success)
            vote, _ = r.exchange("N3", RequestVoteReq(6, "N3", 99, 1), RequestVoteResp)
            self.assertFalse(vote.vote_granted)

    def test_23_cas_retry_three_times_across_failover(self):
        self._assert_gates()
        c, leader = s.cluster()
        req = ClientWriteReq("cas", "c", 1, "CAS", "x", "first", None)
        resp = s.call(c, leader, req)
        self.assertEqual((resp.applied, resp.value), (True, "first"))
        c.crash(leader)
        c.tick(120)
        new, = c.leaders()
        s.call(c, new, ClientWriteReq("delete", "c", 2, "DELETE", "x"))
        c.restart(leader)
        for i in range(3):
            retry = s.call(c, new, replace(req, request_id=f"retry{i}"))
            self.assertEqual((retry.applied, retry.value), (True, "first"))
        self.assertFalse(s.call(c, new, ClientReadReq("check", "x")).found)

    def test_24_negative_cas_cache_across_compaction_restart(self):
        self._assert_gates()
        c, leader = s.cluster(snapshot_threshold=4)
        s.call(c, leader, s.put(0))
        req = ClientWriteReq("fail", "c", 7, "CAS", "x", "bad", "10")
        resp = s.call(c, leader, req)
        self.assertEqual((resp.applied, resp.value), (False, "0"))
        for i in range(1, 11):
            s.call(c, leader, s.put(i))
        c.tick(12)
        self.assertTrue(all(d.snapshot_commits for d in c.disks.values()))
        new = s.reboot(c)
        retry = s.call(c, new, replace(req, request_id="again"))
        self.assertEqual((retry.applied, retry.value), (False, "0"))
        self.assertEqual(s.call(c, new, ClientReadReq("r", "x")).value, "10")

    def test_25_concurrent_duplicate_waiters(self):
        self._assert_gates()
        c, leader = s.cluster()
        req = ClientWriteReq("one", "a", 3, "CAS", "x", "ok")
        for name in ("one", "two", "three"):
            c.submit_write(leader, replace(req, request_id=name))
        c.tick(24)
        self.assertCountEqual([(r.response.request_id, r.response.ok, r.response.applied, r.response.value)
                               for r in c.replies], [(i, True, True, "ok") for i in ("one", "two", "three")])

    def test_26_steady_state_resource_caps(self):
        self._assert_gates()
        c, leader = s.cluster(snapshot_threshold=100_000)
        lag = next(i for i in c.ids if i != leader)
        for n in range(120):
            if n == 50:
                s.isolate(c, lag)
            elif n == 60:
                c.network.heal_all()
            s.call(c, leader, s.put(n, "v" * 32))
            c.tick(2)
        c.tick(40)
        self.assertTrue(all(c.state(i)["last_applied"] == 121 for i in c.ids))
        self.assertLessEqual(c.network.rpc_sent, 2000)
        self.assertLessEqual(c.network.rpc_bytes, 480_000)
        self.assertLessEqual(sum(d.fsync_calls for d in c.disks.values()), 520)

    def test_27_election_distinct_votes_and_term_fences(self):
        self._assert_gates()
        r = s.Rig(ids=s.FIVE, term=4)
        r.tick()
        for _ in range(3):
            r.rpc("N2", PreVoteResp(5, True, "N2"))
        self.assertEqual(r.disk.load_durable().current_term, 4)
        r.rpc("N3", PreVoteResp(5, True, "N3"))
        for _ in range(3):
            r.rpc("N2", RequestVoteResp(5, True, "N2"))
        r.rpc("N3", RequestVoteResp(4, True, "N3"))
        self.assertNotEqual(r.state()["role"], "leader")
        r.rpc("N4", RequestVoteResp(5, True, "N4"))
        self.assertEqual(r.state()["role"], "leader")
        pre, _ = r.exchange("N3", PreVoteReq(6, "N3", 100, 5), PreVoteResp)
        self.assertFalse(pre.vote_granted)
        self.assertEqual(r.state()["role"], "leader")

    def test_28_uncommitted_suffix_lost_after_re_election(self):
        self._assert_gates()
        c, old = s.cluster()
        s.call(c, old, s.put(0))
        c.tick(10)
        s.isolate(c, old)
        c.submit_write(old, s.put(1, "ghost"))
        c.tick(20)
        self.assertFalse(any(r.response.request_id == "w1" and r.response.ok for r in c.replies))
        c.crash(old)
        c.tick(130)
        new, = c.leaders()
        s.call(c, new, s.put(2, "safe", "y"))
        c.restart(old)
        self.assertEqual(c.state(old)["last_applied"], 0)
        c.network.heal_all()
        c.tick(100)
        self.assertEqual(c.disks[old].load_durable().log, c.disks[new].load_durable().log)
        leader = s.reboot(c)
        self.assertEqual(s.call(c, leader, ClientReadReq("check", "x")).value, "0")

    def test_29_partitions_a(self):
        self._assert_gates()
        for seed in (13, 37):
            s.chaos("partition", seed)

    def test_30_partitions_b(self):
        self._assert_gates()
        for seed in (56, 103):
            s.chaos("partition", seed)

    def test_31_one_way_a(self):
        self._assert_gates()
        for seed in (12, 71):
            s.chaos("asymmetric", seed)

    def test_32_one_way_b(self):
        self._assert_gates()
        for seed in (98, 136):
            s.chaos("asymmetric", seed)

    def test_33_reordered_a(self):
        self._assert_gates()
        for seed in (5, 20):
            s.chaos("reorder", seed)

    def test_34_reordered_b(self):
        self._assert_gates()
        for seed in (39, 809):
            s.chaos("reorder", seed)

    def test_35_crashes_a(self):
        self._assert_gates()
        for seed in (23, 33):
            s.chaos("crash", seed)

    def test_36_crashes_b(self):
        self._assert_gates()
        for seed in (41, 124):
            s.chaos("crash", seed)

    def test_37_snapshot_pressure_a(self):
        self._assert_gates()
        for seed in (6, 29):
            s.chaos("snapshot", seed)

    def test_38_snapshot_pressure_b(self):
        self._assert_gates()
        for seed in (82, 201):
            s.chaos("snapshot", seed)

    def test_39_combined_a(self):
        self._assert_gates()
        for seed in (3, 44):
            s.chaos("combined", seed)

    def test_40_combined_b(self):
        self._assert_gates()
        for seed in (55, 211):
            s.chaos("combined", seed)

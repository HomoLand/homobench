"""Hidden 32-test evaluation suite for MiniKVEngine (L1..L4, 8 tests per tier)."""

from __future__ import annotations

import random
import tempfile
import threading
import time
import unittest
from pathlib import Path

from src import (
    ConflictError,
    CorruptionError,
    KVError,
    MiniKVEngine,
    TransactionClosedError,
)
from src.wal import HEADER_STRUCT as WAL_HEADER_STRUCT
from src.wal import WAL_FILENAME, WAL_MAGIC


def _read_wal_frames(wal_path: Path) -> list[tuple[int, int, bytes]]:
    """Return list of (offset, total_len, raw_frame_bytes) for intact frames."""
    data = wal_path.read_bytes()
    frames: list[tuple[int, int, bytes]] = []
    offset = 0
    while offset < len(data):
        magic, payload_len, _crc = WAL_HEADER_STRUCT.unpack_from(data, offset)
        assert magic == WAL_MAGIC, f"Unexpected WAL magic: {magic!r}"
        total = WAL_HEADER_STRUCT.size + payload_len
        frames.append((offset, total, data[offset : offset + total]))
        offset += total
    return frames


class TestMiniKVEngine(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # =========================================================================
    # L1: Basic CRUD, binary values, WAL reopen, delete, scan, close (8 tests)
    # =========================================================================

    def test_L1_basic_put_get_missing(self) -> None:
        with MiniKVEngine(self.data_dir) as db:
            self.assertIsNone(db.get(b"nope"))
            db.put(b"a", b"1")
            db.put(b"b", b"2")
            self.assertEqual(db.get(b"a"), b"1")
            self.assertEqual(db.get(b"b"), b"2")
            self.assertIsNone(db.get(b"c"))

    def test_L1_empty_bytes_value(self) -> None:
        with MiniKVEngine(self.data_dir) as db:
            db.put(b"empty", b"")
            val = db.get(b"empty")
            self.assertIsNotNone(val)
            self.assertEqual(val, b"")
            self.assertEqual(db.scan(), [(b"empty", b"")])
        with MiniKVEngine(self.data_dir) as db:
            self.assertEqual(db.get(b"empty"), b"")

    def test_L1_binary_keys_and_values(self) -> None:
        pairs = [
            (b"\x00", b"\x00\x01\x02"),
            (b"\x00\xff", b"\xff\xfe\x00\x80"),
            (b"\xfe\xff", b"bytes-with-\x00-null"),
            ("中文key".encode("utf-8"), "价值🔥".encode("utf-8")),
            (b"\xff\xff", b""),
        ]
        with MiniKVEngine(self.data_dir) as db:
            for k, v in pairs:
                db.put(k, v)
            for k, v in pairs:
                self.assertEqual(db.get(k), v)
        with MiniKVEngine(self.data_dir) as db:
            self.assertEqual(db.scan(), sorted(pairs, key=lambda p: p[0]))

    def test_L1_overwrite_returns_latest(self) -> None:
        with MiniKVEngine(self.data_dir) as db:
            db.put(b"k", b"v1")
            db.put(b"k", b"v2")
            db.put(b"k", b"longer-value-3")
            self.assertEqual(db.get(b"k"), b"longer-value-3")
        with MiniKVEngine(self.data_dir) as db:
            self.assertEqual(db.get(b"k"), b"longer-value-3")

    def test_L1_reopen_persistence_via_wal(self) -> None:
        with MiniKVEngine(self.data_dir, memtable_limit=100) as db:
            for i in range(20):
                db.put(f"key:{i:02d}".encode(), f"val:{i}".encode())
            self.assertEqual(db.sstable_count, 0)
        wal_path = self.data_dir / WAL_FILENAME
        self.assertTrue(wal_path.exists())
        self.assertGreater(wal_path.stat().st_size, 0)
        with MiniKVEngine(self.data_dir, memtable_limit=100) as db:
            for i in range(20):
                self.assertEqual(db.get(f"key:{i:02d}".encode()), f"val:{i}".encode())

    def test_L1_delete_and_delete_persistence(self) -> None:
        with MiniKVEngine(self.data_dir) as db:
            db.delete(b"never-existed")
            self.assertIsNone(db.get(b"never-existed"))
            db.put(b"k1", b"v1")
            db.put(b"k2", b"v2")
            db.delete(b"k1")
            self.assertIsNone(db.get(b"k1"))
            self.assertEqual(db.get(b"k2"), b"v2")
        with MiniKVEngine(self.data_dir) as db:
            self.assertIsNone(db.get(b"k1"))
            self.assertEqual(db.get(b"k2"), b"v2")
            self.assertEqual(db.scan(), [(b"k2", b"v2")])

    def test_L1_scan_basic_range_and_prefix(self) -> None:
        with MiniKVEngine(self.data_dir) as db:
            for k, v in [
                (b"a:1", b"1"),
                (b"a:2", b"2"),
                (b"a:3", b"3"),
                (b"b:1", b"4"),
                (b"c:1", b"5"),
            ]:
                db.put(k, v)
            self.assertEqual(db.scan(start=b"a:2", end=b"b:1"), [(b"a:2", b"2"), (b"a:3", b"3")])
            self.assertEqual(db.scan(prefix=b"a:"), [(b"a:1", b"1"), (b"a:2", b"2"), (b"a:3", b"3")])
            self.assertEqual(db.scan(start=b"a:2", end=b"c:1", prefix=b"a:"), [(b"a:2", b"2"), (b"a:3", b"3")])
            self.assertEqual(db.scan(prefix=b"z:"), [])
            self.assertEqual(db.scan(start=b"b:1", end=b"b:1"), [])

    def test_L1_context_manager_and_close_idempotent(self) -> None:
        db = MiniKVEngine(self.data_dir)
        with db as handle:
            self.assertIs(handle, db)
            handle.put(b"x", b"y")
        db.close()
        db.close()
        with self.assertRaises(KVError):
            db.get(b"x")
        with self.assertRaises(KVError):
            db.put(b"x", b"z")
        with self.assertRaises(KVError):
            db.delete(b"x")

    # =========================================================================
    # L2: MVCC Snapshot Isolation, Conflicts, Atomicity, Guards (8 tests)
    # =========================================================================

    def test_L2_mvcc_read_your_own_writes(self) -> None:
        with MiniKVEngine(self.data_dir) as db:
            db.put(b"k1", b"orig")
            db.put(b"k2", b"delme")
            tx = db.begin()
            tx.put(b"k1", b"updated")
            tx.put(b"k3", b"new")
            tx.delete(b"k2")
            self.assertEqual(tx.get(b"k1"), b"updated")
            self.assertIsNone(tx.get(b"k2"))
            self.assertEqual(tx.get(b"k3"), b"new")
            self.assertEqual(tx.scan(), [(b"k1", b"updated"), (b"k3", b"new")])
            # Uncommitted writes remain invisible outside tx.
            self.assertEqual(db.get(b"k1"), b"orig")
            self.assertEqual(db.get(b"k2"), b"delme")
            self.assertIsNone(db.get(b"k3"))
            tx.commit()
            self.assertEqual(db.scan(), [(b"k1", b"updated"), (b"k3", b"new")])

    def test_L2_snapshot_isolation_against_later_commits(self) -> None:
        with MiniKVEngine(self.data_dir) as db:
            db.put(b"a", b"1")
            db.put(b"b", b"2")
            snap = db.begin()

            tx2 = db.begin()
            tx2.put(b"a", b"10")
            tx2.delete(b"b")
            tx2.put(b"c", b"30")
            tx2.commit()

            db.put(b"d", b"40")

            self.assertEqual(snap.get(b"a"), b"1")
            self.assertEqual(snap.get(b"b"), b"2")
            self.assertIsNone(snap.get(b"c"))
            self.assertIsNone(snap.get(b"d"))
            self.assertEqual(snap.scan(), [(b"a", b"1"), (b"b", b"2")])
            snap.commit()
            self.assertEqual(db.get(b"a"), b"10")
            self.assertIsNone(db.get(b"b"))

    def test_L2_concurrent_reader_during_writer_commit(self) -> None:
        with MiniKVEngine(self.data_dir) as db:
            db.put(b"bal:a", b"100")
            db.put(b"bal:b", b"100")
            reader = db.begin()

            writer = db.begin()
            writer.put(b"bal:a", b"75")
            writer.put(b"bal:b", b"125")
            writer.commit()

            # Direct write too
            db.put(b"bal:a", b"50")
            db.put(b"bal:b", b"150")

            self.assertEqual(reader.get(b"bal:a"), b"100")
            self.assertEqual(reader.get(b"bal:b"), b"100")
            self.assertEqual(reader.scan(prefix=b"bal:"), [(b"bal:a", b"100"), (b"bal:b", b"100")])
            reader.abort()

    def test_L2_write_write_conflict_raises_conflict_error(self) -> None:
        with MiniKVEngine(self.data_dir) as db:
            db.put(b"k", b"v0")
            tx1 = db.begin()
            tx2 = db.begin()

            tx1.put(b"k", b"v1")
            tx1.put(b"other1", b"1")
            tx2.put(b"k", b"v2")
            tx2.put(b"other2", b"2")

            tx1.commit()
            with self.assertRaises(ConflictError):
                tx2.commit()

            # Winner intact, loser completely absent (including non-conflicting key).
            self.assertEqual(db.get(b"k"), b"v1")
            self.assertEqual(db.get(b"other1"), b"1")
            self.assertIsNone(db.get(b"other2"))

        with MiniKVEngine(self.data_dir) as db:
            self.assertEqual(db.get(b"k"), b"v1")
            self.assertEqual(db.get(b"other1"), b"1")
            self.assertIsNone(db.get(b"other2"))

    def test_L2_delete_vs_put_conflict(self) -> None:
        with MiniKVEngine(self.data_dir) as db:
            db.put(b"k1", b"init")
            # Case 1: delete commits first, put conflicts
            t1 = db.begin()
            t2 = db.begin()
            t1.delete(b"k1")
            t2.put(b"k1", b"revive")
            t1.commit()
            with self.assertRaises(ConflictError):
                t2.commit()
            self.assertIsNone(db.get(b"k1"))

            # Case 2: put commits first, delete conflicts
            db.put(b"k2", b"init")
            t3 = db.begin()
            t4 = db.begin()
            t3.put(b"k2", b"updated")
            t4.delete(b"k2")
            t3.commit()
            with self.assertRaises(ConflictError):
                t4.commit()
            self.assertEqual(db.get(b"k2"), b"updated")

            # Case 3: delete vs delete conflicts
            t5 = db.begin()
            t6 = db.begin()
            t5.delete(b"k2")
            t6.delete(b"k2")
            t5.commit()
            with self.assertRaises(ConflictError):
                t6.commit()
            self.assertIsNone(db.get(b"k2"))

    def test_L2_abort_leaves_no_residue(self) -> None:
        with MiniKVEngine(self.data_dir) as db:
            db.put(b"k", b"v0")
            tx_abort = db.begin()
            tx_other = db.begin()

            tx_abort.put(b"k", b"aborted")
            tx_abort.put(b"ghost", b"nope")
            tx_abort.abort()

            self.assertEqual(db.get(b"k"), b"v0")
            self.assertIsNone(db.get(b"ghost"))

            tx_other.put(b"k", b"winner")
            tx_other.commit()
            self.assertEqual(db.get(b"k"), b"winner")

        with MiniKVEngine(self.data_dir) as db:
            self.assertEqual(db.get(b"k"), b"winner")
            self.assertIsNone(db.get(b"ghost"))

    def test_L2_atomic_multi_key_commit_and_reopen(self) -> None:
        with MiniKVEngine(self.data_dir, memtable_limit=200) as db:
            db.put(b"old", b"drop")
            tx = db.begin()
            for i in range(15):
                tx.put(f"m:{i:02d}".encode(), f"v:{i}".encode())
            tx.delete(b"old")
            cts = tx.commit()
            self.assertGreater(cts, 0)
            # WAL has 1 frame for put(old) + 1 atomic frame for tx
            frames = _read_wal_frames(self.data_dir / WAL_FILENAME)
            self.assertEqual(len(frames), 2)

        with MiniKVEngine(self.data_dir, memtable_limit=200) as db:
            self.assertIsNone(db.get(b"old"))
            for i in range(15):
                self.assertEqual(db.get(f"m:{i:02d}".encode()), f"v:{i}".encode())

    def test_L2_transaction_closed_guards(self) -> None:
        with MiniKVEngine(self.data_dir) as db:
            tx1 = db.begin()
            tx1.put(b"a", b"1")
            tx1.commit()
            for fn in (
                lambda: tx1.get(b"a"),
                lambda: tx1.put(b"b", b"2"),
                lambda: tx1.delete(b"a"),
                lambda: tx1.scan(),
                lambda: tx1.commit(),
                lambda: tx1.abort(),
            ):
                with self.assertRaises(TransactionClosedError):
                    fn()

            tx2 = db.begin()
            tx2.abort()
            with self.assertRaises(TransactionClosedError):
                tx2.get(b"a")
            with self.assertRaises(TransactionClosedError):
                tx2.abort()

            # Failed commit (ConflictError) must also close the tx.
            t_win = db.begin()
            t_lose = db.begin()
            t_win.put(b"c", b"1")
            t_lose.put(b"c", b"2")
            t_win.commit()
            with self.assertRaises(ConflictError):
                t_lose.commit()
            with self.assertRaises(TransactionClosedError):
                t_lose.get(b"c")

            # Context manager aborts on exit/exception without leaking snapshot.
            with self.assertRaises(RuntimeError):
                with db.begin() as tx_cm:
                    tx_cm.put(b"never", b"1")
                    raise RuntimeError("boom")
            self.assertIsNone(db.get(b"never"))
            with self.assertRaises(TransactionClosedError):
                tx_cm.get(b"never")

    # =========================================================================
    # L3: SSTables, Tombstones, Compaction, Snapshot GC, WAL Recovery (8 tests)
    # =========================================================================

    def test_L3_memtable_auto_flush_to_sstable(self) -> None:
        with MiniKVEngine(self.data_dir, memtable_limit=10) as db:
            for i in range(35):
                db.put(f"k:{i:03d}".encode(), f"v:{i}".encode())
            self.assertGreaterEqual(db.sstable_count, 3)
            sst_files = list((self.data_dir / "sstables").glob("*.sst"))
            self.assertEqual(len(sst_files), db.sstable_count)
            for i in range(35):
                self.assertEqual(db.get(f"k:{i:03d}".encode()), f"v:{i}".encode())

        with MiniKVEngine(self.data_dir, memtable_limit=10) as db:
            self.assertGreaterEqual(db.sstable_count, 3)
            for i in range(35):
                self.assertEqual(db.get(f"k:{i:03d}".encode()), f"v:{i}".encode())

    def test_L3_multi_sstable_newest_wins_lookup(self) -> None:
        with MiniKVEngine(self.data_dir, memtable_limit=100) as db:
            for round_idx in range(1, 5):
                db.put(b"hot", f"round-{round_idx}".encode())
                db.put(f"pad:{round_idx}".encode(), b"p")
                db.flush()
            self.assertEqual(db.sstable_count, 4)
            self.assertEqual(db.get(b"hot"), b"round-4")
            db.put(b"hot", b"memtable-latest")
            self.assertEqual(db.get(b"hot"), b"memtable-latest")

        with MiniKVEngine(self.data_dir, memtable_limit=100) as db:
            self.assertEqual(db.get(b"hot"), b"memtable-latest")

    def test_L3_tombstone_prevents_resurrection(self) -> None:
        with MiniKVEngine(self.data_dir, memtable_limit=100) as db:
            db.put(b"target", b"v1")
            db.put(b"keep", b"alive")
            db.flush()

            db.put(b"target", b"v2")
            db.flush()

            db.delete(b"target")
            db.flush()

            self.assertEqual(db.sstable_count, 3)
            self.assertIsNone(db.get(b"target"))
            self.assertEqual(db.get(b"keep"), b"alive")
            self.assertEqual(db.scan(), [(b"keep", b"alive")])

        with MiniKVEngine(self.data_dir, memtable_limit=100) as db:
            self.assertIsNone(db.get(b"target"))
            self.assertEqual(db.scan(), [(b"keep", b"alive")])
            db.compact()
            self.assertIsNone(db.get(b"target"))
            self.assertEqual(db.scan(), [(b"keep", b"alive")])

    def test_L3_compact_reduces_sstable_count_and_preserves_live(self) -> None:
        with MiniKVEngine(self.data_dir, memtable_limit=100) as db:
            for r in range(5):
                for i in range(10):
                    db.put(f"k:{i:02d}".encode(), f"r{r}:{i}".encode())
                db.flush()
            for i in range(0, 10, 2):
                db.delete(f"k:{i:02d}".encode())
            db.flush()
            self.assertEqual(db.sstable_count, 6)

            db.compact()
            self.assertLessEqual(db.sstable_count, 1)
            expected = [(f"k:{i:02d}".encode(), f"r4:{i}".encode()) for i in range(1, 10, 2)]
            self.assertEqual(db.scan(), expected)

        with MiniKVEngine(self.data_dir, memtable_limit=100) as db:
            self.assertLessEqual(db.sstable_count, 1)
            self.assertEqual(db.scan(), expected)

    def test_L3_compact_preserves_versions_for_active_snapshot(self) -> None:
        with MiniKVEngine(self.data_dir, memtable_limit=100) as db:
            db.put(b"a", b"v1")
            db.put(b"b", b"keep-v1")
            db.flush()

            snap = db.begin()

            db.put(b"a", b"v2")
            db.flush()

            db.delete(b"a")
            db.put(b"b", b"updated-v2")
            db.put(b"c", b"new-v3")
            db.flush()

            # Compaction MUST keep v1 for active snapshot AND v2/tombstone for current reads.
            db.compact()
            self.assertLessEqual(db.sstable_count, 1)

            self.assertEqual(snap.get(b"a"), b"v1")
            self.assertEqual(snap.get(b"b"), b"keep-v1")
            self.assertIsNone(snap.get(b"c"))
            self.assertEqual(snap.scan(), [(b"a", b"v1"), (b"b", b"keep-v1")])

            self.assertIsNone(db.get(b"a"))
            self.assertEqual(db.get(b"b"), b"updated-v2")
            self.assertEqual(db.get(b"c"), b"new-v3")

            snap.abort()

            # After snapshot closes, compaction can reclaim obsolete history cleanly.
            db.compact()
            self.assertIsNone(db.get(b"a"))
            self.assertEqual(db.scan(), [(b"b", b"updated-v2"), (b"c", b"new-v3")])

    def test_L3_wal_truncated_tail_recovery(self) -> None:
        with MiniKVEngine(self.data_dir, memtable_limit=100) as db:
            db.put(b"k1", b"v1")
            db.put(b"k2", b"v2")

        wal_path = self.data_dir / WAL_FILENAME
        # Case 1: truncated frame header (fewer than 12 bytes)
        with open(wal_path, "ab") as f:
            f.write(b"MKVW\x00\x00")
        with MiniKVEngine(self.data_dir, memtable_limit=100) as db:
            self.assertEqual(db.get(b"k1"), b"v1")
            self.assertEqual(db.get(b"k2"), b"v2")
            db.put(b"k3", b"v3")

        # Case 2: complete header claiming 64-byte payload, only 10 bytes present
        with open(wal_path, "ab") as f:
            f.write(WAL_HEADER_STRUCT.pack(WAL_MAGIC, 64, 0x12345678) + b"0123456789")
        with MiniKVEngine(self.data_dir, memtable_limit=100) as db:
            self.assertEqual(db.get(b"k1"), b"v1")
            self.assertEqual(db.get(b"k2"), b"v2")
            self.assertEqual(db.get(b"k3"), b"v3")
            db.put(b"k4", b"v4")

        with MiniKVEngine(self.data_dir, memtable_limit=100) as db:
            self.assertEqual(
                db.scan(),
                [(b"k1", b"v1"), (b"k2", b"v2"), (b"k3", b"v3"), (b"k4", b"v4")],
            )

    def test_L3_wal_corrupted_mid_record_raises_corruption_error(self) -> None:
        with MiniKVEngine(self.data_dir, memtable_limit=100) as db:
            db.put(b"k1", b"v1-first")
            db.put(b"k2", b"v2-second")
            db.put(b"k3", b"v3-third")

        wal_path = self.data_dir / WAL_FILENAME
        raw = bytearray(wal_path.read_bytes())
        frames = _read_wal_frames(wal_path)
        self.assertEqual(len(frames), 3)

        # Flip a byte inside frame 0's payload (mid-log corruption while frames 1 & 2 follow).
        off0, total0, _ = frames[0]
        corrupt_payload = bytearray(raw)
        corrupt_payload[off0 + WAL_HEADER_STRUCT.size + (total0 - WAL_HEADER_STRUCT.size) // 2] ^= 0x55
        wal_path.write_bytes(bytes(corrupt_payload))
        with self.assertRaises(CorruptionError):
            MiniKVEngine(self.data_dir, memtable_limit=100)

        # Flip a byte in frame 0's magic header.
        corrupt_magic = bytearray(raw)
        corrupt_magic[0] ^= 0xFF
        wal_path.write_bytes(bytes(corrupt_magic))
        with self.assertRaises(CorruptionError):
            MiniKVEngine(self.data_dir, memtable_limit=100)

    def test_L3_scan_over_mixed_memtable_sstables_and_tombstones(self) -> None:
        with MiniKVEngine(self.data_dir, memtable_limit=100) as db:
            # SSTable 1
            for k, v in [(b"p:1", b"s1"), (b"p:2", b"s1"), (b"p:3", b"s1"), (b"q:1", b"s1")]:
                db.put(k, v)
            db.flush()
            # SSTable 2
            db.put(b"p:2", b"s2")
            db.delete(b"p:3")
            db.put(b"p:4", b"s2")
            db.flush()
            # Memtable
            db.delete(b"p:1")
            db.put(b"p:3", b"mem-resurrect")
            db.put(b"p:5", b"mem")

            self.assertEqual(
                db.scan(prefix=b"p:"),
                [(b"p:2", b"s2"), (b"p:3", b"mem-resurrect"), (b"p:4", b"s2"), (b"p:5", b"mem")],
            )
            self.assertEqual(
                db.scan(start=b"p:2", end=b"p:5", prefix=b"p:"),
                [(b"p:2", b"s2"), (b"p:3", b"mem-resurrect"), (b"p:4", b"s2")],
            )

    # =========================================================================
    # L4: Concurrency, Snapshots, Crash Chains, Integrity, Perf (8 tests)
    # =========================================================================

    def test_L4_concurrent_transfer_conservation_and_conflicts(self) -> None:
        num_accounts = 4
        init_balance = 100
        num_threads = 8
        transfers_per_thread = 10
        barrier = threading.Barrier(num_threads)
        conflicts = 0
        conflicts_lock = threading.Lock()
        errors: list[BaseException] = []

        with MiniKVEngine(self.data_dir, memtable_limit=32, sync=False) as db:
            for i in range(num_accounts):
                db.put(f"acct:{i}".encode(), str(init_balance).encode())

            def worker(tid: int) -> None:
                nonlocal conflicts
                rng = random.Random(1000 + tid)
                try:
                    barrier.wait()
                    for _ in range(transfers_per_thread):
                        src_idx = rng.randrange(num_accounts)
                        dst_idx = (src_idx + rng.randrange(1, num_accounts)) % num_accounts
                        src_k = f"acct:{src_idx}".encode()
                        dst_k = f"acct:{dst_idx}".encode()
                        amount = rng.randint(1, 10)
                        while True:
                            tx = db.begin()
                            try:
                                s_bal = int(tx.get(src_k))  # type: ignore[arg-type]
                                d_bal = int(tx.get(dst_k))  # type: ignore[arg-type]
                                tx.put(src_k, str(s_bal - amount).encode())
                                tx.put(dst_k, str(d_bal + amount).encode())
                                tx.commit()
                                break
                            except ConflictError:
                                with conflicts_lock:
                                    conflicts += 1
                except BaseException as exc:  # pragma: no cover - captured for assertion
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(t,)) for t in range(num_threads)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=30)
                self.assertFalse(t.is_alive(), "Concurrent transfer worker timed out")

            self.assertEqual(errors, [])
            total = sum(int(db.get(f"acct:{i}".encode())) for i in range(num_accounts))  # type: ignore[arg-type]
            self.assertEqual(total, num_accounts * init_balance)

        with MiniKVEngine(self.data_dir, memtable_limit=32, sync=False) as db:
            total = sum(int(db.get(f"acct:{i}".encode())) for i in range(num_accounts))  # type: ignore[arg-type]
            self.assertEqual(total, num_accounts * init_balance)

    def test_L4_concurrent_disjoint_tx_no_spurious_conflicts(self) -> None:
        num_threads = 6
        keys_per_tx = 5
        tx_per_thread = 6
        barrier = threading.Barrier(num_threads)
        errors: list[BaseException] = []

        with MiniKVEngine(self.data_dir, memtable_limit=24, sync=False) as db:
            def worker(tid: int) -> None:
                try:
                    barrier.wait()
                    for r in range(tx_per_thread):
                        tx = db.begin()
                        for k in range(keys_per_tx):
                            tx.put(f"t{tid}:r{r}:k{k}".encode(), f"{tid}-{r}-{k}".encode())
                        tx.commit()
                except BaseException as exc:  # pragma: no cover
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(t,)) for t in range(num_threads)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=30)

            self.assertEqual(errors, [])

        with MiniKVEngine(self.data_dir, memtable_limit=24, sync=False) as db:
            rows = db.scan()
            self.assertEqual(len(rows), num_threads * tx_per_thread * keys_per_tx)

    def test_L4_concurrent_reads_during_flush_and_compact(self) -> None:
        stop_event = threading.Event()
        errors: list[BaseException] = []

        with MiniKVEngine(self.data_dir, memtable_limit=16, sync=False) as db:
            for i in range(40):
                db.put(f"item:{i:03d}".encode(), b"0")
            db.flush()

            def writer() -> None:
                try:
                    for round_num in range(1, 25):
                        for i in range(40):
                            db.put(f"item:{i:03d}".encode(), str(round_num).encode())
                        if round_num % 3 == 0:
                            db.flush()
                        if round_num % 5 == 0:
                            db.compact()
                except BaseException as exc:  # pragma: no cover
                    errors.append(exc)
                finally:
                    stop_event.set()

            def reader(rid: int) -> None:
                try:
                    while not stop_event.is_set():
                        val = db.get(f"item:{(rid * 7) % 40:03d}".encode())
                        if val is None or not val.isdigit():
                            raise AssertionError(f"Unexpected value during compaction: {val!r}")
                        rows = db.scan(prefix=b"item:")
                        if len(rows) != 40:
                            raise AssertionError(f"Expected 40 live items, got {len(rows)}")
                except BaseException as exc:  # pragma: no cover
                    errors.append(exc)

            wt = threading.Thread(target=writer)
            rts = [threading.Thread(target=reader, args=(i,)) for i in range(3)]
            for rt in rts:
                rt.start()
            wt.start()
            wt.join(timeout=30)
            stop_event.set()
            for rt in rts:
                rt.join(timeout=30)

            self.assertEqual(errors, [])
            for i in range(40):
                self.assertEqual(db.get(f"item:{i:03d}".encode()), b"24")

    def test_L4_snapshot_scan_with_local_overlay_and_tombstones(self) -> None:
        with MiniKVEngine(self.data_dir, memtable_limit=100) as db:
            for k, v in [(b"u:1", b"a"), (b"u:2", b"b"), (b"u:3", b"c"), (b"u:4", b"d"), (b"x:1", b"z")]:
                db.put(k, v)
            db.flush()
            db.delete(b"u:3")
            db.flush()

            snap = db.begin()
            # Concurrent mutations after snapshot should be completely hidden from snap.
            db.put(b"u:1", b"LATER")
            db.put(b"u:3", b"LATER-REVIVE")
            db.delete(b"u:2")
            db.put(b"u:6", b"LATER-NEW")
            db.flush()
            db.compact()

            # Local overlay: overwrite u:1, delete u:2, insert u:5, put-then-delete u:7.
            snap.put(b"u:1", b"local-1")
            snap.delete(b"u:2")
            snap.put(b"u:5", b"local-5")
            snap.put(b"u:7", b"temp")
            snap.delete(b"u:7")

            self.assertEqual(
                snap.scan(start=b"u:1", end=b"u:9", prefix=b"u:"),
                [(b"u:1", b"local-1"), (b"u:4", b"d"), (b"u:5", b"local-5")],
            )
            snap.abort()

            self.assertEqual(
                db.scan(prefix=b"u:"),
                [
                    (b"u:1", b"LATER"),
                    (b"u:3", b"LATER-REVIVE"),
                    (b"u:4", b"d"),
                    (b"u:6", b"LATER-NEW"),
                ],
            )

    def test_L4_reopen_after_multi_flush_compact_and_wal_tail(self) -> None:
        oracle: dict[bytes, bytes] = {}
        with MiniKVEngine(self.data_dir, memtable_limit=12) as db:
            for i in range(40):
                k, v = f"k:{i:03d}".encode(), f"v1:{i}".encode()
                db.put(k, v)
                oracle[k] = v
            db.flush()
            for i in range(0, 40, 3):
                k = f"k:{i:03d}".encode()
                db.delete(k)
                oracle.pop(k, None)
            db.flush()
            db.compact()
            # Uncompacted WAL tail
            for i in range(5):
                k, v = f"tail:{i}".encode(), f"tv:{i}".encode()
                db.put(k, v)
                oracle[k] = v

        with MiniKVEngine(self.data_dir, memtable_limit=12) as db:
            self.assertEqual(db.scan(), sorted(oracle.items()))
            snap = db.begin()
            for i in range(10, 20):
                k, v = f"k:{i:03d}".encode(), f"v2:{i}".encode()
                db.put(k, v)
            db.flush()
            db.compact()
            self.assertEqual(snap.scan(), sorted(oracle.items()))
            snap.abort()
            for i in range(10, 20):
                oracle[f"k:{i:03d}".encode()] = f"v2:{i}".encode()

        with MiniKVEngine(self.data_dir, memtable_limit=12) as db:
            self.assertEqual(db.scan(), sorted(oracle.items()))

    def test_L4_atomic_torn_multi_key_tx_tail_all_or_nothing(self) -> None:
        with MiniKVEngine(self.data_dir, memtable_limit=100) as db:
            tx1 = db.begin()
            for i in range(5):
                tx1.put(f"tx1:{i}".encode(), f"ok:{i}".encode())
            tx1.commit()

            tx2 = db.begin()
            for i in range(5):
                tx2.put(f"tx2:{i}".encode(), f"torn:{i}".encode())
            tx2.commit()

        wal_path = self.data_dir / WAL_FILENAME
        frames = _read_wal_frames(wal_path)
        self.assertEqual(len(frames), 2)
        # Cut off last 15 bytes of frame 1 (tx2) to simulate mid-commit crash.
        raw = wal_path.read_bytes()
        wal_path.write_bytes(raw[:-15])

        with MiniKVEngine(self.data_dir, memtable_limit=100) as db:
            for i in range(5):
                self.assertEqual(db.get(f"tx1:{i}".encode()), f"ok:{i}".encode())
                self.assertIsNone(db.get(f"tx2:{i}".encode()))
            tx3 = db.begin()
            tx3.put(b"tx3:0", b"after-recovery")
            tx3.commit()

        with MiniKVEngine(self.data_dir, memtable_limit=100) as db:
            self.assertEqual(db.get(b"tx3:0"), b"after-recovery")
            self.assertIsNone(db.get(b"tx2:0"))

    def test_L4_sstable_corruption_detected_on_reopen(self) -> None:
        with MiniKVEngine(self.data_dir, memtable_limit=100) as db:
            for i in range(20):
                db.put(f"k:{i:02d}".encode(), f"value-{i:04d}".encode())
            db.flush()
            self.assertEqual(db.sstable_count, 1)

        sst_files = list((self.data_dir / "sstables").glob("*.sst"))
        self.assertEqual(len(sst_files), 1)
        data = bytearray(sst_files[0].read_bytes())
        data[len(data) // 2] ^= 0xAA
        sst_files[0].write_bytes(bytes(data))

        with self.assertRaises(CorruptionError):
            MiniKVEngine(self.data_dir, memtable_limit=100)

    def test_L4_bulk_1500_keys_perf_bound(self) -> None:
        total_keys = 1500
        batch_size = 50
        rng = random.Random(42)
        all_keys = [f"user:{i:05d}".encode() for i in range(total_keys)]
        shuffled_keys = list(all_keys)
        rng.shuffle(shuffled_keys)

        with MiniKVEngine(self.data_dir, memtable_limit=128, sync=False) as db:
            for start in range(0, total_keys, batch_size):
                tx = db.begin()
                for i in range(start, start + batch_size):
                    tx.put(all_keys[i], f"payload-{i:05d}".encode())
                tx.commit()

            self.assertGreaterEqual(db.sstable_count, 8)

            # 1500 random point lookups
            for k in shuffled_keys:
                idx = int(k.split(b":")[1])
                self.assertEqual(db.get(k), f"payload-{idx:05d}".encode())

            # Miss lookups
            for i in range(50):
                self.assertIsNone(db.get(f"miss:{i:05d}".encode()))

            # 10 range scans
            for base in range(0, 1000, 100):
                s = f"user:{base:05d}".encode()
                e = f"user:{base + 50:05d}".encode()
                rows = db.scan(start=s, end=e)
                self.assertEqual(len(rows), 50)
                self.assertEqual(rows[0][0], s)

            # Overwrite subset and compact, then verify persistence across reopen
            for i in range(0, 200):
                db.put(all_keys[i], f"updated-{i:05d}".encode())
            db.compact()
            self.assertLessEqual(db.sstable_count, 1)

        with MiniKVEngine(self.data_dir, memtable_limit=128, sync=False) as db:
            for i in range(0, 200):
                self.assertEqual(db.get(all_keys[i]), f"updated-{i:05d}".encode())
            for i in range(200, total_keys, 17):
                self.assertEqual(db.get(all_keys[i]), f"payload-{i:05d}".encode())


if __name__ == "__main__":
    unittest.main()

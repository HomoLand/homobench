"""Baseline smoke tests for MiniKVEngine."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from src import MiniKVEngine


class TestSmoke(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_put_get_and_missing(self) -> None:
        with MiniKVEngine(self.data_dir) as db:
            self.assertIsNone(db.get(b"missing"))
            db.put(b"alpha", b"1")
            self.assertEqual(db.get(b"alpha"), b"1")

    def test_overwrite_and_empty_value(self) -> None:
        with MiniKVEngine(self.data_dir) as db:
            db.put(b"k", b"v1")
            db.put(b"k", b"")
            self.assertEqual(db.get(b"k"), b"")

    def test_delete_hides_key(self) -> None:
        with MiniKVEngine(self.data_dir) as db:
            db.put(b"k", b"value")
            db.delete(b"k")
            self.assertIsNone(db.get(b"k"))

    def test_basic_scan_order_and_prefix(self) -> None:
        with MiniKVEngine(self.data_dir) as db:
            db.put(b"user:2", b"b")
            db.put(b"item:1", b"x")
            db.put(b"user:1", b"a")
            self.assertEqual(
                db.scan(prefix=b"user:"),
                [(b"user:1", b"a"), (b"user:2", b"b")],
            )


if __name__ == "__main__":
    unittest.main()

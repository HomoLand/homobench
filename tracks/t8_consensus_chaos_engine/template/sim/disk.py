"""Atomic, in-memory persistence. No mutable references escape the disk."""
from dataclasses import dataclass, replace

from .types import LogEntry, SnapshotMeta


@dataclass(frozen=True)
class PersistentState:
    current_term: int = 0
    voted_for: str | None = None
    log: tuple[LogEntry, ...] = ()
    snapshot_meta: SnapshotMeta = SnapshotMeta(0, 0)
    snapshot_data: bytes = b""


def size(value):
    return len(repr(value).encode("utf-8"))


class CountingDisk:
    def __init__(self, node_id):
        self.node_id = node_id
        self._durable = PersistentState()
        self._syncs = self._bytes = self._snapshots = 0
        self.simulate_crash()

    @property
    def fsync_calls(self):
        return self._syncs

    @property
    def bytes_written(self):
        return self._bytes

    @property
    def snapshot_commits(self):
        return self._snapshots

    def _stage(self, cost, **changes):
        self._previous = self._staged
        self._staged = replace(self._staged, **changes)
        self._pending_bytes += cost

    def write_meta(self, term, voted_for):
        self._stage(size((term, voted_for)), current_term=term, voted_for=voted_for)

    def write_log(self, entries):
        entries = tuple(entries)
        self._stage(size(entries), log=entries)

    def append_log(self, entries):
        entries = tuple(entries)
        self._stage(size(entries), log=self._staged.log + entries)

    def truncate_log_suffix(self, from_index):
        log = tuple(e for e in self._staged.log if e.index < from_index)
        self._stage(size(from_index), log=log)

    def write_snapshot(self, meta, data):
        self._stage(size(meta) + len(data), snapshot_meta=meta, snapshot_data=bytes(data))
        self._snapshot_dirty = True

    def fsync(self):
        self._durable = self._staged
        self._syncs += 1
        self._bytes += self._pending_bytes
        self._snapshots += int(self._snapshot_dirty)
        self._pending_bytes = 0
        self._snapshot_dirty = False
        self._previous = self._durable

    def load_durable(self) -> PersistentState:
        return self._durable

    def inject_torn_tail(self):
        self._tear = True

    def simulate_crash(self):
        if getattr(self, "_tear", False):
            # Tear off the last write first. Even the remaining unflushed
            # prefix is lost: a crash cannot promote staging to durable state.
            self._staged = self._previous
        self._tear = self._snapshot_dirty = False
        self._pending_bytes = 0
        self._previous = self._staged = self._durable

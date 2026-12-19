from sim.types import LogEntry


class KVStateMachine:
    def __init__(self):
        raise NotImplementedError

    def apply(self, entry: LogEntry) -> tuple[bool, str | None]:
        """Return (applied, post-operation value), cached by (client_id, seq)."""
        raise NotImplementedError

    def get(self, key: str) -> str | None:
        raise NotImplementedError

    def snapshot(self) -> bytes:
        raise NotImplementedError

    def restore(self, data: bytes) -> None:
        raise NotImplementedError

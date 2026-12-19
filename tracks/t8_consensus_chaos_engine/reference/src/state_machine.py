import json

from sim.types import LogEntry


class KVStateMachine:
    def __init__(self):
        self.values = {}
        self.results = {}

    def apply(self, entry: LogEntry) -> tuple[bool, str | None]:
        if entry.op == "NOOP":
            return False, None
        identity = entry.client_id, entry.seq
        if identity not in self.results:
            old = self.get(entry.key)
            applied = entry.op != "CAS" or old == entry.expected
            if applied:
                if entry.op == "DELETE" or entry.value is None:
                    self.values.pop(entry.key, None)
                else:
                    self.values[entry.key] = entry.value
            self.results[identity] = applied, self.get(entry.key)
        return self.results[identity]

    def get(self, key: str) -> str | None:
        return self.values.get(key)

    def snapshot(self) -> bytes:
        rows = [[client, seq, *result] for (client, seq), result in sorted(self.results.items())]
        return json.dumps([self.values, rows], sort_keys=True, separators=(",", ":")).encode()

    def restore(self, data: bytes) -> None:
        self.values, rows = json.loads(data)
        self.results = {(client, seq): (applied, value) for client, seq, applied, value in rows}

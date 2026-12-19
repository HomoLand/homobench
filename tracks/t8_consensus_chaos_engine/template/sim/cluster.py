"""Single-threaded virtual clock and lifecycle driver."""
from dataclasses import dataclass
from random import Random

from .disk import CountingDisk
from .network import SimulatedNetwork
from .types import ClientReadResp, ClientWriteResp


@dataclass(frozen=True)
class Reply:
    complete_tick: int
    node_id: str
    response: ClientWriteResp | ClientReadResp


class SimulatedCluster:
    def __init__(self, node_ids, seed, node_factory, *, election_timeout_range=(15, 30),
                 heartbeat_interval=4, snapshot_threshold=64, snapshot_chunk_bytes=256):
        self.ids = tuple(sorted(node_ids))
        self.network = SimulatedNetwork(seed)
        self.disks = {i: CountingDisk(i) for i in self.ids}
        self.replies = []
        self.events = []
        self._factory = node_factory
        self._rng = {i: Random(f"{seed}:{i}") for i in self.ids}
        self._config = dict(election_timeout_range=election_timeout_range,
                            heartbeat_interval=heartbeat_interval,
                            snapshot_threshold=snapshot_threshold,
                            snapshot_chunk_bytes=snapshot_chunk_bytes)
        self._nodes = {}
        for i in self.ids:
            self.restart(i)

    @property
    def now(self):
        return self.network.now

    def live(self):
        return tuple(i for i in self.ids if i in self._nodes)

    def state(self, node_id):
        return self._nodes[node_id].debug_state()

    def leaders(self):
        return [i for i in self.live() if self.state(i)["role"] == "leader"]

    def _send(self, src, dst, msg):
        self.events.append((self.now, "send", src, dst, msg))
        self.network.send(src, dst, msg)

    def _receive(self, src, dst, msg):
        if dst not in self._nodes:
            return False
        self.events.append((self.now, "deliver", src, dst, msg))
        self._nodes[dst].on_rpc(src, msg)
        return True

    def _reply(self, src, resp):
        self.events.append((self.now, "reply", src, None, resp))
        self.replies.append(Reply(self.now, src, resp))

    def tick(self, n=1):
        for _ in range(n):
            self.network.now += 1
            for i in self.live():
                self._nodes[i].on_tick(self.now)
            self.network.deliver(self._receive)

    def crash(self, node_id):
        self.events.append((self.now, "crash", node_id, None, None))
        self._nodes.pop(node_id, None)
        self.disks[node_id].simulate_crash()

    def restart(self, node_id):
        if node_id in self._nodes:
            raise ValueError("already running")
        self.events.append((self.now, "restart", node_id, None, None))
        self._nodes[node_id] = self._factory(
            node_id, tuple(i for i in self.ids if i != node_id), self.disks[node_id],
            lambda dst, msg: self._send(node_id, dst, msg),
            lambda resp: self._reply(node_id, resp), rng=self._rng[node_id],
            now=self.now, **self._config)

    def submit_write(self, target_node, req):
        self.events.append((self.now, "write", None, target_node, req))
        if target_node in self._nodes:
            self._nodes[target_node].on_client_write(req)

    def submit_read(self, target_node, req):
        self.events.append((self.now, "read", None, target_node, req))
        if target_node in self._nodes:
            self._nodes[target_node].on_client_read(req)

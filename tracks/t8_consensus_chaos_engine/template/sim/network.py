"""Deterministic directed links. Fault settings affect sends, not queued packets."""
from collections import Counter
import heapq
from random import Random


class SimulatedNetwork:
    def __init__(self, seed):
        self.now = 0
        self._rng = Random(seed)
        self._queue = []
        self._seq = 0
        self._drops = {}
        self._delay = (1, 1)
        self._duplicate = 0
        self.rpc_sent = self.rpc_delivered = self.rpc_bytes = 0
        self.rpc_by_type = Counter()

    def partition(self, group_a, group_b):
        a, b = tuple(group_a), tuple(group_b)
        for src in a:
            for dst in b:
                self.set_link_drop(src, dst, True)
                self.set_link_drop(dst, src, True)

    def heal_all(self):
        self._drops.clear()
        self.set_reorder_delay(1, 1)
        self.set_duplicate_prob(0)

    def set_link_drop(self, src, dst, drop_prob_or_bool):
        if not 0 <= drop_prob_or_bool <= 1:
            raise ValueError("drop probability")
        self._drops[src, dst] = drop_prob_or_bool

    def set_reorder_delay(self, min_delay, max_delay):
        if not 1 <= min_delay <= max_delay:
            raise ValueError("positive tick delays required")
        self._delay = min_delay, max_delay

    def set_duplicate_prob(self, prob):
        if not 0 <= prob <= 1:
            raise ValueError("duplicate probability")
        self._duplicate = prob

    def send(self, src, dst, msg):
        self.rpc_sent += 1
        self.rpc_by_type[type(msg).__name__] += 1
        self.rpc_bytes += len(repr(msg).encode("utf-8"))
        if self._rng.random() < self._drops.get((src, dst), 0):
            return
        for _ in range(1 + (self._rng.random() < self._duplicate)):
            self._seq += 1
            due = self.now + self._rng.randint(*self._delay)
            heapq.heappush(self._queue, (due, self._seq, src, dst, msg))

    def deliver(self, receive):
        while self._queue and self._queue[0][0] <= self.now:
            _, _, src, dst, msg = heapq.heappop(self._queue)
            if receive(src, dst, msg):
                self.rpc_delivered += 1

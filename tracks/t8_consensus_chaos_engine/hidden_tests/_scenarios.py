"""Public-interface drivers for packet-level transcripts and end-to-end histories."""
from dataclasses import replace
from random import Random

from linearizability import Operation, is_linearizable
from sim.cluster import SimulatedCluster
from sim.disk import CountingDisk
from sim.types import (
    AppendEntriesReq, AppendEntriesResp, ClientReadReq, ClientReadResp,
    ClientWriteReq, ClientWriteResp, LogEntry, PreVoteResp, RequestVoteResp,
)
from src.raft_node import RaftNode


IDS = ("N1", "N2", "N3")
FIVE = (*IDS, "N4", "N5")


def cluster(seed=27, **config):
    c = SimulatedCluster(IDS, seed, RaftNode, **config)
    c.tick(100)
    leader, = c.leaders()
    return c, leader


def call(c, leader, req, limit=12):
    start = len(c.replies)
    read = isinstance(req, ClientReadReq)
    (c.submit_read if read else c.submit_write)(leader, req)
    for _ in range(limit + 1):
        for r in c.replies[start:]:
            resp = r.response
            if resp.request_id == req.request_id:
                assert r.node_id == leader and resp.ok and resp.error is None, r
                assert isinstance(resp, ClientReadResp if read else ClientWriteResp), r
                return resp
        c.tick()
    raise AssertionError(f"no response for {req} on {leader} in {limit} ticks")


def put(n, value=None, key="x"):
    return ClientWriteReq(f"w{n}", "writer", n, "PUT", key, str(n) if value is None else value)


def isolate(c, node):
    others = tuple(i for i in c.ids if i != node)
    c.network.partition([node], others)
    return others


def reboot(c):
    for i in c.live():
        c.disks[i].inject_torn_tail()
        c.crash(i)
    for i in c.ids:
        c.restart(i)
    c.tick(140)
    leader, = c.leaders()
    return leader


class Rig:
    """One real node with a manual wire. Capture durable state *inside* callbacks."""
    def __init__(self, node="N1", ids=IDS, *, disk=None, term=0, log=(), **config):
        self.id = node
        self.ids = ids
        self.peers = tuple(i for i in ids if i != node)
        self.disk = disk or CountingDisk(node)
        if term:
            self.disk.write_meta(term, None)
            self.disk.write_log(log)
            self.disk.fsync()
        self.out, self.replies = [], []
        self.now = 0
        self.node = RaftNode(node, self.peers, self.disk, self.send, self.reply,
                             rng=Random(11), election_timeout_range=(15, 15),
                             snapshot_threshold=100_000, **config)

    def send(self, dst, msg):
        self.out.append((dst, msg, self.disk.load_durable()))

    def reply(self, resp):
        self.replies.append(resp)

    def state(self):
        return self.node.debug_state()

    def tick(self, n=15):
        for _ in range(n):
            self.now += 1
            self.node.on_tick(self.now)

    def rpc(self, peer, msg):
        self.node.on_rpc(peer, msg)

    def latest(self, kind, peer=None):
        for dst, msg, state in reversed(self.out):
            if isinstance(msg, kind) and (peer is None or peer == dst):
                return msg, state
        raise AssertionError(f"missing {kind.__name__} -> {peer}")

    def exchange(self, peer, req, kind):
        self.out.clear()
        self.rpc(peer, req)
        return self.latest(kind, peer)

    def elect(self, commit=True):
        term = self.disk.load_durable().current_term + 1
        self.tick()
        voters = self.peers[:len(self.ids) // 2]
        for peer in voters:
            self.rpc(peer, PreVoteResp(term, True, peer))
        for peer in voters:
            self.rpc(peer, RequestVoteResp(term, True, peer))
        assert self.state()["role"] == "leader"
        if commit:
            for peer in voters:
                self.ack(peer)
        return term

    def ack(self, peer, context=None, index=None):
        st = self.state()
        self.rpc(peer, AppendEntriesResp(st["current_term"], True, peer,
                                        st["last_log_index"] if index is None else index,
                                        read_context=context))

    def read_context(self, request_id):
        self.out.clear()
        self.node.on_client_read(ClientReadReq(request_id, "x"))
        contexts = [msg.read_context for _, msg, _ in self.out if isinstance(msg, AppendEntriesReq)
                    and msg.read_context is not None]
        assert contexts and type(contexts[0]) is int, "missing fresh ReadIndex round"
        return contexts[0]


def lagging(seed=27):
    c, leader = cluster(seed, snapshot_threshold=5, snapshot_chunk_bytes=128)
    lag = next(i for i in c.ids if i != leader)
    isolate(c, lag)
    for i in range(16):
        call(c, leader, put(i, "v" * 160 + str(i), f"k{i}"))
    c.tick(10)
    assert c.disks[leader].snapshot_commits > 0
    return c, leader, lag


def logs(terms):
    return tuple(LogEntry(i, term, "NOOP") for i, term in enumerate(terms, 1))


def _fault(c, profile, leader, rng):
    net = c.network
    other = rng.choice([i for i in c.ids if i != leader])
    if profile in ("partition", "combined"):
        isolate(c, leader)
    if profile == "asymmetric":
        net.set_link_drop(leader, other, True)
        net.set_link_drop(other, leader, 0.25)
    if profile in ("reorder", "combined"):
        net.set_reorder_delay(1, 6)
        net.set_duplicate_prob(0.35)
    if profile == "snapshot":
        isolate(c, other)
    if profile in ("crash", "combined"):
        victim = leader if profile == "crash" else other
        c.disks[victim].inject_torn_tail()
        c.crash(victim)
        return victim
    return None


def _verify_read_rounds(events, seed):
    """Even a lucky local read needs a fresh, independently witnessed quorum."""
    starts, rounds = {}, {}
    used = set()
    for pos, (_, kind, src, dst, msg) in enumerate(events):
        if kind == "read":
            starts[msg.request_id] = pos
        elif kind == "send" and isinstance(msg, AppendEntriesReq) and msg.read_context is not None:
            key = src, msg.term, msg.read_context
            _, contacted, _ = rounds.setdefault(key, (pos, set(), set()))
            contacted.add(dst)
        elif kind == "deliver" and isinstance(msg, AppendEntriesResp) and msg.success:
            key = dst, msg.term, msg.read_context
            if key in rounds and src in rounds[key][1]:
                rounds[key][2].add(src)
        elif kind == "reply" and isinstance(msg, ClientReadResp) and msg.ok:
            # All fuzz clusters have three members: self plus one remote ACK.
            eligible = [(start, key) for key, (start, _, votes) in rounds.items()
                        if key[0] == src and start > starts[msg.request_id] and votes and key not in used]
            assert eligible, (seed, "read without fresh quorum", msg.request_id)
            used.add(min(eligible)[1])


def chaos(profile, seed):
    """Three retry batches and a final lost-reply probe across a leadership change."""
    rng = Random(seed)
    heavy = profile in ("snapshot", "combined")
    c, leader = cluster(seed, snapshot_threshold=3 if heavy else 64, snapshot_chunk_bytes=128)
    attempts, history, answered = {}, [], set()
    rejected_reads = set()
    cursor = 0
    seen_leaders = {}

    def tick(n):
        nonlocal cursor
        for _ in range(n):
            c.tick()
            for i in c.leaders():
                term = c.state(i)["current_term"]
                assert seen_leaders.setdefault(term, i) == i, (seed, "two leaders", term)
            for reply in c.replies[cursor:]:
                resp = reply.response
                rid = resp.request_id
                assert rid not in answered, (seed, "duplicate response", rid)
                answered.add(rid)
                target, pos, read = attempts[rid]
                assert reply.node_id == target
                assert isinstance(resp, ClientReadResp if read else ClientWriteResp)
                if not resp.ok:
                    assert resp.error == "NOT_LEADER"
                    if read:
                        rejected_reads.add(pos)  # definite failure, not an outstanding read
                    continue
                assert resp.error is None
                result = (resp.found if read else resp.applied, resp.value)
                assert type(result[0]) is bool
                history[pos] = replace(history[pos], complete_tick=reply.complete_tick,
                                       observed_result=result)
            cursor = len(c.replies)

    def submit(target, req):
        read = isinstance(req, ClientReadReq)
        attempts[req.request_id] = target, len(history), read
        if read:
            history.append(Operation(req.request_id, c.now, None, "GET", req.key))
            c.submit_read(target, req)
        else:
            history.append(Operation((req.client_id, req.seq), c.now, None, req.op,
                                     req.key, req.value, req.expected))
            c.submit_write(target, req)

    for batch in range(3):
        key = rng.choice(["x", "y"])
        value = rng.choice(["", "a", "b", "δ", "c" * 180])
        writes = [ClientWriteReq(f"{batch}:put", "p", batch, "PUT", key, value),
                  ClientWriteReq(f"{batch}:cas", "q", batch, "CAS", key, "z",
                                 rng.choice([None, value, "z"]))]
        if batch % 2:
            writes[0] = replace(writes[0], op="DELETE", value=None)
        start = len(history)
        submit(leader, writes[0])
        tick(rng.randint(0, 2))
        victim = _fault(c, profile, leader, rng)
        target = rng.choice(c.live()) if victim == leader else leader
        submit(target, writes[1])
        submit(target, ClientReadReq(f"{batch}:read", key))
        tick(rng.randint(35, 60))
        if profile in ("asymmetric", "reorder", "snapshot"):
            assert all(x.complete_tick is not None for x in history[start:]), (seed, "live quorum stalled")
        if victim is not None:
            c.restart(victim)
        candidates = [i for i in c.leaders() if i != leader]
        if candidates:
            submit(candidates[0], ClientReadReq(f"{batch}:other", key))
        tick(14)
        c.network.heal_all()
        tick(125)
        leader, = c.leaders()
        for req in writes:
            submit(leader, replace(req, request_id=req.request_id + ":retry"))
        tick(20)
        assert all(x.complete_tick is not None for x in history[-2:]), (seed, "no progress")
        assert all(rid in answered for rid, (_, _, read) in attempts.items() if read), (seed, "hung read")
        applied = {c.state(i)["last_applied"] for i in c.ids}
        assert len(applied) == 1, (seed, "failed to converge")
        if heavy:
            end = applied.pop()
            for disk in c.disks.values():
                state = disk.load_durable()
                base = state.snapshot_meta.last_included_index
                assert 0 <= end - base < 3, (seed, "missing or premature compaction", base, end)
                assert all(e.index > base for e in state.log), (seed, "untrimmed snapshot prefix")

    # This write may reach zero, one or both peers. Its missing response must
    # neither impose a completion deadline nor force the checker to discard it.
    for peer in c.ids:
        if peer != leader:
            c.network.set_link_drop(leader, peer, rng.choice([True, False]))
    submit(leader, ClientWriteReq("uncertain", "lost", 1, "PUT", "x", "last"))
    tick(1)
    c.crash(leader)
    c.network.heal_all()
    tick(130)
    new, = c.leaders()
    submit(new, ClientReadReq("final-x", "x"))
    submit(new, ClientReadReq("final-y", "y"))
    tick(12)
    assert c.now <= 2000 and len({x.logical_id for x in history}) <= 16
    assert all(x.complete_tick is not None for x in history[-2:]), (seed, "final read timeout")
    _verify_read_rounds(c.events, seed)
    logical = [op for i, op in enumerate(history) if i not in rejected_reads]
    assert is_linearizable(logical), (seed, profile, logical)

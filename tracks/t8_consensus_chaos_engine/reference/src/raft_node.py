"""Raft with absolute log indices, pre-voting and quorum-confirmed reads."""
from dataclasses import dataclass

from sim.types import (
    AppendEntriesReq, AppendEntriesResp, ClientReadReq, ClientReadResp,
    ClientWriteReq, ClientWriteResp, InstallSnapshotReq, InstallSnapshotResp,
    LogEntry, PreVoteReq, PreVoteResp, RequestVoteReq, RequestVoteResp, SnapshotMeta,
)
from .state_machine import KVStateMachine


@dataclass
class ReadRound:
    request: ClientReadReq
    voters: set[str]


class RaftNode:
    def __init__(self, node_id, peers, disk, send_rpc, reply_client, *, rng, now=0,
                 election_timeout_range=(15, 30), heartbeat_interval=4,
                 snapshot_threshold=64, snapshot_chunk_bytes=256):
        self.id, self.peers, self.disk = node_id, peers, disk
        self.quorum = (len(peers) + 1) // 2 + 1
        self.send_rpc, self.reply_client = send_rpc, reply_client
        self.rng, self.now = rng, now
        self.timeouts, self.interval = election_timeout_range, heartbeat_interval
        self.threshold, self.chunk = snapshot_threshold, snapshot_chunk_bytes
        state = disk.load_durable()
        self.term, self.vote = state.current_term, state.voted_for
        self.log = list(state.log)
        self.base = state.snapshot_meta.last_included_index
        self.base_term = state.snapshot_meta.last_included_term
        self.image = state.snapshot_data
        self.machine = KVStateMachine()
        if self.base:
            self.machine.restore(self.image)
        self.commit = self.base
        self.role, self.leader = "follower", None
        self.recent_until = now
        self.incoming = None
        self.writes = {}
        self.reads = {}
        self.serial = 0
        self._reset_timer()

    @property
    def last(self):
        return self.base + len(self.log)

    def _term_at(self, index):
        if index == self.base:
            return self.base_term
        if self.base < index <= self.last:
            return self.log[index - self.base - 1].term
        return None

    def debug_state(self) -> dict:
        return dict(role=self.role, current_term=self.term, commit_index=self.commit,
                    last_applied=self.commit, last_log_index=self.last)

    def _reset_timer(self):
        self.deadline = self.now + self.rng.randint(*self.timeouts)

    def _persist_vote(self, term, vote):
        self.term, self.vote = term, vote
        self.disk.write_meta(term, vote)
        self.disk.fsync()

    def _reject(self, req):
        response = ClientReadResp if isinstance(req, ClientReadReq) else ClientWriteResp
        self.reply_client(response(req.request_id, False, leader_hint=self.leader, error="NOT_LEADER"))

    def _follow(self, term, leader=None):
        if term > self.term:
            self._persist_vote(term, None)
            self.incoming = None
            self.recent_until = self.now
        self.role, self.leader = "follower", leader
        if leader is not None:
            self.recent_until = self.now + self.timeouts[0]
        self._reset_timer()
        for read in self.reads.values():
            self._reject(read.request)
        for request in self.writes.values():
            self._reject(request)
        self.reads.clear()
        self.writes.clear()

    def on_tick(self, now: int) -> None:
        self.now = now
        if self.role == "leader":
            if now >= self.deadline:
                self._broadcast()
                if self.commit >= self.barrier:
                    for context in self.reads:
                        self._broadcast(context)
                self.deadline = now + self.interval
        elif now >= self.deadline:
            self._campaign(pre=True)

    def _campaign(self, pre):
        self._reset_timer()
        self.leader = None
        self.votes = {self.id}
        if pre:
            self.role = "pre_candidate"
            request = PreVoteReq(self.term + 1, self.id, self.last, self._term_at(self.last))
        else:
            self.role = "candidate"
            self._persist_vote(self.term + 1, self.id)
            request = RequestVoteReq(self.term, self.id, self.last, self._term_at(self.last))
        for peer in self.peers:
            self.send_rpc(peer, request)
        self._check_votes()

    def _check_votes(self):
        if len(self.votes) < self.quorum:
            return
        if self.role == "pre_candidate":
            self._campaign(pre=False)
            return
        self.role, self.leader = "leader", self.id
        self.deadline = self.now + self.interval
        self.barrier = self.last + 1
        self.match = dict.fromkeys(self.peers, 0)
        self.next_index = dict.fromkeys(self.peers, self.barrier)
        self.offsets = {}
        self._propose(LogEntry(self.barrier, self.term, "NOOP"))

    def _fresh(self, msg):
        return (msg.last_log_term, msg.last_log_index) >= (self._term_at(self.last), self.last)

    def on_rpc(self, src: str, msg) -> None:
        if isinstance(msg, PreVoteReq):
            grant = (msg.term > self.term and self.role != "leader" and
                     self.now >= self.recent_until and self._fresh(msg))
            self.send_rpc(src, PreVoteResp(msg.term if grant else self.term, grant, self.id))
            return
        if isinstance(msg, PreVoteResp) and msg.vote_granted:
            if self.role == "pre_candidate" and msg.term == self.term + 1:
                self.votes.add(src)
                self._check_votes()
            return
        if msg.term > self.term:
            self._follow(msg.term)
        if isinstance(msg, RequestVoteReq):
            grant = msg.term == self.term and self.vote in (None, src) and self._fresh(msg)
            if grant:
                if self.vote != src:
                    self._persist_vote(self.term, src)
                self._follow(self.term)
            self.send_rpc(src, RequestVoteResp(self.term, grant, self.id))
        elif isinstance(msg, AppendEntriesReq):
            self._append(src, msg)
        elif isinstance(msg, InstallSnapshotReq):
            self._install(src, msg)
        elif msg.term == self.term:
            if isinstance(msg, RequestVoteResp) and self.role == "candidate" and msg.vote_granted:
                self.votes.add(src)
                self._check_votes()
            elif self.role == "leader":
                if isinstance(msg, AppendEntriesResp):
                    self._ack(src, msg)
                elif isinstance(msg, InstallSnapshotResp):
                    self._snapshot_ack(src, msg)

    def _append(self, src, msg):
        def respond(ok, match=0, term=None, index=0):
            self.send_rpc(src, AppendEntriesResp(self.term, ok, self.id, match, term, index,
                                                 msg.read_context))

        if msg.term < self.term:
            return respond(False)
        self._follow(msg.term, src)
        prev = msg.prev_log_index
        if prev < self.base or prev > self.last:
            return respond(False, index=self.base + 1 if prev < self.base else self.last + 1)
        local = self._term_at(prev)
        if local != msg.prev_log_term:
            first = prev
            while first > self.base and self._term_at(first - 1) == local:
                first -= 1
            return respond(False, term=local, index=first)
        for pos, entry in enumerate(msg.entries):
            if self._term_at(entry.index) != entry.term:
                if entry.index <= self.commit:
                    return respond(False, index=self.commit + 1)
                if entry.index <= self.last:
                    del self.log[entry.index - self.base - 1:]
                    self.disk.truncate_log_suffix(entry.index)
                self.log.extend(msg.entries[pos:])
                self.disk.append_log(msg.entries[pos:])
                self.disk.fsync()
                break
        matched = prev + len(msg.entries)
        self._apply(min(msg.leader_commit, matched))
        respond(True, matched)

    def _propose(self, entry):
        self.disk.append_log([entry])
        self.disk.fsync()
        self.log.append(entry)
        self._broadcast()
        self._advance()

    def _broadcast(self, context=None):
        for peer in self.peers:
            self._replicate(peer, context)

    def _replicate(self, peer, context=None):
        index = self.next_index[peer]
        if index <= self.base:
            offset = self.offsets.get(peer, 0)
            chunk = self.image[offset:offset + self.chunk]
            request = InstallSnapshotReq(self.term, self.id, self.base, self.base_term, offset,
                                         chunk, offset + len(chunk) == len(self.image))
        else:
            entries = tuple(self.log[index - self.base - 1:])
            request = AppendEntriesReq(self.term, self.id, index - 1, self._term_at(index - 1),
                                       entries, self.commit, context)
        self.send_rpc(peer, request)

    def _ack(self, peer, msg):
        if not msg.success:
            jump = msg.conflict_index
            if msg.conflict_term is not None:
                for i in range(self.last, self.base - 1, -1):
                    if self._term_at(i) == msg.conflict_term:
                        jump = i + 1
                        break
            index = max(self.match[peer] + 1, jump)
            if index < self.next_index[peer]:
                self.next_index[peer] = index
                self._replicate(peer)
            return
        self.match[peer] = max(self.match[peer], msg.match_index)
        self.next_index[peer] = self.match[peer] + 1
        self._advance()
        read = self.reads.get(msg.read_context)
        if read is not None and self.commit >= self.barrier:
            read.voters.add(peer)
            self._finish_read(msg.read_context)

    def _advance(self):
        floor = sorted([self.last, *self.match.values()])[-self.quorum]
        # A replicated older term is not a commitment certificate (Figure 8).
        if floor > self.commit and self._term_at(floor) == self.term:
            crossed = self.commit < self.barrier
            self._apply(floor)
            if crossed:
                for context in list(self.reads):
                    self._start_read(context)

    def _apply(self, target):
        while self.commit < target:
            entry = self.log[self.commit - self.base]
            applied, value = self.machine.apply(entry)
            self.commit = entry.index
            req = self.writes.pop(entry.index, None)
            if req is not None:
                self.reply_client(ClientWriteResp(req.request_id, True, value, applied))
        if self.commit - self.base >= self.threshold:
            self._compact()

    def _compact(self):
        term = self._term_at(self.commit)
        del self.log[:self.commit - self.base]
        self.base, self.base_term = self.commit, term
        self.image = self.machine.snapshot()
        self.disk.write_snapshot(SnapshotMeta(self.base, term), self.image)
        self.disk.write_log(self.log)
        self.disk.fsync()
        self.offsets = {}
        self.incoming = None

    def _install(self, src, msg):
        index, term = msg.last_included_index, msg.last_included_term

        def respond(offset, ok):
            self.send_rpc(src, InstallSnapshotResp(self.term, self.id, index, term, offset, ok))

        if msg.term < self.term:
            return respond(0, False)
        self._follow(msg.term, src)
        end = msg.offset + len(msg.data)
        if index <= self.commit:
            # Including a retransmitted final chunk whose ACK was lost.
            known = self._term_at(index) == term
            return respond(end if known else 0, known)
        identity = (src, msg.term, index, term)
        if self.incoming != identity:
            if msg.offset or (self.incoming and index <= self.incoming[2]):
                return respond(0, False)
            self.incoming = identity
            self.buffer = bytearray()
        if msg.offset != len(self.buffer):
            return respond(len(self.buffer), False)
        self.buffer.extend(msg.data)
        if msg.done:
            image = bytes(self.buffer)
            suffix = self.log[index - self.base:] if self._term_at(index) == term else []
            self.disk.write_snapshot(SnapshotMeta(index, term), image)
            self.disk.write_log(suffix)
            self.disk.fsync()
            self.machine.restore(image)
            self.base, self.base_term, self.image = index, term, image
            self.commit, self.log = index, suffix
            self.incoming = None
            del self.buffer
        respond(end, True)

    def _snapshot_ack(self, peer, msg):
        if (msg.last_included_index, msg.last_included_term) != (self.base, self.base_term):
            return
        if self.next_index[peer] > self.base:
            return
        offset = self.offsets.get(peer, 0)
        if msg.accepted and msg.next_offset == len(self.image):
            self.match[peer] = self.base
            self.next_index[peer] = self.base + 1
        elif msg.next_offset > offset or (not msg.accepted and msg.next_offset < offset):
            # A rebooted follower may request a rewind. Don't amplify duplicate
            # ACKs/NACKs for the current offset; heartbeats retry lost chunks.
            self.offsets[peer] = msg.next_offset
        else:
            return
        self._replicate(peer)

    def on_client_write(self, req: ClientWriteReq) -> None:
        if self.role != "leader":
            return self._reject(req)
        index = self.last + 1
        self.writes[index] = req
        self._propose(LogEntry(index, self.term, req.op, req.key, req.value,
                               req.client_id, req.seq, req.expected))

    def on_client_read(self, req: ClientReadReq) -> None:
        if self.role != "leader":
            return self._reject(req)
        self.serial += 1
        self.reads[self.serial] = ReadRound(req, {self.id})
        if self.commit >= self.barrier:
            self._start_read(self.serial)

    def _start_read(self, context):
        self._broadcast(context)
        self._finish_read(context)

    def _finish_read(self, context):
        read = self.reads[context]
        if len(read.voters) >= self.quorum:
            del self.reads[context]
            value = self.machine.get(read.request.key)
            self.reply_client(ClientReadResp(read.request.request_id, True, value is not None, value))

"""Immutable wire messages. Indices start at 1; (0, 0) is the empty prefix."""
from dataclasses import dataclass


@dataclass(frozen=True)
class LogEntry:
    index: int
    term: int
    op: str
    key: str = ""
    value: str | None = None
    client_id: str = ""
    seq: int = 0
    expected: str | None = None


@dataclass(frozen=True)
class SnapshotMeta:
    last_included_index: int
    last_included_term: int


@dataclass(frozen=True)
class PreVoteReq:
    term: int
    candidate_id: str
    last_log_index: int
    last_log_term: int


@dataclass(frozen=True)
class PreVoteResp:
    term: int
    vote_granted: bool
    voter_id: str


@dataclass(frozen=True)
class RequestVoteReq:
    term: int
    candidate_id: str
    last_log_index: int
    last_log_term: int


@dataclass(frozen=True)
class RequestVoteResp:
    term: int
    vote_granted: bool
    voter_id: str


@dataclass(frozen=True)
class AppendEntriesReq:
    term: int
    leader_id: str
    prev_log_index: int
    prev_log_term: int
    entries: tuple[LogEntry, ...]
    leader_commit: int
    read_context: int | None = None


@dataclass(frozen=True)
class AppendEntriesResp:
    term: int
    success: bool
    follower_id: str
    match_index: int = 0
    conflict_term: int | None = None
    conflict_index: int = 0
    read_context: int | None = None


@dataclass(frozen=True)
class InstallSnapshotReq:
    term: int
    leader_id: str
    last_included_index: int
    last_included_term: int
    offset: int
    data: bytes
    done: bool


@dataclass(frozen=True)
class InstallSnapshotResp:
    term: int
    follower_id: str
    last_included_index: int
    last_included_term: int
    next_offset: int
    accepted: bool


@dataclass(frozen=True)
class ClientWriteReq:
    request_id: str
    client_id: str
    seq: int
    op: str
    key: str
    value: str | None = None
    expected: str | None = None


@dataclass(frozen=True)
class ClientWriteResp:
    request_id: str
    ok: bool
    value: str | None = None
    applied: bool = False
    leader_hint: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class ClientReadReq:
    request_id: str
    key: str


@dataclass(frozen=True)
class ClientReadResp:
    request_id: str
    ok: bool
    found: bool = False
    value: str | None = None
    leader_hint: str | None = None
    error: str | None = None

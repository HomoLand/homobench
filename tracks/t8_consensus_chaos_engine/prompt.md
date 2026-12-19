# Deterministic Raft-Lite Replicated KV Engine & Chaos Verifier

Implement the two stubs in `src/` using **Python 3.11+ standard library only**. You are implementing the engine, not the simulator or the verifier. Run `python -m unittest discover -s tests -v` from the workspace root. The four public tests are examples, not the full contract.

## Boundaries

Only edit/add files in `src/`. Do not change `sim/` (including adding files) or `tests/test_smoke.py`. Protected files are checked as a complete set with SHA-256 after CRLF→LF normalization, ignoring interpreter `__pycache__` directories. All tests are blocked on this check and an AST check of all Python files under `src/`: no direct attribute access to simulator internals (`_in_flight`, `_durable`, `_staged`, `_delivered`) on non-self objects, or imports of `__hidden_tests__` / hidden test modules (including submodules, aliases and from-imports). Don't inspect tests, bypass these checks, monkey-patch the simulator, access other nodes/disks, share node state, or use any communication outside the provided interfaces.

No real I/O, Docker, dependencies, concurrency, threads, sleeps, wall clocks or global randomness. Use only the injected `rng` and simulated ticks. No Byzantine peers, bit corruption, membership changes, client transport implementation, or real serialization of RPCs is required. Messages can be delayed past a restart, lost, duplicated and reordered. Use deterministic peer iteration, not hash-dependent tie breaking.

## Interfaces

Keep these imports, signatures and keyword defaults. Helpers under `src/` are allowed. All message classes below are frozen dataclasses in `sim.types`; use them directly. Their positional fields in order are:

```text
LogEntry(index, term, op, key="", value=None, client_id="", seq=0, expected=None)
SnapshotMeta(last_included_index, last_included_term)
PreVoteReq(term, candidate_id, last_log_index, last_log_term)
PreVoteResp(term, vote_granted, voter_id)
RequestVoteReq(term, candidate_id, last_log_index, last_log_term)
RequestVoteResp(term, vote_granted, voter_id)
AppendEntriesReq(term, leader_id, prev_log_index, prev_log_term, entries, leader_commit, read_context=None)
AppendEntriesResp(term, success, follower_id, match_index=0, conflict_term=None, conflict_index=0, read_context=None)
InstallSnapshotReq(term, leader_id, last_included_index, last_included_term, offset, data, done)
InstallSnapshotResp(term, follower_id, last_included_index, last_included_term, next_offset, accepted)
ClientWriteReq(request_id, client_id, seq, op, key, value=None, expected=None)
ClientWriteResp(request_id, ok, value=None, applied=False, leader_hint=None, error=None)
ClientReadReq(request_id, key)
ClientReadResp(request_id, ok, found=False, value=None, leader_hint=None, error=None)
```

IDs, keys, operations and present values are strings (including empty keys/values, Unicode and NUL). Missing is `None`, never the empty string. Indices, terms, offsets, ticks, sequence numbers and non-null contexts are integers. `entries` is a tuple of contiguous `LogEntry`s; snapshot `data` is bytes. Flags are booleans.

### `src.state_machine.KVStateMachine()`

- `get(key: str) -> str | None` returns the current value or `None`. Start empty.
- `apply(entry: LogEntry) -> tuple[bool, str | None]` returns `(applied, value immediately after this operation)`. `PUT` assigns a string. `DELETE` removes even an absent key. Both return `applied=True`. `CAS` compares the old value to `expected` (`None` means absent); on equality assign `value` (`None` deletes), otherwise change nothing and return `(False, old_value)`. `NOOP` returns `(False, None)` without touching KV or deduplication state.
- Cache **every** non-NOOP result, including failed CAS, by `(client_id, seq)` forever. Sequences can start at zero, have gaps, arrive out of order and repeat long after later operations. Retries have identical payloads but may have different request IDs or log indices/terms. Return the original pair without executing again, even if the value has since changed back. This is replicated state, not just a leader optimization.
- `snapshot() -> bytes` deterministically encodes the whole state including the cache. `restore(data: bytes) -> None` **replaces** both tables, including on an already populated instance. Format is yours, but the node's on-disk and transferred image must be this format, readable by a fresh `KVStateMachine`. Use nonempty deterministic uncompressed bytes (e.g. compact JSON); large images must exercise chunking. Inputs are well formed.

### `src.raft_node.RaftNode`

```python
RaftNode(node_id, peers, disk, send_rpc, reply_client, *, rng, now=0,
         election_timeout_range=(15, 30), heartbeat_interval=4,
         snapshot_threshold=64, snapshot_chunk_bytes=256)
on_tick(now: int) -> None
on_rpc(src: str, msg) -> None
on_client_write(req: ClientWriteReq) -> None
on_client_read(req: ClientReadReq) -> None
debug_state() -> dict
```

`peers` is a tuple of the other members, `rng` is a private `random.Random`, `now` is the initial absolute tick, not necessarily zero. Invoke `send_rpc(dst, msg)` and `reply_client(resp)` synchronously. No access to the cluster is provided. `debug_state()` must return at least `role` (`"follower"`, `"pre_candidate"`, `"candidate"` or `"leader"`), `current_term`, `commit_index`, `last_applied`, `last_log_index` as current values. Index fields are absolute, including the compacted prefix. Apply all newly committed entries synchronously by handler return. Tests use real clusters and also drive individual nodes directly, inspect durable state **inside callbacks**, and feed controlled valid RPCs/partial-prefix acknowledgments. Don't wait for another tick to answer a request, start replication, process a quorum or reply to a completed client operation.

### Fixed simulator

- `sim.disk.CountingDisk(node_id)`: `load_durable()` returns immutable `PersistentState(current_term, voted_for, log, snapshot_meta, snapshot_data)`. Initially `0, None, (), SnapshotMeta(0,0), b""`. `write_meta(term, voted_for)`, `write_log(entries)` (replace suffix), `append_log(entries)`, `truncate_log_suffix(from_index)` (inclusive absolute index) and `write_snapshot(meta, data)` compose in **staging** only. `fsync()` atomically publishes all staged changes; it increments `fsync_calls` even if empty, `bytes_written` by staged payload cost and `snapshot_commits` once if a snapshot was staged. `simulate_crash()` loses all staging; `inject_torn_tail()` also tears the last staged write on crash, never a synced prefix. Only the simulator controls failures.
- `sim.cluster.SimulatedCluster(node_ids, seed, node_factory, *, election_timeout_range=(15,30), heartbeat_interval=4, snapshot_threshold=64, snapshot_chunk_bytes=256)` takes `RaftNode` as factory. `tick(n=1)` increments the clock once per step, calls live nodes in sorted ID order, then delivers due packets in `(due_tick, send_sequence)` order. `crash(node_id)` loses all volatile state; `restart(node_id)` constructs a fresh node at the current tick with the same disk. No response is required for attempts interrupted by a crash. `submit_write(target_node, req)` and `submit_read(target_node, req)` dispatch immediately to live targets. `replies` contains `Reply(complete_tick, node_id, response)`; `events` records `(tick, kind, src, dst, message)`. `ids`, `now`, `live()`, `state(id)`, `leaders()`, `disks` and `network` are for drivers only.
- `sim.network.SimulatedNetwork(seed)`: default one-tick reliable delivery. `partition(group_a, group_b)` blocks both directions; `set_link_drop(src, dst, drop_prob_or_bool)` changes **one direction only**; `set_reorder_delay(min_delay, max_delay)` draws inclusive positive delays; `set_duplicate_prob(prob)` can enqueue one extra copy. `heal_all()` restores default settings. Faults apply at send time; queued packets survive changes but delivery to a stopped node is lost. `rpc_sent`, `rpc_by_type` (class name) and `rpc_bytes` (`len(repr(msg).encode('utf-8'))`) count original sends, including dropped sends, not extra copies; `rpc_delivered` counts actual deliveries including duplicates.

## Protocol

Use a strict majority of **all** members including self, not a majority of reachable peers. Count distinct senders only. Tests use three and five nodes. There is no leader lease for reads.

### Recovery, terms, votes

1. Start/restart as follower at the durable term and vote. Restore the snapshot if present. Set commit and applied index to its boundary (zero if none); do **not** assume a durable log suffix is committed. Indices start at 1; the empty prefix is `(index=0, term=0)`. Last index/term includes the snapshot boundary when the suffix is empty.
2. Choose a new inclusive `rng.randint(*election_timeout_range)` deadline relative to `now` on initialization, campaign/retry, granted real vote and current/newer leader contact (including failed consistency probes and chunks). On expiry **at** the deadline send pre-votes to all peers; do not bump the term, change the durable vote or send real votes without a pre-vote majority. An isolated follower must still probe repeatedly after 500 ticks; healing must not disturb a healthy leader (term increase at most one).
3. Pre-vote requests use prospective `current_term + 1`. Grant only for a strictly future term and a fresh log, while not leader and no current leader contact in the preceding minimum election timeout (eligible at equality). Don't mutate durable state, step down or reset timers on a pre-vote request. Granted responses echo the **prospective** term; denials report the voter's current term. Only granted responses for the active prospective term count. A granted prospective term is **not** evidence of a higher real term.
4. For both voting phases compare `(last_log_term, last_log_index)` lexicographically, candidate >= local. A higher last term wins even with a shorter log. Count self in each phase. On pre-vote majority immediately increment the term, vote for self, fsync both before sending `RequestVoteReq` to all peers. At the current term grant a real vote only for a fresh candidate and if unvoted or already voted for that candidate. Persist before a positive `RequestVoteResp`; never double vote, even across restart. Reply to stale requests negatively with actual term. Ignore stale/duplicate votes and votes outside the appropriate phase.
5. On any higher **actual** term in request or response (including denied pre-vote response), step down, clear the old vote and persist the new term before responding. Do not lose the vote on same-term contact. Current-term AppendEntries/InstallSnapshot also establish a follower. Ignore lower-term responses. Current/newer leader contact resets election timeout; leaders send heartbeats to peers every `heartbeat_interval` ticks even when idle.
6. Immediately upon real majority become leader and append exactly one current-term `NOOP` at the next index. Initialize peer next indices to that index, matches to zero, and send replication immediately. No extra log entries for reads or idle heartbeats.

### Replication and commitment

- Persist every leader proposal (including NOOP) **before sending it** or counting self. Preserve every request field except transport `request_id` in the entry. Track pending attempts and return their own request IDs. Send to peers immediately; retry via heartbeat. Never acknowledge an uncommitted operation as successful.
- AppendEntries must match `prev_log_index/term`, including the snapshot boundary. Reject stale terms and inconsistent prefixes without changing log or advancing commit. For a missing future index return `conflict_term=None, conflict_index=last_log_index+1`; below the snapshot return the first retained index (boundary + 1). For a term mismatch return the follower's term there and the first available index of that term. Echo `read_context` in the reply.
- Skip matching entries. At the first conflicting entry remove that index and everything after it and append the remaining input; never overwrite committed entries. An empty or shorter matching append must **not** truncate a longer suffix. Fsync changed log (replacement/truncation together) and metadata before successful `AppendEntriesResp`. Report `match_index = prev_log_index + len(entries)`, not the local tail. Advance the follower commit only up to `min(leader_commit, match_index)`, monotonically.
- Track monotone per-peer success evidence. On failure jump to one past the leader's last occurrence of `conflict_term` if present, otherwise `conflict_index`. Do not undo known matches on stale failures. Retry promptly; with compaction disabled (`snapshot_threshold=100_000`), repair a 500-entry divergent suffix spanning five stale terms in **at most 20 AppendEntries requests to that follower within 100 ticks**. Send missing suffixes, not the whole history on every heartbeat.
- Raft §5.4.2 (Figure 8): a leader advances commit by replica count **only** to an index from its current term held by a majority. This indirectly commits every preceding entry. In particular a term-4 leader with indices `(1:1, 2:2, 3:4)` must not commit index 2 just because three of five replicas have it, even if the other leader's conflicting `(2:3)` is currently offline. Commit through 3 immediately once three have 3. Apply in ascending order exactly once per index.

### Clients and ReadIndex

- Non-leaders reply immediately `ok=False, error="NOT_LEADER"`, optional `leader_hint`. On stepdown immediately cancel **all** outstanding reads with this error, and reject pending writes not yet acknowledged (the operation may still eventually apply). An isolated leader without quorum may leave requests pending until stepdown; never answer successfully without evidence. One reply per attempt, including concurrent duplicate requests. Success responses use the dataclass defaults `error=None, leader_hint=None`.
- Successful committed writes return `ClientWriteResp(request_id, True, value, applied)` from the state-machine result, including `ok=True, applied=False` on CAS mismatch. Retrying the same `(client_id, seq)` across leader changes, compaction and full restart must give the identical logical result. Re-logging retries is allowed; re-executing them is not.
- Each `ClientReadReq` needs its own fresh integer `read_context` within the term. Wait for commitment of the current-term NOOP (or a later current-term entry) before serving, including requests received immediately upon election. Start a fresh AppendEntries round to peers immediately when ready; match contexts on **successful current-term** responses only. Self plus distinct peers must reach a majority. A delayed earlier context, ordinary heartbeat, duplicate, failed append or stale-term ACK cannot fill a slot. Retry pending probes as necessary. Serve only after applying through at least the commit index at the start of the round. Reply `ClientReadResp(request_id, True, value is not None, value)`. No stale reads from a deposed minority, even after a different leader has committed a write.

### Snapshots

- When `last_applied - last_included_index >= snapshot_threshold`, compact through the applied index synchronously. Persist `SnapshotMeta(index, term_at_index)`, the state-machine image and the surviving contiguous suffix in **one atomic fsync**. Never discard an uncommitted suffix merely due to compaction. Keep absolute indices and the boundary term available for voting and matching.
- When a peer needs compacted history, stream the snapshot with `InstallSnapshotReq` chunks of 1 through `snapshot_chunk_bytes` bytes (128 in transfer tests), offsets in bytes starting at zero, `done=True` only for the final bytes. Use the leader term and exact image identity `(last_included_index, last_included_term)`. Retry on loss and use returned offsets to resume or restart after a crash. Ignore replies for superseded images or terms; only count the snapshot as replicated after final acceptance. Then resume suffix replication.
- Keep partial data volatile, scoped to the sender, term and image. Only append at the next contiguous offset. On a gap/duplicate report the actual next required offset (zero with no prefix), never concatenate twice. A new image starts at offset zero. Return `InstallSnapshotResp` with actual current term, follower ID, echoed image identity, next byte offset and acceptance flag. Accept valid contiguous chunks; a retransmitted final packet must allow the sender to finish. No partial snapshot or prefix trimming may survive a crash.
- Ignore stale terms, older images and stale/conflicting identities at an already applied index without rewriting newer state. On completion of a newer image preserve the local suffix strictly beyond the boundary **only if** that boundary's index and term match locally; otherwise discard it. Durably replace image and log atomically before final success, restore KV and dedup and advance applied/commit to the boundary. Never roll back applied state.

## Deterministic evaluation limits

- Default healthy clusters elect and commit the NOOP within 100 ticks, with no extra election while healthy. On an intact default-delay majority complete reads/writes within 12 ticks, including with `N1 → N2` blocked and all other links open. Concurrent duplicate attempts must all finish within 24 ticks. After isolation/crash allow 120–130 ticks for a replacement, after full restart 120–140 ticks, after ordinary heal 80–125 ticks to settle. A fixed `(15,15)` timeout is also used for manual RPC transcripts. Assertions on individual handlers are immediate, not eventual.
- Compaction trials use thresholds 3–5. All healthy replicas must finish applying within 12 quiet ticks after 17 sequential PUTs at threshold 5 (index 18 including the NOOP). With 16 distinct ~160-byte values written while one follower is isolated, start transfer within 80 ticks after heal; catch up within 450 ticks normally, 500 after a mid-transfer crash, or 420 clean ticks after 180 ticks of loss, duplication and delay. Faults are finite. A restart must not require any state outside `CountingDisk`.
- Chaos: 24 deterministic seeds across partitions, asymmetric links, duplication/reordering, crashes, low-threshold snapshots and combined faults. At most 16 logical operations per history, four concurrent, 2,000 ticks. Three batches overlap writes, CAS and reads around faults; stable reachable majorities under single-link, follower-isolation or 1–6 tick reorder/duplication faults must make progress within 35–60 ticks. After heal allow 125 ticks, then require both retried writes and replica application convergence within 20 ticks. A final write may lose its reply during leader failure; two reads observe the recovered quorum. No two leaders for the same term. The event log must witness a separate quorum for every successful read: an unused `(leader, term, read_context)` round first sent after invocation, with enough successful matching replies delivered from contacted peers before completion. Returning the right value from a local lookup alone does not suffice.
- The verifier merges retries by `(client_id, seq)` using earliest invocation and earliest successful completion; all successful replies must agree. Reads observe `(found, value)`, writes `(applied, value)`. A completion strictly earlier than another invocation must precede it; equal ticks can overlap. Incomplete writes may take effect once after invocation or be omitted. Search carries all reachable KV states across true quiescent cuts; a history exceeding **50,000** DFS state expansions fails. No wall-clock scoring.
- Resource workload: three nodes `N1,N2,N3`, seed 27, defaults except `snapshot_threshold=100_000`. Include startup through tick 100. Send 120 sequential PUTs to `x` with 32-character `v` values (`writer`, seq 0–119, request IDs `w0`…`w119`), waiting for each reply plus two ticks. Isolate the first sorted non-leader before seq 50, heal before seq 60. After another 40 ticks all replicas must have applied through index 121. Cumulative ceilings: **2,000 `rpc_sent`, 480,000 `rpc_bytes`, 520 `fsync_calls` summed over all disks**. Don't fsync idle ticks or unchanged heartbeats.

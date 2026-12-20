# TracePerf Incremental Time-Series & Dependency Analytics Optimizer (`t11_perf_optimizer`)

You are optimizing a working brownfield trace analytics engine (`src/engine.py`) backed by a frozen, instrumented time-bucketed span ledger (`runtime/ledger.py`).

The current implementation is functionally correct and passes all smoke tests, but it scans every bucket and decodes every span payload eagerly on every query. Your goal is to optimize `TraceAnalyticsEngine` so it preserves **exact** mathematical semantics across all 7 public methods while staying within strict **deterministic work-unit budgets** across cold queries, warm repeated queries, incremental ingestion/expiration updates, and multi-tenant mixed workloads.

## Editable & Forbidden Paths

- **Allowed**: `src/` (`src/__init__.py`, `src/aggregations.py`, `src/engine.py`, and any new helper modules you add inside `src/`)
- **Forbidden (integrity-checked via SHA-256)**: `runtime/`, `tests/test_smoke.py`
- Do **not** access private attributes on `SpanLedger` / `PerfStats` (e.g. `_buckets`, `_spans`, `_payloads`, `_stats`, `_version_log`, `__dict__`), do **not** call `ingest()` / `expire_before()` / `reset_stats()` after ledger I/O, and do **not** import hidden test modules.

## Deterministic Work-Unit Accounting

Evaluation is **100% deterministic** (zero wall-clock timing):

```python
work_units = stats.ledger_reads + 5 * stats.payload_parses
```

### `SpanLedger` API (`runtime/ledger.py`)

Free read-only properties (0 work units):
- `ledger.version -> int` — monotonically incremented on every mutating `ingest()` or `expire_before()`
- `ledger.watermark_ms -> int` — monotonic expiration watermark; spans with `start_ms < watermark_ms` are expired/dropped
- `ledger.bucket_size_ms -> int` — bucket width in milliseconds (default `60_000`; `bucket_id = start_ms // bucket_size_ms`)
- `ledger.stats -> PerfStats` — current `{ledger_reads, payload_parses, work_units}` counters

Metered read methods:
- `ledger.bucket_summaries(start_ms: int | None = None, end_ms: int | None = None) -> tuple[BucketSummary, ...]`
  - Returns frozen `BucketSummary(bucket_id, min_ms, max_ms, count, tenants, services)` entries overlapping inclusive `[start_ms, end_ms]` (`None` = unbounded), sorted by `bucket_id`.
  - Charges **`+len(returned)`** to `stats.ledger_reads`.
- `ledger.iter_bucket(bucket_id: int) -> tuple[SpanHeader, ...]`
  - Returns all currently live `SpanHeader` records in `bucket_id`, sorted by `(start_ms, span_id)`.
  - Charges **`+max(1, len(spans))`** to `stats.ledger_reads` (empty/missing bucket returns `()` and charges `1`).
- `ledger.get_span(span_id: str) -> SpanHeader | None`
  - Returns live `SpanHeader` or `None` if missing/expired.
  - Charges **`+1`** to `stats.ledger_reads`.
- `ledger.trace_buckets(trace_id: str) -> tuple[int, ...]`
  - Returns sorted live `bucket_id`s containing any span of `trace_id`.
  - Charges **`+1`** to `stats.ledger_reads`.
- `ledger.dirty_buckets_since(since_version: int) -> tuple[int, tuple[int, ...], tuple[int, ...]]`
  - Returns `(current_version, updated_bucket_ids, removed_bucket_ids)` merging all changes in `(since_version, current_version]`.
  - If a bucket was updated then removed, it appears in `removed`. If removed then recreated by a later span (`start_ms >= watermark_ms`), it appears in `updated`.
  - Charges **`+1`** to `stats.ledger_reads`.
- `ledger.decode_payload(span_id: str) -> dict[str, str]`
  - Decodes the opaque JSON tag payload of live `span_id` into a fresh `dict[str, str]` (empty `{}` if missing/expired/empty).
  - Charges **`+1`** to `stats.payload_parses` (**`+5` work units**).

### Data Visibility & Mutation Semantics

- `SpanHeader` is a frozen dataclass with fields: `span_id`, `trace_id`, `parent_id`, `service`, `operation`, `tenant`, `start_ms`, `duration_ms`, `status` (`"ok"` | `"error"`), `has_payload: bool`. Neither raw JSON blobs nor decoded tags are exposed on `SpanHeader` or `BucketSummary`.
- **First-write-wins**: duplicate `span_id` already live in the ledger is ignored on subsequent `ingest()`, so a live span's header and payload are **immutable** until expired.
- **Late-arriving spans**: `ingest()` accepts out-of-order spans into historical buckets as long as `start_ms >= ledger.watermark_ms`, and drops any span with `start_ms < ledger.watermark_ms`.
- **Expiration**: `expire_before(cutoff_ms)` advances `watermark_ms = max(watermark_ms, cutoff_ms)` and removes all spans with `start_ms < watermark_ms`. Buckets that lose some spans (keeping `>= 1`) are logged as `updated`; buckets that become empty are logged as `removed`.
- **Cross-bucket parent expiration**: When a parent span expires in an older bucket while its child remains alive in a newer bucket, `critical_path` and `service_dependency_graph` MUST stop treating the expired parent as live.

## Public API Contract (`src/engine.py: TraceAnalyticsEngine(ledger)`)

All time windows `[start_ms, end_ms)` are **half-open** (`start_ms <= s.start_ms < end_ms`). Multi-tenant isolation is mandatory on every query.

1. **`window_stats(tenant: str, start_ms: int, end_ms: int, service: str | None = None) -> dict`**
   - Includes spans matching `tenant`, `[start_ms, end_ms)`, and optional `service`.
   - Returns `{"count", "error_count", "error_rate", "total_ms", "avg_ms", "p50_ms", "p95_ms", "p99_ms"}`.
   - All zeros (`0` / `0.0`) when `count == 0` or `end_ms <= start_ms`.
   - Exact nearest-rank percentile: `sorted_vals[math.ceil(p * n) - 1]`.

2. **`rolling_anomalies(tenant: str, start_ms: int, end_ms: int, window_ms: int, step_ms: int, z_threshold: float = 2.0) -> list[dict]`**
   - Windows `[w_start, w_start + window_ms)` for `w_start = start_ms, start_ms + step_ms, ...` while `w_start + window_ms <= end_ms`.
   - Baseline mean and **population** standard deviation are computed over non-empty windows' `avg_ms`. If `std <= 1e-12` (or no non-empty windows), return `[]`.
   - Returns windows with `count > 0` and `(avg_ms - mean) / std >= z_threshold` as `[{"window_start_ms", "window_end_ms", "count", "avg_ms", "z_score"}]` sorted by `window_start_ms ASC`.

3. **`top_k_slow_traces(tenant: str, start_ms: int, end_ms: int, k: int, min_duration_ms: float = 0.0, required_tag: tuple[str, str] | None = None) -> list[dict]`**
   - Groups matching spans `(tenant, [start_ms, end_ms))` by `trace_id`:
     - `trace_duration_ms = max(s.start_ms + s.duration_ms) - min(s.start_ms)` across matching spans of that trace.
     - `root_span_id` is the matching span whose `parent_id` is `None` or not in that trace's matching spans (fallback to all spans in trace if cyclic); ties broken by smallest `(start_ms, span_id)`.
   - Filters `trace_duration_ms >= min_duration_ms`, ranks by `(-trace_duration_ms, trace_id)`.
   - If `required_tag = (tk, tv)`: qualifies **iff** `root_span_id`'s payload has `tags.get(tk) == tv` (child spans' tags do NOT match).
   - Returns up to `k` entries: `[{"trace_id", "root_span_id", "duration_ms", "span_count", "tags": dict_copy}]` (callers mutating returned `tags` must not corrupt your cache).

4. **`critical_path(trace_id: str) -> dict`**
   - Across **all currently live spans** belonging to `trace_id` (across any buckets): builds directed `parent -> child` forest (ignoring missing/expired parents and breaking cycles via active DFS path set).
   - Finds the directed path maximizing `sum(duration_ms)`; ties broken lexicographically by `tuple(span_ids)`.
   - Returns `{"trace_id": trace_id, "total_duration_ms": float, "span_ids": list[str], "services": list[str]}` (empty lists and `0.0` if no live spans exist).

5. **`service_dependency_graph(tenant: str, start_ms: int, end_ms: int) -> dict[tuple[str, str], dict]`**
   - For each live span `child` matching `(tenant, [start_ms, end_ms))` with `child.parent_id is not None`, looks up live `parent` anywhere in the ledger (even in an earlier bucket; `parent.tenant == tenant` required).
   - Accumulates edge `(parent.service, child.service) -> {"calls": int, "errors": int, "p95_ms": float}` where `p95_ms` is nearest-rank p95 of `child.duration_ms`.

6. **`tag_value_histogram(tenant: str, start_ms: int, end_ms: int, tag_key: str, top_n: int = 5) -> list[tuple[str, int]]`**
   - Counts `tags[tag_key]` across matching `(tenant, [start_ms, end_ms))` spans with `has_payload=True` where `tag_key` is present.
   - Returns top `top_n` `(value, count)` pairs sorted by `(-count, value)` (`[]` if `top_n <= 0` or `end_ms <= start_ms`).

7. **`batch_dashboard(tenant: str, specs: list[dict]) -> list`**
   - Executes each query dict in declaration order (`"op"` in `{"window_stats", "rolling_anomalies", "top_k_slow_traces", "critical_path", "service_dependency_graph", "tag_value_histogram"}`), sharing all caches and incremental state. Raises `ValueError` on unknown `"op"`.

## Optimization Directions

- **Bucket Pruning**: Pass tightened `(start_ms, end_ms - 1)` bounds to `ledger.bucket_summaries()`, and skip buckets whose `tenants`/`services` sets cannot match the query.
- **Short-Circuit Empty Ranges**: Return immediately with `0` reads when `end_ms <= start_ms`, `k <= 0`, or `top_n <= 0`.
- **Trace-Scoped Lookups**: Use `ledger.trace_buckets(trace_id)` in `critical_path()` instead of scanning the entire ledger.
- **Lazy Payload Decoding**: Always skip spans with `has_payload=False`. In `top_k_slow_traces()`, sort candidates by duration **before** calling `decode_payload()` so `required_tag=None` decodes at most `k` root spans and `required_tag!=None` stops as soon as `k` winners are found.
- **Payload Caching**: Because live span payloads are immutable (first-write-wins), cache decoded dicts by `span_id` (and evict removed buckets) while returning fresh copies to callers.
- **Incremental Invalidation**: Check free property `ledger.version` before calling `dirty_buckets_since(last_version)`. Evict/refresh only `updated` and `removed` buckets (including any cached cross-bucket parent point lookups and trace bucket lists!).

## Local Verification

```bash
python -m unittest discover -s tests -v
```

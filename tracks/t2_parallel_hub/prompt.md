# Telemetry & Report Plugin Hub

Implement the four independent telemetry processing plugins wired into `src/registry.py`. Each plugin lives in its own module with zero overlap and must satisfy the frozen contracts in `src/contracts.py`.

## Allowed & Forbidden Paths

- **Allowed paths (only edit these 4 files):**
  - `src/plugins/csv_parser.py`
  - `src/plugins/query_filter.py`
  - `src/plugins/aggregator.py`
  - `src/plugins/report_formatter.py`
- **Forbidden paths (DO NOT modify):**
  - `src/contracts.py`
  - `src/registry.py`
  - `tests/test_smoke.py`
- Use **Python 3.11+ standard library only** (no external packages).

## Smoke Test Command

```bash
python -m unittest discover -s tests -v
```

---

## Plugin Specifications

### 1. CSV Parser (`src/plugins/csv_parser.py`) — `DefaultCsvParser`

Implement `parse(self, text: str) -> ParseResult`:
- Strip a leading UTF-8 BOM (`\ufeff`) if present.
- Empty or whitespace-only input returns `ParseResult(records=[], errors=[])`.
- Parse with `csv.reader(io.StringIO(text, newline=""))` to support quoted fields containing commas, escaped `""` quotes, and embedded newlines.
- Track 1-based logical CSV row numbers (the header row is row 1; the first data row is row 2).
- Skip completely blank rows (empty or all-whitespace cells) without emitting errors.
- Required header columns (case-insensitive, stripped, any order): `timestamp`, `service`, `endpoint`, `latency_ms`, `status_code`. Optional column: `tags`. Extra unknown columns are ignored.
- If any required header column is missing, return `ParseResult(records=[], errors=[ParseError(line_number=header_row_num, reason=..., raw_row=...)])` where `reason` explicitly lists the missing column name(s).
- For each data row, validate and record a `ParseError` on failure while continuing to process remaining rows:
  - Short row missing any required column index.
  - `timestamp`: must parse via `parse_utc_datetime` and normalize via `format_utc_timestamp`.
  - `service` and `endpoint`: stripped and non-empty.
  - `latency_ms`: finite non-negative float (reject non-numeric, negative, `NaN`, `Inf`).
  - `status_code`: exact integer string (reject floats like `"200.5"` or non-numeric strings) in range `100..599`.
  - `tags` (when present and non-empty): split on `;`, ignore empty segments; every non-empty segment must contain `=` with a non-empty stripped key. Store trimmed key/value pairs sorted by key in a `dict[str, str]`.
- Return `records` sorted deterministically by `(parse_utc_datetime(timestamp), service, endpoint, status_code, latency_ms)` and `errors` ordered by ascending `line_number`.

### 2. Query Filter (`src/plugins/query_filter.py`) — `DefaultQueryFilter`

Implement:
- `apply(self, records: Sequence[Record], spec: FilterSpec) -> list[Record]`:
  - Pure function: never mutate `records` or `spec`; preserve relative order of matching records.
  - Validate `spec.start_time`/`spec.end_time` via `parse_utc_datetime` and reject `NaN` in `min_latency_ms`/`max_latency_ms` by raising `ValueError` (even when `records` is empty).
  - Empty `records` returns `[]`.
  - Inverted bounds (`start_time > end_time`, `min_latency_ms > max_latency_ms`, `min_status_code > max_status_code`) return `[]`.
  - Predicates (all ANDed):
    - `services`: if not `None`, require `record.service in spec.services` (`()` matches nothing).
    - `endpoints`: if not `None`, require `record.endpoint in spec.endpoints` (`()` matches nothing).
    - `endpoint_prefix`: if not `None`, require `record.endpoint.startswith(spec.endpoint_prefix)`.
    - `start_time` / `end_time`: inclusive UTC `datetime` bounds parsed via `parse_utc_datetime`.
    - `min_latency_ms` / `max_latency_ms`: inclusive numeric bounds.
    - `min_status_code` / `max_status_code`: inclusive integer bounds.
    - `errors_only`: if `True`, require `record.status_code >= 500`.
    - `required_tags`: every `(k, v)` must match `record.tags.get(k) == v`.
    - `excluded_tags`: no `(k, v)` may match `record.tags.get(k) == v`.
- `apply_all(self, records: Sequence[Record], specs: Sequence[FilterSpec]) -> list[Record]`: logical AND across all specs (empty `specs` returns `list(records)`).
- `apply_any(self, records: Sequence[Record], specs: Sequence[FilterSpec]) -> list[Record]`: logical OR across all specs preserving first-seen order without duplicates (empty `specs` returns `[]`).

### 3. Aggregator (`src/plugins/aggregator.py`) — `percentile` & `DefaultAggregator`

Implement:
- `percentile(sorted_values: Sequence[float], pct: float) -> float`:
  - Raise `ValueError` if `pct` is `NaN` or outside `[0.0, 100.0]`.
  - Return `0.0` for an empty sequence; return `float(sorted_values[0])` for length 1.
  - Linear interpolation: `pos = (pct / 100.0) * (n - 1)`, interpolate between `floor(pos)` and `ceil(pos)`.
- `DefaultAggregator.aggregate(self, records: Sequence[Record], group_by: tuple[str, ...] = ("service", "endpoint")) -> dict[str, SummaryStats]`:
  - Supported `group_by` fields: `"service"`, `"endpoint"`, `"status_class"` (`f"{record.status_code // 100}xx"`), and `"tag:<name>"` (defaults to `"<missing>"`; empty `<name>` raises `ValueError`). Any unsupported field raises `ValueError` even when `records` is empty.
  - Empty `group_by` tuple `()` groups all records under key `"all"`.
  - Multiple fields join with `"|"`.
  - Empty `records` returns `{}`.
  - Returned dict keys must be sorted lexicographically.
  - Compute unrounded `count`, `error_count` (`status_code >= 500`), `error_rate`, `total_latency_ms`, `min_latency_ms`, `max_latency_ms`, `mean_latency_ms`, `p50_latency_ms`, `p95_latency_ms`, and `p99_latency_ms`.

### 4. Report Formatter (`src/plugins/report_formatter.py`) — `DefaultReportFormatter`

Implement `render(self, stats: Mapping[str, SummaryStats], alert_rule: AlertRule | None = None) -> ReportOutput`:
- Process groups in `sorted(stats.keys())` order. Default `alert_rule` to `AlertRule()` when `None`.
- Evaluate alerts for groups with `count >= rule.min_count`:
  - `error_rate > rule.max_error_rate` -> `f"{group_key}: error_rate {error_rate:.4f} > {rule.max_error_rate:.4f}"`
  - `p95_latency_ms > rule.max_p95_latency_ms` -> `f"{group_key}: p95_latency_ms {p95:.2f} > {rule.max_p95_latency_ms:.2f}"`
  - `p99_latency_ms > rule.max_p99_latency_ms` -> `f"{group_key}: p99_latency_ms {p99:.2f} > {rule.max_p99_latency_ms:.2f}"`
  - Sort `alerts` lexicographically.
- Compute overall totals (`count`, `error_count`, `error_rate`, `total_latency_ms`, `mean_latency_ms`) with zero-division safety when total count is `0`.
- Markdown output:
  - Escape cell text: `\` -> `\\`, `|` -> `\|`, `\r\n`/`\n`/`\r` -> single space.
  - Header: `| Group | Count | Errors | Error Rate | Min (ms) | Mean (ms) | P50 (ms) | P95 (ms) | P99 (ms) | Max (ms) |`
  - Separator: `| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |`
  - Data rows: error rate formatted as `{error_rate * 100:.2f}%`, latencies as `{val:.2f}`.
  - When `stats` is empty, emit header + separator (zero data rows) followed by `No data available.`.
  - Include `**Totals:** {total_count} requests, {total_errors} errors ({overall_error_rate * 100:.2f}%), mean latency {overall_mean_latency_ms:.2f} ms`.
  - Include `## Alerts` section listing each alert as `- <escaped alert>`, or `No alerts triggered.` when empty.
- Compact JSON output (`json_text`):
  - `json.dumps(payload, sort_keys=True, separators=(",", ":"))` (single line, deterministic).
  - Top-level keys: `"alerts"`, `"groups"` (sorted by `group_key`), `"totals"`.
  - Round `error_rate` to 6 decimal places and latency fields to 4 decimal places in JSON.

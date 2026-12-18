"""Streaming, tolerant CSV telemetry parser plugin.

Implement DefaultCsvParser.parse(text) according to the contract:
- Strip leading UTF-8 BOM if present.
- Empty or whitespace-only text returns ParseResult(records=[], errors=[]).
- Required header columns (case-insensitive, stripped, any order):
  timestamp, service, endpoint, latency_ms, status_code.
- Optional column: tags. Extra unknown columns are ignored.
- Missing required header columns return ParseResult([], [ParseError(1, reason, raw_row)]).
- Use csv.reader(io.StringIO(text, newline="")) to handle quoted fields, commas,
  escaped quotes, and embedded newlines properly.
- Track 1-based logical CSV row numbers (header is row 1, first data row is row 2).
- Skip completely blank rows (all fields empty/whitespace) without recording an error.
- Validate each data row and record a ParseError on invalid rows while continuing:
  - missing required column cell
  - invalid/empty timestamp (normalize via parse_utc_datetime + format_utc_timestamp)
  - empty service or endpoint after strip
  - non-numeric, negative, NaN, or infinite latency_ms
  - non-integer or out-of-range (not 100..599) status_code
  - malformed tags (non-empty ';' segments must contain '=' with non-empty key;
    store trimmed key=value pairs sorted by key in a dict)
- Return records sorted by (parse_utc_datetime(timestamp), service, endpoint, status_code, latency_ms)
  and errors in ascending line_number order.
"""

from __future__ import annotations

from ..contracts import ParseResult


class DefaultCsvParser:
    """Stub implementation of CsvParserPlugin."""

    def parse(self, text: str) -> ParseResult:
        # TODO: implement tolerant CSV parsing and validation.
        return ParseResult(records=[], errors=[])

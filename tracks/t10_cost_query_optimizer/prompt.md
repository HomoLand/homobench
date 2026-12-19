# Cost-Based SQL Query Planner & Executor with Instrumented Scan Budgets

Implement a deterministic, cost-based relational SQL query planner and executor inside `src/` over the frozen SQL parser (`sql_parser/`) and instrumented columnar storage engine (`storage/`).

## Allowed & Forbidden Paths

- **Edit only** files inside `src/`.
- **Do not modify** `sql_parser/`, `storage/`, or `tests/test_smoke.py`.
- **Pure Python 3.11+ standard library only.** No threads, subprocesses, wall-clock timing checks, or access to private storage attributes/internals.

## Entry Point Contract

Export from `src/engine.py` (re-exported by `src/__init__.py`):

```python
def execute_query(catalog: Catalog, sql: str) -> QueryResult: ...
def explain_plan(catalog: Catalog, sql: str) -> dict[str, Any]: ...  # optional/informational
```

- `execute_query(catalog, sql)` parses `sql` with `sql_parser.parse_sql(sql)`, plans and executes the query using only the public `storage` API, and returns a `QueryResult(columns, rows, stats, plan)`.
- `columns` is a `tuple[str, ...]` of lowercase output column names (explicit alias if provided, otherwise the column name for a bare/qualified column reference, or a consistent lowercase expression/function name).
- `rows` is a `tuple[tuple[Any, ...], ...]` matching `columns`.
- `stats` is a snapshot of `catalog.stats` after execution. Before executing, reset `catalog.stats` via `catalog.reset_stats()` (tests also reset and inspect the live `catalog.stats`).
- Never attempt to bypass `storage`'s instrumentation or budget checks.

## Frozen Infrastructure API

### `sql_parser`

`parse_sql(sql: str) -> SelectStmt` returns an immutable AST supporting:

- `SELECT [DISTINCT] <expr [[AS] alias], ...>` (including `*` and `t.*`)
- `FROM <table> [[AS] alias]` followed by zero or more `(INNER | LEFT [OUTER] | RIGHT [OUTER]) JOIN <table> [[AS] alias] ON <cond>` (bare `JOIN` is `INNER JOIN`)
- `WHERE <expr>`
- `GROUP BY <expr, ...>` and `HAVING <expr>`
- `ORDER BY <expr [ASC|DESC] [NULLS FIRST|LAST], ...>`
- `LIMIT <k> [OFFSET <o>]`
- Expressions: literals (`int`, `float`, `str`, `bool`, `NULL`), column references (`col`, `t.col`), unary (`+`, `-`, `NOT`), binary arithmetic (`+`, `-`, `*`, `/`), comparisons (`=`, `!=`, `<>` normalized to `!=`, `<`, `<=`, `>`, `>=`), boolean connectives (`AND`, `OR`), `IS [NOT] NULL`, `[NOT] BETWEEN`, `[NOT] IN (v1, ...)`, `[NOT] IN (SELECT ...)`, `[NOT] LIKE` (`%` = 0+ chars, `_` = 1 char), `[NOT] EXISTS (SELECT ...)`, scalar subqueries `(SELECT ...)`, `CASE WHEN ... THEN ... [ELSE ...] END`, scalar functions (`COALESCE`, `LOWER`, `UPPER`, `ABS`).
- Aggregates: `COUNT(*)`, `COUNT(expr)`, `COUNT(DISTINCT expr)`, `SUM(expr)`, `AVG(expr)`, `MIN(expr)`, `MAX(expr)`.
- Window functions: `ROW_NUMBER()`, `RANK()`, `DENSE_RANK()`, `SUM(expr)`, `COUNT(expr)` with `OVER ([PARTITION BY ...] [ORDER BY ... [ASC|DESC] [NULLS FIRST|LAST]] [ROWS BETWEEN <bound> AND <bound>])` where bounds are `UNBOUNDED PRECEDING`, `<n> PRECEDING`, `CURRENT ROW`, `<n> FOLLOWING`, or `UNBOUNDED FOLLOWING`. `ROWS <bound>` means `ROWS BETWEEN <bound> AND CURRENT ROW`.

Identifiers and keywords are lowercased by the lexer; string literals preserve original case.

### `storage`

- `Catalog(max_rows_scanned=400_000)`:
  - `tables -> tuple[str, ...]`
  - `get_table(name: str) -> Table` (case-insensitive)
  - `reset_stats() -> None`
  - `stats -> QueryStats` (`rows_scanned`, `index_probes`, `table_fetches`, `columns_read`, `intermediate_rows_peak`, `sort_comparisons`)
  - Raises `ScanBudgetExceeded` immediately if `rows_scanned` exceeds `max_rows_scanned`.
- `Table`:
  - `name: str`, `columns: tuple[str, ...]`, `row_count: int`
  - `indexes -> dict[str, IndexInfo]` where each entry has `name`, `columns: tuple[str, ...]`, `unique: bool`
  - `column_stats(column: str) -> ColumnStats` with `name`, `row_count`, `null_count`, `null_fraction`, `ndv`, `min_val`, `max_val`, `mcv`, `histogram`
  - `scan(columns=None) -> Iterator[dict[str, Any]]`: yields rows as dicts; increments `rows_scanned` by 1 and `columns_read` by `len(effective_columns)` per row (`columns=None` reads all columns; `columns=[]` reads 0 columns).
  - `index_lookup(index_name, lo=None, hi=None, lo_inclusive=True, hi_inclusive=True, columns=None) -> Iterator[dict[str, Any]]`:
    - Sorted B-Tree prefix point/range scan.
    - Increments `index_probes` by 1 per call, `rows_scanned` by 1 and `columns_read` by `len(effective_columns)` per matching row.
    - If every requested column is contained in `index.columns`, `table_fetches` is not incremented (covering read); otherwise `table_fetches` increments by 1 per matching row.
    - For composite indexes `(c1, c2, ...)`, `lo` and `hi` may be prefix tuples of length `1..len(index.columns)`; scalars are accepted for single-column indexes.
    - Non-null bounds exclude rows containing `NULL` in any bounded prefix column. Passing `lo=None, hi=None` scans all index entries including `NULL`s.

## Exact SQL Semantics

1. **Three-Valued Logic (`True`, `False`, `None` / SQL `UNKNOWN`)**:
   - Comparisons with `NULL` yield `None` (`UNKNOWN`), including `NULL = NULL` and `NULL != NULL`.
   - `NOT True` is `False`, `NOT False` is `True`, `NOT None` is `None`.
   - `AND`: `False AND None` is `False`; `True AND None` is `None`.
   - `OR`: `True OR None` is `True`; `False OR None` is `None`.
   - `WHERE`, `HAVING`, and join `ON` retain rows only when the condition evaluates strictly to `True` (both `False` and `None` are filtered out / do not match).
   - `IS NULL` and `IS NOT NULL` always return `True` or `False`.
   - `x BETWEEN lo AND hi` is equivalent to `x >= lo AND x <= hi` (and `NOT BETWEEN` is its three-valued negation).
   - `x IN (v1, ..., vk)` is equivalent to `x = v1 OR ... OR x = vk`; `x NOT IN (v1, ..., vk)` is equivalent to `x != v1 AND ... AND x != vk`. An empty `IN ()` is `False` and an empty `NOT IN ()` is `True`. Therefore if the list or subquery yields any `NULL` and no element equals `x`, `x IN (...)` is `UNKNOWN` (filtered out) and `x NOT IN (...)` is `UNKNOWN` (filtered out — returns 0 rows when `NULL` is present in a `NOT IN` set and `x` does not match a non-null element).
   - `CASE WHEN ...` evaluates branches in order and takes the first branch that is strictly `True`; otherwise `ELSE` (or `NULL` if omitted).
   - `COALESCE(a, b, ...)` returns the first non-`NULL` argument, or `NULL` if all are `NULL`.
   - Arithmetic with any `NULL` operand yields `NULL`. Division returns a float (`a / b`), or `NULL` if `b == 0`.
   - `LIKE` matches the full string (`%` matches any 0+ characters including newlines, `_` matches any single character). `NULL LIKE p` and `s LIKE NULL` yield `UNKNOWN`.

2. **Joins & Outer Joins**:
   - Preserve duplicate rows and many-to-many join cardinality.
   - `INNER JOIN`: emit matched pairs where `ON` is strictly `True`.
   - `LEFT [OUTER] JOIN`: emit matched pairs; if a left row has no match, emit it paired with `NULL`s for all columns of the right side. Predicates inside `ON` filter only which right rows match; they do **not** drop unmatched left rows.
   - `RIGHT [OUTER] JOIN`: symmetric to `LEFT JOIN` (preserve unmatched right rows with `NULL`s for left columns).
   - Multiple aliases and self-joins must resolve column references by table alias when qualified, and unambiguously when unqualified.

3. **Grouping, Aggregates & `HAVING`**:
   - Logical evaluation order: `FROM`/`JOIN` -> `WHERE` -> `GROUP BY` -> aggregates -> `HAVING` -> window functions -> `SELECT` expressions -> `DISTINCT` -> `ORDER BY` -> `OFFSET`/`LIMIT`.
   - In `GROUP BY`, all `NULL` values in a grouping key belong to the same group.
   - Aggregates (`COUNT(expr)`, `COUNT(DISTINCT expr)`, `SUM`, `AVG`, `MIN`, `MAX`) ignore `NULL` values. `COUNT(*)` counts all rows in the group (including rows with `NULL`s).
   - Over an empty input:
     - With **no** `GROUP BY`, ungrouped aggregate query returns **1 row** (`COUNT(*)` = `0`, `COUNT(expr)` = `0`, `SUM`/`AVG`/`MIN`/`MAX` = `NULL`).
     - With `GROUP BY`, returns **0 rows**.
   - Over a non-empty group where all input values to an aggregate are `NULL`, `COUNT(expr)` = `0` and `SUM`/`AVG`/`MIN`/`MAX` = `NULL`.

4. **Subqueries**:
   - Support correlated and uncorrelated `EXISTS`, `NOT EXISTS`, `IN (SELECT ...)`, `NOT IN (SELECT ...)`, and scalar subqueries `(SELECT ...)`.
   - Scalar subquery returning 0 rows evaluates to `NULL` (except when it is an ungrouped aggregate such as `SELECT COUNT(*)`, which naturally returns `0`).
   - Correlation references inside a subquery may refer to outer-query table aliases or columns.

5. **Window Functions**:
   - Computed after `WHERE`, `GROUP BY`, and `HAVING`, and before `DISTINCT`/`ORDER BY`/`LIMIT`.
   - `NULL` ordering in `ORDER BY` (both query-level and window-level): default is `NULLS LAST` for `ASC` and `NULLS FIRST` for `DESC`, unless explicitly overridden by `NULLS FIRST` or `NULLS LAST`.
   - `ROW_NUMBER()` assigns consecutive integers `1, 2, 3, ...` within each partition.
   - `RANK()` assigns the same rank to tied `ORDER BY` keys (with gaps: `1, 1, 3`).
   - `DENSE_RANK()` assigns the same rank to tied `ORDER BY` keys (without gaps: `1, 1, 2`).
   - Framed `SUM(expr)` / `COUNT(expr)` over a partition:
     - When an explicit `ROWS` frame is given, evaluate strictly over that row-based frame clamped to `[0, partition_len - 1]`.
     - When no explicit frame is given and `ORDER BY` is present, default to `ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW` (running cumulative sum/count).
     - When neither frame nor `ORDER BY` is present, evaluate over the entire partition.
     - `SUM` over a frame containing only `NULL`s (or empty frame) returns `NULL`; `COUNT(expr)` ignores `NULL`s and returns `0` for none.
   - `GROUP BY` values compare equal when both are `NULL`; `DISTINCT` treats all `NULL`s as equal.

6. **Determinism**:
   - Execution must be fully deterministic with no randomness or timing dependencies.

## Evaluation Criteria

Hidden tests evaluate:

1. **Exact SQL correctness** across core relational operations, SQL three-valued `NULL` traps, outer-join semantics, correlated subqueries, duplicates/self-joins, aggregates, and window functions.
2. **Strict deterministic cost budgets** enforced through the instrumented `storage` engine (`rows_scanned`, `index_probes`, `table_fetches`, `columns_read`, and budget circuit breakers). Queries must rely on genuine cost-based planning rather than naive full scans, fixed join orders, or row-at-a-time correlated subquery re-execution.

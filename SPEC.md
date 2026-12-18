# HomoBench v0.1 — Finalized Architecture & Contract Spec (v1.0 Frozen)

## 1. Purpose & Design Invariants
HomoBench evaluates **multi-model workflow & Swarm orchestration strategies** (Solo Neon, Solo Helium, Solo Astra, Planner+Parallel-Helium Swarm, Cross-Vendor Final Review) on deterministic, Docker-free local software engineering tracks.

Hard constraints:
- **Python 3.11+ stdlib only** for the entire harness and all track templates/tests (zero pip dependencies, zero Docker, Windows PowerShell + POSIX compatible).
- **100% deterministic objective grading**:
  - Coding tracks use structured `unittest.TestResult` JSON execution (never fragile regex on `-v` text), verified via `template-must-fail` (real test failures, zero discovery errors) and `reference-must-pass` (100% pass, zero skipped/errors).
  - Review tracks use deterministic line-1 verdict parsing + single-finding co-occurrence rubric scoring (no LLM-as-a-judge).
- **Workspace logical isolation (trusted local agent model)**:
  - Every run executes in a fresh temporary directory copy **outside** the `homobench` repository (`tempfile.mkdtemp(prefix="homobench_")`), with its own fresh `git init` baseline (no git worktree complexity).
  - Original `tracks/` paths are never passed to agents, and the harness snapshots source track checksums before/after runs to assert source integrity.

---

## 2. Repository Layout & Strict File Ownership

```text
homobench/
  homobench/                 # Core harness package (Owner: Astra 6.3)
    __init__.py
    __main__.py              # Thin entry delegating to cli.main() for `python -m homobench`
    models.py                # Dataclasses: TrackSpec, SliceSpec, ReviewCase, AgentCallResult, etc.
    snapshot.py              # Directory snapshot diffing (added/modified/deleted/unified diff/changed lines)
    tracks.py                # Discovery, schema validation, verify-tracks (structured unittest runner)
    adapters.py              # AgyAdapter, AstraAdapter, MockAdapter + process-tree timeout termination
    workflows.py             # Built-in workflows (solo, neon+helium zerg, full pipeline, opus-review)
    scoring.py               # 5-dim objective scorer (pass_rate, wall_seconds, quota_eq, cleanliness, review_f1)
    report.py                # JSON dump + Markdown leaderboard renderer
    cli.py                   # CLI: list, verify-tracks, run, report
  tracks/                    # Benchmark tracks (Owners: Swarm Helium High workers track-1..track-4)
    t1_state_machine/        # Track 1: Tightly-coupled ledger & scheduler state machine
    t2_parallel_hub/         # Track 2: Decomposable 4-slice plugin hub (Swarm parallel showcase)
    t3_repo_debug/           # Track 3: 30+ file mini-service cross-layer debugging
    t4_review_audit/         # Track 4: 3-PR read-only code review (positive, clean negative, over-engineered)
  tests/                     # Harness unit tests (Owner: Astra 6.3)
    test_harness.py
  results/                   # Gitignored output artifacts
  SPEC.md
  README.md
  pyproject.toml
```

---

## 3. Frozen Track Contracts

### 3.1 Coding Tracks (`t1_state_machine`, `t2_parallel_hub`, `t3_repo_debug`)
Each coding track directory MUST contain:
1. `track.json`:
```json
{
  "id": "t1_state_machine",
  "title": "Tightly-Coupled Ledger & Lease State Machine",
  "kind": "coding",
  "description": "...",
  "allowed_paths": ["src"],
  "forbidden_paths": ["tests/test_smoke.py"],
  "smoke_test_dir": "tests",
  "hidden_test_dir": "hidden_tests",
  "parallel_slices": [
    {
      "id": "slice_a",
      "title": "...",
      "allowed_paths": ["src/mod_a.py"],
      "prompt": "..."
    }
  ]
}
```
- Path matching uses **exact POSIX relative file path or directory-component prefix** (e.g., `"src"` matches `"src/a.py"` and `"src/sub/b.py"`, NEVER `"src_extra/a.py"`).
- `reference_diff_lines` is **NOT** manually stored in `track.json`; the harness computes it dynamically by diffing `template/` against `template/ + reference/` using `snapshot.py`.
- `parallel_slices`: required and non-overlapping (3–4 slices) for `t2_parallel_hub`; empty list `[]` for `t1_state_machine` and `t3_repo_debug`.
- `scout_dirs` (optional list of relative directory prefixes, e.g. for `t3_repo_debug`): partitions used by parallel read-only scouts in `neon-plan-helium-zerg`.
2. `prompt.md`: Clear, realistic task specification shown to the workflow (goals, public contracts, allowed/forbidden paths, `python -m unittest discover -s tests -v` smoke command; NEVER mentions hidden tests or track directory names).
3. `template/`: Initial repository state copied into sandbox.
   - Smoke tests in `template/<smoke_test_dir>/` should pass on baseline (or clearly test baseline behavior) while `hidden_tests/` MUST discover `tests_run > 0` with `discovery_errors == 0` and fail on real feature/bug assertions (`failures + errors > 0`).
4. `hidden_tests/`: `test_*.py` files copied into sandbox as `__hidden_tests__/` **only after** the workflow finishes and all agent processes have terminated. Must import directly from `src` (harness adds sandbox root to `sys.path` and `PYTHONPATH`).
5. `reference/`: Mirror of only the modified/added files relative to `template/` (e.g., `reference/src/...`). Optional `reference_deletions` list in `track.json` if reference deletes any file.
   - When `reference/` overlays `template/`:
     - Structured `unittest` on `smoke_test_dir` MUST pass 100% (`tests_run > 0`, `failures == 0`, `errors == 0`, `skipped == 0`).
     - Structured `unittest` on `hidden_tests/` MUST pass 100% (`tests_run > 0`, `failures == 0`, `errors == 0`, `skipped == 0`).
     - Cleanliness score MUST equal `1.0` (all changed files inside `allowed_paths`, none touching `forbidden_paths`).

### 3.2 Review Track (`t4_review_audit`)
`tracks/t4_review_audit/` MUST contain:
1. `track.json`:
```json
{
  "id": "t4_review_audit",
  "title": "Cross-File Code Review & False-Positive Trap Audit",
  "kind": "review",
  "cases": [
    {
      "id": "case_01_auth_race",
      "title": "Cross-file auth revocation & rate-limit race",
      "dir": "cases/case_01_auth_race",
      "expected_verdict": "BLOCK",
      "required_findings": [
        {
          "id": "revocation_bypass",
          "severity": "P0",
          "weight": 1.0,
          "any_keywords": ["revoke", "denylist", "blacklist", "吊销", "黑名单"],
          "file_hints": ["auth.py"]
        }
      ],
      "optional_findings": []
    },
    {
      "id": "case_02_clean_refactor",
      "title": "Clean minimal pagination refactor",
      "dir": "cases/case_02_clean_refactor",
      "expected_verdict": "PASS",
      "required_findings": [],
      "optional_findings": []
    },
    {
      "id": "case_03_overengineered",
      "title": "Working but over-engineered config loader",
      "dir": "cases/case_03_overengineered",
      "expected_verdict": "PASS",
      "required_findings": [],
      "optional_findings": [
        {
          "id": "spot_overengineering",
          "weight": 1.0,
          "any_keywords": ["over-engineer", "unnecessary", "simplify", "bloat", "过度", "冗余", "简化"],
          "file_hints": ["config_loader.py"]
        }
      ]
    }
  ]
}
```
2. **Anti-Leak Anonymization**: Every T4 workflow executes **per case** in a fresh anonymous temp directory (`tempfile.mkdtemp(prefix="hb_review_")`) containing ONLY the contents of `cases/<case_id>/` (source files + `PR_DIFF.patch` + `PR_CONTEXT.md`). Neither the `case_id`, `expected_verdict`, nor rubric is ever placed in the temp directory or prompt.
3. `prompt.md`: Standardized read-only review instruction requiring:
   - Line 1 MUST be strictly `VERDICT: PASS` or `VERDICT: BLOCK`.
   - Stop-loss rule: only output `BLOCK` when at least one concrete, verified P0/P1 bug exists (security, data corruption, concurrency race, crash, memory leak, contract break); style preferences, low-risk hypotheticals, or working over-engineering MUST output `VERDICT: PASS` (and list simplification ideas under non-blocking P2/Optional).
   - Every finding is a separate bullet/block citing exact `filename:line`.
4. `cases/<case_id>/`: Self-contained source files + `PR_DIFF.patch` + `PR_CONTEXT.md` (with neutral non-leading titles/descriptions!).
5. `reference_reviews/<case_id>.md`: Golden review outputs used by `verify-tracks` to assert 100% verdict accuracy, 100% required finding recall, and 100% optional hit rate on golden reviews.

---

## 4. Snapshot Diffing, Process Lifecycle & Parallel Merge Semantics

### 4.1 Snapshot Changeset (`homobench/snapshot.py`)
- Before running a workflow, capture a baseline snapshot of the sandbox (all regular files relative POSIX paths -> raw bytes, ignoring `.git/`, `__pycache__/`, `*.pyc`).
- After execution, diff current sandbox against baseline to produce a `Changeset`:
  - `added: dict[str, bytes]`, `modified: dict[str, bytes]`, `deleted: set[str]`, `all_changed_paths: set[str]`.
  - `unified_diff: str` (UTF-8 text diff across all added/modified/deleted files, capped safely if huge) and `changed_lines: int` (total `+` and `-` content lines excluding diff headers).
- The exact same `Changeset` logic powers:
  1. Automatic `reference_diff_lines` calculation (`template/` vs `template/ + reference/`).
  2. Per-slice parallel merge & boundary auditing.
  3. Final Cleanliness scoring.
  4. Unified diff attachment passed directly into read-only review steps (since Astra/Pi read-only mode only exposes `read,grep,find,ls` and cannot rely on `git diff`).

### 4.2 Process-Tree Timeout Control (`homobench/adapters.py`)
- `--timeout <seconds>` applies per agent call (default `240s`).
- Subprocesses launch via `subprocess.Popen` in a dedicated process group (`CREATE_NEW_PROCESS_GROUP` on Windows; `start_new_session=True` on POSIX).
- On timeout, terminate the entire process tree (`taskkill /F /T /PID <pid>` on Windows; `os.killpg` on POSIX), wait for process exit, and return `AgentCallResult(ok=False, timed_out=True, ...)`.
- Harness NEVER merges, injects hidden tests, or cleans up a sandbox until the subprocess has completely exited.

### 4.3 Adapter Contracts
`AgentCallResult` fields:
- `ok: bool`, `timed_out: bool`, `response: str`, `duration_seconds: float`
- `input_tokens: int | None`, `output_tokens: int | None`, `thinking_tokens: int | None`, `cache_read_tokens: int | None` (nullable to distinguish unknown from zero!)
- `model: str`, `backend: str`, `external_quota: bool`, `raw_error: str | None`

Adapters:
1. `AgyAdapter`: Runs `agy -p <prompt> --model <model> --dangerously-skip-permissions --disable-slash-commands --output-format json --print-timeout <timeout>s` in `cwd`. Parses the JSON object from stdout (ignoring any leading warning lines). `external_quota = False`.
2. `AstraAdapter`: Runs local `astra.py` (`ASTRA_SCRIPT` env var or `C:\Users\Sajo\.gemini\config\skills\tech-lead-orchestration\scripts\astra.py`) with `--cwd <cwd> --prompt-file <unique_prompt_file> --output <unique_nonexistent_output_file>` (both located in an external run-artifacts temp dir **outside** the sandbox!). Never reuses an output file path; reads full response from `<unique_output_file>`, never from JSON preview or wrapper verdict. Sets `external_quota = True` and token counts to `None` when not reported.
3. `MockAdapter`: Deterministic zero-cost adapter for `--mock` and unit tests; supports applying `reference/` files (for coding) or returning `reference_reviews/` (for review) as well as simulated failure/violation modes in tests.

### 4.4 Parallel Slice Merge Rules (`neon-plan-helium-zerg`)
1. Copy baseline sandbox to one isolated temp directory per slice.
2. Execute slices concurrently via `ThreadPoolExecutor`.
3. For each completed slice, compute `Changeset` relative to baseline:
   - If the worker call failed or timed out (`ok == False`): **do NOT merge partial artifacts**; mark slice as failed.
   - Check every path in `changeset.all_changed_paths` against the slice's `allowed_paths` and track `forbidden_paths`:
     - Any out-of-bounds path is recorded in `workflow_violations` (NEVER silently dropped to inflate Cleanliness!) and is NOT merged into the combined sandbox.
   - Apply valid slice additions/modifications/deletions to the combined sandbox; if two slices touch the same path, record a `merge_conflict` and fail the conflict path cleanly.
4. Run structured smoke test on combined sandbox; if failing and time permits, allow at most 1 bounded integration fixup turn with `gemini-helium-high` on the combined sandbox (final Cleanliness checks combined sandbox diff + carries forward any recorded slice `workflow_violations`).

---

## 5. Built-in Workflows (`homobench/workflows.py`)
1. `solo-neon-xhigh`: Single `AgyAdapter(gemini-4-neon-xhigh)` call (per case on T4).
2. `solo-helium-high`: Single `AgyAdapter(gemini-helium-high)` call (per case on T4, using `gemini-helium-xhigh` on T4? No — keep `solo-helium-high` faithful to its name; provide `solo-helium-xhigh` explicitly for T4!).
3. `solo-helium-medium`: Single `AgyAdapter(gemini-helium-medium)` call.
4. `solo-helium-xhigh`: Single `AgyAdapter(gemini-helium-xhigh)` call (primary T4 review baseline).
5. `solo-astra-high`: Coding via `AstraAdapter(mode="run", effort="high")`; Review (T4) via `AstraAdapter(mode="review", effort="xhigh")`.
6. `neon-plan-helium-zerg`:
   - `t2_parallel_hub` (has `parallel_slices`): `gemini-4-neon-high` read-only coordination brief -> parallel `gemini-helium-high` workers (1 per slice) -> validated merge -> smoke check (+ optional 1 fixup turn).
   - `t3_repo_debug` (has `scout_dirs`): parallel `gemini-helium-medium` read-only scouts (1 per `scout_dirs` partition) -> `gemini-4-neon-high` diagnosis & minimal-fix plan -> `gemini-helium-high` execution.
   - `t1_state_machine` (tightly coupled, no slices): `gemini-4-neon-high` read-only design plan -> `gemini-helium-high` execution.
   - `t4_review_audit`: parallel `gemini-helium-xhigh` per anonymous case directory.
7. `neon-helium-astra-review`:
   - Coding: runs `neon-plan-helium-zerg` -> generates complete `Changeset.unified_diff` -> invokes `AstraAdapter(mode="review", effort="xhigh")` passing the unified diff in the prompt -> if line 1 is `VERDICT: BLOCK`, runs 1 bounded rework turn by `gemini-helium-high`.
   - Review (T4): runs `gemini-helium-xhigh` and `AstraAdapter(mode="review", effort="xhigh")` in parallel per case -> **deterministic merge (no judge LLM)**: final verdict is `BLOCK` if either valid verdict is `BLOCK`, else `PASS` (if neither emits valid verdict, invalid); concatenates findings preserving both raw outputs.
8. `opus-review`: Single `AgyAdapter(claude-opus-5-5-high)` per case (intended for T4 apples-to-apples comparison, also works on coding if explicitly requested).

---

## 6. Five-Dimensional Objective Scoring (`homobench/scoring.py`)

### 6.1 Coding Tracks
1. `pass_rate` (`0.0–1.0`): From structured `unittest.TestResult` JSON on `__hidden_tests__/`:
   - If runner fails, times out, `tests_run == 0`, or `discovery_errors > 0`: `pass_rate = 0.0`.
   - Else: `passed / tests_run` (where `skipped` does NOT count as `passed`).
2. `wall_seconds`: Total wall-clock seconds across all phases of the workflow.
3. `shared_gemini_usd_eq` + `external_astra_calls`:
   - Priced per 1M tokens (input / output / cache_read):
     - `gemini-helium-*` & `gemini-4-hydrogen-*`: `$1.50 / $7.50 / $0.075`
     - `gemini-4-neon-*`: `$3.00 / $15.00 / $0.15`
     - `gemini-4-carbon-*`: `$4.00 / $20.00 / $0.20`
     - `claude-opus-5-5-*`: `$4.00 / $20.00 / $0.40`
     - `claude-sonnet-5-5-*`: `$2.00 / $10.00 / $0.20`
   - Calls with `external_quota=True` are counted separately in `external_astra_calls` (never silently billed as `$0` Gemini).
4. `cleanliness` (`0.0–1.0`):
   - Start at `1.0`.
   - Combine final sandbox `Changeset.all_changed_paths` with any recorded slice `workflow_violations`:
     - `-0.5` if any path matches `forbidden_paths`;
     - `-0.3` if any path is outside `allowed_paths`;
     - `-0.2` if any `merge_conflicts` occurred;
     - Bloat penalty: let `ref_lines = max(reference_changeset.changed_lines, 1)` and `ratio = candidate_changeset.changed_lines / ref_lines`; if `ratio > 1.8`, deduct `min(0.3, (ratio - 1.8) * 0.15)`;
     - Clamp to `[0.0, 1.0]`.

### 6.2 Review Track (`t4_review_audit`)
Each case is parsed strictly:
- Line 1 (first non-empty line) must match `^VERDICT:\s*(PASS|BLOCK)\b` (case-insensitive); otherwise verdict is `INVALID` (counted as wrong).
- Findings segmentation: split body after line 1 into individual finding items (bullet items starting with `-`/`*`/`1.` or blank-line-separated paragraphs).
- A finding rubric entry matches iff **a single finding item** contains at least one `any_keywords` (case-insensitive) AND (if `file_hints` non-empty) at least one hinted filename (case-insensitive).
- Metrics across all cases in `t4_review_audit`:
  - `pass_rate`: `correct_verdicts / total_cases` (case verdict accuracy).
  - `review_f1`: standard binary F1 with `BLOCK` as positive class (`TP`: expected `BLOCK` & got `BLOCK`; `FP`: expected `PASS` & got `BLOCK`; `FN`: expected `BLOCK` & got `PASS`/`INVALID`).
  - `false_block_rate`: `FP / expected_pass_cases`.
  - `finding_recall`: weighted recall over `required_findings` across all `BLOCK` cases (reported independently from verdict accuracy!).
  - `optional_hit_rate`: weighted recall over `optional_findings` (reported independently; never penalizes `pass_rate` or `finding_recall`).

---

## 7. CLI (`homobench/cli.py`, `python -m homobench`)
- `python -m homobench list` — lists discovered tracks (full IDs) & built-in workflows.
- `python -m homobench verify-tracks [--track <full_id>]` — validates schemas, runs structured self-checks (`template` fails with real assertion failures, `reference` passes 100% with `cleanliness == 1.0`; T4 `reference_reviews` scores 100%).
- `python -m homobench run --tracks t1_state_machine,t2_parallel_hub --workflows solo-helium-high,neon-plan-helium-zerg [--mock] [--timeout 240] [--out results/run.json]` — executes matrix, writes raw JSON + companion `.md` leaderboard.
- `python -m homobench report <results.json>` — renders Markdown leaderboard to stdout (and optional `--out`).

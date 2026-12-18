# HomoBench Arena v0.2 — Frozen Architecture & Security Contract (v2.0)

## 1. Purpose & Security Model
HomoBench Arena v0.2 extends HomoBench v0.1 into an open **Multi-Harness × Multi-Model Workflow Arena** with:
1. **Declarative Node-Level Recipes** (`recipes/*.json`) assigning an independent `(harness, model, effort)` to each stage (`scout`, `plan`, `code`, `review`, `rework`, `reviewers[]`).
2. **Plug-in Multi-Harness Adapters** (`agy`, `astra`, `pi`, `codex`, `claude-code`, `opencode`, `shell`, plus offline `mock`).
3. **Zero-LLM Deterministic Re-grading** (`homobench pack` / `homobench regrade` / `homobench build-leaderboard`).
4. **Dual Submission Paths Unified Into One Leaderboard Schema**:
   - **Path A (GitHub PR + Actions)**: submit `submissions/<id>.bundle.json` → isolated secret-free CI job runs `homobench regrade` → separate publish job builds unified `leaderboard.json`.
   - **Path B (Cloudflare Worker + D1/R2)**: `homobench submit` uploads bundle to CF Worker (server generates immutable UUID + SHA-256 digest) → R2 + D1 (`pending`) → async CI regrade job verifies and calls back `POST /api/admin/verify` with CAS check (`id + bundle_sha256 + pending`).
5. **Interactive Arena Web UI** (`arena/`) consuming the exact same unified `LeaderboardPayload` schema from `/api/leaderboard` (Worker mode, merging base static JSON + D1 entries) or `./data/leaderboard.json` (pure static mode).

### Honest Trust & Security Boundaries
- **Untrusted code execution isolation**: Public `regrade` executes submitted Python code during coding tests. Therefore:
  - In CI, untrusted regrade MUST run in a dedicated **secret-free Job** (`permissions: contents: read`, zero deployment/verify secrets); only a downstream separate job reads the plain JSON regrade output and holds secrets.
  - `run_tests()` passes a minimal sanitized environment allowlist (`PATH`, `SYSTEMROOT`, `PATHEXT`, `COMSPEC`, `TEMP`, `TMP`, `HOME`, `USERPROFILE`, `PYTHONIOENCODING`, `PYTHONPATH`) instead of leaking host secrets.
  - Local `homobench regrade` prints a clear notice that it executes submitted Python code for coding tracks.
- **Trust tiers** (v0.2 does NOT auto-grant `replicated`; it displays `submission_count` per recipe fingerprint instead):
  - `pending`: Uploaded via API, awaiting CI regrade.
  - `diff-verified`: Final artifact passed independent deterministic re-grade (coding tests, final changed scope/lines, T4 scoring). Note: execution traces (wall time, tokens, harness/model claims, discarded worker violations) remain **self-declared** and are explicitly labeled as such in UI and schema.
  - `official`: Executed and verified on official maintainer runner.
  - `rejected`: Failed validation, hash mismatch, mock detection, or tampered claimed score.
- **No mock contamination**: Bundles carry `"mock": false`; `pack` refuses mock runs by default (unless `--allow-mock-for-test`), and `regrade`, `build-leaderboard`, and Worker `POST /api/submissions` unconditionally reject `mock == true` or any call with `harness == "mock"` / `backend == "mock"` from entering the public leaderboard.

---

## 2. Strict File Ownership Boundaries

```text
homobench/
  homobench/                   # [Owner: Astra 6.3] Core Python 3.11+ stdlib package
    models.py                  # Add NodeSpec, RecipeSpec, SubmissionBundle, RegradeReport, etc.
    snapshot.py                # Add track_version_hash() (LF-normalized cross-OS), validate_external_changeset()
    recipes.py                 # Declarative recipe schema loader/validator + topology×track matrix preflight
    adapters.py                # Registry: agy, astra, pi, codex, claude-code, opencode, shell, mock + stdin_text + flag guards
    workflows.py               # Recipe-driven execution preserving 100% backward compatibility with v0.1 WORKFLOWS
    scoring.py                 # Preserve v0.1 quota() intact; add estimated_total_usd & external_calls
    bundle.py                  # pack(), regrade(), build_leaderboard(), submit_bundle()
    tracks.py                  # Sanitized env allowlist for run_tests()
    report.py                  # Explicit Changeset serialization (strict UTF-8 for regrade-capable bundles)
    cli.py                     # Existing commands + recipes, pack, regrade, submit, build-leaderboard
  recipes/                     # [Owner: Astra 6.3] Built-in JSON recipes (v0.1 8 workflows + cross-harness showcase)
  tests/                       # [Owner: Astra 6.3] test_harness.py (all 21 preserved) + test_arena.py
  .github/workflows/           # [Owner: Swarm worker `ci-ops`]
    verify-submission.yml      # Secret-free untrusted regrade job + separate summary job
    verify-api-submission.yml  # repository_dispatch: secret-free download+hash+regrade -> separate callback job with ADMIN_VERIFY_TOKEN
    publish-arena.yml          # Main push: build-leaderboard -> build arena -> optional deploy
  submissions/                 # [Owner: Swarm worker `ci-ops`] README.md + .gitkeep (community PR submissions live here)
  worker/                      # [Owner: Swarm worker `cf-api`] Cloudflare Worker (TS) + D1 + R2 + Static Assets
    wrangler.jsonc
    package.json
    tsconfig.json
    migrations/0001_init.sql
    src/types.ts
    src/validation.ts
    src/index.ts
    test/worker.test.mjs
  arena/                       # [Owner: Swarm worker `arena-ui`] Interactive Web UI (Vite + TypeScript)
    package.json
    tsconfig.json
    vite.config.ts
    index.html
    public/data/leaderboard.json
    src/types.ts
    src/data.ts
    src/charts.ts              # Interactive SVG Pareto frontier scatter plot
    src/dag.ts                 # Interactive SVG workflow DAG inspector
    src/main.ts
    src/styles.css
```

---

## 3. Declarative Recipe, Topology Matrix & Adapter Contracts

### 3.1 `NodeSpec` & `RecipeSpec` (`recipes/<id>.json`)
```json
{
  "schema_version": 2,
  "id": "neon-helium-astra-review",
  "name": "Neon Plan + Helium Zerg + Astra Review",
  "author": "HomoBench Official",
  "description": "Neon High plans, Helium High builds slices in parallel, Astra XHigh audits diff.",
  "topology": "pipeline_review",
  "nodes": {
    "scout":  { "harness": "agy",   "model": "gemini-helium-medium" },
    "plan":   { "harness": "agy",   "model": "gemini-4-neon-high" },
    "code":   { "harness": "agy",   "model": "gemini-helium-high" },
    "review": { "harness": "astra", "model": "gpt-6.3-astra", "effort": "xhigh" },
    "rework": { "harness": "agy",   "model": "gemini-helium-high" }
  },
  "reviewers": [
    { "harness": "agy",   "model": "gemini-helium-xhigh" },
    { "harness": "astra", "model": "gpt-6.3-astra", "effort": "xhigh" }
  ]
}
```
- `reviewers` max length is **4** (bounded concurrency).
- `recipe_fingerprint`: canonical SHA-256 of `{topology, nodes, reviewers}` (ignoring display metadata like `name`/`author`/`description`).

### 3.2 Topology × Track Compatibility Matrix (Pre-flight Validated Before Any Paid Call)
| Topology | Coding Track Requirement | Review Track (T4) Behavior |
|---|---|---|
| `solo` | Requires `nodes.code` | Uses `nodes.review` or falls back to `nodes.code` (1 reviewer per case, sequential) |
| `plan_code` | Requires `nodes.plan`, `nodes.code` | Rejected on review tracks (clear preflight `ValueError`) |
| `scout_plan_code` | Requires `nodes.scout`, `nodes.plan`, `nodes.code` | Rejected on review tracks (clear preflight `ValueError`) |
| `plan_zerg` | Requires `nodes.plan`, `nodes.code` (+ `nodes.scout` if `track.scout_dirs` non-empty) | Uses `reviewers` (or `[nodes.review]`/`[nodes.code]`), runs cases in parallel |
| `pipeline_review` | Requires `nodes.plan`, `nodes.code`, `nodes.review` (+ `nodes.scout` if `track.scout_dirs`; `nodes.rework` defaults to `nodes.code`) | Requires `reviewers` (1–4 items), runs parallel per case + deterministic merge |
| `dual_review` | Rejected on coding tracks unless `nodes.code` explicitly supplied (default: review-only!) | Requires `reviewers` (2–4 items), runs parallel per case + deterministic merge |

CLI selection: `--recipes` and `--workflows` are **mutually exclusive** on `homobench run` (preflight rejects combining both, or running an incompatible recipe×track pair before invoking any adapter).

### 3.3 Adapter Capabilities & Flag Guards (`homobench/adapters.py`)
`run_process()` gains optional `stdin_text: str | None = None` (passes prompt via stdin cleanly when needed).
Each adapter declares explicit capabilities and rejects unsupported combinations / forbidden `extra_args` overrides BEFORE execution:
- Forbidden `extra_args` prefixes (managed by harness): `--model`, `-m`, `--cwd`, `-C`, `--output`, `-o`, `--output-format`, `--prompt`, `-p`, `--prompt-file`, `--sandbox`, `-s`, `--dangerously-skip-permissions`, `--permission-mode`, `--ephemeral`, `--add-dir`, `--tools`, `--no-guard`, `--skip-git-repo-check`.
- Adapters:
  1. `agy`: model slug includes effort (e.g. `gemini-helium-high`); if `effort` is provided separately, reject unless compatible or empty; inline `<= 20000` chars else external `--add-dir` file. `external_quota=False`.
  2. `astra`: forwards `--model <node.model>` and `--effort <node.effort or default>`, adds `--no-guard` on review. `external_quota=True`.
  3. `pi`: invokes `pi -p --no-session --model <node.model>` (+ `--thinking <effort>` if set; `--tools read,grep,find,ls` if `read_only=True`), passing prompt via `stdin_text`. `external_quota=True`.
  4. `codex`: invokes `codex exec -C <cwd> --model <node.model> --ephemeral --output-last-message <target>` (+ `-s read-only` and `--skip-git-repo-check` when `read_only=True` or no `.git`, else `--full-auto`), passing prompt via `stdin_text`. `external_quota=True`.
  5. `claude-code`: invokes `claude -p --model <node.model> --output-format json` (+ `--permission-mode plan` when `read_only=True`, else `--dangerously-skip-permissions`), passing prompt via `stdin_text`. `external_quota=True`.
  6. `opencode`: invokes `opencode run --model <node.model> --format json`, passing prompt via `stdin_text`. `external_quota=True`.
  7. `shell`: argv `command_template` with placeholders `{cwd}`, `{model}`, `{effort}`, `{prompt_file}`, `{output_file}`, direct `Popen(argv)` (never `shell=True`). `external_quota=True`.

### 3.4 Backward-Compatible Scoring + Cross-Harness Cost (`homobench/scoring.py`)
- Preserve existing v0.1 `quota(calls)` returning `(shared_gemini_usd_eq, external_astra_calls)` 100% intact for all existing tests!
- Add `arena_cost(calls)` returning `(estimated_total_usd: float | None, external_calls: int)`:
  - `external_calls` counts all calls where `call.external_quota` is `True`.
  - `estimated_total_usd` sums API USD estimate across ALL calls if every call has a known pricing prefix AND non-null `input_tokens` & `output_tokens`; if ANY call has unknown price or missing token count, returns `None` (never misreports unknown-token runs like Astra as `$0`!).

---

## 4. Cross-OS Track Version Hash, Safe Changeset, Bundle & Regrade

### 4.1 `track_version_hash(track)` (`homobench/snapshot.py`)
- Distinct from local `source_hash()` (which remains unchanged for local tamper guard).
- Hashes all official track files (ignoring `.git`, `__pycache__`, `*.pyc`, `.DS_Store`), normalizing `\r\n` → `\n` on UTF-8 text files, sorted by POSIX relative path → deterministic identical SHA-256 across Windows and Linux CI!

### 4.2 External Changeset Safety Validation (`validate_external_changeset`)
Before applying any untrusted bundle `changes = {"added": {...}, "modified": {...}, "deleted": [...]}` to a sandbox:
1. Validate every path is a strict POSIX relative path (no `\`, `:`, `\0`, `..`, `.`, empty segments, `.git`, `__pycache__`, `__hidden_tests__`).
2. Verify resolved path stays strictly inside `sandbox.resolve()`.
3. Verify `added`, `modified`, `deleted` key sets are pairwise disjoint.
4. Verify every `added` path does NOT exist in `template` baseline; every `modified` and `deleted` path DOES exist in `template` baseline.
5. Verify all values in `added`/`modified` are strict UTF-8 `str` (preserving original line endings).
If any check fails -> reject bundle immediately with structured error before touching disk!

### 4.3 Submission Bundle v1 & Regrade (`homobench/bundle.py`)
- **Single authoritative code representation**: `changes` (`added`/`modified`/`deleted` UTF-8 strings) is the SOLE authoritative code payload in Bundle v1 (NO duplicate `unified_diff` stored for regrade-capable coding runs—regrade regenerates `unified_diff` on the fly!). Legacy unreplayable runs may carry `regrade_capable: false` + optional display `unified_diff`, which can never receive `diff-verified`.
- Bundle top-level schema:
```json
{
  "bundle_version": 1,
  "submission_id": "sub_...",
  "created_at": "2026-12-19T02:00:00Z",
  "author": "SajoLuo",
  "notes": "",
  "mock": false,
  "trust_tier": "pending",
  "environment": {
    "homobench_version": "0.2.0",
    "python_version": "3.12.10",
    "platform": "Windows",
    "harness_versions": {}
  },
  "track_hashes": { "t2_parallel_hub": "<track_version_hash>" },
  "recipes": { "<recipe_id>": { "...RecipeSpec..." } },
  "runs": [
    {
      "track_id": "t2_parallel_hub",
      "recipe_id": "solo-helium-high",
      "recipe_fingerprint": "<sha256>",
      "regrade_capable": true,
      "claimed_score": { "...Score..." },
      "calls": [ "...CallTrace..." ],
      "workflow_violations": [],
      "merge_conflicts": [],
      "changes": { "added": {}, "modified": {}, "deleted": [] },
      "case_responses": {}
    }
  ]
}
```
- `homobench regrade <bundle.json> [--out verified.json] [--allow-hash-mismatch]`:
  - Rejects `mock == true` or mock calls.
  - Verifies `track_hashes[track_id] == track_version_hash(track)` (with `--allow-hash-mismatch`, runs diagnostics only and forces `trust_tier = "rejected"`).
  - Re-executes coding `hidden_tests` + `cleanliness` in clean sandbox with minimal env allowlist; re-scores T4 `case_responses`.
  - Flags `tampered = true` if recomputed `pass_rate` or `cleanliness` or `review_f1` differs from `claimed_score` by `> 1e-4`.
  - On clean pass, sets `trust_tier = "diff-verified"` and writes authoritative recomputed scores + freshly regenerated display `unified_diff`.

---

## 5. Unified Leaderboard JSON Schema (Shared by Python, CF Worker & Arena UI)

**EXACT contract shared by `homobench build-leaderboard`, `worker/src/index.ts` (`GET /api/leaderboard`), and `arena/src/data.ts`:**
```json
{
  "schema_version": 2,
  "generated_at": "2026-12-19T02:00:00Z",
  "source": "static | hybrid",
  "tracks": [
    { "id": "t1_state_machine", "title": "...", "kind": "coding" },
    { "id": "t2_parallel_hub", "title": "...", "kind": "coding" },
    { "id": "t3_repo_debug", "title": "...", "kind": "coding" },
    { "id": "t4_review_audit", "title": "...", "kind": "review" }
  ],
  "entries": [
    {
      "entry_id": "sub_xxx::t2_parallel_hub::solo-helium-high",
      "submission_id": "sub_xxx",
      "created_at": "2026-12-19T01:27:00Z",
      "author": "SajoLuo",
      "trust_tier": "official",
      "track_id": "t2_parallel_hub",
      "track_kind": "coding",
      "recipe_id": "solo-helium-high",
      "recipe_name": "Solo Helium High",
      "recipe_fingerprint": "<sha256>",
      "topology": "solo",
      "harnesses": ["agy"],
      "models": ["gemini-helium-high"],
      "recipe": { "...full RecipeSpec..." },
      "submission_count": 1,
      "score": {
        "pass_rate": 1.0,
        "wall_seconds": 77.55,
        "shared_gemini_usd_eq": 0.222043,
        "estimated_total_usd": 0.222043,
        "external_astra_calls": 0,
        "external_calls": 0,
        "cleanliness": 1.0,
        "review_f1": null,
        "false_block_rate": null,
        "finding_recall": null,
        "optional_hit_rate": null
      },
      "trace_notice": "Scores verified independently; wall clock, tokens, and model/harness trace are self-declared unless trust_tier is official.",
      "changed_lines": 648,
      "reference_diff_lines": 608,
      "failed_calls": 0,
      "calls": [
        {
          "phase": "implement",
          "harness": "agy",
          "model": "gemini-helium-high",
          "effort": "high",
          "duration_seconds": 77.55,
          "input_tokens": 48614,
          "output_tokens": 18279,
          "thinking_tokens": 6452,
          "ok": true,
          "external_quota": false
        }
      ],
      "unified_diff": "...",
      "case_results": []
    }
  ]
}
```
Worker `GET /api/leaderboard` merges static base `ASSETS.fetch('/data/leaderboard.json')` with D1 entries (`trust_tier IN ('diff-verified', 'official')`, or including `'pending'` when `?include_pending=1`), deduplicating by `entry_id` (D1 verified entry overrides same `entry_id`), applies optional query filters (`track`, `harness`, `topology`, `tier`), and returns this exact `LeaderboardPayload` with `"source": "hybrid"`.

---

## 6. Worker API Contract (`worker/`)
- `wrangler.jsonc`: `compatibility_date: "2026-12-19"`, `observability: { enabled: true, head_sampling_rate: 1, traces: { enabled: true, head_sampling_rate: 1 } }`, bindings `DB` (D1), `BUNDLES` (R2), `ASSETS` (`../arena/dist`).
- `POST /api/submissions`:
  - Streams/reads body with strict **2,097,152 byte (2 MB)** ceiling (returns `413` if exceeded before full buffering).
  - Validates JSON bundle schema + rejects `mock == true` or mock calls (`400`).
  - Always assigns fresh server ID `sub_${crypto.randomUUID().replaceAll('-', '').slice(0, 16)}` and computes SHA-256 hex digest `bundle_sha256` over raw bytes via `crypto.subtle.digest('SHA-256', bytes)`.
  - Writes raw bytes to R2 at `bundles/${submissionId}.json`, inserts D1 `submissions` + `entries` (`trust_tier = 'pending'`).
  - If `GITHUB_DISPATCH_TOKEN` & `GITHUB_REPO` configured, fires `ctx.waitUntil(...)` calling GitHub `repository_dispatch` (`event_type: "regrade_submission"`, `client_payload: { submission_id, bundle_sha256, api_base }`).
  - Returns `202 Accepted` with `{ submission_id, bundle_sha256, trust_tier: "pending" }`.
- `GET /api/submissions/:id`: returns submission metadata + R2 bundle JSON (`404` if missing).
- `POST /api/admin/verify`:
  - Verifies `Authorization: Bearer <token>` via SHA-256 + `crypto.subtle.timingSafeEqual` against `env.ADMIN_VERIFY_TOKEN` (`401` on mismatch, `503` if token unset).
  - Body: `{ submission_id, bundle_sha256, trust_tier: "diff-verified"|"official"|"rejected", verified_entries: [...] }`.
  - Conditional CAS update `WHERE id = ? AND bundle_sha256 = ? AND trust_tier = 'pending'`:
    - If already finalized with same `bundle_sha256` & `trust_tier` → idempotent `200 OK`;
    - If `bundle_sha256` mismatch → `409 Conflict`;
    - If missing → `404 Not Found`.

---

## 7. Arena Web UI (`arena/`)
- Crisp **Architectural Laboratory Light** (`#F6F7F9` bg, `#FFFFFF` surface, `#0F172A` ink, `#475569` muted, `#D9381E` Signal Vermilion accent, `#1D4ED8` Cobalt, `#0F766E` Emerald).
- Opens straight into the live masthead + filter bar + Pareto scatter plot + sortable leaderboard table (zero `100vh` marketing banner, zero decorative eyebrow/badges/fake LIVE dots, zero nested card cages, zero em-dashes, ≤2 fonts `Space Grotesk`/`IBM Plex Sans` + `IBM Plex Mono`, `tabular-nums`, sentence case).
- **Pareto Scatter Plot**: X-axis toggle `Wall Clock (s)` vs `Estimated Total USD` (automatically excludes entries with `estimated_total_usd === null` on the Cost axis with a crisp inline note!), Y-axis `Pass Rate / Accuracy` (or `Review F1` on T4), highlighting Pareto-optimal frontier points and clickable to open the Recipe Inspector Drawer.
- **Recipe Inspector Slide-Over Drawer**: SVG DAG diagram of all stages with `(Harness, Model, Effort)` + per-stage duration bar, copyable `recipe.json` + `homobench run --recipe` command, trust semantics notice, and expandable Diff / T4 Case Review viewer.
- **Submit Drawer**: Dual-path submission instructions (`homobench pack` PR workflow + `homobench submit` CLI + drag-and-drop `.bundle.json` uploader to `POST /api/submissions`).

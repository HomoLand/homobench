# HomoBench v0.4a

Live leaderboard: **[https://bench.homo.land](https://bench.homo.land)** · Part of **[homo.land](https://homo.land)**

Open, Docker-free, multi-harness × multi-model × multi-effort workflow benchmark.

Instead of comparing only single models at one opaque setting, HomoBench benchmarks and shares **declarative Workflow Recipes** (`recipes/*.json`) where every node (`scout`, `plan`, `code`, `review`, `rework`, `reviewers[]`) can mix any `(harness, model, effort)` across `agy`, `pi`, `codex`, `claude-code`, `opencode`, `astra`, or a custom `shell` CLI — and sweeps full **reasoning effort ladders** (`off` → `low` → `medium` → `high` → `xhigh` → `max`) to expose the real accuracy / wall-time / cost Pareto frontier.

## Repository Overview

- `homobench/` — Python 3.11+ stdlib-only core harness (recipe runner, multi-harness adapters, effort expansion `--efforts`, local harness detector `detect`, GitHub Device Flow `login`, snapshot diffing, tamper-evident bundle packer, zero-LLM deterministic `regrade`, leaderboard builder, HTTP submitter).
- `recipes/` — 60 built-in declarative JSON recipes covering solo models across all supported reasoning effort tiers (`agy`, `pi`, `codex`, `opencode-go`) plus multi-agent topologies (`plan_zerg`, `plan_code_review`, `scout_plan_code_review`, cross-harness combos).
- `tracks/` — 10 deterministic Docker-free tracks (all pure Python 3.11+ stdlib):
  - `t1_state_machine`: tightly-coupled 5-file double-entry ledger & hold settlement engine (18 hidden tests).
  - `t2_parallel_hub`: 4-slice zero-overlap telemetry plugin hub (20 hidden tests).
  - `t3_repo_debug`: 35-module multi-subsystem service with 2 cross-layer bugs + 2 intentional quirks (17 hidden tests).
  - `t4_review_audit`: 3 anonymized multi-file PRs (positive P0/P1 security/race, clean negative trap, working over-engineered PR).
  - `t5_mini_kv_engine`: MiniKV LSM-Tree, WAL & MVCC transactional storage engine (32 hidden tests; partial credit + real wall-time + timeout flagging without instant disqualification).
  - `t6_homo_turing`: 说人话 / Homo 定型文拟人测试 (3 engineering scenes scored deterministically on fact retention, anti-AI-slop, and meme restraint, plus embedded anonymous Blind PK voting).
  - `t7_brownfield_feature_evolution`: 36-file legacy SaaS billing brownfield evolution with exact `Decimal`/`Fraction` proration, credit notes, double-entry ledger, and 40 legacy pass-to-pass regression gates (28 hidden tests).
  - `t8_consensus_chaos_engine`: Deterministic discrete-event Raft-Lite replicated KV engine with Pre-Vote, Figure 8, chunked snapshots, ReadIndex, Porcupine-lite linearizability checker, and 24-seed chaos budgets (40 hidden tests).
  - `t9_optimizing_compiler` (**v0.4a Frontier Hard**): MiniC → 4-register instrumented `RegVM4` optimizing compiler (SSA/GVN/LICM/register allocation under strict instruction, spill, memory-op, and code-size budgets; 40 hidden tests).
  - `t10_cost_query_optimizer` (**v0.4a Frontier Hard**): Cost-based relational SQL query optimizer & executor over an instrumented columnar storage engine (System-R DP join reordering, covering indexes, subquery decorrelation, exact 3VL NULL & window semantics under strict scan budgets; 40 hidden tests).
- `submissions/` — Independently regraded (`diff-verified`) community & live benchmark bundles.
- `skills/homobench-runner/SKILL.md` — Drop-in Agent Skill so your local Antigravity / Codex / Claude Code / OpenCode / Pi harness can detect models, run tracks, regrade, log in via GitHub Device Flow, and submit with one prompt.
- `worker/` — Cloudflare Worker (TypeScript) + D1 (with optional R2 / D1 blob fallback) + Static Assets serving `/api/health`, `/api/leaderboard`, `/api/submissions`, `/api/auth/*` (GitHub Web OAuth + CLI Device Flow), `/api/tea` (per-entry 奉茶), `/api/turing/*` (encrypted blind PK), and `/api/admin/verify`.
- `arena/` — Interactive Web UI (Vite + TypeScript) with SVG Pareto frontier scatter plot + single-track Effort Sweep trajectory lines, SVG Workflow DAG node inspector, per-entry `☕ 奉茶`, embedded T6 Blind PK, and GitHub-authenticated submission drawer.
- `RESEARCH_V4_HARD_TRACKS.md` — Empirical saturation analysis of v0.3 T5 sweeps and design blueprint for v0.4 unsaturated hard tracks (T7–T10).
- `.github/workflows/` — Secret-isolated two-job CI pipelines (`verify-submission.yml`, `verify-api-submission.yml`, `publish-arena.yml`).

## Quick Start

```powershell
# 1. Detect installed local harnesses & recommended recipes
python -m homobench detect
python -m homobench list
python -m homobench recipes

# 2. Verify all 10 tracks (template fails, reference passes 100%, golden reviews 100%)
python -m homobench verify-tracks

# 3. Run a solo model across all reasoning effort tiers (or a multi-agent recipe; default timeout is unlimited)
python -m homobench run --tracks t9_optimizing_compiler --recipes codex-astra-high --efforts low,medium,high,xhigh --out results/run.json

# 4. Pack a tamper-evident submission bundle and independently re-grade (zero LLM calls)
python -m homobench pack results/run.json --author YourHandle --out submissions/yourhandle_run.bundle.json
python -m homobench regrade submissions/yourhandle_run.bundle.json

# 5a. Path A (GitHub PR): commit bundle under submissions/ and open a PR
# 5b. Path B (Cloudflare Worker API with GitHub Device Flow):
python -m homobench login --endpoint https://bench.homo.land
python -m homobench submit submissions/yourhandle_run.bundle.json --endpoint https://bench.homo.land

# 6. Rebuild unified static leaderboard & preview the Web UI locally
python -m homobench build-leaderboard --submissions submissions --out arena/public/data/leaderboard.json
cd arena; npm install; npm run build; npx vite preview
```

## Testing Everything Locally

```powershell
# Core Python engine & Arena suite (55 tests)
$env:PYTHONIOENCODING = "utf-8"; python -m unittest discover -s tests -v

# Cloudflare Worker API suite (11 tests on real node:sqlite + migrations 0001-0003)
cd worker; ..\arena\node_modules\.bin\tsc.cmd --noEmit; node --test test/worker.test.mjs

# Arena Web UI typecheck & production bundle
cd arena; npm run build
```

## Security & Trust Semantics

- **Untrusted code isolation**: Coding `regrade` executes submitted Python code inside a fresh temporary sandbox with a minimal sanitized env allowlist. In CI, `regrade` runs in a dedicated secret-free job (`permissions: { contents: read }`); secrets exist only in a downstream job reading sanitized JSON output.
- **Fail-closed submission auth**: `POST /api/submissions` requires GitHub OAuth session authentication by default (returning `503` if OAuth/session secrets are unconfigured and `401` if unauthenticated).
- **Blind PK isolation**: T6 text responses are redacted from public `/api/leaderboard` and `GET /api/submissions/:id` payloads, and anonymized pairs use AES-GCM encrypted `reveal_token` envelopes until after vote submission.
- **Honest trust tiers**: `diff-verified` proves the final artifact passed official deterministic tests/scoring; execution traces (wall clock, tokens, harness/model claims) are self-declared unless `trust_tier` is `official`. Mock runs are unconditionally rejected from public leaderboards.

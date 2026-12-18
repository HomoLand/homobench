# HomoBench Arena v0.2

Open, Docker-free, multi-harness x multi-model workflow benchmark and arena.

Instead of comparing only single models, HomoBench Arena lets you benchmark and share **declarative Workflow Recipes** (`recipes/*.json`) where every node (`scout`, `plan`, `code`, `review`, `rework`, `reviewers[]`) can mix any `(harness, model, effort)` across `agy`, `pi`, `codex`, `claude-code`, `opencode`, `astra`, or a custom `shell` CLI.

## Repository Overview

- `homobench/` - Python 3.11+ stdlib-only core harness (recipe runner, multi-harness adapters, snapshot diffing, tamper-evident bundle packer, zero-LLM deterministic `regrade`, leaderboard builder, HTTP submitter).
- `recipes/` - 10 built-in declarative JSON recipes (all 8 v0.1 workflows + cross-harness showcase recipes).
- `tracks/` - 4 deterministic Docker-free tracks:
  - `t1_state_machine`: tightly-coupled 5-file double-entry ledger & hold settlement engine (18 hidden tests).
  - `t2_parallel_hub`: 4-slice zero-overlap telemetry plugin hub (20 hidden tests).
  - `t3_repo_debug`: 35-module multi-subsystem service with 2 cross-layer bugs + 2 intentional quirks (17 hidden tests).
  - `t4_review_audit`: 3 anonymized multi-file PRs (positive P0/P1 security/race, clean negative trap, working over-engineered PR).
- `submissions/` - Verified community submission bundles (starts with `seed_v01_live_20261219.bundle.json` containing our first live T2 + T4 runs).
- `worker/` - Cloudflare Worker (TypeScript) + D1 + R2 + Static Assets API (`POST /api/submissions`, `GET /api/leaderboard` hybrid merge, `POST /api/admin/verify` constant-time CAS callback).
- `arena/` - Interactive Web UI (Vite + TypeScript) with SVG Pareto frontier scatter plot, SVG Workflow DAG node inspector, Diff/Review viewer, and dual-path submission drawer.
- `.github/workflows/` - Secret-isolated two-job CI pipelines (`verify-submission.yml`, `verify-api-submission.yml`, `publish-arena.yml`).

## Quick Start

```powershell
# 1. Inspect tracks and declarative recipes
python -m homobench list
python -m homobench recipes

# 2. Verify all tracks (template fails, reference passes 100%, golden reviews 100%)
python -m homobench verify-tracks

# 3. Run a declarative multi-harness recipe (or --workflows for v0.1 IDs)
python -m homobench run --tracks t2_parallel_hub --recipes recipes/neon-plan-helium-zerg.json --timeout 300 --out results/run.json

# 4. Pack a tamper-evident submission bundle and independently re-grade (zero LLM calls)
python -m homobench pack results/run.json --author YourHandle --out submissions/yourhandle_run.bundle.json
python -m homobench regrade submissions/yourhandle_run.bundle.json

# 5a. Path A (GitHub PR): commit bundle under submissions/ and open a PR
# 5b. Path B (Cloudflare Worker API): upload directly
python -m homobench submit submissions/yourhandle_run.bundle.json --endpoint https://your-arena.workers.dev

# 6. Rebuild unified static leaderboard & preview the Arena Web UI locally
python -m homobench build-leaderboard --submissions submissions --out arena/public/data/leaderboard.json
cd arena; npm install; npm run build; npx vite preview
```

## Testing Everything Locally

```powershell
# Core Python engine & Arena suite (41 tests)
$env:PYTHONIOENCODING = "utf-8"; python -m unittest discover -s tests -v

# Cloudflare Worker API suite (7 tests on real node:sqlite + migrations/0001_init.sql)
cd worker; node --test test/worker.test.mjs

# Arena Web UI typecheck & production bundle
cd arena; npm run build
```

## Security & Trust Semantics

- **Untrusted code isolation**: Coding `regrade` executes submitted Python code inside a fresh temporary sandbox with a minimal sanitized env allowlist. In CI, `regrade` runs in a dedicated secret-free job (`permissions: { contents: read }`); secrets exist only in a downstream job reading sanitized JSON output.
- **Honest trust tiers**: `diff-verified` proves the final artifact passed official deterministic tests/scoring; execution traces (wall clock, tokens, harness/model claims) are self-declared unless `trust_tier` is `official`. Mock runs are unconditionally rejected from public leaderboards.

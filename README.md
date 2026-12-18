# HomoBench v0.1

Practical, Docker-free, Python stdlib-only benchmark for evaluating **multi-model coding workflows and Swarm orchestration strategies** (Solo vs. Planner+Parallel Helium Zerg vs. Cross-Vendor Review).

## Tracks

| Track ID | Kind | What It Tests | Hidden Verification |
|---|---|---|---|
| `t1_state_machine` | Coding | Tightly-coupled 5-file double-entry ledger & hold settlement engine (tests anti-over-parallelism) | 5 smoke + 18 hidden concurrency/invariant tests |
| `t2_parallel_hub` | Coding | 4-slice zero-overlap telemetry & report plugin hub (tests Swarm parallel speedup & clean merge) | 3 smoke + 20 hidden slice & integration tests |
| `t3_repo_debug` | Coding | 35-module multi-subsystem service with 2 cross-layer bugs + 2 intentional quirks (tests parallel scout + surgical minimal fix) | 3 smoke + 17 hidden bug & regression tests (22-line golden diff) |
| `t4_review_audit` | Review | 3 anonymized multi-file PRs: positive security/race `BLOCK`, clean `PASS` trap, and working over-engineered `PASS` | Deterministic verdict F1, false-block rate, co-occurrence finding recall |

## Built-in Workflows

- `solo-neon-xhigh` — Single `gemini-4-neon-xhigh`
- `solo-helium-high` — Single `gemini-helium-high`
- `solo-helium-medium` — Single `gemini-helium-medium`
- `solo-helium-xhigh` — Single `gemini-helium-xhigh` (T4 review baseline)
- `solo-astra-high` — Local Astra 6.3 (`astra.py run --effort high` / `review --effort xhigh`)
- `opus-review` — Single `claude-opus-5-5-high`
- `neon-plan-helium-zerg` — Neon High planning (+ Helium Medium parallel scouts on T3) → Helium High execution (4-way parallel on T2, 3-way parallel on T4)
- `neon-helium-astra-review` — `neon-plan-helium-zerg` + cross-vendor Astra XHigh diff review (+ bounded 1-turn rework on `BLOCK`; deterministic dual-review merge on T4)

## Quick Start

```powershell
# 1. List tracks and workflows
python -m homobench list

# 2. Verify all tracks (template must fail, reference must pass 100%, golden reviews 100%)
python -m homobench verify-tracks

# 3. Offline zero-cost pipeline smoke test
python -m homobench run --tracks t1_state_machine,t2_parallel_hub,t3_repo_debug,t4_review_audit --workflows solo-helium-high,neon-plan-helium-zerg --mock --out results/mock.json

# 4. Live A/B comparison (example: T2 parallel speedup + T4 cross-vendor review)
python -m homobench run --tracks t2_parallel_hub,t4_review_audit --workflows solo-neon-xhigh,solo-helium-high,solo-astra-high,neon-plan-helium-zerg --timeout 300 --out results/live_run.json

# 5. Re-render leaderboard from JSON
python -m homobench report results/live_run.json
```

## Five-Dimensional Objective Metrics

1. **Pass / Accuracy**: Structured `unittest.TestResult` hidden pass rate (coding) or line-1 verdict accuracy (review).
2. **Wall (s)**: End-to-end human wait seconds (directly measures parallel speedup vs. coordination overhead).
3. **Quota Cost**: `Shared Gemini USD-eq` (relative API pricing on Antigravity Gemini pool) + `External Astra calls` (separate Codex/Pi pool).
4. **Cleanliness**: Penalties for modifying forbidden paths (`-0.5`), out-of-bounds files (`-0.3`), merge conflicts (`-0.2`), and diff bloat (`> 1.8x` reference lines).
5. **Review F1 / False Block / Finding Recall / Optional Hit** (T4): Binary F1 with `BLOCK` as positive class + single-finding keyword & filename co-occurrence recall.

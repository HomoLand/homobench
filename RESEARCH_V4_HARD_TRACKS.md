# HomoBench v0.4 Research: Solving Benchmark Saturation & Designing High-Differentiation Tracks

> Status: v0.3 Empirical Post-Mortem + 2025–2026 SOTA Benchmark Survey + v0.4 Track Blueprint (`T7`–`T10`)  
> Date: 2026-12-19 · Repo: `HomoLand/homobench` · Live: `https://bench.homo.land`

---

## 1. Why HomoBench v0.3 Saturated on Correctness (Empirical Post-Mortem)

In HomoBench v0.3, we ran a full reasoning-effort sweep on `t5_mini_kv_engine` (a greenfield Python stdlib LSM-Tree + WAL + MVCC transactional storage engine graded by 32 deterministic hidden tests) across **7 frontier model families**, **3 execution harnesses** (`agy`, `codex`, `pi`), **up to 5 reasoning effort tiers per model** (`off`, `low`, `medium`, `high`, `xhigh`, `max`), and a 4-stage cross-harness workflow (`cross-helium-plan-qwen4-code-astra-review`).

### 1.1 Empirical Findings from the v0.3 T5 Sweep

| Finding | Concrete Live Evidence from v0.3 `t5_mini_kv_engine` |
| :--- | :--- |
| **Correctness Saturation** | Every tested frontier model — even at **`low`** effort (`codex-astra-low`, `pi-astra-low`, `agy-opus-5-5-low`, `agy-sonnet-5-5-low`, `agy-neon-low`) and **`off`** (`pi-kimi-k3-1-pro-off`) — passed **32/32 (100%)**. |
| **Same-Model Harness Speedup (1.18×–1.88×)** | On identical `gpt-6.3-astra` weights across all 5 effort tiers, `codex 0.179.0` beat `pi 1.10.0` every single time: `low` **93.3s vs 145.1s** (1.56×), `medium` **136.2s vs 180.8s** (1.33×), `high` **278.0s vs 523.2s** (1.88×), `xhigh` **558.7s vs 659.8s** (1.18×), `max` **633.9s vs 880.6s** (1.39×). |
| **The "Effort Overthinking Tax" (2.5×–6.8×)** | Raising effort from `low` → `high`/`xhigh`/`max` multiplied wall time by **2.5×–6.8×** (`codex-astra`: 93.3s → 633.9s) and USD cost by **2.6×–5.9×** (`pi-astra`: \$0.41 → \$2.40; `agy-opus-5-5`: \$0.75 → \$1.93; `agy-neon`: \$0.62 → \$2.00) while adding **+0.0% accuracy** and bloating code size (`opus-5-5`: 656 → 1,195 changed lines). |
| **Extreme Cost Frontier (49× Spread)** | `pi-deepseek-v4-1-flash` (`high`) passed 32/32 for **\$0.0493** (426.7s), **48.7× cheaper** than `pi-astra-max` (**\$2.400**, 880.6s). `pi-kimi-k3-1-pro-off` passed 32/32 in **151.0s** for **\$0.247**. |
| **Honest Timeout Policy Validated** | Three heavy-thinking runs — `pi-deepseek-v4-pro` (`high`, 900.2s), `agy-carbon-medium` (900.1s), and `agy-carbon-high` (900.2s) — wrote **32/32 passing code** yet kept verifying/deliberating past the 900s timeout ceiling. Reporting true wall-clock + `timed_out=True` instead of auto-zeroing preserves real signal. |
| **Helium vs. Carbon Full Effort Ladder** | **`solo-helium`** swept 4/4 cleanly with blazing speed: `low` **94.3s / \$0.233 / 783 LOC** → `medium` **143.4s / \$0.379 / 1,118 LOC** → `high` **211.2s / \$0.577 / 1,300 LOC** → `xhigh` **244.6s / \$0.683 / 1,358 LOC** (2.8× faster and 2.9× cheaper than `agy-neon-xhigh`). Conversely, **`agy-carbon`** suffered severe overthinking overhead on T5: `low` **559.4s / \$1.478 / 1,475 LOC** (5.9× slower & 6.3× costlier than `helium-low`), while `medium` & `high` both hit the 900s wall-clock cap while still passing 32/32! |

### 1.2 Root Causes: Why T5 Failed to Separate Pass Rates

`t5_mini_kv_engine` exposed massive differentiation in **speed, cost, harness efficiency, and overthinking**, which makes it a great *efficiency & harness* track — but five structural traits prevented it from separating *capability* or *reasoning effort*:

1. **Greenfield, self-contained single package**: Models wrote 500–1,400 fresh lines with zero legacy callers, zero migration constraints, and zero pre-existing implicit invariants.
2. **High training-corpus familiarity**: Textbook LSM-Tree + WAL + MVCC specs follow canonical patterns that 2026 frontier models already memorize well enough to execute cleanly even at `low` thinking budget.
3. **Functional-only assertions without complexity budgets**: Any naive `O(N)` full-scan or brute-force rewrite passed all 32 tests because deterministic wall-clock thresholds are inherently noisy across machines and had to be removed for reproducibility.
4. **No mergeability / blast-radius discipline**: A clean 467-line patch and a bloated 1,486-line patch both received `pass_rate = 1.0`.
5. **No multi-agent coordination pressure**: A single agent owning a clean empty workspace never encounters contract drift, conflicting write boundaries, or regression traps from concurrent work.

---

## 2. Survey of 2025–2026 Unsaturated Benchmarks (What Actually Breaks Frontier Models)

To design HomoBench v0.4 tracks that genuinely separate `low` vs `high`/`xhigh` effort AND `Solo` vs `Multi-Agent Workflows`, we surveyed eight leading 2025–2026 software engineering benchmarks where frontier models still score **11%–71%**:

| Benchmark | SOTA Pass Rate (2025–2026) | Core Task Paradigm | Key Mechanism That Prevents Saturation | What HomoBench Should Borrow |
| :--- | :--- | :--- | :--- | :--- |
| **FeatureBench** | **~11%–12.5%** | Feature-oriented end-to-end development extracted via test-driven dependency graphs (Level 1 brownfield incremental; Level 2 from scratch) | Multi-commit, multi-file dependency chains where local edits silently break upstream/downstream module contracts | **Brownfield feature evolution** inside a 35–50 file messy legacy repo with strict `pass-to-pass` regression surface |
| **FrontierCode 2.0** (Cognition) | **~40%–58%** | Maintainer-level **code mergeability** on real OSS tasks | **Blocking criteria** + scope discipline: rejects test-passing PRs with sprawling diffs, unrelated file edits, broken idioms, or brittle hacks (aligns with METR's ~50% maintainer rejection gap) | **Deterministic mergeability & blast-radius gates** (frozen files, API signature locks, diff-bloat bounds) |
| **SWE-bench Pro / V2** (Scale AI) | **~23% → 60%+** | 1,865 complex multi-file tasks (>100 LOC avg), including private commercial codebases | Exposed **in-place grader gaming** (agents forging `go.sum` or mutating caches); mandates strictly decoupled clean evaluation images | **Immutable baseline re-application** + AST/import anti-gaming checks during `regrade` |
| **Terminal-Bench 4.0 / 4.1 & HVTB** | **~65%–71%** | Real-world multi-step OS / CLI / infrastructure troubleshooting | **Hack-Verifiable Environments** (honeypots, filesystem watchers) and **RewardKit** hardened final-state verifiers | **Zero-shortcut final-state invariants** + decoupled hidden verifier never exposed in workspace |
| **CooperBench** & Agent PR Replay Studies | **~25%–50%** (drops ~50% vs solo) | Multi-agent cooperative engineering on shared repositories | Exposes **"The Curse of Coordination"**: verbal chat commitments drift, concurrent PRs collide at **27%–41%** merge-conflict rate, and overlapping edits poison builds | **HomoBench's signature advantage**: tracks built specifically to measure `Solo` vs `Plan+Zerg` vs `Plan+Code+Review` coordination |
| **LiveCodeBench Pro** | **Low on hard splits** | Expert-vetted ICPC/IOI/Codeforces algorithmic problems + rolling post-cutoff windows | **Adversarial "Hack" inputs** engineered to destroy superficially correct heuristics + strict complexity bounds | **Deterministic operation counters** (`rows_scanned`, `rpc_sent`, `comparisons`) to enforce `O(N log N)` vs `O(N^2)` with zero wall-clock flake |
| **FeatureLoop** | **Drops sharply in Turns 2–3** | Temporal multi-turn evolving requirements on an ongoing codebase | Naive Turn-1 shortcuts collapse when Turn-2/Turn-3 requirements mutate invariants while preserving Turn-1 regressions | **Multi-phase evolving-spec track** where poor architecture in Phase 1 causes cascading failure in Phase 2 |
| **Commit0 / PaperBench** | **Low end-to-end** | Zero-shot full-library / paper reproduction from specification | Long-horizon coherence decay across 2,000+ LOC with tight cross-module spec conformance | **Cross-module protocol & invariant suites** requiring genuine upfront planning before coding |

### Key Structural Takeaways from the Literature

1. **Test-time compute (`low` → `high`/`xhigh`) only pays off when local intuition is actively wrong.** On familiar greenfield specs, `low` already guesses the right pattern; `xhigh` just overthinks and inflates cost. To make `high`/`xhigh` beat `low` by +30–50 percentage points, the problem must contain **subtle invariants, adversarial edge states, or tight algorithmic budgets** where the first plausible implementation fails hidden adversarial tests.
2. **Correctness without mergeability hides real engineering quality.** Passing `fail-to-pass` unit tests while rewriting half the repo or subtly breaking undocumented callers is the #1 reason senior engineers reject AI PRs. HomoBench can enforce *deterministic* mergeability gates without needing an LLM judge.
3. **Wall-clock performance tests are always flaky; instrumented step counters are 100% deterministic.** Never assert `elapsed < 2.0s` in a public cross-machine benchmark. Instead, inject an instrumented proxy (`CountingDisk`, `CountingNetwork`, `InstrumentedTableScanner`) and assert `page_reads <= 420` or `rows_scanned <= 18_000`. That runs identically on a 2020 laptop, a 4K Windows desktop, and a slow GitHub Actions runner!
4. **Multi-agent workflows need tracks designed for coordination stress, not solo toys.** Today's standard benchmarks treat workflows as a black box on single-PR bug fixes. HomoBench's core thesis is comparing *topologies* (`Solo`, `Plan+Zerg`, `Plan+Code+Cross-Model-Review`) — so v0.4 must include tasks where uncoordinated parallelism fails AND tasks where a strong Planner + cheap Zerg swarm beats a slow monolithic flagship!

---

## 3. Six Design Rules for HomoBench v0.4 Tracks

Every new v0.4 track MUST preserve HomoBench's core strengths (**Docker-free**, **Python 3.11+ stdlib**, **zero-LLM deterministic `regrade`**, **portable Windows/macOS/Linux**) while adding six anti-saturation pillars:

1. **Brownfield-First Complexity**: Start from realistic 30–50 file codebases containing legacy compatibility shims, subtle quirks, and 40+ pre-existing `pass-to-pass` tests.
2. **Deterministic Algorithmic Budgets (Zero Wall-Clock Flake)**: Replace timing assertions with instrumented operation counters (`ops_count`, `rows_scanned`, `rpc_messages`, `fsync_calls`) that deterministically reject naive `O(N^2)` or brute-force implementations.
3. **Fixed-Seed Property-Based Chaos & Adversarial Fuzzing**: Run 100–300 deterministic randomized fault scenarios (crash recovery, packet drops/reorders, corrupted tails, `NULL` three-valued logic, boundary dates/rounding) that brute-force prompt memorization cannot cover.
4. **Deterministic Mergeability Blocking Gates**: Enforce FrontierCode-style production discipline deterministically during `regrade`:
   - *Frozen-file guard*: Zero edits to protected legacy/schema/harness files.
   - *Public API contract guard*: AST/signature check verifying backward compatibility.
   - *Blast-radius / diff discipline*: Warn or penalize excessive unrelated file churn (`unnecessary_churn_ratio`).
   - *Regression gate*: Any failure in `pass-to-pass` legacy tests flags a blocking regression.
5. **Anti-Reward-Hacking Hardening**: `regrade` applies only the submitted workspace diff onto an immutable hashed baseline in a fresh sanitized temp directory, blocks imports/monkeypatching of hidden test helpers, and audits AST for test-detection shortcuts.
6. **Mandatory Difficulty Calibration Before Graduation**: No v0.4 track ships as `official` until calibrated against 3 reference baselines (`solo-helium-low`, `codex-astra-low`, `agy-opus-5-5-high` / `codex-astra-xhigh`):
   - `low`-effort frontier models MUST score **< 55%** (proving non-saturation), AND
   - Pass-rate spread across effort tiers or topologies MUST be **>= 25 percentage points**.

---

## 4. Concrete HomoBench v0.4 Track Blueprint (`T7`–`T10`)

### Track T7 · `t7_brownfield_feature_evolution` (Brownfield Feature & Blast-Radius Discipline)
- **Inspired by**: *FeatureBench* (Level 1 brownfield dependency graph) + *FrontierCode 2.0* (mergeability & blocking gates).
- **Starter Repository**: `LedgerCore` — a 42-file legacy SaaS subscription, tax, and invoicing engine in Python stdlib with v1/v2 API serializers, banker's-rounding currency ledger, webhook idempotency store, coupon stacking quirks, and 45 pre-existing `pass-to-pass` tests.
- **Task**: Implement **mid-cycle prorated plan upgrades/downgrades + retroactive credit-note reversals + tenant-scoped rate-plan overrides** across 6 interacting subsystems while preserving v1 wire compatibility and exact cent-level double-entry balance invariants.
- **Hidden Grader (60 deterministic tests + 4 blocking gates)**:
  - 45 `pass-to-pass` regression tests (must remain 100% green).
  - 15 adversarial `fail-to-pass` tests (leap-year proration boundaries, partial refund after tax-rate change, idempotent webhook replay during mid-cycle downgrade, zero-sum penny allocation across split line items).
  - **Blocking gates**: (a) zero edits to frozen `legacy_v1_wire.py` & `audit_schema.py`; (b) zero public-signature breaks on exported v1 endpoints; (c) zero `float` arithmetic on money columns (AST check requiring `Decimal`/integer cents); (d) bounded diff blast-radius (`<= 14` touched files).
- **Why It Differentiates**: `low` effort patches one module, breaks 3–6 legacy tests or uses naive floats/rounding that fail penny-reconciliation invariants. `Plan + Code + Cross-Model Review` excels because an independent Reviewer catches cross-file contract drift before final submission.
- **Expected Pass-Rate Band**: `low` 25–45% · `high` 55–75% · `Plan+Code+Review` 75–90%.

### Track T8 · `t8_consensus_chaos_engine` (Adversarial Chaos & Formal Invariant Verification)
- **Inspired by**: *Jepsen* + *LiveCodeBench Pro* (adversarial Hack inputs) + *Raft* formal safety specs.
- **Starter Repository**: Clean deterministic discrete-event simulation framework (`SimulatedCluster`, `SimulatedNetwork`, `CountingDisk`) where every RPC, timer tick, crash, restart, packet drop, packet duplication, partition heal, and torn-tail disk write is 100% seed-deterministic (zero threads, zero `time.sleep`, zero wall-clock flake).
- **Task**: Implement a **Raft-lite replicated KV state machine** supporting:
  1. Leader election with **Pre-Vote** (preventing partitioned nodes from disrupting healthy leaders by inflating terms).
  2. Log replication + **Figure 8 safety rule** (never commit entries from prior terms directly by counting replicas alone).
  3. **Log compaction & InstallSnapshot RPC** with chunked/atomic snapshot installation and crash recovery.
  4. **Linearizable read-index** (no stale reads from deposed leaders during asymmetric partitions).
- **Hidden Grader (40 tests + 200-seed deterministic chaos matrix)**:
  - Deterministic **Porcupine-lite linearizability verifier** checking every committed read/write history against strict serializability.
  - **Deterministic RPC & disk-write budget cap**: e.g., steady-state 500-op workload with 2 partitions MUST stay under `<= 4,500` total RPCs and `<= 650` fsyncs (eliminates brute-force full-log re-broadcasting hacks).
  - **Adversarial fault injections**: asymmetric A↔B partition while B↔C stays up, leader crash mid-`InstallSnapshot`, duplicate stale `AppendEntries`, disk truncation on last un-fsynced record.
- **Why It Differentiates**: Consensus bugs are the ultimate reasoning-effort separator. `low` effort almost universally violates Figure 8 commit safety, stalls after snapshot truncation, or serves stale reads during asymmetric partitions; `high`/`xhigh` (and Astra/Opus reviewers) systematically reason through term invariants.
- **Expected Pass-Rate Band**: `low` 15–35% · `medium` 35–55% · `high`/`xhigh` 65–85%.

### Track T9 · `t9_query_optimizer_budget` (Algorithmic Complexity & Instrumented Cost Ceilings)
- **Inspired by**: *LiveCodeBench Pro* (complexity hacks) + real database query-planner internals.
- **Starter Repository**: A columnar in-memory storage layer (`InstrumentedCatalog`, `TableScanner`) with strict read counters (`rows_scanned`, `index_lookups`, `temp_spill_rows`, `hash_probes`) and a basic SQL AST parser (so models don't waste tokens writing a lexer/parser and focus 100% on planning & execution).
- **Task**: Implement a **cost-based relational query planner & executor** supporting:
  1. **Predicate pushdown & projection pruning** (including safe vs unsafe pushdown across `LEFT OUTER JOIN`).
  2. **Multi-way join ordering** (DP / greedy selectivity-driven join reordering + Hash Join / Sort-Merge Join selection).
  3. **Covering B-Tree / range index selection** + correlated `EXISTS`/`IN` subquery decorrelation.
  4. **SQL three-valued `NULL` logic**, `GROUP BY`/`HAVING`, and `ROW_NUMBER()`/`SUM() OVER (PARTITION BY ... ORDER BY ...)` window frames.
- **Hidden Grader (48 tests)**:
  - 28 correctness & adversarial `NULL`/outer-join/empty-group edge-case tests.
  - 20 **strict deterministic cost-budget tests**: e.g., a 5-table star/chain join with 50,000 synthetic rows MUST produce exact output while keeping `rows_scanned <= 12,000` (a naive nested-loop or wrong join order blows past `500,000+` scans and deterministically fails in < 50ms!).
- **Why It Differentiates**: Exposes the exact gap between models that write "looks-right" naive executors (`low` effort passes correctness tests but fails 15/20 budget tests) vs models that actually implement relational algebra transformations (`high`/`xhigh`).
- **Expected Pass-Rate Band**: `low` 25–45% · `high` 60–80% · `xhigh`/`max` 75–92%.

### Track T10 · `t10_swarm_contract_gauntlet` (Multi-Agent Coordination & Evolving-Contract Refactor)
- **Inspired by**: *CooperBench* ("The Curse of Coordination") + *FeatureLoop* (evolving multi-phase requirements) — **uniquely tailored to HomoBench's workflow-topology mission**.
- **Starter Repository**: A 36-file event-driven pipeline runtime split into 4 vertical slices (`ingest_parser`, `dag_scheduler`, `task_executor`, `checkpoint_store`) plus a shared `contracts/protocol.py` interface.
- **Task (Two-Phase Evolving Spec + 4-Slice Ownership)**:
  - **Phase 1**: Migrate all 4 slices from blocking single-tenant execution to **cooperative cancellation + tenant priority quotas + structured error propagation**, updating the shared wire contract cleanly across all 4 slices.
  - **Phase 2 (Contract Mutation Injection)**: Mid-workflow, a second requirement arrives (analogous to a live PR review change request): add **idempotent retry-with-dead-letter routing** across `dag_scheduler`, `task_executor`, and `checkpoint_store` WITHOUT breaking Phase 1 tests or leaving orphaned contract fields.
- **Hidden Grader (50 tests + coordination telemetry)**:
  - 30 Phase-1 cross-slice integration tests + 20 Phase-2 regression & evolution tests.
  - Records **merge conflicts**, **contract violations**, and **slice ownership breaches** in the recipe DAG trace.
- **Why It Differentiates**:
  - Directly tests **when multi-agent Swarm beats Solo — and when it collapses**:
    - Naive `Plan + Zerg` with a weak Planner (`low` effort) suffers classic CooperBench contract drift and merge conflicts (30–50% pass rate).
    - `Solo` flagship (`high`/`xhigh`) passes well (65–80%) but takes 12–20 minutes and \$2+.
    - **Strong Planner (`Neon`/`Astra`/`Opus`) + Parallel Zerg Workers (`Helium`/`Flash`) + Cross-Model Reviewer (`Astra`)** locks `contracts/protocol.py` first, fans out 4 clean slices in parallel, and catches subtle Phase-2 cross-slice bugs in review — targeting **80–92% pass rate at 2× faster wall time and lower total USD**!

---

## 5. HomoBench v0.4 Scoring, UI & Verification Upgrades

Alongside tracks `T7`–`T10`, v0.4 upgrades the scoring model and Arena UI so the leaderboard tells the full engineering story:

1. **Dual Correctness Metric: `Raw Pass %` vs `Mergeable Pass %` (FrontierCode Model)**
   - Every coding run displays both `passed / total` AND whether it cleared all **Deterministic Blocking Gates** (`frozen_files`, `api_compat`, `complexity_budget`, `no_regression`). A run that passes 38/40 tests by editing a frozen file gets flagged (`gate_violation`) rather than silently ranking above a clean 37/40 patch.
2. **Effort-Ladder Efficiency Analytics ("Optimal Knee" Detection)**
   - On any track with >= 3 effort tiers for the same `(harness, model)`, automatically compute:
     - **Capability Gain (`Δpass`)**: `pass_rate(tier) - pass_rate(prev_tier)`
     - **Marginal Cost of Accuracy (`ΔUSD / Δpass`)** and **Marginal Latency (`Δsec / Δpass`)**
     - Highlight the **Pareto Knee Tier** (highest accuracy-per-dollar before diminishing returns / overthinking kicks in) right on the SVG Effort Sweep Trajectory!
3. **Anti-Gaming Hardening in `homobench/regrade.py`**
   - Add deterministic AST audit rejecting suspicious hidden-path reads, `sys.modules` test-runner tampering, or monkeypatching of instrumented counters (`CountingDisk`, `TableScanner`).
   - Keep `regrade` 100% offline, Docker-free, and zero-LLM so GitHub Actions CI verifies community submissions in < 30s per bundle.
4. **Phased Rollout Roadmap**
   - **v0.4a (Highest ROI, ~1 week)**: Ship `T8` (`t8_consensus_chaos_engine`) + `T7` (`t7_brownfield_feature_evolution`), calibrate with `solo-helium-low`, `codex-astra-{low,high}`, `agy-opus-5-5-{low,high}` until `low < 50%` and spread `>= 25pp`.
   - **v0.4b (~1 week)**: Ship `T9` (`t9_query_optimizer_budget`) + FrontierCode blocking-gate badges + Effort-Ladder Optimal Knee visualization in `arena/`.
   - **v0.4c (~1 week)**: Ship `T10` (`t10_swarm_contract_gauntlet`, two-phase workflow track) to crown the true multi-agent `Planner × Zerg × Reviewer` champions, and institute quarterly hidden-seed rotation to prevent future training-data contamination.

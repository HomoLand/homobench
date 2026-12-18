# HomoBench Arena v0.3 — 「下北泽硬核竞技场」Master Spec (Frozen)

## 1. Six Core Upgrades (Rigorous Engineering + HomoLand Soul)
1. **High-Differentiation Hard Track (`t5_mini_kv_engine`) + No Hard Timeout Zeroing**:
   - Default `--timeout` raised to `900s`, plus `--timeout 0` (unlimited wall-clock; let slow deep-thinking models finish and compete honestly on the Pareto wall-clock axis!).
   - Even if a timeout triggers, **partial work already written to the sandbox is still evaluated by `hidden_tests` and `cleanliness`** (partial credit preserved; `timed_out: true` is recorded honestly instead of discarding everything as 0%).
   - Every coding run records explicit **`passed_tests` and `total_tests`** (e.g. `24/32`) alongside `pass_rate`, `wall_seconds`, and `estimated_total_usd`.
   - New flagship torture track **`t5_mini_kv_engine`** (inspired by `HomoLand/oshinodb`, Python stdlib only): a tiered 4-level LSM-Tree + WAL + MVCC Snapshot Isolation + Compaction/Tombstone + Crash Recovery + Concurrency/Perf KV engine with **32 progressive hidden tests** (`L1_*` 8 tests, `L2_*` 8 tests, `L3_*` 8 tests, `L4_*` 8 tests) designed to separate Flash, Mid-tier, Frontier, and Cross-Vendor Review workflows cleanly across the 25%–100% spectrum.
2. **「说人话 / Homo 定型文拟人测试」Track (`t6_homo_turing`, `kind: "turing"`)**:
   - 3 realistic Chinese developer writing prompts (lockfile outage rant, over-engineered PR sharp review, Homelab NFS recovery announcement in `homo.land` style).
   - **Dual-rail evaluation**:
     - **Deterministic zero-LLM scoring (`score_turing`)** (fully regrade-able offline!): `fact_retention` (40%, required technical facts), `anti_slop_score` (35%, penalizes AI-ese clichés like `总而言之`/`值得注意的是`/`综上所述`/`赋能`/`抓手`/mechanical `**Title**:` bullet spam), `meme_balance` (25%, rewards natural restrained HomoLand/geek humor 1–4 hits, penalizes 0 dry text AND penalizes spammy `114514` overload > 8 hits, plus sentence-length variance).
     - **Interactive Anonymous Blind PK Arena («谁更像活人？»)** in `arena/` + Worker D1 voting (`GET /api/turing/matchup`, `POST /api/turing/vote`), revealing `(harness, model)` immediately after vote!
3. **`homo.land` Visual DNA & Tea/VHS Dual Theme (`arena/`)**:
   - Adopts the authentic `https://homo.land` design system:
     - **`午后红茶` (`tea` light theme)**: `#f6efe2` paper bg, `#fbf7ee` panel, `#201712` ink, `#5c4c40` muted, `#8a261c` burgundy accent, `#9e4e12` caramel tea accent.
     - **`夜间红茶` (`vhs` dark theme)**: `#16110e` bg, `#251c16` panel, `#f4eadb` warm ink, `#e59b49` amber gold, `#e06354` crimson + subtle `opacity: 0.04` VHS scanline overlay.
   - Fonts: `Space Grotesk` + `Newsreader` (display/editorial) + `IBM Plex Mono` (code/CLI), `tabular-nums`.
   - Compact HomoLand touches without bloating the workspace: `HOMOBENCH` emblem + link to `homo.land`, compact 1-line **档案摘录** quote cycler (`换一条 ↻`), **给榜首奉茶 ☕** counter (`POST /api/tea`), deterministic **工程段位称号** derived purely from metrics (`王道征途`, `仙贝性价比`, `要素过多`, `暴论不可避`, `先喝红茶`, `真·下北泽活人`).
4. **All Local Harnesses Latest + Multi-Harness Token Accounting + OpenCode Go Recipes**:
   - Upgrade `PiAdapter` (`--mode json` to parse real `input_tokens` / `output_tokens` / `cost` from Pi JSON events!) and `OpenCodeAdapter` (verified against `opencode 1.19.6` real CLI flags) + `CodexAdapter` (`codex-cli 0.179.0`).
   - Add `recipes/` for cross-harness and OpenCode Go battles (`pi-astra-high`, `codex-astra-high`, `pi-deepseek-v4-pro`, `pi-deepseek-v4.1-flash`, `pi-glm-5.4`, `pi-kimi-k3.1-pro`, `pi-qwen4-max`, `pi-minimax-m4`, `pi-grok-4.7`, `agy-neon-high`, `agy-sonnet-5-5-high`, `agy-opus-5-5-high`, `cross-neon-plan-deepseek-code-astra-review`, `cross-helium-scout-qwen4-code-astra-review`, etc.).
5. **Zero-Friction Local Harness Automation («一句话托管打擂»)**:
   - `python -m homobench detect` (auto-discovers installed harnesses, versions, and available non-secret model lists; recommends runnable recipes).
   - `python -m homobench login --endpoint <url>` (GitHub Device Flow -> stores short-lived Arena Bearer token in `~/.homobench/auth.json` with 0600 permissions on POSIX).
   - `skills/homobench-runner/SKILL.md`: universal Agent Skill so any user pastes ONE sentence into their Claude Code / Antigravity / Codex / OpenCode / Pi and their local Harness detects tools, runs tracks, packs bundle, triggers login, and uploads automatically!
   - Prominent compact **"派你的 Agent 来打擂"** one-click copy card in Arena UI.
6. **GitHub OAuth Authentication & Author Profile Links (`worker/` + `arena/`)**:
   - Web OAuth (`GET /api/auth/github/login`, `GET /api/auth/github/callback`, `GET /api/auth/me`, `POST /api/auth/logout`) using signed `HttpOnly; SameSite=Lax; Secure` HMAC-SHA256 session cookie.
   - CLI Device Flow (`POST /api/auth/device/start`, `POST /api/auth/device/poll`) issuing signed Bearer submit tokens.
   - `POST /api/submissions` requires verified GitHub auth when `GITHUB_CLIENT_ID` / `SESSION_SECRET` are configured (returns `401` if unauthenticated; allows explicit dev/test bypass only when `ALLOW_UNAUTHENTICATED_DEV=true` in local test envs!), and **authoritatively overwrites `author`, `author_github_login`, `author_avatar_url`, `author_profile_url` from the verified GitHub identity**!
   - Arena UI displays GitHub Sign-In button / user avatar in header, and renders every leaderboard row's author with avatar + clickable link to `https://github.com/<login>`!

---

## 2. Strict Parallel Ownership Boundaries for v0.3 Swarm + Astra

1. **Swarm `@track-kv` (`gemini-helium-high`)**: ONLY `tracks/t5_mini_kv_engine/` (32 progressive L1–L4 hidden tests + template + reference + self-verified template-fail & reference-32/32-pass).
2. **Swarm `@track-turing` (`gemini-helium-high`)**: ONLY `tracks/t6_homo_turing/` (3 scenes + `track.json` rubric + `prompt.md` + `reference_responses/` + golden verification).
3. **Astra 6.3 (`high`)**: ONLY `homobench/`, `recipes/`, `skills/homobench-runner/`, and `tests/` (support `kind == "turing"`, `passed_tests`/`total_tests`, no-timeout-auto-zero partial grading + `--timeout 0`, `PiAdapter --mode json` token extraction & `OpenCodeAdapter` real flags, `homobench detect`, `homobench login`, `author_github_*` fields in bundle & leaderboard, updated tests).
4. **Swarm `@cf-api-v3` (`gemini-helium-high`)**: ONLY `worker/` (add `migrations/0002_auth_and_arena.sql`, `src/auth.ts` GitHub Web OAuth + CLI Device Flow, `POST /api/submissions` GitHub auth binding, `GET /api/turing/matchup` + `POST /api/turing/vote`, `GET/POST /api/tea`, `turing` kind support in validation/types, full `node --test` coverage).
5. **Swarm `@arena-ui-v3` (`gemini-helium-high`)**: ONLY `arena/` (`homo.land` `tea`/`vhs` dual theme + fonts + emblem + quote bar + Tea counter + GitHub login & clickable author avatars + `passed/total` + deterministic meme rank tags + T6 «谁更像活人» Blind PK tab + «派你的 Agent 来打擂» one-prompt box + clean `npm run build`).

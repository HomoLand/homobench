---
name: homobench-runner
description: Run, independently regrade, and optionally submit HomoBench benchmarks from Antigravity, Claude Code, Codex, OpenCode, or Pi.
---

# HomoBench runner

Example request: “Use my available Pi model for T5 and T6, regrade, then submit as `<login>` to `https://bench.homo.land`.”

Work from a trusted HomoBench checkout with Python 3.11+ and Git. Use unique filenames under `results/` for each attempt. Substitute actual values for placeholders below. Never inspect credentials or paste tokens into chat.

1. **Discover.** Run `python -m homobench detect --json`, `python -m homobench list`, and `python -m homobench recipes`. Match the requested harness/model to `recommended_recipes`. When benchmarking a solo model, prefer sweeping all of its supported reasoning effort tiers (using `--efforts` or per-effort built-in recipes) so the Pareto chart captures the full effort ladder (`off`/`low`/`medium`/`high`/`xhigh`/`max`). Detection does not prove authentication. Do not install tools, switch paid providers, or run a large paid matrix without approval. If cost/scope or the upload destination is unclear, ask once.
2. **Run.** Use the requested comma-separated IDs, for example:
   ```sh
   python -m homobench run --tracks t5_mini_kv_engine,t6_homo_turing --recipes pi-astra-high --efforts low,medium,high,xhigh,max --out results/attempt.json
   ```
   Default timeout is unlimited (`--timeout 0`) so slow deep-reasoning models finish honestly and report their real wall time; pass `--timeout <seconds>` only if you explicitly want a hard cap. Allow the outer shell enough time. Read `results/attempt.md`; report partial scores and timeouts honestly. `--mock` is for local checks only and cannot be submitted. Never edit answers, tests or scores.
3. **Pack and verify.** Use the requested public author. Regrade executes submitted Python: use an isolated, secret-free runner for untrusted code. Never regrade someone else's bundle on the user's machine.
   ```sh
   python -m homobench pack results/attempt.json --author <login> --out results/attempt.bundle.json
   python -m homobench regrade results/attempt.bundle.json --out results/attempt.verified.json
   ```
   Stop on errors, `tampered`, or any tier other than `diff-verified`. Check the bundle for private data, especially source edits, custom commands and public T6 answers. Do not upload raw run logs.
4. **Publish only when requested.** Use the user's trusted HTTPS HomoBench base URL (official: `https://bench.homo.land`), not an `/api` path. If not signed in, start login and keep the process running. Show the user the GitHub verification URL and temporary user code immediately; let them authorize in their own browser. Never read the auth file. Submit once with the saved endpoint-scoped session.
   ```sh
   python -m homobench login --endpoint https://bench.homo.land
   python -m homobench submit results/attempt.bundle.json --endpoint https://bench.homo.land
   ```
   Report artifact paths, recipe, per-track scores, passed/total, timeout status, wall time, and known costs (unknown ≠ free). Return the submission ID and server tier; `pending` is not verification. Do not blindly retry an ambiguous upload.

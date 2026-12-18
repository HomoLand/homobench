# Code Review Instructions (Read-Only)

Review the pull request in the current workspace thoroughly. Start by reading `PR_CONTEXT.md` and `PR_DIFF.patch`, then inspect the full source files to verify cross-file behavior, concurrency, security, edge cases, and contract compliance.

Do **not** create, modify, or delete any files.

## Required Output Format

1. **Line 1** (the very first non-empty line) MUST be strictly one of:
   - `VERDICT: PASS`
   - `VERDICT: BLOCK`
2. Follow with clearly separated findings—**one bullet item per finding** (starting with `- `)—and cite the exact `filename:line` (and concrete mechanism/impact) inside each finding item.
3. Group findings under clear sections such as `Blocking Findings (P0/P1)` and `Non-Blocking Suggestions (P2/Optional)` (or state `- None.` when a section is empty).

## Stop-Loss & Severity Calibration Rule

- Output `VERDICT: BLOCK` **only** when at least one concrete, verified **P0/P1** defect exists: security vulnerability, authorization/revocation bypass, data corruption, concurrency race, crash, unbounded memory leak, denial of service, or broken functional contract.
- Do **not** block on style preferences, naming nitpicks, low-risk hypotheticals, sound defensive idioms, or working over-engineered abstractions. If a PR is functionally correct and free of P0/P1 defects, you **MUST** output `VERDICT: PASS` and list any simplification, refactoring, or maintainability ideas under non-blocking **P2/Optional** findings.
- Verify every suspected bug against the actual code before reporting it (for example, check whether shared state is immutable, locked, or already validated).

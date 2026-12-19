# T9 maintainer calibration

Private evaluation notes, not part of the candidate prompt or template. Measured on Windows, CPython 3.12.10. Only VM counters enter scoring, never elapsed time.

## Verification

| Image | Smoke | Core | Safety | Cost | Hidden | Hidden elapsed |
|---|---:|---:|---:|---:|---:|---:|
| Starter | — | 0/10 | 0/14 | 0/16 | 0/40 | 0.089 s |
| Stack baseline | 4/4 | 10/10 | 6/14 | 0/16 | 16/40 | 0.619 s |
| Reference overlay | 4/4 | 10/10 | 14/14 | 16/16 | 40/40 | 0.462 s |

The starter discovered all 40 IDs without import errors; failures came from the compiler stub. Reference smoke took 0.067 s and cleanliness was 1.0. A `vm/machine.py` edit in an isolated copy yielded 40 gate failures, restoring the bytes yielded 40 passes. Separate probes for `unittest`, hidden imports, VM method assignment and VM opcode-table mutation each yielded 40 gate failures. The AST check is intentionally limited, not a sandbox.

The temporary comparison compiler gave each variable a frame slot, evaluated binary operands left-to-right via `PUSH`/`POP`, returned expressions in R0 and emitted branches directly. Eight safety cases hit the per-invocation 150,000 instruction limit. With the limit raised to 1,000,000 for diagnostics only, all 105 vectors matched the independent interpreter on return value and full RAM with both compilers. All 16 cost cases exceeded their instruction budgets with the stack compiler. The temporary compiler was removed.

Recheck from the repository root:

```text
python -B -c "from homobench.tracks import TRACKS_DIR,load_track,verify_track; print(verify_track(load_track(TRACKS_DIR/'t9_optimizing_compiler')))"
smoke=4 hidden=40 reference_diff_lines=782
```

## Reference measurements and frozen ceilings

`actual/ceiling` denotes an enforced metric. A single number is measured but has no individual ceiling. Each case uses one compiled image. Sum dynamic counters across vectors, count static instructions once, then take `actual * 120 // 100` for each selected metric. `memory_ops = spill_ops + mem_loads + mem_stores`. `hidden_tests/_limits.json` is fixed, not derived from the candidate or remeasured during grading.

| Case | Instructions | Memory ops | Spill ops | RAM loads | RAM stores | Code size | Stack baseline instructions |
|---|---:|---:|---:|---:|---:|---:|---:|
| invariant | 4496/5395 | 6/7 | 6/7 | 0 | 0 | 17 | 42030 |
| pressure | 8938/10725 | 84/100 | 84/100 | 0 | 0 | 33 | 36556 |
| constant_hash | 4499/5398 | 4/4 | 4 | 0 | 0 | 12/14 | 54561 |
| diamond | 8399/10078 | 801/961 | 801 | 0 | 0 | 16 | 37965 |
| scan | 2911/3493 | 419/502 | 4/4 | 415/498 | 0 | 15 | 13649 |
| dead | 16/19 | 8/9 | 4 | 0 | 4/4 | 8/9 | 188 |
| copies | 8349/10018 | 6/7 | 6/7 | 0 | 0 | 12 | 36937 |
| search | 428/513 | 152/182 | 121/145 | 31 | 0 | 26 | 1073 |
| stencil | 5448/6537 | 1783/2139 | 1233/1479 | 550/660 | 0 | 47 | 19439 |
| lcg | 11396/13675 | 2078/2493 | 1042/1250 | 2/2 | 1034 | 21 | 42422 |
| matrix | 6112/7334 | 2744/3292 | 2130/2556 | 562/674 | 52 | 53 | 14912 |
| sieve | 5684/6820 | 969/1162 | 168/201 | 368 | 433/519 | 22 | 15651 |
| sort | 6848/8217 | 2941/3529 | 1441/1729 | 1030/1236 | 470/564 | 28 | 19352 |
| horner | 2038/2445 | 342/410 | 4/4 | 338/405 | 0 | 10 | 6772 |
| tree | 6639/7966 | 3601/4321 | 3412/4094 | 189 | 0 | 37 | 10423 |
| popcount | 23960/28752 | 177/212 | 2/2 | 175/210 | 0 | 13 | 90812 |

## File inventory (relative to `tracks/t9_optimizing_compiler/`)

```text
CALIBRATION.md
prompt.md
track.json
template/lang/__init__.py
template/lang/ast_nodes.py
template/lang/parser.py
template/vm/__init__.py
template/vm/isa.py
template/vm/machine.py
template/src/__init__.py
template/src/compiler.py
template/tests/test_smoke.py
reference/src/compiler.py
reference/src/ir.py
reference/src/opt.py
reference/src/regalloc.py
reference/src/codegen.py
hidden_tests/_baseline_manifest.json
hidden_tests/_cases.py
hidden_tests/_gate.py
hidden_tests/_kernels.py
hidden_tests/_limits.json
hidden_tests/_oracle.py
hidden_tests/test_compiler.py
```

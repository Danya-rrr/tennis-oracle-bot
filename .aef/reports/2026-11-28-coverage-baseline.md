# T-007 - test coverage baseline (2026-11-28)

Command (profile `commands.coverage`), run in a detached worktree of commit 78a0dea:
`python -m coverage run --source=itfbot -m unittest discover -s tests -b && python -m coverage report -m --sort=cover`
(coverage 7.17.3, Python 3.13.2, Windows). Suite under coverage: 1140 tests, 876 s.

## Result

**Total: 90 % of statements (13 839 statements, 1 405 missed).**

Lowest modules:

| Module | Stmts | Miss | Cover | Note |
|---|---|---|---|---|
| `__main__.py` | 2 | 2 | 0 % | `python -m itfbot` shim; covered by CLI tests through `cli.main` |
| `dq_walkforward.py` | 208 | 135 | 35 % | research command, not in the daily flow |
| `betting.py` | 24 | 11 | 54 % | all 11 misses were the dead `_report_side` (no callers); removed in 81d90c7, live code 100 % |
| `gapresearch.py` | 224 | 92 | 59 % | research command |
| `report.py` | 114 | 36 | 68 % | unified report (Track A / B5) |
| `modelreg.py` | 379 | 78 | 79 % | Track A model registry |
| `walkforward.py` | 301 | 64 | 79 % | Track A walk-forward, not wired into the daily flow |
| `identity_cmds.py` | 163 | 31 | 81 % | identity CLI |
| `preflight.py` | 102 | 19 | 81 % | offline readiness check |
| `b5.py` | 722 | 118 | 84 % | B5 live validation |

Daily-flow modules: `auto.py` 86 %, `integrations/apify.py` 87 %, `util.py` 91 %, `telegram.py` 92 %,
`journals/predictions.py` 94 %, `core/match.py` 95 %, `journals/positions.py` 95 %, `integrations/oddspapi.py` 95 %,
`core/distributions.py` 96 %, `calibration.py` 96 %, `journals/core_log.py` 96 %, `core/state.py` 97 %, `multis.py` 98 %.

Uncovered branches of note in the daily flow: `auto.py` 101-119 (model rebuild / NoCore fallback inside `_auto_run`),
`apify.py` 350-387 (SOL fill pagination and error paths).

## Side finding (not a regression)

The run reported 2 failures, both in `test_tracka_tools.MatchFixedTests` (frozen-component SHA of `itfbot/qstats.py`).
Cause: `core.autocrlf=true` and no `.gitattributes`; the main working tree has `qstats.py` with LF (as pinned), a fresh
checkout gets CRLF and a different SHA. Any new clone/worktree on Windows fails these two tests. Option for the owner:
add `.gitattributes` with `* text=auto eol=lf` (or at least for the SHA-pinned files). Not changed here: it alters
checkout behaviour of every file.

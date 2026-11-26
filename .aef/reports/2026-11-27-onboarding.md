# Task report - T-000 - Connect project to AEF (onboarding)

- Project: itf_bot_v064
- Date: 2026-11-27
- Status: done
- Branch / commits: `aef/T-000-onboarding` / see `git log`

## Result
AEF layer created in `.aef/`: verified project profile, architecture map, session context (41 lines),
9 follow-up tasks and this report. Project audited by aef-architect (structure, data flow, dependency
graph, risks) and aef-qa-engineer (full test run, isolation check, coverage shape). No production code changed.

## Acceptance criteria
| Criterion | Result | Evidence |
|---|---|---|
| Profile has real commands | met | `.aef/project-profile.yaml`; test command verified by a full run |
| Context file <= 60 lines | met | 41 lines |
| State files exist | met | `.aef/state/tasks.json` (T-000..T-009), `progress.md` |
| Report written | met | this file |
| Committed locally | met | branch `aef/T-000-onboarding`, not pushed |

## Agents
| Agent | Status | Key output |
|---|---|---|
| aef-architect | completed | module map, import graph (no cycles at module level; package-level mutual deps), daily/build data flow, 11 ranked risks, 5 riskiest files |
| aef-qa-engineer | completed | suite 1095 OK / 2 skipped / 301 s; state files byte/mtime-identical before and after; gap list |
| aef-researcher | not used | stdlib-only project, no third-party dependencies to check |
| aef-code-reviewer | not used | deferred to T-006 (review of the 5 riskiest files) |

## Changes
- Files created: `.aef/` (profile, architecture, context, state, knowledge, decisions README, report)
- Files modified: `CLAUDE.md` (appended `@.aef/project-context.md` import, by init-project.ps1)
- Dependencies added: none

## Validation
| Check | Command | Result |
|---|---|---|
| Tests | `python -m unittest discover -s tests -b` | pass (1095 run, 0 fail, 2 expected skips, 300.7 s, Python 3.13.2) |
| Isolation | git status + size/mtime snapshot of root and data/ before/after | identical |
| Lint | - | not configured (ruff/pyflakes not installed) |
| Review | aef-code-reviewer | not run (T-006) |

## Findings (top)
1. **major, verified by orchestrator** - `journals/predictions.py:49-69` `same_player`: tokens < 3 letters are
   dropped and only `ł` is folded. `"Li Y."`/`"Yu Li"`, `"Ng K."`/`"Kristie Ng"`, `"Sørensen L."`/`"Louise Sorensen"`,
   `"Đurić A."`/`"Andjela Djuric"` return False. Affected rows never get a result or are duplicated, biasing
   `pred-review` and calibration checks. -> T-001
2. **medium, verified** - `integrations/apify.py:569` `_apify_run` (used by `auto`) has no `maxTotalChargeUsd`;
   cost bounded only by `--max-results` 400. `fill`/`backfill` do have caps and `--yes`. -> T-002
3. **medium** - journals rewrite the whole file without a per-file lock; only cron runs share `flock`. -> T-003
4. **medium** - `predictions._save` uses fixed `COLS` + `extrasaction="ignore"`: a schema change silently drops columns. -> T-004
5. **medium** - `auto.py:28` forwards exception text to Telegram; `_apify_run` error body is not masked. -> T-005
6. **major (design)** - production `build`/`load_model` depend on Track A `expguard` (fail-closed). By design; availability risk, no task.
7. **minor** - package-level mutual dependencies core<->model, core<->integrations (CLAUDE.md claims strictly downward);
   large modules (b5 946, oddspapi 869, expguard 832 LOC; `cli.main` 294 lines); `_ll` duplicated x5; 4+ name
   normalisers; silent `except OSError: pass` in oddspapi.py; dead `asof.py`; CLAUDE.md Structure misses ~25 modules (-> T-009).

Test gaps (QA): no DST/Europe/Warsaw tests (T-008), no concurrent journal writers (T-003), no golden-text Telegram tests,
no old-schema predictions/positions load test, Python 3.8 only syntax-checked, coverage never measured (T-007).

## Issues
- Critical: 0 / Major: 2 (1 bug -> T-001, 1 design coupling - accepted by design) / Minor+medium: see above.

## Knowledge
- Decisions: none recorded (observed decisions are in `.aef/architecture.md`).
- Lessons: none yet.

## Not verified
- `python -m pytest tests -q` (pytest installed locally only; not run).
- Actual line coverage (coverage not run; gap list by inspection).
- Which two tests skipped (assumed the two documented ones; `-b` hides names).
- Frequency of short/diacritic surnames in real data and real impact on `fill_results`.
- Whether Apify run-sync accepts `maxTotalChargeUsd` and actor pricing.
- VPS crontab contents (whether `recheck` runs hourly) - not inspected.
- Runtime behaviour on Python 3.8.

## Next steps
1. T-001 same_player bugfix with regression tests (`/aef-bugfix`).
2. T-002 needs the owner's cap value for Apify in `auto`.
3. T-006 independent review of the 5 riskiest files.

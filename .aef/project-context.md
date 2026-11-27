<!-- Loaded into every Claude Code session via CLAUDE.md. Keep it under 60 lines. -->
# itf_bot_v064 - project context (AEF)

## What it is
Personal stdlib-only Python bot: models women's ITF "under games total" (and handicap/1st set), compares with
Polish bookmaker odds after tax, posts daily predictions to Telegram, journals them and reconciles with results.
Never places bets. Cron twice a day on Ubuntu 24.04 VPS (Python 3.8+); local dev Windows, Python 3.13.
Main project rules live in CLAUDE.md above; this file adds only verified AEF facts.

## How to work here
- Install: nothing (stdlib only; do not add dependencies).
- Test (verified 2026-11-27, 1095 OK, 2 expected skips, ~5 min): `python -m unittest discover -s tests -b`
- One file: `python -m unittest discover -s tests -p test_<name>.py -b`
- Lint/typecheck: none configured.
- Never in checks: `auto`, `download`, `fill/backfill --yes`, `recheck`, `--oddspapi`, `--telegram` (network/paid).
- `build` rewrites model.json/dq.json (state) - run only when the task needs it.

## Module map (more in .aef/architecture.md)
- cli.py (dispatcher, ~95 cmds) -> auto.py (daily run) -> core_cmds.py (card/core/core_scan) -> core/match.py
- model.py (build, load_model globals) <- data.py, ratings.py, dominance.py, core/{state,scoring,distributions}
- integrations/{apify,oddspapi,telegram,flashscore}; journals/{core_log,positions,predictions}
- calibration.py: output layer only. Track A (expguard, modelreg, tracka, qstats, k4*, ledger, anchor...) is
  wired fail-closed into build/load_model.
- No module-level import cycles, but core<->model and core<->integrations are mutually dependent at package level.

## Conventions
- Functions, `<name>_cmd(a)` commands; relative imports; mutable state via the module (`model._CORE_RAW`).
- Writes to state go through `util.atomic_write` / guarded writers; `test_write_paths.py` enumerates every
  write site via AST - a new write site makes it fail until reviewed.
- Chronological validation only; never tune on the evaluation segment.

## Gotchas
- Name folding: letters NFKD does not decompose (ø đ æ ß ł) are transliterated via `util._LATIN` in
  `predictions._toks` (T-001) and `matchid._fold` (T-010); `matchgate.schedule_key` keeps the old lossy
  `matchid._fold_key` on purpose (its hash is stored in match_xref.jsonl). `util._FOLD`/`norm_name` (identity) and
  `auto._tkey` still drop æ/œ/þ and ø respectively.
- Journals: read-modify-write without per-file lock; only cron is serialised by flock.
- `auto`'s Apify run-sync carries `maxTotalChargeUsd` = (start + match × max-results) × 1.10 (T-002, `apify_cap`).
- Tests are isolated by `tests/helpers.py`; `test_cli.NoSideEffectsInRepo` fails if a test leaves state in root.
- Full suite is slow (5-12 min): run per-file during work, full suite before done.

## AEF
Profile: `.aef/project-profile.yaml`. State: `.aef/state/`. Decisions: `.aef/decisions/`.
Architecture: `.aef/architecture.md`. Onboarding report: `.aef/reports/2026-11-27-onboarding.md`.

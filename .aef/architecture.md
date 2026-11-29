# itf_bot_v064 - architecture

_Superseded on 2026-11-29 by `docs/knowledge/` (start at `INDEX.md`). Kept as the 2026-11-27 audit snapshot._

_Last updated: 2026-11-27. Filled by /aef-new-project (aef-architect audit, spot-checked by the orchestrator)._

## Overview
Stdlib-only Python package `itfbot/` (~62 modules, ~18k LOC; ~36k incl. tools/tests) behind a single CLI
(`itf_bot.py` -> `itfbot/cli.py`, ~95 subcommands). Production path: daily `auto` run under cron
(08:00 with results, 20:00 `--no-results --days tomorrow`, `flock /tmp/itf.lock`, CRON_TZ=Europe/Warsaw;
`tools/vps_bot.sh`). A parallel "Track A" (контур A) experiment is wired into the same package fail-closed.

## Modules
| Module | Responsibility | Depends on (internal) |
|---|---|---|
| config | constants, paths; `HERE` = parent of package | - |
| util | file locks (fcntl/msvcrt), atomic writes, names, dates | config |
| betting | tax, Kelly | config |
| data | Sackmann download, `load_matches` | config, [expguard, identity, util] |
| ratings | Elo, Totals, `walk` | config |
| dominance | dominance model | util |
| model | `build` -> model.json + dq.json; `load_model` sets module globals (`_CORE_RAW`, `_DQ_RAW`, `_DEB`) | core.state/distributions, data, dataquality, dominance, ratings, [expguard, k4match] |
| core/state, scoring, distributions | PSR player state, 10-category score, game distributions | config, util |
| core/match | `core_ctx`, `core_match`, `core_print` - centre of every prediction | **model, integrations.flashscore, players**, [identity, dataquality] |
| integrations/apify | Apify actors, `fill_cmd`, `backfill_cmd` | core.match, data, model, flashscore |
| integrations/oddspapi | quota accounting (reserve/finish under lock), quotes, `recheck_cmd` | core.*, telegram, clv, matchgate, matchid, scope |
| integrations/telegram | send + message formatting (uses calibration as display filter) | calibration, core.match |
| integrations/flashscore | import results JSON -> data/*.csv | model, data |
| journals/core_log, positions, predictions | the three CSV journals and review commands | core.*, data, util, calibration, [telegram] |
| calibration | isotonic P(under) correction, output layer only | [config, dominance] |
| core_cmds | `card`, `core`, `core_scan_cmd` (selection, paid quotes, 3 journal writes, Telegram) | books, calibration, core.*, oddspapi, telegram, journals |
| auto | daily orchestration | core_cmds, integrations, journals.predictions, model |
| analysis, books | `analyze` verdict, manual multi-book quotes | core, core_cmds, dataquality |
| Track A: expguard, provenance, k4, k4match, qstats, modelreg, tracka, quality, offline, anchor, ledger | experiment guard, model registry, hash-chained ledgers, stats | expguard -> anchor, k4, ledger, provenance |
| Earlier stages: b5, competition, paper, fairprice, risk, clv, oddsbook, oddshist, matchid, matchgate, scope | B5 validation, competition mode, odds book | various |
| Data quality / identity: dataquality, dataaudit, backfill_guard, recovery, identity(_cmds), walkforward, dq_walkforward, gapresearch, report, preflight | audits, identity registry, research cmds | data, expguard, identity |
| cli | argparse + dispatch dict | ~35 modules |

Dependency check (import graph, Tarjan SCC): **no module-level cycles**. At package level the layering is
**not strictly downward**: core/match -> model and model -> core.*; core/match -> integrations.flashscore
and integrations -> core.match; data/model -> expguard (Track A).

## Data flow
**Daily `auto`** (`auto.py:18`):
1. Results: Apify `tagadanar~tennis-live-scores` run-sync -> `data/fs_raw_<stamp>.json` -> `import_flashscore_cmd` -> data/*.csv.
2. If new matches: `build_or_skip` -> `build` (freeze check -> `load_matches` -> `ratings.walk` -> model.json + dq.json).
3. Yesterday review: `predictions.fill_results` (fuzzy names, +-3 days) -> `fill_close` (odds_history.csv) -> `review_text` -> Telegram.
4. Schedule: Apify or OddsPapi `/fixtures` -> `schedule.json`.
5. Optional fill: Apify SOL actor with `maxTotalChargeUsd` -> append odds_history.csv -> rebuild.
6. Scoring: `core_scan_cmd` -> `core_match` per match -> (selected + `--oddspapi`) quotes -> `core_match` again.
7. Writes: core_log.csv, core_runs.csv, predictions.csv (u = calibrated, m = raw, k = need), Telegram.

**Build:** `download` (GitHub Sackmann) / `import-flashscore` / `backfill` / `fill` / `data-import` -> data/*.csv
-> `load_matches` -> `walk` -> `core_finish` + `build_dq_block` -> model.json, dq.json.
Track A builds versioned models into `models/` (`model-build`), never touching model.json.

**External endpoints:** api.apify.com/v2, api.oddspapi.io/v4, api.telegram.org, raw.githubusercontent.com/JeffSackmann, user-supplied TSA URL (`ledger-anchor --tsa`, SHA-256 only).

## Key decisions observed
- stdlib only, Python 3.8+ (no deps on VPS). Verified: no third-party imports; `test_cli` checks 3.8 syntax and absence of foreign packages.
- Functions over classes; commands `<name>_cmd(a)`. Exceptions: collector classes (Elo, Totals, CoreCollector).
- Mutable module state accessed through the module (`model._CORE_RAW`, `oddspapi.OP_MONTH_CAP`, `anchor._SENDER`).
- Calibration is an output layer only (confirmed: core.match, analysis, tracka, b5 never call it).
- Track A is fail-closed: inconsistent freeze/registry/anchor state stops `load_model`/`build` (and thus `auto`).
- OddsPapi spend: reserve-then-finish under file lock, `/v4/account` as truth, monthly cap 240, daily and per-run caps, no retries on 429/timeouts.
- Paid Apify `fill`/`backfill` need `--yes` and set `maxTotalChargeUsd`.

## Known risks and technical debt
1. **[major, verified]** `predictions.same_player`/`_toks` (`journals/predictions.py:49-69`) drops tokens < 3 letters and folds only `ł`:
   `"Li Y."`/`"Yu Li"`, `"Ng K."`/`"Kristie Ng"`, `"Sørensen L."`/`"Louise Sorensen"`, `"Đurić A."`/`"Andjela Djuric"` -> no match.
   Such rows never get results or get duplicated -> biased pred-review/calibration. Several diverging normalisers exist (`util.norm_name`, `matchid._fold`, `b5.norm_fx_name`).
2. **[major]** Production availability coupled to Track A (`data.py`, `model.py` -> `expguard`, 832 LOC). Reported to Telegram, not silent.
3. **[resolved, T-003]** `util.journal_lock` (<journal>.lock, re-entrant) wraps every journal read-modify-write. Before: journals did whole-file read-modify-write without their own lock; only cron jobs share `flock`. Manual `core`/`card`/`pos`/`pred-review` and the weekly `tar` are unserialised.
4. **[resolved, T-004; Excel part open]** `_save` now keeps unknown columns. Before: `predictions._save` wrote fixed `COLS` with `extrasaction="ignore"`: schema change silently drops columns. Excel holding the file breaks `os.replace` on Windows.
5. **[resolved, T-002]** `auto`'s `_apify_run` (`integrations/apify.py`) now sends `maxTotalChargeUsd` = `apify_cap(--max-results)`
   ($1.77 at 400). A cap or `maxResults` hit still imports a partial list silently (pre-existing, not addressed).
6. **[resolved, T-005]** `util.redact` in `tg_send` and Apify error paths. Before: error text of any exception is sent to Telegram (`auto.py:28`); `_apify_run` does not mask its HTTP error body; OddsPapi key travels in the query string (masked in known paths).
7. **[minor]** Large modules/functions: b5.py 946, oddspapi.py 869, expguard.py 832; `cli.main` 294 lines, `backtest_core_cmd` 211, `core_scan_cmd` 149.
8. **[mostly resolved, 92b5653; model.json/dq.json pair open]** Silent `except OSError: pass` in oddspapi.py (118, 489, 798); non-atomic writes of schedule.json and caches; model.json and dq.json not replaced as a pair.
9. **[minor]** Duplicates: `_ll` log-loss x5; 4+ name normalisers. Dead: `asof.py` (no importers); `apify_meta.py` tools/tests only.
10. **[info]** CLAUDE.md Structure omits ~25 modules.

## Riskiest files (review first)
`itfbot/journals/predictions.py`, `itfbot/integrations/oddspapi.py`, `itfbot/core_cmds.py`, `itfbot/core/match.py`, `itfbot/integrations/apify.py`.

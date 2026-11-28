# T-006 - independent review of the 5 riskiest files (2026-11-28)

Reviewer: aef-code-reviewer (fresh context), HEAD of `aef/T-012-io-hardening` (81d90c7).
Files: `journals/predictions.py`, `integrations/oddspapi.py`, `core_cmds.py`, `core/match.py`, `integrations/apify.py`.

## Verified correct

- Money arithmetic in `core/match.py` and `calibration.need`: effective odds, EV with push refund, break-even, min odds,
  Kelly fraction, 2 280 zł stake cap.
- Orientation: OddsPapi `odds12` swap, fav/dog mapping, `_fav_won`.
- OddsPapi quota accounting: conservative, no under-counting path found.
- Python 3.8 compatibility of the five files.

## Findings and status

| # | Sev. | Finding | Status |
|---|---|---|---|
| 1 | major | `_apify_run` lets a response timeout/reset/IncompleteRead/bad JSON escape; `auto` skips its fallbacks and fails | fixed ff55998 |
| 2 | major | `fill_results` gives one played match to several journal rows (postponed match counted twice) | fixed ff55998 (each base match goes to one row, nearest date) |
| 3 | major | `_apify_call` retries the POST that starts a paid run on 5xx/timeouts (duplicate paid runs) | fixed ff55998 |
| 4 | minor | `sol_fill` marks players fresh after a failed run | fixed 4f7a079 |
| 5 | minor | `_cp_import` drops rematches within 10 days as duplicates | **open** - changes what enters the database; owner decision |
| 6 | minor | recovery hint `backfill --run` printed for SOL runs | fixed 4f7a079 |
| 7 | minor | `card --oddspapi` makes a paid request when the match cannot be matched | fixed 4f7a079 |
| 8 | minor | `IncompleteRead` / `_op_log` OSError after a paid OddsPapi request escape as non-`OddsApiError` | **open** |
| 9 | minor | `recheck` marks a candidate checked when the request failed | **open** - existing test `test_api_failure_marks_checked_without_crash` requires this; owner decision |
| 10 | minor | empty fixtures list cached for 3 h | fixed 4f7a079 |
| 11 | minor | `card --date ...T23:30:00` uses the UTC day | fixed 4f7a079 |
| 12 | minor | `same_player('Anna Kowalska', 'Anna Kalinina')` is True (shared first name) | **open** - name matching heuristics, needs data check |
| 13 | info | `merge_dups` quadratic (~3 s/run at 9k rows), runs under the journal lock | **open** |

Unverified hypotheses (not acted on): `_cp_items` paging with `clean=true` may stop early; `fill_close` compares a
possibly-UTC `odds_history.start` date with the Warsaw `match_day`; `_op_book_full` direction with guessed outcome ids.
Not changed: the fill_results window still accepts a rematch up to 3 days before the row's day (Sackmann rows carry the
tournament week date, so a tighter window would lose real results).

## Review of the reliability stack itself (T-003/T-004/T-005/T-008)

Verdict APPROVE_WITH_NITS; three minors fixed in ecff83a: lock no longer held across Telegram in `pred_review_cmd` and
`core_scan` tolerates `LockTimeout`; redact before truncate; malformed fixture start time skipped.

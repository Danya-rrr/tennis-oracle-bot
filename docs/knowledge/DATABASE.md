# Сховище

СУБД і міграцій немає: файли в корені проєкту й `data/`. Це стан, а не код (не в git).

| Файл | Пише | Читає | Ключ / формат |
|---|---|---|---|
| `data/wta_matches*.csv` | `download`, `data-import` | `load_matches` | колонки Sackmann |
| `data/wta_matches_fs_*.csv` | імпорт Flashscore | `load_matches` | `tourney_date, tourney_name, tourney_level, surface, winner_name, loser_name, score, best_of, winner_rank, loser_rank, round, match_id` |
| `data/.fs_seen`, `.cp_seen`, `.sol_players.json` | імпорти, `fill` | вони ж | уже імпортовані ID; гравчиня → дата |
| `data/fs_raw_*`, `sol_raw_*`, `sol_fs_*.json` | Apify | імпорт | сирі відповіді (платні, зберігати) |
| `model.json` | `build` | `load_model` | `elo, totals, pt, deb, core` (`deb` не читається) |
| `dq.json` | `build` | `dataquality` | `version, cov, hist, db_end` |
| `schedule.json` | `auto` | `core`, `fill` | список матчів у форматі Apify |
| `predictions.csv` | [predictions.py](../../itfbot/journals/predictions.py) | `pred-review`, `calib_fit` | матч = (`match_day`, пара, нечітко); `u*` з поправкою, `m*` сира, `k*` «ставити від»; незнайомі колонки зберігаються |
| `core_log.csv` | [core_log.py](../../itfbot/journals/core_log.py) | `core-review` | рядок на матч **за кожен запуск**; рух кефа за (`match_day, fav, dog`) |
| `core_runs.csv` | `core_scan` | людина | `run_ts, found, analyzed, selected` |
| `positions.csv` | [positions.py](../../itfbot/journals/positions.py) | `pos-review` | `id`; реальні ставки |
| `odds_history.csv` | `fill` | `fill_close`, `odds_backtest` | унікальність (`match_id, book, line`) |
| `odds_oddspapi.csv` | OddsPapi | `odds-import` | спостереження кефів |
| `oddspapi_usage.json` + `oddspapi_usage.lock` | квота | квота | місяць/день, `pending`, `sync` |
| `oddspapi_markets.json`, `oddspapi_fixtures.json`, `oddspapi_watch.json` | OddsPapi | `recheck`, відбір | кеші |
| `*.jsonl` (`imports_log`, `b5_log`, `competition_log`, `odds_book`, `identity_log`, `match_xref`, `model_registry`, `b5a_log`, `anchors`, `data_provenance`) | відповідні модулі | вони ж | лише дописування; ланцюг SHA-256 ([ledger.py](../../itfbot/ledger.py)); не редагувати вручну |

## Цілісність
- Перезапис: тимчасовий файл + `os.replace`; нові CSV бази — `.part` без перезапису наявних.
- Три журнали CSV переписуються під `<журнал>.lock`.
- `model.json` і `dq.json` замінюються не як одна пара [факт].
- Відкритий в Excel файл на Windows не дає його замінити.
- Резервна копія — вручну (архів теки або [make_vps_bundle.py](../../tools/make_vps_bundle.py)); автоматичної немає.

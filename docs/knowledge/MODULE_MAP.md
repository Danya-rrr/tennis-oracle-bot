# Карта модулів

Тести лежать у `tests/test_<тема>.py`.

## Основа і щоденний шлях
| Модуль | Відповідальність | Тести |
|---|---|---|
| [config.py](../../itfbot/config.py) | шляхи, константи, пороги, тексти прапорців | — |
| [util.py](../../itfbot/util.py) | блокування, атомарний запис, імена, дати, маскування секретів | test_betting_util, test_journal_locks |
| [betting.py](../../itfbot/betting.py) | податок, ефективний кеф, Келлі | test_betting_util |
| [cli.py](../../itfbot/cli.py) | argparse і диспетчер | test_cli, test_commands |
| [auto.py](../../itfbot/auto.py) | щоденний запуск | test_core_cmds, test_day_boundaries |
| [core_cmds.py](../../itfbot/core_cmds.py) | `card`, `core`, відбір по розкладу | test_core_cmds |
| [data.py](../../itfbot/data.py) | Sackmann, розбір рахунку, читання матчів | test_data, test_leakage |
| [ratings.py](../../itfbot/ratings.py) | Elo, Totals, прохід `walk` | test_ratings |
| [model.py](../../itfbot/model.py) | `build`, `load_model` | test_model_core, test_freeze |
| [dominance.py](../../itfbot/dominance.py) | модель частки геймів, розподіл по рахунку | test_score_math |
| [core/state.py](../../itfbot/core/state.py) | PSR, профілі, ознаки пари | test_core_state |
| [core/scoring.py](../../itfbot/core/scoring.py) | оцінка 0–100 | test_core_state |
| [core/distributions.py](../../itfbot/core/distributions.py) | навчання і розподіли тоталів, фор, ліній | test_core_dist |
| [core/match.py](../../itfbot/core/match.py) | `core_match`, картка, пошук гравчинь | test_model_core, test_more_paths |
| [core/markets.py](../../itfbot/core/markets.py) | повний розклад ринків (сети, рахунки сетів, фори, інд. тотали) з розподілів; розділ картки | test_markets |
| [players.py](../../itfbot/players.py) | псевдоніми, пошук | test_commands |
| [basic_cmds.py](../../itfbot/basic_cmds.py) | `find` | test_commands |
| [calibration.py](../../itfbot/calibration.py) | поправка P(менше), «ставити від», лайв | test_core_cmds |
| [multis.py](../../itfbot/multis.py) | експреси з 2 матчів | test_multis |
| [books.py](../../itfbot/books.py) | кефи кількох контор вручну | test_books |
| [analysis.py](../../itfbot/analysis.py) | висновок `analyze` | test_analysis |
| [risk.py](../../itfbot/risk.py) | ліміти ставки | test_risk |

## Джерела й журнали
| Модуль | Відповідальність |
|---|---|
| [integrations/apify.py](../../itfbot/integrations/apify.py) | результати й розклад, `fill`, `backfill` |
| [integrations/oddspapi.py](../../itfbot/integrations/oddspapi.py) | квота, кефи, `recheck` |
| [integrations/cito.py](../../itfbot/integrations/cito.py) | результати ITF Women з Cito API (безкоштовний ключ), `cito`, щоденний крок `auto` |
| [integrations/flashscore.py](../../itfbot/integrations/flashscore.py) | імпорт результатів у `data/`, скорочені імена |
| [integrations/telegram.py](../../itfbot/integrations/telegram.py) | надсилання й тексти повідомлень |
| [journals/predictions.py](../../itfbot/journals/predictions.py) | `predictions.csv`, факт, `pred-review` |
| [journals/core_log.py](../../itfbot/journals/core_log.py) | `core_log.csv`, `core-review` |
| [journals/positions.py](../../itfbot/journals/positions.py) | реальні ставки |

## Ідентичність, кефи, якість даних
| Модуль | Відповідальність |
|---|---|
| [matchid.py](../../itfbot/matchid.py) | `match_uid`, відповідності зовнішніх ID |
| [matchgate.py](../../itfbot/matchgate.py) | допуск матчу перед запитом кефів |
| [scope.py](../../itfbot/scope.py) | основна сітка / кваліфікація / невідомо |
| [clv.py](../../itfbot/clv.py) | де-віг, CLV |
| [oddsbook.py](../../itfbot/oddsbook.py) | книга кефів |
| [oddshist.py](../../itfbot/oddshist.py) | кефи закриття з OddsPapi |
| [fairprice.py](../../itfbot/fairprice.py) | ціна Pinnacle |
| [apify_meta.py](../../itfbot/apify_meta.py) | метадані збережених запусків Apify (лише тести) |
| [dataquality.py](../../itfbot/dataquality.py) | покриття бази, `dq.json` |
| [dataaudit.py](../../itfbot/dataaudit.py) | аудит бази, знімки, відкат, імпорт |
| [backfill_guard.py](../../itfbot/backfill_guard.py) | захист поповнення, походження |
| [identity.py](../../itfbot/identity.py) | реєстр ідентичностей гравчинь |
| [identity_cmds.py](../../itfbot/identity_cmds.py) | команди `identity-*` |
| [recovery.py](../../itfbot/recovery.py) | дослідження повноти ITF |

## Дослідження
| Модуль | Відповідальність |
|---|---|
| [backtest_core.py](../../itfbot/backtest_core.py) | перевірка гіпотези на історії |
| [backtests.py](../../itfbot/backtests.py) | старі walk-forward і симуляції |
| [walkforward.py](../../itfbot/walkforward.py) | walk-forward Core Engine |
| [dq_walkforward.py](../../itfbot/dq_walkforward.py) | walk-forward фільтрів якості |
| [gapresearch.py](../../itfbot/gapresearch.py) | вплив неповної історії |
| [report.py](../../itfbot/report.py) | єдиний звіт |
| [preflight.py](../../itfbot/preflight.py) | готовність без мережі |
| [asof.py](../../itfbot/asof.py) | захист від витоку майбутнього (не підключено; рішення: лишити) |

## Експерименти
| Модуль | Відповідальність |
|---|---|
| [expguard.py](../../itfbot/expguard.py) | захист входів і стану контуру A (**у щоденному шляху**) |
| [anchor.py](../../itfbot/anchor.py) | зовнішній якір хешів |
| [ledger.py](../../itfbot/ledger.py) | журнал із ланцюгом SHA-256 |
| [provenance.py](../../itfbot/provenance.py) | маніфести й відбитки |
| [k4.py](../../itfbot/k4.py) | примітиви зіставлення факту |
| [k4match.py](../../itfbot/k4match.py) | зіставник фактів, відсічка |
| [modelreg.py](../../itfbot/modelreg.py) | реєстр і заморожування моделі |
| [tracka.py](../../itfbot/tracka.py) | прогнози і факти контуру A |
| [offline.py](../../itfbot/offline.py) | офлайн-порівняння моделей |
| [qstats.py](../../itfbot/qstats.py) | статистика (SHA зафіксовано) |
| [quality.py](../../itfbot/quality.py) | правила рішень (SHA зафіксовано) |
| [b5.py](../../itfbot/b5.py) | проспективна перевірка B5 |
| [competition.py](../../itfbot/competition.py) | Competition Mode |
| [paper.py](../../itfbot/paper.py) | Paper Trading |

## tools/
Робочі: [make_vps_bundle.py](../../tools/make_vps_bundle.py), [vps_bot.sh](../../tools/vps_bot.sh), [calib_fit.py](../../tools/calib_fit.py),
[odds_backtest.py](../../tools/odds_backtest.py), [kb_check.py](../../tools/kb_check.py), [feature_research.py](../../tools/feature_research.py) (бектест нових ознак, T-025), [collapse_research.py](../../tools/collapse_research.py) (H-COLLAPSE, T-030), [hcal_research.py](../../tools/hcal_research.py) (H-CAL, T-030), [eval_his_bets.py](../../tools/eval_his_bets.py) (реальні ставки гравця проти зрізу моделі до дня матчу, T-030). Решта — разові проби й інструменти контуру A.
`coverage_sim.py` не змінювати (SHA в протоколі).

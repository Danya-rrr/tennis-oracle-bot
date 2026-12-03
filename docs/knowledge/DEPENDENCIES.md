# Залежності

Сторонніх пакетів **немає** (перевіряє `test_cli`). Python 3.8+ (VPS), 3.13 локально. Зовнішні сервіси — [INTEGRATIONS](INTEGRATIONS.md).

## Конфігурація → компонент
| Константи [config.py](../../itfbot/config.py) | Хто використовує |
|---|---|
| `CORE_MIN_*`, `CAT_W`, `FAV_MIN_N`, `STALE_DAYS`, `DEAD_DAYS` | core/match, core/scoring |
| `G_*`, `HIST_N`, `CB_*` | core/state, core/distributions |
| `DEFAULT_TAX`, `WIN_TAX*`, `MAX_*`, `DAY_CAP_PCT` | betting, core/match, calibration, journals/positions |
| `DECISION_BOOK`, `FAIR_PRICE_BOOK` | integrations/oddspapi, clv, oddsbook, paper |
| `APIFY_*`, `FILL_MIN_SHARE` | auto, integrations/apify |
| шляхи (`DATA_DIR`, `MODEL_FILE`, `CORE_LOG`…) | усі; тести їх переспрямовують |

`build`: робочі значення `--tendency-k 64 --shift-scale 0.75` задає CLI; у самої функції інші умовчання.

## Тест → компонент
Відповідність — у [MODULE_MAP](MODULE_MAP.md). Контур A: `test_expguard`, `test_modelreg`, `test_tracka*`, `test_k4`, `test_qstats`,
`test_quality`, `test_provenance`, `test_anchor`, `test_freeze`, `test_until`, `test_offline`, `test_coverage_sim`.

## Імпорти модулів (генерується з коду)
`python tools/kb_check.py --write`

<!-- imports:begin -->
| Модуль | Прямі імпорти | Відкладені (всередині функцій) |
|---|---|---|
| analysis | config, core.distributions, core.match, core.state, core_cmds, journals.core_log, util | books, dataquality |
| anchor | config, ledger | — |
| apify_meta | config, ledger, matchid, scope | — |
| asof | — | — |
| auto | config, core.state, core_cmds, integrations.apify, integrations.cito, integrations.flashscore, integrations.telegram, journals.predictions, model, util | integrations.oddspapi |
| b5 | analysis, clv, config, core.match, core.state, data, integrations.oddspapi, ledger, scope, util | expguard, oddshist |
| backfill_guard | config, data, ledger, util | — |
| backtest_core | config, core.distributions, core.scoring, core.state, data, ratings, util | — |
| backtests | config, data, ratings, util | — |
| basic_cmds | model | — |
| betting | config | — |
| books | config, core.distributions | — |
| calibration | — | config, dominance |
| cli | analysis, anchor, auto, b5, backtest_core, backtests, basic_cmds, competition, config, core_cmds, data, dataaudit, dataquality, dq_walkforward, gapresearch, identity_cmds, integrations.apify, integrations.cito, integrations.flashscore, integrations.oddspapi, integrations.telegram, journals.core_log, journals.positions, journals.predictions, model, oddsbook, oddshist, paper, players, preflight, recovery, report, walkforward | expguard, modelreg, offline, quality, tracka |
| clv | config | ledger |
| competition | analysis, anchor, betting, clv, config, data, journals.positions, ledger, risk, scope, util | — |
| config | — | — |
| core.distributions | config, core.scoring, core.state, util | — |
| core.markets | config | — |
| core.match | config, core.distributions, core.markets, core.scoring, core.state, integrations.flashscore, model, players | dataquality, identity, ratings |
| core.scoring | config, core.state | — |
| core.state | config, util | — |
| core_cmds | books, calibration, config, core.match, core.scoring, core.state, integrations.oddspapi, integrations.telegram, journals.core_log, journals.positions, journals.predictions, matchgate, multis, util | — |
| data | config | expguard, identity, util |
| dataaudit | config, data, util | backfill_guard, expguard, identity |
| dataquality | — | config, expguard |
| dominance | util | — |
| dq_walkforward | data, dataquality, walkforward | expguard |
| expguard | anchor, config, k4, ledger, provenance, util | — |
| fairprice | clv, config, risk | — |
| gapresearch | util, walkforward | data, expguard |
| identity | config, ledger, util | expguard |
| identity_cmds | data, identity | expguard |
| integrations.apify | config, core.match, core.state, data, integrations.flashscore, model, util | expguard |
| integrations.cito | config, integrations.flashscore, util | model |
| integrations.flashscore | config, data, model, util | expguard |
| integrations.oddspapi | clv, config, core.distributions, core.match, core.state, integrations.telegram, matchgate, matchid, scope, util | — |
| integrations.telegram | calibration, config, core.markets, core.match, core.state, multis, util | — |
| journals.core_log | config, core.distributions, core.match, core.state, data, journals.positions, util | — |
| journals.positions | betting, config, core.distributions, core.match, core.scoring, core.state, data, util | — |
| journals.predictions | calibration, config, core.match, core.state, data, util | integrations.telegram |
| k4 | util | — |
| k4match | k4, util | data, identity, provenance |
| ledger | — | — |
| matchgate | matchid, scope | — |
| matchid | config, ledger, scope, util | — |
| model | config, core.distributions, core.state, data, dataquality, dominance, ratings, util | expguard, k4match |
| modelreg | config, expguard, ledger, provenance | k4match, model, util |
| multis | calibration, config | — |
| oddsbook | clv, competition, config, util | journals.positions, risk |
| oddshist | clv, competition, config, oddsbook | integrations.oddspapi |
| offline | expguard, k4, modelreg, provenance, qstats | core.match, k4match, model, tracka |
| paper | clv, competition, config, core_cmds, fairprice, oddsbook | — |
| players | config, model | expguard |
| preflight | competition, config, data | expguard, integrations.oddspapi, integrations.telegram |
| provenance | config, ledger | — |
| qstats | — | — |
| quality | config, expguard, provenance, qstats | anchor, model, tracka |
| ratings | config | — |
| recovery | config, dataaudit, util | identity |
| report | competition, config, dataaudit, oddsbook, risk, walkforward | data, dataquality, expguard |
| risk | — | — |
| scope | — | — |
| tracka | b5, config, core.match, core.state, expguard, modelreg, provenance, qstats, util | analysis, integrations.oddspapi, k4match, ledger, model, oddshist |
| util | config | — |
| walkforward | analysis, config, core.distributions, data, ratings | expguard |
<!-- imports:end -->

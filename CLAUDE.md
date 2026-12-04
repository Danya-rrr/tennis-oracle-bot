# ITF value bot (v0.6.4)

## Overview
Бот-аналітик для ставок на **тотал геймів «менше»** (і фору/1-й сет) у **жіночих ITF** за методологією «сильна проти слабкої».
Рахує імовірності за історією (Sackmann + свіжі результати), порівнює з кефами польських контор після податку, видає
щодня прогнози (імовірність «менше» з поправкою і чесний кеф; для відібраних матчів також розклад сетів, фор і рахунків — сирі частоти) у Telegram, веде журнал прогнозів і наступного дня звіряє їх з фактом.
**Бот сам нічого не ставить:** ставки робить людина вручну. Стадія: особисте використання, один користувач, два запуски на день (cron на VPS).

## Commands
```bash
python3 itf_bot.py download                  # база Sackmann у data/
python3 itf_bot.py build                     # Elo, PSR, профілі -> model.json (після оновлення бази)
python3 itf_bot.py auto --telegram           # щоденний запуск: результати + огляд учорашніх прогнозів + розклад + прогнози
python3 itf_bot.py pred-review               # прогнози predictions.csv проти факту (учора) + накопичена калібровка
python3 itf_bot.py card "A" "B" --lines "15.5=2.11"   # картка одного матчу
python3 itf_bot.py analyze "A" "B" --lines "16.5=1.95" --odds-age-min 2 --level 25   # заключення без ставок: перевага, достовірність, відмова
python3 itf_bot.py pos ... / pos-result --auto / pos-review   # журнал реальних позицій
python3 itf_bot.py <команда> --help          # усі команди; повний список на початку itfbot/cli.py
python3 -m itfbot <команда>                  # те саме, що itf_bot.py
```
Тести (stdlib, ізольовані від справжніх даних і мережі): `python -m unittest discover -s tests -b` (≈ 8 хв), деталі в docs/TESTING.md.
Лінтера немає. Після змін логіки запускай тести. (Регресійний тест проти моноліту й сам моноліт прибрано 24.11.2026: вивід свідомо змінився.)

## Structure
```
itf_bot.py        точка входу (shim для cron), викликає itfbot.cli
itfbot/           пакет; залежності йдуть строго вниз, циклів немає
  config.py util.py betting.py   константи/шляхи, дрібні спільні функції, податок і Келлі
  data.py ratings.py model.py    база Sackmann, Elo/Totals, build + model.json
  core/                          Core Engine: state (PSR) -> scoring -> distributions -> match; markets — повний розклад ринків (T-027)
  integrations/                  apify, oddspapi, telegram, flashscore, cito (безкоштовні результати ITF Women, 30 днів)
  journals/                      core_log.csv, positions.csv, predictions.csv (прогнози + факт, pred-review)
  calibration.py                 поправка P(менше) за результатами 2026 — шар виводу, модель і правила відбору не змінює
  auto.py core_cmds.py           щоденний запуск (Apify, запасний розклад з OddsPapi); card, core
  books.py                       кефи кількох контор вручну (card/analyze --quote): Superbet, eFortuna, Betclic, найкраща ціна після податку
  dominance.py basic_cmds.py backtests.py backtest_core.py players.py   модель домінування, find, бектести, імена
  expguard.py provenance.py k4.py k4match.py qstats.py modelreg.py tracka.py quality.py offline.py   контур A (docs/TRACK_A_IMPLEMENTATION_PLAN.md)
  analysis.py risk.py            заключення analyze (перевага, достовірність, відмова); контроль ризику ставки
  multis.py                      експреси з 2 матчів (лише показ, без журналу; T-011)
  identity.py identity_cmds.py matchid.py matchgate.py ledger.py anchor.py   ідентичність гравчинь і матчів (match_xref.jsonl),
                                 журнали лише для дописування з ланцюгом SHA-256 і зовнішній якір хеша
  oddsbook.py oddshist.py clv.py fairprice.py apify_meta.py   книга кефів, кефи закриття OddsPapi, CLV з де-вігом, ціна Pinnacle, метадані Apify
  competition.py paper.py scope.py b5.py report.py   Competition Mode / Paper Trading (лише ITF Women Main Draw), B5 на живих матчах, єдиний звіт
  dataaudit.py dataquality.py backfill_guard.py dq_walkforward.py recovery.py gapresearch.py   якість і повнота бази, захист імпорту, дослідження
  walkforward.py preflight.py asof.py   walk-forward Core Engine; готовність без мережі; asof — захист від витоку майбутнього
                                 (контур A, у робочий потік ще не підключено; рішення власника 28.11.2026: лишити)
  cli.py                         argparse і диспетчер
docs/             CHANGELOG, DEPLOY (VPS, cron), DAILY (щоденний розклад), BOOKMAKERS_AND_DATA.md, AUDIT.md (стан якості прогнозів), TESTING.md
tools/            oddspapi_probe.py (разова перевірка OddsPapi); audit_calibration.py (Brier/калібровка за ринками й розрізами на історії)
                  контур A: coverage_sim.py (прогін K1′, SHA зафіксовано — не змінювати), rebuild_crosscheck.py,
                  tracka_dryrun.py, tracka_protocol.py (умови допуску, docs/TRACK_A_PRELAUNCH.md)
                  odds_backtest.py (бектест правила на справжніх кефах ITF з odds_history.csv, без витоку; --dump),
                  calib_research.py (хронологічне дослідження калібровки на dump.csv), calib_fit.py (перевірка/перепідбір поправки)
                  feature_research.py (хронологічний бектест нових ознак: рівень турніру, H2H, рейтинг WTA)
                  markets_calib.py (підбір і перевірка поправки повного розкладу ринків, config.FULL_SHIFT, T-028)
                  collapse_research.py (H-COLLAPSE: рахунок 2-го сету | 1-й сет, незалежні гейми проти факту; reports/03_collapse.md, T-030);
                  hcal_research.py (H-CAL: калібровка P(менше) walk-forward за силою, cold start, кваліфікацією; reports/02_hcal.md)
                  eval_his_bets.py (реальні ставки гравця з data/raw/friend_bets.csv проти зрізу моделі до дня матчу; reports/04_friend_bets.md)
                  vps_bot.sh + make_vps_bundle.py (комплект і встановлення на VPS, cron), vps_prelaunch.sh — контур A
tests/            unittest-набір: tests/helpers.py (ізоляція, синтетична база), tests/netfake.py (заглушка мережі)
examples/         positions_seed.csv
archive/          шаблон Tennis Oracle (лише довідка: чернетки правил контор)
```

## Stack
Лише stdlib, Python 3.8+ (вимога: на VPS більше нічого не ставиться). Зовнішні сервіси: Apify (результати, розклад),
OddsPapi (кефи), Telegram (сповіщення). Нові залежності не додавати без причини: це свідоме обмеження.

## Conventions
- Код, коментарі, вивід і документація — українською/російською, як у наявному коді. Не змішувати стилі в одному файлі.
- Функції, а не класи, поки немає другого споживача. Команди називаються `<name>_cmd(a)` і приймають argparse-namespace.
- Імпорти відносні, залежності односпрямовані (див. Structure). Спільне, що потрібне двом шарам, іде в `util.py`/`betting.py`.
- Станом, що перезаписується (`model._CORE_RAW`, `OP_MONTH_CAP`), користуватися через модуль, а не `from … import`.
- Журнали (`core_log.csv`, `positions.csv`, `predictions.csv`): прогноз моделі фіксується в момент запису (у predictions.csv — до старту матчу; якщо матч уперше потрапив у журнал уже після часу за розкладом — один раз, з `late=1`), факт дописується окремо. Імена в predictions.csv зіставляються нечітко (`same_player`): OddsPapi дає повні імена, Apify — «Прізвище І.».

## Data
- `data/` — база Sackmann і імпорти (CSV); `model.json` перебудовується з них командою `build`.
- Журнали, токени й кеші лежать у корені проєкту, дивись `.gitignore`. Усе це стан, а не код.
- Валідація моделі лише хронологічна (`backtest-core --tune-from … --eval-from …`), без випадкового поділу;
  параметри підбираються на відрізку до тесту. Не підганяти пороги під тестовий відрізок.

## Environment
- Local: Windows або Linux. Прод: Ubuntu 24.04, cron + `flock`, CRON_TZ=Europe/Warsaw (див. docs/DEPLOY.md).
- Ключі: `.apify_token`, `.telegram_token`, `.telegram_chat`, `.oddspapi_key` у корені. Читати їх не потрібно й не можна.

## Gotchas
- Шлях до кореня (`config.HERE`) — батько пакета `itfbot/`; дані шукаються поряд з `itf_bot.py`, а не в cwd.
- Після зміни бази або формул треба `build`, інакше `model.json` застарів. `auto` перебудовує модель сам.
- Apify-джерела не віддають кваліфікацію ITF W15–W35, а результати лише за 7 днів назад (див. docs/CHANGELOG.md).
- Оцінка залежить від введеного кефа (категорія «Відповідність кефа»): один матч може мати різний вердикт для різних ліній.
- Правила конкретної книги (податок, повернення при push/void, розрахунок при знятті) не перевірені: docs/BOOKMAKERS_AND_DATA.md.

## Do not
- Не додавати автоматичне розміщення ставок, вхід на сайти букмекерів або облікові дані книг.
- Не вважати модель прибутковою без реальних кефів: історичних кефів ITF немає, див. docs/AUDIT.md.
- Не змінювати методологію (ваги оцінки, пороги, діапазон кефів 1.43–2.00, таблицю поправки `calibration.KNOTS`) без явного рішення власника.
- Не застосовувати поправку `calibration` всередині `core_match`: контур A працює з сирою моделлю.
- Не коміти токени й файли стану; не читати `.apify_token`, `.telegram_token`, `.oddspapi_key`.
- Не вводити платні виклики Apify/OddsPapi в перевірки: без `--yes`/кошторису вони лише оцінюють витрати.

## Агент
Один основний агент виконує всі задачі сам; субагентів не запускати (рішення власника 29.11.2026, docs/FUTURE_MULTI_AGENT.md).
Перевірка власних змін: навичка `aef-review`.
База знань: `docs/knowledge/INDEX.md` — читай за таблицею лише потрібне; після змін `python tools/kb_check.py`.

## AEF project context
@.aef/project-context.md

@.claude/aef/core.md

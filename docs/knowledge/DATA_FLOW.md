# Потоки даних

## Щоденний запуск ([auto.py](../../itfbot/auto.py))
```mermaid
sequenceDiagram
  participant U as auto
  participant A as Apify
  participant D as data/ і model.json
  participant J as журнали
  participant O as OddsPapi
  participant T as Telegram
  U->>A: finished (вчора, сьогодні)
  A-->>U: fs_raw_*.json
  U->>D: import-flashscore (нові CSV)
  U->>J: fill_results у predictions.csv
  U->>T: розбір учорашнього
  U->>A: scheduled (сьогодні, завтра)
  Note over U,O: Apify недоступний — розклад з OddsPapi
  opt --fill-usd
    U->>A: sports-odds-lab: матчі гравчинь і кефи
    A-->>D: нові матчі, odds_history.csv
  end
  U->>D: build (якщо є нові матчі)
  U->>O: кефи лише для кандидатів (--oddspapi)
  U->>J: core_log.csv, core_runs.csv, predictions.csv
  U->>T: прогнози
```

## Збирання моделі
`data/*.csv` (+ `identity_log.jsonl`, якщо є) → `load_matches` → сортування (дата, раунд) → `walk` (Elo, Totals; хуки: частка геймів,
домінування, лайв, CoreCollector) → `model.json` і `dq.json`.

[факт]:
- дата в Sackmann — понеділок тижня турніру; в імпортах `_fs_` — день матчу;
- кожен `*.csv` у `data/` читається; префікс `wta` = жінки;
- матч імпорту не додається, якщо ця пара вже є в межах ±10 днів;
- повні дублі (≈ 1 354 рядки) відсіює лише `CoreCollector`; вплив виміряно 29.11.2026 як нехтовний.

## Ім'я з розкладу → гравчиня бази
Apify дає «Прізвище І.», OddsPapi — повне ім'я. `core_resolve_fs` / `core_resolve_any` → статус `ok | heur | amb | none`.
`none` = модель вважає дебютанткою. У журналі прогнозів пари зіставляються нечітко (`same_player`).

## Журнал прогнозів
Прогноз пишеться до старту й оновлюється наступними запусками; якщо матч уперше потрапив уже після старту — один раз із `late=1`;
факт дописується з бази; кефи закриття — з `odds_history.csv`.

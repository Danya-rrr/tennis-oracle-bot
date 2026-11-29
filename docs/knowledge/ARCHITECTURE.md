# Архітектура

Один пакет `itfbot/` (≈ 18 тис. рядків), точка входу [itf_bot.py](../../itf_bot.py) → [cli.py](../../itfbot/cli.py).
Функції, а не класи; змінний стан модулів читається через модуль.

## Загальна схема
```mermaid
flowchart TD
  CLI[cli] --> CMD[команди: auto, core_cmds, analysis]
  CLI --> RES[дослідження]
  CLI --> EXP[експерименти: tracka, b5, competition]
  CMD --> SRC[integrations: apify, oddspapi, flashscore, telegram]
  CMD --> JR[journals: predictions, core_log, positions]
  CMD --> ENG[core.match]
  ENG --> CORE[core: state, scoring, distributions]
  ENG --> MOD[model]
  MOD --> DATA[data, ratings, dataquality]
  MOD -. захист .-> GUARD[expguard]
  DATA -. захист .-> GUARD
  click CLI "../../itfbot/cli.py"
  click ENG "../../itfbot/core/match.py"
  click MOD "../../itfbot/model.py"
  click GUARD "../../itfbot/expguard.py"
```

## Шари (цільове правило)
`config, util` → домен (`data`, `ratings`, `core`, `model`) → `integrations` → `journals` → команди → `cli`.
Дослідження й експерименти можуть імпортувати робочий код, робочий — їх ні.

**Порушення зараз [факт]** (див. [TECH_DEBT](TECH_DEBT.md)):
- [core/match.py](../../itfbot/core/match.py) бере зіставлення імен з `integrations/flashscore`;
- [data.py](../../itfbot/data.py), [model.py](../../itfbot/model.py), `flashscore` залежать від [expguard.py](../../itfbot/expguard.py).

## Ключовий pipeline: відбір
```mermaid
flowchart LR
  A[core_scan_cmd] --> B[_resolve_sched]
  B --> C[core_match]
  C --> D[core_x: ознаки] --> E[share]
  E --> F[core_dist + лінійні моделі]
  F --> G[core_score]
  G --> H[вердикт, мінімальні кефи]
  H --> I[calibration.brief]
  H --> J[core_log, predictions]
  click A "../../itfbot/core_cmds.py"
  click C "../../itfbot/core/match.py"
  click D "../../itfbot/core/state.py"
  click F "../../itfbot/core/distributions.py"
  click G "../../itfbot/core/scoring.py"
  click I "../../itfbot/calibration.py"
```

## Правила взаємодії
- Конфігурація: константи й шляхи в [config.py](../../itfbot/config.py); секрети — файли в корені або змінні оточення.
- Помилки: на межі джерела одне зрозуміле виключення або `SystemExit`; `auto` має запасний шлях і повідомляє в Telegram.
- Логування: `print`; окремої системи немає.
- Записи стану: `util.atomic_write` / `atomic_new_csv`; журнали під `journal_lock`.
- Тести: [helpers.py](../../tests/helpers.py) ізолює шляхи й мережу, [netfake.py](../../tests/netfake.py) імітує сервіси.
  Поведінка робочого шляху обов'язково покрита; перевірка моделі лише хронологічна.

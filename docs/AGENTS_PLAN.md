# Разбиение работы на субагентов

От 05.12.2026. Субагенты описаны в `.claude/agents/`. Состав зон выведен из структуры модулей и импортов,
тесты распределены в основном по именам файлов.

## Схема

```
главный агент (сессия Claude Code): разбирает задачу, вызывает исполнителей, интегрирует, коммитит
├── model       — считает вероятности
├── data        — приносит и сопоставляет данные
├── pipeline    — ежедневный запуск, вывод, журналы
├── validator   — измеряет качество (модель не меняет)
└── reviewer    — проверяет diff (файлы не меняет)
```

Субагенты не общаются между собой: всё идёт через главного агента.

## Зоны

### Главный агент
- Код: `config`, `util`, `betting`, `itf_bot.py`, `__init__`, `__main__`.
- Документы и git: `CLAUDE.md`, `spec.md`, коммиты.
- Общие тесты: `test_cli`, `test_write_paths`, `test_properties`, `test_robustness`, `test_betting_util`,
  `helpers.py`, `netfake.py`.
- Полный набор тестов и `ruff check` перед сдачей.

### model
- Код: `ratings`, `dominance`, `model`, `core/{state,scoring,distributions,markets,match}`, `calibration`, `basic_cmds`.
- Тесты: `test_ratings`, `test_core_state`, `test_core_dist`, `test_model_core`, `test_markets`,
  `test_score_math`, `test_level`.
- Запреты: методология (веса, пороги, `KNOTS`, `FULL_SHIFT`, диапазон кэфов) — только по решению владельца;
  `calibration` не применять внутри `core_match`.

### data
- Код: `data`, `dataquality`, `players`, `integrations/{apify,cito,flashscore,oddspapi}`,
  `matchid`, `matchgate`, `ledger`, `scope`, `tools/xref_tool.py`.
- Тесты: `test_data`, `test_dataquality`, `test_flashscore_parsers`, `test_cito`, `test_apify_flows`,
  `test_integrations`, `test_matchid`, `test_oddspapi_match`, `test_oddspapi_log`, `test_quota`,
  `test_live_recheck_download`.
- Запреты: сетевые и платные команды; чтение ключей; удаление `data/*raw*` и `odds_history.csv`;
  `match_xref.jsonl` — только дописывание.

### pipeline
- Код: `cli`, `auto`, `core_cmds`, `analysis`, `books`, `multis`, `preflight`, `journals/*`,
  `integrations/telegram`, `tools/{vps_bot.sh,make_vps_bundle.py}`.
- Документы: `docs/DAILY.md`, `docs/DEPLOY.md`.
- Тесты: `test_core_cmds`, `test_analysis`, `test_books`, `test_multis`, `test_predictions`, `test_positions`,
  `test_journal_locks`, `test_day_boundaries`, `test_preflight`, `test_commands`, `test_more_paths`.
- Запреты: `--telegram`, `auto`; запись состояния только через `util.atomic_write` / `atomic_new_csv`.

### validator
- Код: `backtests`, `backtest_core`, `cutoff`, `tools/{odds_backtest,audit_calibration,calib_fit,markets_calib}.py`.
- Тесты: `test_backtests`, `test_leakage`, `test_odds_backtest`.
- Правила: walk-forward без случайного разбиения; параметры не подбираются на тестовом отрезке;
  `cutoff.CLASS_L` не менять; прибыльность не объявлять доказанной.
- Смысл отдельной роли: кто меняет модель, тот не оценивает своё изменение.

### reviewer
- Ничего не меняет. Получает diff и цель изменения, возвращает находки с `файл:строка` и сценарием отказа.
- Чек-лист: «Запреты» и «Соглашения» из `CLAUDE.md`, инварианты из `spec.md` §6, неослабленные тесты.

Отдельного «рефакторщика» нет: рефакторинг делает владелец зоны (он знает инварианты), проверяет reviewer.
Совмещать ревью и правки в одном агенте не стоит: он будет проверять сам себя.

## Стыки (правки здесь главный агент согласует между зонами)

| Стык | Зоны |
|---|---|
| `core/match` импортирует `integrations/flashscore` (`_fs_*`), `players`, `dataquality` | model ↔ data |
| `integrations/oddspapi` импортирует `core/*` и `integrations/telegram` | data ↔ model ↔ pipeline |
| `integrations/telegram` и `journals/*` используют `core/*`; telegram — ещё `calibration` | pipeline ↔ model |
| `integrations/apify` и `cito` вызывают `model` и `core/match` | data ↔ model |
| `model` использует `cutoff` | model ↔ validator |
| `util.same_player` (сопоставление имён, от него зависит `fill_results`) | главный ↔ все |
| Форматы `model.json`, `dq.json`, CSV-журналов (`spec.md` §6) | все |

## Порядок работы
1. Главный агент определяет зоны, затронутые задачей. Мелкую правку делает сам.
2. Вызывает исполнителя; в поручении — цель, файлы, ограничения, критерий готовности.
3. Исполнитель гоняет тесты своей зоны и сообщает: что изменил, что проверил, что задел за пределами зоны.
4. reviewer смотрит diff; для изменений модели validator сравнивает качество до и после.
5. Главный агент: полный набор тестов, `ruff check`, `spec.md`, коммит.

Пишущие агенты запускаются по очереди: рабочее дерево общее. `isolation: worktree` здесь неудобен:
`data/`, `model.json` и журналы не в git и в копии отсутствуют, а ветка по умолчанию берётся не от текущей.
Параллельно безопасно запускать только читающих.

## Что сделать при создании агентов
- Изменить в `CLAUDE.md` «Субагентов не запускать» и пункт про режимы скиллов с субагентами.
- Положить файлы в `.claude/agents/<имя>.md`. `deny` в `.claude/settings.json` перечисляет только встроенные
  типы агентов — не называть своих агентов этими именами.
- Общие правила оставить в `CLAUDE.md` (субагенты его получают), в файле агента — только его зону.
- Границы зон держатся на тексте промпта: Claude Code не ограничивает агента списком файлов.

Пример:

```markdown
---
name: reviewer
description: Проверяет diff после изменений в itfbot/ перед коммитом. Файлы не меняет.
tools: Read, Grep, Glob
---
Ты ревьюер проекта ITF value bot. Прочитай spec.md. Проверь присланный diff на ошибки,
нарушения «Запретов» и «Соглашений» из CLAUDE.md и ослабление тестов.
Отвечай списком находок: файл:строка, что сломается и на каких входах. Нет находок — так и напиши.
```

Без `Bash` reviewer действительно только читает; diff ему передаёт главный агент (например, файлом).

Порядок создания: reviewer → model и data → pipeline → validator. После каждого — проверить на настоящей задаче.

# Разбиение работы на субагентов

Субагенты созданы 05.12.2026 и описаны в `.claude/agents/`; зоны и порядок работы обновлены 11.12.2026 (worktree — решение
владельца 11.12.2026). Зоны выведены из структуры модулей и импортов, тесты распределены в основном по именам файлов.

## Схема

```
главный агент (сессия Claude Code): разбирает задачу, вызывает исполнителей, сливает их ветки, гоняет общие тесты, коммитит
├── model       — считает вероятности                       (свой worktree и ветка)
├── data        — приносит и сопоставляет данные             (свой worktree и ветка)
├── pipeline    — ежедневный запуск, вывод, журналы          (свой worktree и ветка)
├── validator   — измеряет качество (модель не меняет)       (свой worktree и ветка)
└── reviewer    — проверяет diff (файлы не меняет)           (без worktree: только читает)
```

Субагенты не общаются между собой: всё идёт через главного агента.

## Зоны

### Главный агент
- Код: `config`, `util`, `betting`, `itf_bot.py`, `__init__`, `__main__`.
- Документы и git: `CLAUDE.md`, `spec.md`, `plan.md`, `docs/AGENTS_PLAN.md`, `docs/EPICS.md`, `.claude/`, коммиты и слияния.
- Общие тесты: `test_cli`, `test_write_paths`, `test_properties`, `test_robustness`, `test_betting_util`,
  `helpers.py`, `netfake.py`.
- Полный набор тестов и `ruff check` после слияния веток.

### model
- Код: `ratings`, `dominance`, `model`, `core/{state,scoring,distributions,markets,match}`, `calibration`, `market_ref`,
  `junior`, `basic_cmds`.
- Тесты: `test_ratings`, `test_core_state`, `test_core_dist`, `test_model_core`, `test_markets`,
  `test_score_math`, `test_level`, `test_junior`, `test_market_ref`.
- Запреты: методология (веса, пороги, `KNOTS`, `FULL_SHIFT`, диапазон кэфов) — только по решению владельца;
  `calibration` в `core_match` — только для решения о ставке (решение владельца 09.12.2026).

### data
- Код: `data`, `dataquality`, `players`, `integrations/{apify,cito,flashscore,oddspapi}`,
  `matchid`, `matchgate`, `ledger`, `scope`, `research`, `research_names`, `itf_page`,
  `tools/{xref_tool,import_wta}.py`.
- Тесты: `test_data`, `test_dataquality`, `test_flashscore_parsers`, `test_cito`, `test_apify_flows`,
  `test_integrations`, `test_matchid`, `test_oddspapi_match`, `test_oddspapi_log`, `test_quota`,
  `test_live_recheck_download`, `test_research`, `test_itf_page`, `test_import_wta`.
- Запреты: сетевые и платные команды; чтение ключей; удаление `data/*raw*` и `odds_history.csv`;
  `match_xref.jsonl` — только дописывание.

### pipeline
- Код: `cli`, `auto`, `core_cmds`, `analysis`, `books`, `multis`, `pick`, `preflight`, `journals/*`,
  `integrations/telegram`, `tools/{vps_bot.sh,make_vps_bundle.py}`.
- Документы: `docs/DAILY.md`, `docs/DEPLOY.md`.
- Тесты: `test_core_cmds`, `test_analysis`, `test_books`, `test_multis`, `test_pick`, `test_predictions`, `test_positions`,
  `test_journal_locks`, `test_day_boundaries`, `test_preflight`, `test_commands`, `test_more_paths`,
  `test_auto_research`, `test_prepare_forecast`.
- Запреты: `--telegram`, `auto`; запись состояния только через `util.atomic_write` / `atomic_new_csv`.

### validator
- Код: `backtests`, `backtest_core`, `known`, `cutoff`, `tails`, `glicko`, `reliability`,
  `tools/{odds_backtest,audit_calibration,calib_fit,markets_calib,market_drift,market_ref_fit}.py`.
- Тесты: `test_backtests`, `test_leakage`, `test_odds_backtest`, `test_tails`, `test_reliability`, `test_market_drift`.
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
| `integrations/telegram`, `pick` и `journals/*` используют `core/*` и `calibration` | pipeline ↔ model |
| `integrations/apify` и `cito` вызывают `model` и `core/match` | data ↔ model |
| `research` использует `core_cmds`, `core/*` и `junior` | data ↔ pipeline ↔ model |
| `model` использует `cutoff`; `tails` — `ratings.Elo` | model ↔ validator |
| `util.same_player` (сопоставление имён, от него зависят `fill_results` и отсев копий в `data`) | главный ↔ все |
| Форматы `model.json`, `dq.json`, CSV-журналов (`spec.md` §6) | все |

## Ветки и worktree (решение владельца 11.12.2026)

Пишущие субагенты (`model`, `data`, `pipeline`, `validator`) запускаются с `isolation: worktree` (в их файлах): Claude Code
создаёт для каждого вызова свою папку в `.claude/worktrees/` и свою ветку `worktree-<имя>`.

- База ветки — текущий `HEAD` главного агента (`worktree.baseRef: "head"` в `.claude/settings.json`). Незакоммиченные правки
  в worktree не попадают: перед запуском субагентов главный агент коммитит или убирает свои изменения.
- Состояние (`data/`, `model.json`, журналы) не в git: Claude Code копирует его по списку `.worktreeinclude` (≈ 150 МБ). Это
  снимок на момент создания: `build` и опыты в worktree не трогают базу и журналы владельца. Ключи не копируются, поэтому
  сетевые команды в worktree не работают и так.
- Субагент коммитит в своей ветке (Conventional Commits на английском) и называет в отчёте ветку и коммит. Сливать, пушить
  и удалять worktree ему нельзя.
- Субагенты с непересекающимися файлами можно запускать параллельно; задачи на одни и те же файлы — по очереди.
- `reviewer` работает в основной папке (только чтение, без `Bash`) и читает файлы worktree по путям из поручения.

## Порядок работы
1. Главный агент определяет зоны, затронутые задачей, и ветку интеграции (не `master`). Мелкую правку делает сам.
2. Коммитит свои изменения, затем вызывает исполнителей; в поручении — цель, файлы, ограничения, критерий готовности.
3. Исполнитель гоняет тесты своей зоны и `ruff`, коммитит в своей ветке и сообщает: ветку и коммит, что изменил, что
   проверил, что задел за пределами зоны.
4. Главный агент снимает diff (`git diff HEAD...<ветка>` в файл), отдаёт его `reviewer`; для изменений модели `validator`
   сравнивает качество до и после (его worktree создаётся после слияния ветки модели, «до» — коммит до слияния).
5. Слияние: `git merge --no-ff <ветка>` в ветку интеграции, по одной; конфликты разрешает главный агент.
6. После всех слияний — полный набор тестов и `ruff check` в основной папке, обновление `spec.md`, коммит.
7. Уборка: Claude Code сам не удаляет worktree, в котором есть коммиты. После слияния главный агент удаляет его
   (`git worktree remove <путь>`; `--force` — только если `git -C <путь> status --short` пуст: копии состояния в
   игнорируемых файлах) и ветку (`git branch -d worktree-<имя>`; `-d` откажет, если ветка не слита). Ветки и worktree с
   неслитыми изменениями не удаляются без владельца. Список — `git worktree list`.

Границы зон держатся на тексте промпта: Claude Code не ограничивает агента списком файлов. Субагент в worktree получает
`CLAUDE.md` основной сессии, а не своей ветки.

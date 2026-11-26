# Tennis Oracle — правила проекта (читает каждый агент)

**v2.1: проект делается ради прибыли от ставок** (DECISIONS ADR-013…015, ADR-017). Скоуп денежного контура — женский ITF
(W15–W100, все раунды), только прематч, рынки: тотал геймов **меньше** и фора по геймам; победа, over и фора по сетам —
только shadow (без денег).
Ставки — у легальных польских букмекеров, вручную человеком; цена — от острой линии Pinnacle (market-anchored).

Две дорожки на общем фундаменте данных:
- **E (деньги):** экономика налога → сбор линий → цена от рынка → бумажные ставки → живые малые ставки.
  Gate E0 → E1 → E2. Главная метрика — CLV по взятой цене с учётом налога.
- **M (модель):** исходное ТЗ — прематч-прогнозы ATP/WTA Tour-level, откалиброванный P(win) и совместное распределение
  счёта P(gA, gB, sets); табличные модели + Markov в центре, LLM на краях. Gate G1–G5, исследовательская.

## Источники правды (по приоритету)
1. `docs/DECISIONS.md` — закрытые открытые вопросы ТЗ и отклонения от ТЗ. Где DECISIONS противоречит ТЗ — прав DECISIONS.
2. `docs/CONTRACTS.md` — интерфейсы между модулями, схемы данных, семантика времени. Меняет только lead.
3. `docs/spec/TZ.md` (исходник — PDF в `docs/spec/`) — ТЗ v1.0. Ссылки вида `TZ §5` указывают на его разделы.
4. `tasks/board.yaml` — задачи; состояние — только через `scripts/taskctl.py` (файл `tasks/state.json` руками не трогать).
5. `tasks/notes/<ID>.md` — handoff-заметки по выполненным задачам: читай их для зависимостей своей задачи.

## Неснимаемые правила
- **Модели предсказывают, LLM — нет.** LLM не считает и не корректирует вероятности.
- **As-of.** Любой признак матча M считается только по данным с `known_at` строго раньше `M.start_time`.
  Статистика самого матча M не попадает в признаки ни при каких условиях. Правила для исторических данных
  без точного времени — `CONTRACTS §2`.
- **Raw неизменяем.** Каждая raw-запись: `source`, `fetched_at`, `payload`. Normalized и features пересобираются из raw.
- **Bitemporal.** Факты хранят `event_time` и `known_at`.
- **Воспроизводимость.** Прогноз = (features_snapshot, features_hash, model_version, seed, git sha, data snapshot).
- **Валидация только walk-forward.** Никаких random split. Тестовое окно открывается один раз на версию.
  Пороги и окна — в `configs/eval.yaml`; после `configs/eval.lock` не меняются.
- **Retirement/walkover** исключаются из обучения и оцениваются отдельно.
- **Один согласованный источник истории.** Статы разных провайдеров не смешиваются без проверенного маппинга определений.
- **Никакого скрейпинга** (Flashscore, Sofascore, OddsPortal, TennisExplorer, сайты букмекеров). Только API/файлы с лицензией.
- **Prediction log append-only**, запись до начала матча; исправления — новой записью.
- **Секреты только в `.env`** (не коммитится). Имена переменных — `CONTRACTS §9`.

## Неснимаемые правила денежного контура (ADR-013…015, ADR-017)
- **Ставит только человек.** Никакого кода входа на сайты букмекеров, их учётных данных, автоматизации браузера,
  скрейпинга, авторазмещения. Система выдаёт сигнал; человек ставит и вводит взятую цену CLI-командой в своём терминале.
- **Только прематч.** Котировки после `prematch_cutoff` (CONTRACTS §8) не используются; сигнал истекает до
  `start_time − signal_buffer`.
- **Скоуп:** женский ITF; active — тотал under и фора по геймам; победа, over и фора по сетам — `mode=shadow`.
- **Правила букмекеров** (`configs/books/`) и лицензии источников (`configs/sources/licenses.yaml`) пишет только человек.
- **Заморозка.** `configs/betting.yaml` и `configs/staking.yaml` после `.lock` не меняются; E1/E2 считаются только
  по ставкам после заморозки.
- **Деньги append-only.** `signals`, `bets`, `bet_legs`, `bet_settlements`, `bankroll_ledger` — исправление новой строкой.
- **Капы и стоп-правила** — инварианты кода, не настройки «по ситуации».
- **License firewall.** Денежный контур берёт данные только из источников с `commercial_use: allowed`.

## Стек и соглашения
Python 3.12, uv (lock-файл обязателен), ruff (lint+format), mypy strict, pytest (+hypothesis), SQLAlchemy 2 + Alembic,
Postgres 17, parquet (pyarrow), object storage через fsspec (MinIO локально, OCI Object Storage в проде), LightGBM,
Optuna, MLflow, SHAP, Dagster, FastAPI, Evidently. Новые зависимости — только с обоснованием в handoff-заметке.

- Код, комментарии, docstrings, имена — на английском. Отчёты gate и заметки для человека — на русском.
- Все datetime — timezone-aware UTC. Никаких naive datetime.
- Без `print` в библиотечном коде — `logging`. Ошибки — типизированные исключения из `tennis.errors`.
- Без лишних абстракций: функция лучше класса, конкретное лучше обобщённого, пока нет второго потребителя.
- Тесты: без сети (записанные фикстуры в `tests/fixtures/<area>/`), детерминированные сиды, маркеры
  `integration` (нужна БД из docker compose), `slow` (>30 с, не входит в чеки задач). Подробно — `CONTRACTS §10`.
- Данные живут вне репозитория: `$TENNIS_DATA_DIR` (общий для всех worktree; raw неизменяем, поэтому это безопасно).

## Команды
- `make check` — ruff + format check + mypy + pytest (без slow). Появляется после T01.
- `docker compose up -d db minio` — локальная инфраструктура (после T01).
- `uv run scripts/taskctl.py status | ready | show <ID>` — доска задач.

## Мультиагентная схема
Основная сессия — **lead** (оркестратор, скилл `/lead`): раздаёт задачи, мерджит, ведёт доску, не пишет продуктовый код.
Субагенты (`.claude/agents/`) работают каждый в своём git worktree на ветке `task/<ID>` и только в путях своей задачи.

| Агент | Зона |
|---|---|
| platform-engineer | скелет репо, `tennis.contracts`, БД/миграции, CI, docker |
| data-engineer | ingestion, raw store, entity resolution, правила формата, normalized, котировки Pinnacle и PL-книг, ручной ввод цен, провайдер |
| feature-engineer | рейтинги, признаки, as-of builder, тесты leakage |
| ml-engineer | baselines, GBM, калибровка, stack, direct-проверка, predictor |
| score-modeler | Markov, market-implied подгонка, level-модель, рынки (тотал/фора/счёт) |
| eval-engineer | метрики, walk-forward harness, bootstrap CI, CLV, отчёты gate G и E (независим от betting-engineer) |
| llm-engineer | news agent, explainer, схемы флагов |
| mlops-engineer | рантайм коллектора и бумажного раннера (до E2), позже Dagster, prediction log, serving, мониторинг, деплой OCI |
| betting-engineer | `tennis.betting`: экономика налога и правила книг, цена, отбор, стейкинг, расчёт, экспрессы, леджер, ввод живых ставок |
| reviewer | независимая проверка задач в статусе review (только читает и запускает проверки) |

Жизненный цикл задачи: `todo → in_progress (claim) → review (submit: чеки зелёные) → approved (reviewer: чистый checkout)
→ done (lead: merge в main + чеки на main)`. Только `done` задачи доступны другим как зависимости.
Gate (G1–G5, E0–E2), human-задачи и заморозку конфигов (`taskctl freeze eval|betting|staking`) делает только человек
в своём терминале.

## Definition of Done (проверяет reviewer)
1. Каждый критерий приёмки покрыт тестом, который упал бы при неверной реализации.
2. `ruff`, `mypy --strict`, тесты задачи — зелёные в чистом checkout.
3. Изменены только разрешённые пути задачи; публичные интерфейсы соответствуют `CONTRACTS.md`.
4. Нет leakage, нет утечки теста в тюнинг, сиды зафиксированы, нет сети в тестах.
4a. Для денежного контура — чек-лист «Деньги» reviewer'а (`.claude/agents/reviewer.md`, п. 5a).
5. `tasks/notes/<ID>.md`: что сделано, публичный API с примером, как запускать, ограничения, новые зависимости и зачем.

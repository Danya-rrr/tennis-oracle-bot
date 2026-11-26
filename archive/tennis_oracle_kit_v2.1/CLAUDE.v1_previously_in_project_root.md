# Tennis Oracle — правила проекта (читает каждый агент)

Прематч-прогнозы ATP/WTA Tour-level: откалиброванный P(win) и совместное распределение счёта
P(gA, gB, sets) → счёт по сетам, тотал и фора по геймам. Табличные модели + Markov-симуляция в центре,
LLM только на краях (новости → флаги, объяснение вердикта).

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
| data-engineer | ingestion, raw store, entity resolution, правила формата, normalized, odds, провайдер |
| feature-engineer | рейтинги, признаки, as-of builder, тесты leakage |
| ml-engineer | baselines, GBM, калибровка, stack, direct-проверка, predictor |
| score-modeler | Markov, level-модель, рынки (тотал/фора/счёт) |
| eval-engineer | метрики, walk-forward harness, bootstrap CI, CLV, отчёты gate |
| llm-engineer | news agent, explainer, схемы флагов |
| mlops-engineer | Dagster, prediction log, serving, мониторинг, деплой OCI |
| reviewer | независимая проверка задач в статусе review (только читает и запускает проверки) |

Жизненный цикл задачи: `todo → in_progress (claim) → review (submit: чеки зелёные) → approved (reviewer: чистый checkout)
→ done (lead: merge в main + чеки на main)`. Только `done` задачи доступны другим как зависимости.
Gate и human-задачи закрывает только человек в своём терминале.

## Definition of Done (проверяет reviewer)
1. Каждый критерий приёмки покрыт тестом, который упал бы при неверной реализации.
2. `ruff`, `mypy --strict`, тесты задачи — зелёные в чистом checkout.
3. Изменены только разрешённые пути задачи; публичные интерфейсы соответствуют `CONTRACTS.md`.
4. Нет leakage, нет утечки теста в тюнинг, сиды зафиксированы, нет сети в тестах.
5. `tasks/notes/<ID>.md`: что сделано, публичный API с примером, как запускать, ограничения, новые зависимости и зачем.

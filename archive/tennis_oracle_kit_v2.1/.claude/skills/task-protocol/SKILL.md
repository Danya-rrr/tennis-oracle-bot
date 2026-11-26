---
name: task-protocol
description: Mandatory lifecycle for implementing a Tennis Oracle board task — claim, read context, implement with tests, self-check, handoff note, commit, submit or block. Preloaded into every implementer subagent.
---
# Протокол задачи (обязателен для каждого исполнителя)

Ты работаешь в собственном git worktree. Lead дал тебе ID задачи. Всё общение с доской — через
`uv run scripts/taskctl.py` (дальше `taskctl`). Состояние задачи вручную не редактируется.

## 1. Claim
`taskctl claim <ID> --agent <твоё имя>` — переключает worktree на ветку `task/<ID>` (создаёт её от `main`
или продолжает существующую после reject). Ошибка → не обходи её: процитируй текст ошибки в отчёте и остановись.

## 2. Контекст
- `taskctl show <ID>`: цель, критерии приёмки, разрешённые пути, команда теста, замечания reviewer'а (если был reject).
- `CLAUDE.md`, разделы `docs/CONTRACTS.md` и `docs/spec/TZ.md` из поля `spec`, нужные ADR из `docs/DECISIONS.md`.
- `tasks/notes/<DEP>.md` для каждой зависимости; код зависимостей — только публичный API.
- Окружение: `uv sync` (после T01). Для интеграционных тестов нужна БД: `docker compose ps`; если `db` не запущена —
  `docker compose up -d db` (после T01), при ошибке — block.

## 3. Реализация
- Меняй только разрешённые пути (они в карточке; плюс `tasks/notes/<ID>.md`). Нужно больше — block с запросом.
- Тесты пишутся вместе с кодом. Каждый критерий приёмки → минимум один тест `test_ac<N>_...`, который упал бы при
  неверной реализации. Плюс граничные случаи и негативные пути. Без сети, с фиксированными сидами.
- Нельзя: `skip`/`xfail` чтобы спрятать падение, моки проверяемого кода, ослабление assert'ов, правка чужих тестов.
- Новая зависимость — только если `pyproject.toml`/`uv.lock` в разрешённых путях (`uv add ...`), с обоснованием в заметке.
  Иначе — `DEPENDENCY REQUEST` в отчёте.

## 4. Самопроверка
`uv run ruff check . && uv run ruff format . && uv run mypy && <команда test из карточки>` — всё зелёное.
Долгие прогоны на полных данных — отдельной командой, результаты (счётчики, метрики, время) — в заметку.

## 5. Handoff-заметка `tasks/notes/<ID>.md`
Разделы: **Что сделано** · **Публичный API** (сигнатуры + короткий пример) · **Как запускать** (команды) ·
**Данные** (таблицы/пути, объёмы) · **Ограничения и известные риски** · **Отклонения от карточки** (с причиной) ·
**Зависимости** (новые пакеты и зачем). Пиши для агента, который будет использовать твой модуль завтра.

## 6. Commit и submit
- `git status` → только твои пути. `git add -A && git commit -m "<ID>: <что сделано>"`.
- `taskctl submit <ID> --agent <имя> --note "<одна строка>"` с таймаутом Bash 600000.
  Submit проверяет: чистое дерево, изменения только в разрешённых путях, eval.lock, чеки + тест задачи.
  Упало → исправь и повтори. Никогда не трогай файлы вне своих путей, чтобы пройти чеки.

## 7. Когда блокироваться
`taskctl block <ID> --agent <имя> --reason "<что нужно>"` и остановись, если:
нужен другой контракт или путь; зависимость не даёт нужного; нужен человек (ключ, покупка, решение);
критерий приёмки противоречив или невыполним; падает код вне твоих путей.

## 8. Финальный отчёт lead'у (≤15 строк)
```
STATUS: submitted | blocked
TASK: <ID> — <title>
WHAT: <2–4 строки>
TESTS: <кол-во, команда>
DEVIATIONS: none | <что и почему>
CONTRACT CHANGE REQUEST: none | <что изменить в CONTRACTS и зачем>
DEPENDENCY REQUEST: none | <пакет и зачем>
RISKS FOR DEPENDENTS: <что важно знать следующим задачам>
```

## Запрещено всегда
Редактировать `tasks/state.json`, `tasks/board.yaml`, `CLAUDE.md`, `docs/CONTRACTS.md`, `docs/DECISIONS.md`, `.claude/**`,
`configs/books/`, `configs/sources/licenses.yaml`, `configs/eval.yaml`, `configs/betting.yaml`, `configs/staking.yaml`
после заморозки; переключаться на `main`, мерджить в `main`, пушить; запускать `taskctl approve/done/gate/freeze`;
запускать человеческие денежные команды (`ledger deposit|withdraw|adjust`, `placement confirm|skip|book-state`);
ставить пакеты автоматизации браузера и скрейпинга; обращаться к сайтам букмекеров.

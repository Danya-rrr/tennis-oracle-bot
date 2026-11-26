# Как вести Tennis Oracle в Claude Code командой агентов

## Что в комплекте
```
CHANGES_v2.md                     что изменилось в v2/v2.1 (деньги, женский ITF, рынки) и как применить к уже начатому репозиторию
CLAUDE.md                         общие правила проекта (читают lead и все субагенты)
docs/DECISIONS.md                 закрытые открытые вопросы ТЗ, выбор провайдеров, отклонения от ТЗ
docs/CONTRACTS.md                 интерфейсы между модулями (меняет только lead)
docs/WORKFLOW.md                  этот файл
docs/spec/                        PDF ТЗ (уже внутри); T00 делает из него TZ.md
docs/gates/TEMPLATE.md            шаблон отчёта gate G (модель)
docs/gates/TEMPLATE_E.md          шаблон отчёта gate E (деньги)
configs/books/                    правила букмекеров: шаблон и черновик Betclic (заполняешь ты, H00)
configs/sources/licenses.yaml     коммерческое использование источников данных (ты, H00)
configs/betting.yaml              seed: окна, когда ты можешь ставить (ты, H00); остальное добавит T60
tasks/board.yaml                  92 задачи (73 код, 11 human, 8 gate) по 6 этапам, две дорожки: E (деньги) и M (модель)
tasks/state.json                  состояние задач (пишет только taskctl)
tasks/notes/                      handoff-заметки исполнителей
scripts/taskctl.py                машина состояний задач (claim → submit → approve → done, gates)
.claude/agents/*.md               10 субагентов: 9 исполнителей (в т.ч. betting-engineer) + reviewer
.claude/skills/lead/              /lead — цикл оркестратора для основной сессии
.claude/skills/task-protocol/     протокол задачи, предзагружается в каждого исполнителя
.claude/hooks/guard.py            PreToolUse-хук: защита файлов и ролей
.claude/settings.json             разрешения и подключение хука
.gitignore, .worktreeinclude      worktree получают копию .env
```

## Требования
- Linux, macOS или Windows через WSL2 (хук и taskctl вызывают `python3` и `git`).
- git ≥ 2.31, Docker (+ compose), [uv](https://docs.astral.sh/uv/), Python 3.12 (uv поставит сам).
- Свежий Claude Code: нужны `isolation: worktree` у субагентов, `skills` в frontmatter и поле `agent_type` во входе хуков.
  Если твоя версия не передаёт `agent_type`, роли в хуке не различаются — обнови Claude Code
  (временный обход: `TENNIS_GUARD_LEGACY=1` в окружении, но тогда роль-проверки отключены).

## Установка (один раз)
```bash
mkdir tennis-oracle && cd tennis-oracle && git init -b main
cp -r /path/to/kit/. .                          # содержимое комплекта, включая скрытые .claude/, .gitignore
touch .env                                       # ключи появятся по ходу (H15, H16, H40…); учётных данных букмекеров здесь нет и не будет
uv run scripts/taskctl.py validate               # OK: 92 tasks, 10 agents, no cycles
git add -A && git commit -m "bootstrap: agent workflow kit"
```
Если репозиторий будет на GitHub: создай приватный repo и `git push -u origin main` — дальше пушит только человек.

## Запуск
```bash
claude            # в корне репозитория, на ветке main
```
Первое сообщение:
```
Прочитай CLAUDE.md, docs/DECISIONS.md и docs/WORKFLOW.md. Затем запусти /lead.
```
Дальше lead сам раздаёт задачи (до 3 параллельно), отправляет сданные задачи reviewer'у, мерджит одобренные,
отмечает done и останавливается на gate. Чтобы продолжить после паузы — снова `/lead`.

## Что делаешь ты (только в своём терминале, не через Claude)
| Когда | Команда |
|---|---|
| H00: правила книг по regulaminom, лицензии, окна, банкролл | заполнить `configs/books/*.yaml`, `configs/sources/licenses.yaml`, `placement_windows` в `configs/betting.yaml`, `tasks/notes/H00.md`; закоммитить; `human-done H00` |
| H15: бесплатные ключи OddsPapi / odds-api.io в `.env` | `uv run scripts/taskctl.py human-done H15` |
| H17: OCI-инстанс для круглосуточного сбора линий | действие + `human-done H17` |
| H16: оплатить тариф odds API по отчёту T0A | ключ в `.env` + `human-done H16` |
| H11: проверил `configs/eval.yaml` | `uv run scripts/taskctl.py freeze eval && git add configs/eval.lock && git commit -m "eval: freeze" && uv run scripts/taskctl.py human-done H11` |
| H0W: собрано ≥ 4 недель линий | `uv run python -m tennis.evaluation.econ.e0 --status`, затем `human-done H0W` |
| H65: заморозка правил перед бумагой | `uv run scripts/taskctl.py freeze betting && uv run scripts/taskctl.py freeze staking`, коммит обоих `.lock`, `uv run python -m tennis.betting.ledger deposit --mode paper --amount <банкролл>`, `human-done H65` |
| H67 / H72: набрано N ставок (бумага / живые) | `... econ.e1 --status` / `... econ.e2 --status`, затем `human-done` |
| Живая ставка (после E1) | поставил руками → `uv run python -m tennis.betting.placement confirm <signal_id> --price <взятая> --stake <PLN>`; не поставил → `... placement skip <signal_id> --reason "..."` |
| Gate: прочитал `docs/gates/G<N>.md` или `E<N>.md` | `uv run scripts/taskctl.py gate <ID> --pass` или `--fail --note "почему"`, затем `git add tasks/state.json && git commit -m "gate <ID>"` |
| H40/H41: триалы и покупка провайдера статов (дорожка M) | действие + `human-done <ID>` |

Эти команды хук блокирует для агентов намеренно: gate, заморозка, деньги и правила книг — твои решения.

## Жизненный цикл задачи
```
todo ──claim──▶ in_progress ──submit──▶ review ──approve──▶ approved ──(merge в main)──▶ done
                     ▲                    │
                     └──────reject────────┘
```
- **claim** (исполнитель, в своём worktree): зависимости должны быть `done`; ветка `task/<ID>` от `main`.
- **submit**: чистое дерево, изменения только в путях задачи, ruff + mypy + тест задачи зелёные.
- **approve** (только reviewer): те же проверки заново в чистом detached-checkout сданного коммита.
- **done** (только lead): коммит уже в `main`, проверки main (все тесты, кроме slow/network) зелёные.
- Только `done`-задачи видны зависимым: worktree новых задач стартуют от `main`, где уже всё смерджено.
Логи проверок — `tasks/logs/`.

## Что блокирует guard-хук
- Правки `tasks/state.json`, `.claude/settings*.json`, `.claude/hooks/`, `scripts/taskctl.py`, `configs/*.lock`,
  `configs/books/`, `configs/sources/licenses.yaml` — всем (эти файлы пишешь ты руками).
- Правки `tasks/board.yaml`, `CLAUDE.md`, `docs/CONTRACTS.md`, `docs/DECISIONS.md`, `.claude/**` — субагентам.
- `configs/eval.yaml`, `configs/betting.yaml`, `configs/staking.yaml` после заморозки — всем.
- Роли taskctl: claim/submit — только владелец задачи, approve/reject — только reviewer, done/unblock/reopen — только lead,
  gate/human-done/freeze/freeze-eval — только человек.
- Денежные команды `tennis.betting.ledger deposit|withdraw|adjust` и `tennis.betting.placement confirm|skip|book-state` — всем.
- Установка пакетов автоматизации браузера и скрейпинга (selenium, playwright и т.п.), обращения к сайтам букмекеров
  из shell, домены букмекеров в коде (`src/`, `deploy/`, `pipelines/`) — всем.
- Субагентам: push, переключение на main, `reset --hard`, удаление веток и worktree. Всем: force push.
Это ограждение от ошибок, а не защита от злоумышленника; машину состояний независимо проверяет taskctl.

## Денежный контур в двух словах
- **До E0** (≈ 4 турнирные недели после покупки тарифа): коллектор на OCI собирает линии Pinnacle и польских книг по
  женскому ITF; ты заполняешь правила книг. Отчёт E0 отвечает, бывает ли цена under и форы выше честной после налога
  в твои окна, и в каких парах (по силе фаворита) — это и есть ответ на «где тотал легко подобрать».
- **До E1** (месяцы): система шлёт в Telegram бумажные сигналы и сама записывает бумажные ставки. Ты ничего не ставишь.
  Правила заморожены — подкручивать их по ходу нельзя, иначе отсчёт начинается заново.
- **До E2:** малые живые ставки. Сигнал → ставишь руками у букмекера, если цена не ниже минимальной → `placement confirm`.
  Не успел или цена ушла → `placement skip`. Пропуски тоже данные.
- **Стоп-правила** (просадка 30%, CLV < 0 на последних 200, изменились условия «без налога») останавливают сигналы
  автоматически; снять стоп можешь только ты, разобравшись в причине.

## Частые ситуации
- **Claude Code спрашивает, оставить ли worktree агента** — можно удалять: работа живёт в ветке `task/<ID>`.
- **`claim` пишет, что ветка занята другим worktree** — lead должен удалить старый worktree: `git worktree list`,
  `git worktree remove --force <path>`.
- **Субагент работает в main checkout** (старая версия Claude Code без worktree-изоляции) — `claim` откажет;
  обход: `uv run scripts/taskctl.py worktree <ID>` создаёт `.claude/worktrees/task-<ID>`, агент работает там.
- **Тесты дольше 10 минут** — лимит Bash-инструмента. Помечай долгие тесты `slow`, держи тест задачи быстрым.
- **Конфликт в `uv.lock` при merge** — lead перегенерирует `uv lock` на main. Задачи, меняющие `pyproject.toml`,
  lead не запускает параллельно (`taskctl ready` показывает конфликты путей).
- **Хочу поменять задачу** — правь `tasks/board.yaml` сам или попроси lead; не ослабляй критерии задачи в review.
- **Сбросить зависшую задачу** — `uv run scripts/taskctl.py block <ID> --reason "..."`, затем через lead `unblock`.

## Настройка
- Модели субагентов — поле `model:` в `.claude/agents/*.md` (сейчас opus у data/feature/ml/score/eval/betting/reviewer,
  sonnet у platform/llm/mlops). На подписке с лимитами можно перевести всех на `sonnet`, оставив `opus` у reviewer и score-modeler.
- Параллелизм — в `.claude/skills/lead/SKILL.md` (по умолчанию 3).
- Режим разрешений — `.claude/settings.json` (`acceptEdits` + allowlist команд). Хук работает в любом режиме.

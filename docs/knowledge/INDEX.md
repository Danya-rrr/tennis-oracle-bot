# База знань: з чого почати

Актуальна на 29.11.2026. Позначки: **[факт]** перевірено по коду чи даних, **[припущення]**, **[відкрито]** потрібне рішення або перевірка.

## Система за 6 рядків
- Щоденна команда [auto.py](../../itfbot/auto.py): результати → розбір учорашніх прогнозів → розклад → оцінка матчів → Telegram.
- Модель: Elo + PSR по геймах + розподіли з історії ([core/match.py](../../itfbot/core/match.py)); `build` пише `model.json`.
- Поправка ймовірностей — лише шар виводу ([calibration.py](../../itfbot/calibration.py)).
- Сховище — CSV/JSON/JSONL у корені й `data/`; СУБД немає.
- Зовнішнє: Apify, OddsPapi, Telegram, GitHub Sackmann. Лише stdlib, Python 3.8+.
- Прибутковість **не доведена**; на реальних кефах правило з сирими ймовірностями було збитковим ([AUDIT.md](../AUDIT.md)).

## Що читати для задачі
| Задача | Читати |
|---|---|
| Помилка в щоденному запуску | [DATA_FLOW](DATA_FLOW.md), [INTEGRATIONS](INTEGRATIONS.md), [MODULE_MAP](MODULE_MAP.md) |
| Оцінка матчу, пороги, прогнози | [BUSINESS_LOGIC](BUSINESS_LOGIC.md), [INVARIANTS](INVARIANTS.md) |
| Журнали, формати файлів, база матчів | [DATABASE](DATABASE.md), [INVARIANTS](INVARIANTS.md) |
| Нове джерело даних | [INTEGRATIONS](INTEGRATIONS.md), [DATA_FLOW](DATA_FLOW.md) |
| Рефакторинг, перенесення модулів | [ARCHITECTURE](ARCHITECTURE.md), [DEPENDENCIES](DEPENDENCIES.md), [TECH_DEBT](TECH_DEBT.md) |
| Що робити далі | [MASTER_ROADMAP](MASTER_ROADMAP.md), `.aef/state/tasks.json` |
| Чому так зроблено | [DECISIONS](DECISIONS.md), [CHANGELOG](../CHANGELOG.md) |
| Вперше в проєкті | [PROJECT_OVERVIEW](PROJECT_OVERVIEW.md), [ARCHITECTURE](ARCHITECTURE.md) |

## Як підтримувати
| Змінилось | Оновити |
|---|---|
| новий або перейменований модуль | MODULE_MAP; `python tools/kb_check.py --write` |
| імпорти | `python tools/kb_check.py --write` |
| формат файлу, нова колонка | DATABASE |
| джерело, запит, ліміт витрат | INTEGRATIONS, DATA_FLOW |
| правило відбору чи грошей (лише за рішенням власника) | BUSINESS_LOGIC, INVARIANTS, DECISIONS, CHANGELOG |
| архітектурне рішення | DECISIONS (великі — файл у `.aef/decisions/`) |
| знайдений або закритий борг | TECH_DEBT |

[kb_check.py](../../tools/kb_check.py) (і тест `tests/test_knowledge.py`) перевіряє посилання, повноту MODULE_MAP і таблицю імпортів.
Схеми потоків даних і викликів автоматично **не** перевіряються: оновлюй їх разом із кодом.

## Передати контекст наступному агенту
Запис у `.aef/state/progress.md` (що зроблено, що перевірено, що далі) і статус у `.aef/state/tasks.json`. `.aef/state/` не в git.

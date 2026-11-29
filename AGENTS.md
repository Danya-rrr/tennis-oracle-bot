# Інструкція для агента

Жіночі ITF: бот-аналітик тоталу геймів «менше». Ставок не робить. Один агент, без субагентів.

## З чого почати
1. Правила проєкту — [CLAUDE.md](CLAUDE.md).
2. [docs/knowledge/INDEX.md](docs/knowledge/INDEX.md): коротка архітектура і таблиця «яка задача — які документи».
3. Потрібний модуль — через [MODULE_MAP.md](docs/knowledge/MODULE_MAP.md).
4. Перед зміною коду — [INVARIANTS.md](docs/knowledge/INVARIANTS.md).

Не читай усю базу знань: лише те, що стосується задачі.

## Перед тим як віддати роботу
- `python -m unittest discover -s tests -b`
- `python tools/kb_check.py`
- навичка `aef-review` для змін логіки; стан задачі в `.aef/state/`.

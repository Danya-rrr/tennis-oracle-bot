# План

Ближайшие задачи. Новое от владельца — дописывать в «Ближайшее»; сделанное — переносить в «Сделано» с датой и коммитом
(раз в неделю старое оттуда удалять: история есть в git). Методология и деньги — только по решению владельца
(CLAUDE.md, «Запреты»).

## Ближайшее
- [ ] Квалификация ITF: импорт 57 страниц из `C:\Users\Ja\Downloads\players_base_up` (код готов на ветке
      `feat/itf-import-translit`). Порядок: владелец отвечает по парам имён (`names-check`) → `name-link` → `research-itf
      <папка> --dry` → проверка главным агентом → `research-itf` → `research-add` → `research-add --junior` → `build` →
      `pred-review` без `--telegram` → `validator`: калибровка на квалификации до и после.
      Затем замерить калибровку живых прогнозов на квалификации (60 строк журнала без результата; spec.md §8, 11.12.2026).
- [ ] Показ прогноза в Telegram: переделать (решение владельца 11.12.2026 — позже). Вопрос внутри: «меньше» без кэфов
      показывать с поправкой `KNOTS` (осторожнее) или без неё (точнее на истории, spec.md §8).
- [ ] Push: у репозитория нет удалённого (`git remote` пуст). Владелец даёт адрес → `git remote add origin …` → push `master`.

## Ждёт решения владельца
- [ ] Имена (11.12.2026, решения владельца записаны в `name_links.csv`: 76 строк). Без решения остались:
      база — «скорее одна» Iakovleva/Jakovleva, Novikova/Novikava, Pedretti/Peretti; «проверить» Lachinova/Lacinova A.
      (4 матча в один день), Melnikova, Kyra/Kira Nagy, Hermann/Herrmann, Yasmine/Yasmin Mansouri, Michaela/Michala
      Kucharova; ITF — Adelina Lacinova, Maria Clara Souza, Anna Caroline Goncalves, Sara Soares Almeida Afonso Ferreira
      (6 строк ждут), Zi Xuan Yang и Yi Jie Janelle Chen (2 строки не примет research-add); контора — Kate Birchoff.
- [ ] Дубль матча BJK Cup 22.11.2026 Bandecchi — Chanta: TML (уровень D, 7-5 6-3) и Cito (уровень S, 6-3 7-5) —
      `merge_copies` не ловит (порядок сетов, импорт против импорта; spec.md §9).
- [ ] `docs/EPICS.md`, решения 2–10 (перекалибровка хвоста, признак опыта, LCB, риск снятия, ставки на открытии, CLV,
      юниорские данные, лайв, Pinnacle).
- [ ] spec.md §9: строки базы с угаданной тезкой (до T-023), копии матчей, которые `merge_copies` не ловит, старые строки WTA
      с уровнем `S`, влияние строгого `same_player` на `_fuzzy_dup`.

## Сделано
- 11.12.2026 — транслитерация имён (ветка `feat/itf-import-translit`): `util.translit_*`, решения владельца `name-link` /
  `name_links.csv`, подсказки до прогноза («Імена під питанням», пробел `name?`), склейка подтверждённых пар в `build`,
  `names-check`, `research-itf` папкой и с разделом «Перевір…» (spec.md §3, §5, §6). Пробел `name?` платно не добирается.
- 11.12.2026 — скилл `tdd` убран (решение владельца): удалены запись в `skills-lock.json` и папка `.agents/`.
- 11.12.2026 — субагенты работают в своих worktree и ветках, главный агент сливает и гоняет общие тесты
  (`docs/AGENTS_PLAN.md`); сверка CLAUDE.md, spec.md и настроек агентов с кодом.
- 11.12.2026 — `resmatch`: результат перенесённого матча не записывается второй строке; `same_player` со средним
  инициалом; UTF-8 в `tools/`; замеры квалификации, `KNOTS`, `FULL_SHIFT` (spec.md §8). Влито в `master` (`6d66b1e`).

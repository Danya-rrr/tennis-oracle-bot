# Зовнішні інтеграції

```mermaid
flowchart LR
  ap[integrations/apify] --> A1[(Apify tagadanar)]
  ap --> A2[(Apify sports-odds-lab)]
  ap --> A3[(Apify crawlplant)]
  op[integrations/oddspapi] --> O[(api.oddspapi.io/v4)]
  tg[integrations/telegram] --> T[(api.telegram.org)]
  d[data.download] --> S[(GitHub Sackmann)]
  an[anchor] --> TSA[(RFC 3161, URL від користувача)]
  click ap "../../itfbot/integrations/apify.py"
  click op "../../itfbot/integrations/oddspapi.py"
  click tg "../../itfbot/integrations/telegram.py"
  click d "../../itfbot/data.py"
  click an "../../itfbot/anchor.py"
```

| Сервіс | Ключ | Вартість і захист | Особливості |
|---|---|---|---|
| `tagadanar~tennis-live-scores` (результати, розклад) | `.apify_token` | $0.002 запуск + $0.004 матч; стеля `maxTotalChargeUsd` | кваліфікацію ITF не віддає; результати до 7 днів назад |
| `sports-odds-lab~tennis-odds-results` (матчі гравчинь, кефи) | те саме | $0.005 матч; стеля `--fill-usd` / `--usd` | гравчиню повторно не раніше 21 дня |
| `crawlplant~tennis-match-dataset` (`backfill`) | те саме | $0.001 матч; без `--yes` лише кошторис | з 11.2026 не відповідає |
| Cito API `/tennis/matches/past` (результати) | `.cito_key` або `CITO_API_KEY` (заголовок) | безкоштовно: 500 кредитів/міс.; стеля на запуск 10, резерв 50 | історія 30 днів; є кваліфікація ITF; `auto` щодня, `cito` вручну |
| OddsPapi `/fixtures`, `/odds`, `/markets`, `/bookmakers` | `.oddspapi_key` (у рядку запиту) | платні: резерв квоти під блокуванням, стеля 240/міс.; `/account`, `/historical-odds` безкоштовні | кефи ставки лише `superbet.pl`; без звірки квоти платний запит не йде |
| Telegram `sendMessage`, `getUpdates` | `.telegram_token`, `.telegram_chat` | безкоштовно | частини ≤ 3 800 символів; одна повторна спроба на 429 |
| Sackmann (GitHub) | — | — | **оригінальний репозиторій повертає 404** (перевірено 30.11.2026), тож `download` нічого не отримає. База `data/` взята з дзеркала `Aneeshers/tennis-sackmann-archive` (знімок 25.06.2026, не оновлювався; ліцензія CC BY-NC-SA 4.0) |
| TennisDataset, відкритий зразок (вручну) | — | безкоштовно, без реєстрації; **CC BY 4.0, вказувати джерело TennisDataset** | `datasets/tennis/tennis-matches-sample-30d.csv`; є кваліфікація ITF. Імпортовано 30.11.2026: 407 матчів за 20–28.11. **Не оновлюється щодня** (01.12.2026: той самий файл, «Synced through 2026-11-28», 1 500 рядків на всі тури; щоденні дельти — платний Business CSV $299/міс.); ID схожі на Flashscore |

Ціни — станом на дати в `config.py` і коментарях коду, актуальність не перевірялась.

## Правила
- Запуск платного актора не повторюється після 5xx чи обриву: міг уже початись.
- Усе, що йде в Telegram чи в текст помилки, проходить `util.redact`.
- `APIFY_BASE`, `ODDSPAPI_BASE` перевизначаються змінною оточення (для тестів): токен піде на цю адресу.
- У перевірках не запускати `auto`, `download`, `--yes`, `--oddspapi`, `--telegram`.

## Cito API (підключено 01.12.2026, T-026)
[integrations/cito.py](../../itfbot/integrations/cito.py): `/api/v1/tennis/matches/past?date_start&date_end&tour=WTA&limit=100&page`,
заголовок `x-api-key`. Безкоштовний ключ: 500 кредитів/міс., 1 кредит = сторінка до 100 матчів, **історія лише 30 днів**
(старіше — 403 `HISTORY_WINDOW_EXCEEDED`, хоча умови говорять про 90). ITF Women з кваліфікацією (раунд `Q`) і WTA 125;
повні імена, рівень турніру (`level`: '15', '75', 'C' = WTA 125). Той самий постачальник, що TennisDataset.
Умови (прочитано 01.12.2026): особиста аналітика дозволена; не можна перепродавати чи роздавати доступ; відповідність законам
про ставки — на користувачеві. Захист: стеля кредитів на запуск `CITO_RUN_CREDITS`, недоторканий залишок `CITO_CREDIT_RESERVE`,
ключ не потрапляє в текст помилок (`redact`) і в комплект VPS. Імпорт — через `import_flashscore_cmd` (той самий відсів дублів,
плюс нечіткий: рахунок + дата ±3 дні + `same_player`). Листопад 2026: 2 944 матчі за 32 кредити, додано 2 131.

## [відкрито] Кандидат: `sourabhbgp~flashscore-tennis-scraper`
Пробний запуск власника 29.11: 9 матчів на 30.11, усі `isQualification=false`; кваліфікацію не підтверджено. Формат вкладений
(`tournament.isQualification`, `homePlayer.name`) — потрібен адаптер. До бота не підключено.

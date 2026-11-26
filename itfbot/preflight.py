"""preflight: перевірка готовності до живих матчів БЕЗ мережі і без читання секретів.

Ключі лише перевіряються на наявність (змінна середовища або непорожній файл), їхній вміст не читається й не друкується.
Нічого не імітує: якщо ключа немає, так і пишеться, а реальні запити (`--probe-odds`, `--probe-tg`) виконуються лише на прохання
й лише для сервісів, у яких ключ є. Apify-запити платні, тому перевіряються окремо командою `fill`/`backfill` з кошторисом, не тут.
"""
import datetime, glob, os, time

from . import competition
from .config import DATA_DIR, HERE, MODEL_FILE
from .data import load_matches

KEYS = (
    ("Apify (результати, розклад)", "APIFY_TOKEN", ".apify_token", "auto, fill, backfill: без нього бот не бачить нових матчів і розкладу"),
    ("OddsPapi (кефи польських контор)", "ODDSPAPI_KEY", ".oddspapi_key", "auto/card/recheck --oddspapi: без нього кефи вводяться вручну"),
    ("Telegram: токен бота", "TELEGRAM_TOKEN", ".telegram_token", "сповіщення про відбір і скасування сигналів"),
    ("Telegram: номер чату", "TELEGRAM_CHAT", ".telegram_chat", "куди надсилати (tg-test --find-chat покаже)"),
)


def _has_key(env, fname):
    if os.environ.get(env, "").strip():
        return "змінна середовища"
    p = os.path.join(HERE, fname)
    try:
        if os.path.getsize(p) > 0:
            return "файл " + fname
    except OSError:
        pass
    return None


def _age(path):
    try:
        return (time.time() - os.path.getmtime(path)) / 86400.0
    except OSError:
        return None


def collect():
    """-> (рядки звіту, список проблем). Без мережі й без читання секретів."""
    rows, problems = [], []
    rows.append("КЛЮЧІ (лише наявність):")
    for name, env, fname, why in KEYS:
        src = _has_key(env, fname)
        rows.append(f"  {'✔' if src else '✘'} {name}: {src or 'немає'}")
        if not src:
            problems.append(f"немає ключа: {name}. Потрібно: змінна {env} або файл {fname} у корені проєкту. Навіщо: {why}")
    rows.append("БАЗА І МОДЕЛЬ:")
    files = glob.glob(os.path.join(DATA_DIR, "*.csv"))
    if not files:
        problems.append("data/ порожня: python3 itf_bot.py download (або поклади CSV Sackmann), потім build")
        rows.append("  ✘ data/: немає CSV")
    else:
        last = 0
        try:
            last = max((m["date"] for m in load_matches() if m["tour"] == "W"), default=0)
        except Exception as e:                      # шкода, але preflight не має падати через пошкоджений файл
            problems.append(f"база не читається: {e}")
        stale = None
        if last:
            d = datetime.date(last // 10000, last // 100 % 100, last % 100)
            stale = (datetime.date.today() - d).days
        rows.append(f"  {'✔' if stale is not None and stale <= 14 else '✘'} база: файлів {len(files)}, остання жіноча дата {last or '?'}"
                    + (f" ({stale} дн. тому)" if stale is not None else ""))
        if stale is None or stale > 14:
            problems.append("база застаріла (>14 днів): auto підтягне свіжі результати (Apify) або import-flashscore")
    ma = _age(MODEL_FILE)
    rows.append(f"  {'✔' if ma is not None and ma < 14 else '✘'} model.json: " + (f"{ma:.1f} дн. тому" if ma is not None else "немає"))
    if ma is None:
        problems.append("model.json немає: python3 itf_bot.py build")
    from .expguard import freeze_state
    fz = freeze_state()                           # план §3.6: preflight показує стан заморожування робочої моделі
    rows.append(f"  {'✘' if fz['status'] == 'INCONSISTENT' else '✔'} заморожування model.json: {fz['status']}"
                + (f" ({fz['freeze'].get('label')})" if fz["status"] == "ON" and fz.get("freeze") else ""))
    if fz["status"] == "INCONSISTENT":
        problems.append("стан заморожування моделі невідомий: " + "; ".join(fz["reasons"]))
    sched = os.path.join(HERE, "schedule.json")
    sa = _age(sched)
    rows.append(f"  {'✔' if sa is not None and sa < 1 else '·'} schedule.json: " + (f"{sa * 24:.0f} год тому" if sa is not None else "немає (створює auto)"))
    rows.append("ЖУРНАЛИ (стан, не код):")
    for fn in ("core_log.csv", "positions.csv", "odds_oddspapi.csv", "competition_log.jsonl"):
        p = os.path.join(HERE, fn)
        rows.append(f"  {'✔' if os.path.exists(p) else '·'} {fn}" + (f" ({os.path.getsize(p)} байт)" if os.path.exists(p) else ""))
    try:
        recs = competition.read_ledger()
        ok, msg = competition.verify_ledger(recs)
        rules = competition.get_rules(recs)
        rows.append(f"  {'✔' if ok else '✘'} змагання: {'розпочато' if rules else 'не розпочато (comp-start)'}; {msg}")
        if not ok:
            problems.append("журнал змагання пошкоджено: " + msg)
    except ValueError as e:
        problems.append("журнал змагання не читається: " + str(e))
    return rows, problems


UNVERIFIED = (
    "НЕ ПЕРЕВІРЕНО БЕЗ ЖИВИХ КЛЮЧІВ (не вважати працюючим):",
    "  · формат статусів матчу (перенесено/скасовано/знялась) і часових міток у відповідях OddsPapi та Apify",
    "  · збіг імен гравчинь між Apify, OddsPapi і базою на реальних даних (тезки, транслітерація, подвійні прізвища)",
    "  · наявність ринків тотал/фора/1-й сет у конкретних польських контор для ITF W15–W35 (кваліфікацію Apify не віддає)",
    "  · затримки відповідей, ліміти запитів (OddsPapi: безкоштовний ключ ≈250/міс.), повторні спроби при 429/5xx",
    "  · правила розрахунку контори: повернення на цілих лініях, зняття гравчині, база податку 10 % (docs/BOOKMAKERS_AND_DATA.md)",
)


def preflight_cmd(a):
    rows, problems = collect()
    print("\n".join(rows))
    if getattr(a, "probe_odds", False) or getattr(a, "probe_tg", False):
        print("ЖИВІ ПЕРЕВІРКИ (read-only):")
        if a.probe_odds:
            if _has_key("ODDSPAPI_KEY", ".oddspapi_key"):
                from .integrations.oddspapi import OP_BOOKS, OP_MONTH_CAP, odds_test_cmd
                import types
                try:
                    odds_test_cmd(types.SimpleNamespace(oddspapi_books=OP_BOOKS, oddspapi_month_cap=OP_MONTH_CAP))
                except SystemExit as e:
                    problems.append(f"odds-test завершився помилкою: {e}")
            else:
                print("  OddsPapi: ключа немає, перевірку пропущено (успіх не імітується)")
        if a.probe_tg:
            if _has_key("TELEGRAM_TOKEN", ".telegram_token") and _has_key("TELEGRAM_CHAT", ".telegram_chat"):
                from .integrations.telegram import tg_test_cmd
                import types
                try:
                    tg_test_cmd(types.SimpleNamespace(find_chat=False))
                except SystemExit as e:
                    problems.append(f"tg-test завершився помилкою: {e}")
            else:
                print("  Telegram: токена або чату немає, перевірку пропущено")
    print("\n".join(UNVERIFIED))
    if problems:
        print("ПРОБЛЕМИ (" + str(len(problems)) + "):")
        for p in problems:
            print("  - " + p)
    else:
        print("Блокерів немає (це не означає, що живі інтеграції перевірені: див. список вище).")
    return problems

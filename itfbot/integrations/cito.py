"""Cito API (безкоштовний ключ, T-026): завершені жіночі одиночні матчі (ITF + WTA 125, з кваліфікацією) за днями.

Тариф Free (перевірено 01.12.2026): 500 кредитів на місяць, 20 запитів на хвилину; 1 кредит за сторінку (до 100 матчів);
історія лише за 30 днів (старіше -> 403 HISTORY_WINDOW_EXCEEDED). Ключ: змінна CITO_API_KEY або файл .cito_key у корені.
Відповідь перетворюється у формат імпорту Flashscore і йде через import_flashscore_cmd (зіставлення імен, відсів дублів,
захист експерименту) — той самий шлях, що й результати Apify.
"""
import argparse, datetime, json, os, sys, urllib.error, urllib.parse, urllib.request

from ..config import CITO_CREDIT_RESERVE, CITO_MAX_DAYS_BACK, CITO_RUN_CREDITS, DATA_DIR, HERE
from ..util import atomic_write, decode_secret, format_warning, redact
from .flashscore import import_flashscore_cmd

_CITO_URL = "https://api.citoapi.com"
CITO_BASE = os.environ.get("CITO_BASE", _CITO_URL).rstrip("/")
CITO_KEY_FILE = os.path.join(HERE, ".cito_key")
CITO_STATE = os.path.join(DATA_DIR, ".cito_state.json")      # {"done": "РРРР-ММ-ДД" — останній повністю завантажений день}
PAGE = 100


class CitoError(Exception):
    pass


def cito_key(required=True):
    k = os.environ.get("CITO_API_KEY", "").strip()
    if not k and os.path.exists(CITO_KEY_FILE):
        with open(CITO_KEY_FILE, "rb") as f:
            k = decode_secret(f.read())              # UTF-16/BOM від PowerShell не псують ключ (інакше помилка в заголовку)
    if not k and required:
        sys.exit(f"Потрібен ключ Cito API: змінна CITO_API_KEY або файл {CITO_KEY_FILE} (одним рядком)")
    return k


def _get(path: str, params: dict, key: str) -> tuple[dict, int | None]:
    """GET -> (json, залишок кредитів або None). Помилки HTTP і мережі -> CitoError (ключ у тексті не з'являється)."""
    if CITO_BASE != _CITO_URL or not path.startswith("/"):
        raise CitoError("недопустима адреса Cito API")
    url = f"{CITO_BASE}{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "itf-bot"})
    req.add_unredirected_header("x-api-key", key)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            body = r.read()
            hdr = getattr(r, "headers", None) or {}
    except urllib.error.HTTPError as e:
        raise CitoError(redact(f"HTTP {e.code}: {e.read()[:300].decode('utf-8', 'replace')}", key))
    except (urllib.error.URLError, OSError) as e:
        raise CitoError(redact(f"мережа: {e}", key))
    except UnicodeEncodeError:                       # не-ASCII у ключі (x-api-key): CitoError, а не падіння всього auto
        raise CitoError("ключ Cito містить недопустимі символи (не ASCII): перевір файл .cito_key")
    try:
        data = json.loads(body.decode("utf-8"))
    except ValueError:
        raise CitoError("відповідь не JSON")
    left = hdr.get("X-Cito-Credits-Remaining") if hasattr(hdr, "get") else None
    try:
        left = int(left) if left is not None else None
    except ValueError:
        left = None
    return data, left


CITO_FIELDS = ("winner", "loser", "sets", "match_date")       # без них _to_fs відкидає матч (util.format_warning)


def _to_fs(it: dict) -> dict | None:
    """Рядок Cito -> формат імпорту Flashscore (winner/loser -> home/away). Парні, не завершені та без рахунку -> None."""
    if it.get("winner_partner_id") or it.get("loser_partner_id"):
        return None
    oc = str(it.get("outcome") or it.get("status") or "").upper()
    if oc not in ("COMPLETED", "RETIREMENT", "WALKOVER"):
        return None
    w, l = it.get("winner") or {}, it.get("loser") or {}
    wn, ln = str(w.get("name") or "").strip(), str(l.get("name") or "").strip()
    if not wn or not ln:
        return None
    score = " ".join(f"{int(s['winner_games'])}-{int(s['loser_games'])}" for s in (it.get("sets") or [])
                     if s.get("winner_games") is not None and s.get("loser_games") is not None)
    if oc != "WALKOVER" and not score:
        return None
    rd = str(it.get("round") or "").upper()
    return {"isDoubles": False, "status": "finished",
            "statusDetail": "walkover" if oc == "WALKOVER" else "retired" if oc == "RETIREMENT" else "",
            "winner": "home", "matchId": "cito:" + str(it.get("id") or ""), "score": score,
            "homePlayer": wn, "awayPlayer": ln, "tour": "ITF Women", "tournamentCategory": str(it.get("category") or ""),
            "tournament": str(it.get("tournament_name") or ""), "date": str(it.get("match_date") or "")[:10],
            "surface": str(it.get("surface") or ""), "level": str(it.get("level") or ""),
            "isQualification": rd in ("Q", "Q1", "Q2", "Q3", "Q4") or rd.startswith("QUAL")
            or bool(it.get("qualifying_round"))}


def _mark_done(day: str) -> None:
    """Останній повністю завантажений і імпортований день; атомарно: обрізаний JSON _state() прочитав би як {}."""
    st = _state()
    st["done"] = max(st.get("done", ""), day)
    os.makedirs(DATA_DIR, exist_ok=True)
    with atomic_write(CITO_STATE, encoding="utf-8") as f:
        json.dump(st, f)


def _state():
    try:
        with open(CITO_STATE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def fetch_range(d1, d2, key, max_credits, reserve=CITO_CREDIT_RESERVE, quiet=False, items=None):
    """Усі жіночі одиночні матчі за d1..d2 (date), дописує їх в items. -> (items, витрачено кредитів, залишок, повністю).
    Зупиняється на стелі кредитів цього запуску або коли залишок місяця падає до reserve; тоді повністю=False.
    Помилка посередині (CitoError) летить далі, але вже отримані сторінки лишаються в переданому items."""
    items = [] if items is None else items
    used, left = 0, None
    page = 1
    while True:
        if used >= max_credits or (left is not None and left <= reserve):
            return items, used, left, False
        data, left = _get("/api/v1/tennis/matches/past", {"date_start": d1.isoformat(), "date_end": d2.isoformat(), "tour": "WTA",
                                                          "limit": PAGE, "page": page}, key)
        used += 1
        rows = data.get("items") or []
        items.extend(rows)
        if not quiet:
            print(f"   Cito {d1}…{d2}: сторінка {page}/{data.get('total_pages', '?')}, матчів {len(rows)}"
                  + (f", кредитів лишилось {left}" if left is not None else ""))
        if not data.get("has_next") or not rows:
            return items, used, left, True
        page += 1


def cito_pull(d1: datetime.date, d2: datetime.date, max_credits: int = CITO_RUN_CREDITS,
              key: str | None = None, quiet: bool = False) -> tuple[int, int, bool]:
    """Завантажити d1..d2 і імпортувати в базу. Межі: не старше CITO_MAX_DAYS_BACK днів, не пізніше вчора.
    Записує сирий JSON у data/cito_raw_*.json, позначає останній повністю завантажений день. -> (додано, кредитів, повністю)."""
    key = key or cito_key()
    today = datetime.date.today()
    d1 = max(d1, today - datetime.timedelta(days=CITO_MAX_DAYS_BACK))
    d2 = min(d2, today - datetime.timedelta(days=1))
    if d1 > d2:
        return 0, 0, True
    items, used, left, full, err, done = [], 0, None, True, None, None
    a = d1
    try:
        while a <= d2:                               # шматки по 7 днів: тиждень ITF ≈ 600–900 матчів, менше порожніх хвостів
            if left is not None and left <= CITO_CREDIT_RESERVE:
                full = False
                break
            b = min(a + datetime.timedelta(days=6), d2)
            _, u, left, ok = fetch_range(a, b, key, max_credits - used, quiet=quiet, items=items)
            used += u
            if not ok:
                full = False
                break
            done = b.isoformat()             # позначка — лише після імпорту нижче: обрив тут не губить днів
            a = b + datetime.timedelta(days=1)
    except CitoError as e:                           # уже отримане не губимо: імпортуємо, потім повідомляємо про помилку
        err, full = e, False
    warn = format_warning(items, CITO_FIELDS, "Cito")
    if warn:
        print("   " + warn, file=sys.stderr)
    conv = [x for x in (_to_fs(it) for it in items) if x]
    added = 0
    if conv:
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        fn = os.path.join(DATA_DIR, f"cito_raw_{stamp}.json")
        os.makedirs(DATA_DIR, exist_ok=True)
        with atomic_write(fn, encoding="utf-8") as f:
            json.dump(conv, f, ensure_ascii=False)
        added = import_flashscore_cmd(argparse.Namespace(file=fn)) or 0
    if done:                      # після імпорту: обрив раніше — дні завантажаться знову, дублі відсіче .fs_seen
        _mark_done(done)
    if not quiet:
        print(f"   Cito: отримано {len(items)}, до імпорту {len(conv)}, додано {added}; кредитів {used}"
              + (f", лишилось {left}" if left is not None else "") + ("" if full else " — не все"))
    if err is not None:
        raise err
    return added, used, full


def cito_daily(max_credits=CITO_RUN_CREDITS, quiet=False):
    """Для auto: від дня після останнього завантаженого (або 3 дні тому) до вчора. Без ключа нічого не робить. -> (додано, кредитів)."""
    key = cito_key(required=False)
    if not key:
        return 0, 0
    today = datetime.date.today()
    done = _state().get("done")
    d1 = datetime.date.fromisoformat(done) + datetime.timedelta(days=1) if done else today - datetime.timedelta(days=3)
    d1 = min(d1, today - datetime.timedelta(days=2))   # учорашні й позавчорашні результати можуть дописуватись: беремо 2 дні знову
    added, used, _ = cito_pull(d1, today - datetime.timedelta(days=1), max_credits, key, quiet)
    return added, used


def cito_cmd(a):
    """Результати з Cito API за період: cito --from 2026-09-03 --to 2026-11-30 [--max-credits 120]."""
    d2 = datetime.date.fromisoformat(a.to) if a.to else datetime.date.today() - datetime.timedelta(days=1)
    d1 = datetime.date.fromisoformat(a.frm) if a.frm else d2 - datetime.timedelta(days=2)
    print(f"Cito: {d1}…{d2}, стеля {a.max_credits} кредитів (Free: 500 на місяць, 1 кредит = сторінка до 100 матчів)")
    try:
        added, used, full = cito_pull(d1, d2, a.max_credits)
    except CitoError as e:
        sys.exit(f"Cito: {e}")
    if added and not a.no_build:
        from ..model import build_or_skip
        build_or_skip(a)
    return added

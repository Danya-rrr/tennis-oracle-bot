"""OddsPapi: кефи букмекерів для кандидатів, recheck."""
import csv, datetime, http.client, json, math, os, re, sys, urllib.request, urllib.error, urllib.parse

from ..betting import devig, margin
from .. import matchgate as _gate
from .. import matchid as _matchid
from ..config import CORE_LINES, DECISION_BOOK, DECISION_EXCLUDED_BOOKS, FAIR_PRICE_BOOK, HERE
from ..core.distributions import _mkt_name
from ..core.match import _core_index, core_ctx, core_match, item_stage
from ..core.state import NoCore, _dstr, _me
from ..scope import classify_draw
from .. import junior as _junior
from .. import pick as _pick
from .telegram import _reliable, tg_send
from ..util import _surf_norm, atomic_write, format_warning, journal_locked, parse_start_ts, redact
from ..util import decode_secret as _op_decode_key


# ---------- OddsPapi: кефи букмекера для кандидатів ----------
# Ключ: файл .oddspapi_key поруч із ботом або змінна ODDSPAPI_KEY. Запити йдуть лише для матчів, які вже пройшли відбір,
# щоб не витрачати ліміт. PZBuk в OddsPapi немає. Ролі контор (config.py, B1): кефи ставки лише з DECISION_BOOK (superbet.pl), справедлива ціна лише з
# FAIR_PRICE_BOOK (pinnacle), eFortuna виключена з рішень. Запасних контор НЕМАЄ: якщо Superbet не дає кефів, рішення пропускається.
_OP_URL = "https://api.oddspapi.io/v4"
OP_BASE = os.environ.get("ODDSPAPI_BASE", _OP_URL).rstrip("/")
OP_KEY_FILE = os.path.join(HERE, ".oddspapi_key")
OP_MARKETS_FILE = os.path.join(HERE, "oddspapi_markets.json")
OP_USAGE_FILE = os.path.join(HERE, "oddspapi_usage.json")
OP_LOG = os.path.join(HERE, "odds_oddspapi.csv")
OP_REFS_LOG = os.path.join(HERE, "odds_oddspapi_refs.csv")  # окремі знімки лише Pinnacle без контори рішення
OP_WATCH_FILE = os.path.join(HERE, "oddspapi_watch.json")
OP_FIX_FILE = os.path.join(HERE, "oddspapi_fixtures.json")
OP_TENNIS, OP_BOOKS, OP_MAX, OP_PAUSE = 12, DECISION_BOOK, 25, 1.2
OP_HIST_PAUSE = 5.5              # ліміт частоти /v4/historical-odds: 5 с між запитами (документація)
OP_REF_BOOKS = (FAIR_PRICE_BOOK,)    # справедлива ціна й CLV: пишеться в журнал кефів окремо, у відбір кандидатів і ціни ставки не входить
OP_FIX_FIELDS = ("fixtureId", "participant1Name", "participant2Name", "categoryName", "tournamentName", "startTime")  # format_warning
OP_RECHECK_TRIES = 2         # recheck: стільки невдалих запитів кефів на матч, після чого він вважається перевіреним (T-014)
OP_MONTH_CAP = 240           # ВНУТРІШНЯ безпечна стеля проєкту на місяць (безкоштовний ключ: 250); --oddspapi-month-cap. Діє разом із реальним лімітом провайдера
# ---- Облік квоти. Документація OddsPapi «Requests & Quota»: кожен виклик платного ендпоінта = 1 запит незалежно від відповіді;
# /v4/historical-odds і /v4/account безкоштовні. Джерело істини — /v4/account (request_count, request_limit); локальний лічильник лише доповнює його.
OP_FREE_PATHS = frozenset(("historical-odds", "account"))   # безкоштовність визначає шлях, а не прапорець виклику
OP_LOCK_FILE = os.path.join(HERE, "oddspapi_usage.lock")   # блокування між процесами для читання-резерву-запису лічильника
OP_SYNC_TTL_S = 300          # знімок /v4/account вважається свіжим 5 хв; далі перед платним запитом звіряємось знову
OP_PROVIDER_MARGIN = 10      # безпечна межа не вища за реальний ліміт провайдера мінус цей запас
OP_PENDING_STALE_S = 900     # резерв без завершення довше 15 хв = процес упав посеред запиту: запит лишається врахованим як «невідомий»
OP_LOCK_TIMEOUT_S = 120.0


class OddsApiError(Exception):
    pass


class QuotaUnavailable(OddsApiError):
    """Реальну квоту перевірити неможливо: платний запит не надсилається (fail-closed)."""


def decision_books(raw):
    """Контори, з яких беруться кефи ставки. -> (список, зауваження). Лише DECISION_BOOK: виключені (eFortuna) й будь-які інші слаги відкидаються,
    бо перелік «за порядком переваги» означав би приховане перемикання контори. Порожній список = кефів ставки немає (рішення пропускається)."""
    want = [b.strip().lower() for b in str(raw or DECISION_BOOK).split(",") if b.strip()]
    notes = []
    for b in want:
        if b in DECISION_EXCLUDED_BOOKS:
            notes.append(f"{b}: виключена з рішень")
        elif b != DECISION_BOOK:
            notes.append(f"{b}: не є книгою рішення ({DECISION_BOOK}); запасних контор немає")
    return ([DECISION_BOOK] if DECISION_BOOK in want else []), notes


def _op_key():
    k = os.environ.get("ODDSPAPI_KEY", "").strip()
    if not k and os.path.exists(OP_KEY_FILE):
        with open(OP_KEY_FILE, "rb") as f:
            k = _op_decode_key(f.read())
    return k


def _usage_load():
    try:
        with open(OP_USAGE_FILE) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _usage_save(d):
    tmp = OP_USAGE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f)
    os.replace(tmp, OP_USAGE_FILE)


def _keys(today=None):
    today = today or datetime.date.today()
    return today.strftime("%Y-%m"), "d:" + today.isoformat()


def _usage_lock():
    from ..util import file_lock
    return file_lock(OP_LOCK_FILE, OP_LOCK_TIMEOUT_S)


def _op_usage(add=0, day=False):
    """Локальний лічильник запитів цього місяця (day=True: сьогодні). Це НЕ реальна квота (див. _quota_state); лише доповнює /v4/account."""
    mon, dk = _keys()
    if not add:
        d = _usage_load()
        return d.get(dk if day else mon, 0)
    with _usage_lock():
        d = _usage_load()
        d[mon] = d.get(mon, 0) + add
        d[dk] = d.get(dk, 0) + add
        d = {k: v for k, v in d.items() if not k.startswith("d:") or k[2:9] == mon}
        try:
            _usage_save(d)
        except OSError as e:                  # запит уже зроблено; без запису лічильник занижений — про це треба знати
            print(f"⚠ Лічильник запитів OddsPapi не збережено ({e}): квота за місяць може бути занижена", file=sys.stderr)
    return d.get(dk if day else mon, 0)


def _effective(d, mon):
    """-> (ефективне використання, знімок /v4/account цього місяця або None). Консервативно: max(локальний, реальний + локальні запити після знімка).
    Реальне значення локальний лічильник ніколи не зменшує."""
    local = d.get(mon, 0)
    s = d.get("sync") if isinstance(d.get("sync"), dict) and d["sync"].get("month") == mon else None
    if not s:
        return local, None
    return max(local, s["api_used"] + max(0, local - s["local_at_sync"])), s


def _safe_cap(s):
    """Безпечна межа: внутрішня стеля проєкту, але не вища за реальний ліміт провайдера мінус запас."""
    cap = OP_MONTH_CAP
    if s and isinstance(s.get("api_limit"), int):
        cap = min(cap, s["api_limit"] - OP_PROVIDER_MARGIN)
    return max(cap, 0)


def _op_account_fetch() -> dict:
    """Безкоштовний /v4/account (у квоту не рахується). -> {limit, used, plan, live_odds_books, superbet_live}. Будь-яка неточність -> QuotaUnavailable.
    Поля взято з фактичної відповіді: subscriptions[].is_active, request_limit, request_count, plan, bookmakers.<slug>.has_live_odds."""
    import time as _t
    import urllib.parse as _up
    if OP_BASE != _OP_URL:
        raise QuotaUnavailable("недопустима адреса ODDSPAPI_BASE")
    key = _op_key()
    if not key:
        raise QuotaUnavailable(f"немає ключа: запиши його у файл {os.path.basename(OP_KEY_FILE)} поруч із ботом")
    req = urllib.request.Request(OP_BASE + "/account?" + _up.urlencode({"apiKey": key}),
                                 headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) itf-bot/0.6", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=45) as r:
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise QuotaUnavailable(f"квоту неможливо перевірити (/v4/account: HTTP {e.code}); платний запит не надіслано")
    except (urllib.error.URLError, OSError) as e:
        # той самий текст, що й раніше для платного запиту без зв'язку: мережі немає, запит не надіслано
        raise QuotaUnavailable("немає зв'язку: " + redact(getattr(e, "reason", e), key))
    _t.sleep(OP_PAUSE)
    try:
        d = json.loads(raw)
    except ValueError:
        raise QuotaUnavailable("квоту неможливо перевірити: /v4/account повернув не JSON; платний запит не надіслано")
    subs = [s for s in (d.get("subscriptions") or []) if isinstance(s, dict)] if isinstance(d, dict) else []
    act = [s for s in subs if s.get("is_active") is True]
    if len(act) != 1:
        raise QuotaUnavailable(f"квоту неможливо перевірити: активних підписок у /v4/account {len(act)} замість 1; платний запит не надіслано")
    s = act[0]
    lim, used = s.get("request_limit"), s.get("request_count")
    if not isinstance(lim, int) or isinstance(lim, bool) or not isinstance(used, int) or isinstance(used, bool) or lim <= 0 or used < 0:
        raise QuotaUnavailable("квоту неможливо перевірити: у /v4/account немає коректних request_limit/request_count; платний запит не надіслано")
    books = s.get("bookmakers") if isinstance(s.get("bookmakers"), dict) else {}
    return {"limit": lim, "used": used, "plan": s.get("plan"), "live_odds_books": sum(1 for b in books.values() if isinstance(b, dict) and b.get("has_live_odds")),
            "superbet_live": (books.get(DECISION_BOOK) or {}).get("has_live_odds")}


def _recover_pending(d, now):
    """Резерви процесів, що впали посеред запиту: запит уже врахований у лічильнику, переносимо його в «невідомий результат»."""
    pend = d.get("pending") if isinstance(d.get("pending"), dict) else {}
    stale = [t for t, v in pend.items() if now - float((v or {}).get("ts", 0)) > OP_PENDING_STALE_S]
    for t in stale:
        mon = (pend[t] or {}).get("month") or _keys()[0]
        d["uncertain:" + mon] = d.get("uncertain:" + mon, 0) + 1
        del pend[t]
    d["pending"] = pend
    return len(stale)


def _sync(d, mon, now, force=False):
    s = d.get("sync") if isinstance(d.get("sync"), dict) else None
    if force or not s or s.get("month") != mon or now - float(s.get("ts", 0)) > OP_SYNC_TTL_S:
        acc = _op_account_fetch()
        prev_eff, prev_s = _effective(d, mon)
        prev_rep = (prev_s or {}).get("api_reported", (prev_s or {}).get("api_used"))
        if prev_rep is not None and acc["used"] < prev_rep:
            base, reset = acc["used"], True   # лічильник провайдера всередині його місяця лише зростає: спад = скидання квоти (інший часовий пояс скидання)
        else:
            base, reset = max(acc["used"], prev_eff), False      # інакше не зменшуємо: API може ще не врахувати щойно надіслані запити
        d["sync"] = {"month": mon, "api_used": base, "api_reported": acc["used"], "api_limit": acc["limit"], "plan": acc["plan"], "ts": now,
                     "local_at_sync": d.get(mon, 0), "provider_reset_seen": reset,
                     "live_odds_books": acc["live_odds_books"], "superbet_live": acc["superbet_live"]}
    return d["sync"]


def _quota_reserve(path, now=None):
    """Резерв одного платного запиту ПІД блокуванням: звірка з /v4/account (якщо знімок старий), ефективне використання, перевірка межі, +1 до лічильника,
    запис резерву. Лише потім запит. Межу перевищено або квоту не перевірено -> OddsApiError, запит не надсилається. -> токен резерву."""
    import time as _t
    import uuid
    now = _t.time() if now is None else now
    mon, dk = _keys()
    with _usage_lock():
        d = _usage_load()
        _recover_pending(d, now)
        eff0, s0 = _effective(d, mon)
        fresh = bool(s0) and now - float(s0.get("ts", 0)) <= OP_SYNC_TTL_S
        if d.get(mon, 0) + 1 > _safe_cap(s0) or (fresh and eff0 + 1 > _safe_cap(s0)):   # за межею без звірки (локально або за свіжим знімком): мережа не потрібна;
            # застарілий знімок «вичерпано» не блокує назавжди: його перевіряє нова звірка (квота могла скинутись)
            raise OddsApiError(f"місячна стеля вичерпана: використано {eff0} (локально {d.get(mon, 0)}), безпечна межа {_safe_cap(s0)}; нова з 1-го числа")
        _sync(d, mon, now)
        eff, s = _effective(d, mon)
        cap = _safe_cap(s)
        if eff + 1 > cap:
            _usage_save(d)
            raise OddsApiError(f"місячна стеля вичерпана: використано {eff} (реально за /v4/account {s['api_used']}, локально {d.get(mon, 0)}), "
                               f"безпечна межа {cap} з ліміту провайдера {s['api_limit']}; нова з 1-го числа")
        d[mon] = d.get(mon, 0) + 1
        d[dk] = d.get(dk, 0) + 1
        d = {k: v for k, v in d.items() if not k.startswith("d:") or k[2:9] == mon}
        tok = uuid.uuid4().hex
        d.setdefault("pending", {})[tok] = {"ts": now, "path": path, "month": mon}
        _usage_save(d)
    return tok


def _quota_finish(tok, outcome):
    """Після запиту: ok | error (провайдер відповів помилкою: запит урахований) | uncertain (тайм-аут/обрив: невідомо, чи врахований; лічильник не зменшуємо)
    | limit (провайдер каже, що квоту вичерпано: блокуємо до кінця місяця)."""
    with _usage_lock():
        d = _usage_load()
        info = (d.get("pending") or {}).pop(tok, None) or {}
        mon = info.get("month") or _keys()[0]
        if outcome == "uncertain":
            d["uncertain:" + mon] = d.get("uncertain:" + mon, 0) + 1
        if outcome == "limit" and isinstance(d.get("sync"), dict) and d["sync"].get("month") == mon:
            d["sync"]["api_used"] = max(d["sync"]["api_used"], d["sync"]["api_limit"])
            d["sync"]["local_at_sync"] = d.get(mon, 0)
        _usage_save(d)


def quota_status(sync=True):
    """Стан квоти для показу й планування: ліміт провайдера, внутрішня стеля, реально використано, локально, у резерві, ефективно, доступно.
    sync=True звіряється з /v4/account (безкоштовно); недоступність -> QuotaUnavailable (нічого не вгадується)."""
    import time as _t
    now = _t.time()
    mon, _ = _keys()
    with _usage_lock():
        d = _usage_load()
        _recover_pending(d, now)
        if sync:
            _sync(d, mon, now, force=True)
            _usage_save(d)
        eff, s = _effective(d, mon)
    cap = _safe_cap(s)
    return {"month": mon, "provider_limit": (s or {}).get("api_limit"), "project_cap": OP_MONTH_CAP, "safe_cap": cap,
            "api_used": (s or {}).get("api_reported", (s or {}).get("api_used")),
            "local_used": d.get(mon, 0), "reserved": len(d.get("pending") or {}), "uncertain": d.get("uncertain:" + mon, 0), "effective_used": eff,
            "available": max(0, cap - eff), "synced_at": (s or {}).get("ts"), "plan": (s or {}).get("plan"),
            "live_odds_books": (s or {}).get("live_odds_books"), "superbet_live": (s or {}).get("superbet_live")}


def _op_budget_today():
    """Скільки запитів ще можна сьогодні, щоб безпечної межі вистачило до кінця місяця. Без мережі: за ефективним використанням з останнього знімка
    /v4/account і локального лічильника. Це планування; жорстку межу тримає _quota_reserve перед кожним платним запитом."""
    today = datetime.date.today()
    nxt = (today.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
    days_left = (nxt - today).days
    mon, dk = _keys(today)
    d = _usage_load()
    used_m, s = _effective(d, mon)
    used_d = d.get(dk, 0)
    cap = _safe_cap(s)
    per_day = (cap - (used_m - used_d)) // max(days_left, 1)
    return max(0, min(cap - used_m, per_day - used_d))


def _op_set_cap(a: object) -> None:
    global OP_MONTH_CAP
    v = getattr(a, "oddspapi_month_cap", None)
    if v is not None:
        OP_MONTH_CAP = max(0, int(v))


def _op_get(path: str, *, _budget: dict | None = None, **params: object) -> object:
    """Один запит до OddsPapi. Ключ ніколи не потрапляє в текст помилки.
    Платний шлях (усе, крім OP_FREE_PATHS) іде лише через _quota_reserve -> запит -> _quota_finish. Прапорець _free ігнорується: безкоштовність
    визначає шлях. Тайм-аут/обрив не повторюється автоматично (невідомо, чи провайдер урахував запит); 429 REQUEST_LIMIT_EXCEEDED не повторюється."""
    import time as _t
    import urllib.parse as _up
    if OP_BASE != _OP_URL:
        raise OddsApiError("недопустима адреса ODDSPAPI_BASE")
    params.pop("_free", None)
    free = path in OP_FREE_PATHS
    key = _op_key()
    if not key:
        raise OddsApiError(f"немає ключа: запиши його у файл {os.path.basename(OP_KEY_FILE)} поруч із ботом")
    q = dict(params)
    q["apiKey"] = key
    req = urllib.request.Request(OP_BASE + "/" + path + "?" + _up.urlencode(q),
                                 headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) itf-bot/0.6", "Accept": "application/json"})
    for attempt in range(3):
        if _budget is not None and _budget["left"] <= 0:
            raise OddsApiError("вичерпано ліміт запитів на кефи за запуск")
        tok = None if free else _quota_reserve(path)
        if _budget is not None:
            _budget["left"] -= 1
            _budget["asked"] += 1
        outcome = "uncertain"                       # якщо щось незвичне перерве виконання, запит лишається врахованим як «невідомий»
        try:
            try:
                with urllib.request.urlopen(req, timeout=45) as r:
                    raw = r.read().decode("utf-8", "replace")
                outcome = "ok"
            except urllib.error.HTTPError as e:
                body = redact(e.read().decode("utf-8", "replace"), key)[:200]
                limit_hit = "REQUEST_LIMIT_EXCEEDED" in body
                outcome = "limit" if limit_hit else "error"
                if limit_hit:
                    raise OddsApiError("квоту провайдера вичерпано (HTTP 429 REQUEST_LIMIT_EXCEEDED); платні запити заблоковано до 1-го числа")
                if e.code == 429 and attempt < 2 and (_budget is None or _budget["left"] > 0):
                    _t.sleep(7.0)
                    continue
                if e.code in (401, 403):
                    raise OddsApiError(f"ключ не прийнято або план не дає цього запиту (HTTP {e.code})")
                raise OddsApiError(f"HTTP {e.code} {body}")
            except (urllib.error.URLError, OSError, http.client.HTTPException) as e:   # HTTPException: обрив під час читання (IncompleteRead)
                outcome = "uncertain"
                raise OddsApiError("немає зв'язку: " + redact(getattr(e, "reason", e), key))
        finally:
            if tok is not None:
                _quota_finish(tok, outcome)
        _t.sleep(OP_HIST_PAUSE if path == "historical-odds" else OP_PAUSE)
        try:
            return json.loads(raw)
        except ValueError:
            raise OddsApiError("відповідь не JSON")
    raise OddsApiError("ліміт частоти запитів")


def _op_list(data, *keys):
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for k in keys + ("data", "items", "results"):
            v = data.get(k)
            if isinstance(v, list):
                return [x for x in v if isinstance(x, dict)]
    return []


def _op_fx(f, key):
    if f.get(key) is not None:
        return f[key]
    for box in ("tournament", "participants", "status", "sport"):
        b = f.get(box)
        if isinstance(b, dict) and b.get(key) is not None:
            return b[key]
    return None


def _op_norm(s):
    return re.sub(r"[^a-z0-9 ]+", " ", str(s or "").lower()).strip()


def _op_market_map(cat):
    """Каталог ринків тенісу -> {marketId: тотал геймів матчу (лінія, номер виходу «менше») або переможець матчу}."""
    mk = {}
    for m in cat:
        mid = m.get("marketId")
        if mid is None:
            continue
        name, per, mtype = _op_norm(m.get("marketName")), _op_norm(m.get("period")), _op_norm(m.get("marketType"))
        full = per in ("result", "fulltime", "match", "ft", "")
        set1 = per in ("p1", "set1", "1st set", "first set") or "first set" in name or "1st set" in name or "set 1" in name
        side = any(w in name for w in ("player", "participant", "team", "home", "away", "odd", "even", "tie", "break"))
        outs = [o for o in (m.get("outcomes") or []) if isinstance(o, dict)]
        if str(mid) == "121" or (full and name in ("winner", "match winner", "moneyline")):
            o1 = o2 = None
            for o in outs:
                nm = _op_norm(o.get("outcomeName"))
                if nm in ("1", "home", "player 1", "participant 1", "p1", "w1"):
                    o1 = o.get("outcomeId")
                elif nm in ("2", "away", "player 2", "participant 2", "p2", "w2"):
                    o2 = o.get("outcomeId")
            if o1 is not None and o2 is not None:           # сторони мають бути названі однозначно, інакше кеф на перемогу не беремо
                mk[str(mid)] = {"fam": "ml", "o1": o1, "o2": o2}
            continue
        if not ((("total" in name and "game" in name) or mtype == "totals games") and not side and not set1 and full and "set" not in name):
            continue
        try:
            line = float(m.get("handicap"))
        except (TypeError, ValueError):
            continue
        under, other, guessed = None, None, False
        for o in outs:
            nm = _op_norm(o.get("outcomeName"))
            if nm.startswith("under") or nm == "u":
                under = o.get("outcomeId")
            elif nm.startswith("over") or nm == "o":
                other = o.get("outcomeId")                      # «більше» потрібне для окремого збереження другого боку й де-віга
        if under is None and len(outs) == 2:         # виходи без назв «більше / менше»: беремо другий і перевіряємо напрямок за кефами
            ids = sorted((o.get("outcomeId") for o in outs), key=str)
            under, other, guessed = ids[1], ids[0], True
        if under is not None:
            mk[str(mid)] = {"fam": "tot", "line": line, "under": under, "other": other, "guessed": guessed}
    return mk


def _op_markets():
    """Каталог ринків з кешем у файлі на 7 днів (щоб не витрачати запит щоразу)."""
    import time as _t
    cat = None
    if os.path.exists(OP_MARKETS_FILE) and _t.time() - os.path.getmtime(OP_MARKETS_FILE) < 7 * 86400:
        try:
            with open(OP_MARKETS_FILE, encoding="utf-8") as f:
                cat = json.load(f)
        except (OSError, ValueError):
            cat = None
    if not cat:
        cat = _op_list(_op_get("markets", sportId=OP_TENNIS), "markets")
        if cat:
            with atomic_write(OP_MARKETS_FILE, "w", encoding="utf-8") as f:
                json.dump(cat, f)
    return _op_market_map(cat)


def _op_ts(f):
    v = _op_fx(f, "startTime")
    try:
        if isinstance(v, (int, float)):
            return float(v) / (1000.0 if v > 1e11 else 1.0)
        if isinstance(v, str):
            d = datetime.datetime.fromisoformat(v.replace("Z", "+00:00"))
            return (d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)).timestamp()
    except (ValueError, OverflowError):
        pass
    return None


def _op_day(f):
    v = _op_fx(f, "startTime")
    try:
        if isinstance(v, (int, float)):
            return datetime.datetime.fromtimestamp(float(v) / (1000.0 if v > 1e11 else 1.0), datetime.timezone.utc).date().toordinal()
        if isinstance(v, str):
            d = datetime.datetime.fromisoformat(v.replace("Z", "+00:00"))
            if d.tzinfo is None:
                d = d.replace(tzinfo=datetime.timezone.utc)
            return d.astimezone(datetime.timezone.utc).date().toordinal()
    except (ValueError, OverflowError, OSError):
        pass
    return None


def oddspapi_prepare(day_from: int, day_to: int, a: object) -> dict | None:
    """Один запит на список матчів (і, раз на тиждень, один на каталог ринків). -> стан для oddspapi_quotes або None."""
    _op_set_cap(a)
    limit = getattr(a, "oddspapi_max", None)
    limit = OP_MAX if limit is None else int(limit)
    if limit <= 0 or OP_MONTH_CAP <= 0:
        print("OddsPapi: нульовий бюджет, запитів не витрачено.")
        return None
    books, notes = decision_books(getattr(a, "oddspapi_books", None))
    for n_ in notes:
        print(f"⚠ OddsPapi: {n_}")
    if not books:
        print(f"⚠ OddsPapi: немає контори рішення ({DECISION_BOOK}). Кефів ставки не буде; рішення пропускаються.")
        return None
    iso = lambda d: datetime.date.fromordinal(d).isoformat()
    span = (iso(day_from - 1), iso(day_to + 2))
    fixtures = None
    try:                                     # список матчів живе 3 години: card і core підряд не витрачають запит двічі
        with open(OP_FIX_FILE, encoding="utf-8") as f:
            c = json.load(f)
        import time as _t
        if c.get("span") == list(span) and _t.time() - c.get("ts", 0) < 3 * 3600 and c["fx"]:   # порожній список — не кеш
            fixtures = c["fx"]
    except (OSError, ValueError, KeyError, TypeError):
        fixtures = None
    if fixtures is None and _op_budget_today() < 1:
        print(f"⚠ OddsPapi: денний бюджет запитів вичерпано ({_op_usage(day=True)} сьогодні, {_op_usage()} з {OP_MONTH_CAP} за місяць). Продовжую без кефів.")
        return None
    try:
        mk = _op_markets()
        if fixtures is None:
            fixtures = _op_list(_op_get("fixtures", sportId=OP_TENNIS, **{"from": span[0], "to": span[1]}), "fixtures")
            warn = format_warning(fixtures, OP_FIX_FIELDS, "OddsPapi, список матчей", get=_op_fx)
            if warn:
                print(warn)
            try:
                import time as _t
                if fixtures:                      # порожній список (збій постачальника) не закріплюємо на 3 години
                    with atomic_write(OP_FIX_FILE, "w", encoding="utf-8") as f:
                        json.dump({"span": list(span), "ts": _t.time(), "fx": fixtures}, f)
            except OSError as e:              # кеш: без нього наступний запуск лише повторить запит
                print(f"⚠ Кеш матчів OddsPapi не збережено ({e})", file=sys.stderr)
    except OddsApiError as e:
        print(f"⚠ OddsPapi: {e}. Продовжую без кефів.")
        return None
    fx = []
    for f in fixtures:
        cat = str(_op_fx(f, "categoryName") or "").lower()
        p1, p2 = str(_op_fx(f, "participant1Name") or ""), str(_op_fx(f, "participant2Name") or "")
        if "itf" in cat and "women" in cat and p1 and p2 and "/" not in p1 and "/" not in p2:
            tname = str(_op_fx(f, "tournamentName") or "")
            fx.append({"id": _op_fx(f, "fixtureId"), "p1": p1, "p2": p2, "day": _op_day(f), "ts": _op_ts(f),
                       "tname": tname, "draw": classify_draw(None, tname, cat)[0]})
    if not any(v["fam"] == "tot" for v in mk.values()):
        print("⚠ OddsPapi: у каталозі ринків не знайдено тоталу геймів. Продовжую без кефів.")
        return None
    return {"mk": mk, "fx": fx, "books": books, "left": min(limit, _op_budget_today()),
            "asked": 0, "found": 0, "low": 0, "nofix": 0, "skipped": 0, "err": "", "amb": 0, "rej": 0, "verified": 0, "review": []}


def _op_price(market: dict, oid: object) -> float | None:
    try:
        node = market["outcomes"][str(oid)]["players"]["0"]
    except (KeyError, TypeError):
        return None
    if isinstance(node, list):
        node = node[0] if node else None
    if not isinstance(node, dict) or node.get("active") is False:
        return None
    try:
        p = float(node.get("price"))
    except (TypeError, ValueError):
        return None
    return p if math.isfinite(p) and p > 1.0 else None


def _xref_view(op):
    """Стан match_xref (для рівня VERIFIED), один раз на запуск. Пошкоджений журнал = без ручних підтверджень, а не збій."""
    if "_xref" not in op:
        try:
            op["_xref"] = _matchid.load()
        except (OSError, ValueError):
            op["_xref"] = None
    return op["_xref"]


def oddspapi_quotes(op, day, ts=None, match=None):
    """Кефи на матч: один запит. -> None (матчу немає, неоднозначно, відхилено або помилка) або словник:
    {"quoted": [("U", лінія, кеф)], "odds12", "book", "all", "fix", "swap", "skip" (бюджет вичерпано), "others", "gate"}.
    match = {"names": [(п1, п2), ...] (повне ім'я з бази першим), "tournament", "stage_flag", "stage_texts", "key": (джерело, id)}: без нього матч не
    зіставляється (fail-closed). Далі йдуть тільки EXACT і VERIFIED; AMBIGUOUS іде в чергу
    ручної перевірки (op["review"]), REJECTED відкидається; запит кефів у обох випадках НЕ виконується."""
    if not match or not match.get("names"):
        op["amb"] += 1
        op["review"].append("немає імен/часу для строгого зіставлення матчу")
        return None
    r = _gate.match_fixture(op["fx"], match["names"], ts, match.get("tournament"), day=day, stage_flag=match.get("stage_flag"),
                            stage_texts=match.get("stage_texts") or (), key=match.get("key"), view=_xref_view(op))
    if not _gate.passes(r["state"]):
        if r["state"] == _gate.AMBIGUOUS:
            op["amb"] += 1
            op["review"].append(f"{match['names'][0][0]} — {match['names'][0][1]}: " + "; ".join(r["reasons"]))
        else:
            op["rej"] += 1
            op["nofix"] += 1
        return None
    op["verified"] += r["state"] == _gate.VERIFIED
    f, swap = r["fixture"], r["swap"]
    if op["left"] <= 0:
        op["skipped"] += 1
        return {"quoted": [], "odds12": None, "book": "", "all": {}, "fix": f, "swap": swap, "skip": True, "others": {}, "gate": r["state"]}
    g = _op_board(op, f, swap)
    if g is not None:
        g["gate"] = r["state"]
    return g


def _op_book_full(mk, books, slug):
    """Тотали «менше» {лінія: кеф}, кефи на перемогу (1, 2) і тотали «більше» {лінія: кеф} однієї контори в порядку OddsPapi, або None.
    «Більше» зберігається окремо: без нього неможливий де-віг тоталу. Якщо напрямок «менше» не підтверджено, «більше» теж порожнє."""
    bk = books.get(slug) if isinstance(books.get(slug), dict) else None
    if bk is None or bk.get("suspended") is True or bk.get("bookmakerIsActive") is False:        # контора призупинена/неактивна: кефів немає, а не «старі»
        return None
    mkts = bk.get("markets")
    if not isinstance(mkts, dict):
        return None
    under, alt, ml, guessed = {}, {}, None, False
    for mid, m in mkts.items():
        info = mk.get(str(mid))
        if not info or not isinstance(m, dict) or m.get("marketActive") is False:                   # призупинений ринок пропускається
            continue
        if info["fam"] == "tot":
            p = _op_price(m, info["under"])
            if p:
                under[info["line"]] = p
                guessed = guessed or info["guessed"]
            p = _op_price(m, info["other"]) if info["other"] is not None else None
            if p:
                alt[info["line"]] = p
        else:
            p1, p2 = _op_price(m, info["o1"]), _op_price(m, info["o2"])
            if p1 and p2:
                ml = (p1, p2)
    # Захист від переплутаних сторін: кеф на «менше» мусить рости, коли лінія нижча. Якщо навпаки, це кефи на «більше».
    ls = sorted(under)
    up = sum(1 for x, y in zip(ls, ls[1:]) if under[x] < under[y] - 1e-9)
    down = sum(1 for x, y in zip(ls, ls[1:]) if under[x] > under[y] + 1e-9)
    over = alt
    if up > down and guessed and len(alt) == len(under):
        under, over = alt, under
    elif up > down or (guessed and len(ls) < 2):
        under, over = {}, {}
    return (under, ml, over) if (under or ml) else None


def _op_fair(under, over):
    """Справедлива ціна Pinnacle за спільними лініями (обидва боки одного ринку): {лінія: {...}}. Цілі лінії мають push: p_under без нього наближена (push_possible)."""
    fair = {}
    for L in sorted(set(under or {}) & set(over or {})):
        pair = [under[L], over[L]]
        try:
            fair[L] = {"pin_under": under[L], "pin_over": over[L], "p_under_prop": devig(pair, "proportional")[0],
                       "p_under_power": devig(pair, "power")[0], "margin": margin(pair), "push_possible": float(L) == int(L)}
        except ValueError:
            continue
    return fair


def _op_board(op: dict, f: dict, swap: bool) -> dict | None:
    """Один запит кефів на матч f. Кефи ставки беруться ЛИШЕ з DECISION_BOOK (op["books"] = [superbet.pl]); якщо вона не дає тоталів, кефів ставки немає
    (запасної контори немає, прихованого перемикання немає). Pinnacle розбирається окремо як справедлива ціна (g["fair"], g["refs"])."""
    try:
        odds = _op_get("odds", fixtureId=f["id"], _budget=op)
    except OddsApiError as e:
        op["err"] = str(e)
        return None
    books = odds.get("bookmakerOdds") if isinstance(odds, dict) else None
    known = isinstance(odds, dict) and ("bookmakers" in odds or "bookmakerOdds" in odds)
    op["fmt_ok" if known else "fmt_bad"] = op.get("fmt_ok" if known else "fmt_bad", 0) + 1   # формат: _op_fmt_note
    if not isinstance(books, dict):
        books = odds.get("bookmakers") if isinstance(odds, dict) and isinstance(odds.get("bookmakers"), dict) else {}
    full = {slug: r for slug in op["books"] for r in [_op_book_full(op["mk"], books, slug)] if r}
    refs = {slug: r for slug in OP_REF_BOOKS if slug not in full for r in [_op_book_full(op["mk"], books, slug)] if r}     # справедлива ціна; кефів ставки з неї немає
    fair = _op_fair(refs[FAIR_PRICE_BOOK][0], refs[FAIR_PRICE_BOOK][2]) if FAIR_PRICE_BOOK in refs else {}
    found = [(slug, full[slug][0], full[slug][1]) for slug in op["books"] if slug in full]
    slug, under, ml = found[0] if found else ("", {}, None)
    low = sorted((L, under[L]) for L in CORE_LINES if L in under)
    if found:
        op["found"] += 1
        op["low"] += bool(low)
    g = {"quoted": [("U", L, o) for L, o in low], "odds12": ((ml[1], ml[0]) if swap else ml) if ml else None,
         "book": slug, "all": under, "fix": f, "swap": swap, "ml_raw": ml, "others": {},
         "over": full[slug][2] if found else {}, "rows": full, "refs": refs, "fair": fair}
    if not found and not refs:
        return g
    try:
        _op_log(g)
    except OSError as e:                      # журнал кефів зайнятий (Excel) чи диск повний: кефи вже отримано, працюємо далі
        log = OP_LOG if found else OP_REFS_LOG
        print(f"⚠ Кефи OddsPapi не записано в {os.path.basename(log)} ({e})", file=sys.stderr)
    return g


OP_LOG_COLS = ["ts", "fixture", "day", "p1", "p2", "book", "odds1", "odds2", "under_lines", "over_lines", "start_utc", "draw"]


def _op_log_header(path: str | None = None) -> bool:
    """Файл журналу зі старою шапкою (без нових колонок) оновлюється на місці: старі рядки лишаються, нові колонки в них порожні.
    Якщо шапка чужа, старий файл відкладається під іншою назвою, а не псується."""
    path = path or OP_LOG
    if not os.path.exists(path) or not os.path.getsize(path):
        return True
    with open(path, encoding="utf-8") as f:
        cols = f.readline().rstrip("\r\n").split(",")
        if cols == OP_LOG_COLS:
            return False
        rest = f.read()
    if cols == OP_LOG_COLS[:len(cols)]:
        with atomic_write(path, "w", encoding="utf-8", newline="") as f:
            f.write(",".join(OP_LOG_COLS) + "\n" + rest)
        return False
    os.replace(path, path + "." + datetime.datetime.now().strftime("%Y%m%d%H%M%S%f") + ".bak")
    return True


@journal_locked("OP_LOG")
def _op_log(g: dict) -> None:
    """Кожен отриманий кеф із часом спостереження (UTC, секунди), часом старту матчу (UTC) і класом сітки: щоб бачити рух кефів і брати закриття.
    Обидва боки тоталу пишуться окремо (under_lines / over_lines). Довідкова контора (Pinnacle) пишеться окремим рядком і з польськими не змішується."""
    path = OP_LOG if g["book"] else OP_REFS_LOG
    new = _op_log_header(path)
    f_ = g["fix"]
    now_utc = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    start_utc = datetime.datetime.fromtimestamp(f_["ts"], datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if f_.get("ts") else ""
    day = _dstr(f_["day"]) if f_["day"] else ""
    draw = f_.get("draw") or "UNKNOWN"
    fmt = lambda d: " ".join(f"{L:g}@{o:g}" for L, o in sorted((d or {}).items()))
    rows = [(g["book"], g["ml_raw"], g["all"], g.get("over"))] if g["book"] else []
    if g.get("rows"):
        rows += [(s_, v_[1], v_[0], v_[2]) for s_, v_ in g["rows"].items() if s_ != g["book"]]
    else:
        rows += [(s_, None, u_, None) for s_, u_ in (g.get("others") or {}).items()]
    rows += [(s_, v_[1], v_[0], v_[2]) for s_, v_ in (g.get("refs") or {}).items()]
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(OP_LOG_COLS)
        for book, ml, under, over in rows:
            w.writerow([now_utc, f_["id"], day, f_["p1"], f_["p2"], book, ml[0] if ml else "", ml[1] if ml else "", fmt(under), fmt(over), start_utc, draw])


def _op_fmt_note(op: dict) -> str | None:
    """Формат відповіді на кефи змінився, лише якщо bookmakerOdds/bookmakers немає в ЖОДНІЙ відповіді запуску: матч без кефів
    OddsPapi віддає без цих полів (09.12.2026: попередження при 3 кандидатах з кефами). Менше 3 відповідей (recheck, card)
    не відрізнити від матчів, з яких контора зняла кефи, — мовчимо."""
    if op.get("fmt_bad", 0) >= 3 and not op.get("fmt_ok"):
        return (f"⚠ OddsPapi: у жодній з {op['fmt_bad']} відповідей на кефи немає bookmakerOdds/bookmakers. "
                "Формат відповіді, мабуть, змінився: кефів не буде.")
    return None


def _op_report(op):
    if not op:
        return
    note = _op_fmt_note(op)
    q = quota_status(sync=False)
    print(f"OddsPapi ({', '.join(op['books'])}): запитів на кефи {op['asked']}, сьогодні {_op_usage(day=True)}, за місяць ефективно {q['effective_used']} "
          f"(реально за /v4/account {q['api_used']}, локально {q['local_used']}), безпечна межа {q['safe_cap']} | "
          f"кандидатів з кефами {op['found']}, з лініями 13.5–18.5: {op['low']}"
          + (f" | не знайдено в OddsPapi: {op['nofix']}" if op["nofix"] else "")
          + (f" | ІДЕНТИЧНІСТЬ: потребує ручної перевірки {op['amb']} (кефи не взято; `tools/xref_tool.py report`), відхилено {op['rej']}" if op.get("amb") or op.get("rej") else "")
          + (f" | без кефів через денний бюджет: {op['skipped']} (їх перевірить recheck ближче до старту)" if op["skipped"] else "")
          + (f" | помилка: {op['err']}" if op["err"] else "") + (f" | {note}" if note else ""))


def odds_test_cmd(a):
    """Перевірка ключа OddsPapi: один запит."""
    _op_set_cap(a)
    if _op_key() in ("ТВІЙ_КЛЮЧ", "СЮДИ_ВСТАВ_КЛЮЧ_З_ODDSPAPI"):
        sys.exit("У файлі .oddspapi_key записано слово-заглушку, а не ключ. Запиши ключ так:\n"
                 '  read -s -P "Ключ: " k; echo $k > ~/itf_bot/.oddspapi_key; set -e k')
    try:
        books = _op_list(_op_get("bookmakers"), "bookmakers")
    except OddsApiError as e:
        sys.exit(f"OddsPapi: {e}")
    slugs = {str(b.get("slug") or b.get("bookmaker") or "") for b in books}
    want = [b.strip() for b in str(a.oddspapi_books or OP_BOOKS).split(",") if b.strip()]
    print(f"Ключ працює. Контор у OddsPapi: {len(slugs)}. " + ", ".join(f"{b}: {'є' if b in slugs else 'НЕМАЄ'}" for b in want))
    q = quota_status(sync=False)
    print(f"Квота: реально використано {q['api_used']} з ліміту провайдера {q['provider_limit']} (за /v4/account), локальний лічильник {q['local_used']}, "
          f"ефективно {q['effective_used']}; безпечна межа {q['safe_cap']} (стеля проєкту {OP_MONTH_CAP}), доступно {q['available']}. "
          f"Сьогодні запитів {_op_usage(day=True)}; на сьогодні ще можна: {_op_budget_today()}.")


# ---------- спостереження за кандидатами: повторна перевірка кефів ближче до старту ----------
def _start_ts(it: dict) -> float | None:
    return parse_start_ts(it.get("startTime"))


def _op_watch_item(g: dict, it: dict, h: str, w_: str, n1: str, n2: str, s1: str, s2: str, q: bool,
                   day: int, when: str, ev: dict) -> dict:
    f = g["fix"]
    return {"fid": f["id"], "p1": f["p1"], "p2": f["p2"], "fday": f["day"], "swap": bool(g.get("swap")),
            "fts": f.get("ts"), "draw": f.get("draw"),
            "h": h, "w": w_, "n1": n1, "n2": n2, "s1": s1, "s2": s2, "q": bool(q), "qk": item_stage(it)[1], "surf": _surf_norm(it.get("surface")),
            "day": day, "start": _start_ts(it) or f.get("ts"), "when": when, "t": str(it.get("tournament", "")), "score": round(ev["score"], 1),
            "best": bool(ev["best"]), "book": g.get("book", ""), "lines": {f"{k:g}": v for k, v in (g.get("all") or {}).items()},
            "checked": "" if g.get("skip") else datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), "rechecked": ""}


def _op_watch_load() -> dict:
    try:
        with open(OP_WATCH_FILE, encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict) or not all(isinstance(v, dict) for v in d.values()):
            raise ValueError("невідома структура черги")
        return d
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise SystemExit("Не вдалося прочитати oddspapi_watch.json. Віднови чергу з копії.") from e


@journal_locked("OP_WATCH_FILE")
def _op_watch_save(new: list[dict] | None = None, d: dict | None = None) -> None:
    """Додає кандидатів у файл спостереження; старі (позавчорашні) прибирає. Повторна перевірка вже перевіреного не скидається."""
    d = _op_watch_load() if d is None else d
    for w in new or []:
        old = d.get(str(w["fid"]))
        if old:
            w["rechecked"] = old.get("rechecked", "")
            w["fails"] = old.get("fails", 0)
            w["best"] = w["best"] or old.get("best", False)
            if old.get("pending_tg"):
                pending = old["pending_tg"]
                until = pending["until"]
                if w.get("start") and old.get("start"):
                    until = min(until, w["start"] - (old["start"] - until))
                w["pending_tg"] = dict(pending, until=until)
        d[str(w["fid"])] = w
    today = datetime.date.today().toordinal()
    d = {k: v for k, v in d.items() if v.get("day", today) >= today - 1}
    try:
        with atomic_write(OP_WATCH_FILE, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
    except OSError as e:                      # без списку recheck не перевірить ці сигнали
        print(f"⚠ Список матчів для recheck не збережено ({e})", file=sys.stderr)


_VERDICT_RU = {"КАНДИДАТ БЕЗ ЦІНИ": "КАНДИДАТ БЕЗ ЦЕНЫ", "КАНДИДАТ, ПЕРЕВІР СУПЕРНИЦЮ": "КАНДИДАТ, ПРОВЕРЬ СОПЕРНИЦУ",
               "СЛАБКИЙ": "СЛАБЫЙ", "НЕ ПРОЙШОВ": "НЕ ПРОШЁЛ", "ВИКЛЮЧЕНО": "ИСКЛЮЧЕНО"}


def _ru_verdict(v: str) -> str:
    """Вердикт ядра (украинский) -> текст для Telegram; сам вердикт и пороги не меняются."""
    return _VERDICT_RU.get(v, v)


def _recheck_bet_text(b: dict, book: str, stake: float | None) -> str:
    """Сообщение Telegram о ставке в recheck (на русском). Процент ожидания — b["e"]: с 09.12.2026 (решение
    владельца) core_match считает его и решение о ставке по P с поправкой calibration, а ставкой становится только
    «меньше» на линии .5 с поправкой (b["cal"]). У других рынков (на случай старых записей) процента нет."""
    name = _mkt_name(b["kind"], b["key"]).replace("менше", "меньше")        # _mkt_name — общий, на украинском
    s = f"✔ СТАВКА: {name} @{b['odds']:.2f} ({book})"
    if b["kind"] == "U" and b.get("cal"):
        s += f", ожидание по откалиброванной вероятности {100 * b['e']:+.0f}%"
    if stake:
        s += f", ставка {stake:.0f} zł"
    return s + "\nПрибыльность правила не подтверждена."


def _deliver_rechecks(d: dict, watches: list[dict]) -> None:
    """Повторюємо лише доставку вже оплаченої перевірки. Кожне повідомлення підтверджуємо окремо."""
    import time

    for w in watches:
        pending = w.get("pending_tg")
        if not pending:
            continue
        if time.time() < pending["until"]:
            ok, reason = tg_send("ITF bot · коэффициенты перед стартом\n\n" + pending["text"]
                                 + "\n\nПроверь коэффициент в своей конторе. Ставки делаешь только ты."
                                 + " Прибыльность правила не подтверждена.")
            if not ok:
                print(f"⚠ Telegram: {redact(reason)}. Повторю доставку за наступного recheck --telegram.",
                      file=sys.stderr)
                continue
        del w["pending_tg"]
        _op_watch_save(d=d)


def _watch_fixture(w: dict) -> dict:
    """Старі записи не мають полів фікстури fts і draw. Для них беремо відомий час і стадію розкладу."""
    draw = w.get("draw") or classify_draw(w.get("q") if w.get("qk", True) else None)[0]
    return {"id": w["fid"], "p1": w["p1"], "p2": w["p2"], "day": w.get("fday"),
            "ts": w.get("fts") or w.get("start"), "draw": draw}


@journal_locked("OP_WATCH_FILE")
def recheck_cmd(a: object) -> None:
    """Кандидати з ранкового відбору, що стартують у найближчі години: ще один запит кефів і вердикт.
    Якщо кеф дійшов до «від», пише СТАВКА (і в Telegram з --telegram). Нічого не ставить."""
    import time as _t
    _op_set_cap(a)
    d = _op_watch_load()
    telegram = getattr(a, "telegram", False)
    if telegram:
        _deliver_rechecks(d, list(d.values()))
    now = _t.time()
    due = [w for w in d.values() if not w.get("rechecked") and w.get("start")
           and 600 < w["start"] - now <= a.hours * 3600]               # і ті, що вранці дали СТАВКУ: перед рішенням EV рахується заново
    if not due:
        nxt = sorted(w["start"] for w in d.values() if w.get("start") and w["start"] - now > a.hours * 3600 and not w.get("rechecked"))
        print(f"Немає кандидатів, що стартують у найближчі {a.hours:g} год і ще не перевірені. Запитів не витрачено."
              + (f" Наступний о {datetime.datetime.fromtimestamp(nxt[0]).strftime('%d.%m %H:%M')}." if nxt else ""))
        return
    budget = min(a.oddspapi_max, _op_budget_today())
    if budget < 1:
        print(f"OddsPapi: денний бюджет запитів вичерпано ({_op_usage(day=True)} сьогодні, {_op_usage()} з {OP_MONTH_CAP} за місяць).")
        return
    try:
        ctx = core_ctx()
    except NoCore as e:
        sys.exit(f"{e} Запусти один раз: {_me()} build")
    _core_index(ctx)
    books, notes = decision_books(a.oddspapi_books)
    for n_ in notes:
        print(f"⚠ OddsPapi: {n_}")
    if not books:
        sys.exit(f"OddsPapi: немає контори рішення ({DECISION_BOOK}); recheck без неї неможливий.")
    try:
        mk = _op_markets()
    except OddsApiError as e:
        sys.exit(f"OddsPapi: {e}")
    op = {"mk": mk, "fx": [], "books": books, "left": budget, "asked": 0, "found": 0, "low": 0, "nofix": 0, "skipped": 0, "err": "", "amb": 0, "rej": 0, "verified": 0, "review": []}
    due.sort(key=lambda w: (w["start"], -w.get("score", 0)))
    msgs, stamp = [], datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    held = 0                               # ставки за правилом, не надіслані в чат як ненадійні
    print(f"Повторна перевірка кефів: кандидатів, що стартують у найближчі {a.hours:g} год: {len(due)}")
    for w in due:
        if op["left"] <= 0:
            op["skipped"] += 1
            continue
        g = _op_board(op, _watch_fixture(w), w.get("swap", False))
        if g is None:                       # запит не вдався (T-014, рішення власника 09.12.2026): повтор у наступному recheck,
            w["fails"] = int(w.get("fails") or 0) + 1                      # але не більше OP_RECHECK_TRIES спроб
            if w["fails"] >= OP_RECHECK_TRIES:
                w["rechecked"] = stamp
            _op_watch_save(d=d)
            print(f"  {w.get('when', '')} | {w.get('t', '')[:24]} | {w.get('p1', '')} — {w.get('p2', '')}: запит кефів не вдався (спроба {w['fails']} з "
                  f"{OP_RECHECK_TRIES}" + (", більше не повторюю)" if w["rechecked"] else ", повторю в наступному recheck)"))
            continue
        w["rechecked"] = stamp
        meta = {"when": w["when"], "t": w["t"], "src": g["book"], "st": (w["s1"], w["s2"])}
        # як ранковий відбір: з юніорськими матчами, захисти за дорослими (junior.evaluate; рішення власника 08.12.2026)
        ev = _junior.evaluate(ctx, w["n1"], w["n2"], w["day"], lambda c, w=w, g=g, meta=meta: core_match(
            c, w["n1"], w["n2"], w["surf"], w["day"], w["q"], w["s1"], w["s2"], g["odds12"], g["quoted"],
            a.tax, a.bankroll, a.min_share, a.min_score, meta, stage_known=w.get("qk", True)))
        was = w.get("lines") or {}
        now_l = {f"{k:g}": v for k, v in (g.get("all") or {}).items()}
        moves = [f"<{L} {was[L]:.2f}→{now_l[L]:.2f}" for L in sorted(now_l, key=float) if L in was and abs(was[L] - now_l[L]) > 0.005]
        lines = " · ".join(f"<{L:g} @{o:.2f}" for _k, L, o in g["quoted"]) or ("ліній 13.5–18.5 немає" + (f" (є {', '.join(sorted(now_l, key=float))})" if now_l else ""))
        print(f"  {w['when']} | {w['t'][:24]}{' [КВАЛ]' if w['q'] else ''} | {ev['fav']} — {ev['dog']}")
        print(f"      {g['book'] or 'кефів немає'}: {lines}" + (f" | рух: {', '.join(moves)}" if moves else "") + f" | {ev['verdict']}")
        w["lines"], w["book"] = now_l, g["book"]
        was_best = bool(w.get("best"))
        w["best"] = bool(ev["best"])
        chat = _reliable(ev, _pick.reliability(ev))      # в чат — те же условия, что утром (12.12.2026); консоль — все
        tg_txt = ""
        if was_best and not ev["best"]:
            txt = f"✘ СИГНАЛ СКАСОВАНО: вранішня ставка більше не проходить перевірку ({ev['verdict']})"
            print("      " + txt)                      # скасування — у чат за будь-якого кольору (09.12.2026)
            tg_txt = f"✘ СИГНАЛ ОТМЕНЁН: утренняя ставка больше не проходит проверку ({_ru_verdict(ev['verdict'])})"
        if ev["best"]:
            b = ev["best"]
            txt = (f"✔ СТАВКА: {_mkt_name(b['kind'], b['key'])} @{b['odds']:.2f} ({g['book']}), "
                   f"очікуваний результат (з поправкою) {100 * b['e']:+.0f}% "
                   f"(песимістично {100 * b['el']:+.0f}%)" + (f", ставка {ev['stake']:.0f} zł" if ev.get("stake") else ""))
            print("      " + txt)
            if chat:
                tg_txt = _recheck_bet_text(b, g["book"], ev.get("stake"))
            else:
                held += 1
                print("      у чат не надсилається: прогноз ненадійний (pick.chat_ok)")
        if tg_txt:
            msgs.append(w)
            if telegram:
                text = f"{w['when']} · {w['t'][:28]}{' [КВАЛ]' if w['q'] else ''}\n{ev['fav']} — {ev['dog']}\n{tg_txt}"
                w["pending_tg"] = {"text": text, "until": w["start"] - (600 if ev["best"] else 0)}
        _op_watch_save(d=d)
    _op_report(op)
    if telegram:
        _deliver_rechecks(d, msgs)
    if not msgs and not held:
        print("Нових ставок за правилом немає.")

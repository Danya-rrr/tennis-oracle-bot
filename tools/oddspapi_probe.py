#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
oddspapi_probe.py - перевірка OddsPapi ПЕРЕД купівлею (на безкоштовному ключі).

Що перевіряє:
  1. чи є PZBuk та інші польські контори у списку;
  2. скільки матчів ITF Women є на найближчі 2 дні і скільки з котировками;
  3. чи є на них тотал геймів, фора геймів, рахунок 1-го сету,
     і чи є НИЗЬКІ лінії тоталу (13.5-18.5), на яких ти граєш;
  4. чи віддає історію котировок по вже зіграних матчах
     (3 дні, 60 днів і рік тому).

Нічого не ставить і нічого не купує. Витрачає до 20 запитів із 250.
Ключ питає сам (ввід прихований), у файли й на екран його не пише.

Запуск:   python3 tools/oddspapi_probe.py
Результат: папка oddspapi_probe_out/ , головний файл - summary.txt
"""
import datetime as dt
import json
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ.get("ODDSPAPI_BASE", "https://api.oddspapi.io/v4").rstrip("/")
OUT = "oddspapi_probe_out"
MAX_REQ = 20
TENNIS = 12
CAT = "itf women"
LOW_LINES = (13.5, 14.5, 15.5, 16.5, 17.5, 18.5)
MAX_BOARDS = 4
KEY_BOOKS = ["pinnacle", "bet365", "superbet.pl", "efortuna.pl"]
PL_WORDS = ("pzbuk", "sts", "superbet", "fortuna", "betclic", "lvbet", "lv bet",
            "totalbet", "betfan", "forbet", "etoto", "fuksiarz", "betters",
            "noblebet", "comeon", "totolotek", "betcris", "go+bet", "admiral")

KEY = ""                     # ключ лише з ODDSPAPI_KEY або .oddspapi_key у корені проєкту (main); у коді ключів немає
N_REQ = 0
LINES_OUT = []


class ApiErr(Exception):
    def __init__(self, code, body):
        Exception.__init__(self, "HTTP %s %s" % (code, body))
        self.code = code
        self.body = body


class Stop(Exception):
    pass


def say(s=""):
    print(s)
    LINES_OUT.append(s)


def _scrub(s):
    return s.replace(KEY, "***") if KEY else s


def save(name, data):
    os.makedirs(OUT, exist_ok=True)
    txt = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=1)
    with open(os.path.join(OUT, name), "w", encoding="utf-8") as f:
        f.write(_scrub(txt))


def get(path, pause=1.2, **params):
    """Один запит. 429 - чекає й пробує ще раз (до 2 разів)."""
    global N_REQ
    q = dict(params)
    q["apiKey"] = KEY
    url = BASE + "/" + path + "?" + urllib.parse.urlencode(q)
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) itf-probe/1.0",
        "Accept": "application/json"})
    OP = _bot_op()
    for attempt in range(3):
        if N_REQ >= MAX_REQ:
            raise Stop("скрипт дійшов до власної межі %d запитів" % MAX_REQ)
        N_REQ += 1
        # B5.1: платний запит лише після резерву в спільному обліку квоти бота (блокування, звірка з /v4/account); не перевірено -> не надсилаємо
        try:
            tok = None if path in OP.OP_FREE_PATHS else OP._quota_reserve(path)
        except OP.OddsApiError as e:
            raise ApiErr(0, "квота: " + _scrub(str(e)))
        outcome = "uncertain"
        try:
            with urllib.request.urlopen(req, timeout=45) as r:
                raw = r.read().decode("utf-8", "replace")
            outcome = "ok"
            time.sleep(pause)
            try:
                return json.loads(raw)
            except ValueError:
                raise ApiErr(200, "відповідь не JSON: " + _scrub(raw[:120]))
        except urllib.error.HTTPError as e:
            body = _scrub(e.read().decode("utf-8", "replace")[:300])
            outcome = "limit" if "REQUEST_LIMIT_EXCEEDED" in body else "error"
            if e.code == 429 and attempt < 2 and outcome != "limit":
                wait = 6.0
                m = re.search(r'"retry(?:Ms|AfterSec)"\s*:\s*([0-9.]+)', body)
                if m:
                    v = float(m.group(1))
                    wait = v / 1000.0 if "retryMs" in body else v
                time.sleep(min(max(wait, 1.0), 30.0) + 0.5)
                continue
            raise ApiErr(e.code, body)
        except (urllib.error.URLError, OSError) as e:
            outcome = "uncertain"                    # без повтору: невідомо, чи провайдер урахував запит
            raise ApiErr(0, _scrub(str(getattr(e, "reason", e))))
        finally:
            if tok is not None:
                OP._quota_finish(tok, outcome)
    raise ApiErr(429, "ліміт частоти, три спроби поспіль")


def _bot_op():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if root not in sys.path:
        sys.path.insert(0, root)
    from itfbot.integrations import oddspapi as OP
    return OP


def as_list(data, *keys):
    """API іноді віддає список, іноді {"data": [...]}."""
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for k in keys + ("data", "items", "results"):
            v = data.get(k)
            if isinstance(v, list):
                return [x for x in v if isinstance(x, dict)]
    return []


def fx(f, key):
    """Поле матчу: плоске (v4) або вкладене (v5)."""
    if key in f and f[key] is not None:
        return f[key]
    for box in ("tournament", "participants", "status", "sport"):
        b = f.get(box)
        if isinstance(b, dict) and b.get(key) is not None:
            return b[key]
    return None


def start_ts(f):
    v = fx(f, "startTime")
    if isinstance(v, (int, float)):
        return float(v) / (1000.0 if v > 1e11 else 1.0)
    if isinstance(v, str):
        try:
            d = dt.datetime.fromisoformat(v.replace("Z", "+00:00"))
            if d.tzinfo is None:
                d = d.replace(tzinfo=dt.timezone.utc)
            return d.timestamp()
        except ValueError:
            return None
    return None


def is_itf_w_singles(f):
    cat = str(fx(f, "categoryName") or "").strip().lower()
    if cat != CAT:
        return False
    a = str(fx(f, "participant1Name") or "")
    b = str(fx(f, "participant2Name") or "")
    return bool(a and b) and "/" not in a and "/" not in b


def fx_name(f):
    return "%s - %s" % (fx(f, "participant1Name"), fx(f, "participant2Name"))


def day(offset):
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=offset)).strftime("%Y-%m-%d")


# ---------------------------------------------------------------- ринки ----

def _norm(s):
    return re.sub(r"[^a-z0-9 ]+", " ", str(s or "").lower()).strip()


def classify(m):
    """Повертає 'ml' / 'tot' / 'hcp' / 's1cs' / 's1tot' або ''."""
    name = _norm(m.get("marketName"))
    per = _norm(m.get("period"))
    mtype = _norm(m.get("marketType"))
    full = per in ("result", "fulltime", "match", "ft", "")
    set1 = per in ("p1", "set1", "1st set", "first set") or "first set" in name \
        or "1st set" in name or "set 1" in name
    side = any(w in name for w in ("player", "participant", "team", "home", "away",
                                   "odd", "even", "tie", "break"))
    if str(m.get("marketId")) == "121" or (full and name in ("winner", "match winner",
                                                             "moneyline")):
        return "ml"
    tot_name = ("total" in name and "game" in name) or mtype == "totals games"
    if tot_name and not side:
        if set1:
            return "s1tot"
        if full and "set" not in name:
            return "tot"
        return ""
    if (("handicap" in name or "spread" in name) and "game" in name and not side) \
            or mtype == "spreads games":
        return "hcp" if (full and not set1) else ""
    if "correct score" in name or mtype == "correctscore":
        return "s1cs" if set1 else ""
    return ""


def build_markets(cat):
    mk = {}
    fam_table = {}
    for m in cat:
        mid = m.get("marketId")
        if mid is None:
            continue
        key = "%s | %s" % (m.get("marketName"), m.get("period"))
        fam_table[key] = fam_table.get(key, 0) + 1
        fam = classify(m)
        if not fam:
            continue
        outs = [o for o in (m.get("outcomes") or []) if isinstance(o, dict)]
        under = over = None
        for o in outs:
            nm = _norm(o.get("outcomeName"))
            if nm.startswith("under") or nm == "u":
                under = o.get("outcomeId")
            elif nm.startswith("over") or nm == "o":
                over = o.get("outcomeId")
        guessed = False
        if fam in ("tot", "s1tot") and under is None and len(outs) == 2:
            ids = sorted(o.get("outcomeId") for o in outs)
            over, under = ids[0], ids[1]
            guessed = True
        try:
            line = float(m.get("handicap"))
        except (TypeError, ValueError):
            line = None
        mk[str(mid)] = {"fam": fam, "line": line, "under": under, "over": over,
                        "guessed": guessed, "name": m.get("marketName")}
    return mk, fam_table


def price_of(market, oid):
    """Чинна ціна виходу (v4: outcomes[oid].players['0'].price)."""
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
    return p if p > 1.0 else None


def any_price(market):
    outs = market.get("outcomes") if isinstance(market, dict) else None
    if not isinstance(outs, dict):
        return False
    return any(price_of(market, oid) for oid in outs)


def read_board(odds, mk):
    books = odds.get("bookmakerOdds")
    if not isinstance(books, dict):
        books = odds.get("bookmakers") if isinstance(odds.get("bookmakers"), dict) else {}
    res = {"books": 0, "ml": 0, "tot": 0, "hcp": 0, "s1cs": 0, "s1tot": 0,
           "lines": {}, "low_books": set(), "per_book": {}}
    for slug, b in books.items():
        mkts = (b or {}).get("markets") if isinstance(b, dict) else None
        if not isinstance(mkts, dict) or not mkts:
            continue
        res["books"] += 1
        seen = set()
        under = {}
        for mid, m in mkts.items():
            info = mk.get(str(mid))
            if not info or not isinstance(m, dict):
                continue
            if info["fam"] == "tot":
                p = price_of(m, info["under"]) if info["under"] is not None else None
                if p and info["line"] is not None:
                    under[info["line"]] = p
                    seen.add("tot")
            elif any_price(m):
                seen.add(info["fam"])
        for fam in seen:
            res[fam] += 1
        for line, p in under.items():
            res["lines"].setdefault(line, []).append(p)
            if line in LOW_LINES:
                res["low_books"].add(slug)
        if under:
            res["per_book"][slug] = under
    return res


def fmt_lines(d):
    return ", ".join("U%g @%.2f" % (k, d[k]) for k in sorted(d))


# ------------------------------------------------------------- історія ----

def read_history(hist, mk):
    books = hist.get("bookmakers")
    if not isinstance(books, dict):
        books = hist.get("bookmakerOdds") if isinstance(hist.get("bookmakerOdds"), dict) else {}
    out = {}
    for slug, b in books.items():
        mkts = (b or {}).get("markets") if isinstance(b, dict) else None
        if not isinstance(mkts, dict):
            continue
        r = {"ml_snaps": 0, "tot_lines": {}, "low": 0}
        for mid, m in mkts.items():
            info = mk.get(str(mid))
            outs = m.get("outcomes") if isinstance(m, dict) else None
            if not info or not isinstance(outs, dict):
                continue
            for oid, o in outs.items():
                node = ((o or {}).get("players") or {}).get("0") if isinstance(o, dict) else None
                snaps = node if isinstance(node, list) else ([node] if isinstance(node, dict) else [])
                snaps = [s for s in snaps if isinstance(s, dict) and s.get("price")]
                if not snaps:
                    continue
                if info["fam"] == "ml":
                    r["ml_snaps"] = max(r["ml_snaps"], len(snaps))
                elif info["fam"] == "tot" and str(oid) == str(info["under"]) \
                        and info["line"] is not None:
                    snaps.sort(key=lambda s: str(s.get("createdAt") or s.get("changedAt") or ""))
                    r["tot_lines"][info["line"]] = (len(snaps), float(snaps[0]["price"]),
                                                    float(snaps[-1]["price"]))
        r["low"] = sum(1 for k in r["tot_lines"] if k in LOW_LINES)
        out[slug] = r
    return out


def probe_history(label, d_from, d_to, mk, books):
    say("")
    say("ІСТОРІЯ: %s (%s)" % (label, d_from))
    try:
        fixtures = as_list(get("fixtures", sportId=TENNIS, **{"from": d_from, "to": d_to}),
                           "fixtures")
    except ApiErr as e:
        say("  список матчів не віддав: %s" % e)
        return "err"
    itf = [f for f in fixtures if is_itf_w_singles(f)]
    say("  матчів тенісу в базі: %d, з них ITF Women (одиночка): %d" % (len(fixtures), len(itf)))
    if not itf:
        return "nofix"
    itf.sort(key=lambda f: (0 if fx(f, "hasOdds") else 1, start_ts(f) or 0))
    f = itf[0]
    fid = fx(f, "fixtureId")
    try:
        hist = get("historical-odds", pause=float(os.environ.get("ODDSPAPI_HPAUSE", "5.0")), fixtureId=fid, bookmakers=",".join(books[:3]))
    except ApiErr as e:
        say("  %s: історію не віддав: %s" % (fx_name(f), e))
        return "err"
    save("history_%s.json" % d_from, hist)
    h = read_history(hist, mk)
    say("  матч: %s | %s" % (fx_name(f), fx(f, "tournamentName")))
    if not h:
        say("  історії по конторах %s немає" % ", ".join(books[:3]))
        return "none"
    ok = "none"
    for slug in sorted(h):
        r = h[slug]
        say("  %s: переможець - %d знімків; тотал геймів - %d ліній (низьких 13.5-18.5: %d)"
            % (slug, r["ml_snaps"], len(r["tot_lines"]), r["low"]))
        if r["tot_lines"]:
            ok = "tot"
            line = min(r["tot_lines"], key=lambda k: (k not in LOW_LINES, abs(k - 16.5)))
            n, p_open, p_close = r["tot_lines"][line]
            say("    приклад: менше %g - відкриття %.2f, закриття %.2f (%d знімків)"
                % (line, p_open, p_close, n))
        elif r["ml_snaps"] and ok == "none":
            ok = "ml"
    return ok


# ---------------------------------------------------------------- main ----

def main():
    global KEY
    KEY = _bot_op()._op_key()          # те саме джерело, що в бота: змінна ODDSPAPI_KEY або файл .oddspapi_key у корені проєкту
    if KEY in ("ТВІЙ_КЛЮЧ", "СЮДИ_ВСТАВ_КЛЮЧ_З_ODDSPAPI"):
        KEY = ""
    if not KEY:
        print("Ключа немає. Зареєструйся на oddspapi.io, візьми безкоштовний ключ і запусти ще раз.")
        return 2

    say("OddsPapi: перевірка перед купівлею  (%s UTC)"
        % dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M"))
    verdict = {}

    # 1. букмекери
    say("")
    say("1. КОНТОРИ")
    try:
        books = as_list(get("bookmakers"), "bookmakers")
    except ApiErr as e:
        if e.code in (401, 403):
            say("  Ключ не прийнято (%s). Перевір, що скопіював його повністю." % e)
        else:
            say("  Не вдалося з'єднатися: %s" % e)
        return 1
    save("bookmakers.json", books)
    slugs = {}
    for b in books:
        s = str(b.get("slug") or b.get("bookmaker") or "").strip()
        if s:
            slugs[s] = str(b.get("bookmakerName") or b.get("name") or s)
    countries = {}
    for b in books:
        s = str(b.get("slug") or b.get("bookmaker") or "").strip()
        cc = b.get("availableCountries")
        countries[s] = [str(c).lower() for c in cc] if isinstance(cc, list) else []
    pl, pl_like = [], []
    for s, nm in slugs.items():
        text = (s + " " + nm).lower()
        words = re.split(r"[^a-z0-9+]+", text)
        if s.lower().endswith(".pl") or countries.get(s) == ["pl"] \
                or "pl" in words or "poland" in words or "polska" in words:
            pl.append(s)
        elif any(w in words or (len(w) > 3 and w in text) for w in PL_WORDS):
            pl_like.append(s)
    pl.sort()
    pl_like.sort()
    has_pz = any("pzbuk" in (s + " " + nm).lower() for s, nm in slugs.items())
    say("  усього контор: %d" % len(slugs))
    say("  PZBuk: %s" % ("Є" if has_pz else "НЕМА"))
    say("  польські: %s" % (", ".join(pl) if pl else "не знайдено"))
    if pl_like:
        say("  схожі за назвою (інші країни): %s" % ", ".join(pl_like[:12]))
    verdict["pzbuk"] = has_pz
    verdict["pl"] = pl

    # 2. ринки тенісу
    say("")
    say("2. РИНКИ ТЕНІСУ")
    try:
        cat = as_list(get("markets", sportId=TENNIS), "markets")
    except ApiErr as e:
        say("  каталог ринків не віддав: %s" % e)
        cat = []
    mk, fam_table = build_markets(cat)
    save("markets_tennis.txt", "\n".join("%4d  %s" % (n, k) for k, n in
                                         sorted(fam_table.items(), key=lambda x: (-x[1], x[0]))))
    cnt = {}
    for v in mk.values():
        cnt[v["fam"]] = cnt.get(v["fam"], 0) + 1
    tot_lines = sorted(v["line"] for v in mk.values() if v["fam"] == "tot" and v["line"] is not None)
    say("  ринків у каталозі: %d" % len(cat))
    say("  тотал геймів (матч): %d ліній%s" % (cnt.get("tot", 0),
        (", від %g до %g" % (tot_lines[0], tot_lines[-1])) if tot_lines else ""))
    say("  фора геймів: %d ліній | тотал 1-го сету: %d | рахунок 1-го сету: %d"
        % (cnt.get("hcp", 0), cnt.get("s1tot", 0), cnt.get("s1cs", 0)))
    if any(v["guessed"] for v in mk.values() if v["fam"] == "tot"):
        say("  увага: назв 'Over/Under' у каталозі нема, 'менше' визначено за номером виходу")

    # 3. матчі ITF Women
    say("")
    say("3. ITF WOMEN, НАЙБЛИЖЧІ 2 ДНІ")
    try:
        fixtures = as_list(get("fixtures", sportId=TENNIS, **{"from": day(0), "to": day(2)}),
                           "fixtures")
    except ApiErr as e:
        say("  список матчів не віддав: %s" % e)
        fixtures = []
    cats = {}
    for f in fixtures:
        c = str(fx(f, "categoryName") or "?")
        cats[c] = cats.get(c, 0) + 1
    itf = [f for f in fixtures if is_itf_w_singles(f)]
    if itf and not any(fx(f, "hasOdds") is not None for f in itf):
        with_odds = list(itf)
    else:
        with_odds = [f for f in itf if fx(f, "hasOdds")]
    say("  матчів тенісу: %d (%s)" % (len(fixtures), ", ".join(
        "%s %d" % (k, v) for k, v in sorted(cats.items(), key=lambda x: -x[1])[:6])))
    say("  ITF Women одиночка: %d, з котировками: %d" % (len(itf), len(with_odds)))
    verdict["itf"] = len(itf)
    verdict["itf_odds"] = len(with_odds)

    # 4. дошки котировок
    now = time.time()
    future = [f for f in with_odds if (start_ts(f) or 0) > now + 1800]
    if future:
        with_odds = future
    with_odds.sort(key=lambda f: abs((start_ts(f) or now) - (now + 6 * 3600)))
    boards = []
    low_counter = {}
    tot_counter = {}
    if with_odds and mk:
        say("")
        say("4. ЩО Є НА МАТЧАХ (перевіряю %d)" % min(MAX_BOARDS, len(with_odds)))
    for f in with_odds[:MAX_BOARDS]:
        fid = fx(f, "fixtureId")
        try:
            odds = get("odds", fixtureId=fid)
        except ApiErr as e:
            say("  %s: котировки не віддав: %s" % (fx_name(f), e))
            continue
        save("odds_%s.json" % re.sub(r"[^A-Za-z0-9]", "", str(fid))[:40], odds)
        b = read_board(odds, mk)
        boards.append(b)
        ts = start_ts(f)
        when = ("старт через %.1f год" % ((ts - now) / 3600.0)) if ts else "час невідомий"
        say("")
        say("  %s | %s | %s" % (fx_name(f), fx(f, "tournamentName"), when))
        say("    контор: %d | переможець: %d | тотал геймів: %d | фора: %d | рахунок 1 сету: %d"
            % (b["books"], b["ml"], b["tot"], b["hcp"], b["s1cs"]))
        if b["lines"]:
            ls = sorted(b["lines"])
            main_line = max(b["lines"], key=lambda k: len(b["lines"][k]))
            say("    лінії тоталу: %g-%g, найчастіша %g (%d контор)"
                % (ls[0], ls[-1], main_line, len(b["lines"][main_line])))
            low = [k for k in ls if k in LOW_LINES]
            if low:
                for k in low:
                    ps = b["lines"][k]
                    say("    менше %g: %d контор, медіана %.2f, найкраща %.2f"
                        % (k, len(ps), statistics.median(ps), max(ps)))
            else:
                say("    низьких ліній 13.5-18.5 на цьому матчі НЕМА")
        else:
            say("    тоталу геймів на цьому матчі НЕМА")
        for slug in KEY_BOOKS + [s for s in pl if s not in KEY_BOOKS]:
            if slug in b["per_book"]:
                say("    %s: %s" % (slug, fmt_lines(b["per_book"][slug])))
        for slug in b["per_book"]:
            tot_counter[slug] = tot_counter.get(slug, 0) + 1
        for slug in b["low_books"]:
            low_counter[slug] = low_counter.get(slug, 0) + 1
    verdict["boards"] = len(boards)
    verdict["boards_tot"] = sum(1 for b in boards if b["lines"])
    verdict["boards_low"] = sum(1 for b in boards if b["low_books"])
    top_low = sorted(low_counter, key=lambda s: (-low_counter[s], s))[:10]
    if top_low:
        say("")
        say("  контори з низькими лініями: %s" % ", ".join(top_low))

    # 5. історія
    hist_books = []
    for s in ["pinnacle", "bet365"] + top_low + sorted(tot_counter, key=lambda s: -tot_counter[s]) + pl:
        if s in slugs and s not in hist_books:
            hist_books.append(s)
    if not hist_books:
        hist_books = ["pinnacle", "bet365"]
    hist = {}
    if mk:
        for label, off in (("3 дні тому", -3), ("60 днів тому", -60), ("рік тому", -365)):
            try:
                hist[label] = probe_history(label, day(off), day(off + 1), mk, hist_books)
            except Stop as e:
                say("  зупинка: %s" % e)
                break

    # підсумок
    say("")
    say("=" * 46)
    say("ПІДСУМОК")
    say("1. PZBuk в OddsPapi: %s" % ("Є" if verdict["pzbuk"] else "НЕМА - його ціни й далі вводиш руками"))
    say("   польські: %s" % (", ".join(verdict["pl"]) if verdict["pl"] else "немає"))
    say("2. ITF Women на 2 дні: %d матчів, з котировками %d" % (verdict["itf"], verdict["itf_odds"]))
    if verdict["boards"]:
        say("3. Тотал геймів: є на %d з %d перевірених матчів; низькі лінії 13.5-18.5 - на %d"
            % (verdict["boards_tot"], verdict["boards"], verdict["boards_low"]))
    else:
        say("3. Тотал геймів: перевірити не вдалося (немає матчів із котировками зараз)")
    words = {"tot": "є, разом із тоталами геймів", "ml": "є, але лише переможець матчу",
             "none": "немає", "nofix": "матчів ITF Women за цей день у базі немає",
             "err": "запит не пройшов"}
    if hist:
        say("4. Історія котировок по зіграних матчах:")
    for label in ("3 дні тому", "60 днів тому", "рік тому"):
        if label in hist:
            say("   %s: %s" % (label, words.get(hist[label], "?")))
    say("Запитів витрачено: %d (місячний ліміт безкоштовного ключа - 250)" % N_REQ)
    say("Надішли мені файл %s/summary.txt. Ключ НЕ надсилай." % OUT)
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except Stop as e:
        say("Зупинка: %s" % e)
        code = 0
    except KeyboardInterrupt:
        say("Перервано.")
        code = 130
    if LINES_OUT:
        save("summary.txt", "\n".join(LINES_OUT) + "\n")
    sys.exit(code)

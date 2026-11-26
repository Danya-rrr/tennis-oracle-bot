#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
oddspapi_history_check.py - друга проба OddsPapi: чи придатна історія котирувань для кефа закриття.

Що перевіряє на ЗАВЕРШЕНИХ матчах ITF Women (одиночка):
  1. які поля має матч (чи є час старту, чи позначені кваліфікації) - друкуються лише назви полів і назва турніру;
  2. для superbet.pl, efortuna.pl, pinnacle: чи є історія тоталу геймів «менше», скільки знімків ДО старту, коли був останній
     знімок до старту (давність до старту), скільки знімків ПІСЛЯ старту (in-play, їх не можна брати як закриття);
  3. чи є лінії 13.5-18.5 до старту.
Запити: 1 на список матчів (рахується в квоту) + до 3x2 на історію (ендпоінт безкоштовний, пауза 5 с). Нічого не купує й не ставить.
Ключ: змінна ODDSPAPI_KEY або файл .oddspapi_key поруч із ботом; на екран і в файли не пишеться.
Результат: oddspapi_probe_out/history_check.txt
"""
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ.get("ODDSPAPI_BASE", "https://api.oddspapi.io/v4").rstrip("/")
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(HERE, "oddspapi_probe_out")
BOOKS = ["superbet.pl", "efortuna.pl", "pinnacle"]
LOW = (13.5, 14.5, 15.5, 16.5, 17.5, 18.5)
MAX_MATCHES = 3
LINES = []


def _decode(raw):
    """Файл ключа з Windows буває UTF-16 (PowerShell `>`) або UTF-8 з BOM: такі службові байти псують ключ."""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", "replace")
    return raw.decode("utf-8-sig", "replace")


def key():
    k = os.environ.get("ODDSPAPI_KEY", "").strip()
    if not k:
        try:
            with open(os.path.join(HERE, ".oddspapi_key"), "rb") as f:
                k = _decode(f.read())
        except OSError:
            pass
    k = "".join(k.split()).strip("\"'")             # прибирає пробіли, переноси рядків і лапки
    if not k:
        sys.exit("Немає ключа: ODDSPAPI_KEY або файл .oddspapi_key")
    return k


K = key()


def say(s=""):
    print(s)
    LINES.append(s)


def _bot_op():
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    from itfbot.integrations import oddspapi as OP
    return OP


def get(path, pause=1.5, **params):
    OP = _bot_op()
    if path not in OP.OP_FREE_PATHS:
        # B5.1: платні запити лише через спільний облік квоти бота (резерв під блокуванням, звірка з /v4/account, без повтору після обриву)
        try:
            return OP._op_get(path, **params), None
        except OP.OddsApiError as e:
            return None, str(e)
    q = dict(params)
    q["apiKey"] = K
    req = urllib.request.Request(BASE + "/" + path + "?" + urllib.parse.urlencode(q),
                                 headers={"User-Agent": "Mozilla/5.0 itf-bot-probe", "Accept": "application/json"})
    err = None
    for attempt in range(3):                         # 5xx бувають тимчасовими: до 3 спроб із паузою
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
            time.sleep(pause)
            return data, None
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:200].replace(K, "***")
            err = f"HTTP {e.code} {body}"
            if e.code < 500:
                break
        except (urllib.error.URLError, OSError, ValueError) as e:
            err = str(e).replace(K, "***")
        time.sleep(6.0)
    return None, err


def ts(s):
    return dt.datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()


def fx_list(data):
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for k in ("fixtures", "data", "items", "results"):
            if isinstance(data.get(k), list):
                return [x for x in data[k] if isinstance(x, dict)]
    return []


def g(f, name):
    if f.get(name) is not None:
        return f[name]
    for box in ("tournament", "participants", "status", "sport"):
        b = f.get(box)
        if isinstance(b, dict) and b.get(name) is not None:
            return b[name]
    return None


def total_under_ids(markets_cat):
    """{marketId: лінія} для тоталу геймів матчу та id виходу «менше»."""
    out = {}
    for m in markets_cat:
        name = str(m.get("marketName") or "").lower()
        if "total" in name and "game" in name and "set" not in name and not any(w in name for w in ("player", "odd", "even", "team", "home", "away")):
            try:
                line = float(m.get("handicap"))
            except (TypeError, ValueError):
                continue
            for o in m.get("outcomes") or []:
                if str(o.get("outcomeName") or "").lower().startswith("under"):
                    out[str(m.get("marketId"))] = (line, str(o.get("outcomeId")))
    return out


def main():
    os.makedirs(OUT, exist_ok=True)
    today = dt.date.today()
    say(f"OddsPapi history check ({dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M} UTC)")
    say(f"ключ: довжина {len(K)} символів, лише ASCII: {'так' if K.isascii() else 'НІ (файл ключа у дивному кодуванні)'}")
    cat, err = get("markets", sportId=12)
    if cat is None:
        say("каталог ринків: " + str(err))
        return
    cat = cat if isinstance(cat, list) else fx_list(cat)
    tot = total_under_ids(cat)
    say(f"ринків «тотал геймів, менше» у каталозі: {len(tot)} (лінії {min(v[0] for v in tot.values()) if tot else '-'}..{max(v[0] for v in tot.values()) if tot else '-'})")
    d, err = get("fixtures", sportId=12, **{"from": (today - dt.timedelta(days=3)).isoformat(), "to": today.isoformat()})
    if d is None:
        say("fixtures: " + str(err))
        return
    fx = fx_list(d)
    now = time.time()
    itf = []
    for f in fx:
        cat_n = str(g(f, "categoryName") or "").lower()
        p1, p2 = str(g(f, "participant1Name") or ""), str(g(f, "participant2Name") or "")
        st = g(f, "startTime")
        if "itf" in cat_n and "women" in cat_n and p1 and p2 and "/" not in p1 + p2 and st:
            try:
                if ts(st) < now - 4 * 3600:
                    itf.append(f)
            except ValueError:
                pass
    say(f"матчів у вікні: {len(fx)}; ITF Women одиночка, завершених (старт >4 год тому): {len(itf)}")
    if fx:
        say("поля матча (назви): " + ", ".join(sorted(fx[0].keys())))
    names = sorted({str(g(f, "tournamentName") or "") for f in itf})
    say("турніри ITF W: " + "; ".join(names[:12]))
    q = [n for n in names if re.search(r"qual", n, re.I)]
    say("назви з «qual»: " + ("; ".join(q) if q else "немає (кваліфікацію за назвою не відрізнити)"))
    for f in itf[:MAX_MATCHES]:
        fid, st = g(f, "fixtureId"), ts(g(f, "startTime"))
        say("")
        say(f"{g(f, 'participant1Name')} - {g(f, 'participant2Name')} | {g(f, 'tournamentName')} | старт {dt.datetime.fromtimestamp(st, dt.timezone.utc):%Y-%m-%d %H:%M} UTC | "
            f"trueStartTime={g(f, 'trueStartTime')}")
        for book in BOOKS:
            h, err = get("historical-odds", pause=5.5, fixtureId=fid, bookmakers=book)
            if h is None:
                say(f"  {book}: {err}")
                continue
            mk = ((h.get("bookmakers") or {}).get(book) or {}).get("markets") or {}
            pre = post = 0
            last_pre = None
            lines_pre = set()
            for mid, (line, oid) in tot.items():
                node = ((mk.get(mid) or {}).get("outcomes") or {}).get(oid) or {}
                v = (node.get("players") or {}).get("0") or []
                for x in v:
                    t = ts(x["createdAt"])
                    if t <= st:
                        pre += 1
                        lines_pre.add(line)
                        if x.get("active") is not False and (last_pre is None or t > last_pre):
                            last_pre = t
                    else:
                        post += 1
            lowp = sorted(l for l in lines_pre if l in LOW)
            say(f"  {book}: тотал «менше» знімків до старту {pre}, після старту (in-play) {post}; лінії до старту {sorted(lines_pre)[:8]}; "
                f"лінії 13.5-18.5: {lowp or 'немає'}; останній активний знімок до старту: "
                + (f"за {(st - last_pre) / 60:.0f} хв до старту" if last_pre else "немає"))
    with open(os.path.join(OUT, "history_check.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(LINES) + "\n")
    say("")
    say("Файл: oddspapi_probe_out/history_check.txt (ключа в ньому немає)")


if __name__ == "__main__":
    main()

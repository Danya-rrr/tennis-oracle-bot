"""Імпорт кефів закриття з БЕЗКОШТОВНОГО /v4/historical-odds OddsPapi у книгу кефів.

Що відомо про джерело (docs/MARKET_INTELLIGENCE_AUDIT.md, розділи 12-13): історія містить ЗМІНИ ціни з часом createdAt (UTC), у тому числі in-play
(тисячі записів після старту); фактичного старту (trueStartTime) немає; старт беремо з книги кефів (startTime фікстури, записаний нашим опитуванням).

Правила імпорту:
  • матч визначається fixtureId джерела. Він мусить уже бути в книзі (з опитування), звідти ж імена гравчинь у порядку джерела й плановий старт.
    Відповідь, у якій fixtureId інший, відхиляється: закриття не може потрапити не до того матчу;
  • імпортуються лише записи з createdAt ≤ плановий старт. Усе після старту (in-play) відкидається й лише рахується;
  • записи з active=false не стають спостереженнями, але обмежують попередній запис: ціна діяла до моменту наступного запису (valid_until);
    остання активна ціна, після якої ринок зняли за 40 хв до старту, діяла до зняття, і давність закриття рахується від цього моменту;
  • контори: основна (superbet.pl) і довідкова (pinnacle); виключені (efortuna.pl) не імпортуються; контори не змішуються;
  • «менше» й «більше» пишуться окремо; ринки без підтвердженого напрямку виходу пропускаються;
  • source = «oddspapi_hist»: час задає провайдер (createdAt), а не наш годинник, тому такі записи можуть бути внесені після матчу (clv.closing_detail).
Мережа лише з --fetch (безкоштовний ендпоінт, пауза 5 с, у квоту не рахується). Без --fetch команда працює з файлом або лише показує план.
"""
import calendar, json, os, sys, time
from collections import defaultdict

from . import clv as _clv
from .competition import build_view, read_ledger as read_comp
from .config import CORE_LINES
from .oddsbook import add_obs, norm_line, read_obs

DEFAULT_BOOKS = ("superbet.pl", "pinnacle")


def _ts(s):
    t = str(s).replace("Z", "+00:00")
    import datetime
    d = datetime.datetime.fromisoformat(t)
    if d.tzinfo is None:
        d = d.replace(tzinfo=datetime.timezone.utc)
    return d.timestamp()


def registry(obs):
    """{fixture_id: {p1, p2, day, start_ts}} за найновішим спостереженням із відомим стартом. p1/p2 у порядку джерела (ML-вихід «1» = p1)."""
    reg = {}
    for o in obs:
        f = o.get("fixture_id")
        if not f or str(o.get("source") or "").startswith(_clv.PROVIDER_HISTORY):
            continue
        cur = reg.get(f)
        if cur is None or (o.get("start_ts") and o["obs_ts"] >= cur["_t"]):
            reg[f] = {"p1": o["p1"], "p2": o["p2"], "day": o["day"], "start_ts": o.get("start_ts") or (cur or {}).get("start_ts"), "_t": o["obs_ts"]}
    return reg


def wanted_lines(preds, match_key=None):
    """Лінії «менше», що потрібні для прогнозів змагання (за матчем); без прогнозів - ядро ліній бота."""
    ls = {norm_line(p["key"]) for p in preds if p["kind"] == "U" and (match_key is None or p["match_key"] == match_key)}
    return ls or {norm_line(x) for x in CORE_LINES}


def convert(payload, fid, entry, mk, books=DEFAULT_BOOKS, lines=None):
    """Відповідь historical-odds -> ([спостереження], статистика). Нічого не записує."""
    if str(payload.get("fixtureId")) != str(fid):
        raise ValueError(f"fixtureId відповіді {payload.get('fixtureId')!r} не збігається із запитаним {fid!r}: закриття не належить цьому матчу")
    start = entry.get("start_ts")
    if not start:
        raise ValueError("для матчу немає запланованого старту в книзі кефів: без нього неможливо відсікти in-play")
    st = defaultdict(int)
    out = []
    for slug in books:
        if _clv.book_role(slug) == "excluded":
            st["контора виключена: " + slug] += 1
            continue
        mkts = (((payload.get("bookmakers") or {}).get(slug) or {}).get("markets")) or {}
        if not mkts:
            st["немає історії контори: " + slug] += 1
        for mid, m in mkts.items():
            info = mk.get(str(mid))
            if not info:
                continue
            outs = (m or {}).get("outcomes") or {}
            if info["fam"] == "tot":
                if info.get("guessed"):
                    st["напрямок виходу не підтверджено"] += 1
                    continue
                if lines is not None and norm_line(info["line"]) not in lines:
                    continue
                sides = [("U", norm_line(info["line"]), "under", info["under"]), ("U", norm_line(info["line"]), "over", info["other"])]
            else:
                sides = [("ML", "", "p1", info["o1"]), ("ML", "", "p2", info["o2"])]
            for market, line, sel, oid in sides:
                if oid is None:
                    continue
                node = ((outs.get(str(oid)) or {}).get("players") or {}).get("0")
                recs = node if isinstance(node, list) else [node] if isinstance(node, dict) else []
                pts = sorted(((_ts(r["createdAt"]), r) for r in recs if isinstance(r, dict) and r.get("createdAt")), key=lambda x: x[0])
                pre = [(t, r) for t, r in pts if t <= start]
                st["після старту (відкинуто, in-play)"] += len(pts) - len(pre)
                for k, (t, r) in enumerate(pre):
                    try:
                        price = float(r.get("price"))
                    except (TypeError, ValueError):
                        continue
                    if r.get("active") is False or price <= 1.0:
                        st["неактивні записи (лише обмежують попередній)"] += 1
                        continue
                    nxt = pre[k + 1][0] if k + 1 < len(pre) else start
                    out.append({"book": slug, "market": market, "line": line, "sel": sel, "odds": price, "obs_ts": t, "valid_until": nxt})
    return out, dict(st)


def import_payload(payload, fid, book_path=None, mk=None, books=DEFAULT_BOOKS, lines=None, now=None, dry=False):
    """Імпортує одну відповідь. Ідемпотентно. -> (додано, дублів, статистика)."""
    obs = read_obs(book_path)
    reg = registry(obs)
    entry = reg.get(str(fid))
    if entry is None:
        raise ValueError(f"fixtureId {fid} немає в книзі кефів: спершу має бути спостереження з опитування (воно дає імена й старт)")
    recs, st = convert(payload, str(fid), entry, mk, books, lines)
    added = dup = 0
    now = time.time() if now is None else now
    from .oddsbook import _key
    seen = {(_key(o), o["obs_ts"], o["odds"]) for o in obs}
    for r in recs:
        if dry:
            added += 1
            continue
        rec = add_obs(entry["p1"], entry["p2"], entry["day"], r["book"], r["market"], r["line"], r["sel"], r["odds"], r["obs_ts"], entry["start_ts"],
                      _clv.PROVIDER_HISTORY, book_path, now=now, existing=seen, fixture_id=str(fid), valid_until=r["valid_until"])
        if rec is None:
            dup += 1
        else:
            added += 1
    return added, dup, st


def load_catalog_map():
    """Каталог ринків лише з кешу (oddspapi_markets.json): запит каталогу коштує квоти, тому мовчки його не робимо."""
    from .integrations.oddspapi import OP_MARKETS_FILE, _op_market_map
    if not os.path.exists(OP_MARKETS_FILE):
        raise SystemExit("Немає кешу каталогу ринків (oddspapi_markets.json). Він створюється один раз командою odds-test або auto --oddspapi (1 запит квоти).")
    with open(OP_MARKETS_FILE, encoding="utf-8") as f:
        return _op_market_map(json.load(f))


def plan(preds, obs, now):
    """Які матчі змагання вже завершились і мають fixture_id. -> [(fixture_id, match_key, pred_seq)]."""
    reg = registry(obs)
    by_key = defaultdict(set)
    for o in obs:
        if o.get("fixture_id"):
            by_key[o["match_key"]].add(o["fixture_id"])
    out, seen = [], set()
    for p in preds:
        if p["kind"] != "U" or p["start_ts"] > now - 3 * 3600 or p.get("outcome") == "V":
            continue
        fids = set(by_key.get(p["match_key"], ())) | ({str(p["fixture_id"])} if p.get("fixture_id") else set())
        if len(fids) != 1:
            continue
        f = next(iter(fids))
        if f in reg and f not in seen:
            seen.add(f)
            out.append((f, p["match_key"], p["seq"]))
    return out


def odds_hist_import_cmd(a):
    comp = read_comp()
    _, preds = build_view(comp)
    obs = read_obs()
    books = tuple(b.strip() for b in (a.books or ",".join(DEFAULT_BOOKS)).split(",") if b.strip())
    if a.file:
        if not a.fixture or len(a.fixture) != 1:
            sys.exit("З --file вкажи рівно один --fixture ID: відповідь має належати цьому матчу")
        with open(a.file, encoding="utf-8") as f:
            payloads = [(a.fixture[0], json.load(f))]
        todo = [(a.fixture[0], None, None)]
    else:
        todo = [(f, None, None) for f in a.fixture] if a.fixture else plan(preds, obs, time.time())
        payloads = None
    if not todo:
        print("Немає завершених матчів змагання з однозначним fixture_id: імпортувати нічого. (Прогноз потрібно робити після того, як матч потрапив у книгу кефів.)")
        return
    lines = {norm_line(x) for x in a.lines.split(",")} if a.lines else None
    print(f"План: матчів {len(todo)}, контори {', '.join(books)}; запит /v4/historical-odds безкоштовний, у квоту не рахується.")
    if payloads is None and not a.fetch:
        for f, _, seq in todo:
            print(f"   fixture {f}" + (f" (прогноз #{seq})" if seq else ""))
        print("Нічого не запитано. Додай --fetch, щоб звернутись до API (потрібен ключ), або --file відповідь.json --fixture ID.")
        return
    mk = load_catalog_map()
    from .integrations.oddspapi import OddsApiError, _op_get
    for f, _, _ in todo:
        try:
            if payloads is not None:
                payload = payloads[0][1]
            else:
                payload = _op_get("historical-odds", _free=True, fixtureId=f, bookmakers=",".join(b for b in books if _clv.book_role(b) != "excluded")[:200])
            ls = lines if lines is not None else wanted_lines(preds, next((p["match_key"] for p in preds if str(p.get("fixture_id")) == f), None))
            added, dup, st = import_payload(payload, f, mk=mk, books=books, lines=ls, dry=a.dry)
        except (ValueError, OddsApiError) as e:
            print(f"   fixture {f}: НЕ імпортовано: {e}")
            continue
        print(f"   fixture {f}: додано {added}, вже були {dup}" + ("" if not st else "; " + "; ".join(f"{k}: {v}" for k, v in sorted(st.items()))) + (" (--dry: нічого не записано)" if a.dry else ""))

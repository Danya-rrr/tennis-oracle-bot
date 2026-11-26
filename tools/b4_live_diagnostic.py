#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
b4_live_diagnostic.py - контрольний експеримент на живих матчах (B4): розклад -> зіставлення з базою -> прогноз моделі -> кефи Superbet -> EV.

ДІАГНОСТИКА, не Paper Trading: нічого не пише в журнали (competition_log, odds_book, positions, core_log), не змінює модель і дані, ставок немає, ручних кефів немає.
Мережа: лише OddsPapi (безкоштовний ключ, облік квоти бота в oddspapi_usage.json): 1 запит розкладу + по 1 запиту кефів на матч (стеля --max-odds).
Apify не використовується. Кеф лише Superbet (config.DECISION_BOOK); інші контори не читаються й не підставляються. Ключ не друкується.

  python tools/b4_live_diagnostic.py --work КАТАЛОГ --date 2026-11-15 --stage fixtures     # розклад + прогнози без кефів
  python tools/b4_live_diagnostic.py --work КАТАЛОГ --date 2026-11-15 --stage odds --max-odds 12
Сирі відповіді API зберігаються в --work (поза проєктом); результат: oddspapi_probe_out/b4_live_diagnostic.json.
"""
import argparse
import collections
import datetime as dt
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from itfbot import betting, config  # noqa: E402
from itfbot.analysis import CORE_MIN_EDGE, devig, reliability  # noqa: E402
from itfbot.core.match import _core_index, _is_sel, core_ctx, core_match, core_resolve_any  # noqa: E402
from itfbot.core.state import P_LAST  # noqa: E402
from itfbot.integrations import oddspapi as OP  # noqa: E402

TOUR_CATS = ("ATP", "WTA", "WTA 125K")           # запитані: ATP і WTA (125K — сімейство WTA, позначається окремо)
CORE_CATS = ("ITF Women",)                       # ядро проєкту; поза запитаним переліком, показується окремо
MAX_ODDS_AGE_S = 15 * 60
OUT = os.path.join(ROOT, "oddspapi_probe_out")


def norm_name(raw):
    """'Dellavedova, Matthew' -> 'Matthew Dellavedova'."""
    s = str(raw or "").strip()
    if "," in s:
        a, b = s.split(",", 1)
        s = b.strip() + " " + a.strip()
    return " ".join(s.split())


def status_of(f, now):
    """-> SCHEDULED (статус Pre-Game: плановий час міг настати, але матч ще не розпочато за даними джерела) | LIVE | FINISHED | CANCELLED |
    UNKNOWN_FUTURE (статус не повідомлено, старт ще попереду) | UNKNOWN_PAST (статус не повідомлено, плановий старт минув: вважаємо розпочатим). Нічого не вгадуємо."""
    sid, name = f.get("statusId"), str(f.get("statusName") or "").lower()
    if sid == 2 or "finish" in name or "ended" in name or f.get("trueEndTime"):
        return "FINISHED"
    if sid == 3 or any(w in name for w in ("cancel", "postpon", "abandon", "walkover", "retire", "suspend")):
        return "CANCELLED"
    if sid == 1 or "live" in name or "progress" in name:
        return "LIVE"
    if sid == 0 or "pre-game" in name or "not started" in name or "scheduled" in name:
        return "SCHEDULED"
    st = OP._op_ts(f)
    return "UNKNOWN_FUTURE" if (st is not None and st > now) else "UNKNOWN_PAST"


def fetch_fixtures(work, day):
    p = os.path.join(work, f"fixtures_{day}.json")
    if os.path.exists(p):
        return json.load(open(p, encoding="utf-8")), 0
    d = dt.date.fromisoformat(day)
    raw = OP._op_get("fixtures", sportId=OP.OP_TENNIS, **{"from": d.isoformat(), "to": (d + dt.timedelta(days=1)).isoformat()})
    fx = OP._op_list(raw, "fixtures")
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(fx, fh, ensure_ascii=False)
    return fx, 1


def in_local_day(st, day):
    """Сьогодні за київським/варшавським календарем (UTC+1 у листопаді): [день−1 23:00Z, день 23:00Z)."""
    d0 = dt.datetime.fromisoformat(day).replace(tzinfo=dt.timezone.utc).timestamp() - 3600
    return st is not None and d0 <= st < d0 + 86400


def resolve_player(name, cat, ctx):
    """Ім'я з розкладу -> опис зіставлення з базою. Тур гравчині в базі має збігатися зі статтю категорії (захист від тезок між турами)."""
    nm, st, cands = core_resolve_any(name, ctx)
    out = {"query": name, "name": nm, "status": st, "candidates": cands[:3], "n": None, "last": None, "tour_ok": None}
    if st in ("ok", "heur"):
        out["n"] = ctx["elo"].n.get(nm)
        prof = ctx["C"].prof.get(nm)
        if prof:
            out["last"] = datetime_from_ordinal(prof[P_LAST])
        tour = ctx["pt"].get(nm)
        want = "W" if cat in ("WTA", "WTA 125K", "ITF Women") else "M"
        out["tour_ok"] = tour in (None, want)
        if not out["tour_ok"]:
            out["status"] = "tour_mismatch"
    return out


def datetime_from_ordinal(o):
    try:
        return dt.date.fromordinal(int(o)).isoformat()
    except (ValueError, OverflowError):
        return None


def predict(ctx, a, b, day_ord, day_int, sa, sb):
    """Прогноз за чинною логікою: core_match без кефів (чиста ймовірність моделі), Data-Aware Engine, надійність. Нічого не пише."""
    ev = core_match(ctx, a, b, "", day_ord, False, sa, sb, None, [], config.DEFAULT_TAX, None)
    dq = ctx["dq"].decide_match(ev["fav"], ev["dog"], day_int, None) if ctx.get("dq") else None
    rel = reliability(ev)
    pw = ev["mk"]["pw"]
    p_a = pw if ev["fav"] == a else 1.0 - pw
    return {"fav": ev["fav"], "dog": ev["dog"], "p_a": p_a, "p_b": 1.0 - p_a, "pw_fav": pw, "pw_fav_pess": min(ev["ml"]["pw"], pw), "share": ev["share"],
            "score": ev["score"], "verdict": ev["verdict"], "selected": _is_sel(ev["verdict"]), "excl": [c for c, _ in ev["excl"]], "conf": ev["conf"],
            "reliability": rel[0], "reliability_why": rel[1], "F_n": ev["F"]["n"], "D_n": ev["D"]["n"], "eff_sample": ev["mk"]["n"],
            "dq_status": (dq or {}).get("status", "NA"), "dq_reasons": [(c, s, t) for c, s, t in (dq or {}).get("reasons", [])],
            "flags": [c for c, _ in ev["data"]], "elo_p_a": ctx["elo"].prob(a, b, "")}


def superbet_ml(op_mk, payload, fetch_ts):
    """Кеф Superbet на переможця: (K1, K2, мета) або (None, None, причина). Інші контори не читаються."""
    books = payload.get("bookmakerOdds") if isinstance(payload, dict) else None
    slug = config.DECISION_BOOK
    if not isinstance(books, dict) or slug not in books:
        return None, None, {"note": "контори Superbet немає у відповіді"}
    bk = books[slug]
    if not isinstance(bk, dict) or bk.get("suspended") is True or bk.get("bookmakerIsActive") is False:
        return None, None, {"note": "Superbet призупинена/неактивна"}
    r = OP._op_book_full(op_mk, books, slug)
    if not r or not r[1]:
        return None, None, {"note": "Superbet не дає кефів на переможця"}
    info = {k: v for k, v in op_mk.items() if v.get("fam") == "ml"}
    mid = next(iter(info))
    node = ((bk.get("markets") or {}).get(mid) or {}).get("outcomes") or {}
    ts = []
    for oid in (info[mid]["o1"], info[mid]["o2"]):
        pl = ((node.get(str(oid)) or {}).get("players") or {}).get("0")
        pl = pl[0] if isinstance(pl, list) and pl else pl
        for key in ("changedAt", "bookmakerChangedAt"):
            v = (pl or {}).get(key)
            if v:
                ts.append(dt.datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp())
    meta = {"fetched_at": dt.datetime.fromtimestamp(fetch_ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "slug": slug}
    if ts:
        meta["changed_at"] = dt.datetime.fromtimestamp(max(ts), dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        meta["quote_age_min"] = round((fetch_ts - max(ts)) / 60, 1)
    return r[1][0], r[1][1], meta


def ev_side(p, k, tax):
    """EV на 1 zł за чинною формулою проєкту: p · кеф · (1 − податок) − 1 (ринок переможця без повернення)."""
    return p * k * (1.0 - tax) - 1.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--date", required=True)
    ap.add_argument("--stage", choices=["fixtures", "odds"], default="fixtures")
    ap.add_argument("--max-odds", type=int, default=12)
    a = ap.parse_args()
    os.makedirs(a.work, exist_ok=True)
    os.makedirs(OUT, exist_ok=True)
    now = time.time()
    day_ord = dt.date.fromisoformat(a.date).toordinal()
    day_int = int(a.date.replace("-", ""))
    asked = 0
    fx, n = fetch_fixtures(a.work, a.date)
    asked += n
    today = [f for f in fx if in_local_day(OP._op_ts(f), a.date)]
    stat = collections.Counter(status_of(f, now) for f in today)
    cats = collections.Counter(str(f.get("categoryName")) for f in today)
    print(f"Розклад OddsPapi: всього {len(fx)}, за календарним днем {len(today)}; статуси {dict(stat)}; категорії {dict(cats.most_common(12))}; запитів у цьому запуску: {n}")
    ctx = core_ctx()
    _core_index(ctx)
    rows = []
    for f in sorted(today, key=lambda f: OP._op_ts(f) or 0):
        cat = str(f.get("categoryName"))
        if cat not in TOUR_CATS + CORE_CATS:
            continue
        p1, p2 = norm_name(f.get("participant1Name")), norm_name(f.get("participant2Name"))
        row = {"fixture_id": f.get("fixtureId"), "category": cat, "tournament": f.get("tournamentName"), "p1": p1, "p2": p2, "start_utc": f.get("startTime"),
               "status": status_of(f, now), "has_odds": f.get("hasOdds"), "flashscore_id": (f.get("externalProviders") or {}).get("flashscoreId"),
               "source": "OddsPapi /v4/fixtures", "scope": "requested" if cat in TOUR_CATS else "core_extra"}
        if "/" in p1 + p2:
            row.update(status="DOUBLES")
            rows.append(row)
            continue
        r1, r2 = resolve_player(p1, cat, ctx), resolve_player(p2, cat, ctx)
        row["id1"], row["id2"] = r1, r2
        row["matched"] = r1["status"] == "ok" and r2["status"] == "ok"
        if r1["status"] in ("ok", "heur") and r2["status"] in ("ok", "heur") and r1["name"] != r2["name"]:
            row["pred"] = predict(ctx, r1["name"], r2["name"], day_ord, day_int, r1["status"], r2["status"])
        rows.append(row)
    sel = [r for r in rows if r["status"] in ("SCHEDULED", "UNKNOWN_FUTURE")]
    print(f"Матчі в охопленні (ATP/WTA/WTA125K + ITF Women): {len(rows)}; не розпочато: {len(sel)}")
    for r in rows:
        print(f"  {r['status']:<9} {r['category']:<10} {str(r['tournament'])[:38]:<38} {r['p1']} — {r['p2']} | в базі: {r.get('id1', {}).get('status', '-')}/{r.get('id2', {}).get('status', '-')} | прогноз: {'є' if r.get('pred') else 'немає'} | hasOdds={r['has_odds']}")
    out = {"date": a.date, "generated_utc": dt.datetime.fromtimestamp(now, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "fixtures_total": len(fx), "fixtures_day": len(today),
           "status_counts": dict(stat), "category_counts": dict(cats), "rows": rows, "odds_requests": 0, "fixture_requests": asked, "tax": config.DEFAULT_TAX}
    if a.stage == "odds":
        mkp = os.path.join(a.work, "markets_raw.json")
        cat_mk = json.load(open(mkp, encoding="utf-8"))
        op_mk = OP._op_market_map(cat_mk if isinstance(cat_mk, list) else OP._op_list(cat_mk, "markets"))
        # пріоритет: тури ATP/WTA не розпочаті з hasOdds; далі ITF Women, де є прогноз
        cand = [r for r in sel if r["scope"] == "requested" and r["has_odds"]] + [r for r in sel if r["scope"] == "core_extra" and r["has_odds"] and r.get("pred")]
        todo = cand[:a.max_odds]
        print(f"Кандидатів на кефи: {len(cand)}; запитів кефів (стеля {a.max_odds}): {len(todo)}")
        for r in todo:
            ft = time.time()
            try:
                payload = OP._op_get("odds", fixtureId=r["fixture_id"])
            except OP.OddsApiError as e:
                r["odds"] = {"note": "помилка запиту: " + str(e)[:120]}
                continue
            out["odds_requests"] += 1
            raw_p = os.path.join(a.work, f"odds_{r['fixture_id']}.json")
            with open(raw_p, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False)
            r["status_at_odds"] = {"statusId": payload.get("statusId"), "trueStartTime": payload.get("trueStartTime"), "updatedAt": payload.get("updatedAt")}
            k1, k2, meta = superbet_ml(op_mk, payload, ft)
            r["odds"] = dict(meta, k1=k1, k2=k2)
            if k1 and k2:
                q1, q2 = 1 / k1, 1 / k2
                r["odds"].update(imp1=q1, imp2=q2, overround=q1 + q2 - 1, fair1=devig(k1, k2, "power")[0])
                if r.get("pred"):
                    pr = r["pred"]
                    r["odds"].update(ev1=ev_side(pr["p_a"], k1, out["tax"]), ev2=ev_side(pr["p_b"], k2, out["tax"]))
    with open(os.path.join(OUT, "b4_live_diagnostic.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1, default=str)
    print("Збережено oddspapi_probe_out/b4_live_diagnostic.json; запитів розкладу:", out["fixture_requests"], "кефів:", out["odds_requests"], "| квота за лічильником бота:", OP._op_usage())


if __name__ == "__main__":
    main()

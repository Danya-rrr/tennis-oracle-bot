#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
apify_vs_oddspapi_compare.py - проба E: порівняння знімка Apify (apify_probe_out/items_raw.json) з історією Pinnacle в OddsPapi.

Запити OddsPapi: 1 fixtures (рахується в квоту; кешується в SCRATCH) + безкоштовна історія (/historical-odds) по матчах, що зіставились.
Зіставлення матчу: нормалізовані імена обох гравчинь (в будь-якому порядку) і старт у межах 60 хв. Інакше матч не порівнюється.
Кеф Apify порівнюється з ціною OddsPapi, що ДІЯЛА на observedAt (останній запис createdAt <= observedAt), бо Apify - знімок, а не закриття.
Використання: python tools/apify_vs_oddspapi_compare.py <SCRATCH-каталог>
Результат: apify_probe_out/compare_E.json
"""
import datetime as dt
import json
import os
import re
import sys
import time
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import oddspapi_history_check as H  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(ROOT, "apify_probe_out")
TOL_START_S = 3600


def norm(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z ]", " ", s).split()


def key(n):
    return " ".join(sorted(norm(n)))


def classify(cat):
    out = {}
    for m in cat:
        nm = str(m.get("marketName") or "").lower()
        try:
            line = float(m.get("handicap"))
        except (TypeError, ValueError):
            continue
        ids = [(str(o.get("outcomeId")), str(o.get("outcomeName") or "")) for o in (m.get("outcomes") or [])]
        if nm == "total games over under" and len(ids) == 2:
            out[str(m["marketId"])] = ("T", line, ids)
        elif nm == "game handicap" and len(ids) == 2:
            out[str(m["marketId"])] = ("H", line, ids)
    return out


def price_at(series, t):
    """Ціна, що діяла в момент t: останній запис createdAt <= t. -> (ціна, активна, відставання c, наступна зміна c)"""
    best = None
    nxt = None
    for x in series:
        c = H.ts(x["createdAt"])
        if c <= t and (best is None or c > best[0]):
            best = (c, x)
        elif c > t and (nxt is None or c < nxt):
            nxt = c
    if best is None:
        return None
    c, x = best
    return {"price": x.get("price"), "active": x.get("active") is not False, "age_s": round(t - c, 1), "next_change_s": None if nxt is None else round(nxt - t, 1)}


def main():
    scratch = sys.argv[1]
    items = [x for x in json.load(open(os.path.join(PROBE, "items_raw.json"), encoding="utf-8")) if x.get("recordType") == "odds"]
    cat = json.load(open(os.path.join(scratch, "cov", "markets_raw.json"), encoding="utf-8"))
    cat = cat if isinstance(cat, list) else H.fx_list(cat)
    cls = classify(cat)
    by_line = {}
    for mid, (k, line, ids) in cls.items():
        by_line.setdefault((k, line), []).append((mid, ids))
    fp = os.path.join(scratch, "fixtures_E.json")
    if os.path.exists(fp):
        fx = json.load(open(fp, encoding="utf-8"))
    else:
        d, err = H.get("fixtures", sportId=12, **{"from": "2026-11-14", "to": "2026-11-16"})
        if d is None:
            sys.exit("fixtures: " + str(err))
        fx = H.fx_list(d)
        json.dump(fx, open(fp, "w", encoding="utf-8"), ensure_ascii=False)
    print("матчів OddsPapi у вікні:", len(fx))
    matches = {}
    for x in items:
        matches.setdefault((x["homePlayer"], x["awayPlayer"], x["startTime"]), []).append(x)
    report = []
    for (home, away, st), rows in matches.items():
        rec = {"home": home, "away": away, "start": st, "tournament": rows[0]["tournament"], "apify_matchId": rows[0]["matchId"],
               "apify_join": rows[0]["joinConfidence"], "match": None, "rows": []}
        st_t = H.ts(st)
        cand = []
        for f in fx:
            a, b = key(H.g(f, "participant1Name")), key(H.g(f, "participant2Name"))
            if {a, b} == {key(home), key(away)} and abs(H.ts(H.g(f, "startTime")) - st_t) <= TOL_START_S:
                cand.append(f)
        if len(cand) != 1:
            rec["match"] = "NONE" if not cand else "AMBIGUOUS"
            report.append(rec)
            continue
        f = cand[0]
        swap = key(H.g(f, "participant1Name")) != key(home)       # у OddsPapi participant1 = наша «away»
        rec["match"] = {"fixtureId": f.get("fixtureId"), "oddspapi_start": H.g(f, "startTime"), "p1": H.g(f, "participant1Name"), "p2": H.g(f, "participant2Name"), "swapped": swap}
        h, err = H.get("historical-odds", pause=5.5, fixtureId=f["fixtureId"], bookmakers="pinnacle")
        if h is None:
            rec["history_error"] = err
            report.append(rec)
            continue
        mk = ((h.get("bookmakers") or {}).get("pinnacle") or {}).get("markets") or {}
        rec["op_total_lines"] = sorted({line for (k, line), L in by_line.items() if k == "T" for mid, ids in L if mid in mk})
        for r in rows:
            obs = H.ts(r["observedAt"])
            line = float(r["line"])
            if r["market"] == "games-total":
                k, want_line, want_name = "T", line, r["outcome"].capitalize()
            else:
                # Apify: (home, L) <-> OddsPapi p1 з форою L; (away, L) <-> p2 з форою -L, тобто ринок із handicap=-L, вихід «2»
                k = "H"
                p1_is_home = not swap
                is_p1 = (r["outcome"] == "home") == p1_is_home
                p1_handicap = line if (r["outcome"] == "home") == p1_is_home else -line
                want_line = p1_handicap
                want_name = "1" if is_p1 else "2"
            op = None
            for mid, ids in by_line.get((k, want_line), []):
                for oid, oname in ids:
                    if oname.lower() == want_name.lower():
                        v = (((mk.get(mid) or {}).get("outcomes") or {}).get(oid) or {}).get("players", {}).get("0") or []
                        if v:
                            op = price_at(v, obs)
            row = {"market": r["market"], "line": r["line"], "outcome": r["outcome"], "apify_price": r["priceDecimal"], "observedAt": r["observedAt"], "oddspapi": op}
            if op and op.get("price"):
                row["diff_abs"] = round(r["priceDecimal"] - op["price"], 4)
            rec["rows"].append(row)
        report.append(rec)
    json.dump({"ts": dt.datetime.now(dt.timezone.utc).isoformat(), "matches": report}, open(os.path.join(PROBE, "compare_E.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("готово")


if __name__ == "__main__":
    main()

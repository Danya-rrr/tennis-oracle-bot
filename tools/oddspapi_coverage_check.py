#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
oddspapi_coverage_check.py - перевірка C: покриття ITF Women (одиночка) за тоталами й форами геймів у Pinnacle, Superbet PL, Unibet SE (Kambi).

Запити: markets (1) і fixtures (1) рахуються в квоту; /v4/historical-odds безкоштовний (пауза 5.5 с, 1 запит на матч, 3 контори разом).
Виходить на ЗАВЕРШЕНИХ матчах (старт > 4 год тому). Нічого не купує й не ставить. Ключ не друкується й не пишеться.
Результат: oddspapi_probe_out/coverage_check.json (по матчах) і coverage_check.txt (підсумок). Сирі відповіді: каталог SCRATCH (поза проєктом).
Використання: python tools/oddspapi_coverage_check.py <SCRATCH-каталог> [кількість матчів, типово 40]
"""
import datetime as dt
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import oddspapi_history_check as H  # noqa: E402  (ключ читається там, не друкується)

BOOKS = ["pinnacle", "superbet.pl", "unibet.se"]


def classify(cat):
    """Каталог ринків -> {marketId: (вид, лінія, [id виходів])}; вид 'T' тотал геймів матчу, 'H' фора геймів матчу."""
    out = {}
    for m in cat:
        name = str(m.get("marketName") or "").lower()
        try:
            line = float(m.get("handicap"))
        except (TypeError, ValueError):
            continue
        ids = [str(o.get("outcomeId")) for o in (m.get("outcomes") or [])]
        outs = [str(o.get("outcomeName") or "").lower() for o in (m.get("outcomes") or [])]
        if name == "total games over under" and len(ids) == 2:
            out[str(m.get("marketId"))] = ("T", line, ids, outs)
        elif name == "game handicap" and len(ids) == 2:
            out[str(m.get("marketId"))] = ("H", line, ids, outs)
    return out


def analyse(h, book, cls, st):
    mk = ((h.get("bookmakers") or {}).get(book) or {}).get("markets") or {}
    res = {"T": {"lines": set(), "both": set(), "n_pre": 0, "n_post": 0, "last_pre": None},
           "H": {"lines": set(), "both": set(), "n_pre": 0, "n_post": 0, "last_pre": None}}
    for mid, (kind, line, ids, _outs) in cls.items():
        node = (mk.get(mid) or {}).get("outcomes") or {}
        sides = 0
        for oid in ids:
            v = ((node.get(oid) or {}).get("players") or {}).get("0") or []
            pre_ok = False
            for x in v:
                t = H.ts(x["createdAt"])
                r = res[kind]
                if t <= st:
                    r["n_pre"] += 1
                    if x.get("active") is not False and x.get("price"):
                        pre_ok = True
                        r["lines"].add(line)
                        if r["last_pre"] is None or t > r["last_pre"]:
                            r["last_pre"] = t
                else:
                    r["n_post"] += 1
            sides += 1 if pre_ok else 0
        if sides == 2:
            res[kind]["both"].add(line)
    out = {}
    for k, r in res.items():
        out[k] = {"lines": sorted(r["lines"]), "both_sides_lines": sorted(r["both"]), "n_pre": r["n_pre"], "n_post": r["n_post"],
                  "last_pre_gap_min": None if r["last_pre"] is None else round((st - r["last_pre"]) / 60, 1)}
    return out


def main():
    scratch = sys.argv[1]
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 40
    os.makedirs(scratch, exist_ok=True)
    os.makedirs(H.OUT, exist_ok=True)
    mp = os.path.join(scratch, "markets_raw.json")
    if os.path.exists(mp):                                          # повторний запуск не витрачає квоту
        cat = json.load(open(mp, encoding="utf-8"))
    else:
        cat, err = H.get("markets", sportId=12)
        if cat is None:
            print("markets:", err)
            return
        with open(mp, "w", encoding="utf-8") as f:
            json.dump(cat, f, ensure_ascii=False)
    cat = cat if isinstance(cat, list) else H.fx_list(cat)
    cls = classify(cat)
    print("ринків тоталу/фори геймів матчу:", sum(1 for v in cls.values() if v[0] == "T"), sum(1 for v in cls.values() if v[0] == "H"))
    today = dt.date.today()
    fp = os.path.join(scratch, "fixtures_raw.json")
    if os.path.exists(fp):
        fx = json.load(open(fp, encoding="utf-8"))
    else:
        d, err = H.get("fixtures", sportId=12, **{"from": (today - dt.timedelta(days=3)).isoformat(), "to": today.isoformat()})
        if d is None:
            print("fixtures:", err)
            return
        fx = H.fx_list(d)
        with open(fp, "w", encoding="utf-8") as f:
            json.dump(fx, f, ensure_ascii=False)
    now = time.time()
    itf = []
    for f in fx:
        c = str(H.g(f, "categoryName") or "").lower()
        p1, p2, st = str(H.g(f, "participant1Name") or ""), str(H.g(f, "participant2Name") or ""), H.g(f, "startTime")
        if "itf" in c and "women" in c and p1 and p2 and "/" not in p1 + p2 and st:
            try:
                if H.ts(st) < now - 4 * 3600:
                    itf.append(f)
            except ValueError:
                pass
    itf.sort(key=lambda f: H.ts(H.g(f, "startTime")))
    step = max(1, len(itf) // n)
    pick = itf[::step][:n]
    print(f"ITF Women одиночка завершених: {len(itf)}, береться {len(pick)}")
    rows = []
    for i, f in enumerate(pick, 1):
        fid, st = H.g(f, "fixtureId"), H.ts(H.g(f, "startTime"))
        hp = os.path.join(scratch, f"hist_{fid}.json")
        if os.path.exists(hp):
            h, err = json.load(open(hp, encoding="utf-8")), None
        else:
            h, err = H.get("historical-odds", pause=5.5, fixtureId=fid, bookmakers=",".join(BOOKS))
        row = {"fixtureId": fid, "p1": H.g(f, "participant1Name"), "p2": H.g(f, "participant2Name"), "tournament": H.g(f, "tournamentName"),
               "start_utc": dt.datetime.fromtimestamp(st, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "error": err, "books": {}}
        if h is not None:
            if not os.path.exists(hp):
                with open(hp, "w", encoding="utf-8") as fh:
                    json.dump(h, fh, ensure_ascii=False)
            for b in BOOKS:
                row["books"][b] = analyse(h, b, cls, st)
        rows.append(row)
        print(i, len(pick), "ok" if h is not None else err, flush=True)
    with open(os.path.join(H.OUT, "coverage_check.json"), "w", encoding="utf-8") as fh:
        json.dump({"ts": dt.datetime.now(dt.timezone.utc).isoformat(), "books": BOOKS, "pool": len(itf), "rows": rows}, fh, ensure_ascii=False, indent=1)
    print("готово")


if __name__ == "__main__":
    main()

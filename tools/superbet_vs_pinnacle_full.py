#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
superbet_vs_pinnacle_full.py - повне порівняння Superbet PL і Pinnacle за кешем історій OddsPapi (ITF Women, одиночка, тотал і фора геймів).

Лише читає кеш (markets_raw.json, fixtures_raw.json, hist_*.json) і coverage_check.json (щоб відокремити перші 40 матчів). Мережі немає.
Розрізняє: немає історії / немає ринку до старту / одна сторона / немає активної ціни на момент відсічки. Лінії порівнюються лише за однаковим значенням.
Ціни = журнал змін OddsPapi (post-hoc), не знімки, які бачив би бот; для рішень не використовувати. Висновків про прибутковість немає.
Використання: python tools/superbet_vs_pinnacle_full.py <КАТАЛОГ_КЕШУ> [вихідний_json]
"""
import collections
import json
import os
import random
import statistics as stt
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import oddspapi_coverage_check as C  # noqa: E402
import oddspapi_history_check as H  # noqa: E402
from superbet_full_download import pool  # noqa: E402
from superbet_vs_pinnacle import novig, price_at  # noqa: E402

SB, PN = "superbet.pl", "pinnacle"
CUTS = [360, 180, 60, 10]            # хвилин до старту
KINDS = ("T", "H")
DIFF_THR = (0.02, 0.05)              # «суттєва» розбіжність безмаржевої ймовірності: >= 2 і >= 5 п.п.


def pct(xs, f):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(f * len(xs)))]


def st(xs):
    if not xs:
        return {"n": 0}
    return {"n": len(xs), "mean": round(stt.mean(xs), 4), "median": round(stt.median(xs), 4), "min": round(min(xs), 4), "max": round(max(xs), 4),
            "p10": round(pct(xs, .1), 4), "p90": round(pct(xs, .9), 4), "p95": round(pct(xs, .95), 4)}


def state_at(series, cutoff):
    """(ціна|None, стан): 'active' | 'inactive' (остання запис <= cutoff неактивний) | 'norecord' (записів до cutoff ще не було)."""
    best = None
    for x in series or []:
        t = H.ts(x["createdAt"])
        if t <= cutoff and (best is None or t > best[0]):
            best = (t, x)
    if best is None:
        return None, "norecord"
    x = best[1]
    if x.get("active") is False or not x.get("price"):
        return None, "inactive"
    return float(x["price"]), "active"


def quotes_at(h, book, cls, kind, cutoff):
    """({лінія: (ціна1|None, ціна2|None)} з хоч одним активним боком, {'inactive': n, 'norecord': n} за всіма боками ринків виду kind)."""
    mk = ((h.get("bookmakers") or {}).get(book) or {}).get("markets") or {}
    out, cnt = {}, collections.Counter()
    for mid, (k, line, ids, _o) in cls.items():
        if k != kind:
            continue
        node = (mk.get(mid) or {}).get("outcomes") or {}
        ps = []
        for oid in ids:
            p, stt_ = state_at(((node.get(oid) or {}).get("players") or {}).get("0"), cutoff)
            ps.append(p)
            if stt_ != "active" and ((node.get(oid) or {}).get("players") or {}).get("0"):
                cnt[stt_] += 1
        if any(ps):
            out[line] = tuple(ps)
    return out, cnt


def first_active_h(h, book, cls, kind, start):
    """Години до старту першого запису з активною ціною (до старту) для виду kind; None, якщо ринку до старту не було."""
    mk = ((h.get("bookmakers") or {}).get(book) or {}).get("markets") or {}
    first = None
    for mid, (k, _l, _i, _o) in cls.items():
        if k != kind:
            continue
        for o in ((mk.get(mid) or {}).get("outcomes") or {}).values():
            for x in ((o.get("players") or {}).get("0") or []):
                t = H.ts(x["createdAt"])
                if t <= start and x.get("active") is not False and x.get("price") and (first is None or t < first):
                    first = t
    return None if first is None else (start - first) / 3600


def last_active_min(h, book, cls, kind, start):
    """За скільки хвилин до планового старту був останній активний запис (до старту); None, якщо активних не було."""
    mk = ((h.get("bookmakers") or {}).get(book) or {}).get("markets") or {}
    last = None
    for mid, (k, _l, _i, _o) in cls.items():
        if k != kind:
            continue
        for o in ((mk.get(mid) or {}).get("outcomes") or {}).values():
            for x in ((o.get("players") or {}).get("0") or []):
                t = H.ts(x["createdAt"])
                if t <= start and x.get("active") is not False and x.get("price") and (last is None or t > last):
                    last = t
    return None if last is None else (start - last) / 60


def anomalies(h, books=(SB, PN)):
    """Лічильники дивних записів у сирій історії (ціна <= 1, відсутнє createdAt/price)."""
    bad = collections.Counter()
    for b in books:
        bk = (h.get("bookmakers") or {}).get(b)
        if bk is None:
            bad[f"{b}:book_absent"] += 1
            continue
        for m in (bk.get("markets") or {}).values():
            for o in (m.get("outcomes") or {}).values():
                for x in ((o.get("players") or {}).get("0") or []):
                    if x.get("createdAt") is None:
                        bad[f"{b}:no_createdAt"] += 1
                    p = x.get("price")
                    if x.get("active") is not False and p is not None and float(p) <= 1.0:
                        bad[f"{b}:price_le_1"] += 1
    return bad


def status(q, cnt, ever):
    if not ever:
        return "no_market_pre_start"
    if any(a and b for a, b in q.values()):
        return "both_sides"
    if q:
        return "one_side_only"
    return "suspended_at_cutoff" if cnt.get("inactive") else "not_yet_quoted"


def boot_diff(a, b, n=2000, seed=7):
    """Bootstrap 95% інтервал різниці середніх (a - b) на рівні матчів."""
    if len(a) < 5 or len(b) < 5:
        return None
    rnd = random.Random(seed)
    d = []
    for _ in range(n):
        d.append(stt.mean(rnd.choices(a, k=len(a))) - stt.mean(rnd.choices(b, k=len(b))))
    d.sort()
    return {"diff": round(stt.mean(a) - stt.mean(b), 4), "ci95": [round(d[int(.025 * n)], 4), round(d[int(.975 * n) - 1], 4)], "n_a": len(a), "n_b": len(b)}


def main():
    scratch = sys.argv[1]
    outp = sys.argv[2] if len(sys.argv) > 2 else None
    cat = json.load(open(os.path.join(scratch, "markets_raw.json"), encoding="utf-8"))
    cls = C.classify(cat if isinstance(cat, list) else H.fx_list(cat))
    fx = pool(json.load(open(os.path.join(scratch, "fixtures_raw.json"), encoding="utf-8")))
    first40 = {r["fixtureId"] for r in json.load(open(os.path.join(H.OUT, "coverage_check.json"), encoding="utf-8"))["rows"]}
    matches = []
    anom = collections.Counter()
    for f in fx:
        fid = str(H.g(f, "fixtureId"))
        start = H.ts(H.g(f, "startTime"))
        m = {"fixtureId": fid, "p1": H.g(f, "participant1Name"), "p2": H.g(f, "participant2Name"), "tournament": H.g(f, "tournamentName"),
             "start_ts": start, "group": "first40" if fid in first40 else "rest", "history": False, "books": {}}
        hp = os.path.join(scratch, f"hist_{fid}.json")
        if not os.path.exists(hp):
            matches.append(m)
            continue
        h = json.load(open(hp, encoding="utf-8"))
        m["history"] = bool(h.get("bookmakers"))
        anom.update(anomalies(h))
        for kind in KINDS:
            for b in (SB, PN):
                ev = first_active_h(h, b, cls, kind, start)
                la = last_active_min(h, b, cls, kind, start)
                node = {"first_active_h": None if ev is None else round(ev, 2), "last_active_min_before_start": None if la is None else round(la, 1), "cuts": {}}
                for c in CUTS:
                    q, cnt = quotes_at(h, b, cls, kind, start - c * 60)
                    node["cuts"][str(c)] = {"status": status(q, cnt, ev is not None), "lines_both": sorted(k for k, v in q.items() if v[0] and v[1]),
                                            "lines_one": sorted(k for k, v in q.items() if bool(v[0]) != bool(v[1])), "q": {str(k): v for k, v in q.items()}}
                m["books"].setdefault(b, {})[kind] = node
        # порівняння ліній і ймовірностей
        m["cmp"] = {}
        for kind in KINDS:
            for c in CUTS:
                s = m["books"][SB][kind]["cuts"][str(c)]
                p = m["books"][PN][kind]["cuts"][str(c)]
                ls, lp = set(s["lines_both"]), set(p["lines_both"])
                rows = []
                for ln in sorted(ls & lp):
                    a, bq = s["q"][str(ln)], p["q"][str(ln)]
                    ps1, os_ = novig(*a)
                    pp1, op_ = novig(*bq)
                    rows.append({"line": ln, "ovr_sb": round(os_ - 1, 4), "ovr_pn": round(op_ - 1, 4), "dp": round(ps1 - pp1, 4)})
                m["cmp"][f"{kind}:{c}"] = {"common": rows, "only_sb": sorted(ls - lp), "only_pn": sorted(lp - ls), "n_sb": len(ls), "n_pn": len(lp)}
        matches.append(m)

    def sel(group=None):
        return [m for m in matches if m["history"] and (group is None or m["group"] == group)]

    def block(ms):
        res = {"matches": len(ms)}
        for kind in KINDS:
            r = {}
            r["first_active_h"] = {b: st([m["books"][b][kind]["first_active_h"] for m in ms if m["books"][b][kind]["first_active_h"] is not None]) for b in (SB, PN)}
            r["last_active_min_before_start"] = {b: st([m["books"][b][kind]["last_active_min_before_start"] for m in ms if m["books"][b][kind]["last_active_min_before_start"] is not None]) for b in (SB, PN)}
            r["ever_quoted_pre_start"] = {b: sum(1 for m in ms if m["books"][b][kind]["first_active_h"] is not None) for b in (SB, PN)}
            r["cuts"] = {}
            for c in CUTS:
                cc = {"status": {b: dict(collections.Counter(m["books"][b][kind]["cuts"][str(c)]["status"] for m in ms)) for b in (SB, PN)}}
                rows = [(m, m["cmp"][f"{kind}:{c}"]) for m in ms]
                allr = [x for _m, cm in rows for x in cm["common"]]
                cc["common_line_obs"] = len(allr)
                cc["matches_with_common_line"] = sum(1 for _m, cm in rows if cm["common"])
                cc["overround_sb"] = st([x["ovr_sb"] for x in allr])
                cc["overround_pn"] = st([x["ovr_pn"] for x in allr])
                dp = [abs(x["dp"]) for x in allr]
                cc["abs_novig_diff"] = st(dp)
                cc["signed_novig_diff"] = st([x["dp"] for x in allr])
                cc["share_abs_diff_ge"] = {f"{int(t * 100)}pp": (round(sum(1 for d in dp if d >= t) / len(dp), 4) if dp else None) for t in DIFF_THR}
                cc["n_lines_both_sb"] = sum(cm["n_sb"] for _m, cm in rows)
                cc["n_lines_both_pn"] = sum(cm["n_pn"] for _m, cm in rows)
                cc["lines_only_sb"] = sum(len(cm["only_sb"]) for _m, cm in rows)
                cc["lines_only_pn"] = sum(len(cm["only_pn"]) for _m, cm in rows)
                cc["matches_with_both_books_both_sides"] = sum(1 for _m, cm in rows if cm["n_sb"] and cm["n_pn"])
                both = [cm for _m, cm in rows if cm["n_sb"] and cm["n_pn"]]       # лише матчі, де котирують обидві контори
                cc["restricted_to_both_books"] = {"matches": len(both), "lines_sb": sum(cm["n_sb"] for cm in both), "lines_pn": sum(cm["n_pn"] for cm in both),
                                                  "common": sum(len(cm["common"]) for cm in both), "only_sb": sum(len(cm["only_sb"]) for cm in both), "only_pn": sum(len(cm["only_pn"]) for cm in both),
                                                  "only_pn_whole_number": sum(1 for cm in both for ln in cm["only_pn"] if float(ln) == int(ln)),
                                                  "only_pn_quarter_or_whole": sum(1 for cm in both for ln in cm["only_pn"] if (float(ln) * 2) % 1 == 0 and float(ln) == int(ln) or (float(ln) * 4) % 2 == 1),
                                                  "only_sb_whole_number": sum(1 for cm in both for ln in cm["only_sb"] if float(ln) == int(ln))}
                hist = collections.Counter(round(int(x["ovr_sb"] * 200) / 200, 3) for x in allr)       # кошики 0.5 п.п.
                cc["overround_sb_hist_0.5pp"] = {str(k): v for k, v in sorted(hist.items())}
                r["cuts"][str(c)] = cc
            res[kind] = r
        return res

    allm, g40, grest = sel(), sel("first40"), sel("rest")
    out = {"pool": len(fx), "histories_loaded": len(allm), "histories_missing": len(fx) - len(allm), "first40_in_pool": sum(1 for m in fx if str(H.g(m, "fixtureId")) in first40),
           "raw_anomalies": dict(anom), "all": block(allm), "first40": block(g40), "rest": block(grest)}
    # стабільність маржі: рівень матчу (середня маржа Superbet на спільних лінiях, T-60) між групами
    stab = {}
    for kind in KINDS:
        for c in (180, 60, 10):
            def per(ms):
                v = []
                for m in ms:
                    xs = [x["ovr_sb"] for x in m["cmp"][f"{kind}:{c}"]["common"]]
                    if xs:
                        v.append(stt.mean(xs))
                return v
            stab[f"{kind}:{c}"] = {"overround_sb_match_mean_diff_first40_minus_rest": boot_diff(per(g40), per(grest))}
    out["group_stability"] = stab
    # турніри
    tr = collections.defaultdict(list)
    for m in allm:
        tr[m["tournament"]].append(m)
    tour = []
    for name, ms in sorted(tr.items(), key=lambda kv: -len(kv[1])):
        row = {"tournament": name, "matches": len(ms)}
        for kind in KINDS:
            row[kind + "_sb_both_at60"] = sum(1 for m in ms if m["books"][SB][kind]["cuts"]["60"]["status"] == "both_sides")
            xs = [x["ovr_sb"] for m in ms for x in m["cmp"][f"{kind}:60"]["common"]]
            row[kind + "_ovr_sb_median_at60"] = None if not xs else round(stt.median(xs), 4)
            row[kind + "_ovr_sb_n_obs"] = len(xs)
        tour.append(row)
    out["tournaments"] = tour
    out["per_match"] = [{k: v for k, v in m.items() if k != "books"} | {"summary": {b: {kd: {"first_active_h": m["books"][b][kd]["first_active_h"], "status_by_cut": {c: m["books"][b][kd]["cuts"][c]["status"] for c in m["books"][b][kd]["cuts"]}}
                                                                                     for kd in KINDS} for b in m.get("books", {})}} for m in matches]
    out["note"] = "ціни = журнал змін OddsPapi (post-hoc); для рішень не використовувати; прибутковість не оцінюється"
    txt = json.dumps(out, ensure_ascii=False, indent=1)
    if outp:
        with open(outp, "w", encoding="utf-8") as f:
            f.write(txt)
    print(json.dumps({k: out[k] for k in ("pool", "histories_loaded", "histories_missing", "first40_in_pool", "raw_anomalies")}, ensure_ascii=False))


if __name__ == "__main__":
    main()

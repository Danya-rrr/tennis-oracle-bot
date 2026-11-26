#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
superbet_vs_pinnacle.py - Superbet PL проти Pinnacle за збереженою історією OddsPapi (тотал і фора геймів, ITF Women, перед стартом).

Нічого не качає: читає кеш, який лишив tools/oddspapi_coverage_check.py (markets_raw.json, fixtures_raw.json, hist_*.json), тож квота OddsPapi не витрачається.
Для кожної спільної лінії береться остання ціна, чинна за T хвилин до старту (T=60 і T=10), обидва боки обох контор.
Показує: маржу (овераунд) Superbet і Pinnacle, різницю безмаржевих імовірностей, коли вперше з'явився ринок і як часто оновлюється.
Висновок про прибутковість не робиться: історичних кефів для ставок немає, це лише порівняння двох книг.
Використання: python tools/superbet_vs_pinnacle.py <КАТАЛОГ_КЕШУ> [вихідний_json]
"""
import json
import os
import statistics as stt
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import oddspapi_coverage_check as C  # noqa: E402  (ключ тут не читається; get() не викликається)
import oddspapi_history_check as H  # noqa: E402

SB, PN = "superbet.pl", "pinnacle"


def price_at(series, cutoff):
    """Остання активна ціна із запису на момент cutoff (історія = журнал змін)."""
    best = None
    for x in series or []:
        t = H.ts(x["createdAt"])
        if t <= cutoff and (best is None or t > best[0]):
            best = (t, x)
    if best is None or best[1].get("active") is False or not best[1].get("price"):
        return None
    return float(best[1]["price"])


def lines_at(h, book, cls, kind, cutoff):
    """{лінія: (ціна1, ціна2)} для виду kind ('T' або 'H') станом на cutoff, лише обидва боки."""
    mk = ((h.get("bookmakers") or {}).get(book) or {}).get("markets") or {}
    out = {}
    for mid, (k, line, ids, _o) in cls.items():
        if k != kind:
            continue
        node = (mk.get(mid) or {}).get("outcomes") or {}
        ps = [price_at(((node.get(oid) or {}).get("players") or {}).get("0"), cutoff) for oid in ids]
        if all(ps):
            out[line] = (ps[0], ps[1])
    return out


def first_seen_h(h, book, cls, st):
    """За скільки годин до старту з'явився перший запис будь-якого ринку тоталу/фори (None, якщо немає)."""
    mk = ((h.get("bookmakers") or {}).get(book) or {}).get("markets") or {}
    first = None
    for mid in cls:
        for o in ((mk.get(mid) or {}).get("outcomes") or {}).values():
            for x in ((o.get("players") or {}).get("0") or []):
                t = H.ts(x["createdAt"])
                if t <= st and (first is None or t < first):
                    first = t
    return None if first is None else round((st - first) / 3600, 1)


def novig(p1, p2):
    a, b = 1 / p1, 1 / p2
    return a / (a + b), a + b


def stats(xs):
    xs = sorted(xs)
    if not xs:
        return None
    q = lambda f: xs[min(len(xs) - 1, int(f * len(xs)))]
    return {"n": len(xs), "mean": round(stt.mean(xs), 4), "median": round(stt.median(xs), 4), "p10": round(q(0.1), 4), "p90": round(q(0.9), 4)}


def main():
    scratch = sys.argv[1]
    outp = sys.argv[2] if len(sys.argv) > 2 else None
    cat = json.load(open(os.path.join(scratch, "markets_raw.json"), encoding="utf-8"))
    cls = C.classify(cat if isinstance(cat, list) else H.fx_list(cat))
    cov = json.load(open(os.path.join(H.OUT, "coverage_check.json"), encoding="utf-8"))
    res = {"T-60": {}, "T-10": {}}
    acc = {m: {k: {"ovr_sb": [], "ovr_pn": [], "dp": [], "dp_abs": [], "n_lines": 0, "n_matches": 0, "n_sb_only": 0} for k in ("T", "H")} for m in res}
    first_sb, first_pn, upd_sb, upd_pn, used = [], [], [], [], 0
    for r in cov["rows"]:
        hp = os.path.join(scratch, f"hist_{r['fixtureId']}.json")
        if r.get("error") or not os.path.exists(hp):
            continue
        h = json.load(open(hp, encoding="utf-8"))
        st = H.ts(r["start_utc"])
        used += 1
        a, b = first_seen_h(h, SB, cls, st), first_seen_h(h, PN, cls, st)
        if a is not None:
            first_sb.append(a)
        if b is not None:
            first_pn.append(b)
        for key, mins in (("T-60", 60), ("T-10", 10)):
            cut = st - mins * 60
            for kind in ("T", "H"):
                s, p = lines_at(h, SB, cls, kind, cut), lines_at(h, PN, cls, kind, cut)
                common = sorted(set(s) & set(p))
                A = acc[key][kind]
                if s:
                    A["n_matches"] += 1
                A["n_sb_only"] += len(set(s) - set(p))
                for ln in common:
                    ps1, os_ = novig(*s[ln])
                    pp1, op_ = novig(*p[ln])
                    A["ovr_sb"].append(os_ - 1)
                    A["ovr_pn"].append(op_ - 1)
                    A["dp"].append(ps1 - pp1)
                    A["dp_abs"].append(abs(ps1 - pp1))
                    A["n_lines"] += 1
    for key in res:
        for kind in ("T", "H"):
            A = acc[key][kind]
            res[key][kind] = {"matches_with_superbet": A["n_matches"], "common_lines": A["n_lines"], "superbet_lines_not_in_pinnacle": A["n_sb_only"],
                              "overround_superbet": stats(A["ovr_sb"]), "overround_pinnacle": stats(A["ovr_pn"]),
                              "novig_prob_diff_signed": stats(A["dp"]), "novig_prob_diff_abs": stats(A["dp_abs"])}
    out = {"matches_used": used, "first_quote_hours_before_start": {"superbet": stats(first_sb), "pinnacle": stats(first_pn)}, "by_cutoff": res,
           "note": "ціни = журнал змін OddsPapi (постфактум-історія), не знімки, які бот бачив би до старту; для рішень не використовувати"}
    txt = json.dumps(out, ensure_ascii=False, indent=1)
    print(txt)
    if outp:
        with open(outp, "w", encoding="utf-8") as f:
            f.write(txt)


if __name__ == "__main__":
    main()

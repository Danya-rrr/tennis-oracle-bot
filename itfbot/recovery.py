"""Дослідження повноти бази ITF: що саме відсутнє (рік × основна сітка/кваліфікація × рівень × країна), які гравчині мають пробіли.

Лише читає CSV. Вимірює відсутність двома незалежними способами:
  1) за турнірами: скільки різних турнірів (tourney_id) у тижні/півріччі порівняно з двома попередніми роками; країна береться з tourney_id;
  2) за рядками всередині турнірів: основна сітка має draw_size−1 матч, а гравчиня без посіву, що з'являється в пізнішому раунді, мусить мати виграний попередній
     (інакше матч попереднього раунду відсутній). Це оцінка знизу: byes і зняття дають хибні спрацювання, але в усі роки однаково.
"""
import csv, datetime, glob, os
from collections import Counter, defaultdict

from .config import DATA_DIR, ROUND_ORDER
from .dataaudit import _level_of, _valid_date
from .util import norm_name

QUAL = ("Q1", "Q2", "Q3", "Q4", "Q")
MAIN_R = {k: v for k, v in ROUND_ORDER.items() if v >= 7 and k not in ("RR", "BR", "ER")}


def _country(tid):
    p = (tid or "").split("-")
    return p[3] if len(p) > 4 and p[1] == "W" else "?"


def scan(data_dir=None, resolve=None):
    """-> словник сирих агрегатів (турніри, рядки, пропущені попередні раунди) лише для ITF-рівнів."""
    data_dir = data_dir or DATA_DIR
    tourn = {}
    pred_flags = Counter()                    # (рік, гравчиня) -> кількість турнірів, де відсутній виграний попередній раунд
    in_later = Counter()                      # рік -> скільки пар «гравчиня у пізнішому раунді»
    flagged = Counter()
    per_t = defaultdict(lambda: {"rounds": defaultdict(list)})
    for path in sorted(glob.glob(os.path.join(data_dir, "*.csv"))):
        with open(path, newline="", encoding="utf-8", errors="replace") as f:
            for r in csv.DictReader(f):
                if not _valid_date(r.get("tourney_date")):
                    continue
                lvl = _level_of(r)
                if lvl == "WTA-тур":
                    continue
                d = int(r["tourney_date"])
                tid = (r.get("tourney_id") or "").strip() or f"{os.path.basename(path)}:{r.get('tourney_name')}:{d}"
                rd = (r.get("round") or "").strip().upper()
                w, l = (r.get("winner_name") or "").strip(), (r.get("loser_name") or "").strip()
                if resolve:
                    w, l = resolve(w, (r.get("winner_id") or "").strip()), resolve(l, (r.get("loser_id") or "").strip())
                t = tourn.get((d // 10000, tid))
                if t is None:
                    t = tourn[(d // 10000, tid)] = {"date": d, "level": lvl, "country": _country(tid), "main": 0, "qual": 0, "draw": None}
                try:
                    t["draw"] = int(float(r.get("draw_size")))
                except (TypeError, ValueError):
                    pass
                if rd in QUAL:
                    t["qual"] += 1
                else:
                    t["main"] += 1
                    if rd in MAIN_R and not any(x in (r.get("score") or "") for x in ("W/O", "DEF")):
                        per_t[(d // 10000, tid)]["rounds"][MAIN_R[rd]].append((w, l, (r.get("winner_seed") or "").strip(), (r.get("loser_seed") or "").strip()))
    for (y, tid), v in per_t.items():
        rounds = sorted(v["rounds"])
        if len(rounds) < 2:
            continue
        for k in range(1, len(rounds)):
            prev_winners = {w for w, _, _, _ in v["rounds"][rounds[k - 1]]}
            for w, l, ws, ls in v["rounds"][rounds[k]]:
                for p, seed in ((w, ws), (l, ls)):
                    in_later[y] += 1
                    if not seed and p not in prev_winners:
                        flagged[y] += 1
                        pred_flags[(y, p)] += 1
    return {"tourn": tourn, "pred_flags": pred_flags, "in_later": in_later, "flagged": flagged}


def summarize(sc, last_year, last_month):
    T = sc["tourn"]
    years = sorted({y for y, _ in T})
    out = {"years": {}, "by_level": {}, "countries": [], "pred_missing": {}, "top_players": []}
    for y in years:
        ts = [t for (yy, _), t in T.items() if yy == y]
        main_t = [t for t in ts if t["main"]]
        q_t = [t for t in ts if t["qual"]]
        comp = [t["main"] / (t["draw"] - 1) for t in main_t if t["draw"] and t["draw"] >= 16]
        out["years"][y] = {"tournaments": len(ts), "main_rows": sum(t["main"] for t in ts), "qual_rows": sum(t["qual"] for t in ts),
                           "tournaments_with_qual": len(q_t), "mean_main_completeness": sum(comp) / len(comp) if comp else None}
        for lv in ("W10-15", "W25/35/40", "W50+"):
            lt = [t for t in ts if t["level"] == lv]
            out["by_level"][(y, lv)] = {"tournaments": len(lt), "main_rows": sum(t["main"] for t in lt), "qual_rows": sum(t["qual"] for t in lt)}
        out["pred_missing"][y] = (sc["flagged"][y], sc["in_later"][y])
    # країни: турніри за 2025 + частину 2026 проти того самого періоду 2024
    def cnt(y, upto_month=None):
        c = Counter()
        for (yy, _), t in T.items():
            if yy == y and t["main"] and (upto_month is None or t["date"] // 100 % 100 <= upto_month):
                c[t["country"]] += 1
        return c
    base, new = cnt(last_year - 1), cnt(last_year)
    if last_month < 12:
        base_part, new_part = cnt(last_year - 1, last_month), cnt(last_year, last_month)
    else:
        base_part, new_part = base, new
    rows = [(c, base[c], new[c]) for c in set(base) | set(new)]
    out["countries_full_prev_year"] = sorted(((c, b, n, b - n) for c, b, n in rows), key=lambda x: -x[3])[:12]
    rows2 = [(c, base_part[c], new_part[c]) for c in set(base_part) | set(new_part)]
    out["countries_same_period"] = sorted(((c, b, n, b - n) for c, b, n in rows2), key=lambda x: -x[3])[:12]
    out["top_players"] = [(y, p, n) for (y, p), n in sc["pred_flags"].most_common(15) if y >= last_year - 1]
    return out


def render(sm, last_year):
    L = ["ПОВНОТА ITF ЗА РОКАМИ (основна сітка / кваліфікація; лише ITF-рівні)"]
    L.append(f"   {'рік':<6}{'турнірів':>9}{'рядків осн.':>12}{'рядків кваліф.':>15}{'турн. із кваліф.':>17}{'повнота сітки':>15}{'відсутній попередній раунд':>28}")
    for y, d in sm["years"].items():
        if y < 2015:
            continue
        pm = sm["pred_missing"][y]
        L.append(f"   {y:<6}{d['tournaments']:>9}{d['main_rows']:>12}{d['qual_rows']:>15}{d['tournaments_with_qual']:>17}"
                 f"{(d['mean_main_completeness'] or 0):>15.1%}{(pm[0] / pm[1] if pm[1] else 0):>20.1%} ({pm[0]}/{pm[1]})")
    L.append("За рівнями (турнірів / рядків основної сітки / рядків кваліфікації):")
    for y in sm["years"]:
        if y >= 2022:
            L.append(f"   {y}: " + " | ".join(f"{lv}: {sm['by_level'][(y, lv)]['tournaments']}/{sm['by_level'][(y, lv)]['main_rows']}/{sm['by_level'][(y, lv)]['qual_rows']}" for lv in ("W10-15", "W25/35/40", "W50+")))
    L.append(f"Країни з найбільшою втратою турнірів ({last_year - 1} → {last_year}, повні роки; можливий недобір поточного року): " +
             ", ".join(f"{c} {b}→{n}" for c, b, n, _ in sm["countries_full_prev_year"][:10]))
    L.append(f"Те саме за однаковий період року: " + ", ".join(f"{c} {b}→{n}" for c, b, n, _ in sm["countries_same_period"][:10]))
    L.append("Гравчині з найбільшою кількістю турнірів, де бракує виграного попереднього раунду (оцінка знизу): " + ", ".join(f"{p} ({y}): {n}" for y, p, n in sm["top_players"][:10]))
    return "\n".join(L)


def data_coverage_cmd(a):
    from .identity import get_resolver
    ident = getattr(a, "identity_log", None)
    res = None if ident == "none" else get_resolver(None if not ident else ident)
    import itfbot.recovery as me
    sc = scan(a.data_dir, res)
    print(render(summarize(sc, a.year, a.month), a.year))

#!/usr/bin/env python3
"""Бектест правила ставки на СПРАВЖНІХ кефах ITF (odds_history.csv: відкриття й закриття тоталів польських контор із `fill`).

Без витоку: модель для матчу — зріз `model.build(until=…)` (навчання лише на рядках, що за класом L визначились до відсічки,
план контуру A §3.3), де відсічка — найпізніша з --cuts, що не пізніша за день матчу. Матчі до першої відсічки не оцінюються.
Правило — те саме, що в боті (core_match: відбір «сильна проти слабкої», очікуваний результат ≥ CORE_MIN_EDGE за моделлю й ≥ 0
песимістично, найкраща лінія за ядром; з 09.12.2026 — за P з поправкою calibration, ставкою стає лише «менше» .5 з 13.5–17.5).
Лінії лише 13.5–18.5 (CORE_LINES). P у ставках («обіцяно», avg_p_model) — P рішення; у dump.csv — сира P моделі. Податок — config.USER_BOOKS. Розрахунок — за фактичною
кількістю геймів (менше L виграє). Ставка — 1 одиниця (без Келлі), щоб ROI не залежав від розміру банку.

Сценарії ціни: close — закриття (консервативно: ринок уже все знає), open — відкриття (раніша ставка; CLV = відкриття / закриття − 1).
Як у робочому запуску (core_cmds._evaluate), у core_match ідуть назва турніру (meta["t"], з неї рівень), кваліфікація й
покриття. Покриття в odds_history.csv немає: воно відновлюється з data/wta*.csv за турніром і близькою датою (surface_of;
беруться лише назва, дата й покриття, не результати). Не відновилось — порожнє (частка друкується).
Відмінність від робочого запуску, що лишається: кефів на перемогу в odds_history.csv немає, тому odds12 не передається.
Контори: кожна окремо і «найкраща з контор власника» (на кожній лінії найбільший кеф після податку).
core_match приймає один податок на виклик, тому якщо у «найкращої» лінії взяті в контор з різними податками,
матч оцінюється окремо по кожній групі ліній з одним податком (як `--quote` у боті: оцінка 0–100 і поправка
analyze на число ринків — за лініями групи), а з пропозицій груп береться одна. За однакового податку група одна.

  python tools/odds_backtest.py --out ТЕКА [--cuts 2026-01-01,2026-04-01,2026-07-01,2026-10-01] [--odds odds_history.csv]

Лише читає проєкт; моделі зрізів будуються в тимчасовій теці й видаляються. Мережі не потрібно.
Обмеження: вибірка — матчі гравчинь, яких `fill` підтягнув для кандидатів, тобто НЕ випадкова; висновок про прибутковість можливий
лише на великій кількості ставок (кілька сотень), а тут їх десятки. Це перевірка інструмента й перший погляд, а не доказ.
"""
import argparse, contextlib, csv, datetime, glob, io, json, math, os, re, shutil, sys, tempfile, unicodedata
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from itfbot import config, model                                          # noqa: E402
from itfbot.auto import _tkey                                              # noqa: E402
from itfbot.config import CORE_LINES, USER_BOOKS                          # noqa: E402
from itfbot.core.match import _core_index, core_ctx, core_match, core_resolve_any   # noqa: E402
from itfbot.analysis import analyze_match                                    # noqa: E402
from itfbot.util import _surf_norm, level_group                              # noqa: E402

BOOK_COL = {"Superbet.pl": "superbet.pl", "eFortuna.pl": "efortuna.pl", "Betclic.pl": "betclic.pl"}   # назви в odds_history -> USER_BOOKS
BEST = "best"
RULES = ("core", "analyze")      # core — рішення двигуна (core_match); analyze — офіційне рішення analyze (поправки, межа похибки, розрив з ринком)
SURF_BACK, SURF_AHEAD = 13, 2    # вікно рядків бази для покриття, днів від дня матчу: назад — дата тижневого джерела є понеділком
                                 # турніру (до двох тижнів); уперед — кваліфікацію грають у вихідні перед цим понеділком


def level_of(tournament):
    """'W75 Trnava' / 'W35+H Vigo' -> 75 / 35; невідомо -> None (analyze бере поправку найгіршого випадку)."""
    m = re.match(r"\s*W(\d+)\b", str(tournament or ""), re.I)
    return int(m.group(1)) if m else None


def surface_keys(tournament: str) -> tuple[str, str]:
    """-> (повна назва з рівнем і номером, назва місця auto._tkey); країна в дужках, '+H' і 'Qualification' прибираються."""
    s = re.sub(r"\([^)]*\)|\+\s*H\b|\b(qualification|qualifying)\b", " ", str(tournament or ""), flags=re.I)
    plain = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", plain).split()), _tkey(s)


def surface_index(data_dir: str | None = None) -> tuple[dict, dict]:
    """Покриття турнірів із жіночих CSV бази: (за повною назвою {назва: {день: {покриття}}},
    за місцем {місце: {(рівень W або None, день): {покриття}}}). Читаються лише tourney_name, tourney_date і surface —
    результати матчів сюди не потрапляють. Рядки пізніші за відсічку моделі теж читаються: покриття турніру відоме до матчу."""
    full, venue = {}, {}
    for path in sorted(glob.glob(os.path.join(data_dir or config.DATA_DIR, "wta*.csv"))):
        with open(path, newline="", encoding="utf-8", errors="replace") as f:
            for r in csv.DictReader(f):
                surf = _surf_norm(r.get("surface"))
                if not surf:
                    continue
                try:
                    d = str(int(r["tourney_date"]))
                    day = datetime.date(int(d[:4]), int(d[4:6]), int(d[6:])).toordinal()
                except (KeyError, TypeError, ValueError):
                    continue
                name, place = surface_keys(r.get("tourney_name"))
                if name:
                    full.setdefault(name, {}).setdefault(day, set()).add(surf)
                if place:
                    venue.setdefault(place, {}).setdefault((level_of(r.get("tourney_name")), day), set()).add(surf)
    return full, venue


def surface_of(idx: tuple[dict, dict], tournament: str, day: int) -> str:
    """Покриття турніру матчу дня day (ordinal) або ''. Спершу рядки з тією самою повною назвою, далі з тим самим місцем
    (номер турніру не враховується; різні явні рівні W — різні турніри). Лише в межах [day − SURF_BACK, day + SURF_AHEAD]:
    найближча дата не пізніше матчу, а без неї найближча після. Різні покриття на цю дату — ''."""
    name, place = surface_keys(tournament)
    level, same_place = level_of(tournament), {}
    for (lv, d), surfs in idx[1].get(place, {}).items():
        if level is None or lv is None or lv == level:
            same_place.setdefault(d, set()).update(surfs)
    for days in (idx[0].get(name, {}), same_place):
        near = [d for d in days if day - SURF_BACK <= d <= day + SURF_AHEAD]
        if not near:
            continue
        past = [d for d in near if d <= day]
        found = days[max(past) if past else min(near)]
        return next(iter(found)) if len(found) == 1 else ""
    return ""


def load_history(path):
    ms = {}
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            slug = BOOK_COL.get(r["book"])
            if not slug:
                continue
            try:
                line = float(r["line"])
                tg = int(r["total_games"])
            except (TypeError, ValueError):
                continue
            m = ms.setdefault(r["match_id"], {"id": r["match_id"], "start": r["start"], "tournament": r["tournament"], "qual": r["qual"] == "1",
                                              "p1": r["p1"], "p2": r["p2"], "total": tg, "odds": defaultdict(dict)})
            for k in ("open_under", "close_under", "open_over", "close_over"):
                try:
                    m["odds"][slug].setdefault(line, {})[k] = float(r[k])
                except (TypeError, ValueError):
                    pass
    return ms


def quotes(m, book, price):
    """[('U', L, кеф)] для лінії 13.5–18.5 контори book (або найкраща з контор власника) і {L: (контора, кеф, відкриття, закриття)}."""
    books = list(USER_BOOKS) if book == BEST else [book]
    q, src = [], {}
    for L in CORE_LINES:
        cand = []
        for b in books:
            o = m["odds"].get(b, {}).get(L)
            k = price + "_under"
            if o and o.get(k):
                cand.append((o[k] * (1.0 - USER_BOOKS[b][1]), b, o))
        if cand:
            _, b, o = max(cand, key=lambda x: x[0])
            q.append(("U", L, o[k]))
            src[L] = (b, o[k], o.get("open_under"), o.get("close_under"))
    return q, src


def settle(total, line, odds, tax):
    if total == line:
        return 0.0                                   # лінії .5 — повернення неможливе; про всяк випадок
    return odds * (1.0 - tax) - 1.0 if total < line else -1.0


def tax_groups(q, src):
    """Лінії q за податком контори, чий кеф узято: core_match приймає один податок на виклик. -> [(податок, [лінії])]"""
    groups = {}
    for item in q:
        groups.setdefault(USER_BOOKS[src[item[1]][0]][1], []).append(item)
    return list(groups.items())


def core_pick(ev):
    """Ставка двигуна -> (ранг, лінія, p, pl) або None; p, pl — P рішення («обіцяно»): з 09.12.2026 (рішення власника)
    СТАВКА лише на «менше» .5 з поправкою calibration, тож це bets["pc"]/["plc"], як p_win/p_win_lower в analyze.
    Ранг повторює порядок вибору core_match: спершу пріоритетний кеф, далі q."""
    b = ev.get("best")
    if ev["verdict"] != "СТАВКА" or not b or b["kind"] != "U":
        return None
    if not b.get("cal"):
        raise ValueError(f"СТАВКА на ринку без поправки calibration: {b['kind']} {b['key']}")
    return (b["pri"], b["q"]), b["key"], b["pc"], b["plc"]


def analyze_pick(ev, m, src, price, count_why, stats):
    """Офіційне рішення analyze -> (ранг = нижня межа EV, лінія, p, pl) або None.
    count_why: рахувати причини відмови там, де двигун ставив."""
    over = {L: m["odds"][src[L][0]][L].get(price + "_over") for L in src}
    a = analyze_match(ev, odds_age_s=60, level=level_of(m["tournament"]), over={L: o for L, o in over.items() if o})
    ch = a.get("chosen")
    if a["decision"] == "BET" and ch and ch["kind"] == "U":
        return ch["ev_lower_bound"], ch["key"], ch["p_win"], ch["p_win_lower"]
    if ev["verdict"] == "СТАВКА" and count_why:
        for x in a.get("markets") or []:
            if x["kind"] == "U" and x["key"] == (ev.get("best") or {}).get("key"):
                for why in x["reasons"]:
                    text = re.sub(r"[+−-]?\d+(?:[.,]\d+)?", "N", why.split(":")[0].split("(")[0])
                    stats["analyze_why: " + text.strip()[:60]] += 1
    return None


def summarise(bets):
    """Підсумок сценарію. roi_se = sd/√n — ніби ставки незалежні.
    Залежність (ті самі гравчині в кількох матчах, один турнір чи день, спільна модель зрізу) не врахована, тож
    справжня невизначеність може бути більшою; за малого n і сама SE неточна."""
    n = len(bets)
    if not n:
        return {"bets": 0}
    pr = [b["profit"] for b in bets]
    mean = sum(pr) / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in pr) / (n - 1)) if n > 1 else float("nan")
    clv = [b["clv"] for b in bets if b.get("clv") is not None]
    return {"bets": n, "wins": sum(1 for b in bets if b["profit"] > 0), "hit": sum(1 for b in bets if b["profit"] > 0) / n,
            "avg_odds": sum(b["odds"] for b in bets) / n, "roi": mean, "roi_se": sd / math.sqrt(n) if n > 1 else None,
            "profit_units": sum(pr), "avg_p_model": sum(b["p"] for b in bets) / n,
            "clv_mean": (sum(clv) / len(clv)) if clv else None, "clv_n": len(clv)}


DUMP_COLS = ["match", "date", "tournament", "surf", "cut", "p1", "p2", "fav", "dog", "verdict", "share", "score", "dog_n", "line", "p", "pl", "total", "under"] +     [f"{b}_{k}" for b in USER_BOOKS for k in ("open_under", "close_under", "open_over", "close_over")]


def run(odds_path, cuts, out=print, dump=None):
    """dump — список, куди додаються рядки «матч × лінія» (DUMP_COLS) для досліджень калібровки; None — без вивантаження."""
    ms = load_history(odds_path)
    cuts = sorted(cuts)
    buckets, skipped = defaultdict(list), {"before_first_cut": 0}
    for m in ms.values():
        d = m["start"][:10]
        prior = [c for c in cuts if c <= d]
        if not prior:
            skipped["before_first_cut"] += 1
            continue
        buckets[prior[-1]].append(m)
    scen = [(b, p, r) for r in RULES for b in list(USER_BOOKS) + [BEST] for p in ("close", "open")]
    bets = {s: [] for s in scen}
    stats = defaultdict(int)
    surfaces = surface_index()
    td = tempfile.mkdtemp(prefix="odds_bt_")
    try:
        for cut in cuts:
            if not buckets.get(cut):
                continue
            mp, dp = os.path.join(td, f"m_{cut}.json"), os.path.join(td, f"d_{cut}.json")
            out(f"зріз {cut}: збірка моделі (до відсічки), матчів для оцінки {len(buckets[cut])}…")
            with contextlib.redirect_stdout(io.StringIO()):
                model.build(64.0, 0.75, model_path=mp, dq_path=dp, until=cut)
            ctx = core_ctx(mp, dp)
            _core_index(ctx)
            for m in buckets[cut]:
                r1, s1, _ = core_resolve_any(m["p1"], ctx)
                r2, s2, _ = core_resolve_any(m["p2"], ctx)
                if s1 not in ("ok", "heur") or s2 not in ("ok", "heur") or r1 == r2:
                    stats["unresolved"] += 1
                    continue
                stats["evaluated"] += 1
                day = datetime.date.fromisoformat(m["start"][:10]).toordinal()
                surf, meta = surface_of(surfaces, m["tournament"], day), {"t": m["tournament"]}      # як core_cmds._evaluate
                stats["surface_empty"] += not surf
                stats["level_unknown"] += level_group(m["tournament"]) is None
                if dump is not None:
                    ev0 = core_match(ctx, r1, r2, surf, day, m["qual"], s1, s2, meta=meta)          # відбір не залежить від кефів
                    for L in CORE_LINES:
                        if not any(m["odds"].get(b, {}).get(L) for b in USER_BOOKS):
                            continue
                        p = ev0["mk"]["pu"][L]
                        row = {"match": m["id"], "date": m["start"][:10], "tournament": m["tournament"], "surf": surf, "cut": cut, "p1": r1, "p2": r2, "fav": ev0["fav"], "dog": ev0["dog"],
                               "verdict": ev0["verdict"], "share": round(ev0["share"], 4), "score": round(ev0["score"], 1), "dog_n": ev0["D"]["n"],
                               "line": L, "p": round(p, 5), "pl": round(min(ev0["ml"]["pu"][L], p), 5), "total": m["total"],
                               "under": int(m["total"] < L)}
                        for b in USER_BOOKS:
                            for k in ("open_under", "close_under", "open_over", "close_over"):
                                row[f"{b}_{k}"] = m["odds"].get(b, {}).get(L, {}).get(k, "")
                        dump.append(row)
                verdicts = set()
                for book, price, rule in scen:
                    q, src = quotes(m, book, price)
                    if not q:
                        continue
                    picks = []
                    for tax, part in tax_groups(q, src):
                        ev = core_match(ctx, r1, r2, surf, day, m["qual"], s1, s2, None, part, tax, meta=meta)
                        verdicts.add(ev["verdict"])
                        if rule == "core":
                            pick = core_pick(ev)
                        else:
                            pick = analyze_pick(ev, m, src, price, book == "superbet.pl" and price == "close", stats)
                        if pick:
                            picks.append(pick)
                    if not picks:
                        continue
                    _rank, line, p_, pl_ = max(picks, key=lambda x: x[0])
                    bk, odds, o_open, o_close = src[line]
                    clv = (o_open / o_close - 1.0) if price == "open" and o_open and o_close else None
                    bets[(book, price, rule)].append({"match": m["id"], "date": m["start"][:10], "p1": r1, "p2": r2, "tournament": m["tournament"],
                                                      "line": line, "book": bk, "odds": odds, "p": p_, "pl": pl_, "total": m["total"],
                                                      "profit": settle(m["total"], line, odds, USER_BOOKS[bk][1]), "clv": clv, "cut": cut})
                for v in verdicts:
                    stats["verdict_" + v] += 1
    finally:
        shutil.rmtree(td, ignore_errors=True)
    res = {"matches": len(ms), "skipped": skipped, "stats": dict(stats), "cuts": cuts,
           "scenarios": {f"{b}|{p}|{r}": summarise(bets[(b, p, r)]) for b, p, r in scen},
           "bets": {f"{b}|{p}|{r}": bets[(b, p, r)] for b, p, r in scen}}
    return res


def _share(stats: dict, key: str) -> str:
    n, total = stats.get(key, 0), stats.get("evaluated", 0)
    return f"{n} з {total} ({n / total:.1%})" if total else "0"


def render(res):
    L = [f"Матчів з кефами контор власника: {res['matches']}; оцінено моделлю: {res['stats'].get('evaluated', 0)}; "
         f"не зіставлено імена: {res['stats'].get('unresolved', 0)}; до першої відсічки: {res['skipped']['before_first_cut']}",
         f"Серед оцінених: покриття не відновлено — {_share(res['stats'], 'surface_empty')}; "
         f"рівень турніру з назви невідомий — {_share(res['stats'], 'level_unknown')}",
         "Вердикти (хоч в одному сценарії): " + ", ".join(f"{k[8:]} {v}" for k, v in sorted(res["stats"].items()) if k.startswith("verdict_")),
         "Чому analyze відмовив там, де двигун ставив (Superbet, закриття; причин може бути кілька): "
         + "; ".join(f"{k[13:]} — {v}" for k, v in sorted(res["stats"].items(), key=lambda x: -x[1]) if k.startswith("analyze_why: ")),
         "", "| Правило | Контора | Ціна | Ставок | Виграно | Сер. кеф | ROI на ставку | ± SE | Прибуток, од. | CLV (відкр./закр.) |",
         "|---|---|---|---|---|---|---|---|---|---|"]
    for k, s in res["scenarios"].items():
        b, p, r = k.split("|")
        name = "найкраща з трьох" if b == BEST else USER_BOOKS[b][0]
        if not s["bets"]:
            L.append(f"| {r} | {name} | {p} | 0 | | | | | | |")
            continue
        se = "" if s["roi_se"] is None else "{:.1f}%".format(100 * s["roi_se"])
        clv = "" if s["clv_mean"] is None else "{:+.1f}% (n={})".format(100 * s["clv_mean"], s["clv_n"])
        L.append(f"| {r} | {name} | {p} | {s['bets']} | {s['wins']} ({s['hit']:.0%}) | {s['avg_odds']:.2f} | {100 * s['roi']:+.1f}% | "
                 f"{se} | {s['profit_units']:+.2f} | {clv} |")
    L.append("\nROI = прибуток на 1 од. ставки після податку контори. Вибірка невипадкова й мала: це перевірка, а не доказ прибутковості.")
    L.append("± SE пораховано так, ніби ставки незалежні: залежність (ті самі гравчині, турнір, день) не врахована, "
             "тож справжня невизначеність може бути більшою. Рядки таблиці — ті самі матчі в різних сценаріях, "
             "а не незалежні перевірки.")
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--odds", default=os.path.join(config.HERE, "odds_history.csv"))
    ap.add_argument("--cuts", default="2026-01-01,2026-04-01,2026-07-01,2026-10-01")
    ap.add_argument("--out", required=True)
    ap.add_argument("--dump", action="store_true", help="ще й таблиця «матч × лінія» (dump.csv) для досліджень калібровки")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    out = os.path.realpath(a.out)
    if os.path.commonpath([out, os.path.realpath(config.HERE)]) == os.path.realpath(config.HERE):
        raise SystemExit("--out: поза проєктом")
    os.makedirs(out, exist_ok=True)
    rows = [] if a.dump else None
    res = run(a.odds, [c.strip() for c in a.cuts.split(",") if c.strip()], dump=rows)
    if rows is not None:
        with open(os.path.join(out, "dump.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, DUMP_COLS)
            w.writeheader()
            w.writerows(rows)
    with open(os.path.join(out, "odds_backtest.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    txt = render(res)
    with open(os.path.join(out, "odds_backtest.md"), "w", encoding="utf-8") as f:
        f.write(txt + "\n")
    print(txt)
    return 0


if __name__ == "__main__":
    sys.exit(main())

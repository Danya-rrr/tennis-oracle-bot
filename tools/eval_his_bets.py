#!/usr/bin/env python3
"""Compare a bettor's real bets (data/raw/friend_bets.csv) with the bot model on the same matches, without leakage (T-030).

For every bet the model is a snapshot `model.build(until=cut)`: trained only on tournaments that ended strictly before `cut`
(the same mechanism as tools/odds_backtest.py, plan A §3.3). `cut` is the earlier of the match day and the bet day. The bet's own
outcome never enters the model; it is used only as the fact.
Dates: given in the file; else the same pair on a dated row of the file; else the match in data/ (Aug-Dec 2026); else
--undated-cut (assumption, reported separately).
Markets priced: total games (under/over, .5 lines) and game handicap (either player). The model is PRE-MATCH; most bets in the file
are live, so the bettor knew the score at bet time and the model did not. The raw model probability is used: calibration.KNOTS was
fitted on 01-11.2026 and would leak into these months.

Run:  python tools/eval_his_bets.py --out DIR [--bets data/raw/friend_bets.csv] [--undated-cut 2026-09-01]
Writes DIR/eval_rows.csv, DIR/summary.json, DIR/summary.md. No network. Snapshots are built in a temp dir and deleted.
"""
import argparse, contextlib, csv, datetime, hashlib, io, json, math, os, random, re, shutil, sys, tempfile
from collections import Counter, defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from itfbot import model                                                         # noqa: E402
from itfbot.config import CORE_MIN_EDGE, HERE                                    # noqa: E402
from itfbot.core.distributions import _mkt_p, _mkt_push                          # noqa: E402
from itfbot.core.markets import pess                                             # noqa: E402
from itfbot.core.match import _core_index, core_ctx, core_match, core_resolve_any   # noqa: E402
from itfbot.data import load_matches                                             # noqa: E402
from itfbot.util import same_player                                              # noqa: E402
from collapse_research import SEED, data_fingerprint, git_sha                    # noqa: E402

MARKETS = ("total_games", "game_handicap")
OK = ("ok", "heur")
DB_FROM, DB_TO = 20260801, 20261231
N_BOOT = 2000
DEFAULT_TAX = 0.12
EXCLUDED = "ВИКЛЮЧЕНО"            # core_match verdict: the bot would not consider the match at all


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _day(s):
    """'2026-10-11' or '2026-10-11 13:36' -> date or None."""
    try:
        return datetime.date.fromisoformat((s or "").strip()[:10])
    except ValueError:
        return None


def load_bets(path):
    with open(path, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        r["odds_f"], r["stake_f"], r["payout_f"], r["line_f"] = _f(r["odds"]), _f(r["stake_pln"]), _f(r["payout_pln"]), _f(r["line"])
        r["profit_f"] = _f(r["profit_pln"])
    return rows


def realised_tax(r):
    """Tax actually applied, from a won bet's payout (includes promos and the extra 10% over 2280 zl); None if not derivable."""
    if r["result"] != "won" or not r["odds_f"] or not r["stake_f"] or not r["payout_f"]:
        return None
    return max(0.0, 1.0 - r["payout_f"] / (r["stake_f"] * r["odds_f"]))


def book_taxes(rows):
    """Typical tax per bookmaker = median over won bets without the extra PIT (payout <= 2280)."""
    by = defaultdict(list)
    for r in rows:
        t = realised_tax(r)
        if t is not None and r["payout_f"] <= 2280:
            by[r["bookmaker"]].append(t)
    return {b: sorted(v)[len(v) // 2] for b, v in by.items()}


def same_pair(a1, a2, b1, b2):
    return (same_player(a1, b1) and same_player(a2, b2)) or (same_player(a1, b2) and same_player(a2, b1))


def find_db(matches, p1, p2):
    return [m for m in matches if same_pair(p1, p2, m["w"], m["l"])]


def assign_dates(rows, matches, undated_cut):
    """Adds date (match day), cut (first forbidden day for the snapshot) and date_src; may replace abbreviated names
    with the full ones from a dated row of the same pair."""
    dated = [r for r in rows if _day(r["match_date"])]
    for r in rows:
        r["db"] = None
        if r["doubles"] == "yes":
            continue
        hits = find_db(matches, r["player1"], r["player2"])
        md, bd = _day(r["match_date"]), _day(r["bet_placed_at"])
        if md:
            src = "file"
        else:
            twin = next((t for t in dated if same_pair(r["player1"], r["player2"], t["player1"], t["player2"])), None)
            if twin:
                md, src = _day(twin["match_date"]), "pair_in_file"
                r["player1"], r["player2"] = (twin["player1"], twin["player2"]) if same_player(r["player1"], twin["player1"]) \
                    else (twin["player2"], twin["player1"])
            elif len({m["date"] for m in hits}) == 1:
                md, src = datetime.date(hits[0]["date"] // 10000, hits[0]["date"] // 100 % 100, hits[0]["date"] % 100), "db"
            else:
                md, src = None, "undated"
        if md:
            near = [m for m in hits if abs(datetime.date(m["date"] // 10000, m["date"] // 100 % 100, m["date"] % 100).toordinal()
                                           - md.toordinal()) <= 7]
            r["db"] = near[0] if len(near) == 1 else None
            cut = min(md, bd) if bd else md
        else:
            cut = undated_cut
        r["date"], r["cut"], r["date_src"] = (md or undated_cut), cut, src
    return rows


def qual_lvl(r):
    t = r["tournament"] or ""
    qual = "qualifying" in t.lower()
    m = re.search(r"\bW(\d+)\b", t)
    lvl = int(m.group(1)) if m else None
    db = r["db"]
    if db:
        qual = qual or str(db.get("rd") or "").upper().startswith("Q")
        lvl = lvl or (int(_f(db.get("lvl"))) if _f(db.get("lvl")) else None)
    return qual, lvl


def price(ev, market, side, line):
    """Pre-match probability of the bet winning and its pessimistic value, or (None, None)."""
    dm, dl = ev["mk"]["d"], ev["ml"]["d"]
    if market == "total_games":
        pu = ev["mk"]["pu"].get(line, _mkt_p(dm, "U", line))
        pul = min(ev["ml"]["pu"].get(line, _mkt_p(dl, "U", line)), pu)
        if side == "under":
            return pu, pul
        po, pol = 1.0 - pu - _mkt_push(dm, "U", line), 1.0 - pul - _mkt_push(dl, "U", line)
        return po, pess(po, pol)
    # game handicap: M = favourite games minus underdog games
    if side == "fav":
        p, pl = _mkt_p(dm, "H", line), _mkt_p(dl, "H", line)
    else:
        p, pl = (sum(v for k, v in d["M"].items() if k < -line) for d in (dm, dl))
    return p, pess(p, pl)


def evaluate(r, ctx, taxes):
    """One bet -> result row (dict) with model numbers, or a row with skip reason."""
    out = {k: r[k] for k in ("id", "bookmaker", "live", "minutes_after_start", "market", "selection", "result", "score")}
    out.update({"p1": r["player1"], "p2": r["player2"], "line": r["line_f"], "odds": r["odds_f"], "date": r["date"].isoformat(),
                "cut": r["cut"].isoformat(), "date_src": r["date_src"], "stake": r["stake_f"], "profit": r["profit_f"]})
    tax = realised_tax(r)
    out["tax"] = tax if tax is not None else taxes.get(r["bookmaker"], DEFAULT_TAX)

    def skip(why):
        out["skip"] = why
        return out
    if r["market"] not in MARKETS:
        return skip("market_not_priced")
    if r["line_f"] is None or r["odds_f"] is None:
        return skip("no_line_or_odds")
    if r["result"] not in ("won", "lost"):
        return skip("void")
    if abs(r["line_f"] - math.floor(r["line_f"]) - 0.5) > 1e-9:
        return skip("whole_line")
    r1, s1, _ = core_resolve_any(r["player1"], ctx)
    r2, s2, _ = core_resolve_any(r["player2"], ctx)
    out.update({"st1": s1, "st2": s2})
    if s1 not in OK and s2 not in OK:
        return skip("both_unknown")             # men, juniors outside the base, or names the base does not know
    if "amb" in (s1, s2) or r1 == r2:
        return skip("ambiguous_name")
    qual, lvl = qual_lvl(r)
    ev = core_match(ctx, r1, r2, "", r["date"].toordinal(), qual, s1, s2, lvl=lvl)
    if r["market"] == "total_games":
        side = r["selection"]
    else:
        pick = r["selection"]
        is1, is2 = pick == r["player1"], pick == r["player2"]
        if not (is1 or is2):
            is1, is2 = same_player(pick, r["player1"]), same_player(pick, r["player2"])
        if is1 == is2:
            return skip("selection_unmatched")
        side = "fav" if (r1 if is1 else r2) == ev["fav"] else "dog"
        if r["line_f"] > 0:
            return skip("plus_handicap")
    line = abs(r["line_f"])
    p, pl = price(ev, r["market"], side, line)
    eff = r["odds_f"] * (1.0 - out["tax"])
    out.update({"fav": ev["fav"], "dog": ev["dog"], "fav_n": ev["F"]["n"], "dog_n": ev["D"]["n"], "qual": int(qual),
                "share": round(ev["share"], 4), "verdict_pre": ev["verdict"], "side": side,
                "p_model": round(p, 4), "p_pess": round(pl, 4) if pl is not None else None,
                "breakeven": round(1.0 / eff, 4), "ev_model": round(p * eff - 1.0, 4),
                "bot_rule": int(p * eff - 1.0 >= CORE_MIN_EDGE and pl is not None and pl * eff - 1.0 >= 0.0),
                "y": 1 if r["result"] == "won" else 0, "flat": round(eff - 1.0 if r["result"] == "won" else -1.0, 4)})
    return out


def check_fact(r):
    """Cross-check the recorded result against the score for totals ('6-0 6-2'): 'ok', 'mismatch' or ''."""
    sets = re.findall(r"(\d+)-(\d+)", r.get("score") or "")
    if r.get("market") != "total_games" or not sets or "sets" in (r.get("score") or "") or r.get("line") is None:
        return ""
    tot = sum(int(a) + int(b) for a, b in sets)
    won = (tot < r["line"]) == (r["selection"] == "under")
    return "ok" if won == (r["result"] == "won") else "mismatch"


def boot(groups, stat, rng, n=N_BOOT):
    """Percentile 95% CI of stat(list of rows) resampling whole matches."""
    keys = list(groups)
    if len(keys) < 2:
        return None
    vals = []
    for _ in range(n):
        smp = [x for k in (rng.choice(keys) for _ in keys) for x in groups[k]]
        vals.append(stat(smp))
    vals.sort()
    return [vals[int(0.025 * n)], vals[int(0.975 * n) - 1]]


def summarise(rows, rng):
    if not rows:
        return {"bets": 0}
    by = defaultdict(list)
    for x in rows:
        by[(x["date"], frozenset((x["fav"], x["dog"])))].append(x)
    hit = lambda s: sum(x["y"] for x in s) / len(s)
    gap = lambda s: hit(s) - sum(x["p_model"] for x in s) / len(s)
    roi = lambda s: sum(x["flat"] for x in s) / len(s)
    stake = sum(x["stake"] or 0 for x in rows)
    return {"bets": len(rows), "matches": len(by), "hit": hit(rows), "mean_p_model": sum(x["p_model"] for x in rows) / len(rows),
            "mean_breakeven": sum(x["breakeven"] for x in rows) / len(rows),
            "hit_minus_p_model": gap(rows), "hit_minus_p_model_ci95": boot(by, gap, rng),
            "brier_model": sum((x["p_model"] - x["y"]) ** 2 for x in rows) / len(rows),
            "flat_roi": roi(rows), "flat_roi_ci95": boot(by, roi, rng),
            "pln_staked": stake, "pln_profit": sum(x["profit"] or 0 for x in rows),
            "model_ev_mean": sum(x["ev_model"] for x in rows) / len(rows)}


def run(bets_path, undated_cut, log=print):
    rows = load_bets(bets_path)
    taxes = book_taxes(rows)
    matches = [m for m in load_matches() if DB_FROM <= m["date"] <= DB_TO]
    assign_dates(rows, matches, undated_cut)
    singles = [r for r in rows if r["doubles"] != "yes"]
    out, td = [], tempfile.mkdtemp(prefix="his_bets_")
    try:
        for cut in sorted({r["cut"] for r in singles}):
            mp, dp = os.path.join(td, f"m_{cut}.json"), os.path.join(td, f"d_{cut}.json")
            batch = [r for r in singles if r["cut"] == cut]
            log(f"snapshot until {cut}: {len(batch)} bets")
            with contextlib.redirect_stdout(io.StringIO()):
                info = model.build(64.0, 0.75, model_path=mp, dq_path=dp, until=cut.isoformat())
            ctx = core_ctx(mp, dp)
            _core_index(ctx)
            for r in batch:
                e = evaluate(r, ctx, taxes)
                e["db_end"] = info.get("db_end")
                e["fact_check"] = check_fact(e)
                out.append(e)
    finally:
        shutil.rmtree(td, ignore_errors=True)
    for r in rows:
        if r["doubles"] == "yes":
            out.append({"id": r["id"], "bookmaker": r["bookmaker"], "p1": r["player1"], "p2": r["player2"], "market": r["market"],
                        "skip": "doubles"})
    out.sort(key=lambda x: int(x["id"]))
    rng = random.Random(SEED)
    ev = [x for x in out if "p_model" in x]
    known = [x for x in ev if x["dog_n"] >= 10 and x["fav_n"] >= 10]
    res = {"skips": dict(sorted(Counter(x["skip"] for x in out if x.get("skip")).items())),
           "taxes": taxes,
           "groups": {"all_priced": summarise(ev, rng),
                      "dated_only": summarise([x for x in ev if x["date_src"] != "undated"], rng),
                      "both_known_ge10": summarise(known, rng),
                      "bot_not_excluded": summarise([x for x in ev if x["verdict_pre"] != EXCLUDED], rng),
                      "bot_excluded": summarise([x for x in ev if x["verdict_pre"] == EXCLUDED], rng),
                      "dog_lt10": summarise([x for x in ev if x["dog_n"] < 10], rng),
                      "totals_under": summarise([x for x in ev if x["market"] == "total_games" and x["side"] == "under"], rng),
                      "handicap": summarise([x for x in ev if x["market"] == "game_handicap"], rng),
                      "model_ev_ge0": summarise([x for x in ev if x["ev_model"] >= 0], rng),
                      "model_ev_lt0": summarise([x for x in ev if x["ev_model"] < 0], rng),
                      "bot_rule": summarise([x for x in ev if x["bot_rule"]], rng),
                      "prematch_bets": summarise([x for x in ev if x["live"] != "yes"], rng)},
           "fact_mismatch": [x["id"] for x in out if x.get("fact_check") == "mismatch"]}
    with open(bets_path, "rb") as f:
        bets_sha = hashlib.sha256(f.read()).hexdigest()
    res["meta"] = {"git_sha": git_sha(), "data": data_fingerprint(), "bets_sha256": bets_sha, "seed": SEED, "n_boot": N_BOOT,
                   "undated_cut": undated_cut.isoformat(), "raw_model": True, "rows": len(out)}
    return out, res


COLS = ["id", "bookmaker", "date", "date_src", "cut", "db_end", "live", "minutes_after_start", "p1", "p2", "st1", "st2", "fav", "dog",
        "fav_n", "dog_n", "qual", "share", "verdict_pre", "market", "selection", "side", "line", "odds", "tax", "breakeven", "p_model",
        "p_pess", "ev_model", "bot_rule", "result", "y", "flat", "stake", "profit", "score", "fact_check", "skip"]


def render(out, res):
    L = ["| # | Дата (источник) | Матч (фаворитка модели первой) | Матчей в базе F/D | Ставка | Кеф | Безубыт. | P модели | EV модели | Итог |",
         "|---|---|---|---|---|---|---|---|---|---|"]
    for x in out:
        if "p_model" not in x:
            continue
        sel = (f"{'меньше' if x['side'] == 'under' else 'больше'} {x['line']:g}" if x["market"] == "total_games"
               else f"{'F' if x['side'] == 'fav' else 'D'} {x['line']:+g}")
        L.append(f"| {x['id']} | {x['date']} ({x['date_src']}) | {x['fav']} — {x['dog']} | {x['fav_n']}/{x['dog_n']} | {sel}"
                 f"{' (прематч)' if x['live'] != 'yes' else ''} | {x['odds']:.2f} | {100 * x['breakeven']:.0f}% | {100 * x['p_model']:.0f}% | "
                 f"{100 * x['ev_model']:+.0f}% | {'+' if x['y'] else '−'} |")
    L += ["", "| Группа | Ставок | Матчей | Заход | P модели | Безубыт. | Заход − P [95% CI] | ROI на 1 ед. [95% CI] |", "|---|---|---|---|---|---|---|---|"]
    for k, g in res["groups"].items():
        if not g["bets"]:
            L.append(f"| {k} | 0 | | | | | | |")
            continue
        ci = lambda c: "" if not c else f" [{100 * c[0]:+.0f}; {100 * c[1]:+.0f}]"
        L.append(f"| {k} | {g['bets']} | {g['matches']} | {100 * g['hit']:.0f}% | {100 * g['mean_p_model']:.0f}% | {100 * g['mean_breakeven']:.0f}% | "
                 f"{100 * g['hit_minus_p_model']:+.0f}{ci(g['hit_minus_p_model_ci95'])} | {100 * g['flat_roi']:+.0f}%{ci(g['flat_roi_ci95'])} |")
    L += ["", "Пропущено: " + ", ".join(f"{k} {v}" for k, v in res["skips"].items())]
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bets", default=os.path.join(HERE, "data", "raw", "friend_bets.csv"))
    ap.add_argument("--undated-cut", default="2026-09-01")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    os.makedirs(a.out, exist_ok=True)
    out, res = run(a.bets, datetime.date.fromisoformat(a.undated_cut))
    with open(os.path.join(a.out, "eval_rows.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, COLS, extrasaction="ignore")
        w.writeheader()
        w.writerows(out)
    with open(os.path.join(a.out, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    txt = render(out, res)
    with open(os.path.join(a.out, "summary.md"), "w", encoding="utf-8") as f:
        f.write(txt + "\n")
    print(txt)
    return 0


if __name__ == "__main__":
    sys.exit(main())

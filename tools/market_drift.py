#!/usr/bin/env python3
"""Рынок тоталов ITF: открытие против закрытия, движется ли линия к модели, CLV и ROI сигналов после налога.

Источники (только чтение): dump.csv из `tools/odds_backtest.py --dump` (P модели без утечки по каждой паре
«матч × линия», кэфы открытия и закрытия Superbet, eFortuna, Betclic) и odds_history.csv (те же матчи у всех контор —
консенсус как замена «острой» линии: Pinnacle и Betfair для тоталов ITF в данных нет).

Что считается (блочный bootstrap по неделям, 95 %):
1. Дрейф P(меньше) без маржи от открытия к закрытию: систематический сдвиг рынка в одну сторону.
2. Дрейф в сторону модели: (P_закр − P_откр) × знак(P_модели − P_откр). > 0 — к закрытию рынок частично приходит
   к модели; ≈ 0 — расхождение не исчезает. Общий дрейф к «меньше» смешивается с этим, поэтому дрейф печатается и по
   стороне модели: информация у модели есть, если при модели «за больше» рынок идёт к «больше» или хотя бы слабее
   к «меньше».
3. Log loss на исходе «меньше»: открытие, закрытие, консенсус закрытия, модель (сырая и с поправкой calibration).
4. Порог «ставить от» на кэфе открытия среди матчей с вердиктом КАНДИДАТ…, одна линия на матч (наибольший EV), «меньше»
   .5 из 13.5–17.5, налог 12 %: ROI, CLV = кэф открытия / кэф закрытия − 1, EV по справедливой цене закрытия
   (P_закр без маржи × кэф × 0.88 − 1). Два варианта P: сырая (правило до 09.12.2026; P без утечки) и с поправкой
   calibration — KNOTS подобраны на 01–11.2026, то есть на этих же матчах (in-sample). Это не точное правило core_match
   (нет фильтра n > 0 распределения и приоритета кэфа); точное с CLV на открытии — `odds_backtest.py`,
   сценарий core|open.

  python tools/market_drift.py [--dump data/raw/exp_3c/validation/odds_variant/dump.csv] [--odds odds_history.csv]

Объёмы ставок не наблюдаются; выборка — матчи из `fill` для кандидатов (не случайная). Это не доказательство прибыли.
"""
import argparse
import csv
import datetime
import os
import statistics
import sys
from collections import defaultdict
from dataclasses import dataclass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from itfbot import calibration, reliability as rl                 # noqa: E402
from itfbot.config import CORE_LINES, CORE_MIN_EDGE, DEFAULT_TAX   # noqa: E402

BOOKS = ("superbet.pl", "efortuna.pl", "betclic.pl")
POLISH = {"Superbet.pl", "eFortuna.pl", "Betclic.pl", "STS.pl"}
DUMP = os.path.join(ROOT, "data", "raw", "exp_3c", "validation", "odds_variant", "dump.csv")


def novig(under: float | None, over: float | None) -> float | None:
    """P(меньше) без маржи (пропорционально) или None."""
    if not under or not over or under <= 1.0 or over <= 1.0:
        return None
    a, b = 1.0 / under, 1.0 / over
    return a / (a + b)


def _f(x: str) -> float | None:
    try:
        return float(x) if x else None
    except ValueError:
        return None


@dataclass
class Obs:
    week: str
    match: str
    verdict: str
    line: float
    p: float           # сырая P модели
    pl: float
    y: int             # «меньше» зашло
    book: str
    o_open: float | None
    o_close: float | None
    nv_open: float | None
    nv_close: float | None
    cons_close: float | None


def _week(date: str) -> str:
    y, w, _ = datetime.date.fromisoformat(date).isocalendar()
    return f"{y}-{w:02d}"


def consensus(path: str) -> dict[tuple[str, float], float]:
    """(match_id, линия) -> медиана P(меньше) без маржи при закрытии у непольских контор (≥ 2 конторы)."""
    acc: dict[tuple[str, float], list[float]] = defaultdict(list)
    if not os.path.exists(path):
        return {}
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["book"] in POLISH:
                continue
            nv = novig(_f(r["close_under"]), _f(r["close_over"]))
            line = _f(r["line"])
            if nv is not None and line is not None:
                acc[(r["match_id"], line)].append(nv)
    return {k: statistics.median(v) for k, v in acc.items() if len(v) >= 2}


def load(dump: str, cons: dict) -> list[Obs]:
    out = []
    with open(dump, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            line, p, pl = _f(r["line"]), _f(r["p"]), _f(r["pl"])
            if line is None or p is None or r["under"] not in ("0", "1"):
                continue
            for bk in BOOKS:
                ou, cu = _f(r.get(f"{bk}_open_under", "")), _f(r.get(f"{bk}_close_under", ""))
                oo, co = _f(r.get(f"{bk}_open_over", "")), _f(r.get(f"{bk}_close_over", ""))
                if ou is None and cu is None:
                    continue
                out.append(Obs(_week(r["date"]), r["match"], r.get("verdict", ""), line, p,
                               pl if pl is not None else p, int(r["under"]), bk,
                               ou, cu, novig(ou, oo), novig(cu, co), cons.get((r["match"], line))))
    return out


def _mean_ci(vals: list[float], weeks: list[str]) -> str:
    if not vals:
        return "нет данных"
    ci = rl.block_bootstrap(weeks, lambda ix: sum(vals[i] for i in ix) / len(ix))
    m = sum(vals) / len(vals)
    return f"{100 * m:+.2f} п.п." + (f" [{100 * ci[0]:+.2f}; {100 * ci[1]:+.2f}]" if ci else "") + f"  n={len(vals)}"


def drift(obs: list[Obs]) -> None:
    print("\n=== 1–2. Дрейф P(меньше) без маржи: открытие -> закрытие ===")
    for bk in BOOKS:
        both = [o for o in obs if o.book == bk and o.nv_open is not None and o.nv_close is not None]
        if not both:
            continue
        d = [o.nv_close - o.nv_open for o in both]
        wk = [o.week for o in both]
        print(f"  {bk}: средний дрейф {_mean_ci(d, wk)}")
        for side, keep in (("модель (P с поправкой, KNOTS in-sample) выше рынка (за «меньше»)", lambda o: calibration.under(o.p) > o.nv_open),
                           ("модель ниже рынка (за «больше»)", lambda o: calibration.under(o.p) <= o.nv_open)):
            sel = [o for o in both if keep(o)]
            d = [o.nv_close - o.nv_open for o in sel]
            print(f"    {side}: дрейф к «меньше» {_mean_ci(d, [o.week for o in sel])}")
        for gap in (0.0, 0.05, 0.10):
            sel = [o for o in both if abs(calibration.under(o.p) - o.nv_open) >= gap]
            toward = [(o.nv_close - o.nv_open) * (1 if calibration.under(o.p) > o.nv_open else -1) for o in sel]
            print(f"    к модели (P с поправкой, in-sample), расхождение на открытии ≥ {gap:.2f}: "
                  f"{_mean_ci(toward, [o.week for o in sel])}")


def logloss(obs: list[Obs]) -> None:
    print("\n=== 3. Log loss на исходе «меньше» (общие строки, Superbet) ===")
    rows = [o for o in obs if o.book == "superbet.pl" and o.nv_open is not None and o.nv_close is not None]
    with_cons = [o for o in rows if o.cons_close is not None]
    for name, rs in (("все с открытием и закрытием", rows), ("есть консенсус других контор", with_cons)):
        if not rs:
            continue
        y = [o.y for o in rs]
        cols = [("открытие", [o.nv_open for o in rs]), ("закрытие", [o.nv_close for o in rs]),
                ("модель сырая", [o.p for o in rs]), ("модель с поправкой", [calibration.under(o.p) for o in rs])]
        if rs is with_cons:
            cols.append(("консенсус закрытия", [o.cons_close for o in rs]))
        print(f"  {name} (n={len(rs)}): " + "; ".join(f"{n} {rl.log_loss(p, y):.4f}" for n, p in cols))


def _need_raw(p: float, pl: float, tax: float) -> float | None:
    """Порог правила по сырой P (как до 09.12.2026): EV ≥ CORE_MIN_EDGE и пессимистичный EV ≥ 0."""
    pl = min(pl, p)
    if p <= 0 or pl <= 0.02:
        return None
    return max((1.0 + CORE_MIN_EDGE) / (p * (1.0 - tax)), 1.0 / (pl * (1.0 - tax)))


def _picks(obs: list[Obs], book: str, tax: float, cal: bool) -> list[tuple[Obs, float]]:
    """Кандидаты (вердикт КАНДИДАТ…), линии с кэфом открытия не ниже порога; на матч — одна с наибольшим EV."""
    lines = {x for x in CORE_LINES if x not in calibration.NO_ADVICE_LINES and x % 1 == 0.5}
    best: dict[str, tuple[float, Obs, float]] = {}
    for o in obs:
        if o.book != book or o.line not in lines or not o.o_open or not o.verdict.startswith("КАНДИДАТ"):
            continue
        need = calibration.need(o.p, o.pl, tax) if cal else _need_raw(o.p, o.pl, tax)
        pp = calibration.under(o.p) if cal else o.p
        if need is None or o.o_open < need:
            continue
        ev = pp * o.o_open * (1 - tax) - 1
        if o.match not in best or ev > best[o.match][0]:
            best[o.match] = (ev, o, pp)
    return [(o, pp) for _, o, pp in best.values()]


def signals(obs: list[Obs], tax: float) -> None:
    print(f"\n=== 4. Порог на кэфе открытия: кандидаты, одна линия на матч (меньше 13.5–17.5, "
          f"налог {100 * tax:.0f} %) ===")
    for cal, title in ((False, "сырая P (без утечки)"), (True, "P с поправкой (KNOTS in-sample)")):
        for bk in BOOKS:
            sig = _picks(obs, bk, tax, cal)
            if not sig:
                continue
            wk = [o.week for o, _ in sig]
            roi = [(o.o_open * (1 - tax) - 1) if o.y else -1.0 for o, _ in sig]
            clv = [(o.o_open / o.o_close - 1, o.week) for o, _ in sig if o.o_close]
            fair = [(o.nv_close * o.o_open * (1 - tax) - 1, o.week) for o, _ in sig if o.nv_close is not None]
            print(f"  {title}, {bk}: ставок {len(sig)}, заход {100 * sum(o.y for o, _ in sig) / len(sig):.1f} % "
                  f"при обещанных {100 * sum(pp for _, pp in sig) / len(sig):.1f} %, "
                  f"средний кэф {sum(o.o_open for o, _ in sig) / len(sig):.2f}")
            print(f"    ROI после налога {_mean_ci(roi, wk)}")
            print(f"    CLV кэф откр./закр. − 1 {_mean_ci([v for v, _ in clv], [w for _, w in clv])}")
            print(f"    EV по справедливой цене закрытия после налога "
                  f"{_mean_ci([v for v, _ in fair], [w for _, w in fair])}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dump", default=DUMP)
    ap.add_argument("--odds", default=os.path.join(ROOT, "odds_history.csv"))
    ap.add_argument("--tax", type=float, default=DEFAULT_TAX)
    a = ap.parse_args()
    obs = load(a.dump, consensus(a.odds))
    print(f"market_drift: {a.dump}; строк «матч × линия × контора»: {len(obs)}; налог {a.tax}")
    drift(obs)
    logloss(obs)
    signals(obs, a.tax)
    print("\nВыборка не случайная (матчи из fill), Pinnacle/Betfair по тоталам ITF нет. Прибыльность не доказана.")


if __name__ == "__main__":
    from itfbot.util import utf8_stdio
    utf8_stdio()
    main()

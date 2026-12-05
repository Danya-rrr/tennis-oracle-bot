#!/usr/bin/env python3
"""Підбір таблиці «які кефи „менше“ реально дають контори» (константи itfbot/market_ref.py).

Вхід — dump.csv від tools/odds_backtest.py --dump (модель без витоку): match, date, line, p (сира P моделі «менше»),
<контора>_close_under для контор market_ref.BOOKS.
На матч і лінію береться найкращий (найбільший, до податку) кеф закриття «менше» серед цих контор. Для комірки
«лінія × кошик сирої p шириною 0.1» рахуються n, p50 і p90 (лінійна інтерполяція); комірка з n < 30 — «немає даних».
Ще для кожної лінії — частка матчів дампа, де вона була. Квантилі умовні: лише матчі, де контора лінію давала.
Лише stdlib; нічого не пише: друкує готовий блок констант, у код його переносить людина.

  python tools/market_ref_fit.py data/raw/exp_3c/validation/odds_variant/dump.csv [--id mkt-РРРР-ММ-ДД]
"""
import argparse, csv, datetime, os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from itfbot import market_ref as ref  # noqa: E402
from itfbot.config import CORE_LINES  # noqa: E402


def load(path: str) -> list[tuple[str, str, float, float, float | None]]:
    """-> [(матч, дата, лінія, сира p, найкращий кеф закриття «менше» або None)]; один рядок на (матч, лінію)."""
    out = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        rd = csv.DictReader(f)
        cols = [f"{b}_close_under" for b in ref.BOOKS]
        missing = [c for c in ["match", "date", "line", "p", *cols] if c not in (rd.fieldnames or [])]
        if missing:
            sys.exit(f"{path}: немає колонок {', '.join(missing)} (потрібен dump.csv: tools/odds_backtest.py --dump)")
        for r in rd:
            odds = [float(r[c]) for c in cols if (r[c] or "").strip()]
            line = float(r["line"])
            out[(r["match"], line)] = (r["match"], r["date"], line, float(r["p"]), max(odds) if odds else None)
    return list(out.values())


def quantile(values: list[float], q: float) -> float:
    """Квантиль з лінійною інтерполяцією між сусідніми значеннями."""
    v = sorted(values)
    h = (len(v) - 1) * q
    i = int(h)
    return v[i] + (v[min(i + 1, len(v) - 1)] - v[i]) * (h - i)


def fit(rows: list[tuple[str, str, float, float, float | None]]) -> dict:
    """-> {cells: {лінія: {кошик: (p50, p90, n)}}, thin: {(лінія, кошик): n < MIN_N, зокрема 0}, share: {лінія: частка},
    matches, pairs, period}."""
    matches = {m for m, *_ in rows}
    odds, seen = {}, {}
    for match, _date, line, p, best in rows:
        if best is None:
            continue
        odds.setdefault((line, ref.bin_of(p)), []).append(best)
        seen.setdefault(line, set()).add(match)
    cells, thin = {}, {}
    for line in CORE_LINES:
        for b in range(ref.BINS):
            v = odds.get((line, b), [])
            if len(v) >= ref.MIN_N:
                cells.setdefault(line, {})[b] = (round(quantile(v, 0.5), 2), round(quantile(v, 0.9), 2), len(v))
            else:
                thin[(line, b)] = len(v)
    dates = sorted(d[:10] for _m, d, *_ in rows)
    return {"cells": cells, "thin": thin, "matches": len(matches), "pairs": sum(len(v) for v in odds.values()),
            "share": {line: round(len(seen.get(line, ())) / len(matches), 3) for line in CORE_LINES},
            "period": (dates[0], dates[-1])}


def render(res: dict, ref_id: str, source: str) -> str:
    """Блок констант для вставки в itfbot/market_ref.py."""
    out = [f'REF_ID = "{ref_id}"', f'SOURCE = "{source}"', f'PERIOD = ("{res["period"][0]}", "{res["period"][1]}")',
           f"N_MATCHES, N_PAIRS = {res['matches']}, {res['pairs']}",
           "LINE_SHARE = {" + ", ".join(f"{line:g}: {s:.3f}" for line, s in res["share"].items()) + "}",
           "CELLS = {   # лінія: {кошик сирої p: (p50, p90, n)}"]
    for line, bins in res["cells"].items():
        items = [f"{b}: ({p50:.2f}, {p90:.2f}, {n})" for b, (p50, p90, n) in sorted(bins.items())]
        rows = [", ".join(items[i:i + 4]) for i in range(0, len(items), 4)]
        out.append(f"    {line:g}: {{" + (",\n           ".join(rows)) + "},")
    out.append("}")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dump")
    ap.add_argument("--id", default=f"mkt-{datetime.date.today().isoformat()}", help="ідентифікатор таблиці (REF_ID)")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    rows = load(a.dump)
    if not rows:
        sys.exit(f"{a.dump}: немає рядків")
    res = fit(rows)
    total = len(CORE_LINES) * ref.BINS
    print(f"Матчів: {res['matches']}; пар «матч × лінія» з кефом закриття: {res['pairs']}; "
          f"{res['period'][0]} … {res['period'][1]}")
    print(f"Комірок «лінія × кошик»: {total}, з даними (n ≥ {ref.MIN_N}): {total - len(res['thin'])}, "
          f"без даних: {len(res['thin'])}")
    few = [f"{line:g}/{b / ref.BINS:.1f}: {n}" for (line, b), n in res["thin"].items() if n]
    print("Замало матчів (лінія/нижня межа кошика: n): " + (", ".join(few) or "немає"))
    print("\nПереносити в itfbot/market_ref.py (лише за рішенням власника):\n")
    print(render(res, a.id, a.dump.replace("\\", "/")))
    return 0


if __name__ == "__main__":
    sys.exit(main())

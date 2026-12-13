#!/usr/bin/env python3
"""Перепідбір поправки P(менше L) (таблиця KNOTS в itfbot/calibration.py) і перевірка чинної таблиці.

Вхід — один або кілька файлів:
  predictions.csv            журнал бота: сирі m13.5…m18.5 і total_games (результат і прогноз до старту);
  dump.csv                   tools/odds_backtest.py --dump: колонки p, under, date.
Що робить:
  1) чинна таблиця на цих даних: середній прогноз проти факту за кошиками, Brier сирої моделі й з поправкою. Для днів не
     пізніших за дату в CAL_ID це IN-SAMPLE (дані можуть входити в її підбір) — не перевірка якості;
  2) хронологічна перевірка способу: підбір на першій половині днів, перевірка на другій (без підгонки під тест);
  3) нова таблиця на всіх даних — друкується готовим рядком KNOTS = (...). У код її переносить людина після рішення власника.
Лише stdlib, нічого не пише.

  python3 tools/calib_fit.py predictions.csv [dump.csv ...] [--prior 20]
"""
import argparse, csv, os, re, sys
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from itfbot import calibration as cal  # noqa: E402
from itfbot.core.match import _is_sel  # noqa: E402
from itfbot.journals import predictions  # noqa: E402

LINES = (13.5, 14.5, 15.5, 16.5, 17.5, 18.5)


def load(path: str, counts: Counter | None = None) -> list[tuple[str, float, int]]:
    """-> [(дата, сира p, факт 0/1)]."""
    out = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        rd = csv.DictReader(f)
        cols = rd.fieldnames or []
        for r in rd:
            if "under" in cols and "p" in cols:
                out.append((r.get("date", ""), float(r["p"]), int(r["under"])))
            elif "m16.5" in cols:
                tg = (r.get("total_games") or "").strip()
                if not tg.isdigit():
                    continue
                group = predictions.timing(r)
                values = [(L, (r.get(f"m{L:g}") or "").strip()) for L in LINES]
                if counts is not None:
                    counts[group, "matches"] += 1
                    counts[group, "candidates"] += int(_is_sel(r.get("verdict") or ""))
                    counts[group, "lines"] += sum(bool(v) for _, v in values)
                if group == "early":
                    out.extend((r["match_day"], float(v), int(int(tg) < L)) for L, v in values if v)
            else:
                sys.exit(f"{path}: невідомий формат (потрібні p/under або m16.5/total_games)")
    return out


def fit(data, prior=20.0, width=0.05):
    """Ізотонна регресія по кошиках зі стягуванням до діагоналі -> вузли ((x, y), ...)."""
    nb = int(round(1 / width))
    bins = {}
    for _d, p, y in data:
        k = min(int(p * nb), nb - 1)
        b = bins.setdefault(k, [0.0, 0.0, 0])
        b[0] += p
        b[1] += y
        b[2] += 1
    blocks = []
    for k in sorted(bins):
        sx, sy, n = bins[k]
        x = sx / n
        y = (sy + prior * x) / (n + prior)
        blocks.append([y * (n + prior), n + prior, x * (n + prior)])
        while len(blocks) > 1 and blocks[-2][0] / blocks[-2][1] > blocks[-1][0] / blocks[-1][1]:
            a = blocks.pop()
            for i in range(3):
                blocks[-1][i] += a[i]
    kn = [(0.0, 0.0)] + [(round(b[2] / b[1], 3), round(b[0] / b[1], 3)) for b in blocks] + [(1.0, 1.0)]
    return tuple(kn)


def brier(data, f):
    return sum((f(p) - y) ** 2 for _d, p, y in data) / len(data)


def table(data, f, title):
    print(f"\n{title}")
    edges = (0.0, 0.4, 0.5, 0.6, 0.7, 0.8, 1.01)
    for lo, hi in zip(edges, edges[1:]):
        part = [(p, y) for _d, p, y in data if lo <= f(p) < hi]
        if part:
            print(f"  прогноз {lo:.0%}–{min(hi, 1):.0%}: в середньому {sum(f(p) for p, _ in part) / len(part):.1%} → сталось "
                  f"{sum(y for _, y in part) / len(part):.1%} · {len(part)}")


def in_sample(data):
    """Скільки пар датовані не пізніше за дату чинної таблиці (з CAL_ID), тобто могли входити в її підбір.
    Без дати в CAL_ID чи в рядку — вважаємо, що могли."""
    found = re.search(r"\d{4}-\d{2}-\d{2}", cal.CAL_ID)
    return sum(1 for d, _p, _y in data if not found or d[:10] <= found.group(0))


def sample_note(data):
    k = in_sample(data)
    return f"IN-SAMPLE для {k} з {len(data)} пар" if k else "за датами поза підбором таблиці"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="+")
    ap.add_argument("--prior", type=float, default=20.0)
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    counts = Counter()
    data = [x for fn in a.files for x in load(fn, counts)]
    if counts:
        labels = (("early", "до старту"), ("late", "пізні, виключено"), ("unknown", "час невідомий, виключено"))
        for key, label in labels:
            print(f"Журнал ({label}): матчів {counts[key, 'matches']}, кандидатів {counts[key, 'candidates']}, "
                  f"пар «матч × лінія» {counts[key, 'lines']}")
    if len(data) < 200:
        sys.exit(f"Замало даних: {len(data)} пар «матч × лінія» з результатом (потрібно хоча б 200, краще 1 000+).")
    print(f"Пар «матч × лінія» з результатом: {len(data)}; днів: {len({d for d, _p, _y in data})}")
    print(f"Чинна таблиця {cal.CAL_ID} ({sample_note(data)}): "
          f"Brier сира модель {brier(data, lambda p: p):.4f} → з поправкою {brier(data, cal.under):.4f}")
    if in_sample(data):
        print("УВАГА: IN-SAMPLE — пари не пізніші за дату таблиці могли входити в її підбір, "
              "тож виграш поправки на них оптимістичний і якості не доводить.")
    table(data, cal.under, f"Чинна поправка на цих даних ({sample_note(data)}):")
    days = sorted({d for d, _p, _y in data})
    if len(days) >= 20:
        cut = days[len(days) // 2]
        tune, test = [x for x in data if x[0] < cut], [x for x in data if x[0] >= cut]
        kn = fit(tune, a.prior)
        print(f"\nХронологічна перевірка способу: підбір до {cut} ({len(tune)}), тест від {cut} ({len(test)}): Brier сира "
              f"{brier(test, lambda p: p):.4f} · чинна ({sample_note(test)}) {brier(test, cal.under):.4f} · "
              f"нова з першої половини {brier(test, lambda p: cal.under(p, kn)):.4f}")
    kn = fit(data, a.prior)
    print("\nНова таблиця на всіх даних (переносити в itfbot/calibration.py лише за рішенням власника, зі зміною CAL_ID):")
    print("KNOTS = (" + ", ".join(f"({x:.3f}, {y:.3f})" for x, y in kn) + ")")
    return 0


if __name__ == "__main__":
    sys.exit(main())

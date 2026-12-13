"""Сравнение двух каталогов odds_backtest --dump или сверка опубликованных рынков журнала.

Пример: python tools/compare_forecasts.py --compare BEFORE AFTER --odds odds_history.csv
        python tools/compare_forecasts.py --deliveries predictions.csv
Обе версии должны использовать одинаковые срезы, защиту cutoff, историю цен, налоги и таблицу calibration.
Для прибыли исключаются даты подбора таблицы. Для ошибок сравниваются сырые P на общих матчах и линиях.
"""
import argparse
import csv
import datetime
import json
import math
import re
import sys
from collections import defaultdict
from pathlib import Path
from statistics import fmean

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from itfbot import calibration, config, reliability as rl  # noqa: E402
from itfbot.journals import predictions as journal  # noqa: E402
from tools import odds_backtest as odds  # noqa: E402


def estimate(days: list[str], values: list[float]) -> str:
    """Парный bootstrap по календарным неделям, вместе со всеми линиями матча."""
    weeks = [str(datetime.date.fromisoformat(d).isocalendar()[:2]) for d in days]
    ci = rl.block_bootstrap(weeks, lambda ii: sum(values[i] for i in ii) / len(ii))
    interval = f"[{ci[0]:+.8f}, {ci[1]:+.8f}]" if ci else "[недостаточно недель]"
    return f"{fmean(values):+.8f} {interval}"


def scores(rows: list[tuple]) -> str:
    days, ps, ys = zip(*rows)
    observed = estimate(list(days), list(ys))
    return (f"{min(days)}…{max(days)} n={len(rows)} P={fmean(ps):.6f} факт={observed} "
            f"Brier={rl.brier(ps, ys):.7f} log loss={rl.log_loss(ps, ys):.7f}")


def read_dump(path: Path, history: dict, cuts: list[str]) -> dict:
    out = {}
    with path.open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            key = r["match"], float(r["line"])
            actual = history[key[0]]
            day = datetime.date.fromisoformat(r["date"]).isoformat()
            if key in out or day != actual["start"][:10] or int(r["total"]) != actual["total"]:
                raise ValueError(f"{path}: повтор или расхождение с архивом {key}")
            if r["cut"] != max((c for c in cuts if c <= day), default=None):
                raise ValueError(f"{path}: нарушена отсечка {key}")
            if not 0 <= float(r["p"]) <= 1 or int(r["under"]) != int(actual["total"] < key[1]):
                raise ValueError(f"{path}: неверная вероятность или исход {key}")
            out[key] = r
    return out


def paired(a: dict, b: dict, history: dict) -> None:
    groups = defaultdict(list)
    for k in sorted(a.keys() & b.keys(), key=lambda key: (a[key]["date"], key)):
        old, new = a[k], b[k]
        stage = "квалификация" if history[k[0]]["qual"] else "основная сетка"
        n = int(old["dog_n"])
        exp = "<10" if n < 10 else "10–29" if n < 30 else "30+"
        for label in ("Все", f"Линия {k[1]}", stage, f"Опыт слабой до изменений {exp}"):
            groups[label].append((k[0], old["date"], float(old["p"]), float(new["p"]), int(old["under"])))
    if not groups:
        print("Общих матчей с линиями нет.")
    for label, rows in groups.items():
        matches, days, p, q, y = zip(*rows)
        weeks = {datetime.date.fromisoformat(d).isocalendar()[:2] for d in days}
        print(f"{label} · матчей {len(set(matches))}, недель {len(weeks)}")
        for title, probs in (("до", p), ("после", q)):
            print(f"  {title} {scores(list(zip(days, probs, y)))}")
        changes = {
            "Brier": [(v - t) ** 2 - (u - t) ** 2 for u, v, t in zip(p, q, y)],
            "log loss": [rl.log_loss([v], [t]) - rl.log_loss([u], [t]) for u, v, t in zip(p, q, y)],
            "P − факт": [v - u for u, v in zip(p, q)],
        }
        for metric, delta in changes.items():
            print(f"  Δ {metric} {estimate(list(days), delta)}")


def returns(report: dict, scenario: str, history: dict) -> None:
    bets = report["bets"][scenario]
    cal_date = re.search(r"\d{4}-\d{2}-\d{2}", calibration.CAL_ID)
    test = [r for r in bets if cal_date and r["date"] > cal_date.group()]
    print(f"  {scenario}, поправка {calibration.CAL_ID}, вне подбора n={len(test)} из {len(bets)}")
    if not test:
        print("  Недостаточно данных для ROI и интервала.")
        return
    profits, days = [], []
    seen = set()
    pushes = 0
    for r in test:
        m = history[r["match"]]
        if r["match"] in seen:
            raise ValueError("Повтор ставки в одном сценарии")
        seen.add(r["match"])
        if "cuts" in report:
            if r["cut"] != max((c for c in report["cuts"] if c <= r["date"]), default=None):
                raise ValueError("Срез ставки расходится с датой")
            book, price, _ = scenario.split("|")
            source = odds.quotes(m, book, price)[1].get(r["line"])
            if not source or source[:2] != (r["book"], r["odds"]):
                raise ValueError("Цена или контора расходится с архивом")
        if not math.isfinite(r["odds"]) or r["odds"] <= 1 or not math.isfinite(r["profit"]):
            raise ValueError("Недопустимая цена или прибыль")
        tax = config.USER_BOOKS[r["book"]][1]
        if r["date"] != m["start"][:10] or r["total"] != m["total"] or r["cut"] > r["date"]:
            raise ValueError("Исход ставки или срез не согласован с историей")
        profits.append(odds.settle(m["total"], r["line"], r["odds"], tax))
        if abs(profits[-1] - r["profit"]) > 1e-8:
            raise ValueError("Прибыль расходится с налогом и ценой")
        days.append(r["date"])
        pushes += int(m["total"] == r["line"])
    print(f"  {min(days)}…{max(days)} возвратов {pushes}, ROI {estimate(days, profits)}")


def compare(paths: list[Path], archive: Path, scenario: str) -> None:
    history = odds.load_history(archive)
    reports = [json.loads((p / "odds_backtest.json").read_text(encoding="utf-8")) for p in paths]
    cuts = reports[0]["cuts"]
    if not cuts or cuts != reports[1]["cuts"]:
        raise ValueError("Разные отсечки")
    days = [m["start"][:10] for m in history.values() if m["start"][:10] >= min(cuts)]
    if not days:
        raise ValueError("Пустой период проверки")
    print(f"Обучение L < {cuts}, проверка {min(days)}…{max(days)}, n={len(days)}")
    print("Налог " + ", ".join(f"{book} {v[1]:.0%}" for book, v in config.USER_BOOKS.items()))
    dumps = []
    for label, path, report in zip(("До", "После"), paths, reports):
        if report["matches"] != len(history) or report["matches"] - report["skipped"]["before_first_cut"] != len(days):
            raise ValueError("Охват исходного архива отличается")
        d = read_dump(path / "dump.csv", history, cuts)
        dumps.append(d)
        print(f"{label} оценено {report['stats'].get('evaluated', 0)}, "
              f"с линиями {len({k[0] for k in d})}, пар {len(d)}")
        returns(report, scenario, history)
    paired(*dumps, history)


def delivered(rows: list[dict]) -> None:
    legacy = sum(not r.get("deliveries") for r in rows)
    cards = journal.published_cards(rows)
    print(f"Доставлено версий {len(cards)}, строк без истории {legacy}. Налог неприменим, оцениваются вероятности.")
    groups = defaultdict(list)
    for key in ("late", "unknown"):
        print(f"Исключено ({key}): {sum(journal.timing(view) == key for view in cards)}")
    for view in cards:
        if journal.timing(view) != "early":
            continue
        d = view["snapshot"]
        for code, p in d["picks"]:
            hit = journal.pick_hit(dict(view, pick=code))
            if hit is None:
                continue
            labels = ["все", f"цвет {d['rel_color']}", "квалификация" if d["qual"] else "основная сетка"]
            if d["junior_n"]:
                labels.append("с юниорской историей")
            for label in labels:
                groups[code, label].append((d["day"], float(p), int(hit)))
    if not groups:
        print("Нет доставленных до старта прогнозов с результатом. Оценка недоступна.")
    for (code, group), values in sorted(groups.items()):
        print(f"{code} · {group} {scores(values)}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--compare", type=Path, nargs=2)
    mode.add_argument("--deliveries", type=Path)
    ap.add_argument("--odds", type=Path, default=ROOT / "odds_history.csv")
    ap.add_argument("--scenario", default="best|close|core")
    args = ap.parse_args()
    print("95% интервалы — bootstrap по неделям (400, seed=7). При малом числе недель интервалы нестабильны.")
    if args.compare:
        compare(args.compare, args.odds, args.scenario)
    else:
        with args.deliveries.open(encoding="utf-8-sig", newline="") as f:
            delivered(list(csv.DictReader(f)))


if __name__ == "__main__":
    main()

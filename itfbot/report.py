"""Єдиний звіт: повнота даних, якість прогнозів за періодами, конфігурації, CLV, кількість прогнозів, ROI/Yield з інтервалами, просадка, проблеми.

Нічого не рахує заново, що дороге: walk-forward береться з JSON, збереженого командою `walkforward --out` (інакше розділ позначається як «не запускалось»).
Прибутковість не заявляється: вердикт «доведено» ставиться лише за достатньої вибірки (≥200 ставок) і нижньої межі 95 % інтервалу ROI > 0.
"""
import csv, json, os, sys

from . import competition, dataaudit, oddsbook, risk, walkforward
from .config import DATA_DIR, HERE

MIN_BETS_FOR_CLAIM = 200


def _roi_section(lines, problems):
    recs = competition.read_ledger()
    rules, preds = competition.build_view(recs)
    lines.append("5. ПРОГНОЗИ, ROI/YIELD, ПРОСАДКА")
    if not rules:
        lines.append("   Змагання не розпочато: журнал прогнозів порожній (comp-start).")
        problems.append("немає жодного зафіксованого прогнозу: ROI, Brier на живих даних і CLV не рахуються")
    else:
        ok, msg = competition.verify_ledger(recs)
        lines.append(f"   Журнал змагання: {msg}")
        if not ok:
            problems.append("журнал змагання пошкоджено: " + msg)
        for m in sorted({p["model"] for p in preds}):
            s = competition.summarize([p for p in preds if p["model"] == m], rules)
            ci = (s["roi"] - 1.96 * s["roi_se"], s["roi"] + 1.96 * s["roi_se"]) if s["roi"] is not None and s["roi_se"] is not None else None
            lines.append(f"   {m}: прогнозів {s['predictions']} (розраховано {s['settled_predictions']}), ставок {s['bets']}, ROI=Yield "
                         + (f"{s['roi']:+.1%} 95 % CI [{ci[0]:+.1%}, {ci[1]:+.1%}]" if ci else "н/д")
                         + f", Brier {s['brier'] if s['brier'] is None else round(s['brier'], 4)}, макс. просадка {s['max_drawdown']:.0f} zł ({s['max_drawdown_pct']:.1%})")
            if s["decided_bets"] < MIN_BETS_FOR_CLAIM or ci is None or ci[0] <= 0:
                lines.append(f"      Прибутковість НЕ доведена: ставок {s['decided_bets']} (потрібно ≥{MIN_BETS_FOR_CLAIM}) і/або нижня межа CI ≤ 0.")
    pos = os.path.join(HERE, "positions.csv")
    if os.path.exists(pos):
        with open(pos, newline="", encoding="utf-8-sig") as f:
            rows = [r for r in csv.DictReader(f) if r.get("outcome") in ("W", "L")]
        if rows:
            st = sum(float(r["stake"]) for r in rows)
            pf = [float(r["profit"]) for r in rows]
            eq, peak, dd = risk.equity_stats(0.0, [{"ts": (r.get("match_day") or r["ts"][:10], int(r["id"])), "profit": float(r["profit"])} for r in rows])
            roi = sum(pf) / st if st else None
            lines.append(f"   positions.csv (ручні позиції): {len(rows)} розрахованих, ROI {roi:+.1%}, макс. просадка {dd:.0f} zł")
        else:
            lines.append("   positions.csv: розрахованих позицій немає")
    return preds


def _dq_section(L, problems, data_dir):
    from . import dataquality as DQ
    from .data import load_matches
    if os.path.isdir(data_dir) and any(f.endswith(".csv") for f in os.listdir(data_dir)):
        cov = DQ.Coverage()
        for m in load_matches(identity=False):
            if m["tour"] == "W":
                cov.add(m, "fs" if m.get("fs") else "base")
        last = cov.last
        L.append(f"   Остання дата в базі: {last}; джерела: " + ", ".join(f"{k} до {v}" for k, v in cov.sources.items()))
        for st in DQ.STRATA:
            w = cov.window(last + 100 if last else 0, st) if last else None   # 12 повних місяців до місяця після останнього
            if w:
                L.append(f"   {st}: за останні 12 повних місяців AVAILABLE {w[DQ.AVAILABLE]:.0%}, SOURCE_GAP {w[DQ.SOURCE_GAP]:.0%}, NOT_COLLECTED {w[DQ.NOT_COLLECTED]:.0%}, UNKNOWN {w[DQ.UNKNOWN]:.0%}")
                if w[DQ.SOURCE_GAP] + w[DQ.NOT_COLLECTED] >= 0.5:
                    problems.append(f"{st}: більшість із останніх 12 місяців без даних у джерелі (SOURCE_GAP/NOT_COLLECTED): рішення, що спираються на цю страту, мають статус CAUTION/INSUFFICIENT_DATA")
    else:
        L.append("   База відсутня: покриття не оцінювалось.")
    recs = competition.read_ledger()
    if competition.get_rules(recs):
        _, preds = competition.build_view(recs)
        c = {}
        for p in {q["match_key"]: q for q in preds}.values():
            c[p.get("data_status") or "н/д"] = c.get(p.get("data_status") or "н/д", 0) + 1
        L.append("   Матчі змагання за статусом даних: " + (", ".join(f"{k}: {v}" for k, v in sorted(c.items())) or "немає"))
    L.append("   Walk-forward Data-Aware Engine: `dq-walkforward`, результати в docs/DATA_AWARE_ENGINE.md.")


def build_report(wf_json=None, data_dir=None):
    L, problems = ["ЄДИНИЙ ЗВІТ: ДОСТОВІРНІСТЬ ДАНИХ І ПРОГНОЗНА ЕФЕКТИВНІСТЬ", ""], []
    L.append("1. ПОВНОТА ІСТОРИЧНИХ ДАНИХ")
    dd = data_dir or DATA_DIR
    if os.path.isdir(dd) and any(f.endswith(".csv") for f in os.listdir(dd)):
        rep = dataaudit.audit(dd)
        L.append("   " + dataaudit.render(rep).replace("\n", "\n   "))
        problems += rep["problems"]
    else:
        L.append("   База відсутня: data-audit не запускався.")
        problems.append("немає бази: download або data-import")
    L += ["", "2-3. ЯКІСТЬ ПРОГНОЗІВ ЗА ПЕРІОДАМИ І ПОРІВНЯННЯ КОНФІГУРАЦІЙ (walk-forward)"]
    if wf_json and os.path.exists(wf_json):
        with open(wf_json, encoding="utf-8") as f:
            res = json.load(f)
        L.append("   " + walkforward.render(res, None).replace("\n", "\n   "))
        seg = res.get("production_train", {}).get("segments", {}).get("ITF основна сітка", {}).get("cfg", {})
        for c, m in seg.items():
            ci = m["ci"].get("d_brier_vs_prod")
            if c != "production" and ci and ci[1] < 0:
                problems.append(f"конфігурація {c} краща за production на ITF-сітці (ΔBrier {m['brier'] - seg['production']['brier']:+.4f}, CI повністю нижче нуля)"
                                + ("; УВАГА: fixed_haircut підібрана на даних 2025+, тож для фолдів 2025+ це не незалежна перевірка" if c == "fixed_haircut" else "") + "; зміна production потребує окремого рішення")
        qd = res.get("production_train", {}).get("segments", {}).get("ITF кваліфікація", {}).get("cfg", {})
        if qd.get("fixed_haircut") and qd["fixed_haircut"]["brier"] > qd["production"]["brier"]:
            problems.append("фіксована поправка analyze погіршує Brier на кваліфікації й у 2022–24: вона відповідає лише неповним даним 2025–26")
    else:
        L.append("   walk-forward не запускався: `walkforward --out FILE.json`, потім `report --wf-json FILE.json`.")
        problems.append("walk-forward не запускався: незалежної оцінки якості в цьому звіті немає")
    L.append("")
    L.append("4. CLV І КНИГА КЕФІВ")
    obs, preds_o, pos = [], [], []
    recs = competition.read_ledger(oddsbook.ODDS_BOOK) if os.path.exists(oddsbook.ODDS_BOOK) else []
    obs = [dict(r["data"], seq=r["seq"]) for r in recs if r["type"] == "odds"]
    c_recs = competition.read_ledger()
    if competition.get_rules(c_recs):
        preds_o = competition.build_view(c_recs)[1]
    pf = os.path.join(HERE, "positions.csv")
    if os.path.exists(pf):
        with open(pf, newline="", encoding="utf-8-sig") as f:
            pos = list(csv.DictReader(f))
    ok, msg = competition.verify_ledger(recs)
    L.append("   " + oddsbook.render_odds_report(obs, preds_o, pos, ok, msg).replace("\n", "\n   "))
    if not obs:
        problems.append("книга кефів порожня: реальних кефів і CLV немає (історичних кефів ITF не існує; накопичення: odds-import)")
    L.append("")
    _roi_section(L, problems)
    L += ["", "7. ЯКІСТЬ ДАНИХ ДЛЯ РІШЕНЬ (Data-Aware Decision Engine)"]
    _dq_section(L, problems, dd)
    L += ["", "6. ВИЯВЛЕНІ ПРОБЛЕМИ (" + str(len(problems)) + ")"] + [f"   - {p}" for p in problems]
    return "\n".join(L)


def report_cmd(a):
    txt = build_report(a.wf_json, a.data_dir)
    print(txt)
    if a.out:
        from .expguard import check_out_path
        check_out_path(a.out)
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(txt + "\n")
        print(f"\nЗбережено: {a.out}", file=sys.stderr)

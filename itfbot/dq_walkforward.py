"""Walk-forward перевірка Data-Aware Decision Engine на тих самих фолдах: статус рішення рахується ЛИШЕ з матчів до рядка (інкрементально),
прогноз production не змінюється; порівнюються варіанти фільтрації за допустимістю.

Контролі, щоб не прийняти «видалення складних матчів» за покращення:
  - випадкове видалення тієї ж кількості рядків (200 повторів): очікуваний Brier і діапазон;
  - видалення тієї ж кількості найневизначеніших рядків (p найближча до 0.5): наївний спосіб поліпшити метрики;
  - Brier skill проти частоти-бази на тій самій підмножині (Brier різних підмножин непорівнянні напряму);
  - зсув «прогноз−факт» на парах із розривом (там грає стратегія) по групах статусів.
"""
import json, math, random, sys
from collections import defaultdict

from . import dataquality as DQ
from .data import load_matches
from .walkforward import PRIMARY, block_bootstrap, collect, make_folds, metrics, run_walkforward

VARIANTS = (
    ("production", "усі прогнози (без фільтра)"),
    ("base", "base: блок INSUFFICIENT_DATA"),
    ("base_eligible", "base: лише ELIGIBLE (CAUTION теж блокується)"),
    ("strict", "strict: блок INSUFFICIENT_DATA за суворішими правилами, лише ELIGIBLE"),
    ("soft", "soft: блок лише безумовних випадків"),
    ("evidence", "evidence: правила з епохи 2022–23 (D9), блок INSUFFICIENT"),
)


def annotate(matches, rows):
    """Додає до кожного рядка dq-оцінку слабшої/фаворитки за трьома наборами правил. Лише дані до матчу."""
    idx = defaultdict(list)
    for i, m in enumerate(matches):
        if m["tour"] == "W":
            idx[(m["date"], m["w"], m["l"], m["rd"], m.get("tid", ""))].append(i)
    need = {}
    for r in rows:
        k = (r["d"], r["w"], r["l"], r["rd"], r["tid"])
        if k in idx:
            need[idx[k][0]] = r
    cov, hist = DQ.Coverage(), DQ.History()
    for i, m in enumerate(matches):
        if m["tour"] != "W":
            continue
        r = need.get(i)
        if r is not None:
            dog_name, fav_name = (r["l"], r["w"]) if r["fav_w"] else (r["w"], r["l"])
            dog = DQ.assess_player(hist, cov, dog_name, m["date"])
            fav = DQ.assess_player(hist, cov, fav_name, m["date"])
            lvl = r["lv"] if r["lv"] != "?" else None
            r["dq_dog"] = {k: dog[k] for k in ("n", "q", "main", "m12", "since", "gaps")}
            r["dq_qual_state"] = max(dog["qual_window"], key=dog["qual_window"].get)
            r["dq"] = {rs: DQ.decide(dog, fav, lvl, rs) for rs in DQ.RULESETS}
        cov.add(m, "fs" if m.get("fs") else "base")
        hist.add(m)
    return [r for r in rows if "dq" in r]


def allowed(r, variant):
    if variant == "production":
        return True
    if variant == "base":
        return r["dq"]["base"]["status"] != DQ.INSUFFICIENT
    if variant == "base_eligible":
        return r["dq"]["base"]["status"] == DQ.ELIGIBLE
    if variant == "strict":
        return r["dq"]["strict"]["status"] == DQ.ELIGIBLE
    if variant == "soft":
        return r["dq"]["soft"]["status"] != DQ.INSUFFICIENT
    if variant == "evidence":
        return r["dq"]["evidence"]["status"] != DQ.INSUFFICIENT
    raise KeyError(variant)


def _pairs(rs, cfg="production", line=PRIMARY):
    return [(r["p"][cfg][line], r["y"][line]) for r in rs]


def _skill(rs, line=PRIMARY):
    m, b = metrics(_pairs(rs, "production", line)), metrics(_pairs(rs, "base_rate", line))
    return 1 - m["brier"] / b["brier"]


def controls(all_rows, kept, line=PRIMARY, reps=200, seed=3):
    """Brier при випадковому видаленні й при видаленні найневизначеніших рядків — тієї ж кількості, що й заблоковано."""
    k = len(all_rows) - len(kept)
    if k <= 0:
        return None
    rnd = random.Random(seed)
    rand = []
    for _ in range(reps):
        sub = rnd.sample(all_rows, len(kept))
        rand.append(metrics(_pairs(sub, "production", line))["brier"])
    rand.sort()
    hard = sorted(all_rows, key=lambda r: abs(r["p"]["production"][line] - 0.5))[k:]
    return {"random_mean": sum(rand) / len(rand), "random_lo": rand[int(0.025 * reps)], "random_hi": rand[int(0.975 * reps) - 1],
            "drop_uncertain_brier": metrics(_pairs(hard, "production", line))["brier"], "drop_uncertain_skill": _skill(hard, line)}


def variant_table(rows, line=PRIMARY, epoch=None):
    if epoch == "early":
        rows = [r for r in rows if r["fold"] <= 3]
    elif epoch == "late":
        rows = [r for r in rows if r["fold"] >= 4]
    rows = [r for r in rows if r["itf"]]
    out = {}
    for v, title in VARIANTS:
        kept = [r for r in rows if allowed(r, v)]
        if len(kept) < 200:
            out[v] = {"title": title, "n": len(kept), "skipped": True}
            continue
        ci = block_bootstrap(kept, ["production", "base_rate"], line, reps=200)
        m = metrics(_pairs(kept, "production", line))
        gap = [r for r in kept if r["u"] >= 0.64]
        gm = metrics(_pairs(gap, "production", line)) if len(gap) >= 100 else None
        out[v] = {"title": title, "n": len(kept), "kept_share": len(kept) / len(rows), "blocked": len(rows) - len(kept), **m, "ci": ci.get("production", {}),
                  "skill_vs_base": _skill(kept, line), "d_brier_vs_base_ci": ci.get("base_rate", {}).get("d_brier_vs_prod"),
                  "gap_n": len(gap), "gap_bias": gm["bias"] if gm else None, "gap_brier": gm["brier"] if gm else None,
                  "controls": controls(rows, kept, line)}
    return out


def status_groups(rows, ruleset="base", line=PRIMARY):
    rows = [r for r in rows if r["itf"]]
    out = {}
    for st in (DQ.ELIGIBLE, DQ.CAUTION, DQ.INSUFFICIENT):
        rs = [r for r in rows if r["dq"][ruleset]["status"] == st]
        if len(rs) < 100:
            out[st] = {"n": len(rs)}
            continue
        ci = block_bootstrap(rs, ["production", "base_rate"], line, reps=200)
        m = metrics(_pairs(rs, "production", line))
        gap = [r for r in rs if r["u"] >= 0.64]
        gb = None
        if len(gap) >= 100:
            res = [r["p"]["production"][line] - r["y"][line] for r in gap]
            mean = sum(res) / len(res)
            byw = defaultdict(float)
            for r, e in zip(gap, res):
                byw[r["d"]] += e - mean
            gb = (mean, 1.96 * math.sqrt(sum(v * v for v in byw.values())) / len(res))
        out[st] = {"n": len(rs), "share": len(rs) / len(rows), **m, "ci": ci.get("production", {}), "skill_vs_base": _skill(rs, line), "gap_n": len(gap), "gap_bias": gb}
    return out


def reason_counts(rows, ruleset="base"):
    from collections import Counter
    c = Counter()
    for r in rows:
        if r["itf"]:
            for code, st, _ in r["dq"][ruleset]["reasons"]:
                c[(code, st)] += 1
    return c


def examples(rows, per_code=3, ruleset="base"):
    """Приклади матчів, які тепер блокуються (за кодом причини): дата, гравчині, слабша (дані), причини, результат (для контролю)."""
    out, seen = [], defaultdict(int)
    for r in sorted((r for r in rows if r["itf"] and r["dq"][ruleset]["status"] == DQ.INSUFFICIENT), key=lambda r: -r["d"]):
        code = next((c for c, st, _ in r["dq"][ruleset]["reasons"] if st == DQ.INSUFFICIENT), None)
        if code is None or seen[code] >= per_code:
            continue
        seen[code] += 1
        dog = r["l"] if r["fav_w"] else r["w"]
        fav = r["w"] if r["fav_w"] else r["l"]
        out.append({"date": r["d"], "fav": fav, "dog": dog, "level": r["lv"], "p_under_16.5": r["p"]["production"][PRIMARY], "under_16.5_happened": bool(r["y"][PRIMARY]),
                    "dog_history": r["dq_dog"], "reasons": [(c, t) for c, st, t in r["dq"][ruleset]["reasons"]]})
    return out


def evidence(rows, line=PRIMARY):
    """Зсув у групах, на яких стоять правила, окремо для 2022–23 (фолди 0–3) і 2024–26 (фолди 4–8); пари з розривом."""
    groups = {
        "слабша без жодного матчу (n=0)": lambda r: r["dq_dog"]["n"] == 0,
        "слабша 1–2 матчі": lambda r: 1 <= r["dq_dog"]["n"] <= 2,
        "слабша 3–9 матчів": lambda r: 3 <= r["dq_dog"]["n"] <= 9,
        "слабша 0 матчів за 12 міс. (n>0)": lambda r: r["dq_dog"]["n"] > 0 and r["dq_dog"]["m12"] == 0,
        "0 кваліфікацій, база кваліфікації збирала, n<30": lambda r: r["dq_dog"]["q"] == 0 and r["dq_qual_state"] == DQ.AVAILABLE and 0 < r["dq_dog"]["n"] < 30,
        "0 кваліфікацій, база «сліпа», n<3": lambda r: "NO_QUAL_BASE_BLIND" in r["dq_dog"]["gaps"] and r["dq_dog"]["n"] < 3,
        "0 кваліфікацій, база «сліпа», 3≤n<30": lambda r: "NO_QUAL_BASE_BLIND" in r["dq_dog"]["gaps"] and 3 <= r["dq_dog"]["n"] < 30,
        "0 кваліфікацій, повнота невідома, n<30": lambda r: "NO_QUAL_BASE_UNKNOWN" in r["dq_dog"]["gaps"] and r["dq_dog"]["n"] < 30,
        "0 кваліфікацій, n<30 (будь-який стан бази)": lambda r: r["dq_dog"]["q"] == 0 and 0 < r["dq_dog"]["n"] < 30,
        "W50+": lambda r: r["lv"] == "W50+",
        "усі інші (контроль): n≥30": lambda r: r["dq_dog"]["n"] >= 30,
    }
    out = {}
    for name, fn in groups.items():
        out[name] = {}
        for ep, sel in (("2022–23", lambda r: r["fold"] <= 3), ("2024–26", lambda r: r["fold"] >= 4)):
            rs = [r for r in rows if r["itf"] and r["u"] >= 0.64 and sel(r) and fn(r)]
            if len(rs) < 30:
                out[name][ep] = {"n": len(rs)}
                continue
            res = [r["p"]["production"][line] - r["y"][line] for r in rs]
            mean = sum(res) / len(res)
            byw = defaultdict(float)
            for r, e in zip(rs, res):
                byw[r["d"]] += e - mean
            out[name][ep] = {"n": len(rs), "bias": mean, "ci": 1.96 * math.sqrt(sum(v * v for v in byw.values())) / len(res)}
    return out


def render(res):
    L = [f"DATA-AWARE ENGINE: walk-forward, «менше {PRIMARY:g}», ITF, фолди {res['folds'][0][0]}–{res['folds'][-1][1]}, правила {DQ.RULES_VERSION} (заморожені до тесту)", ""]
    L.append("ЗСУВ «прогноз−факт» (пари з розривом, u≥0.64) ПО ГРУПАХ, НА ЯКИХ СТОЯТЬ ПРАВИЛА (докази):")
    for name, eps in res["evidence"].items():
        L.append("  " + f"{name:<52}" + " | ".join(f"{ep}: " + (f"n={v['n']:>5} {v['bias'] * 100:+5.1f}±{v['ci'] * 100:.1f}" if "bias" in v else f"n={v['n']:>5} (мало)") for ep, v in eps.items()))
    for ep in ("all", "early", "late"):
        t = res["variants"][ep]
        L.append("")
        L.append({"all": "ВАРІАНТИ ФІЛЬТРАЦІЇ, усі 9 фолдів", "early": "ВАРІАНТИ, фолди 0–3 (2022–23, правила заморожено ДО них не було: це контроль)", "late": "ВАРІАНТИ, фолди 4–8 (2024–26, найчесніша перевірка)"}[ep])
        L.append(f"  {'варіант':<44}{'n':>7}{'частка':>8}{'Brier [CI]':>26}{'LogLoss':>9}{'ECE':>7}{'зсув':>7}{'skill vs база':>14}{'зсув пар розриву':>17}")
        for v, d in t.items():
            if d.get("skipped"):
                L.append(f"  {d['title']:<44}{d['n']:>7}  (замало)")
                continue
            ci = d["ci"].get("brier")
            L.append(f"  {d['title']:<44}{d['n']:>7}{d['kept_share']:>8.1%}  {d['brier']:.4f} [{ci[0]:.4f},{ci[1]:.4f}]{d['log_loss']:>9.4f}{d['ece']:>7.4f}{d['bias']:>+7.3f}{d['skill_vs_base']:>+14.1%}"
                     + (f"{d['gap_bias'] * 100:>+14.1f} п.п." if d["gap_bias"] is not None else f"{'':>17}"))
            c = d.get("controls")
            if c:
                L.append(f"      контроль: випадково видалити стільки ж → Brier {c['random_mean']:.4f} [{c['random_lo']:.4f}, {c['random_hi']:.4f}]; видалити найневизначеніші → {c['drop_uncertain_brier']:.4f} (skill {c['drop_uncertain_skill']:+.1%})")
    L.append("")
    for rs_name in ("base", "evidence"):
        pass
    L.append("ГРУПИ ЗА СТАТУСОМ (base, усі фолди):")
    L.append(f"  {'статус':<20}{'n':>7}{'частка':>8}{'Brier [CI]':>26}{'ECE':>7}{'зсув':>8}{'skill':>9}{'зсув пар розриву (n)':>26}")
    for st, d in res["groups"].items():
        if "brier" not in d:
            L.append(f"  {st:<20}{d['n']:>7}  (замало)")
            continue
        ci = d["ci"].get("brier")
        gb = d["gap_bias"]
        L.append(f"  {st:<20}{d['n']:>7}{d['share']:>8.1%}  {d['brier']:.4f} [{ci[0]:.4f},{ci[1]:.4f}]{d['ece']:>7.4f}{d['bias']:>+8.3f}{d['skill_vs_base']:>+9.1%}"
                 + (f"   {gb[0] * 100:+.1f}±{gb[1] * 100:.1f} п.п. ({d['gap_n']})" if gb else ""))
    L.append("")
    L.append("ПРИЧИНИ (код, статус): кількість рядків: " + ", ".join(f"{c}/{s}: {n}" for (c, s), n in sorted(res["reasons"].items(), key=lambda x: -x[1])))
    L.append("")
    L.append("ПРИКЛАДИ МАТЧІВ, ЯКІ base ТЕПЕР БЛОКУЄ (найсвіжіші за кожним кодом):")
    for e in res["examples"]:
        h = e["dog_history"]
        L.append(f"  {e['date']} {e['fav']} — {e['dog']} ({e['level']}): P(менше 16.5)={e['p_under_16.5']:.0%}, факт {'так' if e['under_16.5_happened'] else 'ні'}; слабша: матчів {h['n']}, кваліф. {h['q']}, "
                 f"за 12 міс. {h['m12']}, пробіли {','.join(h['gaps']) or '-'}")
        L.append("       причини: " + "; ".join(f"[{c}] {t}" for c, t in e["reasons"]))
    L.append("")
    L.append("ГРУПИ ЗА СТАТУСОМ (evidence, усі фолди):")
    for st, d in res["groups_evidence"].items():
        if "brier" not in d:
            L.append(f"  {st:<20}{d['n']:>7}  (замало)")
            continue
        gb = d["gap_bias"]
        L.append(f"  {st:<20}{d['n']:>7}{d['share']:>8.1%}  Brier {d['brier']:.4f}  ECE {d['ece']:.4f}  skill {d['skill_vs_base']:+.1%}" + (f"   зсув пар розриву {gb[0] * 100:+.1f}±{gb[1] * 100:.1f} п.п. ({d['gap_n']})" if gb else ""))
    return "\n".join(L)


def dq_walkforward_cmd(a):
    import itfbot.data as data_mod
    if a.data_dir:
        data_mod.DATA_DIR = a.data_dir
    ident = False if getattr(a, "identity_log", None) in (None, "none") else a.identity_log        # реєстр ідентичностей без явної вказівки НЕ вмикається
    wo = []
    matches = load_matches(wo_out=wo, identity=ident)
    folds = make_folds(a.start, a.end, 6)
    col = collect(matches, list(wo), True)
    rows = annotate(matches, run_walkforward(col, folds))
    res = {"folds": folds, "n_rows": len(rows), "evidence": evidence(rows), "variants": {ep: variant_table(rows, epoch=None if ep == "all" else ep) for ep in ("all", "early", "late")},
           "groups": status_groups(rows), "groups_evidence": status_groups(rows, "evidence"), "examples": examples(rows), "reasons": reason_counts(rows)}
    txt = render(res)
    print(txt)
    if a.out:
        from .expguard import check_out_path
        check_out_path(a.out)
        check_out_path(a.out + ".json")
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(txt + "\n")
        slim = dict(res, reasons={f"{c}/{s}": n for (c, s), n in res["reasons"].items()})
        with open(a.out + ".json", "w", encoding="utf-8") as f:
            json.dump(slim, f, ensure_ascii=False, indent=1, default=str)

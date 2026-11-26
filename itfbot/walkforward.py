"""Walk-forward перевірка Core Engine: хронологічні фолди, жодних параметрів з майбутнього, порівняння конфігурацій, довірчі інтервали.

Схема. Ознаки кожного матчу знімаються ДО нього (CoreCollector), тому один прохід по історії дає чисті ознаки для всіх матчів.
Для кожного фолду [T, T+крок): регресія, розподіли (біни) і частота-база рахуються лише з матчів до T; фолд оцінюється як є, без підбору.
Конфігурації, що навчаються на минулому (rolling-зсув), беруть лише прогнози ранніших фолдів. Production-модель не змінюється:
це лише вимірювання; альтернативи існують лише всередині цього звіту.

Що міряється: «менше L» (L = 15.5, 16.5, 17.5), Brier, log loss, ECE (10 бінів), зсув; інтервали 95 % — бутстреп блоками «тиждень турніру»
(матчі одного тижня залежні), парна різниця з production — на тих самих блоках.
Сегменти: ITF основна сітка, ITF кваліфікація (за production-навчанням), WTA-тур (лише з конфігурацією «навчання з туром»; це не production).
"""
import datetime, json, math, os, random, sys
from collections import defaultdict

from .analysis import data_haircut, LEVEL_HAIRCUT, HIGH_LEVELS
from .config import NO
from .core.distributions import CoreCollector, _cls, _core_fit, _mkt_p, core_bins_build, core_dist
from .data import load_matches
from .ratings import walk

LINES = (15.5, 16.5, 17.5)
PRIMARY = 16.5
BASE_CFGS = ("production", "elo_only", "elo_psr", "base_rate", "rolling_shift", "fixed_haircut")
FEATURE_SETS = {"production": None, "elo_only": [0, 1], "elo_psr": [0, 1, 2, 3, 4]}      # None = усі ознаки
BOOT = 300


class _MetaCollector(CoreCollector):
    """CoreCollector + (рівень турніру, раунд) для кожного прийнятого матчу."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.meta = []

    def hook(self, m, elo, tot, p_fav):
        n = len(self.D)
        super().hook(m, elo, tot, p_fav)
        if len(self.D) > n:
            self.meta.append((str(m.get("lvl") or "?"), m["rd"], m["w"], m["l"], m.get("tid", "")))


def level_group(lvl):
    s = "".join(ch for ch in str(lvl) if ch.isdigit())
    n = int(s) if s else 0
    return "W15" if n in (10, 15) else "W25" if n in (20, 25) else "W35" if n in (30, 35, 40) else "W50+" if n >= 50 else "?"


def dog_bucket(nd):
    return "0-2" if nd < 3 else "3-9" if nd < 10 else "10-29" if nd < 30 else "30-79" if nd < 80 else "80+"


def _logit(p):
    p = min(max(p, 1e-4), 1 - 1e-4)
    return math.log(p / (1 - p))


def _sig(x):
    return 1.0 / (1.0 + math.exp(-x))


def fit_shift(items, lam):
    """Зсув logit s, що максимізує Σ лог-правдоподібність − λ/2·s² (ридж до нуля). items: [(logit_p, y)]."""
    s = 0.0
    for _ in range(50):
        g, h = -lam * s, lam
        for l, y in items:
            p = _sig(l + s)
            g += y - p
            h += p * (1 - p)
        step = g / h
        s += step
        if abs(step) < 1e-9:
            break
    return s


def collect(matches, wo, itf_only):
    col = _MetaCollector(fit_before=0, with_scores=False, wo=wo, itf_only=itf_only)
    walk(matches, col.hook)
    return col


def make_folds(start, end, months):
    """[(T0, T1)] як числа YYYYMMDD: кроки по `months` місяців від start до end."""
    out, y, mth = [], start // 10000, start // 100 % 100
    while True:
        a = y * 10000 + mth * 100 + 1
        mth += months
        while mth > 12:
            mth -= 12
            y += 1
        b = y * 10000 + mth * 100 + 1
        if a >= end:
            break
        out.append((a, min(b, end)))
    return out


def run_walkforward(col, folds, extra_cfgs=(), lam=20.0, shift_folds=2):
    """-> список рядків-прогнозів тесту. Рядок: dict(d, fold, lv, st, itf, nf, nd, u, y{L}, p{cfg: {L: p}})."""
    K = col.K
    XtX = [[0.0] * K for _ in range(K)]
    Xty = [0.0] * K
    n_tot = len(col.D)
    ptr = 0
    base_cnt = {L: 0 for L in LINES}
    base_n = 0
    rows, prev_fold_rows = [], []
    for fi, (T0, T1) in enumerate(folds):
        while ptr < n_tot and col.D[ptr] < T0:                    # додаємо до навчання лише матчі до T0
            xs = col.X[ptr * K:(ptr + 1) * K]
            y = col.Y[ptr]
            for i in range(K):
                xi = xs[i]
                if xi:
                    Xty[i] += xi * y
                    for j in range(i, K):
                        XtX[i][j] += xi * xs[j]
            tot = col.O[ptr * NO]
            for L in LINES:
                base_cnt[L] += 1 if tot < L else 0
            base_n += 1
            ptr += 1
        if base_n < 5000:
            continue
        cfg_models = {}
        for name, idx in list(FEATURE_SETS.items()):
            w = _core_fit(XtX, Xty, list(range(K)) if idx is None else idx)
            if w is None:
                continue
            cfg_models[name] = (w, core_bins_build(col, w, hi=T0), {})
        if "production" not in cfg_models:
            continue
        base_p = {L: (base_cnt[L] + 1.0) / (base_n + 2.0) for L in LINES}
        shifts = {}
        if prev_fold_rows:
            groups = defaultdict(list)
            for r in prev_fold_rows:
                for L in LINES:
                    groups[(dog_bucket(r["nd"]), r["lv"] == "W50+")].append((_logit(r["p"]["production"][L]), r["y"][L]))
            shifts = {k: fit_shift(v, lam) for k, v in groups.items() if len(v) >= 300}
        fold_rows = []
        i = ptr
        while i < n_tot and col.D[i] < T1:
            d = col.D[i]
            o = col.O[i * NO:(i + 1) * NO]
            row, ok = {"p": {}}, True
            for name, (w, bins, cache) in cfg_models.items():
                xs = col.X[i * K:(i + 1) * K]
                s = min(max(0.5 + sum(wk * xk for wk, xk in zip(w, xs)), 0.03), 0.97)
                fav_w = s >= 0.5
                u = s if fav_w else 1.0 - s
                nf, nd = (o[5], o[6]) if fav_w else (o[6], o[5])
                c = _cls(nf, nd)
                key = (int(u * 200 + 0.5), c)
                if key not in cache:
                    cache[key] = core_dist(bins, key[0] / 200.0, c)
                dd = cache[key]
                if dd is None:
                    ok = False
                    break
                row["p"][name] = {L: _mkt_p(dd, "U", L) for L in LINES}
                if name == "production":
                    row.update(nf=nf, nd=nd, u=u, fav_w=fav_w)
            if ok:
                lv = level_group(col.meta[i][0])
                prod = row["p"]["production"]
                row["p"]["base_rate"] = dict(base_p)
                hc = data_haircut(row["nf"], row["nd"]) + (LEVEL_HAIRCUT if lv == "W50+" else 0.0)
                row["p"]["fixed_haircut"] = {L: min(max(p - hc, 0.001), 0.999) for L, p in prod.items()}
                sh = shifts.get((dog_bucket(row["nd"]), lv == "W50+"), 0.0)
                row["p"]["rolling_shift"] = {L: _sig(_logit(p) + sh) for L, p in prod.items()}
                tot = o[0]
                row.update(d=d, i=i, w=col.meta[i][2], l=col.meta[i][3], rd=col.meta[i][1], tid=col.meta[i][4], fold=fi, lv=lv, st=o[7], itf=o[8], y={L: 1.0 if tot < L else 0.0 for L in LINES})
                fold_rows.append(row)
            i += 1
        rows += fold_rows
        # для rolling_shift беремо production-прогнози лише завершених фолдів (рядки цього фолду стають «минулим» для наступного)
        prev_fold_rows = [{"nd": r["nd"], "lv": r["lv"], "p": r["p"], "y": r["y"]} for r in fold_rows if r["itf"]]
    return rows


# ---------- метрики ----------
def _sq(p, y):
    return (p - y) ** 2


def _ll(p, y):
    p = min(max(p, 1e-4), 1 - 1e-4)
    return -(y * math.log(p) + (1 - y) * math.log(1 - p))


def _bin(p):
    return min(int(p * 10), 9)


def ece_from_bins(nb, sp, sy):
    n = sum(nb)
    return sum(abs(sp[b] - sy[b]) for b in range(10)) / n if n else None


def metrics(pairs):
    n = len(pairs)
    if not n:
        return None
    nb, sp, sy = [0] * 10, [0.0] * 10, [0.0] * 10
    for p, y in pairs:
        b = _bin(p)
        nb[b] += 1
        sp[b] += p
        sy[b] += y
    return {"n": n, "brier": sum(_sq(p, y) for p, y in pairs) / n, "log_loss": sum(_ll(p, y) for p, y in pairs) / n,
            "ece": ece_from_bins(nb, sp, sy), "bias": sum(p - y for p, y in pairs) / n}


def block_bootstrap(rows, cfgs, line, seed=12345, reps=BOOT):
    """Бутстреп блоками (дата = тиждень турніру). -> {cfg: {brier:(lo,hi), log_loss:(lo,hi), ece:(lo,hi), d_brier_vs_prod:(lo,hi)}}."""
    def _new():
        d = {c: [0.0, 0.0, [0] * 10, [0.0] * 10, [0.0] * 10] for c in cfgs}
        d["n"] = 0
        return d
    blocks = defaultdict(_new)
    for r in rows:
        b = blocks[r["d"]]
        b["n"] += 1
        y = r["y"][line]
        for c in cfgs:
            p = r["p"][c][line]
            a = b[c]
            a[0] += _sq(p, y)
            a[1] += _ll(p, y)
            k = _bin(p)
            a[2][k] += 1
            a[3][k] += p
            a[4][k] += y
    keys = list(blocks)
    if len(keys) < 5:
        return {}
    rnd = random.Random(seed)
    out = {c: {"brier": [], "log_loss": [], "ece": [], "d_brier_vs_prod": []} for c in cfgs}
    for _ in range(reps):
        pick = [blocks[rnd.choice(keys)] for _ in keys]
        n = sum(b["n"] for b in pick)
        res = {}
        for c in cfgs:
            sq = sum(b[c][0] for b in pick)
            ll = sum(b[c][1] for b in pick)
            nb = [sum(b[c][2][k] for b in pick) for k in range(10)]
            sp = [sum(b[c][3][k] for b in pick) for k in range(10)]
            sy = [sum(b[c][4][k] for b in pick) for k in range(10)]
            res[c] = (sq / n, ll / n, ece_from_bins(nb, sp, sy))
        for c in cfgs:
            out[c]["brier"].append(res[c][0])
            out[c]["log_loss"].append(res[c][1])
            out[c]["ece"].append(res[c][2])
            out[c]["d_brier_vs_prod"].append(res[c][0] - res["production"][0])

    def ci(v):
        v = sorted(v)
        return (v[int(0.025 * len(v))], v[int(0.975 * len(v)) - 1])
    return {c: {k: ci(v) for k, v in d.items()} for c, d in out.items()}


def segments(rows):
    return {"ITF основна сітка": [r for r in rows if r["itf"] and r["st"] > 0], "ITF кваліфікація": [r for r in rows if r["itf"] and r["st"] == 0],
            "WTA-тур (не ITF)": [r for r in rows if not r["itf"]]}


def evaluate(rows, cfgs, line=PRIMARY):
    out = {}
    for seg, rs in segments(rows).items():
        use = [c for c in cfgs if rs and c in rs[0]["p"]]
        if len(rs) < 200 or "production" not in use:
            out[seg] = {"n": len(rs), "skipped": True}
            continue
        ci = block_bootstrap(rs, use, line)
        out[seg] = {"n": len(rs), "cfg": {c: dict(metrics([(r["p"][c][line], r["y"][line]) for r in rs]), ci=ci.get(c, {})) for c in use}}
    return out


def by_folds(rows, folds, cfgs, line=PRIMARY):
    out = []
    for fi, (a, b) in enumerate(folds):
        rs = [r for r in rows if r["fold"] == fi and r["itf"]]
        if len(rs) < 100:
            continue
        out.append({"from": a, "to": b, "n": len(rs), **{c: metrics([(r["p"][c][line], r["y"][line]) for r in rs])["brier"] for c in cfgs if c in rs[0]["p"]}})
    return out


def by_history(rows, line=PRIMARY, cfg="production", min_u=0.0):
    """Якість за кількістю матчів слабшої в базі (ITF, усі фолди); min_u=0.64 лишає пари з розривом, де грає стратегія."""
    g = defaultdict(list)
    for r in rows:
        if r["itf"] and r["u"] >= min_u:
            g[dog_bucket(r["nd"])].append(r)
    out = {}
    for k in ("0-2", "3-9", "10-29", "30-79", "80+"):
        rs = g.get(k)
        if not rs:
            continue
        m = metrics([(r["p"][cfg][line], r["y"][line]) for r in rs])
        base = metrics([(r["p"]["base_rate"][line], r["y"][line]) for r in rs])
        ci = block_bootstrap(rs, [cfg, "base_rate"], line, reps=200) if len(rs) >= 300 else {}
        bias_se = math.sqrt(sum(((r["p"][cfg][line] - r["y"][line]) - m["bias"]) ** 2 for r in rs) / (len(rs) - 1) / len(rs)) if len(rs) > 1 else None
        out[k] = {**m, "brier_skill_vs_base": 1 - m["brier"] / base["brier"], "bias_se": bias_se, "brier_ci": ci.get(cfg, {}).get("brier")}
    return out


def render(res, folds):
    L = [f"WALK-FORWARD: ринок «менше {PRIMARY:g}». Фолди по {res['step_months']} міс. від {res['folds'][0][0]} до {res['folds'][-1][1]}; "
         f"навчання щоразу лише до початку фолду. Бутстреп блоками-тижнями, {BOOT} повторів, 95 %.", ""]
    for part, title in (("production_train", "A. Навчання як у production (лише ITF)"), ("with_tour", "B. Навчання з матчами WTA-туру (НЕ production, лише порівняння)")):
        if part not in res:
            continue
        L.append("=" * 8 + " " + title)
        for seg, d in res[part]["segments"].items():
            if d.get("skipped"):
                L.append(f"-- {seg}: n={d['n']}, замало для оцінки")
                continue
            L.append(f"-- {seg}: n={d['n']}")
            L.append(f"   {'конфігурація':<15} {'Brier [95% CI]':<30} {'Δ Brier до production [CI]':<30} {'LogLoss [CI]':<26} {'ECE [CI]':<24} {'зсув':>7}")
            for c, m in d["cfg"].items():
                ci = m["ci"]
                f = lambda k, fmt: (f"[{fmt.format(ci[k][0])}, {fmt.format(ci[k][1])}]" if k in ci else "")
                L.append(f"   {c:<15} {m['brier']:.4f} {f('brier', '{:.4f}'):<22} {m['brier'] - d['cfg']['production']['brier']:+.4f} {f('d_brier_vs_prod', '{:+.4f}'):<22} "
                         f"{m['log_loss']:.4f} {f('log_loss', '{:.4f}'):<17} {m['ece']:.4f} {f('ece', '{:.3f}'):<16} {m['bias']:+.3f}")
        L.append("")
    if "folds" in res.get("production_train", {}):
        L.append("Brier за фолдами (ITF, production-навчання):")
        for fd in res["production_train"]["folds"]:
            L.append(f"   {fd['from']}–{fd['to']} n={fd['n']:>6} " + " ".join(f"{c}={fd[c]:.4f}" for c in BASE_CFGS if c in fd))
        L.append("")
    for key, title in (("history", "усі пари"), ("history_gap", "пари з розривом (фаворитка ≥64 % геймів): тут грає стратегія")):
        if key in res.get("production_train", {}):
            L.append(f"Якість production за кількістю матчів слабшої в базі (ITF, {title}):")
            L.append(f"   {'матчів':<7} {'n':>6} {'Brier':>7} {'skill vs база':>13} {'зсув прогноз−факт':>18} {'±SE':>6} {'ECE':>6}")
            for k, m in res["production_train"][key].items():
                L.append(f"   {k:<7} {m['n']:>6} {m['brier']:.4f} {m['brier_skill_vs_base']:>+13.1%} {m['bias']:>+18.3f} {m['bias_se'] or 0:>6.3f} {m['ece']:.3f}")
            L.append("")
    return "\n".join(L)


def walkforward_cmd(a):
    import itfbot.data as data_mod
    if a.data_dir:
        data_mod.DATA_DIR = a.data_dir
    wo = []
    ident = False if getattr(a, "identity_log", None) == "none" else (getattr(a, "identity_log", None) or True)
    matches = load_matches(wo_out=wo, identity=ident)
    itf_n = sum(1 for m in matches if m["tour"] == "W" and m["itf"])
    if itf_n < 20000:
        sys.exit(f"Замало ITF-матчів у базі ({itf_n}) для walk-forward")
    folds = make_folds(a.start, a.end, a.step_months)
    res = {"step_months": a.step_months, "folds": folds, "line": PRIMARY, "matches_in_base": len(matches)}
    col = collect(matches, list(wo), True)
    rows = run_walkforward(col, folds)
    cfgs = [c for c in BASE_CFGS if rows and c in rows[0]["p"]]
    res["production_train"] = {"segments": evaluate(rows, cfgs), "folds": by_folds(rows, folds, cfgs), "history": by_history(rows), "history_gap": by_history(rows, min_u=0.64)}
    if a.with_tour:
        col2 = collect(matches, list(wo), False)
        rows2 = run_walkforward(col2, folds)
        res["with_tour"] = {"segments": evaluate(rows2, [c for c in ("production", "base_rate") if c in rows2[0]["p"]])}
    txt = render(res, folds)
    print(txt)
    if a.out:
        from .expguard import check_out_path
        check_out_path(a.out)
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=1, default=str)
        print(f"\nJSON: {a.out}")

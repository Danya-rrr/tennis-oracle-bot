"""Дослідження: чому модель завищує P(менше) для слабкої малознайомої гравчині і яку роль грає неповнота бази.

Дані лише описуються й порівнюються; нічого не підбирається під тест, production-модель не змінюється. Три кроки:
  1) ознаки повноти історії (на момент матчу, лише з минулого): матчів слабшої всього / за 12 міс. / у кваліфікації / у сезоні, давність, матчі проти «усталених»
     суперниць, частка кваліфікацій у всій базі за останні 12 міс. (глобальна повнота бази);
  2) зсув «прогноз−факт» у групах і регресія залишку на ознаки з кластерними (по тижнях) похибками;
  3) втручання: на повній базі штучно вилучаємо кваліфікації й/або частку турнірів з кінця 2023 і дивимось, чи з'являється той самий зсув.
Кореляція в п.1–2 не доводить причини; доказом може бути лише п.3 (контрольований експеримент на тих самих матчах).
"""
import bisect, datetime, hashlib, math, random
from collections import defaultdict

from .util import _solve
from .walkforward import collect, dog_bucket, run_walkforward

PRIMARY = 16.5
EST = 30                          # «усталена» суперниця: ≥30 матчів у базі на момент матчу


def _ord(d):
    return datetime.date(d // 10000, d // 100 % 100, d % 100).toordinal()


def player_features(col, rows):
    """Для кожного рядка прогнозу додає ознаки слабшої гравчині (dog) на момент матчу. Використовує лише матчі, що були ДО цього рядка."""
    D = col.D
    meta = col.meta
    n = len(D)
    hist = defaultdict(lambda: {"dates": [], "q": 0, "est": 0})
    cnt = defaultdict(int)
    gl_dates = []                  # дати всіх прийнятих матчів (для глобальної повноти)
    gl_q = []                      # 1 якщо кваліфікація
    need = {r["i"]: r for r in rows}
    gl_cum_q = [0]
    for i in range(n):
        d = D[i]
        o = _ord(d)
        w, l, rd = meta[i][2], meta[i][3], meta[i][1]
        is_q = rd in ("Q", "Q1", "Q2", "Q3", "Q4")
        r = need.get(i)
        if r is not None:
            dog = l if r["fav_w"] else w
            h = hist[dog]
            ds = h["dates"]
            year_start = datetime.date(d // 10000, 1, 1).toordinal()
            r["f_n"] = len(ds)
            r["f_m12"] = len(ds) - bisect.bisect_left(ds, o - 365)
            r["f_season"] = len(ds) - bisect.bisect_left(ds, year_start)
            r["f_since"] = (o - ds[-1]) if ds else None
            r["f_q"] = h["q"]
            r["f_est"] = h["est"]
            lo = bisect.bisect_left(gl_dates, o - 365)
            tot = len(gl_dates) - lo
            r["g_rows12"] = tot
            r["g_qshare12"] = (gl_cum_q[-1] - gl_cum_q[lo]) / tot if tot else None
            lo2 = bisect.bisect_left(gl_dates, o - 730)
            prev = lo - lo2
            r["g_ratio12"] = tot / prev if prev else None
        for pl, opp in ((w, l), (l, w)):
            h = hist[pl]
            h["dates"].append(o)
            h["q"] += is_q
            h["est"] += cnt[opp] >= EST
        cnt[w] += 1
        cnt[l] += 1
        gl_dates.append(o)
        gl_q.append(1 if is_q else 0)
        gl_cum_q.append(gl_cum_q[-1] + (1 if is_q else 0))
    return rows


def _bk(v, cuts, labels):
    for c, lab in zip(cuts, labels):
        if v < c:
            return lab
    return labels[-1]


def groups(r):
    since = r["f_since"]
    return {
        "матчів слабшої всього": dog_bucket(r["f_n"]),
        "матчів слабшої за 12 міс.": _bk(r["f_m12"], (1, 5, 15), ("0", "1-4", "5-14", "15+")),
        "кваліфікаційних матчів слабшої": _bk(r["f_q"], (1, 5), ("0", "1-4", "5+")),
        "давність останнього матчу": "немає" if since is None else _bk(since, (31, 91, 366), ("≤30 дн", "31-90", "91-365", ">365")),
        "матчів слабшої в цьому сезоні": _bk(r["f_season"], (1, 5), ("0", "1-4", "5+")),
        "матчів проти усталених суперниць": _bk(r["f_est"], (1, 5), ("0", "1-4", "5+")),
        "частка кваліфікацій у базі за 12 міс.": "н/д" if r["g_qshare12"] is None else _bk(r["g_qshare12"], (0.05, 0.2, 0.4), ("<5 %", "5-20 %", "20-40 %", "≥40 %")),
        "рівень турніру": r["lv"],
    }


def bias_table(rows, line=PRIMARY, min_u=0.64, reps=200, seed=7):
    """-> {ознака: {група: (n, bias, ±SE кластерний по тижнях, brier)}}. bias = середній (p − y)."""
    out = defaultdict(dict)
    sel = [r for r in rows if r["itf"] and r["u"] >= min_u and "f_n" in r]
    acc = defaultdict(lambda: defaultdict(list))
    for r in sel:
        for k, g in groups(r).items():
            acc[k][g].append(r)
    for k, gs in acc.items():
        for g, rs in gs.items():
            out[k][g] = _stat(rs, line)
    return out


def _stat(rs, line):
    n = len(rs)
    res = [r["p"]["production"][line] - r["y"][line] for r in rs]
    m = sum(res) / n
    byw = defaultdict(float)
    for r, e in zip(rs, res):
        byw[r["d"]] += e - m
    se = math.sqrt(sum(v * v for v in byw.values())) / n if n else 0.0                  # кластерний (по тижнях) SE середнього
    br = sum((r["p"]["production"][line] - r["y"][line]) ** 2 for r in rs) / n
    return {"n": n, "bias": m, "se": se, "brier": br}


def regime(r):
    q = r["g_qshare12"]
    return "кваліфікації в базі є (≥20 % за 12 міс.)" if q is not None and q >= 0.2 else "кваліфікацій майже немає (<5 %)" if q is not None and q < 0.05 else "перехід"


def equal_history_table(rows, line=PRIMARY, min_u=0.64):
    """Зсув у парах з однаковою кількістю матчів слабшої, але в різних режимах повноти бази."""
    sel = [r for r in rows if r["itf"] and r["u"] >= min_u and "f_n" in r]
    out = {}
    for b in ("0-2", "3-9", "10-29", "30-79", "80+"):
        for reg in ("кваліфікації в базі є (≥20 % за 12 міс.)", "перехід", "кваліфікацій майже немає (<5 %)"):
            rs = [r for r in sel if dog_bucket(r["f_n"]) == b and regime(r) == reg]
            if len(rs) >= 30:
                out[(b, reg)] = _stat(rs, line)
    return out


def ols_cluster(rows, line=PRIMARY, min_u=0.64):
    """Регресія залишку (p − y) на ознаки повноти; кластерні (по тижнях) стандартні похибки. -> [(назва, коеф, se)]."""
    sel = [r for r in rows if r["itf"] and r["u"] >= min_u and "f_n" in r and r["g_qshare12"] is not None]
    names = ["const", "слабка 0-2 матчі", "слабка 3-29 матчів", "0 матчів за 12 міс.", "немає кваліфікацій у історії слабшої", "немає матчів проти усталених",
             "пауза >180 дн.", "кваліфікацій у базі <5 %", "W50+", "W35"]

    def x(r):
        s = r["f_since"]
        return [1.0, float(r["f_n"] < 3), float(3 <= r["f_n"] < 30), float(r["f_m12"] == 0), float(r["f_q"] == 0), float(r["f_est"] == 0),
                float(s is not None and s > 180), float(r["g_qshare12"] < 0.05), float(r["lv"] == "W50+"), float(r["lv"] == "W35")]
    X = [x(r) for r in sel]
    y = [r["p"]["production"][line] - r["y"][line] for r in sel]
    K, n = len(names), len(sel)
    XtX = [[sum(X[i][a] * X[i][b] for i in range(n)) for b in range(K)] for a in range(K)]
    Xty = [sum(X[i][a] * y[i] for i in range(n)) for a in range(K)]
    beta = _solve(XtX, Xty)
    if beta is None:
        return []
    inv = []
    for c in range(K):
        e = [1.0 if j == c else 0.0 for j in range(K)]
        col = _solve(XtX, e)
        if col is None:
            return []
        inv.append(col)
    clusters = defaultdict(lambda: [0.0] * K)
    for i in range(n):
        e = y[i] - sum(beta[a] * X[i][a] for a in range(K))
        c = clusters[sel[i]["d"]]
        for a in range(K):
            c[a] += X[i][a] * e
    meat = [[sum(c[a] * c[b] for c in clusters.values()) for b in range(K)] for a in range(K)]
    # V = inv · meat · inv
    tmp = [[sum(inv[a][k] * meat[k][b] for k in range(K)) for b in range(K)] for a in range(K)]
    V = [[sum(tmp[a][k] * inv[k][b] for k in range(K)) for b in range(K)] for a in range(K)]
    return [(names[a], beta[a], math.sqrt(max(V[a][a], 0.0))) for a in range(K)] + [("n", float(n), 0.0)]


# ---------- втручання: штучне вилучення даних ----------
def thin(matches, cutoff, drop_qual=False, p_tourn=0.0, seed=1):
    """Копія списку матчів, де від cutoff вилучено кваліфікації та/або частку турнірів (детерміновано за tid і seed)."""
    out = []
    for m in matches:
        if m["tour"] == "W" and m["itf"] and m["date"] >= cutoff:
            if drop_qual and m["rd"] in ("Q", "Q1", "Q2", "Q3", "Q4"):
                continue
            if p_tourn > 0 and m.get("tid"):
                h = int(hashlib.sha256(f"{seed}|{m['tid']}".encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
                if h < p_tourn:
                    continue
        out.append(m)
    return out


def run_fold(matches, wo, fold, itf_only=True):
    col = collect(matches, list(wo), itf_only)
    rows = run_walkforward(col, [fold])
    for r in rows:
        r["key"] = (r["d"], r["w"], r["l"], r["tid"], r["rd"])
    return col, rows


def intervention(matches, wo, cutoff=20240101, fold=(20240701, 20250101), variants=None, seeds=(1, 2, 3)):
    """Порівнює прогнози production на ТИХ САМИХ збережених матчах: повна база проти вилучення. -> список результатів за варіантами."""
    variants = variants or [("тільки кваліфікації вилучено", dict(drop_qual=True)), ("4 % турнірів вилучено", dict(p_tourn=0.04)),
                            ("кваліфікації + 4 % турнірів", dict(drop_qual=True, p_tourn=0.04))]
    _, base = run_fold(matches, wo, fold)
    base_by = {r["key"]: r for r in base}
    results = []
    for name, kw in variants:
        runs = []
        for sd in (seeds if kw.get("p_tourn") else seeds[:1]):
            _, rows = run_fold(thin(matches, cutoff, seed=sd, **kw), wo, fold)
            runs.append(rows)
        results.append((name, base_by, runs))
    return base, results


def compare_runs(base_by, runs, line=PRIMARY, min_u=0.64):
    """За групами «побачена історія слабшої»: bias і Brier у thin-світі та у повному світі на тих самих матчах; плюс групи за ПОВНОЮ історією."""
    seen = defaultdict(lambda: {"n": 0, "full_bias": 0.0, "thin_bias": 0.0, "full_br": 0.0, "thin_br": 0.0})
    true = defaultdict(lambda: {"n": 0, "full_bias": 0.0, "thin_bias": 0.0, "full_br": 0.0, "thin_br": 0.0})
    for rows in runs:
        for r in rows:
            f = base_by.get(r["key"])
            if f is None or not r["itf"] or r["u"] < min_u or f["u"] < min_u:
                continue
            for table, b in ((seen, dog_bucket(r["nd"])), (true, dog_bucket(f["nd"]))):
                t = table[b]
                t["n"] += 1
                t["full_bias"] += f["p"]["production"][line] - f["y"][line]
                t["thin_bias"] += r["p"]["production"][line] - r["y"][line]
                t["full_br"] += (f["p"]["production"][line] - f["y"][line]) ** 2
                t["thin_br"] += (r["p"]["production"][line] - r["y"][line]) ** 2
    def fin(tb):
        return {k: {"n": v["n"], "full_bias": v["full_bias"] / v["n"], "thin_bias": v["thin_bias"] / v["n"], "full_brier": v["full_br"] / v["n"],
                    "thin_brier": v["thin_br"] / v["n"]} for k, v in tb.items() if v["n"] >= 30}
    return fin(seen), fin(true)


def render_tables(bt, eq, ols):
    L = ["ЗСУВ «прогноз − факт», «менше 16.5», пари з розривом (фаворитка ≥64 % геймів), ITF, фолди 2022–2026 (n, зсув ± кластерна SE, Brier)"]
    for k, gs in bt.items():
        L.append(f"  {k}:")
        for g in sorted(gs, key=str):
            s = gs[g]
            L.append(f"     {g:<18} n={s['n']:>6}  {s['bias']:+.3f} ± {1.96 * s['se']:.3f}  Brier {s['brier']:.4f}")
    L.append("ОДНАКОВА КІЛЬКІСТЬ МАТЧІВ СЛАБШОЇ, РІЗНА ПОВНОТА БАЗИ (частка кваліфікацій у базі за 12 міс.):")
    for (b, reg), s in eq.items():
        L.append(f"     слабша {b:<6} | {reg:<42} n={s['n']:>5}  {s['bias']:+.3f} ± {1.96 * s['se']:.3f}")
    if ols:
        L.append("РЕГРЕСІЯ залишку (p − y) на ознаки (кластерні SE по тижнях; ці коефіцієнти — кореляції, не причини):")
        for name, b, se in ols:
            L.append(f"     {name:<40} {b:+.4f} ± {1.96 * se:.4f}" if name != "n" else f"     n = {int(b)}")
    return "\n".join(L)


def gap_research_cmd(a):
    import json, sys
    import itfbot.data as data_mod
    from .data import load_matches
    from .walkforward import make_folds
    if a.data_dir:
        data_mod.DATA_DIR = a.data_dir
    ident = False if getattr(a, "identity_log", None) == "none" else (getattr(a, "identity_log", None) or True)
    wo = []
    matches = load_matches(wo_out=wo, identity=ident)
    folds = make_folds(a.start, a.end, 6)
    col = collect(matches, list(wo), True)
    rows = player_features(col, run_walkforward(col, folds))
    txt = [render_tables(bias_table(rows), equal_history_table(rows), ols_cluster(rows))]
    res = {"folds": folds}
    if not a.no_intervention:
        base, results = intervention(matches, wo)
        txt.append("\nВТРУЧАННЯ: фолд 2024-07..2024-12; від 2024-01-01 з повної бази вилучено дані (аналог 2025). Ті самі збережені матчі, production, пари з розривом.")
        txt.append("«За побаченою історією» = група за кількістю матчів слабшої, яку бачить модель у thin-світі; «за повною» = за кількістю в повній базі.")
        for name, base_by, runs in results:
            seen, true = compare_runs(base_by, runs)
            res[name] = {"seen": seen, "true": true}
            txt.append(f"-- {name} (прогонів: {len(runs)})")
            for title, tb in (("за побаченою історією", seen), ("за ПОВНОЮ історією", true)):
                txt.append(f"   {title}:")
                for k in ("0-2", "3-9", "10-29", "30-79", "80+"):
                    if k in tb:
                        v = tb[k]
                        txt.append(f"      {k:<6} n={v['n']:>5}  зсув повна {v['full_bias']:+.3f} → thin {v['thin_bias']:+.3f}  | Brier {v['full_brier']:.4f} → {v['thin_brier']:.4f}")
    out = "\n".join(txt)
    print(out)
    if a.out:
        from .expguard import check_out_path
        check_out_path(a.out)
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(out + "\n")

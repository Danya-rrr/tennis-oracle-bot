"""Контур A: правила рішень і звіт якості (крок 6 плану; §3.9, §3.9a, §3.9b, §4.2a). Обчислення — лише qstats (той самий
код, що в симуляції покриття). Тут — групи A/B, цілі T1/T2, кластери, мінімальні умови, статуси PASS/FAIL/UNDETERMINED,
підсумок з CONDITIONAL, продовження 24/36, проміжна перевірка, виключення A/B, парні порівняння, відтворюваний JSON.

Затверджені параметри (RA9, RA10, RA10-W, RA13, RA14) — константи цього модуля. Метод інтервалу кожного критерію береться з
протоколу (docs/TRACK_A_PROTOCOL.md, SHA якого записано в experiment_start): протокол мусить збігатися з константами
(допуски, мінімуми, рівні, поріг пар з розривом, специфікація T2), інакше звіт не рахується. Поки в протоколі немає пройденої
перевірки покриття (обов'язковий прогін K1′), мінімальну умову «метод пройшов перевірку покриття» не виконано: статус лише
UNDETERMINED, PASS неможливий."""
import datetime, json, math, os, re, sys, time
from collections import Counter, defaultdict

from . import expguard as G
from . import provenance as P
from . import qstats as Q
from .config import HERE

CRITERIA_A = ("T1_bias", "T1_slope", "T2_bias", "T2_slope")
CRITERIA = CRITERIA_A + ("B_bias",)
TOL = {"bias": (-0.03, 0.03), "slope": (0.8, 1.2)}
MIN = {"n": 1000, "clusters_tw": 50, "weeks": 8, "max_cluster_share": 0.05, "max_week_share": 0.25, "irls_fail": 0.01}
LEVELS = {"interim": 0.95, "final12": 0.95, "ext24": 0.975, "ext36": 0.975}
LOOK_WEEKS = {"final12": 12, "ext24": 24, "ext36": 36}
INTERIM_SIGNAL_LEVEL = 0.99
GAP = 0.64
T1_LINE = "16.5"
DECISION_METHODS = ("W_CR1", "W_CR2", "W_CR2_BM", "WP_CR1", "TW_CR1")
EXCL_KEYS = ("RET", "WALKOVER", "NOT_FOUND", "AMBIGUOUS", "TOURNAMENT_MISMATCH", "NOT_SETTLED", "incomplete_score", "in_training",
             "invalid_p", "t2_tie", "irls_fail", "out_of_segment")
K4_FLAGS = ("unique_isolated", "initials_tournament", "tournament_unchecked", "doubtful_date")
PROTOCOL_FILE = os.path.join(HERE, "docs", "TRACK_A_PROTOCOL.md")
APPROVED = {"tolerances": {"bias": [-0.03, 0.03], "slope": [0.8, 1.2]}, "minimums": MIN, "gap_threshold": GAP,
            "levels": {"12": 0.95, "24": 0.975, "36": 0.975}, "t2_slope_model": "with_intercept", "t1_line": 16.5}


class ReportError(Exception):
    pass


# ======================= протокол =======================
def load_protocol(exp, path=None):
    """Протокол: SHA байтів файлу = protocol_sha256 запису experiment_start; параметри — JSON-блок ```json protocol … ```.
    Затверджені параметри мусять збігатися з APPROVED; методи — лише аналітичні з DECISION_METHODS."""
    p = path or PROTOCOL_FILE
    try:
        with open(p, "rb") as f:
            b = f.read()
    except OSError:
        raise ReportError(f"протоколу {os.path.basename(p)} немає")
    sha = P.sha256_bytes(b)
    if sha != exp.get("protocol_sha256"):
        raise ReportError(f"SHA протоколу {sha[:16]}… ≠ записаного в experiment_start {str(exp.get('protocol_sha256'))[:16]}…")
    m = re.search(r"```json protocol\s*\n(.*?)\n```", b.decode("utf-8"), re.S)
    if not m:
        raise ReportError("у протоколі немає блоку ```json protocol```")
    prm = json.loads(m.group(1))
    for k, v in APPROVED.items():
        if json.loads(json.dumps(prm.get(k))) != json.loads(json.dumps(v)):
            raise ReportError(f"протокол: параметр {k} не збігається із затвердженим ({prm.get(k)!r} ≠ {v!r})")
    meth = prm.get("methods") or {}
    for c in CRITERIA:
        if meth.get(c) not in DECISION_METHODS:
            raise ReportError(f"протокол: метод інтервалу для {c} не задано або він не аналітичний ({meth.get(c)!r})")
    return dict(prm, sha256=sha)


# ======================= рядки оцінки =======================
def _tkey(p, week):
    tid = str(p.get("tournament_id") or "").strip()
    if tid:
        return tid
    toks = p.get("tournament_tokens") or []
    return f"∅|{week}|{' '.join(toks)}" if toks else f"∅|{week}|{p['pred_id']}"


def _segment(rp, t0_ts, cutoff_ts):
    """Основний сегмент [T0; перша межа). -> (кінець сегмента ts | None, межі)."""
    bs = sorted(rp["boundaries"], key=lambda b: b["seq"])
    first = next((float(b["ts"]) for b in bs if float(b["ts"]) >= t0_ts), None)
    return first, [{"seq": b["seq"], "cause": b.get("cause"), "ts": _iso(float(b["ts"]))} for b in bs]


def _iso(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(s):
    return datetime.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc).timestamp()


def build_rows(view, rp, look, cutoff_ts, settle_by_ts):
    """-> (rows_A, rows_B, exclusions {A, B}, k4_flags {A, B}, n_pred). Прогноз входить у перегляд, якщо T0 ≤ S < межа і він
    записаний до S. Факти, записані після settle_by_ts (report_not_before), не використовуються (NOT_SETTLED)."""
    exp = view["exp"]
    t0_ts = G.parse_t0(exp["t0"]).timestamp()
    seg_end, _ = _segment(rp, t0_ts, cutoff_ts)
    exc = {"A": Counter(), "B": Counter()}
    flags = {"A": Counter(), "B": Counter()}
    A, B = [], []
    n = 0
    for pid in sorted(view["preds"]):
        p = view["preds"][pid]
        S = p["start_ts"]
        if not (t0_ts <= S < cutoff_ts) or not float(p["_ts"]) < S:
            continue
        n += 1
        m = p["model"]
        gsf = m.get("games_share_fav")
        groups = ("A", "B") if (gsf is not None and gsf >= GAP) else ("A",)

        def ex(k):
            for g in groups:
                exc[g][k] += 1
        if seg_end is not None and S >= seg_end:
            ex("out_of_segment")
            continue
        f = view["facts"].get(pid)
        if f is not None and float(f.get("_ts_rec", 0)) > settle_by_ts:
            f = None
        if f is None:
            st = view["settle"].get(pid)
            ex(st["status"] if st and st.get("_ts_rec", 0) <= settle_by_ts and st["status"] in EXCL_KEYS else "NOT_SETTLED")
            continue
        if f["status"] == "WALKOVER":
            ex("WALKOVER")
            continue
        if f.get("ret"):
            ex("RET")
            continue
        if not f.get("complete") or f.get("total_games") is None:
            ex("incomplete_score")
            continue
        if p.get("in_training"):
            ex("in_training")
            continue
        if m.get("invalid_p"):
            ex("invalid_p")
            continue
        for g in groups:
            for fl in f.get("flags") or []:
                if fl in K4_FLAGS:
                    flags[g][fl] += 1
            if f.get("rule") in K4_FLAGS:
                flags[g][f["rule"]] += 1
        week = G.week_index(exp["t0"], S)
        pu = m["p_under"][T1_LINE]
        row = {"pred_id": pid, "wk": week, "tid": _tkey(p, week), "pl": (p["p1"], p["p2"]), "p1": pu,
               "y1": 1 if f["total_games"] < 16.5 else 0, "t2_fav": m.get("t2_fav"), "p2": m.get("t2_p"),
               "y2": None if m.get("t2_fav") is None else (1 if f["winner_side"] == m["t2_fav"] else 0),
               "shadow": p.get("shadow") or {}, "elo_p1": (m.get("elo") or {}).get("p1_win"), "winner_side": f["winner_side"],
               "total": f["total_games"]}
        if row["t2_fav"] is None:
            for g in groups:
                exc[g]["t2_tie"] += 1
        A.append(row)
        if "B" in groups:
            B.append(row)
    return A, B, exc, flags, n


# ======================= критерії =======================
def minimums(rows):
    n = len(rows)
    if n == 0:
        return False, {"n": 0, "clusters_tw": 0, "weeks": 0, "max_cluster_share": None, "max_week_share": None}
    tw, wk = Counter(), Counter()
    for r in rows:
        tw[(r["wk"], r["tid"])] += 1
        wk[r["wk"]] += 1
    m = {"n": n, "clusters_tw": len(tw), "weeks": len(wk), "max_cluster_share": max(tw.values()) / n,
         "max_week_share": max(wk.values()) / n}
    ok = (n >= MIN["n"] and m["clusters_tw"] >= MIN["clusters_tw"] and m["weeks"] >= MIN["weeks"]
          and m["max_cluster_share"] <= MIN["max_cluster_share"] and m["max_week_share"] <= MIN["max_week_share"])
    return ok, m


def _fit(crit, rows):
    """-> (fit, rows_used, c, kind). T2 — лише рядки з t2_fav (нічиї виключено лічильником t2_tie); нахил — з вільним членом (RA13)."""
    if crit in ("T1_bias", "B_bias"):
        return Q.fit_mean([r["p1"] - r["y1"] for r in rows]), rows, [1], "bias"
    if crit == "T1_slope":
        return Q.fit_logistic([r["p1"] for r in rows], [r["y1"] for r in rows], intercept=True), rows, [0, 1], "slope"
    rr = [r for r in rows if r["t2_fav"] is not None]
    if crit == "T2_bias":
        return Q.fit_mean([r["p2"] - r["y2"] for r in rr]), rr, [1], "bias"
    return Q.fit_logistic([r["p2"] for r in rr], [r["y2"] for r in rr], intercept=True), rr, [0, 1], "slope"


def criterion(crit, rows, method, level, coverage_ok, minimums_override=None):
    fit, rr, c, kind = _fit(crit, rows)
    ok_min, mins = minimums(rr) if minimums_override is None else minimums_override(rr)
    mins = dict(mins, irls_fail_share=0.0 if fit.ok else 1.0, coverage_check="passed" if coverage_ok else "missing")
    out = {"status": "UNDETERMINED", "est": None, "se": None, "df": None, "ci": None, "method": method, "level": level,
           "minimums": mins, "reason": None}
    if not fit.ok:
        out["reason"] = f"оцінка не зійшлась: {fit.reason}"
        return out, fit
    est = sum(a * b for a, b in zip(c, fit.beta))
    lo, hi, info = Q.interval(fit, c, level, method, weeks=[r["wk"] for r in rr] if method != "TW_CR1" else [(r["wk"], r["tid"]) for r in rr],
                              players=[r["pl"] for r in rr])
    out.update(est=est, se=info.get("se"), df=info.get("df"), ci=[lo, hi], G=info.get("G"))
    if kind == "slope":
        out["consistent"] = bool(lo == lo and lo <= 1.0 <= hi)
    full_ok = ok_min and coverage_ok
    out["status"] = Q.decide(lo, hi, *TOL[kind], minimums_ok=full_ok)
    if not ok_min:
        out["reason"] = "недостатня вибірка"
    elif not coverage_ok:
        out["reason"] = "метод не пройшов обов'язкової перевірки покриття (протокол)"
    return out, fit


def status_A(sts):
    if "FAIL" in sts:
        return "FAIL"
    return "PASS" if all(s == "PASS" for s in sts) else "UNDETERMINED"


def final_status(a, b):
    if a == "FAIL" or b == "FAIL":
        return "FAIL"
    if a == "PASS":
        return "PASS" if b == "PASS" else "CONDITIONAL"
    return "UNDETERMINED"


# ======================= описові порівняння =======================
def _brier(p, y):
    return sum((a - b) ** 2 for a, b in zip(p, y)) / len(p) if p else None


def _ll(p, y):
    if not p:
        return None
    return -sum(math.log(min(max(a if b else 1 - a, 1e-15), 1.0)) for a, b in zip(p, y)) / len(p)


def paired(rows, closes):
    """Парні порівняння без порогу «перемоги» (§3.9): основна проти M0, Elo (T2), сталої частоти, Pinnacle (якщо є закриття)."""
    out = {}
    t1 = [r for r in rows if (r["shadow"].get("status") == "ok" and not r["shadow"].get("invalid_p"))]
    if t1:
        y = [r["y1"] for r in t1]
        pm, ps = [r["p1"] for r in t1], [r["shadow"]["p_under"][T1_LINE] for r in t1]
        base = sum(y) / len(y)
        out["T1"] = {"n": len(t1), "brier_main": _brier(pm, y), "brier_m0": _brier(ps, y), "brier_const": _brier([base] * len(y), y),
                     "logloss_main": _ll(pm, y), "logloss_m0": _ll(ps, y)}
    t2 = [r for r in rows if r["t2_fav"] is not None and r["shadow"].get("status") == "ok" and r["shadow"].get("t2_fav") is not None]
    if t2:
        # орієнтація не має значення для Brier/log loss: порівнюємо імовірність перемоги p1
        y = [1 if r["winner_side"] == "p1" else 0 for r in t2]
        pm = [r["p2"] if r["t2_fav"] == "p1" else 1 - r["p2"] for r in t2]
        ps = [r["shadow"]["p1_win"] for r in t2]
        pe = [r["elo_p1"] for r in t2 if r["elo_p1"] is not None]
        out["T2"] = {"n": len(t2), "brier_main": _brier(pm, y), "brier_m0": _brier(ps, y), "logloss_main": _ll(pm, y), "logloss_m0": _ll(ps, y),
                     "brier_elo": _brier(pe, [yy for yy, r in zip(y, t2) if r["elo_p1"] is not None]) if len(pe) == len(t2) else None}
    pin = [(r, closes[r["pred_id"]]) for r in rows if r["pred_id"] in closes and (closes[r["pred_id"]].get("winner") or {}).get("fair_p1") is not None]
    if pin:
        y = [1 if r["winner_side"] == "p1" else 0 for r, _ in pin]
        pm = [r["p2"] if r["t2_fav"] == "p1" else (1 - r["p2"] if r["t2_fav"] == "p2" else None) for r, _ in pin]
        keep = [i for i, x in enumerate(pm) if x is not None]
        out["pinnacle_T2"] = {"n": len(keep), "brier_main": _brier([pm[i] for i in keep], [y[i] for i in keep]),
                              "brier_pinnacle": _brier([c["winner"]["fair_p1"] for (_, c) in [pin[i] for i in keep]], [y[i] for i in keep])}
    return out


# ======================= звіт =======================
def _view_with_rec_ts():
    from .tracka import journal_view
    recs, err = G.read_journal()
    if err:
        raise ReportError(err)
    v = journal_view(recs)
    ts_by_seq = {r["seq"]: float(r["ts"]) for r in recs}
    for f in v["facts"].values():
        f["_ts_rec"] = ts_by_seq.get(f["_seq"], 0.0)
    for s in v["settle"].values():
        s["_ts_rec"] = ts_by_seq.get(s["_seq"], 0.0)
    return v, recs


def compute(look, now=None, protocol_path=None, anchors=None, view=None, recs=None, rp=None):
    """Чистий розрахунок звіту за журналом (без запису). -> dict §4.2a (generated_at окремо)."""
    if look not in LEVELS:
        raise ReportError(f"look: {', '.join(LEVELS)}")
    if view is None:
        view, recs = _view_with_rec_ts()
    if view["exp"] is None:
        raise ReportError("у журналі немає експерименту")
    rp = rp or G.replay(recs)
    exp = view["exp"]
    prm = load_protocol(exp, protocol_path)
    cov = prm.get("coverage_check") or {}
    coverage_ok = cov.get("passed") is True and all(cov.get(k) for k in ("tool_sha256", "qstats_sha256", "hist_sha256", "result_sha256"))
    cal = G.calendar(exp["t0"])
    t0_ts = G.parse_t0(exp["t0"]).timestamp()
    now = time.time() if now is None else now
    if look == "interim":
        cutoff = min(now, t0_ts + 7 * 12 * 86400)
        settle_by = now
        rnb = None
    else:
        L = str(LOOK_WEEKS[look])
        cutoff = _parse_iso(cal["looks"][L]["cutoff"])
        rnb = cal["looks"][L]["report_not_before"]
        settle_by = _parse_iso(rnb)
        if now < settle_by:
            raise ReportError(f"звіт перегляду {look} — не раніше {rnb} (межа + {G.GRACE_DAYS} діб, §3.9a)")
    level = LEVELS[look]
    A, B, exc, flags, n_pred = build_rows(view, rp, look, cutoff, settle_by)
    seg_end, bounds = _segment(rp, t0_ts, cutoff)
    seg_short = look == "final12" and seg_end is not None and seg_end < cutoff
    crit_out = {}
    for c in CRITERIA_A:
        res, fit = criterion(c, A, prm["methods"][c], level, coverage_ok)
        if not fit.ok and c.endswith("slope"):
            exc["A"]["irls_fail"] += 1
        crit_out[c] = res
    bres, _ = criterion("B_bias", B, prm["methods"]["B_bias"], level, coverage_ok)
    rep = {"schema": 2, "protocol_sha256": prm["sha256"], "exp_id": exp.get("exp_id"), "look": look, "level": level,
           "calendar": {"t0": exp["t0"], "cutoff": _iso(cutoff), "report_not_before": rnb, "tz": "UTC"},
           "segment": {"index": 1, "start": exp["t0"], "end": _iso(seg_end) if seg_end else None, "boundaries": bounds}}
    rep["inputs"] = _inputs(view, recs, rp, prm, anchors)
    rep["method"] = {"interval": dict(prm["methods"]), "clusters": {"week": "k = ⌊(S−T0)/7⌋+1", "player": "діадично за обома гравчинями",
                                                                  "tournament_week": "(k, tournament_id | ∅-правило §3.9a)"},
                     "cluster_order": "сортування ключів (repr)", "row_order": "за pred_id",
                     "irls": {"start": [0, 1], "max_iter": 50, "tol": 1e-8, "clip": list(Q.P_CLIP)},
                     "t2": {"rule": "t2_orient(p1_win)", "tie_eps": Q.T2_TIE_EPS, "slope_model": "with_intercept"},
                     "gap_threshold": GAP, "minimums": MIN, "bootstrap": None}
    rep["exclusions"] = {"A": {k: exc["A"].get(k, 0) for k in EXCL_KEYS}, "B": {k: exc["B"].get(k, 0) for k in EXCL_KEYS},
                         "k4_flags": {"A": {k: flags["A"].get(k, 0) for k in K4_FLAGS}, "B": {k: flags["B"].get(k, 0) for k in K4_FLAGS}},
                         "n_predictions_in_look": n_pred, "n_A": len(A), "n_B": len(B)}
    if look == "interim":
        sig = {}
        for c in CRITERIA_A + ("B_bias",):
            rows = B if c == "B_bias" else A
            res, _ = criterion(c, rows, prm["methods"][c], INTERIM_SIGNAL_LEVEL, True,
                               minimums_override=lambda rr: _min_except_weeks(rr))
            lo, hi = (res["ci"] or [float("nan")] * 2)
            kind = "bias" if c.endswith("bias") else "slope"
            sig[c] = bool(res["minimums"].get("_ok_except_weeks") and lo == lo and (hi < TOL[kind][0] or lo > TOL[kind][1]))
        for c in crit_out:
            crit_out[c]["status"] = None
        bres["status"] = None
        rep["A"] = {"status": None, "criteria": crit_out}
        rep["B"] = {"status": None, "criteria": {"T1_bias_gap": bres}}
        rep["final"] = None
        rep["failure_signal"] = sig
    else:
        a_now = status_A([crit_out[c]["status"] for c in CRITERIA_A])
        a_carried = None
        if look in ("ext24", "ext36"):
            a12 = compute("final12", now=now, protocol_path=protocol_path, anchors=anchors, view=view, recs=recs, rp=rp)
            a_carried = "final12"
            a_stat = "FAIL" if a_now == "FAIL" else a12["A"]["status"]
            if a12["final"] != "CONDITIONAL":
                raise ReportError(f"продовження застосовується лише після підсумку CONDITIONAL за 12 тижнів (зараз {a12['final']})")
        else:
            a_stat = a_now
        b_stat = bres["status"]
        if seg_short:
            a_stat = b_stat = "UNDETERMINED"
            for c in crit_out:
                crit_out[c].update(status="UNDETERMINED", reason="сегмент коротший за 12 тижнів")
            bres.update(status="UNDETERMINED", reason="сегмент коротший за 12 тижнів")
        fin = final_status(a_stat, b_stat)
        rep["A"] = {"status": a_stat, "status_on_look_data": a_now, "criteria": crit_out}
        rep["B"] = {"status": b_stat, "criteria": {"T1_bias_gap": bres}}
        rep["final"] = fin
        rep["a_carried_from"] = a_carried
    rep["descriptive"] = {"envelope_r4": {"name": "оболонка (об'єднання) інтервалів ревізії 4, довідково", "values": _envelope(A, B, level)},
                          "paired": paired(A, view.get("closes") or {}), "t2_slope_without_intercept": None}
    return rep


def _min_except_weeks(rows):
    ok, m = minimums(rows)
    ok2 = bool(m.get("n", 0) >= MIN["n"] and m.get("clusters_tw", 0) >= MIN["clusters_tw"]
               and (m.get("max_cluster_share") or 1) <= MIN["max_cluster_share"] and (m.get("max_week_share") or 1) <= MIN["max_week_share"])
    m["_ok_except_weeks"] = ok2
    return ok2, m


def _envelope(A, B, level):
    """Довідкова колонка L1: [min; max] з TW_CR1 і W_CR1 (оболонка ревізії 4). У рішенні не бере участі."""
    out = {}
    for c in CRITERIA:
        rows = B if c == "B_bias" else A
        fit, rr, cv, _ = _fit(c, rows)
        if not fit.ok or len(rr) < 2:
            out[c] = None
            continue
        lo1, hi1, _ = Q.interval(fit, cv, level, "W_CR1", weeks=[r["wk"] for r in rr])
        lo2, hi2, _ = Q.interval(fit, cv, level, "TW_CR1", weeks=[(r["wk"], r["tid"]) for r in rr])
        out[c] = [min(lo1, lo2), max(hi1, hi2)] if lo1 == lo1 and lo2 == lo2 else None
    return out


def _inputs(view, recs, rp, prm, anchors):
    preds = sorted((pid, p["_hash"]) for pid, p in view["preds"].items())
    facts = sorted((pid, f["_hash"]) for pid, f in view["facts"].items())
    man = P.data_manifest(identity=True)
    cm = P.code_manifest()
    rt = P.runtime_info()
    models = sorted({(p["inputs"]["model_label"], p["inputs"]["model_sha256"], p["inputs"].get("dq_sha256"), p["inputs"]["model_registered_at"])
                     for p in view["preds"].values()})
    shadow = sorted({(p["inputs"].get("shadow_label"), p["inputs"].get("shadow_model_sha256")) for p in view["preds"].values()})
    permits = [{"permit_id": pid, "action": d.get("action"), "boundary": any(b.get("permit_id") == pid for b in rp["boundaries"])}
               for pid, d in sorted(rp["permits"].items()) if pid in rp["used"]]
    anc = None
    if anchors is not None:
        from . import anchor
        ok, txt = anchor.check("b5a", G.JOURNAL, extra_files=[anchors])
        anc = {"ok": ok, "file": os.path.basename(anchors), "report": txt}
    return {"journal": {"records": len(recs), "head_hash": recs[-1]["hash"] if recs else None, "anchors_checked": anc is not None and anc["ok"],
                        "anchors": anc},
            "predictions_sha256": P.canonical_sha(preds), "facts_sha256": P.canonical_sha(facts),
            "n_predictions": len(preds), "n_facts": len(facts),
            "data_manifest": {"sha256": man["sha256"], "files": {k: {"sha256": v["sha256"], "size": v["size"]} for k, v in man["files"].items()}},
            "identity_log": man["identity_log"], "aliases_sha256": P.file_fp(os.path.join(HERE, "aliases.csv"))["sha256"],
            "code_manifest": {"sha256": cm["sha256"], "files": {k: cm["files"][k] for k in ("itfbot/qstats.py", "itfbot/quality.py") if k in cm["files"]}},
            "runtime": {"python": rt["python"], "implementation": rt["implementation"], "platform": rt["platform"], "libc": rt["libc"],
                        "hashseed": rt["hashseed"], "dependencies": "stdlib only"},
            "models": {"main_versions": [{"label": a, "model_sha256": b, "dq_sha256": c, "registered_at": d} for a, b, c, d in models],
                       "shadow": [{"label": a, "model_sha256": b} for a, b in shadow], "freeze": {"status": G.freeze_state()["status"]}},
            "permits_used": permits, "coverage_check": prm.get("coverage_check")}


def dumps(rep):
    """Детермінований JSON: ключі відсортовано, repr(float) (найкоротше точне подання), без NaN-літералів."""
    def clean(x):
        if isinstance(x, float) and x != x:
            return None
        if isinstance(x, dict):
            return {str(k): clean(v) for k, v in x.items()}
        if isinstance(x, (list, tuple)):
            return [clean(v) for v in x]
        return x
    return json.dumps(clean(rep), sort_keys=True, ensure_ascii=False, indent=1, allow_nan=False)


def report(look, now=None, out_path=None, protocol_path=None, anchors=None):
    """qa-report: стан ACTIVE і входи = визнаний відбиток (H2); фінальний перегляд — лише із зовнішніми якорями (§4.2a)."""
    with G.locked():
        st = G._require(("ACTIVE",), "qa-report")
        G._check_inputs(st["replay"], "qa-report")
        if look != "interim" and not anchors:
            raise ReportError("звіт перегляду вимагає --anchors ФАЙЛ (зовнішні якорі журналу b5a, §4.2a)")
        rep = compute(look, now=now, protocol_path=protocol_path, anchors=anchors)
        if anchors and not rep["inputs"]["journal"]["anchors_checked"]:
            raise ReportError("ledger-verify b5a проти зовнішніх якорів не пройдено: " + rep["inputs"]["journal"]["anchors"]["report"][:300])
    rep["generated_at"] = _iso(time.time() if now is None else now)
    txt = dumps(rep)
    if out_path:
        G.check_out_path(out_path, "--out")
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(txt)
    return rep, txt


def verify_report(path, now=None, protocol_path=None, anchors=None):
    """qa-report --verify ФАЙЛ: SHA входів звіту мусять збігатися з поточними (інакше відмова до розрахунку); потім перерахунок
    і побайтне порівняння JSON без generated_at."""
    with open(path, encoding="utf-8") as f:
        old = json.load(f)
    view, recs = _view_with_rec_ts()
    preds = sorted((pid, p["_hash"]) for pid, p in view["preds"].items())
    facts = sorted((pid, f["_hash"]) for pid, f in view["facts"].items())
    for k, cur in (("predictions_sha256", P.canonical_sha(preds)), ("facts_sha256", P.canonical_sha(facts))):
        if old["inputs"][k] != cur:
            raise ReportError(f"--verify: {k} журналу змінився після звіту; перерахунок не виконується")
    if old["protocol_sha256"] != view["exp"].get("protocol_sha256"):
        raise ReportError("--verify: протокол інший")
    if old["inputs"]["data_manifest"]["sha256"] != P.data_manifest(identity=True)["sha256"]:
        raise ReportError("--verify: маніфест data/ інший, ніж у звіті; перерахунок не виконується")
    if old["inputs"]["code_manifest"]["sha256"] != P.code_manifest()["sha256"]:
        raise ReportError("--verify: маніфест коду інший, ніж у звіті; перерахунок не виконується")
    new = compute(old["look"], now=now if now is not None else _parse_iso(old["generated_at"]), protocol_path=protocol_path,
                  anchors=anchors, view=view, recs=recs)
    a = dict(old)
    a.pop("generated_at", None)
    same = dumps(a) == dumps(new)
    return same, new


# ======================= команда =======================
def qa_report_cmd(a):
    from .model import ModelIntegrityError
    try:
        if a.verify:
            same, _ = verify_report(a.verify, anchors=a.anchors)
            print("qa-report --verify: " + ("ЗБІГАЄТЬСЯ побайтно (крім generated_at)" if same else "РОЗБІЖНІСТЬ"))
            if not same:
                raise SystemExit(1)
            return 0
        rep, txt = report(a.look, out_path=a.out, anchors=a.anchors)
    except (ReportError, P.DataChanged, ModelIntegrityError) as e:
        print(f"ВІДМОВА: {e}", file=sys.stderr)
        raise SystemExit(2)
    print(f"qa-report {rep['look']} (рівень {rep['level']}): підсумок {rep['final']}; A {rep['A']['status']}, B {rep['B']['status']}")
    for c, r in rep["A"]["criteria"].items():
        ci = r["ci"] or [float("nan")] * 2
        print(f"  {c:9} {str(r['status']):12} оцінка {r['est']!s:>22}  інтервал [{ci[0]}, {ci[1]}]  метод {r['method']}"
              + (f"  ({r['reason']})" if r.get("reason") else ""))
    b = rep["B"]["criteria"]["T1_bias_gap"]
    print(f"  B_bias    {str(b['status']):12} оцінка {b['est']!s:>22}  " + (f"({b['reason']})" if b.get("reason") else ""))
    print("  виключення A: " + ", ".join(f"{k} {v}" for k, v in rep["exclusions"]["A"].items() if v))
    print("  виключення B: " + ", ".join(f"{k} {v}" for k, v in rep["exclusions"]["B"].items() if v))
    if not a.out:
        print(txt)
    return 0

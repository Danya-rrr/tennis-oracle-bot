"""Контур A: qa-offline — офлайн-порівняння ретроспективної версії (M1cut) з M0 без витоку (крок 8 плану; §3.3, §3.8).

1. Моделі — лише з реєстру: info_horizon < --from, until ≤ --from, правило розпізнавача (§3.3) виконано під час збірки.
2. Рядки оцінки — турнір цілком, якщо E(турнір) ∈ [--from; --to] (класи §3.3); дограні матчі (без RET, W/O).
   Турніри з E < --from і L ≥ until (будь-якої з моделей) — буферна зона: рахуються, не оцінюються.
   Основний набір — рівні ITF (числовий рівень або _fs_ з назвою W\\d+); решта — окремо.
3. День прогнозу — E рядка.
4. Імена — точно як у рядку, пошук лише точний за ctx["low"]; aliases.csv і identity_log.jsonl не читаються.
5. Спільна вибірка C (розпізнано обома моделями, валідні p для T1 і T2); її ключі й common_sha256 фіксуються ДО читання
   результатів. Покриття — окремий розділ; парні метрики — лише на C. Застереження: C зміщена до гравчинь з історією.
6. Порядок імпорту: кожен файл даних — у маніфесті B3 або з записом imports_log.jsonl; backfill періоду — раніше за щоденні
   імпорти того самого періоду. Інакше відмова.
Записує лише вихідний JSON (--out). Пороги «переходу» M0 -> M1 у чинному плані не визначені: метрики описові."""
import datetime, json, os, re, sys, time
from collections import Counter, defaultdict

from . import expguard as G
from . import modelreg as R
from . import provenance as P
from . import qstats as Q
from .k4 import CLASS_WINDOW  # noqa: F401  (класи — у k4; E/L — у k4match)

OPTIMISTIC_NOTE = ("M1cut = усі результати, що за класом L гарантовано визначились до until, незалежно від часу імпорту; "
                   "як база порівняння вона оптимістична (§3.3)")


class OfflineError(Exception):
    pass


def _d(s):
    return datetime.date.fromisoformat(str(s)[:10])


def check_models(labels, d_from):
    out = []
    for lb in labels:
        v = R.find(lb)
        if v is None:
            raise OfflineError(f"моделі {lb} немає в реєстрі")
        ih = str(v.get("info_horizon") or "")[:10]
        if not ih or not ih < d_from:
            raise OfflineError(f"{lb}: info_horizon {ih or '?'} не раніше --from {d_from}")
        if v.get("until") and not v["until"] <= d_from:
            raise OfflineError(f"{lb}: until {v['until']} пізніше за --from {d_from}")
        if v["kind"] == "retro" and not (v.get("resolver_check") or {}).get("files") is not None:
            raise OfflineError(f"{lb}: немає перевірки розпізнавача (§3.3)")
        out.append(v)
    return out


def check_import_order(manifest):
    """Кожен файл — у B3 або з записом imports_log.jsonl (sha збігається); backfill — раніше за щоденні імпорти того самого періоду."""
    b3 = R.b3_manifest() or {}
    recs, err = G.read_journal(G.IMPORTS_LOG)
    if err:
        raise OfflineError("imports_log.jsonl: " + err)
    last = {}
    for r in recs or []:
        d = r.get("data") or {}
        last[d.get("file")] = dict(d, ts=r["ts"])
    bad, info = [], {"files": len(manifest["files"]), "b3": 0, "logged": 0}
    for name, f in sorted(manifest["files"].items()):
        if b3.get(name) == f["sha256"]:
            info["b3"] += 1
        elif name in last and last[name].get("sha256") == f["sha256"]:
            info["logged"] += 1
        else:
            bad.append(name)
    if bad:
        raise OfflineError("порядок імпорту не підтверджено (файл без запису в imports_log.jsonl і поза B3): " + ", ".join(bad[:10]))
    allr = [dict(r.get("data") or {}, ts=r["ts"]) for r in recs or []]
    bf = [x for x in allr if x.get("cmd") == "backfill"]                      # консервативно: будь-який щоденний імпорт раніше за backfill
    daily = [x for x in allr if x.get("cmd") in ("auto", "fill", "import-flashscore", "auto-cp")]
    for b in bf:
        late = [x for x in daily if x["ts"] < b["ts"]]
        if late:
            raise OfflineError(f"щоденні імпорти ({late[0]['file']}) записано раніше за backfill {b['file']}: склад рядків залежить від порядку (§10)")
    info["backfill_first"] = True
    return info


def _is_itf(r):
    lv = (r.get("lvl") or "").strip()
    return lv[:1].isdigit() or (r["src_kind"] == "fs" and bool(re.match(r"^W\d+", r.get("tourney") or "")))


def eval_rows(d_from, d_to, untils, data_dir=None):
    """Рядки оцінки й буфер за класами E/L (§3.3). Без реєстру ідентичностей (identity=False). -> (rows, buffer_count, manifest)."""
    from . import k4match as K
    rows, man, _ = K.read_rows(data_dir=data_dir, identity=False)
    f, t = _d(d_from).toordinal(), _d(d_to).toordinal()
    u_min = min([_d(u).toordinal() for u in untils if u] or [f])
    groups = defaultdict(list)
    for r in rows:
        if not r["date_ok"]:
            continue
        key = ("fs", r["src"], r["line"]) if r["src_kind"] == "fs" or not r["tid"] else ("t", r["tid"])
        groups[key].append(r)
    out, buffer = [], 0
    for key, rs in sorted(groups.items(), key=lambda x: repr(x[0])):
        E = min(K.row_E(r["cls"], r["date"], r["lvl"]) for r in rs)
        L = max(K.row_L(r["cls"], r["date"]) for r in rs)
        if f <= E <= t:                       # усі рядки вікна: відбір дограних — ПІСЛЯ фіксації C (C не залежить від результатів)
            for r in rs:
                out.append(dict(r, E=K.row_E(r["cls"], r["date"], r["lvl"]), itf=_is_itf(r)))
        elif E < f and L >= u_min:
            buffer += len(rs)
    return out, buffer, man


def run(labels, d_from, d_to, out_path=None, data_dir=None):
    from .core.match import _core_index, core_ctx
    from .tracka import model_eval
    vs = check_models(labels, d_from)
    man = P.data_manifest(data_dir)
    order = check_import_order(man)
    ctxs = {}
    for v in vs:
        lv = R.load_verified(v["label"])
        c = core_ctx(lv["model_path"], lv["dq_path"], {"model_sha256": v["model_sha256"], "dq_sha256": v["dq_sha256"]})
        _core_index(c)
        ctxs[v["label"]] = c
    rows, buffer, man_k4 = eval_rows(d_from, d_to, [v.get("until") for v in vs], data_dir)
    # 5. розпізнавання — ДО читання результатів: лише імена й дні
    rec = {}
    keys = []
    for r in rows:
        k = f"{r['src']}#{r['line']}"
        keys.append(k)
        rec[k] = {}
        for lb, c in ctxs.items():
            a, b = c["low"].get(r["w"].lower()), c["low"].get(r["l"].lower())
            if not a or not b or a == b:
                rec[k][lb] = None
                continue
            ts = datetime.datetime(*datetime.date.fromordinal(r["E"]).timetuple()[:3], 12, tzinfo=datetime.timezone.utc).timestamp()
            ev = model_eval(c, a, b, ts)
            rec[k][lb] = ev if not ev["invalid_p"] and ev["t2_fav"] is not None else None
    common = sorted(k for k in keys if all(rec[k][lb] is not None for lb in ctxs))
    common_sha = P.canonical_sha(common)
    # результати читаються лише тепер
    by = {f"{r['src']}#{r['line']}": r for r in rows}
    cov = defaultdict(Counter)
    for k in keys:
        r = by[k]
        g = "both" if all(rec[k][lb] for lb in ctxs) else "none" if not any(rec[k][lb] for lb in ctxs) else \
            "only_" + next(lb for lb in ctxs if rec[k][lb])
        month = str(r["date"])[:6]
        cov["by_month"][f"{month}|{g}"] += 1
        cov["by_level"][f"{'ITF' if r['itf'] else 'other'}|{g}"] += 1
        cov["by_round"][f"{'Q' if (r['rd'] or '').startswith('Q') else 'MAIN'}|{g}"] += 1
        cov["total"][g] += 1
    done = [k for k in common if not by[k]["wo"] and not by[k]["ret"] and by[k]["total"] is not None]
    excluded_C = {"RET": sum(1 for k in common if by[k]["ret"]), "WALKOVER": sum(1 for k in common if by[k]["wo"]),
                  "incomplete_score": sum(1 for k in common if not by[k]["wo"] and not by[k]["ret"] and by[k]["total"] is None)}
    metrics = {}
    for lb in ctxs:
        p1 = [rec[k][lb]["p_under"]["16.5"] for k in done]
        y1 = [1 if by[k]["total"] < 16.5 else 0 for k in done]
        p2 = [rec[k][lb]["t2_p"] for k in done]
        y2 = [1 if rec[k][lb]["t2_fav"] == "p1" else 0 for k in done]            # p1 рядка = переможниця
        m = {"n": len(done)}
        if done:
            m.update(brier_T1=sum((a - b) ** 2 for a, b in zip(p1, y1)) / len(done), brier_T2=sum((a - b) ** 2 for a, b in zip(p2, y2)) / len(done),
                     bias_T1=Q.fit_mean([a - b for a, b in zip(p1, y1)]).beta[0], bias_T2=Q.fit_mean([a - b for a, b in zip(p2, y2)]).beta[0])
            f1, f2 = Q.fit_logistic(p1, y1), Q.fit_logistic(p2, y2)
            m.update(slope_T1=f1.beta[1] if f1.ok else None, slope_T2=f2.beta[1] if f2.ok else None)
        metrics[lb] = m
    rep = {"models": [{"label": v["label"], "model_sha256": v["model_sha256"], "dq_sha256": v["dq_sha256"], "until": v.get("until"),
                       "info_horizon": v.get("info_horizon")} for v in vs],
           "from": d_from, "to": d_to, "data_manifest_sha256": man["sha256"], "import_order": order,
           "aliases_sha256": P.file_fp(os.path.join(os.path.dirname(G.JOURNAL), "aliases.csv"))["sha256"],
           "identity_log_sha256": P.ledger_fp(P.identity_log_path())["sha256"],
           "rows": {"evaluated": len(rows), "buffer": buffer, "itf": sum(1 for r in rows if r["itf"])},
           "common_sha256": common_sha, "common_n": len(common), "common_completed": len(done), "excluded_in_C": excluded_C,
           "coverage": {k: dict(v) for k, v in cov.items()},
           "paired_metrics_on_C": metrics, "note": OPTIMISTIC_NOTE,
           "caveat": "C зміщена до гравчинь з історією в обох моделях; пороги переходу в чинному плані не визначені — метрики описові"}
    txt = json.dumps(rep, sort_keys=True, ensure_ascii=False, indent=1)
    if out_path:
        G.check_out_path(out_path, "--out")
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(txt)
    return rep


def qa_offline_cmd(a):
    from .model import ModelIntegrityError
    try:
        rep = run([x.strip() for x in a.models.split(",") if x.strip()], getattr(a, "from"), a.to, a.out)
    except (OfflineError, R.RegistryError, ModelIntegrityError, P.DataChanged) as e:
        print(f"ВІДМОВА: {e}", file=sys.stderr)
        raise SystemExit(2)
    print(f"qa-offline {a.models} {getattr(a, 'from')}..{a.to}: рядків {rep['rows']['evaluated']}, буфер {rep['rows']['buffer']}, "
          f"спільна вибірка C {rep['common_n']} (sha {rep['common_sha256'][:12]}…)")
    for lb, m in rep["paired_metrics_on_C"].items():
        print(f"  {lb}: " + ", ".join(f"{k} {v:.4f}" if isinstance(v, float) else f"{k} {v}" for k, v in sorted(m.items())))
    print("  " + rep["note"])
    return 0

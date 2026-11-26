"""Контур A (якість імовірностей): збирання прогнозів, розрахунок фактів, перевірка журналу (крок 5 плану; §3.4, §3.7, §3.8,
§3.9a, §3.9b, §4.2, §4.3). Звіт — quality.py (крок 6), закриття Pinnacle — qa-close (крок 7), офлайн-порівняння — крок 8.

Журнал — той самий b5a_log.jsonl, що й стан експерименту (expguard): усі записи лише дописуються під tracka.lock.
  prediction    — прогноз основної моделі (лише з реєстру, L3) і тіні M0, schema 2;
  collect_run   — підсумок запуску (лічильники, виключені за розпізнаванням імен, сира відповідь розкладу);
  fact          — остаточний результат K4 (FACT або WALKOVER) з match_basis; не перезаписується;
  settle_status — незавершений результат K4 (NOT_FOUND / AMBIGUOUS / TOURNAMENT_MISMATCH) — лише при зміні статусу;
  fact_changed  — повторна звірка дала інший результат для вже зафіксованого факту (факт не змінюється; межа сегмента).
Платні запити: лише розклад /v4/fixtures через наявний облік квоти OddsPapi; /v4/odds не викликається."""
import datetime, json, os, sys, time
from collections import Counter

from . import b5
from . import expguard as G
from . import modelreg as R
from . import provenance as P
from . import qstats as Q
from .config import CORE_LINES, DEFAULT_TAX, HERE
from .core.match import _core_index, core_ctx, core_match
from .core.state import NoCore
from .util import norm_name

RAW_DIR = os.path.join(HERE, "b5a_raw")
SCHEMA = 2
DIST_SUM_TOL = 1e-9
DIST_LINE_TOL = 1e-12
SETTLE_AFTER_S = b5.SETTLE_AFTER_S          # результат шукаємо не раніше ніж через 3 год після планового старту (як B5)
TERMINAL = ("FACT", "WALKOVER")


def _iso(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _save_raw(run_id, name, obj):
    d = os.path.join(RAW_DIR, run_id)
    os.makedirs(d, exist_ok=True)
    txt = json.dumps(obj, ensure_ascii=False, sort_keys=True)
    p = os.path.join(d, name + ".json")
    with open(p, "w", encoding="utf-8") as f:
        f.write(txt)
    return os.path.relpath(p, HERE).replace("\\", "/"), P.sha256_bytes(txt.encode("utf-8"))


# ======================= читання журналу контуру A =======================
def journal_view(recs=None):
    """-> {exp, preds {pred_id: дані + _seq/_ts/_hash}, by_key, facts {pred_id: дані}, settle {pred_id: останній статус},
    changes [fact_changed], runs}. Лише записи поточного експерименту (після останнього experiment_start)."""
    if recs is None:
        recs, err = G.read_journal()
        if err:
            raise G.ExperimentGuard(err)
    v = {"exp": None, "preds": {}, "by_key": {}, "facts": {}, "settle": {}, "changes": [], "runs": [], "closes": {}, "recs": recs or []}
    for r in recs or []:
        t, d = r.get("type"), r.get("data") or {}
        if t == "experiment_start":
            v.update(exp=dict(d, seq=r["seq"]), preds={}, by_key={}, facts={}, settle={}, changes=[], runs=[], closes={})
            continue
        if v["exp"] is None:
            continue
        if t == "prediction":
            v["preds"][d["pred_id"]] = dict(d, _seq=r["seq"], _ts=r["ts"], _hash=r["hash"])
            v["by_key"][d["match_key"]] = d["pred_id"]
        elif t == "fact":
            v["facts"].setdefault(d["pred_id"], dict(d, _seq=r["seq"], _hash=r["hash"]))
        elif t == "settle_status":
            v["settle"][d["pred_id"]] = dict(d, _seq=r["seq"])
        elif t == "fact_changed":
            v["changes"].append(dict(d, _seq=r["seq"]))
        elif t == "collect_run":
            v["runs"].append(dict(d, _seq=r["seq"]))
        elif t == "close_ref":
            v["closes"][d["pred_id"]] = dict(d, _seq=r["seq"], _hash=r["hash"])
    return v


# ======================= прогноз =======================
def model_eval(ctx, p1, p2, start_ts):
    """b5.predict (ті самі імовірності, без змін) + dist_T (§4.2: розподіл тоталу Core, з якого core_market бере p_under) +
    lm_used. Перевірка узгодженості dist_T з p_under — лише для ліній, де p_under не замінено лінійною моделлю (lm_used)."""
    pr = b5.predict(ctx, p1, p2, start_ts)
    day = datetime.datetime.fromtimestamp(start_ts, datetime.timezone.utc).date()
    ev = core_match(ctx, p1, p2, "", day.toordinal(), False, "ok", "ok", None, [], DEFAULT_TAX, None)
    T = ev["mk"]["d"]["T"]
    dist = {str(t): T[t] for t in sorted(T) if T[t] > 0}
    lm_used = sorted(float(x) for x in ev.get("lm_used") or [])
    problems = []
    s = sum(dist.values())
    if abs(s - 1.0) > DIST_SUM_TOL:
        problems.append(f"Σ dist_T = {s!r}")
    for L in CORE_LINES:
        if float(L) in lm_used:
            continue
        pu = pr["p_under"].get(f"{L:g}")
        cum = sum(v for t, v in dist.items() if int(t) < L)
        if pu is None or abs(cum - pu) > DIST_LINE_TOL:
            problems.append(f"Σ_{{T<{L:g}}} dist_T ≠ p_under[{L:g}]")
    pr = dict(pr, dist_T=dist, lm_used=lm_used)
    pu = pr["p_under"].get("16.5")
    valid = (not problems and pu is not None and 0.0 <= pu <= 1.0 and pr.get("p1_win") is not None and 0.0 <= pr["p1_win"] <= 1.0)
    side, tp = Q.t2_orient(pr.get("p1_win")) if valid else (None, None)
    pr.update(t2_fav=side, t2_p=tp, invalid_p=not valid, invalid_reasons=problems)
    return pr


def _inputs(main, shadow, exp, fp):
    ident = P.data_manifest(identity=True)["identity_log"] or {}
    rt = P.runtime_info()
    return {"model_label": main["record"]["label"], "model_sha256": main["record"]["model_sha256"],
            "dq_sha256": main["record"]["dq_sha256"], "model_registered_at": main["record"]["registered_at"],
            "shadow_label": shadow["record"]["label"], "shadow_model_sha256": shadow["record"]["model_sha256"],
            "code_manifest_sha256": P.code_manifest()["sha256"], "code_sha256": b5._code_sha(),
            "aliases_sha256": fp["aliases"]["sha256"], "identity_log_sha256": ident.get("sha256"),
            "identity_log_last_seq": ident.get("last_seq"), "freeze": G.freeze_state()["status"], "experiment": exp.get("exp_id"),
            "runtime": {"python": rt["python"], "platform": rt["platform"], "hashseed": rt["hashseed"]},
            "protocol_sha256": exp.get("protocol_sha256"), "data_fingerprint_sha256": P.canonical_sha(fp)}


_SNAP = {}


def _snapshot_index(record):
    """K4-індекс знімка даних основної версії (сторож in_training, §3.4 п. 6); кеш на процес за SHA маніфесту."""
    from . import k4match
    key = record["data_manifest_sha256"]
    if key not in _SNAP:
        man = {"files": record["data_manifest"]["files"]}
        with R.materialize(man) as snap:
            rows, _, _ = k4match.read_rows(data_dir=snap, manifest=dict(man, sha256=key))
        _SNAP.clear()
        _SNAP[key] = k4match.Index(rows)
    return _SNAP[key]


def collect(now=None, horizon_h=30.0, fixtures=None, run_id=None, out=print):
    """qa-collect. Стан ACTIVE, входи = визнаний відбиток (H2); основна модель — остання щотижнева версія реєстру,
    зареєстрована до початку запуску і не старша 8 діб (L3, §3.4 п. 5, H2); тінь M0 — лише з реєстру. fixtures — готовий
    список (відтворення / тести) замість платного запиту розкладу. -> підсумок запуску."""
    from . import k4match
    now = time.time() if now is None else now
    run_id = run_id or "A" + datetime.datetime.fromtimestamp(now, datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    with G.locked():
        st = G._require(("ACTIVE",), "qa-collect")
        fp = G._check_inputs(st["replay"], "qa-collect")
        exp = st["replay"]["exp"]
        mv = R.latest("weekly", before_ts=now)
        if mv is None:
            raise G.ExperimentGuard("qa-collect: у реєстрі немає щотижневої версії, зареєстрованої до запуску; підстановка "
                                    "model.json заборонена (L3). Спершу: model-build --weekly")
        G.require_fresh(R._parse_iso(mv["registered_at"]), now=now)
        main = R.load_verified(mv["label"])
        if R.find("M0") is None:
            raise G.ExperimentGuard("qa-collect: тіні M0 немає в реєстрі (model-register --label M0); підстановка заборонена")
        shadow = R.load_verified("M0")
        try:
            ctx = core_ctx(main["model_path"], main["dq_path"], {"model_sha256": mv["model_sha256"], "dq_sha256": mv["dq_sha256"]})
            ctx0 = core_ctx(shadow["model_path"], shadow["dq_path"], {"model_sha256": shadow["record"]["model_sha256"],
                                                                     "dq_sha256": shadow["record"]["dq_sha256"]})
        except NoCore:
            raise G.ExperimentGuard("qa-collect: у версії моделі немає Core Engine")
        _core_index(ctx)
        _core_index(ctx0)
        v = journal_view()
        summ = {"run_id": run_id, "started_at": _iso(now), "horizon_h": horizon_h, "requests": {"fixtures": 0},
                "model_label": mv["label"], "shadow_label": "M0"}
        if fixtures is None:
            acc = b5.account()
            if b5._budget(acc, 1) < 1:
                raise G.ExperimentGuard("qa-collect: квоту OddsPapi неможливо перевірити або безпечну межу вичерпано; розклад не запитано")
            d0 = datetime.datetime.fromtimestamp(now, datetime.timezone.utc).date()
            d1 = datetime.datetime.fromtimestamp(now + horizon_h * 3600, datetime.timezone.utc).date() + datetime.timedelta(days=1)
            raw = b5.OP._op_get("fixtures", sportId=b5.OP.OP_TENNIS, **{"from": d0.isoformat(), "to": d1.isoformat()})
            summ["requests"]["fixtures"] += 1
            fixtures = b5.OP._op_list(raw, "fixtures")
            summ["account_before"] = acc
        summ["fixtures_raw"], summ["fixtures_sha256"] = _save_raw(run_id, "fixtures", fixtures)
        inputs = _inputs(main, shadow, exp, fp)
        snap = _snapshot_index(mv)
        cnt, excluded, items = Counter(), [], []
        for f in sorted(fixtures, key=lambda x: b5.OP._op_ts(x) or 0):
            cat = str(f.get("categoryName") or "")
            st_ts = b5.OP._op_ts(f)
            if st_ts is None or not (now - b5.STALE_PRE_S <= st_ts <= now + horizon_h * 3600):
                continue
            cnt["fixtures_in_window"] += 1
            if cat not in b5.SCOPE:
                cnt["out_of_scope_category"] += 1
                continue
            p1s, p2s = b5.norm_fx_name(f.get("participant1Name")), b5.norm_fx_name(f.get("participant2Name"))
            if "/" in p1s + p2s:
                cnt["excluded_doubles"] += 1
                continue
            cnt["in_scope_singles"] += 1
            status = b5.status_of(f)
            timing = b5.timing_of(status, st_ts, now)
            fid = str(f.get("fixtureId"))
            pid = "A-" + fid
            if timing is None or st_ts <= now:                      # прогноз лише до S (§3.9a)
                cnt["excluded_not_prematch"] += 1
                continue
            if pid in v["preds"]:
                cnt["already_recorded"] += 1
                continue
            r1, r2 = b5.resolve(p1s, ctx), b5.resolve(p2s, ctx)
            if r1["status"] != "ok" or r2["status"] != "ok" or r1["name"] == r2["name"]:
                cnt["excluded_identity"] += 1
                excluded.append([fid, p1s, p2s, r1["status"], r2["status"]])
                continue
            mkey = b5.match_key(r1["name"], r2["name"], st_ts)
            if mkey in v["by_key"]:
                cnt["duplicate_match_key"] += 1
                continue
            pr = model_eval(ctx, r1["name"], r2["name"], st_ts)
            s1, s2 = b5.resolve(p1s, ctx0), b5.resolve(p2s, ctx0)
            if s1["status"] == "ok" and s2["status"] == "ok" and s1["name"] != s2["name"]:
                sh = model_eval(ctx0, s1["name"], s2["name"], st_ts)
                shadow_rec = {"status": "ok", "p1": s1["name"], "p2": s2["name"], "p1_win": sh["p1_win"],
                              "p_under": sh["p_under"], "games_share_fav": sh["games_share_fav"], "dist_T": sh["dist_T"],
                              "lm_used": sh["lm_used"], "t2_fav": sh["t2_fav"], "t2_p": sh["t2_p"], "invalid_p": sh["invalid_p"]}
            else:
                shadow_rec = {"status": "unresolved", "identity": [s1["status"], s2["status"]]}
            res = k4match.match(snap, {"p1": r1["name"], "p2": r2["name"], "S": st_ts, "tournament": f.get("tournamentName"),
                                       "flashscore_id": (f.get("externalProviders") or {}).get("flashscoreId")})
            in_training = res["status"] in ("FACT", "AMBIGUOUS", "WALKOVER")
            ext = f.get("externalProviders") or {}
            data = {"schema": SCHEMA, "pred_id": pid, "run_id": run_id, "fixture_id": fid, "source": "OddsPapi /v4/fixtures",
                    "category": cat, "tournament": f.get("tournamentName"), "tournament_id": f.get("tournamentId"),
                    "tournament_tokens": sorted(k4match.tourn_tokens(f.get("tournamentName"))),
                    "flashscore_id": ext.get("flashscoreId"), "p1_src": p1s, "p2_src": p2s, "p1": r1["name"], "p2": r2["name"],
                    "identity": [r1["status"], r2["status"]], "match_key": mkey, "start_utc": _iso(st_ts), "start_ts": st_ts,
                    "week": G.week_index(exp["t0"], st_ts), "status_at_prediction": status, "timing": timing,
                    "predicted_at": _iso(time.time()), "model": pr, "shadow": shadow_rec, "in_training": in_training,
                    "in_training_basis": res["status"] if in_training else None, "inputs": inputs,
                    "fixtures_raw": summ["fixtures_raw"]}
            items.append(("prediction", data))
            v["preds"][pid] = data
            v["by_key"][mkey] = pid
            cnt["predictions_written"] += 1
            cnt["in_training"] += in_training
            cnt["invalid_p"] += pr["invalid_p"]
            cnt["t2_tie"] += (not pr["invalid_p"] and pr["t2_fav"] is None)
            cnt["shadow_unresolved"] += shadow_rec["status"] != "ok"
        summ["counts"] = dict(cnt)
        summ["excluded_identity"] = excluded[:500]
        summ["finished_at"] = _iso(time.time())
        G.append_batch(items + [("collect_run", summ)])
        return summ


# ======================= факти =======================
def _fact_key(res):
    row = res.get("row")
    return (res["status"], res.get("rule"), (row or {}).get("src"), (row or {}).get("line"), (row or {}).get("file_sha256"))


def settle(now=None, out=print):
    """qa-settle. Під tracka.lock від початку до кінця: звірка входів, маніфест на старті, K4 лише за файлами маніфесту (M6),
    факти лише дописуються; для вже зафіксованих фактів — повторна звірка (новий рядок-кандидат -> fact_changed і межа,
    факт не перезаписується). -> лічильники."""
    from . import k4match
    now = time.time() if now is None else now
    with G.locked():
        st = G._require(("ACTIVE",), "qa-settle")
        G._check_inputs(st["replay"], "qa-settle")
        man = P.data_manifest(identity=True)
        rows, _, extra = k4match.read_rows(manifest=man)
        ix = k4match.Index(rows)
        v = journal_view()
        cnt, items, changed = Counter(), [], []
        for pid, p in sorted(v["preds"].items()):
            if p["start_ts"] > now - SETTLE_AFTER_S:
                cnt["too_early"] += 1
                continue
            pred = {"p1": p["p1"], "p2": p["p2"], "S": p["start_ts"], "tournament": p.get("tournament"),
                    "flashscore_id": p.get("flashscore_id")}
            res = k4match.match(ix, pred, man["sha256"], (man["identity_log"] or {}).get("sha256"))
            if pid in v["facts"]:
                f = v["facts"][pid]
                if _fact_key(res) != tuple(f["k4_key"]):
                    changed.append(pid)
                    items.append(("fact_changed", {"pred_id": pid, "fact_seq": f["_seq"], "old": f["k4_key"], "new": list(_fact_key(res)),
                                                   "match_basis": res["match_basis"], "data_manifest_sha256": man["sha256"]}))
                cnt["rechecked"] += 1
                continue
            cnt["status_" + res["status"]] += 1
            if res["status"] in TERMINAL:
                d = {"pred_id": pid, "status": res["status"], "rule": res["rule"], "flags": res["flags"], "k4_key": list(_fact_key(res)),
                     "pair": [norm_name(p["p1"]), norm_name(p["p2"])], "S": p["start_utc"], "tokens": p.get("tournament_tokens") or [],
                     "match_basis": res["match_basis"], "settled_at": _iso(time.time())}
                if res["status"] == "FACT":
                    d.update(k4match.fact_fields(pred, res["row"]))
                items.append(("fact", d))
            else:
                prev = v["settle"].get(pid)
                if not prev or prev["status"] != res["status"]:
                    items.append(("settle_status", {"pred_id": pid, "status": res["status"], "checked_at": _iso(time.time()),
                                                    "candidates": len(res["match_basis"]["candidates"]),
                                                    "data_manifest_sha256": man["sha256"]}))
        if changed:
            items.append(("boundary", {"cause": "fact_changed", "pred_ids": changed[:200]}))
        G.append_batch(items)
        cnt["new_files_ignored"] = len(extra)
        return dict(cnt)


# ======================= перевірка =======================
def verify():
    """qa-verify: ланцюг журналу; для кожного прогнозу — модель у реєстрі з тим самим SHA і registered_at < ts запису < S."""
    from . import ledger
    probs = []
    recs, err = G.read_journal()
    if err:
        return [err]
    ok, msg = ledger.verify_ledger(recs or [])
    if not ok:
        probs.append("b5a_log.jsonl: " + msg)
    v = journal_view(recs)
    regs = {x["label"]: x for x in R.versions()}
    for pid, p in sorted(v["preds"].items()):
        inp = p.get("inputs") or {}
        mv = regs.get(inp.get("model_label"))
        if mv is None or mv["model_sha256"] != inp.get("model_sha256"):
            probs.append(f"{pid}: модель {inp.get('model_label')} відсутня в реєстрі або SHA інший")
            continue
        ts = R._parse_iso(p["_ts"]) if isinstance(p["_ts"], str) else float(p["_ts"])
        if not (R._parse_iso(mv["registered_at"]) < ts < p["start_ts"]):
            probs.append(f"{pid}: порушено registered_at < запис прогнозу < S")
    return probs


# ======================= закриття Pinnacle (крок 7; §3.8, §4.4) =======================
CLOSE_GAP_MAX_MIN = 30.0
CLOSE_AFTER_S = 30 * 60
DEVIG = "power"                         # питання A4: як у наявному b5.clv_fetch
CLOSE_FINAL = ("OK", "PARTIAL", "NO_CLOSE", "NO_MARKET")


def read_catalog():
    """Рішення власника 19.11.2026: каталог ринків — лише для читання, напряму з файлу (не через _op_markets, який оновлює кеш
    платним запитом і перезаписує захищений файл). -> (market_map | None, {sha256, mtime, age_days, read_only})."""
    from .integrations import oddspapi as OP
    p = OP.OP_MARKETS_FILE
    try:
        with open(p, "rb") as f:
            b = f.read()
        mtime = os.path.getmtime(p)
        cat = json.loads(b.decode("utf-8"))
        mk = OP._op_market_map(cat if isinstance(cat, list) else OP._op_list(cat, "markets"))
    except (OSError, ValueError, TypeError, AttributeError):
        return None, {"sha256": None, "mtime": None, "age_days": None, "read_only": True}
    return mk, {"sha256": P.sha256_bytes(b), "mtime": _iso(mtime), "age_days": round((time.time() - mtime) / 86400.0, 3), "read_only": True}


def _close_side(obs, S):
    if not obs:
        return None
    last = max(obs, key=lambda o: o["obs_ts"])
    gap = (S - last["valid_until"]) / 60.0
    if gap > CLOSE_GAP_MAX_MIN:
        return None
    return {"odds": last["odds"], "obs_ts": _iso(last["obs_ts"]), "gap_min": round(gap, 3)}


def close_record(p, payload, cat_info, mk, raw, raw_sha):
    """Запис close_ref за специфікацією §4.4 (етап A) з відповіді historical-odds. ValueError (інший fixtureId, немає старту) -> FETCH_ERROR."""
    from .analysis import devig
    from .config import FAIR_PRICE_BOOK
    from .oddshist import convert
    S = p["start_ts"]
    base = {"pred_id": p["pred_id"], "fixture_id": p["fixture_id"], "S": p["start_utc"], "source": "OddsPapi /v4/historical-odds (безкоштовний шлях)",
            "book": FAIR_PRICE_BOOK, "fetched_at": _iso(time.time()), "raw": raw, "raw_sha256": raw_sha, "markets_catalog": cat_info,
            "rules": {"close": "останнє спостереження з obs_ts ≤ S", "gap_max_min": CLOSE_GAP_MAX_MIN, "after_S": "відкидаються", "devig": DEVIG}}
    try:
        obs, st = convert(payload, p["fixture_id"], {"start_ts": S}, mk, books=(FAIR_PRICE_BOOK,))
    except ValueError as e:
        return dict(base, status="FETCH_ERROR", error=str(e)[:200], winner=None, totals=[], stats={})
    after = sum(v for k, v in st.items() if "після старту" in k)
    out = dict(base, stats={"observations": len(obs), "dropped_after_S": after})
    ml = {s: _close_side([o for o in obs if o["market"] == "ML" and o["sel"] == s], S) for s in ("p1", "p2")}
    has_ml = any(o["market"] == "ML" for o in obs)
    win = {"status": "NO_MARKET" if not has_ml else ("OK" if ml["p1"] and ml["p2"] else "NO_CLOSE"), "p1": ml["p1"], "p2": ml["p2"],
           "fair_p1": None, "margin": None, "t2_fair": None}
    if win["status"] == "OK":
        fa, fb, mg = devig(ml["p1"]["odds"], ml["p2"]["odds"], DEVIG)
        t2 = (p.get("model") or {}).get("t2_fav")
        win.update(fair_p1=fa, margin=mg, t2_fair=fa if t2 == "p1" else (fb if t2 == "p2" else None))
    totals = []
    for L in sorted({o["line"] for o in obs if o["market"] == "U"}, key=float):
        u = _close_side([o for o in obs if o["market"] == "U" and o["line"] == L and o["sel"] == "under"], S)
        ov = _close_side([o for o in obs if o["market"] == "U" and o["line"] == L and o["sel"] == "over"], S)
        row = {"line": float(L), "status": "OK" if u and ov else "NO_CLOSE", "under": u, "over": ov, "fair_under": None, "margin": None}
        if u and ov:
            fu, _, mg = devig(u["odds"], ov["odds"], DEVIG)
            row.update(fair_under=fu, margin=mg)
        totals.append(row)
    out.update(winner=win, totals=totals)
    if not obs:
        out["status"] = "NO_MARKET"
    elif win["status"] == "OK" and all(t["status"] == "OK" for t in totals):
        out["status"] = "OK"
    elif win["status"] == "OK" or any(t["status"] == "OK" for t in totals):
        out["status"] = "PARTIAL"
    else:
        out["status"] = "NO_CLOSE"
    return out


def close(now=None, max_req=10, run_id=None):
    """qa-close: лише безкоштовний /v4/historical-odds; каталог ринків лише для читання; жодного платного запиту.
    Остаточні статуси (OK, PARTIAL, NO_CLOSE, NO_MARKET) не повторюються; після FETCH_ERROR / NO_CATALOG — повтор (питання A6)."""
    from .config import FAIR_PRICE_BOOK
    from .integrations import oddspapi as OP
    now = time.time() if now is None else now
    run_id = run_id or "C" + datetime.datetime.fromtimestamp(now, datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    with G.locked():
        st = G._require(("ACTIVE",), "qa-close")
        G._check_inputs(st["replay"], "qa-close")
        v = journal_view()
        todo = [p for pid, p in sorted(v["preds"].items()) if p["start_ts"] < now - CLOSE_AFTER_S
                and (pid not in v["closes"] or v["closes"][pid]["status"] not in CLOSE_FINAL)]
        mk, cat = read_catalog()
        items, cnt = [], Counter()
        for p in todo[:max_req]:
            if mk is None:
                rec = {"pred_id": p["pred_id"], "fixture_id": p["fixture_id"], "S": p["start_utc"], "status": "NO_CATALOG",
                       "markets_catalog": cat, "fetched_at": _iso(time.time())}
            else:
                try:
                    payload = OP._op_get("historical-odds", _free=True, fixtureId=p["fixture_id"], bookmakers=FAIR_PRICE_BOOK)
                except OP.OddsApiError as e:
                    rec = {"pred_id": p["pred_id"], "fixture_id": p["fixture_id"], "S": p["start_utc"], "status": "FETCH_ERROR",
                           "error": str(e)[:200], "markets_catalog": cat, "fetched_at": _iso(time.time())}
                else:
                    raw, sha = _save_raw(run_id, "hist_" + p["fixture_id"], payload)
                    rec = close_record(p, payload, cat, mk, raw, sha)
            cnt[rec["status"]] += 1
            items.append(("close_ref", rec))
        G.append_batch(items)
        return dict(cnt, pending=max(0, len(todo) - max_req))


# ======================= команди =======================
def _run(fn):
    """Для cli: відмови реєстру, цілісності моделі, захисту експерименту — повідомлення і код 2 (без traceback)."""
    from .model import ModelIntegrityError
    from .util import LockTimeout
    try:
        return G.run_guarded(fn)
    except (R.RegistryError, ModelIntegrityError, P.DataChanged, LockTimeout) as e:
        print(f"ВІДМОВА: {e}", file=sys.stderr)
        raise SystemExit(2)


def _fixtures_arg(a):
    if not getattr(a, "fixtures", None):
        return None
    with open(a.fixtures, encoding="utf-8") as f:
        d = json.load(f)
    return d.get("fixtures", d) if isinstance(d, dict) else d


def qa_collect_cmd(a):
    s = collect(horizon_h=a.horizon, fixtures=_fixtures_arg(a))
    print(f"qa-collect {s['run_id']}: модель {s['model_label']}, тінь {s['shadow_label']}; " + ", ".join(f"{k} {v}" for k, v in sorted(s["counts"].items())))
    return 0


def qa_settle_cmd(a):
    c = settle()
    print("qa-settle: " + (", ".join(f"{k} {v}" for k, v in sorted(c.items())) or "нічого розраховувати"))
    return 0


def qa_close_cmd(a):
    c = close(max_req=a.max)
    print("qa-close: " + (", ".join(f"{k} {v}" for k, v in sorted(c.items())) or "нічого закривати"))
    return 0


def qa_verify_cmd(a):
    probs = verify()
    for p in probs:
        print("  ✘ " + p)
    print(f"qa-verify: проблем {len(probs)}")
    if probs:
        raise SystemExit(1)
    return 0

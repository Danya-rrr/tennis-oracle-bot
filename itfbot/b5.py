"""B5: проспективна перевірка прогнозів на живих матчах. ДІАГНОСТИКА, не Paper Trading.

Що робить: розклад OddsPapi -> зіставлення гравчинь з базою -> прогноз чинної production-моделі (core_match, Data-Aware Engine, analyze_match)
ДО старту -> кефи Superbet на цільові ринки (тотал «менше» 13.5–18.5) -> після матчу факт -> метрики (accuracy, Brier, log loss, калібровка, ROI, CLV).

Межі (перевіряються тестами tests/test_b5.py):
  • окремий журнал b5_log.jsonl (лише дописування, ланцюг SHA-256 як у змагання) і сирі відповіді в b5_raw/. Нічого не пише в competition_log.jsonl,
    odds_book.jsonl, core_log.csv, positions.csv, odds_oddspapi.csv, match_xref.jsonl (_guard відмовляє за назвою файлу);
  • модель, ваги, пороги, Data-Aware Engine, реєстр гравчинь не змінюються: усе викликається як є;
  • один прогноз на матч (fixtureId і нормалізований ключ імен + дата); прогноз не оновлюється, виправлення факту лише окремим записом;
  • статус матчу лише зі статусу джерела (statusId), не з планового часу. Статус невідомий -> UNKNOWN: прогноз фіксується як PRE_UNCONFIRMED,
    але предматчевий EV НЕ рахується, поки статус «не розпочато» не підтвердить відповідь /v4/odds у момент отримання кефа;
  • кефи лише superbet.pl; Pinnacle записується окремо як довідкова справедлива ціна (роль B1), у EV не входить; ручних кефів немає;
  • кеф із відповіді зі статусом live/finished, з trueStartTime або отриманий після старту не використовується.
Квота: реальний лічильник із безкоштовного /v4/account перед запитами; платні запити обмежені --max-odds/--max і резервом.
"""
import datetime, hashlib, json, math, os, sys, time
from collections import Counter, defaultdict

from . import ledger as _ledger
from .analysis import MIN_LEAD_S, analyze_match, devig, reliability
from .clv import norm_line
from .config import CORE_LINES, DECISION_BOOK, DEFAULT_TAX, FAIR_PRICE_BOOK, HERE, MODEL_FILE, DQ_FILE, PUSH_REFUND_FULL
from .core.match import _core_index, _is_sel, core_ctx, core_match, core_resolve_any
from .core.state import NoCore
from .data import load_matches, parse_score
from .integrations import oddspapi as OP
from .scope import classify_draw, in_paper_scope
from .util import norm_name

B5_LOG = os.path.join(HERE, "b5_log.jsonl")
B5_RAW = os.path.join(HERE, "b5_raw")
FORBIDDEN = ("competition_log.jsonl", "odds_book.jsonl", "core_log.csv", "core_runs.csv", "positions.csv", "odds_oddspapi.csv", "match_xref.jsonl")
SCOPE = ("WTA", "WTA 125K", "ITF Women")          # жіночі одиночні; ATP/чоловіки поза базою, парні виключаються
TOUR_W = "W"
PRE, LIVE, FIN, CANC, UNK = "PREMATCH_CONFIRMED", "LIVE", "FINISHED", "CANCELLED", "UNKNOWN"
T_CONF, T_UNCONF = "PRE_CONFIRMED", "PRE_UNCONFIRMED"
STALE_PRE_S = 6 * 3600            # «Pre-Game» понад 6 год після планового старту вважаємо застарілим статусом
SETTLE_AFTER_S = 3 * 3600         # результат шукаємо не раніше ніж через 3 год після планового старту
CLOSE_GAP_S = 30 * 60             # закриття: остання передматчева ціна не далі 30 хв від старту (як clv.CLOSE_MAX_GAP_S_DEFAULT)
CODE_FILES = ("b5.py", "analysis.py", "core/match.py", "core/distributions.py", "core/scoring.py", "core/state.py", "dataquality.py")


# ---------- журнал ----------
def _guard(path):
    """Діагностика пише лише у свої файли: будь-який production-журнал відхиляється за назвою."""
    b = os.path.basename(path)
    if b in FORBIDDEN or not b.startswith("b5"):
        raise RuntimeError(f"B5 не пише у {b}: це не діагностичний файл B5")
    return path


UNIQUE = {"prediction": ("pred_id", "match_key"), "odds": ("pred_id",), "result": ("pred_id",), "clv": ("pred_id",)}


def append(rtype, data, path=None, now=None):
    """Дописування під блокуванням між процесами (B5.1): два одночасні процеси не розірвуть ланцюг і не запишуть двічі той самий прогноз,
    знімок кефів, факт чи CLV (перевірка унікальності на свіжому стані журналу, а не на знімку, прочитаному раніше)."""
    from .util import file_lock
    path = _guard(path or B5_LOG)
    with file_lock(path + ".lock"):
        keys = UNIQUE.get(rtype, ())
        if keys:
            for r in _ledger.read_ledger(path):
                if r.get("type") == rtype and any(k in data and (r.get("data") or {}).get(k) == data[k] for k in keys):
                    raise ValueError(f"B5: запис {rtype} для {data.get('pred_id')} уже є (#{r.get('seq')}); повторний не записується")
        return _ledger.append_record(path, rtype, data, now)


def load(path=None):
    """-> вид журналу: прогнози, кефи, факти, CLV, запуски; ok/msg ланцюга."""
    recs = _ledger.read_ledger(path or B5_LOG)
    ok, msg = _ledger.verify_ledger(recs)
    v = {"ok": ok, "msg": msg, "n": len(recs), "preds": {}, "by_key": {}, "odds": defaultdict(list), "results": {}, "fixes": defaultdict(list),
         "clv": {}, "runs": [], "excluded": []}
    for r in recs:
        d, t = r.get("data") or {}, r.get("type")
        meta = {"_seq": r.get("seq"), "_ts": r.get("ts"), "_hash": r.get("hash")}
        if t == "prediction":
            v["preds"][d["pred_id"]] = dict(d, **meta)
            v["by_key"][d["match_key"]] = d["pred_id"]
        elif t == "odds":
            v["odds"][d["pred_id"]].append(dict(d, **meta))
        elif t == "result":
            v["results"].setdefault(d["pred_id"], dict(d, **meta))
        elif t == "result_fix":
            v["fixes"][d["pred_id"]].append(dict(d, **meta))
        elif t == "clv":
            v["clv"].setdefault(d["pred_id"], dict(d, **meta))
        elif t == "run":
            v["runs"].append(dict(d, **meta))
    return v


def final_result(v, pid):
    """Факт з урахуванням явних виправлень (останнє виправлення діє; первинний запис лишається в журналі)."""
    r = v["results"].get(pid)
    if r and v["fixes"].get(pid):
        r = dict(v["fixes"][pid][-1], corrected_from=r["_seq"])
    return r


def _sha_file(p):
    if not os.path.exists(p):
        return None
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for ch in iter(lambda: f.read(1 << 20), b""):
            h.update(ch)
    return h.hexdigest()


def _code_sha():
    h = hashlib.sha256()
    base = os.path.dirname(os.path.abspath(__file__))
    for rel in CODE_FILES:
        p = os.path.join(base, *rel.split("/"))
        if os.path.exists(p):
            with open(p, "rb") as f:
                h.update(f.read())
    return h.hexdigest()


def _save_raw(run_id, name, obj):
    """Сира відповідь (або її частина) у b5_raw/<run>/<name>.json. -> (відносний шлях, sha256 тексту)."""
    d = os.path.join(B5_RAW, run_id)
    os.makedirs(d, exist_ok=True)
    txt = json.dumps(obj, ensure_ascii=False, sort_keys=True)
    p = os.path.join(d, name + ".json")
    with open(p, "w", encoding="utf-8") as f:
        f.write(txt)
    return os.path.relpath(p, HERE).replace("\\", "/"), hashlib.sha256(txt.encode("utf-8")).hexdigest()


def _iso(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ts is not None else None


def _parse_iso(s):
    if not s:
        return None
    try:
        d = datetime.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)).timestamp()


# ---------- статус і охоплення ----------
def status_of(f):
    """Статус лише за даними джерела: statusId / statusName / trueStartTime / trueEndTime. Плановий час не використовується."""
    sid, name = f.get("statusId"), str(f.get("statusName") or "").lower()
    if sid in (3, 4) or any(w in name for w in ("cancel", "postpon", "abandon", "walkover", "retire", "suspend", "removed")):
        return CANC
    if sid == 2 or f.get("trueEndTime") or "finish" in name or "ended" in name:
        return FIN
    if sid == 1 or f.get("trueStartTime") or "live" in name or "progress" in name:
        return LIVE
    if sid == 0:
        return PRE
    return UNK


def timing_of(status, start_ts, now):
    """Клас прогнозу: PRE_CONFIRMED (джерело каже «не розпочато»), PRE_UNCONFIRMED (статус невідомий, плановий старт попереду) або None (не фіксується)."""
    if status == PRE and start_ts is not None and start_ts > now - STALE_PRE_S:
        return T_CONF
    if status == UNK and start_ts is not None and start_ts > now:
        return T_UNCONF
    return None


def norm_fx_name(raw):
    """'Svitolina, Elina' -> 'Elina Svitolina' (тури WTA); ITF уже «Ім'я Прізвище»."""
    s = str(raw or "").strip()
    if "," in s:
        a, b = s.split(",", 1)
        s = b.strip() + " " + a.strip()
    return " ".join(s.split())


def match_key(p1, p2, start_ts):
    return "|".join(sorted((norm_name(p1), norm_name(p2)))) + "@" + (_iso(start_ts) or "?")[:10]


def resolve(name, ctx):
    """-> {query, name, status}. Лише однозначний збіг ('ok') і жіночий тур у базі допускаються до прогнозу."""
    nm, st, cands = core_resolve_any(name, ctx)
    out = {"query": name, "name": nm, "status": st, "candidates": list(cands[:3])}
    if st in ("ok", "heur") and ctx["pt"].get(nm) not in (None, TOUR_W):
        out["status"] = "tour_mismatch"
    return out


# ---------- прогноз ----------
def _dq(ctx, fav, dog, day_int):
    d = ctx["dq"].decide_match(fav, dog, day_int, None) if ctx.get("dq") else None
    if not d:
        return {"status": "NOT_ASSESSED", "reasons": []}
    return {"status": d["status"], "version": d.get("version"), "ruleset": d.get("ruleset"), "reasons": [list(x) for x in d.get("reasons", [])]}


def predict(ctx, p1, p2, start_ts):
    """Чиста оцінка моделі без кефів (кефи впливають лише на оцінку відповідності й рішення, не на ймовірності). Нічого не пише."""
    day = datetime.datetime.fromtimestamp(start_ts, datetime.timezone.utc).date()
    ev = core_match(ctx, p1, p2, "", day.toordinal(), False, "ok", "ok", None, [], DEFAULT_TAX, None)
    mk, ml = ev["mk"], ev["ml"]
    pw = mk["pw"]
    p_1 = pw if ev["fav"] == p1 else 1.0 - pw
    rel = reliability(ev)
    elo = ctx["elo"]
    return {
        "fav": ev["fav"], "dog": ev["dog"], "p1_win": p_1, "p2_win": 1.0 - p_1, "p_fav_win": pw, "p_fav_win_pess": min(ml["pw"], pw),
        "games_share_fav": ev["share"], "games_share_fav_pess": ev["share_lo"], "mean_games": mk.get("mean"),
        "score_no_odds": ev["score"], "verdict_no_odds": ev["verdict"], "selected_no_odds": _is_sel(ev["verdict"]),
        "excl": [c for c, _ in ev["excl"]], "flags": [c for c, _ in ev["data"]], "confidence": ev["conf"],
        "reliability": rel[0], "reliability_why": rel[1], "eff_sample": mk["n"], "pooled": bool(mk.get("pooled")),
        "fav_n": ev["F"]["n"], "dog_n": ev["D"]["n"], "lm_used": list(ev["lm_used"]),
        "p_under": {f"{L:g}": mk["pu"][L] for L in CORE_LINES}, "p_under_pess": {f"{L:g}": min(ml["pu"][L], mk["pu"][L]) for L in CORE_LINES},
        "p_fav_hcp": {f"{h:g}": v for h, v in (mk.get("hc") or {}).items()},
        "elo": {"p1": elo.r.get(p1), "p2": elo.r.get(p2), "p1_win": elo.prob(p1, p2, "")},
        "dq": _dq(ctx, ev["fav"], ev["dog"], int(day.strftime("%Y%m%d"))),
        "src": {"probabilities": "core_match (model.json)", "dq": "dataquality.Live.decide_match (dq.json), рівень турніру невідомий",
                "elo": "model.json Elo (без покриття)", "reliability": "analysis.reliability"},
    }


# ---------- кефи ----------
def _outcome_meta(sb, mid, oid):
    node = ((((sb.get("markets") or {}).get(str(mid)) or {}).get("outcomes") or {}).get(str(oid)) or {}).get("players", {}).get("0")
    node = node[0] if isinstance(node, list) and node else node
    if not isinstance(node, dict):
        return {}
    return {"price": node.get("price"), "active": node.get("active"), "changed_at": node.get("changedAt"), "bookmaker_changed_at": node.get("bookmakerChangedAt"),
            "market_id": str(mid), "outcome_id": str(oid)}


def superbet_quotes(payload, mk, fetched_ts):
    """Кефи Superbet з відповіді /v4/odds. Ціни беруться штатним OP._op_book_full (той самий розбір і захист напрямку «менше», що в production);
    до кожної ціни додається час зміни. Інші контори не читаються. -> {available, note, totals: [...], ml}"""
    books = payload.get("bookmakerOdds") if isinstance(payload, dict) else None
    books = books if isinstance(books, dict) else {}
    sb = books.get(DECISION_BOOK)
    out = {"bookmaker": DECISION_BOOK, "available": False, "note": "", "totals": [], "ml": None}
    if not isinstance(sb, dict):
        out["note"] = "контори Superbet немає у відповіді"
        return out
    if sb.get("suspended") is True or sb.get("bookmakerIsActive") is False:
        out["note"] = "Superbet призупинена/неактивна"
        return out
    full = OP._op_book_full(mk, books, DECISION_BOOK)
    if not full:
        out["note"] = "Superbet не дає ні тоталів, ні переможця (або ринки неактивні)"
        return out
    under, ml, over = full
    metas = defaultdict(list)                  # лінія -> мета обох виходів
    ml_meta = {}
    for mid, info in mk.items():
        if str(mid) not in (sb.get("markets") or {}):
            continue
        if info["fam"] == "tot":
            for oid in (info["under"], info["other"]):
                if oid is not None:
                    metas[info["line"]].append(_outcome_meta(sb, mid, oid))
        else:
            ml_meta = {"p1": _outcome_meta(sb, mid, info["o1"]), "p2": _outcome_meta(sb, mid, info["o2"])}

    def meta_for(L, price):
        m = next((x for x in metas.get(L, []) if x.get("price") is not None and abs(float(x["price"]) - price) < 1e-9), {})
        ch = _parse_iso(m.get("changed_at"))
        return dict(m, quote_age_min=round((fetched_ts - ch) / 60.0, 1) if ch else None)

    for L in sorted(under):
        out["totals"].append({"market": "total_games", "line": L, "selection": "under", "odds": under[L], "odds_over": over.get(L),
                              "in_target": L in CORE_LINES, **{k: v for k, v in meta_for(L, under[L]).items() if k != "price"}})
    if ml:
        out["ml"] = {"p1": ml[0], "p2": ml[1], "meta": ml_meta}
    out["available"] = bool(out["totals"] or out["ml"])
    out["note"] = "" if any(t["in_target"] for t in out["totals"]) else "немає тоталів 13.5–18.5 у Superbet"
    return out


def pinnacle_reference(payload, mk):
    """Довідкова справедлива ціна (роль FAIR_PRICE_BOOK, B1): у EV не входить, кефом ставки не стає."""
    books = payload.get("bookmakerOdds") if isinstance(payload, dict) else None
    full = OP._op_book_full(mk, books if isinstance(books, dict) else {}, FAIR_PRICE_BOOK)
    if not full:
        return {"book": FAIR_PRICE_BOOK, "fair": {}, "ml": None}
    under, ml, over = full
    fair = OP._op_fair(under, over)
    return {"book": FAIR_PRICE_BOOK, "fair": {f"{k:g}": v for k, v in fair.items()}, "ml": list(ml) if ml else None}


def _trim_payload(payload):
    """Для відтворення досить верхніх полів і двох контор (Superbet, Pinnacle); повна відповідь (сотні контор) лише хешується."""
    if not isinstance(payload, dict):
        return payload
    out = {k: v for k, v in payload.items() if k != "bookmakerOdds"}
    bo = payload.get("bookmakerOdds") or {}
    out["bookmakerOdds"] = {k: bo[k] for k in (DECISION_BOOK, FAIR_PRICE_BOOK) if k in bo}
    out["_books_in_full_response"] = len(bo) if isinstance(bo, dict) else None
    return out


def decide(ctx, pred, quotes, ref, odds_status, fetched_ts, now=None):
    """Рішення чинними правилами (core_match з кефами + analyze_match), лише якщо статус підтверджено. -> словник рішення."""
    now = time.time() if now is None else now
    start = pred["start_ts"]
    out = {"ev_computed": False, "why_not": [], "markets": [], "decision": "NO_BET"}
    if odds_status != PRE:
        out["why_not"].append(f"статус у момент кефа {odds_status}: предматчевий EV не рахується")
    tq = [t for t in quotes["totals"] if t["in_target"]]
    if not tq:
        out["why_not"].append(quotes["note"] or "немає кефів Superbet на цільові ринки")
    if out["why_not"]:
        return out
    day = datetime.datetime.fromtimestamp(start, datetime.timezone.utc).date()
    ml = quotes.get("ml")
    o12 = (ml["p1"], ml["p2"]) if ml else None
    ev = core_match(ctx, pred["p1"], pred["p2"], "", day.toordinal(), False, "ok", "ok", o12, [("U", t["line"], t["odds"]) for t in tq], DEFAULT_TAX, None)
    dq = ctx["dq"].decide_match(ev["fav"], ev["dog"], int(day.strftime("%Y%m%d")), None) if ctx.get("dq") else None
    fair = {float(k): v for k, v in (ref.get("fair") or {}).items()}
    res = analyze_match(ev, odds_age_s=max(now - fetched_ts, 0.0), start_ts=start, now=now, prior=[], level=None, dq=dq, fair=fair or None)
    draw = classify_draw(None, pred.get("tournament"), pred.get("category"))[0]
    out.update(ev_computed=True, decision=res["decision"], engine_verdict=res["model"]["engine_verdict"], score_with_odds=res["model"]["score"],
               reliability=res["reliability"]["level"], match_level_reasons=res["match_level_reasons"], draw=draw, paper_scope_ok=in_paper_scope(draw),
               chosen=(res["chosen"] or {}).get("market"), tax=DEFAULT_TAX, push_refund_full=PUSH_REFUND_FULL, haircut=res["assumptions"]["haircut"])
    for x in res["markets"]:
        out["markets"].append({"market": x["market"], "line": x["key"], "selection": "under", "odds": x["odds"], "implied": x["book_implied"],
                               "p_model": x["p_model"], "p_push": x["p_push"], "p_win_adjusted": x["p_win_adjusted"], "p_win_lower": x["p_win_lower"],
                               "ev_model": x["ev_model"], "ev_adjusted": x["ev_adjusted"], "ev_pessimistic": x["ev_pessimistic"], "ev_lower_bound": x["ev_lower_bound"],
                               "min_odds_to_bet": x["min_odds_to_bet"], "decision": x["decision"], "reasons": x["reasons"],
                               "market_view": x.get("market_view")})
    out["strategy_pass"] = out["decision"] == "BET" and out["paper_scope_ok"]
    return out


def ev_formula(p, odds, tax=DEFAULT_TAX, p_push=0.0):
    """EV на 1 zł за формулою проєкту: p · кеф · (1 − податок) + P(повернення) · r − 1 (для .5-ліній повернення немає)."""
    r_push = 1.0 if PUSH_REFUND_FULL else 1.0 - tax
    return p * odds * (1.0 - tax) + p_push * r_push - 1.0


# ---------- OddsPapi ----------
def account():
    """Стан квоти зі спільного обліку OddsPapi (B5.1: звірка з безкоштовним /v4/account під блокуванням). -> {limit, used, ...} або {'error'}."""
    try:
        q = OP.quota_status(sync=True)
    except (OP.OddsApiError, OSError) as e:
        return {"error": str(e)[:160]}
    return {"limit": q["provider_limit"], "used": q["api_used"], "plan": q["plan"], "live_odds_books": q["live_odds_books"], "superbet_live": q["superbet_live"],
            "local_used": q["local_used"], "effective_used": q["effective_used"], "safe_cap": q["safe_cap"], "available": q["available"]}


def _budget(acc, want):
    """Скільки платних запитів дозволено: лише з достовірного стану квоти. Квоту не перевірено -> 0 (без запасного режиму за локальним лічильником).
    Межа спільна з production (OP._safe_cap: стеля проєкту і ліміт провайдера мінус запас); кожен запит однаково проходить OP._quota_reserve."""
    if not acc or acc.get("error") or acc.get("available") is None:
        return 0
    return max(0, min(want, acc["available"]))


# ---------- збір ----------
def collect(now=None, horizon_h=30.0, max_odds=6, fetch_odds=True, fixtures=None, run_id=None, log_path=None, out=print):
    """Один запуск збору. fixtures: готовий список (тести/відтворення) замість запиту. -> підсумок запуску."""
    now = time.time() if now is None else now
    run_id = run_id or "R" + datetime.datetime.fromtimestamp(now, datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    v = load(log_path)
    if not v["ok"]:
        raise SystemExit("Журнал B5 пошкоджений, запис зупинено: " + v["msg"])
    acc = account() if fixtures is None or fetch_odds else {"skipped": True}
    summ = {"run_id": run_id, "started_at": _iso(now), "horizon_h": horizon_h, "account_before": acc, "requests": {"fixtures": 0, "odds": 0, "markets": 0},
            "inputs": {"model_sha256": _sha_file(MODEL_FILE), "dq_sha256": _sha_file(DQ_FILE), "code_sha256": _code_sha(), "tax": DEFAULT_TAX}}
    if fixtures is None:
        if _budget(acc, 1) < 1:
            why = f"квоту неможливо перевірити: {acc['error']}" if acc.get("error") else f"безпечну межу вичерпано ({acc})"
            raise SystemExit(f"Квота OddsPapi: {why}; розклад не запитано, платних запитів не було")
        d0 = datetime.datetime.fromtimestamp(now, datetime.timezone.utc).date()
        d1 = datetime.datetime.fromtimestamp(now + horizon_h * 3600, datetime.timezone.utc).date() + datetime.timedelta(days=1)
        raw = OP._op_get("fixtures", sportId=OP.OP_TENNIS, **{"from": d0.isoformat(), "to": d1.isoformat()})
        summ["requests"]["fixtures"] += 1
        fixtures = OP._op_list(raw, "fixtures")
        summ["fixtures_window"] = [d0.isoformat(), d1.isoformat()]
    summ["fixtures_raw"], summ["fixtures_sha256"] = _save_raw(run_id, "fixtures", fixtures)
    try:
        ctx = core_ctx()
    except NoCore:
        raise SystemExit("У model.json немає Core Engine: спершу build")
    _core_index(ctx)
    summ["inputs"]["db_end"] = datetime.date.fromordinal(ctx["day"]).isoformat()
    cnt = Counter()
    new_preds = []
    for f in sorted(fixtures, key=lambda x: OP._op_ts(x) or 0):
        cat = str(f.get("categoryName") or "")
        st_ts = OP._op_ts(f)
        if st_ts is None or not (now - STALE_PRE_S <= st_ts <= now + horizon_h * 3600):
            continue
        cnt["fixtures_in_window"] += 1
        if cat not in SCOPE:
            cnt["out_of_scope_category"] += 1
            continue
        p1s, p2s = norm_fx_name(f.get("participant1Name")), norm_fx_name(f.get("participant2Name"))
        if "/" in p1s + p2s:
            cnt["excluded_doubles"] += 1
            continue
        cnt["in_scope_singles"] += 1
        status = status_of(f)
        cnt["status_" + status] += 1
        timing = timing_of(status, st_ts, now)
        fid = str(f.get("fixtureId"))
        pid = "B5-" + fid
        if timing is None:
            cnt["excluded_not_prematch"] += 1
            continue
        if pid in v["preds"]:
            cnt["already_recorded"] += 1
            continue
        r1, r2 = resolve(p1s, ctx), resolve(p2s, ctx)
        if r1["status"] != "ok" or r2["status"] != "ok" or r1["name"] == r2["name"]:
            cnt["excluded_identity"] += 1
            v["excluded"].append((fid, p1s, p2s, r1["status"], r2["status"]))
            continue
        cnt["identified"] += 1
        mkey = match_key(r1["name"], r2["name"], st_ts)
        if mkey in v["by_key"]:
            cnt["duplicate_match_key"] += 1
            continue
        pr = predict(ctx, r1["name"], r2["name"], st_ts)
        ext = f.get("externalProviders") or {}
        data = {"pred_id": pid, "run_id": run_id, "fixture_id": fid, "source": "OddsPapi /v4/fixtures", "category": cat,
                "tournament": f.get("tournamentName"), "tournament_id": f.get("tournamentId"),
                "flashscore_id": ext.get("flashscoreId"), "betradar_id": ext.get("betradarId"), "pinnacle_id": ext.get("pinnacleId"),
                "p1_src": p1s, "p2_src": p2s, "p1": r1["name"], "p2": r2["name"], "identity": [r1["status"], r2["status"]], "match_key": mkey,
                "start_utc": _iso(st_ts), "start_ts": st_ts, "status_at_prediction": status, "timing": timing,
                "status_raw": {k: f.get(k) for k in ("statusId", "statusName", "trueStartTime", "trueEndTime", "updatedAt")},
                "has_odds_listed": f.get("hasOdds"), "predicted_at": _iso(time.time()), "lead_min": round((st_ts - time.time()) / 60.0, 1),
                "model": pr, "inputs": summ["inputs"], "fixtures_raw": summ["fixtures_raw"]}
        if data["lead_min"] <= 0 and timing == T_UNCONF:
            cnt["excluded_not_prematch"] += 1
            continue
        try:
            rec = append("prediction", data, log_path)
        except ValueError:                        # інший процес щойно записав цей матч
            cnt["already_recorded"] += 1
            continue
        v["preds"][pid] = dict(data, _seq=rec["seq"], _ts=rec["ts"], _hash=rec["hash"])
        v["by_key"][mkey] = pid
        new_preds.append(data)
        cnt["predictions_written"] += 1
    summ["counts"] = dict(cnt)
    summ["excluded_identity"] = v["excluded"][:200]
    if fetch_odds:
        summ["odds"] = fetch_quotes(v, ctx, now, max_odds, acc, run_id, log_path, summ, out)
    summ["account_after"] = account() if (summ["requests"]["fixtures"] or summ["requests"]["odds"]) else None
    summ["finished_at"] = _iso(time.time())
    append("run", summ, log_path)
    return summ


def _odds_queue(v, now):
    """Кому запитувати кеф: прогноз є, кефа ще немає, до старту ≥ 10 хв, джерело показує hasOdds, статус не live/finished.
    Пріоритет: підтверджені й відібрані моделлю, потім непідтверджені відібрані (статус перевіряється відповіддю /v4/odds), потім інші підтверджені."""
    q = []
    for pid, p in v["preds"].items():
        if v["odds"].get(pid) or p["start_ts"] - now < MIN_LEAD_S or p.get("has_odds_listed") is False:
            continue
        sel = p["model"]["selected_no_odds"]
        conf = p["timing"] == T_CONF
        pri = 0 if (conf and sel) else 1 if sel else 2 if conf else None
        if pri is not None:
            q.append((pri, p["start_ts"], pid))
    return [pid for _, _, pid in sorted(q)]


def fetch_quotes(v, ctx, now, max_odds, acc, run_id, log_path, summ, out=print):
    queue = _odds_queue(v, now)
    if queue:
        acc = account()                           # свіжий стан після запиту розкладу; кожен запит однаково проходить OP._quota_reserve
        summ["account_before_odds"] = acc
    allowed = _budget(acc, max_odds)
    res = {"queue": len(queue), "allowed": allowed, "fetched": 0, "errors": []}
    if not queue or allowed < 1:
        return res
    try:
        mk = OP._op_markets()
    except OP.OddsApiError as e:
        res["errors"].append("каталог ринків: " + str(e)[:120])
        return res
    res["markets_catalog_sha256"] = _sha_file(OP.OP_MARKETS_FILE)
    for pid in queue[:allowed]:
        p = v["preds"][pid]
        if p["start_ts"] - time.time() < MIN_LEAD_S:
            continue
        ft = time.time()
        try:
            payload = OP._op_get("odds", fixtureId=p["fixture_id"])
        except OP.OddsApiError as e:
            res["errors"].append(f"{pid}: {str(e)[:120]}")
            continue
        summ["requests"]["odds"] += 1
        res["fetched"] += 1
        try:
            record_odds(ctx, p, payload, mk, ft, run_id, log_path)
        except ValueError as e:
            res["errors"].append(f"{pid}: {str(e)[:120]}")
    return res


def record_odds(ctx, p, payload, mk, fetched_ts, run_id, log_path=None, now=None):
    """Фіксує знімок кефів і рішення. Повторний знімок того самого прогнозу не допускається (без вибору «кращого» кефа)."""
    v = load(log_path)
    if v["odds"].get(p["pred_id"]):
        raise ValueError(f"{p['pred_id']}: знімок кефів уже є, повторний не записується")
    if str(payload.get("fixtureId")) != str(p["fixture_id"]):
        raise ValueError(f"fixtureId відповіді {payload.get('fixtureId')} ≠ {p['fixture_id']}")
    st = status_of(payload)
    quotes = superbet_quotes(payload, mk, fetched_ts)
    ref = pinnacle_reference(payload, mk)
    raw_full = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    rel, sha = _save_raw(run_id, "odds_" + str(p["fixture_id"]), _trim_payload(payload))
    dec = decide(ctx, p, quotes, ref, st, fetched_ts, now)
    ml = quotes.get("ml")
    winner_implied = None
    if ml:
        a, b, mg = devig(ml["p1"], ml["p2"], "power")
        winner_implied = {"p1_raw": 1 / ml["p1"], "p2_raw": 1 / ml["p2"], "p1_power": a, "p2_power": b, "margin": mg,
                          "note": "довідково: ринок переможця не є стратегією, EV не рахується"}
    data = {"pred_id": p["pred_id"], "pred_hash": p.get("_hash"), "fixture_id": p["fixture_id"], "run_id": run_id, "bookmaker": DECISION_BOOK,
            "fetched_at": _iso(fetched_ts), "fetched_ts": fetched_ts, "lead_min": round((p["start_ts"] - fetched_ts) / 60.0, 1),
            "status_at_odds": st, "status_raw": {k: payload.get(k) for k in ("statusId", "statusName", "trueStartTime", "trueEndTime", "updatedAt", "startTime")},
            "quotes": quotes, "winner_implied": winner_implied, "fair_reference": ref, "decision": dec,
            "raw": rel, "raw_trimmed_sha256": sha, "raw_full_sha256": hashlib.sha256(raw_full.encode("utf-8")).hexdigest(),
            "src": {"odds": "OddsPapi /v4/odds, лише superbet.pl", "fair": "pinnacle (довідка, B1)", "decision": "core_match + analyze_match (чинні правила)"}}
    return append("odds", data, log_path)


# ---------- факти ----------
def _set_done(a, b, last, mtb):
    hi, lo = max(a, b), min(a, b)
    if last and mtb and ((hi >= 10 and hi - lo >= 2) or (hi, lo) == (1, 0)):
        return True
    return (hi == 6 and lo <= 4) or (hi == 7 and lo in (5, 6))


def facts_from_sets(pred, sets, source, sets_won=None):
    """sets: [(геймів p1, геймів p2)] в орієнтації джерела (p1 прогнозу = participant1). -> факт або None, якщо сетів немає."""
    if not sets:
        return None
    mtb = pred.get("category") == "ITF Women"
    w1 = sum(1 for a, b in sets if a > b)
    w2 = sum(1 for a, b in sets if b > a)
    complete = max(w1, w2) == 2 and all(_set_done(a, b, i == 2, mtb) for i, (a, b) in enumerate(sets)) and len(sets) <= 3
    if sets_won is not None and tuple(sets_won) != (w1, w2):
        complete = False
    win1 = w1 > w2
    score = " ".join(f"{a}-{b}" if win1 else f"{b}-{a}" for a, b in sets)
    ps = parse_score(score, mtb) if complete else None
    return {"pred_id": pred["pred_id"], "source": source, "sets": [list(s) for s in sets], "winner": pred["p1"] if win1 else pred["p2"],
            "winner_side": "p1" if win1 else "p2", "score_winner_first": score, "total_games": ps[0] if ps else None, "complete": bool(complete and ps),
            "void": False, "note": "" if complete else "матч не дограно або рахунок неповний (зняття?): у метрики не входить"}


def facts_from_scores(pred, payload):
    per = ((payload or {}).get("scores") or {})
    per = per.get("periods", per) if isinstance(per, dict) else {}
    sets = []
    for k in ("p1", "p2", "p3", "p4", "p5"):
        s = per.get(k)
        if not isinstance(s, dict):
            break
        try:
            sets.append((int(s["participant1Score"]), int(s["participant2Score"])))
        except (KeyError, TypeError, ValueError):
            return None
    r = per.get("result") or per.get("fulltime")
    sw = (int(r["participant1Score"]), int(r["participant2Score"])) if isinstance(r, dict) and r.get("participant1Score") is not None else None
    return facts_from_sets(pred, sets, "oddspapi:/v4/scores", sw)


def settle(now=None, use_oddspapi=False, include_itf=False, max_req=10, use_base=False, log_path=None, run_id=None, out=print):
    """Факти для завершених матчів. OddsPapi /v4/scores платний (1 запит) і для ITF Women факту не дає (перевірено: 404),
    тому за замовчуванням лише WTA. База (--base) — якщо data/ поповнено штатними засобами. Повертає кількість записаних фактів."""
    now = time.time() if now is None else now
    run_id = run_id or "S" + datetime.datetime.fromtimestamp(now, datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    v = load(log_path)
    open_ = [p for pid, p in v["preds"].items() if pid not in v["results"] and p["start_ts"] < now - SETTLE_AFTER_S]
    done = 0
    if use_base and open_:
        idx = defaultdict(list)
        for m in load_matches():
            if m["tour"] == "W":
                idx[frozenset((norm_name(m["w"]), norm_name(m["l"])))].append(m)
        for p in open_:
            d0 = datetime.datetime.fromtimestamp(p["start_ts"], datetime.timezone.utc).date()
            for m in idx.get(frozenset((norm_name(p["p1"]), norm_name(p["p2"]))), []):
                md = datetime.date(m["date"] // 10000, m["date"] // 100 % 100, m["date"] % 100)
                if not (0 <= (d0 - md).days <= 7):
                    continue
                win1 = norm_name(m["w"]) == norm_name(p["p1"])
                sets = [(a, b) if win1 else (b, a) for a, b in (m["sets"] or [])]
                fx = facts_from_sets(p, sets, "base:data/") if sets else {"pred_id": p["pred_id"], "source": "base:data/", "sets": [], "winner": m["w"],
                                                                         "winner_side": "p1" if win1 else "p2", "score_winner_first": "", "total_games": None,
                                                                         "complete": False, "void": False, "note": "у базі без дограного рахунку"}
                if m["ret"]:
                    fx.update(complete=False, total_games=None, note="зняття (RET): у метрики не входить")
                fx["fetched_at"] = _iso(time.time())
                append("result", fx, log_path)
                v["results"][p["pred_id"]] = fx
                done += 1
                break
    if use_oddspapi:
        todo = [p for p in open_ if p["pred_id"] not in v["results"] and (include_itf or p["category"] != "ITF Women")]
        acc = account()
        n = _budget(acc, max_req)
        out(f"OddsPapi /v4/scores: кандидатів {len(todo)}, дозволено запитів {n} (квота: {acc})")
        for p in todo[:n]:
            try:
                payload = OP._op_get("scores", fixtureId=p["fixture_id"])
            except OP.OddsApiError as e:
                out(f"   {p['pred_id']}: {str(e)[:100]}")
                continue
            fx = facts_from_scores(p, payload)
            if fx is None:
                out(f"   {p['pred_id']}: сетів у відповіді немає")
                continue
            fx["raw"], fx["raw_sha256"] = _save_raw(run_id, "scores_" + p["fixture_id"], payload)
            fx["fetched_at"] = _iso(time.time())
            append("result", fx, log_path)
            v["results"][p["pred_id"]] = fx
            done += 1
    return done


def settle_manual(pid, score=None, winner=None, void=False, ret=False, note="", log_path=None, fix=False):
    """Факт вручну (наприклад, зі сторінки Flashscore): рахунок з боку переможниці. fix=True — явне виправлення вже записаного факту (окремим записом)."""
    v = load(log_path)
    p = v["preds"].get(pid)
    if p is None:
        raise ValueError(f"прогнозу {pid} немає")
    if pid in v["results"] and not fix:
        raise ValueError(f"{pid}: факт уже записано ({v['results'][pid]['source']}); виправлення лише з --fix і причиною")
    if fix and not note:
        raise ValueError("виправлення потребує причини (--note)")
    if void:
        fx = {"pred_id": pid, "source": "manual", "sets": [], "winner": None, "winner_side": None, "score_winner_first": "", "total_games": None,
              "complete": False, "void": True, "note": note or "void"}
    else:
        side = {"p1": "p1", "p2": "p2", norm_name(p["p1"]): "p1", norm_name(p["p2"]): "p2"}.get(norm_name(winner or "") if winner not in ("p1", "p2") else winner)
        if side is None:
            raise ValueError("--winner: p1, p2 або ім'я однієї з гравчинь")
        sets = []
        for tok in (score or "").split():
            a, b = tok.replace(":", "-").split("-")[:2]
            a, b = int(a.split("(")[0]), int(b.split("(")[0])
            sets.append((a, b) if side == "p1" else (b, a))
        fx = facts_from_sets(p, sets, "manual")
        if fx is None:
            raise ValueError("--score: рахунок по сетах з боку переможниці, напр. '6-2 6-3'")
        if fx["winner_side"] != side:
            raise ValueError("рахунок не узгоджується з переможницею")
        if ret:
            fx.update(complete=False, total_games=None, note="зняття (RET): у метрики не входить")
        if note:
            fx["note"] = (fx["note"] + "; " if fx["note"] else "") + note
    fx["fetched_at"] = _iso(time.time())
    return append("result_fix" if fix else "result", fx, log_path)


# ---------- CLV ----------
def clv_fetch(now=None, max_req=10, log_path=None, run_id=None, out=print):
    """Закриття Superbet і Pinnacle з БЕЗКОШТОВНОГО /v4/historical-odds для прогнозів зі знімком кефів. Записи після старту відкидаються (oddshist.convert)."""
    from .oddshist import convert
    now = time.time() if now is None else now
    run_id = run_id or "C" + datetime.datetime.fromtimestamp(now, datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    v = load(log_path)
    todo = [pid for pid, snaps in v["odds"].items() if pid not in v["clv"] and snaps[0]["decision"].get("markets")
            and v["preds"][pid]["start_ts"] < now - 1800]
    mk = OP._op_markets()
    done = 0
    for pid in todo[:max_req]:
        p, snap = v["preds"][pid], v["odds"][pid][0]
        try:
            payload = OP._op_get("historical-odds", _free=True, fixtureId=p["fixture_id"], bookmakers=f"{DECISION_BOOK},{FAIR_PRICE_BOOK}")
        except OP.OddsApiError as e:
            out(f"   {pid}: {str(e)[:100]}")
            continue
        lines = {float(m["line"]) for m in snap["decision"]["markets"]}
        obs, st = convert(payload, p["fixture_id"], {"start_ts": p["start_ts"]}, mk, books=(DECISION_BOOK, FAIR_PRICE_BOOK), lines={norm_line(x) for x in lines})
        rows = []
        for m in snap["decision"]["markets"]:
            L = norm_line(m["line"])
            close = {}
            for book in (DECISION_BOOK, FAIR_PRICE_BOOK):
                for sel in ("under", "over"):
                    ser = [o for o in obs if o["book"] == book and o["market"] == "U" and o["line"] == L and o["sel"] == sel]
                    if ser:
                        last = max(ser, key=lambda o: o["obs_ts"])
                        close[(book, sel)] = {"odds": last["odds"], "obs_ts": last["obs_ts"], "gap_min": round((p["start_ts"] - last["valid_until"]) / 60.0, 1)}
            sb = close.get((DECISION_BOOK, "under"))
            row = {"line": m["line"], "taken": m["odds"], "taken_at": snap["fetched_at"], "superbet_close": sb, "pinnacle_close_under": close.get((FAIR_PRICE_BOOK, "under")),
                   "pinnacle_close_over": close.get((FAIR_PRICE_BOOK, "over"))}
            if sb:
                row["clv_superbet"] = m["odds"] / sb["odds"] - 1.0
                row["close_confirmed"] = sb["gap_min"] * 60 <= CLOSE_GAP_S
            pu, po = row["pinnacle_close_under"], row["pinnacle_close_over"]
            if pu and po:
                fair_u = devig(pu["odds"], po["odds"], "power")[0]
                row["pinnacle_fair_under"] = fair_u
                row["clv_vs_pinnacle_fair"] = m["odds"] * fair_u - 1.0
            rows.append(row)
        rel, sha = _save_raw(run_id, "hist_" + p["fixture_id"], payload)
        append("clv", {"pred_id": pid, "rows": rows, "stats": st, "raw": rel, "raw_sha256": sha, "fetched_at": _iso(time.time()),
                       "src": "OddsPapi /v4/historical-odds (безкоштовний), лише записи до планового старту"}, log_path)
        done += 1
    return done


# ---------- метрики ----------
def _ll(p, y):
    p = min(max(p, 1e-6), 1 - 1e-6)
    return -(y * math.log(p) + (1 - y) * math.log(1 - p))


def score_set(pairs):
    """pairs: [(p, y)] -> n, accuracy, Brier (±1.96·SE), log loss, середнє p, частота."""
    n = len(pairs)
    if not n:
        return {"n": 0}
    br = [(p - y) ** 2 for p, y in pairs]
    mb = sum(br) / n
    sd = math.sqrt(sum((b - mb) ** 2 for b in br) / (n - 1)) if n > 1 else 0.0
    return {"n": n, "accuracy": sum(1 for p, y in pairs if (p >= 0.5) == bool(y)) / n, "brier": mb, "brier_ci95": 1.96 * sd / math.sqrt(n),
            "logloss": sum(_ll(p, y) for p, y in pairs) / n, "mean_p": sum(p for p, _ in pairs) / n, "freq": sum(y for _, y in pairs) / n}


def calibration(pairs, edges=(0.5, 0.6, 0.7, 0.8, 0.9, 1.0001)):
    """Калібровка ймовірності фаворитки (p ≥ 0.5 після віддзеркалення)."""
    out = []
    fav = [(p, y) if p >= 0.5 else (1 - p, 1 - y) for p, y in pairs]
    for lo, hi in zip(edges, edges[1:]):
        b = [(p, y) for p, y in fav if lo <= p < hi]
        if b:
            out.append({"bin": f"{lo:.0%}–{min(hi, 1):.0%}", "n": len(b), "pred": sum(p for p, _ in b) / len(b), "fact": sum(y for _, y in b) / len(b)})
    return out


def build_report(v):
    """Числа звіту з журналу. Прогнози різних класів (PRE_CONFIRMED / PRE_UNCONFIRMED) не змішуються."""
    preds = list(v["preds"].values())
    rep = {"ledger": {"ok": v["ok"], "msg": v["msg"], "records": v["n"]}, "runs": len(v["runs"]),
           "predictions": len(preds), "by_timing": Counter(p["timing"] for p in preds), "by_category": Counter(p["category"] for p in preds),
           "by_dq": Counter(p["model"]["dq"]["status"] for p in preds), "selected_no_odds": sum(1 for p in preds if p["model"]["selected_no_odds"]),
           "verdicts": Counter(p["model"]["verdict_no_odds"] for p in preds)}
    reasons = Counter()
    for p in preds:
        for c in p["model"]["dq"]["reasons"]:
            reasons[f"{c[1]}:{c[0]}"] += 1
    rep["dq_reasons"] = reasons
    rep["run_counts"] = Counter()
    for r in v["runs"]:
        rep["run_counts"].update(r.get("counts") or {})
    # кефи
    snaps = [s[0] for s in v["odds"].values()]
    rep["odds"] = {"snapshots": len(snaps), "superbet_available": sum(1 for s in snaps if s["quotes"]["available"]),
                   "target_lines": sum(1 for s in snaps if any(t["in_target"] for t in s["quotes"]["totals"])),
                   "status_at_odds": Counter(s["status_at_odds"] for s in snaps), "ev_computed": sum(1 for s in snaps if s["decision"]["ev_computed"]),
                   "bet_by_rules": sum(1 for s in snaps if s["decision"]["decision"] == "BET"), "strategy_pass": sum(1 for s in snaps if s["decision"].get("strategy_pass")),
                   "quote_age_min": sorted(t.get("quote_age_min") for s in snaps for t in s["quotes"]["totals"] if t["in_target"] and t.get("quote_age_min") is not None),
                   "lead_min": sorted(s["lead_min"] for s in snaps)}
    # узгодженість EV: перерахунок з записаних p, кефа і податку
    mism, checked = 0, 0
    for s in snaps:
        for m in s["decision"].get("markets", []):
            checked += 1
            if abs(ev_formula(m["p_model"], m["odds"], s["decision"]["tax"], m["p_push"]) - m["ev_model"]) > 1e-9:
                mism += 1
    rep["ev_check"] = {"checked": checked, "mismatch": mism}
    # факти й метрики
    res = {pid: final_result(v, pid) for pid in v["preds"] if final_result(v, pid)}
    rep["results"] = {"settled": len(res), "complete": sum(1 for r in res.values() if r["complete"]), "void_or_incomplete": sum(1 for r in res.values() if not r["complete"]),
                      "by_source": Counter(r["source"] for r in res.values())}
    metrics = {}
    for tm in (T_CONF, T_UNCONF):
        grp = [p for p in preds if p["timing"] == tm and p["pred_id"] in res and res[p["pred_id"]]["complete"]]      # знялись/void не входять
        if not grp:
            continue
        win = [(p["model"]["p1_win"], 1 if res[p["pred_id"]]["winner_side"] == "p1" else 0) for p in grp]
        elo = [(p["model"]["elo"]["p1_win"], y) for p, (_, y) in zip(grp, win)]
        fav_won = [1 if res[p["pred_id"]]["winner"] == p["model"]["fav"] else 0 for p in grp]
        m = {"winner": score_set(win), "winner_elo_baseline": score_set(elo), "calibration": calibration(win), "fav_by_games_share_won": sum(fav_won) / len(fav_won)}
        tot = {}
        comp = grp
        for L in CORE_LINES:
            k = f"{L:g}"
            tot[k] = score_set([(p["model"]["p_under"][k], 1 if res[p["pred_id"]]["total_games"] < L else 0) for p in comp])
        m["totals_under"] = tot
        for key, fn in (("by_category", lambda p: p["category"]), ("by_tournament", lambda p: p["tournament"]), ("by_dq", lambda p: p["model"]["dq"]["status"]),
                        ("by_selected", lambda p: "відібрано" if p["model"]["selected_no_odds"] else "не відібрано")):
            sl = defaultdict(list)
            for p, pr in zip(grp, win):
                sl[fn(p)].append(pr)
            m[key] = {k: score_set(x) for k, x in sl.items()}
        mkt = []                                       # той самий піднабір: модель проти ринку Superbet без маржі
        for p, (pp, y) in zip(grp, win):
            s = (v["odds"].get(p["pred_id"]) or [None])[0]
            if s and s.get("winner_implied") and s["status_at_odds"] == PRE:
                mkt.append((pp, s["winner_implied"]["p1_power"], y))
        if mkt:
            m["model_vs_superbet_winner"] = {"model": score_set([(a, y) for a, _, y in mkt]), "market": score_set([(b, y) for _, b, y in mkt])}
        metrics[tm] = m
    rep["metrics"] = metrics
    # стратегія: ROI лише за рішенням BET і підтвердженим статусом
    bets = []
    for pid, sn in v["odds"].items():
        s = sn[0]
        r = res.get(pid)
        if s["decision"]["decision"] != "BET" or not r:
            continue
        ch = next((m for m in s["decision"]["markets"] if m["decision"] == "BET"), None)
        if ch is None:
            continue
        if not r["complete"]:
            bets.append({"pred_id": pid, "outcome": "unsettled", "profit": 0.0})
            continue
        won = r["total_games"] < ch["line"]
        bets.append({"pred_id": pid, "line": ch["line"], "odds": ch["odds"], "outcome": "W" if won else "L",
                     "profit": ch["odds"] * (1 - s["decision"]["tax"]) - 1.0 if won else -1.0, "strategy_pass": s["decision"].get("strategy_pass")})
    st = [b for b in bets if b["outcome"] in ("W", "L")]
    rep["strategy"] = {"bets": len(bets), "settled": len(st), "roi": (sum(b["profit"] for b in st) / len(st)) if st else None, "list": bets}
    rep["clv"] = [dict(r, pred_id=pid) for pid, c in v["clv"].items() for r in c["rows"]]
    return rep


def _f(x, fmt="{:.3f}"):
    return "—" if x is None else fmt.format(x)


def render(rep):
    o = [f"B5 — проспективна перевірка (ДІАГНОСТИКА, не Paper Trading). Журнал: {rep['ledger']['msg']}",
         f"Запусків збору: {rep['runs']}; прогнозів: {rep['predictions']} {dict(rep['by_timing'])}; категорії {dict(rep['by_category'])}",
         f"Data Quality: {dict(rep['by_dq'])}; причини: {dict(rep['dq_reasons'].most_common(8))}",
         f"Відбір моделі без кефів: {rep['selected_no_odds']} з {rep['predictions']}; вердикти {dict(rep['verdicts'])}",
         f"Відсіяно в запусках: {dict(rep['run_counts'])}"]
    od = rep["odds"]
    o.append(f"Кефи Superbet: знімків {od['snapshots']}, Superbet є {od['superbet_available']}, з лініями 13.5–18.5 {od['target_lines']}; статус у момент кефа {dict(od['status_at_odds'])}; "
             f"EV пораховано {od['ev_computed']}; BET за правилами analyze {od['bet_by_rules']}; + основна сітка підтверджена (стратегія Paper Trading) {od['strategy_pass']}")
    if od["quote_age_min"]:
        q = od["quote_age_min"]
        o.append(f"   вік котирування (від останньої зміни ціни до отримання), хв: медіана {q[len(q) // 2]}, макс {q[-1]}; до старту при отриманні, хв: {od['lead_min']}")
    o.append(f"Перевірка EV (перерахунок формулою проєкту): ринків {rep['ev_check']['checked']}, розбіжностей {rep['ev_check']['mismatch']}")
    r = rep["results"]
    o.append(f"Факти: {r['settled']} (дограно {r['complete']}, не дограно/void {r['void_or_incomplete']}); джерела {dict(r['by_source'])}")
    for tm, m in rep["metrics"].items():
        w = m["winner"]
        o.append(f"\n[{tm}] переможець: n={w['n']}, accuracy {_f(w.get('accuracy'), '{:.1%}')}, Brier {_f(w.get('brier'), '{:.4f}')} ±{_f(w.get('brier_ci95'), '{:.4f}')}, "
                 f"log loss {_f(w.get('logloss'))}; Elo-база: Brier {_f(m['winner_elo_baseline'].get('brier'), '{:.4f}')}; фаворитка за часткою геймів виграла {m['fav_by_games_share_won']:.1%}")
        for c in m["calibration"]:
            o.append(f"   калібровка {c['bin']}: n={c['n']}, прогноз {c['pred']:.1%}, факт {c['fact']:.1%}")
        for k, s in m["totals_under"].items():
            if s["n"]:
                o.append(f"   менше {k}: n={s['n']}, прогноз {s['mean_p']:.1%} → факт {s['freq']:.1%}, Brier {s['brier']:.4f}, log loss {s['logloss']:.3f}")
        for key in ("by_category", "by_dq", "by_selected"):
            o.append(f"   {key}: " + "; ".join(f"{k}: n={s['n']}, Brier {_f(s.get('brier'), '{:.4f}')}" for k, s in m[key].items()))
        if m.get("model_vs_superbet_winner"):
            mm = m["model_vs_superbet_winner"]
            o.append(f"   той самий піднабір, переможець: модель Brier {_f(mm['model'].get('brier'), '{:.4f}')} проти Superbet без маржі {_f(mm['market'].get('brier'), '{:.4f}')} (n={mm['model']['n']})")
        if w["n"] < 100:
            o.append(f"   ⚠ вибірка {w['n']} < 100: статистичні висновки ненадійні")
    s = rep["strategy"]
    o.append(f"\nСтратегія (BET за чинними правилами, підтверджений статус): ставок {s['bets']}, розраховано {s['settled']}, ROI {_f(s['roi'], '{:+.1%}')}"
             + (" — вибірка замала для висновків" if s["settled"] < 100 else ""))
    if rep["clv"]:
        c = [x["clv_superbet"] for x in rep["clv"] if x.get("clv_superbet") is not None]
        o.append(f"CLV (Superbet: взятий/закриття − 1): n={len(c)}, середнє {_f(sum(c) / len(c) if c else None, '{:+.2%}')}")
    return "\n".join(o)


# ---------- команди ----------
def b5_collect_cmd(a):
    fx = None
    if a.fixtures_file:
        with open(a.fixtures_file, encoding="utf-8") as f:
            fx = OP._op_list(json.load(f), "fixtures")
    s = collect(horizon_h=a.horizon_h, max_odds=a.max_odds, fetch_odds=not a.no_odds, fixtures=fx)
    c = s.get("counts", {})
    print(f"B5 запуск {s['run_id']}: розклад {s['requests']['fixtures']} запит(ів), кефів {s['requests']['odds']}; квота до {s['account_before']}, після {s.get('account_after')}")
    print("Підрахунки: " + ", ".join(f"{k}={v}" for k, v in sorted(c.items())))
    if s.get("odds"):
        print(f"Кефи: черга {s['odds']['queue']}, дозволено {s['odds']['allowed']}, отримано {s['odds']['fetched']}" + (f"; помилки: {s['odds']['errors']}" if s["odds"]["errors"] else ""))
    print("Записано в b5_log.jsonl (журнали змагання, книги кефів і core_log не змінювались).")


def b5_settle_cmd(a):
    if a.pred:
        r = settle_manual(a.pred, a.score, a.winner, a.void, a.ret, a.note or "", fix=a.fix)
        print(f"Факт записано: #{r['seq']} {a.pred}")
        return
    n = settle(use_oddspapi=a.oddspapi, include_itf=a.include_itf, max_req=a.max, use_base=a.base)
    v = load()
    open_ = [p for pid, p in v["preds"].items() if pid not in v["results"] and p["start_ts"] < time.time() - SETTLE_AFTER_S]
    print(f"Записано фактів: {n}. Без факту (матч мав завершитись): {len(open_)}")
    for p in open_[:60]:
        fs = f" https://www.flashscore.com/match/{p['flashscore_id']}/" if p.get("flashscore_id") else ""
        print(f"   {p['pred_id']} | {p['start_utc']} | {p['category']} {p['tournament']} | {p['p1']} — {p['p2']}{fs}")
    if open_:
        print("Вручну: b5-settle --pred ID --winner p1|p2 --score \"6-2 6-3\" (рахунок з боку переможниці) | --ret | --void")


def b5_clv_cmd(a):
    if not a.fetch:
        v = load()
        print(f"Знімків кефів: {len(v['odds'])}, з CLV: {len(v['clv'])}. Запит /v4/historical-odds безкоштовний: додай --fetch.")
        return
    print(f"CLV записано: {clv_fetch(max_req=a.max)}")


def b5_report_cmd(a):
    rep = build_report(load())
    print(render(rep))
    if a.json:
        from .expguard import check_out_path
        check_out_path(a.json, "--json")
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(rep, f, ensure_ascii=False, indent=1, default=str)
        print(f"JSON: {a.json}")


def b5_verify_cmd(a):
    v = load()
    bad = []
    for rec in _ledger.read_ledger(B5_LOG):
        d = rec.get("data") or {}
        for kp, ks in (("raw", "raw_trimmed_sha256"), ("raw", "raw_sha256"), ("fixtures_raw", "fixtures_sha256")):
            if d.get(kp) and d.get(ks):
                p = os.path.join(HERE, d[kp])
                if not os.path.exists(p):
                    bad.append(f"#{rec['seq']}: немає {d[kp]}")
                    continue
                with open(p, encoding="utf-8") as f:
                    if hashlib.sha256(f.read().encode("utf-8")).hexdigest() != d[ks]:
                        bad.append(f"#{rec['seq']}: {d[kp]} змінено")
    print(f"Журнал B5: {v['msg']}; сирих файлів з розбіжностями: {len(bad)}")
    for b in bad[:20]:
        print("   " + b)
    if not v["ok"] or bad:
        sys.exit(1)

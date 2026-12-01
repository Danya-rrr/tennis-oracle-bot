"""Apify: results/schedule (tagadanar), backfill (crawlplant), fill (sports-odds-lab)."""
import argparse, csv, datetime, http.client, json, math, os, re, sys, urllib.request, urllib.error, urllib.parse
from collections import defaultdict

from .. import model
from ..config import (APIFY_CAP_MARGIN, APIFY_MATCH_USD, APIFY_START_USD, CORE_MIN_SHARE, DATA_DIR, FAV_MIN_N, FILL_MIN_SHARE,
                      FILL_STALE_DAYS, HERE, MODEL_FILE)
from ..core.match import _core_index, core_ctx, core_match, core_resolve_fs
from ..core.state import NoCore, _dstr, _me
from ..data import load_matches
from .flashscore import _FS_LAST, _fs_index, _fs_resolve, import_flashscore_cmd
from ..model import build, build_or_skip, load_model
from ..util import _ascii, _days, _item_when, _surf_norm, _truthy, load_items, redact


# ---------- поповнення бази: результати в колонках Sackmann (Apify crawlplant/tennis-match-dataset) ----------
# Джерело - публічні сторінки Flashscore, які актор віддає в колонках Jeff Sackmann (ті самі, що в data/*.csv).
# Ціна за прайсом актора (13.11.2026): $0.001 за матч на тарифі FREE. Кожен запуск має стелю витрат (maxTotalChargeUsd).
CP_ACTOR = "crawlplant~tennis-match-dataset"
CP_PRICE = 0.001
CP_TOURS = ["itf-women", "wta", "challenger-women"]
CP_PER_MONTH = {"itf-women": 3200, "wta": 330, "challenger-women": 130, "itf-men": 4500, "atp": 360, "challenger-men": 450}
CP_SEEN = os.path.join(DATA_DIR, ".cp_seen")
CP_LAST_RUN = os.path.join(DATA_DIR, ".cp_last_run")
APIFY_BASE = os.environ.get("APIFY_BASE", "https://api.apify.com/v2").rstrip("/")
CP_POLL = float(os.environ.get("ITF_CP_POLL", "15"))


def _apify_token():
    token = os.environ.get("APIFY_TOKEN", "").strip()
    if not token and os.path.exists(TOKEN_FILE):
        token = open(TOKEN_FILE).read().strip()
    if not token:
        sys.exit("Потрібен токен Apify. Візьми його на console.apify.com -> Settings -> API & Integrations і збережи:\n"
                 f'  read -s -P "Токен: " t; echo $t > {TOKEN_FILE}; chmod 600 {TOKEN_FILE}; set -e t')
    return token


_AMBIGUOUS_RUN = ("\nЗапуск міг уже початись (і платитись): перевір console.apify.com -> Runs, перш ніж запускати знову; "
                  "запуск backfill дочитує backfill --run <id>")


def _apify_call(method, path, token, body=None, params=None, timeout=120, idempotent=True):
    """idempotent=False (запуск платного актора): повтор лише тоді, коли запит точно не виконано (429, немає з'єднання).
    Після 5xx чи обриву відповіді запуск міг уже початись: повтор запустив би ще один платний запуск."""
    url = APIFY_BASE + "/" + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, method=method,
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + token})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            txt = redact(e.read().decode("utf-8", "ignore"), token)[:300]
            if e.code in ((429, 500, 502, 503, 504) if idempotent else (429,)) and attempt < 3:
                import time as _t
                _t.sleep(5 * (attempt + 1))
                continue
            sys.exit(f"Apify відповів помилкою {e.code}: {txt}" + (_AMBIGUOUS_RUN if not idempotent and e.code >= 500 else ""))
        except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as e:
            sent = not isinstance(e, urllib.error.URLError)      # URLError — збій до відповіді (з'єднання, надсилання запиту)
            if not idempotent and sent:
                sys.exit(redact(f"Немає відповіді від Apify: {e}", token) + _AMBIGUOUS_RUN)
            if attempt < 3:
                import time as _t
                _t.sleep(5 * (attempt + 1))
                continue
            sys.exit(f"Немає зв'язку з Apify: {getattr(e, 'reason', e)}")


def _cp_run(inp, token, max_usd, wait_min=240, quiet=False, actor=None):
    """Запускає актор асинхронно зі стелею витрат і чекає завершення. -> дані запуску (status, defaultDatasetId, usageTotalUsd)."""
    import time as _t
    r = _apify_call("POST", f"acts/{actor or CP_ACTOR}/runs", token, inp, {"maxTotalChargeUsd": f"{max_usd:.2f}"}, idempotent=False)
    run = r.get("data") or {}
    rid = run.get("id")
    if not rid:
        sys.exit(redact(f"Apify не повернув номер запуску: {r}", token)[:240])
    try:
        with open(CP_LAST_RUN, "w") as f:
            f.write(rid)
    except OSError:
        pass
    if not quiet:
        how = (f"дочитати: {_me()} backfill --run {rid}" if (actor or CP_ACTOR) == CP_ACTOR
               else "дані запуску — у console.apify.com -> Runs (backfill --run їх не імпортує)")
        print(f"Запуск Apify {rid} (стеля витрат ${max_usd:.2f}). Якщо обірветься, {how}")
    t0, last = _t.time(), 0
    while True:
        st = run.get("status")
        if st in ("SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"):
            return run
        if _t.time() - t0 > wait_min * 60:
            sys.exit(f"Запуск {rid} іде довше {wait_min} хв. Він працює далі в Apify; пізніше: {_me()} backfill --run {rid}")
        _t.sleep(CP_POLL)
        run = (_apify_call("GET", f"actor-runs/{rid}", token) or {}).get("data") or {}
        if not quiet and _t.time() - last > 60:
            last = _t.time()
            print(f"  … {run.get('status')}, {int((_t.time() - t0) / 60)} хв, витрачено ≈ ${float(run.get('usageTotalUsd') or 0):.2f}")


def _cp_warn(run, token):
    """Попередження актора з його звіту OUTPUT (наприклад, «база актора не відповідає»)."""
    kv = run.get("defaultKeyValueStoreId")
    if not kv:
        return []
    try:
        req = urllib.request.Request(f"{APIFY_BASE}/key-value-stores/{kv}/records/OUTPUT", headers={"Authorization": "Bearer " + token})
        with urllib.request.urlopen(req, timeout=60) as r:
            d = json.loads(r.read().decode("utf-8"))
        return [str(w) for w in (d.get("warnings") or [])]
    except (urllib.error.URLError, OSError, ValueError, AttributeError):
        return []


def _cp_explain(run, token, n):
    if n:
        return
    ws = _cp_warn(run, token)
    usd = float(run.get("usageTotalUsd") or 0)
    if any("did not answer" in w or "can't reach" in w for w in ws):
        print("⚠ Актор crawlplant зараз не може дістатися до своєї бази матчів, тому віддав 0 рядків. "
              f"За матчі нічого не списано (запуск ≈ ${usd:.2f}). Спробуй пізніше.")
    elif ws:
        print("⚠ Актор повідомив: " + " | ".join(ws)[:400])


def _cp_items(dataset_id, token):
    out, off = [], 0
    while True:
        page = _apify_call("GET", f"datasets/{dataset_id}/items", token, None, {"clean": "true", "format": "json", "offset": off, "limit": 5000}, timeout=300)
        if not isinstance(page, list) or not page:
            return out
        out += page
        off += len(page)
        if len(page) < 5000:
            return out


def _cp_known():
    """Імена жінок з бази (model.json): точні, без діакритики, і індекс для скорочених 'Bosio V.'."""
    if not os.path.exists(MODEL_FILE):
        return set(), {}, {}
    elo, _, pt = load_model()
    if model._CORE_RAW:
        _FS_LAST.update({"day": model._CORE_RAW["state"]["day"], "last": {p_: pr_[2] for p_, pr_ in model._CORE_RAW["state"]["prof"].items()}})
    known = {n for n in elo.n if pt.get(n, "W") == "W"}
    low = defaultdict(set)
    for n in known:
        low[_ascii(n).lower()].add(n)
    return known, {k: next(iter(v)) for k, v in low.items() if len(v) == 1}, _fs_index(elo, pt, "W")


def _cp_name(nm, known, low, idx, stat):
    """Ім'я з Flashscore -> як у базі. Пробує точний збіг, без діакритики, переставлені частини ('Bosio Victoria'), скорочене."""
    nm = re.sub(r"\s+", " ", str(nm or "")).strip()
    if not nm:
        return nm
    if nm in known:
        stat["як є"] += 1
        return nm
    k = _ascii(nm).lower()
    if k in low:
        stat["як є"] += 1
        return low[k]
    toks = nm.split()
    if len(toks) > 1 and re.match(r"^[^\W\d_]\.?$", toks[-1]):
        r_, ok = _fs_resolve(nm, idx) if idx else (nm, False)
        stat["скорочене, знайдено" if ok else "скорочене, нове"] += 1
        return r_
    for i in range(1, len(toks)):
        cand = toks[i:] + toks[:i]
        c = _ascii(" ".join(cand)).lower()
        if c in low:
            stat[f"переставлено:{i}"] += 1
            return low[c]
    stat["нове ім'я"] += 1
    return nm


def _cp_orient(nm, stat):
    """Нове ім'я в тому ж порядку, що й знайдені: якщо Flashscore пише 'Прізвище Ім'я', переставляємо, як у базі."""
    rot = [(int(k.split(":")[1]), v) for k, v in stat.items() if k.startswith("переставлено:")]
    if not rot:
        return nm
    i, n = max(rot, key=lambda x: x[1])
    if n <= stat.get("як є", 0):
        return nm
    toks = nm.split()
    if len(toks) < 2 or re.match(r"^[^\W\d_]\.?$", toks[-1]):
        return nm
    i = min(i, len(toks) - 1)
    return " ".join(toks[i:] + toks[:i])


def _cp_level(it):
    lv, tn, tour = str(it.get("tourney_level") or "").strip(), str(it.get("tourney_name") or "").strip(), str(it.get("tour") or "").lower()
    if "itf" in tour or re.match(r"^W\d", tn):
        m = re.search(r"\bW(\d{2,3})\b", tn) or re.match(r"^(\d{2,3})$", lv)
        return m.group(1) if m else (lv if lv[:1].isdigit() else "S")
    return lv


def _cp_import(items, from_day=None, label=""):
    """Записує результати актора в data/wta_matches_cp_*.csv без дублів з базою. -> кількість доданих."""
    os.makedirs(DATA_DIR, exist_ok=True)
    known, low, idx = _cp_known()
    if not known:
        print("⚠ model.json нема: імена не зіставляються з базою. Краще спочатку build.")
    seen = set(open(CP_SEEN).read().split()) if os.path.exists(CP_SEEN) else set()
    st, nst = defaultdict(int), defaultdict(int)
    rows = []
    for it in items:
        st["усього"] += 1
        tour = str(it.get("tour") or "").lower()
        if tour in ("atp", "itf-men", "challenger-men") or str(it.get("store") or "").lower().startswith("atp"):
            st["чоловіки (пропущено)"] += 1
            continue
        try:
            d = int(str(it.get("tourney_date") or "").replace("-", "")[:8])
        except ValueError:
            st["без дати"] += 1
            continue
        w0, l0, score = it.get("winner_name"), it.get("loser_name"), str(it.get("score") or "").strip()
        if not w0 or not l0 or not score:
            st["без імен або рахунку"] += 1
            continue
        mid = str(it.get("match_id") or "")
        if mid and mid in seen:
            st["вже імпортовані раніше"] += 1
            continue
        rows.append([it, d, _cp_name(w0, known, low, idx, nst), _cp_name(l0, known, low, idx, nst), score, mid])
    for r in rows:                       # нові імена в порядку бази і без діакритики, як у Sackmann
        for j in (2, 3):
            if r[j] not in known:
                r[j] = _ascii(_cp_orient(r[j], nst))
    lo = min((r[1] for r in rows), default=0)
    ex_pair, ex_tok = defaultdict(list), defaultdict(list)
    tk = lambda n: {t for t in re.sub(r"[^\w\s]", " ", _ascii(n).lower()).split() if len(t) > 2}
    for m in load_matches():             # що вже є в базі (Sackmann і імпорт із розкладу), щоб не рахувати матч двічі
        if m["date"] >= lo - 100 and m["tour"] == "W":
            ex_pair[frozenset((m["w"], m["l"]))].append(m["date"])
            for t in tk(m["w"]):
                ex_tok[t].append((m["date"], tk(m["w"]), tk(m["l"])))
    out, newp = [], set()
    for it, d, w, l, score, mid in rows:
        if any(abs(_days(d) - _days(x)) <= 10 for x in ex_pair.get(frozenset((w, l)), [])):
            st["вже є в базі"] += 1
            continue
        tw, tl = tk(w), tk(l)
        if any(abs(_days(d) - _days(x)) <= 10 and (a_ & tw) and (b_ & tl) for t in tw for x, a_, b_ in ex_tok.get(t, [])):
            st["вже є в базі (скорочене ім'я)"] += 1
            continue
        key = (frozenset((w, l)), d)
        if key in newp:
            st["дубль у відповіді"] += 1
            continue
        newp.add(key)
        if from_day and _days(d) < from_day - 7:
            st["раніше за початок"] += 1
            continue
        out.append([it.get("tourney_id", ""), it.get("tourney_name", ""), it.get("surface") or "", it.get("draw_size") or "", _cp_level(it), d,
                    it.get("match_num") or "", w, l, it.get("winner_rank") or "", it.get("loser_rank") or "", score, it.get("best_of") or 3,
                    str(it.get("round") or "").strip().upper(), it.get("winner_entry") or "", it.get("loser_entry") or "", mid])
        if mid:
            seen.add(mid)
        st["додано"] += 1
        st["з них кваліфікація"] += str(it.get("round") or "").strip().upper().startswith("Q")
    if out:
        from .. import expguard
        from ..util import atomic_new_csv
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        header = ["tourney_id", "tourney_name", "surface", "draw_size", "tourney_level", "tourney_date", "match_num", "winner_name", "loser_name",
                  "winner_rank", "loser_rank", "score", "best_of", "round", "winner_entry", "loser_entry", "match_id"]
        try:
            with expguard.import_scope("cp-import") as ctx:          # блокування, imports_log.jsonl, під час експерименту — класифікація M7
                n = 0
                while True:
                    fn = os.path.join(DATA_DIR, f"wta_matches_cp_{label or stamp}{'' if n == 0 else '_' + str(n)}.csv")
                    if not os.path.exists(fn):
                        expguard.guard_write("import", fn)
                        try:
                            with atomic_new_csv(fn, header, len(out)) as wr:     # .part -> перевірка -> публікація без перезапису
                                wr.writerows(sorted(out, key=lambda r: (r[5], r[1], r[13])))
                            break
                        except FileExistsError:
                            pass
                    n += 1
                expguard.register_new_file(ctx, fn, len(out))
        except expguard.ExperimentGuard as e:
            print("ІМПОРТ НЕ ВИКОНАНО (захист експерименту):", e)
            return 0
        with open(CP_SEEN, "w") as f:
            f.write("\n".join(sorted(seen)))
        print("Записано:", os.path.relpath(fn, HERE), f"({len(out)} матчів)")
    print("Підсумок:", ", ".join(f"{k} {v}" for k, v in st.items() if v))
    tot = sum(nst.values())
    if tot:
        print("Імена:", ", ".join(f"{k} {v}" for k, v in sorted(nst.items(), key=lambda x: -x[1])), f"(усього {tot})")
    return st["додано"]


def _cp_estimate(d0, d1, tours):
    months = max((d1 - d0 + 1) / 30.4, 0.1)
    n = int(sum(CP_PER_MONTH.get(t, 1000) for t in tours) * months)
    return n, n * CP_PRICE


def backfill_cmd(a):
    """Поповнити базу результатами за період (з кваліфікацією). Без --yes лише показує кошторис і нічого не витрачає."""
    today = datetime.date.today()
    def pday(s_, dflt):
        if not s_:
            return dflt
        s_ = str(s_).strip()
        if re.match(r"^-\d+$", s_):
            return today.toordinal() + int(s_)
        try:
            return datetime.date(int(s_[:4]), int(s_[5:7]), int(s_[8:10])).toordinal()
        except ValueError:
            sys.exit("Дата у форматі РРРР-ММ-ДД або -7 (сім днів тому)")
    if a.file:
        with open(a.file, encoding="utf-8") as f:
            items = json.load(f) if a.file.lower().endswith(".json") else list(csv.DictReader(f))
        added = _cp_import(items)
    elif a.run:
        token = _apify_token()
        run = (_apify_call("GET", f"actor-runs/{a.run}", token) or {}).get("data") or {}
        if run.get("status") not in ("SUCCEEDED", "ABORTED", "TIMED-OUT", "FAILED"):
            sys.exit(f"Запуск {a.run} ще йде ({run.get('status')}). Спробуй пізніше.")
        items = _cp_items(run["defaultDatasetId"], token)
        print(f"Запуск {a.run}: {run.get('status')}, матчів {len(items)}, витрачено ≈ ${float(run.get('usageTotalUsd') or 0):.2f}")
        added = _cp_import(items)
    else:
        d0 = pday(a.date_from, None)
        if d0 is None:
            last = _base_last_day()
            d0 = last - 7 if last else today.toordinal() - 30
        d1 = pday(a.date_to, today.toordinal())
        tours = a.tours or CP_TOURS
        if a.sample:
            d0, d1, n_est, usd = today.toordinal() - 14, today.toordinal(), 30, 30 * CP_PRICE
        else:
            n_est, usd = _cp_estimate(d0, d1, tours)
        mx = a.max or (30 if a.sample else int(n_est * 1.3) + 50)
        cap = round(max(mx * CP_PRICE * 1.6 + 0.02, 0.05), 2)
        print(f"Поповнення бази: {_dstr(d0)} – {_dstr(d1)}, тури: {', '.join(tours)}")
        print(f"Очікувано ≈ {n_est} матчів ≈ ${usd:.2f} (ціна ${CP_PRICE} за матч). Стеля: {mx} матчів, не більше ${cap:.2f}."
              + (" Плюс 5 матчів розкладу, щоб побачити його формат (≤ $0.03)." if a.sample else ""))
        if not a.yes:
            print(f"Нічого не запущено. Щоб запустити: {_me()} backfill --from {_dstr_iso(d0)} --to {_dstr_iso(d1)}" + (" --sample" if a.sample else "") + " --yes")
            return
        token = _apify_token()
        inp = {"sackmannFile": "matches", "years": [], "tours": tours, "dateFrom": _dstr_iso(d0), "dateTo": _dstr_iso(d1), "maxItems": mx}
        run = _cp_run(inp, token, cap)
        items = _cp_items(run["defaultDatasetId"], token) if run.get("defaultDatasetId") else []
        print(f"Готово: {run.get('status')}, матчів {len(items)}, витрачено ≈ ${float(run.get('usageTotalUsd') or 0):.2f}")
        _cp_explain(run, token, len(items))
        if not items:
            return
        if a.sample:
            _cp_sample_report(items)
            up = _cp_run({"sackmannFile": "upcoming", "years": [], "tours": ["itf-women"], "maxItems": 5}, token, 0.03, wait_min=15, quiet=True)
            ui = _cp_items(up["defaultDatasetId"], token) if up.get("defaultDatasetId") else []
            print(f"\nРозклад (upcoming), {len(ui)} матчів, поля: {', '.join(sorted(ui[0])) if ui else '-'}")
            for it in ui[:3]:
                print("  " + json.dumps({k: v for k, v in it.items() if v not in (None, "")}, ensure_ascii=False)[:400])
            return
        fn = os.path.join(DATA_DIR, f"cp_raw_{_dstr_iso(d0)}_{_dstr_iso(d1)}.json")
        with open(fn, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False)
        added = _cp_import(items, d0, f"{_dstr_iso(d0)}_{_dstr_iso(d1)}")
    if added and not a.no_build:
        print("Перебудова моделі (кілька хвилин)...")
        build_or_skip(a)
    elif added:
        print(f"Далі: {_me()} build")


def _cp_sample_report(items):
    """Пробний запуск: показує, як виглядають дані, і як імена лягають на базу. У базу нічого не пише."""
    known, low, idx = _cp_known()
    nst = defaultdict(int)
    rounds = defaultdict(int)
    print("\nПриклад рядків (як бот їх запише):")
    for i, it in enumerate(items):
        w, l = _cp_name(it.get("winner_name"), known, low, idx, nst), _cp_name(it.get("loser_name"), known, low, idx, nst)
        rounds[str(it.get("round") or "?")] += 1
        if i < 8:
            print(f"  {it.get('tourney_date')} | {str(it.get('tourney_name'))[:22]} | рівень {it.get('tourney_level')}→{_cp_level(it)} | {it.get('round')} | "
                  f"{it.get('winner_name')} → {w} | {it.get('loser_name')} → {l} | {it.get('score')} | tour={it.get('tour')}")
    print("Раунди:", ", ".join(f"{k} {v}" for k, v in sorted(rounds.items(), key=lambda x: -x[1])))
    print("Імена:", ", ".join(f"{k} {v}" for k, v in sorted(nst.items(), key=lambda x: -x[1])))
    print("Надішли цей вивід у чат: перед повним запуском перевіримо формат.")


def _base_last_day():
    ds = [m["date"] for m in load_matches() if m["tour"] == "W" and not m["fs"]]
    return _days(max(ds)) if ds else None


def _dstr_iso(day):
    return datetime.date.fromordinal(day).isoformat()


# ---------- матчі гравчинь-кандидаток (Apify sports-odds-lab/tennis-odds-results) ----------
# Ціна за прайсом актора (13.11.2026): $0.005 за матч на тарифі FREE. Разом із результатом приходять кефи на тотал геймів
# у всіх контор (відкриття і закриття) - їх бот складає в odds_history.csv для майбутньої перевірки на справжніх кефах.
SOL_ACTOR = "sports-odds-lab~tennis-odds-results"
SOL_PRICE = 0.005
SOL_PER_PLAYER = 30                      # приблизно матчів за сезон на гравчиню (для кошторису)
SOL_CACHE = os.path.join(DATA_DIR, ".sol_players.json")
SOL_ODDS = os.path.join(HERE, "odds_history.csv")


def _sol_cache():
    try:
        with open(SOL_CACHE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _sol_to_fs(it):
    """Рядок актора -> формат імпорту з Flashscore (той самий, що в auto), щоб пройти те саме зіставлення імен і відсів дублів."""
    st = str(it.get("status") or "").lower()
    if st not in ("finished", "retired") or str(it.get("format") or "SINGLES").upper() != "SINGLES":
        return None
    sets = it.get("sets") or []
    try:
        score = " ".join(f"{int(a)}-{int(b)}" for a, b in sets)
    except (TypeError, ValueError):
        return None
    w = it.get("winner")
    if w not in (1, 2) or not score:
        return None
    women = str(it.get("gender") or "").upper() == "WOMEN" or "WOMEN" in str(it.get("category") or "").upper()
    tn = re.sub(r"\s*\([^)]*\)\s*$", "", str(it.get("tournament") or ""))
    return {"isDoubles": False, "status": "finished", "statusDetail": "retired" if st == "retired" else "",
            "winner": "home" if w == 1 else "away", "matchId": str(it.get("matchId") or ""), "score": score,
            "homePlayer": it.get("player1") or "", "awayPlayer": it.get("player2") or "",
            "tour": "ITF Women" if women else "ITF Men", "tournamentCategory": str(it.get("category") or ""),
            "tournament": tn, "date": str(it.get("startTime") or "")[:10], "surface": str(it.get("surface") or ""),
            "isQualification": bool(it.get("qualification"))}


def _sol_save_odds(items):
    rows = []
    for it in items:
        for o in it.get("totalGamesOdds") or []:
            rows.append([str(it.get("startTime") or "")[:16], it.get("matchId", ""), re.sub(r"\s*\([^)]*\)\s*$", "", str(it.get("tournament") or "")),
                         int(bool(it.get("qualification"))), it.get("player1", ""), it.get("player2", ""), it.get("winner", ""), it.get("totalGames") or "",
                         o.get("bookmaker", ""), o.get("line", ""), o.get("openingUnder", ""), o.get("lastUnder", ""), o.get("openingOver", ""), o.get("lastOver", "")])
    if not rows:
        return 0
    seen = set()
    if os.path.exists(SOL_ODDS):
        with open(SOL_ODDS, newline="", encoding="utf-8") as f:
            seen = {(r.get("match_id"), r.get("book"), r.get("line")) for r in csv.DictReader(f)}
    new = not os.path.exists(SOL_ODDS)
    n = 0
    with open(SOL_ODDS, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["start", "match_id", "tournament", "qual", "p1", "p2", "winner", "total_games", "book", "line", "open_under", "close_under", "open_over", "close_over"])
        for r in rows:
            if (str(r[1]), str(r[8]), str(r[9])) not in seen:
                w.writerow(r)
                n += 1
    return n


def sol_fill(names, token, max_usd, years=None, quiet=False):
    """Завантажує матчі цих гравчинь за сезон(и) і додає в базу. -> (додано матчів, витрачено $)."""
    if not names:
        return 0, 0.0
    years = years or [str(datetime.date.today().year)]
    inp = {"mode": "players", "players": names, "years": years, "tours": ["ITF", "WTA", "CHALLENGER"], "formats": ["SINGLES"],
           "includeQualifying": True, "includeOdds": True, "markets": ["totalGames"], "includeRankings": False, "maxMatches": 0}
    run = _cp_run(inp, token, max_usd, wait_min=60, quiet=quiet, actor=SOL_ACTOR)
    items = _cp_items(run["defaultDatasetId"], token) if run.get("defaultDatasetId") else []
    usd = float(run.get("usageTotalUsd") or 0)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(os.path.join(DATA_DIR, f"sol_raw_{stamp}.json"), "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False)
    conv = [x for x in (_sol_to_fs(it) for it in items) if x]
    n_odds = _sol_save_odds(items)
    fn = os.path.join(DATA_DIR, f"sol_fs_{stamp}.json")
    with open(fn, "w", encoding="utf-8") as f:
        json.dump(conv, f, ensure_ascii=False)
    print(f"   отримано матчів {len(items)}, витрачено ≈ ${usd:.2f}; кефів на тотал записано {n_odds} (odds_history.csv)"
          + (f"; статус запуску {run.get('status')}" if run.get("status") != "SUCCEEDED" else ""))
    added = (import_flashscore_cmd(argparse.Namespace(file=fn)) or 0) if conv else 0
    if run.get("status") == "SUCCEEDED":     # збій/обрив запуску: гравчині не «свіжі», інакше _fill_pick пропустить їх на 21 день
        c = _sol_cache()
        today = datetime.date.today().isoformat()
        for nm in names:
            c[nm] = today
        with open(SOL_CACHE, "w", encoding="utf-8") as f:
            json.dump(c, f, ensure_ascii=False)
    return added, usd


def _fill_tier2(ev, stale_days):
    """Друга черга fill для пари нижче порогу розриву: чи варто оновити дані, і кого саме.
    Беремо пару, якщо в однієї з гравчинь застарілі (останній матч у базі старший за stale_days) або тонкі (< FAV_MIN_N матчів)
    дані, а частка геймів з поправкою на невизначеність рейтингів (дзеркально до песимістичної) дотягує до CORE_MIN_SHARE:
    тобто після оновлення пара може стати кандидатом. -> (оптимістична частка, [імена з бази, кого тягнути]) або None."""
    if not stale_days or stale_days <= 0:
        return None
    need = [S["name"] for S in (ev["F"], ev["D"]) if S["n"] < FAV_MIN_N or S["age"] is None or S["age"] > stale_days]
    if not need:
        return None
    u = ev["share"]
    hi = u + max(0.02, 0.5 * u * (1.0 - u) * math.sqrt(ev["F"]["var"] + ev["D"]["var"]))
    return (hi, need) if hi >= CORE_MIN_SHARE else None


def _fill_pick(items, budget_usd, fresh_days=21, min_share=FILL_MIN_SHARE, *, stale_days=FILL_STALE_DAYS):
    """Кого підтягувати. Перша черга: обидві гравчині з пар, де за базою вже видно розрив (частка геймів ≥ min_share),
    спершу найбільший розрив. Друга черга, на залишок бюджету: гравчині із застарілими чи тонкими даними з пар, які після
    оновлення можуть стати кандидатами (_fill_tier2), спершу найбільша оптимістична частка; stale_days=0 вимикає її.
    Пропускає тих, кого підтягували за останні fresh_days днів. -> (імена з розкладу, кошторис $)."""
    try:
        ctx = core_ctx()
    except NoCore:
        return [], 0.0
    _core_index(ctx)
    c = _sol_cache()
    today = datetime.date.today()
    recent = {n for n, d in c.items() if (today - datetime.date.fromisoformat(d)).days < fresh_days}
    pairs, extra = [], []
    for it in items:
        if _truthy(it.get("isDoubles")) or str(it.get("status", "")).lower() not in ("scheduled", "live", ""):
            continue
        tour_s = (str(it.get("tour", "")) + " " + str(it.get("tournamentCategory", ""))).lower()
        if not ("women" in tour_s or re.match(r"^\s*w\d", str(it.get("tournament", "")).lower())):
            continue
        h, w_ = str(it.get("homePlayer", "")).strip(), str(it.get("awayPlayer", "")).strip()
        if not h or not w_:
            continue
        n1, s1 = core_resolve_fs(h, ctx)
        n2, s2 = core_resolve_fs(w_, ctx)
        if n1 == n2:
            continue
        q = _truthy(it.get("isQualification")) or "qualif" in str(it.get("tournamentStage", "")).lower()
        _w, day, _wd = _item_when(it)
        try:
            ev = core_match(ctx, n1, n2, _surf_norm(it.get("surface")), day, q, s1, s2, lvl=str(it.get("tournament", "")))
        except SystemExit:
            continue
        if ev["share"] >= min_share:
            pairs.append((ev["share"], h, w_))
            continue
        t2 = _fill_tier2(ev, stale_days)
        if t2:
            sched = {n1: h, n2: w_}
            extra.append((t2[0], tuple(sched[n] for n in t2[1])))
    pairs.sort(reverse=True)
    extra.sort(reverse=True)
    out, est = [], 0.0
    for group in [(h, w_) for _sh, h, w_ in pairs] + [g for _hi, g in extra]:
        for nm in group:
            if nm in recent or nm in out:
                continue
            if est + SOL_PER_PLAYER * SOL_PRICE > budget_usd:
                return out, est
            out.append(nm)
            est += SOL_PER_PLAYER * SOL_PRICE
    return out, est


def fill_cmd(a):
    """Підтягнути свіжі матчі гравчинь: вручну за іменами або (--auto) для пар із розкладу, де видно розрив. Без --yes лише кошторис."""
    if a.names:
        names = a.names
        est = len(names) * SOL_PER_PLAYER * SOL_PRICE
    else:
        path = a.file or os.path.join(HERE, "schedule.json")
        if not os.path.exists(path):
            sys.exit(f"Немає розкладу {path}: спершу auto, або дай імена: {_me()} fill \"Bosio V.\" \"Konishi Silva J.\"")
        items = load_items(path)
        names, est = _fill_pick(items, a.usd, a.fresh_days, getattr(a, "min_share", None) or FILL_MIN_SHARE,
                                stale_days=getattr(a, "stale_days", FILL_STALE_DAYS))
    if not names:
        print("Нікого підтягувати: немає пар із розривом чи із застарілими даними, або всіх уже підтягнуто за останні дні.")
        return
    cap = round(max(a.usd, 0.05), 2)
    print(f"Гравчинь: {len(names)} ({', '.join(names[:12])}{' …' if len(names) > 12 else ''})")
    print(f"Кошторис ≈ ${est:.2f} (≈{SOL_PER_PLAYER} матчів на гравчиню × ${SOL_PRICE}); стеля запуску ${cap:.2f}.")
    if not a.yes:
        print(f"Нічого не запущено. Щоб запустити, додай --yes")
        return
    added, usd = sol_fill(names, _apify_token(), cap, a.years)
    if added and not a.no_build:
        print("Перебудова моделі (кілька хвилин)...")
        build_or_skip(a)


APIFY_ACTOR = "tagadanar~tennis-live-scores"
TOKEN_FILE = os.path.join(HERE, ".apify_token")
ITF_W = ["W15", "W25", "W35", "W50", "W75", "W100"]


def apify_cap(max_results):
    """Стеля витрат одного запиту run-sync (maxTotalChargeUsd), $: найдорожчий допустимий запит (max_results матчів) із запасом.
    Округлення вгору до цента і щонайменше $0.01: інакше при малих max_results стеля була б нижча за ціну запиту."""
    usd = (APIFY_START_USD + APIFY_MATCH_USD * max(0, max_results)) * APIFY_CAP_MARGIN
    return max(0.01, math.ceil(usd * 100 - 1e-9) / 100)


def _apify_run(inp, token, max_usd):
    """Синхронний запуск актора результатів/розкладу. max_usd — стеля витрат запиту: на ній актор зупиняється (Apify, оплата за подію)."""
    url = f"{APIFY_BASE}/acts/{APIFY_ACTOR}/run-sync-get-dataset-items?clean=true&format=json&maxTotalChargeUsd={max_usd:.2f}"
    req = urllib.request.Request(url, data=json.dumps(inp).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + token})
    try:
        with urllib.request.urlopen(req, timeout=280) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        sys.exit(redact(f"Apify відповів помилкою {e.code}: {e.read().decode('utf-8', 'ignore')}", token)[:330])
    except urllib.error.URLError as e:
        sys.exit(redact(f"Немає зв'язку з Apify: {e.reason}", token))
    except (OSError, http.client.HTTPException, ValueError) as e:    # тайм-аут/обрив відповіді, битий JSON: SystemExit, щоб
        sys.exit(redact(f"Apify не дав відповіді: {type(e).__name__}: {e}", token))   # auto перейшов на запасний шлях

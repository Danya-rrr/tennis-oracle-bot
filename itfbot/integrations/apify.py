"""Apify: результати й розклад (tagadanar), матчі гравчинь-кандидаток із кефами (sports-odds-lab, fill)."""
import argparse, csv, datetime, http.client, io, json, math, os, re, sys, urllib.request, urllib.error, urllib.parse

from ..config import (APIFY_CAP_MARGIN, APIFY_MATCH_USD, APIFY_START_USD, CORE_MIN_SHARE, DATA_DIR, FAV_MIN_N, FILL_MIN_SHARE,
                      FILL_STALE_DAYS, HERE)
from ..core.match import _core_index, core_ctx, core_match, core_resolve_fs, item_stage
from ..core.state import NoCore, _me
from .flashscore import import_flashscore_cmd
from ..model import build_or_skip
from ..util import (_ascii, _item_when, _surf_norm, _truthy, atomic_write, decode_secret, format_warning, journal_lock,
                    load_items, redact, same_player)


_APIFY_URL = "https://api.apify.com/v2"
APIFY_BASE = os.environ.get("APIFY_BASE", _APIFY_URL).rstrip("/")
RUN_POLL = float(os.environ.get("ITF_CP_POLL", "15"))
LAST_RUN = os.path.join(DATA_DIR, ".cp_last_run")             # номер останнього асинхронного запуску


def _apify_token():
    token = os.environ.get("APIFY_TOKEN", "").strip()
    if not token and os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE, "rb") as f:
            token = decode_secret(f.read())          # UTF-16 / BOM від PowerShell не псують ключ
    if not token:
        sys.exit("Потрібен токен Apify. Візьми його на console.apify.com -> Settings -> API & Integrations і збережи:\n"
                 f'  read -s -P "Токен: " t; echo $t > {TOKEN_FILE}; chmod 600 {TOKEN_FILE}; set -e t')
    return token


# Поля відповіді акторів, без яких розбір відкидає матч або губить його суть (util.format_warning; є в усіх збережених відповідях
# 11–12.2026). Необов'язкові (isDoubles, isQualification, tournamentStage, слаги) мають значення за замовчуванням і тут не перевіряються.
APIFY_RESULT_FIELDS = ("status", "winner", "score", "homePlayer", "awayPlayer", "date", "tournament")
APIFY_SCHEDULE_FIELDS = ("status", "startTime", "homePlayer", "awayPlayer", "tournament")
SOL_FIELDS = ("status", "format", "sets", "winner", "player1", "player2", "startTime", "tournament", "matchId", "category",
              "qualification")
_AMBIGUOUS_RUN = "\nЗапуск міг уже початись (і платитись): перевір console.apify.com -> Runs, перш ніж запускати знову"


def _apify_call(method: str, path: str, token: str, body: dict | None = None, params: dict | None = None,
                timeout: int = 120, idempotent: bool = True) -> object:
    """idempotent=False (запуск платного актора): повтор лише тоді, коли запит точно не виконано (429, немає з'єднання).
    Після 5xx чи обриву відповіді запуск міг уже початись: повтор запустив би ще один платний запуск."""
    if APIFY_BASE != _APIFY_URL:
        sys.exit("Недопустима адреса APIFY_BASE")
    url = APIFY_BASE + "/" + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, method=method,
                                 headers={"Content-Type": "application/json"})
    req.add_unredirected_header("Authorization", "Bearer " + token)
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
            sys.exit(redact(f"Немає зв'язку з Apify: {getattr(e, 'reason', e)}", token))


def _run_left(rid: str) -> str:
    """Що сказати, коли втрачено зв'язок із платним запуском: він міг піти далі й тарифікується; вдруге не запускати."""
    return (f" Запуск {rid} міг продовжитись в Apify і тарифікуватись (до стелі витрат); номер збережено в "
            f"data/{os.path.basename(LAST_RUN)}. Перевір console.apify.com -> Runs, вдруге той самий платний запуск не стартуй.")


def _actor_run(actor, inp, token, max_usd, wait_min=240, quiet=False):
    """Запускає актор асинхронно зі стелею витрат і чекає завершення. -> дані запуску (status, defaultDatasetId, usageTotalUsd)."""
    import time as _t
    r = _apify_call("POST", f"acts/{actor}/runs", token, inp, {"maxTotalChargeUsd": f"{max_usd:.2f}"}, idempotent=False)
    run = r.get("data") or {}
    rid = run.get("id")
    if not rid:
        sys.exit(redact(f"Apify не повернув номер запуску: {r}", token)[:240])
    try:
        with atomic_write(LAST_RUN) as f:
            f.write(rid)
    except OSError:
        pass
    if not quiet:
        print(f"Запуск Apify {rid} (стеля витрат ${max_usd:.2f}). Якщо обірветься, дані запуску — у console.apify.com -> Runs")
    t0, last = _t.time(), 0
    while True:
        st = run.get("status")
        if st in ("SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"):
            return run
        if _t.time() - t0 > wait_min * 60:
            sys.exit(redact(f"Запуск {rid} іде довше {wait_min} хв.{_run_left(rid)}", token))
        _t.sleep(RUN_POLL)
        try:
            run = (_apify_call("GET", f"actor-runs/{rid}", token) or {}).get("data") or {}
        except SystemExit as e:
            sys.exit(redact(f"{e.code}\nОпитування запуску {rid} не вдалось.{_run_left(rid)}", token))
        if not quiet and _t.time() - last > 60:
            last = _t.time()
            print(f"  … {run.get('status')}, {int((_t.time() - t0) / 60)} хв, витрачено ≈ ${float(run.get('usageTotalUsd') or 0):.2f}")


def _actor_items(dataset_id, token):
    out, off = [], 0
    while True:
        page = _apify_call("GET", f"datasets/{dataset_id}/items", token, None, {"clean": "true", "format": "json", "offset": off, "limit": 5000}, timeout=300)
        if not isinstance(page, list) or not page:
            return out
        out += page
        off += len(page)
        if len(page) < 5000:
            return out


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


def _sol_mark(names: list[str]) -> None:
    """Запам'ятовує, коли цих гравчинь підтягнуто. Незаписаний кеш не зупиняє імпорт оплачених матчів."""
    c = _sol_cache()
    today = datetime.date.today().isoformat()
    for nm in names:
        c[nm] = today
    try:
        with atomic_write(SOL_CACHE, "w", encoding="utf-8") as f:
            json.dump(c, f, ensure_ascii=False)
    except OSError as e:
        print(f"⚠ Кеш гравчинь не записано ({e}): наступний fill може запропонувати їх знову.")


def _with_matches(names: list[str], items: list) -> list[str]:
    """Лише ті з names, для кого актор повернув матчі (гравчиня без відповіді не «свіжа»: її можна спробувати ще раз)."""
    got = {str(x) for it in items if isinstance(it, dict) for x in (it.get("player1"), it.get("player2")) if x}
    folded = {_ascii(g).lower() for g in got}
    return [nm for nm in names if _ascii(nm).lower() in folded or any(same_player(nm, g) for g in got)]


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


_SOL_ODDS_HEAD = ["start", "match_id", "tournament", "qual", "p1", "p2", "winner", "total_games", "book", "line", "open_under",
                  "close_under", "open_over", "close_over"]


def _sol_save_odds(items):
    """Дописує нові кефи (match_id, book, line) в odds_history.csv: під блокуванням, один write цілих рядків (обрив не лишає
    половину рядка), перед дописом перевіряється кінцевий перенос рядка. Дублі всередині однієї пачки теж відсіюються."""
    rows = []
    for it in items:
        for o in it.get("totalGamesOdds") or []:
            rows.append([str(it.get("startTime") or "")[:16], it.get("matchId", ""), re.sub(r"\s*\([^)]*\)\s*$", "", str(it.get("tournament") or "")),
                         int(bool(it.get("qualification"))), it.get("player1", ""), it.get("player2", ""), it.get("winner", ""), it.get("totalGames") or "",
                         o.get("bookmaker", ""), o.get("line", ""), o.get("openingUnder", ""), o.get("lastUnder", ""), o.get("openingOver", ""), o.get("lastOver", "")])
    if not rows:
        return 0
    with journal_lock(SOL_ODDS):
        seen, head, glue = set(), True, ""
        if os.path.exists(SOL_ODDS) and os.path.getsize(SOL_ODDS):
            with open(SOL_ODDS, newline="", encoding="utf-8") as f:
                seen = {(r.get("match_id"), r.get("book"), r.get("line")) for r in csv.DictReader(f)}
            head = False
            with open(SOL_ODDS, "rb") as f:
                f.seek(-1, os.SEEK_END)
                glue = "" if f.read(1) == b"\n" else "\r\n"          # попередній обрив: дописуємо з нового рядка
        buf = io.StringIO()
        w = csv.writer(buf)
        if head:
            w.writerow(_SOL_ODDS_HEAD)
        n = 0
        for r in rows:
            key = (str(r[1]), str(r[8]), str(r[9]))
            if key not in seen:
                seen.add(key)
                w.writerow(r)
                n += 1
        if n:
            with open(SOL_ODDS, "ab") as f:
                f.write((glue + buf.getvalue()).encode("utf-8"))
                f.flush()
                os.fsync(f.fileno())
        return n


def sol_fill(names, token, max_usd, years=None, quiet=False):
    """Завантажує матчі цих гравчинь за сезон(и) і додає в базу. -> (додано матчів, витрачено $)."""
    if not names:
        return 0, 0.0
    years = years or [str(datetime.date.today().year)]
    inp = {"mode": "players", "players": names, "years": years, "tours": ["ITF", "WTA", "CHALLENGER"], "formats": ["SINGLES"],
           "includeQualifying": True, "includeOdds": True, "markets": ["totalGames"], "includeRankings": False, "maxMatches": 0}
    run = _actor_run(SOL_ACTOR, inp, token, max_usd, wait_min=60, quiet=quiet)
    items = _actor_items(run["defaultDatasetId"], token) if run.get("defaultDatasetId") else []
    usd = float(run.get("usageTotalUsd") or 0)
    warn = format_warning(items, SOL_FIELDS, "Apify sports-odds-lab (матчи игроков)")
    if warn:
        print("   " + warn, file=sys.stderr)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    os.makedirs(DATA_DIR, exist_ok=True)
    with atomic_write(os.path.join(DATA_DIR, f"sol_raw_{stamp}.json"), encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False)
    conv = [x for x in (_sol_to_fs(it) for it in items) if x]
    fn = os.path.join(DATA_DIR, f"sol_fs_{stamp}.json")
    with atomic_write(fn, encoding="utf-8") as f:
        json.dump(conv, f, ensure_ascii=False)
    # Оплачені відповіді вже на диску: кеш пишеться тут, щоб збій далі не змусив платити за тих самих гравчинь удруге.
    # Збій чи обрив запуску: гравчині не «свіжі», інакше _fill_pick пропустить їх на 21 день.
    if run.get("status") == "SUCCEEDED":
        _sol_mark(_with_matches(names, items))
    try:
        n_odds = _sol_save_odds(items)
        status = f"; статус запуску {run.get('status')}" if run.get("status") != "SUCCEEDED" else ""
        print(f"   отримано матчів {len(items)}, витрачено ≈ ${usd:.2f}; "
              f"кефів на тотал записано {n_odds} (odds_history.csv){status}")
        added = (import_flashscore_cmd(argparse.Namespace(file=fn)) or 0) if conv else 0
    except (Exception, SystemExit) as e:
        why = e.code if isinstance(e, SystemExit) else f"{type(e).__name__}: {e}"
        sys.exit(redact(f"Імпорт не вдався, вдруге не плати: {_me()} import-flashscore data/{os.path.basename(fn)} , "
                        f"потім build. Причина: {why}. Витрачено ≈ ${usd:.2f}. Сира відповідь (з кефами): data/sol_raw_{stamp}.json", token))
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
    """NoCore (модель треба перебудувати) не перехоплюється: що робити, вирішує той, хто викликає.
    Кого підтягувати. Перша черга: обидві гравчині з пар, де за базою вже видно розрив (частка геймів ≥ min_share),
    спершу найбільший розрив. Друга черга, на залишок бюджету: гравчині із застарілими чи тонкими даними з пар, які після
    оновлення можуть стати кандидатами (_fill_tier2), спершу найбільша оптимістична частка; stale_days=0 вимикає її.
    Пропускає тих, кого підтягували за останні fresh_days днів. -> (імена з розкладу, кошторис $)."""
    ctx = core_ctx()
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
        n1, s1 = core_resolve_fs(h, ctx, it.get("homePlayerSlug"))
        n2, s2 = core_resolve_fs(w_, ctx, it.get("awayPlayerSlug"))
        if n1 == n2:
            continue
        q, known = item_stage(it)
        _w, day, _wd = _item_when(it)
        try:
            ev = core_match(ctx, n1, n2, _surf_norm(it.get("surface")), day, q, s1, s2, lvl=str(it.get("tournament", "")),
                            stage_known=known)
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
        try:
            names, est = _fill_pick(items, a.usd, a.fresh_days, getattr(a, "min_share", None) or FILL_MIN_SHARE,
                                    stale_days=getattr(a, "stale_days", FILL_STALE_DAYS))
        except NoCore as e:
            sys.exit(f"{e} Запусти один раз: {_me()} build")
    if not names:
        print("Нікого підтягувати: немає пар із розривом чи із застарілими даними, або всіх уже підтягнуто за останні дні.")
        return
    cap = round(max(a.usd, 0.05), 2)
    print(f"Гравчинь: {len(names)} ({', '.join(names[:12])}{' …' if len(names) > 12 else ''})")
    print(f"Кошторис ≈ ${est:.2f} (≈{SOL_PER_PLAYER} матчів на гравчиню × ${SOL_PRICE}); стеля запуску ${cap:.2f}.")
    if not a.yes:
        print("Нічого не запущено. Щоб запустити, додай --yes")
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


def _apify_run(inp: dict, token: str, max_usd: float) -> list:
    """Синхронний запуск актора результатів/розкладу. max_usd — стеля витрат запиту: на ній актор зупиняється (Apify, оплата за подію)."""
    if APIFY_BASE != _APIFY_URL:
        sys.exit("Недопустима адреса APIFY_BASE")
    url = f"{APIFY_BASE}/acts/{APIFY_ACTOR}/run-sync-get-dataset-items?clean=true&format=json&maxTotalChargeUsd={max_usd:.2f}"
    req = urllib.request.Request(url, data=json.dumps(inp).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    req.add_unredirected_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=280) as r:
            res = json.loads(r.read().decode("utf-8"))
        cap_n = inp.get("maxResults")
        if isinstance(res, list) and isinstance(cap_n, int) and cap_n > 0 and len(res) >= cap_n:
            print(f"⚠ Apify віддав {len(res)} записів — це ліміт maxResults={cap_n}: частину матчів могло бути обрізано "
                  f"(збільш --max-results, стеля витрат зросте).", file=sys.stderr)
        return res
    except urllib.error.HTTPError as e:
        sys.exit(redact(f"Apify відповів помилкою {e.code}: {e.read().decode('utf-8', 'ignore')}", token)[:330])
    except urllib.error.URLError as e:
        sys.exit(redact(f"Немає зв'язку з Apify: {e.reason}", token))
    except (OSError, http.client.HTTPException, ValueError) as e:    # тайм-аут/обрив відповіді, битий JSON: SystemExit, щоб
        sys.exit(redact(f"Apify не дав відповіді: {type(e).__name__}: {e}", token))   # auto перейшов на запасний шлях

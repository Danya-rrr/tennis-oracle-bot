"""Щоденний запуск auto: результати -> огляд учорашніх прогнозів -> розклад (Apify або OddsPapi) -> прогнози.
З --research прогнози йдуть двома проходами: відбір пар -> добір даних про гравчинь -> звичайна оцінка."""
import argparse, csv, datetime, glob, json, os, re, unicodedata

from . import research as _research
from .config import APIFY_MATCH_USD, APIFY_START_USD, DATA_DIR, FILL_MIN_SHARE, FILL_STALE_DAYS, HERE
from .core.state import NoCore, _me
from .core_cmds import core_scan_cmd
from .integrations.apify import (
    ITF_W, _apify_run, _apify_token, _fill_pick, apify_cap,
    sol_fill,
)
from .integrations.cito import CitoError, cito_daily
from .integrations.flashscore import import_flashscore_cmd
from .integrations.telegram import tg_send
from .journals import predictions as _pred
from .model import build, build_or_skip
from .util import atomic_write, journal_lock, redact


# ---------- автопошук кандидатів у розкладі ----------
def auto_cmd(a):
    """Щоденний запуск. Якщо він зупинився з помилкою, а Telegram увімкнено, повідомляє туди причину (для роботи за розкладом)."""
    try:
        _auto_run(a)
    except SystemExit as e:
        if getattr(a, "telegram", False) and e.code not in (0, None):
            tg_send("ITF bot: ежедневный запуск остановился.\n" + redact(e.code)[:600])     # тексты для чата — на русском (24.11.2026)
        raise                                                                            # redact до обрезки: обрезанный ключ не узнать
    except Exception as e:
        if getattr(a, "telegram", False):
            tg_send(f"ITF bot: ежедневный запуск упал с ошибкой {type(e).__name__}: {redact(e)[:400]}")
        raise


def _auto_run(a):
    """Одна команда: свіжі результати (щоб база знала нових гравчинь), огляд учорашніх прогнозів, розклад, прогнози.
    Якщо Apify недоступний (немає коштів, мережа), результати пропускаються з попередженням, а розклад береться з OddsPapi."""
    src = getattr(a, "schedule_source", "apify")
    token = _apify_token() if src == "apify" or not a.no_results else None
    os.makedirs(DATA_DIR, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M")
    cost = 0.0
    cap = apify_cap(a.max_results)              # стеля одного запиту результатів/розкладу (T-002)
    pending_build = False
    notes = []
    two_pass = getattr(a, "research", False)      # --research: добір за першим проходом (research.py)
    if not a.no_results:
        print(f"1/3 Результати ({', '.join(a.results_days)})...")
        try:
            res = _apify_run({"dates": a.results_days, "matchStatus": ["finished"], "tournaments": ITF_W, "includeStatistics": False,
                              "maxResults": a.max_results}, token, cap)
        except SystemExit as e:
            res = None
            notes.append(f"⚠ Результаты не получены ({str(e.code)[:200]}). База и разбор вчерашних прогнозов — без них.")
            print("   " + notes[-1])
        added = 0
        if res is not None:
            cost += APIFY_START_USD + APIFY_MATCH_USD * len(res)
            fn = os.path.join(DATA_DIR, f"fs_raw_{stamp}.json")
            with open(fn, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False)
            added = import_flashscore_cmd(argparse.Namespace(file=fn)) or 0
        if not getattr(a, "no_cito", False):     # безкоштовно, з кваліфікацією; без ключа .cito_key нічого не робить (T-026)
            try:
                c_added, c_used = cito_daily()
                added += c_added
                if c_used:
                    print(f"   Cito: додано {c_added}, кредитів {c_used}")
            except CitoError as e:
                notes.append(f"⚠ Результаты Cito не получены ({str(e)[:150]}).")
                print("   " + notes[-1])
        if added and getattr(a, "fill_usd", 0) > 0 and not two_pass:
            pending_build = True
            print("2/3 Нові матчі є; модель перебудую один раз, після підтягування гравчинь.")
        elif added:
            print("2/3 Перебудова моделі (кілька хвилин)...")
            if two_pass:                       # до першого проходу: відбір пар має йти по свіжій базі
                _build_or_note(a, notes)
            else:
                build_or_skip(a)
        else:
            print("2/3 Нових матчів немає, модель не чіпаю.")
    if not a.no_results:                       # огляд — у запуску з результатами (вранці); вечірній --no-results його не повторює
        _review_yesterday(a, notes)
    print(f"3/3 Розклад ({', '.join(a.days)})...")
    if src == "apify":
        try:
            sch = _apify_run({"dates": a.days, "matchStatus": ["scheduled"], "tournaments": ITF_W, "includeStatistics": False,
                              "maxResults": a.max_results}, token, cap)
            cost += APIFY_START_USD + APIFY_MATCH_USD * len(sch)
        except SystemExit as e:
            print(f"   Apify: {str(e.code)[:300]}\n   Беру розклад з OddsPapi (неповний: лише матчі, які покриває провайдер).")
            notes.append("⚠ Расписание из OddsPapi (Apify недоступен): части турниров может не быть.")
            try:
                sch = oddspapi_schedule(a.days)
            except SystemExit as e2:
                raise SystemExit(f"Розкладу немає. Apify: {str(e.code)[:300]}\nOddsPapi: {e2.code}")
    else:
        sch = oddspapi_schedule(a.days)
    with atomic_write(os.path.join(HERE, "schedule.json"), "w", encoding="utf-8") as f:     # обірваний запис не лишає битого розкладу
        json.dump(sch, f, ensure_ascii=False)
    a.items = sch
    if getattr(a, "fill_usd", 0) and a.fill_usd > 0 and not token:      # вечір: розклад з OddsPapi, а Apify потрібен лише для fill
        try:
            token = _apify_token()
        except SystemExit:
            notes.append("⚠ Подтягивание игроков пропущено: нет ключа Apify (.apify_token).")
            print("   " + notes[-1])
    fill_unknown = False                          # --research: добір упав, і скільки за нього списано, невідомо
    if two_pass:
        spent = _research_stage(a, sch, token, notes)
        fill_unknown = spent is None
        cost += spent or 0.0
    elif getattr(a, "fill_usd", 0) and a.fill_usd > 0 and token:
        try:
            names, est = _pick_for_fill(a, sch)
        except NoCore as e:                          # без моделі нікого не відібрати: перебудова зараз, а не після добору
            _rebuild_unusable(a, e)
            pending_build = False
            names, est = _pick_for_fill(a, sch)
        if names:
            print(f"+  Свіжі матчі гравчинь (пари з розривом, потім застарілі дані): {len(names)}, кошторис ≈ ${est:.2f}, "
                  f"стеля ${a.fill_usd:.2f}...")
            try:
                added, usd = sol_fill(names, token, a.fill_usd, quiet=True)
                cost += usd
                pending_build = pending_build or bool(added)
            except SystemExit as e:
                print(f"   пропущено: {str(e.code)[:200]}")
                notes.append(f"⚠ Подтягивание игроков не удалось ({str(e.code)[:150]}). Прогнозы — по базе без него.")
        else:
            print("+  Підтягувати матчі гравчинь не треба (усіх уже оновлено або немає пар із розривом чи застарілими даними).")
    if pending_build:
        print("   Перебудова моделі (кілька хвилин)...")
        build_or_skip(a)
    if notes and getattr(a, "telegram", False):
        tg_send("ITF bot:\n" + "\n".join(notes))
    try:
        core_scan_cmd(a)
    except NoCore as e:
        _rebuild_unusable(a, e)
        core_scan_cmd(a)
    if two_pass:
        _remaining_gaps(a, sch)
    if fill_unknown:
        print(f"\nВитрати на Apify цього разу НЕВІДОМІ: ≈ ${cost:.2f} за результати й розклад плюс добір гравчинь, який міг "
              f"списати до ${a.fill_usd:.2f}: перевір console.apify.com -> Runs (стеля запиту результатів/розкладу ${cap:.2f})")
    else:
        print(f"\nВитрачено на Apify цього разу ≈ ${cost:.2f} (стеля запиту результатів/розкладу ${cap:.2f})")


def _pick_for_fill(a: argparse.Namespace, sch: list[dict]) -> tuple[list[str], float]:
    """Кого добирати в запуску без --research (apify._fill_pick з параметрами команди)."""
    stale = getattr(a, "fill_stale_days", None)
    return _fill_pick(sch, a.fill_usd, min_share=getattr(a, "fill_min_share", None) or FILL_MIN_SHARE,
                      stale_days=FILL_STALE_DAYS if stale is None else stale)


def _rebuild_unusable(a: argparse.Namespace, why: NoCore) -> None:
    """Модель непридатна (немає Core Engine або пріора): без перебудови працювати неможливо, тому й з --no-build."""
    print(f"{why}\nПеребудовую модель (кілька хвилин)...")
    build(a.tendency_k, a.shift_scale)


# ---------- двопрохідний запуск (--research) ----------
# Жоден крок добору не зупиняє щоденний запуск: прогнози й Telegram мають дійти. Тому тут перехоплюється і SystemExit.
def _why(e: BaseException, limit: int | None = 150, *secrets: str) -> str:
    """Причина відмови для notes; limit=None — повністю. redact до обрізання: обрізаний ключ не впізнати."""
    return redact(e.code if isinstance(e, SystemExit) else f"{type(e).__name__}: {e}", *secrets)[:limit]


def _note(notes: list[str], text: str) -> None:
    notes.append(text)
    print("   " + text)


def _build_or_note(a: argparse.Namespace, notes: list[str]) -> None:
    try:
        build_or_skip(a)
    except (Exception, SystemExit) as e:
        _note(notes, f"⚠ Модель не перестроилась ({_why(e)}). Прогнозы — по прежней модели.")


def _assess(a: argparse.Namespace, sch: list[dict]) -> "_research.Research":
    return _research.assess_schedule(sch, min_share=a.min_share, min_score=a.min_score)


def _first_pass(a: argparse.Namespace, sch: list[dict], notes: list[str]) -> "_research.Research | None":
    """Прохід 1: відбір пар для добору, без журналів, Telegram і OddsPapi. None = не вдався."""
    print("Прохід 1 з 2: відбір пар для добору даних (без журналів, Telegram і OddsPapi)...")
    try:
        try:
            res = _assess(a, sch)
        except NoCore as e:
            _rebuild_unusable(a, e)
            res = _assess(a, sch)
        print("\n".join(_research.report_lines(res)))
    except (Exception, SystemExit) as e:
        _note(notes, f"⚠ Первый проход не удался ({_why(e)}). Добора по нему нет, прогнозы — обычным проходом.")
        return None
    return res


def _research_stage(a: argparse.Namespace, sch: list[dict], token: str | None, notes: list[str]) -> float | None:
    """Прохід 1 і платний добір за ним (замість _fill_pick); з новими матчами — build.
    -> витрачено на Apify, $; None — добір упав і витрати невідомі."""
    if getattr(a, "fill_min_share", None) is not None or getattr(a, "fill_stale_days", None) is not None:
        print("⚠ З --research параметри --fill-min-share і --fill-stale-days не діють: "
              "кого добирати, вирішує прохід 1.")
    res = _first_pass(a, sch, notes)
    budget = getattr(a, "fill_usd", 0) or 0
    if budget <= 0:
        print("+  Без --fill-usd платного добору немає: лише два проходи і research.csv.")
        return 0.0
    if res is None or not token:                  # причину вже записано в notes
        return 0.0
    try:
        names, est = _research.fill_list(res, budget)
    except (Exception, SystemExit) as e:
        _note(notes, f"⚠ Подтягивание игроков не запускалось: список не составлен ({_why(e)}).")
        return 0.0
    if not names:
        print("+  Платно добирати нікого (немає пробілів, замалий бюджет або вже підтягнуто).")
        return 0.0
    return _research_fill(a, names, est, token, notes)


def _research_fill(a: argparse.Namespace, names: list[str], est: float, token: str, notes: list[str]) -> float | None:
    """Платний добір цих гравчинь і build, якщо з'явились матчі. -> витрачено, $; None — невідомо."""
    shown = ", ".join(names[:12]) + (" …" if len(names) > 12 else "")
    print(f"+  Добір за проходом 1: гравчинь {len(names)} ({shown}), кошторис ≈ ${est:.2f}, стеля ${a.fill_usd:.2f}...")
    try:
        added, usd = sol_fill(names, token, a.fill_usd, quiet=True)
    except (Exception, SystemExit) as e:
        # Звідси не видно, на якому кроці впало, тому завжди попереджаємо про можливу оплату. Причину не обрізаємо:
        # у ній apify._AMBIGUOUS_RUN або команда import-flashscore для вже оплаченого файлу.
        _note(notes, f"⚠ Подтягивание игроков не удалось. Платный запуск Apify мог состояться и деньги списаны "
                     f"(до ${a.fill_usd:.2f}): проверь console.apify.com -> Runs, прежде чем запускать снова. "
                     f"Прогнозы — по модели без этого добора. Причина: {_why(e, None, token)}")
        return None
    if added:
        print("   Перебудова моделі після добору (кілька хвилин)...")
        _build_or_note(a, notes)
    else:
        print("   Нових матчів добір не дав, модель не чіпаю.")
    return usd


def _remaining_gaps(a: argparse.Namespace, sch: list[dict]) -> None:
    """Після проходу 2: у research.csv лишаються тільки незакриті пробіли; якщо вони є, один рядок у Telegram."""
    sheet = os.path.basename(_research.RESEARCH_FILE)
    try:
        res = _assess(a, sch)
        left = len(_research.sheet_rows(res))
    except (Exception, SystemExit) as e:
        print(f"⚠ {sheet} не обновлён: повторная оценка не удалась ({_why(e)}).")
        return
    written = True
    try:
        _research.write_sheet(res)
    except Exception as e:                        # найчастіше OSError: файл відкритий в Excel
        written = False
        print(f"⚠ {sheet} не записан (открыт в Excel?): {_why(e)}. После закрытия: {_me()} research")
    try:
        _research.ensure_template()
    except Exception as e:
        print(f"⚠ Шаблон {os.path.basename(_research.ADD_TEMPLATE)} не создан: {_why(e)}")
    if written:
        print(f"Добір даних: гравчинь з незакритими пробілами: {left} ({sheet}).")
    if left and getattr(a, "telegram", False):
        tail = f"Список — в {sheet}." if written else f"{sheet} не обновлён (открыт в Excel?)."
        tg_send(f"ITF bot: пробелы в данных остались у игроков: {left}. {tail}")


def _review_yesterday(a, notes):
    """Дописує факт у predictions.csv і друкує (з --telegram ще й надсилає) огляд учорашніх прогнозів."""
    with journal_lock(_pred.PRED_LOG):              # прочитане тут fill_results переписує: один цикл під блокуванням (T-003)
        rows = _pred.read()
        if not rows:
            return
        rows, filled, left = _pred.fill_results(rows)
    txt = _pred.review_text(rows)
    print(f"   Прогнози минулих днів: дописано результатів {filled}, ще чекають {left}.\n" + txt)
    if getattr(a, "telegram", False):
        tg_send("\n".join(notes + [txt]))
        notes.clear()


# ---------- розклад з OddsPapi (запасний, безкоштовний: 1 запит) ----------
def _tkey(name):
    """'W35 Heraklion 4' / 'Heraklion 2' / 'Florianópolis' -> 'heraklion' / 'florianopolis'."""
    s = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"^\s*w\d+\s+", "", s)
    s = re.sub(r"\b(qualification|qualifying|women|itf)\b", " ", s)
    return " ".join(re.sub(r"[^a-z ]+", " ", s).split())


def _tour_index(days_back=120):
    """Турніри з бази за останні місяці: ключ назви -> (дата РРРРММДД, повна назва, покриття)."""
    lim = int((datetime.date.today() - datetime.timedelta(days=days_back)).strftime("%Y%m%d"))
    idx = {}
    for fn in sorted(glob.glob(os.path.join(DATA_DIR, "*.csv"))):
        if not re.search(r"(20\d\d|_fs_)", os.path.basename(fn)):
            continue
        try:
            with open(fn, newline="", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    try:
                        d = int(r.get("tourney_date") or 0)
                    except ValueError:
                        continue
                    k = _tkey(r.get("tourney_name"))
                    if d >= lim and k and (k not in idx or d >= idx[k][0]):
                        idx[k] = (d, r.get("tourney_name") or "", r.get("surface") or "")
        except (OSError, UnicodeDecodeError, csv.Error):
            continue
    return idx


def _days_arg(days):
    t = datetime.date.today()
    rel = {"today": t, "tomorrow": t + datetime.timedelta(days=1), "yesterday": t - datetime.timedelta(days=1)}
    return [(rel.get(str(d).lower()) or datetime.date.fromisoformat(str(d))).toordinal() for d in days]


def _days_between(d_int, today_int):
    f = lambda x: datetime.date(x // 10000, (x // 100) % 100, x % 100)
    return (f(today_int) - f(d_int)).days


def oddspapi_schedule(days):
    """Майбутні матчі ITF Women з OddsPapi (один запит із квоти) у форматі розкладу Flashscore.
    Рівень турніру (W15…) і покриття — з бази за назвою турніру; кваліфікація — за назвою. -> список items."""
    from .integrations import oddspapi as O
    if O._op_budget_today() < 1:
        raise SystemExit(f"денний бюджет запитів OddsPapi вичерпано ({O._op_usage(day=True)} сьогодні)")
    ds = _days_arg(days)
    d0, d1 = min(ds), max(ds)
    iso = lambda d: datetime.date.fromordinal(d).isoformat()
    try:
        fx = O._op_list(O._op_get("fixtures", sportId=O.OP_TENNIS, **{"from": iso(d0 - 1), "to": iso(d1 + 1)}), "fixtures")   # з запасом: 00:30 за Варшавою — ще вчора за UTC
    except O.OddsApiError as e:
        raise SystemExit(str(e))
    idx = _tour_index()
    today = int(datetime.date.today().strftime("%Y%m%d"))
    items = []
    for f in fx:
        if str(O._op_fx(f, "categoryName") or "").strip().lower() != "itf women" or O._op_fx(f, "statusId") not in (0, None):
            continue
        p1, p2 = str(O._op_fx(f, "participant1Name") or ""), str(O._op_fx(f, "participant2Name") or "")
        ts = O._op_ts(f)              # день — за місцевим часом (Варшава), як у _item_when; _op_day дає день за UTC (T-008)
        try:
            day = datetime.datetime.fromtimestamp(ts).date().toordinal() if ts is not None else None
        except (OverflowError, OSError, ValueError):     # битий startTime: пропустити матч, а не весь розклад
            day = None
        if not p1 or not p2 or "/" in p1 or "/" in p2 or day is None or ts is None or not d0 <= day <= d1:
            continue
        tn = str(O._op_fx(f, "tournamentName") or "")
        hit = idx.get(_tkey(tn))
        fresh = bool(hit) and _days_between(hit[0], today) <= 21
        items.append({"tour": "ITF Women", "tournamentCategory": "ITF Women - Singles", "status": "scheduled", "isDoubles": False,
                      "tournament": hit[1] if fresh else f"ITF {tn}", "surface": hit[2] if hit else "",
                      "isQualification": bool(re.search(r"qualif", tn, re.I)), "homePlayer": p1, "awayPlayer": p2,
                      "startTime": datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                      "date": iso(day), "matchId": "op:" + str(O._op_fx(f, "fixtureId") or ""), "source": "oddspapi"})
    print(f"   OddsPapi: матчів ITF Women попереду {len(items)} (1 запит; за місяць {O._op_usage()})")
    return items

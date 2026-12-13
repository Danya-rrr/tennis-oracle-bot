"""Щоденний запуск auto: результати -> огляд учорашніх прогнозів -> розклад (Apify або OddsPapi) -> прогнози.
З --research прогнози йдуть двома проходами: відбір пар -> добір даних про гравчинь -> звичайна оцінка.
Ранок у два кроки (рішення власника 08.12.2026): auto --prepare (без прогнозів: список пар для ручного дозаповнення)
-> власник заповнює research_add*.csv -> forecast (імпорт ручних матчів, build за потреби, прогнози по schedule.json)."""
import argparse, csv, datetime, glob, json, os, re, unicodedata, uuid

from . import research as _research
from .config import APIFY_MATCH_USD, APIFY_START_USD, DATA_DIR, FILL_MIN_SHARE, FILL_STALE_DAYS, HERE, MODEL_FILE
from .core.state import NoCore, _me
from .core_cmds import core_scan_cmd
from .integrations.apify import (
    APIFY_RESULT_FIELDS, APIFY_SCHEDULE_FIELDS, ITF_W, _apify_run, _apify_token, _fill_pick, apify_cap,
    sol_fill,
)
from .integrations.cito import CitoError, cito_daily
from .integrations.flashscore import import_flashscore_cmd
from .integrations.telegram import tg_send
from .journals import predictions as _pred
from .model import build, build_or_skip
from .util import atomic_write, format_warning, journal_lock, redact


# ---------- автопошук кандидатів у розкладі ----------
def auto_cmd(a):
    """Щоденний запуск. Якщо він зупинився з помилкою, а Telegram увімкнено, повідомляє туди причину (для роботи за розкладом)."""
    if getattr(a, "prepare", False) and (getattr(a, "research", False) or getattr(a, "oddspapi", False)):
        raise SystemExit("auto --prepare несумісний з --research і --oddspapi: --prepare лише готує список пар без "
                         f"прогнозів і кефів; прогнози з кефами потім дає {_me()} forecast --oddspapi")
    _guarded(a, _auto_run, "ежедневный запуск")


def _guarded(a: argparse.Namespace, run, what: str) -> None:
    """run(a); якщо зупинився з помилкою, а Telegram увімкнено, повідомляє туди причину (для роботи за розкладом)."""
    try:
        with journal_lock(os.path.join(HERE, "schedule.json")):
            run(a)
    except SystemExit as e:
        if getattr(a, "telegram", False) and e.code not in (0, None):
            tg_send(f"ITF bot: {what} остановился.\n" + redact(e.code)[:600])     # тексты для чата — на русском (24.11.2026)
        raise                                                                    # redact до обрезки: обрезанный ключ не узнать
    except Exception as e:
        if getattr(a, "telegram", False):
            tg_send(f"ITF bot: {what} упал с ошибкой {type(e).__name__}: {redact(e)[:400]}")
        raise


def _auto_run(a):
    """Одна команда: свіжі результати (щоб база знала нових гравчинь), огляд учорашніх прогнозів, розклад, прогнози.
    Якщо Apify недоступний (немає коштів, мережа), результати пропускаються з попередженням, а розклад береться з OddsPapi.
    --prepare: ті самі кроки до розкладу, далі (з --fill-usd) платний добір за списком пар і сам список — без прогнозів."""
    from .integrations.oddspapi import _op_set_cap
    _op_set_cap(a)
    src = getattr(a, "schedule_source", "apify")
    token = _apify_token() if src == "apify" or not a.no_results else None
    os.makedirs(DATA_DIR, exist_ok=True)
    cost = 0.0
    cap = apify_cap(a.max_results)              # стеля одного запиту результатів/розкладу (T-002)
    pending_build = False
    notes = []
    two_pass = getattr(a, "research", False)      # --research: добір за першим проходом (research.py)
    prepare = getattr(a, "prepare", False)        # --prepare: лише список пар (ранок, крок 1), без прогнозів
    if not a.no_results:
        added, cost = _fetch_results(a, token, cap, notes)
        pending_build = _after_results(a, added, two_pass or prepare, notes)
        _review_safely(a, notes)               # огляд — у запуску з результатами (вранці); вечірній --no-results його не повторює
    elif _data_newer_than_model():
        pending_build = _after_results(a, 0, two_pass or prepare, notes)
    sch, usd = _fetch_schedule(a, src, token, cap, notes)
    cost += usd
    a.items = sch
    token = _fill_token(a, token, notes)
    if prepare:
        spent = _prepare_stage(a, sch, token, notes)
        _prepare_finish(a, sch, notes)
        _print_cost(a, cost + (spent or 0.0), spent is None, cap)
        return
    fill_unknown = False                          # --research: добір упав, і скільки за нього списано, невідомо
    if two_pass:
        spent = _research_stage(a, sch, token, notes)
        fill_unknown = spent is None
        cost += spent or 0.0
    elif getattr(a, "fill_usd", 0) and a.fill_usd > 0 and token:
        usd, pending_build = _old_fill(a, sch, token, notes, pending_build)
        cost += usd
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
    _print_cost(a, cost, fill_unknown, cap)


def _coverage_path() -> str:
    return os.path.join(DATA_DIR, ".apify_coverage.json")


def _coverage() -> dict:
    try:
        with open(_coverage_path(), encoding="utf-8") as f:
            state = json.load(f)
        if isinstance(state, dict) and isinstance(state.get("pending"), list):
            return state
    except FileNotFoundError:
        return {"pending": [], "last": None}
    except (OSError, ValueError):
        pass
    raise SystemExit("Не вдалося перевірити data/.apify_coverage.json. Перевір стан до нового запиту.")


def _mark_window(days: list[str], status: str, day: datetime.date, notes: list[str]) -> None:
    """Запам'ятовуємо дати перед запитом. Лише повний імпорт покриває їх, зокрема після збою."""
    state = _coverage()
    last = _last_import_day()
    offsets = {"today": [0], "yesterday": [1], "last7days": range(7)}
    window = {(day - datetime.timedelta(days=i)).isoformat() for d in days for i in offsets.get(d, [])}
    window.update(d for d in days if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d))
    pending = set(state["pending"])
    if status == "ok":
        pending -= window
        if day.isoformat() in window:
            last = day
    else:
        pending.update(window)
    limited = set(state.get("limited", []))
    if status == "limit":
        limited.update(window)
    if status == "ok":
        limited -= window
    state = {"last": last.isoformat() if last else None, "pending": sorted(pending), "limited": sorted(limited),
             "request": days, "status": status}
    with atomic_write(_coverage_path(), encoding="utf-8") as f:
        json.dump(state, f)
    if pending and status not in ("running", "import", "network"):
        _note(notes, f"⚠ Непроверенные результаты Apify ({status}): {', '.join(sorted(pending))}.")


def _last_import_day() -> datetime.date | None:
    """День последнего импорта результатов Flashscore по файлам data/wta_matches_fs_<РРРРММДД>*.csv (дата в имени — день
    импорта). Без сети. Нет файлов (или дата из будущего) -> None."""
    if os.path.exists(_coverage_path()):
        saved = _coverage().get("last")
        return datetime.date.fromisoformat(saved) if saved else None
    best = None
    # fs_raw_*.json пишется при любом непустом ответе Apify, даже в день без новых матчей (CSV тогда не создаётся)
    files = glob.glob(os.path.join(DATA_DIR, "wta_matches_fs_*.csv")) + glob.glob(os.path.join(DATA_DIR, "fs_raw_*.json"))
    for fn in files:
        m = re.match(r"(?:wta_matches_fs|fs_raw)_(\d{8})", os.path.basename(fn))
        try:
            d = datetime.datetime.strptime(m.group(1), "%Y%m%d").date() if m else None
        except ValueError:
            d = None
        if d is not None and d <= datetime.date.today() and (best is None or d > best):
            best = d
    return best


def _results_days(a: argparse.Namespace) -> list[str]:
    """Дни запроса результатов. Задан --results-days — как есть. Иначе «вчера и сегодня»; но если последний импорт был раньше
    вчерашнего (пропущен день), то окно от (день импорта − 1) до сегодня — это Apify-токен last7days (окно Apify — 7 дней;
    дольше назад результатов не отдаёт). Импорт вчера или сегодня — как раньше: окно и так закрывает всё. Дату определить
    нельзя — как раньше."""
    given = getattr(a, "results_days", None)
    if given:
        return list(given)
    last = _last_import_day()
    today = datetime.date.today()
    coverage = _coverage()
    if coverage.get("status") == "limit" or any(
        0 <= (today - datetime.date.fromisoformat(d)).days <= 6 for d in coverage.get("limited", [])
    ):
        return ["yesterday", "today"]
    if any(2 <= (today - datetime.date.fromisoformat(d)).days <= 6 for d in coverage["pending"]):
        return ["last7days"]
    if last is not None and last < datetime.date.today() - datetime.timedelta(days=1):
        gap = (datetime.date.today() - last).days
        print(f"   Последний импорт результатов {last.isoformat()} ({gap} дн. назад): беру окно last7days, чтобы не оставить дыру в базе"
              + (" (старше 7 дней Apify результатов не отдаёт)." if gap > 6 else "."))
        return ["last7days"]
    return ["yesterday", "today"]


def _import_results(fn: str, notes: list[str]) -> int:
    """import-flashscore для оплаченного файла. Сбой импорта (в том числе SystemExit) не останавливает запуск: файл остаётся на
    диске, а команду для повтора видно в предупреждении. -> сколько матчей добавлено."""
    try:
        return import_flashscore_cmd(argparse.Namespace(file=fn)) or 0
    except (Exception, SystemExit) as e:
        _note(notes, f"⚠ Результаты получены (оплачены), но не импортированы: {_why(e, 200)}. Файл сохранён: {fn}; "
                     f"повтор: {_me()} import-flashscore {fn}. База и разбор вчерашних прогнозов — без них.")
        return 0


def _fetch_results(a: argparse.Namespace, token: str | None, cap: float, notes: list[str]) -> tuple[int, float]:
    """Результати (Apify -> data/fs_raw_*.json -> import-flashscore) і Cito. -> (нових матчів у базі, витрачено $)."""
    days = _results_days(a)
    day = datetime.date.today()
    _mark_window(days, "running", day, notes)
    print(f"1/3 Результати ({', '.join(days)})...")
    cost = 0.0
    try:
        res = _apify_run({"dates": days, "matchStatus": ["finished"], "tournaments": ITF_W, "includeStatistics": False,
                          "maxResults": a.max_results}, token, cap)
    except SystemExit as e:
        res = None
        notes.append(f"⚠ Результаты не получены ({str(e.code)[:200]}). База и разбор вчерашних прогнозов — без них.")
        print("   " + notes[-1])
    added = 0
    status = "network"
    if res is not None:
        cost += APIFY_START_USD + APIFY_MATCH_USD * len(res)
        warn = format_warning(res, APIFY_RESULT_FIELDS, "Apify, результаты")
        if warn:
            _note(notes, warn)
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        fn = os.path.join(DATA_DIR, f"fs_raw_{stamp}_{uuid.uuid4().hex}.json")
        with atomic_write(fn, encoding="utf-8", overwrite=False) as f:
            json.dump(res, f, ensure_ascii=False)
        before = len(notes)
        added = _import_results(fn, notes)
        status = ("import" if len(notes) > before else "empty" if not res else
                  "limit" if len(res) >= a.max_results else "format" if warn else "ok")
    _mark_window(days, status, day, notes)
    if not getattr(a, "no_cito", False):     # безкоштовно, з кваліфікацією; без ключа .cito_key нічого не робить (T-026)
        try:
            c_added, c_used = cito_daily()
            added += c_added
            if c_used:
                print(f"   Cito: додано {c_added}, кредитів {c_used}")
        except CitoError as e:
            notes.append(f"⚠ Результаты Cito не получены ({str(e)[:150]}).")
            print("   " + notes[-1])
    return added, cost


def _after_results(a: argparse.Namespace, added: int, staged: bool, notes: list[str]) -> bool:
    """Перебудова після результатів. staged (--research, --prepare): одразу і без зупинки запуску — відбір пар має йти
    по свіжій базі. -> True, якщо перебудову відкладено до кінця добору (звичайний auto з --fill-usd)."""
    fresh = bool(added) or _data_newer_than_model()      # импорт был, а build не состоялся (сбой, обрыв) -> data/ новее модели
    if fresh and getattr(a, "fill_usd", 0) > 0 and not staged:
        print("2/3 Нові матчі є; модель перебудую один раз, після підтягування гравчинь.")
        return True
    if fresh:
        print("2/3 Перебудова моделі (кілька хвилин)...")
        if staged:
            _build_or_note(a, notes)
        else:
            build_or_skip(a)
    else:
        print("2/3 Нових матчів немає, модель не чіпаю.")
    return False


def _fetch_schedule(a: argparse.Namespace, src: str, token: str | None, cap: float,
                    notes: list[str]) -> tuple[list[dict], float]:
    """Розклад (Apify; якщо недоступний — OddsPapi) -> schedule.json. -> (матчі, витрачено $)."""
    print(f"3/3 Розклад ({', '.join(a.days)})...")
    cost = 0.0
    if src == "apify":
        try:
            sch = _apify_run({"dates": a.days, "matchStatus": ["scheduled"], "tournaments": ITF_W, "includeStatistics": False,
                              "maxResults": a.max_results}, token, cap)
            cost += APIFY_START_USD + APIFY_MATCH_USD * len(sch)
            warn = format_warning(sch, APIFY_SCHEDULE_FIELDS, "Apify, расписание")
            if warn:
                _note(notes, warn)
        except SystemExit as e:
            print(f"   Apify: {str(e.code)[:300]}\n   Беру розклад з OddsPapi (неповний: лише матчі, які покриває провайдер).")
            notes.append("⚠ Расписание из OddsPapi (Apify недоступен): части турниров может не быть.")
            try:
                sch = _schedule_with_budget(a)
            except SystemExit as e2:
                raise SystemExit(f"Розкладу немає. Apify: {str(e.code)[:300]}\nOddsPapi: {e2.code}")
        else:
            if not sch:                                   # сбой актора отдаёт []: не затирать расписание пустым без попытки OddsPapi
                sch = _empty_schedule_fallback(a, notes)
    else:
        sch = _schedule_with_budget(a)
    with atomic_write(os.path.join(HERE, "schedule.json"), "w", encoding="utf-8") as f:     # обірваний запис не лишає битого розкладу
        json.dump(sch, f, ensure_ascii=False)
    return sch, cost


def _schedule_with_budget(a: argparse.Namespace) -> list[dict]:
    """Запасне джерело також використовує квоту. Нульовий бюджет забороняє запит до читання ключа."""
    for key in ("oddspapi_max", "oddspapi_month_cap"):
        value = getattr(a, key, None)
        if value is not None and value <= 0:
            raise SystemExit("запити OddsPapi вимкнені лімітом запуску")
    return oddspapi_schedule(a.days)


def _empty_schedule_fallback(a: argparse.Namespace, notes: list[str]) -> list[dict]:
    """Apify ответил, но матчей нет: сбой актора или пустые дни. Пробуем OddsPapi (неполный, но не пустой); нет данных и там —
    честно пустое расписание, как раньше, и предупреждение. -> список матчей."""
    print("   Apify вернул пустое расписание (сбой актора или нет матчей). Пробую OddsPapi.")
    try:
        alt = _schedule_with_budget(a)
    except SystemExit as e:
        _note(notes, f"⚠ Расписание Apify пустое, OddsPapi недоступен ({_why(e)}): прогнозов может не быть.")
        return []
    if alt:
        _note(notes, "⚠ Расписание Apify пустое; взято из OddsPapi: части турниров может не быть.")
    else:
        _note(notes, "⚠ Расписание пустое и у Apify, и у OddsPapi: прогнозов не будет.")
    return alt


def _fill_token(a: argparse.Namespace, token: str | None, notes: list[str]) -> str | None:
    """Ключ Apify для платного добору, якщо його ще не брали (вечір: розклад з OddsPapi, а Apify потрібен лише для fill)."""
    if getattr(a, "fill_usd", 0) and a.fill_usd > 0 and not token:
        try:
            return _apify_token()
        except SystemExit:
            notes.append("⚠ Подтягивание игроков пропущено: нет ключа Apify (.apify_token).")
            print("   " + notes[-1])
    return token


def _old_fill(a: argparse.Namespace, sch: list[dict], token: str, notes: list[str],
              pending_build: bool) -> tuple[float, bool]:
    """Добір без --research і --prepare (apify._fill_pick). -> (витрачено $, чи потрібна перебудова)."""
    try:
        names, est = _pick_for_fill(a, sch)
    except NoCore as e:                          # без моделі нікого не відібрати: перебудова зараз, а не після добору
        _rebuild_unusable(a, e)
        pending_build = False
        names, est = _pick_for_fill(a, sch)
    if not names:
        print("+  Підтягувати матчі гравчинь не треба (усіх уже оновлено або немає пар із розривом чи застарілими даними).")
        return 0.0, pending_build
    print(f"+  Свіжі матчі гравчинь (пари з розривом, потім застарілі дані): {len(names)}, кошторис ≈ ${est:.2f}, "
          f"стеля ${a.fill_usd:.2f}...")
    try:
        added, usd = sol_fill(names, token, a.fill_usd, quiet=True)
    except SystemExit as e:
        print(f"   пропущено: {str(e.code)[:200]}")
        notes.append(f"⚠ Подтягивание игроков не удалось ({str(e.code)[:150]}). Прогнозы — по базе без него.")
        return 0.0, pending_build
    return usd, pending_build or bool(added)


def _print_cost(a: argparse.Namespace, cost: float, unknown: bool, cap: float) -> None:
    if unknown:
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
    _warn_fill_options(a, "--research", "прохід 1")
    res = _first_pass(a, sch, notes)
    budget = getattr(a, "fill_usd", 0) or 0
    if budget <= 0:
        print("+  Без --fill-usd платного добору немає: лише два проходи і research.csv.")
        return 0.0
    if res is None or not token:                  # причину вже записано в notes
        return 0.0
    return _paid_fill(a, res, budget, token, notes, "Добір за проходом 1")


def _warn_fill_options(a: argparse.Namespace, flag: str, who: str) -> None:
    if getattr(a, "fill_min_share", None) is not None or getattr(a, "fill_stale_days", None) is not None:
        print(f"⚠ З {flag} параметри --fill-min-share і --fill-stale-days не діють: кого добирати, вирішує {who}.")


def _paid_fill(a: argparse.Namespace, res: "_research.Research", budget: float, token: str, notes: list[str],
               label: str) -> float | None:
    """research.fill_list за списком res і платний добір. -> витрачено, $; None — добір упав і витрати невідомі."""
    try:
        names, est = _research.fill_list(res, budget)
    except (Exception, SystemExit) as e:
        _note(notes, f"⚠ Подтягивание игроков не запускалось: список не составлен ({_why(e)}).")
        return 0.0
    if not names:
        print("+  Платно добирати нікого (немає пробілів, замалий бюджет або вже підтягнуто).")
        return 0.0
    return _research_fill(a, names, est, token, notes, label)


def _research_fill(a: argparse.Namespace, names: list[str], est: float, token: str, notes: list[str],
                   label: str = "Добір за проходом 1") -> float | None:
    """Платний добір цих гравчинь і build, якщо з'явились матчі. -> витрачено, $; None — невідомо."""
    shown = ", ".join(names[:12]) + (" …" if len(names) > 12 else "")
    print(f"+  {label}: гравчинь {len(names)} ({shown}), кошторис ≈ ${est:.2f}, стеля ${a.fill_usd:.2f}...")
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
        left = _research.paid_gaps_left(res)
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


# ---------- ранок, крок 1 (--prepare): список пар для ручного дозаповнення ----------
def _prep_list(a: argparse.Namespace, sch: list[dict], notes: list[str]) -> "_research.Research | None":
    """research.prepare_list; модель непридатна — перебудова і ще раз. None = не вдалося (причина в notes)."""
    try:
        try:
            return _research.prepare_list(sch, min_share=a.min_share, min_score=a.min_score)
        except NoCore as e:
            _rebuild_unusable(a, e)
            return _research.prepare_list(sch, min_share=a.min_share, min_score=a.min_score)
    except (Exception, SystemExit) as e:
        _note(notes, f"⚠ Список пар не составлен ({_why(e)}).")
        return None


def _prepare_stage(a: argparse.Namespace, sch: list[dict], token: str | None, notes: list[str]) -> float | None:
    """З --fill-usd: платний добір гравчинь із пробілами за списком пар (як у --research, але список — prepare_list,
    у порядку найкращих пар), build, якщо добір дав матчі. -> витрачено, $; None — добір упав і витрати невідомі."""
    budget = getattr(a, "fill_usd", 0) or 0
    if budget <= 0:
        print("+  Без --fill-usd платного добору немає: лише список пар.")
        return 0.0
    if not token:                                 # причину вже записано в notes
        return 0.0
    _warn_fill_options(a, "--prepare", "список пар")
    print("Список пар для платного добору (без журналів, Telegram і OddsPapi)...")
    res = _prep_list(a, sch, notes)
    if res is None:
        return 0.0
    return _paid_fill(a, _research.by_priority(res), budget, token, notes, "Добір за списком пар")


def _prepare_finish(a: argparse.Namespace, sch: list[dict], notes: list[str]) -> None:
    """Список пар по базі після добору: консоль, research.csv, шаблони research_add*.csv, одне повідомлення в Telegram.
    Відмови тут запуск не зупиняють."""
    res = _prep_list(a, sch, notes)
    sheet = os.path.basename(_research.RESEARCH_FILE)
    if res is not None:
        print("\n" + "\n".join(_research.prepare_report(res, a.min_share)))
        try:
            n = _research.write_sheet(res, _research.prepare_rows(res))
            print(f"\nРучний лист: {_research.RESEARCH_FILE} (гравчинь: {n})")
        except Exception as e:                    # найчастіше OSError: файл відкритий в Excel
            _note(notes, f"⚠ {sheet} не записан (открыт в Excel?): {_why(e)}. После закрытия: {_me()} research")
    for make, path in ((_research.ensure_template, _research.ADD_TEMPLATE),
                       (_research.ensure_junior_template, _research.ADD_JUNIOR_TEMPLATE)):
        try:
            if make():
                print(f"Створено шаблон {path}")
        except Exception as e:
            print(f"⚠ Шаблон {os.path.basename(path)} не создан: {_why(e)}")
    print(f"Далі: сторінки гравчинь із сайту ITF скопіюй у файл і запусти {_me()} research-itf файл.txt (перевірка: "
          f"--dry); або впиши матчі в {os.path.basename(_research.ADD_TEMPLATE)} (WTA — з колонкою level), "
          f"юніорські — в {os.path.basename(_research.ADD_JUNIOR_TEMPLATE)}; "
          f"потім {_me()} forecast --oddspapi --telegram")
    if getattr(a, "telegram", False):
        today = datetime.date.today().toordinal()
        parts = [_research.prepare_text(res, today)] if res is not None else ["ITF bot: список пар не составлен."]
        ok, msg = tg_send("\n\n".join(parts + (["\n".join(notes)] if notes else [])))
        print(("✔ " if ok else "✘ ") + msg)


# ---------- ранок, крок 2: forecast ----------
def forecast_cmd(a: argparse.Namespace) -> None:
    """Ручні матчі (research_add.csv, research_add_junior.csv) -> build, якщо база новіша за модель -> прогнози
    по schedule.json від auto --prepare (core_scan_cmd). Зупинка з помилкою (зокрема помилка в ручному файлі) з
    --telegram іде в чат, як у auto."""
    _guarded(a, _forecast_run, "запуск forecast")


def _forecast_run(a: argparse.Namespace) -> None:
    sched = os.path.join(HERE, "schedule.json")
    if not os.path.exists(sched):
        raise SystemExit(f"Нет расписания {os.path.basename(sched)}: сначала {_me()} auto --prepare")
    added = _forecast_import(a)
    notes: list[str] = []
    if added or _data_newer_than_model():
        print("Перебудова моделі (кілька хвилин)...")
        _build_or_note(a, notes)
    else:
        print("Нових матчів у базі немає, model.json актуальний: не перебудовую.")
    if notes and getattr(a, "telegram", False):
        tg_send("ITF bot:\n" + "\n".join(notes))
    try:
        core_scan_cmd(a)
    except NoCore as e:
        _rebuild_unusable(a, e)
        core_scan_cmd(a)


def _forecast_import(a: argparse.Namespace) -> int:
    """research-add обох ручних файлів (порожній чи лише шапка — нічого). Повтор того самого файлу нічого не дублює.
    Помилка у файлі — SystemExit від research_add_cmd: нічого з цього файлу не записано, запуск зупиняється.
    -> скільки матчів додано в базу (юніорські не рахуються: build їм не потрібен)."""
    added = 0
    adult = getattr(a, "add", None) or _research.ADD_TEMPLATE     # юніорські рядки чекають гравчинь саме цього файлу
    for given, default, junior in ((getattr(a, "add", None), _research.ADD_TEMPLATE, False),
                                   (getattr(a, "junior_add", None), _research.ADD_JUNIOR_TEMPLATE, True)):
        path = given or default
        if not os.path.exists(path):
            if given:
                raise SystemExit(f"Нет файла {path}")
            print(f"{os.path.basename(path)}: немає, пропускаю.")
            continue
        print(f"Ручні матчі{' (юніорські)' if junior else ''}: {os.path.basename(path)}...")
        n = _research.research_add_cmd(argparse.Namespace(file=path, junior=junior, auto_build=True,
                                                          adult_file=adult)) or 0
        if not junior:
            added += n
    return added


def _data_newer_than_model() -> bool:
    """Перевіряємо склад, вміст, рішення щодо імен і формули. Юніорські дані читаються окремо."""
    from .model import needs_build
    return needs_build(MODEL_FILE)


def _review_safely(a, notes):
    """_review_yesterday для _auto_run. Сбой записи журнала (файл открыт в Excel — PermissionError, занятая блокировка —
    LockTimeout; оба OSError) не останавливает запуск: предупреждение уходит в notes (и в Telegram вместе с прогнозами)."""
    try:
        _review_yesterday(a, notes)
    except OSError as e:
        _note(notes, f"⚠ {os.path.basename(_pred.PRED_LOG)} не обновлён, разбор вчерашних прогнозов пропущен "
                     f"({_why(e)}; открыт в Excel?). Прогнозы дня это не затрагивает.")
    except Exception as e:                           # разбор вторичен: прогнозы дня важнее
        _note(notes, f"⚠ Разбор вчерашних прогнозов не удался ({_why(e)}). Прогнозы дня это не затрагивает.")


def _review_yesterday(a, notes):
    """Дописывает факт в predictions.csv и печатает (с --telegram ещё и отправляет) обзор вчерашних прогнозов."""
    with journal_lock(_pred.PRED_LOG):              # прочитане тут fill_results переписує: один цикл під блокуванням (T-003)
        rows = _pred.read()
        if not rows:
            return
        rows, filled, left = _pred.fill_results(rows)
    txt = _pred.review_text(rows)
    print(f"   Прогнози минулих днів: дописано результатів {filled}, ще чекають {left}.\n" + txt)
    if getattr(a, "telegram", False):
        tg_send("\n".join(notes + [_pred.review_text(rows, chat=True)]))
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

"""watch: уведомление о выходе в лайв матчей женского ITF (в том числе квалификации).

Источник — открытый API Polymarket Gamma (решение владельца 14.12.2026): серия ITF, у идущего матча есть live и
startTime. Из Польши он доступен только через VPN владельца; бот блокировку не обходит. Время начала постоянно переносят:
сигналом служит сам признак «идёт», а не расписание. Без входа, без ключей и без ставок; цены не читаются, прогноз берётся
из predictions.csv. Если сервис отказывает (401/403), наблюдение останавливается: отказ не обходим. Страница Betclic /live
как источник убрана 14.12.2026: с VPN она отвечает 403, а счёт владельцу не нужен.
"""
import argparse, csv, datetime, gzip, http.client, json, os, re, sys, time, urllib.error, urllib.request, zlib
from collections.abc import Callable
from dataclasses import dataclass

from . import pick as _pick
from .config import HERE
from .core.match import _is_sel
from .integrations.oddspapi import _ru_verdict
from .integrations.telegram import _tg_conf, tg_send
from .journals import predictions as _pred
from .name_links import Links, is_other, load_links_safe, same_as
from .util import (LockTimeout, _fnum, atomic_write, file_lock, fold_words, journal_lock, parse_start_ts, redact,
                   same_player, translit_match)

GAMMA_URL = "https://gamma-api.polymarket.com/events"
GAMMA_SERIES = "11634"                                # серия ITF; тег ITF (104923) в /events пуст (14.12.2026)
GAMMA_PAGE = 100                                      # больше 50 — ответ только в gzip (Accept-Encoding есть в fetch)
GAMMA_PAGES = 10                                      # потолок страниц за опрос: 1000 событий за PRED_DAYS дней
GAMMA_FIELDS = ("id", "title")                        # live есть только у начавшихся матчей
SCHEDULE_FILE = os.path.join(HERE, "schedule.json")  # расписание утреннего auto --prepare
SEEN_FILE = os.path.join(HERE, "watch_seen.json")     # {id матча источника: день уведомления} — чтобы не повторяться
SEEN_DAYS = 3
MIN_INTERVAL = 30                                     # секунд: чаще сервис не спрашивать
MAX_PAUSE = 600
FAILS_ALERT = 5                                       # столько сбоев подряд — сообщить, что уведомлений сейчас нет
PRED_DAYS = 3  # прогноз перенесённого матча ищется в стольких днях от сегодняшнего
BATCH = 10                                            # матчей в одном сообщении: короче предела Telegram
_COLORS = {v: k for k, v in _pred.REL_CODES.items()}


class WatchError(Exception):
    """Временный сбой источника: повторить позже (wait — сколько секунд просит подождать сам сайт)."""

    def __init__(self, text: str, wait: int = 0):
        super().__init__(text)
        self.wait = wait


class Refused(Exception):
    """Сайт отказал в доступе: остановиться."""


@dataclass(frozen=True)
class LiveMatch:
    id: str
    p1: str
    p2: str
    tournament: str
    qual: bool
    start: str          # ЧЧ:ММ местного времени или ''


# ---------- источник ----------
def fetch(url: str, site: str = "Polymarket") -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "itf-bot", "Accept-Encoding": "gzip"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read()
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise Refused(f"{site} отказал в доступе (HTTP {e.code})")
        after = str((e.headers or {}).get("Retry-After") or "")
        raise WatchError(f"{site}: HTTP {e.code}", int(after) if after.isdigit() else MAX_PAUSE if e.code == 429 else 0)
    except (http.client.HTTPException, OSError) as e:      # URLError — тоже OSError; обрыв тела ответа — HTTPException
        vpn = " (VPN включён?)" if site == "Polymarket" else ""
        raise WatchError(redact(f"нет связи с {site}{vpn}: {e}"))
    try:
        return (gzip.decompress(body) if body[:2] == b"\x1f\x8b" else body).decode("utf-8")
    except (OSError, EOFError, UnicodeDecodeError, zlib.error) as e:
        raise WatchError(f"ответ не читается: {e}")


# ---------- источник Polymarket Gamma ----------
def gamma_url(offset: int, now: datetime.datetime | None = None) -> str:
    """Открытые события серии ITF, созданные не раньше PRED_DAYS дней назад: перенесённый матч тоже попадёт. Порядок по
    id — страницы не перекрываются (без него порядок не гарантирован)."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    since = (now - datetime.timedelta(days=PRED_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (f"{GAMMA_URL}?series_id={GAMMA_SERIES}&closed=false&order=id&ascending=true&limit={GAMMA_PAGE}"
            f"&offset={offset}&start_date_min={since}")


def gamma_events() -> list[dict]:
    """Все страницы ответа. Не список или у большинства событий нет нужных полей — WatchError (формат изменился)."""
    out: list[dict] = []
    for page in range(GAMMA_PAGES):
        try:
            d = json.loads(fetch(gamma_url(page * GAMMA_PAGE), "Polymarket"))
        except ValueError as e:
            raise WatchError(f"Polymarket: ответ не JSON ({e})")
        if not isinstance(d, list):
            raise WatchError("Polymarket: ответ не список событий — формат изменился")
        out += d
        if len(d) < GAMMA_PAGE:
            break
    else:
        _say(f"✘ Polymarket: больше {GAMMA_PAGES * GAMMA_PAGE} событий, список мог обрезаться")
    good = [x for x in out if isinstance(x, dict) and all(k in x for k in GAMMA_FIELDS)]
    if len(good) * 2 < len(out):
        raise WatchError("Polymarket: у событий нет нужных полей — формат изменился")
    return good


_GAMMA_TITLE = re.compile(r"^\s*(?P<tour>[^:]+):\s*(?P<p1>.+?)\s+vs\.?\s+(?P<p2>.+?)\s*$")


def gamma_to_live(x: dict) -> LiveMatch | None:
    """Событие Gamma -> LiveMatch; не идёт сейчас (или уже закончено), не женский ITF (W15…W100) или пары -> None.
    Турнир — eventMetadata.league, а если там не «W…» — начало title."""
    m = _GAMMA_TITLE.match(str(x.get("title") or ""))
    if x.get("live") is not True or x.get("ended") is True or not m:
        return None
    meta = x.get("eventMetadata") if isinstance(x.get("eventMetadata"), dict) else {}
    women = [t for t in (str(meta.get("league") or "").strip(), m.group("tour").strip()) if re.match(r"W\d{2,3}\b", t)]
    teams = [str(t.get("name") or "").strip() for t in x.get("teams") or [] if isinstance(t, dict)]
    names = teams if len(teams) == 2 and all(teams) else [m.group("p1"), m.group("p2")]
    if not women or any("/" in n for n in names):
        return None
    tour = women[0]
    ts = parse_start_ts(x.get("startTime"))
    start = datetime.datetime.fromtimestamp(ts).strftime("%H:%M") if ts is not None else ""
    qual = "qualifying" in str(x.get("description") or "").lower()
    return LiveMatch(f"pm:{x['id']}", names[0], names[1], tour, qual, start)


def _safe_gamma(x: dict) -> LiveMatch | None:
    try:
        return gamma_to_live(x)
    except (AttributeError, KeyError, TypeError, ValueError) as e:
        _say(f"✘ событие {x.get('id')} пропущено: {type(e).__name__}")
        return None


def gamma_matches() -> list[LiveMatch]:
    return list({m.id: m for m in map(_safe_gamma, gamma_events()) if m}.values())


# ---------- пары из расписания и прогнозов ----------
@dataclass(frozen=True)
class Planned:
    """Пара из schedule.json (row=None) или из predictions.csv (row — строка журнала)."""
    p1: str
    p2: str
    day: datetime.date
    tournament: str
    row: dict | None = None


@dataclass(frozen=True)
class Found:
    """Пара лайва нашлась в расписании или прогнозах. level: SAME — обе игрок по same_player или name_links; TRANSLIT —
    хотя бы одна только в другой транслитерации (util.translit_match: TRANSLIT — все слова, TYPO — ещё одна опечатка);
    PROBABLE — тот же турнир и совпала одна игрок, соперница записана иначе или заменена.
    diff — (имя в источнике лайва, имя у бота, уровень игрок) для несовпавших написаний."""
    plan: Planned
    level: str
    diff: tuple[tuple[str, str, str], ...] = ()


SAME, TRANSLIT, TYPO, PROBABLE = "same", "translit", "typo", "probable"
_RANK = {"": 0, PROBABLE: 1, TRANSLIT: 2, SAME: 3}
_TOUR_SKIP = {"itf", "kwalifikacje", "qualification", "qualifying", "women", "singles"}
# общие начала названий городов: San Jose и San Diego — разные турниры
_CITY_COMMON = {"san", "santa", "santo", "sao", "saint", "sainte", "port", "porto", "puerto", "punta", "new", "north",
                "south", "east", "west", "del", "das", "dos", "los", "las", "city"}


def _same(a: str, b: str, links: Links) -> bool:
    return same_player(a, b) or same_player(same_as(a, links) or a, same_as(b, links) or b)


def player_level(live: str, planned: str, links: Links) -> str:
    """Одна ли игрок: SAME, TRANSLIT, TYPO или ''. Решение владельца «другая» (name-link --other) сильнее сходства."""
    if is_other(live, planned, links):
        return ""
    if _same(live, planned, links):
        return SAME
    return {"A": TRANSLIT, "B": TYPO}.get(translit_match(live, planned), "")


def same_tournament(a: str, b: str) -> bool:
    """Та же категория (w15) и общее слово города или его начало: города бывают в местном написании ('Ołomuniec').
    Частицы, номера ('de', '2') и общие начала городов ('San', 'Port') городом не считаются."""
    wa, wb = (set(fold_words(x)) - _TOUR_SKIP for x in (a, b))
    la, lb = ({w for w in s if re.fullmatch(r"w\d{2,3}", w)} for s in (wa, wb))
    if not la or la != lb:
        return False
    ca, cb = ({w for w in s - la - _CITY_COMMON if len(w) >= 3 and not w.isdigit()} for s, la in ((wa, la), (wb, lb)))
    return bool(ca & cb) or any(len(x) >= 4 and len(y) >= 4 and x[:4] == y[:4] for x in ca for y in cb)


def pair_level(m: LiveMatch, p: Planned, links: Links) -> tuple[str, tuple[tuple[str, str, str], ...]]:
    """Лучшее совпадение пары в любом порядке игрок -> (уровень, разошедшиеся написания)."""
    best: tuple[str, tuple[tuple[str, str, str], ...]] = ("", ())
    for a, b in ((p.p1, p.p2), (p.p2, p.p1)):
        l1, l2 = player_level(m.p1, a, links), player_level(m.p2, b, links)
        if l1 and l2:
            lvl = SAME if l1 == l2 == SAME else TRANSLIT
        elif (l1 or l2) and same_tournament(m.tournament, p.tournament):
            lvl = PROBABLE
        else:
            continue
        if _RANK[lvl] > _RANK[best[0]]:
            best = (lvl, tuple((x, y, lv) for x, y, lv in ((m.p1, a, l1), (m.p2, b, l2)) if lv != SAME))
    return best


def find_plan(m: LiveMatch, plans: list[Planned], links: Links, today: datetime.date) -> Found | None:
    """Пара не дальше PRED_DAYS дней (перенос), PROBABLE — только сегодняшняя: вчерашняя пара той же игрок — другой матч
    (квалификация идёт круг в день). Несколько — лучший уровень, затем ближе к сегодня, затем позже."""
    best, key = None, None
    for p in plans:
        gap = abs((p.day - today).days)
        if gap > PRED_DAYS:
            continue
        lvl, diff = pair_level(m, p, links)
        if not lvl or (lvl == PROBABLE and gap):
            continue
        k = (_RANK[lvl], -gap, p.day)
        if key is None or k > key:
            best, key = Found(p, lvl, diff), k
    return best


def _day(x: object) -> datetime.date | None:
    try:
        return datetime.date.fromisoformat(str(x)[:10])
    except ValueError:
        return None


def _local_day(start: object) -> datetime.date | None:
    """День матча по местному времени из startTime (UTC): поле date — день UTC, матч в 23:00Z — уже завтра."""
    ts = parse_start_ts(start)
    return None if ts is None else datetime.datetime.fromtimestamp(ts).date()


def plans_from_rows(rows: list[dict]) -> list[Planned]:
    """Строки predictions.csv ещё без результата: сыгранный матч — не сегодняшний реванш."""
    out = []
    for r in rows:
        day = _day(r.get("match_day"))
        if day and not r.get("result") and r.get("p1") and r.get("p2"):
            out.append(Planned(r["p1"], r["p2"], day, r.get("tournament") or "", r))
    return out


def plans_from_schedule(items: list) -> list[Planned]:
    """Одиночные пары schedule.json (формат auto: homePlayer, awayPlayer, startTime или date, tournament)."""
    out = []
    for x in items:
        if not isinstance(x, dict) or x.get("isDoubles"):
            continue
        day = _local_day(x["startTime"]) if x.get("startTime") else None
        day, a, b = day or _day(x.get("date")), str(x.get("homePlayer") or ""), str(x.get("awayPlayer") or "")
        if day and a and b and "/" not in a + b:
            out.append(Planned(a, b, day, str(x.get("tournament") or "")))
    return out


def forecast_for(m: LiveMatch, rows: list[dict], links: Links, today: datetime.date) -> dict | None:
    """Строка predictions.csv той же пары (обе игрок, любой порядок) не дальше PRED_DAYS дней и ещё без результата."""
    f = find_plan(m, plans_from_rows(rows), links, today)
    return f.plan.row if f and f.level != PROBABLE else None


def lookup(m: LiveMatch, fplans: list[Planned], splans: list[Planned], links: Links,
           today: datetime.date) -> tuple[Found | None, Found | None]:
    """-> (пара в прогнозах, пара в расписании). «Вероятный» прогноз отбрасывается, если расписание знает пару точнее:
    это прогноз на другую соперницу."""
    fc, sc = find_plan(m, fplans, links, today), find_plan(m, splans, links, today)
    if fc and fc.level == PROBABLE and sc and sc.level != PROBABLE:
        fc = None
    return fc, sc


def _starred(r: dict) -> bool:
    """Отобранная пара, прошедшая условия утреннего чата (pick.chat_ok, решение владельца 12.12.2026)."""
    return _is_sel(r.get("verdict") or "") and _pick.chat_ok(
        _fnum(r.get("rel")) or 0.0, _COLORS.get(r.get("rel_color") or "", ""), bool(r.get("pick")), _prob(r.get("p20")))


def _prob(x: object) -> float | None:
    try:
        return float(str(x))
    except ValueError:
        return None


def _forecast_line(m: LiveMatch, r: dict, star_ok: bool = True) -> str:
    """Главный выбор — только у надёжных пар (⭐): остальные утром в чат не идут."""
    fav = r.get("fav") or "?"
    same_surname = _pick.short(m.p1) == _pick.short(m.p2)
    parts = [_ru_verdict(r.get("verdict") or "?"), f"сильнее {fav if same_surname else _pick.short(fav)}"]
    score = _fnum(r.get("score"))
    if score is not None:
        parts.append(f"оценка {score:.0f}")
    if star_ok and _starred(r):
        parts.append(f"главный выбор: {_pick.code_text(r['pick'])}")
    if r.get("rel"):
        parts.append(f"надёжность данных {r['rel']}")
    return "Бот: " + " · ".join(parts)


def _names_line(f: Found) -> str:
    """Чем написание у бота отличается от источника лайва."""
    p = f.plan
    if f.level == PROBABLE:
        return f"⚠ Вероятно, у бота это пара {p.p1} — {p.p2} (тот же турнир, совпала одна игрок; соперница другая?)"
    return "Имена у бота: " + ", ".join(f"{y} (в лайве {x})" for x, y, _lv in f.diff)


def _plan_line(m: LiveMatch, fc: Found | None, sc: Found | None, read_pred: bool, read_sched: bool) -> str:
    if fc:
        return _forecast_line(m, fc.plan.row or {}, fc.level != PROBABLE)
    if not read_pred:
        return "Прогноз не прочитан: predictions.csv занят"
    if sc:
        return "В расписании бота, прогноза нет"
    return "Нет в расписании бота" if read_sched else "Прогноза бота нет; расписание не прочитано"


def match_text(m: LiveMatch, fc: Found | None, sc: Found | None = None, read_pred: bool = True,
               read_sched: bool = True) -> str:
    """fc — пара в predictions.csv, sc — в schedule.json (см. lookup). ⭐ — только если пара прогноза совпала по обеим
    игрок без опечатки: «вероятная» пара или имя с опечаткой могут быть другим матчем."""
    star = (fc is not None and fc.level != PROBABLE and all(lv != TYPO for *_n, lv in fc.diff)
            and _starred(fc.plan.row or {}))
    head = f"🎾 {'⭐ ' if star else ''}В лайве: {m.p1} — {m.p2}"
    info = [m.tournament, "квалификация" if m.qual else "основная сетка"]
    if m.start:
        info.append(f"начало {m.start}")
    lines = [head, " · ".join(info)]
    ref = max((f for f in (fc, sc) if f), key=lambda f: _RANK[f.level], default=None)
    if fc and fc.level == PROBABLE:                   # прогноз на «вероятную» пару — предупредить всегда
        ref = fc
    if ref and ref.level != SAME:
        lines.append(_names_line(ref))
    lines.append(_plan_line(m, fc, sc, read_pred, read_sched))
    return "\n".join(lines)


def link_hints(found: list[tuple[LiveMatch, Found | None, Found | None]], links: Links) -> list[str]:
    """Команды name-link для написаний, найденных только транслитерацией: решение — за владельцем, бот не пишет сам.
    name-link принимает лишь имя базы: в прогнозах оно и есть, у расписания ('Yushchenko O.') — только через связку."""
    out: list[str] = []
    for _m, fc, sc in found:
        for f, from_base in ((fc, True), (sc, False)):
            for x, y, lv in f.diff if f else ():
                base = same_as(y, links) or (y if from_base else None)
                cmd = f'python itf_bot.py name-link "{x}" "{base}"'
                if base and lv in (TRANSLIT, TYPO) and cmd not in out:
                    out.append(cmd)
    return out


# ---------- состояние ----------
def load_seen(today: datetime.date) -> dict[str, str]:
    """Уже отправленные матчи за SEEN_DAYS дней. Файла нет или он испорчен — пусто (худшее — повтор уведомления)."""
    try:
        with open(SEEN_FILE, encoding="utf-8") as f:
            d = json.load(f)
        oldest = (today - datetime.timedelta(days=SEEN_DAYS)).isoformat()
        return {str(k): str(v) for k, v in d.items() if str(v) >= oldest}
    except (OSError, ValueError, AttributeError):
        return {}


def save_seen(seen: dict[str, str]) -> None:
    """Файл занят — не падать: до перезапуска от повторов защищает память процесса."""
    try:
        with atomic_write(SEEN_FILE, encoding="utf-8") as f:
            json.dump(seen, f, ensure_ascii=False, indent=0)
    except OSError as e:
        _say(f"✘ {os.path.basename(SEEN_FILE)} не записан ({e}): после перезапуска возможны повторы")


def _read_forecasts() -> list[dict] | None:
    """predictions.csv под блокировкой журнала: открытый на чтение файл мешал бы записи прогноза. Не вышло — None."""
    try:
        with journal_lock(_pred.PRED_LOG, timeout=5):
            return _pred.read()
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        _say(f"✘ predictions.csv не прочитан ({type(e).__name__})")
        return None


_LAST_SCHEDULE: list[list] = []   # последнее прочитанное расписание: auto держит блокировку schedule.json весь запуск


def _read_schedule() -> list | None:
    """schedule.json под той же блокировкой, что у auto при записи. Файла нет — пустое расписание. Не вышло — прошлое
    прочитанное за этот запуск watch, а если его нет — None."""
    d = _load_schedule()
    if d is not None:
        _LAST_SCHEDULE[:] = [d]
        return d
    if _LAST_SCHEDULE:
        _say("  беру расписание, прочитанное раньше")
        return _LAST_SCHEDULE[0]
    return None


def _load_schedule() -> list | None:
    try:
        with journal_lock(SCHEDULE_FILE, timeout=5):
            if not os.path.exists(SCHEDULE_FILE):
                return []
            with open(SCHEDULE_FILE, encoding="utf-8") as f:
                d = json.load(f)
    except (OSError, ValueError) as e:                  # LockTimeout — тоже OSError
        _say(f"✘ schedule.json не прочитан ({type(e).__name__})")
        return None
    if not isinstance(d, list):
        _say("✘ schedule.json: не список матчей")
        return None
    return d


# ---------- цикл ----------
def _say(text: str) -> None:
    print(f"[{datetime.datetime.now():%H:%M:%S}] {text}", flush=True)


def check_once(a: argparse.Namespace, seen: dict[str, str], send: Callable[[str], tuple[bool, str]] | None) -> int:
    """Один опрос -> сколько матчей женского ITF в лайве. Новые показывает и отправляет; в seen матч попадает, только
    когда сообщение ушло (сбой Telegram — повтор при следующем опросе). Без send файл не меняется: это просмотр."""
    live = gamma_matches()
    today = datetime.date.today()
    new = [m for m in live if m.id not in seen and (m.qual or not a.qual)]
    if not new:
        return len(live)
    rows, sched, links = _read_forecasts(), _read_schedule(), load_links_safe()
    if (rows is None or sched is None) and a.mine:    # не знаем, чей это матч: спросить при следующем опросе
        return len(live)
    fplans, splans = plans_from_rows(rows or []), plans_from_schedule(sched or [])
    found = [(m, *lookup(m, fplans, splans, links, today)) for m in new]
    if a.mine:
        found = [x for x in found if x[1] or x[2]]
    for i in range(0, len(found), BATCH):
        part = found[i:i + BATCH]
        text = "\n\n".join(match_text(m, fc, sc, rows is not None, sched is not None) for m, fc, sc in part)
        ok, why = send(text) if send else (True, "")
        _say("\n" + text)  # после отправки: выделение мышью в консоли Windows останавливает вывод
        if not ok:
            _say(f"✘ {why}; повторю при следующем опросе")
            break
        seen.update((m.id, today.isoformat()) for m, _f, _s in part)
        if send:
            save_seen(seen)
        for cmd in link_hints(part, links):
            _say(f"другое написание; если это та же игрок, закрепить: {cmd}")
    return len(live)


def _loop(a: argparse.Namespace, send: Callable[[str], tuple[bool, str]] | None) -> None:
    end = time.monotonic() + a.hours * 3600 if a.hours else None
    seen = load_seen(datetime.date.today()) if send else {}
    fails, last, alerted = 0, -1, False
    while True:
        pause = a.interval
        try:
            n = check_once(a, seen, send)
            if n != last:
                _say(f"женский ITF в лайве Polymarket: {n}")
            if alerted and send:
                alerted = not send("Наблюдение за матчами снова работает.")[0]
            fails, last = 0, n
        except Refused:
            raise
        except Exception as e:  # процесс работает часами: любой сбой опроса — пауза и повтор, а не выход
            fails += 1
            why = str(e) if isinstance(e, WatchError) else redact(f"{type(e).__name__}: {e}")
            pause = max(a.interval, getattr(e, "wait", 0), min(MAX_PAUSE, a.interval * 2 ** min(fails - 1, 6)))
            _say(f"✘ {why}; повтор через {pause} с")
            if (fails >= FAILS_ALERT or pause >= MAX_PAUSE) and not alerted and send:
                alerted = send(f"⚠ Наблюдение за матчами не работает ({why}). Уведомлений о начале сейчас нет, "
                               f"следующая попытка через {pause // 60} мин.")[0]
            if a.once:
                sys.exit(1)
        if a.once or (end and time.monotonic() + pause > end):
            return
        time.sleep(pause)


def watch_cmd(a: argparse.Namespace) -> None:
    if a.interval < MIN_INTERVAL:
        sys.exit(f"--interval не меньше {MIN_INTERVAL} секунд")
    if a.telegram and not all(_tg_conf()):
        sys.exit("Telegram не настроен: нет токена или чата. Проверка — команда tg-test")
    send = tg_send if a.telegram else None
    try:
        with file_lock(SEEN_FILE + ".lock", timeout=0):
            if not a.once:
                _say(f"Слежу: Polymarket Gamma, серия ITF (нужен VPN), опрос раз в {a.interval} с. Остановить — Ctrl+C.")
            _loop(a, send)
    except LockTimeout:
        sys.exit("watch уже запущен в другом окне")
    except Refused as e:
        if send:
            send(f"⚠ {e}. Наблюдение за матчами остановлено.")
        sys.exit(f"{e}. Наблюдение остановлено.")
    except KeyboardInterrupt:
        _say("остановлено")

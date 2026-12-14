"""watch: уведомление о начале матчей женского ITF (в том числе квалификации) по открытой странице Betclic /live.

Квалификацию контора показывает только в лайве, а время начала постоянно переносят: сигналом служит само появление матча
в лайве, а не расписание. Публичные страницы без входа и без ставок; robots.txt закрывает только адреса с «?»
(14.12.2026). Если сайт отказывает (401/403), наблюдение останавливается: отказ не обходим. Кэфы не читаются, прогноз
берётся из predictions.csv.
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
from .name_links import Links, load_links_safe, same_as
from .util import LockTimeout, _fnum, atomic_write, file_lock, journal_lock, redact, same_player

SITE = "https://www.betclic.pl"
LIVE_URL = SITE + "/live"                             # все виды спорта, только то, что идёт сейчас
TENNIS_URL = SITE + "/tenis-stennis"  # первые 20 матчей тенниса, лайв сверху: страховка при длинном списке
LIVE_CHECKED = 30  # при 30 матчах страница отдавала весь лайв; при большем не проверено
SEEN_FILE = os.path.join(HERE, "watch_seen.json")     # {id матча Betclic: день уведомления} — чтобы не повторяться
SEEN_DAYS = 3
MIN_INTERVAL = 30                                     # секунд: чаще одну страницу не спрашивать
MAX_PAUSE = 600
FAILS_ALERT = 5                                       # столько сбоев подряд — сообщить, что уведомлений сейчас нет
PRED_DAYS = 3  # прогноз перенесённого матча ищется в стольких днях от сегодняшнего
BATCH = 10                                            # матчей в одном сообщении: короче предела Telegram
FIELDS = ("matchId", "isLive", "contestants", "competition")
_COLORS = {v: k for k, v in _pred.REL_CODES.items()}
_STATE_RE = re.compile(r'<script id="ng-state" type="application/json">(.*?)</script>', re.S)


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
    sets: tuple[tuple[str, str], ...]
    points: tuple[str, str]

    @property
    def just_started(self) -> bool:
        """Идёт первый сет и сыграно не больше одного гейма."""
        return len(self.sets) <= 1 and sum(int(x) for s in self.sets for x in s if x.isdigit()) <= 1

    @property
    def score(self) -> str:
        return " ".join(f"{a}:{b}" for a, b in self.sets or (("0", "0"),)) + f" ({self.points[0]}:{self.points[1]})"


# ---------- источник ----------
def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "itf-bot", "Accept-Encoding": "gzip"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read()
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise Refused(f"Betclic отказал в доступе (HTTP {e.code})")
        after = str((e.headers or {}).get("Retry-After") or "")
        raise WatchError(f"HTTP {e.code}", int(after) if after.isdigit() else MAX_PAUSE if e.code == 429 else 0)
    except (http.client.HTTPException, OSError) as e:      # URLError — тоже OSError; обрыв тела ответа — HTTPException
        raise WatchError(redact(f"нет связи: {e}"))
    try:
        return (gzip.decompress(body) if body[:2] == b"\x1f\x8b" else body).decode("utf-8")
    except (OSError, EOFError, UnicodeDecodeError, zlib.error) as e:
        raise WatchError(f"ответ не читается: {e}")


def page_matches(html: str) -> list[dict]:
    """Матчи из JSON, встроенного в страницу. Формат не тот — WatchError: пустой список означал бы «матчей нет»."""
    m = _STATE_RE.search(html)
    try:
        state = json.loads(m.group(1)) if m else None
    except ValueError:
        state = None
    if not isinstance(state, dict):
        raise WatchError("на странице нет встроенных данных: формат сайта изменился")
    out, found = [], False
    for v in state.values():
        resp = v.get("response") if isinstance(v, dict) else None
        p = resp.get("payload") if isinstance(resp, dict) else None
        if not isinstance(p, dict):
            continue
        if isinstance(p.get("matches"), list):
            found, out = True, out + p["matches"]
        elif isinstance(p.get("filters"), dict) and not p["filters"].get("sports"):
            found = True                              # лайв пуст: блок страницы есть, видов спорта в нём нет
    if not found:
        raise WatchError("на странице нет списка матчей: формат сайта изменился")
    good = [x for x in out if isinstance(x, dict) and all(x.get(k) is not None for k in FIELDS)]
    if len(good) * 2 < len(out):
        raise WatchError("у матчей нет нужных полей: формат сайта изменился")
    return good


def is_women_itf(tournament: str) -> bool:
    """«ITF W15 Monastir Kwalifikacje» — да; «ITF M15 …», «UTR … Kobiety», WTA и пары («Debel») — нет."""
    other = re.search(r"\b[MJ]\d{2,3}\b|\bdebel\b|mężczy", tournament, re.I)
    return bool(re.search(r"\bITF\b", tournament) and not other)


def _pair(d: object) -> tuple[str, str]:
    d = d if isinstance(d, dict) else {}
    return str(d.get("contestant1") or "0"), str(d.get("contestant2") or "0")


def to_live(x: dict) -> LiveMatch | None:
    """Запись Betclic -> LiveMatch; не теннис, не лайв, не женский ITF или пары -> None."""
    comp = x.get("competition") or {}
    tour = str(comp.get("name") or "").strip()
    names = [str(c.get("name") or "").strip() for c in x.get("contestants") or []]
    if (x.get("isLive") is not True or (comp.get("sport") or {}).get("code") != "tennis" or not is_women_itf(tour)
            or not x.get("matchId") or len(names) != 2 or not all(names) or any("/" in n for n in names)):
        return None
    try:
        start = (datetime.datetime.fromisoformat(str(x.get("matchDateUtc"))[:19]).replace(tzinfo=datetime.timezone.utc)
                 .astimezone().strftime("%H:%M"))
    except (ValueError, OverflowError, OSError):
        start = ""
    sb = x.get("scoreboard") or {}
    sets = [_pair(s.get("score")) for s in sb.get("endedPeriodScore") or []]
    if sb.get("currentPeriodScore"):
        sets.append(_pair(sb["currentPeriodScore"].get("score")))
    qual = bool(re.search(r"kwalif|qualif", tour, re.I))
    return LiveMatch(str(x["matchId"]), names[0], names[1], re.sub(r"^ITF\s+|\s+Kwalifikacje$", "", tour), qual, start,
                     tuple(sets), _pair(sb.get("currentScore")))


def _safe_live(x: dict) -> LiveMatch | None:
    """Одна непонятная запись (например, футбол без команд) не срывает опрос."""
    try:
        return to_live(x)
    except (AttributeError, KeyError, TypeError) as e:
        _say(f"✘ матч {x.get('matchId')} пропущен: {type(e).__name__}")
        return None


def live_matches() -> list[LiveMatch]:
    raw = page_matches(fetch(LIVE_URL))
    if len(raw) > LIVE_CHECKED:
        try:
            raw = raw + page_matches(fetch(TENNIS_URL))
        except (WatchError, Refused) as e:            # основной список уже есть: не терять его
            _say(f"✘ страница тенниса: {e}; список только с {LIVE_URL}")
    return list({m.id: m for m in map(_safe_live, raw) if m}.values())


# ---------- прогноз бота ----------
def _same(a: str, b: str, links: Links) -> bool:
    return same_player(a, b) or same_player(same_as(a, links) or a, same_as(b, links) or b)


def forecast_for(m: LiveMatch, rows: list[dict], links: Links, today: datetime.date) -> dict | None:
    """Строка predictions.csv той же пары (в любом порядке) не дальше PRED_DAYS дней и ещё без результата; несколько —
    самая поздняя."""
    best = None
    for r in rows:
        try:
            day = datetime.date.fromisoformat(str(r.get("match_day"))[:10])
        except ValueError:
            continue
        if r.get("result") or abs((day - today).days) > PRED_DAYS or (best and best[0] >= day):
            continue
        a, b = r.get("p1") or "", r.get("p2") or ""
        if (_same(m.p1, a, links) and _same(m.p2, b, links)) or (_same(m.p1, b, links) and _same(m.p2, a, links)):
            best = (day, r)
    return best[1] if best else None


def _starred(r: dict) -> bool:
    """Отобранная пара, прошедшая условия утреннего чата (pick.chat_ok, решение владельца 12.12.2026)."""
    return _is_sel(r.get("verdict") or "") and _pick.chat_ok(
        _fnum(r.get("rel")) or 0.0, _COLORS.get(r.get("rel_color") or "", ""), bool(r.get("pick")), _prob(r.get("p20")))


def _prob(x: object) -> float | None:
    try:
        return float(str(x))
    except ValueError:
        return None


def _forecast_line(m: LiveMatch, r: dict | None) -> str:
    """Главный выбор — только у надёжных пар (⭐): остальные утром в чат не идут."""
    if not r:
        return "Прогноза бота нет"
    fav = r.get("fav") or "?"
    same_surname = _pick.short(m.p1) == _pick.short(m.p2)
    parts = [_ru_verdict(r.get("verdict") or "?"), f"сильнее {fav if same_surname else _pick.short(fav)}"]
    score = _fnum(r.get("score"))
    if score is not None:
        parts.append(f"оценка {score:.0f}")
    if _starred(r):
        parts.append(f"главный выбор: {_pick.code_text(r['pick'])}")
    if r.get("rel"):
        parts.append(f"надёжность данных {r['rel']}")
    return "Бот: " + " · ".join(parts)


def match_text(m: LiveMatch, r: dict | None, readable: bool = True) -> str:
    head = f"🎾 {'⭐ ' if r and _starred(r) else ''}{'Начался' if m.just_started else 'Уже идёт'}: {m.p1} — {m.p2}"
    info = [m.tournament, "квалификация" if m.qual else "основная сетка", f"счёт {m.score}"]
    if m.start:
        info.append(f"начало {m.start}")
    last = _forecast_line(m, r) if readable else "Прогноз не прочитан: predictions.csv занят"
    return "\n".join((head, " · ".join(info), last))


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


# ---------- цикл ----------
def _say(text: str) -> None:
    print(f"[{datetime.datetime.now():%H:%M:%S}] {text}", flush=True)


def check_once(a: argparse.Namespace, seen: dict[str, str], send: Callable[[str], tuple[bool, str]] | None) -> int:
    """Один опрос -> сколько матчей женского ITF в лайве. Новые показывает и отправляет; в seen матч попадает, только
    когда сообщение ушло (сбой Telegram — повтор при следующем опросе). Без send файл не меняется: это просмотр."""
    live = live_matches()
    today = datetime.date.today()
    new = [m for m in live if m.id not in seen and (m.qual or not a.qual)]
    if not new:
        return len(live)
    rows, links = _read_forecasts(), load_links_safe()
    if rows is None and a.mine:                       # не знаем, чей это матч: спросить при следующем опросе
        return len(live)
    found = [(m, forecast_for(m, rows or [], links, today)) for m in new]
    if a.mine:
        found = [(m, r) for m, r in found if r]
    for i in range(0, len(found), BATCH):
        part = found[i:i + BATCH]
        text = "\n\n".join(match_text(m, r, rows is not None) for m, r in part)
        ok, why = send(f"{text}\n\n{LIVE_URL}") if send else (True, "")
        _say("\n" + text)  # после отправки: выделение мышью в консоли Windows останавливает вывод
        if not ok:
            _say(f"✘ {why}; повторю при следующем опросе")
            break
        seen.update((m.id, today.isoformat()) for m, _r in part)
        if send:
            save_seen(seen)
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
                _say(f"женский ITF в лайве Betclic: {n}")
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
                _say(f"Слежу за {LIVE_URL}, опрос раз в {a.interval} с. Остановить — Ctrl+C.")
            _loop(a, send)
    except LockTimeout:
        sys.exit("watch уже запущен в другом окне")
    except Refused as e:
        if send:
            send(f"⚠ {e}. Наблюдение за матчами остановлено.")
        sys.exit(f"{e}. Наблюдение остановлено.")
    except KeyboardInterrupt:
        _say("остановлено")

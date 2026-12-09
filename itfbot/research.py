"""Добір даних: які пари з розкладу варто досліджувати і яких даних про гравчинь бракує (research),
список пар для ручного дозаповнення вранці (auto --prepare, prepare_list) і ручне введення знайдених матчів (research-add).

Мережі, журналів і Telegram тут немає: кефи не запитуються, predictions.csv і core_log.csv не пишуться
(текст для Telegram prepare_text лише складається, надсилає auto).
Методологію (оцінку й вердикти) модуль не змінює: бере готовий результат core_cmds._scan_items."""
import argparse, csv, datetime, glob, hashlib, os, re, statistics, sys
from collections import defaultdict
from dataclasses import dataclass, field

from . import core_cmds
from . import junior as _junior
from . import research_names as _nm
from .config import CORE_MIN_SCORE, CORE_MIN_SHARE, DEFAULT_TAX, FAV_MIN_N, FILL_STALE_DAYS, HERE, JUNIOR_DIR, ROUND_ORDER
from .core.match import _core_ctx_or_exit, _core_index, _db_gaps, _is_sel, core_ctx, core_resolve_any
from .core.scoring import _ftxt
from .core.state import _dstr, _me
from .data import load_matches, parse_score
from .dataquality import NOT_COLLECTED, QUAL_ROUNDS, SOURCE_GAP
from .integrations import apify
from .integrations.flashscore import FS_HEADER, ITF_NAME, WTA_CODES, _fs_cands, _fs_parse_name, import_flashscore_cmd
from .integrations.oddspapi import _start_ts
from .integrations.telegram import DAY_RU, _hhmm, _when_ru
from .model import load_model
from .util import _surf_norm, atomic_new_csv, atomic_write

RESEARCH_FILE = os.path.join(HERE, "research.csv")             # ручний лист: кого і чому шукати (переписується щоразу)
ADD_TEMPLATE = os.path.join(HERE, "research_add.csv")          # порожній шаблон для research-add (наявний не чіпаємо)
# role, junior_hint, junior_n заповнює лише auto --prepare (рядок на кожну гравчиню пари); research і auto --research
# пишуть той самий формат з порожніми трьома колонками
SHEET_COLS = ["player", "db_name", "match", "tournament", "when", "score", "verdict", "gaps", "matches_in_db",
              "last_match", "role", "junior_hint", "junior_n"]
ADD_COLS = ["date", "tournament", "surface", "winner", "loser", "score", "round"]
ADD_OPTIONAL = ["qual", "new", "level"]
ADD_JUNIOR_TEMPLATE = os.path.join(HERE, "research_add_junior.csv")   # те саме для research-add --junior
JUNIOR_OPTIONAL = [c for c in ADD_OPTIONAL if c != "new"]             # у --junior колонка new — помилка
WTA_LEVELS = {"WTA125": "C", "WTA250": "I", "WTA500": "P", "WTA1000": "PM", "GS": "G", "GRANDSLAM": "G",
              "BJK": "D", "BJKCUP": "D", "FINALS": "F"}
ITF_LEVELS = range(10, 101)        # W10…W100; більше число (125) — швидше WTA 125, ніж ITF
NEW_SIDES = {"": (), "winner": ("winner",), "loser": ("loser",), "both": ("winner", "loser")}
FRESH_DAYS = 21                    # не тягнути вдруге платно: підтягнута за стільки днів (як apify._fill_pick)
WHY_CANDIDATE, WHY_MEDIAN, WHY_AMB = "кандидат", "оцінка вища за медіану дня", "неоднозначне ім'я"
WHY_SHARE = "частка геймів сильної не нижча за поріг"          # auto --prepare
SEVERITY = {"amb": 4, "none": 3, "few": 2, "stale": 1}         # що вищий, то серйозніший пробіл
ROLE_STRONG, ROLE_WEAK = "сильная", "слабая"                   # колонка role у research.csv (як у Telegram)


@dataclass
class Player:
    """Гравчиня відібраної пари і пробіли в даних про неї."""
    name: str                                    # написання з розкладу (його чекає apify.sol_fill)
    base: str                                    # ім'я в базі (або те саме, що в розкладі, якщо не знайдено)
    weak: bool                                   # слабша в парі за моделлю
    n: int                                       # матчів у базі
    last: int                                    # день останнього матчу (ordinal), 0 = немає
    gaps: tuple[str, ...]                        # коди SEVERITY
    why: str                                     # пробіли словами; '' = пробілів немає
    namesakes: tuple[tuple[str, int], ...] = ()  # неоднозначне ім'я: (тезка в базі, її матчів), спершу з більшою кількістю
    junior_hint: bool = False                    # --prepare: можливо, недавно з юніорів (junior.recent_pro)
    junior_n: int = 0                            # --prepare: скільки її юніорських матчів уже внесено (junior.load)

    @property
    def severity(self) -> int:
        return max((SEVERITY[g] for g in self.gaps), default=0)

    @property
    def role(self) -> str:
        return ROLE_WEAK if self.weak else ROLE_STRONG


@dataclass
class ResearchPair:
    ev: dict                                     # результат core_match (без кефів)
    reason: str                                  # WHY_*
    players: tuple[Player, Player]               # спершу та, чий пробіл серйозніший (за рівності — слабша)

    @property
    def candidate(self) -> bool:
        return _is_sel(self.ev["verdict"])

    @property
    def ambiguous(self) -> bool:
        return any("amb" in p.gaps for p in self.players)


@dataclass
class Research:
    pairs: list[ResearchPair]                    # спершу кандидати за спаданням оцінки, далі решта за спаданням оцінки
    stats: dict[str, int]                        # лічильники відбору, як у core
    evaluated: int                               # скільки матчів оцінено
    medians: dict[int, float]                    # день (ordinal) -> медіана оцінок оцінених матчів цього дня
    notes: list[str]                             # спільні застереження про базу


# ---------- прохід по розкладу ----------
def assess_schedule(items: list[dict], *, ctx: dict | None = None, min_share: float = CORE_MIN_SHARE,
                    min_score: float = CORE_MIN_SCORE) -> Research:
    """Оцінка розкладу без кефів і записів та відбір пар для добору даних. ctx=None — робоча модель.
    NoCore (модель без Core Engine) не перехоплюється: що робити, вирішує той, хто викликає."""
    if ctx is None:
        ctx = core_ctx()
    _core_index(ctx)
    scored, stats = _score_schedule(ctx, items, min_share, min_score)
    medians = _medians(scored)
    pairs = [rp for rp in (_select(ctx, p, ev, medians[ev["day"]]) for p, ev in scored) if rp]
    pairs.sort(key=lambda rp: (0 if rp.candidate else 1, -rp.ev["score"]))
    return Research(pairs, stats, len(scored), medians, _db_notes(ctx))


def _score_schedule(ctx: dict, items: list[dict], min_share: float,
                    min_score: float) -> tuple[list[tuple["core_cmds.Pair", dict]], dict[str, int]]:
    """Оцінка кожного матчу розкладу без кефів (op=None: OddsPapi не викликається). -> ([(пара, оцінка)], лічильники)."""
    opts = argparse.Namespace(tax=DEFAULT_TAX, bankroll=None, min_share=min_share, min_score=min_score)
    stats: dict[str, int] = defaultdict(int)
    scored = []
    for it in items:
        scan = core_cmds._scan_items(ctx, [it], [], None, opts)
        for k, v in scan.stats.items():
            stats[k] += v
        if scan.evs:
            scored.append((core_cmds._pair(ctx, it, _start_ts(it)), scan.evs[0]))
    return scored, dict(stats)


def _medians(scored: list[tuple["core_cmds.Pair", dict]]) -> dict[int, float]:
    by_day = defaultdict(list)
    for _p, ev in scored:
        by_day[ev["day"]].append(ev["score"])
    return {d: statistics.median(v) for d, v in by_day.items()}


def _sides(ctx: dict, p: "core_cmds.Pair", ev: dict) -> list[Player]:
    """Обидві гравчині пари з пробілами: [перша з розкладу, друга]. Матчі й дати — дорослі (оцінка без юніорських
    ev["alt"], якщо вони застосувались): саме їх добирають; роль (слабка) — з оцінки ev, що йде в прогноз."""
    adult = ev.get("alt") or ev
    sides = []
    for name, base, status, key in ((p.h, ev["n1"], p.s1, ev["n1"]), (p.w, ev["n2"], p.s2, ev["n2"])):
        prof = adult["F"] if adult["fav"] == key else adult["D"]
        sides.append(_player(ctx, name, base, status, prof, ev["dog"] == key, ev["day"]))
    return sides


def _select(ctx: dict, p: "core_cmds.Pair", ev: dict, median: float) -> ResearchPair | None:
    """Пара йде в добір, якщо вона кандидат, її оцінка строго вища за медіану дня або її виключено через ім'я,
    яке є з чого уточнити (у базі є тезки)."""
    sides = _sides(ctx, p, ev)
    if _is_sel(ev["verdict"]):
        reason = WHY_CANDIDATE
    elif any("amb" in s.gaps for s in sides):
        reason = WHY_AMB
    elif ev["score"] > median:
        reason = WHY_MEDIAN
    else:
        return None
    sides.sort(key=lambda s: (-s.severity, not s.weak))
    return ResearchPair(ev, reason, (sides[0], sides[1]))


def _namesakes(ctx: dict, name: str) -> list[str]:
    """Гравчині бази, між якими не вдалося вибрати: спершу ті, в кого більше матчів."""
    sur, ini = _fs_parse_name(name)
    found = {c[0] for c in _fs_cands(ctx["idx"], sur, ini)} if ini else set()
    exact = ctx["low"].get(name.strip().lower())
    if exact:
        found.add(exact)
    if len(found) < 2:
        found |= set(core_resolve_any(name, ctx)[2])
    return sorted(found, key=lambda k: (-ctx["elo"].n.get(k, 0), k))


def _player(ctx: dict, name: str, base: str, status: str, prof: dict, weak: bool, day: int) -> Player:
    """Пробіли однієї гравчині. prof — профіль із core_match (_side_full), day — день матчу."""
    if status == "amb":
        names = _namesakes(ctx, name)
        if names:                      # без жодного кандидата уточнювати нема з чого: далі звичайні пробіли
            found = tuple((k, ctx["elo"].n.get(k, 0)) for k in names[:5])
            txt = ", ".join(f"{k} (матчів: {n})" for k, n in found)
            return Player(name, base, weak, 0, 0, ("amb",), f"ім'я неоднозначне, тезки в базі: {txt}", found)
    n, last = prof["n"], prof["last"] if prof["n"] else 0
    gaps, why = [], []
    if n == 0:
        gaps.append("none")
        why.append("немає в базі")
    else:
        if n < FAV_MIN_N:
            gaps.append("few")
            why.append(f"матчів у базі {n} (< {FAV_MIN_N})")
        if day - last > FILL_STALE_DAYS:
            gaps.append("stale")
            why.append(f"останній матч {day - last} дн. до цього (> {FILL_STALE_DAYS})")
    return Player(name, base, weak, n, last, tuple(gaps), "; ".join(why))


def _db_notes(ctx: dict) -> list[str]:
    """Спільні для всіх пробіли самої бази: провали по місяцях і відсутність кваліфікацій (dataquality)."""
    out = []
    gaps = _db_gaps(ctx)
    if gaps:
        out.append(f"У базі майже немає матчів за {gaps}: у будь-кого з гравчинь може бракувати матчів цих місяців.")
    if ctx.get("dq"):
        end = datetime.date.fromordinal(ctx["day"])
        win = ctx["dq"].cov.window(int(end.strftime("%Y%m%d")), "ITF_QUAL")
        if win[SOURCE_GAP] + win[NOT_COLLECTED] >= 0.5:
            out.append("Кваліфікацій ITF за останні 12 місяців у базі майже немає: «0 матчів» ще не означає дебют.")
    return out


# ---------- ранок, крок 1: список пар для ручного дозаповнення (auto --prepare) ----------
def prepare_list(items: list[dict], *, ctx: dict | None = None, min_share: float = CORE_MIN_SHARE,
                 min_score: float = CORE_MIN_SCORE) -> Research:
    """Пари «сильна — слабка» з розкладу для ручного дозаповнення (рішення власника 08.12.2026): частка геймів сильної
    ev["share"] ≥ min_share за будь-якого вердикту, зокрема виключені (без кефів це лише нестача даних: фаворитка
    < FAV_MIN_N матчів або давно не грала, — а її власник і дозаповнює), плюс пари з неоднозначним ім'ям, якщо в базі є
    тезки. Обидві гравчині кожної пари, спершу сильна. Порядок — за часом початку. Без кефів і записів;
    NoCore не перехоплюється (як assess_schedule)."""
    if ctx is None:
        ctx = core_ctx()
    _core_index(ctx)
    scored, stats = _score_schedule(ctx, items, min_share, min_score)
    juniors = core_cmds._juniors(ctx)
    pairs = [rp for rp in (_prep_pair(ctx, p, ev, min_share, juniors) for p, ev in scored) if rp]
    pairs.sort(key=lambda rp: (rp.ev["day"], rp.ev["meta"].get("ts") or float("inf"), _hhmm(rp.ev)))
    return Research(pairs, stats, len(scored), _medians(scored), _db_notes(ctx))


def _prep_pair(ctx: dict, p: "core_cmds.Pair", ev: dict, min_share: float, juniors: dict) -> ResearchPair | None:
    """Пара для списку --prepare або None. Матчі й дати гравчинь — дорослі (_sides): саме їх власник дозаповнює;
    частка геймів — з тієї оцінки, що піде в прогноз."""
    sides = _sides(ctx, p, ev)
    if any("amb" in s.gaps for s in sides):
        reason = WHY_AMB
    elif ev["share"] >= min_share:
        reason = WHY_SHARE
    else:
        return None
    for s in sides:
        s.junior_n = len(juniors.get(s.base) or juniors.get(s.name) or ())
        s.junior_hint = "amb" not in s.gaps and _junior.recent_pro(ctx, s.base, ev["day"])
    sides.sort(key=lambda s: s.weak)
    return ResearchPair(ev, reason, (sides[0], sides[1]))


def by_priority(res: Research) -> Research:
    """Той самий список у порядку assess_schedule (кандидати, далі за спаданням оцінки): для fill_list, щоб платний
    бюджет ішов на найкращі пари, а не на найраніші."""
    pairs = sorted(res.pairs, key=lambda rp: (0 if rp.candidate else 1, -rp.ev["score"]))
    return Research(pairs, res.stats, res.evaluated, res.medians, res.notes)


def prepare_rows(res: Research) -> list[list]:
    """Рядки research.csv для --prepare: кожна гравчиня кожної пари (перша її пара за часом), з role і юніорськими."""
    rows, seen = [], set()
    for rp in res.pairs:
        for p in rp.players:
            if p.name in seen:
                continue
            seen.add(p.name)
            rows.append(_sheet_row(rp, p) + [p.role, "1" if p.junior_hint else "", p.junior_n])
    return rows


def _match_line(rp: ResearchPair) -> str:
    ev = rp.ev
    m = ev["meta"]
    line = (f"{_when_ru(m.get('when', ''))} | {str(m.get('t') or '')[:28]}{' [КВАЛ]' if ev['qual'] else ''} | "
            f"{ev['fav']} — {ev['dog']} | ≈{ev['share']:.0%} геймів сильної | оцінка {ev['score']:.0f} | {ev['verdict']}")
    if ev["excl"]:
        line += " (" + "; ".join(_ftxt(fl) for fl in ev["excl"]) + ")"
    return line


def _player_line(p: Player) -> str:
    head = f"{'слабка' if p.weak else 'сильна'} {p.name}"
    if "amb" in p.gaps:
        return f"{head}: {p.why}"
    if p.n:
        head += (f"{' -> ' + p.base if p.base != p.name else ''}: матчів {p.n}, останній "
                 f"{datetime.date.fromordinal(p.last).isoformat() if p.last else '—'}")
    else:
        head += ": немає в базі"
    tail = [p.why] if p.why and p.n else []
    if p.junior_hint:
        tail.append("🎓? можливо, недавно з юніорів")
    if p.junior_hint or p.junior_n:
        tail.append(f"юніорських внесено {p.junior_n}")
    return head + ("; " + "; ".join(tail) if tail else "")


def prepare_report(res: Research, min_share: float = CORE_MIN_SHARE) -> list[str]:
    """Консоль: той самий список, що в Telegram, докладніше."""
    out = [f"Ранок, крок 1: розклад {res.stats}; оцінено {res.evaluated}; пар для дозаповнення {len(res.pairs)} "
           f"(частка геймів сильної ≥ {min_share:.0%} за будь-якого вердикту або неоднозначне ім'я)"]
    out += ["⚠ " + n for n in res.notes]
    if not res.pairs:
        out.append("Пар «сильна — слабка» в розкладі немає.")
    for i, rp in enumerate(res.pairs, 1):
        out.append(f"{i:>2}. {_match_line(rp)}")
        out += ["       " + _player_line(p) for p in rp.players]
    n_pl = len({p.name for rp in res.pairs for p in rp.players})
    n_hint = len({p.name for rp in res.pairs for p in rp.players if p.junior_hint})
    out.append(f"Гравчинь у списку: {n_pl}, з них «можливо, недавно з юніорів» (🎓?): {n_hint}")
    return out


def _ddmm(day: int, today: int) -> str:
    d = datetime.date.fromordinal(day)
    return d.strftime("%d.%m" if d.year == datetime.date.fromordinal(today).year else "%d.%m.%y")


def _tg_player(p: Player, today: int) -> str:
    """Рядок гравчині для Telegram (по-русски)."""
    if "amb" in p.gaps:
        return f"{p.name} — тезки в базе: " + ", ".join(f"{k} ({n})" for k, n in p.namesakes[:3])
    if not p.n:
        txt = f"{p.name} — нет в базе"
    else:
        txt = f"{p.name} — {p.n} м." + (f", посл. {_ddmm(p.last, today)}" if p.last else "")
    if p.junior_hint:
        txt += f" 🎓? (юниорских внесено: {p.junior_n})"
    elif p.junior_n:
        txt += f" (юниорских внесено: {p.junior_n})"
    return txt


def prepare_text(res: Research, today: int) -> str:
    """Сообщение Telegram для auto --prepare (одно; tg_send сам режет на части). today — ordinal дня запуска:
    у матчей этого дня — только время, у остальных — день недели и дата."""
    days = sorted({rp.ev["day"] for rp in res.pairs}) or [today]
    label = " и ".join(f"{DAY_RU[datetime.date.fromordinal(d).weekday()]} {_ddmm(d, today)}" for d in days)
    out = [f"🗒 ITF · пары на {label}: {len(res.pairs)}"]
    if not res.pairs:
        out.append("Пар «сильная — слабая» в расписании нет.")
    for rp in res.pairs:
        ev = rp.ev
        when = _hhmm(ev) if ev["day"] == today and _hhmm(ev) else _when_ru(ev["meta"].get("when", ""))
        out.append(f"{when} {str(ev['meta'].get('t') or '')[:30]}{' · квал' if ev['qual'] else ''}")
        out += ["  " + _tg_player(p, today) for p in rp.players]
    out += ["", f"Впиши матчи в {os.path.basename(ADD_TEMPLATE)} (WTA — с колонкой level), юниорские — в "
                f"{os.path.basename(ADD_JUNIOR_TEMPLATE)}.",
            f"Потом: {_me()} forecast --oddspapi --telegram"]
    return "\n".join(out)


# ---------- платний добір і ручний лист ----------
def _recent(fresh_days: int) -> set[str]:
    """Кого вже підтягували за останні fresh_days днів (кеш sol_fill)."""
    today = datetime.date.today()
    return {n for n, d in apify._sol_cache().items() if (today - datetime.date.fromisoformat(d)).days < fresh_days}


def fill_list(res: Research, budget_usd: float, fresh_days: int = FRESH_DAYS) -> tuple[list[str], float]:
    """Імена (як у розкладі) для apify.sol_fill у межах бюджету і кошторис, $. Порядок: пари з res.pairs, у парі спершу
    серйозніший пробіл. Без пробілів не беремо. Пари з неоднозначним ім'ям платно не добираємо: за скороченим ім'ям
    можна оплатити матчі не тієї тезки, а пара без уточнення лишиться виключеною."""
    recent = _recent(fresh_days)
    price = apify.SOL_PER_PLAYER * apify.SOL_PRICE
    out, seen, est = [], set(), 0.0
    for rp in res.pairs:
        if rp.ambiguous:
            continue
        for p in sorted(rp.players, key=lambda s: (-s.severity, not s.weak)):     # --prepare кладе сильну першою
            if not p.gaps or {p.name, p.base} & (recent | seen):
                continue
            if est + price > budget_usd + 1e-9:
                return out, est
            out.append(p.name)
            seen.update((p.name, p.base))
            est += price
    return out, est


def sheet_rows(res: Research) -> list[list]:
    """Рядки research.csv: по одному на гравчиню з пробілом (перша, найважливіша її пара)."""
    rows, seen = [], set()
    for rp in res.pairs:
        for p in rp.players:
            if not p.gaps or p.name in seen:
                continue
            seen.add(p.name)
            rows.append(_sheet_row(rp, p) + ["", "", ""])            # role, junior_hint, junior_n — лише для --prepare
    return rows


def _sheet_row(rp: ResearchPair, p: Player) -> list:
    """Перші десять колонок SHEET_COLS (від player до last_match)."""
    ev = rp.ev
    return [p.name, p.base if p.n else "", f"{ev['fav']} — {ev['dog']}", str(ev["meta"].get("t") or ""),
            ev["meta"].get("when", ""), f"{ev['score']:.0f}", ev["verdict"], p.why,
            "" if "amb" in p.gaps else p.n,
            datetime.date.fromordinal(p.last).isoformat() if p.last else ""]


def write_sheet(res: Research, rows: list[list] | None = None) -> int:
    """Переписує research.csv (UTF-8 з BOM, щоб Excel показав кирилицю). rows=None — sheet_rows(res) (пробіли);
    auto --prepare передає prepare_rows. -> кількість рядків. OSError — файл зайнятий."""
    if rows is None:
        rows = sheet_rows(res)
    with atomic_write(RESEARCH_FILE, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(SHEET_COLS)
        w.writerows(rows)
    return len(rows)


def ensure_template() -> bool:
    """Створює порожній research_add.csv (лише шапка), якщо його ще немає. -> True, якщо створено."""
    if os.path.exists(ADD_TEMPLATE):
        return False
    try:
        with atomic_new_csv(ADD_TEMPLATE, ADD_COLS + ADD_OPTIONAL, 0):
            pass
    except FileExistsError:
        return False
    return True


def report_lines(res: Research) -> list[str]:
    out = [f"Добір даних: розклад {res.stats}; оцінено {res.evaluated}, відібрано пар {len(res.pairs)}"]
    if res.medians:
        out.append("Медіана оцінок: " + ", ".join(f"{_dstr(d)[:5]} {m:.1f}" for d, m in sorted(res.medians.items())))
    out += ["⚠ " + n for n in res.notes]
    if not res.pairs:
        out.append("Пар для добору немає.")
    for i, rp in enumerate(res.pairs, 1):
        ev = rp.ev
        out.append(f"{i:>2}. {ev['score']:>3.0f} | {ev['meta'].get('when', '')} | {ev['fav']} — {ev['dog']} | "
                   f"{ev['verdict']} | {rp.reason}")
        holes = [p for p in rp.players if p.gaps]
        out += [f"       {'слабша ' if p.weak else 'сильніша'} {p.name}: {p.why}" for p in holes]
        if not holes:
            out.append("       пробілів по гравчинях немає")
    return out


def research_cmd(a: argparse.Namespace) -> None:
    """Офлайн: розклад -> пари для добору і пробіли даних -> консоль, research.csv, шаблон research_add.csv."""
    ctx = _core_ctx_or_exit()
    res = assess_schedule(core_cmds._load_schedule(a), ctx=ctx, min_share=a.min_share, min_score=a.min_score)
    print("\n".join(report_lines(res)))
    names, est = fill_list(res, a.usd, a.fresh_days)
    if names:
        print(f"\nДля платного добору (бюджет ${a.usd:.2f}): гравчинь {len(names)}, кошторис ≈ ${est:.2f}. "
              "Нічого не запущено.")
        print(f"  {_me()} fill " + " ".join(f'"{n}"' for n in names) + f" --usd {a.usd:g}   (без --yes лише кошторис)")
    else:
        print(f"\nДля платного добору в межах ${a.usd:.2f} нікого (немає пробілів, замалий бюджет або вже підтягнуто).")
    try:
        n = write_sheet(res)
        created = ensure_template()
        created_jr = ensure_junior_template()
    except OSError as e:
        sys.exit(f"Не вдалося записати {os.path.basename(RESEARCH_FILE)} (відкритий в Excel?): {e}")
    print(f"\nРучний лист: {RESEARCH_FILE} (гравчинь: {n})")
    print(f"Знайдені матчі впиши в {ADD_TEMPLATE}{' (створено шаблон)' if created else ''} і запусти: "
          f"{_me()} research-add {os.path.basename(ADD_TEMPLATE)}")
    print(f"Юніорські матчі — в {ADD_JUNIOR_TEMPLATE}{' (створено шаблон)' if created_jr else ''}: "
          f"{_me()} research-add {os.path.basename(ADD_JUNIOR_TEMPLATE)} --junior")


# ---------- ручне введення матчів ----------
def _base_names(matches: list[dict], walkovers: list[tuple]) -> _nm.Names:
    """Імена жіночої частини бази: model.json і data/*.csv (там уже є додане після останнього build)."""
    elo, _tot, pt = load_model()
    count = {name: n for name, n in elo.n.items() if pt.get(name) in (None, "W")}
    fresh: dict[str, int] = defaultdict(int)
    pairs = [(m["w"], m["l"]) for m in matches if m["tour"] == "W"]
    for pair in pairs + [(w, l) for _d, w, l, tour in walkovers if tour == "W"]:
        for name in pair:
            if name not in count:
                fresh[name] += 1
    return _nm.index({**count, **fresh})


def _norm_score(text: str) -> tuple[str, str]:
    """Рахунок з боку переможниці -> (сети 'x-y' через пробіл, '' | 'retired' | 'walkover').
    ValueError: не розібрано."""
    s = " ".join(str(text or "").replace(",", " ").replace(":", "-").split())
    if s.upper() in ("W/O", "WO"):
        return "", "walkover"
    ret = re.search(r"\s+RET\.?$", s, re.I)
    if ret:
        s = s[:ret.start()]
    sets = []
    for tok in s.split():
        m = re.fullmatch(r"(\d{1,2})-(\d{1,2})(?:\(\d{1,2}\))?|\[(\d{1,2})-(\d{1,2})\]", tok)
        if not m:
            raise ValueError(f"рахунок «{text}» не розібрано (приклади: 6-3 4-6 10-7; 6-2 3-0 RET; W/O)")
        sets.append((int(m.group(1) or m.group(3)), int(m.group(2) or m.group(4))))
    if not 1 <= len(sets) <= 3:
        raise ValueError(f"рахунок «{text}»: очікується від 1 до 3 сетів")
    out = " ".join(f"{x}-{y}" for x, y in sets)
    if not all(_set_ok(i, x, y, bool(ret)) for i, (x, y) in enumerate(sets)):
        raise ValueError(f"рахунок «{text}»: такого сету не буває (незавершений матч познач RET)")
    if not ret:
        won = [x > y for x, y in sets]
        if parse_score(out, mtb=True) is None or sum(won) != 2 or won[:2] == [True, True] and len(won) > 2:
            raise ValueError(f"рахунок «{text}»: не дограний або записаний не з боку переможниці")
    return out, "retired" if ret else ""


def _set_ok(i: int, x: int, y: int, retired: bool) -> bool:
    hi, lo = max(x, y), min(x, y)
    if i == 2 and ((hi, lo) == (1, 0) or hi >= 10 and (hi - lo == 2 or hi == 10 and hi - lo > 2)):
        return True                                   # матч-тайбрейк замість третього сету
    if retired:
        return hi <= 7 or i == 2
    return hi == 6 and lo <= 4 or hi == 7 and lo in (5, 6)


def _norm_date(text: str) -> datetime.date:
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            raise ValueError
        d = datetime.date.fromisoformat(text)
    except ValueError:
        raise ValueError(f"дата «{text}» не у форматі РРРР-ММ-ДД") from None
    if d > datetime.date.today():
        raise ValueError(f"дата {text} у майбутньому")
    if d.year < 2000:
        raise ValueError(f"дата {text}: неправдоподібно давня")
    return d


def _norm_round(rnd: str, qual_text: str) -> tuple[str, bool]:
    q = qual_text.lower()
    if q not in ("", "0", "no", "false", "ні", "нет", "1", "yes", "true", "так", "да", "q"):
        raise ValueError(f"qual «{qual_text}»: очікується 1 або 0 (чи порожньо)")
    qual = q in ("1", "yes", "true", "так", "да", "q")
    r = rnd.upper()
    if r and r not in ROUND_ORDER:
        raise ValueError(f"раунд «{rnd}»: допустимі {', '.join(ROUND_ORDER)} або порожньо")
    if qual and r and r not in QUAL_ROUNDS:
        raise ValueError(f"раунд «{rnd}» суперечить qual: для кваліфікації Q, Q1–Q4 або порожньо")
    qual = qual or r in QUAL_ROUNDS
    return r or ("Q" if qual else ""), qual


def _norm_level(text: str, tournament: str) -> str:
    """level з файлу -> код tourney_level; '' — за назвою турніру ITF ('W15 …'), як в імпорті. ValueError: не розібрано
    або назва не ITF, а рівня немає: інакше матч WTA записався б як 'S', і load_matches вважав би його ITF."""
    s = "".join(text.split()).upper()
    if not s:
        if not tournament or ITF_NAME.match(tournament):          # порожню назву турніру повідомляє окрема помилка
            return ""
        raise ValueError(f"турнір «{tournament}» не схожий на ITF (W15 …): вкажи level (WTA250…, GS, BJK, W15)")
    if s in WTA_LEVELS or s in WTA_CODES:
        return WTA_LEVELS.get(s, s)
    m = re.fullmatch(r"W?(\d{1,3})", s)
    if m and int(m.group(1)) in ITF_LEVELS:
        return str(int(m.group(1)))
    raise ValueError(f"level «{text}»: очікується WTA125, WTA250, WTA500, WTA1000, GS, BJK, FINALS (або коди C, I, P, PM, G, "
                     "D, F) "
                     "чи рівень ITF (W15, 15)")


def _resolve_junior(name: str, base: _nm.Names) -> tuple[str, bool]:
    """Ім'я з юніорського файлу -> (ім'я, чи є в базі). Однозначно знайдена в базі — написання бази; немає в базі або
    лише схожий запис — як уписано (юніорська суперниця). Тезки, одне слово, пара — ValueError, як у _nm.resolve."""
    _nm._shape(name)
    sur, ini = _nm.parse(name)
    if not sur:
        raise ValueError(f"«{name}»: немає прізвища")
    if name in base.count and not _nm.parse(name, dotted_lead=True)[1]:
        return name, True
    found = _nm._for_short(base, sur, ini)[0] if ini else set(base.folded.get(_nm.fold(name), ()))
    if len(found) > 1:
        raise ValueError(f"«{name}»: неоднозначно, у базі {_nm.listing(base, found)}. Напиши повне ім'я, як у базі")
    return (next(iter(found)), True) if found else (name, False)


@dataclass
class _Row:
    """Перевірений рядок ручного файлу."""
    line: int
    item: dict                                    # матч у форматі імпорту Flashscore
    typed: dict[str, str]                         # колонка winner/loser -> ім'я, як у файлі
    names: dict[str, str]                         # колонка -> ім'я для бази
    new: dict[str, bool]                          # колонки з новими для бази іменами -> чи позначено в new
    known: dict[str, bool] = field(default_factory=dict)   # --junior: колонка -> чи є гравчиня в базі
    level_err: str = ""                           # помилка level: не блокує, якщо матч уже є в базі (див. _check_file)
    skip: str = ""                                # чому рядок пропускається без запису


def _values(row: dict) -> dict[str, str]:
    return {k: " ".join(str(row.get(k) or "").split()) for k in ADD_COLS + ADD_OPTIONAL}


def _declared(rows: list[tuple[int, dict]]) -> set[str]:
    """Згорнуті імена, позначені новими хоча б в одному рядку файлу."""
    out = set()
    for _ln, row in rows:
        v = _values(row)
        out |= {_nm.fold(v[col]) for col in NEW_SIDES.get(v["new"].lower(), ()) if v[col]}
    return out


def _declare(base: _nm.Names, rows: list[tuple[int, dict]], marked: set[str]) -> set[str]:
    """Позначені нові гравчині, яких ще немає в базі: додаються в індекс, щоб і решта рядків файлу їх «бачила»
    (скорочене ім'я поряд із новою тезкою вже неоднозначне). -> їхні згорнуті імена. Помилки дасть _check_row."""
    fresh: set[str] = set()
    for _ln, row in rows:
        for col in ("winner", "loser"):
            name = _values(row)[col]
            if _nm.fold(name) not in marked or _nm.fold(name) in fresh:
                continue
            try:
                got = _nm.resolve_declared(name, base)
            except ValueError:
                continue
            if got not in base.count:
                _nm.add(base, got)
                fresh.add(_nm.fold(got))
    return fresh


def _check_extra(v: dict[str, str], out: _Row, junior: bool) -> list[str]:
    """Колонка new; для --junior — ще й умова «хоча б одна гравчиня з бази»."""
    if not junior:
        return [] if v["new"].lower() in NEW_SIDES else [f"new «{v['new']}»: очікується winner, loser, both або порожньо"]
    errors = []
    if v["new"]:
        errors.append(f"new «{v['new']}»: у режимі --junior колонка new не потрібна (кого немає в базі, той і так "
                      "пишеться як юніорська суперниця)")
    if len(out.known) == 2 and not any(out.known.values()):
        errors.append("жодної гравчині з бази: юніорські матчі потрібні лише для гравчинь бази")
    return errors


def _check_row(line: int, row: dict, base: _nm.Names, marked: set[str], fresh: set[str],
               junior: bool = False) -> tuple[_Row, list[str]]:
    """Рядок файлу -> (_Row, помилки). marked — позначені в new, fresh — ті з них, кого ще немає в базі.
    junior: ім'я без бази — не помилка (юніорська суперниця), level пишеться як є."""
    v = _values(row)
    out = _Row(line, {"status": "finished", "winner": "home", "tour": "ITF Women", "isDoubles": False}, {}, {}, {})
    item, errors = out.item, []

    def attempt(fn):
        try:
            fn()
        except ValueError as e:
            errors.append(str(e))

    def date():
        item["date"] = _norm_date(v["date"]).isoformat()

    def score():
        item["score"], item["statusDetail"] = _norm_score(v["score"])

    def rnd():
        item["roundCode"], item["isQualification"] = _norm_round(v["round"], v["qual"])

    def level():
        if junior:
            item["level"] = v["level"].upper()
            return
        try:
            item["level"] = _norm_level(v["level"], v["tournament"])
        except ValueError as e:                   # рішення — у _check_file: старий рядок, уже наявний у базі, не помилка
            item["level"], out.level_err = "", str(e)

    def player(col):
        out.typed[col] = v[col]
        if junior:
            out.names[col], out.known[col] = _resolve_junior(v[col], base)
        elif _nm.fold(v[col]) in marked:
            out.names[col] = _nm.resolve_declared(v[col], base)
            if _nm.fold(out.names[col]) in fresh:
                out.new[col] = True
        else:
            out.names[col], is_new = _nm.resolve(v[col], base)
            if is_new:
                out.new[col] = False

    for fn in (date, score, rnd, level, lambda: player("winner"), lambda: player("loser")):
        attempt(fn)
    if v["winner"] and (_nm.parse(v["winner"]) == _nm.parse(v["loser"])
                        or len(out.names) == 2 and out.names["winner"] == out.names["loser"]):
        errors.append("переможниця і суперниця — та сама гравчиня")
    errors += _check_extra(v, out, junior)
    if not v["tournament"]:
        errors.append("порожня назва турніру")
    item["tournament"] = v["tournament"]
    item["surface"] = _surf_norm(v["surface"])
    if v["surface"] and not item["surface"]:
        errors.append(f"покриття «{v['surface']}»: Hard, Clay, Grass, Carpet або порожньо")
    return out, errors


def _read_add_file(path: str, junior: bool = False) -> list[tuple[int, dict]]:
    """-> [(номер рядка файлу, рядок)]. Роздільник ',' або ';' (так зберігає Excel у польській локалі).
    Необов'язкові колонки можна не давати; junior — лише для підказки про очікувану шапку (без new)."""
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            first = f.readline()
            f.seek(0)
            reader = csv.DictReader(f, delimiter=";" if ";" in first and "," not in first else ",")
            reader.fieldnames = [str(h).strip().lower() for h in reader.fieldnames or []]
            missing = [c for c in ADD_COLS if c not in reader.fieldnames]
            if missing:
                sys.exit(f"{os.path.basename(path)}: у шапці бракує колонок: {', '.join(missing)}. "
                         f"Очікується: {','.join(ADD_COLS + (JUNIOR_OPTIONAL if junior else ADD_OPTIONAL))}")
            return [(reader.line_num, r) for r in reader if any(str(x or "").strip() for x in r.values())]
    except UnicodeDecodeError:
        sys.exit(f"{os.path.basename(path)}: не UTF-8. Збережи як «CSV UTF-8».")
    except (OSError, csv.Error) as e:
        sys.exit(f"Не вдалося прочитати {os.path.basename(path)}: {e}")


def _finish_names(checked: list[_Row]) -> list[str]:
    """Склеює написання нових гравчинь у файлі й вписує імена в матчі. -> помилки."""
    new = [(r.line, r.names[col], declared) for r in checked for col, declared in r.new.items()]
    canon, errors = _nm.merge_new(new)
    if errors:
        return errors
    for r in checked:
        for col in r.new:
            r.names[col] = canon[r.names[col]]
        r.item["homePlayer"], r.item["awayPlayer"] = r.names["winner"], r.names["loser"]
        if _nm.fold(r.names["winner"]) == _nm.fold(r.names["loser"]):
            errors.append(f"рядок {r.line}: переможниця і суперниця — та сама гравчиня")
        if r.item["statusDetail"] == "walkover":        # номер від імен бази: інше написання не подвоїть
            key = "|".join((r.item["date"], _nm.fold(r.names["winner"]), _nm.fold(r.names["loser"])))
            r.item["matchId"] = "manual:" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
    return errors


def _drop_repeats(checked: list[_Row], walkovers: list[tuple],
                  junior_seen: list[tuple[int, str, str]] = ()) -> tuple[list[dict], list[str]]:
    """Відсів у межах ±10 днів (як дублі в імпорті): повтор пари всередині файлу (проти бази вони самі себе не
    побачать) і W/O, який уже є в базі (серед матчів, з якими порівнює імпорт, W/O немає).
    junior_seen — [(день ordinal, переможниця, суперниця)] уже записаних data/junior: така пара пропускається завжди."""
    kept, notes, seen = [], [], defaultdict(list)       # пара -> [(день, рядок файлу; 0 = W/O з бази, -1 = junior)]
    for d, w, l, _tour in walkovers:
        day = datetime.date(d // 10000, d // 100 % 100, d % 100).toordinal()
        seen[frozenset((_nm.fold(w), _nm.fold(l)))].append((day, 0))
    for day, w, l in junior_seen:
        seen[frozenset((_nm.fold(w), _nm.fold(l)))].append((day, -1))
    for r in checked:
        if r.skip:
            notes.append(f"рядок {r.line} пропущено: {r.skip}")
            continue
        pair = frozenset((_nm.fold(r.names["winner"]), _nm.fold(r.names["loser"])))
        day = datetime.date.fromisoformat(r.item["date"]).toordinal()
        walkover = r.item["statusDetail"] == "walkover"
        twin = next((n for d, n in seen[pair] if abs(d - day) <= 10 and (n or walkover)), None)
        if twin is not None:
            why = (f"та сама пара в межах 10 днів, як у рядку {twin}" if twin > 0 else "такий W/O уже є в базі"
                   if twin == 0 else f"та сама пара в межах 10 днів уже є в {os.path.basename(JUNIOR_DIR)}/")
            notes.append(f"рядок {r.line} пропущено: {why}")
            continue
        seen[pair].append((day, r.line))
        kept.append(r.item)
    return kept, notes


def _name_notes(checked: list[_Row]) -> list[str]:
    """У що зіставлено кожне скорочене чи інакше написане ім'я, і які імена нові для бази."""
    changed, new = {}, set()
    for r in checked:
        for col, name in r.names.items():
            typed = r.typed[col]
            if typed != name or _nm.parse(typed, dotted_lead=True)[1]:
                changed[typed] = name + (" (нова)" if col in r.new else "")
            if col in r.new:
                new.add(name)
    out = [f"Зіставлено: «{typed}» -> {name}" for typed, name in sorted(changed.items())]
    if new:
        out.append("Нових для бази імен: " + ", ".join(sorted(new)) + " (перевір, чи це не описка)")
    return out


def _pair_days(matches: list[dict]) -> dict[frozenset, list[int]]:
    """Жіноча частина бази: згорнута пара -> дні (ordinal) її матчів."""
    out: dict[frozenset, list[int]] = defaultdict(list)
    for m in matches:
        if m["tour"] == "W":
            d = m["date"]
            day = datetime.date(d // 10000, d // 100 % 100, d % 100).toordinal()
            out[frozenset((_nm.fold(m["w"]), _nm.fold(m["l"])))].append(day)
    return out


def _seen_in_base(r: _Row, in_base: dict[frozenset, list[int]]) -> bool:
    """Та сама пара в базі в межах ±10 днів (як дублі імпорту). Дата бази Sackmann — понеділок турніру, тож для
    дати рядка береться вікно −16…+10 днів."""
    if len(r.names) < 2 or "date" not in r.item:
        return False
    day = datetime.date.fromisoformat(r.item["date"]).toordinal()
    pair = frozenset((_nm.fold(r.names["winner"]), _nm.fold(r.names["loser"])))
    return any(-16 <= d - day <= 10 for d in in_base.get(pair, ()))


def _check_file(rows: list[tuple[int, dict]], walkovers: list[tuple], junior: bool = False,
                spelled: dict[str, str] | None = None) -> tuple[list[_Row], list[str]]:
    """junior: імена без позначок new; spelled — написання суперниць з уже записаних data/junior (див. _finish_junior)."""
    matches = load_matches(wo_out=walkovers)
    base = _base_names(matches, walkovers)
    marked = set() if junior else _declared(rows)
    fresh = set() if junior else _declare(base, rows, marked)
    in_base = None
    checked, errors = [], []
    for ln, row in rows:
        if None in row:
            errors.append(f"рядок {ln}: зайві колонки (кому всередині значення візьми в лапки)")
            continue
        r, errs = _check_row(ln, row, base, marked, fresh, junior)
        if r.level_err:
            in_base = _pair_days(matches) if in_base is None else in_base
            if errs or not _seen_in_base(r, in_base):
                errs.append(r.level_err)
            else:
                r.skip = "матч уже є в базі (level для нього не потрібен)"
        errors += [f"рядок {ln}: {e}" for e in errs]
        checked.append(r)
    if errors:
        return checked, errors
    return checked, _finish_junior(checked, spelled or {}) if junior else _finish_names(checked)


# ---------- юніорські матчі (research-add --junior) ----------
def ensure_junior_template() -> bool:
    """Створює порожній research_add_junior.csv (лише шапка, без колонки new: у --junior вона помилка), якщо його ще
    немає. -> True, якщо створено."""
    if os.path.exists(ADD_JUNIOR_TEMPLATE):
        return False
    try:
        with atomic_new_csv(ADD_JUNIOR_TEMPLATE, ADD_COLS + JUNIOR_OPTIONAL, 0):
            pass
    except FileExistsError:
        return False
    return True


def _junior_seen() -> tuple[list[tuple[int, str, str]], dict[str, str]]:
    """Уже записані юніорські матчі -> ([(день ordinal, переможниця, суперниця)], {згорнуте ім'я: перше написання})."""
    seen, spelled = [], {}
    for fn in sorted(glob.glob(os.path.join(JUNIOR_DIR, "*.csv"))):
        with open(fn, newline="", encoding="utf-8-sig", errors="replace") as f:
            for r in csv.DictReader(f):
                w, l = (r.get("winner_name") or "").strip(), (r.get("loser_name") or "").strip()
                try:
                    d = int(str(r.get("tourney_date") or "").strip())
                    day = datetime.date(d // 10000, d // 100 % 100, d % 100).toordinal()
                except ValueError:
                    continue
                if w and l:
                    seen.append((day, w, l))
                    for name in (w, l):
                        spelled.setdefault(_nm.fold(name), name)
    return seen, spelled


def _finish_junior(checked: list[_Row], spelled: dict[str, str]) -> list[str]:
    """Вписує імена в матчі. Суперниця без бази береться в першому написанні (з data/junior або з цього файлу):
    регістр, діакритика й розділові знаки її не роздвоюють. -> помилки."""
    canon, errors = dict(spelled), []
    for r in checked:
        for col, in_base in r.known.items():
            if not in_base:
                r.names[col] = canon.setdefault(_nm.fold(r.names[col]), r.names[col])
        r.item["homePlayer"], r.item["awayPlayer"] = r.names["winner"], r.names["loser"]
        if _nm.fold(r.names["winner"]) == _nm.fold(r.names["loser"]):
            errors.append(f"рядок {r.line}: переможниця і суперниця — та сама гравчиня")
    return errors


def _junior_notes(checked: list[_Row]) -> list[str]:
    """У що зіставлено кожне ім'я файлу."""
    out, done = [], set()
    for r in checked:
        for col in ("winner", "loser"):
            typed, name = r.typed[col], r.names[col]
            if typed in done:
                continue
            done.add(typed)
            if r.known[col]:
                out.append(f"Зіставлено: «{typed}» -> {name} (база)")
            else:
                out.append(f"Зіставлено: «{typed}»{f' -> {name}' if name != typed else ''} — немає в базі, "
                           "юніорська суперниця")
    return out


def _write_junior(items: list[dict]) -> str:
    """Новий data/junior/wta_junior_<РРРРММДД>[_n].csv у колонках імпорту Flashscore (атомарно, без перезапису).
    У data/*.csv верхнього рівня нічого не пишеться: load_matches і build юніорських матчів не бачать. -> шлях."""
    rows = []
    for it in items:
        det = it["statusDetail"]
        score = "W/O" if det == "walkover" else it["score"] + (" RET" if det == "retired" else "")
        rows.append([int(it["date"].replace("-", "")), it["tournament"], it["level"], it["surface"], it["homePlayer"],
                     it["awayPlayer"], score, 3, "", "", it["roundCode"], ""])
    os.makedirs(JUNIOR_DIR, exist_ok=True)
    stamp, n = datetime.date.today().strftime("%Y%m%d"), 0
    while True:
        fn = os.path.join(JUNIOR_DIR, f"wta_junior_{stamp}{'' if n == 0 else '_' + str(n)}.csv")
        if not os.path.exists(fn):
            try:
                with atomic_new_csv(fn, FS_HEADER, len(rows)) as w:
                    w.writerows(rows)
                return fn
            except FileExistsError:
                pass
        n += 1


def _add_junior(path: str, rows: list[tuple[int, dict]]) -> int:
    """research-add --junior: перевірка всього файлу, відсів повторів проти data/junior, запис. -> записано матчів."""
    old, spelled = _junior_seen()
    checked, errors = _check_file(rows, [], junior=True, spelled=spelled)
    if errors:
        sys.exit(f"{os.path.basename(path)}: помилки, нічого не записано:\n  " + "\n  ".join(errors))
    items, notes = _drop_repeats(checked, [], old)
    for note in _junior_notes(checked) + notes:
        print(note)
    if not items:
        print("Нових юніорських матчів немає: усе вже записано.")
        return 0
    fn = _write_junior(items)
    print(f"Записано юніорських матчів: {len(items)} -> {fn}")
    print("build для них не потрібен: у базу й model.json вони не йдуть, юніорські матчі читаються окремо.")
    return len(items)


def research_add_cmd(a: argparse.Namespace) -> int:
    """Додає в базу матчі з ручного CSV. Спершу перевіряються всі рядки: за будь-якої помилки нічого не пишеться.
    a.junior — юніорські матчі: окремо від бази, у data/junior/ (див. _add_junior)."""
    rows = _read_add_file(a.file, getattr(a, "junior", False))
    if not rows:
        print(f"У {os.path.basename(a.file)} немає рядків з матчами: додавати нічого.")
        return 0
    if getattr(a, "junior", False):
        return _add_junior(a.file, rows)
    walkovers: list[tuple] = []
    checked, errors = _check_file(rows, walkovers)
    if errors:
        sys.exit(f"{os.path.basename(a.file)}: помилки, нічого не записано:\n  " + "\n  ".join(errors))
    items, notes = _drop_repeats(checked, walkovers)
    for note in _name_notes(checked) + notes:
        print(note)
    added = 0
    if items:
        added = import_flashscore_cmd(argparse.Namespace(file=a.file, items=items, tag="fs_manual", manual=True)) or 0
    if added:
        print(f"Додано матчів: {added}." + ("" if getattr(a, "auto_build", False)
                                            else f" Щоб вони потрапили в модель, потрібен build: {_me()} build"))
    else:
        print("Нових матчів немає: усе вже є в базі.")
    return added

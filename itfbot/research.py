"""Добір даних: які пари з розкладу варто досліджувати і яких даних про гравчинь бракує (research),
список пар для ручного дозаповнення вранці (auto --prepare, prepare_list) і ручне введення знайдених матчів (research-add).

Мережі, журналів і Telegram тут немає: кефи не запитуються, predictions.csv і core_log.csv не пишуться
(текст для Telegram prepare_text лише складається, надсилає auto).
Методологію (оцінку й вердикти) модуль не змінює: бере готовий результат core_cmds._scan_items."""
import argparse, csv, datetime, glob, hashlib, os, re, statistics, sys
from collections import defaultdict
from dataclasses import dataclass, field, replace

from . import core_cmds
from . import junior as _junior
from . import name_links as _nl
from . import research_names as _nm
from .config import CORE_MIN_SCORE, CORE_MIN_SHARE, DEFAULT_TAX, FAV_MIN_N, FILL_STALE_DAYS, HERE, JUNIOR_DIR, ROUND_ORDER
from .core.match import (_core_ctx_or_exit, _core_index, _db_gaps, _is_sel, core_ctx, core_resolve_any,
                         translit_hint)
from .core.scoring import _ftxt
from .core.state import _dstr, _me
from .data import abbrev_fits_name, load_matches, parse_score, parse_sets
from .dataquality import NOT_COLLECTED, QUAL_ROUNDS, SOURCE_GAP, _prev_ym
from .integrations import apify
from .integrations.flashscore import (FS_HEADER, ITF_NAME, WTA_CODES, _fs_cands, _fs_parse_name, import_flashscore_cmd,
                                      is_repeat, match_sig, score_sig)
from .integrations.oddspapi import _start_ts
from .integrations.telegram import DAY_RU, _hhmm, _when_ru
from .model import load_model
from .util import _surf_norm, atomic_new_csv, atomic_write

RESEARCH_FILE = os.path.join(HERE, "research.csv")             # ручний лист: кого і чому шукати (переписується щоразу)
ADD_TEMPLATE = os.path.join(HERE, "research_add.csv")          # порожній шаблон для research-add (наявний не чіпаємо)
# role, junior_hint, junior_n заповнює лише auto --prepare (рядок на кожну гравчиню пари); research і auto --research
# пишуть той самий формат з порожніми трьома колонками
# priority — місце гравчині в списку «кого вносити першою» (entry_order; порожньо — пробілів немає), пишуть усі три
SHEET_COLS = ["player", "db_name", "match", "tournament", "when", "score", "verdict", "gaps", "matches_in_db",
              "last_match", "role", "junior_hint", "junior_n", "priority"]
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
# auto --prepare: частка нижча за поріг, але когось із пари немає в базі — частка рахована за дебютанткою й нічого не
# доводить (13.12.2026: «Emma Tran» / «Tran E.», 55 % до name-link і 71 % після). Окремий список Research.unknown
WHY_UNKNOWN = "сила невідома"
NO_STRENGTH = {"none", "name?"}   # пробіли, з якими силу гравчині модель не знає
# що вищий, то серйозніший пробіл. name? (11.12.2026): імені розкладу немає в базі, але є кандидат іншого написання
# (name_links.hints) — власник вирішує name-link до прогнозу; платно не добирається, як amb
SEVERITY = {"amb": 6, "name?": 5, "none": 4, "few": 3, "stale": 2, "hole": 1}
UNPAID = {"hole", "name?"}        # пробіли, які платний добір не закриває
ROLE_STRONG, ROLE_WEAK = "сильная", "слабая"                   # колонка role у research.csv (як у Telegram)
# Пробіл hole (рішення власника 10.12.2026): між сусідніми матчами гравчині (або останнім і днем матчу) понад HOLE_DAYS
# днів, і цей проміжок зачіпає місяці, де неповна сама база. 45 днів — понад місяць без матчу: звичайна пауза ITF
# (травма, міжсезоння) коротша, а місяць провалу бази такий проміжок зачіпає майже напевно. Не методологія: лише лист.
HOLE_DAYS = 45
LOW_SHARE = 0.25                   # місяць бази неповний: матчів < чверті звичного (правило core.match._db_gaps)
ITF_STRATA = ("ITF_MAIN", "ITF_QUAL")                          # страти dataquality, з яких складається жіночий ITF
QUAL_LOOK = 24                     # скільки повних місяців назад шукати місяці без кваліфікацій ITF (лише примітка)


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
    hole: str = ""                               # пробіл hole: місяці без її матчів, «06.2026–10.2026»
    alts: tuple[tuple[str, str, int], ...] = ()  # пробіл name?: (ім'я бази, 'A'|'B', матчів) — name_links.hints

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
        return _is_sel(self.ev.get("verdict") or "")

    @property
    def ambiguous(self) -> bool:
        return any("amb" in p.gaps for p in self.players)

    @property
    def is_unknown(self) -> bool:
        return self.reason == WHY_UNKNOWN

    @property
    def blockers(self) -> set[str]:
        """Імена бази, чиїх матчів бракує парі, якій більше нічого не заважає (core_cmds.few_matches)."""
        return {nm for nm, _n, _need in core_cmds.few_matches(self.ev)}

    @property
    def top(self) -> bool:
        """Вносити першими: кандидати й пари, яким бракує лише матчів."""
        return self.candidate or bool(self.blockers)


@dataclass
class Research:
    pairs: list[ResearchPair]                    # спершу кандидати за спаданням оцінки, далі решта за спаданням оцінки
    stats: dict[str, int]                        # лічильники відбору, як у core
    evaluated: int                               # скільки матчів оцінено
    medians: dict[int, float]                    # день (ordinal) -> медіана оцінок оцінених матчів цього дня
    notes: list[str]                             # спільні застереження про базу
    unknown: list[ResearchPair] = field(default_factory=list)   # --prepare: пари WHY_UNKNOWN, окремо від pairs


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
    alts = translit_hint(name, ctx) if status == "none" and n == 0 else []
    if alts:
        return Player(name, base, weak, 0, 0, ("name?",), _nl.hint_text(name, alts), alts=tuple(alts))
    gaps, why, hole = [], [], ""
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
        hole = _fmt_months(_hole_months([e[0] for e in prof.get("h") or ()], day, _gap_months(ctx)))
        if hole:
            gaps.append("hole")
            why.append(f"у базі немає її матчів за {hole} (база за ці місяці неповна) — внеси сторінку ITF")
    return Player(name, base, weak, n, last, tuple(gaps), "; ".join(why), hole=hole)


# ---------- місяці, де неповна сама база ----------
def _ym(day: int) -> int:
    d = datetime.date.fromordinal(day)
    return d.year * 100 + d.month


def _month_days(ym: int) -> tuple[int, int]:
    """Перший і останній день місяця РРРРММ (ordinal)."""
    first = datetime.date(ym // 100, ym % 100, 1)
    nxt = datetime.date(first.year + first.month // 12, first.month % 12 + 1, 1)
    return first.toordinal(), nxt.toordinal() - 1


def _fmt_months(months: set[int]) -> str:
    """{202606, 202607, 202609} -> '06.2026–07.2026, 09.2026' (як у core.match._db_gaps)."""
    runs: list[list[int]] = []
    for k in sorted(months):
        if runs and _prev_ym(k, 1) == runs[-1][1]:
            runs[-1][1] = k
        else:
            runs.append([k, k])
    return ", ".join(_mm(a_) if a_ == b_ else f"{_mm(a_)}–{_mm(b_)}" for a_, b_ in runs)


def _mm(ym: int) -> str:
    return f"{ym % 100:02d}.{ym // 100}"


def _db_gap_months(ctx: dict) -> set[int]:
    """Місяці, які показує core.match._db_gaps (усі жіночі матчі, ctx["months"]): розбір її тексту, щоб правило було
    одне. Краще, коли _db_gaps віддаватиме й самі місяці (core/match.py — не ця зона)."""
    out = set()
    for m1, y1, m2, y2 in re.findall(r"(\d\d)\.(\d{4})(?:–(\d\d)\.(\d{4}))?", _db_gaps(ctx)):
        k, end = int(y1) * 100 + int(m1), int(y2 or y1) * 100 + int(m2 or m1)
        while k <= end:
            out.add(k)
            k = k + 1 if k % 100 < 12 else (k // 100 + 1) * 100 + 1
    return out


def _itf_low_months(ctx: dict) -> set[int]:
    """Місяці за 12 повних місяців перед кінцем бази (як у _db_gaps), де жіночих ITF (основна сітка й кваліфікація) у
    базі < LOW_SHARE еталона того самого місяця (dataquality: медіана за три попередні роки). Потрібно, бо загальний
    лічильник _db_gaps провал ITF 06–10.2026 не бачить: його закрили імпортовані матчі WTA."""
    dq = ctx.get("dq")
    if dq is None or not ctx.get("day"):
        return set()
    end = _ym(ctx["day"])
    out = set()
    for k in range(1, 13):
        ym = _prev_ym(end, k)
        ref = sum(r for r in (dq.cov.ref(ym, st) for st in ITF_STRATA) if r)
        if ref and sum(dq.cov.cnt.get((ym, st), 0) for st in ITF_STRATA) < LOW_SHARE * ref:
            out.add(ym)
    return out


def _gap_months(ctx: dict) -> set[int]:
    return _db_gap_months(ctx) | _itf_low_months(ctx)


def _hole_months(days: list[int], day: int, bad: set[int]) -> set[int]:
    """Неповні місяці бази (bad), які зачіпає проміжок понад HOLE_DAYS між сусідніми матчами з історії days (ordinal)
    або між останнім із них і днем матчу day. Місяці, де її матч у days є, не беруться. Історія вся після провалу —
    проміжків через нього немає, і пробілу теж."""
    if not days or not bad:
        return set()
    pts = sorted(days) + [day]
    out = set()
    for a_, b_ in zip(pts, pts[1:]):
        if b_ - a_ <= HOLE_DAYS:
            continue
        for ym in bad:
            first, last = _month_days(ym)
            if max(a_ + 1, first) <= min(b_ - 1, last):          # є день місяця строго між двома матчами
                out.add(ym)
    return out - {_ym(d) for d in days}


def _qual_low_months(ctx: dict) -> set[int]:
    """Місяці за QUAL_LOOK повних місяців перед кінцем бази, де кваліфікацій ITF < LOW_SHARE еталона."""
    dq = ctx.get("dq")
    if dq is None or not ctx.get("day"):
        return set()
    end = _ym(ctx["day"])
    out = set()
    for k in range(1, QUAL_LOOK + 1):
        ym = _prev_ym(end, k)
        ref = dq.cov.ref(ym, "ITF_QUAL")
        if ref and dq.cov.cnt.get((ym, "ITF_QUAL"), 0) < LOW_SHARE * ref:
            out.add(ym)
    return out


def _db_notes(ctx: dict) -> list[str]:
    """Спільні для всіх пробіли самої бази: провали по місяцях і відсутність кваліфікацій (dataquality)."""
    out = []
    gaps = _db_gaps(ctx)
    if gaps:
        out.append(f"У базі майже немає матчів за {gaps}: у будь-кого з гравчинь може бракувати матчів цих місяців.")
    itf = _itf_low_months(ctx) - _db_gap_months(ctx)
    if itf:
        out.append(f"Жіночих матчів ITF у базі за {_fmt_months(itf)} майже немає (< {LOW_SHARE:.0%} звичного): кому їх "
                   "бракує, видно в пробілі «немає її матчів за …».")
    if ctx.get("dq"):
        end = datetime.date.fromordinal(ctx["day"])
        win = ctx["dq"].cov.window(int(end.strftime("%Y%m%d")), "ITF_QUAL")
        qual = _fmt_months(_qual_low_months(ctx))
        if qual:
            out.append(f"Кваліфікацій ITF за {qual} у базі майже немає — сторінка ITF гравчині їх містить: «0 матчів» "
                       "ще не означає дебют.")
        elif win[SOURCE_GAP] + win[NOT_COLLECTED] >= 0.5:
            out.append("Кваліфікацій ITF за останні 12 місяців у базі майже немає: «0 матчів» ще не означає дебют.")
    return out


# ---------- ранок, крок 1: список пар для ручного дозаповнення (auto --prepare) ----------
def prepare_list(items: list[dict], *, ctx: dict | None = None, min_share: float = CORE_MIN_SHARE,
                 min_score: float = CORE_MIN_SCORE) -> Research:
    """Пари «сильна — слабка» з розкладу для ручного дозаповнення (рішення власника 08.12.2026): частка геймів сильної
    ev["share"] ≥ min_share за будь-якого вердикту, зокрема виключені (без кефів це лише нестача даних: фаворитка
    < FAV_MIN_N матчів або давно не грала, — а її власник і дозаповнює), плюс пари з неоднозначним ім'ям, якщо в базі є
    тезки. Обидві гравчині кожної пари, спершу сильна. Порядок — за часом початку. Без кефів і записів;
    NoCore не перехоплюється (як assess_schedule).
    Пари нижче порога, де когось немає в базі (WHY_UNKNOWN), — окремо, в Research.unknown: список pairs, платний добір і
    paid_gaps_left їх не бачать."""
    if ctx is None:
        ctx = core_ctx()
    _core_index(ctx)
    scored, stats = _score_schedule(ctx, items, min_share, min_score)
    juniors = core_cmds._juniors(ctx)
    pairs = [rp for rp in (_prep_pair(ctx, p, ev, min_share, juniors) for p, ev in scored) if rp]
    pairs.sort(key=lambda rp: (rp.ev["day"], rp.ev["meta"].get("ts") or float("inf"), _hhmm(rp.ev)))
    return Research([rp for rp in pairs if not rp.is_unknown], stats, len(scored), _medians(scored), _db_notes(ctx),
                    [rp for rp in pairs if rp.is_unknown])


def _prep_pair(ctx: dict, p: "core_cmds.Pair", ev: dict, min_share: float, juniors: dict) -> ResearchPair | None:
    """Пара для списку --prepare або None. Матчі й дати гравчинь — дорослі (_sides): саме їх власник дозаповнює;
    частка геймів — з тієї оцінки, що піде в прогноз."""
    sides = _sides(ctx, p, ev)
    if any("amb" in s.gaps for s in sides):
        reason = WHY_AMB
    elif ev["share"] >= min_share:
        reason = WHY_SHARE
    elif any(NO_STRENGTH & set(s.gaps) for s in sides):
        reason = WHY_UNKNOWN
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
    return replace(res, pairs=pairs)


def _lead(rp: ResearchPair, p: Player) -> bool:
    """Чий пробіл у парі закривати першим: чиїх матчів бракує, щоб пара пройшла; у парі з невідомою силою — кого немає в
    базі; в інших — слабка."""
    if rp.blockers:
        return p.base in rp.blockers
    return bool(NO_STRENGTH & set(p.gaps)) if rp.is_unknown else p.weak


def entry_order(res: Research) -> list[tuple[ResearchPair, Player]]:
    """Кого вносити першою (сторінки ITF, research_add.csv): гравчині з будь-яким пробілом, кожна раз — з найважливішою
    своєю парою. Пари — трьома групами: кандидати й пари, яким бракує лише матчів (ResearchPair.top); сила невідома
    (Research.unknown); решта. У групі спершу головні гравчині пар (_lead), далі їхні суперниці; за рівності —
    серйозніший пробіл, далі порядок пар у списку."""
    ranked = sorted(((0 if rp.top else 1 if rp.is_unknown else 2, not _lead(rp, p), -p.severity, i, not p.weak), rp, p)
                    for i, rp in enumerate(res.pairs + res.unknown) for p in rp.players if p.gaps)
    out, seen = [], set()
    for _key, rp, p in ranked:
        if p.name not in seen:
            seen.add(p.name)
            out.append((rp, p))
    return out


def _ranks(res: Research) -> dict[str, int]:
    """Ім'я з розкладу -> місце в entry_order (з 1): колонка priority у research.csv."""
    return {p.name: i for i, (_rp, p) in enumerate(entry_order(res), 1)}


def prepare_rows(res: Research) -> list[list]:
    """Рядки research.csv для --prepare: кожна гравчиня кожної пари (перша її пара за часом), з role, юніорськими і
    місцем у списку «кого вносити першою» (priority; порожньо — пробілів немає). Пари з невідомою силою — окремо, після
    решти; обидві їхні гравчині мають у gaps позначку «[сила невідома]» (формат колонок той самий)."""
    rows, seen, ranks = [], set(), _ranks(res)
    for rp in res.pairs + res.unknown:
        for p in rp.players:
            if p.name in seen:
                continue
            seen.add(p.name)
            row = _sheet_row(rp, p)
            if rp.is_unknown:
                row[SHEET_COLS.index("gaps")] = f"[{WHY_UNKNOWN}] {p.why}".strip()
            rows.append(row + [p.role, "1" if p.junior_hint else "", p.junior_n, ranks.get(p.name, "")])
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
    if "amb" in p.gaps or "name?" in p.gaps:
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
    return out + _unknown_lines(res) + entry_lines(res)


def _unknown_lines(res: Research) -> list[str]:
    """Консоль: блок пар із невідомою силою. Гравчиню, яка вже є вище, вдруге не описуємо."""
    if not res.unknown:
        return []
    out = [f"СИЛА НЕВІДОМА: {len(res.unknown)} (частка геймів нижча за поріг, але когось із пари немає в базі — частка "
           "рахована за дебютанткою; перевір ім'я в базі або внеси матчі)"]
    seen = {p.name for rp in res.pairs for p in rp.players}
    for i, rp in enumerate(res.unknown, 1):
        out.append(f"{i:>2}. {_match_line(rp)}")
        for p in rp.players:
            role = "слабка" if p.weak else "сильна"
            out.append("       " + (f"{role} {p.name}: див. вище" if p.name in seen else _player_line(p)))
            seen.add(p.name)
    return out


def _entry_tag(rp: ResearchPair, p: Player) -> tuple[str, str]:
    """Чому гравчиня в цьому місці entry_order: (консоль, Telegram); решта пар — порожньо."""
    if rp.candidate:
        return "кандидат", "кандидат"
    if rp.top:
        return ("бракує матчів", "не хватает матчей") if _lead(rp, p) else \
            ("пара чекає матчів суперниці", "пара ждёт матчей соперницы")
    if rp.is_unknown:
        return (WHY_UNKNOWN, "сила неизвестна") if _lead(rp, p) else \
            ("сила суперниці невідома", "сила соперницы неизвестна")
    return "", ""


def entry_lines(res: Research) -> list[str]:
    """Консоль: блок «кого вносити першою» (entry_order) з причинами."""
    order = entry_order(res)
    if not order:
        return ["Внести сторінки ITF: нікого — пробілів у гравчинь списку немає."]
    out = ["Внести сторінки ITF (спершу важливіші):"]
    for i, (rp, p) in enumerate(order, 1):
        tag = _entry_tag(rp, p)[0]
        cand = f" ({tag})" if tag else ""
        out.append(f"{i:>2}. {'слабка' if p.weak else 'сильна'} {p.name}{cand}: {p.why}")
    return out


def _why_ru(p: Player, day: int) -> str:
    """Пробелы игрока по-русски (Telegram); day — день матча."""
    txt = {"amb": "тезки в базе", "name?": _alts_ru(p), "none": "нет в базе", "few": f"{p.n} м. в базе (< {FAV_MIN_N})",
           "stale": f"посл. матч за {day - p.last} дн. до матча", "hole": f"нет её матчей за {p.hole} (база неполная)"}
    return "; ".join(txt[g] for g in p.gaps)


def _alts_ru(p: Player) -> str:
    """Пробел name? по-русски: кандидат и команда для решения до прогноза."""
    if not p.alts:
        return ""
    first = p.alts[0][0]
    alts = ", ".join(f"{n} ({k} м.)" for n, _t, k in p.alts[:3])
    return (f"нет в базе, похоже на {alts} — та же? {_me()} name-link \"{p.name}\" \"{first}\" "
            "(другая — с --other)")


def _tg_entries(res: Research) -> list[str]:
    """Telegram: блок «кого вносить первым»; пусто — без блока. Игроки не из первоочередных пар (ResearchPair.top), у
    которых только провал базы (hole), — одной строкой в конце, по тому же порядку: их обычно большинство, а причина у
    всех одна."""
    order = entry_order(res)
    if not order:
        return []
    out, rest = ["", "Внести страницы ITF (сначала важнее):"], []
    for rp, p in order:
        if p.gaps == ("hole",) and not rp.top:
            rest.append(p.name)
            continue
        tag = _entry_tag(rp, p)[1]
        who = p.role + (f", {tag}" if tag else "")
        out.append(f"{len(out) - 1}. {p.name} — {who}: {_why_ru(p, rp.ev.get('day') or 0)}")
    if rest:
        out.append("Ещё нет их матчей за месяцы, когда база неполная: " + ", ".join(rest))
    return out


def paid_gaps_left(res: Research) -> int:
    """Скільки гравчинь із пробілом, який закриває платний добір (усе, крім hole: його закриває сторінка ITF).
    Для рядка Telegram після auto --research: інакше він ішов би майже щодня через провал бази 06–10.2026."""
    return len({p.name for rp in res.pairs for p in rp.players if set(p.gaps) - UNPAID})


def _ddmm(day: int, today: int) -> str:
    d = datetime.date.fromordinal(day)
    return d.strftime("%d.%m" if d.year == datetime.date.fromordinal(today).year else "%d.%m.%y")


def _tg_player(p: Player, today: int) -> str:
    """Рядок гравчині для Telegram (по-русски)."""
    if "amb" in p.gaps:
        return f"{p.name} — тезки в базе: " + ", ".join(f"{k} ({n})" for k, n in p.namesakes[:3])
    if "name?" in p.gaps:
        return f"{p.name} — нет в базе, похоже на " + ", ".join(f"{n} ({k} м.)" for n, _t, k in p.alts[:3])
    if not p.n:
        txt = f"{p.name} — нет в базе"
    else:
        txt = f"{p.name} — {p.n} м." + (f", посл. {_ddmm(p.last, today)}" if p.last else "")
    if p.junior_hint:
        txt += f" 🎓? (юниорских внесено: {p.junior_n})"
    elif p.junior_n:
        txt += f" (юниорских внесено: {p.junior_n})"
    return txt


def _tg_head(rp: ResearchPair, today: int) -> str:
    ev = rp.ev
    when = _hhmm(ev) if ev["day"] == today and _hhmm(ev) else _when_ru(ev["meta"].get("when", ""))
    return f"{when} {str(ev['meta'].get('t') or '')[:30]}{' · квал' if ev['qual'] else ''}"


def _tg_unknown(res: Research, today: int) -> list[str]:
    """Telegram: блок пар с неизвестной силой (Research.unknown); пусто — без блока. Для name? — готовая команда
    name-link; игрок, который уже есть выше, второй раз не описывается."""
    if not res.unknown:
        return []
    out = ["", f"❔ Сила неизвестна: {len(res.unknown)} — кого-то из пары нет в базе, поэтому доля геймов ниже порога "
               "ничего не доказывает. Проверь имя в базе или внеси матчи:"]
    seen = {p.name for rp in res.pairs for p in rp.players}
    for rp in res.unknown:
        out.append(_tg_head(rp, today))
        for p in rp.players:
            txt = f"{p.name} — см. выше" if p.name in seen else \
                f"{p.name} — {_alts_ru(p)}" if "name?" in p.gaps else _tg_player(p, today)
            out.append("  " + txt)
            seen.add(p.name)
    return out


def prepare_text(res: Research, today: int) -> str:
    """Сообщение Telegram для auto --prepare (одно; tg_send сам режет на части). today — ordinal дня запуска:
    у матчей этого дня — только время, у остальных — день недели и дата."""
    days = sorted({rp.ev["day"] for rp in res.pairs or res.unknown}) or [today]
    label = " и ".join(f"{DAY_RU[datetime.date.fromordinal(d).weekday()]} {_ddmm(d, today)}" for d in days)
    out = [f"🗒 ITF · пары на {label}: {len(res.pairs)}"]
    if not res.pairs:
        out.append("Пар «сильная — слабая» в расписании нет.")
    for rp in res.pairs:
        out.append(_tg_head(rp, today))
        out += ["  " + _tg_player(p, today) for p in rp.players]
    out += _tg_unknown(res, today) + _tg_entries(res)
    out += ["", f"Скопируй страницы игроков с сайта ITF в файлы (по файлу на игрока, в одну папку) и запусти: "
                f"{_me()} research-itf папка (проверка: --dry).",
            f"Впиши матчи в {os.path.basename(ADD_TEMPLATE)} (WTA — с колонкой level), юниорские — в "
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
    можна оплатити матчі не тієї тезки, а пара без уточнення лишиться виключеною. Пробіл hole сам по собі платно не
    добирається: витрати лишаються такими, як до нього (його закривають сторінкою ITF, research-itf). Пробіл name?
    теж: спершу власник вирішує, чи це інше написання гравчині бази (name-link), інакше оплатили б її матчі вдруге."""
    recent = _recent(fresh_days)
    price = apify.SOL_PER_PLAYER * apify.SOL_PRICE
    out, seen, est = [], set(), 0.0
    for rp in res.pairs:
        if rp.ambiguous:
            continue
        for p in sorted(rp.players, key=lambda s: (-s.severity, not s.weak)):     # --prepare кладе сильну першою
            if not set(p.gaps) - UNPAID or {p.name, p.base} & (recent | seen):
                continue
            if est + price > budget_usd + 1e-9:
                return out, est
            out.append(p.name)
            seen.update((p.name, p.base))
            est += price
    return out, est


def sheet_rows(res: Research) -> list[list]:
    """Рядки research.csv: по одному на гравчиню з пробілом (перша, найважливіша її пара)."""
    rows, seen, ranks = [], set(), _ranks(res)
    for rp in res.pairs:
        for p in rp.players:
            if not p.gaps or p.name in seen:
                continue
            seen.add(p.name)
            # role, junior_hint, junior_n — лише для --prepare; priority — місце в entry_order
            rows.append(_sheet_row(rp, p) + ["", "", "", ranks.get(p.name, "")])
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
    print("\n".join(report_lines(res) + [""] + entry_lines(res)))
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
    print(f"\nРучний лист: {RESEARCH_FILE} (гравчинь: {n}; колонка priority — кого вносити першою)")
    print(f"Сторінки гравчинь із сайту ITF скопіюй у файли (можна в одну папку) і запусти: {_me()} research-itf "
          "файл.txt або папка (перевірка: --dry)")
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


def _resolve_junior(name: str, base: _nm.Names, coming: set[str] = frozenset()) -> tuple[str, bool]:
    """Ім'я з юніорського файлу -> (ім'я, чи є в базі). Однозначно знайдена в базі — написання бази; немає в базі або
    лише схожий запис — як уписано (юніорська суперниця). Тезки, одне слово, пара — ValueError, як у _nm.resolve.
    Рішення власника same (name_links.csv) — ім'я бази. coming — згорнуті імена дорослих рядків (research_add.csv чи
    цього запуску research-itf): таке повне ім'я, під яким у базі лише скорочений запис, що його build зіллє з ним
    ('Fani Roussou' / 'Roussou F.', _short_record), — цей запис: її дорослі рядки research-add міг пропустити як дублі
    під ним (_skip_aliased). Решта імен (юніорська суперниця 'Fiona Roussou') до скороченого запису не прив'язується."""
    _nm._shape(name)
    linked = _nm.linked(name, base)
    if linked:
        return linked, True
    sur, ini = _nm.parse(name)
    if not sur:
        raise ValueError(f"«{name}»: немає прізвища")
    if name in base.count and not _nm.parse(name, dotted_lead=True)[1]:
        return name, True
    found = _nm._for_short(base, sur, ini)[0] if ini else set(base.folded.get(_nm.fold(name), ()))
    if len(found) > 1:
        raise ValueError(f"«{name}»: неоднозначно, у базі {_nm.listing(base, found)}. Напиши повне ім'я, як у базі")
    if found:
        return next(iter(found)), True
    short = _short_record(name, base) if not ini and _nm.fold(name) in coming else None
    return (short, True) if short else (name, False)


def _short_record(name: str, base: _nm.Names) -> str | None:
    """Єдиний скорочений запис бази, який build зіллє з повним name (research_names.build_merges), або None."""
    words = _nm.parse(name, dotted_lead=True)[0]
    hits = [o for o in _nm._sharing(base, words[1:]) if base.parsed[o][1] and _nm.build_merges(o, name, base)]
    return hits[0] if len(hits) == 1 else None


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
    wait: bool = False                            # --junior: гравчиня ще не в базі, рядок допишеться пізніше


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


def _check_extra(v: dict[str, str], out: _Row, junior: bool, coming: set[str] = frozenset()) -> list[str]:
    """Колонка new; для --junior — ще й умова «хоча б одна гравчиня з бази». coming — згорнуті імена з файлу дорослих
    рядків (_adult_file_names): гравчиня, якої ще немає в базі, — рядок пропускається з поясненням і лишається у
    файлі, а не зупиняє запуск (forecast)."""
    if not junior:
        return [] if v["new"].lower() in NEW_SIDES else [f"new «{v['new']}»: очікується winner, loser, both або порожньо"]
    errors = []
    if v["new"]:
        errors.append(f"new «{v['new']}»: у режимі --junior колонка new не потрібна (кого немає в базі, той і так "
                      "пишеться як юніорська суперниця)")
    if len(out.known) == 2 and not any(out.known.values()):
        wait = [out.typed[c] for c in ("winner", "loser") if _nm.fold(out.typed[c]) in coming]
        if wait and not errors:
            out.wait = True
            out.skip = (f"«{wait[0]}» ще немає в базі: внеси її дорослі рядки (research-add), потім повтори "
                        "research-add --junior; рядок лишається у файлі")
        else:
            errors.append("жодної гравчині з бази: юніорські матчі потрібні лише для гравчинь бази")
    return errors


def _check_row(line: int, row: dict, base: _nm.Names, marked: set[str], fresh: set[str],
               junior: bool = False, coming: set[str] = frozenset()) -> tuple[_Row, list[str]]:
    """Рядок файлу -> (_Row, помилки). marked — позначені в new, fresh — ті з них, кого ще немає в базі.
    junior: ім'я без бази — не помилка (юніорська суперниця), level пишеться як є; coming — див. _check_extra."""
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
        precision = (row.get("date_precision") or "").strip().lower() or "week"
        if precision not in ("day", "week"):
            raise ValueError("date_precision: day (точна дата) або week (тиждень турніру)")
        item["date_precision"] = precision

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
            out.names[col], out.known[col] = _resolve_junior(v[col], base, coming)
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
    errors += _check_extra(v, out, junior, coming)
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


_Prev = tuple[int, tuple]     # (рядок файлу; 0 = W/O з бази, -1 = junior; (день ordinal, переможниця, рахунок, раунд))


def _drop_repeats(checked: list[_Row], walkovers: list[tuple],
                  junior_seen: list[tuple[int, str, str, object, str]] = ()) -> tuple[list[dict], list[str]]:
    """Відсів повторів (flashscore.is_repeat: та сама пара в межах ±10 днів і той самий матч — та сама переможниця й
    той самий рахунок або той самий день і раунд; реванш на сусідньому тижні пишеться): повтор усередині файлу (проти
    бази рядки самі себе не побачать) і W/O, який уже є в базі (серед матчів, з якими порівнює імпорт, W/O немає).
    junior_seen — [(день ordinal, переможниця, суперниця, рахунок score_sig, раунд)] уже записаних data/junior."""
    kept, notes, seen = [], [], defaultdict(list)       # згорнута пара -> [_Prev]
    for d, w, l, _tour in walkovers:
        day = datetime.date(d // 10000, d // 100 % 100, d % 100).toordinal()
        seen[frozenset((_nm.fold(w), _nm.fold(l)))].append((0, (day, _nm.fold(w), "W/O", "")))
    for day, w, l, sig, rnd in junior_seen:
        seen[frozenset((_nm.fold(w), _nm.fold(l)))].append((-1, (day, _nm.fold(w), sig, rnd)))
    for r in checked:
        if r.skip:
            notes.append(f"рядок {r.line} пропущено: {r.skip}")
            continue
        twin, prev, mine = _twin_of(r, seen)
        if twin is not None:
            why = (f"той самий матч у межах 10 днів, як у рядку {twin}" if twin > 0 else "такий W/O уже є в базі"
                   if twin == 0 else f"той самий матч у межах 10 днів уже є в {os.path.basename(JUNIOR_DIR)}/")
            notes.append(f"рядок {r.line} пропущено: {why}")
            continue
        prev.append((r.line, mine))
        kept.append(r.item)
    return kept, notes


def _twin_of(r: _Row, seen: dict[frozenset, list[_Prev]]) -> tuple[int | None, list[_Prev], tuple]:
    """-> (рядок-близнюк із _Prev або None, записи пари рядка, запис самого рядка для is_repeat). W/O бази (0) — лише
    для рядка з W/O."""
    prev = seen[frozenset((_nm.fold(r.names["winner"]), _nm.fold(r.names["loser"])))]
    mine = (datetime.date.fromisoformat(r.item["date"]).toordinal(), _nm.fold(r.names["winner"]), _row_sig(r),
            r.item.get("roundCode", ""))
    walkover = r.item["statusDetail"] == "walkover"
    twin = next((n for n, x in prev if (n or walkover) and is_repeat([x], *mine[:3], rnd=mine[3])), None)
    return twin, prev, mine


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


_Seen = tuple[int, str, object]          # (день ordinal, згорнута переможниця, рахунок _score_sig)


def _score_sig(sets: list | None, status: str) -> object:
    """Рахунок для порівняння матчу рядка й бази: сети з боку переможниці (матч-тай-брейк — (1, 0), як data.parse_sets),
    'RET' (сети недограного матчу не порівнюються: у базі їх обнулено) або 'W/O'. W/O буває лише в рядку: load_matches
    віддає W/O бази в wo_out, тож у _pair_days їх немає, і W/O рядка під іншим записом ні з чим не збігається (без цієї
    гілки він мав би None, як нерозібраний рахунок бази). W/O тієї самої пари відсіває _drop_repeats."""
    return match_sig(sets, status)


def _row_sig(r: _Row) -> object:
    """_score_sig рядка файлу."""
    return _score_sig(parse_sets(r.item.get("score", ""), True), r.item.get("statusDetail", ""))


def _pair_days(matches: list[dict]) -> dict[frozenset, list[_Seen]]:
    """Жіноча частина бази: згорнута пара -> [(день ordinal, згорнута переможниця, рахунок)] її матчів."""
    out: dict[frozenset, list[_Seen]] = defaultdict(list)
    for m in matches:
        if m["tour"] == "W":
            d = m["date"]
            day = datetime.date(d // 10000, d // 100 % 100, d % 100).toordinal()
            sig = _score_sig(m["sets"], "retired" if m["ret"] else "")
            out[frozenset((_nm.fold(m["w"]), _nm.fold(m["l"])))].append((day, _nm.fold(m["w"]), sig))
    return out


def _seen_in_base(r: _Row, in_base: dict[frozenset, list[_Seen]], base: _nm.Names | None = None) -> bool:
    """Та сама пара в базі в межах ±10 днів (як дублі імпорту). Дата бази Sackmann — понеділок турніру, тож для
    дати рядка береться вікно −16…+10 днів. base — ще й під іншим записом тієї самої гравчині (_aliases)."""
    return _base_twin(r, in_base, base, exact=True) is not None


def _base_twin(r: _Row, in_base: dict[frozenset, list[_Seen]], base: _nm.Names | None = None,
               exact: bool = False) -> frozenset | None:
    """Пара бази (згорнута), під якою цей матч уже є, у вікні −16…+10 днів від дати рядка, або None. base=None — лише
    та сама пара; інакше й записи _aliases обох сторін. exact=False — сама пара не рахується (її відсіває імпорт).
    Під іншим записом — лише з тією самою переможницею й тим самим рахунком: реванш тієї ж пари через тиждень (інший
    турнір у вікні) — інший матч, і рядок не губиться. Нерозібраний рахунок (None) під іншим записом не збігається."""
    if len(r.names) < 2 or "date" not in r.item:
        return None
    day = datetime.date.fromisoformat(r.item["date"]).toordinal()
    own = frozenset((_nm.fold(r.names["winner"]), _nm.fold(r.names["loser"])))
    sides = ([_nm.fold(r.names["winner"])], [_nm.fold(r.names["loser"])]) if base is None else \
        (_aliases(r.names["winner"], base), _aliases(r.names["loser"], base))
    sig = _row_sig(r)
    for w in sorted(sides[0]):
        for l in sorted(sides[1]):
            p = frozenset((w, l))
            if w == l or p == own and not exact:
                continue
            if any(-16 <= d - day <= 10 and (p == own or sig is not None and (bw, bs) == (w, sig))
                   for d, bw, bs in in_base.get(p, ())):
                return p
    return None


def _aliases(name: str, base: _nm.Names) -> set[str]:
    """Записи бази (згорнуті), під якими може стояти ця гравчиня: саме ім'я; «Прізвище І.», що підходить до повного
    name (research_names.short_of або правило build data.abbrev_fits_name); імена, пов'язані з нею рішенням власника
    same (name_links.csv), крім рішень, які не діють (research_names.link_refusal). Тут питання «чи цей матч уже є в
    базі», а не «чи зіллє build записи»: інші повні тезки скорочення не заважають (build_merges — для declared і
    юніорських рядків), бо збіг ще й переможниці й рахунку в тижневому вікні (_base_twin) — сильний доказ."""
    out = {_nm.fold(name)}
    words, own = _nm.parse(name, dotted_lead=True)
    if not own:
        for other in _nm._sharing(base, words[1:]):           # скорочення — від прізвища, не від імені
            if base.parsed[other][1] and (_nm.short_of(other, name) or abbrev_fits_name(other, name)):
                out.add(_nm.fold(other))
    for _i, a, b, dec in _nm.links_of(base).pairs.values():
        if dec == _nl.SAME and _nm.fold(name) in (_nm.fold(a), _nm.fold(b)) and not _nm.link_refusal(a, b, base):
            out |= {_nm.fold(a), _nm.fold(b)}
    return out


def _skip_aliased(checked: list[_Row], base: _nm.Names, in_base: dict[frozenset, list[_Seen]]) -> None:
    """Рядок, чий матч уже є в базі під іншим записом гравчині (скорочений «Roussou F.» з імпорту чи ім'я, пов'язане
    рішенням same), пропускається: інакше рядок з понеділком тижня (research-itf) і той самий матч з імпорту (день
    матчу) дали б подвійний матч, а build потім злив би записи. Під іншим записом — лише та сама переможниця й той
    самий рахунок (_base_twin). Та сама пара — імпорт (is_repeat, ±10 днів)."""
    spelled = {_nm.fold(n): n for n in base.count}
    for r in checked:
        if r.skip:
            continue
        twin = _base_twin(r, in_base, base)
        if twin is not None:
            pair = " — ".join(sorted(spelled.get(x, x) for x in twin))
            r.skip = f"матч уже є в базі під іншим записом гравчині ({pair})"


def _check_file(rows: list[tuple[int, dict]], walkovers: list[tuple], junior: bool = False,
                spelled: dict[str, str] | None = None, adult: str | None = None) -> tuple[list[_Row], list[str]]:
    """junior: імена без позначок new; spelled — написання суперниць з уже записаних data/junior (див. _finish_junior);
    adult — файл дорослих рядків для _adult_file_names (None — research_add.csv)."""
    matches = load_matches(wo_out=walkovers)
    base = _base_names(matches, walkovers)
    marked = set() if junior else _declared(rows)
    fresh = set() if junior else _declare(base, rows, marked)
    coming = _adult_file_names(adult) if junior else set()
    in_base = None
    checked, errors = [], []
    for ln, row in rows:
        if None in row:
            errors.append(f"рядок {ln}: зайві колонки (кому всередині значення візьми в лапки)")
            continue
        r, errs = _check_row(ln, row, base, marked, fresh, junior, coming)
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
    if junior:
        return checked, _finish_junior(checked, spelled or {})
    errors = _finish_names(checked)
    if not errors:
        _skip_aliased(checked, base, _pair_days(matches) if in_base is None else in_base)
    return checked, errors


# ---------- юніорські матчі (research-add --junior) ----------
def _adult_file_names(path: str | None = None) -> set[str]:
    """Згорнуті імена з файлу дорослих рядків (None — research_add.csv; forecast --add — його файл): forecast вносить
    його раніше за юніорський. Немає чи не читається — порожньо (помилку файлу покаже його власний research-add)."""
    path = path or ADD_TEMPLATE
    try:
        rows = _read_add_file(path) if os.path.exists(path) else []
    except SystemExit:
        return set()
    return {_nm.fold(_values(r)[c]) for _ln, r in rows for c in ("winner", "loser")} - {""}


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


def _junior_seen() -> tuple[list[tuple[int, str, str, object, str]], dict[str, str]]:
    """Уже записані юніорські матчі -> ([(день ordinal, переможниця, суперниця, рахунок score_sig, раунд)],
    {згорнуте ім'я: перше написання}). Матч, записаний до рішення name-link (same), — ще й під іменем бази: інакше
    повторний імпорт записав би його вдруге («Adelina Lacinova» і «Adelina Lachinova», 12.12.2026)."""
    seen, spelled, links = [], {}, _nl.load_links_safe()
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
                    for a, b in dict.fromkeys(((w, l), (_nl.same_as(w, links) or w, _nl.same_as(l, links) or l))):
                        seen.append((day, a, b, score_sig(r.get("score") or ""), (r.get("round") or "").strip()))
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
        if r.skip:
            continue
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
                     it["awayPlayer"], score, 3, "", "", it["roundCode"], "", it.get("date_precision", "week")])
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


def _add_junior(path: str, rows: list[tuple[int, dict]], adult: str | None = None) -> int:
    """research-add --junior: перевірка всього файлу, відсів повторів проти data/junior, запис. -> записано матчів.
    adult — файл дорослих рядків, з якого гравчині «ще прийдуть» у базу (_adult_file_names)."""
    old, spelled = _junior_seen()
    checked, errors = _check_file(rows, [], junior=True, spelled=spelled, adult=adult)
    if errors:
        sys.exit(f"{os.path.basename(path)}: помилки, нічого не записано:\n  " + "\n  ".join(errors))
    items, notes = _drop_repeats(checked, [], old)
    for note in _junior_notes(checked) + notes:
        print(note)
    if not items:
        waiting = sum(r.wait for r in checked)
        print(f"Нових юніорських матчів немає: {waiting} рядків чекають гравчиню в базі (див. вище)." if waiting
              else "Нових юніорських матчів немає: усе вже записано.")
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
        return _add_junior(a.file, rows, getattr(a, "adult_file", None))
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

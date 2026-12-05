"""Добір даних: які пари з розкладу варто досліджувати і яких даних про гравчинь бракує (research),
і ручне введення знайдених матчів (research-add).

Мережі, журналів і Telegram тут немає: кефи не запитуються, predictions.csv і core_log.csv не пишуться.
Методологію (оцінку й вердикти) модуль не змінює: бере готовий результат core_cmds._scan_items."""
import argparse, csv, datetime, hashlib, os, re, statistics, sys
from collections import defaultdict
from dataclasses import dataclass

from . import core_cmds
from . import research_names as _nm
from .config import CORE_MIN_SCORE, CORE_MIN_SHARE, DEFAULT_TAX, FAV_MIN_N, FILL_STALE_DAYS, HERE, ROUND_ORDER
from .core.match import _core_ctx_or_exit, _core_index, _db_gaps, _is_sel, core_ctx, core_resolve_any
from .core.state import _dstr, _me
from .data import load_matches, parse_score
from .dataquality import NOT_COLLECTED, QUAL_ROUNDS, SOURCE_GAP
from .integrations import apify
from .integrations.flashscore import _fs_cands, _fs_parse_name, import_flashscore_cmd
from .integrations.oddspapi import _start_ts
from .model import load_model
from .util import _surf_norm, atomic_new_csv, atomic_write

RESEARCH_FILE = os.path.join(HERE, "research.csv")             # ручний лист: кого і чому шукати (переписується щоразу)
ADD_TEMPLATE = os.path.join(HERE, "research_add.csv")          # порожній шаблон для research-add (наявний не чіпаємо)
SHEET_COLS = ["player", "db_name", "match", "tournament", "when", "score", "verdict", "gaps", "matches_in_db",
              "last_match"]
ADD_COLS = ["date", "tournament", "surface", "winner", "loser", "score", "round"]
ADD_OPTIONAL = ["qual", "new"]
NEW_SIDES = {"": (), "winner": ("winner",), "loser": ("loser",), "both": ("winner", "loser")}
FRESH_DAYS = 21                    # не тягнути вдруге платно: підтягнута за стільки днів (як apify._fill_pick)
WHY_CANDIDATE, WHY_MEDIAN, WHY_AMB = "кандидат", "оцінка вища за медіану дня", "неоднозначне ім'я"
SEVERITY = {"amb": 4, "none": 3, "few": 2, "stale": 1}         # що вищий, то серйозніший пробіл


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

    @property
    def severity(self) -> int:
        return max((SEVERITY[g] for g in self.gaps), default=0)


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
    opts = argparse.Namespace(tax=DEFAULT_TAX, bankroll=None, min_share=min_share, min_score=min_score)
    stats: dict[str, int] = defaultdict(int)
    scored = []
    for it in items:
        scan = core_cmds._scan_items(ctx, [it], [], None, opts)          # op=None: OddsPapi не викликається
        for k, v in scan.stats.items():
            stats[k] += v
        if scan.evs:
            scored.append((core_cmds._pair(ctx, it, _start_ts(it)), scan.evs[0]))
    by_day = defaultdict(list)
    for _p, ev in scored:
        by_day[ev["day"]].append(ev["score"])
    medians = {d: statistics.median(v) for d, v in by_day.items()}
    pairs = [rp for rp in (_select(ctx, p, ev, medians[ev["day"]]) for p, ev in scored) if rp]
    pairs.sort(key=lambda rp: (0 if rp.candidate else 1, -rp.ev["score"]))
    return Research(pairs, dict(stats), len(scored), medians, _db_notes(ctx))


def _select(ctx: dict, p: "core_cmds.Pair", ev: dict, median: float) -> ResearchPair | None:
    """Пара йде в добір, якщо вона кандидат, її оцінка строго вища за медіану дня або її виключено через ім'я,
    яке є з чого уточнити (у базі є тезки)."""
    sides = []
    for name, base, status, key in ((p.h, ev["n1"], p.s1, ev["n1"]), (p.w, ev["n2"], p.s2, ev["n2"])):
        prof = ev["F"] if ev["fav"] == key else ev["D"]
        sides.append(_player(ctx, name, base, status, prof, ev["dog"] == key, ev["day"]))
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
            txt = ", ".join(f"{k} (матчів: {ctx['elo'].n.get(k, 0)})" for k in names[:5])
            return Player(name, base, weak, 0, 0, ("amb",), f"ім'я неоднозначне, тезки в базі: {txt}")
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
        for p in rp.players:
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
        ev = rp.ev
        for p in rp.players:
            if not p.gaps or p.name in seen:
                continue
            seen.add(p.name)
            rows.append([p.name, p.base if p.n else "", f"{ev['fav']} — {ev['dog']}", str(ev["meta"].get("t") or ""),
                         ev["meta"].get("when", ""), f"{ev['score']:.0f}", ev["verdict"], p.why,
                         "" if "amb" in p.gaps else p.n,
                         datetime.date.fromordinal(p.last).isoformat() if p.last else ""])
    return rows


def write_sheet(res: Research) -> int:
    """Переписує research.csv (UTF-8 з BOM, щоб Excel показав кирилицю). -> кількість рядків.
    OSError — файл зайнятий."""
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
    except OSError as e:
        sys.exit(f"Не вдалося записати {os.path.basename(RESEARCH_FILE)} (відкритий в Excel?): {e}")
    print(f"\nРучний лист: {RESEARCH_FILE} (гравчинь: {n})")
    print(f"Знайдені матчі впиши в {ADD_TEMPLATE}{' (створено шаблон)' if created else ''} і запусти: "
          f"{_me()} research-add {os.path.basename(ADD_TEMPLATE)}")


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


@dataclass
class _Row:
    """Перевірений рядок ручного файлу."""
    line: int
    item: dict                                    # матч у форматі імпорту Flashscore
    typed: dict[str, str]                         # колонка winner/loser -> ім'я, як у файлі
    names: dict[str, str]                         # колонка -> ім'я для бази
    new: dict[str, bool]                          # колонки з новими для бази іменами -> чи позначено в new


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


def _check_row(line: int, row: dict, base: _nm.Names, marked: set[str], fresh: set[str]) -> tuple[_Row, list[str]]:
    """Рядок файлу -> (_Row, помилки). marked — позначені в new, fresh — ті з них, кого ще немає в базі."""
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

    def player(col):
        out.typed[col] = v[col]
        if _nm.fold(v[col]) in marked:
            out.names[col] = _nm.resolve_declared(v[col], base)
            if _nm.fold(out.names[col]) in fresh:
                out.new[col] = True
        else:
            out.names[col], is_new = _nm.resolve(v[col], base)
            if is_new:
                out.new[col] = False

    for fn in (date, score, rnd, lambda: player("winner"), lambda: player("loser")):
        attempt(fn)
    if v["winner"] and (_nm.parse(v["winner"]) == _nm.parse(v["loser"])
                        or len(out.names) == 2 and out.names["winner"] == out.names["loser"]):
        errors.append("переможниця і суперниця — та сама гравчиня")
    if v["new"].lower() not in NEW_SIDES:
        errors.append(f"new «{v['new']}»: очікується winner, loser, both або порожньо")
    if not v["tournament"]:
        errors.append("порожня назва турніру")
    item["tournament"] = v["tournament"]
    item["surface"] = _surf_norm(v["surface"])
    if v["surface"] and not item["surface"]:
        errors.append(f"покриття «{v['surface']}»: Hard, Clay, Grass, Carpet або порожньо")
    return out, errors


def _read_add_file(path: str) -> list[tuple[int, dict]]:
    """-> [(номер рядка файлу, рядок)]. Роздільник ',' або ';' (так зберігає Excel у польській локалі)."""
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            first = f.readline()
            f.seek(0)
            reader = csv.DictReader(f, delimiter=";" if ";" in first and "," not in first else ",")
            reader.fieldnames = [str(h).strip().lower() for h in reader.fieldnames or []]
            missing = [c for c in ADD_COLS if c not in reader.fieldnames]
            if missing:
                sys.exit(f"{os.path.basename(path)}: у шапці бракує колонок: {', '.join(missing)}. "
                         f"Очікується: {','.join(ADD_COLS + ADD_OPTIONAL)}")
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


def _drop_repeats(checked: list[_Row], walkovers: list[tuple]) -> tuple[list[dict], list[str]]:
    """Відсів у межах ±10 днів (як дублі в імпорті): повтор пари всередині файлу (проти бази вони самі себе не
    побачать) і W/O, який уже є в базі (серед матчів, з якими порівнює імпорт, W/O немає)."""
    kept, notes, seen = [], [], defaultdict(list)       # пара -> [(день, рядок файлу; 0 = W/O з бази)]
    for d, w, l, _tour in walkovers:
        day = datetime.date(d // 10000, d // 100 % 100, d % 100).toordinal()
        seen[frozenset((_nm.fold(w), _nm.fold(l)))].append((day, 0))
    for r in checked:
        pair = frozenset((_nm.fold(r.names["winner"]), _nm.fold(r.names["loser"])))
        day = datetime.date.fromisoformat(r.item["date"]).toordinal()
        walkover = r.item["statusDetail"] == "walkover"
        twin = next((n for d, n in seen[pair] if abs(d - day) <= 10 and (n or walkover)), None)
        if twin is not None:
            why = f"та сама пара в межах 10 днів, як у рядку {twin}" if twin else "такий W/O уже є в базі"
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


def _check_file(rows: list[tuple[int, dict]], walkovers: list[tuple]) -> tuple[list[_Row], list[str]]:
    base = _base_names(load_matches(wo_out=walkovers), walkovers)
    marked = _declared(rows)
    fresh = _declare(base, rows, marked)
    checked, errors = [], []
    for ln, row in rows:
        if None in row:
            errors.append(f"рядок {ln}: зайві колонки (кому всередині значення візьми в лапки)")
            continue
        r, errs = _check_row(ln, row, base, marked, fresh)
        errors += [f"рядок {ln}: {e}" for e in errs]
        checked.append(r)
    return checked, errors or _finish_names(checked)


def research_add_cmd(a: argparse.Namespace) -> int:
    """Додає в базу матчі з ручного CSV. Спершу перевіряються всі рядки: за будь-якої помилки нічого не пишеться."""
    rows = _read_add_file(a.file)
    if not rows:
        print(f"У {os.path.basename(a.file)} немає рядків з матчами: додавати нічого.")
        return 0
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
        print(f"Додано матчів: {added}. Щоб вони потрапили в модель, потрібен build: {_me()} build")
    else:
        print("Нових матчів немає: усе вже є в базі.")
    return added

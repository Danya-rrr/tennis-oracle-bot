"""names-check: пари жіночих повних імен бази, які можуть бути однією гравчинею в іншій транслітерації
(util.translit_match: 'A' — усі слова після згортки, 'B' — ще й одна літера в довгому слові), з доказами для власника.

Лише друк: нічого не пише й не зливає (рішення власника 11.12.2026 — вирішує власник командою name-link).
Докази по парі:
матчів, роки першого й останнього матчу, країна (найчастіший winner_ioc/loser_ioc файлів Sackmann data/wta_matches*.csv;
'?' — немає), чи грали між собою, матчі в один день (дата Sackmann — понеділок тижня: в одному турнірі одна в
кваліфікації, а друга в основній сітці — не конфлікт, а ознака тієї самої гравчині, рахується окремо), рішення з
name_links.csv.
Пари — лише двох повних імен. Скорочений запис ('Yang Y.', крапка в імені, як data._abbrev_parts) з кандидатом-
транслітерацією — переважно шум (згортка j/y -> i для піньїня й корейських імен хибна: 'Yang Y.' / 'Ya Jiang'), тож
такі записи йдуть коротким розділом у кінці (до SHORT_MAX рядків; більше — лише кількість)."""
import argparse, csv, glob, os, sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from . import name_links as _nl
from .config import DATA_DIR
from .data import load_matches, owner_links
from .model import load_model
from .util import translit_candidates, translit_index

KIND = {"A": "транслітерація", "B": "транслітерація, 1 літера"}
SHORT_MAX = 15                                   # більше скорочених записів з кандидатом — лише кількість


@dataclass
class Rec:
    """Історія одного запису бази."""
    n: int = 0
    # дата -> {(турнір, чи кваліфікація)}; турнір '' — рядок імпорту (_fs_, дата — день матчу)
    days: dict[int, set[tuple[str, bool]]] = field(default_factory=lambda: defaultdict(set))
    opp: set[str] = field(default_factory=set)
    ioc: str = "?"


@dataclass
class Pair:
    a: str                                       # більше матчів
    b: str
    kind: str                                    # 'A' | 'B'
    met: bool = False                            # грали між собою
    clash: int = 0                               # днів, коли обидві грали (не квал. + основа одного турніру)
    qual_main: int = 0                           # днів: одна в кваліфікації, друга в основній сітці того самого турніру
    decision: str = ""                           # same | other | ''


def women_counts(matches: list[dict]) -> dict[str, int]:
    return dict(Counter(n for m in matches if m["tour"] == "W" for n in (m["w"], m["l"])))


def find_pairs(counts: dict[str, int], names: list[str] | None = None) -> list[tuple[str, str, str]]:
    """[(ім'я, кандидат, 'A'|'B')] без повторів. names — перевірити лише ці імена (їх може й не бути в базі)."""
    idx = translit_index(counts)
    seen, out = set(), []
    for name in names if names is not None else sorted(counts):
        for other, kind in translit_candidates(name, idx):
            key = frozenset((name, other))
            if key not in seen:
                seen.add(key)
                out.append((name, other, kind))
    return out


def histories(matches: list[dict], wanted: set[str]) -> dict[str, Rec]:
    """Історії лише потрібних записів (жіночі матчі; W/O load_matches не повертає)."""
    out: dict[str, Rec] = {n: Rec() for n in wanted}
    for m in matches:
        if m["tour"] != "W":
            continue
        tid, qual = ("" if m["fs"] else m["tid"]), m["rd"] in ("Q", "Q1", "Q2", "Q3", "Q4")
        for me, other in ((m["w"], m["l"]), (m["l"], m["w"])):
            r = out.get(me)
            if r is not None:
                r.n += 1
                r.days[m["date"]].add((tid, qual))
                r.opp.add(other)
    return out


def countries(recs: dict[str, Rec], data_dir: str = DATA_DIR) -> None:
    """Найчастіша країна запису з колонок winner_ioc/loser_ioc файлів Sackmann (без імпортів _fs_)."""
    seen: dict[str, Counter] = defaultdict(Counter)
    for path in sorted(glob.glob(os.path.join(data_dir, "wta_matches*.csv"))):
        if "_fs_" in os.path.basename(path):
            continue
        with open(path, newline="", encoding="utf-8", errors="replace") as f:
            for r in csv.DictReader(f):
                for side in ("winner", "loser"):
                    name, ioc = (r.get(f"{side}_name") or "").strip(), (r.get(f"{side}_ioc") or "").strip()
                    if ioc and name in recs:
                        seen[name][ioc] += 1
    for name, c in seen.items():
        recs[name].ioc = c.most_common(1)[0][0]


def same_days(ra: Rec, rb: Rec) -> tuple[int, int]:
    """-> (дні-конфлікти, дні «квал. однієї + основна сітка другої в тому самому турнірі»)."""
    clash = qm = 0
    for d in ra.days.keys() & rb.days.keys():
        a, b = ra.days[d], rb.days[d]
        tids = {t for t, _q in a | b}
        qa, qb = {q for _t, q in a}, {q for _t, q in b}
        if len(tids) == 1 and "" not in tids and len(qa) == 1 and len(qb) == 1 and qa != qb:
            qm += 1
        else:
            clash += 1
    return clash, qm


def evidence(raw: list[tuple[str, str, str]], recs: dict[str, Rec], links: _nl.Links) -> list[Pair]:
    out = []
    for x, y, kind in raw:
        a, b = sorted((x, y), key=lambda n: (-recs[n].n, n))
        clash, qm = same_days(recs[a], recs[b])
        out.append(Pair(a, b, kind, b in recs[a].opp, clash, qm, _nl.decided(a, b, links)))
    return sorted(out, key=lambda p: (p.kind, -(recs[p.a].n + recs[p.b].n), p.a))


def _years(r: Rec) -> str:
    if not r.days:
        return "—"
    lo, hi = min(r.days) // 10000, max(r.days) // 10000
    return str(lo) if lo == hi else f"{lo}–{hi}"


def _side(name: str, r: Rec) -> str:
    return f"«{name}» {r.n} м., {_years(r)}, {r.ioc}" if r.n else f"«{name}» — немає в базі"


def pair_line(p: Pair, recs: dict[str, Rec]) -> str:
    flags = [f"грали між собою: {'так' if p.met else 'ні'}", f"матчі в один день: {p.clash}"]
    if p.qual_main:
        flags.append(f"квал. однієї й основа другої в одному турнірі: {p.qual_main} (ознака тієї самої)")
    dec = {"same": "та сама", "other": "інша"}.get(p.decision, "немає")
    return (f"{p.kind} {_side(p.a, recs[p.a])}  |  {_side(p.b, recs[p.b])}\n"
            f"    {KIND[p.kind]}; " + "; ".join(flags) + f"; рішення власника: {dec}")


def is_short(name: str) -> bool:
    """Скорочений запис бази ('Yang Y.', 'Mediorreal A. V.'): крапка в імені, як data._abbrev_parts."""
    return "." in name


def report(matches: list[dict], names: list[str] | None = None, links: _nl.Links | None = None,
           data_dir: str = DATA_DIR) -> list[str]:
    """Рядки звіту: пари всієї бази або кандидати для names. Пари зі скороченим записом — окремо (short_lines)."""
    counts = women_counts(matches)
    found = find_pairs(counts, names)
    raw = [p for p in found if not is_short(p[0]) and not is_short(p[1])]
    shorts = [p for p in found if is_short(p[0]) or is_short(p[1])]
    recs = histories(matches, {n for p in found for n in p[:2]})
    countries(recs, data_dir)
    pairs = evidence(raw, recs, links if links is not None else owner_links())
    by = Counter(p.kind for p in pairs)
    head = (f"Кандидати для {', '.join(f'«{n}»' for n in names)}" if names is not None
            else f"Пари жіночих повних імен бази (імен: {len(counts)})")
    out = [f"{head}: A {by['A']}, B {by['B']}. Нічого не злито: вирішує власник — "
           "name-link \"Ім'я\" \"Ім'я в базі\" (або --other)."]
    for p in pairs:
        out.append(pair_line(p, recs))
        if not p.decision:
            out.append(f"    та сама: name-link \"{p.b}\" \"{p.a}\"; інша: name-link \"{p.b}\" \"{p.a}\" --other")
    out += short_lines(shorts, recs, full_list=names is not None)
    if names is not None:
        out += [f"«{n}»: кандидатів немає" for n in names if not any(n in p[:2] for p in found)]
    return out


def short_lines(shorts: list[tuple[str, str, str]], recs: dict[str, Rec], full_list: bool = False) -> list[str]:
    """Розділ «скорочені записи з кандидатом»: рядок на скорочений запис; понад SHORT_MAX (і не для --names) —
    лише кількість, щоб шум не заступив пари повних імен."""
    by: dict[str, list[str]] = defaultdict(list)
    for x, y, _kind in shorts:
        short, other = (x, y) if is_short(x) else (y, x)
        by[short].append(other)
    if not by:
        return []
    head = (f"Скорочені записи з кандидатом іншого написання: {len(by)} (часто шум — піньїнь, корейські імена; "
            "перевір вручну, у пари вище не входять)")
    if len(by) > SHORT_MAX and not full_list:
        return [head + ". Список не друкую: names-check --names \"Прізвище І.\" покаже кандидатів запису."]
    lines = [head + ":"]
    for short in sorted(by, key=lambda n: (-recs[n].n, n)):
        alts = ", ".join(f"«{o}» {recs[o].n} м." for o in sorted(by[short], key=lambda o: (-recs[o].n, o))[:3])
        lines.append(f"    «{short}» {recs[short].n} м. — {alts}")
    return lines


def names_check_cmd(a: argparse.Namespace) -> None:
    """names-check [--names "A" "B" …]: пари транслітерацій серед жіночих повних імен бази з доказами. Лише друк."""
    names = [n.strip() for n in (getattr(a, "names", None) or []) if n.strip()] or None
    print("\n".join(report(load_matches(), names)))


def name_link_cmd(a: argparse.Namespace) -> None:
    """name-link "Ім'я" "Ім'я в базі" [--other]: записати рішення власника. Ім'я бази — жіноче, з model.json."""
    elo, _tot, pt = load_model()
    low = {k.lower(): k for k in elo.n if pt.get(k) in (None, "W")}
    base = low.get(a.base_name.strip().lower())
    if base is None:
        sys.exit(f"«{a.base_name}» немає серед гравчинь у model.json (точне написання; шукай: find <прізвище>). "
                 "Нічого не записано.")
    if _nl._key(a.name) == _nl._key(base):
        sys.exit(f"«{a.name}» і «{base}» — те саме написання, рішення не потрібне. Нічого не записано.")
    dec = _nl.OTHER if a.other else _nl.SAME
    own = low.get(a.name.strip().lower())
    if own and dec == _nl.SAME:
        print(f"Увага: «{own}» теж є в базі (матчів: {elo.n.get(own, 0)}). build зіллє її історію в «{base}» "
              f"(матчів: {elo.n.get(base, 0)}); передумаєш — name-link \"{a.name}\" \"{base}\" --other.")
    try:
        _nl.append_link(a.name, base, dec)
    except OSError as e:
        sys.exit(f"Не вдалося записати {os.path.basename(_nl._path(None))} (відкритий в Excel?): {e}")
    except (UnicodeDecodeError, csv.Error, ValueError) as e:
        sys.exit(f"{os.path.basename(_nl._path(None))} не прочитано ({type(e).__name__}): збережи його як CSV UTF-8")
    what = "та сама гравчиня, що" if dec == _nl.SAME else "ІНША гравчиня, ніж"
    print(f"Записано: «{a.name}» — {what} «{base}» (матчів у базі: {elo.n.get(base, 0)}).")

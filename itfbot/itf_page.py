"""research-itf: текст сторінки гравчині з сайту ITF World Tennis Tour (власник копіює сторінку цілком, Ctrl+A, Ctrl+C,
і вставляє в .txt) -> рядки research_add.csv / research_add_junior.csv для research-add.

Мережі немає: сайт бот не відкриває, розбирається лише файл власника. Методології модуль не торкається.

Формат сторінки (зразок 08.12.2026): шапка «<Ім'я> Women's Singles Overview»; далі блоки турнірів (нові вгорі): назва
(«W15 Antalya»), тиждень «09 Nov to 15 Nov 2026», «Surface: Clay», «Draw: Main Draw» / «Draw: Qualifying Draw» і матчі:
коло («1st Round», «Quarter-final»), «W»/«L» (у незіграного немає), «H2H», «v», код країни (буває відсутній), суперниця
(ім'я й прізвище склеєні: «Luna MariaCinalli»), сети по одному в рядку з боку гравчині сторінки («7-63» = 7-6(3),
«6-75» = 6-7(5): очки тай-брейку тієї, хто програв сет, приклеєні до другого числа), «RET.» або «W/O» перед сетами.
Кваліфікація того самого турніру йде після основної сітки рядком «Draw: Qualifying Draw» без повтору назви. Розділ
«… World Tennis Points» — таблиця очок, не матчі: на ньому розбір сторінки закінчується. У файлі може бути кілька
сторінок підряд; обгортки <pasted_content …> ігноруються."""
import argparse, codecs, csv, datetime, glob, io, os, re, sys
from collections import Counter
from dataclasses import dataclass, field

from . import research as _rs
from . import research_names as _nm
from .config import ROUND_ORDER
from .core.state import _me
from .data import load_matches
from .util import _surf_norm, atomic_write

_WRAP = re.compile(r"^</?pasted_content\b[^>]*>$", re.I)
_PAGE = re.compile(r"^(?P<name>.+?)\s+(?:Women|Girls|Junior|Juniors)['’]?s?\s+Singles\s+Overview$", re.I)
_POINTS = re.compile(r"\bSingles\b.*\bPoints$", re.I)                     # «… Women's Singles World Tennis Points»
_WEEK = re.compile(r"^(\d{1,2}) ([A-Za-z]{3})[a-z]*(?: (\d{4}))? to (\d{1,2}) ([A-Za-z]{3})[a-z]* (\d{4})$")
_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_ORDINAL = re.compile(r"^(\d)(?:st|nd|rd|th) Round$", re.I)
_NAMED = {"quarterfinal": "QF", "quarterfinals": "QF", "semifinal": "SF", "semifinals": "SF", "final": "F",
          "finals": "F", "roundrobin": "RR"}
_ROUND_OF = re.compile(r"^Round of (\d+)$", re.I)
_HEADER = re.compile(r"^(City/Town|Nation|Tournament type|Surface|Draw|Type|Entry|Group):", re.I)
_COUNTRY = re.compile(r"^[A-Z]{3}$")
_SET = re.compile(r"^(\d{1,4})-(\d{1,4})$")
_RET = re.compile(r"^(ret\.?|retd\.?|retired)$", re.I)
_WO = re.compile(r"^(w/o|wo|walk ?over)$", re.I)
_ITF = re.compile(r"^W(\d{1,3})\b")                # жіночий ITF: W15 … W100 (рівень з назви бере research-add)
_JUNIOR = re.compile(r"^J\d{1,3}\b")               # юніорський ITF: J30 … J500 -> research_add_junior.csv
_JUNIOR_TYPE = re.compile(r"^(J\d{1,3}|JGS)$", re.I)  # «Tournament type: J100», «JGS» (юніорський «Шолом»)
# ліва частина склейки, після якої межу «мала -> Велика» не розділяємо: McLean, MacKenzie, DeLuca, DiMaggio, LeBlanc …
_NO_SPLIT = frozenset("mc mac fitz de di da dal dos das du del della der den la le lo van von ten ter st san".split())

BYE, UNPLAYED, FUTURE = "Bye", "не зіграно", "майбутня дата"
DUP_DAYS = 8                       # рядок власника з фактичним днем матчу, а не понеділком тижня, — той самий матч
EARLY_QUAL_DAYS = 3                # зіграний матч тижня, що ще не почався (кваліфікація в сб–нд): дата — сьогодні
BAD_SCORE, NOT_ITF = "незрозумілий рахунок", "не рівень ITF"
WO_UNKNOWN, BAD_ENTRY, DUPLICATE, USABLE = "W/O без W/L", "незрозумілий запис", "дубль", "придатних"


@dataclass
class Entry:
    """Матч зі сторінки як є (до перевороту на бік переможниці)."""
    line: int                                     # рядок кола у файлі
    tournament: str
    week: datetime.date | None
    surface: str
    draw: str                                     # як на сторінці: 'Main Draw', 'Qualifying Draw'
    label: str                                    # коло як на сторінці: '1st Round'
    body: list[tuple[int, str]] = field(default_factory=list)
    result: str = ""                              # 'W' | 'L' | ''
    raw: str = ""                                 # суперниця як на сторінці
    opponent: str = ""                            # після розділення склейки; 'Bye'; '' — немає
    status: str = ""                              # '' | 'retired' | 'walkover'
    sets: list[str] = field(default_factory=list)
    problem: str = ""                             # чому запис не розібрано (з номером рядка)
    rnd: str = ""                                 # код ROUND_ORDER або ''
    qual: bool = False
    kind: str = ""                                # 'adult' | 'junior'; '' — за назвою турніру (_kind)


@dataclass
class Page:
    line: int
    name: str                                     # з шапки
    source: str = ""                              # файл (коли їх кілька)
    entries: list[Entry] = field(default_factory=list)
    other: int = 0                                # матчів у турнірах не рівня ITF (BJK, WTA 125 …)
    other_names: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # попередження розбору сторінки (з номером рядка)


# ---------- текст -> сторінки ----------
def read_lines(path: str) -> list[str]:
    """Файл власника -> рядки. UTF-8 (з BOM чи без) або UTF-16 з BOM (Блокнот «Юнікод»)."""
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        sys.exit(f"Не вдалося прочитати {path}: {e}")
    try:
        if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            return raw.decode("utf-16").splitlines()
        return raw.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError:
        sys.exit(f"{os.path.basename(path)}: не UTF-8. Збережи текст як UTF-8 (Блокнот: «Зберегти як» -> кодування "
                 "UTF-8).")


def _clean(lines: list[str]) -> list[tuple[int, str]]:
    """(номер рядка файлу, рядок без зайвих пробілів); порожні рядки й обгортки <pasted_content> відкидаються."""
    out = []
    for i, raw in enumerate(lines, 1):
        s = " ".join(raw.replace("\xa0", " ").split())
        if s and not _WRAP.match(s):
            out.append((i, s))
    return out


def split_pages(lines: list[str]) -> list[tuple[Page, list[tuple[int, str]]]]:
    """-> [(сторінка, її рядки до розділу очок)]. Текст до першої шапки ігнорується."""
    pages: list[tuple[Page, list[tuple[int, str]]]] = []
    body: list[tuple[int, str]] | None = None
    for ln, s in _clean(lines):
        m = _PAGE.match(s)
        if m:
            body = []
            pages.append((Page(ln, m.group("name").strip()), body))
        elif body is not None and _POINTS.search(s):
            body = None                            # таблиця очок до наступної шапки
        elif body is not None:
            body.append((ln, s))
    return pages


def _week(text: str) -> datetime.date | None:
    """'16 Nov to 22 Nov 2026' -> 2026-11-16; '29 Dec 2026 to 04 Jan 2027' -> 2026-12-29. Без року початку рік на
    сторінці — рік кінця: '29 Dec to 04 Jan 2026' -> 2025-12-29 (перевірено на зразку власника 08.12.2026: на сторінці
    новіші турніри вище, і одразу за цим тижнем іде «22 Dec to 28 Dec 2025»)."""
    m = _WEEK.match(text)
    m1, m2 = _MONTHS.get(m.group(2).lower()), _MONTHS.get(m.group(5).lower())
    if not m1 or not m2:
        return None
    year = int(m.group(3)) if m.group(3) else int(m.group(6)) - (1 if m1 > m2 else 0)
    try:
        return datetime.date(year, m1, int(m.group(1)))
    except ValueError:
        return None



def _is_round(s: str) -> bool:
    key = re.sub(r"[^a-z]", "", s.lower())
    return bool(_ORDINAL.match(s) or _ROUND_OF.match(s)) or key in _NAMED


def parse_page(page: Page, lines: list[tuple[int, str]]) -> Page:
    """Рядки сторінки -> page.entries (матчі турнірів ITF і юніорських) і page.other (матчі інших турнірів)."""
    i, block = 0, None
    while i < len(lines):
        ln, s = lines[i]
        if i + 1 < len(lines) and _WEEK.match(lines[i + 1][1]):
            block = {"name": s, "week": _week(lines[i + 1][1]), "surface": "", "draw": "", "cur": None,
                     "kind": _kind(s), "itf": bool(_kind(s)), "fresh": True, "broken": False}
            if not block["itf"]:
                page.other_names.append(s)
            i += 2
            continue
        if block is not None:
            _block_line(page, block, ln, s)
        i += 1
    for e in page.entries:
        _parse_body(e)
    _set_rounds(page.entries)
    return page


def _block_line(page: Page, block: dict, ln: int, s: str) -> None:
    """Один рядок усередині блоку турніру. Шапка турніру (City/Town, Tournament type) після матчів цього блоку —
    новий турнір, чий рядок тижня не розпізнано: його матчі не приписуються попередньому, а пропускаються.
    «Tournament type: J100» / «JGS» до перших матчів блоку — юніорський турнір, хоч би як він називався
    («Roland Garros Junior Championships»)."""
    head = _HEADER.match(s)
    if head and head.group(1).lower() == "tournament type" and block["fresh"] and not block["broken"] \
            and _JUNIOR_TYPE.match(s.partition(":")[2].strip()):
        if not block["itf"] and block["name"] in page.other_names:
            page.other_names.remove(block["name"])
        block["itf"], block["kind"] = True, "junior"
        return
    if not block["itf"]:
        page.other += s == "v"                    # BJK, WTA 125 …: лише лічильник
        return
    if head and head.group(1).lower() in ("city/town", "tournament type") and not block["fresh"]:
        if not block["broken"]:
            page.notes.append(f"рядок {ln}: початок турніру без розпізнаного рядка тижня — його матчі пропущено, "
                              "останній матч попереднього турніру перевір")
        block["broken"], block["cur"] = True, None
        return
    if block["broken"]:
        if _is_round(s):
            page.entries.append(Entry(ln, block["name"], None, "", "", s,
                                      problem="турнір не розпізнано (рядок тижня іншого формату?)"))
        return
    if head:
        key = head.group(1).lower()
        if key == "surface":
            block["surface"] = _surf_norm(s.partition(":")[2])
        elif key == "draw":
            block["draw"] = s.partition(":")[2].strip()
        block["cur"] = None                       # Draw/Type/Entry ідуть між матчами — матч закінчено
        return
    if _is_round(s):
        block["fresh"] = False
        block["cur"] = Entry(ln, block["name"], block["week"], block["surface"], block["draw"], s,
                             kind=block["kind"])
        page.entries.append(block["cur"])
    elif block["cur"] is not None:
        block["cur"].body.append((ln, s))


def _parse_body(e: Entry) -> None:
    """Рядки матчу після кола: [W|L] [H2H] v [КРАЇНА] Суперниця [RET.|W/O] сети…"""
    toks, k = e.body, 0
    if e.problem:
        return
    if toks and toks[0][1] in ("W", "L"):
        e.result, k = toks[0][1], 1
    if k < len(toks) and toks[k][1] == "H2H":
        k += 1
    if k >= len(toks):
        return
    if toks[k][1] != "v":
        e.problem = f"рядок {toks[k][0]}: «{toks[k][1]}» замість «v»"
        return
    k += 1
    if k + 1 < len(toks) and _COUNTRY.match(toks[k][1]):
        k += 1
    if k >= len(toks):
        return
    if _SET.match(toks[k][1]) or _RET.match(toks[k][1]) or _WO.match(toks[k][1]):
        e.problem = f"рядок {toks[k][0]}: немає суперниці"
        return
    e.raw = toks[k][1]
    e.opponent = e.raw if e.raw.lower() == "bye" else split_glued(e.raw)
    for ln, s in toks[k + 1:]:
        st = "retired" if _RET.match(s) else "walkover" if _WO.match(s) else ""
        if _SET.match(s) and not e.status == "walkover":
            e.sets.append(s)
        elif st and not e.status:
            e.status = st
        else:
            e.problem = f"рядок {ln}: «{s}» не розібрано"
            return


def _set_rounds(entries: list[Entry]) -> None:
    """Коло сторінки -> код ROUND_ORDER. Кваліфікація: n-те коло -> Qn (5-те й далі, назви на кшталт Final — 'Q').
    Основна сітка вважається на 32 (ITF W15–W100 майже завжди): 1st -> R32, 2nd -> R16, Quarter-final -> QF …; якщо в
    цій сітці турніру є 3rd Round — сітка на 64 (1st -> R64, 2nd -> R32, 3rd -> R16)."""
    top: dict[tuple, int] = Counter()
    for e in entries:
        m = _ORDINAL.match(e.label)
        if m:
            key = (e.tournament, e.week, e.draw)
            top[key] = max(top[key], int(m.group(1)))
    for e in entries:
        e.qual = "qualif" in e.draw.lower()
        m, named = _ORDINAL.match(e.label), _NAMED.get(re.sub(r"[^a-z]", "", e.label.lower()))
        of = _ROUND_OF.match(e.label)
        if e.qual:
            e.rnd = f"Q{m.group(1)}" if m and int(m.group(1)) <= 4 else "Q"
        elif m:
            e.rnd = f"R{2 ** (max(top[(e.tournament, e.week, e.draw)], 2) + 4 - int(m.group(1)))}"
        else:
            e.rnd = named or (f"R{of.group(1)}" if of else "")
        if e.rnd not in ROUND_ORDER:
            e.rnd = ""


# ---------- імена ----------
def _cuts(name: str) -> list[int]:
    """Позиції меж «мала -> Велика» всередині слова, які можна розділити: ліва частина (від попередньої такої межі,
    дефіса чи апострофа) не частка _NO_SPLIT (Mc, Mac, De, Di, La, Le, Van …)."""
    out = []
    for m in re.finditer(r"\S+", name):
        word, seg = m.group(), 0
        for j in range(1, len(word)):
            if word[j - 1].islower() and word[j].isupper():
                if re.split(r"[^\w]", word[seg:j])[-1].lower() not in _NO_SPLIT:
                    out.append(m.start() + j)
                seg = j
    return out


def split_glued(name: str) -> str:
    """Розділяє склеєні ім'я й прізвище суперниці: 'Luna MariaCinalli' -> 'Luna Maria Cinalli'.
    Склейка на сторінці одна (між іменами й прізвищами), тож розділяється ОСТАННЯ з меж _cuts: 'SarahMcLean' ->
    'Sarah McLean', 'JoAnnSmith' -> 'JoAnn Smith', 'Anne-SophieDe Vries' -> 'Anne-Sophie De Vries'. Не розділяється:
    межі немає ('Ann-marie', 'AJSmith', 'Evade Vries' з малою часткою) — ім'я лишається як є."""
    cuts = _cuts(name)
    return name if not cuts else name[:cuts[-1]] + " " + name[cuts[-1]:]


def glued_cuts(name: str) -> int:
    """Скільки меж можна було б розділити (більше однієї — розділення неоднозначне)."""
    return len(_cuts(name))


def name_key(name: str) -> tuple[str, ...]:
    """Ключ для пошуку дублів: ті самі слова в будь-якому порядку, без регістру й діакритики, і кожна межа
    «мала -> Велика» — теж межа слова ('NataliaNicole Constantin' = 'Natalia Nicole Constantin')."""
    spaced = "".join(" " + c if i and name[i - 1].islower() and c.isupper() else c for i, c in enumerate(name))
    return tuple(sorted(_nm.fold(spaced).split()))


def _bag_key(name: str) -> tuple[str, ...]:
    """Ключ індексу research_names.Names.bag: ті самі слова в будь-якому порядку."""
    return tuple(sorted(_nm.fold(name).split()))


def _squash(name: str) -> str:
    return "".join(_nm.fold(name).split())


def squashed_index(base: _nm.Names) -> dict[str, set[str]]:
    """Повні імена бази без пробілів: 'wenfeiyu' -> {'Wenfei Yu'} (скорочені записи 'Прізвище І.' не беруться)."""
    out: dict[str, set[str]] = {}
    for name, (_words, ini) in base.parsed.items():
        if not ini:
            out.setdefault(_squash(name), set()).add(name)
    return out


def opponent_name(raw: str, squashed: dict[str, set[str]]) -> tuple[str, str]:
    """Суперниця зі сторінки -> (ім'я для файлу, примітка). Одна межа склейки — розділяється (split_glued). Межі немає
    ('WENFEIYU') або їх кілька ('NataliaNicoleConstantin') — береться повне ім'я бази з тими самими літерами в тому
    самому порядку (без пробілів), якщо воно одне; інакше остання межа (з приміткою) або як є."""
    cuts = glued_cuts(raw)
    if cuts == 1:
        return split_glued(raw), ""
    hits = squashed.get(_squash(raw), set())
    if len(hits) == 1:
        name = next(iter(hits))
        return name, "" if name == raw else f"«{raw}» -> «{name}» (ті самі літери в базі)"
    split = split_glued(raw)
    return split, f"«{raw}» розділено як «{split}» — перевір" if cuts > 1 else ""


def load_base() -> _nm.Names:
    """Імена бази так само, як їх бачить research-add (model.json і data/*.csv). Без model.json — лише data/*.csv."""
    walkovers: list[tuple] = []
    matches = load_matches(wo_out=walkovers)
    try:
        return _rs._base_names(matches, walkovers)
    except SystemExit:
        count = Counter(n for m in matches if m["tour"] == "W" for n in (m["w"], m["l"]))
        count.update(n for _d, w, l, tour in walkovers if tour == "W" for n in (w, l))
        return _nm.index(dict(count))


def swap_spelling(name: str, base: _nm.Names, keep_known: bool = False) -> tuple[str, str] | None:
    """Те саме ім'я з іншим порядком слів (індекс bag із research_names), під яким у базі більше матчів, ніж під name:
    -> (написання бази, ''); нічия між кращими варіантами -> (name, попередження); такого немає -> None.
    keep_known (суперниці): name уже є в базі -> (name, попередження) — переставлені слова можуть бути іншою
    гравчинею. Гравчиня сторінки (власник сам скопіював її сторінку) замінюється, як у swap_order.
    Як swap_order, але для будь-якої перестановки: 'Manuela Maia Citolino' -> 'Maia Manuela Citolino'."""
    own = base.count.get(name, 0)
    best = sorted(base.bag.get(_bag_key(name), set()) - {name}, key=lambda x: -base.count.get(x, 0))
    if not best or base.count.get(best[0], 0) <= own:
        return None
    if own and keep_known:                        # таке написання в базі вже є: це може бути інша гравчиня
        return name, (f"у базі є і «{name}» (матчів: {own}), і «{best[0]}» (матчів: {base.count.get(best[0], 0)}) — "
                      "лишаю як на сторінці")
    if len(best) > 1 and base.count.get(best[1], 0) == base.count.get(best[0], 0):
        return name, f"у базі кілька написань ({_nm.listing(base, best)}), лишаю як на сторінці"
    return best[0], ""


def resolve_player(name: str, base: _nm.Names) -> tuple[str, str]:
    """Ім'я з шапки сторінки -> (ім'я для файлу, примітка). Написання бази береться, лише якщо воно однозначне:
    ті самі слова в іншому порядку з більшою кількістю матчів (індекс bag із research_names, як swap_order, але для
    будь-якої перестановки: 'Manuela Maia Citolino' -> 'Maia Manuela Citolino'; нічия між варіантами — не вибираємо) або
    збіг research_names.resolve (з рішеннями власника name_links). Інакше — як у шапці і примітка. У базі лише
    скорочений запис ('Roussou F.', abbrev_only) — повне ім'я з шапки (рядки підуть з позначкою new, див. convert)."""
    linked = _nm.linked(name, base)
    if linked:
        return linked, f"у базі як «{linked}» (рішення name-link)"
    swap = swap_spelling(name, base)
    if swap:
        return swap[0], swap[1] or f"у базі як «{swap[0]}» (матчів: {base.count.get(swap[0], 0)})"
    try:
        got, new = _nm.resolve(name, base)
    except ValueError as e:
        short = abbrev_only(name, base)
        if short:
            return name, (f"у базі лише скорочений запис {_nm.listing(base, short)} — пишу повне ім'я з позначкою "
                          "new; build зіллє скорочений запис з ним")
        return name, f"лишаю як у шапці; research-add: {e}"
    if new:
        return name, "нова для бази"
    return got, "" if got == name else f"у базі як «{got}»"


def abbrev_only(name: str, base: _nm.Names) -> list[str]:
    """Повне ім'я, під яким у базі є лише скорочені записи ('Fani Roussou' / 'Roussou F.'): -> ці записи, якщо кожен
    build зіллє з name (research_names.build_merges: data.abbrev_fits_name і більше ні до кого з повних імен бази за
    правилом build), а інших схожих записів (повних імен, транслітерацій) без рішення власника немає. Інакше []."""
    try:
        found, sim = _nm.similar(name, base)
    except ValueError:
        return []
    if found or not sim.near:
        return []
    target, left = _nm.decide(name, sim, _nm.links_of(base))
    if target or left.translit or not left.near:
        return []
    if not all(base.parsed[short][1] and _nm.build_merges(short, name, base) for short in left.near):
        return []
    return sorted(left.near)


# ---------- рахунок і рядок research_add ----------
def set_token(tok: str) -> tuple[int, int, int | None]:
    """Сет зі сторінки -> (геймів гравчині сторінки, геймів суперниці, очки тай-брейку тієї, хто програла сет).
    '6-3' -> (6, 3, None); '7-63' -> (7, 6, 3); '6-75' -> (6, 7, 5); '65-7' -> (6, 7, 5); '4-10' -> (4, 10, None):
    очки приклеєні до числа з кількох цифр, якщо інше число 6 або 7, а це починається з парної цифри (7 до 6, 6 до 7).
    Матч-тай-брейк ('10-8', '4-10', '6-10') так не читається: там перша цифра 1."""
    a, b = tok.split("-")
    pair = {"6": "7", "7": "6"}
    if a in pair and len(b) >= 2 and b[0] == pair[a]:
        return int(a), int(b[0]), int(b[1:])
    if b in pair and len(a) >= 2 and a[0] == pair[b]:
        return int(a[0]), int(b), int(a[1:])
    return int(a), int(b), None


def winner_score(e: Entry) -> str:
    """Рахунок з боку переможниці у форматі research-add: '3-6 6-2 10-4', '7-6(3) 6-4', '6-2 2-0 RET', 'W/O'.
    ValueError — research-add такого не прийме (та сама перевірка research._norm_score)."""
    if e.status == "walkover":
        if e.sets:
            raise ValueError("W/O разом із сетами")
        return "W/O"
    toks = []
    for s in e.sets:
        x, y, tb = set_token(s)
        if e.result == "L":
            x, y = y, x
        toks.append(f"{x}-{y}" + (f"({tb})" if tb is not None else ""))
    text = " ".join(toks) + (" RET" if e.status == "retired" else "")
    _rs._norm_score(text)
    return text


def _kind(tournament: str) -> str:
    """'adult' — W10…W100, 'junior' — J30…, '' — інше (BJK, WTA 125, M15): колонку level не вгадуємо."""
    m = _ITF.match(tournament)
    if m and int(m.group(1)) in _rs.ITF_LEVELS:
        return "adult"
    return "junior" if _JUNIOR.match(tournament) else ""


def entry_row(e: Entry, player: str, today: datetime.date) -> tuple[dict | None, str, str]:
    """Матч сторінки -> (рядок research_add, причина пропуску, попередження з номером рядка)."""
    at = f"рядок {e.line} ({e.tournament}, {e.label})"
    if e.opponent.lower() == "bye":
        return None, BYE, ""
    if e.problem:
        return None, BAD_ENTRY, f"{at}: {e.problem}"
    if not e.result:
        if e.status == "walkover":
            return None, WO_UNKNOWN, f"{at}: W/O без W/L — хто пройшов далі, на сторінці не видно"
        if e.sets:
            return None, BAD_ENTRY, f"{at}: сети є, а W/L немає — хто виграв, не видно"
        return None, UNPLAYED, ""
    if not e.opponent:
        return None, BAD_ENTRY, f"{at}: немає суперниці"
    if e.week is None:
        return None, BAD_ENTRY, f"{at}: тиждень турніру не розібрано"
    day = e.week
    if day > today:                               # кваліфікацію грають і у вихідні перед тижнем турніру
        if (day - today).days > EARLY_QUAL_DAYS:
            return None, FUTURE, ""
        day = today
    if not e.qual and "main" not in e.draw.lower():
        return None, BAD_ENTRY, f"{at}: сітку «{e.draw}» не розпізнано"
    if len(_nm._tokens(e.opponent)) < 2:
        return None, BAD_ENTRY, f"{at}: ім'я суперниці «{e.opponent}» не розділено на ім'я й прізвище"
    if not e.sets and e.status != "walkover":
        return None, BAD_SCORE, f"{at}: {e.result} без сетів"
    try:
        score = winner_score(e)
    except ValueError as err:
        shown = " ".join(e.sets + (["RET"] if e.status == "retired" else []))
        return None, BAD_SCORE, f"{at}: рахунок «{shown}» ({e.result}) не розібрано: {err}"
    w, l = (player, e.opponent) if e.result == "W" else (e.opponent, player)
    return {"date": day.isoformat(), "tournament": e.tournament, "surface": e.surface, "winner": w, "loser": l,
            "score": score, "round": e.rnd, "qual": "1" if e.qual else "", "new": "", "level": ""}, "", ""


def _score_key(score: str) -> tuple[str, str]:
    try:
        return _rs._norm_score(score)
    except ValueError:
        return " ".join(score.split()), "?"


def row_key(row: dict) -> tuple:
    """Той самий матч: дата, пара (слова імен у будь-якому порядку) і рахунок (тай-брейк і RET. як у research-add)."""
    pair = frozenset((name_key(row.get("winner") or ""), name_key(row.get("loser") or "")))
    return (str(row.get("date") or "").strip(), pair, _score_key(str(row.get("score") or "")))


@dataclass
class Result:
    rows: dict[str, list[dict]] = field(default_factory=lambda: {"adult": [], "junior": []})
    lines: list[str] = field(default_factory=list)       # зведення по сторінках
    warnings: list[str] = field(default_factory=list)
    renamed: list[str] = field(default_factory=list)      # суперниці: написання бази з іншим порядком слів
    declared: set[str] = field(default_factory=set)       # гравчині сторінок лише зі скороченим записом у базі (new)


def convert(pages: list[Page], base: _nm.Names, today: datetime.date) -> Result:
    """Сторінки -> рядки для обох файлів без дублів між сторінками + зведення й попередження."""
    res, seen, spelled, notes, squashed = Result(), set(), {}, {}, squashed_index(base)
    for p in pages:
        spelled[name_key(p.name)], notes[id(p)] = resolve_player(p.name, base)
        if spelled[name_key(p.name)] == p.name and abbrev_only(p.name, base):
            res.declared.add(p.name)
    for p in pages:
        player, why, src = spelled[name_key(p.name)], Counter(), f"{p.source}: " if p.source else ""
        for e in p.entries:
            if e.raw and e.raw.lower() != "bye":
                _opponent(e, base, squashed, spelled, res)
            row, reason, warn = entry_row(e, player, today)
            if row and row_key(row) in seen:
                row, reason = None, DUPLICATE
            if row:
                seen.add(row_key(row))
                res.rows["junior" if (e.kind or _kind(e.tournament)) == "junior" else "adult"].append(row)
            why[reason or USABLE] += 1
            res.warnings += [src + warn] if warn else []
        res.warnings += [src + n for n in p.notes]
        why[NOT_ITF] += p.other
        head = f"Сторінка «{p.name}» ({src.rstrip(': ') + ', ' if src else ''}рядок {p.line})"
        res.lines.append(head + (f": {notes[id(p)]}" if notes[id(p)] else ""))
        res.lines.append(f"  матчів: {len(p.entries) + p.other}; " + ", ".join(f"{k} {v}" for k, v in why.items() if v)
                         + (f" ({'; '.join(p.other_names)})" if p.other_names else ""))
    return res


def _opponent(e: Entry, base: _nm.Names, squashed: dict[str, set[str]], spelled: dict[tuple, str],
              res: Result) -> None:
    """e.opponent: розділення склейки (opponent_name), потім написання гравчині іншої сторінки файлу, рішення власника
    name-link (same -> ім'я бази) або бази з іншим порядком слів (swap_spelling). Заміни — у res.renamed, нічиї — у
    res.warnings, по рядку на ім'я."""
    e.opponent, note = opponent_name(e.raw, squashed)
    if name_key(e.opponent) in spelled:                               # суперниця — гравчиня іншої сторінки файлу
        e.opponent = spelled[name_key(e.opponent)]
        return
    if note:
        res.warnings.append(f"рядок {e.line}: {note}")
    linked = _nm.linked(e.opponent, base)
    swap = (linked, "") if linked else swap_spelling(e.opponent, base, keep_known=True)
    if swap:
        how = "рішення name-link" if linked else "у базі"
        out, line = (res.warnings, f"«{e.opponent}»: {swap[1]}") if swap[1] else \
            (res.renamed, f"«{e.opponent}» -> «{swap[0]}» ({how}, матчів: {base.count.get(swap[0], 0)})")
        if line not in out:
            out.append(line)
        e.opponent = swap[0]


# ---------- імена рядків: що прийме research-add, а що чекає рішення власника ----------
@dataclass
class Verdict:
    """Ім'я рядка після перевірки research_names (як у research-add)."""
    name: str                                     # ім'я для рядка
    new: bool = False                             # позначити в колонці new
    fresh: bool = False                           # нове для бази
    ask: list[tuple[str, str, int]] = field(default_factory=list)   # кандидати без рішення: (ім'я бази, вид, матчів)
    bad: str = ""                                 # чому research-add не прийме


ASK_KIND = {"A": "інша транслітерація", "B": "інша транслітерація, 1 літера", "L": "довше чи коротше повне ім'я",
            "S": "у базі лише скорочений запис"}


def judge(name: str, base: _nm.Names, declared: set[str]) -> Verdict:
    """Ім'я дорослого рядка. declared — гравчині сторінок лише зі скороченим записом у базі (повне ім'я з new).
    Схожість, яку зняло рішення власника (name_links): same -> ім'я бази, other -> як на сторінці з позначкою new
    (research-add і без name_links.csv не сплутає її зі схожим записом)."""
    if name in declared:
        return Verdict(name, new=True, fresh=True)
    try:
        got, is_new = _nm.resolve(name, base)
    except ValueError as e:
        ask = ask_candidates(name, base)
        return Verdict(name, ask=ask) if ask else Verdict(name, bad=f"research-add не прийме «{name}»: {e}")
    try:
        plain = _nm.resolve(name, base, links=False)[0]
    except ValueError:
        plain = None
    if plain != got:
        full = not _nm.parse(name, dotted_lead=True)[1]
        return Verdict(name if is_new else got, new=is_new and full, fresh=is_new)
    return Verdict(name, fresh=is_new)


def ask_candidates(name: str, base: _nm.Names) -> list[tuple[str, str, int]]:
    """Нове ім'я, схоже на запис бази, про який власник ще не вирішив: інша транслітерація (util.translit_candidates;
    тоді й решта схожих записів) або один схожий запис — довше чи коротше повне ім'я ('L'), «Прізвище І.» ('S').
    -> [(ім'я бази, 'A'|'B'|'L'|'S', матчів)], спершу транслітерації; [] — питати нема про що (кілька схожих записів
    без транслітерації — помилка імені, як раніше)."""
    try:
        found, sim = _nm.similar(name, base)
    except ValueError:
        return []
    if found:
        return []
    _target, left = _nm.decide(name, sim, _nm.links_of(base))
    if not left.translit and len(left.near) != 1:
        return []
    got = list(left.translit) + [(n, "S" if base.parsed[n][1] else "L") for n in sorted(left.near)]
    return sorted(((n, t, base.count.get(n, 0)) for n, t in got), key=lambda x: (x[1], -x[2], x[0]))


@dataclass
class Checked:
    """Нові рядки після перевірки імен."""
    rows: dict[str, list[dict]] = field(default_factory=lambda: {"adult": [], "junior": []})   # до запису
    fresh: set[str] = field(default_factory=set)                   # нові для бази імена
    bad: list[tuple[str, dict, str]] = field(default_factory=list)  # (kind, рядок, причина): research-add не прийме
    asks: dict[str, list[tuple[str, str, int]]] = field(default_factory=dict)   # ім'я -> кандидати
    held: dict[str, list[tuple[str, dict]]] = field(default_factory=dict)       # ім'я -> рядки до рішення


def check_names(new: dict[str, list[dict]], base: _nm.Names, declared: set[str], known: set[str]) -> Checked:
    """new — рядки, яких ще немає у файлах. Дорослі — judge; юніорські — research._resolve_junior, і гравчиня, чиї
    дорослі рядки пишуться в цьому запуску або вже є в research_add.csv (known — згорнуті імена звідти), вважається
    з бази: research-add --junior іде після research-add дорослих (forecast) і побачить її в data/*.csv.
    Рядки з іменем, про яке власник ще не вирішив (ask_candidates), чекають рішення: повторний запуск їх допише."""
    out, cache = Checked(), {}
    for r in new["adult"]:
        vs = {}
        for col in ("winner", "loser"):
            if r[col] not in cache:
                cache[r[col]] = judge(r[col], base, declared)
            vs[col] = cache[r[col]]
        _place_adult(out, r, vs)
    coming = known | {_nm.fold(r[c]) for r in out.rows["adult"] for c in ("winner", "loser")}
    for r in new["junior"]:
        _place_junior(out, r, base, coming)
    return out


def _place_adult(out: Checked, r: dict, vs: dict[str, Verdict]) -> None:
    bad = next((v.bad for v in vs.values() if v.bad), "")
    asks = [v for v in vs.values() if v.ask]
    if bad:
        out.bad.append(("adult", r, bad))
    elif asks:
        for v in asks:
            out.asks[v.name] = v.ask
            out.held.setdefault(v.name, []).append(("adult", r))
    elif _nm.fold(vs["winner"].name) == _nm.fold(vs["loser"].name):
        out.bad.append(("adult", r, "переможниця і суперниця — та сама гравчиня (рішення name-link?)"))
    else:
        sides = [c for c in ("winner", "loser") if vs[c].new]
        row = dict(r, winner=vs["winner"].name, loser=vs["loser"].name,
                   new="both" if len(sides) == 2 else sides[0] if sides else r.get("new", ""))
        out.rows["adult"].append(row)
        out.fresh |= {v.name for v in vs.values() if v.fresh}


def _place_junior(out: Checked, r: dict, base: _nm.Names, coming: set[str]) -> None:
    known = []
    for col in ("winner", "loser"):
        try:
            known.append(_rs._resolve_junior(r[col], base, coming)[1] or _nm.fold(r[col]) in coming)
        except ValueError as e:
            out.bad.append(("junior", r, f"research-add не прийме «{r[col]}»: {e}"))
            return
    if any(known):
        out.rows["junior"].append(r)
        return
    for col in ("winner", "loser"):                   # гравчиня сторінки може чекати рішення про ім'я
        ask = out.asks.get(r[col]) or ask_candidates(r[col], base)
        if ask:
            out.asks[r[col]] = ask
            out.held.setdefault(r[col], []).append(("junior", r))
            return
    out.bad.append(("junior", r, "жодної гравчині з бази — research-add --junior відкине рядок"))


def ask_lines(chk: Checked, base: _nm.Names | None = None) -> list[str]:
    """Розділ «Перевір, чи це та сама гравчиня»: рядок на ім'я з кандидатами й готовими командами name-link.
    Кандидат виду S (у базі лише скорочений запис), якого build з цим ім'ям не зливає (research_names.build_merges;
    без base — вважається, що не зливає), — без команди same: short_ask."""
    out = []
    for name in sorted(chk.asks):
        cands, n_rows = chk.asks[name], len(chk.held.get(name, ()))
        first, kind = cands[0][0], cands[0][1]
        if kind == "S" and (base is None or not _nm.build_merges(first, name, base)):
            out.append(short_ask(name, n_rows, cands[0], base))
            continue
        alts = "; ".join(f"«{n}» ({k} м., {ASK_KIND.get(t, t)})" for n, t, k in cands[:3])
        out.append(f"«{name}» (рядків: {n_rows}) — схоже на {alts}. Та сама: {_me()} name-link \"{name}\" \"{first}\"; "
                   f"інша: {_me()} name-link \"{name}\" \"{first}\" --other")
    return out


def short_ask(name: str, n_rows: int, cand: tuple[str, str, int], base: _nm.Names | None) -> str:
    """Питання про ім'я, під яким у базі лише скорочений запис ('Fani Roussou' / 'Roussou F.'), що його build не
    зіллє: same на скорочення змішало б історію різних гравчинь, тож пропонується лише оголосити її новою (--other;
    рядки підуть з позначкою new). Пояснення — хто ще підходить скороченню (якщо є base) або що запис не підходить."""
    short, _kind, n = cand
    rivals = _nm.abbrev_rivals(short, name, base) if base is not None else []
    why = (f"йому підходить і {_nm.listing(base, rivals)}" if rivals and base is not None
           else "build не зливає його з цим повним ім'ям (за правилом build запис до нього не підходить)"
           if base is not None else "build може не злити його з цим повним ім'ям")
    return (f"«{name}» (рядків: {n_rows}) — у базі лише скорочений запис «{short}» ({n} м.), але {why}. Не зв'язуй їх "
            f"як ту саму: name-link на скорочення змішав би історію різних гравчинь. Якщо це вона — оголоси її новою: "
            f"{_me()} name-link \"{name}\" \"{short}\" --other (рядки підуть з позначкою new); скорочений запис "
            "build склеїть з нею, лише якщо він однозначний")


# ---------- запис ----------
def _target(kind: str) -> str:
    return _rs.ADD_JUNIOR_TEMPLATE if kind == "junior" else _rs.ADD_TEMPLATE


def _template_cols(kind: str) -> list[str]:
    return _rs.ADD_COLS + (_rs.JUNIOR_OPTIONAL if kind == "junior" else _rs.ADD_OPTIONAL)


def _read_target(path: str) -> tuple[str, bool, str, list[str], list[dict]]:
    """Файл research_add*.csv -> (текст без BOM, чи був BOM, роздільник, шапка в нижньому регістрі, рядки).
    Роздільник — як у research._read_add_file: ';', якщо в шапці є ';' і немає ','."""
    try:
        with open(path, "rb") as f:
            raw = f.read()
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        sys.exit(f"{os.path.basename(path)}: не UTF-8. Збережи як «CSV UTF-8».")
    except OSError as e:
        sys.exit(f"Не вдалося прочитати {os.path.basename(path)}: {e}")
    first = text.splitlines()[0] if text.strip() else ""
    delim = ";" if ";" in first and "," not in first else ","
    try:
        rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=delim)) if first else []
    except csv.Error as e:
        sys.exit(f"{os.path.basename(path)}: не CSV ({e}); нічого не записано")
    header = [h.strip().lower() for h in rows[0]] if rows else []
    return text, raw.startswith(codecs.BOM_UTF8), delim, header, [dict(zip(header, r)) for r in rows[1:]]


def pending(kind: str, rows: list[dict]) -> tuple[list[dict], int]:
    """Рядки, яких ще немає у файлі -> (нові, скільки вже є). Уже є: та сама дата, пара й рахунок (row_key) або
    той самий рахунок, дата в межах DUP_DAYS і ті самі переможниця й програвша з точністю до скорочення
    «Прізвище І.» (власник вписує руками і так: 'Marron Baruqui M.' = 'Montserrat Marron Baruqui')."""
    path = _target(kind)
    if not os.path.exists(path):
        return rows, 0
    old_rows = _read_target(path)[4]
    exact = {row_key(r) for r in old_rows}
    by_score: dict[tuple, list[dict]] = {}
    for r in old_rows:
        by_score.setdefault(_score_key(str(r.get("score") or "")), []).append(r)
    new = [r for r in rows if row_key(r) not in exact
           and not any(_same_match(r, o) for o in by_score.get(_score_key(r["score"]), ()))]
    return new, len(rows) - len(new)


def _same_match(new: dict, old: dict) -> bool:
    """Рядок конвертера і рядок файлу з тим самим рахунком — той самий матч: дати не далі DUP_DAYS, переможниця й
    програвша ті самі (same_name)."""
    try:
        d1 = datetime.date.fromisoformat(str(new.get("date") or "").strip())
        d2 = datetime.date.fromisoformat(str(old.get("date") or "").strip())
    except ValueError:
        return False
    return (abs((d1 - d2).days) <= DUP_DAYS and same_name(new.get("winner") or "", old.get("winner") or "")
            and same_name(new.get("loser") or "", old.get("loser") or ""))


def same_name(a: str, b: str) -> bool:
    """Те саме ім'я: ті самі слова (name_key) або одне — «Прізвище І.» / «І. Прізвище» від іншого, повного (правило
    повного імені з research_names._for_short: ім'я на той ініціал, прізвище — останні слова або серед них)."""
    if not a.strip() or not b.strip():
        return False
    return name_key(a) == name_key(b) or _short_of(a, b) or _short_of(b, a)


def _short_of(short: str, full: str) -> bool:
    return _nm.short_of(short, full)


def append_rows(kind: str, rows: list[dict]) -> str:
    """Дописує рядки в research_add.csv / research_add_junior.csv: немає файлу — шаблон research.ensure_*template;
    наявний текст власника переписується байт у байт (BOM, роздільник, кінці рядків, порядок колонок — як були),
    нові рядки — у кінець, у колонки його шапки. Атомарно (util.atomic_write). -> шлях."""
    path = _target(kind)
    (_rs.ensure_junior_template if kind == "junior" else _rs.ensure_template)()
    text, bom, delim, header, _old = _read_target(path)
    nl = "\n" if "\n" in text and "\r\n" not in text else "\r\n"
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=delim, lineterminator=nl)
    if not header:                                   # порожній файл без шапки
        text, header = "", _template_cols(kind)
        w.writerow(header)
    missing = [c for c in _rs.ADD_COLS if c not in header]
    if missing:
        sys.exit(f"{os.path.basename(path)}: у шапці бракує колонок {', '.join(missing)}; нічого не записано")
    if text and not text.endswith(("\n", "\r")):
        text += nl
    w.writerows(["week" if h == "date_precision" else r.get(h, "") for h in header] for r in rows)
    try:
        with atomic_write(path, "w", newline="", encoding="utf-8-sig" if bom else "utf-8") as f:
            f.write(text + buf.getvalue())
    except OSError as e:
        sys.exit(f"Не вдалося записати {os.path.basename(path)} (відкритий в Excel?): {e}")
    return path


def _csv_line(row: dict, cols: list[str]) -> str:
    buf = io.StringIO()
    csv.writer(buf, lineterminator="").writerow([row.get(c, "") for c in cols])
    return buf.getvalue()


def _order(row: dict) -> tuple:
    return row["date"], ROUND_ORDER.get(row["round"], 0)


def input_paths(a: argparse.Namespace) -> list[str]:
    """a.files (список) або a.file (рядок чи список): файли й папки; з папки — усі *.txt за абеткою."""
    given = getattr(a, "files", None) or getattr(a, "file", None)
    items = [given] if isinstance(given, str) else list(given or [])
    out: list[str] = []
    for path in items:
        if os.path.isdir(path):
            found = sorted(glob.glob(os.path.join(path, "*.txt")), key=lambda x: os.path.basename(x).lower())
            if not found:
                sys.exit(f"{path}: у папці немає файлів *.txt")
            out += found
        else:
            out.append(path)
    if not out:
        sys.exit("Вкажи файл або папку з текстом сторінок ITF")
    return out


def read_pages(paths: list[str]) -> list[Page]:
    """Сторінки з усіх файлів; файл без шапки — пропуск із повідомленням (один такий файл — зупинка)."""
    pages: list[Page] = []
    many = len(paths) > 1
    for path in paths:
        got = [parse_page(p, body) for p, body in split_pages(read_lines(path))]
        if not got and not many:
            sys.exit(f"{os.path.basename(path)}: немає шапки «<Ім'я> Women's Singles Overview» — це не текст "
                     "сторінки гравчині з сайту ITF?")
        if not got:
            print(f"⚠ {os.path.basename(path)}: немає шапки «<Ім'я> Women's Singles Overview» — пропускаю")
        for p in got:
            p.source = os.path.basename(path) if many else ""
        pages += got
    if not pages:
        sys.exit("У жодному файлі немає шапки «<Ім'я> Women's Singles Overview»: нічого не розібрано")
    return pages


def _file_names() -> set[str]:
    """Згорнуті імена з рядків, уже наявних у research_add.csv (їх research-add внесе в базу раніше за юніорські)."""
    path = _target("adult")
    if not os.path.exists(path):
        return set()
    return {_nm.fold(str(r.get(c) or "")) for r in _read_target(path)[4] for c in ("winner", "loser")} - {""}


def _print_problems(chk: Checked, base: _nm.Names | None = None) -> None:
    if chk.bad:
        print("\nНЕ записано — research-add зупинився б на цих рядках (і forecast разом з ним). Виправ ім'я (як у базі "
              "або повне ім'я з позначкою new) і впиши рядок руками:")
        for kind, r, why in chk.bad:
            print(f"  {os.path.basename(_target(kind))}: {_csv_line(r, _template_cols(kind))}\n      {why}")
    if chk.asks:
        print("\nПеревір, чи це та сама гравчиня (рядки з цими іменами не записано до рішення; після name-link запусти "
              "research-itf ще раз — допише їх без повторів):\n  " + "\n  ".join(ask_lines(chk, base)))


def _write(chk: Checked, have: dict[str, int], dry: bool) -> int:
    written = 0
    for kind, rows in chk.rows.items():
        if not rows and not have[kind]:
            continue
        name = os.path.basename(_target(kind))
        print(f"\n{name}: нових рядків {len(rows)}" + (f", уже у файлі {have[kind]}" if have[kind] else ""))
        print("\n".join("  " + _csv_line(r, _template_cols(kind)) for r in rows))
        if rows and not dry:
            append_rows(kind, rows)
            written += len(rows)
    return written


def research_itf_cmd(a: argparse.Namespace) -> int:
    """Текст сторінок гравчинь ITF (файли й папки) -> рядки research_add.csv і research_add_junior.csv (a.dry — лише
    друк). -> скільки рядків записано."""
    pages = read_pages(input_paths(a))
    base = load_base()
    res = convert(pages, base, datetime.date.today())
    print("\n".join(res.lines))
    if res.renamed:
        print("\nСуперниці в написанні бази (інший порядок слів, дефіс, регістр чи рішення name-link):\n  "
              + "\n  ".join(res.renamed))
    new = {kind: pending(kind, sorted(res.rows[kind], key=_order)) for kind in ("adult", "junior")}
    chk = check_names({kind: rows for kind, (rows, _have) in new.items()}, base, res.declared, _file_names())
    fresh = ["Нові для бази імена (research-add прийме як нових; перевір, чи не описка): "
             + ", ".join(sorted(chk.fresh))] if chk.fresh else []
    if res.warnings + fresh:
        print("\nПопередження:\n  " + "\n  ".join(res.warnings + fresh))
    _print_problems(chk, base)
    written = _write(chk, {kind: have for kind, (_rows, have) in new.items()}, a.dry)
    held = len({id(r) for rows in chk.held.values() for _k, r in rows})
    if chk.bad or held:
        print(f"\nНе записано: {len(chk.bad)} рядків (research-add не прийме ім'я), чекають рішення про ім'я — "
              f"{held} рядків ({len(chk.asks)} імен).")
    if a.dry:
        print("\n--dry: нічого не записано.")
    elif written:
        print(f"\nЗаписано рядків: {written}. Далі: {_me()} forecast (або {_me()} research-add "
              f"{os.path.basename(_target('adult'))})")
    else:
        print("\nНових рядків немає: нічого не записано.")
    return written

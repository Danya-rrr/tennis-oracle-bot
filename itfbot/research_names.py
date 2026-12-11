"""Строге зіставлення імен для ручного введення матчів (research-add).

Правило: або однозначно та сама гравчиня, або помилка, або справді нова. «Найімовірнішу з тезок» тут не вибирають,
а схожий запис без явної позначки нової гравчині не дає завести другу. Нечіткого util.same_player тут немає.
Схожий запис — і інша транслітерація того самого повного імені (util.translit_candidates: 'Daria'/'Darya'); рішення
власника з name_links.csv (name-link) знімає схожість: same — ім'я бази, other — нова гравчиня (11.12.2026).
Зіпсований name_links.csv не зупиняє ручне введення: рішень тоді немає, попередження одне (data.owner_links).
Скорочений запис бази й повне ім'я — одне правило з build (build_merges): data.abbrev_fits_name і жодної іншої повної
тезки (data._abbrev_others)."""
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from . import name_links as _nl
from .data import _abbrev_others, _full_index, _index_full, abbrev_fits_name, owner_links
from .util import _LATIN, _ascii, translit_candidates, translit_index

_INITIAL = re.compile(r"[^\W\d_]\.?")
NEW_HINT = "Якщо це справді інша гравчиня, впиши її повне ім'я і познач у колонці new"


def fold(name: str) -> str:
    """Написання без регістру, діакритики й розділових знаків: 'Świątek, I.' -> 'swiatek i'."""
    s = _ascii(re.sub(r"['’`]", "", name)).lower().translate(_LATIN)
    return " ".join(re.sub(r"[^\w]+|_", " ", s).split())


def _tokens(name: str) -> list[str]:
    """Слова імені; крапка й кома теж розділяють: 'Ivanova,M.' -> ['Ivanova', 'M.']."""
    s = re.sub(r"\.-?(?=\w)", ". ", name)
    return [t for t in re.split(r"[\s,]+", s) if t]


def _split(name: str, dotted_lead: bool = False) -> tuple[list[str], list[str]]:
    """(слова без ініціалів, ініціали) у написанні файлу. Ініціали в кінці ('Ivanova M.') або, якщо в кінці їх немає,
    на початку ('M. Ivanova'). dotted_lead: на початку лише з крапкою (запис бази 'A Reum Kim' — повне ім'я)."""
    words, ini = _tokens(name), []
    while len(words) > 1 and _INITIAL.fullmatch(words[-1]):
        ini.insert(0, words.pop())
    if not ini:
        while len(words) > 1 and _INITIAL.fullmatch(words[0]) and (words[0].endswith(".") or not dotted_lead):
            ini.append(words.pop(0))
    return words, ini


def parse(name: str, dotted_lead: bool = False) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(згорнуті слова, згорнуті ініціали); ('swiatek',), ('i',) для будь-якого з 'Świątek I.', 'I. Swiatek'."""
    words, ini = _split(name, dotted_lead)
    return tuple(fold(" ".join(words)).split()), tuple(fold(i) for i in ini)


def tidy(name: str) -> str:
    """Нове ім'я в тому вигляді, в якому воно піде в базу: скорочене — завжди 'Прізвище І.'."""
    words, ini = _split(name)
    if not ini:
        return name
    return " ".join(words + [i[0].upper() + "." for i in ini])


@dataclass
class Names:
    """Імена бази з індексами за словами."""
    count: dict[str, int]                                        # ім'я -> матчів
    parsed: dict[str, tuple[tuple[str, ...], tuple[str, ...]]]
    folded: dict[str, set[str]]                                  # згорнуте написання -> імена
    bag: dict[tuple, set[str]]                                   # ті самі слова в будь-якому порядку -> імена
    word: dict[str, set[str]]                                    # слово (не ініціал) -> імена
    links: _nl.Links | None = None                               # рішення власника; None — прочитати name_links.csv
    tidx: dict | None = None                                     # util.translit_index; будується при першій потребі
    fidx: dict | None = None                                     # data._full_index; будується при першій потребі


def index(count: dict[str, int], links: _nl.Links | None = None) -> Names:
    """links=None — рішення власника читаються з name_links.csv при першій потребі."""
    out = Names({}, {}, defaultdict(set), defaultdict(set), defaultdict(set), links)
    for name, n in count.items():
        add(out, name, n)
    return out


def links_of(base: Names) -> _nl.Links:
    """Рішення власника; зіпсований name_links.csv — порожні рішення й одне попередження (data.owner_links)."""
    if base.links is None:
        base.links = owner_links()
    return base.links


def _tindex(base: Names) -> dict:
    if base.tidx is None:
        base.tidx = translit_index(base.count)
    return base.tidx


def add(base: Names, name: str, matches: int = 0) -> None:
    base.count[name] = matches
    base.parsed[name] = parse(name, dotted_lead=True)
    base.folded[fold(name)].add(name)
    base.bag[tuple(sorted(fold(name).split()))].add(name)
    for w in base.parsed[name][0]:
        base.word[w].add(name)
    if base.tidx is not None:
        for k, v in translit_index([name]).items():
            base.tidx[k] |= v
    if base.fidx is not None:
        _index_full(base.fidx, name)


def listing(base: Names, names: Iterable[str]) -> str:
    return "; ".join(f"{n} (матчів: {base.count.get(n, 0)})" for n in sorted(names)[:8])


def _sharing(base: Names, words: tuple[str, ...]) -> set[str]:
    return set().union(*(base.word.get(w, set()) for w in words))


def _for_short(base: Names, sur: tuple[str, ...], ini: tuple[str, ...]) -> tuple[set[str], set[str]]:
    """«Прізвище І.» -> (кому відповідає, лише схожі записи)."""
    full, short, near = [], set(), set()
    for name in _sharing(base, sur):
        words, own = base.parsed[name]
        if own:                                                  # у базі теж скорочений запис
            if own[0] != ini[0]:
                continue
            if words == sur and (len(own) < 2 or len(ini) < 2 or own[1] == ini[1]):
                short.add(name)
            elif set(sur) <= set(words) or set(words) <= set(sur):
                near.add(name)
        elif len(words) > 1 and words[0][0] == ini[0]:
            if len(words) > len(sur) and (words[-len(sur):] == sur or len(sur) > 1 and set(sur) <= set(words[1:])):
                full.append(name)
            elif set(sur) <= set(words[1:]) or set(words[1:]) <= set(sur):
                near.add(name)
    if len(ini) > 1:                                             # другий ініціал вибирає з тезок, як у core
        full = [n for n in full if len(base.parsed[n][0]) > 2 and base.parsed[n][0][1][0] == ini[1]] or full
    return short | set(full), near


def short_of(short: str, full: str) -> bool:
    """«Прізвище І.» / «І. Прізвище» short — скорочення повного full за правилом _for_short: ініціал — перша літера
    імені, прізвище — останні слова повного або серед них ('Mota Freire G.' і 'Giovanna Mota Rocha Freire')."""
    sur, ini = parse(short)
    words, own = parse(full)
    if not ini or own or not sur or len(words) <= len(sur) or words[0][:1] != ini[0][:1]:
        return False
    return words[-len(sur):] == sur or len(sur) > 1 and set(sur) <= set(words[1:])


def spellings(full: str, base: Names) -> set[str]:
    """Написання самої full у базі: вона, те саме без регістру й діакритики, ті самі слова в іншому порядку."""
    return ({full} | base.folded.get(fold(full), set())
            | base.bag.get(tuple(sorted(fold(full).split())), set()))


def abbrev_rivals(short: str, full: str, base: Names) -> list[str]:
    """Повні імена бази, крім написань full, яким теж підходить скорочений short (правило build data._abbrev_others:
    прізвище + ініціал першою літерою будь-якого іншого слова). Не порожньо — скорочений запис може бути сумішшю
    різних гравчинь, і build його ні з ким не зливає. short без крапки ('Ivanova M') — як 'Ivanova M.'."""
    if base.fidx is None:
        base.fidx = _full_index(base.count)
    return sorted(_abbrev_others(tidy(short), spellings(full, base), base.fidx))


def build_merges(short: str, full: str, base: Names) -> bool:
    """Чи зіллє build скорочений запис бази short з повним full (data._rename_abbrev, коли full з'явиться в базі з
    більшою кількістю матчів; статистику _NameStats.safe тут не видно): short підходить до full (data.abbrev_fits_name)
    і жодному іншому повному імені бази (abbrev_rivals). Одне правило для research-itf (itf_page.abbrev_only), відсіву
    дублів (research._aliases) і юніорських рядків (research._resolve_junior)."""
    return bool(parse(short, dotted_lead=True)[1]) and abbrev_fits_name(short, full) \
        and not abbrev_rivals(short, full, base)


def _near_full(base: Names, name: str, sur: tuple[str, ...]) -> set[str]:
    """Записи, під якими нова гравчиня з повним іменем уже може бути в базі."""
    out = set(base.bag.get(tuple(sorted(fold(name).split())), set()))
    for other in _sharing(base, sur):
        words, own = base.parsed[other]
        if own:                                                  # 'Ivanova M.' проти 'Maria Ivanova' / 'Ivanova Maria'
            k = len(words)
            if (k < len(sur) and set(words) <= set(sur[1:]) and sur[0][0] == own[0]
                    or sur[:k] == words and len(sur) > k and sur[k][0] == own[0]):
                out.add(other)
        elif len(words) > 1 and (set(sur) <= set(words) or set(words) <= set(sur)
                                 or (words[0], words[-1]) == (sur[0], sur[-1])):
            out.add(other)
    return out


def _shape(name: str) -> None:
    if "/" in name:
        raise ValueError(f"«{name}»: схоже на пару (парні матчі не вносяться)")
    if len(_tokens(name)) < 2:
        raise ValueError(f"«{name}»: потрібні ім'я та прізвище або «Прізвище І.»")


def linked(name: str, base: Names) -> str | None:
    """Ім'я бази, яким власник підтвердив name (name-link, рішення same), якщо воно є в базі; інакше None.
    Скорочене name, якому підходить ще хтось із повних імен бази, — None, як у build (linked_why)."""
    return linked_why(name, base)[0]


def linked_why(name: str, base: Names) -> tuple[str | None, str]:
    """-> (ім'я бази за рішенням same або None, чому рішення не застосовано; '' — рішення немає чи воно діє)."""
    target = _nl.same_as(name, links_of(base))
    if not target:
        return None, ""
    if target not in base.count:
        same = base.folded.get(fold(target), set())
        if len(same) != 1:
            return None, ""
        target = next(iter(same))
    why = link_refusal(name, target, base)
    return (None, why) if why else (target, "")


def link_refusal(name: str, target: str, base: Names) -> str:
    """Рішення same для скороченого name ('Ivanova M.' -> 'Maria Ivanova') не діє, якщо скороченню підходить ще хтось
    із повних імен бази (abbrev_rivals; так само його не застосовує build, data._abbrev_others): -> пояснення або ''."""
    if not parse(name, dotted_lead=True)[1] or parse(target, dotted_lead=True)[1]:
        return ""
    others = abbrev_rivals(name, target, base)
    if not others:
        return ""
    return (f"рішення name-link «{name}» -> «{target}» не застосовано: скороченню підходить і {listing(base, others)}, "
            "тож запис може змішати різних гравчинь (build його теж не склеює); напиши повне ім'я")


@dataclass
class Similar:
    """Схожі записи бази для нового імені: near — інший порядок слів, довше чи коротше повне ім'я, «Прізвище І.»;
    translit — інша транслітерація [(ім'я, 'A'|'B')] (util.translit_match)."""
    near: set[str]
    translit: list[tuple[str, str]]

    def names(self) -> list[str]:
        return sorted(self.near | {n for n, _t in self.translit})


def similar(name: str, base: Names, translit: bool = True) -> tuple[set[str], Similar]:
    """Ім'я з ручного файлу -> (знайдені в базі, схожі записи). Без рішень власника. Неоднозначність не перевіряється.
    ValueError — ім'я, яке не можна завести новим (кома, нерозпізнане скорочення, немає прізвища)."""
    _shape(name)
    sur, ini = parse(name)
    if not sur:
        raise ValueError(f"«{name}»: немає прізвища")
    if name in base.count and not parse(name, dotted_lead=True)[1]:
        return {name}, Similar(set(), [])
    if ini:
        found, near = _for_short(base, sur, ini)
        return found, Similar(near, [])
    found = set(base.folded.get(fold(name), ()))
    if found:
        return found, Similar(set(), [])
    if "," in name:
        raise ValueError(f"«{name}»: нове повне ім'я пиши без коми, спершу ім'я, потім прізвище")
    if re.search(r"\s[^\W\d_]{2,3}\.$", name):
        raise ValueError(f"«{name}»: скорочення не розпізнано, напиши повне ім'я")
    near = _near_full(base, name, sur)
    trans = [(n, t) for n, t in translit_candidates(name, _tindex(base)) if n not in near] if translit else []
    return found, Similar(near, trans)


def decide(name: str, sim: Similar, links: _nl.Links) -> tuple[str | None, Similar]:
    """Рішення власника про схожі записи -> (ім'я бази з рішенням same або None, схожі без рішення)."""
    same = [n for n in sim.names() if _nl.decided(name, n, links) == _nl.SAME]
    if len(same) == 1:
        return same[0], Similar(set(), [])
    left = Similar({n for n in sim.near if not _nl.decided(name, n, links)},
                   [(n, t) for n, t in sim.translit if not _nl.decided(name, n, links)])
    if same:                                                     # same з кількома записами — власник уточнить
        left.near |= set(same)
    return None, left


def similar_text(name: str, base: Names, sim: Similar) -> str:
    """Текст помилки «схожий запис» з готовими командами name-link."""
    names = sim.names()
    tr = " (інша транслітерація)" if sim.translit else ""
    return (f"«{name}»: у базі вже є схожий запис{tr} {listing(base, names)}. Якщо це та сама гравчиня, напиши так, "
            f"як у базі, або name-link \"{name}\" \"{names[0]}\"; інша — name-link \"{name}\" \"{names[0]}\" --other. "
            f"{NEW_HINT}")


def resolve(name: str, base: Names, links: bool = True, translit: bool = True) -> tuple[str, bool]:
    """Ім'я з ручного файлу -> (ім'я для бази, чи нова гравчиня). Неоднозначне або лише схоже — ValueError.
    links — рішення власника (name_links.csv): same -> ім'я бази, other -> схожий запис не заважає. Рішення same для
    скороченого імені, якому підходить ще хтось із повних імен бази, не діє (link_refusal): пояснення — в помилці.
    translit — інша транслітерація того самого повного імені теж схожий запис."""
    target, why = linked_why(name, base) if links else (None, "")
    if target:
        return target, False
    try:
        return _resolve_plain(name, base, links, translit)
    except ValueError as e:
        if why:
            raise ValueError(f"{e} ({why})") from None
        raise


def _resolve_plain(name: str, base: Names, links: bool, translit: bool) -> tuple[str, bool]:
    found, sim = similar(name, base, translit)
    if len(found) > 1:
        raise ValueError(f"«{name}»: неоднозначно, у базі {listing(base, found)}. Напиши повне ім'я, як у базі; "
                         f"{NEW_HINT[0].lower()}{NEW_HINT[1:]}")
    if found:
        return next(iter(found)), False
    if links and sim.names():
        target, sim = decide(name, sim, links_of(base))
        why = link_refusal(name, target, base) if target else ""
        if target and not why:
            return target, False
        if why:
            raise ValueError(f"«{name}»: {why}")
    if sim.names():
        raise ValueError(similar_text(name, base, sim))
    return tidy(name), True


def resolve_declared(name: str, base: Names) -> str:
    """Ім'я, позначене в колонці new: схожі записи не заважають. Лише повне ім'я; якщо воно вже є в базі (зокрема
    після попереднього запуску того самого файлу), повертається наявне написання."""
    _shape(name)
    if parse(name, dotted_lead=True)[1] or "," in name:
        raise ValueError(f"«{name}»: для нової гравчині з колонки new потрібне повне ім'я (ім'я і прізвище, без коми)")
    if name in base.count:
        return name
    same = base.folded.get(fold(name), set())
    if len(same) > 1:
        raise ValueError(f"«{name}»: у базі кілька таких написань: {listing(base, same)}")
    return next(iter(same)) if same else name


def merge_new(names: list[tuple[int, str, bool]]) -> tuple[dict[str, str], list[str]]:
    """Два написання нової гравчині в одному файлі. names = [(рядок, нове ім'я, чи позначене в new)].
    Різниця лише в регістрі, діакритиці, комі чи крапці — склеюється з першим написанням; інакше (переставлені слова,
    повне і скорочене) — помилка. -> ({написання: канонічне}, помилки)."""
    canon: dict[str, str] = {}
    pool, errors = index({}, _nl.Links()), []
    for ln, name, declared in sorted(names, key=lambda x: (not x[2], x[0])):    # позначені new — першими
        same = next((k for k in pool.count if parse(k) == parse(name)), None)
        if same:
            canon[name] = same
            continue
        try:
            if declared:
                swapped = pool.bag.get(tuple(sorted(fold(name).split())), set())
                other, is_new = (next(iter(swapped)), False) if swapped else (name, True)
            else:
                other, is_new = resolve(name, pool, links=False, translit=False)
        except ValueError:
            other, is_new = "", False
        if is_new:
            add(pool, name)
            canon[name] = name
        else:
            errors.append(f"рядок {ln}: «{name}» схоже на інше написання нової гравчині в цьому ж файлі"
                          + (f" («{other}»)" if other else "") + ": залиш одне написання")
    return canon, errors

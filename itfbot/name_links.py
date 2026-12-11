"""Рішення власника про написання імен (name_links.csv, рішення власника 11.12.2026).

Одна тенісистка на сайті ITF, у базі й у конторах пишеться по-різному ('Daria Volkova' / 'Darya Volkova'). Бот лише
знаходить кандидатів (util.translit_candidates) і показує їх; рішення приймає власник командою name-link:
  same  — «X — це та сама гравчиня, що в базі під Y»: розклад, card, research-add беруть Y;
  other — «X — інша гравчиня, ніж Y»: кандидата більше не пропонувати, X можна завести як нову.
Файл: name,base_name,decision,date; лише дописування. Рішення належить парі імен у будь-якому порядку, і пізніший рядок
про ту саму пару важить більше (зокрема записаний у зворотному порядку).
Модуль легкий (лише config і util): його читають research_names і core/match."""
import argparse, codecs, csv, datetime, io, os, sys
from dataclasses import dataclass, field

from . import config as _config
from .util import atomic_write, fold_words, translit_candidates, translit_index

COLS = ["name", "base_name", "decision", "date"]
SAME, OTHER = "same", "other"


def _key(name: str) -> str:
    return " ".join(fold_words(name))


def _path(path: str | None) -> str:
    return path or _config.NAME_LINKS_FILE


@dataclass
class Links:
    """Рішення з файлу: пара ключів -> (номер рядка, name, base_name, рішення); error — чому файл не прочитано
    (load_links_safe), тоді рішень немає."""
    pairs: dict[frozenset, tuple[int, str, str, str]] = field(default_factory=dict)
    error: str = ""
    _same: dict[str, str] | None = field(default=None, repr=False, compare=False)

    def get(self, a: str, b: str) -> tuple[int, str, str, str] | None:
        return self.pairs.get(frozenset((_key(a), _key(b))))

    def same_map(self) -> dict[str, str]:
        """Ключ імені (колонка name) -> ім'я бази за найпізнішим рішенням same; будується раз на Links."""
        if self._same is None:
            last: dict[str, tuple[int, str]] = {}
            for i, n, base, dec in self.pairs.values():
                if dec == SAME and (_key(n) not in last or i > last[_key(n)][0]):
                    last[_key(n)] = (i, base)
            self._same = {k: base for k, (_i, base) in last.items()}
        return self._same


def _read(path: str) -> tuple[str, bool, str]:
    """-> (текст без BOM, чи був BOM, роздільник). Роздільник ';' — якщо в шапці є ';' і немає ',' (Excel з
    польською чи українською локаллю), як у research._read_add_file."""
    with open(path, "rb") as f:
        raw = f.read()
    text = raw.decode("utf-8-sig")
    first = text.splitlines()[0] if text.strip() else ""
    return text, raw.startswith(codecs.BOM_UTF8), ";" if ";" in first and "," not in first else ","


def load_links(path: str | None = None) -> Links:
    """Рішення власника; немає файлу — порожньо. Регістр, діакритика й розділові знаки не розрізняються."""
    p, out = _path(path), Links()
    if not os.path.exists(p):
        return out
    text, _bom, delim = _read(p)
    for i, r in enumerate(csv.DictReader(io.StringIO(text, newline=""), delimiter=delim)):
        name, base, dec = (str(r.get(c) or "").strip() for c in ("name", "base_name", "decision"))
        if name and base and dec in (SAME, OTHER) and _key(name) != _key(base):
            out.pairs[frozenset((_key(name), _key(base)))] = (i, name, base, dec)
    return out


def load_links_safe(path: str | None = None) -> Links:
    """Як load_links, але не падає: файл не прочитано (відкритий, не UTF-8 після Excel, битий CSV) — порожні рішення
    з поясненням у Links.error. Для щоденних команд і build: через цей файл вони не мають зупинятись."""
    try:
        return load_links(path)
    except (OSError, UnicodeDecodeError, csv.Error, ValueError) as e:
        return Links(error=f"{os.path.basename(_path(path))} не прочитано ({type(e).__name__}: {e}); "
                           "рішення name-link не діють — збережи файл як CSV UTF-8")


def same_as(name: str, links: Links | None = None) -> str | None:
    """Ім'я бази, яким власник підтвердив name (рішення same, name — у колонці name), або None. Кілька — найпізніше."""
    lk = links if links is not None else load_links_safe()
    return lk.same_map().get(_key(name))


def decided(name: str, base_name: str, links: Links | None = None) -> str:
    """Рішення про пару в будь-якому порядку: 'same', 'other' або '' (не вирішено)."""
    hit = (links if links is not None else load_links_safe()).get(name, base_name)
    return hit[3] if hit else ""


def is_other(name: str, base_name: str, links: Links | None = None) -> bool:
    """Власник сказав, що name і base_name — різні гравчині (в будь-якому порядку)."""
    return decided(name, base_name, links) == OTHER


def hints(name: str, counts: dict[str, int], cache: dict | None = None,
          links: Links | None = None) -> list[tuple[str, str, int]]:
    """Можливо та сама гравчиня в іншій транслітерації: [(ім'я бази, 'A'|'B', матчів)] без пар, які власник
    відхилив (other), спершу A, далі більше матчів. Порожньо, якщо name уже є в counts (без регістру) або власник
    уже підтвердив його (same). counts — лише жіночі імена бази (ім'я -> матчів; у elo.n є й чоловіки), і не
    defaultdict: звернення до відсутнього ключа додало б його. cache — dict (напр. ctx), де живе індекс: він
    перебудовується, якщо counts — інший об'єкт або змінився його розмір."""
    lk = links if links is not None else load_links_safe()
    if same_as(name, lk):
        return []
    sig = (id(counts), len(counts))
    if cache is not None and cache.get("_translit_sig") == sig:
        idx, low = cache["_translit_idx"], cache["_translit_low"]
    else:
        idx, low = translit_index(counts), {k.lower() for k in counts}
        if cache is not None:
            cache.update(_translit_sig=sig, _translit_idx=idx, _translit_low=low)
    if name.strip().lower() in low:
        return []
    out = [(n, t, counts.get(n, 0)) for n, t in translit_candidates(name.strip(), idx) if not is_other(name, n, lk)]
    return sorted(out, key=lambda x: (x[1], -x[2], x[0]))


def hint_text(name: str, found: list[tuple[str, str, int]]) -> str:
    """Рядок для власника: «X» немає в базі, схоже на «Y» (N матчів) — та сама? name-link …; без кандидатів — ''."""
    if not found:
        return ""
    alts = "; ".join(f"«{n}» ({k} м.{', 1 літера' if t == 'B' else ''})" for n, t, k in found[:3])
    first = found[0][0]
    return (f"«{name}» немає в базі, схоже на {alts}. Та сама? name-link \"{name}\" \"{first}\"; "
            f"інша — name-link \"{name}\" \"{first}\" --other")


def append_link(name: str, base_name: str, decision: str, path: str | None = None) -> str:
    """Єдиний записувач name_links.csv: дописує рядок; текст файлу, BOM, роздільник і кінці рядків — як були
    (atomic_write). Немає файлу — шапка COLS. -> шлях."""
    if decision not in (SAME, OTHER):
        raise ValueError(f"рішення має бути {SAME} або {OTHER}, а не «{decision}»")
    p = _path(path)
    text, bom, delim = _read(p) if os.path.exists(p) else ("", False, ",")
    nl = "\n" if "\n" in text and "\r\n" not in text else "\r\n" if text else "\n"
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=delim, lineterminator=nl)
    if not text.strip():
        text = ""
        w.writerow(COLS)
    elif not text.endswith(("\n", "\r")):
        text += nl
    w.writerow([name.strip(), base_name.strip(), decision, datetime.date.today().isoformat()])
    with atomic_write(p, "w", newline="", encoding="utf-8-sig" if bom else "utf-8") as f:
        f.write(text + buf.getvalue())
    return p


def name_link_cmd(a: argparse.Namespace) -> None:
    """name-link "Ім'я" "Ім'я в базі" [--other]: записати рішення власника. Ім'я бази — жіноче, з model.json."""
    from .model import load_model                                   # важкий імпорт лише для команди
    elo, _tot, pt = load_model()
    low = {k.lower(): k for k in elo.n if pt.get(k) in (None, "W")}
    base = low.get(a.base_name.strip().lower())
    if base is None:
        sys.exit(f"«{a.base_name}» немає серед гравчинь у model.json (точне написання; шукай: find <прізвище>). "
                 "Нічого не записано.")
    if _key(a.name) == _key(base):
        sys.exit(f"«{a.name}» і «{base}» — те саме написання, рішення не потрібне. Нічого не записано.")
    dec = OTHER if a.other else SAME
    own = low.get(a.name.strip().lower())
    if own and dec == SAME:
        print(f"Увага: «{own}» теж є в базі (матчів: {elo.n.get(own, 0)}). build зіллє її історію в «{base}» "
              f"(матчів: {elo.n.get(base, 0)}); передумаєш — name-link \"{a.name}\" \"{base}\" --other.")
    try:
        append_link(a.name, base, dec)
    except OSError as e:
        sys.exit(f"Не вдалося записати {os.path.basename(_path(None))} (відкритий в Excel?): {e}")
    except (UnicodeDecodeError, csv.Error, ValueError) as e:
        sys.exit(f"{os.path.basename(_path(None))} не прочитано ({type(e).__name__}): збережи його як CSV UTF-8")
    what = "та сама гравчиня, що" if dec == SAME else "ІНША гравчиня, ніж"
    print(f"Записано: «{a.name}» — {what} «{base}» (матчів у базі: {elo.n.get(base, 0)}).")

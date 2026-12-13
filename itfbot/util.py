"""Дрібні спільні допоміжні функції (розбір назв і дат, лінійна алгебра, log loss)."""
import contextlib, datetime, functools, itertools, json, math, os, re, sys, unicodedata, uuid
from collections import defaultdict
from collections.abc import Iterable, Iterator
from typing import IO

from . import config as _config
from .config import DAY_UA


class LockTimeout(OSError):
    pass


@contextlib.contextmanager
def file_lock(path, timeout=120.0):
    """Ексклюзивне блокування між процесами (fcntl.flock / msvcrt.locking) на окремому файлі. ОС знімає його, коли процес завершився
    (зокрема аварійно), тож «завислого» блокування після збою не буває. Не дочекались за timeout -> LockTimeout (операцію не виконуємо)."""
    import time as _t
    fh = open(path, "a+b")
    t0 = _t.time()
    try:
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if _t.time() - t0 > timeout:
                    raise LockTimeout(f"блокування {os.path.basename(path)} не звільнилось за {timeout:.0f} с")
                _t.sleep(0.05)
        try:
            yield
        finally:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    finally:
        fh.close()


_JOURNAL_HELD = {}                       # абсолютний шлях журналу -> глибина вкладення в цьому процесі


@contextlib.contextmanager
def journal_lock(path, timeout=None):
    """Блокування журналу (файл path + '.lock') на весь цикл «прочитати -> змінити -> переписати»: два процеси (cron і ручна
    команда) інакше перезаписують зміни один одного. Вкладений вхід у тому ж процесі не блокує (T-003)."""
    key = os.path.abspath(path)
    if _JOURNAL_HELD.get(key):
        _JOURNAL_HELD[key] += 1
        try:
            yield
        finally:
            _JOURNAL_HELD[key] -= 1
        return
    with file_lock(path + ".lock", _config.JOURNAL_LOCK_TIMEOUT_S if timeout is None else timeout):
        _JOURNAL_HELD[key] = 1
        try:
            yield
        finally:
            del _JOURNAL_HELD[key]


def journal_locked(path_name):
    """Декоратор: уся функція під journal_lock(глобальна змінна path_name її модуля). Шлях береться під час виклику, а не імпорту:
    тести й налаштування підміняють його після імпорту."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*a, **k):
            with journal_lock(fn.__globals__[path_name]):
                return fn(*a, **k)
        return wrapper
    return deco


@contextlib.contextmanager
def atomic_write(path: str, mode: str = "w", *, overwrite: bool = True, **kw) -> Iterator[IO]:
    """Запис через тимчасовий файл + os.replace: збій посередині запису не залишає обрізаний файл замість старого."""
    tmp = f"{path}.{uuid.uuid4().hex}.tmp"
    f = open(tmp, mode, **kw)
    try:
        yield f
        f.close()
        if overwrite:
            os.replace(tmp, path)
        else:
            publish_new(tmp, path)
    except BaseException:
        f.close()
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def publish_new(tmp, final):
    """Атомарно публікує готовий тимчасовий файл під новою назвою БЕЗ перезапису: якщо final уже існує — FileExistsError.
    os.replace тут не годиться: він мовчки перезаписав би файл, створений паралельним процесом. POSIX і NTFS: жорстке
    посилання (атомарне, падає при наявній цілі); якщо посилання неможливі — os.rename (на Windows теж не перезаписує)."""
    try:
        os.link(tmp, final)
    except FileExistsError:
        raise
    except (AttributeError, NotImplementedError, PermissionError, OSError) as e:
        if isinstance(e, FileExistsError):
            raise
        if os.name != "nt":
            raise
        os.rename(tmp, final)
        return
    os.remove(tmp)


@contextlib.contextmanager
def atomic_new_csv(path, header, expect_rows):
    """Новий CSV атомарно: запис у <path>.part (розширення не .csv, тож load_matches і K4 його не бачать), fsync, перевірка
    (заголовок і кількість рядків), публікація без перезапису. Під час запису видно або нічого, або повний файл.
    yield -> csv.writer (заголовок уже записано)."""
    import csv as _csv
    tmp = f"{os.path.splitext(path)[0]}.{uuid.uuid4().hex}.csv.part"
    f = open(tmp, "w", newline="", encoding="utf-8")
    try:
        w = _csv.writer(f)
        w.writerow(header)
        yield w
        f.flush()
        os.fsync(f.fileno())
        f.close()
        with open(tmp, newline="", encoding="utf-8") as g:
            rows = list(_csv.reader(g))
        if not rows or rows[0] != [str(h) for h in header] or len(rows) - 1 != expect_rows:
            raise IOError(f"перевірка {os.path.basename(path)} не пройдена: рядків {max(len(rows) - 1, 0)} замість {expect_rows}")
        publish_new(tmp, path)
    except BaseException:
        if not f.closed:
            f.close()
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def load_items(path):
    """JSON-файл зі списком матчів (розклад, результати): зрозуміла помилка замість traceback; нерядкові елементи відкидаються."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        sys.exit(f"Не вдалося прочитати {os.path.basename(path)}: {e}")
    if not isinstance(data, list):
        sys.exit(f"{os.path.basename(path)}: очікується JSON-список матчів, а не {type(data).__name__}")
    return [x for x in data if isinstance(x, dict)]


# ---------- бектести ----------
def _ll(p, y):
    p = min(max(p, 1e-4), 1 - 1e-4)
    return -(y * math.log(p) + (1 - y) * math.log(1 - p))


def _solve(A, y):
    n = len(A)
    M = [A[i][:] + [y[i]] for i in range(n)]
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(M[r][c]))
        if abs(M[piv][c]) < 1e-12:
            return None
        M[c], M[piv] = M[piv], M[c]
        for r in range(n):
            if r != c:
                f = M[r][c] / M[c][c]
                if f:
                    for k in range(c, n + 1):
                        M[r][k] -= f * M[c][k]
    return [M[i][n] / M[i][i] for i in range(n)]


# ---------- формат живих відповідей сервісів ----------
def format_warning(items, need: tuple[str, ...], what: str, share: float = 0.5, get=None) -> str | None:
    """Чи на місці поля, на які спирається код (Apify, Cito, OddsPapi): формат відповіді міг змінитися, а розбір тоді мовчки
    відкидає записи. Поле «зникло», якщо його немає (get(x, k) is None; за замовч. — ключа немає) щонайменше в share записів;
    так само, якщо стільки записів не є об'єктами. -> текст попередження (рос., іде й у Telegram) або None. Порожній список не
    перевіряється: «нічого немає» — не ознака зміни формату."""
    items = list(items or [])
    if not items:
        return None
    rows = [x for x in items if isinstance(x, dict)]
    lim = share * len(items)
    if len(items) - len(rows) >= lim:
        return f"⚠ {what}: {len(items) - len(rows)} из {len(items)} записей — не объекты. Формат ответа, видимо, изменился."
    absent = (lambda x, k: k not in x) if get is None else (lambda x, k: get(x, k) is None)
    gone = [k for k in need if sum(1 for x in rows if absent(x, k)) >= lim]
    if not gone:
        return None
    return (f"⚠ {what}: в большинстве из {len(items)} записей нет полей {', '.join(gone)}. Формат ответа, видимо, изменился: "
            f"данные из него могли не попасть в базу или в прогноз.")


# ---------- маскування секретів у тексті (T-005) ----------
_SECRET_RES = (
    (re.compile(r"(?i)\b(api_?key|access_token|token|key)=[^&\s'\"]+"), r"\1=***"),    # ключ у рядку запиту URL
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+"), "Bearer ***"),
    (re.compile(r"\bbot\d{5,}:[A-Za-z0-9_-]{20,}"), "bot***"),                           # токен бота Telegram в URL
    (re.compile(r"\bapify_api_[A-Za-z0-9]{10,}"), "apify_api_***"),
)


def decode_secret(raw):
    """Вміст файлу ключа (bytes) -> рядок. Файл, створений у Windows, буває UTF-16 (PowerShell `>`) або UTF-8 з BOM: службові байти
    псують ключ. Пробіли, переноси й лапки прибираються."""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        t = raw.decode("utf-16", "replace")
    else:
        t = raw.decode("utf-8-sig", "replace")
    return "".join(t.split()).strip("\"'")


def _known_secrets():
    """Значення секретів з SECRET_SOURCES (змінна оточення або файл у HERE); короткі (< 8 символів) не беремо: замаскують звичайний текст."""
    out = set()
    for env, fname in _config.SECRET_SOURCES:
        vals = [os.environ.get(env, "").strip()]
        try:
            with open(os.path.join(_config.HERE, fname), "rb") as f:
                vals.append(decode_secret(f.read()))
        except OSError:
            pass                                     # файлу немає: секрет не налаштований, маскувати нічого
        out.update(v for v in vals if len(v) >= 8)
    return out


def redact(text, *extra):
    """Текст без секретів: відомі значення токенів (SECRET_SOURCES і extra) -> '***', плюс типові форми ключів у URL і заголовках.
    Для всього, що йде в Telegram або в повідомлення про помилку з тілом відповіді сервісу."""
    s = str(text)
    secrets = _known_secrets() | {str(v).strip() for v in extra if v and str(v).strip()}     # extra: явно передані, будь-якої довжини
    for v in sorted(secrets, key=len, reverse=True):
        s = s.replace(v, "***")
    for rx, rep in _SECRET_RES:
        s = rx.sub(rep, s)
    return s


# ---------- імпорт результатів зі скрапера Flashscore (Apify) ----------
def _truthy(x):
    return x is True or str(x).strip().lower() in ("true", "1", "yes")


# літери, які NFKD не розкладає: без заміни вони випадають з імені ('Sørensen' -> 'srensen'). Ключі — малі літери, після lower().
# Для matchid і predictions.
_LATIN = str.maketrans({"ø": "o", "đ": "d", "ð": "d", "æ": "ae", "œ": "oe", "ß": "ss", "þ": "th", "ı": "i", "ħ": "h", "ł": "l"})


def _ascii(s):
    return "".join(c for c in unicodedata.normalize("NFKD", str(s)) if not unicodedata.combining(c)).replace("ł", "l").replace("Ł", "L")


def name_rotations(name: str) -> list[str]:
    """Повне ім'я з 2–3 слів без ініціалів -> те саме з іншим порядком слів ('Mushika Mio' -> 'Mio Mushika'); інакше []."""
    w = name.split()
    if not 2 <= len(w) <= 3 or any(len(t) == 1 or "." in t for t in w):
        return []
    return [x for x in dict.fromkeys((" ".join(w[1:] + w[:1]), " ".join(w[-1:] + w[:-1]))) if x != name]


def _days(d):
    y, m, dd = d // 10000, (d // 100) % 100, d % 100
    return datetime.date(y, m, dd).toordinal()


# Нечітке порівняння імен (перенесено з journals/predictions, T-026: потрібне й імпорту результатів без циклу імпортів).
# частицы фамилий: общая частица — ещё не общая фамилия ('Noemy De Bessa' и 'Nina De Souza')
_PARTICLES = frozenset("de da di do du dos das del della der den van von la le el".split())


def _toks(name):
    """Части имени без диакритики: (слова от 2 букв, инициалы). 'Dorofeeva-Rybas F.' -> ({'dorofeeva', 'rybas'}, {'f'}).
    Слова из 2 букв — тоже фамилии: Li, Ng, Ma; но короткое слово с точкой в конце — сокращённое имя ('Garcia Cid Ma.' — María;
    'St.' в середине 'Anna St. John' не трогаем)."""
    t = _name_parts(name)
    return {x for x in t if len(x) > 1}, {x for x in t if len(x) == 1}


def _name_parts(name: str) -> list[str]:
    """Слова й ініціали імені за порядком, з повторами (для _toks і data._rename_abbrev: 'Smith A. A.' — два ініціали)."""
    s = re.sub(r"\b([a-z])[a-z]{1,2}\.\s*$", r"\1", _ascii(name).lower().translate(_LATIN))
    return re.sub(r"[^a-z ]+", " ", s).split()


def _lev1(x: str, y: str) -> bool:
    """Расстояние Левенштейна не больше 1."""
    if abs(len(x) - len(y)) > 1:
        return False
    i = 0
    while i < min(len(x), len(y)) and x[i] == y[i]:
        i += 1
    return x[i + 1:] == y[i + 1:] or x[i:] == y[i + 1:] or x[i + 1:] == y[i:]


def _translit(w: str) -> str:
    """Свёртка частых вариантов латинской транслитерации: Aleksandra/Alexandra, Sophia/Sofia, Anastasiya/Anastasiia/Anastasia."""
    return w.replace("ks", "x").replace("ph", "f").replace("iy", "i").replace("ii", "i").replace("y", "i")


def _close_word(x: str, y: str) -> bool:
    """Одно и то же слово имени в другом написании: та же первая буква и одна транслитерация (Daria/Darya); у слов от 6 букв —
    ещё и одна опечатка (Giorgia/Georgia). Короткие с другой буквой (Rush/Rusu, Maho/Miho) — разные."""
    tx, ty = _translit(x), _translit(y)
    return x[0] == y[0] and (tx == ty or min(len(x), len(y)) >= 6 and _lev1(tx, ty))


def _words_pair_up(ra: set, rb: set) -> bool:
    """Оставшиеся слова двух полных имён попарно — одно слово в разных написаниях (_close_word)."""
    if len(ra) != len(rb):
        return False
    left = sorted(rb)
    for x in sorted(ra):
        m = next((y for y in left if _close_word(x, y)), None)
        if m is None:
            return False
        left.remove(m)
    return True


def _joined_same(ra: set, rb: set) -> bool:
    """Ті самі літери з іншим поділом на слова: 'Ya-Hsuan Lee' і 'Yahsuan Lee', 'Anna-Lena' і 'Annalena'."""
    if len(ra) > 3 or len(rb) > 3:
        return False
    return bool({"".join(x) for x in itertools.permutations(ra)} & {"".join(x) for x in itertools.permutations(rb)})


# Транслитерация (решение владельца 11.12.2026): одна теннисистка на ITF, в базе и у контор пишется по-разному
# ('Daria'/'Darya', 'Kokotukha'/'Kokotuha', 'Iushchenko'/'Yushchenko'). Это только КАНДИДАТЫ: решает владелец
# (name_links.csv), сами по себе имена не склеиваются и same_player не меняется.
# y/j -> i раньше ie -> i: иначе 'Yelena' -> 'ielena', а 'Ielena' -> 'ilena' (порядок важен; 'iy' -> 'ii' -> 'i').
_TRANSLIT = (("ks", "x"), ("kh", "h"), ("sh", "s"), ("ch", "c"), ("zh", "z"), ("th", "t"), ("ph", "f"), ("ck", "k"),
             ("ou", "u"), ("y", "i"), ("j", "i"), ("w", "v"), ("ie", "i"))
TRANSLIT_SHORT = 4               # слова короче сравниваются только точно: 'Zi'/'Ziyi', 'Ana'/'Anna' — часто разные люди
TRANSLIT_TYPO = 6                # слово от 6 букв (после свёртки) — ещё одна опечатка: 'Jagadeo'/'Jagatdeo'


def fold_words(name: str) -> list[str]:
    """Слова имени без регистра, диакритики и знаков (как research_names.fold): 'Šťastná-Ńowak' -> [stastna, nowak]."""
    s = _ascii(re.sub(r"['’`]", "", str(name))).lower().translate(_LATIN)
    return re.sub(r"[^\w]+|_", " ", s).split()


def translit_word(w: str) -> str:
    """Свёртка вариантов латинской транслитерации одного слова (уже свёрнутого fold_words): kh/h, sh/s, ya/ia, j/i, w/v,
    двойные буквы. 'yushchenko' и 'iushchenko' -> 'iuscenko'; 'kokotukha' и 'kokotuha' -> 'kokotuha'."""
    for a, b in _TRANSLIT:
        w = w.replace(a, b)
    return re.sub(r"(.)\1+", r"\1", w)


def _translit_words(name: str) -> list[str] | None:
    """Свёрнутые слова полного имени или None: меньше двух слов или есть инициал ('Ivanova M.', 'Maria S Smith')."""
    w = fold_words(name)
    return w if len(w) >= 2 and all(len(t) > 1 for t in w) else None


def _translit_same(x: str, y: str) -> bool:
    if min(len(x), len(y)) < TRANSLIT_SHORT:
        return x == y
    return translit_word(x) == translit_word(y)


def _translit_typo(x: str, y: str) -> bool:
    tx, ty = translit_word(x), translit_word(y)
    return min(len(x), len(y)) >= TRANSLIT_SHORT and tx[:1] == ty[:1] and min(len(tx), len(ty)) >= TRANSLIT_TYPO \
        and _lev1(tx, ty)


def translit_match(a: str, b: str) -> str:
    """Два имени — возможно одна теннисистка в другой транслитерации. 'A' — все слова попарно совпадают после
    translit_word (порядок любой); 'B' — кроме одного слова от TRANSLIT_TYPO букв с одной опечаткой. '' — нет,
    в том числе для одинаковых после fold_words (регистр, дефис, порядок слов — это swap_order и merge_copies) и для
    разного числа слов. Сокращённое и полное ('Kokotukha D.' и 'Dominika Kokotuha') — translit_short_match; два
    сокращённых — ''. Совпадение не доказывает, что это один человек: 'Camila Romero'/'Camila Rodero' — B."""
    wa, wb = _translit_words(a), _translit_words(b)
    if not wa or not wb:
        if wa and not wb:
            return translit_short_match(b, a)
        return translit_short_match(a, b) if wb and not wa else ""
    if len(wa) != len(wb) or sorted(wa) == sorted(wb):
        return ""
    typo, left = _pair_words(wa, wb)
    if not typo:
        return "A"
    return "B" if len(typo) == 1 and _translit_typo(typo[0], left[0]) else ""


def _pair_words(wa: list[str], wb: list[str]) -> tuple[list[str], list[str]]:
    """Слова wa без пары в wb по _translit_same и оставшиеся слова wb."""
    left, typo = list(wb), []
    for x in wa:
        y = next((y for y in left if _translit_same(x, y)), None)
        if y is None:
            typo.append(x)
        else:
            left.remove(y)
    return typo, left


def _short_parts(name: str) -> tuple[list[str], list[str]] | None:
    """'Kokotukha D.' -> (['kokotukha'], ['d']): слова и инициалы сокращённого имени; None — не сокращённое или в
    фамилии нет слова от TRANSLIT_SHORT букв ('Li M.', 'Ng A.' — слоги и частицы путаются)."""
    w = fold_words(name)
    sur, ini = [t for t in w if len(t) > 1], [t for t in w if len(t) == 1]
    if not ini or not sur or not any(len(t) >= TRANSLIT_SHORT for t in sur):
        return None
    return sur, ini


def translit_short_match(short: str, full: str) -> str:
    """Сокращённое имя расписания и полное имя базы: слова фамилии сокращённого попарно совпадают со словами полного
    после translit_word ('A'; одно длинное слово с опечаткой — 'B'), а каждый инициал — первая буква (до или после
    свёртки, у обоих) другого, ещё не занятого слова полного: 'J.' и 'Yulia', 'P.' и 'Philippa'. Фамилия буквально та
    же — '' (это обычное сопоставление core_resolve_fs; свёртка одного инициала дала бы 'Ivanova Y.' всех Irina)."""
    parts, wf = _short_parts(short), _translit_words(full)
    if not parts or not wf or len(wf) <= len(parts[0]):
        return ""
    sur, ini = parts
    if all(x in wf for x in sur):
        return ""
    typo, left = _pair_words(sur, wf)
    if len(typo) > 1:
        return ""
    if typo:
        hit = next((y for y in left if _translit_typo(typo[0], y)), None)
        if hit is None:
            return ""
        left.remove(hit)
    for c in ini:
        y = next((y for y in left if {c, translit_word(c)} & {y[:1], translit_word(y)[:1]}), None)
        if y is None:
            return ""
        left.remove(y)
    return "B" if typo else "A"


def translit_index(names: Iterable[str]) -> dict[tuple, set[str]]:
    """Индекс для translit_candidates: ключ полного имени, ключи без одного слова, а для сокращённых имён — каждое
    слово, его первые и последние три буквы после свёртки -> полные имена (одна опечатка не задевает обе тройки
    слова от TRANSLIT_TYPO букв)."""
    idx: dict[tuple, set[str]] = defaultdict(set)
    for n in names:
        w = _translit_words(n)
        if w:
            k = sorted(translit_word(t) for t in w)
            idx[("A", *k)].add(n)
            for i in range(len(k)):
                idx[("B", len(k), *k[:i], *k[i + 1:])].add(n)
            for t in k:
                idx[("W", t)].add(n)
                idx[("P", t[:3])].add(n)
                idx[("S", t[-3:])].add(n)          # опечатка в начале слова: 'Kocotukha' ищется по концу
    return idx


def translit_candidates(name: str, idx: dict[tuple, set[str]]) -> list[tuple[str, str]]:
    """Полные имена индекса, которые могут быть той же теннисисткой в другой транслитерации: [(имя, 'A'|'B')],
    сначала A. Для сокращённого имени ('Kokotukha D.') — по словам фамилии (translit_short_match)."""
    w = _translit_words(name)
    if w:
        k = sorted(translit_word(t) for t in w)
        pool = set(idx.get(("A", *k), ()))
        for i in range(len(k)):
            pool |= idx.get(("B", len(k), *k[:i], *k[i + 1:]), set())
    else:
        parts = _short_parts(name)
        if not parts:
            return []
        pool = set()
        for t in parts[0]:
            tw = translit_word(t)
            pool |= idx.get(("W", tw), set()) | idx.get(("P", tw[:3]), set()) | idx.get(("S", tw[-3:]), set())
    out = [(n, t) for n in pool if n != name for t in [translit_match(name, n)] if t]
    return sorted(out, key=lambda x: (x[1], x[0]))


def utf8_stdio() -> None:
    """Вивід у файл або стара консоль Windows (cp1250): не падати на кирилиці. Консоль — заміна невідомих символів, файл і
    канал — UTF-8. Для itf_bot.py і скриптів tools/ (11.12.2026: markets_calib.py падав на виводі у файл)."""
    for s_ in (sys.stdout, sys.stderr):
        try:
            if s_.isatty():
                s_.reconfigure(errors="replace")
            else:
                s_.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def same_player(a, b):
    """Одна ли это игрок под разными написаниями: OddsPapi даёт 'Felitsata Dorofeeva-Rybas', Apify — 'Dorofeeva-Rybas F.'.
    Нужна общая фамилия (слово от 2 букв; одна общая частица de/van/el не считается, если у обоих есть и другие слова),
    а инициалы, если есть, должны совпасть с первой буквой какого-то слова другого имени.
    Два полных имени (без инициалов): слова одного входят в другое ('Mia Brayotta' и 'Mia Celeste Brayotta') или остальные
    слова попарно — одно слово в другом написании (T-017: общее имя — не общая фамилия, 'Maria Smith' и 'Maria Santilli' — разные)."""
    if a == b:
        return True
    (wa, ia), (wb, ib) = _toks(a), _toks(b)
    common = wa & wb
    if not common:
        return False
    if common <= _PARTICLES and wa - _PARTICLES and wb - _PARTICLES:   # 'Le T.' и 'Thi Le' — да: кроме 'le' слов нет
        return False
    ra, rb = wa - wb - _PARTICLES, wb - wa - _PARTICLES   # имена, кроме общей фамилии: Giorgia/Georgia — да, Mirra/Erika (сёстры) — нет
    if ra and rb and not any(x[0] == y[0] for x in ra for y in rb):
        return False
    # повне ім'я: без ініціалів або без крапки — 'Maria S Smith' (середній ініціал) не скорочене ім'я, T-017 діє (11.12.2026)
    fa, fb = not ia or "." not in str(a), not ib or "." not in str(b)
    if ra and rb and fa and fb and all(len(x) == 2 for x in common):
        return False                               # два полных имени, общее лишь короткое слово: 'Yu Li' и 'Yu Liu' — разные
    if fa and fb and wa - wb and wb - wa and not (_words_pair_up(wa - wb, wb - wa) or _words_pair_up(wb - wa, wa - wb)
                                                          or _joined_same(wa - wb, wb - wa)):
        return False                               # частицы тут считаются: 'Diana La' и 'Diana Tkachenko' — разные
    for ini, words, inis in ((ia, wb, ib), (ib, wa, ia)):
        rest = words - common                      # инициал не опирается на саму общую фамилию: 'Martinez M.' и 'Carla Martinez' — разные
        if ini and not any(any(w.startswith(c) for w in (rest or words)) or c in inis for c in ini):
            return False
    return True


def level_group(x):
    """Група рівня турніру для ознаки моделі (T-026): 'lo' = W10–W15, 'mid' = W25–W40, 'hi' = W50 і вище; None = невідомо.
    Приймає рівень із бази ('15', '50+H'), назву турніру ('W15 Antalya 9', 'ITF W75 Trnava') або число (--level 25)."""
    s = str(x if x is not None else "").strip().upper()
    m_ = re.match(r"^(\d+)", s) or re.search(r"(?:^|\s)W(\d+)\b", s)
    if not m_:
        return None
    v = int(m_.group(1))
    return "lo" if v <= 15 else "mid" if v <= 40 else "hi"


def _surf_norm(s):
    s = (s or "").lower()
    return "Clay" if "clay" in s or "ґрунт" in s or "грунт" in s else "Grass" if "grass" in s or "трав" in s \
        else "Carpet" if "carpet" in s else "Hard" if "hard" in s or "хард" in s else ""


# ---------- щоденний відбір з розкладу ----------
def parse_start_ts(value: object) -> float | None:
    """Час ISO 8601 зі зміщенням або UTC без нього. Самої дати для встановлення старту недостатньо."""
    raw = str(value or "").strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", raw):
        return None
    try:
        dt = datetime.datetime.fromisoformat(raw)
        ts = (dt if dt.tzinfo else dt.replace(tzinfo=datetime.timezone.utc)).timestamp()
        datetime.datetime.fromtimestamp(ts)
        return ts
    except (ValueError, OverflowError, OSError):
        return None


def _item_when(it: dict) -> tuple[str, int, int]:
    """(мітка часу, день, день тижня 0=Пн) для матчу з розкладу; час локальний."""
    ts = parse_start_ts(it.get("startTime"))
    if ts is not None:
        dt = datetime.datetime.fromtimestamp(ts)
        return DAY_UA[dt.weekday()] + dt.strftime(" %d.%m %H:%M"), dt.date().toordinal(), dt.weekday()
    ds = str(it.get("date") or it.get("startTime") or "")[:10]
    try:
        d = datetime.date(int(ds[:4]), int(ds[5:7]), int(ds[8:10]))
    except ValueError:
        d = datetime.date.today()
    return DAY_UA[d.weekday()] + d.strftime(" %d.%m"), d.toordinal(), d.weekday()


def start_from(txt: str, now: datetime.datetime | None = None) -> float:
    """--from для core/forecast -> мітка часу (локальний час): 'now', 'ГГ:ХХ' (сьогодні), 'РРРР-ММ-ДД[ ГГ:ХХ]' або
    'ДД.ММ[ ГГ:ХХ]' (поточний рік; уже минула понад пів року тому — наступний: 01.01 увечері 31.12). Помилка формату —
    ValueError (argparse покаже її як помилку аргументу)."""
    now = now or datetime.datetime.now()
    s = " ".join(str(txt).strip().lower().split())
    if s == "now":
        return now.timestamp()
    m = re.fullmatch(r"(?:(\d{4})-(\d{2})-(\d{2})|(\d{1,2})\.(\d{1,2}))?(?: ?(\d{1,2}):(\d{2}))?", s)
    if not s or not m:
        raise ValueError(f"незрозумілий час «{txt}»: now, 12:00, 2026-12-10, 2026-12-10 08:00 або 10.12 08:00")
    y, mo, d = (int(m[1]), int(m[2]), int(m[3])) if m[1] else (now.year, int(m[5]), int(m[4])) if m[4] \
        else (now.year, now.month, now.day)
    hh, mm = (int(m[6]), int(m[7])) if m[6] else (0, 0)
    at = datetime.datetime(y, mo, d, hh, mm)                         # ValueError на 31.02 чи 25:00
    if m[4] and at < now - datetime.timedelta(days=183):
        at = at.replace(year=y + 1)
    return at.timestamp()


def _tokset(name):
    return {t for t in re.sub(r"[^\w\s]", " ", str(name).lower()).split() if len(t) > 2}


def _fnum(x):
    try:
        v = float(str(x).replace(",", "."))
        return v if v > 1.0 else None
    except (TypeError, ValueError):
        return None

"""База Sackmann: завантаження, розбір рахунку, читання матчів."""
import csv, datetime, glob, itertools, os, re, urllib.request, urllib.error, urllib.parse
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from . import name_links
from .config import DATA_DIR, ROUND_ORDER, SOURCES, SURFACES
from .util import (_PARTICLES, _days, _name_parts, _toks, atomic_new_csv, atomic_write, fold_words, name_rotations,
                   redact, same_player)


def write_history_csv(name: str, header: list[str], rows: list[list]) -> str:
    """Новий жіночий CSV історії у форматі Sackmann (tools/import_wta.py): data/<name>, атомарно і без перезапису
    (наявний файл -> FileExistsError). Назва — 'wta_….csv' без '_fs_': дата рядка — тиждень турніру, а не день матчу."""
    if os.path.basename(name) != name or not re.match(r"^wta_[\w-]+\.csv$", name) or "_fs_" in name:
        raise ValueError(f"недопустима назва файлу історії: {name!r}")
    path = os.path.join(DATA_DIR, name)
    os.makedirs(DATA_DIR, exist_ok=True)
    with atomic_new_csv(path, header, len(rows)) as w:
        w.writerows(rows)
    return path


# ---------- дані ----------
NEED_COLS = ("tourney_date", "winner_name", "loser_name", "score")      # без них файл бази нічого не дає моделі


def download(years):
    os.makedirs(DATA_DIR, exist_ok=True)
    ok = 0
    for tour, (base, patterns) in SOURCES.items():
        for y in years:
            for pat in patterns:
                name = pat.format(y=y)
                dst = os.path.join(DATA_DIR, name)
                try:
                    with urllib.request.urlopen(base + name, timeout=60) as r:
                        blob = r.read()
                    head = blob[:4096].split(b"\n", 1)[0].decode("utf-8", "replace").strip()
                    if not all(c in head.split(",") for c in NEED_COLS):    # HTML, вказівник LFS тощо: добрий файл не чіпаємо
                        print("err ", name, "відповідь не схожа на CSV Sackmann, файл не замінено")
                        continue
                    with atomic_write(dst, "wb") as f:          # обрив посередині не лишає обрізаний CSV
                        f.write(blob)
                    print("ok  ", name)
                    ok += 1
                except urllib.error.HTTPError as e:
                    if e.code != 404:
                        print("err ", name, e)
                except Exception as e:
                    print("err ", name, e)
    print("Завантажено файлів:", ok)
    if ok == 0:
        print("Нічого не завантажилось: перевір інтернет або поклади CSV у", DATA_DIR)


def _surface(x):
    """'clay' (так трапляється в архіві 2025) -> 'Clay': рейтинги покриттів шукають точні назви з config.SURFACES."""
    s = (x or "").strip()
    return s.capitalize() if s.capitalize() in SURFACES else s


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _is_mtb(tok, idx, mtb):
    """Матч-тайбрейк замість вирішального сету. '[10-8]' завжди; запис без дужок ('10-7', '11-9', '1-0') третім
    сетом лише там, де такий формат справді грають (mtb=True: ITF з 2019 року та імпорт Flashscore), щоб не
    зачепити старі довгі треті сети на кшталт 9-7. Букмекери рахують матч-тайбрейк як ОДИН гейм."""
    if tok.startswith("["):
        return True
    if not mtb or idx != 2:
        return False
    m = re.match(r"^(\d+)-(\d+)", tok)
    if not m:
        return False
    a, b = int(m.group(1)), int(m.group(2))
    return (max(a, b) >= 10 and abs(a - b) >= 2) or (a, b) in ((1, 0), (0, 1))


def parse_score(score, mtb=False):
    """Повертає (всього_геймів, сетів) або None, якщо матч не дограно / рахунок незрозумілий.
    Тайбрейк = 1 гейм (7-6 -> 13). Матч-тайбрейк ([10-8] або 10-8 третім сетом в ITF) рахується як 1 гейм."""
    s = (score or "").strip()
    if not s or any(t in s for t in ("RET", "W/O", "WO", "DEF", "ABN", "UNK", "Played", "Unfinished")):
        return None
    total = sets = 0
    for i, tok in enumerate(s.split()):
        if _is_mtb(tok, i, mtb):
            total += 1
            sets += 1
            continue
        m = re.match(r"^(\d+)-(\d+)", tok)
        if not m:
            return None
        total += int(m.group(1)) + int(m.group(2))
        sets += 1
    return (total, sets) if sets else None


def parse_games(score, mtb=False):
    """(геймів переможця, геймів лузера) для дограного матчу; матч-тайбрейки [10-8] пропускаються."""
    s = (score or "").strip()
    if not s or any(t in s for t in ("RET", "W/O", "WO", "DEF", "ABN", "UNK", "Played", "Unfinished")):
        return None
    gw = gl = 0
    for i, tok in enumerate(s.split()):
        if _is_mtb(tok, i, mtb):
            continue
        m = re.match(r"^(\d+)-(\d+)", tok)
        if not m:
            return None
        gw += int(m.group(1)); gl += int(m.group(2))
    return (gw, gl) if gw + gl else None


def parse_sets(score, mtb=False):
    """Список (геймів переможця, геймів лузера) по сетах; None якщо недограно. Матч-тайбрейк = сет (1, 0)."""
    s = (score or "").strip()
    if not s or any(t in s for t in ("RET", "W/O", "WO", "DEF", "ABN", "UNK", "Played", "Unfinished")):
        return None
    out = []
    for i, tok in enumerate(s.split()):
        if _is_mtb(tok, i, mtb):
            out.append((1, 0))
            continue
        m = re.match(r"^(\d+)-(\d+)", tok)
        if not m:
            return None
        out.append((int(m.group(1)), int(m.group(2))))
    return out or None


def _set_valid(a: int, b: int, decider: bool) -> bool:
    """Завершений сет: 6-0…6-4, 7-5, 7-6 (в т.ч. довші старі сети 9-7), супертайбрейк 10-8; запис матч-тайбрейка
    '1-0' (з боку переможниці) — лише в решальному сеті (decider): '6-2 1-0' у Sackmann — недограний другий сет
    (рішення власника 09.12.2026)."""
    hi, lo = max(a, b), min(a, b)
    return (hi >= 6 and hi - lo >= 2) or (hi == 7 and lo == 6) or (decider and (a, b) == (1, 0))


def unfinished(sets: list | None, bo: int = 3) -> bool:
    """Рахунок без позначки RET, але матч за правилами не дограно ('6-2 0-0', '6-3 2-0', '6-2 4-4', '6-2 1-0'):
    переможниця виграла менше сетів, ніж потрібно, або якийсь сет не завершений ('1-0' завершений лише останнім
    можливим сетом: 3-м у best-of-3, 5-м у best-of-5). Надлишок сетів ('7-6 6-1 6-3') — це помилка запису, а не
    недограний матч: не чіпається. Рахунок — з боку переможниці."""
    if not sets:
        return False
    need = bo // 2 + 1
    ws = sum(1 for a, b in sets if a > b)
    ls = sum(1 for a, b in sets if b > a)
    if ws > need or ls >= need:
        return False
    return ws < need or not all(_set_valid(a, b, k == bo - 1) for k, (a, b) in enumerate(sets))


def _lvl_of(lv, tn):
    """Рівень турніру: колонка tourney_level; для старих свіжих імпортів ('S' = невідомо) — з назви ('W15 Antalya' -> '15')."""
    if lv and lv != "S":
        return lv
    m_ = re.match(r"^[WM](\d+)\b", tn)
    return m_.group(1) if m_ else (lv or tn.split(" ")[0])


_GRAND_SLAM = re.compile(r"^(australian open|french open|roland garros|wimbledon|us open)\b", re.I)


def wta_level_by_name(tn: str) -> str | None:
    """Рівень для рядка імпорту (_fs_) з рівнем 'S' і назвою не ITF (без 'W15 …'; рішення власника 09.12.2026).
    ITF у Apify, sports-odds-lab і research-add завжди мають префікс 'W<число>', а без нього в сирих відповідях — лише
    'CHALLENGER WOMEN' (WTA 125) і 'WTA - SINGLES'; у Cito — 'I' (WTA 250), BJK Cup і Finals. Тому такий рядок — WTA:
    G (кваліфікації «Шолома»), D (Кубок Біллі Джин Кінг), F (Finals), інакше 'WTA' (рівень невідомий; лише в пам'яті,
    у файли не пишеться). None — колясочний теніс ('US Open (USA) - WIC'): рядок відкидається."""
    s = tn.strip().lower()
    if re.search(r"\bwic\b", s):
        return None
    if "billie jean king" in s or s.startswith("bjk"):
        return "D"
    if re.search(r"\bfinals\b", s):
        return "F"
    return "G" if _GRAND_SLAM.match(s) else "WTA"


def load_matches(wo_out: list | None = None, report: dict | None = None) -> list[dict]:
    """wo_out: якщо дати список, туди складаються матчі без гри (W/O) як (дата, переможниця, та що не вийшла, тур).
    report: якщо дати dict, туди пишеться {файл: [рядків, відкинутих як биті, яких колонок NEED_COLS немає]} (base_problems)."""
    rows = []
    for path in sorted(glob.glob(os.path.join(DATA_DIR, "*.csv"))):
        src = os.path.basename(path)                    # файл рядка: копії імпорт-імпорт — лише з різних файлів
        tour = "W" if src.startswith("wta") else "M"
        fs = "_fs_" in src                              # ручний імпорт теж має цей префікс
        manual = "_fs_manual_" in src
        with open(path, newline="", encoding="utf-8", errors="replace") as f:
            rd = csv.DictReader(f)
            cols = rd.fieldnames
            st = [0, 0, [c for c in NEED_COLS if c not in cols] if cols is not None else []]   # 0 байт — порожній файл
            if report is not None:
                report[os.path.basename(path)] = st
            for r in rd:
                st[0] += 1
                try:
                    date = int(r["tourney_date"])
                    w, l = r["winner_name"].strip(), r["loser_name"].strip()
                except (KeyError, ValueError, AttributeError, TypeError):
                    st[1] += 1
                    continue
                if not w or not l:
                    st[1] += 1
                    continue
                score = r.get("score", "") or ""
                if any(t in score for t in ("W/O", "DEF", "WO")):
                    if wo_out is not None and "DEF" not in score:
                        wo_out.append((date, w, l, tour))
                    continue
                lv = (r.get("tourney_level") or "").strip()
                tn = (r.get("tourney_name") or "").strip()
                itf_name = tn[:1] in "WM" and tn[1:2].isdigit()    # 'M15 …' — чоловічий ITF у файлах atp_*_fs_*
                if fs and lv == "S" and not itf_name:         # старі імпорти WTA з рівнем 'S' (≈ 360 рядків до 09.12.2026)
                    lv = wta_level_by_name(tn)
                    if lv is None:
                        continue
                itf = lv[:1].isdigit() or lv == "S" or (lv[:1] == "W" and lv[1:2].isdigit()) or itf_name
                mtb = fs or (itf and date >= 20190101)
                ps = parse_score(score, mtb)
                pg = parse_games(score, mtb)
                sets = parse_sets(score, mtb)
                bo = int(_num(r.get("best_of")) or 3)
                ret = "RET" in score
                if not ret and unfinished(sets, bo):    # недограний матч без «RET»: ≈ 1.2 % матчів 2025–26 у qual_itf
                    ret, ps, pg, sets = True, None, None, None
                rows.append({
                    "date": date, "surface": _surface(r.get("surface")), "w": w, "l": l, "tour": tour,
                    "match_id": (r.get("match_id") or "").strip(),
                    "wr": _num(r.get("winner_rank")), "lr": _num(r.get("loser_rank")),
                    "ret": ret, "total": ps[0] if ps else None,
                    "bo": bo, "score_raw": score.strip(),
                    "gw": pg[0] if pg else None, "gl": pg[1] if pg else None,
                    "sets": sets,
                    "rd": (r.get("round") or "").strip().upper(), "fs": fs,
                    "date_precision": "day" if fs and (not manual or r.get("date_precision") == "day") else "week",
                    "itf": itf, "lvl": _lvl_of(lv, tn), "tid": (r.get("tourney_id") or "").strip(), "src": src,
                })
    # У базі Sackmann дата = понеділок турнірного тижня, тож усередині тижня впорядковуємо за раундом:
    # інакше пізніші раунди могли б потрапити в рейтинг раніше за перші (підглядання в майбутнє).
    rows.sort(key=lambda x: (x["date"], ROUND_ORDER.get(x["rd"], 9)))
    return rows


FS_COPY_DAYS = (3, 9)       # день матчу з імпорту відносно дати турніру Sackmann (понеділок тижня): від −3 (квал.) до +9


def _day(d: int) -> int | None:
    try:
        return _days(d)
    except ValueError:                    # 20240231 чи 7 цифр: load_matches такі дати пропускає, ядро їх терпить
        return None


@dataclass
class _NameStats:
    """Жіноча частина бази для злиття імен: матчів у запису, пари, що грали між собою, дні матчів, межа «свіжості»."""
    n: Counter
    met: set
    days: defaultdict
    recent: int
    fs: set                 # імена, що трапляються в рядках імпорту (_fs_)

    def safe(self, x: str, best: str) -> bool:
        """Ознак двох різних людей немає: більша має більше матчів, не грали одна з одною, немає матчів в один день,
        в ОБОХ є матч за останні 5 років бази ('Li Na', 1 матч 2016, — не чемпіонка 'Na Li', що завершила 2014;
        повернення після перерви, як у Soboleva 2024 -> 2026, датами від цього не відрізнити)."""
        dx, db = self.days[x], self.days[best]
        return self.n[best] > self.n[x] and frozenset((x, best)) not in self.met and not dx & db \
            and max(dx) >= self.recent and max(db) >= self.recent


def _name_stats(matches: list[dict]) -> _NameStats:
    n, met, days, fs = Counter(), set(), defaultdict(set), set()
    for m in matches:
        if m["tour"] == "W":
            n[m["w"]] += 1; n[m["l"]] += 1
            met.add(frozenset((m["w"], m["l"])))
            days[m["w"]].add(m["date"]); days[m["l"]].add(m["date"])
            if m["fs"]:
                fs.update((m["w"], m["l"]))
    today = int(datetime.date.today().strftime("%Y%m%d"))                   # бита дата з майбутнього не зсуває межу
    last = max((d for v in days.values() for d in v), default=0)
    return _NameStats(n, met, days, min(last, today) - 50000, fs)            # РРРРММДД: 5 років до кінця бази


def _rename_rotations(st: _NameStats) -> dict:
    """Ім'я з іншим порядком слів -> варіант з більшою кількістю жіночих матчів, якщо _NameStats.safe.
    Нічия — не чіпаємо."""
    low = {}
    for k in sorted(st.n):
        low.setdefault(k.lower(), k)
    ren = {}
    for x in st.n:
        alts = {low.get(r.lower()) for r in name_rotations(x)} - {None, x}
        best = max(alts, key=lambda a: (st.n[a], a), default=None)     # (кількість, ім'я): однаково при кожному запуску
        if best is not None and st.safe(x, best):
            ren[x] = best
    return ren


def _abbrev_fits(wx: set, ix: list, wf: set) -> bool:
    """'Mediorreal A. V.' і 'Valentina Mediorreal Arias': усі слова скороченого є в повному, а кожен ініціал (з
    повторами: 'A. A.' — два) — перша літера ІНШОГО слова повного (не частки), різні ініціали — різних слів."""
    rest = sorted(wf - wx - _PARTICLES)
    if not wx <= wf or len(rest) < len(ix):
        return False
    return any(all(w[0] == c for w, c in zip(ws, ix)) for ws in itertools.permutations(rest, len(ix)))


def abbrev_fits_name(short: str, full: str) -> bool:
    """Скорочений запис short підходить до повного full за правилом _rename_abbrev (крапка, слово від 3 літер, не
    «Lee J. E.», _abbrev_fits) — без статистики (_NameStats.safe) і без пошуку інших тезок. Для research-itf: чи
    зіллє build 'Roussou F.' з 'Fani Roussou', коли повне ім'я з'явиться в базі з більшою кількістю матчів."""
    parts = _name_parts(short)
    wx, ix = {t for t in parts if len(t) > 1}, [t for t in parts if len(t) == 1]
    if "." not in short or not ix or not any(len(t) > 2 and t not in _PARTICLES for t in wx):
        return False
    if len(ix) > 1 and all(len(t) <= 3 for t in wx):
        return False
    wf, ini = _toks(full)
    return not ini and bool(wf) and _abbrev_fits(wx, ix, wf)


def _rename_abbrev(st: _NameStats) -> dict:
    """Рішення власника 09.12.2026: скорочений запис з імпорту ('Bassols M.' 25) -> єдина повна тезка ('Marina Bassols
    Ribera' 566), якщо _NameStats.safe (у повної більше матчів). Кілька повних тезок — не чіпаємо; серед слів
    скороченого має бути слово від 3 літер (Li, Ng плутаються з частками й складами імен). Джерело — лише ім'я з
    крапкою з рядків імпорту. Кілька скорочених на одну повну (сестри 'Kovac A.' і 'Kovac M.') — лише якщо й між собою
    вони не грали і не мають матчів в один день."""
    full, idx = {}, defaultdict(set)
    for x in st.n:
        w, ini = _toks(x)
        if not ini and w:
            full[x] = w
            for t in w:
                idx[t].add(x)
    ren = {}
    for x in sorted(st.fs):
        parts = _name_parts(x)
        wx, ix = {t for t in parts if len(t) > 1}, [t for t in parts if len(t) == 1]
        if "." not in x or not ix or not any(len(t) > 2 and t not in _PARTICLES for t in wx):
            continue
        if len(ix) > 1 and all(len(t) <= 3 for t in wx):    # 'Lee J. E.' (Ji-eun) — не 'Eun Ji Lee': склади переставні
            continue
        cands = set.intersection(*(idx.get(t, set()) for t in wx))
        fit = [f for f in cands if _abbrev_fits(wx, ix, full[f])]
        if len(fit) == 1 and st.safe(x, fit[0]):
            ren[x] = fit[0]
    by_target = defaultdict(list)
    for x, f in ren.items():
        by_target[f].append(x)
    for xs in by_target.values():
        if any(frozenset((a, b)) in st.met or st.days[a] & st.days[b] for a, b in itertools.combinations(xs, 2)):
            for x in xs:
                del ren[x]
    return ren


def _apply_renames(matches: list[dict], wo: list | None, ren: dict) -> None:
    for m in matches:
        if m["tour"] == "W" and (m["w"] in ren or m["l"] in ren):
            m["w"], m["l"] = ren.get(m["w"], m["w"]), ren.get(m["l"], m["l"])
    if wo is not None and ren:
        wo[:] = [(d, ren.get(w, w), ren.get(l_, l_), t) if t == "W" else (d, w, l_, t) for d, w, l_, t in wo]


_LINKS_WARNED: set[str] = set()


def owner_links() -> name_links.Links:
    """Рішення власника з name_links.csv для щоденних команд (build, research-add, research-itf, names-check, добір):
    зіпсований файл (не UTF-8 після Excel, відкритий, битий CSV) -> порожні рішення з Links.error і одне попередження
    на процес (у stdout, як решта виводу build), а не зупинка."""
    lk = name_links.load_links_safe()
    if lk.error:
        msg = f"⚠ {redact(lk.error)}"
        if msg not in _LINKS_WARNED:
            _LINKS_WARNED.add(msg)
            print(msg)
    return lk


def _links_or_none() -> name_links.Links | None:
    """Рішення власника з name_links.csv; зіпсований файл -> попередження (одне на процес) і None: build не падає."""
    lk = owner_links()
    return None if lk.error else lk


def _abbrev_parts(name: str) -> tuple[list[str], list[str]] | None:
    """Скорочене ім'я -> (слова прізвища, ініціали) за _name_parts ('Garcia Cid Ma.' -> ініціал m); повне — None.
    Скорочене — з крапкою: 'Margarita S Ivanova' (середній ініціал без крапки) — повне."""
    if "." not in name:
        return None
    w = _name_parts(name)
    sur, ini = [t for t in w if len(t) > 1], [t for t in w if len(t) == 1]
    return (sur, ini) if sur and ini else None


def _full_index(names: Iterable[str]) -> dict[str, list[tuple[str, list[str]]]]:
    """Слово -> [(повне ім'я бази, його слова)]: для _abbrev_others без проходу по всій базі на кожне рішення."""
    idx: dict[str, list[tuple[str, list[str]]]] = defaultdict(list)
    for n in names:
        _index_full(idx, n)
    return idx


def _index_full(idx: dict[str, list[tuple[str, list[str]]]], name: str) -> None:
    """Додає ім'я в індекс _full_index (скорочене, з крапкою, — ні): для research_names, що доповнює індекс."""
    if "." not in name:
        w = _name_parts(name)
        for t in set(w):
            idx[t].append((name, w))


def _abbrev_others(x: str, same: set[str], idx: dict[str, list[tuple[str, list[str]]]]) -> list[str]:
    """Повні імена бази, крім same (написання самої Y: та сама Y з діакритикою, поворот, інші зв'язані з нею), яким
    підходить скорочене x ('Ivanova M.': прізвище з повторами + ініціал першою літерою іншого слова, не частки): тоді
    скорочений запис може бути сумішшю різних людей, і рішення власника для нього build не застосовує. Повне x -> []."""
    parts = _abbrev_parts(x)
    if not parts:
        return []
    sur, ini = parts
    need = Counter(sur)
    out = []
    for n, nw in idx.get(sur[0], ()):
        have = Counter(nw)
        if n in same or any(have[t] < k for t, k in need.items()):
            continue
        rest = list((have - need).elements())
        if all(any(r[:1] == c and r not in _PARTICLES for r in rest) for c in ini):
            out.append(n)
    return out


def _link_key(name: str) -> str:
    return " ".join(fold_words(name))           # як name_links: регістр, діакритика й знаки не розрізняються


def _link_chains(links: name_links.Links) -> tuple[dict[str, tuple[str, str, str]], list[tuple[str, str, str]]]:
    """Рішення same як ланцюги ключів: -> ({ключ X: (ключ кінцевого Y, написання Y з рішення, написання X)},
    пропущені). X -> Y -> Z веде до Z; кілька same для одного X — найпізніше (як name_links.same_as); цикл — пропуск."""
    nxt: dict[str, tuple[str, str, str]] = {}
    for _i, name, base, dec in sorted(links.pairs.values()):
        if dec == name_links.SAME:
            nxt[_link_key(name)] = (_link_key(base), base, name)
    out, skipped = {}, []
    for k, (_bk, base, name) in nxt.items():
        seen, cur, spell, cycle = {k}, k, base, False
        while cur in nxt:
            cur, spell = nxt[cur][0], nxt[cur][1]
            if cur in seen:
                cycle = True
                break
            seen.add(cur)
        if cycle:
            skipped.append((name, base, "цикл рішень same"))
        else:
            out[k] = (cur, spell, name)
    return out, skipped


def _abbrev_why(srcs: list[str], same: set[str], idx: dict[str, list[tuple[str, list[str]]]]) -> str:
    """Причина не склеювати скорочений запис: йому підходять і інші повні імена бази ('' — можна)."""
    for x in srcs:
        others = _abbrev_others(x, same, idx)
        if others:
            return f"скороченому «{x}» підходять і інші: {', '.join(sorted(others)[:3])}"
    return ""


def _spellings_of(tgt: str, tk: str, chains: dict, by_key: dict) -> set[str]:
    """Написання самої Y у базі: ключ Y (діакритика, регістр), її повороти й ті, що рішення ведуть у Y."""
    out = {tgt, *by_key.get(tk, ()), *name_rotations(tgt)}
    for k, (t, _sp, _nm) in chains.items():
        if t == tk:
            out.update(by_key.get(k, ()))
    return out


def _rename_linked(st: _NameStats, links: name_links.Links) -> tuple[dict, list, list]:
    """Рішення власника 11.12.2026 (name-link): кожне написання X у жіночій частині бази (за ключем _link_key) -> Y.
    Без перевірок _NameStats.safe (тотожність підтвердив власник), але не склеюються: X чи Y немає в базі; X і Y
    грали між собою; кінцеву пару ланцюга власник назвав різними (other); кілька X на одну Y, що грали між собою;
    скорочений X ('Ivanova M.'), якому підходить ще хтось із повних імен бази (там можуть бути матчі різних людей).
    Матчі в один день не заборона (квал. і основна сітка одного тижня Sackmann) — лише в перелік.
    -> ({X: Y}, [(X, Y, причина)], [(X, Y, спільні дати)])."""
    by_key = defaultdict(list)
    for x in sorted(st.n):
        by_key[_link_key(x)].append(x)
    chains, skipped = _link_chains(links)
    full = _full_index(st.n) if any(_abbrev_parts(x) for k in chains for x in by_key.get(k, ())) else {}
    ren = {}
    for k, (tk, spell, name) in sorted(chains.items()):
        srcs = by_key.get(k, [])
        tgt = spell if spell in st.n else max(by_key.get(tk, []), key=lambda a: (st.n[a], a), default=None)
        why = (f"«{name}» немає в жіночій частині бази" if not srcs
               else f"«{spell}» немає в жіночій частині бази" if tgt is None
               else "власник назвав їх різними (other)" if name_links.decided(name, spell, links) == name_links.OTHER
               else "грали між собою" if any(frozenset((x, tgt)) in st.met for x in srcs)
               else _abbrev_why(srcs, _spellings_of(tgt, tk, chains, by_key), full))
        if why:
            skipped.append((name, spell, why))
            continue
        ren.update((x, tgt) for x in srcs)
    by_tgt = defaultdict(list)
    for x, t in ren.items():
        by_tgt[t].append(x)
    for t, xs in by_tgt.items():
        bad = {x for a, b in itertools.combinations(xs, 2) if frozenset((a, b)) in st.met for x in (a, b)}
        for x in sorted(bad):
            del ren[x]
            skipped.append((x, t, "різні написання, підтверджені як одна гравчиня, грали між собою"))
    same_day = [(x, t, sorted(st.days[x] & st.days[t])) for x, t in sorted(ren.items()) if st.days[x] & st.days[t]]
    return ren, sorted(skipped), same_day


def _same_name(a: str, b: str) -> bool:
    return a == b or same_player(a, b)


def _set_copies(matches: list[dict]) -> set[int]:
    """Завершені матчі: рядки імпорту, що повторюють матч бази Sackmann — той самий тур і рахунок по сетах, день у
    вікні FS_COPY_DAYS, обидві сторони — те саме ім'я або same_player. Кожен рядок Sackmann забирає не більше одного
    рядка імпорту (найближчого за днем): пара могла зіграти з тим самим рахунком і наступного тижня."""
    lo, hi = FS_COPY_DAYS
    fs = [(i, d) for i, m in enumerate(matches) if m["fs"] and m["sets"] for d in [_day(m["date"])] if d is not None]
    if not fs:
        return set()
    start = min(d for _, d in fs) - hi
    idx = defaultdict(list)
    for j, m in enumerate(matches):
        if not m["fs"] and m["sets"]:
            d = _day(m["date"])
            if d is not None and d >= start:
                idx[(m["tour"], tuple(m["sets"]))].append((d, j))
    pairs = []
    for i, d in fs:
        m = matches[i]
        for d2, j in idx.get((m["tour"], tuple(m["sets"])), ()):
            if -lo <= d - d2 <= hi and _same_name(m["w"], matches[j]["w"]) and _same_name(m["l"], matches[j]["l"]):
                pairs.append((abs(d - d2), i, j))
    drop, used = set(), set()
    for _, i, j in sorted(pairs):
        if i not in drop and j not in used:
            drop.add(i); used.add(j)
    return drop


def _same_side(a: dict, b: dict) -> bool:
    return _same_name(a["w"], b["w"]) and _same_name(a["l"], b["l"])


def _same_pair(a: dict, b: dict) -> bool:
    """Та сама пара в будь-якому порядку: для перевірки однозначності."""
    return _same_side(a, b) or (_same_name(a["w"], b["l"]) and _same_name(a["l"], b["w"]))


def _ret_copies(matches: list[dict]) -> set[int]:
    """RET (і недограні, data.unfinished): рахунок у рядку обнулено, тож ключ без рахунку — тур, день у вікні
    FS_COPY_DAYS, обидві сторони — те саме ім'я або same_player, обидва рядки RET. Лише однозначні: у рядка імпорту
    у вікні рівно один рядок Sackmann цієї пари (будь-який рахунок і порядок імен), а в того у вікні — рівно один
    рядок імпорту цієї пари (теж будь-який). Пара буває двічі з RET за 12 днів (46 на 12 726 RET Sackmann, турніри
    сусідніх тижнів): двозначне не чіпається. Рішення власника 09.12.2026."""
    days, rets, s_day, f_day = _day_index(matches, lambda m: m["fs"] and m["ret"])
    drop = set()
    for i in rets:
        j = _unique_copy(matches, i, days, s_day, f_day)
        if j is not None and matches[j]["ret"] and _same_side(matches[i], matches[j]):
            drop.add(i)
    return drop


def _day_index(matches: list[dict], sel: Callable[[dict], object]) -> tuple[dict[int, int], list[int], dict, dict]:
    """Для _unique_copy: дні рядків (від року до першого рядка імпорту, що відібрав sel), ці рядки імпорту й індекси
    (тур, день) -> рядки Sackmann / рядки імпорту."""
    hi = FS_COPY_DAYS[1]
    first = min((m["date"] for m in matches if sel(m)), default=None)
    if first is None:
        return {}, [], {}, {}
    days = {i: d for i, m in enumerate(matches) if m["date"] >= first - 10000          # рік запасу: межа місяця
            for d in [_day(m["date"])] if d is not None}
    rows = [i for i, m in enumerate(matches) if sel(m) and i in days]
    if not rows:
        return days, [], {}, {}
    start = min(days[i] for i in rows) - hi
    s_day, f_day = defaultdict(list), defaultdict(list)
    for i, d in days.items():
        if d >= start - hi:
            m = matches[i]
            (f_day if m["fs"] else s_day)[(m["tour"], d)].append(i)
    return days, rows, s_day, f_day


def _unique_copy(matches: list[dict], i: int, days: dict, s_day: dict, f_day: dict) -> int | None:
    """Рядок Sackmann, копією якого може бути рядок імпорту i, лише однозначно: у вікні FS_COPY_DAYS рядка i рівно
    один рядок Sackmann цієї пари, а в його вікні — лише рядок імпорту i цієї пари (будь-який рахунок і порядок імен,
    same_player). Інакше None."""
    lo, hi = FS_COPY_DAYS
    m, d = matches[i], days[i]
    js = [j for d2 in range(d - hi, d + lo + 1) for j in s_day.get((m["tour"], d2), ()) if _same_pair(m, matches[j])]
    if len(js) != 1:
        return None
    s, d2 = matches[js[0]], days[js[0]]
    ks = [k for d3 in range(d2 - lo, d2 + hi + 1) for k in f_day.get((m["tour"], d3), ()) if _same_pair(s, matches[k])]
    return js[0] if ks == [i] else None


def _reordered_copies(matches: list[dict], taken: set[int]) -> dict[int, int]:
    """Рішення власника 11.12.2026: рядок імпорту, що повторює матч Sackmann з тими самими сетами в іншому порядку
    (BJK Cup 22.11.2026: TML 'Bandecchi — Chanta 7-5 6-3', Cito '6-3 7-5'). Та сама переможниця, той самий набір сетів
    (з повторами), вікно FS_COPY_DAYS і лише однозначні (_unique_copy), рядки з taken (копії _set_copies,
    _ret_copies) не беруться. -> {рядок імпорту: рядок Sackmann}."""
    lo, hi = FS_COPY_DAYS
    days, rows, s_day, f_day = _day_index(matches, lambda m: m["fs"] and m["sets"])
    idx = defaultdict(list)
    for (tour, _d), js in s_day.items():
        for j in js:
            if matches[j]["sets"]:
                idx[(tour, tuple(sorted(matches[j]["sets"])))].append(j)
    out = {}
    for i in rows:
        m = matches[i]
        if i in taken:
            continue
        hit = [j for j in idx.get((m["tour"], tuple(sorted(m["sets"]))), ())
               if matches[j]["sets"] != m["sets"] and -lo <= days[i] - days[j] <= hi and _same_side(m, matches[j])]
        if len(hit) == 1 and _unique_copy(matches, i, days, s_day, f_day) == hit[0]:
            out[i] = hit[0]
    return out


FS_TWIN_DAYS = 3        # копія імпорт-імпорт: в обох рядках день матчу (часовий пояс, перенос) — до ±3 днів


def _twin_key(m: dict) -> tuple | None:
    """Чим мають збігтися копії імпорт-імпорт: рахунок по сетах; RET і недограні (sets обнулено) — лише позначка."""
    return ("sets", tuple(m["sets"])) if m["sets"] else ("ret",) if m["ret"] else None


def _twin_rank(m: dict) -> tuple:
    """Який рядок копії імпорт-імпорт лишається (більший): пізніший день (результат не потрапляє в рейтинги раніше,
    ніж каже будь-яке з джерел), далі — з раундом ('Q' для кваліфікації), з відомим рівнем, з рейтингами."""
    return (_day(m["date"]) or 0, bool(m["rd"]), m["lvl"] not in ("S", "WTA", ""),
            (m["wr"] is not None) + (m["lr"] is not None))


def _fs_neighbours(matches: list[dict]) -> dict[int, set[int]]:
    """Рядок імпорту -> рядки імпорту ІНШИХ файлів того ж туру з тією самою парою (будь-який рахунок і порядок імен,
    same_player) у межах ±FS_TWIN_DAYS. Кандидати — за спільним словом імені (same_player без нього — ні)."""
    days = {i: d for i, m in enumerate(matches) if m["fs"] for d in [_day(m["date"])] if d is not None}
    words: dict[str, set[str]] = {}

    def ws(x: str) -> set[str]:
        if x not in words:
            words[x] = _toks(x)[0] or {x}
        return words[x]
    idx = defaultdict(set)
    for i, d in days.items():
        m = matches[i]
        for t in ws(m["w"]) | ws(m["l"]):
            idx[(m["tour"], d, t)].add(i)
    out = {}
    for i, d in days.items():
        m = matches[i]
        near = {j for d2 in range(d - FS_TWIN_DAYS, d + FS_TWIN_DAYS + 1) for t in ws(m["w"])
                for j in idx.get((m["tour"], d2, t), ())}
        out[i] = {j for j in near if matches[j].get("src") != m.get("src") and _same_pair(m, matches[j])}
    return out


def _fs_twins(matches: list[dict]) -> dict[int, int]:
    """Рішення власника 11.12.2026: той самий матч у двох файлах імпорту (Apify 'Lacinova A.', Cito 'Adelina
    Lachinova' — після злиття імен однакові; same_player теж). Копія: різні файли _fs_, та сама переможниця, той
    самий рахунок по сетах (RET — обидва RET, як _ret_copies), дні в межах ±FS_TWIN_DAYS; лише однозначні — у рядка
    рівно один сусід (_fs_neighbours), у сусіда — лише цей рядок. Лишається більший за _twin_rank (нічия — рядок із
    файлу, ранішого за назвою). -> {рядок, що відкидається: рядок, що лишається}."""
    nb = _fs_neighbours(matches)
    out = {}
    for i, js in nb.items():
        if len(js) != 1:
            continue
        j = next(iter(js))
        a, b = matches[i], matches[j]
        if i > j or nb.get(j) != {i} or not _same_side(a, b) or _twin_key(a) is None or _twin_key(a) != _twin_key(b):
            continue
        ra, rb = _twin_rank(a), _twin_rank(b)
        keep_a = ra > rb or (ra == rb and a.get("src", "") <= b.get("src", ""))
        out.update({j: i} if keep_a else {i: j})
    return out


def _copy_note(matches: list[dict], drop: dict[int, int]) -> list[tuple]:
    """Для звіту merge_copies: [(дата, переможниця, суперниця, файл відкинутого рядка, файл того, що лишився)]."""
    return sorted((matches[i]["date"], matches[i]["w"], matches[i]["l"], matches[i].get("src", ""),
                   matches[j].get("src", "")) for i, j in drop.items())


def _drop_copies(matches: list[dict]) -> tuple[int, list[tuple], list[tuple]]:
    """Відсів копій матчів на місці: спершу імпорт-імпорт (_fs_twins: інакше рядок Sackmann забрав би одну з двох
    копій імпорту, а друга лишилась би), потім імпорт проти Sackmann — завершені (_set_copies), RET (_ret_copies),
    той самий набір сетів в іншому порядку (_reordered_copies). -> (копій Sackmann з тим самим рахунком і RET,
    приклади _copy_note імпорт-імпорт, приклади з іншим порядком сетів)."""
    tw = _fs_twins(matches)
    twins = _copy_note(matches, tw)
    if tw:
        matches[:] = [m for i, m in enumerate(matches) if i not in tw]
    same = _set_copies(matches) | _ret_copies(matches)
    ro = _reordered_copies(matches, same)
    reordered = _copy_note(matches, ro)
    if same or ro:
        matches[:] = [m for i, m in enumerate(matches) if i not in same and i not in ro]
    return len(same), twins, reordered


def _drop_exact(matches: list[dict]) -> int:
    """Лише повний збіг полів матчу з ID турніру та первинним рахунком. Перевіряємо в межах дати."""
    seen, day, write = set(), None, 0
    for m in matches:
        if m["date"] != day:
            day = m["date"]
            seen.clear()
        # Імпорт перевіряє _fs_twins окремо, з контролем неоднозначних збігів.
        if not m.get("fs") and m.get("tid") and m.get("score_raw"):
            key = (m["tour"], m["tid"], m["rd"], m["w"], m["l"], m["score_raw"], m["surface"],
                   m["bo"], m["lvl"], m["itf"], m["wr"], m["lr"], m["date_precision"], m["fs"])
            if key in seen:
                continue
            seen.add(key)
        matches[write] = m
        write += 1
    removed = len(matches) - write
    del matches[write:]
    return removed


def merge_copies(matches: list[dict], wo: list | None = None, links: name_links.Links | None = None) -> dict:
    """Рішення власника 09.12.2026, для build (після відсічки until, тож рахунки й пари — лише з того, що лишилось).
    0) _rename_linked (рішення власника 11.12.2026): написання, яке власник підтвердив командою name-link
    (name_links.csv, same), стає написанням бази: 'Kokotuha D.' -> 'Dominika Kokotukha', і в W/O. Першим: інакше копія
    Sackmann і імпорту під двома написаннями не відсіялась би (same_player їх не пов'язує). links — рішення (None: із
    файлу; зіпсований файл — попередження і без цих склеєнь).
    1) _rename_rotations: 'Mushika Mio' 4 -> 'Mio Mushika' 214 (10 пар на базі 09.12.2026), і в W/O.
    2) _drop_copies: спершу копії імпорт-імпорт (_fs_twins, рішення власника 11.12.2026: Apify і Cito під різними
    написаннями — після етапів 0–1 однакові). Потім рядок імпорту (_fs_), що повторює матч бази Sackmann, відкидається
    (≈ 74: сезонний файл з'явився після імпорту тих самих матчів). RET і недограні (sets обнулено) — лише однозначні,
    без рахунку (_ret_copies; 3 на базі 09.12.2026; окреме рішення власника 09.12.2026). Ті самі сети в іншому порядку —
    лише однозначні (_reordered_copies, рішення власника 11.12.2026).
    W/O копії не відсіюються (на базі 09.12.2026 їх 0; список wo — без позначки _fs_ і файлу).
    3) _rename_abbrev (після 1 і 2, на вже злитих іменах без копій): 'Mediorreal A. V.' 4 -> 'Valentina Mediorreal
    Arias' 55, і в W/O.
    Змінює matches і wo на місці. -> {"renamed": [(старе, нове)], "abbrev": [(старе, нове)], "fs_copies": відкинуто
    копій Sackmann з тим самим рахунком і RET, "fs_twins": [копії імпорт-імпорт], "fs_reordered": [копії Sackmann з
    іншим порядком сетів] (обидва — (дата, переможниця, суперниця, файл відкинутого, файл того, що лишився)),
    "linked": [(X, кінцеве ім'я після всіх етапів)], "linked_skipped": [(X, Y, причина)],
    "linked_same_day": [(X, Y, спільні дати)]}."""
    exact = _drop_exact(matches)
    lk = _links_or_none() if links is None else links
    ln, ln_skip, ln_day = _rename_linked(_name_stats(matches), lk) if lk is not None and lk.pairs else ({}, [], [])
    _apply_renames(matches, wo, ln)
    ren = _rename_rotations(_name_stats(matches))
    _apply_renames(matches, wo, ren)
    n_copies, twins, reordered = _drop_copies(matches)
    ab = _rename_abbrev(_name_stats(matches))
    _apply_renames(matches, wo, ab)
    fin = {x: ab.get(ren.get(t, t), ren.get(t, t)) for x, t in ln.items()}     # Y могла злитись і на етапах 1–3
    return {**({"exact": exact} if exact else {}), "renamed": sorted(ren.items()), "abbrev": sorted(ab.items()),
            "fs_copies": n_copies,
            "fs_twins": twins, "fs_reordered": reordered, "linked": sorted(fin.items()), "linked_skipped": ln_skip,
            "linked_same_day": _real_same_day(ln_day, twins + reordered)}


def _real_same_day(same_day: list, dropped: list) -> list:
    """Пари name-link з матчами в один день без днів, у які зв'язана гравчиня мала лише копію одного матчу (її відсіяв
    _drop_copies: 'Lacinova A.' і 'Adelina Lachinova' — той самий матч з Apify і Cito). dropped: (дата, w, l, …)."""
    gone = {(d, n) for d, w, l_, *_rest in dropped for n in (w, l_)}
    out = []
    for x, t, days in same_day:
        left = [d for d in days if (d, t) not in gone]
        if left:
            out.append((x, t, left))
    return out


def merge_map(matches: list[dict]) -> dict[str, str]:
    """{старе ім'я: нове} злиття merge_copies на копіях жіночих рядків (matches не змінюються) — те саме, що build
    пише в model.json core.merged, якщо база й name_links.csv відтоді не змінились."""
    st = merge_copies([dict(m) for m in matches if m["tour"] == "W"])
    return dict(st["renamed"] + st["abbrev"] + st["linked"])


def result_index(matches: list[dict], since: int, known: dict | None = None) -> dict[frozenset, list[dict]]:
    """Жіночі матчі від since: пара імен -> матчі. Журнали пишуть ім'я, як його знайшло зіставлення: до злиття
    сирим ('Mediorreal A. V.'), після — злитим ('Valentina Mediorreal Arias'), а сира база лишається сирою. Тож матч
    злитої гравчині лежить і під сирою парою, і під злитою (копія рядка зі злитими w/l: сторону фаворитки шукають за
    іменем). known — карта з model.json, за якою писались журнали: свіжа карта її доповнює, але не скасовує (злиття
    може зникнути з новими даними, а рядки журналу вже записані злитим іменем)."""
    ren = dict(known or {})
    ren.update(merge_map(matches))
    res: dict[frozenset, list[dict]] = defaultdict(list)
    for m in matches:
        if m["tour"] == "W" and m["date"] >= since:
            res[frozenset((m["w"], m["l"]))].append(m)
            w, l_ = ren.get(m["w"], m["w"]), ren.get(m["l"], m["l"])
            if (w, l_) != (m["w"], m["l"]):
                res[frozenset((w, l_))].append(dict(m, w=w, l=l_, _of=id(m), _raw=(m["w"], m["l"])))
    return res


def load_training(wo_out: list | None = None) -> list[dict]:
    """База для бектестів і калібрувань: load_matches + merge_copies (без них копія Sackmann, датована понеділком, оновлює
    рейтинги раніше, ніж прогнозується та сама гра з імпорту). Імена зливаються за кількостями всієї бази — це
    тотожність гравчині, не результат. model.build робить те саме, але після відсічки until."""
    wo = [] if wo_out is None else wo_out
    ms = load_matches(wo_out=wo)
    merge_copies(ms, wo)
    return ms


def base_problems(report: dict, data_dir: str | None = None) -> tuple[list[str], list[str]]:
    """Цілісність бази перед build за звітом load_matches(report=…) -> (помилки, попередження).
    Помилка — CSV без колонок NEED_COLS (load_matches мовчки пропустив би його цілком). Попередження — файл без жодного рядка;
    відкинуто як биті понад 1 % рядків файлу (≥ 5); недописані *.part / *.tmp у data/ (обірваний запис)."""
    errs, warns = [], []
    for name, (n, bad, miss) in sorted(report.items()):
        if miss:
            errs.append(f"{name}: немає колонок {', '.join(miss)}")
        elif n == 0:
            warns.append(f"{name}: жодного рядка")
        elif bad >= 5 and bad > 0.01 * n:
            warns.append(f"{name}: відкинуто {bad} з {n} рядків (немає дати чи імені)")
    left = sorted(os.path.basename(p) for ext in ("*.part", "*.tmp") for p in glob.glob(os.path.join(data_dir or DATA_DIR, ext)))
    if left:
        warns.append("недописані файли в data/ (обірваний запис; база їх не читає): " + ", ".join(left[:5])
                     + (f" і ще {len(left) - 5}" if len(left) > 5 else ""))
    return errs, warns

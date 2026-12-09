"""База Sackmann: завантаження, розбір рахунку, читання матчів."""
import csv, datetime, glob, os, re, urllib.request, urllib.error, urllib.parse
from collections import Counter, defaultdict

from .config import DATA_DIR, ROUND_ORDER, SOURCES, SURFACES
from .util import _days, atomic_new_csv, atomic_write, name_rotations, same_player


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
        tour = "W" if os.path.basename(path).startswith("wta") else "M"
        fs = "_fs_" in os.path.basename(path)          # імпорт із Flashscore: дата матчу точна, а не тиждень турніру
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
                rows.append({
                    "date": date, "surface": _surface(r.get("surface")), "w": w, "l": l, "tour": tour,
                    "wr": _num(r.get("winner_rank")), "lr": _num(r.get("loser_rank")),
                    "ret": "RET" in score, "total": ps[0] if ps else None,
                    "bo": int(_num(r.get("best_of")) or 3),
                    "gw": pg[0] if pg else None, "gl": pg[1] if pg else None,
                    "sets": parse_sets(score, mtb),
                    "rd": (r.get("round") or "").strip().upper(), "fs": fs,
                    "itf": itf, "lvl": _lvl_of(lv, tn), "tid": (r.get("tourney_id") or "").strip(),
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


def _rename_rotations(matches: list[dict]) -> dict:
    """Ім'я з іншим порядком слів -> варіант з більшою кількістю жіночих матчів, якщо ознак двох різних людей немає:
    вони не грали одна з одною і не мають матчів в один день. Лише якщо в ОБОХ записів є матч за останні 5 років бази:
    старі розколи прогнозам не шкодять, а впевненості менше ('Li Na', 1 матч 2016, — не чемпіонка 'Na Li', що завершила
    2014; повернення після перерви, як у Soboleva 2024 -> 2026, датами від цього не відрізнити). Нічия — не чіпаємо."""
    n, met, days = Counter(), set(), defaultdict(set)
    for m in matches:
        if m["tour"] == "W":
            n[m["w"]] += 1; n[m["l"]] += 1
            met.add(frozenset((m["w"], m["l"])))
            days[m["w"]].add(m["date"]); days[m["l"]].add(m["date"])
    low = {}
    for k in sorted(n):
        low.setdefault(k.lower(), k)
    today = int(datetime.date.today().strftime("%Y%m%d"))                   # бита дата з майбутнього не зсуває межу
    last = max((d for v in days.values() for d in v), default=0)
    recent = min(last, today) - 50000                                      # РРРРММДД: 5 років до кінця бази
    ren = {}
    for x in n:
        alts = {low.get(r.lower()) for r in name_rotations(x)} - {None, x}
        best = max(alts, key=lambda a: (n[a], a), default=None)        # (кількість, ім'я): однаково при кожному запуску
        if best is not None and n[best] > n[x] and frozenset((x, best)) not in met and not days[x] & days[best] \
                and max(days[x]) >= recent and max(days[best]) >= recent:     # обидві: нова 'Li Na' — не 'Na Li' 2014
            ren[x] = best
    return ren


def _drop_fs_copies(matches: list[dict]) -> list[dict]:
    """Рядки імпорту, що повторюють матч бази Sackmann: той самий тур і рахунок по сетах, день у вікні FS_COPY_DAYS,
    обидві сторони — те саме ім'я або same_player. Кожен рядок Sackmann забирає не більше одного рядка імпорту
    (найближчого за днем): пара могла зіграти з тим самим рахунком і наступного тижня."""
    lo, hi = FS_COPY_DAYS
    fs = [(i, d) for i, m in enumerate(matches) if m["fs"] and m["sets"] for d in [_day(m["date"])] if d is not None]
    if not fs:
        return matches
    start = min(d for _, d in fs) - hi
    idx = defaultdict(list)
    for j, m in enumerate(matches):
        if not m["fs"] and m["sets"]:
            d = _day(m["date"])
            if d is not None and d >= start:
                idx[(m["tour"], tuple(m["sets"]))].append((d, j))
    same = lambda a, b: a == b or same_player(a, b)
    pairs = []
    for i, d in fs:
        m = matches[i]
        for d2, j in idx.get((m["tour"], tuple(m["sets"])), ()):
            if -lo <= d - d2 <= hi and same(m["w"], matches[j]["w"]) and same(m["l"], matches[j]["l"]):
                pairs.append((abs(d - d2), i, j))
    drop, used = set(), set()
    for _, i, j in sorted(pairs):
        if i not in drop and j not in used:
            drop.add(i); used.add(j)
    return [m for i, m in enumerate(matches) if i not in drop]


def merge_copies(matches: list[dict], wo: list | None = None) -> dict:
    """Рішення власника 09.12.2026, для build (після відсічки until, тож рахунки й пари — лише з того, що лишилось).
    1) _rename_rotations: 'Mushika Mio' 4 -> 'Mio Mushika' 214 (11 пар на базі 09.12.2026), і в W/O.
    2) _drop_fs_copies: рядок імпорту (_fs_), що повторює матч бази Sackmann, відкидається (≈ 74: сезонний файл з'явився
    після імпорту тих самих матчів). RET (parse_sets -> None) і W/O копії не відсіюються.
    Змінює matches і wo на місці. -> {"renamed": [(старе, нове)], "fs_copies": відкинуто рядків}."""
    ren = _rename_rotations(matches)
    for m in matches:
        if m["tour"] == "W" and (m["w"] in ren or m["l"] in ren):
            m["w"], m["l"] = ren.get(m["w"], m["w"]), ren.get(m["l"], m["l"])
    if wo is not None and ren:
        wo[:] = [(d, ren.get(w, w), ren.get(l_, l_), t) if t == "W" else (d, w, l_, t) for d, w, l_, t in wo]
    keep = _drop_fs_copies(matches)
    st = {"renamed": sorted(ren.items()), "fs_copies": len(matches) - len(keep)}
    matches[:] = keep
    return st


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

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
import_wta.py - матчі WTA 2026 у data/ як історія (рішення власника 08.12.2026). Без мережі й платних сервісів.

  python tools/import_wta.py tml --tml ZIP_АБО_CSV [--from 20260601] [--to 20261208] [--yes]
      TennisMyLife 2026_wta.csv (основна сітка WTA, формат Sackmann, дата — початок турніру)
      -> новий data/wta_matches_tml_2026.csv (шапка як у data/wta_matches_2026.csv)
  python tools/import_wta.py season --season 2026-wta-season.csv --tml ZIP_АБО_CSV [--from …] [--to …] [--yes]
      сезонний файл (кваліфікації, WTA 125, точні дати) -> import-flashscore (тег fs_wta, data/.fs_seen)

Порядок: tml --yes -> build -> season --yes -> build (season зіставляє скорочені імена з model.json).
Без --yes лише друкує, скільки й чого буде додано, і нічого не пише.
Рівні: TML '250'/'500'/'1000'/'G' -> I/P/PM/G, інші нецифрові ('D', 'F', …) — як є; сезон 'WTA Chall' -> C,
'WTA Tour' -> рівень турніру з TML (за спільними гравчинями й датою), якщо це I/P/PM/G, інакше P.
Рядок, який load_matches вважав би ITF (рівень з цифри, 'S', 'W<цифра>' або назва 'W15 …'), не пишеться.
Дублі проти бази: пара ±10 днів (як в імпорті); точна дата проти тижня турніру — вікно -8…+16 днів (після 10 днів —
лише з тим самим рахунком); інше написання імен — той самий рахунок і схожі імена (util.same_player).
"""
import argparse
import bisect
import csv
import datetime as dt
import io
import os
import re
import sys
import zipfile
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from itfbot import data, model  # noqa: E402
from itfbot.integrations import flashscore as fs  # noqa: E402
from itfbot.util import _LATIN, _ascii, _days, same_player  # noqa: E402

TML_LEVELS = {"250": "I", "500": "P", "1000": "PM", "G": "G"}
TML_FILE = "wta_matches_tml_2026.csv"
HEADER_FROM = "wta_matches_2026.csv"
SEASON_TAG = "fs_wta"
MAX_UNRESOLVED = 0.30            # частка скорочених імен, що лишились нез'ясованими: вище — season --yes не пише


def would_be_itf(level: str, name: str) -> bool:
    """Ознака ITF, як у data.load_matches до 09.12.2026: 'S' — завжди ITF. load_matches тепер читає 'S' з назвою без
    'W<число>' як WTA; тут лишено ширшу (обережнішу) ознаку: рядок TML, що міг би бути ITF, як WTA не імпортується."""
    lv, tn = (level or "").strip(), (name or "").strip()
    return lv[:1].isdigit() or lv == "S" or (lv[:1] == "W" and lv[1:2].isdigit()) or (tn[:1] == "W" and tn[1:2].isdigit())


def tml_level(level: str, name: str) -> str | None:
    """Рівень TML -> код бази; None, якщо рядок вийшов би ITF або рівня немає."""
    lv = (level or "").strip()
    out = TML_LEVELS.get(lv, lv)
    return None if not out or would_be_itf(out, name) else out


def _fold(s: str) -> str:
    return _ascii(s).lower().translate(_LATIN)


def _squash(s: str) -> str:
    return re.sub(r"[^a-z]", "", _fold(s))


def read_tml(path: str, member: str = "2026_wta.csv") -> list[dict]:
    if path.lower().endswith(".zip"):
        with zipfile.ZipFile(path) as z, z.open(member) as f:
            return list(csv.DictReader(io.TextIOWrapper(f, encoding="utf-8", newline="")))
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _sets_of(score: str):
    """Рахунок з боку переможниці -> кортеж сетів; 'W/O' для неявки; None, якщо не дограно."""
    if "W/O" in score:
        return "W/O"
    s = data.parse_sets(score)
    return tuple(s) if s else None


class Base:
    """Жіночі матчі бази для відсіву дублів."""

    def __init__(self) -> None:
        wo: list = []
        self.pairs: dict = defaultdict(list)          # frozenset(пара) -> [(день, точна дата?, сети)]
        self.by_sets: dict = defaultdict(list)        # сети -> [(день, точна?, переможниця, суперниця)], за днем
        self.by_day: dict = defaultdict(list)         # день -> [(точна?, переможниця, суперниця)]
        for m in data.load_matches(wo):
            if m["tour"] != "W":
                continue
            day, sets = _days(m["date"]), tuple(m["sets"]) if m["sets"] else None
            self.pairs[frozenset((m["w"], m["l"]))].append((day, m["fs"], sets))
            self.by_day[day].append((m["fs"], m["w"], m["l"]))
            if sets and not m["ret"]:
                self.by_sets[sets].append((day, m["fs"], m["w"], m["l"]))
        for d, w, l, tour in wo:
            if tour == "W":
                self.pairs[frozenset((w, l))].append((_days(d), None, "W/O"))
                self.by_day[_days(d)].append((None, w, l))
        for v in self.by_sets.values():
            v.sort()
        self.days = {k: [x[0] for x in v] for k, v in self.by_sets.items()}
        self.folded: dict = defaultdict(set)          # ім'я без регістру, діакритики, пробілів і дефісів -> написання
        for p in self.pairs:
            for nm in p:
                self.folded[_squash(nm)].add(nm)

    def canon(self, name: str) -> str:
        """Написання бази для того самого імені ('Caty McNally' -> 'Caty Mcnally', 'Xinyu Wang' -> 'Xin Yu Wang'),
        якщо воно одне; інакше ім'я як є."""
        got = self.folded.get(_squash(name), set())
        return next(iter(got)) if len(got) == 1 else name

    @staticmethod
    def _close(day: int, exact: bool, bday: int, bexact, same_sets: bool, fuzzy: bool = False) -> bool:
        dd = day - bday
        if bexact is None:                                 # W/O бази: вид дати невідомий — найширше вікно
            return -10 <= (dd if exact else -dd) <= 16
        if bexact == exact:                                # однаковий вид дати
            return abs(dd) <= (3 if fuzzy else 10)
        if not exact:
            dd = -dd                                       # dd = точний день - перший день турніру
        return -8 <= dd <= 16 and (fuzzy or dd <= 10 or same_sets)

    def dup(self, day: int, exact: bool, w: str, l: str, sets) -> str | None:
        for bday, bexact, bsets in self.pairs.get(frozenset((w, l)), ()):
            if self._close(day, exact, bday, bexact, sets is not None and sets == bsets):
                return "пара"
        if not isinstance(sets, tuple):                   # RET / W/O: рахунок не порівняти — лише схожі імена й дата
            for bday in range(day - 16, day + 17):
                for bexact, bw, bl in self.by_day.get(bday, ()):
                    if self._close(day, exact, bday, bexact, False, fuzzy=True) and same_player(w, bw) \
                            and same_player(l, bl):
                        return "інше написання"
            return None
        lst, days = self.by_sets.get(sets, ()), self.days.get(sets, [])
        for i in range(bisect.bisect_left(days, day - 16), bisect.bisect_right(days, day + 16)):
            bday, bexact, bw, bl = lst[i]
            if self._close(day, exact, bday, bexact, True, fuzzy=True) and same_player(w, bw) and same_player(l, bl):
                return "інше написання"
        return None


def _report(title: str, rows: list[tuple[str, str, bool]]) -> None:
    """rows: (місяць РРРРММ, рівень, кваліфікація?)."""
    print(f"{title}: {len(rows)}")
    if not rows:
        return
    print("  за місяцями:", ", ".join(f"{k} {v}" for k, v in sorted(Counter(r[0] for r in rows).items())))
    print("  за рівнями: ", ", ".join(f"{k} {v}" for k, v in sorted(Counter(r[1] for r in rows).items())))
    q = sum(1 for r in rows if r[2])
    print(f"  кваліфікація {q}, основна сітка {len(rows) - q}")
    lv_q = Counter((r[1], r[2]) for r in rows)
    print("  рівень: кваліфікація / основа:", ", ".join(f"{lv} {lv_q[(lv, True)]}/{lv_q[(lv, False)]}"
                                                       for lv in sorted({r[1] for r in rows})))


# ---------- TML ----------
def tml_rows(a, base: Base, header: list[str]) -> tuple[list[list], Counter, list]:
    st, out, rep, seen = Counter(), [], [], set()
    for r in read_tml(a.tml, a.member):
        st["усього в TML"] += 1
        try:
            d = int(r.get("tourney_date") or "")
        except ValueError:
            st["без дати"] += 1
            continue
        if not a.date_from <= d <= a.date_to:
            continue
        st["у вікні дат"] += 1
        w, l = (r.get("winner_name") or "").strip(), (r.get("loser_name") or "").strip()
        if not w or not l:
            st["без імені"] += 1
            continue
        cw, cl = base.canon(w), base.canon(l)
        for old, new in ((w, cw), (l, cl)):
            if old != new:
                st[f"{old} -> {new}"] += 1
        w, l = cw, cl
        lv = tml_level(r.get("tourney_level", ""), r.get("tourney_name", ""))
        if lv is None:
            st[f"рівень {r.get('tourney_level')!r}: вийшов би ITF — пропущено"] += 1
            continue
        score = (r.get("score") or "").strip()
        key = (frozenset((w, l)), d, score)
        if key in seen:
            st["повтор у файлі"] += 1
            continue
        why = base.dup(_days(d), False, w, l, _sets_of(score))
        if why:
            st[f"дубль бази ({why})"] += 1
            continue
        seen.add(key)
        row = dict(r, tourney_level=lv, winner_name=w, loser_name=l)
        out.append([row.get(h, "") or "" for h in header])
        rep.append((str(d)[:6], lv, False))
    return out, st, rep


def tml_cmd(a) -> int:
    hp = os.path.join(data.DATA_DIR, HEADER_FROM)
    if not os.path.exists(hp):
        sys.exit(f"Немає {hp}: шапку беру звідти")
    with open(hp, newline="", encoding="utf-8") as f:
        header = next(csv.reader(f))
    rows, st, rep = tml_rows(a, Base(), header)
    print("TML:", ", ".join(f"{k} {v}" for k, v in st.items()))
    _report("Буде додано з TML" if not a.yes else "Додається з TML", rep)
    if not a.yes or not rows:
        print("Нічого не записано" + ("" if rows else " (нових матчів немає)") + ".")
        return 0
    n = 0
    while True:
        name = TML_FILE if n == 0 else TML_FILE.replace(".csv", f"_{n}.csv")
        if not os.path.exists(os.path.join(data.DATA_DIR, name)):
            try:
                path = data.write_history_csv(name, header, rows)
                break
            except FileExistsError:
                pass
        n += 1
    print("Записано:", path, f"({len(rows)} матчів). Далі: python itf_bot.py build")
    return len(rows)


# ---------- сезонний файл ----------
def warsaw_date(ts: int) -> dt.date:
    """День за Варшавою (CET/CEST, правило ЄС) без tzdata: на Windows zoneinfo може не мати бази поясів."""
    u = dt.datetime.fromtimestamp(ts, dt.timezone.utc)

    def last_sunday(month: int) -> dt.datetime:
        d = dt.datetime(u.year, month, 31, 1, tzinfo=dt.timezone.utc)
        return d - dt.timedelta(days=(d.weekday() + 1) % 7)

    off = 2 if last_sunday(3) <= u < last_sunday(10) else 1
    return (u + dt.timedelta(hours=off)).date()


def _group(tournament: str) -> str:
    return re.sub(r"\s+-\s+Qualification", "", tournament).strip()


def _surnames(name: str) -> set[str]:
    sur, ini = fs._fs_parse_name(name)
    return {_fold(sur)} if ini else set()


_STOP = {"wta", "open", "women", "chall", "qualification", "indoor", "finals", "play", "offs", "group", "world"}


def _words(name: str) -> set[str]:
    return {w for w in re.split(r"[^a-z]+", _fold(name)) if len(w) >= 4 and w not in _STOP}


def _tml_tourneys(tml: list[dict]) -> list[dict]:
    tt: dict = {}
    for r in tml:
        try:
            d = _days(int(r["tourney_date"]))
        except (KeyError, ValueError):
            continue
        t = tt.setdefault(r.get("tourney_id") or r.get("tourney_name"),
                          {"day": d, "lv": r.get("tourney_level", ""), "name": r.get("tourney_name", ""),
                           "sur": set(), "players": set()})
        t["day"] = min(t["day"], d)
        for nm in (r.get("winner_name") or "", r.get("loser_name") or ""):
            toks = _fold(nm).split()
            t["players"].add(nm)
            t["sur"] |= {" ".join(toks[k:]) for k in range(1, len(toks))}
    return list(tt.values())


def tour_levels(season: list[dict], tml: list[dict]) -> dict[str, tuple[str, str, int, int]]:
    """Турнір сезону 'WTA Tour' -> (рівень, назва TML, спільних прізвищ, прізвищ турніру). Кандидати — турніри TML, що
    почалися не раніше ніж за 14 днів до першого матчу і не пізніше за останній; спільних прізвищ щонайменше 4.
    Спершу ті, у назві яких є слово назви сезону ('Livesport Prague Open' -> 'Prague'), далі — більша частка спільних
    (від меншого з двох складів: великий турнір поруч не перебиває малий, Monterrey проти US Open). Інакше P."""
    tt = _tml_tourneys(tml)
    groups: dict = {}
    for r in season:
        g = groups.setdefault(_group(r["tournament"]), {"days": [], "sur": set()})
        g["days"].append(r["_day"])
        g["sur"] |= _surnames(r["home_name"]) | _surnames(r["away_name"])
    out = {}
    for name, g in groups.items():
        lo, hi, words = min(g["days"]) - 14, max(g["days"]), _words(name)
        cands = []
        for t in tt:
            hit = len(g["sur"] & t["sur"])
            if lo <= t["day"] <= hi and hit >= 4:
                cands.append(((bool(words & _words(t["name"])), hit / max(1, min(len(g["sur"]), len(t["players"])))),
                              hit, t))
        if not cands:
            out[name] = ("P", "—", 0, len(g["sur"]))
            continue
        _, hit, t = max(cands, key=lambda x: x[0])
        out[name] = (TML_LEVELS.get(t["lv"]) or "P", t["name"], hit, len(g["sur"]))
    return out


def expand_name(name: str, names: set, idx: dict) -> str:
    """Скорочення, яких не розуміє імпорт: 'Friedsam A-L.' / 'Goenadi M.S.' -> окремі ініціали; 'Wang Xin.' /
    'Pliskova Ka.' -> повне ім'я, якщо в базі рівно одна гравчиня з таким початком імені; 'Huang Yujia' -> 'Yujia Huang',
    якщо так записано в базі."""
    toks = name.split()
    if len(toks) < 2:
        return name
    last = toks[-1]
    m2 = re.fullmatch(r"([^\W\d_])\.?-([^\W\d_])\.?", last) or re.fullmatch(r"([^\W\d_])\.([^\W\d_])\.?", last)
    if m2:
        return " ".join(toks[:-1] + [m2.group(1) + ".", m2.group(2) + "."])
    m3 = re.fullmatch(r"([^\W\d_]{2,4})\.", last)
    if m3:
        pre = _fold(m3.group(1))
        cands = {c[0] for c in fs._fs_cands(idx, " ".join(toks[:-1]).lower(), [pre[0]])
                 if _fold(c[2][0]).startswith(pre)}
        return cands.pop() if len(cands) == 1 else name
    if not fs._fs_parse_name(name)[1] and name not in names:
        rev = " ".join(toks[1:] + toks[:1])
        if rev in names:
            return rev
    return name


def _women_index():
    if not os.path.exists(fs.MODEL_FILE):
        sys.exit("model.json немає: спершу python itf_bot.py build (після tml --yes)")
    elo, _, pt = fs.load_model()
    if model._CORE_RAW:
        fs._FS_LAST.update({"day": model._CORE_RAW["state"]["day"],
                            "last": {p: pr[2] for p, pr in model._CORE_RAW["state"]["prof"].items()}})
    recent = [n for n in elo.n if pt.get(n) in (None, "W") and not fs._fs_parse_name(n)[1]
              and (not fs._FS_LAST or fs._FS_LAST["day"] - fs._FS_LAST["last"].get(n, 0) <= 730)]
    return set(elo.n), fs._fs_index(elo, pt, "W"), recent


def loose_resolve(name: str, recent: list[str]) -> str | None:
    """Запасне зіставлення скорочення, якого не з'ясував імпорт ('Ruse G.' -> 'Elena Gabriela Ruse', 'Maristany G.' ->
    'Guiomar Maristany Zuleta De Reales'): рівно одна гравчиня з повним ім'ям, що грала за 2 останні роки бази, схожа
    за util.same_player. Кілька або жодної -> None (ім'я лишається скороченим)."""
    got = [c for c in recent if same_player(name, c)]
    return got[0] if len(got) == 1 else None


def season_item(r: dict, level: str) -> dict:
    """Рядок сезонного файлу -> матч у форматі імпорту Flashscore (рахунок з боку home, як у Flashscore)."""
    sets = []
    for i in range(1, 6):
        h, w = (r.get(f"home_set_{i}_score") or "").strip(), (r.get(f"away_set_{i}_score") or "").strip()
        if h.isdigit() and w.isdigit():
            sets.append(f"{int(h)}-{int(w)}")
    sf = (r.get("surface") or "").lower()
    return {"isDoubles": False, "status": "finished", "matchId": "tml-season:" + r["match_id"],
            "statusDetail": {"RETIRED": "retired", "WALKOVER": "walkover"}.get(r.get("status_extra", ""), ""),
            "winner": {"1": "home", "2": "away"}[r["winner_code"]], "score": ", ".join(sets),
            "homePlayer": r["home_name"].strip(), "awayPlayer": r["away_name"].strip(),
            "tour": "WTA", "tournamentCategory": "WTA Women - Singles", "tournament": _group(r["tournament"]),
            "date": r["_date"].isoformat(), "surface": "" if "no surface" in sf else sf, "level": level,
            "isQualification": "Qualification" in r["tournament"] or r.get("round") == "Qualifier"}


def _season_filter(a, st: Counter) -> list[dict]:
    with open(a.season, newline="", encoding="utf-8") as f:
        src = list(csv.DictReader(f))
    lo, hi = (dt.date(x // 10000, x // 100 % 100, x % 100) for x in (a.date_from, a.date_to))
    rows = []
    for r in src:
        st["усього в сезоні"] += 1
        try:
            r["_date"] = warsaw_date(int(r["date_timestamp"]))
        except (KeyError, ValueError):
            st["без дати"] += 1
            continue
        if not lo <= r["_date"] <= hi:
            continue
        r["_day"] = r["_date"].toordinal()
        st["у вікні дат"] += 1
        if r.get("status") != "FINISHED" or r.get("status_extra") == "CANCELED" or r.get("winner_code") not in ("1", "2"):
            st["скасовані / без переможниці"] += 1
        elif " - WIC" in r.get("tournament", ""):
            st["візки (WIC)"] += 1
        elif "/" in r.get("home_name", "") + r.get("away_name", ""):
            st["парні"] += 1
        elif r.get("tour_type_human") not in ("WTA Tour", "WTA Chall"):
            st[f"тур {r.get('tour_type_human')!r}"] += 1
        else:
            rows.append(r)
    return rows


def season_plan(a, base: Base, names: set, idx: dict, tml: list[dict], recent: list[str] | tuple = ()):
    """-> (items, статистика, звіт, імена: [(скорочене?, з'ясоване?, як у файлі)], рівні турнірів)."""
    st: Counter = Counter()
    rows = _season_filter(a, st)
    levels = tour_levels([r for r in rows if r["tour_type_human"] == "WTA Tour"], tml)
    seen_path = os.path.join(data.DATA_DIR, ".fs_seen")
    seen = set(open(seen_path).read().split()) if os.path.exists(seen_path) else set()
    items, rep, nm_stats, inner = [], [], [], set()
    for r in rows:
        lv = "C" if r["tour_type_human"] == "WTA Chall" else levels[_group(r["tournament"])][0]
        it = season_item(r, lv)
        if it["matchId"] in seen:
            st["вже імпортовані (.fs_seen)"] += 1
            continue
        side = []
        for key in ("homePlayer", "awayPlayer"):
            raw = it[key]
            it[key] = expand_name(raw, names, idx)
            res = fs._fs_resolve(it[key], idx)[0] if fs._fs_parse_name(it[key])[1] else it[key]
            if res not in names and fs._fs_parse_name(it[key])[1]:
                res = it[key] = loose_resolve(it[key], recent) or it[key]
            side.append((raw, res))
        hres, ares = side[0][1], side[1][1]
        wn, ln = (hres, ares) if it["winner"] == "home" else (ares, hres)
        toks = [t.split("-") for t in it["score"].replace(",", " ").split()]
        sc = tuple((int(x), int(y)) if it["winner"] == "home" else (int(y), int(x)) for x, y in toks)
        if not sc and it["statusDetail"] != "walkover":
            st["без рахунку"] += 1
            continue
        sets = "W/O" if it["statusDetail"] == "walkover" else None if it["statusDetail"] == "retired" else sc
        k_in = (frozenset((wn, ln)), r["_day"])
        why = "повтор у файлі" if k_in in inner else base.dup(r["_day"], True, wn, ln, sets)
        if why:
            st[f"дубль ({why})"] += 1
            continue
        inner.add(k_in)
        items.append(it)
        rep.append((r["_date"].strftime("%Y%m"), lv, it["isQualification"]))
        for raw, res in side:
            # з'ясоване = повне ім'я з бази; скорочене, яке вже є в базі окремим «гравцем» ('Smith A.'), — ні
            ok = res in names and not fs._fs_parse_name(res)[1] and not res.endswith(".")
            nm_stats.append((raw.rstrip().endswith("."), ok, raw))
    return items, st, rep, nm_stats, levels


def _names_report(nm_stats: list) -> float:
    ab = [x for x in nm_stats if x[0]]
    un = [x[2] for x in ab if not x[1]]
    share = len(un) / len(ab) if ab else 0.0
    full_new = Counter(x[2] for x in nm_stats if not x[0] and not x[1])
    print(f"Скорочені імена: {len(ab)}, не з'ясовано {len(un)} ({share:.0%}); гравчинь серед них {len(set(un))}")
    if un:
        print("  приклади:", ", ".join(f"{k} ×{v}" for k, v in Counter(un).most_common(15)))
    if full_new:
        print("  повні імена, яких немає в базі:", ", ".join(f"{k} ×{v}" for k, v in full_new.most_common(10)))
    return share


def season_cmd(a) -> int:
    if not any(os.path.basename(p).startswith("wta_matches_tml_") for p in os.listdir(data.DATA_DIR)):
        print(f"⚠ У data/ немає {TML_FILE}: основна сітка з сезонного файлу піде як нові матчі. Спершу tml --yes і build.")
    names, idx, recent = _women_index()
    tml = read_tml(a.tml, a.member)
    items, st, rep, nm_stats, levels = season_plan(a, Base(), names, idx, tml, recent)
    print("Сезон:", ", ".join(f"{k} {v}" for k, v in st.items()))
    print("Рівні турнірів 'WTA Tour' (турнір -> рівень, турнір TML, спільних прізвищ / прізвищ):")
    for g, (lv, tn, hit, n) in sorted(levels.items()):
        print(f"  {g} -> {lv} ({tn}, {hit}/{n})")
    _report("Буде додано з сезонного файлу", rep)
    share = _names_report(nm_stats)
    if not a.yes or not items:
        print("Нічого не записано" + ("" if items else " (нових матчів немає)") + ".")
        return 0
    if share > a.max_unresolved:
        print(f"Не з'ясовано {share:.0%} скорочених імен (> {a.max_unresolved:.0%}): не пишу. Перевір імена й базу.")
        return 2
    added = fs.import_flashscore_cmd(argparse.Namespace(file=None, items=items, tag=SEASON_TAG, wta_levels=True)) or 0
    print(f"Додано {added} матчів. Далі: python itf_bot.py build")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=["tml", "season"])
    ap.add_argument("--tml", required=True, help="tml-data.zip або 2026_wta.csv")
    ap.add_argument("--member", default="2026_wta.csv", help="файл усередині zip")
    ap.add_argument("--season", help="2026-wta-season.csv (для season)")
    ap.add_argument("--from", dest="date_from", type=int, default=20260601, help="РРРРММДД, включно")
    ap.add_argument("--to", dest="date_to", type=int, default=20261208, help="РРРРММДД, включно")
    ap.add_argument("--max-unresolved", type=float, default=MAX_UNRESOLVED)
    ap.add_argument("--yes", action="store_true", help="записати (без нього — лише план)")
    a = ap.parse_args(argv)
    if a.step == "season" and not a.season:
        ap.error("для season потрібен --season")
    res = tml_cmd(a) if a.step == "tml" else season_cmd(a)
    return res if a.step == "season" else 0


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    sys.exit(main())

"""Імпорт результатів зі скрапера Flashscore і зіставлення скорочених імен."""
import csv, datetime, os, re, sys
from collections import defaultdict
from collections.abc import Iterable

from .. import model
from ..config import DATA_DIR, MODEL_FILE
from ..data import _day, load_matches, parse_sets
from ..model import load_model
from ..util import (_LATIN, _ascii, _truthy, _words_pair_up, atomic_new_csv, atomic_write, journal_lock, load_items, name_rotations,
                    same_player)


def _fs_parse_name(name):
    """'Martinez Puche B.' -> ('martinez puche', ['b']); 'Glaser E. S.' -> ('glaser', ['e', 's'])."""
    toks = name.replace(",", " ").split()
    ini = []
    while len(toks) > 1 and re.match(r"^[^\W\d_]\.?$", toks[-1]):
        ini.insert(0, toks.pop()[0].lower())
    return " ".join(toks).lower(), ini


def _fs_index(elo, pt=None, tour=None):
    """Індекс (прізвище, ініціал) -> гравці. Якщо задано tour, беремо лише гравців цього туру (щоб не плутати жінок і чоловіків)."""
    idx = defaultdict(list)
    for full, n in elo.n.items():
        if pt and tour and pt.get(full) not in (None, tour):
            continue
        toks = full.split()
        if len(toks) < 2:
            continue
        for k in (1, 2, 3):
            if len(toks) > k:
                idx[(" ".join(toks[-k:]).lower(), toks[0][0].lower())].append((full, n, toks))
        for t in toks[1:]:                       # для складених прізвищ: 'Konishi Silva J.' -> 'Julia Konishi Camargo Silva'
            idx[("#", _ascii(t).lower())].append((full, n, toks))
    return idx


def _fs_cands(idx, sur, ini):
    cands = idx.get((sur, ini[0]), [])
    if cands:
        return cands
    toks = [t for t in _ascii(sur).lower().split() if len(t) > 1]
    if len(toks) < 2:
        return []
    lists = [idx.get(("#", t), []) for t in toks]
    if not all(lists):
        return []
    common = set.intersection(*[{c[0] for c in l_} for l_ in lists])
    return [c for c in lists[0] if c[0] in common and c[2][0][:1].lower() == ini[0]]


_FS_LAST = {}                # {"day": останній день бази, "last": {ім'я: день останнього матчу}}, якщо в моделі є Core Engine


def _name_words(name: str) -> list[str]:
    """Слова імені без діакритики, малими літерами, у порядку запису; числа (дублікати slug 'smith-anna-2') відкидаються,
    апостроф слова не ділить ("O'Connell" -> 'oconnell')."""
    s = re.sub(r"['’`ʼ]", "", _ascii(name).lower().translate(_LATIN))
    return [t for t in re.split(r"[^a-z]+", s) if t]


def _slug_fit(full: str, slug_words: list[str]) -> int:
    """Наскільки ім'я з бази схоже на ім'я зі slug Flashscore (прізвище й ініціал тезки вже збіглися): 2 — ті самі слова,
    інший поділ на слова ('choi on yu' і 'Onyu Choi') або інше написання (util._words_pair_up: Annabele/Annabelle);
    1 — слова одного входять в інше (в будь-який бік) або ініціали бази підходять ('Ji Lee' при 'lee ji eun': може бути й
    інша людина); 0 — ні."""
    wc = _name_words(full)
    rs, rc = [t for t in slug_words if t not in wc], [t for t in wc if t not in slug_words]
    inis = [t for t in rc if len(t) == 1]
    rc = [t for t in rc if len(t) > 1]
    if rs and any(not any(w.startswith(c) for w in rs) for c in inis):     # без зайвих слів slug — лише вкладення
        return 0
    if not rs and not rc:
        return 1 if inis else 2
    if "".join(rs) == "".join(rc) or _words_pair_up(set(rs), set(rc)) or _words_pair_up(set(rc), set(rs)):
        return 1 if inis else 2
    return 1 if not rc or not rs else 0


def swap_order(name: str, low: dict, n: dict) -> str | None:
    """Те саме повне ім'я з іншим порядком слів, під яким у базі більше матчів: 'Mushika Mio' (Apify, 4) -> 'Mio Mushika'
    (214). Лише 2–3 слова без ініціалів; рівна кількість матчів — не поворот. 09.12.2026 у базі 12 таких пар, жодна не грала
    одна з одною й не мала матчів в один день (ознак двох людей немає). None — такого немає."""
    if _fs_parse_name(name)[1]:
        return None
    own = n.get(low.get(name.lower()), 0)
    alts = {low.get(r.lower()) for r in name_rotations(name)} - {None, name}
    best = max(alts, key=lambda x: (n.get(x, 0), x), default=None)       # нічия — однаково при кожному запуску
    return best if best is not None and n.get(best, 0) > own else None


def slug_pick(names, slug: str | None) -> tuple[list[str], bool] | None:
    """Тезки, яких підтверджує slug гравчині Flashscore ('sharma-anandita'; T-023) -> (імена, впевнено). None — slug немає;
    ([], …) — slug не підходить жодній: це інша гравчиня, якої серед тезок немає. Є сильні збіги (_slug_fit = 2) — лише вони
    і впевнено = True; інакше слабкі (вкладення слів) і False."""
    words = _name_words(str(slug or "").replace("-", " "))
    if len(words) < 2 or any(len(w) == 1 for w in words):     # 'lee-j': ініціал у slug нічого не вирішує
        return None
    fit = {f: _slug_fit(f, words) for f in names}
    strong = [f for f, v in fit.items() if v == 2]
    return (strong, True) if strong else ([f for f, v in fit.items() if v == 1], False)


def _fs_resolve(name: str, idx: dict, slug: str | None = None) -> tuple[str, bool]:
    """Повне ім'я з бази, якщо збіг ОДНОЗНАЧНИЙ; інакше лишає як є (скорочене), щоб не склеїти різних людей.
    slug (Apify homePlayerSlug) вибирає серед кількох тезок лише впевнено (_slug_fit = 2); слабкий збіг чи жодного — ім'я
    лишається скороченим. Одну знайдену тезку slug не перевіряє: розбіжність з нею на розкладах 11–12.2026 означала інше
    написання або зміну прізвища, а не іншу людину."""
    sur, ini = _fs_parse_name(name)
    if not ini:
        return name, False
    cands = _fs_cands(idx, sur, ini)
    if len(ini) > 1:
        c2 = [c for c in cands if len(c[2]) > 2 and c[2][1][0].lower() == ini[1]]
        cands = c2 or cands
    uniq = {}
    for full, n, _ in cands:
        uniq[full] = n
    if len(uniq) == 1:
        return next(iter(uniq)), True
    sp = slug_pick(uniq, slug) if len(uniq) > 1 else None
    if sp is not None:
        hit, sure = sp
        if not sure:                         # жодна чи лише вкладення слів: у базу краще скорочене ім'я, ніж чуже повне
            return name, False
        if len(hit) == 1:
            return hit[0], True
        uniq = {f: uniq[f] for f in hit}
    if len(uniq) > 1:
        if _FS_LAST:                                  # серед тезок спершу ті, хто грав за останні 2 роки бази
            rec = {f: n for f, n in uniq.items() if _FS_LAST["day"] - _FS_LAST["last"].get(f, 0) <= 730}
            if len(rec) == 1:
                return next(iter(rec)), True
            uniq = rec or uniq
        top = sorted(uniq.items(), key=lambda kv: -kv[1])
        if top[0][1] >= 5 and (len(top) == 1 or top[0][1] >= 2 * top[1][1]):
            return top[0][0], True
    return name, False


FS_HEADER = ["tourney_date", "tourney_name", "tourney_level", "surface", "winner_name", "loser_name", "score", "best_of",
             "winner_rank", "loser_rank", "round", "match_id", "date_precision"]
ITF_NAME = re.compile(r"^\s*[WM](\d+)", re.I)        # назва турніру ITF: 'W15 Antalya' -> '15'
WTA_CODES = ("C", "I", "P", "PM", "G", "D", "F")    # рівні WTA, як у Sackmann: 125, 250, 500, 1000, GS, BJK Cup, Finals
# Cito: літера рівня -> категорія турніру, що її підтверджує (звірено на сирих відповідях 11.2026: 'I' — Гонконг і Ченнаї (WTA 250),
# 'D' — Кубок Біллі Джин Кінг, 'F' — Indian Wells Finals). Без такої категорії літера не приймається.
CITO_WTA = {"I": "wta_tour", "D": "billie_jean_king_cup", "F": "tour_finals"}


def _fs_level(it: dict, wta: bool = False) -> str:
    """Рівень турніру для колонки tourney_level: явний із джерела (Cito: '15', '75', 'C' = WTA 125) або з назви ('W15 Antalya' -> '15');
    інакше 'S' (невідомо, як і раніше). Потрібен ознаці рівня турніру в моделі (T-026).
    wta=True (research-add або tools/import_wta.py: рівень уже перевірено) — приймаються й I, P, PM, G. Для Cito та інших джерел — цифри,
    'C' і I/D/F лише разом із категорією з CITO_WTA (інакше такий матч записався б як 'S' і рахувався б ITF)."""
    lv = str(it.get("level") or "").strip().upper()
    cat = str(it.get("tournamentCategory") or "").strip().lower()
    if lv.isdigit() or lv == "C" or wta and lv in WTA_CODES or CITO_WTA.get(lv) == cat:
        return lv
    m_ = ITF_NAME.match(str(it.get("tournament") or ""))
    return m_.group(1) if m_ else "S"


def _fuzzy_dup(by_sets, score, day, wn, ln, same):
    """Той самий матч уже є в базі під іншим написанням (Apify 'Mdlulwa W.' проти Cito 'Warona Mdlulwa', T-026):
    рахунок по сетах збігається, дата ±3 дні, обидві гравчині схожі за same_player. Знятий (RET) рахунок не порівнюємо."""
    if "RET" in score:
        return False
    try:
        key = tuple(tuple(int(x) for x in t.split("-")) for t in score.split())
    except ValueError:
        return False
    return any(abs(day - d) <= 3 and same(wn, w) and same(ln, l) for d, w, l in by_sets.get(key, ()))


REPEAT_DAYS = 10            # вікно дублів «та сама пара» (імпорт, research-add)


def match_sig(sets: list | None, status: str) -> object:
    """Рахунок для порівняння двох записів одного матчу: сети з боку переможниці (матч-тай-брейк — (1, 0), як
    data.parse_sets з mtb; тай-брейк сету не враховується), 'RET' (сети недограного матчу не порівнюються: у базі їх
    обнулено), 'W/O' або None (рахунок не розібрано). status — 'retired', 'walkover' або ''."""
    if status in ("retired", "walkover"):
        return "RET" if status == "retired" else "W/O"
    return tuple(sets) if sets else None


def score_sig(score: str) -> object:
    """match_sig для рядка рахунку файлу ('6-1 6-2', '6-2 1-0 RET', 'W/O'), з боку переможниці."""
    s = (score or "").upper()
    status = "walkover" if "W/O" in s or s.strip() == "WO" else "retired" if "RET" in s else ""
    return match_sig(parse_sets(score, True), status)


def _same_round(a: str, b: str) -> bool:
    """Раунди не суперечать: однакові, якийсь невідомий, або 'Q' (раунд кваліфікації невідомий) проти 'Q1…Q3' — не проти
    'QF' (чвертьфінал щасливої лузерки того самого тижня — інший матч)."""
    a, b = (a or "").strip().upper(), (b or "").strip().upper()
    return not a or not b or a == b or "Q" in (a, b) and all(re.fullmatch(r"Q\d?", x) for x in (a, b))


def is_repeat(seen: Iterable[tuple[int, str, object, str]], day: int, winner: str, sig: object,
              by_score: bool = True, rnd: str = "") -> bool:
    """Чи є серед записів тієї самої пари seen [(день ordinal, переможниця, match_sig, раунд)] цей матч: у межах
    ±REPEAT_DAYS. by_score (research-add, 11.12.2026) — ще й та сама переможниця й той самий рахунок, або той самий
    день і раунд не інший (дата сторінки ITF і Sackmann — понеділок тижня турніру: інший запис рахунку чи переплутана
    переможниця — копія; Q і R32 того самого тижня — щасливий лузер, два матчі); нерозібраний рахунок (None) з
    будь-якого боку — лише за датою, як раніше. Реванш на сусідньому тижні (на сторінці ITF рівно 7 днів) — інший матч."""
    return any(abs(d - day) <= REPEAT_DAYS
               and (not by_score or s is None or sig is None or (w, s) == (winner, sig)
                    or d == day and _same_round(r, rnd))
               for d, w, s, r in seen)


def _read_results(path: str) -> list[dict]:
    if not os.path.exists(path):
        sys.exit(f"Файлу {path} немає")
    if path.lower().endswith(".json"):
        return load_items(path)
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _provider_id(value: object) -> str:
    """Cito посилається на ту саму подію Flashscore під префіксом cito:itf_."""
    mid = str(value or "").strip()
    return mid.removeprefix("cito:itf_") if mid not in ("cito:", "cito:itf_") else ""


def import_flashscore_cmd(a: object) -> int:
    os.makedirs(DATA_DIR, exist_ok=True)
    with journal_lock(os.path.join(DATA_DIR, ".fs_seen")):
        return _import_results(a)


def _import_results(a: object) -> int:
    """a.file — JSON або CSV зі скрапера. Необов'язкові (research-add): a.items — уже готові матчі замість файлу,
    a.tag — мітка в назві нового CSV ('fs' -> wta_matches_fs_<дата>.csv; має починатись з 'fs': так load_matches знає,
    що дата точна); a.manual — імена вже строго зіставлені (тут не вгадуються), раунд береться з roundCode, а дубль
    тієї самої пари в базі — лише той самий матч (is_repeat by_score);
    a.wta_levels — рівні WTA (I, P, PM, G) у полі level уже перевірено (tools/import_wta.py): приймаються, як у manual,
    а імена зіставляються звичайно. Без нього (Cito, Apify) рівень — як раніше."""
    items = getattr(a, "items", None)
    if items is None:
        items = _read_results(a.file)
    tag, manual = getattr(a, "tag", "fs"), getattr(a, "manual", False)
    wta_levels = manual or getattr(a, "wta_levels", False)
    os.makedirs(DATA_DIR, exist_ok=True)
    idxs, lows, counts, have_model = {}, {}, {}, os.path.exists(MODEL_FILE)
    if have_model:
        elo, _, pt_ = load_model()
        if model._CORE_RAW:
            _FS_LAST.update({"day": model._CORE_RAW["state"]["day"], "last": {p_: pr_[2] for p_, pr_ in model._CORE_RAW["state"]["prof"].items()}})
        idxs = {"W": _fs_index(elo, pt_, "W"), "M": _fs_index(elo, pt_, "M")}  # окремо жінки/чоловіки, щоб не склеїти Estevez J. з Juan Estevez
        lows = {t: {k.lower(): k for k in elo.n if pt_.get(k) in (None, t)} for t in ("W", "M")}      # для swap_order
        counts = elo.n
    else:
        print("⚠ model.json нема: імена не зіставляються з базою (спочатку build). Скорочені імена створять окремих гравців.")
    seen_path = os.path.join(DATA_DIR, ".fs_seen")
    seen = set(open(seen_path).read().split()) if os.path.exists(seen_path) else set()
    imported = {_provider_id(mid) for mid in seen}
    # існуючі матчі (щоб не рахувати двічі те, що вже є в базі Sackmann)
    existing = defaultdict(list)         # пара -> [(день, переможниця, match_sig, раунд)]
    by_sets = defaultdict(list)          # рахунок з боку переможниці -> [(день, переможниця, суперниця)]: дублі з іншим написанням імен
    for m in load_matches():
        if m.get("match_id"):
            imported.add(_provider_id(m["match_id"]))
        dm = _day(m["date"])                    # дата-«20240231» з бази не валить імпорт: такий рядок у порівнянні не бере участі
        if dm is None:
            continue
        sig = match_sig(m["sets"], "retired" if m["ret"] else "")
        existing[frozenset((m["w"], m["l"]))].append((dm, m["w"], sig, m["rd"]))
        if m["sets"]:
            by_sets[tuple(m["sets"])].append((dm, m["w"], m["l"]))

    st = defaultdict(int)
    out = {"W": [], "M": []}
    resolved = total_names = 0
    for it in items:
        st["усього"] += 1
        if _truthy(it.get("isDoubles")):
            st["парні"] += 1; continue
        if str(it.get("status", "")).lower() != "finished":
            st["не завершені"] += 1; continue
        det = str(it.get("statusDetail", "")).lower()
        is_wo = any(t in det for t in ("walkover", "w/o"))
        if any(t in det for t in ("cancel", "abandon", "postpone")):
            st["скасовані"] += 1; continue
        win = str(it.get("winner", "")).lower()
        if win not in ("home", "away"):
            st["без переможця"] += 1; continue
        mid = str(it.get("matchId") or "").strip()
        identity = _provider_id(mid)
        if identity and identity in imported:
            st["вже імпортовані"] += 1; continue
        toks = []
        for tok in str(it.get("score", "")).replace(",", " ").split():
            m_ = re.match(r"^(\d+)-(\d+)", tok)
            if m_:
                x, y = int(m_.group(1)), int(m_.group(2))
                toks.append(f"{y}-{x}" if win == "away" else f"{x}-{y}")
        retired = "retire" in det
        if is_wo:
            st["w/o (лише в профіль)"] += 1
            score = "W/O"
        elif not toks:
            st["без рахунку"] += 1; continue
        else:
            score = " ".join(toks) + (" RET" if retired else "")
        home, away = str(it.get("homePlayer", "")), str(it.get("awayPlayer", ""))
        wn, ln = (home, away) if win == "home" else (away, home)
        ws, ls = (it.get("homePlayerSlug"), it.get("awayPlayerSlug"))[::1 if win == "home" else -1]
        tour_s = (str(it.get("tour", "")) + " " + str(it.get("tournamentCategory", ""))).lower()
        key = "W" if "women" in tour_s or re.match(r"^\s*w\d", str(it.get("tournament", "")).lower()) else "M"
        idx = {} if manual else idxs.get(key, {})
        abbr = 0 if manual else sum(1 for x in (wn, ln) if _fs_parse_name(x)[1])   # повні імена зіставляти не треба
        wn, r1 = _fs_resolve(wn, idx, ws) if idx else (wn, False)
        ln, r2 = _fs_resolve(ln, idx, ls) if idx else (ln, False)
        if idx:                                       # 'Mushika Mio' -> 'Mio Mushika': не множити розкол імені в базі
            sw, sl = swap_order(wn, lows[key], counts) or wn, swap_order(ln, lows[key], counts) or ln
            if sw != sl:                              # поворот зробив би суперниць однією людиною: це дві різні
                wn, ln = sw, sl
        resolved += r1 + r2; total_names += abbr
        date_s = str(it.get("date", "")).replace("-", "")
        if not date_s.isdigit():
            st["без дати"] += 1; continue
        d = int(date_s)
        dd = _day(d)
        if dd is None:                                # «2026-02-30»: одна погана дата не валить увесь імпорт
            st["некоректна дата"] += 1
            print(f"⚠ Запис пропущено: неможлива дата {it.get('date')!r} ({wn} - {ln}).")
            continue
        # Cito та Apify теж можуть містити реванш. Імпорт архіву WTA зберігає відсів за парою.
        rnd = it["roundCode"] if manual else "Q" if _truthy(it.get("isQualification")) else ""
        pair, sig = frozenset((wn, ln)), score_sig(score)
        if is_repeat(existing[pair], dd, wn, sig, by_score=manual or not wta_levels, rnd=rnd):
            st["вже є в базі Sackmann"] += 1; continue
        if score not in ("W/O",) and _fuzzy_dup(by_sets, score, dd, wn, ln, same_player):
            st["вже є під іншим написанням імен"] += 1; continue
        sf = str(it.get("surface", "")).lower()
        surf = "Clay" if "clay" in sf else "Grass" if "grass" in sf else "Carpet" if "carpet" in sf else "Hard" if "hard" in sf else ""
        precision = it.get("date_precision", "week") if manual else "day"
        out[key].append([d, it.get("tournament", ""), _fs_level(it, wta_levels), surf, wn, ln, score,
                         3, "", "", rnd, mid, precision])
        existing[pair].append((dd, wn, sig, rnd))
        if not manual and isinstance(sig, tuple):
            by_sets[sig].append((dd, wn, ln))
        st["додано"] += 1
        if identity:
            seen.add(mid)
            imported.add(identity)
    stamp = datetime.date.today().strftime("%Y%m%d")
    header = FS_HEADER
    for key, rows in out.items():
        if not rows:
            continue
        pref = "wta" if key == "W" else "atp"
        n = 0
        while True:
            fn = os.path.join(DATA_DIR, f"{pref}_matches_{tag}_{stamp}{'' if n == 0 else '_' + str(n)}.csv")
            if not os.path.exists(fn):
                try:
                    with atomic_new_csv(fn, header, len(rows)) as w:      # .part -> перевірка -> публікація без перезапису
                        w.writerows(rows)
                    break
                except FileExistsError:
                    pass
            n += 1
        print("Записано:", fn, f"({len(rows)} матчів)")
    with atomic_write(seen_path) as f:      # обрізаний список id — повторний імпорт тих самих матчів
        f.write("\n".join(sorted(seen)))
    print("Підсумок:", ", ".join(f"{k} {v}" for k, v in st.items()))
    if total_names:
        print(f"Скорочені імена зіставлено з базою однозначно: {resolved}/{total_names} ({resolved / total_names:.0%}). Решта лишилась у скороченому вигляді ('Daems J.').")
    if st["додано"]:
        print("Далі: python3 itf_bot.py build ... (щоб нові матчі потрапили в модель).")
    return st["додано"]

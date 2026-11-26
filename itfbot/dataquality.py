"""Data-Aware Decision Engine: повнота бази, повнота історії гравчині, допустимість рішення (ELIGIBLE / CAUTION / INSUFFICIENT_DATA).

АРХІТЕКТУРА. Три відокремлені шари; жоден не змінює ймовірність моделі:
  1. Coverage: стан кожної клітинки (місяць × страта × рівень) за кількістю рядків проти еталона цього ж місяця за попередні роки.
     Стани: AVAILABLE (підтверджено), SOURCE_GAP (джерело раніше давало цю страту, а тепер немає/мало, хоча інші страти оновлюються),
     NOT_COLLECTED (страту джерело не збирає: еталона немає і рядків немає, а джерело «живе»), UNKNOWN (полноту визначити не можна:
     немає еталона, місяць неповний чи джерело не оновлювалось). Відсутність рядків сама по собі не є доказом відсутності матчів.
  2. Player history: що відомо про історію слабшої гравчині на момент матчу + стан покриття бази за її останні 12 місяців.
  3. Decision: правила → статус і причини. Статус — окрема сутність від прогнозу; EV, пороги й кефи не змінюються.

Усе рахується лише з рядків ДО матчу (інкрементально), тому для walk-forward витоку немає.

ЗАМОРОЖЕНІ ПРАВИЛА (RULES_VERSION). Пороги не підганялись під тест: INSUFFICIENT там, де виміряний зсув ≥ 5 п.п. (при кефі ≈1.75 це з'їдає весь поріг EV 10 %),
CAUTION при 2–5 п.п. Докази й дані (docs/DATA_AWARE_ENGINE.md): немає жодного матчу +6.2±2.1; 0 кваліфікацій при «сліпій» базі й <3 матчів +11.9±5.2;
0 матчів за 12 міс. +5.1±1.8; <3 матчів при повній базі +3.0±1.5; W50+ +3.5±1.3.
"""
import bisect, datetime, statistics
from collections import Counter, defaultdict

RULES_VERSION = "dq-1"
ELIGIBLE, CAUTION, INSUFFICIENT = "ELIGIBLE", "CAUTION", "INSUFFICIENT_DATA"
AVAILABLE, SOURCE_GAP, NOT_COLLECTED, UNKNOWN = "AVAILABLE", "SOURCE_GAP", "NOT_COLLECTED", "UNKNOWN"
STRATA = ("ITF_MAIN", "ITF_QUAL", "WTA_TOUR")
COLLECTED_MIN = 1000           # страта «збиралась» у році, якщо в ньому ≥1000 рядків
RATIO_OK = 0.7                 # AVAILABLE, якщо рядків ≥ 70 % еталона (те саме правило, що в data-audit)
COVID = (2020, 2021)
QUAL_ROUNDS = ("Q", "Q1", "Q2", "Q3", "Q4")


def stratum(m):
    if not m["itf"]:
        return "WTA_TOUR"
    return "ITF_QUAL" if m["rd"] in QUAL_ROUNDS else "ITF_MAIN"


def level_group(lvl):
    s = "".join(ch for ch in str(lvl) if ch.isdigit())
    n = int(s) if s else 0
    return "W15" if n in (10, 15) else "W25/35" if n in (20, 25, 30, 35, 40) else "W50+" if n >= 50 else "?"


def _ym(date):
    return date // 100


def _prev_ym(ym, k):
    y, m = ym // 100, ym % 100 - k
    while m <= 0:
        m += 12
        y -= 1
    return y * 100 + m


class Coverage:
    """Лічильники рядків за (рік-місяць, страта[, рівень]); джерела й дата останнього оновлення. Додається по одному матчу."""

    def __init__(self):
        self.cnt = Counter()
        self.lvl = Counter()
        self.sources = {}
        self.last = 0
        self._cache = {}

    def add(self, m, source="base"):
        ym, st = _ym(m["date"]), stratum(m)
        self.cnt[(ym, st)] += 1
        if st != "WTA_TOUR":
            self.lvl[(ym, st, level_group(m.get("lvl")))] += 1
        self.last = max(self.last, m["date"])
        self.sources[source] = max(self.sources.get(source, 0), m["date"])

    # --- еталон і стани ---
    def annual(self, y, st):
        return sum(self.cnt.get((y * 100 + mo, st), 0) for mo in range(1, 13))

    def ref(self, ym, st):
        """Медіана рядків того самого календарного місяця за три попередні роки (без 2020–21) з років, де страта збиралась."""
        y, mo = ym // 100, ym % 100
        vals = [self.cnt.get(((y - k) * 100 + mo, st), 0) for k in (1, 2, 3) if (y - k) not in COVID and self.annual(y - k, st) >= COLLECTED_MIN]
        return statistics.median(vals) if vals else None

    def alive(self, ym, exclude):
        """Чи оновлювалось джерело в цьому місяці: інші страти мають ≥70 % свого еталона. Без еталона — невідомо (False)."""
        have = tot = 0.0
        for st in STRATA:
            if st == exclude:
                continue
            r = self.ref(ym, st)
            if r:
                tot += r
                have += self.cnt.get((ym, st), 0)
        return tot > 0 and have >= RATIO_OK * tot

    def cell(self, ym, st):
        """-> (стан, рядків, еталон). Викликати лише для місяців, що закінчились до моменту рішення."""
        key = (ym, st)
        rows = self.cnt.get(key, 0)
        ref = self.ref(ym, st)
        if ref:
            if rows >= RATIO_OK * ref:
                return AVAILABLE, rows, ref
            return (SOURCE_GAP if self.alive(ym, st) else UNKNOWN), rows, ref
        if rows > 0:
            return UNKNOWN, rows, None                      # дані є, але еталона немає: повноту не оцінити
        return (NOT_COLLECTED if self.alive(ym, st) else UNKNOWN), rows, None

    def window(self, as_of_date, st, months=12):
        """Частки станів за `months` повних місяців перед місяцем as_of_date: {стан: частка}."""
        ym = _ym(as_of_date)
        ck = (ym, st, months)
        if ck in self._cache:
            return self._cache[ck]
        c = Counter(self.cell(_prev_ym(ym, k), st)[0] for k in range(1, months + 1))
        res = {s: c.get(s, 0) / months for s in (AVAILABLE, SOURCE_GAP, NOT_COLLECTED, UNKNOWN)}
        self._cache[ck] = res
        return res

    def dump(self):
        return {"cnt": {f"{ym}|{st}": n for (ym, st), n in self.cnt.items()}, "lvl": {f"{ym}|{st}|{lv}": n for (ym, st, lv), n in self.lvl.items()},
                "sources": self.sources, "last": self.last}

    @classmethod
    def load(cls, d):
        c = cls()
        for k, n in (d.get("cnt") or {}).items():
            ym, st = k.split("|")
            c.cnt[(int(ym), st)] = n
        for k, n in (d.get("lvl") or {}).items():
            ym, st, lv = k.split("|")
            c.lvl[(int(ym), st, lv)] = n
        c.sources, c.last = d.get("sources") or {}, d.get("last") or 0
        return c


class History:
    """Історія гравчинь за іменем: усього, кваліфікація, основна сітка, дати матчів (для вікна 12 міс.)."""

    def __init__(self):
        self.p = defaultdict(lambda: {"n": 0, "q": 0, "main": 0, "dates": [], "levels": Counter()})

    def add(self, m):
        q = stratum(m) == "ITF_QUAL"
        lg = level_group(m.get("lvl"))
        for nm in (m["w"], m["l"]):
            h = self.p[nm]
            h["n"] += 1
            h["q"] += q
            h["main"] += (not q)
            h["dates"].append(m["date"])
            h["levels"][lg] += 1

    def features(self, name, as_of_date):
        h = self.p.get(name)
        if not h or h["n"] == 0:
            return {"n": 0, "q": 0, "main": 0, "m12": 0, "since": None, "levels": {}}
        ds = h["dates"]
        last = h.get("_last") or (ds[-1] if ds else None)
        if last is None:
            return {"n": h["n"], "q": h["q"], "main": h["main"], "m12": 0, "since": None, "levels": dict(h["levels"])}
        y = as_of_date // 10000
        lo = (y - 1) * 10000 + as_of_date % 10000
        m12 = len(ds) - bisect.bisect_left(ds, lo)
        since = (datetime.date(as_of_date // 10000, as_of_date // 100 % 100, as_of_date % 100) - datetime.date(last // 10000, last // 100 % 100, last % 100)).days
        return {"n": h["n"], "q": h["q"], "main": h["main"], "m12": m12, "since": max(since, 0), "levels": dict(h["levels"])}

    def dump(self, db_end):
        """Компактний блок для model.json: лічильники всіх, дати лише за останні ~400 днів."""
        cut = (db_end // 10000 - 1) * 10000 + db_end % 10000 - 100
        out = {}
        for nm, h in self.p.items():
            out[nm] = [h["n"], h["q"], h["main"], h["dates"][-1], [d for d in h["dates"] if d >= cut], dict(h["levels"])]
        return out

    @classmethod
    def load(cls, d):
        hist = cls()
        for nm, (n, q, main, last, dates, lv) in d.items():
            hist.p[nm] = {"n": n, "q": q, "main": main, "dates": list(dates), "levels": Counter(lv), "_last": last}
        return hist


def assess_player(hist, cov, name, as_of_date):
    """-> словник оцінки історії: кількості, вікна повноти, виявлені пробіли, причини зниження довіри."""
    f = hist.features(name, as_of_date)
    qw = cov.window(as_of_date, "ITF_QUAL")
    mw = cov.window(as_of_date, "ITF_MAIN")
    blind = qw[SOURCE_GAP] + qw[NOT_COLLECTED]
    gaps = []
    if f["n"] == 0:
        gaps.append("NO_HISTORY")
    elif f["m12"] == 0:
        gaps.append("NO_MATCHES_12M")
    if f["q"] == 0:
        if qw[AVAILABLE] >= 0.5:
            gaps.append("NO_QUAL_CONFIRMED")                 # база кваліфікації збирала: відсутність досвіду підтверджена
        elif blind >= 0.5:
            gaps.append("NO_QUAL_BASE_BLIND")                # база кваліфікацій не має: «0» нічого не доводить
        else:
            gaps.append("NO_QUAL_BASE_UNKNOWN")
    if blind >= 0.5:
        gaps.append("QUAL_COVERAGE_GAP_12M")
    if mw[SOURCE_GAP] + mw[NOT_COLLECTED] >= 0.25:
        gaps.append("MAIN_COVERAGE_GAP_12M")
    if mw[UNKNOWN] >= 0.5:
        gaps.append("MAIN_COVERAGE_UNKNOWN_12M")
    if f["since"] is not None and f["since"] > 365:
        gaps.append("STALE_OVER_365D")
    completeness = {"main_available_12m": mw[AVAILABLE], "qual_available_12m": qw[AVAILABLE]}
    return {**f, "qual_window": qw, "main_window": mw, "gaps": gaps, "completeness": completeness}


# ---------- правила ----------
def _rule_text(code, a):
    t = {
        "D0": "про слабшу гравчиню в базі немає жодного матчу (зсув +6.2 п.п.)",
        "D1": "0 кваліфікацій в історії слабшої (<3 матчів), а база за 12 місяців кваліфікацій не містить: «0» нічого не доводить (зсув +11.9 п.п.)",
        "D2": f"0 кваліфікацій в історії слабшої ({a['n']} матчів), база за 12 місяців кваліфікацій не містить: досвід невідомий (інтервенція +4…+8 п.п.)",
        "D3": ("немає матчів за 12 міс. у базі, але історія переважно кваліфікаційна, а кваліфікацій у базі немає: неактивність НЕ доведена (відсутність записів ≠ відсутність матчів)"
               if "QUAL_COVERAGE_GAP_12M" in a["gaps"] and a["q"] * 2 >= a["n"] else "слабша не має матчів за 12 місяців (у групі зсув +5.1 п.п., але в 2022–23 −0.3±4.4: слабкий доказ)"),
        "D4": f"мало матчів слабшої ({a['n']}): зсув ≈ +3 п.п. навіть у повній базі",
        "D5": "турнір W50+ або рівень невідомий: історично завищено ≈ +3.5 п.п.",
        "D6": "покриття основної сітки за 12 місяців неповне або невідоме",
        "D7": "кваліфікаційної історії слабшої немає, і не можна визначити, чи база її збирала (відсутність записів ≠ відсутність матчів)",
        "F0": "про фаворитку замало матчів у базі (<10)",
        "D9": f"0 кваліфікацій в історії слабшої при {a['n']} матчах: у 2022–23 зсув +10.7 п.п. навіть коли база кваліфікації збирала",
        "D8": "модель знає про слабшу менше за поріг, але покриття бази за 12 місяців підтверджене: це реальний дебют",
    }
    return t[code]


def _rules_base(a, fav, level_known_low):
    out = []
    if a["n"] == 0:
        out.append(("D0", INSUFFICIENT))
    elif a["m12"] == 0:
        out.append(("D3", INSUFFICIENT))
    if "NO_QUAL_BASE_BLIND" in a["gaps"] and a["n"] < 3:
        out.append(("D1", INSUFFICIENT))
    elif "NO_QUAL_BASE_BLIND" in a["gaps"] and a["n"] < 30:
        out.append(("D2", CAUTION))
    if "NO_QUAL_BASE_UNKNOWN" in a["gaps"] and a["n"] < 30:
        out.append(("D7", CAUTION))
    if 0 < a["n"] < 10:
        out.append(("D4", CAUTION))
    if level_known_low:
        out.append(("D5", CAUTION))
    if "MAIN_COVERAGE_GAP_12M" in a["gaps"] or "MAIN_COVERAGE_UNKNOWN_12M" in a["gaps"]:
        out.append(("D6", CAUTION))
    if fav is not None and fav["n"] < 10:
        out.append(("F0", INSUFFICIENT))
    return out


def _rules_strict(a, fav, lvl):
    """Суворіше: усе з base + D2 стає INSUFFICIENT; 0 кваліфікацій при не підтвердженій базі до 30 матчів = INSUFFICIENT; <10 матчів = INSUFFICIENT."""
    out = []
    for code, st in _rules_base(a, fav, lvl):
        if code in ("D2", "D7", "D4"):
            st = INSUFFICIENT
        out.append((code, st))
    return out


def _rules_soft(a, fav, lvl):
    """М'якше: лише безумовні випадки (немає історії; 0 кваліфікацій при «сліпій» базі й <3 матчів; нема фаворитки)."""
    out = []
    if a["n"] == 0:
        out.append(("D0", INSUFFICIENT))
    if "NO_QUAL_BASE_BLIND" in a["gaps"] and a["n"] < 3 and a["n"] > 0:
        out.append(("D1", INSUFFICIENT))
    if fav is not None and fav["n"] < 10:
        out.append(("F0", INSUFFICIENT))
    return out


def _rules_evidence(a, fav, lvl):
    """Правила, виведені ЛИШЕ з епохи 2022–23 (фолди 0–3) і перевірені на 2024–26: нуль матчів/фаворитка невідома лишаються блокуючими (сумісність з analyze),
    «0 матчів за 12 міс.» не підтримане даними (−0.3±4.4) і знімається, «0 кваліфікацій при n<30» дало +10.7±5.2 навіть у базі, що кваліфікації збирала, тому блокує
    незалежно від стану покриття."""
    out = []
    if a["n"] == 0:
        out.append(("D0", INSUFFICIENT))
    if a["q"] == 0 and 0 < a["n"] < 30:
        out.append(("D9", INSUFFICIENT))
    if 0 < a["n"] < 10:
        out.append(("D4", CAUTION))
    if lvl:
        out.append(("D5", CAUTION))
    if "MAIN_COVERAGE_GAP_12M" in a["gaps"] or "MAIN_COVERAGE_UNKNOWN_12M" in a["gaps"]:
        out.append(("D6", CAUTION))
    if fav is not None and fav["n"] < 10:
        out.append(("F0", INSUFFICIENT))
    return out


RULESETS = {"base": _rules_base, "strict": _rules_strict, "soft": _rules_soft, "evidence": _rules_evidence}


def decide(dog, fav=None, level=None, ruleset="base"):
    """dog/fav — результат assess_player. level: None = невідомий (тоді D5), число або 'W15'… -> {status, reasons[(код, текст)], ruleset, version}."""
    low = level is None or str(level) in ("50", "60", "75", "80", "100") or level == "W50+"
    hits = RULESETS[ruleset](dog, fav, low)
    status = INSUFFICIENT if any(s == INSUFFICIENT for _, s in hits) else CAUTION if hits else ELIGIBLE
    reasons = [(c, s, _rule_text(c, dog)) for c, s in hits]
    if not hits:
        if "NO_QUAL_CONFIRMED" in dog["gaps"]:
            reasons.append(("OK1", ELIGIBLE, "кваліфікацій у слабшої немає, база їх збирала: відсутність досвіду підтверджена"))
    return {"status": status, "reasons": reasons, "ruleset": ruleset, "version": RULES_VERSION}


# ---------- блок для model.json і використання в живому аналізі ----------
def build_block(matches):
    cov, hist = Coverage(), History()
    for m in matches:
        if m["tour"] == "W":
            cov.add(m, "fs" if m.get("fs") else "base")
            hist.add(m)
    return {"version": RULES_VERSION, "cov": cov.dump(), "hist": hist.dump(cov.last), "db_end": cov.last}


class Live:
    """Завантажений з model.json контекст для analyze/comp-decide."""

    def __init__(self, block):
        self.cov = Coverage.load(block["cov"])
        self.hist = History.load(block["hist"])
        self.db_end = block.get("db_end") or self.cov.last

    def assess(self, name, as_of_date):
        return assess_player(self.hist, self.cov, name, as_of_date)

    def decide_match(self, fav_name, dog_name, as_of_date, level=None, ruleset="base"):
        dog, fav = self.assess(dog_name, as_of_date), self.assess(fav_name, as_of_date)
        res = decide(dog, fav, level, ruleset)
        res["dog"], res["fav"] = {k: dog[k] for k in ("n", "q", "main", "m12", "since", "gaps")}, {k: fav[k] for k in ("n", "q", "main", "m12", "since", "gaps")}
        res["window"] = {"qual": dog["qual_window"], "main": dog["main_window"]}
        res["as_of"] = as_of_date
        return res


def unassessed():
    """Для старої моделі без блоку dq: оцінки немає, тому не ELIGIBLE (і не вигадуємо INSUFFICIENT)."""
    return {"status": CAUTION, "reasons": [("NA", CAUTION, "якість даних не оцінено: у model.json немає блоку dq (перебудуйте: build)")], "ruleset": "base", "version": RULES_VERSION,
            "dog": None, "fav": None, "window": None, "as_of": None}


def dq_status_cmd(a):
    """Покриття бази за місяцями і (за бажанням) оцінка історії гравчинь за dq.json, який будує `build`."""
    import json, sys
    from .config import DQ_FILE
    from .expguard import freeze_state
    fs = freeze_state()                       # план §3.3: dq_status_cmd іде через ту саму перевірку, що й load_model
    if fs["status"] == "INCONSISTENT":
        sys.exit("Стан заморожування моделі невідомий (INCONSISTENT): " + "; ".join(fs["reasons"]))
    if fs["status"] == "ON":                  # обидва файли байтами, SHA до розбору (без імпорту model: він імпортує цей модуль)
        import hashlib
        from .config import MODEL_FILE
        blobs = {}
        for key, p in (("model", MODEL_FILE), ("dq", DQ_FILE)):
            try:
                with open(p, "rb") as f:
                    blobs[key] = f.read()
            except OSError:
                sys.exit(f"Заморожена модель: файл {key} недоступний. Робота зупинена")
            if hashlib.sha256(blobs[key]).hexdigest() != fs["freeze"][f"{key}_sha256"]:
                sys.exit(f"Заморожена модель: SHA-256 файлу {key} не збігається з model_freeze.json. Робота зупинена")
        try:
            live = Live(json.loads(blobs["dq"].decode("utf-8")))
        except ValueError:
            sys.exit("Заморожена модель: dq.json пошкоджено")
    else:
        try:
            with open(DQ_FILE) as f:
                live = Live(json.load(f))
        except (OSError, ValueError):
            sys.exit("Немає dq.json: спершу python3 itf_bot.py build")
    cov = live.cov
    print(f"База до {live.db_end}; джерела: " + ", ".join(f"{k} до {v}" for k, v in cov.sources.items()))
    ym_end = _ym(live.db_end)
    sym = {AVAILABLE: "✔", SOURCE_GAP: "✘", NOT_COLLECTED: "·", UNKNOWN: "?"}
    print("Стан клітинок (✔ підтверджено, ✘ немає в джерелі, · джерело не збирає, ? повнота невідома), останні 24 місяці:")
    for st in STRATA:
        print(f"  {st:<9} " + "".join(sym[cov.cell(_prev_ym(ym_end, k), st)[0]] for k in range(24, 0, -1)) + "  (останній символ: місяць перед кінцем бази)")
    day = a.date or live.db_end
    for nm in (a.player or []):
        r = live.assess(nm, int(str(day).replace("-", "")))
        print(f"{nm}: матчів {r['n']} (кваліф. {r['q']}, основна сітка {r['main']}), за 12 міс. {r['m12']}, давність {r['since']} дн.; пробіли: {', '.join(r['gaps']) or 'немає'}")
        print("   покриття кваліфікацій за 12 міс.: " + ", ".join(f"{k} {v:.0%}" for k, v in r["qual_window"].items() if v))

"""Відсічка навчання без витоку майбутнього: які рядки бази можна брати в модель «станом на дату» (tools/odds_backtest.py).

У базі Sackmann дата рядка — тиждень турніру, а не день матчу, тому для кожного рядка береться L — останній можливий день
результату. Клас рядка: X — точна дата імпорту; W1 / W2 — тижневий турнір на один чи два тижні; D — сумнівне
(найширший запас). Турнір входить у навчання цілком і лише якщо L < until (until — перший заборонений день).
Жіночі (`wta*`) й інші файли мають окремі таблиці турнірів: однаковий tourney_id у них — різні турніри.
"""
import csv, datetime, glob, os, re

from . import config as _config

CLASS_L = {"X": 2, "W1": 13, "W2": 20, "D": 27}          # днів від дати рядка; зменшувати без рішення власника не можна
_CONSERVATIVE = {"X": 0, "W1": 1, "W2": 2, "D": 3}
_WO_TOKENS = ("W/O", "DEF", "WO")                        # ті самі ознаки, за якими load_matches відкидає рядок як матч без гри


def src_kind(fname):
    f = fname.lower()
    if "_fs_" in f:
        return "fs"
    if "_cp_" in f:
        return "cp"
    if re.match(r"^wta_matches_(qual_itf_)?\d{4}\.csv$", f):
        return "sackmann"
    return "other"


def import_class(src: str, precision: str | None) -> str:
    """У старих ручних імпортах ITF дата може бути понеділком турніру навіть для півфіналу."""
    if "_fs_manual_" in src.lower() and precision != "day":
        return "W1"
    return "X"


def _date(d):
    d = int(d)
    return datetime.date(d // 10000, d // 100 % 100, d % 100)


def row_class(kind, level, draw, tourney_date, tid_multi_dates=False, has_tid=True):
    """Клас рядка: X / W1 / W2 / D. Сумнівне -> D."""
    if kind == "fs":
        return "X"
    if kind != "sackmann" or tid_multi_dates or not has_tid:
        return "D"
    try:
        wd = _date(tourney_date).weekday()          # 0 = понеділок
    except (ValueError, TypeError):
        return "D"
    lv = str(level or "").strip()
    try:
        dr = int(float(draw)) if str(draw or "").strip() else None
    except ValueError:
        dr = None
    if lv in ("G", "PM") or (dr is not None and dr >= 96):
        return "W2"
    if lv[:1].isdigit():
        if dr is not None and dr > 64:
            return "D"
        return "W1" if wd == 0 else "D"
    if lv in ("C", "I", "P"):
        if wd in (0, 1):
            return "W1"
        if wd == 6:
            return "W2"
    return "D"


def read_rows(data_dir=None, women=True):
    """Окремий прохід по CSV: лише поля, потрібні для класу рядка (load_matches їх не віддає).
    women=True — жіночі `wta*.csv`; False — решта файлів (ті, яким load_matches дає tour "M")."""
    raw = []
    for path in sorted(glob.glob(os.path.join(data_dir or _config.DATA_DIR, "wta*.csv" if women else "*.csv"))):
        name = os.path.basename(path)
        if not women and name.startswith("wta"):
            continue
        kind = src_kind(name)
        with open(path, newline="", encoding="utf-8", errors="replace") as f:
            for r in csv.DictReader(f):
                try:
                    date = int(r["tourney_date"])
                    w, l = r["winner_name"].strip(), r["loser_name"].strip()
                except (KeyError, ValueError, AttributeError):
                    continue
                if w and l:
                    raw.append((name, kind, date, r))
    tid_dates = {}
    for _name, kind, date, r in raw:
        tid = (r.get("tourney_id") or "").strip()
        if tid and kind != "fs":
            tid_dates.setdefault((kind, tid), set()).add(date)
    rows = []
    for name, kind, date, r in raw:
        tid = (r.get("tourney_id") or "").strip()
        try:
            _date(date)
            ok_date = True
        except (ValueError, TypeError):
            ok_date = False
        cls = row_class(kind, (r.get("tourney_level") or "").strip(), r.get("draw_size"), date,
                        tid_multi_dates=len(tid_dates.get((kind, tid), ())) > 1, has_tid=bool(tid)) if ok_date else "D"
        if ok_date and kind == "fs":
            cls = import_class(name, r.get("date_precision"))
        rows.append({"src": name, "src_kind": kind, "tid": tid, "date": date, "date_ok": ok_date, "cls": cls,
                     "wo": any(t in (r.get("score") or "") for t in _WO_TOKENS)})
    return rows


def row_L(cls, date):
    return _date(date).toordinal() + CLASS_L[cls]


def _tournaments(rows):
    """-> ({tid: L турніру}, {tid: найконсервативніший клас}) за тижневими рядками з tourney_id і розбірною датою."""
    t_L, t_cls = {}, {}
    for r in rows:
        if not r["date_ok"] or r["src_kind"] == "fs" or not r["tid"]:
            continue
        L = row_L(r["cls"], r["date"])
        if L > t_L.get(r["tid"], -1):
            t_L[r["tid"]] = L
        if _CONSERVATIVE[r["cls"]] > _CONSERVATIVE.get(t_cls.get(r["tid"]), -1):
            t_cls[r["tid"]] = r["cls"]
    return t_L, t_cls


def until_filter(until, data_dir=None):
    """Рішення «входить у навчання станом на until» ('РРРР-ММ-ДД'). Турнір — цілком: ключ tourney_id для тижневих джерел
    (той самий tourney_id у кількох файлах — одне рішення, найконсервативніше), рядки `_fs_` і рядки без tourney_id —
    поодинці. Рядок з нерозбірною датою не входить. Матчі з tour "M" звіряються лише з турнірами не-`wta*` файлів.
    -> {keep(m), keep_wo((date, w, l, tour)), rows: {included, buffer, undated, by_class} (лише `wta*`)}."""
    u = datetime.date.fromisoformat(str(until)[:10]).toordinal()
    rows = read_rows(data_dir)
    t_L, t_cls = _tournaments(rows)
    other_L, _ = _tournaments(read_rows(data_dir, women=False))
    stats = {"included": 0, "buffer": 0, "undated": 0, "by_class": {"X": 0, "W1": 0, "W2": 0, "D": 0}}
    for r in rows:
        if r["wo"]:
            continue
        if not r["date_ok"]:
            stats["undated"] += 1
            continue
        if r["src_kind"] == "fs":
            L, cls = row_L(r["cls"], r["date"]), r["cls"]
        elif r["tid"]:
            L, cls = t_L[r["tid"]], t_cls[r["tid"]]
        else:
            L, cls = row_L("D", r["date"]), "D"
        if L < u:
            stats["included"] += 1
            stats["by_class"][cls] += 1
        else:
            stats["buffer"] += 1

    def keep(m: dict) -> bool:
        try:
            d = _date(m["date"])
        except (ValueError, TypeError):
            return False
        if m.get("fs"):
            cls = import_class(m.get("src", ""), m.get("date_precision"))
            return d.toordinal() + CLASS_L[cls] < u
        tid = m.get("tid") or ""
        table = other_L if m.get("tour") == "M" else t_L
        if tid and tid in table:
            return table[tid] < u
        return d.toordinal() + CLASS_L["D"] < u

    def keep_wo(x):
        try:
            return _date(x[0]).toordinal() + CLASS_L["D"] < u          # W/O без файлу й турніру: найширший запас
        except (ValueError, TypeError):
            return False

    return {"keep": keep, "keep_wo": keep_wo, "rows": stats}

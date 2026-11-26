"""Захист імпорту нових результатів: перевірка якості «що саме додасться», походження (provenance) і захист від повторного імпорту.

Нічого не змінює сама: `gate` лише аналізує, `record_import` дописує запис у `data_provenance.jsonl` (хеш-ланцюг) після успішного застосування.
Імпорт без вказаних джерела й ліцензії не застосовується. Файл, що вже імпортувався (за SHA-256), повторно не додається.
"""
import csv, datetime, glob, os
from collections import Counter

from . import ledger as _ledger
from .config import DATA_DIR, HERE
from .data import parse_score
from .util import norm_name

PROV_LOG = os.path.join(HERE, "data_provenance.jsonl")


def _sha(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def provenance(path=None):
    return [r for r in _ledger.read_ledger(path or PROV_LOG) if r["type"] == "import"]


def already_imported(sha, path=None):
    return next((r for r in provenance(path) if sha in {f["sha256"] for f in r["data"]["files"]}), None)


def _existing_index(data_dir):
    """-> (ключі рядків, {(дата,пара,раунд)}, {id: ім'я})."""
    keys, kb, names = set(), set(), {}
    for p in glob.glob(os.path.join(data_dir, "*.csv")):
        with open(p, newline="", encoding="utf-8", errors="replace") as f:
            for r in csv.DictReader(f):
                keys.add((r.get("tourney_id"), r.get("match_num"), norm_name(r.get("winner_name")), norm_name(r.get("loser_name")), r.get("round")))
                kb.add((r.get("tourney_date"), frozenset((norm_name(r.get("winner_name")), norm_name(r.get("loser_name")))), (r.get("round") or "").upper()))
                for s in ("winner", "loser"):
                    pid = (r.get(s + "_id") or "").strip()
                    if pid and pid != "0":
                        names[pid] = (r.get(s + "_name") or "").strip()
    return keys, kb, names


def gate(src_dir, data_dir=None, today=None):
    """-> {files:{назва:{...}}, blockers:[...], warnings:[...]}. blockers забороняють --apply (крім --force)."""
    data_dir = data_dir or DATA_DIR
    today = today or datetime.date.today()
    keys, kb, names = _existing_index(data_dir)
    rep = {"files": {}, "blockers": [], "warnings": [], "added_by_year": Counter(), "added_qual": 0, "added_main": 0}
    for p in sorted(glob.glob(os.path.join(src_dir, "*.csv"))):
        fn = os.path.basename(p)
        c = Counter()
        conflicts = []
        with open(p, newline="", encoding="utf-8", errors="replace") as f:
            for r in csv.DictReader(f):
                w, l = (r.get("winner_name") or "").strip(), (r.get("loser_name") or "").strip()
                k = (r.get("tourney_id"), r.get("match_num"), norm_name(w), norm_name(l), r.get("round"))
                if k in keys:
                    c["вже є"] += 1
                    continue
                c["нові"] += 1
                try:
                    d = int(r["tourney_date"])
                    dd = datetime.date(d // 10000, d // 100 % 100, d % 100)
                except (KeyError, ValueError, TypeError):
                    c["некоректна дата"] += 1
                    continue
                if dd > today + datetime.timedelta(days=14):
                    c["дата з майбутнього"] += 1
                if not w or not l or norm_name(w) == norm_name(l):
                    c["порожнє ім'я або переможець = суперник"] += 1
                sc = (r.get("score") or "").strip()
                if sc and not any(t in sc for t in ("W/O", "DEF", "RET", "WO")) and parse_score(sc, True) is None:
                    c["рахунок не розпізнано"] += 1
                if (kb_key := (r.get("tourney_date"), frozenset((norm_name(w), norm_name(l))), (r.get("round") or "").upper())) in kb:
                    c["той самий матч уже є під іншим tourney_id/файлом"] += 1
                for s, nm in (("winner", w), ("loser", l)):
                    pid = (r.get(s + "_id") or "").strip()
                    if pid and pid != "0" and pid in names and norm_name(names[pid]) != norm_name(nm):
                        conflicts.append(f"ID {pid}: «{names[pid]}» у базі, «{nm}» у файлі")
                rd = (r.get("round") or "").upper()
                rep["added_by_year"][d // 10000] += 1
                if rd in ("Q", "Q1", "Q2", "Q3", "Q4"):
                    rep["added_qual"] += 1
                else:
                    rep["added_main"] += 1
        c["конфлікти ID"] = len(conflicts)
        rep["files"][fn] = dict(c)
        rep["files"][fn]["_conflicts"] = conflicts[:5]
        for key, text in (("некоректна дата", "некоректні дати"), ("дата з майбутнього", "дати з майбутнього"), ("порожнє ім'я або переможець = суперник", "некоректні імена"),
                          ("конфлікти ID", "конфлікти ID–ім'я з наявною базою")):
            if c.get(key):
                rep["blockers"].append(f"{fn}: {text}: {c[key]}")
        for key in ("рахунок не розпізнано", "той самий матч уже є під іншим tourney_id/файлом"):
            if c.get(key):
                rep["warnings"].append(f"{fn}: {key}: {c[key]}")
    return rep


def record_import(source, license_, url, files, snapshot, added, path=None):
    data = {"source": source, "license": license_, "url": url, "snapshot_before": snapshot, "rows_added": added,
            "files": [{"name": os.path.basename(f), "sha256": _sha(f)} for f in files]}
    return _ledger.append_record(path or PROV_LOG, "import", data)

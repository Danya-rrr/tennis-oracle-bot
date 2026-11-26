"""Аудит історичної бази (CSV формату Sackmann) і безпечне оновлення бази: знімки, відкат, поетапний імпорт.

`data-audit`   - повнота (за роками, рівнями, кваліфікацією, місяцями, турнірами), дублікати, ідентифікація гравчинь,
                 часові мітки, внутрішні суперечності (гравчиня грає після поразки в тому самому турнірі). Нічого не змінює.
`data-snapshot`/`data-rollback` - знімок data/ з контрольними сумами і повернення до нього (перед відкатом робиться ще один знімок).
`data-import`  - поетапне додавання CSV з іншої папки: за замовчуванням лише звіт («що додасться, що зміниться, що буде втрачено»);
                 `--apply` спершу робить знімок і не дозволяє замінити файл, якщо втрачаються рядки (без `--force`).
Оригінали ніколи не редагуються на місці без знімка.
"""
import csv, datetime, glob, hashlib, json, os, shutil, statistics, sys, time
from collections import Counter, defaultdict

from .util import norm_name
from .config import DATA_DIR, HERE, ROUND_ORDER
from .data import parse_score

SNAP_DIR = os.path.join(HERE, "data_snapshots")
QUAL = ("Q1", "Q2", "Q3", "Q4", "Q")


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _valid_date(v):
    try:
        v = int(v)
        datetime.date(v // 10000, v // 100 % 100, v % 100)
        return True
    except (ValueError, TypeError):
        return False


def _level_of(r):
    lv = (r.get("tourney_level") or "").strip()
    tn = (r.get("tourney_name") or "").strip()
    digits = "".join(ch for ch in (lv if lv[:1].isdigit() or lv[:1] == "W" else tn.split(" ")[0]) if ch.isdigit())
    n = int(digits) if digits else 0
    if lv in ("P", "PM", "I", "G", "D", "F", "T1", "T2", "T3", "T4", "T5"):
        return "WTA-тур"
    return "W10-15" if n in (10, 15) else "W25/35/40" if n in (20, 25, 30, 35, 40) else "W50+" if n >= 50 else "WTA-тур" if lv else "?"      # з 2024 W25 перейменовано на W35


def audit(data_dir=None, today=None, resolve=None):
    """-> словник результатів аудиту (див. render)."""
    data_dir = data_dir or DATA_DIR
    today = today or datetime.date.today()
    files = sorted(glob.glob(os.path.join(data_dir, "*.csv")))
    rep = {"files": [], "rows": 0, "problems": []}
    year_level = defaultdict(Counter)
    year_q = defaultdict(lambda: [0, 0])               # рік -> [рядків кваліфікації, усього ITF]
    year_t = defaultdict(lambda: [0, 0])               # рік -> [турнірів із кваліфікацією, усього турнірів]
    month_rows = Counter()
    ids_by_name, names_by_id = defaultdict(set), defaultdict(set)
    norm_raw, tok_raw = defaultdict(set), defaultdict(set)
    keys_a, keys_b, exact = Counter(), Counter(), Counter()
    first_seen = {}
    tourn = defaultdict(lambda: {"main": 0, "q": 0, "draw": None, "level": "?", "year": 0, "file": ""})
    cnt = Counter()
    dup_files, first_file_exact = Counter(), {}
    ex = defaultdict(list)
    after_loss_state = {}
    for path in files:
        base = os.path.basename(path)
        is_fs = "_fs_" in base
        n_rows = 0
        try:
            fy = int("".join(ch for ch in base if ch.isdigit())[-4:])
        except ValueError:
            fy = None
        with open(path, newline="", encoding="utf-8", errors="replace") as f:
            for r in csv.DictReader(f):
                n_rows += 1
                d_raw = r.get("tourney_date")
                w, l = (r.get("winner_name") or "").strip(), (r.get("loser_name") or "").strip()
                if resolve is not None and w and l:                      # стан ПІСЛЯ реєстру ідентичностей (CSV не змінюються)
                    w, l = resolve(w, (r.get("winner_id") or "").strip()), resolve(l, (r.get("loser_id") or "").strip())
                if not _valid_date(d_raw) or not w or not l:
                    cnt["битий рядок (дата або імена)"] += 1
                    if len(ex["bad"]) < 5:
                        ex["bad"].append(f"{base}: {d_raw!r} {w!r} {l!r}")
                    continue
                d = int(d_raw)
                dd = datetime.date(d // 10000, d // 100 % 100, d % 100)
                if dd > today + datetime.timedelta(days=14):
                    cnt["дата з майбутнього"] += 1
                if not is_fs and dd.weekday() != 0:
                    cnt["дата не понеділок (у Sackmann це тиждень турніру)"] += 1
                if fy and not is_fs and not (datetime.date(fy - 1, 12, 1) <= dd <= datetime.date(fy + 1, 1, 31)):
                    cnt["дата поза роком файлу"] += 1
                if w == l:
                    cnt["переможець = суперник"] += 1
                score = (r.get("score") or "").strip()
                rd = (r.get("round") or "").strip().upper()
                is_wo = any(t in score for t in ("W/O", "DEF", "WO"))
                if is_wo:
                    cnt["W/O або DEF (виключаються з навчання)"] += 1
                elif not score:
                    cnt["немає рахунку"] += 1
                elif "RET" not in score and parse_score(score, True) is None:
                    cnt["рахунок не розпізнано"] += 1
                    if len(ex["score"]) < 5:
                        ex["score"].append(f"{base}: {score}")
                lvl = _level_of(r)
                itf = lvl != "WTA-тур"
                y = d // 10000
                year_level[y][lvl] += 1
                month_rows[d // 100] += 1
                if itf:
                    year_q[y][1] += 1
                    year_q[y][0] += rd in QUAL
                tid = (r.get("tourney_id") or "").strip()
                t = tourn[(y, tid or f"{base}:{r.get('tourney_name')}:{d}")]
                t["level"], t["year"], t["file"] = lvl, y, base
                try:
                    t["draw"] = int(float(r.get("draw_size")))
                except (TypeError, ValueError):
                    pass
                t["q" if rd in QUAL else "main"] += 1
                # ідентичність
                wid, lid = (r.get("winner_id") or "").strip(), (r.get("loser_id") or "").strip()
                for nm, pid in ((w, wid), (l, lid)):
                    norm_raw[norm_name(nm)].add(nm)
                    tok_raw[" ".join(sorted(norm_name(nm).split()))].add(nm)
                    if pid and pid not in ("0", ""):
                        ids_by_name[nm].add(pid)
                        names_by_id[pid].add(nm)
                # дублікати
                pair = frozenset((norm_name(w), norm_name(l)))
                ka = (tid, rd, pair, r.get("match_num"))
                kb = (d, pair, rd)
                keys_a[(tid, rd, pair)] += 1
                keys_b[kb] += 1
                if kb in first_seen and first_seen[kb] != base:
                    cnt["той самий матч у різних файлах (дата+пара+раунд)"] += 1
                first_seen.setdefault(kb, base)
                ek = tuple(r.get(k) for k in ("tourney_id", "match_num", "winner_name", "loser_name", "score", "round"))
                exact[ek] += 1
                if exact[ek] > 1:
                    dup_files[(first_file_exact.get(ek, "?"), base)] += 1
                else:
                    first_file_exact[ek] = base
                # суперечності: гравчиня грає в турнірі після поразки
                if tid and rd in ROUND_ORDER and ROUND_ORDER[rd] in (1, 2, 3, 4, 7, 8, 9, 10, 11, 12, 14):      # без RR/BR/ER: там гравчиня може грати після поразки
                    st = after_loss_state.setdefault((y, tid), {"lost": {}, "rows": []})
                    st["rows"].append((ROUND_ORDER[rd], norm_name(w), norm_name(l)))
        rep["files"].append({"file": base, "rows": n_rows})
        rep["rows"] += n_rows
    for (y, tid), st in after_loss_state.items():
        lost = {}
        for ro, w, l in sorted(st["rows"]):
            for p in (w, l):
                if p in lost and lost[p] < ro and (lost[p] <= 4) == (ro <= 4):
                    cnt["грає після поразки в тому самому турнірі"] += 1
                    if len(ex["after"]) < 8:
                        ex["after"].append(f"{y} {tid}: {p}")
            lost.setdefault(l, ro)
    cnt["точні дублікати рядків"] = sum(v - 1 for v in exact.values() if v > 1)
    cnt["дублікати (турнір+раунд+пара)"] = sum(v - 1 for v in keys_a.values() if v > 1)
    cnt["імена з кількома ID"] = sum(1 for v in ids_by_name.values() if len(v) > 1)
    cnt["ID з кількома іменами"] = sum(1 for v in names_by_id.values() if len(v) > 1)
    cnt["різні написання з однаковим нормалізованим іменем"] = sum(1 for v in norm_raw.values() if len(v) > 1)
    cnt["різний порядок слів у імені (можлива одна гравчиня)"] = sum(1 for v in tok_raw.values() if len(v) > 1)
    ex["ids"] = [f"{pid}: {sorted(v)[:3]}" for pid, v in names_by_id.items() if len(v) > 1][:8]
    ex["norm"] = [str(sorted(v)) for v in norm_raw.values() if len(v) > 1][:8]
    ex["tok"] = [str(sorted(v)) for v in tok_raw.values() if len(v) > 1][:8]
    # повнота
    rep["counts"] = dict(cnt)
    rep["dup_files"] = {f"{a} -> {b}": n for (a, b), n in dup_files.most_common(8)}
    rep["examples"] = dict(ex)
    levels = ("W10-15", "W25/35/40", "W50+", "WTA-тур")
    last_y = max(year_level, default=0)
    last_m = max(month_rows, default=0) % 100 if month_rows else 12
    ref = {}                                   # еталон для року Y: медіана двох попередніх повних нековідних років; для неповного року пропорційно місяцям
    def _ref(y, lv):
        prev = [yy for yy in sorted(year_level, reverse=True) if yy < y and yy not in (2020, 2021)][:2]
        base_ = statistics.median([year_level[yy][lv] for yy in prev]) if prev else 0
        return base_ * (last_m / 12.0 if y == last_y and last_m < 12 else 1.0)
    for y in year_level:
        for lv in levels:
            ref[(y, lv)] = _ref(y, lv)
    rep["year_level"] = {y: dict(year_level[y]) for y in sorted(year_level)}
    rep["reference_rows"] = {f"{y} {lv}": v for (y, lv), v in ref.items()}
    low = []
    for y in sorted(year_level):
        for lv in levels:
            if y >= 2012 and y not in (2020, 2021) and ref[(y, lv)] >= 200 and year_level[y][lv] < 0.7 * ref[(y, lv)]:
                low.append((y, lv, year_level[y][lv], ref[(y, lv)]))
    rep["underrepresented"] = low
    rep["qual_share"] = {y: (q / tot if tot else None, q, tot) for y, (q, tot) in sorted(year_q.items())}
    for t in tourn.values():
        if t["level"] != "WTA-тур":
            year_t[t["year"]][1] += 1
            year_t[t["year"]][0] += t["q"] > 0
    rep["tourn_with_qual"] = {y: (a / b if b else None, a, b) for y, (a, b) in sorted(year_t.items())}
    inc = defaultdict(lambda: [0, 0])
    for t in tourn.values():
        if t["draw"] and t["draw"] >= 16 and t["main"] > 0:
            inc[t["year"]][1] += 1
            inc[t["year"]][0] += t["main"] < 0.8 * (t["draw"] - 1)
    rep["incomplete_tournaments"] = {y: (a / b if b else None, a, b) for y, (a, b) in sorted(inc.items())}
    months = sorted(month_rows)
    by_m = defaultdict(list)
    for m in months:
        if m // 100 not in (2020, 2021):
            by_m[m % 100].append(month_rows[m])
    gaps = []
    for m in months:
        if m // 100 >= 2022:
            med = statistics.median(by_m[m % 100]) if by_m[m % 100] else 0
            if med and month_rows[m] < 0.6 * med and m < today.year * 100 + today.month:
                gaps.append((m, month_rows[m], med))
    rep["month_gaps"] = gaps
    rep["last_date"] = max((m for m in months), default=0)
    # підсумок проблем
    P = rep["problems"]
    if low:
        P.append(f"недостатньо рядків (<70 % еталона) у {len(low)} парах рік×рівень, найгірші: " + "; ".join(f"{y} {lv}: {n} з {r:.0f}" for y, lv, n, r in sorted(low, key=lambda x: x[2] / x[3])[:5]))
    for y, (sh, q, tot) in rep["qual_share"].items():
        if y >= 2022 and sh is not None and tot > 5000:
            ref_sh = statistics.median([v[0] for yy, v in rep["qual_share"].items() if 2022 <= yy <= 2024 and v[0] is not None] or [0])
            if ref_sh and sh < 0.5 * ref_sh:
                P.append(f"{y}: частка рядків кваліфікації {sh:.1%} проти еталона {ref_sh:.1%} (кваліфікацій бракує)")
    if gaps:
        P.append("місяці з провалом у кількості матчів (<60 % медіани): " + ", ".join(f"{m}: {n} з {med:.0f}" for m, n, med in gaps[:8]))
    for k, v in cnt.items():
        if v and not k.startswith("W/O") and k not in ("дата не понеділок (у Sackmann це тиждень турніру)",):
            P.append(f"{k}: {v}")
    return rep


def render(rep):
    L = [f"АУДИТ БАЗИ: файлів {len(rep['files'])}, рядків {rep['rows']}, остання дата {rep['last_date']}", ""]
    L.append("Рядків за роками й рівнями (проблема, якщо <70 % медіани двох попередніх повних років; з 2024 W25 перейменовано на W35):")
    levels = ("W10-15", "W25/35/40", "W50+", "WTA-тур")
    L.append(f"   {'рік':<6}" + "".join(f"{lv:>10}" for lv in levels) + f"{'частка Q':>10}{'турн. з Q':>11}{'неповних':>10}")
    for y, d in rep["year_level"].items():
        if y < 2010:
            continue
        qs = rep["qual_share"].get(y, (None,))[0]
        tq = rep["tourn_with_qual"].get(y, (None,))[0]
        ic = rep["incomplete_tournaments"].get(y, (None,))[0]
        L.append(f"   {y:<6}" + "".join(f"{d.get(lv, 0):>10}" for lv in levels) + (f"{qs:>10.1%}" if qs is not None else f"{'':>10}")
                 + (f"{tq:>11.1%}" if tq is not None else f"{'':>11}") + (f"{ic:>10.1%}" if ic is not None else f"{'':>10}"))
    L += ["", "Недопредставлено (рік, рівень, рядків, еталон): " + (", ".join(f"{y} {lv}: {n} з {r:.0f}" for y, lv, n, r in rep["underrepresented"]) or "немає")]
    L += ["", "Знайдені аномалії (кількість):"]
    for k, v in sorted(rep["counts"].items(), key=lambda x: -x[1]):
        if v:
            L.append(f"   {v:>8}  {k}")
    if rep.get("dup_files"):
        L.append("Дублікати за парами файлів: " + "; ".join(f"{k}: {v}" for k, v in rep["dup_files"].items()))
    for title, key in (("Приклади: ID з кількома іменами", "ids"), ("Приклади: однакове нормалізоване ім'я", "norm"), ("Приклади: різний порядок слів", "tok"),
                       ("Приклади: гравчиня грає після поразки", "after"), ("Приклади: нерозпізнаний рахунок", "score"), ("Приклади: биті рядки", "bad")):
        if rep["examples"].get(key):
            L.append(title + ": " + " | ".join(rep["examples"][key][:5]))
    L += ["", f"ПРОБЛЕМИ ({len(rep['problems'])}):"] + [f"   - {p}" for p in rep["problems"]]
    return "\n".join(L)


# ---------- знімки, відкат, імпорт ----------
def snapshot(note="", data_dir=None, snap_dir=None):
    data_dir, snap_dir = data_dir or DATA_DIR, snap_dir or SNAP_DIR
    ts = time.strftime("%Y%m%d-%H%M%S")
    dst = os.path.join(snap_dir, ts)
    n = 0
    while os.path.exists(dst):
        n += 1
        dst = os.path.join(snap_dir, f"{ts}-{n}")
    os.makedirs(dst)
    man = {"created": ts, "note": note, "files": {}}
    for p in sorted(glob.glob(os.path.join(data_dir, "*.csv"))):
        shutil.copy2(p, dst)
        with open(p, newline="", encoding="utf-8", errors="replace") as f:
            rows = max(sum(1 for _ in f) - 1, 0)
        man["files"][os.path.basename(p)] = {"sha256": _sha(p), "size": os.path.getsize(p), "rows": rows}
    with open(os.path.join(dst, "MANIFEST.json"), "w", encoding="utf-8") as f:
        json.dump(man, f, ensure_ascii=False, indent=1)
    return os.path.basename(dst), man


def verify_snapshot(name, snap_dir=None):
    d = os.path.join(snap_dir or SNAP_DIR, name)
    with open(os.path.join(d, "MANIFEST.json"), encoding="utf-8") as f:
        man = json.load(f)
    bad = [fn for fn, m in man["files"].items() if not os.path.exists(os.path.join(d, fn)) or _sha(os.path.join(d, fn)) != m["sha256"]]
    return not bad, bad, man


def rollback(name, data_dir=None, snap_dir=None):
    from . import expguard
    data_dir, snap_dir = data_dir or DATA_DIR, snap_dir or SNAP_DIR
    expguard.guard_write("data-rollback", os.path.join(data_dir, "wta_matches_0000.csv"))     # канонічний шлях: data_dir у будь-якому записі
    ok, bad, man = verify_snapshot(name, snap_dir)
    if not ok:
        raise ValueError("знімок пошкоджено (контрольна сума не збігається): " + ", ".join(bad))
    pre, _ = snapshot("перед відкатом до " + name, data_dir, snap_dir)
    for p in glob.glob(os.path.join(data_dir, "*.csv")):
        os.remove(p)
    for fn in man["files"]:
        shutil.copy2(os.path.join(snap_dir, name, fn), os.path.join(data_dir, fn))
    return pre, len(man["files"])


def _row_keys(path):
    keys = set()
    with open(path, newline="", encoding="utf-8", errors="replace") as f:
        for r in csv.DictReader(f):
            keys.add((r.get("tourney_id"), r.get("match_num"), norm_name(r.get("winner_name")), norm_name(r.get("loser_name")), r.get("round")))
    return keys


def plan_import(src_dir, data_dir=None):
    """-> [{file, action: new|same|extend|lossy|conflict, add, lose}]. Файли лише порівнюються."""
    data_dir = data_dir or DATA_DIR
    out = []
    for p in sorted(glob.glob(os.path.join(src_dir, "*.csv"))):
        fn = os.path.basename(p)
        cur = os.path.join(data_dir, fn)
        if not os.path.exists(cur):
            out.append({"file": fn, "action": "new", "add": len(_row_keys(p)), "lose": 0})
            continue
        if _sha(p) == _sha(cur):
            out.append({"file": fn, "action": "same", "add": 0, "lose": 0})
            continue
        a, b = _row_keys(p), _row_keys(cur)
        add, lose = len(a - b), len(b - a)
        out.append({"file": fn, "action": "extend" if not lose and add else "lossy" if lose else "same", "add": add, "lose": lose})
    return out


def apply_import(src_dir, plan, data_dir=None, snap_dir=None, force=False):
    from . import expguard
    data_dir = data_dir or DATA_DIR
    for x in plan:                                   # перевірка всіх цілей до першого запису
        if x["action"] in ("new", "extend", "lossy"):
            expguard.guard_write("data-import", os.path.join(data_dir, x["file"]))
    lossy = [x for x in plan if x["action"] == "lossy"]
    if lossy and not force:
        raise ValueError("заміна втратила б рядки: " + ", ".join(f"{x['file']} (−{x['lose']})" for x in lossy) + "; перегляньте звіт, потім --force")
    name, _ = snapshot("перед імпортом з " + src_dir, data_dir, snap_dir)
    n = 0
    for x in plan:
        if x["action"] in ("new", "extend") or (x["action"] == "lossy" and force):
            shutil.copy2(os.path.join(src_dir, x["file"]), os.path.join(data_dir, x["file"]))
            expguard.log_import("data-import", os.path.join(data_dir, x["file"]))
            n += 1
    return name, n


# ---------- команди ----------
def data_audit_cmd(a):
    resolve = None
    if getattr(a, "identity_log", None):
        from .identity import get_resolver
        resolve = get_resolver(a.identity_log)
        if resolve is None:
            sys.exit("Реєстр ідентичностей порожній, відсутній або пошкоджений: " + a.identity_log)
    rep = audit(a.data_dir, resolve=resolve)
    print(render(rep))
    if a.out:
        from .expguard import check_out_path
        check_out_path(a.out)
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(rep, f, ensure_ascii=False, indent=1, default=str)
        print(f"\nJSON: {a.out}")


def data_snapshot_cmd(a):
    name, man = snapshot(a.note or "")
    print(f"Знімок {name}: файлів {len(man['files'])}, рядків {sum(m['rows'] for m in man['files'].values())} -> {os.path.join(SNAP_DIR, name)}")


def data_rollback_cmd(a):
    if not a.name:
        if not os.path.isdir(SNAP_DIR):
            sys.exit("Знімків немає")
        for n in sorted(os.listdir(SNAP_DIR)):
            ok, bad, man = verify_snapshot(n)
            print(f"  {n}  файлів {len(man['files'])}  {'OK' if ok else 'ПОШКОДЖЕНО'}  {man.get('note', '')}")
        return
    if not a.yes:
        ok, bad, man = verify_snapshot(a.name)
        sys.exit(f"Знімок {a.name}: {'цілий' if ok else 'ПОШКОДЖЕНИЙ'}, файлів {len(man['files'])}. Для відкату додай --yes (поточний стан теж буде збережено знімком).")
    try:
        pre, n = rollback(a.name)
    except ValueError as e:
        sys.exit(str(e))
    print(f"Відкат до {a.name}: файлів {n}. Попередній стан збережено як {pre}. Не забудь `build`.")


def data_import_cmd(a):
    from . import backfill_guard as G
    if not os.path.isdir(a.src):
        sys.exit("Папки немає: " + a.src)
    plan = plan_import(a.src)
    for x in plan:
        print(f"  {x['action']:<7} {x['file']}  +{x['add']} рядків  −{x['lose']}")
    g = G.gate(a.src)
    print(f"Якість нових рядків: основна сітка +{g['added_main']}, кваліфікація +{g['added_qual']}; за роками: " + ", ".join(f"{y}: {n}" for y, n in sorted(g["added_by_year"].items())))
    for fn, c in g["files"].items():
        print(f"  {fn}: " + ", ".join(f"{k}: {v}" for k, v in c.items() if not k.startswith("_") and v))
    for b in g["blockers"]:
        print("  БЛОКЕР: " + b)
    for w in g["warnings"]:
        print("  увага: " + w)
    dup = [f for f in glob.glob(os.path.join(a.src, "*.csv")) if G.already_imported(_sha(f))]
    for f in dup:
        print(f"  УЖЕ ІМПОРТУВАЛИСЬ: {os.path.basename(f)} (захист від повторного імпорту)")
    if not a.apply:
        print("Лише звіт (нічого не змінено). Застосувати: --apply --source НАЗВА --license ЛІЦЕНЗІЯ [--url URL] (спершу буде зроблено знімок).")
        return
    if not a.source or not a.license:
        sys.exit("Для --apply потрібні --source і --license: походження кожного імпорту фіксується")
    if dup:
        sys.exit("Повторний імпорт цих файлів заборонено")
    if g["blockers"] and not a.force:
        sys.exit("Імпорт заблоковано перевіркою якості: " + "; ".join(g["blockers"]))
    try:
        name, n = apply_import(a.src, plan, force=a.force)
    except ValueError as e:
        sys.exit(str(e))
    files = [os.path.join(a.src, x["file"]) for x in plan if x["action"] in ("new", "extend") or (x["action"] == "lossy" and a.force)]
    G.record_import(a.source, a.license, a.url or "", files, name, sum(x["add"] for x in plan))
    print(f"Застосовано файлів: {n}. Знімок до змін: {name} (відкат: data-rollback {name} --yes). Походження записано в data_provenance.jsonl. Далі: build.")

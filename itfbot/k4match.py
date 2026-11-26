"""K4, вищий шар (крок 2 і крок 4 плану; §3.3, §3.7, §4.3): окреме читання CSV (RA11), зіставник фактів за правилами 1–7,
відсічка until для ретроспективних версій. Примітиви (токени, класи, вікна) — у k4.py, нижньому шарі, який імпортує expguard;
цей модуль читає data і identity, тому живе вище й експортує примітиви для зручності."""
import datetime, re

from .k4 import (CLASS_WINDOW, STOP, _date, is_candidate, names_relation, pair_key, row_class, s_window, src_kind,  # noqa: F401
                 tourn_tokens, window_overlap)
from .util import norm_name


# ======================= крок 4: окреме читання CSV і зіставник (план §3.7, §4.3) =======================
K4_ID_RULE = False            # правило 3 (збіг flashscoreId = match_id) вимкнене до сухого прогону: простори id не перевірені (N7)
ISOLATION_DAYS = 21           # правило 5: «пари немає в інших рядках ±21 день від S»
STATUSES = ("FACT", "NOT_FOUND", "AMBIGUOUS", "TOURNAMENT_MISMATCH", "WALKOVER")
_WO_TOKENS = ("W/O", "DEF", "WO")          # ті самі ознаки, за якими load_matches відкидає рядок як матч без гри


def _rd_norm(rd):
    r = re.sub(r"\s+", "", str(rd or "")).upper()
    return r or None


def read_rows(data_dir=None, manifest=None, identity=True):
    """RA11: окремий прохід по CSV для K4 (load_matches не змінюється). Лише файли зафіксованого маніфесту (M6), кожен
    читається як байти один раз і звіряється з SHA маніфесту (provenance.read_manifest_files). Фільтри — як у load_matches
    (ціла дата, непорожні імена), крім W/O: такі рядки зберігаються з wo=True, щоб K4 давав WALKOVER, а не NOT_FOUND.
    Імена — тим самим розпізнавачем, що й load_matches(identity=True) / b5.settle (identity.get_resolver(None)).
    -> (рядки, маніфест, [нові файли поза маніфестом — не читались])."""
    import csv, io
    from . import provenance as _prov
    from .data import parse_score, parse_sets
    from .identity import get_resolver
    man = manifest if manifest is not None else _prov.data_manifest(data_dir)
    blobs, extra = _prov.read_manifest_files(man, data_dir)
    resolve = None if identity is False else get_resolver(None if identity is True else identity)
    raw = []
    for name in sorted(blobs):
        if not name.startswith("wta"):
            continue
        kind = src_kind(name)
        fsha = man["files"][name]["sha256"]
        text = blobs[name].decode("utf-8", "replace")
        for i, r in enumerate(csv.DictReader(io.StringIO(text, newline="")), 1):
            try:
                date = int(r["tourney_date"])
                w_raw, l_raw = r["winner_name"].strip(), r["loser_name"].strip()
            except (KeyError, ValueError, AttributeError):
                continue
            if not w_raw or not l_raw:
                continue
            raw.append((name, kind, fsha, i, date, w_raw, l_raw, r))
    tid_dates = {}
    for name, kind, _, _, date, _, _, r in raw:
        tid = (r.get("tourney_id") or "").strip()
        if tid and kind != "fs":
            tid_dates.setdefault((kind, tid), set()).add(date)
    rows = []
    for name, kind, fsha, i, date, w_raw, l_raw, r in raw:
        w, l = w_raw, l_raw
        if resolve is not None:
            w = resolve(w, (r.get("winner_id") or "").strip())
            l = resolve(l, (r.get("loser_id") or "").strip())
        score = r.get("score", "") or ""
        wo = any(t in score for t in _WO_TOKENS)
        lv = (r.get("tourney_level") or "").strip()
        tn = (r.get("tourney_name") or "").strip()
        tid = (r.get("tourney_id") or "").strip()
        itf = lv[:1].isdigit() or lv == "S" or (lv[:1] == "W" and lv[1:2].isdigit()) or (tn[:1] == "W" and tn[1:2].isdigit())
        mtb = kind == "fs" or (itf and date >= 20190101)
        try:
            _date(date)
            ok_date = True
        except (ValueError, TypeError):
            ok_date = False
        cls = row_class(kind, lv, r.get("draw_size"), date, tid_multi_dates=len(tid_dates.get((kind, tid), ())) > 1,
                        has_tid=bool(tid)) if ok_date else "D"
        ps = None if wo else parse_score(score, mtb)
        rows.append({"src": name, "src_kind": kind, "file_sha256": fsha, "line": i, "tid": tid, "tourney": tn,
                     "tokens": tourn_tokens(tn), "lvl": lv or (tn.split(" ")[0] if tn else ""), "draw": (r.get("draw_size") or "").strip(),
                     "date": date, "date_ok": ok_date, "date_kind": "exact" if kind == "fs" else "week", "cls": cls,
                     "rd": (r.get("round") or "").strip().upper(), "rd_norm": _rd_norm(r.get("round")),
                     "mid": (r.get("match_id") or "").strip() or None, "w_raw": w_raw, "l_raw": l_raw, "w": w, "l": l,
                     "score": score, "sets": None if wo else parse_sets(score, mtb), "total": ps[0] if ps else None,
                     "ret": "RET" in score, "wo": wo, "mtb": mtb})
    return rows, man, extra


def _initials_ok(full, short):
    """short — скорочене ім'я з бази (напр. «Kostyuk M.» чи «M. Kostyuk»): усі довгі токени є в full, кожна ініціала —
    перша літера окремого іншого токена full; потрібні хоча б одна ініціала й один довгий токен."""
    ft, st = norm_name(full).split(), norm_name(short).split()
    longs, inits = [t for t in st if len(t) > 1], [t for t in st if len(t) == 1]
    if not longs or not inits:
        return False
    rest = list(ft)
    for t in longs:
        if t not in rest:
            return False
        rest.remove(t)
    for c in inits:
        hit = next((t for t in rest if t[:1] == c), None)
        if hit is None:
            return False
        rest.remove(hit)
    return True


def _is_short(name):
    return any(len(t) == 1 for t in norm_name(name).split())


class Index:
    """Індекс рядків read_rows: за парою і за датою (ізоляція ±21 день, правило ініціалів)."""

    def __init__(self, rows):
        self.rows = rows
        self.by_pair, self.by_date = {}, {}
        for r in rows:
            if not r["date_ok"]:
                continue
            self.by_pair.setdefault(pair_key(r["w"], r["l"]), []).append(r)
            self.by_date.setdefault(_date(r["date"]).toordinal(), []).append(r)


def _in_window(r, S):
    lo, hi = s_window(r["cls"], r["date"])
    return lo <= S <= hi


def _cand(r, status):
    return {"src": r["src"], "src_kind": r["src_kind"], "file_sha256": r["file_sha256"], "line": r["line"], "tid": r["tid"],
            "date": r["date"], "cls": r["cls"], "rd": r["rd"], "mid": r["mid"], "tourney": r["tourney"], "tokens": sorted(r["tokens"]),
            "wo": r["wo"], "status": status}


def s_day(start_ts):
    return datetime.datetime.fromtimestamp(start_ts, datetime.timezone.utc).date()


def match(index, pred, data_manifest_sha256=None, identity_log_sha256=None):
    """Правила K4 1–7 для одного прогнозу. pred: {p1, p2 (імена як у моделі), S (unix ts планового старту, UTC),
    tournament (назва з розкладу), flashscore_id}. -> {status, rule, flags, row | None, match_basis}.
    Без доказу дубля факт не береться: сумнів -> AMBIGUOUS / NOT_FOUND (план §3.7)."""
    S_day = s_day(pred["S"])
    S = S_day.toordinal()
    ptok = tourn_tokens(pred.get("tournament"))
    fsid = str(pred.get("flashscore_id") or "").strip() or None
    basis = {"rule": None, "window": {"S": S_day.isoformat()}, "data_manifest_sha256": data_manifest_sha256,
             "identity_log_sha256": identity_log_sha256, "candidates": [], "tournament_check": None, "flags": []}

    def done(status, rule=None, row=None, flags=()):
        basis["rule"] = rule
        basis["flags"] = sorted(set(flags))
        if row is not None:
            basis["window"]["cls"] = row["cls"]
            basis["tournament_check"] = names_relation(row["tokens"], ptok)
        return {"status": status, "rule": rule, "flags": basis["flags"], "row": row, "match_basis": basis}

    pk = pair_key(pred["p1"], pred["p2"])
    cands = [r for r in index.by_pair.get(pk, []) if _in_window(r, S)]            # 1. та сама пара, сумісна дата
    kept, excl_t = [], []
    for r in cands:                                                                # 2. жорсткі виключення
        if names_relation(r["tokens"], ptok) == "conflict":
            excl_t.append(r)
            basis["candidates"].append(_cand(r, "excluded_tournament"))
        elif fsid and r["mid"] and fsid != r["mid"]:
            basis["candidates"].append(_cand(r, "excluded_id"))
        else:
            kept.append(r)
    if K4_ID_RULE and fsid:                                                        # 3. вимкнене константою
        same = [r for r in kept if r["mid"] == fsid and not r["wo"]]
        if len(same) == 1:
            basis["candidates"] += [_cand(r, "chosen" if r is same[0] else "duplicate") for r in kept]
            return done("FACT", "id_match", same[0])
    played = [r for r in kept if not r["wo"]]
    wos = [r for r in kept if r["wo"]]
    flags = ["doubtful_date"] if any(r["cls"] == "D" for r in kept) else []
    if not kept:                                                                   # 4. немає кандидатів
        if not cands:
            ini = _initials(index, pred, S, ptok)                                  # 7. лише якщо 1–6 не дали кандидатів
            if ini is not None:
                return ini(done, basis)
        return done("TOURNAMENT_MISMATCH" if excl_t else "NOT_FOUND")
    if not played:
        basis["candidates"] += [_cand(r, "duplicate") for r in wos]
        return done("WALKOVER", "walkover", wos[0], flags)
    if wos:                                       # дограний матч і W/O тієї самої пари у вікні — суперечність
        basis["candidates"] += [_cand(r, "duplicate") for r in kept]
        return done("AMBIGUOUS", flags=flags)
    if len(played) == 1:                                                           # 5. один кандидат
        r = played[0]
        rel = names_relation(r["tokens"], ptok)
        if rel == "compatible":
            basis["candidates"].append(_cand(r, "chosen"))
            return done("FACT", "unique_tournament", r, flags)
        others = [o for o in index.by_pair.get(pk, []) if o is not r and abs(_date(o["date"]).toordinal() - S) <= ISOLATION_DAYS]
        if rel == "unknown" and not others:
            basis["candidates"].append(_cand(r, "chosen"))
            return done("FACT", "unique_isolated", r, flags + ["tournament_unchecked"])
        basis["candidates"].append(_cand(r, "duplicate"))
        return done("AMBIGUOUS", flags=flags)
    srcs = [r["src"] for r in played]                                              # 6. кілька кандидатів
    ok = len(set(srcs)) == len(srcs)
    ok = ok and all(names_relation(r["tokens"], ptok) == "compatible" for r in played)
    ok = ok and all(names_relation(a["tokens"], b["tokens"]) == "compatible" for i, a in enumerate(played) for b in played[i + 1:])
    ok = ok and all(r["rd_norm"] for r in played) and len({r["rd_norm"] for r in played}) == 1
    ok = ok and all(r["sets"] for r in played)
    ok = ok and len({norm_name(r["w"]) for r in played}) == 1 and len({tuple(map(tuple, r["sets"])) for r in played}) == 1
    if ok:
        chosen = played[0]
        basis["candidates"] += [_cand(r, "chosen" if r is chosen else "duplicate") for r in played]
        return done("FACT", "consistent_duplicates", chosen, flags)
    basis["candidates"] += [_cand(r, "duplicate") for r in played]
    return done("AMBIGUOUS", flags=flags)


def _initials(index, pred, S, ptok):
    """Правило 7: ім'я в базі скорочене, назва СУМІСНА, рівно один кандидат -> initials_tournament."""
    p1, p2 = pred["p1"], pred["p2"]

    def same_or_init(full, db):
        return norm_name(full) == norm_name(db) or (_is_short(db) and _initials_ok(full, db))

    found = []
    for d in range(S - 27, S + 9):                       # будь-яке вікно класу: S − date ∈ [−8; 27]
        for r in index.by_date.get(d, ()):
            if r["wo"] or not _in_window(r, S):
                continue
            if not (_is_short(r["w"]) or _is_short(r["l"])):
                continue
            if not ((same_or_init(p1, r["w"]) and same_or_init(p2, r["l"])) or (same_or_init(p2, r["w"]) and same_or_init(p1, r["l"]))):
                continue
            if names_relation(r["tokens"], ptok) != "compatible":
                continue
            found.append(r)
    if len(found) != 1:
        return None
    r = found[0]

    def fin(done, basis):
        basis["candidates"].append(_cand(r, "chosen"))
        return done("FACT", "initials_tournament", r, ["initials_tournament"] + (["doubtful_date"] if r["cls"] == "D" else []))
    return fin


def fact_fields(pred, row):
    """Факт в орієнтації прогнозу: переможниця (p1/p2), сети p1-першою, тотал геймів (той самий розбір, що в load_matches:
    матч-тайбрейк = 1 гейм), RET. y для T1 і T2 рахує quality.py з цих полів."""
    win_p1 = norm_name(row["w"]) == norm_name(pred["p1"]) or (_is_short(row["w"]) and _initials_ok(pred["p1"], row["w"]))
    sets = row["sets"] or []
    return {"winner_side": "p1" if win_p1 else "p2", "winner": pred["p1"] if win_p1 else pred["p2"],
            "sets_p1_first": [list(s) if win_p1 else [s[1], s[0]] for s in sets], "score_winner_first": row["score"],
            "total_games": row["total"], "ret": row["ret"], "complete": bool(row["total"] is not None and not row["ret"])}


# ======================= крок 2: часова логіка until (план §3.3) =======================
# L — останній можливий день результату, E — найраніший можливий день матчу; дні від дати рядка (для X — дата матчу,
# інакше tourney_date). Константи в коді (входять у маніфест коду); зменшувати без рішення власника заборонено (§3.3 п. 4).
CLASS_L = {"X": 2, "W1": 13, "W2": 20, "D": 27}
CLASS_E = {"X": -1, "W1": -3, "W2": -3, "W2_G": -8, "D": -8}
_CONSERVATIVE = {"X": 0, "W1": 1, "W2": 2, "D": 3}


def row_L(cls, date):
    return _date(date).toordinal() + CLASS_L[cls]


def row_E(cls, date, level=""):
    off = CLASS_E["W2_G"] if cls == "W2" and str(level or "").strip() == "G" else CLASS_E[cls]
    return _date(date).toordinal() + off


def _parse_until(until):
    return datetime.date.fromisoformat(str(until)[:10]).toordinal()


def until_filter(until, data_dir=None):
    """План §3.3: рішення «входить у навчання ретроспективної версії» для кожного рядка. Турнір — цілком: ключ (tourney_id)
    для тижневих джерел (той самий tourney_id у кількох файлах — одне рішення, найконсервативніше), рядки _fs_ і рядки без
    tourney_id — поодинці (без tourney_id -> клас D). Входить лише якщо L(турнір) < until (строго; until — перший заборонений
    день). Рядок з нерозбірною датою не входить. Імена не потрібні: читання без реєстру ідентичностей.
    -> {keep(m), keep_wo((date, w, l, tour)), rows: {included, buffer, undated, by_class}}."""
    u = _parse_until(until)
    rows, _, _ = read_rows(data_dir=data_dir, identity=False)
    t_L, t_cls = {}, {}
    for r in rows:
        if not r["date_ok"] or r["src_kind"] == "fs" or not r["tid"]:
            continue
        L = row_L(r["cls"], r["date"])
        if L > t_L.get(r["tid"], -1):
            t_L[r["tid"]] = L
        if _CONSERVATIVE[r["cls"]] > _CONSERVATIVE.get(t_cls.get(r["tid"]), -1):
            t_cls[r["tid"]] = r["cls"]
    stats = {"included": 0, "buffer": 0, "undated": 0, "by_class": {"X": 0, "W1": 0, "W2": 0, "D": 0}}
    files_included = set()
    for r in rows:
        if r["wo"]:
            continue
        if not r["date_ok"]:
            stats["undated"] += 1
            continue
        if r["src_kind"] == "fs":
            L, cls = row_L("X", r["date"]), "X"
        elif r["tid"]:
            L, cls = t_L[r["tid"]], t_cls[r["tid"]]
        else:
            L, cls = row_L("D", r["date"]), "D"
        if L < u:
            stats["included"] += 1
            stats["by_class"][cls] += 1
            files_included.add(r["src"])
        else:
            stats["buffer"] += 1

    def keep(m):
        try:
            d = _date(m["date"])
        except (ValueError, TypeError):
            return False
        if m.get("fs"):
            return d.toordinal() + CLASS_L["X"] < u
        tid = m.get("tid") or ""
        if tid and tid in t_L:
            return t_L[tid] < u
        return d.toordinal() + CLASS_L["D"] < u

    def keep_wo(x):
        try:
            return _date(x[0]).toordinal() + CLASS_L["D"] < u          # W/O без файлу й турніру: найширший запас
        except (ValueError, TypeError):
            return False

    return {"keep": keep, "keep_wo": keep_wo, "rows": stats, "files_included": files_included}

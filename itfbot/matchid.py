"""Інфраструктура ідентичності матчів: внутрішній match_uid і журнал відповідностей зовнішніх ідентифікаторів `match_xref.jsonl`.

Окремо від реєстру ідентичності ГРАВЦІВ (identity.py): тут лише матчі. Журнал лише для дописування (ledger.py, ланцюг SHA-256).

Рівні відповідності (level):
  exact     однозначний збіг: обидві гравчині, старт (±START_TOL_S), турнір (спільне місце), стать/рівень; рівно один кандидат.
            Також «походження»: перший запис матчу, що створює match_uid.
  verified  підтверджено людиною (resolve confirm).
  fuzzy     частковий збіг або бракує свідчень (немає турніру, інші ініціали, час поза допуском, кілька кандидатів). Лише для огляду.
  none      збігу немає.
У EV, CLV і рішення допускаються ТІЛЬКИ exact і verified (decision_grade). fuzzy і none не допускаються ніколи.

Правила автоматики:
  - ніколи не зливати матчі лише за іменами: потрібні ще час і турнір (місце), а стать/рівень і етап не повинні суперечити;
  - ідентифікатор джерела, уже прив'язаний до match_uid, не може бути прив'язаний до іншого (конфлікт -> запис conflict, перегляд);
  - перенесення (той самий id, інший час, ті самі гравчині) записується як `moved` з історією, дубліката match_uid немає;
  - двозначність (кілька кандидатів, нестача свідчень) -> запис `review`; людина вирішує `resolve`.
Журнал лише дописується; стан відтворюється читанням (build_view). Невідомі типи записів ігноруються (сумісність уперед).
"""
import hashlib, os, re, time, unicodedata

from . import ledger as _ledger
from . import scope as _scope
from .config import HERE
from .util import _LATIN

XREF_FILE = os.path.join(HERE, "match_xref.jsonl")
START_TOL_S = 3600
MOVE_MAX_S = 3 * 86400          # зсув старту до трьох діб ще розглядається як можливе перенесення (лише для перегляду)
EXACT, VERIFIED, FUZZY, NONE = "exact", "verified", "fuzzy", "none"
LEVELS = (EXACT, VERIFIED, FUZZY, NONE)
DECISION_LEVELS = frozenset((EXACT, VERIFIED))

_STOP = frozenset("itf women woman men man womens mens w m singles single qualification qualifying qual main draw final semi semifinal semifinals quarter quarterfinal "
                  "quarterfinals round of first second third pre prequalifying open cup tournament atp wta challenger utr tour pro the de la di".split())
_PLACE_STOP = _STOP | frozenset("r32 r16 r64 r128 sf qf f".split())


def decision_grade(level):
    """Чи рівень допускається в EV, CLV і рішення."""
    return level in DECISION_LEVELS


def _fold_key(s):
    """Стара згортка: літери без розкладу NFKD (ø, đ, ß, ł) випадають. Лише для ключів, уже записаних у match_xref.jsonl
    (matchgate.schedule_key): журнал лише дописується, тож ключ того самого матчу не повинен змінитися. Для порівняння — _fold."""
    return unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()


def _fold(s):
    """Малі латинські літери без діакритики; ø, đ, æ, ß, ł транслітеруються, а не випадають ('Sørensen' -> 'sorensen')."""
    return _fold_key(unicodedata.normalize("NFKD", str(s or "").lower()).translate(_LATIN))   # NFKD спершу: 'ǿ' -> 'ø' + наголос


def name_tokens(name):
    """Множина слів імені (довжина >= 2; ініціали не рахуються)."""
    return frozenset(t for t in re.split(r"[^a-z]+", _fold(name)) if len(t) >= 2)


def _initials(name):
    return frozenset(t for t in re.split(r"[^a-z]+", _fold(name)) if len(t) == 1)


def name_relation(a, b):
    """'equal' (ті самі слова), 'partial' (одне ім'я міститься в іншому або збігається прізвище з сумісним ініціалом), 'different'."""
    A, B = name_tokens(a), name_tokens(b)
    if not A or not B:
        return "different"
    if A == B:
        return "equal"
    if A < B or B < A:
        return "partial"
    common = A & B
    if common:                                     # спільне прізвище, імена різні або скорочені
        rest_a, rest_b = A - common, B - common
        ia, ib = _initials(a) | {t[0] for t in rest_a}, _initials(b) | {t[0] for t in rest_b}
        if not rest_a or not rest_b or (ia & ib):
            return "partial"
    return "different"


_REL_RANK = {"equal": 2, "partial": 1, "different": 0}


def pair_relation(p1, p2, q1, q2):
    """Найкращий збіг пар гравчинь у будь-якому порядку: ('equal'|'partial'|'different')."""
    best = "different"
    for x, y in ((q1, q2), (q2, q1)):
        r1, r2 = name_relation(p1, x), name_relation(p2, y)
        r = min((r1, r2), key=lambda z: _REL_RANK[z])
        if _REL_RANK[r] > _REL_RANK[best]:
            best = r
    return best


def gender_of(*texts):
    t = " ".join(_fold(x) for x in texts if x)
    w = bool(re.search(r"\bwomen\b|\bwomens\b|\bwta\b|\bladies\b|\bw\d{2,3}\b", t))
    m = bool(re.search(r"\bmen\b|\bmens\b|\batp\b|\bm\d{2,3}\b", t))
    if w and not m:
        return "w"
    if m and not w:
        return "m"
    return None


def place_tokens(tournament):
    """Слова місця турніру без службових (рівень, стать, етап)."""
    return frozenset(t for t in re.split(r"[^a-z]+", _fold(tournament)) if len(t) >= 3 and t not in _PLACE_STOP)


def stage_of(*texts):
    cls, _ = _scope.classify_draw(None, *texts)
    return cls


def make_desc(source, source_id, p1, p2, start_ts, tournament=None, category=None, stage=None, extra=None):
    """Опис матчу з джерела. start_ts у секундах UTC. stage: MAIN/QUALIFYING/UNKNOWN (якщо None, береться з тексту)."""
    d = {"source": str(source), "source_id": str(source_id), "p1": str(p1 or ""), "p2": str(p2 or ""),
         "start_ts": None if start_ts is None else float(start_ts), "tournament": tournament or "", "category": category or "",
         "gender": gender_of(category, tournament), "stage": stage or stage_of(tournament, category)}
    if extra:
        d["extra"] = extra
    return d


def is_doubles(desc):
    return "/" in (desc.get("p1") or "") + (desc.get("p2") or "")


def evaluate(a, b):
    """Порівняння двох описів. -> (level, reasons). level лише exact або fuzzy або none; verified ставить тільки людина."""
    why = []
    if is_doubles(a) or is_doubles(b):
        return NONE, ["парна гра: поза межами бота"]
    rel = pair_relation(a["p1"], a["p2"], b["p1"], b["p2"])
    if rel == "different":
        return NONE, ["гравчині різні"]
    if a.get("gender") and b.get("gender") and a["gender"] != b["gender"]:
        return NONE, ["різна стать/рівень"]
    sa, sb = a.get("start_ts"), b.get("start_ts")
    if sa is None or sb is None:
        return FUZZY, ["немає часу старту"]
    dt = abs(sa - sb)
    ok = rel == "equal"
    if rel == "partial":
        why.append("імена збігаються частково")
    if dt > START_TOL_S:
        if dt <= MOVE_MAX_S:
            why.append(f"старт відрізняється на {dt / 3600:.1f} год: можливе перенесення")
            return FUZZY, why
        return NONE, ["старт відрізняється більш ніж на три доби"]
    ta, tb = place_tokens(a.get("tournament")), place_tokens(b.get("tournament"))
    if not ta or not tb:
        why.append("немає назви турніру в одному з джерел")
        ok = False
    elif not (ta & tb):
        return NONE, ["турніри різні за місцем: це не той самий матч (тезки не зливаються)"]
    sta, stb = a.get("stage"), b.get("stage")
    if sta and stb and _scope.UNKNOWN not in (sta, stb) and sta != stb:
        why.append("етап суперечить (кваліфікація/основна сітка)")
        ok = False
    return (EXACT, ["імена, час (±1 год), турнір збігаються"]) if ok else (FUZZY, why)


def _uid_for(source, source_id):
    return "m_" + hashlib.sha1((str(source) + "|" + str(source_id)).encode("utf-8")).hexdigest()[:12]


# ---------- стан із журналу ----------
def build_view(recs):
    """Відтворює стан. -> {'uids': {uid: {...}}, 'links': {(source, id): uid}, 'reviews': {rid: {...}}, 'conflicts': [...]}"""
    uids, links, reviews, conflicts = {}, {}, {}, []
    for r in recs:
        t, d, ts = r.get("type"), r.get("data") or {}, r.get("ts")
        if t == "uid":
            uids[d["uid"]] = {"desc": dict(d["desc"]), "created_ts": ts, "links": {}, "history": [], "origin": (d["desc"]["source"], d["desc"]["source_id"])}
        elif t == "link":
            u = uids.get(d["uid"])
            if u is None:
                continue
            key = (d["source"], d["source_id"])
            u["links"][key] = {"level": d["level"], "found_ts": ts, "evidence": d.get("evidence") or []}
            links[key] = d["uid"]
        elif t == "moved":
            u = uids.get(d["uid"])
            if u is not None:
                u["history"].append({"kind": "moved", "source": d["source"], "source_id": d["source_id"], "old_start": d["old_start"], "new_start": d["new_start"], "found_ts": ts})
                u["desc"]["start_ts"] = d["new_start"]
        elif t == "review":
            reviews[d["rid"]] = {"rid": d["rid"], "desc": d["desc"], "candidates": d.get("candidates") or [], "reason": d.get("reason"), "found_ts": ts, "status": "open", "resolution": None}
        elif t == "resolve":
            rv = reviews.get(d["rid"])
            if rv is not None:
                rv["status"] = d["action"]
                rv["resolution"] = {"uid": d.get("uid"), "ts": ts, "note": d.get("note")}
        elif t == "conflict":
            conflicts.append({"source": d["source"], "source_id": d["source_id"], "uid": d.get("uid"), "reason": d.get("reason"), "desc": d.get("desc"), "found_ts": ts})
    return {"uids": uids, "links": links, "reviews": reviews, "conflicts": conflicts}


def load(path=None):
    path = path or XREF_FILE
    return build_view(_ledger.read_ledger(path))


def _append(path, rtype, data, now):
    return _ledger.append_record(path, rtype, data, now=now)


def _same_review_open(view, desc):
    for rv in view["reviews"].values():
        if rv["status"] == "open" and rv["desc"].get("source") == desc["source"] and rv["desc"].get("source_id") == desc["source_id"]:
            return rv
    return None


# ---------- реєстрація ----------
def register(desc, path=None, now=None):
    """Додає матч із джерела. -> dict(uid, level, action, reasons). action: created | linked | known | moved | review | conflict | skipped.
    Нічого не зливає без однозначного збігу; без запису, якщо стан уже відображає цей опис (повторний імпорт безпечний)."""
    path = path or XREF_FILE
    now = time.time() if now is None else now
    if is_doubles(desc):
        return {"uid": None, "level": NONE, "action": "skipped", "reasons": ["парна гра"]}
    view = build_view(_ledger.read_ledger(path))
    key = (desc["source"], desc["source_id"])
    # 1. ідентифікатор уже відомий
    if key in view["links"]:
        uid = view["links"][key]
        u = view["uids"][uid]
        rel = pair_relation(desc["p1"], desc["p2"], u["desc"]["p1"], u["desc"]["p2"])
        gender_bad = desc.get("gender") and u["desc"].get("gender") and desc["gender"] != u["desc"]["gender"]
        if rel == "different" or gender_bad:
            for c in view["conflicts"]:
                if (c["source"], c["source_id"], c["uid"]) == (key[0], key[1], uid) and c.get("reason") == "id_other_match":
                    return {"uid": None, "level": NONE, "action": "conflict", "reasons": ["id уже прив'язаний до іншого матчу (конфлікт записано)"]}
            _append(path, "conflict", {"source": key[0], "source_id": key[1], "uid": uid, "reason": "id_other_match", "desc": desc}, now)
            return {"uid": None, "level": NONE, "action": "conflict", "reasons": ["id уже прив'язаний до іншого матчу"]}
        lvl = u["links"][key]["level"]
        old, new = u["desc"].get("start_ts"), desc.get("start_ts")
        if new is not None and old is not None and abs(new - old) > START_TOL_S and rel == "equal":
            _append(path, "moved", {"uid": uid, "source": key[0], "source_id": key[1], "old_start": old, "new_start": new}, now)
            return {"uid": uid, "level": lvl, "action": "moved", "reasons": ["той самий id, інший час старту"]}
        return {"uid": uid, "level": lvl, "action": "known", "reasons": []}
    # 2. кандидати серед відомих матчів
    exact, fuzzy = [], []
    for uid, u in view["uids"].items():
        lvl, why = evaluate(desc, u["desc"])
        if any(k[0] == desc["source"] for k in u["links"]):                   # джерело вже дало інший id для цього матчу: не зливати автоматично
            if lvl == EXACT:
                lvl, why = FUZZY, ["джерело вже має інший id для цього матчу"]
        if lvl == EXACT:
            exact.append((uid, why))
        elif lvl == FUZZY:
            fuzzy.append((uid, why))
    if len(exact) == 1 and not fuzzy:
        uid, why = exact[0]
        _append(path, "link", {"uid": uid, "source": key[0], "source_id": key[1], "level": EXACT, "evidence": why, "desc": desc}, now)
        return {"uid": uid, "level": EXACT, "action": "linked", "reasons": why}
    if exact or fuzzy:
        cands = [{"uid": u, "level": EXACT, "reasons": w} for u, w in exact] + [{"uid": u, "level": FUZZY, "reasons": w} for u, w in fuzzy]
        if _same_review_open(view, desc) is None:
            rid = "r_" + hashlib.sha1((key[0] + "|" + key[1]).encode("utf-8")).hexdigest()[:10]
            if rid not in view["reviews"]:
                _append(path, "review", {"rid": rid, "desc": desc, "candidates": cands, "reason": "кілька кандидатів" if len(exact) > 1 or (exact and fuzzy) else "недостатньо свідчень"}, now)
        return {"uid": None, "level": FUZZY, "action": "review", "reasons": ["неоднозначно: потрібна ручна перевірка"]}
    # 3. нового матчу ще не було: створюється match_uid (походження)
    uid = _uid_for(*key)
    while uid in view["uids"]:                                                 # колізія хеша: наступний варіант (практично не буває)
        uid = _uid_for(uid, key[1])
    _append(path, "uid", {"uid": uid, "desc": desc}, now)
    _append(path, "link", {"uid": uid, "source": key[0], "source_id": key[1], "level": EXACT, "evidence": ["походження: перший запис матчу"], "desc": desc}, now)
    return {"uid": uid, "level": EXACT, "action": "created", "reasons": ["новий match_uid"]}


def resolve(rid, action, uid=None, path=None, note=None, now=None):
    """Ручне рішення щодо запису review. action: 'confirm' (прив'язати до uid, рівень verified) або 'reject' (це окремий матч: новий uid)."""
    path = path or XREF_FILE
    now = time.time() if now is None else now
    view = build_view(_ledger.read_ledger(path))
    rv = view["reviews"].get(rid)
    if rv is None or rv["status"] != "open":
        raise ValueError(f"перегляд {rid} не знайдено або вже закрито")
    desc = rv["desc"]
    key = (desc["source"], desc["source_id"])
    if action == "confirm":
        if uid not in view["uids"]:
            raise ValueError("невідомий match_uid")
        if key in view["links"] and view["links"][key] != uid:
            raise ValueError("цей id уже прив'язаний до іншого матчу")
        _append(path, "link", {"uid": uid, "source": key[0], "source_id": key[1], "level": VERIFIED, "evidence": ["підтверджено вручну"] + ([note] if note else []), "desc": desc}, now)
        _append(path, "resolve", {"rid": rid, "action": "confirm", "uid": uid, "note": note}, now)
        return uid
    if action == "reject":
        new = _uid_for(*key)
        while new in view["uids"]:
            new = _uid_for(new, key[1])
        _append(path, "uid", {"uid": new, "desc": desc}, now)
        _append(path, "link", {"uid": new, "source": key[0], "source_id": key[1], "level": EXACT, "evidence": ["окремий матч (відхилено збіг вручну)"], "desc": desc}, now)
        _append(path, "resolve", {"rid": rid, "action": "reject", "uid": new, "note": note}, now)
        return new
    raise ValueError("action: confirm або reject")


def link_external(uid, source, source_id, level, evidence, path=None, now=None):
    """Додає ще один зовнішній id до вже відомого матчу (наприклад Flashscore із метаданих Apify). Ідемпотентно.
    -> 'linked' | 'known' | 'conflict'. Чужий id (прив'язаний до іншого матчу) не переприв'язується: пишеться conflict."""
    path = path or XREF_FILE
    now = time.time() if now is None else now
    if level not in LEVELS:
        raise ValueError("level")
    view = build_view(_ledger.read_ledger(path))
    key = (str(source), str(source_id))
    if uid not in view["uids"]:
        raise ValueError("невідомий match_uid")
    cur = view["links"].get(key)
    if cur == uid:
        return "known"
    if cur is not None:
        _append(path, "conflict", {"source": key[0], "source_id": key[1], "uid": cur, "reason": "id_other_match", "desc": {"claimed_uid": uid}}, now)
        return "conflict"
    _append(path, "link", {"uid": uid, "source": key[0], "source_id": key[1], "level": level, "evidence": list(evidence or [])}, now)
    return "linked"


# ---------- споживачі ----------
def lookup(source, source_id, path=None, view=None):
    """-> (match_uid, level) або (None, 'none')."""
    v = view or load(path)
    uid = v["links"].get((str(source), str(source_id)))
    if uid is None:
        return None, NONE
    return uid, v["uids"][uid]["links"][(str(source), str(source_id))]["level"]


def uid_for_decision(source, source_id, path=None, view=None):
    """match_uid лише для рівня exact/verified; інакше None (fuzzy і none для рішень не існують)."""
    uid, lvl = lookup(source, source_id, path, view)
    return uid if decision_grade(lvl) else None


def external_ids(uid, path=None, view=None):
    v = view or load(path)
    u = v["uids"].get(uid)
    return {} if u is None else {k: dict(val) for k, val in u["links"].items()}


def decision_obs(observations, source="oddspapi", path=None, view=None):
    """Залишає лише спостереження книги кефів, чий fixture_id прив'язаний до match_uid рівня exact/verified.
    -> (прийняті, відхилені: {'no_fixture_id': n, 'not_linked': n, 'not_decision_grade': n}). Нічого не змінює; у виробничий потік не підключено."""
    v = view or load(path)
    keep, rej = [], {"no_fixture_id": 0, "not_linked": 0, "not_decision_grade": 0}
    for o in observations:
        fid = o.get("fixture_id")
        if not fid:
            rej["no_fixture_id"] += 1
            continue
        uid, lvl = lookup(source, fid, view=v)
        if uid is None:
            rej["not_linked"] += 1
        elif not decision_grade(lvl):
            rej["not_decision_grade"] += 1
        else:
            keep.append(o)
    return keep, rej


def summary(path=None, view=None):
    v = view or load(path)
    lv = {}
    for u in v["uids"].values():
        for l in u["links"].values():
            lv[l["level"]] = lv.get(l["level"], 0) + 1
    moved = sum(1 for u in v["uids"].values() for h in u["history"] if h["kind"] == "moved")
    return {"matches": len(v["uids"]), "links": sum(len(u["links"]) for u in v["uids"].values()), "by_level": lv,
            "open_reviews": sum(1 for r in v["reviews"].values() if r["status"] == "open"), "conflicts": len(v["conflicts"]), "moved": moved}

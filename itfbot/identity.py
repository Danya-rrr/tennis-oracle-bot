"""Розв'язання ідентичностей гравчинь (Player Identity Resolution).

ЩО ВІДБУВАЄТЬСЯ В МОДЕЛІ. Усі розрахунки (Elo, PSR, профілі) ключуються ІМЕНЕМ з бази, а не ID. Тому:
  - різні ID з однаковим іменем модель уже зливає в один профіль (це правильно для подвійної реєстрації й неправильно для тезок);
  - те саме ім'я в різних написаннях (діакритика, порядок слів, друкарські помилки) модель вважає різними гравчинями.
Отже виправлення двох видів: (1) злити написання однієї гравчині; (2) роз'єднати тезок, яких модель помилково злила.

ПРИНЦИПИ. База CSV не змінюється ніколи: розв'язання застосовується при читанні (`load_matches`). Рішення живуть в окремому журналі
`identity_log.jsonl` (хеш-ланцюг, лише дописування): merge / split / reject / undo. Реєстр (canonical_player_id, aliases) виводиться з нього.
Збіг лише за ім'ям ніколи не зливається автоматично: бал складається з кількох незалежних ознак (країна, вік, часова узгодженість,
перетин турнірів, рука), а жорсткі суперечності (обидва ID в одному турнірі, вони грали між собою, суттєва різниця років народження) забороняють злиття.
"""
import csv, datetime, glob, json, os, statistics
from collections import Counter, defaultdict

from . import ledger as _ledger
from .config import DATA_DIR, HERE
from .util import norm_name

IDENTITY_LOG = os.path.join(HERE, "identity_log.jsonl")
CAND_FILE = os.path.join(HERE, "identity_candidates.json")

HIGH, MANUAL, DIFFERENT = "high", "manual", "different"
BASE = {"exact": 40, "fold": 45, "perm": 25, "edit1": 20, "subset": 10}        # лише ім'я: сам по собі недостатній
REL_TXT = {"exact": "те саме написання", "fold": "однакове без діакритики/регістру/розділових знаків", "perm": "перестановка слів імені",
           "edit1": "відрізняється однією літерою", "subset": "одне ім'я є частиною іншого"}
IOC_SAME = {"PRY": "PAR", "DEU": "GER", "NLD": "NED", "CHE": "SUI", "ZAF": "RSA", "HRV": "CRO", "DNK": "DEN", "LKA": "SRI", "BGD": "BAN", "PRT": "POR",
            "GRC": "GRE", "CHL": "CHI", "URY": "URU", "SVN": "SLO", "BGR": "BUL", "IDN": "INA", "PHL": "PHI", "TWN": "TPE", "MYS": "MAS", "NGA": "NGR",
            "ZIM": "ZIM", "LVA": "LAT", "ARE": "UAE", "VNM": "VIE", "KOR": "KOR"}
HIGH_AT, MANUAL_AT = 75, 40


def _ioc(x):
    x = (x or "").strip().upper()
    return IOC_SAME.get(x, x)


def _date(d):
    return datetime.date(d // 10000, d // 100 % 100, d % 100)


# ---------- 1. збір фактів по ID ----------
def collect_entities(data_dir=None):
    """-> (ents, played, no_id_rows). ents[id] = факти про ID; played = {frozenset(id1,id2)} (грали між собою)."""
    data_dir = data_dir or DATA_DIR
    ents = {}
    played = set()
    no_id = 0
    for path in sorted(glob.glob(os.path.join(data_dir, "*.csv"))):
        with open(path, newline="", encoding="utf-8", errors="replace") as f:
            for r in csv.DictReader(f):
                try:
                    d = int(r["tourney_date"])
                    datetime.date(d // 10000, d // 100 % 100, d % 100)
                except (KeyError, ValueError, TypeError):
                    continue
                ids = []
                for s in ("winner", "loser"):
                    pid, nm = (r.get(s + "_id") or "").strip(), (r.get(s + "_name") or "").strip()
                    if not nm:
                        continue
                    if not pid or pid == "0":
                        no_id += 1
                        continue
                    ids.append(pid)
                    e = ents.get(pid)
                    if e is None:
                        e = ents[pid] = {"id": pid, "name": nm, "names": Counter(), "ioc": Counter(), "hand": Counter(), "n": 0, "first": d, "last": d,
                                         "weeks": defaultdict(set), "tids": set(), "births": []}
                    e["names"][nm] += 1
                    e["ioc"][_ioc(r.get(s + "_ioc"))] += 1
                    e["hand"][(r.get(s + "_hand") or "").strip().upper()] += 1
                    e["n"] += 1
                    e["first"], e["last"] = min(e["first"], d), max(e["last"], d)
                    e["weeks"][d].add(r.get("tourney_id"))
                    e["tids"].add(r.get("tourney_id"))
                    try:
                        a = float(r.get(s + "_age"))
                        e["births"].append(_date(d).year + _date(d).timetuple().tm_yday / 365.25 - a)
                    except (TypeError, ValueError):
                        pass
                if len(ids) == 2:
                    played.add(frozenset(ids))
    for e in ents.values():
        e["name"] = e["names"].most_common(1)[0][0]
        e["country"] = next((c for c, _ in e["ioc"].most_common() if c), "")
        h = [k for k, _ in e["hand"].most_common() if k in ("R", "L")]
        e["hand_top"] = h[0] if h else ""
        e["birth"] = statistics.median(e["births"]) if len(e["births"]) >= 2 else None
    return ents, played, no_id


# ---------- 2. кандидати ----------
def _tokens(name):
    return norm_name(name).split()


def _lev1(a, b):
    """True, якщо відстань Левенштейна ≤ 1 (і рядки різні)."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) > len(b):
        a, b = b, a
    i = 0
    while i < len(a) and a[i] == b[i]:
        i += 1
    if len(a) == len(b):
        return a[i + 1:] == b[i + 1:]
    return a[i:] == b[i + 1:]


def relation(na, nb):
    if na == nb:
        return "exact"
    fa, fb = norm_name(na), norm_name(nb)
    if fa == fb:
        return "fold"
    ta, tb = fa.split(), fb.split()
    if sorted(ta) == sorted(tb):
        return "perm"
    if len(fa) >= 10 and len(ta) >= 2 and _lev1(fa, fb):
        return "edit1"
    sa, sb = set(ta), set(tb)
    if (len(sa) >= 2 and sa < sb) or (len(sb) >= 2 and sb < sa):
        return "subset"
    return None


def evaluate_pair(A, B, rel, played):
    """-> dict(score, verdict, reasons, hard). Кожна ознака вносить бали й пояснення; жорсткі суперечності забороняють злиття."""
    score, reasons, hard = BASE[rel], [f"ім'я: {REL_TXT[rel]} (+{BASE[rel]})"], []
    soft_conflict = False
    ca, cb = A["country"], B["country"]
    if ca and cb:
        if ca == cb:
            score += 25
            reasons.append(f"та сама країна {ca} (+25)")
        else:
            score -= 35
            soft_conflict = True
            reasons.append(f"різні країни {ca}/{cb} (−35; можлива зміна громадянства або тезка)")
    else:
        reasons.append("країна відома не в обох (0)")
    co = (A["tids"] & B["tids"]) - {None, ""}
    if co:
        hard.append(f"обидва ID беруть участь в одних і тих самих турнірах ({len(co)})")
        score -= 60
    if frozenset((A["id"], B["id"])) in played:
        hard.append("ці два ID грали між собою")
        score -= 100
    ow = [w for w in A["weeks"] if w in B["weeks"] and not (A["weeks"][w] & B["weeks"][w])]
    if len(ow) >= 3:
        hard.append(f"в {len(ow)} тижнях обидва ID грають у різних турнірах одночасно")
        score -= 40
    elif ow:
        score -= 25
        soft_conflict = True
        reasons.append(f"збіг тижнів у різних турнірах: {len(ow)} (−25)")
    else:
        score += 10
        reasons.append("періоди активності не перетинаються в тижнях (+10)")
    if A["birth"] is not None and B["birth"] is not None:
        d = abs(A["birth"] - B["birth"])
        if d <= 1.5:
            score += 15
            reasons.append(f"вік узгоджений: різниця років народження {d:.1f} (+15)")
        elif d > 3:
            hard.append(f"різниця років народження {d:.1f}")
            score -= 50
        else:
            score -= 10
            reasons.append(f"вік сумнівний: різниця {d:.1f} (−10)")
    else:
        reasons.append("вік відомий не в обох (0)")
    if A["hand_top"] and B["hand_top"]:
        if A["hand_top"] == B["hand_top"]:
            score += 3
            reasons.append("та сама рука (+3)")
        else:
            score -= 15
            soft_conflict = True
            reasons.append("різна рука (−15)")
    first, second = (A, B) if A["first"] <= B["first"] else (B, A)
    gap = (_date(second["first"]) - _date(first["last"])).days
    if gap >= 0 and gap <= 540:
        score += 10
        reasons.append(f"послідовність: другий ID починається через {gap} дн. після першого (+10)")
    elif gap < 0 and not ow and not co:
        score += 5
        reasons.append("ID чергуються без перетину тижнів (+5)")
    if hard:
        verdict = DIFFERENT
    elif score >= HIGH_AT and not soft_conflict:
        verdict = HIGH
    elif score >= MANUAL_AT or rel in ("exact", "fold"):
        verdict = MANUAL
    else:
        verdict = DIFFERENT
    if verdict == HIGH and rel not in ("exact", "fold"):
        verdict = MANUAL                      # перестановка, друкарська помилка, «частина імені»: тезки й родички можливі, автоматично не зливаємо
        reasons.append("варіант написання (не те саме ім'я): автоматичне злиття заборонено, потрібне підтвердження")
    return {"score": score, "verdict": verdict, "reasons": reasons, "hard": hard}


def find_candidates(ents, played, max_bucket=60):
    """Усі пари ID зі схожими іменами. -> список кандидатів, відсортований за балом."""
    bucket = defaultdict(set)
    for pid, e in ents.items():
        for t in set(_tokens(e["name"])):
            if len(t) >= 4:
                bucket[t].add(pid)
    seen, out = set(), []
    by_name = defaultdict(list)
    for pid, e in ents.items():
        by_name[e["name"]].append(pid)
    pairs = set()
    for ids in by_name.values():
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                pairs.add(tuple(sorted((ids[i], ids[j]))))
    exact_keys = defaultdict(set)                    # перестановки й написання без діакритики шукаємо без обмеження розміру групи (короткі імена: Li Na / Na Li)
    for pid, e in ents.items():
        exact_keys[" ".join(sorted(_tokens(e["name"])))].add(pid)
    for ids in exact_keys.values():
        ids = sorted(ids)
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                pairs.add((ids[i], ids[j]))
    for t, ids in bucket.items():
        if 2 <= len(ids) <= max_bucket:
            ids = sorted(ids)
            for i in range(len(ids)):
                for j in range(i + 1, len(ids)):
                    pairs.add((ids[i], ids[j]))
    for a, b in pairs:
        A, B = ents[a], ents[b]
        rel = relation(A["name"], B["name"])
        if not rel:
            continue
        ev = evaluate_pair(A, B, rel, played)
        out.append({"a": a, "b": b, "name_a": A["name"], "name_b": B["name"], "n_a": A["n"], "n_b": B["n"], "country_a": A["country"], "country_b": B["country"],
                    "first_a": A["first"], "last_a": A["last"], "first_b": B["first"], "last_b": B["last"], "relation": rel, **ev})
    out.sort(key=lambda c: (-c["score"], c["a"], c["b"]))
    return out


# ---------- 3. журнал рішень і реєстр ----------
def _read(path=None):
    return _ledger.read_ledger(path or IDENTITY_LOG)


def log_event(etype, data, path=None):
    from . import expguard
    expguard.guard_write(expguard.IDENTITY_ACTIONS, path or IDENTITY_LOG)      # канонічний шлях: --log з іншим написанням того самого файлу теж захищено
    return _ledger.append_record(path or IDENTITY_LOG, etype, data)


def replay(recs):
    """-> стан: clusters {id: root}, display {root: ім'я}, merges, splits {id: нове ім'я}, rejects, active (не скасовані події)."""
    undone = {r["data"]["ref"] for r in recs if r["type"] == "undo"}
    active = [r for r in recs if r["type"] in ("merge", "split", "reject") and r["seq"] not in undone]
    parent, names, count = {}, defaultdict(Counter), {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    splits, rejects, merges = {}, [], []
    for r in active:
        d = r["data"]
        if r["type"] == "merge":
            ra, rb = find(d["a"]), find(d["b"])
            if ra != rb:
                parent[rb] = ra
            for k, nm, n in (("a", d["name_a"], d["n_a"]), ("b", d["name_b"], d["n_b"])):
                names[d[k]][nm] = n
                count[d[k]] = n
            merges.append(r)
        elif r["type"] == "split":
            splits[d["id"]] = d["new_name"]
        else:
            rejects.append((d["a"], d["b"]))
    clusters, members = {}, defaultdict(list)
    for x in list(parent):
        members[find(x)].append(x)
    display = {}
    for root, ms in members.items():
        agg = Counter()
        for m in ms:
            for nm, n in names[m].items():
                agg[nm] += n
        display[root] = sorted(agg.items(), key=lambda kv: (-kv[1], -sum(ord(ch) > 127 for ch in kv[0]), -len(kv[0]), kv[0]))[0][0]
        for m in ms:
            clusters[m] = root
    return {"clusters": clusters, "members": dict(members), "display": display, "splits": splits, "rejects": rejects, "merges": merges,
            "active": active, "names": {k: dict(v) for k, v in names.items()}}


def canonical_id(state, pid):
    """canonical_player_id: 'P' + найменший числовий ID кластера (для одиночних ID: 'P' + сам ID)."""
    root = state["clusters"].get(pid)
    if root is None:
        return "P" + str(pid)
    ms = state["members"][root]
    return "P" + str(min(ms, key=lambda x: (int(x) if x.isdigit() else 10 ** 12, x)))


class Resolver:
    """Застосовується при читанні бази: (ім'я, id) -> канонічне ім'я. Без запису в CSV."""

    def __init__(self, state):
        self.by_id = {}
        for pid, root in state["clusters"].items():
            self.by_id[pid] = state["display"][root]
        for pid, nm in state["splits"].items():
            self.by_id[pid] = nm
        alias = defaultdict(set)
        for pid, nms in state["names"].items():
            for nm in nms:
                alias[nm].add(self.by_id.get(pid, nm))
        self.by_name = {nm: next(iter(c)) for nm, c in alias.items() if len(c) == 1 and nm not in self.by_id.values()}
        self.by_fold = {}
        for pid, disp in self.by_id.items():
            self.by_fold.setdefault(norm_name(disp), set()).add(disp)
        for nm, disp in self.by_name.items():
            self.by_fold.setdefault(norm_name(nm), set()).add(disp)
        self.empty = not (self.by_id or self.by_name)

    def __call__(self, name, pid=None):
        if pid and pid in self.by_id:
            return self.by_id[pid]
        if pid:
            return name
        return self.by_name.get(name, name)

    def lookup(self, query):
        """Будь-яке відоме написання (без діакритики/регістру) -> канонічне ім'я або None, якщо немає чи неоднозначно."""
        c = self.by_fold.get(norm_name(query))
        return next(iter(c)) if c and len(c) == 1 else None


_CACHE = {}


def get_resolver(path=None):
    """Resolver із журналу або None (нема журналу / порожній / пошкоджений: тоді поведінка як до появи реєстру)."""
    path = path or IDENTITY_LOG
    if not os.path.exists(path):
        return None
    try:
        st = os.stat(path)
        key = (path, st.st_mtime_ns, st.st_size)
        if _CACHE.get("key") == key:
            return _CACHE["res"]
        recs = _ledger.read_ledger(path)
        ok, msg = _ledger.verify_ledger(recs)
    except (OSError, ValueError):
        return None
    if not ok:
        import sys
        print(f"УВАГА: журнал ідентичностей пошкоджено ({msg}); реєстр ігнорується", file=sys.stderr)
        return None
    res = Resolver(replay(recs))
    res = None if res.empty else res
    _CACHE.clear()
    _CACHE.update({"key": key, "res": res})
    return res


def canonical_for(query):
    """Для введення вручну: будь-яке написання -> канонічне ім'я з реєстру (або None)."""
    r = get_resolver()
    return r.lookup(query) if r else None


# ---------- 4. перевірка конфліктів ----------
def check_conflicts(state, ents, played):
    """-> список конфліктів (текст). Порожній = реєстр узгоджений."""
    out = []
    for root, ms in state["members"].items():
        for i in range(len(ms)):
            for j in range(i + 1, len(ms)):
                a, b = ms[i], ms[j]
                A, B = ents.get(a), ents.get(b)
                if not A or not B:
                    continue
                if (A["tids"] & B["tids"]) - {None, ""}:
                    out.append(f"кластер {canonical_id(state, a)}: ID {a} і {b} грають в одних турнірах")
                if frozenset((a, b)) in played:
                    out.append(f"кластер {canonical_id(state, a)}: ID {a} і {b} грали між собою")
                if A["country"] and B["country"] and A["country"] != B["country"]:
                    out.append(f"кластер {canonical_id(state, a)}: різні країни {A['country']}/{B['country']} (ID {a}, {b}); потрібне ручне підтвердження")
        for a, b in state["rejects"]:
            if state["clusters"].get(a) == root and state["clusters"].get(b) == root:
                out.append(f"кластер {canonical_id(state, a)} містить пару {a}/{b}, відхилену вручну")
    disp = defaultdict(set)
    for pid, e in ents.items():
        disp[state_name(state, pid, e["name"])].add(state["clusters"].get(pid, "solo:" + pid))
    for nm, roots in disp.items():
        if len(roots) > 1:
            out.append(f"ім'я «{nm}» належить {len(roots)} різним кластерам, а модель ключується ім'ям: потрібен merge або split")
    return out


def state_name(state, pid, raw):
    if pid in state["splits"]:
        return state["splits"][pid]
    root = state["clusters"].get(pid)
    return state["display"][root] if root is not None else raw


# ---------- 5. застосування рішень ----------
def decision_for(c):
    """Політика авто-застосування: тільки HIGH -> merge; жорстка суперечність при тому самому написанні -> split. Решта чекає на людину."""
    if c["verdict"] == HIGH:
        return "merge"
    if c["verdict"] == DIFFERENT and c["hard"] and c["relation"] == "exact":
        return "split"
    return None


def _merge_data(c, source, note=""):
    return {"a": c["a"], "b": c["b"], "name_a": c["name_a"], "name_b": c["name_b"], "n_a": c["n_a"], "n_b": c["n_b"], "score": c["score"],
            "reasons": c["reasons"], "source": source, "note": note}


def _split_data(c, source):
    keep, drop = (c["a"], c["b"]) if c["n_a"] >= c["n_b"] else (c["b"], c["a"])
    nm = c["name_a"] if drop == c["b"] else c["name_b"]
    return {"id": drop, "keep": keep, "name": nm, "new_name": f"{nm} [{drop}]", "score": c["score"], "reasons": c["reasons"] + c["hard"], "source": source}


def apply_auto(cands, path=None):
    """Записує рішення за політикою. Ідемпотентно (вже прийняті пропускаються). -> (merges, splits, пропущено)."""
    path = path or IDENTITY_LOG
    st = replay(_read(path))
    done_pairs = {frozenset((r["data"]["a"], r["data"]["b"])) for r in st["merges"]}
    done_pairs |= {frozenset(p) for p in st["rejects"]}
    n_m = n_s = skipped = 0
    for c in cands:
        act = decision_for(c)
        if act is None:
            continue
        pair = frozenset((c["a"], c["b"]))
        if pair in done_pairs:
            skipped += 1
            continue
        if act == "merge":
            log_event("merge", _merge_data(c, "auto"), path)
            n_m += 1
        else:
            d = _split_data(c, "auto")
            if d["id"] in st["splits"]:
                skipped += 1
                continue
            log_event("split", d, path)
            n_s += 1
        done_pairs.add(pair)
    return n_m, n_s, skipped


def confirm(c, path=None, force=False):
    """Ручне підтвердження кандидата. Жорсткі суперечності блокують злиття (навіть вручну), якщо не force."""
    if c["hard"] and not force:
        raise ValueError("жорстка суперечність: " + "; ".join(c["hard"]))
    return log_event("merge", _merge_data(c, "manual", "підтверджено вручну"), path)


def reject(c, path=None):
    return log_event("reject", {"a": c["a"], "b": c["b"], "name_a": c["name_a"], "name_b": c["name_b"], "source": "manual"}, path)


def undo(seq, path=None):
    recs = _read(path)
    tgt = next((r for r in recs if r["seq"] == seq), None)
    if tgt is None or tgt["type"] not in ("merge", "split", "reject"):
        raise ValueError(f"запис #{seq} не є рішенням (merge/split/reject)")
    if any(r["type"] == "undo" and r["data"]["ref"] == seq for r in recs):
        raise ValueError(f"рішення #{seq} уже скасовано")
    return log_event("undo", {"ref": seq, "of": tgt["type"]}, path)


# ---------- 6. порівняння до/після ----------
def profile_stats(matches):
    """За списком матчів ITF/WTA жінок: унікальні гравчині, розподіл за кількістю матчів."""
    cnt = Counter()
    for m in matches:
        if m["tour"] == "W":
            cnt[m["w"]] += 1
            cnt[m["l"]] += 1
    b = {"0-2": 0, "3-29": 0, "30+": 0}
    for n in cnt.values():
        b["0-2" if n <= 2 else "3-29" if n < 30 else "30+"] += 1
    return {"players": len(cnt), "buckets": b, "counts": cnt}


def compare(before, after):
    """before/after — profile_stats. -> словник змін."""
    cb, ca = before["counts"], after["counts"]
    changed = [(n, cb.get(n, 0), ca.get(n, 0)) for n in set(cb) | set(ca) if cb.get(n, 0) != ca.get(n, 0)]
    gained = sorted([x for x in changed if x[2] > x[1]], key=lambda x: x[1] - x[2])[:10]
    lost = sorted([x for x in changed if x[2] < x[1]], key=lambda x: x[2] - x[1])[:10]
    return {"players_before": before["players"], "players_after": after["players"], "merged_away": before["players"] - after["players"],
            "profiles_changed": len(changed), "buckets_before": before["buckets"], "buckets_after": after["buckets"], "top_gained": gained, "top_lost": lost}


def candidate_summary(cands):
    c = Counter((x["verdict"], x["relation"]) for x in cands)
    return {f"{v}/{r}": n for (v, r), n in sorted(c.items())}


def render_candidates(cands, limit=12):
    L = []
    for v, title in ((HIGH, "ВИСОКА ВПЕВНЕНІСТЬ (застосовується автоматично)"), (MANUAL, "ПОТРЕБУЮТЬ РУЧНОЇ ПЕРЕВІРКИ"), (DIFFERENT, "ЙМОВІРНО РІЗНІ ГРАВЧИНІ")):
        sub = [c for c in cands if c["verdict"] == v]
        L.append(f"== {title}: {len(sub)}")
        for c in sub[:limit]:
            L.append(f"   [{c['score']:>4}] {c['a']}~{c['b']} «{c['name_a']}» ({c['country_a']}, {c['n_a']} матчів, {c['first_a']}–{c['last_a']}) ↔ «{c['name_b']}» "
                     f"({c['country_b']}, {c['n_b']}, {c['first_b']}–{c['last_b']}) | {REL_TXT[c['relation']]}")
            L.append("          " + "; ".join(c["reasons"] + [("ЖОРСТКО: " + h) for h in c["hard"]]))
        if len(sub) > limit:
            L.append(f"   … ще {len(sub) - limit}")
    return "\n".join(L)

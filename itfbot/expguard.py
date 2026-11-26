"""Захист входів і стану експерименту контуру A (план §3.10; ревізія 5: H1, H2, M5, M6, M7, M8, M10).

ДЖЕРЕЛО ІСТИНИ — журнал `b5a_log.jsonl` (ланцюг SHA-256, лише дописування; ledger.py). Два інші маркери лише
підтверджують його і не можуть «вимкнути» захист:
  • `tracka_experiment.json` — кеш стану (exp_id, номер і хеш останнього запису журналу, на який він посилається);
  • `data/.tracka_guard`     — маркер у теці даних (не *.csv, тож load_matches і маніфести його не бачать).
Стан рахується з УСІХ трьох і з локальних якорів (anchors.jsonl):
  INACTIVE     — немає жодної ознаки експерименту (поведінка всіх команд як до контуру A);
  ACTIVE       — журнал каже «активний», кеш і маркер з ним узгоджені;
  LOCKED       — активний, але є невизнана зміна входів (H2) або незавершена операція за дозволом: усі qa-* і захищені
                 записи стоять до `qa-ack` власника (з межею сегмента);
  INCONSISTENT — будь-яка суперечність: журнал пошкоджено/обрізано/обірвано, кеш або маркер відсутні чи чужі при активному
                 журналі, маркер або кеш є, а журнал «не знає» про експеримент, якір показує більше записів, ніж у журналі.
                 Безпечна відмова: захищені записи й qa-* заборонені до `qa-recover`.
Відсутність або пошкодження кешу ніколи не означає «експерименту немає» (H1).

Захищені входи (канонічні шляхи, M5): data/*.csv, identity_log.jsonl, aliases.csv. Захист стоїть у функціях-записувачах
(data.download, dataaudit.rollback/apply_import, identity.log_event, players.append_alias, імпорти apify/flashscore),
а не в CLI. Одноразовий дозвіл витрачається під єдиним міжпроцесним блокуванням `tracka.lock` (M6).
Вивід команд (--out, --json, identity-export) у будь-який захищений файл або файл стану заборонено завжди.
"""
import contextlib, datetime, json, os, re, sys, time, uuid

from . import anchor as _anchor
from . import config as _config
from . import k4 as _k4
from . import ledger as _ledger
from . import provenance as _prov
from .config import ALIASES_FILE, DATA_DIR, DQ_FILE, HERE, MODEL_FILE
from .util import atomic_write, file_lock

JOURNAL = os.path.join(HERE, "b5a_log.jsonl")
STATE_FILE = os.path.join(HERE, "tracka_experiment.json")
IMPORTS_LOG = os.path.join(HERE, "imports_log.jsonl")
REGISTRY_LOG = os.path.join(HERE, "model_registry.jsonl")
FREEZE_FILE = os.path.join(HERE, "model_freeze.json")
LOCK_FILE = os.path.join(HERE, "tracka.lock")
MODELS_DIR = os.path.join(HERE, "models")
SENTINEL = ".tracka_guard"
LOCK_TIMEOUT_S = 600.0
FRESH_MAX_DAYS = 8                   # H2: остання допустима версія даних/моделі не старша за 8 діб, інакше qa-collect відмовляє
GRACE_DAYS = 14                      # M8: строк очікування результатів після межі перегляду
PERMIT_ACTIONS = ("download", "data-rollback", "data-import", "identity-apply", "identity-confirm", "identity-reject",
                  "identity-undo", "alias")
IDENTITY_ACTIONS = ("identity-apply", "identity-confirm", "identity-reject", "identity-undo")


class ExperimentGuard(Exception):
    """Відмова захисту експерименту (стан, дозвіл, невизнана зміна входів)."""


# ======================= M5: канонічні шляхи =======================
_ADS = re.compile(r"::\$data$", re.I)


def canon(p):
    """Канонічний шлях: abspath + realpath (символьні посилання, junction, 8.3) + normcase (регістр Windows).
    Windows: «x.csv.» і «x.csv » — той самий файл (ОС відкидає крапки/пробіли в кінці), «x.csv::$DATA» — його основний
    потік, «x.csv:потік» — альтернативний потік того самого файлу; усе зводиться до x.csv."""
    p = os.path.abspath(os.fspath(p))
    if os.name == "nt":
        head, tail = os.path.split(p)
        tail = _ADS.sub("", tail)
        if ":" in tail:
            tail = tail.split(":", 1)[0]
        tail = tail.rstrip(" .")
        p = os.path.join(head, tail)
    return os.path.normcase(os.path.realpath(p))


def same_path(a, b):
    ca, cb = canon(a), canon(b)
    if ca == cb:
        return True
    try:
        return os.path.exists(ca) and os.path.exists(cb) and os.path.samefile(ca, cb)   # жорсткі посилання
    except OSError:
        return False


def _identity_log():
    return _prov.identity_log_path()


def protected_kind(path):
    """-> 'data_csv' | 'identity_log' | 'aliases' | None. Порівняння лише канонічних шляхів (M5)."""
    if same_path(path, _identity_log()):
        return "identity_log"
    if same_path(path, ALIASES_FILE):
        return "aliases"
    c = canon(path)
    d, name = os.path.split(c)
    if name.lower().endswith(".csv") and same_path(d, DATA_DIR):
        return "data_csv"
    return None


def _state_files():
    return [JOURNAL, STATE_FILE, IMPORTS_LOG, REGISTRY_LOG, FREEZE_FILE, MODEL_FILE, DQ_FILE, _anchor.ANCHOR_FILE,
            _anchor.P_COMPETITION, _anchor.P_ODDS_BOOK, _anchor.P_PROVENANCE, _identity_log(), ALIASES_FILE,
            os.path.join(_config.HERE, "b5_log.jsonl")]


def check_out_path(path, what="--out"):
    """Вихідний файл команди (звіт, JSON, експорт) не може бути захищеним входом чи файлом стану. Діє завжди,
    незалежно від експерименту: звіт поверх data/*.csv або журналу — завжди помилка."""
    if path is None:
        return
    kind = protected_kind(path)
    if kind is None:
        for sf in _state_files():
            if same_path(path, sf):
                kind = "state"
                break
    if kind is None:
        c = canon(path)
        if c == canon(MODELS_DIR) or c.startswith(canon(MODELS_DIR) + os.sep) or os.path.basename(c) == SENTINEL:
            kind = "state"
    if kind is not None:
        raise SystemExit(f"{what}: «{path}» — захищений файл ({kind}). Вивід у нього заборонено; вкажи інший шлях.")


# ======================= блокування (M6) =======================
_HELD = [0]


@contextlib.contextmanager
def locked(timeout=None):
    """Єдине міжпроцесне блокування контуру A (`tracka.lock`), повторно вхідне в межах процесу. Під ним: витрата дозволів,
    захищені записи, імпорти, звірка входів qa-*, (крок 3) model-build і (крок 5) qa-settle. Один замок = немає взаємоблокувань."""
    if _HELD[0]:
        _HELD[0] += 1
        try:
            yield
        finally:
            _HELD[0] -= 1
        return
    with file_lock(LOCK_FILE, LOCK_TIMEOUT_S if timeout is None else timeout):
        _HELD[0] = 1
        try:
            yield
        finally:
            _HELD[0] = 0


# ======================= журнал, кеш, маркер =======================
def _now():
    return time.time()


def _iso(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sentinel_path():
    return os.path.join(DATA_DIR, SENTINEL)


def _read_json(path):
    """-> (obj | None, помилка | None). Відсутній файл = (None, None)."""
    if not os.path.exists(path):
        return None, None
    try:
        with open(path, encoding="utf-8") as f:
            obj = json.load(f)
        if not isinstance(obj, dict):
            return None, f"{os.path.basename(path)}: очікувався JSON-об'єкт"
        return obj, None
    except (OSError, ValueError) as e:
        return None, f"{os.path.basename(path)}: пошкоджено ({e.__class__.__name__})"


def _write_json(path, obj):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with atomic_write(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())


def read_journal(path=None):
    """-> (записи | None, проблема | None). Обірваний хвіст, пошкоджений JSON чи порушений ланцюг — проблема (не порожній журнал)."""
    path = path or JOURNAL
    if not os.path.exists(path):
        return [], None
    try:
        torn = _ledger.torn_tail(path)
        if torn:
            return None, f"b5a_log.jsonl: обірваний останній запис ({len(torn)} байт) — аварійне завершення запису"
        recs = _ledger.read_ledger(path)
    except ValueError as e:
        return None, f"b5a_log.jsonl пошкоджено: {e}"
    ok, msg = _ledger.verify_ledger(recs)
    if not ok:
        return None, "b5a_log.jsonl: " + msg
    return recs, None


def replay(recs):
    """Відтворює стан поточного (останнього) експерименту з журналу."""
    st = {"exp": None, "active": False, "permits": {}, "used": {}, "done": set(), "unresolved": [], "acked_permits": set(),
          "accepted_fp": None, "boundaries": [], "facts": [], "start_seq": None}
    for r in recs:
        t, d = r.get("type"), r.get("data") or {}
        if t == "experiment_start":
            st.update(exp=d, active=True, permits={}, used={}, done=set(), unresolved=[], acked_permits=set(),
                      accepted_fp=d.get("fingerprint"), boundaries=[], facts=[], start_seq=r["seq"])
        elif not st["exp"]:
            continue
        elif t == "experiment_stop":
            st["active"] = False
        elif t == "permit":
            st["permits"][d["permit_id"]] = dict(d, seq=r["seq"])
        elif t == "permit_use":
            st["used"][d["permit_id"]] = r["seq"]
        elif t == "permit_done":
            st["done"].add(d["permit_id"])
            st["accepted_fp"] = d.get("after_fp")
        elif t == "import":
            st["accepted_fp"] = d.get("after_fp")
        elif t == "unauthorized_change":
            st["unresolved"].append(r["seq"])
        elif t == "owner_ack":
            st["unresolved"] = [s for s in st["unresolved"] if s not in d.get("refs", [])]
            st["acked_permits"] |= set(d.get("open_permits", []))
            st["accepted_fp"] = d.get("accepted_fp")
        elif t == "recovery" and d.get("accepted_fp"):
            st["accepted_fp"] = d["accepted_fp"]
        elif t == "boundary":
            st["boundaries"].append(dict(d, seq=r["seq"], ts=r["ts"]))
        elif t == "fact":
            st["facts"].append(d)
    st["open_ops"] = sorted(p for p in st["used"] if p not in st["done"] and p not in st["acked_permits"])
    return st


def _anchor_problems(recs):
    out = []
    local, err = _anchor.read_local()
    if err:
        out.append("anchors.jsonl: " + err)
    skip = sum(int((r.get("data") or {}).get("anchors_superseded") or 0) for r in recs if r.get("type") == "experiment_lost")
    for a in local:
        if a.get("ledger") != "b5a":
            continue
        if skip > 0:                     # якорі втраченого журналу, визнані записом experiment_lost (qa-recover --abandon)
            skip -= 1
            continue
        if a["seq"] > len(recs):
            out.append(f"якір b5a №{a['seq']}, а в журналі {len(recs)} записів: журнал обрізано або втрачено")
        elif recs[a["seq"] - 1]["hash"] != a["hash"]:
            out.append(f"хеш запису b5a №{a['seq']} не збігається з якорем: історію журналу переписано")
    return out


def state():
    """-> {status, reasons, exp_id, replay}. Див. опис модуля. Нічого не пише."""
    recs, jerr = read_journal()
    cache, cerr = _read_json(STATE_FILE)
    sent, serr = _read_json(_sentinel_path())
    reasons = []
    if jerr:
        return {"status": "INCONSISTENT", "reasons": [jerr], "exp_id": (cache or {}).get("exp_id"), "replay": None}
    rp = replay(recs)
    reasons += _anchor_problems(recs)
    if rp["active"]:
        exp_id = rp["exp"]["exp_id"]
        if cerr or cache is None:
            reasons.append(cerr or "tracka_experiment.json відсутній при активному експерименті")
        elif cache.get("exp_id") != exp_id or not cache.get("active"):
            reasons.append("tracka_experiment.json не відповідає журналу (інший експеримент або «неактивний»)")
        else:
            seq = cache.get("journal_seq")
            if not (isinstance(seq, int) and 1 <= seq <= len(recs) and recs[seq - 1]["hash"] == cache.get("journal_hash")):
                reasons.append("tracka_experiment.json посилається на запис, якого немає в журналі")
        if serr or sent is None:
            reasons.append(serr or "маркер data/.tracka_guard відсутній при активному експерименті")
        elif sent.get("exp_id") != exp_id:
            reasons.append("маркер data/.tracka_guard належить іншому експерименту")
        if reasons:
            return {"status": "INCONSISTENT", "reasons": reasons, "exp_id": exp_id, "replay": rp}
        if rp["unresolved"] or rp["open_ops"]:
            why = [f"невизнана зміна входів (записи {rp['unresolved']})"] if rp["unresolved"] else []
            why += [f"незавершена операція за дозволом {p}" for p in rp["open_ops"]]
            return {"status": "LOCKED", "reasons": why, "exp_id": exp_id, "replay": rp}
        return {"status": "ACTIVE", "reasons": [], "exp_id": exp_id, "replay": rp}
    if cerr:
        reasons.append(cerr + " (стан невідомий)")
    elif cache and cache.get("active"):
        reasons.append("tracka_experiment.json каже «активний», а журнал — ні: журнал втрачено, обрізано чи підмінено")
    if serr or sent is not None:
        reasons.append("є маркер data/.tracka_guard, а журнал не підтверджує активний експеримент")
    if reasons:
        return {"status": "INCONSISTENT", "reasons": reasons, "exp_id": (cache or sent or {}).get("exp_id"), "replay": rp}
    return {"status": "INACTIVE", "reasons": [], "exp_id": None, "replay": rp}


def _append(rtype, data):
    """Запис у журнал + оновлення кешу. Лише під locked()."""
    if not _HELD[0]:
        raise RuntimeError("запис у b5a_log.jsonl лише під блокуванням tracka.lock")
    rec = _ledger.append_record(JOURNAL, rtype, data)
    recs, _ = read_journal()
    rp = replay(recs or [])
    if rp["exp"]:
        _write_json(STATE_FILE, {"exp_id": rp["exp"]["exp_id"], "active": rp["active"], "journal_seq": rec["seq"],
                                 "journal_hash": rec["hash"], "updated_at": _iso(_now())})
    return rec


def append_batch(items):
    """Кілька записів журналу (контур A: прогнози, факти) під одним блокуванням і одним оновленням кешу (а не повним
    відтворенням журналу після кожного запису). items: [(тип, дані)]. -> записи. Лише під locked()."""
    if not _HELD[0]:
        raise RuntimeError("запис у b5a_log.jsonl лише під блокуванням tracka.lock")
    out = _ledger.append_records(JOURNAL, items)
    if out:
        recs, _ = read_journal()
        rp = replay(recs or [])
        if rp["exp"]:
            _write_json(STATE_FILE, {"exp_id": rp["exp"]["exp_id"], "active": rp["active"], "journal_seq": out[-1]["seq"],
                                     "journal_hash": out[-1]["hash"], "updated_at": _iso(_now())})
    return out


def _require(statuses, what):
    st = state()
    if st["status"] not in statuses:
        raise ExperimentGuard(f"{what}: стан експерименту {st['status']}" + (": " + "; ".join(st["reasons"]) if st["reasons"] else "")
                              + {"INCONSISTENT": ". Відновлення: qa-recover --reason …", "LOCKED": ". Рішення власника: qa-ack --reason …",
                                 "INACTIVE": ". Експеримент не запущено (qa-start)"}.get(st["status"], ""))
    return st


# ======================= H1 для заморожування моделі =======================
def freeze_state():
    """Стан заморожування робочої моделі (план §3.2; RA4). Джерело істини — події freeze_on / freeze_off у model_registry.jsonl;
    model_freeze.json — кеш, що мусить посилатися на останню freeze_on (seq, hash, SHA обох файлів).
    -> {status: OFF | ON | INCONSISTENT, reasons, freeze}. ON і INCONSISTENT для load_model/build означають «зупинка», а не
    «працюємо як без заморожування»: зникнення model_freeze.json при freeze_on у реєстрі захист не вимикає."""
    reasons = []
    recs, rerr = read_journal(REGISTRY_LOG)
    cache, cerr = _read_json(FREEZE_FILE)
    if rerr:
        return {"status": "INCONSISTENT", "reasons": [rerr.replace("b5a_log.jsonl", "model_registry.jsonl")], "freeze": None}
    local, aerr = _anchor.read_local()
    for a in local:
        if a.get("ledger") == "model_registry" and (a["seq"] > len(recs) or recs[a["seq"] - 1]["hash"] != a["hash"]):
            reasons.append(f"model_registry.jsonl не збігається з якорем №{a['seq']}: журнал обрізано або переписано")
    last = None
    for r in recs:
        if r.get("type") in ("freeze_on", "freeze_off"):
            last = r
    if last is not None and last["type"] == "freeze_on":
        d = last["data"]
        if cerr or cache is None:
            reasons.append(cerr or "model_freeze.json відсутній, а реєстр каже: заморожування ввімкнено")
        elif (cache.get("registry_seq"), cache.get("registry_hash"), cache.get("model_sha256"), cache.get("dq_sha256")) != \
                (last["seq"], last["hash"], d.get("model_sha256"), d.get("dq_sha256")):
            reasons.append("model_freeze.json не відповідає останньому freeze_on реєстру")
        if reasons:
            return {"status": "INCONSISTENT", "reasons": reasons, "freeze": d}
        return {"status": "ON", "reasons": [], "freeze": dict(d, registry_seq=last["seq"], registry_hash=last["hash"])}
    if cerr:
        reasons.append(cerr + " (стан заморожування невідомий)")
    elif cache is not None:
        reasons.append("model_freeze.json є, а реєстр не містить чинного freeze_on")
    return {"status": "INCONSISTENT" if reasons else "OFF", "reasons": reasons, "freeze": None}


# ======================= H2: відбиток входів =======================
def _check_inputs(rp, what):
    """Поточні входи мусять дорівнювати останньому визнаному відбитку журналу. Інакше — запис unauthorized_change і відмова."""
    cur = _prov.inputs_fingerprint()
    diff = _prov.fingerprint_diff(rp["accepted_fp"], cur) if rp["accepted_fp"] else [{"what": "accepted_fp", "change": "missing"}]
    if diff:
        rec = _append("unauthorized_change", {"cmd": what, "diff": diff, "fingerprint": cur, "detected_at": _iso(_now())})
        raise ExperimentGuard(f"{what}: входи змінено поза захищеними функціями ({len(diff)} розбіжн.: "
                              + "; ".join(f"{d['what']}:{d.get('file', '')}:{d['change']}" for d in diff[:5])
                              + f"). Записано №{rec['seq']}; роботу зупинено до qa-ack (межа сегмента).")
    return cur


def verify_inputs(cmd):
    """Для qa-collect / qa-settle / qa-report: стан ACTIVE і входи = визнаний відбиток. -> поточний відбиток."""
    with locked():
        st = _require(("ACTIVE",), cmd)
        return _check_inputs(st["replay"], cmd)


def require_fresh(version_ts, now=None, max_days=FRESH_MAX_DAYS, what="qa-collect"):
    """H2: остання допустима версія (щотижнева модель зі знімком даних) не старша за max_days. Інакше — відмова:
    тижнева збірка не пройшла, і старий стан не може тихо використовуватись далі."""
    if version_ts is None:
        raise ExperimentGuard(f"{what}: немає жодної допустимої версії моделі/даних")
    now = _now() if now is None else now
    age = (now - version_ts) / 86400.0
    if age > max_days:
        raise ExperimentGuard(f"{what}: остання допустима версія від {_iso(version_ts)} ({age:.1f} доби) старша за {max_days} діб: "
                              f"тижнева збірка не пройшла; прогнози не збираються до нової версії")
    return age


# ======================= запис захищених входів =======================
_SCOPE = [None]


def guard_write(actions, path):
    """Викликає КОЖЕН записувач захищеного входу перед зміною. actions — назва дії або кортеж назв.
    Поза експериментом (INACTIVE) — нічого не робить. Під час експерименту — лише в межах дозволу цієї дії (permit_scope)
    або щоденного імпорту нового файлу (import_scope). Решта — ExperimentGuard."""
    kind = protected_kind(path)
    if kind is None:
        return None
    actions = (actions,) if isinstance(actions, str) else tuple(actions)
    sc = _SCOPE[0]
    if sc is not None and sc["action"] in actions:
        if sc["action"] == "import" and os.path.exists(path):
            raise ExperimentGuard(f"імпорт може лише створювати нові файли: {os.path.basename(path)} уже існує")
        return kind
    st = state()
    if st["status"] == "INACTIVE":
        return kind
    raise ExperimentGuard(f"{'/'.join(actions)}: зміна {kind} ({os.path.basename(path)}) під час експерименту ({st['status']}) "
                          f"лише за одноразовим дозволом: qa-permit --action {actions[0]} --reason …, потім команда з --permit ID")


@contextlib.contextmanager
def permit_scope(action, permit_id=None):
    """Обгортка команди, що змінює захищені входи. Під блокуванням: перевірка стану, звірка входів (H2), витрата дозволу
    (запис permit_use ПЕРЕД дією — другий процес з тим самим дозволом отримає відмову), дія, запис permit_done з відбитком
    після, класифікацією і межею сегмента. Збій посередині = відкритий permit_use = LOCKED до qa-ack."""
    if action not in PERMIT_ACTIONS:
        raise ValueError(action)
    with locked():
        st = state()
        if st["status"] == "INACTIVE":
            _SCOPE[0] = {"action": action, "permit_id": None}
            try:
                yield None
            finally:
                _SCOPE[0] = None
            return
        if st["status"] != "ACTIVE":
            _require(("ACTIVE",), action)
        if not permit_id:
            raise ExperimentGuard(f"{action} під час експерименту лише за дозволом: qa-permit --action {action} --reason …, потім --permit ID")
        rp = st["replay"]
        p = rp["permits"].get(permit_id)
        if p is None:
            raise ExperimentGuard(f"дозволу {permit_id} немає в журналі поточного експерименту")
        if p["action"] != action:
            raise ExperimentGuard(f"дозвіл {permit_id} видано на {p['action']}, а не на {action}")
        if permit_id in rp["used"]:
            raise ExperimentGuard(f"дозвіл {permit_id} уже використано (запис №{rp['used'][permit_id]})")
        if _now() > p["expires_ts"]:
            raise ExperimentGuard(f"дозвіл {permit_id} прострочено ({p['expires_at']})")
        before = _check_inputs(rp, action)
        _append("permit_use", {"permit_id": permit_id, "action": action, "before_fp_sha256": _prov.canonical_sha(before)})
        _SCOPE[0] = {"action": action, "permit_id": permit_id}
        err = None
        try:
            yield permit_id
        except BaseException as e:
            err = e
            raise
        finally:
            _SCOPE[0] = None
            after = _prov.inputs_fingerprint()
            cls = classify_change(action, before, after, rp["facts"])
            _append("permit_done", {"permit_id": permit_id, "action": action, "after_fp": after, "diff": _prov.fingerprint_diff(before, after),
                                    "classification": cls, "ok": err is None, "error": None if err is None else repr(err)[:300]})
            if cls["boundary"]:
                _append("boundary", {"cause": cls["class"], "permit_id": permit_id, "action": action})


def classify_change(action, before, after, facts):
    """Класифікація зміни за дозволом: identity/alias — завжди межа; дані: видалено/змінено файл — data_rewritten (межа);
    лише нові файли — data_appended, якщо їх рядки не є кандидатами для вже зафіксованих фактів (M7), інакше data_rewritten."""
    diff = _prov.fingerprint_diff(before, after)
    if not diff:
        return {"class": "no_change", "boundary": False}
    kinds = {d["what"] for d in diff}
    if "identity_log" in kinds:
        return {"class": "identity_change", "boundary": True}
    if "aliases" in kinds:
        return {"class": "alias_change", "boundary": True}
    if any(d["change"] in ("removed", "modified") for d in diff):
        return {"class": "data_rewritten", "boundary": True, "reason": "змінено або видалено наявні файли"}
    added = [d["file"] for d in diff if d["change"] == "added_unlogged"]
    return classify_append_files(added, facts)


# ======================= M7: класифікація додавання =======================
def _rows_of(path, near=None):
    """Рядки CSV у формі для k4 (w, l, tourney_date, cls, tokens). near=(lo, hi) ordinal — лише рядки з датою поруч."""
    import csv
    k4 = _k4
    kind = k4.src_kind(os.path.basename(path))
    out = []
    with open(path, newline="", encoding="utf-8", errors="replace") as f:
        for r in csv.DictReader(f):
            try:
                d = int(r["tourney_date"])
                k4._date(d)
                w, l = r["winner_name"].strip(), r["loser_name"].strip()
            except (KeyError, ValueError, AttributeError, TypeError):
                continue
            if not w or not l:
                continue
            if near is not None:
                o = k4._date(d).toordinal()
                if not near[0] <= o <= near[1]:
                    continue
            cls = k4.row_class(kind, r.get("tourney_level"), r.get("draw_size"), d, has_tid=bool((r.get("tourney_id") or "").strip()))
            out.append({"w": w, "l": l, "tourney_date": d, "cls": cls, "tokens": k4.tourn_tokens(r.get("tourney_name")),
                        "file": os.path.basename(path)})
    return out


def _facts_k4(facts):
    k4 = _k4
    out = []
    for f in facts:
        try:
            S = datetime.date.fromisoformat(f["S"][:10]).toordinal()
            out.append({"pred_id": f.get("pred_id"), "pair": frozenset(f["pair"]), "S": S, "tokens": frozenset(f.get("tokens") or ())})
        except (KeyError, ValueError, TypeError):
            continue
    return out


def classify_append(new_rows, facts, existing_rows=()):
    """M7. new_rows/existing_rows — рядки _rows_of; facts — записи `fact` журналу (pred_id, pair: [ім'я, ім'я] у norm_name, S: дата
    старту, tokens). data_rewritten (межа сегмента), якщо хоч один новий рядок — кандидат K4 для вже зафіксованого факту:
    повторний розрахунок цього прогнозу міг би дати інший факт. Перетини з іншими рядками бази — лічильник якості даних
    (законні повторні зустрічі пари в межах вікна — 1.9 % рядків, див. k4.py), межі не дають."""
    k4 = _k4
    fk = _facts_k4(facts)
    hits = [{"file": r.get("file"), "w": r["w"], "l": r["l"], "tourney_date": r["tourney_date"], "pred_id": f["pred_id"]}
            for r in new_rows for f in fk if k4.is_candidate(r, f)]
    overlap = sum(1 for r in new_rows if any(k4.window_overlap(r, e) for e in existing_rows))
    return {"class": "data_rewritten" if hits else "data_appended", "boundary": bool(hits), "n_hits": len(hits), "hits": hits[:50],
            "overlap_existing_rows": overlap, "new_rows": len(new_rows)}


def classify_append_files(names, facts, data_dir=None):
    k4 = _k4
    data_dir = data_dir or DATA_DIR
    new_rows = []
    for n in names:
        new_rows += _rows_of(os.path.join(data_dir, n))
    if not new_rows:
        return {"class": "data_appended", "boundary": False, "n_hits": 0, "hits": [], "overlap_existing_rows": 0, "new_rows": 0}
    ords = [k4._date(r["tourney_date"]).toordinal() for r in new_rows]
    near = (min(ords) - 45, max(ords) + 45)
    existing = []
    import glob
    for p in sorted(glob.glob(os.path.join(data_dir, "*.csv"))):
        if os.path.basename(p) not in names:
            existing += _rows_of(p, near)
    return classify_append(new_rows, facts, existing)


# ======================= щоденні імпорти =======================
@contextlib.contextmanager
def import_scope(cmd, resolver=None):
    """Щоденний імпорт (apify/flashscore): лише НОВІ CSV. Пише imports_log.jsonl завжди (план §4.5); під час експерименту —
    ще запис `import` у b5a_log.jsonl з відбитком після і класифікацією M7 (data_rewritten -> межа). Увесь запис — під
    блокуванням (M6). У стані LOCKED / INCONSISTENT імпорт не виконується (ExperimentGuard)."""
    with locked():
        st = state()
        if st["status"] not in ("INACTIVE", "ACTIVE"):
            _require(("ACTIVE",), cmd)
        active = st["status"] == "ACTIVE"
        before = _check_inputs(st["replay"], cmd) if active else None
        ctx = {"cmd": cmd, "files": []}
        _SCOPE[0] = {"action": "import", "ctx": ctx}
        try:
            yield ctx
        finally:
            _SCOPE[0] = None
        if not ctx["files"]:
            return
        res = resolver if resolver is not None else _resolver_info()
        for f in ctx["files"]:
            _ledger.append_record(IMPORTS_LOG, "import", {"file": f["file"], "sha256": f["sha256"], "rows": f["rows"], "cmd": cmd,
                                                          "resolver": res, "permit_ref": None, "ts_utc": _iso(_now())})
        if active:
            after = _prov.inputs_fingerprint()
            diff = _prov.fingerprint_diff(before, after)
            mine = {f["file"] for f in ctx["files"]}
            foreign = [d for d in diff if not (d["change"] == "added_unlogged" and d.get("file") in mine)]
            if foreign:
                _append("unauthorized_change", {"cmd": cmd, "diff": foreign, "fingerprint": after, "detected_at": _iso(_now())})
                raise ExperimentGuard(f"{cmd}: під час імпорту змінились інші входи; роботу зупинено до qa-ack")
            cls = classify_append_files(sorted(mine), st["replay"]["facts"])
            _append("import", {"cmd": cmd, "files": ctx["files"], "after_fp": after, "classification": cls})
            if cls["boundary"]:
                _append("boundary", {"cause": "data_rewritten", "cmd": cmd, "files": sorted(mine)})


def log_import(cmd, path, rows=None):
    """Запис у imports_log.jsonl для download / data-import (заміна чи новий файл за дозволом або поза експериментом).
    Під тим самим блокуванням, що й інші записи контуру A (ланцюг журналу не рветься паралельними дописуваннями)."""
    sc = _SCOPE[0] or {}
    with locked():
        _ledger.append_record(IMPORTS_LOG, "import", {"file": os.path.basename(path), "sha256": _prov.sha256_file(path), "rows": rows, "cmd": cmd,
                                                      "resolver": None, "permit_ref": sc.get("permit_id"), "ts_utc": _iso(_now())})


def register_new_file(ctx, path, rows):
    ctx["files"].append({"file": os.path.basename(path), "sha256": _prov.sha256_file(path), "rows": rows})


def _resolver_info():
    """Розпізнавач імен імпорту — модель, якою фактично розпізнано імена (N8): model.json у момент імпорту. Якщо її SHA
    збігається з версією реєстру (наприклад, зареєстрована M0 або заморожена модель), пишуться мітка й info_horizon цієї
    версії; інакше label/info_horizon = None, і model-build --until такий файл не прийме (правило розпізнавача §3.3)."""
    sha = _prov.file_fp(MODEL_FILE)["sha256"]
    label = horizon = None
    if sha:
        recs, _ = read_journal(REGISTRY_LOG)
        for r in recs or []:
            d = r.get("data") or {}
            if r.get("type") == "model_version" and d.get("model_sha256") == sha:
                label, horizon = d.get("label"), d.get("info_horizon")
    return {"label": label, "model_sha256": sha, "info_horizon": horizon}


# ======================= M8: календар експерименту =======================
def parse_t0(t0):
    """T0 — понеділок 00:00:00 UTC (тоді тиждень експерименту k = ISO-тиждень, неоднозначності немає)."""
    try:
        dt = datetime.datetime.strptime(t0, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError):
        raise ExperimentGuard(f"T0 «{t0}»: потрібен формат РРРР-ММ-ДДT00:00:00Z")
    if dt.weekday() != 0 or (dt.hour, dt.minute, dt.second) != (0, 0, 0):
        raise ExperimentGuard(f"T0 {t0}: має бути понеділок 00:00:00 UTC")
    return dt


def calendar(t0):
    """Межі переглядів і правила часу (фіксуються в протоколі й у записі experiment_start)."""
    dt = parse_t0(t0)
    looks = {}
    for L in (12, 24, 36):
        cut = dt + datetime.timedelta(days=7 * L)
        looks[str(L)] = {"cutoff": cut.strftime("%Y-%m-%dT%H:%M:%SZ"), "days": 7 * L,
                         "report_not_before": (cut + datetime.timedelta(days=GRACE_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")}
    return {"t0": t0, "tz": "UTC", "looks": looks, "grace_days": GRACE_DAYS,
            "week_rule": "тиждень k = ⌊(S − T0) / 7 діб⌋ + 1, S — плановий старт із прогнозу (UTC); при T0 = понеділок 00:00 UTC це ISO-тиждень",
            "inclusion": "прогноз входить у перегляд L, якщо T0 ≤ S < T0 + 7·L діб і прогноз записано до S",
            "late": "фактичний час гри не змінює тиждень; результат, не розрахований до report_not_before, — виключення NOT_SETTLED"}


def week_index(t0, start_ts):
    dt = parse_t0(t0)
    s = datetime.datetime.fromtimestamp(start_ts, datetime.timezone.utc)
    if s < dt:
        return None
    return (s - dt).days // 7 + 1


# ======================= команди =======================
def _print_state(st):
    print(f"Стан експерименту: {st['status']}" + (f" (exp_id {st['exp_id']})" if st.get("exp_id") else ""))
    for r in st["reasons"]:
        print("  • " + r)
    rp = st.get("replay")
    if rp and rp["exp"]:
        print(f"  T0 {rp['exp'].get('t0')}, протокол {str(rp['exp'].get('protocol_sha256'))[:16]}…, меж сегментів: {len(rp['boundaries'])}")


def qa_status_cmd(a):
    st = state()
    _print_state(st)
    if st["status"] == "ACTIVE":
        cur = _prov.inputs_fingerprint()
        diff = _prov.fingerprint_diff(st["replay"]["accepted_fp"], cur)
        print("  входи: " + ("збігаються з визнаним відбитком" if not diff else f"РОЗБІЖНІСТЬ ({len(diff)}): наступна qa-* команда зупиниться"))


def start(t0, protocol_sha256, reason, after_loss=False):
    """qa-start: лише з INACTIVE. Записує experiment_start з повним відбитком входів, календарем, маніфестом коду; кеш, маркер,
    локальний якір. Повертає рядок якоря для копіювання поза машину."""
    cal = calendar(t0)
    if not re.fullmatch(r"[0-9a-f]{64}", protocol_sha256 or ""):
        raise ExperimentGuard("потрібен SHA-256 протоколу (64 hex)")
    with locked():
        _require(("INACTIVE",), "qa-start")
        recs, _ = read_journal()
        local, _ = _anchor.read_local()
        if any(x.get("ledger") == "b5a" for x in local) and not recs and not after_loss:
            raise ExperimentGuard("є якорі попереднього журналу b5a, а журналу немає: старт лише з --after-loss і поясненням")
        exp_id = uuid.uuid4().hex[:12]
        fp = _prov.inputs_fingerprint()
        _append("experiment_start", {"exp_id": exp_id, "t0": t0, "calendar": cal, "protocol_sha256": protocol_sha256, "reason": reason,
                                     "fingerprint": fp, "code_manifest_sha256": _prov.code_manifest()["sha256"],
                                     "runtime": _prov.runtime_info(), "after_loss": bool(after_loss)})
        _write_json(_sentinel_path(), {"exp_id": exp_id, "journal": "b5a_log.jsonl", "note": "маркер контуру A; не видаляти вручну"})
        rec, _ = _anchor.make("b5a")
    return exp_id, (_anchor.export_line(rec) if rec else None)


def stop(reason):
    with locked():
        st = _require(("ACTIVE", "LOCKED"), "qa-stop")
        _append("experiment_stop", {"exp_id": st["exp_id"], "reason": reason, "state_at_stop": st["status"]})
        if os.path.exists(_sentinel_path()):
            os.remove(_sentinel_path())


def issue_permit(action, reason, hours=24.0):
    if action not in PERMIT_ACTIONS:
        raise ExperimentGuard(f"дія {action}: дозволи лише для {', '.join(PERMIT_ACTIONS)}")
    if not reason or not reason.strip():
        raise ExperimentGuard("потрібна причина (--reason)")
    with locked():
        _require(("ACTIVE",), "qa-permit")
        now = _now()
        pid = uuid.uuid4().hex[:12]
        _append("permit", {"permit_id": pid, "action": action, "reason": reason, "created_at": _iso(now),
                           "expires_at": _iso(now + hours * 3600), "expires_ts": now + hours * 3600})
    return pid


def ack(reason):
    """qa-ack: власник визнає невизнані зміни й незавершені операції. Поточний відбиток стає визнаним; межа сегмента."""
    if not reason or not reason.strip():
        raise ExperimentGuard("потрібна причина (--reason)")
    with locked():
        st = _require(("LOCKED",), "qa-ack")
        rp = st["replay"]
        cur = _prov.inputs_fingerprint()
        _append("owner_ack", {"refs": rp["unresolved"], "open_permits": rp["open_ops"], "reason": reason, "accepted_fp": cur})
        _append("boundary", {"cause": "owner_ack", "refs": rp["unresolved"], "open_permits": rp["open_ops"]})


def recover(reason, abandon=False):
    """qa-recover: (1) обірваний хвіст журналу — відрізається й зберігається поруч, якщо все до нього ціле;
    (2) журнал цілий і активний — кеш і маркер відновлюються з журналу, входи звіряються (розбіжність -> LOCKED);
    (3) журналу немає, а маркери є — лише --abandon: новий журнал з записом experiment_lost (експеримент завершено, видимо).
    Порушений ланцюг автоматично не лікується: потрібна копія журналу й перевірка зовнішніми якорями."""
    if not reason or not reason.strip():
        raise ExperimentGuard("потрібна причина (--reason)")
    with locked():
        done = []
        if os.path.exists(JOURNAL) and _ledger.torn_tail(JOURNAL):
            saved, n = _ledger.repair_torn_tail(JOURNAL)
            done.append(f"обірваний хвіст {n} байт збережено в {os.path.basename(saved)}")
            recs, jerr = read_journal()
            if jerr:
                raise ExperimentGuard("після відрізання хвоста журнал досі пошкоджений: " + jerr)
            if recs:
                _append("recovery", {"what": "torn_tail", "saved": os.path.basename(saved), "bytes": n, "reason": reason})
        recs, jerr = read_journal()
        if jerr:
            raise ExperimentGuard("журнал пошкоджено, автоматичне відновлення заборонене: " + jerr + ". Відновити з копії й перевірити ledger-verify --anchors")
        rp = replay(recs)
        if rp["active"]:
            problems = _anchor_problems(recs)
            if problems:
                raise ExperimentGuard("журнал суперечить якорям: " + "; ".join(problems))
            exp_id = rp["exp"]["exp_id"]
            _write_json(_sentinel_path(), {"exp_id": exp_id, "journal": "b5a_log.jsonl", "note": "відновлено qa-recover"})
            _append("recovery", {"what": "cache_and_sentinel_from_journal", "reason": reason, "done": done})
            done.append("кеш і маркер відновлено з журналу")
            st = state()
            if st["status"] == "ACTIVE":
                try:
                    _check_inputs(st["replay"], "qa-recover")
                except ExperimentGuard as e:
                    done.append(str(e))
            return done
        if not recs or not rp["exp"] or not rp["active"]:
            cache, _ = _read_json(STATE_FILE)
            sent, _ = _read_json(_sentinel_path())
            markers = os.path.exists(STATE_FILE) or os.path.exists(_sentinel_path())
            if markers and not abandon:
                raise ExperimentGuard("журнал не підтверджує активний експеримент, а маркери є: відновити журнал з копії "
                                      "або явно завершити: qa-recover --abandon --reason …")
            if markers:
                local, _ = _anchor.read_local()
                n_anch = sum(1 for x in local if x.get("ledger") == "b5a")
                _append("experiment_lost", {"cache": cache, "sentinel": sent, "reason": reason, "journal_records": len(recs),
                                            "anchors_superseded": n_anch})
                for p in (STATE_FILE, _sentinel_path()):
                    if os.path.exists(p):
                        os.replace(p, p + ".lost." + str(int(_now())))
                done.append("експеримент позначено втраченим; маркери перейменовано (.lost)")
        return done


def qa_start_cmd(a):
    exp_id, line = start(a.t0, a.protocol_sha256, a.reason, getattr(a, "after_loss", False))
    print(f"Експеримент {exp_id} запущено, T0 {a.t0}.")
    if line:
        print(line)
        print("Скопіюй рядок якоря ПОЗА машину (ledger-anchor, docs/LEDGER_INTEGRITY.md).")


def qa_stop_cmd(a):
    stop(a.reason)
    print("Експеримент зупинено.")


def qa_permit_cmd(a):
    pid = issue_permit(a.action, a.reason, a.hours)
    print(f"Дозвіл {pid}: {a.action}, одноразовий, діє {a.hours:g} год. Команда: … --permit {pid}")


def qa_ack_cmd(a):
    ack(a.reason)
    print("Зміни визнано; межу сегмента записано.")


def qa_recover_cmd(a):
    for line in recover(a.reason, getattr(a, "abandon", False)) or ["нічого не потрібно було відновлювати"]:
        print(line)
    _print_state(state())


def run_guarded(fn):
    """Для cli: ExperimentGuard -> зрозуміле завершення з кодом 2, без traceback."""
    try:
        return fn()
    except ExperimentGuard as e:
        sys.stderr.write("ЗАХИСТ ЕКСПЕРИМЕНТУ: " + str(e) + "\n")
        raise SystemExit(2)

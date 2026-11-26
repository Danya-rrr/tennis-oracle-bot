"""Реєстр версій моделі і заморожування робочої моделі (контур A, крок 3; план §3.2, §3.4, §3.6, §4.1).

Стан (нові файли в корені, лише дописування / за вмістом):
  model_registry.jsonl     — ланцюг SHA-256 (ledger): записи model_version, freeze_on, freeze_off;
  models/model_<sha12>.json, models/dq_<sha12>.json — копії файлів версії;
  models/data/<sha256>.csv — сховище знімків data/ за вмістом (для збірки й перебудови саме тих байтів);
  model_freeze.json        — кеш останнього freeze_on (джерело істини — реєстр; expguard.freeze_state).
Усі записи — під tracka.lock (expguard.locked). Вихідні model.json / dq.json цей модуль НЕ змінює: версії збираються в
models/.tmp/<id>/ і переносяться в models/ лише разом із записом реєстру (файли без запису — сироти, verify_all їх показує).
Заморожування реалізовано, але за RA4 не вмикається без окремого рішення власника."""
import contextlib, datetime, io, json, os, shutil, sys, tempfile, time

from . import expguard as G
from . import ledger as _ledger
from . import provenance as P
from .config import DATA_DIR, DQ_FILE, HERE, MODEL_FILE, TENDENCY_K

CLOCK_SKEW_S = 300                     # §3.4 п. 8: файл data/ «з майбутнього» понад 5 хв -> відмова збірки
M0_DB_END = "2026-06-02"               # план §3.2: info_horizon M0 = db_end
B3_MANIFEST = os.path.join(HERE, "docs", "audit", "b3_data_manifest.sha256.txt")
KINDS = ("weekly", "retro", "registered-existing", "registered")


class RegistryError(Exception):
    pass


def _iso(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(s):
    return datetime.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc).timestamp()


# ---------------------------------------------------------------- читання реєстру
def records():
    recs, err = G.read_journal(G.REGISTRY_LOG)
    if err:
        raise RegistryError(err.replace("b5a_log.jsonl", "model_registry.jsonl"))
    return recs or []


def versions(recs=None):
    """-> [дані записів model_version з полями seq, hash] у порядку реєстру."""
    return [dict(r["data"], seq=r["seq"], hash=r["hash"]) for r in (records() if recs is None else recs) if r["type"] == "model_version"]


def find(label_or_sha, recs=None):
    vs = versions(recs)
    for v in reversed(vs):
        if label_or_sha in (v["label"], v["model_sha256"]) or (len(label_or_sha) >= 12 and v["model_sha256"].startswith(label_or_sha)):
            return v
    return None


def latest(kind="weekly", before_ts=None, recs=None):
    """Остання версія виду kind, зареєстрована строго до before_ts (план §3.4 п. 5: registered_at < початок запуску)."""
    out = None
    for v in versions(recs):
        if v["kind"] != kind:
            continue
        if before_ts is not None and _parse_iso(v["registered_at"]) >= before_ts:
            continue
        out = v
    return out


def _abs(rel):
    return os.path.join(os.path.dirname(G.REGISTRY_LOG), rel)


def _models_dir():
    return G.MODELS_DIR


# ---------------------------------------------------------------- файли версій і сховище знімків
def _store_bytes(b, final):
    """Запис за вмістом без перезапису: файл уже є з тим самим вмістом — нічого; з іншим — помилка."""
    if os.path.exists(final):
        if P.sha256_file(final) != P.sha256_bytes(b):
            raise RegistryError(f"{os.path.basename(final)}: у сховищі інший вміст під тим самим іменем")
        return
    os.makedirs(os.path.dirname(final), exist_ok=True)
    tmp = final + ".part"
    with open(tmp, "wb") as f:
        f.write(b)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, final)


def snapshot(manifest, data_dir=None):
    """Копіює рівно байти маніфесту в models/data/<sha256>.csv (читання — provenance.read_manifest_files: змінений файл -> відмова)."""
    blobs, _ = P.read_manifest_files(manifest, data_dir)
    for name, b in blobs.items():
        _store_bytes(b, os.path.join(_models_dir(), "data", manifest["files"][name]["sha256"] + ".csv"))


@contextlib.contextmanager
def materialize(manifest):
    """Тимчасова тека з файлами знімка під іменами маніфесту (load_matches бере тур, ознаку _fs_ і порядок з імені файлу;
    план §3.4 п. 3). SHA кожного файлу звіряється; немає в сховищі — відмова."""
    td = tempfile.mkdtemp(prefix="tracka_snap_")
    try:
        for name, f in sorted(manifest["files"].items()):
            src = os.path.join(_models_dir(), "data", f["sha256"] + ".csv")
            if not os.path.exists(src) or P.sha256_file(src) != f["sha256"]:
                raise RegistryError(f"знімок: файлу {name} ({f['sha256'][:12]}…) немає в models/data/ або вміст інший")
            shutil.copyfile(src, os.path.join(td, name))
        yield td
    finally:
        shutil.rmtree(td, ignore_errors=True)


def _place_version(tmp_model, tmp_dq):
    """Переносить зібрані файли в models/model_<sha12>.json і models/dq_<sha12>.json. -> (rel_model, rel_dq, sha_m, sha_d)."""
    out = []
    for kind, src in (("model", tmp_model), ("dq", tmp_dq)):
        with open(src, "rb") as f:
            b = f.read()
        sha = P.sha256_bytes(b)
        rel = f"models/{kind}_{sha[:12]}.json"
        _store_bytes(b, _abs(rel))
        out += [rel, sha]
    return out[0], out[2], out[1], out[3]


def _model_meta(model_bytes):
    d = json.loads(model_bytes.decode("utf-8"))
    core = d.get("core") or {}
    day = (core.get("state") or {}).get("day")
    return d, (datetime.date.fromordinal(day).isoformat() if day else None)


def _append(rtype, data):
    if not G._HELD[0]:
        raise RuntimeError("запис у model_registry.jsonl лише під tracka.lock")
    return _ledger.append_record(G.REGISTRY_LOG, rtype, data)


# ---------------------------------------------------------------- реєстрація наявної моделі (M0)
def b3_manifest():
    """{файл: sha256} з docs/audit/b3_data_manifest.sha256.txt або None."""
    try:
        with open(B3_MANIFEST, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return None
    out = {}
    for ln in lines:
        if not ln.strip() or ln.startswith("#"):
            continue
        parts = ln.split()
        if len(parts) >= 2:
            out[parts[1].lstrip("*")] = parts[0]
    return out


def register_existing(label, model_path=None, dq_path=None, reason="", m0=False):
    """Реєстрація наявних файлів моделі (M0: origin registered-existing, блок provenance §3.2). Повтор мітки — відмова."""
    model_path, dq_path = model_path or MODEL_FILE, dq_path or DQ_FILE
    with G.locked():
        recs = records()
        if find(label, recs) is not None:
            raise RegistryError(f"мітка {label} уже є в реєстрі")
        try:
            with open(model_path, "rb") as f:
                mb = f.read()
            with open(dq_path, "rb") as f:
                db = f.read()
        except OSError as e:
            raise RegistryError(f"реєстрація {label}: файли моделі й dq обов'язкові ({e.__class__.__name__})")
        try:
            mobj, db_end = _model_meta(mb)
            json.loads(db.decode("utf-8"))
        except ValueError:
            raise RegistryError(f"реєстрація {label}: model або dq не є JSON")
        tdir = os.path.join(_models_dir(), ".tmp", f"reg_{os.getpid()}_{int(time.time() * 1000)}")
        os.makedirs(tdir, exist_ok=True)
        try:
            for n, b in (("model.json", mb), ("dq.json", db)):
                with open(os.path.join(tdir, n), "wb") as f:
                    f.write(b)
            rel_m, rel_d, sha_m, sha_d = _place_version(os.path.join(tdir, "model.json"), os.path.join(tdir, "dq.json"))
        finally:
            shutil.rmtree(tdir, ignore_errors=True)
        now = time.time()
        data = {"label": label, "origin": "registered-existing", "kind": "registered-existing" if m0 else "registered",
                "model_sha256": sha_m, "model_canonical_sha256": P.canonical_sha(mobj), "dq_sha256": sha_d,
                "files": {"model": rel_m, "dq": rel_d}, "built_at": None, "registered_at": _iso(now), "until": None,
                "info_horizon": M0_DB_END if m0 else db_end, "db_end": db_end, "rows": None,
                "build_params": None, "data_manifest_sha256": None, "data_manifest": None, "code_manifest_sha256": None,
                "append_only_vs_parent": None, "data_rewritten": False, "identity_changed": False, "permit_ref": None,
                "runtime": None, "parent": None, "reason": reason}
        if m0:
            b3 = b3_manifest()
            cur = P.data_manifest()
            matches = b3 is not None and {k: v["sha256"] for k, v in cur["files"].items()} == b3
            data["provenance"] = {
                "confirmed": {"model_sha256": sha_m, "dq_sha256": sha_d,
                              "model_mtime": _iso(os.path.getmtime(model_path)),
                              "data_manifest_b3": {"source": "docs/audit/b3_data_manifest.sha256.txt", "files": len(b3 or {}),
                                                   "matches_current_data": bool(matches)}},
                "reconstructed": {"build_params": {"tendency_k": 64.0, "shift_scale": 0.75},
                                  "evidence": "rebuild_check: канонічно однакові, 17/17 прогнозів (перевіряється model-verify --rebuild M0)",
                                  "rebuild_runtime": P.runtime_info(), "rebuild_code_manifest_sha256": P.code_manifest()["sha256"],
                                  "rebuild_data_manifest_sha256": cur["sha256"]},
                "unknown": ["побайтна версія коду під час збірки", "версія Python і платформа", "PYTHONHASHSEED",
                            "точний командний рядок", "наявність identity_log.jsonl/aliases.csv під час збірки"]}
        rec = _append("model_version", data)
        return dict(data, seq=rec["seq"], hash=rec["hash"])


# ---------------------------------------------------------------- збірка версії (щотижнева / ретроспективна)
def _imports_resolvers():
    """{файл: інформація розпізнавача з останнього запису imports_log.jsonl для цього файлу}."""
    recs, err = G.read_journal(G.IMPORTS_LOG)
    out = {}
    for r in recs or []:
        d = r.get("data") or {}
        if d.get("file"):
            out[d["file"]] = dict(d.get("resolver") or {}, ts=r.get("ts"), sha256=d.get("sha256"))
    return out


def resolver_check(manifest, until, data_dir):
    """План §3.3: кожен файл, рядки якого входять у навчання ретроспективної версії, мусить мати в imports_log.jsonl
    розпізнавача з info_horizon < until або бути в маніфесті B3 (дані M0). -> {files, max_resolver_horizon}; інакше відмова."""
    from .k4match import until_filter
    used = until_filter(until, data_dir=data_dir)["files_included"]
    b3 = b3_manifest() or {}
    res = _imports_resolvers()
    worst, bad = None, []
    for name in sorted(used):
        sha = manifest["files"].get(name, {}).get("sha256")
        if b3.get(name) == sha:
            h = M0_DB_END
        else:
            r = res.get(name)
            h = (r or {}).get("info_horizon")
            if not r or r.get("sha256") != sha or not h:
                bad.append(f"{name}: немає запису розпізнавача в imports_log.jsonl")
                continue
        if h >= until:
            bad.append(f"{name}: розпізнавач з горизонтом {h} ≥ until {until}")
            continue
        worst = h if worst is None or h > worst else worst
    if bad:
        raise RegistryError("model-build --until: правило розпізнавача (§3.3) порушено: " + "; ".join(bad[:10]))
    return {"files": len(used), "max_resolver_horizon": worst}


def build_version(label=None, kind="weekly", until=None, k=64.0, scale=0.75, permit_ref=None, now=None, out=print):
    """model-build: знімок data/ (маніфест до читання, сховище за вмістом), збірка з тимчасової теки знімка в models/.tmp,
    перевірка, що data/ не змінились під час збірки, «лише дописування» відносно попередньої версії того самого виду,
    перенесення файлів і запис реєстру — усе під tracka.lock. MODEL_FILE і DQ_FILE не змінюються."""
    from . import model as _model
    if kind not in ("weekly", "retro"):
        raise RegistryError("kind: weekly або retro")
    if kind == "weekly" and until is not None:
        raise RegistryError("--weekly не приймає --until (§3.4 п. 2: без відсічки заднім числом)")
    if kind == "retro" and (until is None or not label):
        raise RegistryError("ретроспективна версія потребує --until і --label")
    with G.locked():
        now = time.time() if now is None else now
        recs = records()
        for p in P._csv_files(DATA_DIR):
            if os.path.getmtime(p) > now + CLOCK_SKEW_S:
                raise RegistryError(f"{os.path.basename(p)}: час зміни файлу з майбутнього (розсинхрон годинника, §3.4 п. 8)")
        dt = datetime.datetime.fromtimestamp(now, datetime.timezone.utc)
        if label is None:
            y, w, _ = dt.isocalendar()
            label = f"M1.{y}w{w:02d}"
        if find(label, recs) is not None:
            raise RegistryError(f"мітка {label} уже є в реєстрі")
        man0 = P.data_manifest(identity=True, until=until)
        snapshot(man0)
        parent = latest(kind, recs=recs)
        append_only, rewritten, diff = True, False, []
        if parent and parent.get("data_manifest"):
            pf = parent["data_manifest"]["files"]
            for name, f in sorted(pf.items()):
                cur = man0["files"].get(name)
                if cur is None:
                    diff.append({"file": name, "change": "removed"})
                elif cur["sha256"] != f["sha256"]:
                    diff.append({"file": name, "change": "modified"})
            if diff:
                append_only = False
                if not permit_ref:
                    raise RegistryError("порушено «лише дописування» відносно " + parent["label"] + ": "
                                        + "; ".join(f"{d['file']}:{d['change']}" for d in diff[:5]) + " (потрібен дозвіл, §3.4 п. 4)")
                rewritten = True
        tdir = os.path.join(_models_dir(), ".tmp", f"build_{os.getpid()}_{int(now * 1000)}")
        os.makedirs(tdir, exist_ok=True)
        try:
            with materialize(man0) as snap:
                rc = resolver_check(man0, until, snap) if until else None
                buf = io.StringIO()
                try:
                    with contextlib.redirect_stdout(buf):
                        st = _model.build(k, scale, model_path=os.path.join(tdir, "model.json"), dq_path=os.path.join(tdir, "dq.json"),
                                          until=until, data_dir=snap, identity=False if until else True)
                except SystemExit as e:
                    raise RegistryError(f"збірка не вдалась: {e}")
            man1 = P.data_manifest(identity=True, until=until)
            if man1["sha256"] != man0["sha256"]:
                raise RegistryError("data/ змінились під час збірки (паралельний імпорт): версію не зареєстровано; повторіть пізніше")
            rel_m, rel_d, sha_m, sha_d = _place_version(os.path.join(tdir, "model.json"), os.path.join(tdir, "dq.json"))
        finally:
            shutil.rmtree(tdir, ignore_errors=True)
        with open(_abs(rel_m), "rb") as f:
            mobj, db_end = _model_meta(f.read())
        reg = time.time()
        info_h = (datetime.date.fromisoformat(until) - datetime.timedelta(days=1)).isoformat() if until else _iso(now)
        data = {"label": label, "origin": "model-build", "kind": kind, "model_sha256": sha_m,
                "model_canonical_sha256": P.canonical_sha(mobj), "dq_sha256": sha_d, "files": {"model": rel_m, "dq": rel_d},
                "built_at": _iso(now), "registered_at": _iso(reg), "until": until, "info_horizon": info_h, "db_end": db_end,
                "rows": (st or {}).get("rows") or {"included": None},
                "build_params": {"tendency_k": float(k), "shift_scale": float(scale)},
                "data_manifest_sha256": man0["sha256"], "data_manifest": {"files": man0["files"], "identity_log": man0["identity_log"]},
                "append_only_vs_parent": append_only, "data_rewritten": rewritten, "data_diff": diff,
                "identity_changed": bool(parent and (parent.get("data_manifest") or {}).get("identity_log") != man0["identity_log"]),
                "permit_ref": permit_ref, "code_manifest_sha256": P.code_manifest()["sha256"],
                "runtime": {"python": P.runtime_info()["python"], "platform": P.runtime_info()["platform"],
                            "hashseed": os.environ.get("PYTHONHASHSEED")},
                "parent": parent["label"] if parent else None}
        if rc is not None:
            data["resolver_check"] = rc
        rec = _append("model_version", data)
        out(f"Версію {label} зареєстровано: model {sha_m[:16]}…, dq {sha_d[:16]}…, реєстр №{rec['seq']}")
        return dict(data, seq=rec["seq"], hash=rec["hash"])


# ---------------------------------------------------------------- перевірене завантаження
def load_verified(label_or_sha=None, kind="weekly", before_ts=None):
    """L3: версія лише з реєстру; обидва файли читаються байтами і звіряються з SHA реєстру до розбору (model.read_model).
    -> {record, model_path, dq_path}. Немає версії, файлу чи збігу SHA — RegistryError / ModelIntegrityError."""
    from . import model as _model
    v = find(label_or_sha) if label_or_sha else latest(kind, before_ts)
    if v is None:
        raise RegistryError(f"у реєстрі немає {'версії ' + label_or_sha if label_or_sha else 'жодної версії виду ' + kind}"
                            + ("; підстановка model.json заборонена (L3)" if not label_or_sha else ""))
    mp, dp = _abs(v["files"]["model"]), _abs(v["files"]["dq"])
    _model.read_model(mp, dp, {"model_sha256": v["model_sha256"], "dq_sha256": v["dq_sha256"]})
    return {"record": v, "model_path": mp, "dq_path": dp}


def verify_all():
    """-> список проблем: ланцюг реєстру, файли й SHA кожної версії, файли знімків, сироти, стан заморожування."""
    probs = []
    try:
        recs = records()
    except RegistryError as e:
        return [str(e)]
    ok, msg = _ledger.verify_ledger(recs)
    if not ok:
        probs.append("model_registry.jsonl: " + msg)
    ref_files, ref_data = set(), set()
    for v in versions(recs):
        for kind in ("model", "dq"):
            p = _abs(v["files"][kind])
            ref_files.add(os.path.normcase(os.path.abspath(p)))
            if not os.path.exists(p):
                probs.append(f"{v['label']}: файлу {v['files'][kind]} немає")
            elif P.sha256_file(p) != v[f"{kind}_sha256"]:
                probs.append(f"{v['label']}: {v['files'][kind]} не збігається з SHA реєстру")
        for name, f in ((v.get("data_manifest") or {}).get("files") or {}).items():
            sp = os.path.join(_models_dir(), "data", f["sha256"] + ".csv")
            ref_data.add(os.path.normcase(os.path.abspath(sp)))
            if not os.path.exists(sp):
                probs.append(f"{v['label']}: у сховищі немає знімка {name}")
    md = _models_dir()
    if os.path.isdir(md):
        for n in sorted(os.listdir(md)):
            p = os.path.normcase(os.path.abspath(os.path.join(md, n)))
            if n.endswith(".json") and p not in ref_files:
                probs.append(f"сирота: models/{n} (немає запису реєстру)")
    fs = G.freeze_state()
    if fs["status"] == "INCONSISTENT":
        probs += ["заморожування: " + r for r in fs["reasons"]]
    return probs


def rebuild_check(label, out=print):
    """Перебудова версії і порівняння з файлом реєстру (provenance.model_equivalent). Щотижнева/ретро — лише зі знімка в
    models/data/ (перебудова з поточних data/ включила б пізні рядки, §3.4 п. 3). M0 — з поточних data/ лише якщо вони
    побайтно збігаються з маніфестом B3 (дані M0 підтверджено). -> {model: стан, dq: стан}."""
    from . import model as _model
    v = find(label)
    if v is None:
        raise RegistryError(f"версії {label} немає в реєстрі")
    td = tempfile.mkdtemp(prefix="tracka_rebuild_")
    try:
        mp, dp = os.path.join(td, "model.json"), os.path.join(td, "dq.json")
        bp = v.get("build_params") or ((v.get("provenance") or {}).get("reconstructed") or {}).get("build_params") or {}
        k, sc = bp.get("tendency_k", 64.0), bp.get("shift_scale", 0.75)
        buf = io.StringIO()
        if v.get("data_manifest"):
            man = {"files": v["data_manifest"]["files"]}
            with materialize(man) as snap, contextlib.redirect_stdout(buf):
                _model.build(k, sc, model_path=mp, dq_path=dp, until=v.get("until"), data_dir=snap,
                             identity=False if v.get("until") else True)
        elif v["kind"] == "registered-existing":
            b3 = b3_manifest()
            cur = P.data_manifest()
            if b3 is None or {n: f["sha256"] for n, f in cur["files"].items()} != b3:
                raise RegistryError(f"{label}: поточні data/ не збігаються з маніфестом B3 — перебудова неможлива без знімка")
            with contextlib.redirect_stdout(buf):
                _model.build(k, sc, model_path=mp, dq_path=dp)
        else:
            raise RegistryError(f"{label}: немає знімка даних для перебудови")
        res = {"model": P.model_equivalent(mp, _abs(v["files"]["model"])), "dq": P.model_equivalent(dp, _abs(v["files"]["dq"]))}
        out(f"rebuild_check {label}: model — {res['model']}, dq — {res['dq']}")
        return res
    finally:
        shutil.rmtree(td, ignore_errors=True)


# ---------------------------------------------------------------- заморожування (RA4: реалізовано, не вмикається)
def freeze_on(label, reason):
    if not reason:
        raise RegistryError("model-freeze --on: потрібна причина (--reason)")
    with G.locked():
        st = G.freeze_state()
        if st["status"] != "OFF":
            raise RegistryError(f"model-freeze --on: стан заморожування {st['status']}" + (": " + "; ".join(st["reasons"]) if st["reasons"] else ""))
        v = find(label)
        if v is None:
            raise RegistryError(f"model-freeze --on: моделі {label} немає в реєстрі (заморожується лише зареєстрована)")
        cur_m, cur_d = P.file_fp(MODEL_FILE)["sha256"], P.file_fp(DQ_FILE)["sha256"]
        if (cur_m, cur_d) != (v["model_sha256"], v["dq_sha256"]):
            raise RegistryError(f"model-freeze --on: поточні model.json/dq.json не збігаються з версією {label} у реєстрі")
        d = {"label": label, "model_sha256": v["model_sha256"], "dq_sha256": v["dq_sha256"],
             "model_canonical_sha256": v["model_canonical_sha256"], "set_at": _iso(time.time()), "reason": reason}
        rec = _append("freeze_on", d)
        G._write_json(G.FREEZE_FILE, dict(d, registry_seq=rec["seq"], registry_hash=rec["hash"]))
        return dict(d, registry_seq=rec["seq"])


def freeze_off(reason):
    if not reason:
        raise RegistryError("model-freeze --off: потрібна причина (--reason)")
    with G.locked():
        st = G.freeze_state()
        if st["status"] == "OFF":
            raise RegistryError("model-freeze --off: заморожування не ввімкнено")
        rec = _append("freeze_off", {"reason": reason, "set_at": _iso(time.time()), "was": st["status"]})
        try:
            os.remove(G.FREEZE_FILE)
        except FileNotFoundError:
            pass
        return rec


# ---------------------------------------------------------------- команди
def _run(fn):
    """Для cli: відмова -> зрозуміле повідомлення і код 2; ненульовий код перевірки -> SystemExit з ним."""
    from .model import ModelIntegrityError
    from .util import LockTimeout
    try:
        rc = fn()
    except (RegistryError, G.ExperimentGuard, ModelIntegrityError, P.DataChanged, LockTimeout) as e:
        print(f"ВІДМОВА: {e}", file=sys.stderr)
        raise SystemExit(2)
    if rc:
        raise SystemExit(rc)
    return 0


def model_register_cmd(a):
    def go():
        v = register_existing(a.label, a.model, a.dq, reason=a.reason or "", m0=(a.label == "M0"))
        print(f"Зареєстровано {v['label']}: model {v['model_sha256'][:16]}…, dq {v['dq_sha256'][:16]}…, реєстр №{v['seq']}")
        return 0
    return _run(go)


def model_build_cmd(a):
    def go():
        build_version(a.label, "retro" if a.until else "weekly", a.until, a.tendency_k, a.shift_scale, a.permit_ref)
        return 0
    return _run(go)


def model_verify_cmd(a):
    def go():
        probs = verify_all()
        for p in probs:
            print("  ✘ " + p)
        print(f"Реєстр: версій {len(versions())}; проблем {len(probs)}")
        if a.rebuild:
            res = rebuild_check(a.rebuild)
            if "different" in res.values():
                return 1
        return 1 if probs else 0
    return _run(go)


def model_freeze_cmd(a):
    def go():
        if a.on:
            d = freeze_on(a.on, a.reason)
            print(f"Заморожування ввімкнено: {d['label']} (реєстр №{d['registry_seq']})")
        elif a.off:
            freeze_off(a.reason)
            print("Заморожування вимкнено")
        st = G.freeze_state()
        print(f"Стан заморожування: {st['status']}" + ("".join("\n  • " + r for r in st["reasons"])))
        return 0
    return _run(go)


def model_list_cmd(a):
    def go():
        for v in versions():
            print(f"{v['seq']:>4}  {v['label']:<14} {v['kind']:<20} model {v['model_sha256'][:12]}  зареєстровано {v['registered_at']}"
                  + (f"  until {v['until']}" if v.get("until") else ""))
        return 0
    return _run(go)

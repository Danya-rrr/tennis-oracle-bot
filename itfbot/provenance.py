"""Маніфести й відбитки для контуру A (план §3.1; ревізія 5: H2, M6, M9).

  data_manifest()       — SHA-256 і розмір кожного *.csv у data/ (саме ті файли, які читає load_matches);
  read_manifest_files() — байти лише файлів зафіксованого маніфесту з перевіркою SHA (K4 читає тільки їх: файл,
                          що з'явився під час читання, ігнорується до наступного запуску; змінений — відмова);
  inputs_fingerprint()  — відбиток входів експерименту: маніфест data/, identity_log.jsonl (SHA, ланцюг, останній seq),
                          aliases.csv;
  code_manifest()       — SHA кожного *.py пакета і точки входу (CRLF→LF, символьні посилання відхиляються);
  runtime_info(), canonical_sha() — для відтворюваності звіту.
Лише читання; нижній шар (config, ledger)."""
import glob, hashlib, json, os, platform, sys

from . import config as _config
from . import ledger as _ledger
from .config import ALIASES_FILE, DATA_DIR, HERE


class DataChanged(Exception):
    """Файл маніфесту змінився або зник між фіксацією маніфесту й читанням."""


def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def canonical_json(obj):
    """Канонічний JSON контуру A (рішення власника 19.11.2026): ключі відсортовано, компактні роздільники, ensure_ascii=True.
    Саме ця форма дає контрольний SHA вихідного model.json 87bb28f3d2a128b9… (план N2, §3.1)."""
    return json.dumps(obj, sort_keys=True, ensure_ascii=True, separators=(",", ":"))


def canonical_sha(obj_or_path):
    """SHA-256 канонічного JSON. Аргумент — об'єкт або шлях до JSON-файлу (читається як байти один раз)."""
    if isinstance(obj_or_path, (str, os.PathLike)):
        with open(obj_or_path, "rb") as f:
            obj_or_path = json.loads(f.read().decode("utf-8"))
    return sha256_bytes(canonical_json(obj_or_path).encode("utf-8"))


EQ_STATES = ("bytes_equal", "canonical_equal", "numeric_close", "different")


def _num_close(a, b, rel):
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        if a == b:
            return True
        if isinstance(a, int) and isinstance(b, int):
            return False
        if a != a or b != b:                      # NaN
            return False
        return abs(a - b) <= rel * max(abs(a), abs(b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_num_close(a[k], b[k], rel) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_num_close(x, y, rel) for x, y in zip(a, b))
    return type(a) is type(b) and a == b


def model_equivalent(a, b, rel=1e-12):
    """План §3.1: чотири стани рівності двох JSON (шляхи або об'єкти) -> bytes_equal | canonical_equal | numeric_close | different.
    bytes_equal можливий лише для двох шляхів. numeric_close — та сама структура, числа з відносною різницею ≤ rel."""
    raw = []
    for x in (a, b):
        if isinstance(x, (str, os.PathLike)):
            with open(x, "rb") as f:
                raw.append(f.read())
        else:
            raw.append(None)
    if raw[0] is not None and raw[1] is not None and raw[0] == raw[1]:
        return "bytes_equal"
    objs = [json.loads(r.decode("utf-8")) if r is not None else x for r, x in zip(raw, (a, b))]
    if canonical_json(objs[0]) == canonical_json(objs[1]):
        return "canonical_equal"
    return "numeric_close" if _num_close(objs[0], objs[1], rel) else "different"


def _csv_files(data_dir):
    return sorted(glob.glob(os.path.join(data_dir, "*.csv")))     # той самий вибір файлів, що в data.load_matches


def _rows_in(b):
    """Кількість рядків даних CSV (без заголовка) за байтами: кінці рядків мінус заголовок; останній рядок без LF теж рахується."""
    if not b:
        return 0
    n = b.count(b"\n") + (0 if b.endswith(b"\n") else 1)
    return max(0, n - 1)


def data_manifest(data_dir=None, until=None, identity=False):
    """План §3.1 -> {files: {ім'я: {sha256, size, rows}}, identity_log: {sha256, last_seq} | None, until, sha256}.
    Порядок і склад файлів — як у load_matches. Кожен файл читається один раз; sha256 маніфесту — канонічний SHA
    файлів (identity_log і until додаються до нього лише якщо задані, тож відбиток входів §3.10 не змінює змісту)."""
    data_dir = data_dir or DATA_DIR
    files = {}
    for p in _csv_files(data_dir):
        with open(p, "rb") as f:
            b = f.read()
        files[os.path.basename(p)] = {"sha256": sha256_bytes(b), "size": len(b), "rows": _rows_in(b)}
    idl = None
    if identity:
        fp = ledger_fp(identity_log_path())
        if fp["exists"]:
            last = None
            try:
                recs = _ledger.read_ledger(identity_log_path())
                last = recs[-1]["seq"] if recs else None
            except ValueError:
                pass
            idl = {"sha256": fp["sha256"], "last_seq": last}
    body = {"files": files}
    if identity:
        body["identity_log"] = idl
    if until is not None:
        body["until"] = until
    return {"files": files, "identity_log": idl, "until": until, "sha256": canonical_sha(body)}


def read_manifest_files(manifest, data_dir=None):
    """Байти рівно тих файлів, що в маніфесті; кожен читається один раз і звіряється з SHA маніфесту.
    -> ({ім'я: bytes}, [нові файли поза маніфестом — не читаються]). Зниклий чи змінений файл -> DataChanged."""
    data_dir = data_dir or DATA_DIR
    out = {}
    for name in sorted(manifest["files"]):
        p = os.path.join(data_dir, name)
        try:
            with open(p, "rb") as f:
                b = f.read()
        except OSError:
            raise DataChanged(f"{name}: файл зник після фіксації маніфесту")
        if sha256_bytes(b) != manifest["files"][name]["sha256"]:
            raise DataChanged(f"{name}: вміст змінився після фіксації маніфесту")
        out[name] = b
    extra = [os.path.basename(p) for p in _csv_files(data_dir) if os.path.basename(p) not in manifest["files"]]
    return out, extra


def file_fp(path):
    if not os.path.exists(path):
        return {"exists": False, "sha256": None, "size": 0}
    return {"exists": True, "sha256": sha256_file(path), "size": os.path.getsize(path)}


def ledger_fp(path):
    """Відбиток журналу з ланцюгом: SHA файлу, кількість записів, головний хеш, цілість ланцюга, обірваний хвіст."""
    fp = file_fp(path)
    if not fp["exists"]:
        return dict(fp, records=0, head=None, chain_ok=True, torn=0)
    try:
        torn = len(_ledger.torn_tail(path))
        recs = _ledger.read_ledger(path)
        ok, msg = _ledger.verify_ledger(recs)
    except ValueError as e:
        return dict(fp, records=None, head=None, chain_ok=False, torn=None, error=str(e))
    return dict(fp, records=len(recs), head=recs[-1]["hash"] if recs else None, chain_ok=ok, torn=torn)


def identity_log_path():
    """Шлях журналу ідентичностей, яким реально користується identity.py. Без імпорту identity (вищий шар; залежності йдуть
    вниз): якщо модуль уже завантажено — його IDENTITY_LOG (тести можуть його підміняти), інакше той самий типовий шлях."""
    mod = sys.modules.get(__package__ + ".identity")
    return getattr(mod, "IDENTITY_LOG", None) or os.path.join(_config.HERE, "identity_log.jsonl")


def inputs_fingerprint(data_dir=None):
    """Відбиток усіх входів, що визначають факти й розпізнавання імен під час експерименту."""
    return {"data": data_manifest(data_dir), "identity_log": ledger_fp(identity_log_path()), "aliases": file_fp(ALIASES_FILE)}


def fingerprint_diff(old, new):
    """-> список розбіжностей (порожній = те саме). Порівнюються лише змістовні поля (SHA, наявність, ланцюг)."""
    out = []
    of, nf = old["data"]["files"], new["data"]["files"]
    for name in sorted(set(of) | set(nf)):
        if name not in nf:
            out.append({"what": "data", "file": name, "change": "removed"})
        elif name not in of:
            out.append({"what": "data", "file": name, "change": "added_unlogged", "sha256": nf[name]["sha256"]})
        elif of[name]["sha256"] != nf[name]["sha256"]:
            out.append({"what": "data", "file": name, "change": "modified", "old": of[name]["sha256"], "new": nf[name]["sha256"]})
    for key in ("identity_log", "aliases"):
        o, n = old.get(key) or {}, new.get(key) or {}
        if (o.get("exists"), o.get("sha256")) != (n.get("exists"), n.get("sha256")):
            out.append({"what": key, "change": "modified", "old": o.get("sha256"), "new": n.get("sha256")})
        if key == "identity_log" and n.get("exists") and not n.get("chain_ok", True):
            out.append({"what": key, "change": "chain_broken"})
    return out


def code_manifest(root=None):
    """itf_bot.py + усі *.py пакета itfbot/ (рекурсивно). CRLF→LF перед хешем; шляхи через «/», відсортовано;
    символьні посилання й файли поза *.py відхиляються (секрети не можуть потрапити в маніфест)."""
    root = root or HERE
    files = {}
    cands = [os.path.join(root, "itf_bot.py")]
    for dp, dn, fn in os.walk(os.path.join(root, "itfbot")):
        dn[:] = sorted(d for d in dn if d != "__pycache__" and not os.path.islink(os.path.join(dp, d)))
        cands += [os.path.join(dp, f) for f in fn if f.endswith(".py")]
    for p in cands:
        if not os.path.exists(p) or os.path.islink(p):
            continue
        with open(p, "rb") as f:
            b = f.read().replace(b"\r\n", b"\n")
        files[os.path.relpath(p, root).replace(os.sep, "/")] = sha256_bytes(b)
    files = dict(sorted(files.items()))
    return {"files": files, "sha256": canonical_sha(files)}


def runtime_info():
    return {"python": platform.python_version(), "implementation": platform.python_implementation(), "sys_version": sys.version,
            "platform": platform.platform(), "libc": list(platform.libc_ver()), "hashseed": os.environ.get("PYTHONHASHSEED"),
            "float_repr": repr(0.1 + 0.2), "dependencies": "stdlib only"}

"""Зовнішній якір головного хеша журналів: виявлення відрізаного хвоста й переписаної історії.

Проблема: хеш-ланцюг (ledger.py) виявляє правку чи видалення запису всередині, але НЕ виявляє (а) відрізання останніх записів і (б) переписування
всього файлу з нуля. Другий файл на тій самій машині цього не лікує: його змінюють разом із журналом. Тому якір має жити ПОЗА машиною.

Якір = (журнал, номер останнього запису seq, його хеш, час). Перевірка: у журналі мусить бути запис №seq із цим хешем.
  • хвіст відрізано  -> записів менше за seq                  -> TRUNCATED
  • історію змінено  -> хеш запису №seq інший                 -> REWRITTEN (ланцюг тягне зміну вперед, тому хеш запису №seq виказує будь-яку правку до нього)
  • ланцюг порушено  -> verify_ledger                          -> CHAIN_BROKEN
Записи ПІСЛЯ останнього якоря не захищені, доки не зроблено наступний якір: їх число звіт показує («незахищений хвіст»).

Куди йде якір (жодних платних сервісів; повністю опційно крім локального файлу):
  1. локальний `anchors.jsonl` (власний ланцюг): лише для зручності й виявлення випадкових помилок; сам по собі від навмисної правки не захищає;
  2. рядок `ITF-ANCHOR v1 …`: друкується на екран; ти копіюєш його ПОЗА машину (лист собі, нотатки в телефоні, месенджер, друк);
  3. Telegram (`--telegram`, якщо налаштовано токен): повідомлення в чаті лишається поза машиною;
  4. RFC 3161 (`--tsa URL`, опційно, безкоштовні служби часу на кшталт freetsa.org): надсилається лише SHA-256 від рядка якоря, повертається токен
     часу від третьої сторони (зберігається в anchor_tokens/). Бот перевіряє збіг відбитка й читає час, але підпис токена НЕ перевіряє:
     для цього є `openssl ts -verify` (команда в docs/LEDGER_INTEGRITY.md).
Перевірка проти зовнішніх рядків: `ledger-verify --anchors файл`, де файл містить скопійовані рядки (можна вставити цілу переписку: рядки знаходяться за форматом).
"""
import calendar, hashlib, json, os, re, time

from . import ledger as _ledger
from .config import HERE

ANCHOR_FILE = os.path.join(HERE, "anchors.jsonl")
TOKEN_DIR = os.path.join(HERE, "anchor_tokens")
P_COMPETITION = os.path.join(HERE, "competition_log.jsonl")
P_ODDS_BOOK = os.path.join(HERE, "odds_book.jsonl")
P_IDENTITY = os.path.join(HERE, "identity_log.jsonl")
P_PROVENANCE = os.path.join(HERE, "data_provenance.jsonl")
P_B5A = os.path.join(HERE, "b5a_log.jsonl")                    # контур A: прогнози, факти, стан експерименту, дозволи (expguard.py)
P_REGISTRY = os.path.join(HERE, "model_registry.jsonl")         # контур A: реєстр версій моделі й заморожування (крок 3 плану)
P_IMPORTS = os.path.join(HERE, "imports_log.jsonl")             # контур A: журнал імпортів CSV (походження кожного файлу data/)


def ledgers():
    """Журнали, що якоряться. Шляхи беруться зі змінних модуля під час виклику (тестова ізоляція підміняє їх)."""
    return {"competition": P_COMPETITION, "odds_book": P_ODDS_BOOK, "identity": P_IDENTITY, "provenance": P_PROVENANCE,
            "b5a": P_B5A, "model_registry": P_REGISTRY, "imports": P_IMPORTS}


_LINE = re.compile(r"ITF-ANCHOR v1 (\w+) seq=(\d+) hash=([0-9a-f]{64}) utc=(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ) chk=([0-9a-f]{8})")


def _utc(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _chk(name, seq, h, utc):
    return hashlib.sha256(f"{name}|{seq}|{h}|{utc}".encode("utf-8")).hexdigest()[:8]


def export_line(a):
    """Рядок для копіювання поза машину; chk ловить описки при ручному перенесенні."""
    utc = _utc(a["ts"])
    return f"ITF-ANCHOR v1 {a['ledger']} seq={a['seq']} hash={a['hash']} utc={utc} chk={_chk(a['ledger'], a['seq'], a['hash'], utc)}"


def parse_lines(text):
    """Знаходить якорі в довільному тексті. -> (якорі, кількість рядків ITF-ANCHOR із хибною контрольною сумою)."""
    out, bad = [], 0
    for line in str(text).splitlines():
        for m in _LINE.finditer(line):
            name, seq, h, utc, chk = m.groups()
            if chk != _chk(name, int(seq), h, utc):
                bad += 1
                continue
            ts = calendar.timegm(time.strptime(utc, "%Y-%m-%dT%H:%M:%SZ"))
            out.append({"ledger": name, "seq": int(seq), "hash": h, "ts": float(ts)})
    return out, bad


# ---------- локальний файл якорів ----------
def _aid(rec):
    return hashlib.sha256(_ledger._canon({k: v for k, v in rec.items() if k != "id"}).encode("utf-8")).hexdigest()


def read_local(path=None):
    """-> (якорі, повідомлення про пошкодження або None). Власний ланцюг: кожен запис містить id попереднього."""
    path = path or ANCHOR_FILE
    if not os.path.exists(path):
        return [], None
    out, prev = [], "0" * 64
    with open(path, encoding="utf-8") as f:
        for i, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                return out, f"anchors.jsonl, рядок {i}: пошкоджений JSON"
            if r.get("prev") != prev or _aid(r) != r.get("id"):
                return out, f"anchors.jsonl, запис {i}: ланцюг якорів порушено (файл змінено)"
            prev = r["id"]
            out.append(r)
    return out, None


def _append_local(rec, path=None):
    path = path or ANCHOR_FILE
    old, err = read_local(path)
    if err:
        raise ValueError(err)
    rec = dict(rec, prev=old[-1]["id"] if old else "0" * 64)
    rec["id"] = _aid(rec)
    with open(path, "a", encoding="utf-8", newline=chr(10)) as f:
        f.write(_ledger._canon(rec) + chr(10))
        f.flush()
        os.fsync(f.fileno())
    return rec


# ---------- створення ----------
def head(name, path=None):
    """-> (запис-якір без підпису | None, повідомлення). Журнал має бути цілим, інакше якір не створюється: порушену історію не фіксуємо."""
    path = path or ledgers()[name]
    try:
        if _ledger.torn_tail(path):
            return None, "журнал має обірваний останній запис (аварійне завершення): спершу відновлення (qa-recover для b5a), якір не створено"
        recs = _ledger.read_ledger(path)
    except ValueError as e:
        return None, "журнал пошкоджено, якір не створено: " + str(e)
    if not recs:
        return None, "журнал порожній або відсутній"
    ok, msg = _ledger.verify_ledger(recs)
    if not ok:
        return None, "журнал пошкоджено, якір не створено: " + msg
    return {"ledger": name, "seq": len(recs), "hash": recs[-1]["hash"], "last_rec_ts": recs[-1]["ts"]}, msg


def make(name, path=None, anchors_path=None, now=None):
    """Створює локальний якір, якщо з'явились записи після попереднього. -> (якір | None, повідомлення)."""
    h, msg = head(name, path)
    if h is None:
        return None, msg
    old, err = read_local(anchors_path)
    if err:
        return None, err
    last = [a for a in old if a["ledger"] == name]
    if last and last[-1]["seq"] == h["seq"] and last[-1]["hash"] == h["hash"]:
        return None, f"нових записів після якоря №{h['seq']} немає"
    rec = _append_local({"v": 1, "ledger": name, "seq": h["seq"], "hash": h["hash"], "ts": time.time() if now is None else now}, anchors_path)
    return rec, "якір створено"


# ---------- RFC 3161 (опційно) ----------
_SHA256_OID = bytes([0x06, 0x09, 0x60, 0x86, 0x48, 0x01, 0x65, 0x03, 0x04, 0x02, 0x01])


def _der(tag, body):
    n = len(body)
    ln = bytes([n]) if n < 128 else (bytes([0x81, n]) if n < 256 else bytes([0x82, n >> 8, n & 255]))
    return bytes([tag]) + ln + body


def tsa_digest(a):
    return hashlib.sha256(f"{a['ledger']}|{a['seq']}|{a['hash']}|{_utc(a['ts'])}".encode("utf-8")).digest()


def tsa_request(digest, nonce=None):
    """TimeStampReq (RFC 3161): SHA-256 відбиток, certReq=true. Нічого, крім відбитка, не передається."""
    nonce = os.urandom(8) if nonce is None else nonce
    imprint = _der(0x30, _der(0x30, _SHA256_OID + b"\x05\x00") + _der(0x04, digest))
    return _der(0x30, b"\x02\x01\x01" + imprint + _der(0x02, b"\x00" + nonce) + b"\x01\x01\xff")


def tsa_inspect(token):
    """Читає з відповіді служби часу відбиток і час генерації. Підпис НЕ перевіряється. -> (digest_hex | None, gen_time | None)."""
    i = token.find(_SHA256_OID + b"\x05\x00\x04\x20")
    dg = token[i + len(_SHA256_OID) + 4: i + len(_SHA256_OID) + 36].hex() if i >= 0 else None
    m = re.search(rb"\x18[\x0d-\x20](\d{12,14}(?:\.\d+)?Z)", token[i if i >= 0 else 0:])
    return dg, (m.group(1).decode() if m else None)


def tsa_submit(url, a, timeout=30):
    """Надсилає запит на безкоштовну службу часу (опційно). -> (шлях до токена | None, повідомлення). Мережа лише тут."""
    import urllib.request, urllib.error
    d = tsa_digest(a)
    req = urllib.request.Request(url, data=tsa_request(d), headers={"Content-Type": "application/timestamp-query", "Accept": "application/timestamp-reply"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            token = r.read()
    except (urllib.error.URLError, OSError) as e:
        return None, f"служба часу недоступна: {getattr(e, 'reason', e)}"
    dg, gen = tsa_inspect(token)
    if dg != d.hex():
        return None, "відповідь служби часу не містить нашого відбитка"
    os.makedirs(TOKEN_DIR, exist_ok=True)
    path = os.path.join(TOKEN_DIR, f"{a['ledger']}_{a['seq']}.tsr")
    with open(path, "wb") as f:
        f.write(token)
    return path, f"токен збережено, час служби {gen}, відбиток {d.hex()} (підпис не перевірено, див. docs/LEDGER_INTEGRITY.md)"


_SENDER = [None]          # відправник Telegram підключає верхній шар (cli): якір — нижній шар (його читає expguard) і не імпортує інтеграції


def send_telegram(lines):
    if _SENDER[0] is None:
        return False, "відправник Telegram не підключено (команда запущена не через cli)"
    return _SENDER[0](lines)


# ---------- перевірка ----------
def verify(name, recs, anchors):
    """recs — записи журналу; anchors — якорі (локальні й зовнішні разом). -> (ok, [повідомлення], {"anchored_seq", "unanchored"})."""
    mine = sorted((a for a in anchors if a["ledger"] == name), key=lambda a: a["seq"])
    msgs, ok = [], True
    ch_ok, ch_msg = _ledger.verify_ledger(recs)
    if not ch_ok:
        ok = False
        msgs.append("CHAIN_BROKEN: " + ch_msg)
    top = 0
    for a in mine:
        if len(recs) < a["seq"]:
            ok = False
            msgs.append(f"TRUNCATED: якір №{a['seq']} ({_utc(a['ts'])}), а в журналі лише {len(recs)} записів: хвіст відрізано, зникло {a['seq'] - len(recs)}")
        elif recs[a["seq"] - 1]["hash"] != a["hash"]:
            ok = False
            msgs.append(f"REWRITTEN: хеш запису №{a['seq']} не збігається з якорем від {_utc(a['ts'])}: історію до цього запису змінено")
        else:
            top = max(top, a["seq"])
    un = len(recs) - top
    if mine and not msgs:
        msgs.append(f"якорі збігаються: найновіший №{top}")
    if not mine:
        msgs.append("якорів цього журналу немає: захисту від відрізання хвоста й переписування немає (ledger-anchor)")
    elif un:
        msgs.append(f"незахищений хвіст: {un} записів після останнього якоря (до наступного якоря їх можна видалити непомітно)")
    return ok, msgs, {"anchored_seq": top, "unanchored": un}


def collect(extra_files=(), local_path=None):
    """Локальні + зовнішні якорі. -> (якорі, зовнішніх, попередження)."""
    anchors, warns = [], []
    local, err = read_local(local_path)
    if err:
        warns.append(err)
    anchors += local
    ext = 0
    for fp in extra_files:
        try:
            with open(fp, encoding="utf-8", errors="replace") as f:
                got, bad = parse_lines(f.read())
        except OSError as e:
            warns.append(f"{fp}: {e}")
            continue
        if bad:
            warns.append(f"{fp}: {bad} рядків ITF-ANCHOR із хибною контрольною сумою (описка при копіюванні) проігноровано")
        anchors += got
        ext += len(got)
    return anchors, ext, warns


def check(name, path=None, extra_files=(), local_path=None):
    """Один виклик для команд: -> (ok, текст). Обірваний останній запис або пошкоджений JSON — провал перевірки, а не traceback."""
    p = path or ledgers()[name]
    try:
        torn = _ledger.torn_tail(p)
        recs = _ledger.read_ledger(p) if not torn else None
    except ValueError as e:
        return False, f"[{name}] CORRUPT: {e}"
    if torn:
        return False, f"[{name}] TORN_TAIL: обірваний останній запис ({len(torn)} байт) — аварійне завершення запису; відновлення: qa-recover (b5a) або вручну з копії"
    anchors, ext, warns = collect(extra_files, local_path)
    ok, msgs, info = verify(name, recs, anchors)
    lines = [f"[{name}] " + m for m in msgs] + [f"[{name}] ⚠ {w}" for w in warns]
    if not extra_files:
        lines.append(f"[{name}] зовнішніх якорів не подано (--anchors файл): перевірено лише проти локального файлу, який можна змінити разом із журналом")
    return ok and not any("ланцюг якорів порушено" in w or "пошкоджений JSON" in w for w in warns), "\n".join(lines)


def unanchored(name, path=None, local_path=None):
    recs = _ledger.read_ledger(path or ledgers()[name])
    anchors, _ = read_local(local_path)
    top = max([a["seq"] for a in anchors if a["ledger"] == name and a["seq"] <= len(recs) and recs[a["seq"] - 1]["hash"] == a["hash"]] or [0])
    return len(recs) - top


# ---------- команди ----------
def anchor_cmd(a):
    names = a.ledger or [n for n, p in ledgers().items() if os.path.exists(p)]
    lines, made = [], 0
    for n in names:
        if n not in ledgers():
            raise SystemExit(f"Невідомий журнал {n}: {', '.join(ledgers())}")
        rec, msg = make(n)
        if rec is None:
            print(f"[{n}] {msg}")
            continue
        made += 1
        line = export_line(rec)
        lines.append(line)
        print(line)
        if a.tsa:
            path, m = tsa_submit(a.tsa, rec)
            print(f"[{n}] RFC 3161: {m}")
    if lines:
        print("Скопіюй рядки вище ПОЗА цю машину (лист собі, нотатки в телефоні, месенджер). Лише так вони захищають від переписування файлів тут.")
        if a.telegram:
            ok, why = send_telegram(lines)
            print("Telegram: " + ("надіслано" if ok else f"НЕ надіслано: {why}"))
    elif not made:
        print("Нових записів для якоря немає.")


def ledger_verify_cmd(a):
    bad = 0
    names = [n for n, p in ledgers().items() if os.path.exists(p)]
    anchors, _, _ = collect(a.anchors or ())
    for n in sorted({x["ledger"] for x in anchors} | set(names)):
        if n not in ledgers():
            continue
        ok, text = check(n, None, a.anchors or ())
        print(text)
        bad += 0 if ok else 1
    if not names and not anchors:
        print("Журналів і якорів немає.")
    if bad:
        raise SystemExit(f"ПЕРЕВІРКА НЕ ПРОЙДЕНА: проблемних журналів {bad}. Порядок дій: docs/LEDGER_INTEGRITY.md")
    print("OK")

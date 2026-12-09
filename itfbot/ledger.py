"""Журнал лише для дописування з ланцюгом SHA-256 (match_xref.jsonl). Нижній шар: лише stdlib."""
import hashlib, json, os, time

from .util import journal_lock

GENESIS = "0" * 64
TS_BACKSTEP_S = 300          # допустиме відставання часу запису від попереднього (збій годинника, NTP); більше = запис «заднім числом»


def _canon(d):
    return json.dumps(d, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _hash(rec):
    body = {k: v for k, v in rec.items() if k != "hash"}
    return hashlib.sha256((rec["prev"] + _canon(body)).encode("utf-8")).hexdigest()


def read_ledger(path):
    if not os.path.exists(path):
        return []
    out = []
    with open(path, encoding="utf-8") as f:
        for i, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except ValueError:
                raise ValueError(f"рядок {i}: пошкоджений JSON")
    return out


def verify_ledger(recs):
    """-> (ok, повідомлення). Перевіряє ланцюг хешів і послідовність номерів."""
    prev = GENESIS
    prev_ts = None
    for i, r in enumerate(recs, 1):
        if r.get("seq") != i:
            return False, f"запис {i}: номер {r.get('seq')} замість {i} (рядок видалено або вставлено)"
        if r.get("prev") != prev:
            return False, f"запис {i}: розрив ланцюга (попередній запис змінено або видалено)"
        if _hash(r) != r.get("hash"):
            return False, f"запис {i}: вміст змінено після запису"
        ts = r.get("ts")
        if isinstance(ts, (int, float)):
            if prev_ts is not None and ts < prev_ts - TS_BACKSTEP_S:
                return False, f"запис {i}: час запису {ts:.0f} раніше за попередній {prev_ts:.0f} більш ніж на {TS_BACKSTEP_S} с (запис заднім числом)"
            prev_ts = max(prev_ts, ts) if prev_ts is not None else ts
        prev = r["hash"]
    return True, f"ланцюг цілий, записів: {len(recs)}, головний хеш {prev[:16]}"


def torn_tail(path):
    """-> байти обірваного останнього рядка або b"". append_record завжди закінчує запис символом \n, тож файл без \n у кінці =
    аварійно перерваний запис (збій живлення, kill посеред write). Такий хвіст не читається як запис і не видаляється мовчки."""
    if not os.path.exists(path):
        return b""
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        if size == 0:
            return b""
        back = min(size, 1 << 20)
        f.seek(size - back)
        tail = f.read()
    if tail.endswith(b"\n"):
        return b""
    i = tail.rfind(b"\n")
    if i < 0 and back < size:
        raise ValueError("останній рядок журналу довший за 1 МБ: перевір файл вручну")
    return tail[i + 1:]


def append_record(path, rtype, data, now=None):
    """Дописує запис під блокуванням файлу (journal_lock): читання ланцюга й дописування — одна операція, інакше два процеси
    пишуть однакові seq/prev, і verify_ledger падає назавжди."""
    with journal_lock(path):
        if torn_tail(path):
            raise ValueError("журнал має обірваний останній запис (аварійне завершення), дописування зупинено: потрібне явне відновлення")
        recs = read_ledger(path)
        ok, msg = verify_ledger(recs)
        if not ok:
            raise ValueError("журнал пошкоджений, дописування зупинено: " + msg)
        rec = {"seq": len(recs) + 1, "type": rtype, "ts": time.time() if now is None else now,
               "prev": recs[-1]["hash"] if recs else GENESIS, "data": data}
        rec["hash"] = _hash(rec)
        with open(path, "a", encoding="utf-8", newline=chr(10)) as f:
            f.write(_canon(rec) + chr(10))
            f.flush()
            os.fsync(f.fileno())
        return rec

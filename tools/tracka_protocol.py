#!/usr/bin/env python3
"""Остаточний протокол контуру A після обов'язкового прогону K1′ (docs/TRACK_A_COVERAGE_RUN.md, «Після прогону»).

  python tools/tracka_protocol.py apply ШЛЯХ/coverage_k1prime.json            # показати, що зміниться
  python tools/tracka_protocol.py apply ШЛЯХ/coverage_k1prime.json --write    # записати в docs/TRACK_A_PROTOCOL.md
  python tools/tracka_protocol.py check                                       # перевірка перед хешуванням і перед qa-start

apply — переносить `protocol_block` прогону в блок ```json protocol```. Перед цим перевіряє:
  - вердикт прогону PASSED (K5_RAISE_MINIMUMS і FAIL не переносяться: це рішення власника, а не механічний крок);
  - заголовок прогону = зафіксованому до прогону (SHA coverage_sim.py, quality.py, qstats.py, дизайну, розподілу; зерна k1prime);
  - блок для протоколу узгоджений із заголовком і з вибором методів (selection), методи — лише з quality.DECISION_METHODS;
  - result_sha256, перерахований із вмісту файлу, = записаному (вміст не змінено після прогону);
  - поточні coverage_sim.py, quality.py, qstats.py = зафіксованим (побайтно або з точністю до кінців рядків).
  Змінюються лише поля methods, methods_status і coverage_check; решта параметрів і текст протоколу — без змін.

check — та сама перевірка протоколу, що робить qa-report (quality.load_protocol: затверджені параметри = quality.APPROVED,
методи аналітичні), умова coverage_ok з quality.compute, плюс те, чого qa-report не робить: SHA quality.py і qstats.py,
записані в coverage_check, мусять збігатися з поточними файлами й із зафіксованими до прогону. Текст, позначений як
«ЧЕРНЕТКА», не проходить. Друкує SHA-256 файлу протоколу для `qa-start --protocol-sha256`.

Мережі не потрібно; нічого не запускає; пише лише файл протоколу і лише з --write.
"""
import argparse, hashlib, json, os, re, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from itfbot import qstats as Q, quality as QL   # noqa: E402

# Зафіксовано до прогону (docs/TRACK_A_COVERAGE_RUN.md, таблиця «Зафіксовано до прогону»)
FIXED = {"tool": "77cb707a3d28a4e9884e778d62f86474e803d9cfbd7bb990bd4142647f32f4a3",
         "quality": "85874adda2c29eb913e4b12663bacfdf916e174b6d486deeb24ef774bff9fac3",
         "qstats": "118b8b42c99508c102ea9520d622ab2466edf409fecb0c94a234ffbb7a8e660b",
         "hist": "0084e7c8a13805519c91c15784fafcfa6b1cc03cce510411794380ace023b639",
         "allocation": "b6da46ed662d066b58b21dc93e42fa5b98fcbcc8f25fe5e3dcb2cfcf7ba63352"}
SEED, SEED_TAG = 20261116, "k1prime"
BLOCK_RE = re.compile(r"```json protocol\s*\n(.*?)\n```", re.S)        # той самий вираз, що в quality.load_protocol
DRAFT_MARK = "ЧЕРНЕТКА"


class ProtocolError(Exception):
    pass


def component_paths():
    return {"tool": os.path.join(ROOT, "tools", "coverage_sim.py"), "quality": QL.__file__, "qstats": Q.__file__}


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def match_fixed(path, expected):
    """-> 'bytes' | 'eol' (збіг лише після приведення кінців рядків до CRLF, як у зафіксованих файлах) | None."""
    with open(path, "rb") as f:
        b = f.read()
    if _sha(b) == expected:
        return "bytes"
    if _sha(b.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")) == expected:
        return "eol"
    return None


def components_problems():
    out = []
    for k, p in component_paths().items():
        if match_fixed(p, FIXED[k]) is None:
            out.append(f"{os.path.relpath(p, ROOT)}: поточний SHA ≠ зафіксованому до прогону {FIXED[k][:16]}… (файл змінено)")
    return out


def _int_keys(o):
    """JSON перетворює цілі ключі (перегляди 8/12/24/36) на рядки, а sort_keys упорядковує рядки інакше, ніж числа:
    для перерахунку result_sha256 ключі-цілі повертаються до int, як у пам'яті coverage_sim під час прогону."""
    if isinstance(o, dict):
        return {(int(k) if isinstance(k, str) and re.fullmatch(r"-?\d+", k) else k): _int_keys(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_int_keys(x) for x in o]
    return o


def result_sha256(res):
    """Перерахунок детермінованого result_sha256 так само, як coverage_sim.run_all: без protocol_block, часу, тривалості,
    версії Python і платформи. Збіг із записаним доводить, що вміст результату не змінювався після прогону."""
    det = {k: v for k, v in res.items() if k not in ("protocol_block", "finished_utc", "elapsed_s")}
    det["head"] = {k: v for k, v in (res.get("head") or {}).items() if k not in ("python", "platform")}
    return _sha(json.dumps(_int_keys(det), sort_keys=True, ensure_ascii=False, default=str).encode("utf-8"))


def validate_result(res):
    """Перевірка coverage_k1prime.json. -> (вердикт, protocol_block); ProtocolError, якщо переносити не можна."""
    probs = []
    head, pb = res.get("head") or {}, res.get("protocol_block") or {}
    cc, meth = pb.get("coverage_check") or {}, pb.get("methods") or {}
    for k in ("tool", "quality", "qstats", "hist", "allocation"):
        if head.get(k + "_sha256") != FIXED[k]:
            probs.append(f"заголовок прогону: {k}_sha256 {str(head.get(k + '_sha256'))[:16]}… ≠ зафіксованому {FIXED[k][:16]}…")
    if (head.get("seed"), head.get("seed_tag")) != (SEED, SEED_TAG):
        probs.append(f"зерна прогону {head.get('seed')}|{head.get('seed_tag')} ≠ {SEED}|{SEED_TAG}")
    for k in ("tool", "quality", "qstats", "hist"):
        if cc.get(k + "_sha256") != head.get(k + "_sha256"):
            probs.append(f"protocol_block.coverage_check.{k}_sha256 не збігається із заголовком прогону")
    verdict = res.get("verdict")
    if cc.get("verdict") != verdict or cc.get("passed") is not (verdict == "PASSED"):
        probs.append("protocol_block.coverage_check: verdict/passed не узгоджені з вердиктом прогону")
    if not re.fullmatch(r"[0-9a-f]{64}", str(cc.get("result_sha256") or "")):
        probs.append("protocol_block.coverage_check.result_sha256 відсутній або не SHA-256")
    else:
        try:
            rs = result_sha256(res)
        except TypeError as e:
            rs = f"не обчислюється ({e})"
        if rs != cc["result_sha256"]:
            probs.append(f"result_sha256 вмісту {rs[:16]}… ≠ записаного {cc['result_sha256'][:16]}… (результат змінено після прогону)")
    if set(meth) != set(QL.CRITERIA):
        probs.append(f"методи задано не для всіх критеріїв {sorted(QL.CRITERIA)}: {sorted(meth)}")
    sel = res.get("selection") or {}
    for c in QL.CRITERIA:
        if meth.get(c) not in QL.DECISION_METHODS:
            probs.append(f"метод {c} = {meth.get(c)!r} не з quality.DECISION_METHODS")
        elif (sel.get(c) or {}).get("method") != meth.get(c):
            probs.append(f"метод {c} у блоці ≠ вибору прогону (selection)")
    probs += components_problems()
    if probs:
        raise ProtocolError("результат прогону не можна переносити:\n  - " + "\n  - ".join(probs))
    if verdict != "PASSED":
        raise ProtocolError(f"вердикт прогону {verdict}: у протокол не переноситься. K5_RAISE_MINIMUMS — рішення власника про "
                            "підвищення мінімумів; FAIL — NOT READY (docs/TRACK_A_COVERAGE_RUN.md, «Звіт»)")
    return verdict, pb


def _read(path):
    with open(path, "rb") as f:
        b = f.read()
    text = b.decode("utf-8")
    m = BLOCK_RE.search(text)
    if not m:
        raise ProtocolError("у протоколі немає блоку ```json protocol```")
    return b, text, m


def format_block(prm, nl, tail):
    """Той самий вигляд, що в чинному протоколі: ключ на рядок, відступ 2, значення — json.dumps без екранування кирилиці."""
    lines = [f"  {json.dumps(k, ensure_ascii=False)}: {json.dumps(v, ensure_ascii=False)}" for k, v in prm.items()]
    return "{" + nl + ("," + nl).join(lines) + nl + "}" + tail


def apply(result_path, protocol_path=None, write=False, out=print):
    p = protocol_path or QL.PROTOCOL_FILE
    with open(result_path, encoding="utf-8") as f:
        res = json.load(f)
    verdict, pb = validate_result(res)
    _, text, m = _read(p)
    old = m.group(1)
    nl = "\r\n" if "\r\n" in text else "\n"
    tail = "\r" if old.endswith("\r") else ""
    prm = json.loads(old)
    cc = pb["coverage_check"]
    prm["methods"] = {c: pb["methods"][c] for c in QL.CRITERIA}
    prm["methods_status"] = f"остаточні: обов'язковий прогін K1′, правило K4 (вердикт {verdict}, result_sha256 {cc['result_sha256'][:16]}…)"
    prm["coverage_check"] = cc
    new = format_block(prm, nl, tail)
    new_text = text[:m.start(1)] + new + text[m.end(1):]
    out("Блок протоколу після перенесення:\n" + new.replace("\r", ""))
    if write:
        tmp = p + ".tmp"
        with open(tmp, "wb") as f:
            f.write(new_text.encode("utf-8"))
        os.replace(tmp, p)
        out(f"записано: {p}")
        out("Далі: прибрати з тексту протоколу позначку «ЧЕРНЕТКА» й рядок стану, потім `tracka_protocol.py check`.")
    else:
        out("(без --write нічого не записано)")
    return new_text


def check(protocol_path=None):
    """-> {ok, sha256, problems, methods, coverage_check}. Нічого не пише."""
    p = protocol_path or QL.PROTOCOL_FILE
    b, text, _ = _read(p)
    sha = _sha(b)
    probs, prm = [], {}
    try:
        prm = QL.load_protocol({"protocol_sha256": sha}, p)
    except QL.ReportError as e:
        probs.append(f"qa-report відхилить протокол: {e}")
    cov = prm.get("coverage_check") or {}
    if not (cov.get("passed") is True and all(cov.get(k) for k in ("tool_sha256", "qstats_sha256", "hist_sha256", "result_sha256"))):
        probs.append("coverage_check не пройдено: qa-report дасть лише UNDETERMINED (обов'язковий прогін K1′ не перенесено)")
    else:
        for k in ("tool", "quality", "qstats", "hist"):
            if cov.get(k + "_sha256") != FIXED[k]:
                probs.append(f"coverage_check.{k}_sha256 ≠ зафіксованому до прогону {FIXED[k][:16]}…")
        probs += components_problems()
    if DRAFT_MARK in text:
        probs.append(f"текст протоколу ще позначено як «{DRAFT_MARK}»: остаточна версія не хешується з цією позначкою")
    return {"ok": not probs, "sha256": sha, "problems": probs, "methods": prm.get("methods"), "coverage_check": cov or None}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    pa = sub.add_parser("apply", help="перенести protocol_block прогону K1′ у протокол")
    pa.add_argument("result", help="coverage_k1prime.json")
    pa.add_argument("--protocol")
    pa.add_argument("--write", action="store_true")
    pc = sub.add_parser("check", help="перевірка протоколу перед хешуванням і qa-start")
    pc.add_argument("--protocol")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    try:
        if a.cmd == "apply":
            apply(a.result, a.protocol, a.write)
            return 0
        r = check(a.protocol)
    except (ProtocolError, OSError, ValueError) as e:
        print(f"ВІДМОВА: {e}")
        return 1
    print(f"SHA-256 протоколу: {r['sha256']}")
    if r["ok"]:
        print("OK: протокол готовий до хешування; SHA вище — для qa-start --protocol-sha256 (лише за окремим дозволом)")
        return 0
    print("НЕ ГОТОВИЙ:\n  - " + "\n  - ".join(r["problems"]))
    return 1


if __name__ == "__main__":
    sys.exit(main())

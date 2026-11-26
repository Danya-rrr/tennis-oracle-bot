#!/usr/bin/env python3
"""Перехресна перебудова моделі Windows <-> VPS без реєстру (умова 7 допуску до qa-start; план §12, «Відтворюваність»).

Навіщо окремий інструмент: `model-verify --rebuild M0` потребує зареєстрованої M0, а реєстрація — це стан контуру A, який до
рішення власника не створюється. Цей інструмент робить ту саму перевірку, що й modelreg.rebuild_check для M0, нічого не
реєструючи:
  1. data/ мусять побайтно збігатися з маніфестом B3 (дані M0, docs/audit/b3_data_manifest.sha256.txt); інакше перебудова
     не має сенсу (DATA_MISMATCH);
  2. model.json і dq.json перебудовуються з тими самими параметрами, що й робоча модель (64 / 0.75), у тимчасову теку
     поза проєктом;
  3. канонічний SHA перебудованої моделі порівнюється з контрольним 87bb28f3… (RA3, канонізація ensure_ascii=True);
     перебудовані файли — з поточними model.json / dq.json (provenance.model_equivalent).

Нічого не пише в проєкт: ні реєстру, ні заморожування, ні стану експерименту; model.json і dq.json не змінюються.
Мережі не потрібно. Вердикт MATCH (код 0) — канонічний SHA = контрольному; DIFFERENT, DATA_MISMATCH, NO_B3, FROZEN — код 1.
numeric_close у порівнянні з поточними файлами — довідково (різниця libm), умову 7 не виконує.

Якщо в data/ є щоденні імпорти поза B3 (на VPS — так), вердикт буде DATA_MISMATCH; тоді --data-dir вказує на окрему теку
лише з файлами B3 (копія 34 CSV з data/, поза проєктом). Розпізнавання імен (identity_log.jsonl, aliases.csv) береться з
проєкту, як у build; їх SHA пишуться в результат: різні на двох машинах -> різна модель за законних причин.

Запуск (на VPS — під тим самим замком, що й cron, щоб не збігтися з auto; пам'ять ≈ 1,1 ГБ, час ≈ 70–90 с):
  flock /tmp/itf.lock python3 tools/rebuild_crosscheck.py [--data-dir /tmp/b3data] --json /tmp/rebuild_check_vps.json
  python tools/rebuild_crosscheck.py --json %TEMP%\\rebuild_check_win.json          (Windows)
Умова 7 виконана, коли обидві машини дали MATCH; JSON обох запусків (runtime, SHA) додаються до звіту.
"""
import argparse, contextlib, io, json, os, shutil, sys, tempfile, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from itfbot import config, model, modelreg as R, provenance as P   # noqa: E402
from itfbot import expguard as G                                    # noqa: E402

CONTROL_CANONICAL = "87bb28f3d2a128b97bc6312bba39deedba2e3dc04d94cac0f4907148ab108dfd"   # план §11, RA3 (19.11.2026)
K, SCALE = 64.0, 0.75                                                                       # як робоча модель і rebuild_check


def _data_vs_b3(data_dir=None):
    b3 = R.b3_manifest()
    cur = {n: f["sha256"] for n, f in P.data_manifest(data_dir=data_dir)["files"].items()}
    if b3 is None:
        return None, cur
    diff = {"missing": sorted(set(b3) - set(cur)), "extra": sorted(set(cur) - set(b3)),
            "changed": sorted(n for n in set(b3) & set(cur) if b3[n] != cur[n])}
    return diff, cur


def check(data_dir=None, out=print):
    """-> dict з вердиктом. Нічого не пише в проєкт. data_dir — тека лише з файлами B3 (за замовчуванням data/)."""
    res = {"tool": "rebuild_crosscheck", "runtime": P.runtime_info(), "control_canonical_sha256": CONTROL_CANONICAL,
           "build_params": {"tendency_k": K, "shift_scale": SCALE}, "code_manifest_sha256": P.code_manifest()["sha256"]}
    fs = G.freeze_state()
    res["freeze"] = fs["status"]
    if fs["status"] != "OFF":
        res.update(verdict="FROZEN", reason="заморожування не OFF: build відмовить; спершу з'ясувати стан (model-verify)")
        return res
    diff, cur = _data_vs_b3(data_dir)
    res["data_dir"] = "data/" if data_dir is None else os.path.abspath(data_dir)
    res["data_files"] = len(cur)
    idl = P.data_manifest(data_dir=data_dir, identity=True)["identity_log"]
    res["identity"] = {"identity_log": idl, "aliases_sha256": P.file_fp(config.ALIASES_FILE)["sha256"]}
    if diff is None:
        res.update(verdict="NO_B3", reason="немає маніфесту B3 (docs/audit/b3_data_manifest.sha256.txt)")
        return res
    res["data_vs_b3"] = diff
    if any(diff.values()):
        res.update(verdict="DATA_MISMATCH", reason="data/ не збігаються з маніфестом B3: перебудова дала б іншу модель за "
                                                   "законних причин; спершу привести data/ до B3 або порівнювати знімки")
        return res
    td = tempfile.mkdtemp(prefix="itf_rebuild_check_")
    try:
        mp, dp = os.path.join(td, "model.json"), os.path.join(td, "dq.json")
        t = time.time()
        with contextlib.redirect_stdout(io.StringIO()):
            model.build(K, SCALE, model_path=mp, dq_path=dp, data_dir=data_dir)
        res["build_s"] = round(time.time() - t, 1)
        res["rebuilt"] = {"model_sha256": P.file_fp(mp)["sha256"], "model_canonical_sha256": P.canonical_sha(mp),
                          "dq_sha256": P.file_fp(dp)["sha256"]}
        res["vs_current"] = {
            "model": P.model_equivalent(mp, config.MODEL_FILE) if os.path.exists(config.MODEL_FILE) else "missing",
            "dq": P.model_equivalent(dp, config.DQ_FILE) if os.path.exists(config.DQ_FILE) else "missing"}
    finally:
        shutil.rmtree(td, ignore_errors=True)
    ok = res["rebuilt"]["model_canonical_sha256"] == CONTROL_CANONICAL
    res["verdict"] = "MATCH" if ok else "DIFFERENT"
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", help="куди записати результат (поза проєктом)")
    ap.add_argument("--data-dir", help="тека лише з файлами B3 (якщо в data/ є щоденні імпорти)")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    if a.json:
        jp = os.path.realpath(a.json)
        if os.path.commonpath([jp, os.path.realpath(config.HERE)]) == os.path.realpath(config.HERE):
            raise SystemExit("--json: результат пишеться поза проєктом (це стан, а не код)")
    res = check(a.data_dir)
    print(f"вердикт: {res['verdict']}" + (f" — {res['reason']}" if res.get("reason") else ""))
    if "rebuilt" in res:
        print(f"  канонічний SHA перебудови {res['rebuilt']['model_canonical_sha256']}")
        print(f"  контрольний               {CONTROL_CANONICAL}")
        print(f"  проти поточних файлів: model — {res['vs_current']['model']}, dq — {res['vs_current']['dq']}; збірка {res['build_s']} с")
    if res.get("data_vs_b3") and any(res["data_vs_b3"].values()):
        d = res["data_vs_b3"]
        print(f"  розбіжність з B3: змінено {len(d['changed'])}, бракує {len(d['missing'])}, зайві {len(d['extra'])} {d['extra'][:5]}")
    print(f"  платформа {res['runtime']['platform']}, Python {res['runtime']['python']}")
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=1, sort_keys=True)
    return 0 if res["verdict"] == "MATCH" else 1


if __name__ == "__main__":
    sys.exit(main())

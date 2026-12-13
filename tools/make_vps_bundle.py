#!/usr/bin/env python3
"""Комплект для VPS (docs/DEPLOY.md): код, стан і скрипт встановлення в одній теці поза проєктом.

  python tools/make_vps_bundle.py ВИХІДНА_ТЕКА [--code-only]

Створює:
  itf_bot_code.tar        itf_bot.py, itfbot/, tools/, tests/, docs/, CLAUDE.md, spec.md, .gitignore, pytest.ini (без __pycache__)
  itf_bot_state.tar.gz    data/ (*.csv і .sol_players.json), model.json, dq.json, журнали й кеші з кореня (без --code-only)
  vps_bot.sh              копія tools/vps_bot.sh (setup / update / cron / check / status)
  README_VPS.md           копія docs/DEPLOY.md
  SHA256SUMS
Ключі (.apify_token, .telegram_token, .telegram_chat, .oddspapi_key, .cito_key, .env) у комплект не потрапляють НІКОЛИ: шляхи до них
відкидаються явно, навіть якщо їх додати до переліку. Лише stdlib.
"""
import argparse, hashlib, io, os, sys, tarfile, tempfile
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CODE = ["itf_bot.py", "itfbot", "tools", "tests", "docs", "CLAUDE.md", "spec.md", ".gitignore", "pytest.ini"]
STATE_FILES = ["model.json", "dq.json", "odds_history.csv", "predictions.csv", "core_log.csv", "core_runs.csv", "positions.csv",
               "aliases.csv", "name_links.csv", "research.csv", "research_add*.csv", "betclic_odds.csv",
               "odds_oddspapi.csv", "odds_oddspapi_refs.csv", "oddspapi_watch.json", "oddspapi_fixtures.json", "dq.json.prev",
               "data/*.csv", "data/junior/*.csv", "data/.sol_players.json", "data/.fs_seen",
               "data/.cito_state.json", "data/.apify_coverage.json",
               "oddspapi_markets.json", "oddspapi_usage.json", "match_xref.jsonl", "schedule.json"]
SECRETS = {".apify_token", ".telegram_token", ".telegram_chat", ".oddspapi_key", ".cito_key", ".env"}
ARCHIVE = ["data/*_raw*.json", "data/sol_fs_*.json", "odds_oddspapi.csv.*.bak", "odds_oddspapi_refs.csv.*.bak"]


def _skip(ti):
    if ti.name == "tools/vps_bot.sh":
        return None
    base = os.path.basename(ti.name)
    if not (ti.isfile() or ti.isdir()) or base.lower() in SECRETS or base == "__pycache__":
        return None
    if base.endswith((".pyc", ".tmp", ".lock", ".part")):
        return None
    return ti


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def state_files(full: bool = False) -> list[Path]:
    root = Path(ROOT)
    paths = set()
    for pattern in STATE_FILES + (ARCHIVE if full else []):
        for path in root.glob(pattern):
            rel = path.relative_to(root)
            if any(part.lower() in SECRETS for part in rel.parts):
                continue
            if path.resolve() != root.resolve() / rel:
                raise ValueError(f"Посилання у стані: {rel}")
            if path.is_file():
                paths.add(rel)
    return sorted(paths)


def save_state(destination: str, full: bool = False) -> None:
    """Не підміняємо справну копію у разі помилки запису або зміни входів."""
    root = Path(ROOT)

    def inventory() -> dict:
        return {p: ((root / p).stat().st_mtime_ns, (root / p).stat().st_size) for p in state_files(full)}

    files = inventory()
    if full and (Path("model.json") not in files or not any(p.match("data/*.csv") for p in files)):
        raise SystemExit("Немає моделі або бази для повної резервної копії.")
    with tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(destination))) as tmp:
        stage = os.path.join(tmp, "state.tgz")
        with tarfile.open(stage, "w:gz") as t:
            for path in files:
                t.add(root / path, arcname=path.as_posix(), recursive=False, filter=_skip)
        if files != inventory():
            raise SystemExit("Стан змінено під час копіювання. Повтори створення архіву.")
        with tarfile.open(stage, "r:gz") as t:
            if set(t.getnames()) != {p.as_posix() for p in files}:
                raise SystemExit("Неповний архів стану.")
        os.replace(stage, destination)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out")
    ap.add_argument("--backup", action="store_true", help="повна копія стану з придбаними відповідями, out — файл")
    ap.add_argument("--code-only", action="store_true", dest="code_only", help="лише код (для update)")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    out = os.path.abspath(a.out)
    if os.path.commonpath([out, ROOT]) == ROOT:
        sys.exit("Вихідна тека має бути поза проєктом (щоб комплект не потрапив у наступний комплект).")
    if a.backup:
        save_state(out, full=True)
        return 0
    os.makedirs(out, exist_ok=True)
    made = []
    p = os.path.join(out, "itf_bot_code.tar")
    with tarfile.open(p, "w") as t:
        for x in CODE:
            if os.path.exists(os.path.join(ROOT, x)):
                t.add(os.path.join(ROOT, x), arcname=x, filter=_skip)
        script = Path(ROOT, "tools", "vps_bot.sh")
        if script.resolve() != Path(ROOT).resolve() / "tools/vps_bot.sh":
            raise SystemExit("Посилання замість tools/vps_bot.sh")
        content = script.read_bytes().replace(b"\r\n", b"\n")
        info = tarfile.TarInfo("tools/vps_bot.sh")
        info.size, info.mode = len(content), 0o755
        t.addfile(info, io.BytesIO(content))
    made.append(p)
    if not a.code_only:
        p = os.path.join(out, "itf_bot_state.tar.gz")
        save_state(p)
        made.append(p)
    for src, dst in (("tools/vps_bot.sh", "vps_bot.sh"), ("docs/DEPLOY.md", "README_VPS.md")):
        d = os.path.join(out, dst)
        with open(os.path.join(ROOT, src), "rb") as f:
            data = f.read()
        if dst.endswith(".sh"):
            data = data.replace(b"\r\n", b"\n")                       # bash на Linux не терпить CRLF
        with open(d, "wb") as f:
            f.write(data)
        made.append(d)
    with open(os.path.join(out, "SHA256SUMS"), "w", encoding="utf-8", newline="\n") as f:
        for m in made:
            f.write(f"{sha(m)}  {os.path.basename(m)}\n")
    for m in made:
        print(f"{os.path.basename(m):24} {os.path.getsize(m) / 1e6:8.1f} МБ")
    print(f"Комплект: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

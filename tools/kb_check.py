#!/usr/bin/env python3
"""Перевірка бази знань docs/knowledge/ проти коду. Лише stdlib, дані й мережу не чіпає.

  python tools/kb_check.py            перевірити; код виходу 1, якщо є розбіжності
  python tools/kb_check.py --write    перегенерувати таблицю імпортів у DEPENDENCIES.md

Перевіряє: посилання ведуть у наявні файли; кожен модуль itfbot/ є в MODULE_MAP.md; таблиця імпортів збігається з кодом.
"""
import ast, glob, os, re, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KB = os.path.join(ROOT, "docs", "knowledge")
BEGIN, END = "<!-- imports:begin -->", "<!-- imports:end -->"


def modules():
    """{'core/match.py': шлях} для кожного модуля пакета, крім __init__/__main__."""
    out = {}
    for p in glob.glob(os.path.join(ROOT, "itfbot", "**", "*.py"), recursive=True):
        rel = os.path.relpath(p, os.path.join(ROOT, "itfbot")).replace(os.sep, "/")
        if not rel.endswith(("__init__.py", "__main__.py")):
            out[rel] = p
    return out


def imports():
    """{модуль: (прямі, відкладені)} — внутрішні імпорти пакета."""
    mods = modules()
    names = {m[:-3].replace("/", ".") for m in mods}
    out = {}
    for rel, path in sorted(mods.items()):
        name = rel[:-3].replace("/", ".")
        pkg = name.split(".")[:-1]
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        top = {id(n) for n in tree.body}
        found = (set(), set())
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom) and n.level:
                base = pkg[:len(pkg) - (n.level - 1)] + (n.module.split(".") if n.module else [])
                for a in n.names:
                    full = ".".join(base + [a.name])
                    tgt = full if full in names else ".".join(base)
                    if tgt in names and tgt != name:
                        found[0 if id(n) in top else 1].add(tgt)
        out[name] = (sorted(found[0]), sorted(found[1] - found[0]))
    return out


def import_table():
    rows = ["| Модуль | Прямі імпорти | Відкладені (всередині функцій) |", "|---|---|---|"]
    for name, (a, b) in imports().items():
        rows.append(f"| {name} | {', '.join(a) or '—'} | {', '.join(b) or '—'} |")
    return "\n".join(rows)


def _read(p):
    with open(p, encoding="utf-8") as f:
        return f.read().replace("\r\n", "\n")


def check():
    """-> список розбіжностей (порожній = усе збігається)."""
    bad = []
    docs = sorted(glob.glob(os.path.join(KB, "*.md"))) + [os.path.join(ROOT, "AGENTS.md")]
    for d in docs:
        text = _read(d)
        for link in re.findall(r"\]\(([^)\s]+)\)", text) + re.findall(r'click \w+ "([^"]+)"', text):
            if re.match(r"^[a-z]+:", link) or link.startswith("#"):
                continue
            if not os.path.exists(os.path.normpath(os.path.join(os.path.dirname(d), link.split("#")[0]))):
                bad.append(f"{os.path.basename(d)}: немає файлу {link}")
    listed = set(re.findall(r"\]\(\.\./\.\./itfbot/([^)#]+\.py)", _read(os.path.join(KB, "MODULE_MAP.md"))))
    bad += [f"MODULE_MAP.md: не описано itfbot/{m}" for m in sorted(set(modules()) - listed)]
    dep = _read(os.path.join(KB, "DEPENDENCIES.md"))
    cur = dep.split(BEGIN)[-1].split(END)[0].strip() if BEGIN in dep else ""
    if cur != import_table():
        bad.append("DEPENDENCIES.md: таблиця імпортів застаріла (python tools/kb_check.py --write)")
    return bad


def write():
    p = os.path.join(KB, "DEPENDENCIES.md")
    head, rest = _read(p).split(BEGIN)
    tail = rest.split(END)[1]
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(head + BEGIN + "\n" + import_table() + "\n" + END + tail)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    if "--write" in sys.argv:
        write()
    problems = check()
    print("\n".join(problems) if problems else "docs/knowledge відповідає коду")
    sys.exit(1 if problems else 0)

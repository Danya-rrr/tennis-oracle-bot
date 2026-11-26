"""Зіставлення імен: аліаси, пошук гравця в базі."""
import csv, difflib, os, sys

from .config import ALIASES_FILE
from .model import load_model


# ---------- оцінка ----------
def load_aliases():
    if not os.path.exists(ALIASES_FILE):
        return {}
    with open(ALIASES_FILE, newline="", encoding="utf-8") as f:
        return {r["alias"].strip().lower(): r["name"].strip() for r in csv.DictReader(f) if r.get("alias") and r.get("name")}


def append_alias(alias, target, path=None):
    """Єдиний записувач aliases.csv (план §3.10): під час експерименту лише за дозволом дії alias."""
    from . import expguard
    path = path or ALIASES_FILE
    expguard.guard_write("alias", path)
    new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["alias", "name"])
        w.writerow([alias, target])


def alias_cmd(a):
    elo, _, _ = load_model()
    target = resolve(a.name, elo, True)      # має існувати в базі точно
    append_alias(a.alias, target)
    print(f"Збережено: '{a.alias}' -> '{target}' ({elo.n[target]} матчів у базі)")


def resolve(name, elo, strict=False):
    """strict=True (для scan): тільки точний збіг імені (без урахування регістру). Ніколи не підставляє схожого гравця."""
    if name in elo.r:
        return name
    low = {k.lower(): k for k in elo.r}
    if name.lower() in low:
        return low[name.lower()]
    al = load_aliases()
    if name.lower() in al and al[name.lower()].lower() in low:
        return low[al[name.lower()].lower()]
    parts = name.lower().split()
    hints = [low[c] for c in difflib.get_close_matches(name.lower(), list(low), n=5, cutoff=0.6)]
    if parts:
        hints += [k for lk, k in low.items() if parts[-1] in lk and k not in hints][:5]
    if strict or not hints:
        sys.exit(f"'{name}' немає в базі. Схожі: {hints[:6] or 'нічого схожого'}. Шукай: find <прізвище>")
    best = hints[0]
    print(f"⚠ '{name}' не знайдено, беру '{best}' (інші: {hints[1:4]}). ПЕРЕВІР, чи це той гравець!")
    return best

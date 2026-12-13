"""Шлюз ідентичності матчу для живого потоку : кандидат із розкладу ↔ матч OddsPapi.

Суворіше за зіставлення за спільними словами імен (`oddspapi._op_find`: достатньо одного спільного слова на кожну сторону).
Рішення ухвалює `matchid.evaluate` (імена в будь-якому порядку, старт ±1 год, спільне місце турніру, стать, етап); цей модуль лише складає з нього чотири стани:

  EXACT      рівно один кандидат, імена збігаються повністю (з нормалізацією), час, турнір і стать не суперечать.
  VERIFIED   людина підтвердила збіг (`tools/xref_tool.py confirm`, запис рівня verified у match_xref.jsonl), і цей матч є серед кандидатів.
  AMBIGUOUS  кілька кандидатів, часткові імена (ініціали), немає часу чи турніру, можливе перенесення. Дані НЕ передаються далі;
             випадок пишеться в чергу ручної перевірки (match_xref, запис review).
  REJECTED   жоден матч не збігається. Виключається з рішень.

Далі за конвеєром (кефи, скринінг, Telegram, запис прогнозу) допускаються лише EXACT і VERIFIED. Нічого не вгадується: відсутній час чи турнір дає AMBIGUOUS, а не EXACT.
Журнал match_xref.jsonl пишеться лише для неоднозначних випадків і лише для дописування (ledger.py); помилка запису не ламає скринінг, але відображається в причинах.
"""
import hashlib

from . import matchid as M
from . import scope as S

EXACT, VERIFIED, AMBIGUOUS, REJECTED = "EXACT", "VERIFIED", "AMBIGUOUS", "REJECTED"
PASS_STATES = frozenset((EXACT, VERIFIED))
CATEGORY = "ITF Women"                       # фікстури OddsPapi вже відфільтровано за цією категорією
_RANK = {M.EXACT: 2, M.FUZZY: 1, M.NONE: 0}


def passes(state):
    """Чи допускається стан у кефи, скринінг, Telegram і рішення."""
    return state in PASS_STATES


def schedule_key(it_match_id, names, start_ts):
    """Стабільний ключ матчу з розкладу: (джерело, id). Flashscore matchId, якщо є; інакше хеш нормалізованих імен і доби старту."""
    if it_match_id:
        return "flashscore", str(it_match_id)
    n = sorted(M._fold_key(x) for x in names[0])          # стара згортка: ключ уже записаний у match_xref.jsonl
    raw = "|".join(n) + "|" + (str(int(start_ts // 86400)) if start_ts else "?")
    return "schedule", hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def _orientation(alt, f):
    """True, якщо перша гравчиня розкладу відповідає ДРУГІЙ гравчині фікстури (кефи треба поміняти місцями)."""
    rank = lambda r: M._REL_RANK[r]
    straight = min(rank(M.name_relation(alt[0], f["p1"])), rank(M.name_relation(alt[1], f["p2"])))
    cross = min(rank(M.name_relation(alt[0], f["p2"])), rank(M.name_relation(alt[1], f["p1"])))
    return cross > straight


def match_fixture(fixtures, names, start_ts, tournament, day=None, stage_flag=None, stage_texts=(), key=None, view=None, xref_path=None, record=True, now=None):
    """fixtures: [{id, p1, p2, ts, tname, day, draw}] (op["fx"]). names: [(p1, p2), ...] варіанти імен розкладу (повне ім'я з бази, потім як у розкладі).
    key: (джерело, id) розкладу для черги ручної перевірки. -> {state, fixture, swap, reasons, candidates, level}."""
    stage = S.classify_draw(True if stage_flag else None, tournament, *stage_texts)[0]
    descs = [M.make_desc(key[0] if key else "schedule", key[1] if key else "?", a, b, start_ts, tournament, CATEGORY, stage=stage) for a, b in names]
    exact, fuzzy, why_by = [], [], {}
    for f in fixtures:
        if day is not None and f.get("day") is not None and abs(f["day"] - day) > 1:
            continue
        fd = M.make_desc("oddspapi", f["id"], f["p1"], f["p2"], f.get("ts"), f.get("tname"), CATEGORY, stage=f.get("draw") or None)
        best, best_alt, best_why = M.NONE, None, []
        for d, alt in zip(descs, names):
            lvl, why = M.evaluate(d, fd)
            if _RANK[lvl] > _RANK[best]:
                best, best_alt, best_why = lvl, alt, why
        if best == M.EXACT and M.name_relation(f["p1"], f["p2"]) == "equal":
            best, best_why = M.FUZZY, ["неможливо встановити сторони матчу"]
        if best == M.EXACT:
            exact.append((f, best_alt))
        elif best == M.FUZZY:
            fuzzy.append((f, best_alt))
        why_by[f["id"]] = best_why
    out = {"state": REJECTED, "fixture": None, "swap": False, "reasons": [], "candidates": [f["id"] for f, _ in exact + fuzzy], "level": M.NONE}
    # ручне підтвердження
    verified = None
    if view is not None and key:
        uid, lvl = M.lookup(key[0], key[1], view=view)
        if lvl == M.VERIFIED:
            for f, alt in exact + fuzzy:
                if M.lookup("oddspapi", f["id"], view=view)[0] == uid:
                    verified = (f, alt)
                    break
    if verified is not None:
        if any(f["id"] != verified[0]["id"] for f, _ in exact):
            out.update(state=AMBIGUOUS, reasons=["підтверджений вручну матч суперечить точному збігу з іншим матчем"])
        else:
            f, alt = verified
            out.update(state=VERIFIED, fixture=f, swap=_orientation(alt, f), reasons=["підтверджено вручну (match_xref)"], level=M.VERIFIED)
        return _finish(out, fixtures, descs, key, xref_path, record, now, exact, fuzzy)
    if len(exact) == 1:
        f, alt = exact[0]
        out.update(state=EXACT, fixture=f, swap=_orientation(alt, f), reasons=["імена, старт (±1 год), турнір збігаються; кандидат один"], level=M.EXACT)
        return out
    if len(exact) > 1:
        out.update(state=AMBIGUOUS, reasons=[f"кілька точних кандидатів: {len(exact)}"])
    elif fuzzy:
        out.update(state=AMBIGUOUS, reasons=sorted({r for f, _ in fuzzy for r in why_by.get(f["id"], [])}) or ["недостатньо свідчень"], level=M.FUZZY)
    else:
        out.update(reasons=["жоден матч OddsPapi не збігається за гравчинями, часом і турніром"])
        return out
    return _finish(out, fixtures, descs, key, xref_path, record, now, exact, fuzzy)


def _finish(out, fixtures, descs, key, xref_path, record, now, exact, fuzzy):
    """Неоднозначні випадки йдуть у чергу ручної перевірки (match_xref, review). Помилка запису не ламає скринінг."""
    if out["state"] != AMBIGUOUS or not (record and key and descs):
        return out
    try:
        for f, _alt in exact + fuzzy:
            fd = M.make_desc("oddspapi", f["id"], f["p1"], f["p2"], f.get("ts"), f.get("tname"), CATEGORY, stage=f.get("draw") or None)
            M.register(fd, path=xref_path, now=now)
        r = M.register(descs[0], path=xref_path, now=now)
        out["review"] = r.get("action")
    except (OSError, ValueError) as e:
        out["reasons"] = list(out["reasons"]) + ["журнал match_xref недоступний: " + str(e)[:80]]
    return out

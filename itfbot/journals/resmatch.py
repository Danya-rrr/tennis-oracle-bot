"""Зіставлення рядків журналів (predictions.csv, core_log.csv, positions.csv) з матчами бази: один сопоставитель на всіх.

Правила (як у predictions.fill_results, T-013):
- лише рядки з match_day не пізніше за сьогодні (позиції: строго раніше — див. include_today);
- вікно вузьке, ±3 дні від match_day, ближчий за датою матч першим; після резерву вже записаних результатів —
  точний збіг імені, потім стабільний порядок (день, переможець, суперниця), а не адреса об'єкта;
- один матч бази дістається одній групі рядків: перенесений матч (рядки D і D+1 тієї самої пари) інакше отримав би результат
  двічі, а повторний матч тієї ж пари через тиждень потрапив би до позиції на майбутній. Рядки, що вже мають результат
  (settled_near), теж займають свій матч: без цього наступний запуск віддав би його рядку D (11.12.2026).
Група = рядки з однаковим (match_day, пара імен): кілька позицій на один матч і кілька записів журналу відбору про той самий
матч мають один результат і отримують його разом."""
import datetime
import hashlib
import json
from collections.abc import Callable, Iterable

from .. import name_links as _nl
from ..core.state import _date_shift, _dord
from ..data import _fs_twins, _set_copies
from ..model import merged_names

WINDOW_DAYS = 3


def settled_near(rows: list[dict], need: list[dict], done: Callable[[dict], bool]) -> list[dict]:
    """Рядки з результатом (done(рядок) -> True), що можуть претендувати на ті самі матчі бази, що й need: їхній день не
    раніше ніж за 3·WINDOW_DAYS до найранішого рядка need: рядок, що змагався за матч із ще ранішим, теж має бути в наборі.
    Індекс матчів бази у місцях виклику — від 4·WINDOW_DAYS, щоб і в найраніших із них вікно ±WINDOW_DAYS було повним.
    Для assign(..., settled=)."""
    days = [r["match_day"] for r in need if len((r.get("match_day") or "").strip()) == 10]
    if not days:
        return []
    lo = str(_date_shift(int(min(days).replace("-", "")), -3 * WINDOW_DAYS))
    lo = f"{lo[:4]}-{lo[4:6]}-{lo[6:]}"
    return [r for r in rows if done(r) and (r.get("match_day") or "").strip() >= lo]


def base_namer() -> Callable[[str], str]:
    """Ім'я рядка журналу -> ім'я бази за рішеннями власника (name-link, same; ланцюг X -> Y -> Z — до Z) і злиттями
    build (core.merged); інакше — як є. Рядок, записаний до рішення, має написання контори ('Masha Jankovic'), а
    результат лежить під 'Masa Jankovic'. Відмова за slug (core_resolve_fs) тут невідома: журнал slug не зберігає."""
    links, merged = _nl.load_links_safe(), merged_names()

    def to_base(name: str) -> str:
        base, seen = name, set()
        while base not in seen:                                         # цикл рішень — зупинка на першому повторі
            seen.add(base)
            base = _nl.same_as(base, links) or merged.get(base, base)
        return base
    return to_base


def same_base_pair(to_base: Callable[[str], str], r: dict, a: str, b: str) -> bool:
    """Пара рядка r і пара (a, b) — ті самі дві гравчині в написанні бази."""
    pair = {to_base(a), to_base(b)}
    return len(pair) == 2 and pair == {to_base(r["p1"]), to_base(r["p2"])}


def pair_key(to_base: Callable[[str], str]) -> Callable[[dict], frozenset]:
    """Ключ пари рядка в написанні бази: рядки одного матчу до і після рішення name-link — одна пара. Обидва імені
    звелись до одного — пара, як записана."""
    def key(r: dict) -> frozenset:
        k = frozenset((to_base(r["p1"]), to_base(r["p2"])))
        return k if len(k) == 2 else frozenset((r["p1"], r["p2"]))
    return key


def assign_by_names(need: list[dict], res: dict[frozenset, list[dict]], include_today: bool = True,
                    settled: Iterable[dict] = ()) -> dict[int, dict]:
    """assign за data.result_index для core_log і positions. Матчі — пари рядка і пари в написанні бази (base_namer);
    рядки одного дня під різними написаннями — одна група, результат отримують усі. Кожен рядок отримує матч зі своїми
    іменами: сторону фаворитки журнали шукають за точним іменем. Сторона неясна — рядок чекає."""
    to_base = base_namer()
    key = pair_key(to_base)

    def cands(r: dict) -> list[dict]:
        return [m for k in (frozenset((r["p1"], r["p2"])), key(r)) for m in res.get(k, ())]

    out = {}
    for i, m in assign(need, cands, include_today=include_today, settled=settled, key=key, normalize=to_base).items():
        p1, p2 = need[i]["p1"], need[i]["p2"]
        if {m["w"], m["l"]} != {p1, p2}:
            own = {to_base(p1): p1, to_base(p2): p2}
            w, l_ = own.get(to_base(m["w"])), own.get(to_base(m["l"]))
            if not w or not l_ or w == l_:
                continue
            m = dict(m, w=w, l=l_, _raw=m.get("_raw", (m["w"], m["l"])))
        out[i] = m
    return out


def result_id(m: dict) -> str:
    """Стійкий ключ результату, спільний для копій і написань одного матчу, без адреси об'єкта та джерела."""
    mid = str(m.get("match_id") or "").removeprefix("cito:itf_")
    if mid:
        return hashlib.sha256(("id:" + mid).encode()).hexdigest()
    names = m.get("_raw", (m["w"], m["l"]))
    fields = [m["date"], *names, m.get("sets") or [], m.get("total"), bool(m.get("ret"))]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def _result_copies(pairs: list[tuple], normalize: Callable[[str], str]) -> dict[str, str]:
    """Копії в межах кандидатів звірки. Для призначення перевага точному дню імпорту."""
    indexed = {rid: dict(m, w=normalize(m["w"]), l=normalize(m["l"])) for *_, rid, m in pairs
               if m.get("src") and "fs" in m}
    ids, ms = list(indexed), list(indexed.values())
    twins = _fs_twins(ms)
    aliases = {ids[i]: ids[j] for i, j in twins.items()}
    archive = [i for i, m in enumerate(ms) if not m["fs"] and m.get("sets")]
    hits = [(abs(_dord(m["date"]) - _dord(ms[j]["date"])), i, j)
            for j in archive for i, m in enumerate(ms)
            if i not in twins and m["fs"] and m.get("sets") == ms[j]["sets"] and _set_copies([m, ms[j]])]
    taken = set()
    for _, i, j in sorted(hits):
        if i not in taken and ids[j] not in aliases:
            aliases[ids[j]] = ids[i]
            taken.add(i)
    return aliases


def assign(rows: list[dict], cands: Callable[[dict], list[dict]], today: str | None = None,
           include_today: bool = True, window: int = WINDOW_DAYS, settled: Iterable[dict] = (),
           key: Callable[[dict], frozenset] | None = None, normalize: Callable[[str], str] = str) -> dict[int, dict]:
    """rows: рядки з match_day (РРРР-ММ-ДД), p1, p2. cands(рядок) -> матчі бази, що підходять парі (імена вже звірені).
    settled: рядки журналу, що вже мають результат. Вони займають свій матч так само, як у запуску, що його записав, але в
    результат не потрапляють: інакше наступний запуск віддав би той самий матч сусідньому дню перенесеного матчу
    (рядок D після D+1). Рядок rows того ж дня й пари, що й рядок settled, отримує той самий матч. Спершу резервуємо result_id,
    потім старі записи за збігом тоталу і дня; фільтр «сьогодні / майбутнє» до settled не застосовується (позицію за сьогодні
    могли розрахувати вручну). key(рядок) — пара для групи (за замовчуванням імена, як записані).
    -> {індекс рядка в rows: матч бази}; рядки без пари чи майбутні в результат не потрапляють."""
    today = today or datetime.date.today().isoformat()
    groups: dict[tuple, list[tuple[int | None, dict]]] = {}           # (день, пара) -> [(індекс у rows або None, рядок)]
    for i, r in [*enumerate(rows), *((None, r) for r in settled)]:
        d = (r.get("match_day") or "").strip()
        if len(d) != 10 or (i is not None and (d > today or (d == today and not include_today))):
            continue
        groups.setdefault((d, key(r) if key else frozenset((r["p1"], r["p2"]))), []).append((i, r))
    reserved = {r["result_id"] for idx in groups.values() for _, r in idx if r.get("result_id")}
    pairs = []
    for gi, ((d, _pair), idx) in enumerate(groups.items()):
        r = idx[0][1]
        fixed = {x["result_id"] for _, x in idx if x.get("result_id")}
        totals = {x["total_games"] for i, x in idx if i is None and x.get("total_games")}
        fresh = all(i is not None for i, _r in idx)
        try:
            d0 = _dord(int(d.replace("-", "")))
        except ValueError:
            continue
        seen = set()
        names = {(x["p1"], x["p2"]): x for _i, x in idx}                # різні написання однієї пари в групі (key)
        for m in (m for x in names.values() for m in cands(x)):
            rid = result_id(m)
            if rid in seen or (fixed and fixed != {rid}) or (rid in reserved and not fixed):
                continue
            seen.add(rid)
            total = "RET" if m.get("ret") or m.get("total") is None else str(m["total"])
            if not fixed and totals and total not in totals:
                continue
            dist = abs(_dord(m["date"]) - d0)
            if dist <= window:
                approx = m["w"] not in (r["p1"], r["p2"])
                pairs.append((fresh, dist, approx, gi, m["w"], m["l"], m["date"], rid, m))
    aliases = _result_copies(pairs, normalize)
    pairs.sort(key=lambda x: (x[0], x[-2] in aliases, *x[1:-1]))
    members = list(groups.values())
    out: dict[int, dict] = {}
    used_g, used_m, used_scores = set(), set(), set()
    for _fresh, _dist, _inexact, gi, _w, _l, _date, rid, m in pairs:
        rid = aliases.get(rid, rid)
        score = (m["date"], normalize(m["w"]), normalize(m["l"]), str(m.get("sets") or []),
                 m.get("total"), bool(m.get("ret")))
        if gi in used_g or rid in used_m or score in used_scores:
            continue
        used_scores.add(score)
        used_g.add(gi)
        used_m.add(rid)
        for i, _r in members[gi]:
            if i is not None:
                out[i] = m
    return out

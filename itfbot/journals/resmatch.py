"""Зіставлення рядків журналів (predictions.csv, core_log.csv, positions.csv) з матчами бази: один сопоставитель на всіх.

Правила (як у predictions.fill_results, T-013):
- лише рядки з match_day не пізніше за сьогодні (позиції: строго раніше — див. include_today);
- вікно вузьке, ±3 дні від match_day, ближчий за датою матч першим; на рівній відстані — точний збіг імені, потім стабільний
  порядок (день, переможець, суперниця), а не адреса об'єкта;
- один матч бази дістається одній групі рядків: перенесений матч (рядки D і D+1 тієї самої пари) інакше отримав би результат
  двічі, а повторний матч тієї ж пари через тиждень потрапив би до позиції на майбутній. Рядки, що вже мають результат
  (settled_near), теж займають свій матч: без цього наступний запуск віддав би його рядку D (11.12.2026).
Група = рядки з однаковим (match_day, пара імен): кілька позицій на один матч і кілька записів журналу відбору про той самий
матч мають один результат і отримують його разом."""
import datetime
from collections.abc import Callable

from ..core.state import _date_shift, _dord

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


def assign(rows, cands, today=None, include_today=True, window=WINDOW_DAYS, settled=()):
    """rows: рядки з match_day (РРРР-ММ-ДД), p1, p2. cands(рядок) -> матчі бази, що підходять парі (імена вже звірені).
    settled: рядки журналу, що вже мають результат. Вони займають свій матч так само, як у запуску, що його записав, але в
    результат не потрапляють: інакше наступний запуск віддав би той самий матч сусідньому дню перенесеного матчу
    (рядок D після D+1). Рядок rows того ж дня й пари, що й рядок settled, отримує той самий матч. На рівній відстані матч
    дістається групі з рядком settled; фільтр «сьогодні / майбутнє» до settled не застосовується (позицію за сьогодні
    могли розрахувати вручну).
    -> {індекс рядка в rows: матч бази}; рядки без пари чи майбутні в результат не потрапляють."""
    today = today or datetime.date.today().isoformat()
    groups: dict[tuple, list[tuple[int | None, dict]]] = {}           # (день, пара) -> [(індекс у rows або None, рядок)]
    for i, r in [*enumerate(rows), *((None, r) for r in settled)]:
        d = (r.get("match_day") or "").strip()
        if len(d) != 10 or (i is not None and (d > today or (d == today and not include_today))):
            continue
        groups.setdefault((d, frozenset((r["p1"], r["p2"]))), []).append((i, r))
    pairs = []
    for gi, ((d, _pair), idx) in enumerate(groups.items()):
        r = idx[0][1]
        fresh = all(i is not None for i, _r in idx)                     # False: у групі є рядок settled — перший на рівних
        try:
            d0 = _dord(int(d.replace("-", "")))
        except ValueError:
            continue
        seen = set()
        for m in cands(r):
            if id(m) in seen:
                continue
            seen.add(id(m))
            dist = abs(_dord(m["date"]) - d0)
            if dist <= window:
                pairs.append((dist, m["w"] not in (r["p1"], r["p2"]), fresh, gi, m["w"], m["l"], m["date"], m))
    pairs.sort(key=lambda x: x[:7])
    members = list(groups.values())
    out: dict[int, dict] = {}
    used_g, used_m = set(), set()
    for _dist, _inexact, _fresh, gi, _w, _l, _date, m in pairs:
        if gi in used_g or id(m) in used_m:
            continue
        used_g.add(gi)
        used_m.add(id(m))
        for i, _r in members[gi]:
            if i is not None:
                out[i] = m
    return out

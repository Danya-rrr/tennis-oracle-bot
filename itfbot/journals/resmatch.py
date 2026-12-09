"""Зіставлення рядків журналів (predictions.csv, core_log.csv, positions.csv) з матчами бази: один сопоставитель на всіх.

Правила (як у predictions.fill_results, T-013):
- лише рядки з match_day не пізніше за сьогодні (позиції: строго раніше — див. include_today);
- вікно вузьке, ±3 дні від match_day, ближчий за датою матч першим; на рівній відстані — точний збіг імені, потім стабільний
  порядок (день, переможець, суперниця), а не адреса об'єкта;
- один матч бази дістається одній групі рядків: перенесений матч (рядки D і D+1 тієї самої пари) інакше отримав би результат
  двічі, а повторний матч тієї ж пари через тиждень потрапив би до позиції на майбутній.
Група = рядки з однаковим (match_day, пара імен): кілька позицій на один матч і кілька записів журналу відбору про той самий
матч мають один результат і отримують його разом."""
import datetime

from ..core.state import _dord

WINDOW_DAYS = 3


def assign(rows, cands, today=None, include_today=True, window=WINDOW_DAYS):
    """rows: рядки з match_day (РРРР-ММ-ДД), p1, p2. cands(рядок) -> матчі бази, що підходять парі (імена вже звірені).
    -> {індекс рядка в rows: матч бази}; рядки без пари чи майбутні в результат не потрапляють."""
    today = today or datetime.date.today().isoformat()
    groups: dict[tuple, list[int]] = {}
    for i, r in enumerate(rows):
        d = (r.get("match_day") or "").strip()
        if len(d) != 10 or d > today or (d == today and not include_today):
            continue
        groups.setdefault((d, frozenset((r["p1"], r["p2"]))), []).append(i)
    pairs = []
    for gi, ((d, _pair), idx) in enumerate(groups.items()):
        r = rows[idx[0]]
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
                pairs.append((dist, m["w"] not in (r["p1"], r["p2"]), gi, m["w"], m["l"], m["date"], m))
    pairs.sort(key=lambda x: x[:6])
    members = list(groups.values())
    out: dict[int, dict] = {}
    used_g, used_m = set(), set()
    for _dist, _inexact, gi, _w, _l, _date, m in pairs:
        if gi in used_g or id(m) in used_m:
            continue
        used_g.add(gi)
        used_m.add(id(m))
        for i in members[gi]:
            out[i] = m
    return out

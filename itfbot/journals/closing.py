"""Сопоставление цен закрытия. Обе стороны рынка всегда из одной конторы и одного наблюдения."""
import math
from collections import defaultdict

from ..config import CORE_LINES
from ..util import same_player

BOOKS = ("Superbet.pl", "STS.pl", "Betclic.pl", "eFortuna.pl", "Pinnacle")


def price(value: object) -> float | None:
    try:
        v = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return v if math.isfinite(v) and v > 1 else None


def collect(r: dict, candidates: list[dict]) -> tuple[str, str]:
    """Две колонки одинакового формата. Конфликт ID или цен не разрешается порядком строк."""
    seen = defaultdict(set)
    ids = set()
    for o in candidates:
        if r.get("tournament") and o.get("tournament"):
            if r["tournament"].casefold().split() != o["tournament"].casefold().split():
                continue
        if any(str(r.get(k, "")) and str(o.get(k, "")) and str(o[k]) != str(r[k]) for k in ("qual", "total_games")):
            continue
        if not any(same_player(o["p1"], r[a]) and same_player(o["p2"], r[b]) for a, b in (("p1", "p2"), ("p2", "p1"))):
            continue
        if o.get("match_id"):
            ids.add(o["match_id"])
        try:
            line = float(o["line"])
        except (ValueError, TypeError, KeyError):
            continue
        under = price(o.get("close_under"))
        if line in CORE_LINES and under and o.get("book") in BOOKS:
            seen[line, o["book"]].add((under, price(o.get("close_over"))))
    if len(ids) > 1:
        return "", ""

    def serialize(side: int) -> str:
        groups = defaultdict(list)
        for (line, book), offers in sorted(seen.items()):
            if len(offers) == 1 and (v := next(iter(offers))[side]):
                groups[line].append(f"{book}={v:g}")
        return " ".join(f"{line:g}:" + ",".join(offers) for line, offers in groups.items())

    return serialize(0), serialize(1)


def market(under: dict, over: dict) -> tuple[float, bool]:
    """Для двух сторон пропорционально снимаем маржу. Односторонняя оценка учитывается отдельно."""
    for book in ("Pinnacle", *BOOKS[:-1]):
        if book in under and book in over:
            u, o = 1 / under[book], 1 / over[book]
            return u / (u + o), True
    return 1 / max(under.values()), False


def superbet(r: dict) -> bool:
    """У старой строки без источника утренней цены нельзя подтвердить контору."""
    return str(r.get("quote_book") or "").strip().lower() in ("superbet", "superbet.pl")

"""Кефи кількох контор вручну (рішення власника 24.11.2026): Superbet, eFortuna, Betclic.

Автоматично кефи тоталу дає лише Superbet (OddsPapi): eFortuna в OddsPapi має фору, але не тотал геймів, Betclic в OddsPapi немає
(перевірка 24.11.2026). Тому інші контори вводяться вручну, по одній опції на контору:

    card / analyze ... --quote "superbet 16.5=1.95 17.5=2.10" --quote "betclic 16.5=2.02 h8.5=1.90" --quote "fortuna 16.5=1.98 tax=0.12"

Токени: перший — контора (назва або слаг), далі «лінія=кеф» для тоталу «менше», «hЛінія=кеф» (або «-Лінія=кеф», як у pos) для фори фаворитки, «tax=0.06» —
податок цієї контори (за замовчуванням із config.USER_BOOKS). Імовірність моделі однакова для всіх контор, тож перевага залежить лише
від кефа після податку: найкраща контора для лінії — та, де кеф × (1 − податок) найбільший. Кожна ціна підписана своєю конторою:
жодна контора не підставляється замість іншої."""
import math
import re

from .config import USER_BOOKS
from .core.distributions import _mkt_name

ALIASES = {"superbet": "superbet.pl", "sb": "superbet.pl", "efortuna": "efortuna.pl", "fortuna": "efortuna.pl", "ef": "efortuna.pl",
           "betclic": "betclic.pl", "bc": "betclic.pl"}


class QuoteError(ValueError):
    pass


def finite(value: str | float) -> float:
    x = float(str(value).replace(",", "."))
    if not math.isfinite(x):
        raise QuoteError("потрібне скінченне число")
    return x


def positive(value: str | float) -> float:
    x = finite(value)
    if x <= 0:
        raise QuoteError("потрібне додатне число")
    return x


def nonnegative(value: str | float) -> float:
    x = finite(value)
    if x < 0:
        raise QuoteError("від’ємне значення неприпустиме")
    return x


def odds_value(value: str | float) -> float:
    x = finite(value)
    if x <= 1:
        raise QuoteError("кеф має бути більшим за 1")
    return x


def tax_rate(value: str | float) -> float:
    x = finite(value)
    if not 0 <= x < 0.5:
        raise QuoteError("податок поза межами 0–0.5")
    return x


def book_slug(name):
    s = str(name or "").strip().lower()
    s = ALIASES.get(s, s)
    if s not in USER_BOOKS:
        raise QuoteError(f"контора '{name}' не з переліку: {', '.join(v[0] for v in USER_BOOKS.values())}")
    return s


def _kind_line(k):
    """Ключ токена -> (вид, текст лінії). Як positions._parse_market: «h8.5», «h-8.5», «-8.5», «−8.5» — фора фаворитки (H);
    «16.5», «u16.5», «<16.5» — тотал «менше» (U). Ведучий мінус без h раніше читався як тотал («-8.5» -> «менше 8.5») — тепер це
    фора; «+» і мінус після u/< — помилка (фора слабкої й від'ємні лінії не підтримуються)."""
    if k[:1] in ("-", "−"):
        return "H", k[1:]
    if k[:1] == "h":
        return "H", k[1:].lstrip("-−")
    if k[:1] in ("u", "<"):
        return "U", k[1:]
    return "U", k


def parse_quote(text: str) -> dict:
    """'betclic 16.5=2.02 h8.5=1.90 tax=0.06' -> {book, name, tax, quoted: [('U', 16.5, 2.02), ('H', 8.5, 1.9)]}."""
    toks = [t for t in re.split(r"[;\s]+", str(text or "").strip()) if t]
    if not toks:
        raise QuoteError("порожній --quote: потрібна контора й хоча б одна лінія, напр. \"betclic 16.5=2.02\"")
    slug = book_slug(toks[0])
    name, tax = USER_BOOKS[slug]
    quoted = []
    for t in toks[1:]:
        if "=" not in t:
            raise QuoteError(f"не розумію '{t}' у --quote: формат 16.5=2.02, h8.5=1.90, tax=0.06")
        k, v = t.split("=", 1)
        k = k.strip().lower()
        try:
            val = finite(v)
        except ValueError:
            raise QuoteError(f"'{t}': після «=» має бути число")
        if k == "tax":
            tax = tax_rate(val)
            continue
        kind, body = _kind_line(k)
        if not re.fullmatch(r"\d+(?:[.,]\d+)?", body):
            raise QuoteError(f"'{t}': лінія має бути додатним числом: 16.5, u16.5, h8.5 або -8.5 (фора слабкої й «+» не підтримуються)")
        quoted.append((kind, positive(body), odds_value(val)))
    if not quoted:
        raise QuoteError(f"--quote \"{text}\": немає жодної лінії")
    return {"book": slug, "name": name, "tax": tax, "quoted": quoted}


def parse_quotes(texts):
    out, seen = [], set()
    for t in texts or []:
        q = parse_quote(t)
        if q["book"] in seen:
            raise QuoteError(f"контору {q['name']} вказано двічі; усі її лінії — в одному --quote")
        seen.add(q["book"])
        out.append(q)
    return out


def compare(per_book):
    """per_book: [(quote, ev)] — ev з core_match для кефів цієї контори. -> {rows: [...], best_bet: {book, name, ev} | None}.
    Рядок на кожну лінію: пропозиції всіх контор (кеф, кеф після податку, очікуваний результат, чи проходить правило) і найкраща
    за кефом після податку (за рівності — порядок контор у config.USER_BOOKS). Очікуваний результат і правило — як у
    core_match: на «менше» .5 з поправкою — за P з поправкою calibration; ринок без поправки ставкою не стає, причина —
    cal_why рядка (рішення власника 09.12.2026)."""
    order = list(USER_BOOKS)
    lines = {}
    for q, ev in per_book:
        for b in ev["bets"]:
            lines.setdefault((b["kind"], b["key"]), []).append(
                {"book": q["book"], "name": q["name"], "odds": b["odds"], "tax": q["tax"], "eff": b["odds"] * (1.0 - q["tax"]),
                 "e": b["e"], "el": b["el"], "ok": b["ok"], "p": b["p"], "cal_why": b.get("cal_why") or ""})
    rows = []
    for (kind, key), offers in sorted(lines.items(), key=lambda x: (x[0][0] != "U", x[0][1])):
        offers.sort(key=lambda o: (-o["eff"], order.index(o["book"])))
        rows.append({"kind": kind, "key": key, "market": _mkt_name(kind, key), "offers": offers,
                     "best": offers[0]["book"], "cal_why": offers[0]["cal_why"]})
    cand = [(q, ev) for q, ev in per_book if ev.get("best")]
    best = max(cand, key=lambda x: x[1]["best"]["q"]) if cand else None
    return {"rows": rows, "best_bet": {"book": best[0]["book"], "name": best[0]["name"], "ev": best[1]} if best else None}


def render(cmp):
    out = ["\nПОРІВНЯННЯ КОНТОР (та сама модель; різниця лише в кефі після податку; "
           "очікуваний результат на «менше» .5 — з поправкою calibration):"]
    for r in cmp["rows"]:
        parts = []
        for i, o in enumerate(r["offers"]):
            mark = "✔" if o["ok"] else "✘"
            parts.append(f"{'★ ' if i == 0 else ''}{o['name']} @{o['odds']:.2f} (після податку {o['tax']:.0%}: {o['eff']:.2f}; "
                         f"{100 * o['e']:+.0f}%, песим. {100 * o['el']:+.0f}% {mark})")
        why = f"  ✘ ставкою не стає: {r['cal_why']}" if r.get("cal_why") else ""
        out.append(f"   {r['market']}: " + " | ".join(parts) + why)
    bb = cmp["best_bet"]
    if bb:
        b, ev = bb["ev"]["best"], bb["ev"]
        txt = f"НАЙКРАЩА СТАВКА ЗА ПРАВИЛОМ: {_mkt_name(b['kind'], b['key'])} у {bb['name']} @{b['odds']:.2f}"
        if ev.get("stake") is not None:
            txt += f" · ставка {ev['stake']:.0f} zł"
        elif b.get("f") is not None:
            txt += f" · ставка {b['f']:.1%} банку"
        out.append(txt)
    else:
        out.append("Жодна контора не дає кефа, що проходить правило (очікуваний результат і песимістична оцінка).")
    out.append("★ — найкращий кеф після податку на цій лінії. Чи матч узагалі кандидат і чи дані достовірні — у картці / висновку.")
    return "\n".join(out)

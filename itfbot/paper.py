"""Paper Trading: кеф рішення з книги кефів (D12) і справедлива ціна Pinnacle (B1). Обгортка над comp-decide, щоб competition.py не залежав від oddsbook.

Ролі контор (config.py): кеф ПОТЕНЦІЙНОЇ СТАВКИ лише з DECISION_BOOK (superbet.pl), справедлива ціна лише з FAIR_PRICE_BOOK (pinnacle). Запасних контор немає.
Правило: якщо книга змагання = DECISION_BOOK і для ВСІХ введених ліній «менше» є однозначне машинне спостереження цієї контори (збіг матчу, ринку, лінії; не старше
за ліміт ризик-контролю; записане до моменту рішення; без неоднозначності fixture/кефів/старту), береться кеф КНИГИ й вік кефа з книги; введений вручну лишається лише
як перевірка (розбіжність друкується). Інакше підстановки немає: лишається введений вручну кеф із позначкою odds_source=manual і причиною (odds_book_note),
інша контора мовчки не підставляється. Сумнівні значення не підставляються.
Справедлива ціна Pinnacle (де-віг двох боків тієї самої лінії, спостереження до моменту рішення) пишеться окремими полями й нічого не підміняє в EV.
"""
from . import competition as C
from .clv import norm_line
from .config import DECISION_BOOK, DECISION_EXCLUDED_BOOKS
from .core_cmds import _parse_kv
from .fairprice import pinnacle_fair
from .oddsbook import decision_odds, read_obs


def _fair_part(obs, mk, k, now, start_ts):
    """-> (поля для журналу, запис для analysis fair або None)."""
    f, code = pinnacle_fair(obs, mk, k, now, start_ts)
    if f is None:
        return {"p_fair_pinnacle": None, "fair_note": code}, None
    return ({"p_fair_pinnacle": f["p_under_power"], "p_fair_pinnacle_prop": f["p_under_prop"], "pinnacle_under": f["pin_under"], "pinnacle_over": f["pin_over"],
             "pinnacle_margin": f["margin"], "pinnacle_obs_ts": f["obs_ts"], "pinnacle_obs_seq": list(f["obs_seq"])}, f)


def book_resolver(a, ev, res, rules, now):
    if not getattr(a, "lines", None):
        return None
    try:
        kv = [(k, float(o)) for k, o in _parse_kv(a.lines)]
    except (ValueError, TypeError):
        return None
    day = C._day_iso(res["start_ts"])
    mk = C.make_match_key(ev["n1"], ev["n2"], day)
    obs = read_obs()
    fair_meta, fair = {}, {}
    for k, _typed in kv:
        fm, f = _fair_part(obs, mk, k, now, res["start_ts"])
        fair_meta[norm_line(k)] = fm
        if f:
            fair[float(k)] = f
    book = str(rules["book"]).strip().lower()
    if book != DECISION_BOOK:
        why = "виключена з рішень" if book in DECISION_EXCLUDED_BOOKS else f"не є книгою рішення ({DECISION_BOOK})"
        meta = {norm_line(k): dict({"odds_source": "manual", "odds_book_note": "BOOK_NOT_DECISION"}, **fair_meta[norm_line(k)]) for k, _ in kv}
        return {"lines": None, "meta": meta, "fair": fair,
                "info": f"Кеф рішення: введений вручну; книга змагання {rules['book']} {why}, машинний кеф не береться (інша контора не підставляється)."}
    found, meta, notes, oldest = [], {}, [], 0.0
    for k, typed in kv:
        rec, code = decision_odds(obs, mk, rules["book"], k, now, res["start_ts"])
        ln = norm_line(k)
        if rec is None:
            meta[ln] = {"odds_source": "manual", "odds_book_note": code}
            notes.append(f"{k}: {code}")
            continue
        meta[ln] = {"odds_source": "book", "odds_obs_seq": rec["seq"], "odds_obs_ts": rec["obs_ts"]}
        if rec.get("fixture_id"):
            meta[ln]["fixture_id"] = rec["fixture_id"]
        found.append((k, typed, rec))
        oldest = max(oldest, now - rec["obs_ts"])
    if notes or not found:
        for ln in meta:
            if meta[ln]["odds_source"] == "book":
                meta[ln] = {"odds_source": "manual", "odds_book_note": "часткові дані книги: не змішуємо джерела"}
        for ln, fm in fair_meta.items():
            meta.setdefault(ln, {}).update(fm)
        return {"lines": None, "meta": meta, "fair": fair,
                "info": "Кеф рішення: введений вручну; книга кефів не дала однозначного значення (" + "; ".join(notes or ["немає ліній"]) + ")."}
    for ln, fm in fair_meta.items():
        meta.setdefault(ln, {}).update(fm)
    diffs = [f"{k}: введено {t:g}, у книзі {r['odds']:g}" for k, t, r in found if abs(t - r["odds"]) / r["odds"] > 0.005]
    info = f"Кеф рішення: з книги кефів ({rules['book']}), вік {oldest / 60:.1f} хв" + ("; розбіжності з уведеним: " + "; ".join(diffs) if diffs else "; збігається з уведеним") + "."
    return {"lines": " ".join(f"{k}={r['odds']:g}" for k, _, r in found), "age_min": oldest / 60, "meta": meta, "fair": fair, "info": info}


def comp_decide_cmd(a):
    return C.comp_decide_cmd(a, resolver=book_resolver)

"""Журнал прогнозов predictions.csv и разбор «прогноз против факта» (pred-review, ежедневно в auto). Текст — на русском.

Одна строка на матч (день + пара; одна и та же пара под разными написаниями имён — тоже одна строка, см. same_player).
Прогноз записывается в момент запуска и обновляется следующими запусками до старта, пока нет результата; после результата
строка не меняется. Матч, которого ещё не было в журнале, но чьё время по расписанию уже прошло (ITF часто начинает позже),
записывается один раз с late=1 и дальше не обновляется. Факт (число геймов, кто выиграл, счёт) дописывается
отдельно из базы после импорта результатов. Вероятности: u<L> — с поправкой (itfbot/calibration.py), m<L> — сырая модель;
k<L> — минимальный кэф «ставить от» (calibration.need, налог запуска).
Остальные рынки (T-027, частоты похожих матчей с поправкой T-028 — её id в fm_cal; со стороны фаворитки): p20/p21/p12/p02 — счёт по сетам, ps1/ps2 — фаворитка
берёт 1-й/2-й сет, h<h> — фора фаворитки −h геймов, s1u<L> — в 1-м сете меньше L геймов, gdu<L>/gfu<L> — у слабой/сильной
меньше L геймов, s1top/s2top — три самых вероятных счёта сета ('6-2:0.190 …'), pev — тотал геймов чётный,
cff/cdf/cfd/cdd — 1-й сет / матч (F — фаворитка, D — слабая; T-029). Факт для них берётся из result (счёт со стороны фаворитки).
"""
import csv, datetime, hashlib, json, math, os, re
from collections import defaultdict
from collections.abc import Callable

from .. import calibration as cal
from .. import pick as _pick
from ..config import CORE_LINES, DEFAULT_TAX, FULL_SHIFT_ID, HERE, MODEL_FILE
from ..core.match import _is_sel
from ..core.state import _date_shift
from ..data import load_matches
from ..model import merged_names
from . import resmatch as _resmatch
from . import closing
from ..util import _toks, atomic_write, journal_lock, journal_locked, same_player   # noqa: F401 (_toks, same_player — для старих викликів P.*)

PRED_LOG = os.path.join(HERE, "predictions.csv")
ODDS_HIST = os.path.join(HERE, "odds_history.csv")       # кэфы открытия/закрытия всех контор (пишет fill, Apify sports-odds-lab)
CLOSE_BOOKS = closing.BOOKS
DAY_RU = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
FM_HCP = tuple(h + 0.5 for h in range(0, 12))                 # = core.markets.HCP_LINES: любая линия, которую может показать сообщение
FM_S1U, FM_GDU, FM_GFU = (8.5, 9.5), (2.5, 3.5, 4.5, 5.5, 6.5, 7.5), (10.5, 11.5, 12.5)
FM_COMBO = ("FF", "DF", "FD", "DD")                           # 1-й сет / матч: F — фаворитка, D — слабая (T-029)
FM_COLS = (["p20", "p21", "p12", "p02", "ps1", "ps2"] + [f"h{h:g}" for h in FM_HCP] + [f"s1u{L:g}" for L in FM_S1U]
           + [f"gdu{L:g}" for L in FM_GDU] + ["s1top", "s2top", "fm_cal"]
           + [f"gfu{L:g}" for L in FM_GFU] + ["pev"] + [f"c{k.lower()}" for k in FM_COMBO])
# Прогноз без кэфов (решение владельца 08.12.2026, itfbot/pick.py): rel — рейтинг надёжности данных 0–100;
# pick/pick_p — главный выбор (U<L>, H<h>, W) и его P; junior_n — сколько юниорских матчей пары учтено (пусто — ни одного);
# alt_pick/alt_pick_p — главный выбор без юниорских (пусто, если их нет); alt_fav — фаворитка расчёта без юниорских
# (коды H*/W в alt_pick — о ней; пусто, если юниорских нет); rel_color — цвет рейтинга G/Y/B/R (🔵 по числу rel не
# восстановить; у старых строк пусто — цвет берётся из rel по порогам).
PICK_COLS = ["rel", "pick", "pick_p", "junior_n", "alt_pick", "alt_pick_p", "alt_fav", "rel_color"]
REL_CODES = {_pick.GREEN: "G", _pick.YELLOW: "Y", _pick.BLUE: "B", _pick.RED: "R"}
COLS = (["match_day", "start", "tournament", "surface", "qual", "p1", "p2", "fav", "dog", "verdict", "score", "conf", "share",
         "p_win", "mean_games"]
        + [f"u{L:g}" for L in CORE_LINES] + [f"m{L:g}" for L in CORE_LINES] + [f"k{L:g}" for L in CORE_LINES]
        + ["quotes", "cal", "model", "late", "first_ts", "last_ts", "total_games", "fav_won", "result", "close", "checked_ts"]
        + FM_COLS + ["result_id", "deliveries", "quote_book", "close_over"] + PICK_COLS)


def read():
    if not os.path.exists(PRED_LOG):
        return []
    with open(PRED_LOG, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def _cols(rows):
    """COLS плюс колонки, которых в COLS нет, но они есть в строках (журнал другой версии бота, сменились CORE_LINES): в конце,
    в порядке появления. Иначе перезапись молча стёрла бы их (T-004)."""
    known, extra = set(COLS), {}
    for r in rows:
        for k in r:
            if k is not None and k not in known:
                extra.setdefault(k, None)
    return COLS + list(extra)


def _save(rows):
    """Переписывает журнал целиком (атомарно), не теряя чужих колонок (_cols). BOM — чтобы Excel показывал кириллицу."""
    with atomic_write(PRED_LOG, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=_cols(rows), extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def _key(day, a, b):
    return (day, frozenset((a, b)))


def _fav_won(m, r):
    """Выиграла ли фаворитка строки r матч базы m. Направление берётся из совпавшей пары, а не из одной фаворитки:
    в матче двух Wang 'Wang Y.' нечётко похожа на обеих. Обе ориентации подходят и точного имени нет -> None (не угадываем)."""
    o1 = same_player(m["w"], r["p1"]) and same_player(m["l"], r["p2"])
    o2 = same_player(m["w"], r["p2"]) and same_player(m["l"], r["p1"])
    if o1 and o2:
        o1, o2 = m["w"] == r["p1"] or m["l"] == r["p2"], m["w"] == r["p2"] or m["l"] == r["p1"]
        if o1 == o2:
            return None
    if r["fav"] in (r["p1"], r["p2"]):
        return (r["fav"] == r["p1"]) == o1
    return same_player(m["w"], r["fav"])


def _same_pair(r, a, b):
    return (same_player(r["p1"], a) and same_player(r["p2"], b)) or (same_player(r["p1"], b) and same_player(r["p2"], a))


def _find(rows, day, a, b, pos=None, to_base=None):
    """Индекс строки этого матча: сначала точное совпадение имён, затем нечёткое в тот же день или та же пара по
    решениям владельца name-link (to_base). -> индекс или None."""
    if pos is not None:
        i = pos.get(_key(day, a, b))
        if i is not None:
            return i
    for i, r in enumerate(rows):
        if r["match_day"] == day and (_same_pair(r, a, b) or to_base and _resmatch.same_base_pair(to_base, r, a, b)):
            return i
    return None


def merge_dups(rows):
    """Склеивает строки одного матча под разными написаниями имён (та же дата и пара: same_player или решение владельца
    name-link — строка до решения записана как 'Masha Jankovic', после — 'Masa Jankovic'). Строка с результатом (в том
    числе RET) всегда побеждает строку без него; при равенстве остаётся прогноз, записанный до старта и последним.
    -> (строки, сколько убрано)."""
    out, gone, to_base = [], 0, _resmatch.base_namer()
    rank = lambda x: (bool((x.get("total_games") or "").strip()), (x.get("late") or "") != "1", x.get("last_ts") or "",
                      _done(x))
    for r in rows:
        j = _find(out, r["match_day"], r["p1"], r["p2"], to_base=to_base)
        if j is None:
            out.append(r)
            continue
        o = out[j]
        keep = o if rank(o) >= rank(r) else r
        if o.get("deliveries") or r.get("deliveries"):
            history = [event for row in (o, r) for event in json.loads(row.get("deliveries") or "[]")]
            keep["deliveries"] = json.dumps(history, ensure_ascii=False, separators=(",", ":"))
        if not keep.get("result_id"):
            keep["result_id"] = o.get("result_id") or r.get("result_id") or ""
        keep["first_ts"] = min(filter(None, (o.get("first_ts"), r.get("first_ts"))), default=keep.get("first_ts", ""))
        out[j] = keep
        gone += 1
    return out, gone


def _model_id():
    try:
        return datetime.datetime.fromtimestamp(os.path.getmtime(MODEL_FILE)).strftime("%Y%m%d-%H%M")
    except OSError:
        return ""


def _fm_cells(full):
    """Колонки FM_COLS из ev["full"] (основной расклад core/markets.compute); модель без сетов -> {}."""
    if not full:
        return {}
    fm = full[0]
    out = {f"p{k.replace('-', '')}": f"{fm['sets'][k]:.3f}" for k in ("2-0", "2-1", "1-2", "0-2")}
    out["fm_cal"] = FULL_SHIFT_ID
    out.update(ps1=f"{fm['set_w'][0]:.3f}", ps2=f"{fm['set_w'][1]:.3f}")
    out.update({f"h{h:g}": f"{fm['hcp'][h]:.3f}" for h in FM_HCP})
    out.update({f"s1u{L:g}": f"{fm['s1tot'][L]:.3f}" for L in FM_S1U})
    out.update({f"gdu{L:g}": f"{fm['gd'][L]:.3f}" for L in FM_GDU})
    out.update({f"gfu{L:g}": f"{fm['gf'][L]:.3f}" for L in FM_GFU})
    out["pev"] = f"{fm['even']:.3f}"
    if fm.get("combo"):
        out.update({f"c{k.lower()}": f"{fm['combo'][k]:.3f}" for k in FM_COMBO})
    for key, col in (("s1", "s1top"), ("s2", "s2top")):
        out[col] = " ".join(f"{k}:{p:.3f}" for k, p in fm[key][:3])
    return out


def _pick_cells(ev: dict) -> dict[str, str]:
    """Колонки PICK_COLS: рейтинг и его цвет, главный выбор с юниорскими (если есть) и без них, фаворитка без них."""
    pk, alt = _pick.main_pick(ev), ev.get("alt") if ev.get("junior") else None
    apk = _pick.main_pick(alt) if alt else None
    score, col, _why = _pick.reliability(ev)
    return {"rel": str(score), "rel_color": REL_CODES[col], "pick": pk[0] if pk else "",
            "pick_p": f"{pk[2]:.3f}" if pk else "",
            "junior_n": str(sum(ev["junior"].values())) if ev.get("junior") else "",
            "alt_pick": apk[0] if apk else "", "alt_pick_p": f"{apk[2]:.3f}" if apk else "",
            "alt_fav": alt["fav"] if alt else ""}


def _started(old: dict, md: str, now: datetime.datetime) -> bool:
    """Начался ли матч уже записанной строки — по её дню и времени из колонки start ('Ср 25.11 11:30', местное время).
    Нужен, когда у нового расчёта времени старта нет (m['ts'] is None): без этого он перезаписал бы прогноз, записанный до
    старта, расчётом после него. Время неизвестно — по дню: прошедший день = начался; сегодня без времени = нет."""
    if md < now.date().isoformat():
        return True
    w = str(old.get("start") or "").split()
    try:
        hh, mm = (int(x) for x in w[-1].split(":"))
        day = datetime.date.fromisoformat(md)
        return datetime.datetime.combine(day, datetime.time(hh, mm)) <= now
    except (IndexError, ValueError):
        return False


@journal_locked("PRED_LOG")
def record(evs: list[dict], now: datetime.datetime | None = None) -> tuple[int, int]:
    """Дописывает или обновляет прогнозы. Прогноз фиксируется до старта: начавшийся матч (по времени расписания) не записывается
    и не обновляется; строка с результатом тоже не меняется. Если у нового расчёта времени старта нет, начавшимся считается
    матч, время которого прошло по уже записанной строке (_started). -> (новых, обновлённых)."""
    rows, gone = merge_dups(read())
    pos = {_key(r["match_day"], r["p1"], r["p2"]): i for i, r in enumerate(rows)}
    now = now or datetime.datetime.now()
    ts, now_s = now.strftime("%Y-%m-%d %H:%M"), now.timestamp()
    new = upd = 0
    mid, to_base = _model_id(), _resmatch.base_namer()
    for ev in evs:
        md = datetime.date.fromordinal(ev["day"]).isoformat()
        m, mk = ev.get("meta") or {}, ev["mk"]
        late = m.get("ts") is not None and m["ts"] <= now_s
        i = _find(rows, md, ev["n1"], ev["n2"], pos, to_base)
        if late and i is not None:                  # прогноз уже зафиксирован (до старта или первым после) — не трогаем
            continue
        r = {"match_day": md, "start": m.get("when", ""), "tournament": m.get("t", ""), "surface": ev.get("surf") or "",
             "qual": int(bool(ev.get("qual"))), "p1": ev["n1"], "p2": ev["n2"], "fav": ev["fav"], "dog": ev["dog"],
             "verdict": ev["verdict"], "score": f"{ev['score']:.1f}", "conf": ev.get("conf", ""), "share": f"{ev['share']:.3f}",
             "p_win": f"{min(mk['pw'], 0.99):.3f}", "mean_games": f"{mk['mean']:.1f}" if mk.get("mean") is not None else "",
             "quotes": " ".join(f"{b['kind']}{b['key']}@{b['odds']:g}" for b in ev.get("bets", [])), "cal": cal.CAL_ID,
             "deliveries": "[]", "model": mid, "late": "1" if late else "?" if m.get("ts") is None else "", "last_ts": ts}
        r["quote_book"] = m.get("src") or ""
        r["model"] = m.get("model_id") or mid
        r.update(_fm_cells(ev.get("full")))
        r.update(_pick_cells(ev))
        for L, p, pl, _need in ev["lines"]:
            if p is not None and L in CORE_LINES:
                r[f"m{L:g}"], r[f"u{L:g}"] = f"{p:.3f}", f"{cal.under(p):.3f}"
                k = cal.need(p, pl, ev.get("tax", DEFAULT_TAX)) if pl is not None else None
                r[f"k{L:g}"] = f"{k:.2f}" if k else ""
        if i is not None:
            old = rows[i]
            if (old.get("total_games") or "").strip():
                continue
            if m.get("ts") is None and _started(old, md, now):      # время старта нового расчёта неизвестно, а у строки оно прошло
                continue
            r["first_ts"] = old.get("first_ts") or ts
            r["deliveries"] = old.get("deliveries") or "[]"
            for k, v in old.items():                # колонки не из COLS (другая версия бота) остаются в строке
                if k is not None and k not in r and k not in COLS:
                    r[k] = v
            rows[i] = r
            upd += 1
        else:
            r["first_ts"] = ts
            pos[_key(md, ev["n1"], ev["n2"])] = len(rows)
            rows.append(r)
            new += 1
    if new or upd or gone:
        _save(rows)
    return new, upd


def _token_index(matches: list[dict], since: int) -> dict[str, list[dict]]:
    """Слово фамилии -> женские матчи от since: в базе и в журнале имя может быть написано по-разному. Матч слитой
    теннисистки (build: merge_copies, в т.ч. решение владельца name-link 'Kokotuha D.' -> 'Dominika Kokotukha') — один
    объект со слитыми именами и сырыми в '_raw', найти его можно по словам обоих: журнал пишет имя, как его нашло
    сопоставление, а сырая база остаётся сырой. Один объект на матч — иначе resmatch.assign отдал бы оригинал и копию
    двум строкам (T-013). Карта — из model.json (core.merged): по ней же писались журналы; новая склейка действует после
    build (auto делает его сам)."""
    ren = merged_names()
    res: dict[str, list[dict]] = defaultdict(list)
    for m in matches:
        if m["tour"] == "W" and m["date"] >= since:
            w, l_ = ren.get(m["w"], m["w"]), ren.get(m["l"], m["l"])
            mm = m if (w, l_) == (m["w"], m["l"]) else dict(m, w=w, l=l_, _raw=(m["w"], m["l"]))
            for t in _toks(m["w"])[0] | _toks(m["l"])[0] | _toks(w)[0] | _toks(l_)[0]:
                res[t].append(mm)
    return res


def _orient(r: dict, m: dict, to_base: Callable[[str], str]) -> tuple[dict, dict] | None:
    """Строка журнала и матч базы в написаниях, в которых их пары совпали (для _fav_won), или None. Строка — как
    записана и в написании базы (name-link: 'Masha' -> 'Masa Jankovic'); матч — слитый, сырой и в написании базы:
    решение, которое build ещё не применил или отклонил, в core.merged не попало."""
    names = [(m["w"], m["l"]), *([m["_raw"]] if "_raw" in m else []), (to_base(m["w"]), to_base(m["l"]))]
    for v in (r, dict(r, p1=to_base(r["p1"]), p2=to_base(r["p2"]), fav=to_base(r["fav"]))):
        for w, l_ in names:
            if _same_pair(v, w, l_):
                return v, dict(m, w=w, l=l_)
    return None


@journal_locked("PRED_LOG")
def fill_results(rows=None, today=None):
    """Дописывает факт из базы для матчей, которые уже должны были пройти. -> (строки, сколько дописано, сколько ещё ждут)."""
    rows = read() if rows is None else rows
    rows, gone = merge_dups(rows)
    today = today or datetime.date.today().isoformat()
    need = [r for r in rows if not (r.get("total_games") or "").strip() and r["match_day"] <= today]
    if not need:
        if fill_close(rows) or gone:
            _save(rows)
        return rows, 0, 0
    dmin = int(min(r["match_day"] for r in need).replace("-", ""))
    res = _token_index(load_matches(), _date_shift(dmin, -4 * _resmatch.WINDOW_DAYS))   # і для рядків settled_near
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    # Сопоставление — общее с pos-result --auto и core-review (resmatch.assign): ближайший по дате матч в пределах 3 дней,
    # матч базы достаётся одной строке: перенесённый матч (строка D и строка D+1 той же пары) иначе получил бы один результат
    # дважды и дважды попал бы в разбор (T-013).
    to_base = _resmatch.base_namer()

    def cands(r):
        words = {t for n in (r["p1"], r["p2"]) for x in (n, to_base(n)) for t in _toks(x)[0]}
        found = {id(m): m for t in words for m in res.get(t, ())}
        return [m for m in found.values() if _orient(r, m, to_base)]
    filled = 0
    settled = _resmatch.settled_near(rows, need, lambda r: bool((r.get("total_games") or "").strip()))
    for i, m in _resmatch.assign(need, cands, today, settled=settled, normalize=to_base).items():
        r = need[i]
        if m["total"] is None or m["ret"]:
            r.update(total_games="RET", fav_won="", result="не доиграно")
        else:
            # кто выиграл, нужно лишь для текста разбора; тотал от направления не зависит и пишется всегда.
            # Направление неясно (две однофамилицы) -> fav_won пустой, счёт со стороны победительницы
            v, mv = _orient(r, m, to_base) or (r, m)
            fav_w = _fav_won(mv, v)
            fav_first = fav_w is not False
            r.update(total_games=str(m["total"]), fav_won="" if fav_w is None else str(int(fav_w)),
                     result=" ".join(f"{x}-{y}" if fav_first else f"{y}-{x}" for x, y in m["sets"]) if m["sets"] else f"{m['gw']}-{m['gl']}")
        r["result_id"] = _resmatch.result_id(m)
        r["checked_ts"] = ts
        filled += 1
    closed = fill_close(rows)
    if filled or gone or closed:
        _save(rows)
    return rows, filled, len(need) - filled


def fill_close(rows):
    """Кэфы закрытия «меньше» (последний кэф до старта) для матчей журнала из odds_history.csv — бесплатно, сколько есть:
    туда попадают матчи игроков, которых подтягивал fill. Формат колонки close: '16.5:Superbet.pl=1.72,STS.pl=1.80 17.5:…'.
    -> сколько строк дополнено."""
    need = [r for r in rows if not (r.get("close") or "").strip() and _done(r)]
    if not need or not os.path.exists(ODDS_HIST):
        return 0
    days = {r["match_day"] for r in need}
    idx = defaultdict(list)
    try:
        with open(ODDS_HIST, newline="", encoding="utf-8") as f:
            for o in csv.DictReader(f):
                d = (o.get("start") or "")[:10]
                if d in days and o.get("book") in CLOSE_BOOKS:
                    idx[d].append(o)
    except (OSError, csv.Error, UnicodeDecodeError):
        return 0
    n = 0
    for r in need:
        under, over = closing.collect(r, idx.get(r["match_day"], []))
        if under:
            r["close"], r["close_over"] = under, over
            n += 1
    return n


def _close(r: dict, column: str = "close") -> dict:
    """{линия: {контора: кэф закрытия}} из колонки close."""
    out = {}
    for part in (r.get(column) or "").split():
        L, _, rest = part.partition(":")
        try:
            offers = {b: p for b, _, k in (x.partition("=") for x in rest.split(",")) if (p := closing.price(k))}
            if offers:
                out[float(L)] = offers
        except ValueError:
            continue
    return out


def _taken(r):
    """{линия: кэф} «меньше» из колонки quotes (кэфы конторы на момент прогноза, auto/core --oddspapi)."""
    out = {}
    for q in (r.get("quotes") or "").split():
        if q.startswith("U") and "@" in q:
            try:
                L, k = q[1:].split("@")
                if (price := closing.price(k)) is not None:
                    out[float(L)] = price
            except ValueError:
                continue
    return out


def _level(r):
    m = re.match(r"\s*(W\d+)\b", r.get("tournament") or "")
    return m.group(1) if m else "?"


def _probs(r, kind="u"):
    out = {}
    for L in CORE_LINES:
        v = (r.get(f"{kind}{L:g}") or "").strip()
        if v:
            out[L] = float(v)
    return out


def _done(r):
    return (r.get("total_games") or "").strip().isdigit()


def _fm_fact(r):
    """Факт для остальных рынков из result (счёт со стороны фаворитки; только если fav_won известен) -> dict или None.
    Матч-тайбрейк третьим сетом ('1-0', '10-8') в геймы не входит, как и в модели (data.parse_games)."""
    if not _done(r) or r.get("fav_won") not in ("0", "1"):
        return None
    sets = []
    for t in (r.get("result") or "").split():
        m = re.match(r"^(\d+)-(\d+)", t)
        if not m:
            return None
        sets.append((int(m.group(1)), int(m.group(2))))
    if len(sets) not in (2, 3):
        return None
    won = sum(a > b for a, b in sets)
    if (won == 2) != (r["fav_won"] == "1"):
        return None                                    # счёт не согласуется с победительницей: не оцениваем
    games = [(a, b) for i, (a, b) in enumerate(sets) if not (i == 2 and (max(a, b) == 1 or max(a, b) >= 10))]
    return {"pat": f"{won}-{len(sets) - won}", "s1": "%d-%d" % sets[0], "s2": "%d-%d" % sets[1],
            "mar": sum(a - b for a, b in games), "s1g": sum(sets[0]), "gd": sum(b for _a, b in games),
            "gf": sum(a for a, _b in games), "won": r["fav_won"] == "1"}


def _fnum_or_none(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def fm_outcomes(r):
    """[(рынок, прогноз, сбылось 0/1)] остальных рынков строки r с фактом. Фора, тотал 1-го сета и тотал слабой — все линии вместе."""
    f = _fm_fact(r)
    if f is None:
        return []
    out = []

    def add(name, col, y):
        p = _fnum_or_none(r.get(col))
        if p is not None:
            out.append((name, p, int(y)))

    add("2:0", "p20", f["pat"] == "2-0")
    p21, p12 = _fnum_or_none(r.get("p21")), _fnum_or_none(r.get("p12"))
    if p21 is not None and p12 is not None:
        out.append(("3 сета", p21 + p12, int(f["pat"] in ("2-1", "1-2"))))
    add("1-й сет фаворитки", "ps1", _won(f["s1"]))
    add("2-й сет фаворитки", "ps2", _won(f["s2"]))
    for h in FM_HCP:
        add("фора фаворитки", f"h{h:g}", f["mar"] > h)
    for L in FM_S1U:
        add("1-й сет меньше", f"s1u{L:g}", f["s1g"] < L)
    for L in FM_GDU:
        add("слабая меньше", f"gdu{L:g}", f["gd"] < L)
    for L in FM_GFU:
        add("сильная меньше", f"gfu{L:g}", f["gf"] < L)
    add("тотал чётный", "pev", int(r["total_games"]) % 2 == 0)
    s1f = _won(f["s1"])
    for k in FM_COMBO:
        add("1-й сет / матч", f"c{k.lower()}", (k[0] == "F") == s1f and (k[1] == "F") == f["won"])
    for col, key, name in (("s1top", "s1", "счёт 1-го сета (самый вероятный)"), ("s2top", "s2", "счёт 2-го сета (самый вероятный)")):
        top = (r.get(col) or "").split()
        if top and ":" in top[0]:
            k, _, p = top[0].partition(":")
            if _fnum_or_none(p) is not None:
                out.append((name, float(p), int(f[key] == k)))
    return out


def _won(score):
    """'6-2' -> True: сет за фавориткой (счёт со стороны фаворитки)."""
    a, _, b = score.partition("-")
    return int(a) > int(b)


def fm_table(done):
    """Накоплено по остальным рынкам: прогноз в среднем → сбылось · n · Brier. -> [строка]."""
    G = defaultdict(lambda: [0, 0.0, 0, 0.0])
    for r in done:
        for name, p, y in fm_outcomes(r):
            g = G[name]
            g[0] += 1
            g[1] += p
            g[2] += y
            g[3] += (p - y) ** 2
    if not G:
        return []
    out = ["  Остальные рынки (с поправкой; прогноз → сбылось · n · Brier):"]
    for name, (n, s, y, b) in G.items():
        out.append(f"    {name}: {s / n:.0%} → {y / n:.0%} · {n} · {b / n:.3f}")
    return out


def pick_hit(r: dict) -> bool | None:
    """Зашёл ли главный выбор строки r: True / False, None — не считается (нет выбора, нет результата, RET).
    U<L>: total_games < L. H<h>: разница геймов фаворитки > h — из result (счёт со стороны фаворитки, матч-тайбрейк
    в геймы не входит, как в fm_outcomes); нужен известный fav_won, иначе направление счёта неясно и выбор не считается.
    W: fav_won."""
    code = (r.get("pick") or "").strip()
    if not code or not _done(r):
        return None
    try:
        if code.startswith("U"):
            return int(r["total_games"]) < float(code[1:])
        if code.startswith("H"):
            f = _fm_fact(r)
            return None if f is None else f["mar"] > float(code[1:])
    except ValueError:
        return None
    if code == "W":
        return {"1": True, "0": False}.get(r.get("fav_won"))
    return None


def _rel_color(r: dict) -> str | None:
    """Цвет рейтинга строки: из rel_color (G/Y/B/R), у старых строк — из rel по порогам (🔵 тогда не было)."""
    code = (r.get("rel_color") or "").strip().upper()
    for col, c in REL_CODES.items():
        if code == c:
            return col
    try:
        return _pick.color(float(r.get("rel") or ""))
    except ValueError:
        return None


def pick_lines(rows: list[dict], title: str = "Главный выбор") -> list[str]:
    """«Главный выбор: зашло X из Y (Z %)» и то же по цветам рейтинга (🟢, 🟡, 🔵, 🔴) и для пар с юниорскими матчами.
    Нет ни одного посчитанного выбора — []."""
    got = [(r, y) for r in rows for y in (pick_hit(r),) if y is not None]
    if not got:
        return []

    def part(items: list) -> str:
        n = len(items)
        k = sum(y for _r, y in items)
        return f"{k} из {n} ({k / n:.0%})"
    out = [f"  {title}: зашло {part(got)}"]
    by = []
    for c in _pick.COLORS:
        g = [x for x in got if _rel_color(x[0]) == c]
        if g:
            by.append(f"{c} {part(g)}")
    jun = [x for x in got if (x[0].get("junior_n") or "").strip()]
    if by:
        out.append("    по рейтингу: " + " · ".join(by))
    if jun:
        out.append(f"    с юниорскими матчами: {part(jun)}")
    return out


def _pick_note(r: dict) -> str:
    """' · выбор меньше 19.5 72% ✔' для строки разбора; нет выбора — ''."""
    code, y = (r.get("pick") or "").strip(), pick_hit(r)
    if not code:
        return ""
    p = _fnum_or_none(r.get("pick_p"))
    mark = "" if y is None else " ✔" if y else " ✘"
    return f" · выбор {_pick.code_text(code)}" + (f" {p:.0%}" if p is not None else "") + mark


@journal_locked("PRED_LOG")
def log_delivery(ev: dict, message: str, status: str) -> bool:
    """Снимок именно отправленной карточки. Строка прогноза может позже обновиться, снимок остаётся."""
    rows = read()
    day = datetime.date.fromordinal(ev["day"]).isoformat()
    i = _find(rows, day, ev["n1"], ev["n2"], to_base=_resmatch.base_namer())
    if i is None or rows[i].get("total_games"):
        return False
    r = rows[i]
    history = json.loads(r.get("deliveries") or "[]")
    if not isinstance(history, list):
        raise ValueError("Повреждена история доставки")
    now = datetime.datetime.now().astimezone()
    start = ev["meta"].get("ts")
    score, color, _ = _pick.reliability(ev)
    full = ev.get("full")
    snapshot = {
        "day": day, "start": start, "model": ev["meta"].get("model_id") or r.get("model") or _model_id(),
        "cal": cal.CAL_ID, "fm_cal": FULL_SHIFT_ID,
        "fav": ev["fav"], "dog": ev["dog"], "rel": score, "rel_color": REL_CODES[color],
        "p20": full[0]["sets"]["2-0"] if full else None,
        "junior_n": sum((ev.get("junior") or {}).values()), "qual": bool(ev.get("qual")),
        "picks": [[code, p] for code, _, p in _pick.shown_picks(ev)],
    }
    version = hashlib.sha256((json.dumps(snapshot, sort_keys=True) + message).encode()).hexdigest()
    history.append(dict(snapshot, version=version, status=status, ts=now.isoformat(),
                        late="?" if start is None else "1" if start <= now.timestamp() else ""))
    r["deliveries"] = json.dumps(history, ensure_ascii=False, separators=(",", ":"))
    _save(rows)
    return True


def published_cards(rows: list[dict]) -> list[dict]:
    """Каждая доставленная версия один раз. Факт со стороны опубликованной фаворитки, прогноз в snapshot."""
    cards, to_base = [], _resmatch.base_namer()
    for r in rows:
        deliveries = json.loads(r.get("deliveries") or "[]")
        seen = set()
        for d in deliveries:
            if d["status"] != "sent" or d["version"] in seen:
                continue
            seen.add(d["version"])
            start = datetime.datetime.fromtimestamp(d["start"]).strftime("%H:%M") if d["start"] is not None else ""
            view = dict(r, late=d["late"], start=start, snapshot=d)
            fav, dog, sent = map(to_base, (r["fav"], r.get("dog") or "", d["fav"]))
            if fav == dog or fav != sent:
                if dog == sent and fav != dog:
                    view["fav_won"] = {"1": "0", "0": "1"}.get(r.get("fav_won"), "")
                    view["result"] = " ".join("-".join(s.split("-")[::-1]) for s in r["result"].split())
                else:
                    view["fav_won"], view["result"] = "", ""
            cards.append(view)
    return cards


def _published(rows: list[dict], day: str) -> str:
    try:
        cards = published_cards(rows)
    except (ValueError, KeyError, TypeError):
        return "⚠ История доставки повреждена. Сверка публикаций невозможна."
    out = [f"ПРОГНОЗЫ ЗА {day} · доставлено версий: {len(cards)}"]
    for label, group in _by_time(cards):
        out.append(f"{label} · {len(group)}")
        n = hits = 0
        for view in group:
            d = view["snapshot"]
            notes = []
            for code, p in d["picks"]:
                hit = pick_hit(dict(view, pick=code))
                if hit is not None:
                    n += 1
                    hits += hit
                notes.append(f"{_pick.code_text(code)} {p:.0%} " + {True: "✔", False: "✘", None: "—"}[hit])
            score = view.get("result") or "результата ещё нет"
            out.append(f"  {d['fav']} — {d['dog']} ({score}) · " + " · ".join(notes))
        if n:
            out.append(f"  Опубликованные выборы: зашло {hits} из {n}")
    return "\n".join(out)


def _sent_to_chat(r: dict) -> bool:
    """Проходила ли строка журнала условия чата (pick.chat_ok) — по колонкам rel, rel_color, pick, p20."""
    col = next((c for c, code in REL_CODES.items() if code == (r.get("rel_color") or "")), "")
    score = _fnum_or_none(r.get("rel"))
    return score is not None and _pick.chat_ok(score, col, bool((r.get("pick") or "").strip()), _fnum_or_none(r.get("p20")))


def timing(r: dict) -> str:
    """Время прогноза по журналу. До появления late=? неизвестный старт виден по отсутствию ЧЧ:ММ."""
    if r.get("late") == "1":
        return "late"
    if r.get("late") == "?" or ("start" in r and not re.search(r"\b(?:[01]\d|2[0-3]):[0-5]\d\b", r["start"] or "")):
        return "unknown"
    return "early"


_TIMES = {"early": "До старта", "late": "После времени старта", "unknown": "Время старта неизвестно"}


def _by_time(rows: list[dict]) -> list[tuple[str, list[dict]]]:
    groups = defaultdict(list)
    for r in rows:
        groups[timing(r)].append(r)
    return [(label, groups[k]) for k, label in _TIMES.items() if groups[k]]


def review_text(rows: list[dict], day: str | None = None, sel_only: bool = True, chat: bool = False) -> str:
    """Разбор: прогнозы за день (по умолчанию вчера) против факта + накопленная калибровка. -> текст.
    chat=True (для Telegram): в списке дня только пары, проходившие условия чата; накопленное — по всем, как раньше."""
    day = day or (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    d = datetime.date.fromisoformat(day)
    pick = [r for r in rows if r["match_day"] == day and (not sel_only or _is_sel(r["verdict"]))]
    if chat:
        logged = [r for r in rows if r["match_day"] == day and r.get("deliveries")]
        if logged:
            return _published(logged, day)
        pick = [r for r in pick if _sent_to_chat(r)]
    who = "по условиям чата" if chat else "кандидаты отбора"
    out = [f"ПРОГНОЗЫ ЗА {DAY_RU[d.weekday()]} {d.strftime('%d.%m')}: {len(pick)} ({who})"]
    if chat and pick:
        out.append("Архив по условиям отбора. Доставка не подтверждена.")
    for label, group in _by_time(pick):
        out.append(f"{label} · {len(group)}")
        out += _day_lines(group)
    out += calib_table(rows, sel_only=sel_only)
    return "\n".join(out)


def _day_lines(pick: list[dict]) -> list[str]:
    out = []
    hits = n = 0
    clvs = []
    for r in sorted(pick, key=lambda r: r.get("start") or ""):
        pc = _probs(r)
        L = cal.main_line(pc)
        if not _done(r):
            why = "не доиграно" if r.get("total_games") == "RET" else "результата ещё нет в базе"
            out.append(f"  · {r['fav']} — {r['dog']}: {why}" + (f" (прогноз <{L:g} {pc[L]:.0%})" if L else ""))
            continue
        tg = int(r["total_games"])
        if L is None:
            out.append(f"  · {r['fav']} — {r['dog']}: {tg} геймов ({r['result']})" + _pick_note(r))
            continue
        ok = tg < L
        n += 1
        hits += ok
        cl, tk = _close(r).get(L, {}), _taken(r).get(L)
        mkt = ""
        if cl:
            q, fair = closing.market(cl, _close(r, "close_over").get(L, {}))
            mkt = f" · рынок без маржи {q:.0%}" if fair else f" · по одной цене с маржой ≈{q:.0%}"
            if tk and "Superbet.pl" in cl and closing.superbet(r):
                clv = tk / cl["Superbet.pl"] - 1
                clvs.append(clv)
                mkt += f" · Superbet утром @{tk:.2f} → к старту @{cl['Superbet.pl']:.2f} (CLV {clv:+.0%})"
        f2 = next(((p, y) for nm, p, y in fm_outcomes(r) if nm == "2:0"), None)
        out.append(f"  {'✔' if ok else '✘'} {r['fav']} — {r['dog']}: {tg} геймов ({r['result']}) · прогноз <{L:g} {pc[L]:.0%}"
                   + (f" · 2:0 {f2[0]:.0%} {'✔' if f2[1] else '✘'}" if f2 else "")
                   + {"1": "", "0": " · фаворитка проиграла"}.get(r.get("fav_won"), " · кто выиграл, не ясно (однофамилицы)") + mkt
                   + _pick_note(r) + (" · прогноз записан после времени по расписанию" if r.get("late") == "1" else ""))
    if n:
        exp = sum(_probs(r)[cal.main_line(_probs(r))] for r in pick if _done(r) and _probs(r))
        out.append(f"  Итого: зашло {hits} из {n}; по прогнозу ожидалось ≈{exp:.1f}")
    out += pick_lines(pick, "Главный выбор за день")
    if clvs:
        out.append(f"  CLV (Superbet: кэф утром против кэфа к старту): в среднем {sum(clvs) / len(clvs):+.1%} по {len(clvs)} матчам"
                   " — плюс значит, что бот брал цену лучше рынка")
    return out


def calib_table(rows: list[dict], sel_only: bool = True,
                edges: tuple = (0.0, 0.4, 0.5, 0.6, 0.7, 0.8, 1.01)) -> list[str]:
    """Основная выборка до старта. Поздние прогнозы и неизвестный старт — отдельные таблицы."""
    done = [r for r in rows if _done(r) and (not sel_only or _is_sel(r["verdict"]))]
    out = []
    for label, group in _by_time(done):
        out.append(f"{label} · {len(group)} с результатом")
        out.extend(_calib_group(group, edges))
    return out


def _calib_group(done: list[dict], edges: tuple) -> list[str]:
    B = defaultdict(lambda: [0, 0.0, 0.0, 0, 0.0])      # n, сумма прогноза с поправкой, сумма сырого, попаданий, Brier
    for r in done:
        tg = int(r["total_games"])
        raw = _probs(r, "m")
        for L, pc in _probs(r).items():
            y = 1 if tg < L else 0
            b = next(i for i in range(len(edges) - 1) if edges[i] <= pc < edges[i + 1])
            B[b][0] += 1
            B[b][1] += pc
            B[b][2] += raw.get(L, pc)
            B[b][3] += y
            B[b][4] += (pc - y) ** 2
    first = min(r["match_day"] for r in done)
    out = [f"Накоплено с {first[8:10]}.{first[5:7]}: матчей с результатом {len(done)}; «меньше» по линиям 13.5–18.5:"]
    for b in sorted(B):
        n, s, sr, y, _br = B[b]
        out.append(f"  прогноз {edges[b]:.0%}–{min(edges[b + 1], 1):.0%}: в среднем {s / n:.0%} → сбылось {y / n:.0%} · {n}")
    out += metrics(done)
    out += pick_lines(done, "Главный выбор (накоплено)")
    out += fm_table(done)
    if len(done) < 100:
        out.append("  Пока мало для вывода (нужно 100–200+ матчей).")
    return out


def _ll(p, y):
    p = min(max(p, 1e-4), 1 - 1e-4)
    return -math.log(p if y else 1 - p)


def metrics(done):
    """Brier и log loss (меньше — лучше) по всем линиям: с поправкой, сырая модель и, где есть кэфы закрытия, рынок без маржи;
    попадания главной линии по уровням турнира; средний CLV Superbet. -> [строка]."""
    S = {"u": [0, 0.0, 0.0], "m": [0, 0.0, 0.0]}
    markets = defaultdict(lambda: [0, 0.0, 0.0])
    lvl = defaultdict(lambda: [0, 0, 0.0])
    byL = defaultdict(lambda: [0, 0, 0.0])                    # линия -> n, сбылось, сумма прогноза с поправкой
    clvs = []
    for r in done:
        tg = int(r["total_games"])
        pc, raw, cl, tk = _probs(r), _probs(r, "m"), _close(r), _taken(r)
        for L, p in pc.items():
            g = byL[L]
            g[0] += 1
            g[1] += tg < L
            g[2] += p
        for kind, pr in (("u", pc), ("m", raw)):
            for L, p in pr.items():
                y = tg < L
                S[kind][0] += 1
                S[kind][1] += (p - y) ** 2
                S[kind][2] += _ll(p, y)
        over = _close(r, "close_over")
        for L, books in cl.items():
            if L in pc and books:
                q, fair = closing.market(books, over.get(L, {}))
                mk = markets["две стороны без маржи" if fair else "одна цена с маржой"]
                y = tg < L
                mk[0] += 1
                mk[1] += (q - y) ** 2
                mk[2] += (pc[L] - y) ** 2
            if L in tk and "Superbet.pl" in books and closing.superbet(r):
                clvs.append(tk[L] / books["Superbet.pl"] - 1)
        L = cal.main_line(pc)
        if L is not None:
            g = lvl[_level(r)]
            g[0] += 1
            g[1] += tg < L
            g[2] += pc[L]
    out = []
    n, b, ll = S["u"]
    if n:
        nm, bm, llm = S["m"]
        out.append(f"  Brier {b / n:.3f} · log loss {ll / n:.3f} (сырая модель: {bm / max(nm, 1):.3f} · {llm / max(nm, 1):.3f}); меньше — лучше")
    for label, (count, market_loss, model_loss) in sorted(markets.items()):
        out.append(f"  Против рынка ({label}, {count}): Brier бота {model_loss / count:.3f}, рынка {market_loss / count:.3f}")
    if byL:                                                    # на истории 18.5 у кандидатов была завышена (CHANGELOG 26.11.2026)
        out.append("  По линиям (прогноз → факт): " + " · ".join(
            f"<{L:g} {g[2] / g[0]:.0%}→{g[1] / g[0]:.0%}" for L, g in sorted(byL.items())))
    if lvl:
        out.append("  Главная линия по уровням: " + " · ".join(
            f"{k} {g[1]}/{g[0]} (ждали {g[2]:.1f})" for k, g in sorted(lvl.items(), key=lambda t: (t[0] == "?", t[0]))))
    if clvs:
        out.append(f"  CLV Superbet в среднем {sum(clvs) / len(clvs):+.1%} по {len(clvs)} линиям")
    return out


def pred_review_cmd(a):
    """pred-review: дописать факт и показать разбор за день (по умолчанию вчера)."""
    from ..integrations.telegram import tg_send
    with journal_lock(PRED_LOG):                # только чтение + дописывание; Telegram (может ждать минутами) — без блокировки
        rows = read()
        if not rows:
            print(f"Журнал {os.path.basename(PRED_LOG)} пуст: его ведёт auto (и core) при каждом запуске.")
            return
        rows, filled, left = fill_results(rows)
    print(f"Результатов дописано: {filled}; ещё ждут: {left} (результаты попадают в базу через auto).")
    day, sel_only = getattr(a, "day", None), not getattr(a, "all", False)
    print(review_text(rows, day, sel_only=sel_only))
    if getattr(a, "telegram", False):
        ok, msg = tg_send(review_text(rows, day, sel_only=sel_only, chat=True))
        print(("✔ " if ok else "✘ ") + msg)

"""Юніорські матчі гравчинь, які недавно перейшли в дорослий теніс (рішення власника 08.12.2026).

Окремо від бази: build і model.json їх не бачать, файли data/junior/*.csv (config.JUNIOR_DIR) пише інший модуль.
apply дає КОПІЮ контексту core_match, де PSR і Elo гравчині оновлено її юніорськими матчами з вагою JUNIOR_W
(поверх дорослого стану, у хронології юніорських матчів); сам контекст не змінюється. Формули оновлення не дублюються:
звичайне оновлення (Core.observe, Elo.update) рахується на маленькій чернетці, і береться JUNIOR_W його зміни.
Прогноз показується з юніорськими матчами і без них: evaluate отримує функцію оцінки (core_match з усіма параметрами)
від виклику — оцінки розкладу (core_cmds._evaluate) і recheck — і рахує обидва варіанти; захисти — за дорослими матчами
(adult_guards). Тут, а не в core_cmds: recheck (integrations/oddspapi) не може імпортувати core_cmds (цикл імпортів)."""
import copy, csv, glob, math, os
from collections.abc import Callable, Iterable

from .config import (
    FAV_MIN_N, STALE_DAYS,
    G_OFF_VAR0, G_VAR0, JUNIOR_DIR, JUNIOR_MAX_ADULT_N, JUNIOR_MAX_AGE_DAYS, JUNIOR_OPP_SHIFT, JUNIOR_RECENT_DAYS,
    JUNIOR_W, MAX_STAKE_PCT, ROUND_ORDER, START_ELO, SURFACES,
)
from .core.state import P_H, P_LAST, P_N, P_W, Core, _dord, _new_prof, _sig
from . import name_links
from .data import _link_chains, _link_key, _surface, owner_links, parse_games, parse_sets
from .ratings import GSHARE_SLOPE, Elo


# ---------- читання ----------
def _row(r: dict) -> dict | None:
    """Рядок CSV -> юніорський матч або None. W/O, RET і незрозумілий рахунок рейтинг не рухають (як у Core.observe),
    тому не беруться зовсім. Рахунок — з боку переможниці; матч-тайбрейк третім сетом (mtb=True, як імпорт Flashscore)."""
    try:
        date = int(str(r.get("tourney_date") or "").strip())
    except ValueError:
        return None
    w, l = (r.get("winner_name") or "").strip(), (r.get("loser_name") or "").strip()
    if not w or not l or w == l:
        return None
    score = (r.get("score") or "").strip()
    sets, pg = parse_sets(score, True), parse_games(score, True)
    if not sets or not pg:
        return None
    return {"date": date, "day": _dord(date), "w": w, "l": l, "surface": _surface(r.get("surface")),
            "week": r.get("date_precision") != "day",
            "gw": pg[0], "gl": pg[1], "ret": False, "sets": sets, "rd": (r.get("round") or "").strip().upper()}


def load(path: str | None = None, merged: dict | None = None) -> dict[str, list[dict]]:
    """Ім'я -> юніорські матчі цієї гравчині (обидві учасниці), за зростанням дати (у межах дня — за раундом).
    path=None — config.JUNIOR_DIR. Немає папки — {}. Повтор матчу (та сама дата й пара) в кількох файлах береться раз."""
    path = JUNIOR_DIR if path is None else path
    if not os.path.isdir(path):
        return {}
    links = owner_links()
    chains, _ = _link_chains(links)
    merged = merged or {}

    def resolve(name: str) -> str:
        if name.lower() in merged:
            return merged[name.lower()]
        target = chains.get(_link_key(name))
        if target and name_links.decided(name, target[1], links) != name_links.OTHER:
            name = target[1]
        return merged.get(name.lower(), name)

    seen, out = set(), {}
    for fn in sorted(glob.glob(os.path.join(path, "*.csv"))):
        with open(fn, newline="", encoding="utf-8-sig", errors="replace") as f:
            for r in csv.DictReader(f):
                m = _row(r)
                if m is None:
                    continue
                m["w"], m["l"] = resolve(m["w"]), resolve(m["l"])
                if m["w"] == m["l"] or (m["date"], m["w"], m["l"]) in seen:
                    continue
                seen.add((m["date"], m["w"], m["l"]))
                out.setdefault(m["w"], []).append(m)
                out.setdefault(m["l"], []).append(m)
    for ms in out.values():
        ms.sort(key=lambda m: (m["day"], ROUND_ORDER.get(m["rd"], 9)))
    return out


# ---------- копія контексту лише з потрібним (copy-on-write) ----------
def _cow_core(C: Core, names: Iterable[str]) -> Core:
    """Новий Core з поверхневими копіями словників і глибокими копіями записів цих гравчинь.
    Решта записів спільні з C: apply їх не змінює, а записи своїх гравчинь лише замінює новими списками."""
    C2 = copy.copy(C)
    C2.g = dict(C.g)
    C2.off = {s: dict(d) for s, d in C.off.items()}
    C2.prof = dict(C.prof)
    for p in names:
        if p in C.g:
            C2.g[p] = list(C.g[p])
        for s, d in C.off.items():
            if p in d:
                C2.off[s][p] = list(d[p])
        if p in C.prof:
            C2.prof[p] = copy.deepcopy(C.prof[p])
    return C2


def _cow_elo(elo: Elo) -> Elo:
    """Копія Elo: словники копіюються (числа незмінні), defaultdict лишаються defaultdict з тими ж типовими значеннями."""
    E2 = copy.copy(elo)
    E2.r, E2.n = elo.r.copy(), elo.n.copy()
    E2.rs, E2.ns = elo.rs.copy(), elo.ns.copy()
    for s in list(E2.rs):
        E2.rs[s] = E2.rs[s].copy()
    for s in list(E2.ns):
        E2.ns[s] = E2.ns[s].copy()
    return E2


# ---------- зважене оновлення ----------
def _elo_debut(base: float = START_ELO) -> float:
    """Elo юніорської суперниці, якої немає в дорослій базі: аналог Core.mu0 + JUNIOR_OPP_SHIFT для PSR.
    base — рівень дебютанток пулу Elo (Elo.start(): з нього стартує нова гравчиня бази). Без config.ELO_ROOKIE Elo його
    не вчить і base = START_ELO; з ним — навчений рівень (загальний чи покриття). Зсув JUNIOR_OPP_SHIFT задано в логіті
    частки геймів; у ймовірність перемоги його переводить обернена запасна формула Totals.p_game (частка геймів =
    0.5 + GSHARE_SLOPE·(p − 0.5)), у бали — шкала Elo.prob. −0.15 дає ≈ −48 балів. На даних не перевірено."""
    p = 0.5 + (_sig(-JUNIOR_OPP_SHIFT) - 0.5) / GSHARE_SLOPE       # дебютантка бази проти юніорки
    p = min(max(p, 0.01), 0.99)
    return base - 400.0 * math.log10(p / (1.0 - p))


def _psr_step(C: Core, C2: Core, p: str, opp: str, m: dict) -> None:
    """Один юніорський матч у PSR гравчині p (C2.g, C2.off): JUNIOR_W зміни, яку дав би Core.observe.
    Суперниця: з дорослої бази — її поточний рейтинг з C (сама вона не оновлюється); інакше mu0 + JUNIOR_OPP_SHIFT
    з дисперсією G_VAR0 (без поправки покриття, як у невідомої гравчині в Core.rating)."""
    d, s = m["day"], m["surface"]
    sc = Core()                                  # чернетка: t0=None, тож рівень дебютанток mu0 вона не вчить
    sc.mu0 = C2.mu0
    if p in C2.g:
        sc.g[p] = list(C2.g[p])
    if s in sc.off and p in C2.off.get(s, {}):
        sc.off[s][p] = list(C2.off[s][p])
    if opp in C.g:
        sc.g[opp] = list(C.g[opp])
        o = C.off.get(s, {}).get(opp)
        if o is not None and s in sc.off:
            sc.off[s][opp] = list(o)
    else:
        sc.g[opp] = [C.mu0 + JUNIOR_OPP_SHIFT, G_VAR0, d]
        if s in sc.off:
            sc.off[s][opp] = [0.0, 0.0]
    before = list(sc.g[p]) if p in sc.g else None
    r0, v0, _ = sc.rating(p, None, d)            # без покриття: рейтинг і дисперсія з дрейфом до дня матчу
    o_old = sc.off[s].get(p, [0.0, G_OFF_VAR0]) if s in sc.off else None
    o_old = list(o_old) if o_old is not None else None
    sc.observe(m, d)
    after = sc.g.get(p)
    if after is None or after == before:         # матч рейтинг не рухає (менше 8 геймів)
        return
    C2.g[p] = [r0 + JUNIOR_W * (after[0] - r0), v0 - JUNIOR_W * (v0 - after[1]), max(before[2] if before else d, d)]
    if o_old is not None:
        o_new = sc.off[s][p]
        C2.off[s][p] = [o_old[0] + JUNIOR_W * (o_new[0] - o_old[0]), o_old[1] - JUNIOR_W * (o_old[1] - o_new[1])]


def _elo_step(elo: Elo, E2: Elo, p: str, opp: str, m: dict, n_p: float, ns_p: float) -> None:
    """Один юніорський матч в Elo гравчині p (загальний і на покритті): JUNIOR_W зміни, яку дав би Elo.update.
    n_p, ns_p — скільки матчів «зараховано» перед цим (дорослі + JUNIOR_W на кожен юніорський): від них залежить K.
    Суперниця з дорослої бази — її поточний Elo з elo; інакше _elo_debut(рівень дебютанток пулу)."""
    s = m["surface"]
    known = elo.n.get(opp, 0) > 0
    sc = Elo()                                   # невідомі в базі — з рівня дебютанток пулу, без записів у elo
    sc.r[p], sc.n[p] = E2.r[p], n_p
    sc.r[opp], sc.n[opp] = (elo.r[opp], elo.n.get(opp, 0)) if known else (_elo_debut(elo.start()), 0)
    surf = s in SURFACES
    if surf:
        sc.rs[s][p], sc.ns[s][p] = E2.surf_rating(p, s), ns_p
        sc.rs[s][opp], sc.ns[s][opp] = ((elo.surf_rating(opp, s), elo.ns.get(s, {}).get(opp, 0)) if known
                                        else (_elo_debut(elo.start(s)), 0))
    r0 = sc.r[p]
    rs0 = sc.rs[s][p] if surf else None
    sc.update(m["w"], m["l"], s)
    E2.r[p] = r0 + JUNIOR_W * (sc.r[p] - r0)
    if surf:
        E2.rs[s][p] = rs0 + JUNIOR_W * (sc.rs[s][p] - rs0)


def _counted(k: int) -> int:
    """Скільки юніорських матчів іде в лічильники: floor(JUNIOR_W·k) (запас 1e-9 від похибки множення)."""
    return math.floor(JUNIOR_W * k + 1e-9)


def _apply_player(C: Core, elo: Elo, C2: Core, E2: Elo, p: str, ms: list[dict]) -> None:
    """Усі юніорські матчі гравчині p — у хронології — у C2 і E2; потім лічильники й профіль."""
    n0 = E2.n.get(p, 0)
    ns0 = {s: E2.ns.get(s, {}).get(p, 0) for s in SURFACES}
    ks = dict.fromkeys(SURFACES, 0)
    for i, m in enumerate(ms):
        opp = m["l"] if m["w"] == p else m["w"]
        s = m["surface"]
        _psr_step(C, C2, p, opp, m)
        _elo_step(elo, E2, p, opp, m, n0 + JUNIOR_W * i, ns0.get(s, 0) + JUNIOR_W * ks.get(s, 0))
        if s in ks:
            ks[s] += 1
    E2.n[p] = n0 + _counted(len(ms))
    for s, k in ks.items():
        if k:
            E2.ns[s][p] = ns0[s] + _counted(k)
    # профіль: число матчів, перемоги (у тій самій частці, що в юніорських матчах) і останній матч;
    # історія (форма), розгроми й покриття лишаються дорослими
    pr = C2.prof.get(p)
    if pr is None:
        pr = C2.prof[p] = _new_prof()
    k = _counted(len(ms))
    pr[P_N] += k
    pr[P_W] += round(k * sum(m["w"] == p for m in ms) / len(ms))
    if ms[-1]["day"] > pr[P_LAST]:
        pr[P_LAST] = ms[-1]["day"]


def _eligible(C: Core, juniors: dict, p: str, day: int) -> list[dict]:
    """Юніорські матчі p, що підуть у копію: менше JUNIOR_MAX_ADULT_N дорослих матчів, матч строго до day і не
    старший за JUNIOR_MAX_AGE_DAYS."""
    pr = C.prof.get(p)
    if (pr[P_N] if pr else 0) >= JUNIOR_MAX_ADULT_N:
        return []
    return [m for m in juniors.get(p, ()) if day - JUNIOR_MAX_AGE_DAYS <= m["day"]
            and m["day"] + (6 if m.get("week") else 0) < day]


def apply(ctx: dict, n1: str, n2: str, surf: str, day: int,
          juniors: dict | None = None) -> tuple[dict, dict[str, int]]:
    """Контекст core_match з юніорськими матчами гравчинь пари -> (копія ctx, {ім'я: скільки юніорських матчів узято}).
    Не застосувалось ні до кого -> (той самий ctx, {}). day — порядковий номер дня матчу; juniors=None — load().
    surf (покриття матчу) не потрібне: кожен юніорський матч оновлює рейтинг на своєму покритті; лишено, щоб виклик
    був такий самий, як у core_match. ctx і все в ньому не змінюються: копіюються лише записи двох гравчинь."""
    del surf
    if juniors is None:
        juniors = load(merged=ctx.get("merged"))
    C, elo = ctx["C"], ctx["elo"]
    picks = {}
    for p in dict.fromkeys((n1, n2)):
        ms = _eligible(C, juniors, p, day)
        if ms:
            picks[p] = ms
    if not picks:
        return ctx, {}
    C2, E2 = _cow_core(C, picks), _cow_elo(elo)
    for p, ms in picks.items():
        _apply_player(C, elo, C2, E2, p, ms)
    return dict(ctx, C=C2, elo=E2), {p: len(ms) for p, ms in picks.items()}


# ---------- оцінка з юніорськими і захисти за дорослими матчами ----------
def cached(ctx: dict) -> dict[str, list[dict]]:
    """load() один раз на контекст, тобто на запуск (research і recheck оцінюють матчі по одному тим самим ctx)."""
    if "juniors" not in ctx:
        ctx["juniors"] = load(merged=ctx.get("merged"))
    return ctx["juniors"]


def evaluate(ctx: dict, n1: str, n2: str, day: int, run: Callable[[dict], dict]) -> dict:
    """run(ctx) — оцінка пари (core_match). Є юніорські матчі гравчинь пари — оцінка з ними, ev["junior"] =
    {ім'я: скільки матчів}, ev["alt"] = run(ctx) без них, і захисти — за дорослими матчами (adult_guards).
    Немає — просто run(ctx)."""
    ctx2, info = apply(ctx, n1, n2, "", day, cached(ctx))
    ev = run(ctx2)
    if info:
        ev["junior"], ev["alt"] = info, run(ctx)
        adult_guards(ev, ev["alt"])
    return ev


def adult_dog_n(ev: dict) -> int:
    """Дорослих матчів у слабкої: ev["alt"]["D"]["n"] (оцінка без юніорських), без alt — ev["D"]["n"]. Якщо без
    юніорських фаворитка інша, слабка ev — фаворитка alt: тоді менше з двох чисел (не губиться жодне застереження)."""
    def n(e: dict, side: str) -> int:
        return (e.get(side) or {}).get("n") or 0
    alt = ev.get("alt")
    if not alt:
        return n(ev, "D")
    return n(alt, "D") if alt.get("dog") == ev.get("dog") else min(n(alt, "D"), n(alt, "F"))


def adult_guards(ev: dict, alt: dict) -> None:
    """Захисти за ДОРОСЛИМИ матчами (рішення власника 08.12.2026): юніорські уточнюють силу й прогноз, але не відкривають
    пари, виключені без них, і не знімають застережень. Змінює ev на місці (alt — та сама оцінка без юніорських):
    виключення alt -> ВИКЛЮЧЕНО; фаворитка ev з < FAV_MIN_N дорослими -> fav_unknown; у слабкої 0 дорослих і СТАВКА ->
    КАНДИДАТ, ПЕРЕВІР СУПЕРНИЦЮ; менше 3 дорослих у слабкої або давно немає дорослих матчів (> 120 дн. у фаворитки,
    > STALE_DAYS у слабкої) — стеля ставки вдвічі нижча (як у core_match); «даних недостатньо» alt переходить в ev.
    core_match не змінюється."""
    if alt["excl"]:
        codes = {c for c, _a in alt["excl"]}
        ev["excl"] = list(alt["excl"]) + [x for x in ev["excl"] if x[0] not in codes]
        ev["verdict"] = "ВИКЛЮЧЕНО"
        ev["best"] = ev["stake"] = ev["cap"] = None
    fn = (alt["F"] if alt.get("fav") == ev.get("fav") else alt["D"])["n"]     # дорослих матчів у фаворитки ev
    if fn < FAV_MIN_N and not any(c == "fav_unknown" for c, _a in ev["excl"]):
        ev["excl"] = [("fav_unknown", (fn, FAV_MIN_N))] + list(ev["excl"])  # юніорські зробили фавориткою недосвідчену
        ev["verdict"] = "ВИКЛЮЧЕНО"
        ev["best"] = ev["stake"] = ev["cap"] = None
    dn = adult_dog_n(ev)
    if dn == 0 and ev["verdict"] == "СТАВКА":
        ev["verdict"] = "КАНДИДАТ, ПЕРЕВІР СУПЕРНИЦЮ"     # як у core_match: без перевірки суперниці ставку не радимо
        ev["best"] = ev["stake"] = ev["cap"] = None
    b = ev["best"]
    side = {alt["F"].get("name"): alt["F"], alt["D"].get("name"): alt["D"]}  # дорослі профілі за іменем
    fd, dd = (side.get(ev["fav"]) or {}).get("days") or 0, (side.get(ev["dog"]) or {}).get("days") or 0
    stale = fd > 120 or dd > STALE_DAYS              # як у core_match, але за дорослими матчами (юніорські не «освіжають»)
    if b and (dn < 3 or stale) and b["cap_pct"] >= MAX_STAKE_PCT:
        b["cap_pct"] = MAX_STAKE_PCT * 0.5
        b["cap_why"] = "про слабку майже немає даних" if dn < 3 else "в однієї з гравчинь давно немає свіжих матчів у базі"
        b["f"] = min(b["f"], b["cap_pct"])
        if ev.get("bankroll"):
            ev["stake"] = min(b["f"] * ev["bankroll"], ev["cap"])
    if alt["conf"] == "даних недостатньо":
        ev["conf"] = alt["conf"]


def recent_pro(ctx: dict, name: str, day: int) -> bool:
    """«Можливо, недавно перейшла з юніорів»: менше JUNIOR_MAX_ADULT_N дорослих матчів і всі вони не старші за
    JUNIOR_RECENT_DAYS до day (ordinal). 0 матчів — теж True. За ctx["dq"] (dataquality.Live): dq.json зберігає дати
    лише за ≈400 днів, тому умова — «дат в історії стільки ж, скільки матчів, і найраніша не старша за поріг».
    Без dq — за профілем C.prof: історія P_H там лише з останніх матчів, тож так само потрібна повна історія."""
    dq = ctx.get("dq")
    if dq is not None:
        h = dq.hist.p.get(name)
        n, dates = (h["n"], [_dord(d) for d in h["dates"]]) if h else (0, [])
    else:
        pr = ctx["C"].prof.get(name)
        n, dates = (pr[P_N], [e[0] for e in pr[P_H]]) if pr else (0, [])
    if n == 0:
        return True
    if n >= JUNIOR_MAX_ADULT_N or len(dates) != n:
        return False
    return day - min(dates) <= JUNIOR_RECENT_DAYS

"""Core Engine: стан (PSR, профілі гравчинь), ознаки матчу."""
import datetime, math, os, re, sys

from ..util import level_group
from ..config import (
    G_DRIFT, G_MU_RATE, G_MU_WARMUP, G_OFF_VAR0, G_OFF_VARMIN, G_RHO, G_VAR0, G_VARMAX, HIST_N, SURFACES,
)


class NoCore(Exception):
    """model.json не годиться для Core Engine: потрібен build. Текст винятку — причина одним реченням."""

    def __init__(self, why: str = "У model.json ще немає Core Engine (модель зібрана старою версією).") -> None:
        super().__init__(why)


class NoPrior(NoCore):
    """Модель не відповідає перемикачам: пріор малознаної слабкої увімкнено, а в model.json його блоку немає або він
    іншої версії; або Elo зібрано з іншим значенням ELO_ROOKIE. Потрібен build (auto робить його сам)."""


def _me():
    return "python3 " + os.path.basename(sys.argv[0] or "itf_bot.py")


def _sig(x):
    if x > 30.0:
        return 1.0
    if x < -30.0:
        return 0.0
    return 1.0 / (1.0 + math.exp(-x))


def _lin(x, lo, hi):
    v = (x - lo) / (hi - lo)
    return 0.0 if v < 0.0 else 1.0 if v > 1.0 else v


def _c01(v):
    return 0.0 if v < 0.0 else 1.0 if v > 1.0 else v


_DORD = {}


def _dord(d):
    """YYYYMMDD -> порядковий номер дня (з кешем)."""
    v = _DORD.get(d)
    if v is None:
        y, mo, dd = d // 10000, (d // 100) % 100, d % 100
        try:
            v = datetime.date(y, mo, dd).toordinal()
        except ValueError:
            v = datetime.date(max(y, 1), min(max(mo, 1), 12), 1).toordinal()
        _DORD[d] = v
    return v


def _date_shift(d, days):
    x = datetime.date.fromordinal(_dord(d) + days)
    return x.year * 10000 + x.month * 100 + x.day


def _dstr(day):
    return datetime.date.fromordinal(day).strftime("%d.%m.%Y")


# ---------- стан: рейтинг сили (PSR) і профілі ----------
(P_N, P_W, P_LAST, P_HL, P_LC, P_BW, P_WC, P_U16, P_CM, P_UN, P_UW, P_UG, P_UT,
 P_FN, P_FW, P_FG, P_FT, P_BEAT, P_RET, P_WO, P_LWO, P_SURF, P_H) = range(23)


def _new_prof():
    return [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0.0, 0, 0, 0, {}, []]


class Core:
    """Player Strength Rating + профілі гравчинь. Оновлюється матч за матчем у хронології.
    PSR рахується по ГЕЙМАХ (а не лише перемога/поразка) і враховує: рівень суперниці (очікування проти неї),
    покриття (окрема поправка), свіжість (невизначеність росте, поки гравчиня не грає) і розмір вибірки
    (чим менше матчів, тим ширша невизначеність). Одиниця всередині: логіт частки виграних геймів."""

    def __init__(self):
        self.g = {}                              # ім'я -> [рейтинг, дисперсія, день останнього оновлення]
        self.off = {s: {} for s in SURFACES}     # покриття -> ім'я -> [поправка, дисперсія]
        self.prof = {}                           # ім'я -> профіль (список, індекси P_*)
        self.mu0 = 0.0                           # середній рівень дебютанток
        self.t0 = None
        self.dups = 0
        self.med, self.sd, self.n_active = 0.0, 0.6, 0

    def rating(self, p, surf, day):
        """(рейтинг з поправкою на покриття, дисперсія, рейтинг без покриття) станом на день day."""
        e = self.g.get(p)
        if e is None:
            return self.mu0, G_VAR0, self.mu0
        var = e[1] + G_DRIFT * (day - e[2]) if day > e[2] else e[1]
        if var > G_VARMAX:
            var = G_VARMAX
        d = self.off.get(surf)
        if d is None:
            return e[0], var, e[0]
        o = d.get(p)
        if o is None:
            return e[0], var + G_OFF_VAR0, e[0]
        return e[0] + o[0], var + o[1], e[0]

    def psr(self, r):
        """Шкала для людини: 50 = середня активна гравчиня бази, 15 пунктів = одне стандартне відхилення."""
        return min(max(50.0 + 15.0 * (r - self.med) / (self.sd or 0.6), 1.0), 99.0)

    def psr_pm(self, var):
        return 15.0 * math.sqrt(var) / (self.sd or 0.6)

    def is_dup(self, m, day):
        pr = self.prof.get(m["w"])
        if not pr:
            return False
        gw, gl = m["gw"] or 0, m["gl"] or 0
        for e in pr[P_H][-3:]:
            if e[0] == day and e[1] == m["l"] and e[2] == 1 and e[3] == gw and e[4] == gl:
                return True
        return False

    def walkover(self, loser, day):
        pr = self.prof.get(loser)
        if pr is None:
            pr = self.prof[loser] = _new_prof()
        pr[P_WO] += 1
        pr[P_LWO] = day

    def observe(self, m, day):
        """Матч відбувся (m['w'] перемогла): оновити профілі обох і рейтинги."""
        w, l, surf = m["w"], m["l"], m["surface"]
        rw, vw, _ = self.rating(w, surf, day)
        rl, vl, _ = self.rating(l, surf, day)
        E = _sig(rw - rl)
        gw, gl, ret, sets = m["gw"], m["gl"], m["ret"], m["sets"]
        comp = (not ret) and gw is not None
        tot = (gw + gl) if comp else 0
        two = bool(sets) and len(sets) == 2
        sc = surf[:1] if surf else ""
        for p, opp, won, r_opp, e in ((w, l, 1, rl, E), (l, w, 0, rw, 1.0 - E)):
            pr = self.prof.get(p)
            if pr is None:
                pr = self.prof[p] = _new_prof()
            pr[P_N] += 1
            pr[P_W] += won
            pr[P_LAST] = day
            mg, og = ((gw, gl) if won else (gl, gw)) if gw is not None else (0, 0)
            if comp:
                pr[P_CM] += 1
                if tot <= 16:
                    pr[P_U16] += 1
                if won:
                    pr[P_WC] += 1
                    if two and og <= 4:
                        pr[P_BW] += 1
                else:
                    pr[P_LC] += 1
                    if two and mg <= 4:
                        pr[P_HL] += 1
                if e <= 0.40:
                    pr[P_UN] += 1; pr[P_UW] += won; pr[P_UG] += mg; pr[P_UT] += tot
                elif e >= 0.60:
                    pr[P_FN] += 1; pr[P_FW] += won; pr[P_FG] += mg; pr[P_FT] += tot
                if surf:
                    s = pr[P_SURF].get(surf)
                    if s is None:
                        s = pr[P_SURF][surf] = [0, 0, 0, 0]
                    s[0] += 1; s[1] += won; s[2] += mg; s[3] += tot
            elif ret and not won:
                pr[P_RET] += 1
            if won:
                pr[P_BEAT] += r_opp
            if sets:
                txt = " ".join((f"{a}-{b}" if won else f"{b}-{a}") for a, b in sets)
            elif comp:
                txt = f"{mg}-{og} геймів"
            elif ret:
                txt = "суперниця знялась" if won else "знялась"
            else:
                txt = "рахунок невідомий"
            h = pr[P_H]
            h.append([day, opp, won, mg, og, len(sets) if sets else 0, sc, round(r_opp, 2), round(e, 2), 1 if ret else 0, txt])
            if len(h) > HIST_N:
                del h[0]
        if not comp or tot < 8:
            return
        S = (gw + 1.0) / (tot + 2.0)
        z = math.log(S / (1.0 - S)) - (rw - rl)
        z = 3.0 if z > 3.0 else -3.0 if z < -3.0 else z
        R = 1.0 / (G_RHO * tot * max(E * (1.0 - E), 0.05))
        new_w, new_l = w not in self.g, l not in self.g
        mu_new = self.mu0
        od = self.off.get(surf)
        for p, sign, v_opp in ((w, 1.0, vl), (l, -1.0, vw)):
            e = self.g.get(p)
            if e is None:
                e = self.g[p] = [mu_new, G_VAR0, day]
            vg = e[1] + G_DRIFT * (day - e[2]) if day > e[2] else e[1]
            if vg > G_VARMAX:
                vg = G_VARMAX
            o, vo = None, 0.0
            if od is not None:
                o = od.get(p)
                if o is None:
                    o = od[p] = [0.0, G_OFF_VAR0]
                vo = o[1]
            sv = vg + vo + R + v_opp
            e[0] += sign * z * vg / sv
            e[1] = vg - vg * vg / sv
            e[2] = day
            if o is not None:
                o[0] += sign * z * vo / sv
                o[1] = max(vo - vo * vo / sv, G_OFF_VARMIN)
        if new_w != new_l and self.t0 is not None and day - self.t0 >= G_MU_WARMUP:
            self.mu0 += G_MU_RATE * (z if new_w else -z)

    def pseudo(self, name, txt, day, surf):
        """Додати гравчині матчі, введені вручну: '1-6 2-6 / 6-4 3-6 2-6' (рахунок з її боку, від старих до нових).
        Суперниць у цих матчах вважаємо середніми гравчинями бази. Повертає кількість доданих матчів."""
        opp = "(суперниця, введено вручну)"
        parts = [p for p in re.split(r"[/;]", txt or "") if p.strip()]
        k = 0
        for i, part in enumerate(parts):
            sets = [(int(x), int(y)) for x, y in re.findall(r"(\d+)\s*[-:]\s*(\d+)", part)]
            if not sets:
                continue
            mine = sum(1 for x, y in sets if x > y)
            won = mine > len(sets) - mine
            d = day - 7 * (len(parts) - i)
            self.g[opp] = [self.med, 0.05, d]
            for s in SURFACES:
                self.off[s].pop(opp, None)
            self.prof.pop(opp, None)
            gm, go = sum(x for x, _ in sets), sum(y for _, y in sets)
            if won:
                m = {"w": name, "l": opp, "surface": surf, "gw": gm, "gl": go, "ret": False, "sets": sets}
            else:
                m = {"w": opp, "l": name, "surface": surf, "gw": go, "gl": gm, "ret": False, "sets": [(y, x) for x, y in sets]}
            self.observe(m, d)
            k += 1
        return k

    def finish(self, day_max):
        vals = sorted(e[0] for p, e in self.g.items()
                      if p in self.prof and self.prof[p][P_N] >= 10 and day_max - self.prof[p][P_LAST] <= 540)
        self.n_active = len(vals)
        if len(vals) >= 50:
            self.med = vals[len(vals) // 2]
            self.sd = max((vals[int(len(vals) * 0.84)] - vals[int(len(vals) * 0.16)]) / 2.0, 0.05)

    def dump(self, day_max):
        keep = day_max - 3 * 365
        prof = {}
        for p, pr in self.prof.items():
            q = pr[:]
            q[P_BEAT] = round(pr[P_BEAT], 2)
            if pr[P_LAST] < keep:
                q[P_H] = []
            prof[p] = q
        return {"g": {p: [round(e[0], 4), round(e[1], 5), e[2]] for p, e in self.g.items()},
                "off": {s: {p: [round(o[0], 4), round(o[1], 5)] for p, o in d.items()} for s, d in self.off.items()},
                "prof": prof, "mu0": round(self.mu0, 4), "med": round(self.med, 4), "sd": round(self.sd, 4),
                "n_active": self.n_active, "day": day_max, "dups": self.dups}

    @classmethod
    def load(cls, d):
        c = cls()
        c.g, c.prof = d["g"], d["prof"]
        c.mu0, c.med, c.sd, c.n_active = d.get("mu0", 0.0), d.get("med", 0.0), d.get("sd", 0.6), d.get("n_active", 0)
        for s in SURFACES:
            c.off[s] = d.get("off", {}).get(s, {})
        return c


def _fs(C, p, surf, day, dref=None):
    """Швидкі числа гравчині ДО матчу: (рейтинг, дисперсія, рейтинг без покриття, матчів, форма,
    частка розгромних поразок, частка розгромних перемог, перерва, навантаження)."""
    r, var, r0 = C.rating(p, surf, day)
    pr = C.prof.get(p)
    if pr is None or pr[P_N] == 0:
        return (r, var, r0, 0, 0.0, 0.15, 0.15, 0.0, 0.0)
    if dref is None:
        dref = day
    h = pr[P_H]
    fsum = 0.0
    k = busy = 0
    lim = dref - 14
    for i in range(len(h) - 1, -1, -1):
        e = h[i]
        if e[0] >= lim:
            busy += 1
        if k < 5 and not e[9]:
            t = e[3] + e[4]
            if t:
                fsum += e[3] / t - e[8]
                k += 1
    cm = pr[P_CM] + 4.0
    brk = dref - pr[P_LAST]
    return (r, var, r0, pr[P_N], fsum / (k + 2.0), (pr[P_HL] + 0.6) / cm, (pr[P_BW] + 0.6) / cm,
            (720 if brk > 720 else brk if brk > 0 else 0) / 360.0, (8 if busy > 8 else busy) / 8.0)


def core_x(C, elo, a, b, surf, day, qual, dref=None, lvl=None):
    """Ознаки пари (a проти b). Усі антисиметричні: якщо поміняти гравчинь місцями, знак зміниться.
    Тому модель без вільного члена завжди дає share(a, b) = 1 - share(b, a).
    lvl — рівень турніру або назва ('15', 'W15 Antalya'); невідомий рівень дає нулі в ознаках рівня (як W25–W40)."""
    lg = level_group(lvl)
    sa, sb = _fs(C, a, surf, day, dref), _fs(C, b, surf, day, dref)
    fe = elo.prob(a, b, surf) - 0.5
    fg = _sig(sa[0] - sb[0]) - 0.5
    fo = _sig(sa[2] - sb[2]) - 0.5
    na, nb = sa[3], sb[3]
    return ([fe, 2.0 * fe * abs(fe), fg, 2.0 * fg * abs(fg), fo, sa[4] - sb[4],
             float((na == 0) - (nb == 0)), float((1 <= na <= 2) - (1 <= nb <= 2)), float((3 <= na <= 9) - (3 <= nb <= 9)),
             (math.log1p(min(na, 200)) - math.log1p(min(nb, 200))) / 5.0,
             sa[5] - sb[5], sa[6] - sb[6], sa[7] - sb[7], sa[8] - sb[8], fg if qual else 0.0,
             # що менш певні рейтинги (мало матчів, давно не грала, база застаріла), то слабше має діяти різниця PSR:
             # вагу цієї ознаки модель вчить сама, і на історії вона від'ємна
             fg * min(sa[1] + sb[1], 1.0),
             # рівень турніру: на W50+ перевага сильнішої в геймах менша, на W10–W15 більша (T-025: хронологічний бектест)
             fg if lg == "hi" else 0.0, fg if lg == "lo" else 0.0], sa, sb)


def _side_full(C, p, surf, day, dref=None):
    """Повний профіль гравчині ДО матчу (для оцінки і пояснень)."""
    if dref is None:
        dref = day
    r, var, r0 = C.rating(p, surf, day)
    S = {"name": p, "r": r, "var": var, "r0": r0, "n": 0, "w": 0, "cm": 0, "days": None, "age": None, "last": 0,
         "hl": 0, "lc": 0, "bw": 0, "wc": 0, "u16": 0, "un": 0, "uw": 0, "ug": 0, "ut": 0, "fn": 0, "fw": 0, "fg": 0, "ft": 0,
         "beat": None, "ret": 0, "wo": 0, "wo_days": None, "sn": 0, "sw": 0, "off": 0.0, "form": 0.0, "fk": 0,
         "w5": 0, "k5": 0, "w10": 0, "k10": 0, "streak": 0, "m7": 0, "m14": 0, "sets14": 0, "ret2": False, "lsurf": "", "h": [],
         "nosc": 0, "rel": dref != day, "gsh": None}
    pr = C.prof.get(p)
    if pr is None:
        return S
    S["wo"] = pr[P_WO]
    if pr[P_LWO]:
        S["wo_days"] = max(dref - pr[P_LWO], 0)
    if pr[P_N] == 0:
        return S
    S["n"], S["w"], S["cm"], S["last"] = pr[P_N], pr[P_W], pr[P_CM], pr[P_LAST]
    S["days"], S["age"] = max(dref - pr[P_LAST], 0), max(day - pr[P_LAST], 0)
    S["hl"], S["lc"], S["bw"], S["wc"], S["u16"] = pr[P_HL], pr[P_LC], pr[P_BW], pr[P_WC], pr[P_U16]
    S["un"], S["uw"], S["ug"], S["ut"] = pr[P_UN], pr[P_UW], pr[P_UG], pr[P_UT]
    S["fn"], S["fw"], S["fg"], S["ft"] = pr[P_FN], pr[P_FW], pr[P_FG], pr[P_FT]
    S["ret"] = pr[P_RET]
    if pr[P_W]:
        S["beat"] = pr[P_BEAT] / pr[P_W]
    gt = sum(v[3] for v in pr[P_SURF].values())
    if gt:
        S["gsh"] = sum(v[2] for v in pr[P_SURF].values()) / gt      # частка геймів за всі її дограні матчі в базі
    s = pr[P_SURF].get(surf)
    if s:
        S["sn"], S["sw"] = s[0], s[1]
    o = C.off.get(surf, {}).get(p)
    if o:
        S["off"] = o[0]
    h = pr[P_H]
    S["h"] = h
    fsum, k, streak, open_ = 0.0, 0, 0, True
    nh = len(h)
    for i in range(nh - 1, -1, -1):
        e = h[i]
        age, j = dref - e[0], nh - 1 - i
        if age <= 7:
            S["m7"] += 1
        if age <= 14:
            S["m14"] += 1
            S["sets14"] += e[5]
        if j < 5:
            S["k5"] += 1
            S["w5"] += e[2]
        S["k10"] += 1
        S["w10"] += e[2]
        if j < 2 and e[9] and not e[2]:
            S["ret2"] = True
        if not e[9] and e[3] + e[4] == 0:
            S["nosc"] += 1
        if k < 5 and not e[9] and e[3] + e[4]:
            fsum += e[3] / (e[3] + e[4]) - e[8]
            k += 1
        if open_:
            if streak == 0:
                streak = 1 if e[2] else -1
            elif (streak > 0) == bool(e[2]):
                streak += 1 if e[2] else -1
            else:
                open_ = False
    S["form"], S["fk"], S["streak"] = fsum / (k + 2.0), k, streak
    S["lsurf"] = h[-1][6] if h else ""
    return S

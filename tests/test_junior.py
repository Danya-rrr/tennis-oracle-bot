"""junior.py: юніорські матчі окремо від бази — читання, копія контексту з вагою JUNIOR_W, «недавно з юніорів»."""
import copy, csv, datetime, os, types, unittest
from unittest import mock

from helpers import FAV_A, FAV_B, ModelCase, TmpCase
from itfbot import junior as J
from itfbot.config import G_VAR0, JUNIOR_MAX_AGE_DAYS, JUNIOR_OPP_SHIFT, START_ELO
from itfbot.core.match import core_ctx, core_match
from itfbot.core.state import P_H, P_LAST, P_N, P_W, Core
from itfbot.dataquality import History
from itfbot.ratings import Elo

D0 = datetime.date(2025, 6, 2).toordinal()                  # день матчу пари
COLS = ["tourney_date", "tourney_name", "tourney_level", "surface", "winner_name", "loser_name", "score", "best_of",
        "winner_rank", "loser_rank", "round", "match_id"]


def ymd(day):
    return int(datetime.date.fromordinal(day).strftime("%Y%m%d"))


def jm(w, l, day, sets=((6, 1), (6, 1)), surf="Hard"):
    """Юніорський матч у форматі junior.load (рахунок з боку переможниці)."""
    return {"date": ymd(day), "day": day, "w": w, "l": l, "surface": surf, "gw": sum(a for a, _ in sets),
            "gl": sum(b for _, b in sets), "ret": False, "sets": list(sets), "rd": ""}


def juniors(*ms):
    out = {}
    for m in sorted(ms, key=lambda m: m["day"]):
        out.setdefault(m["w"], []).append(m)
        out.setdefault(m["l"], []).append(m)
    return out


def make_ctx():
    """Маленька доросла база: Vet — 40 матчів, Young — 3 свіжі, Old — 3 давні, Pro 0..5 — суперниці."""
    C, elo = Core(), Elo()
    pros = [f"Pro {i}" for i in range(6)]

    def adult(w, l, day):
        C.observe({"w": w, "l": l, "surface": "Hard", "gw": 12, "gl": 7, "ret": False, "sets": [(6, 4), (6, 3)]}, day)
        elo.update(w, l, "Hard")

    for i in range(40):
        adult(*(("Vet", pros[i % 6]) if i % 2 else (pros[i % 6], "Vet")), D0 - 400 + 5 * i)
    for i, k in enumerate((60, 40, 20)):
        adult(*(("Young", pros[i]) if i == 0 else (pros[i], "Young")), D0 - k)
    for k in (1100, 1000, 900):
        adult(pros[3], "Old", D0 - k)
    return {"C": C, "elo": elo, "dq": None}


def snapshot(ctx):
    C, e = ctx["C"], ctx["elo"]
    return copy.deepcopy((C.g, C.off, C.prof, C.mu0, dict(e.r), dict(e.n), {s: dict(d) for s, d in e.rs.items()},
                          {s: dict(d) for s, d in e.ns.items()}))


class ApplyTests(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx()
        self.jun = juniors(jm("Young", "Kid A", D0 - 300), jm("Young", "Kid B", D0 - 200), jm("Kid C", "Young", D0 - 150,
                           sets=((6, 4), (7, 5))), jm("Young", "Kid D", D0 - 100), jm("Young", "Vet", D0 - 90))

    def test_nothing_to_apply_returns_same_ctx(self):
        for jun in ({}, juniors(jm("Vet", "Kid A", D0 - 10))):          # у Vet 40 дорослих матчів
            c2, used = J.apply(self.ctx, "Vet", "Pro 0", "Hard", D0, jun)
            self.assertIs(c2, self.ctx)
            self.assertEqual(used, {})

    def test_does_not_mutate_ctx(self):
        before = snapshot(self.ctx)
        c2, used = J.apply(self.ctx, "Young", "Vet", "Hard", D0, self.jun)
        self.assertEqual(used, {"Young": 5})
        self.assertEqual(snapshot(self.ctx), before)
        self.assertIsNot(c2["C"], self.ctx["C"])
        self.assertIsNot(c2["elo"], self.ctx["elo"])
        self.assertNotEqual(c2["C"].g["Young"], self.ctx["C"].g["Young"])
        self.assertIs(c2["C"].g["Vet"], self.ctx["C"].g["Vet"])           # суперниця з бази не оновлюється
        self.assertIs(c2["C"].prof["Pro 1"], self.ctx["C"].prof["Pro 1"])  # копіюються лише записи пари
        self.assertNotIn("Kid A", c2["C"].g)                              # юніорки в рейтинг не потрапляють
        self.assertNotIn("Kid A", c2["elo"].r)
        c2["C"].prof["Young"][P_H].append("x")                            # профіль у копії — глибока копія
        self.assertEqual(snapshot(self.ctx), before)

    def test_wins_over_juniors_raise_ratings_weighted(self):
        C, e = self.ctx["C"], self.ctx["elo"]
        jun = juniors(*(jm("Young", f"Kid {i}", D0 - 300 + 30 * i, sets=((6, 0), (6, 1))) for i in range(6)))
        c4, _ = J.apply(self.ctx, "Young", "Vet", "Hard", D0, jun)
        with mock.patch.object(J, "JUNIOR_W", 1.0):
            c1, _ = J.apply(self.ctx, "Young", "Vet", "Hard", D0, jun)
        r0, r4, r1 = C.rating("Young", "Hard", D0)[0], c4["C"].rating("Young", "Hard", D0)[0], c1["C"].rating("Young", "Hard", D0)[0]
        self.assertGreater(r4, r0)
        self.assertGreater(r1, r4)                                         # вага 0.4 зсуває менше, ніж повна
        v0, v4, v1 = C.rating("Young", "Hard", D0)[1], c4["C"].rating("Young", "Hard", D0)[1], c1["C"].rating("Young", "Hard", D0)[1]
        self.assertLess(v4, v0)
        self.assertLess(v1, v4)                                            # і дисперсію зменшує менше
        el0, el4, el1 = e.rating("Young", "Hard"), c4["elo"].rating("Young", "Hard"), c1["elo"].rating("Young", "Hard")
        self.assertGreater(el4, el0)
        self.assertGreater(el1, el4)

    def test_weight_one_equals_ordinary_update(self):
        """При JUNIOR_W = 1 — рівно Core.observe і Elo.update проти суперниці рівня mu0 + JUNIOR_OPP_SHIFT."""
        m = jm("Young", "Kid A", D0 - 10, sets=((6, 2), (3, 6), (1, 0)))
        with mock.patch.object(J, "JUNIOR_W", 1.0):
            c2, _ = J.apply(self.ctx, "Young", "Vet", "Hard", D0, juniors(m))
        ref = copy.deepcopy(self.ctx["C"])
        ref.g["Kid A"] = [ref.mu0 + JUNIOR_OPP_SHIFT, G_VAR0, m["day"]]
        ref.off["Hard"]["Kid A"] = [0.0, 0.0]
        ref.observe(dict(m), m["day"])
        for i in range(2):
            self.assertAlmostEqual(c2["C"].g["Young"][i], ref.g["Young"][i], places=12)
            self.assertAlmostEqual(c2["C"].off["Hard"]["Young"][i], ref.off["Hard"]["Young"][i], places=12)
        er = copy.deepcopy(self.ctx["elo"])
        # рівень дебютанток пулу: START_ELO, якщо ELO_ROOKIE вимкнено
        er.r["Kid A"], er.rs["Hard"]["Kid A"] = J._elo_debut(er.start()), J._elo_debut(er.start("Hard"))
        er.update("Young", "Kid A", "Hard")
        self.assertAlmostEqual(c2["elo"].r["Young"], er.r["Young"], places=9)
        self.assertAlmostEqual(c2["elo"].rs["Hard"]["Young"], er.rs["Hard"]["Young"], places=9)

    def test_unknown_junior_opponent_level(self):
        self.assertLess(J._elo_debut(), START_ELO)                         # слабша за дебютантку і в Elo
        with mock.patch.object(J, "JUNIOR_OPP_SHIFT", 0.0):
            self.assertAlmostEqual(J._elo_debut(), START_ELO)
        win_kid = J.apply(self.ctx, "Young", "Pro 0", "Hard", D0, juniors(jm("Young", "Kid A", D0 - 10)))[0]
        win_vet = J.apply(self.ctx, "Young", "Pro 0", "Hard", D0, juniors(jm("Young", "Vet", D0 - 10)))[0]
        self.assertGreater(win_vet["C"].g["Young"][0], win_kid["C"].g["Young"][0])   # перемога над дорослою важить більше
        self.assertGreater(win_vet["elo"].r["Young"], win_kid["elo"].r["Young"])

    def test_unknown_junior_opponent_from_learned_rookie_level(self):
        """Навчений рівень дебютанток Elo (config.ELO_ROOKIE): юніорка поза базою — від нього, а не від START_ELO;
        нова в базі гравчиня теж стартує з нього. Контекст не змінюється (і читанням теж)."""
        e = self.ctx["elo"]
        e.r.start, e.rs["Hard"].start = 1400.0, 1450.0          # як після build з ELO_ROOKIE
        self.assertEqual(J._elo_debut(1400.0) - 1400.0, J._elo_debut() - START_ELO)
        before = snapshot(self.ctx)
        m = jm("Young", "Kid A", D0 - 10, sets=((6, 2), (3, 6), (1, 0)))
        n = jm("Newbie", "Kid B", D0 - 10)
        with mock.patch.object(J, "JUNIOR_W", 1.0):
            c2, _ = J.apply(self.ctx, "Young", "Vet", "Hard", D0, juniors(m))
            c3, _ = J.apply(self.ctx, "Newbie", "Vet", "Hard", D0, juniors(n))
        self.assertEqual(snapshot(self.ctx), before)
        self.assertEqual((e.r.start, e.rs["Hard"].start), (1400.0, 1450.0))
        self.assertNotIn("Kid A", e.r)
        self.assertNotIn("Newbie", e.r)
        er = copy.deepcopy(e)
        er.r["Kid A"], er.rs["Hard"]["Kid A"] = J._elo_debut(1400.0), J._elo_debut(1450.0)
        er.update("Young", "Kid A", "Hard")
        self.assertAlmostEqual(c2["elo"].r["Young"], er.r["Young"], places=9)
        self.assertAlmostEqual(c2["elo"].rs["Hard"]["Young"], er.rs["Hard"]["Young"], places=9)
        er.r["Kid B"], er.rs["Hard"]["Kid B"] = J._elo_debut(1400.0), J._elo_debut(1450.0)
        er.update("Newbie", "Kid B", "Hard")                     # Newbie немає в базі — з 1400 / 1450
        self.assertAlmostEqual(c3["elo"].r["Newbie"], er.r["Newbie"], places=9)
        self.assertAlmostEqual(c3["elo"].rs["Hard"]["Newbie"], er.rs["Hard"]["Newbie"], places=9)

    def test_filters_by_date_and_adult_count(self):
        jun = juniors(jm("Young", "Kid A", D0), jm("Young", "Kid B", D0 + 3), jm("Young", "Kid C", D0 - JUNIOR_MAX_AGE_DAYS - 1),
                      jm("Young", "Kid D", D0 - JUNIOR_MAX_AGE_DAYS), jm("Young", "Kid E", D0 - 1))
        _, used = J.apply(self.ctx, "Young", "Vet", "Hard", D0, jun)
        self.assertEqual(used, {"Young": 2})                               # день матчу, пізніші й старші за поріг — ні
        only_old = juniors(jm("Young", "Kid C", D0 - JUNIOR_MAX_AGE_DAYS - 1), jm("Young", "Kid A", D0))
        c2, used = J.apply(self.ctx, "Young", "Vet", "Hard", D0, only_old)
        self.assertIs(c2, self.ctx)
        with mock.patch.object(J, "JUNIOR_MAX_ADULT_N", 3):               # у Young рівно 3 дорослих: уже не застосовується
            c2, used = J.apply(self.ctx, "Young", "Vet", "Hard", D0, self.jun)
        self.assertIs(c2, self.ctx)
        self.assertEqual(used, {})

    def test_profile_count_and_last_match(self):
        C = self.ctx["C"]
        c2, used = J.apply(self.ctx, "Young", "Vet", "Hard", D0, self.jun)
        pr, pr0 = c2["C"].prof["Young"], C.prof["Young"]
        self.assertEqual(pr[P_N], pr0[P_N] + 2)                            # floor(0.4·5)
        self.assertEqual(pr[P_LAST], pr0[P_LAST])                          # юніорські старші за дорослий останній матч
        self.assertEqual(pr[P_W], pr0[P_W] + 2)                            # round(2·4/5): частка юніорських перемог
        self.assertEqual(pr[P_H], pr0[P_H])                                # форма — доросла
        self.assertEqual(pr[:P_N] + pr[P_W + 1:P_LAST] + pr[P_LAST + 1:], pr0[:P_N] + pr0[P_W + 1:P_LAST] + pr0[P_LAST + 1:])
        fresh = juniors(jm("Young", "Kid A", D0 - 5), jm("Young", "Kid B", D0 - 3))
        c3, _ = J.apply(self.ctx, "Young", "Vet", "Hard", D0, fresh)
        self.assertEqual(c3["C"].prof["Young"][P_N], pr0[P_N])             # floor(0.4·2) = 0
        self.assertEqual(c3["C"].prof["Young"][P_LAST], D0 - 3)            # юніорський свіжіший
        with mock.patch.object(J, "JUNIOR_W", 0.29):
            c5, _ = J.apply(self.ctx, "Young", "Vet", "Hard", D0, juniors(*(jm("Young", f"K{i}", D0 - 300 + i) for i in range(100))))
        self.assertEqual(c5["C"].prof["Young"][P_N], pr0[P_N] + 29)        # 0.29·100 = 28.999… -> 29

    def test_wins_grow_in_junior_share(self):
        pr0 = self.ctx["C"].prof["Young"]
        for won, dw in ((10, 4), (0, 0), (5, 2)):
            jun = juniors(*(jm("Young", f"Kid {i}", D0 - 300 + i) if i < won else jm(f"Kid {i}", "Young", D0 - 300 + i)
                            for i in range(10)))
            pr = J.apply(self.ctx, "Young", "Vet", "Hard", D0, jun)[0]["C"].prof["Young"]
            self.assertEqual((pr[P_N] - pr0[P_N], pr[P_W] - pr0[P_W]), (4, dw), won)

    def test_player_without_adult_matches(self):
        jun = juniors(*(jm("Newbie", f"Kid {i}", D0 - 100 + 10 * i) for i in range(5)))
        c2, used = J.apply(self.ctx, "Newbie", "Vet", "Hard", D0, jun)
        self.assertEqual(used, {"Newbie": 5})
        self.assertNotIn("Newbie", self.ctx["C"].prof)
        self.assertNotIn("Newbie", self.ctx["elo"].r)
        pr = c2["C"].prof["Newbie"]
        self.assertEqual((pr[P_N], pr[P_LAST]), (2, D0 - 60))
        self.assertGreater(c2["C"].g["Newbie"][0], self.ctx["C"].mu0)
        self.assertEqual(c2["elo"].n["Newbie"], 2)
        self.assertGreater(c2["elo"].r["Newbie"], START_ELO)

    def test_both_players_and_head_to_head_use_adult_ratings(self):
        jun = juniors(jm("Newbie", "Young", D0 - 50), jm("Young", "Kid A", D0 - 40))
        c2, used = J.apply(self.ctx, "Young", "Newbie", "Hard", D0, jun)
        self.assertEqual(used, {"Young": 2, "Newbie": 1})
        c_young = J.apply(self.ctx, "Young", "Pro 0", "Hard", D0, jun)[0]
        c_new = J.apply(self.ctx, "Newbie", "Pro 0", "Hard", D0, jun)[0]
        self.assertEqual(c2["C"].g["Young"], c_young["C"].g["Young"])      # порядок гравчинь пари не важить
        self.assertEqual(c2["C"].g["Newbie"], c_new["C"].g["Newbie"])


class RecentProTests(unittest.TestCase):
    def test_by_profile(self):
        ctx = make_ctx()
        self.assertTrue(J.recent_pro(ctx, "Nobody", D0))                   # 0 матчів
        self.assertTrue(J.recent_pro(ctx, "Young", D0))                    # мало й свіжі
        self.assertFalse(J.recent_pro(ctx, "Old", D0))                     # мало, але давні
        self.assertFalse(J.recent_pro(ctx, "Vet", D0))                     # багато
        with mock.patch.object(J, "JUNIOR_RECENT_DAYS", 50):
            self.assertFalse(J.recent_pro(ctx, "Young", D0))               # найраніший 60 днів тому

    def test_by_dq_history(self):
        d = lambda k: ymd(D0 - k)
        hist = History.load({"Young": [2, 0, 2, d(50), [d(100), d(50)], {}],
                             "Cut": [5, 0, 5, d(50), [d(100), d(50)], {}],          # старші дати dq.json обрізав
                             "Old": [2, 0, 2, d(10), [d(500), d(10)], {}],
                             "Vet": [40, 0, 40, d(5), [d(5 + i) for i in range(40)], {}]})
        ctx = {"C": Core(), "dq": types.SimpleNamespace(hist=hist)}
        self.assertTrue(J.recent_pro(ctx, "Nobody", D0))
        self.assertTrue(J.recent_pro(ctx, "Young", D0))
        self.assertFalse(J.recent_pro(ctx, "Cut", D0))
        self.assertFalse(J.recent_pro(ctx, "Old", D0))
        self.assertFalse(J.recent_pro(ctx, "Vet", D0))
        self.assertNotIn("Nobody", hist.p)                                 # перевірка не дописує в історію


def write_junior(path, rows, bom=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8-sig" if bom else "utf-8") as f:
        w = csv.DictWriter(f, COLS)
        w.writeheader()
        for r in rows:
            w.writerow({**dict.fromkeys(COLS, ""), **r})


class LoadTests(TmpCase):
    def row(self, date, w, l, score, rd=""):
        return {"tourney_date": date, "tourney_name": "J60 Town", "tourney_level": "J60", "surface": "clay",
                "winner_name": w, "loser_name": l, "score": score, "best_of": 3, "round": rd}

    def test_no_dir(self):
        self.assertEqual(J.load(), {})
        self.assertEqual(J.load(self.path("nope")), {})

    def test_parses_and_skips_unplayed(self):
        d = self.path("data", "junior")
        write_junior(os.path.join(d, "a.csv"), [
            self.row(20250301, "Young", "Kid A", "6-1 6-2", "R16"),
            self.row(20250301, "Young", "Kid B", "6-3 6-4", "R32"),
            self.row(20250210, "Kid C", "Young", "6-3 4-6 10-7"),
            self.row(20250220, "Young", "Kid D", "W/O"),
            self.row(20250221, "Young", "Kid E", "6-2 3-0 RET"),
        ], bom=True)
        write_junior(os.path.join(d, "b.csv"), [self.row(20250301, "Young", "Kid A", "6-1 6-2", "R16")])   # повтор
        jun = J.load()                                                     # типовий шлях — config.JUNIOR_DIR
        ys = jun["Young"]
        self.assertEqual([(m["w"], m["l"]) for m in ys], [("Kid C", "Young"), ("Young", "Kid B"), ("Young", "Kid A")])
        self.assertNotIn("Kid D", jun)
        self.assertNotIn("Kid E", jun)
        self.assertIs(jun["Kid A"][0], ys[2])
        mt = ys[0]
        self.assertEqual((mt["gw"], mt["gl"], mt["sets"]), (10, 9, [(6, 3), (4, 6), (1, 0)]))   # матч-тайбрейк — сет 1:0
        self.assertEqual((mt["surface"], mt["day"], mt["ret"]), ("Clay", datetime.date(2025, 2, 10).toordinal(), False))


class ModelTests(ModelCase):
    def test_no_files_same_ctx_and_result(self):
        ctx = core_ctx()
        day = datetime.date(2026, 1, 4).toordinal()
        ev0 = core_match(ctx, FAV_B, FAV_A, "Hard", day)
        c2, used = J.apply(ctx, FAV_B, FAV_A, "Hard", day)
        self.assertIs(c2, ctx)
        self.assertEqual(used, {})
        ev1 = core_match(c2, FAV_B, FAV_A, "Hard", day)
        for k in ("share", "score", "verdict", "lines", "mk"):
            self.assertEqual(ev1[k], ev0[k])

    def test_junior_file_changes_copy_only(self):
        ctx = core_ctx()
        day = datetime.date(2026, 1, 4).toordinal()
        ev0 = core_match(ctx, FAV_B, FAV_A, "Hard", day)
        rows = [{"tourney_date": ymd(day - 200 + 10 * i), "tourney_name": "J100 X", "surface": "Hard", "winner_name": FAV_A,
                 "loser_name": f"Junior {i}", "score": "6-0 6-0", "best_of": 3} for i in range(10)]
        write_junior(self.path("jr", "x.csv"), rows)
        with mock.patch.object(J, "JUNIOR_MAX_ADULT_N", 10 ** 6):         # у синтетичній базі в усіх сотні матчів
            c2, used = J.apply(ctx, FAV_B, FAV_A, "Hard", day, J.load(self.path("jr")))
        self.assertEqual(used, {FAV_A: 10})
        ev1 = core_match(c2, FAV_B, FAV_A, "Hard", day)
        self.assertEqual(ev1["D"]["n"], ev0["D"]["n"] + 4)
        self.assertNotEqual(ev1["psr_d"], ev0["psr_d"])
        ev2 = core_match(ctx, FAV_B, FAV_A, "Hard", day)                  # вихідний контекст дає те саме, що й раніше
        for k in ("share", "score", "verdict", "lines", "mk", "psr_d"):
            self.assertEqual(ev2[k], ev0[k])


def guard_ev(verdict="СТАВКА", n_dog=12, excl=(), conf="середня", cap_pct=0.02, cap_why="", f=0.015,
             fav="Anna Strong", dog="Bea Weak", f_days=None, d_days=None):
    """Оцінка в полях, які читає adult_guards (як у core_match)."""
    best = {"kind": "U", "key": 16.5, "odds": 2.0, "cap_pct": cap_pct, "cap_why": cap_why, "f": f}         if verdict == "СТАВКА" else None
    return {"verdict": verdict, "excl": list(excl), "best": best, "stake": 5000 * f if best else None,
            "cap": 1295 if best else None, "bankroll": 5000, "conf": conf, "F": {"n": 40, "name": fav, "days": f_days},
            "D": {"n": n_dog, "name": dog, "days": d_days},
            "fav": fav, "dog": dog}


class AdultGuardsTests(unittest.TestCase):
    """Захисти за дорослими матчами (рішення власника 08.12.2026): юніорські не відкривають виключених пар і не
    знімають застережень; core_match не змінюється."""

    def guarded(self, ev, alt):
        ev["junior"], ev["alt"] = {ev["dog"]: 6}, alt
        J.adult_guards(ev, alt)
        return ev

    def test_exclusion_without_juniors_excludes(self):
        ev = self.guarded(guard_ev(excl=[("odds_x", ())]), guard_ev("ВИКЛЮЧЕНО", excl=[("dog_dead", (400,))]))
        self.assertEqual(ev["verdict"], "ВИКЛЮЧЕНО")
        self.assertEqual(ev["excl"], [("dog_dead", (400,)), ("odds_x", ())])           # свої не губляться
        self.assertEqual((ev["best"], ev["stake"], ev["cap"]), (None, None, None))
        for v in ("КАНДИДАТ", "НЕ ПРОЙШОВ", "СЛАБКИЙ"):
            ev = self.guarded(guard_ev(v), guard_ev("ВИКЛЮЧЕНО", excl=[("fav_unknown", ())]))
            self.assertEqual((ev["verdict"], ev["best"]), ("ВИКЛЮЧЕНО", None))

    def test_no_adult_matches_of_weaker_turns_bet_into_check_opponent(self):
        ev = self.guarded(guard_ev(n_dog=2), guard_ev("КАНДИДАТ, ПЕРЕВІР СУПЕРНИЦЮ", n_dog=0))
        self.assertEqual(ev["verdict"], "КАНДИДАТ, ПЕРЕВІР СУПЕРНИЦЮ")
        self.assertEqual((ev["best"], ev["stake"], ev["cap"]), (None, None, None))
        for v in ("КАНДИДАТ БЕЗ ЦІНИ", "КАНДИДАТ", "СЛАБКИЙ"):                       # не СТАВКА — не змінюється
            self.assertEqual(self.guarded(guard_ev(v, n_dog=2), guard_ev(v, n_dog=0))["verdict"], v)

    def test_less_than_three_adult_matches_halves_cap(self):
        ev = self.guarded(guard_ev(n_dog=5), guard_ev(n_dog=2))
        b = ev["best"]
        self.assertEqual(ev["verdict"], "СТАВКА")
        self.assertEqual((b["cap_pct"], b["cap_why"], b["f"]), (0.01, "про слабку майже немає даних", 0.01))
        self.assertAlmostEqual(ev["stake"], 50.0)
        ev = self.guarded(guard_ev(n_dog=5, f=0.004), guard_ev(n_dog=1))              # Келлі нижче стелі: f той самий
        self.assertEqual((ev["best"]["f"], ev["best"]["cap_pct"]), (0.004, 0.01))
        self.assertAlmostEqual(ev["stake"], 20.0)
        ev = guard_ev(n_dog=5)
        ev["bankroll"] = ev["stake"] = None                                             # без банку (як core_match)
        ev = self.guarded(ev, guard_ev(n_dog=2))
        self.assertEqual((ev["best"]["f"], ev["stake"]), (0.01, None))

    def test_already_halved_cap_and_enough_adult_matches_unchanged(self):
        why = "букмекер оцінює матч зовсім інакше, ніж база"
        ev = self.guarded(guard_ev(n_dog=5, cap_pct=0.01, cap_why=why, f=0.01), guard_ev(n_dog=2))
        self.assertEqual((ev["best"]["cap_pct"], ev["best"]["cap_why"], ev["stake"]), (0.01, why, 50.0))
        before = guard_ev(n_dog=15)
        ev = self.guarded(guard_ev(n_dog=15), guard_ev(n_dog=3))
        self.assertEqual({k: ev[k] for k in before}, before)

    def test_stale_adult_matches_halve_cap(self):
        """Юніорський матч «освіжає» дату в оцінці, але стеля береться за дорослими: > 120 дн. у фаворитки або > STALE_DAYS."""
        why = "в однієї з гравчинь давно немає свіжих матчів у базі"
        for f_days, d_days in ((121, 5), (5, J.STALE_DAYS + 1)):
            ev = self.guarded(guard_ev(n_dog=15, f_days=3, d_days=3), guard_ev(n_dog=15, f_days=f_days, d_days=d_days))
            self.assertEqual((ev["best"]["cap_pct"], ev["best"]["cap_why"]), (0.01, why), (f_days, d_days))
        ev = self.guarded(guard_ev(n_dog=15, f_days=3, d_days=3), guard_ev(n_dog=15, f_days=120, d_days=J.STALE_DAYS))
        self.assertEqual(ev["best"]["cap_pct"], 0.02)                                   # на межі — без змін

    def test_no_data_confidence_carries_over(self):
        ev = self.guarded(guard_ev("КАНДИДАТ", conf="середня"), guard_ev("КАНДИДАТ", n_dog=0, conf="даних недостатньо"))
        self.assertEqual(ev["conf"], "даних недостатньо")
        ev = self.guarded(guard_ev("КАНДИДАТ", conf="висока"), guard_ev("КАНДИДАТ", conf="низька"))
        self.assertEqual(ev["conf"], "висока")                                          # лише «даних недостатньо»

    def test_favourite_changed_without_juniors_uses_fewer_adult_matches(self):
        alt = guard_ev("КАНДИДАТ", n_dog=40, fav="Bea Weak", dog="Anna Strong")
        alt["F"] = {"n": 0}                                          # слабка ev без юніорських — фаворитка alt
        ev = self.guarded(guard_ev(), alt)
        self.assertEqual(J.adult_dog_n(ev), 0)
        self.assertEqual(ev["verdict"], "КАНДИДАТ, ПЕРЕВІР СУПЕРНИЦЮ")

    def test_evaluate_runs_twice_and_guards(self):
        ctx, ctx2 = {"C": None}, {"C": "copy"}
        alt = guard_ev("ВИКЛЮЧЕНО", excl=[("dog_dead", ())])
        with mock.patch.object(J, "apply", return_value=(ctx2, {"Bea Weak": 4})) as ap,                 mock.patch.object(J, "load", return_value={"x": []}) as ld:
            ev = J.evaluate(ctx, "Anna Strong", "Bea Weak", D0, lambda c: guard_ev() if c is ctx2 else dict(alt))
            J.evaluate(ctx, "Anna Strong", "Bea Weak", D0, lambda c: guard_ev())
        self.assertEqual(ld.call_count, 1)                                              # один раз на контекст
        self.assertEqual(ap.call_args[0][5], {"x": []})
        self.assertEqual((ev["junior"], ev["alt"]["verdict"], ev["verdict"]), ({"Bea Weak": 4}, "ВИКЛЮЧЕНО", "ВИКЛЮЧЕНО"))
        with mock.patch.object(J, "apply", return_value=(ctx, {})):
            ev = J.evaluate(ctx, "Anna Strong", "Bea Weak", D0, lambda c: guard_ev())
        self.assertNotIn("alt", ev)
        self.assertEqual(ev["verdict"], "СТАВКА")


if __name__ == "__main__":
    unittest.main()

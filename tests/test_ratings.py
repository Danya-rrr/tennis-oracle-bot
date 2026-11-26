"""ratings.py: Elo, Totals (емпіричний розподіл геймів), хронологічний прохід walk."""
import json, unittest

from itfbot.config import MIN_SURFACE_N, START_ELO, SURF_WEIGHT
from itfbot.ratings import Elo, Totals, walk


class EloTests(unittest.TestCase):
    def test_new_players_even(self):
        e = Elo()
        self.assertAlmostEqual(e.prob("a", "b", "Hard"), 0.5)
        self.assertEqual(e.rating("a", "Hard"), START_ELO)

    def test_first_update_exact(self):
        e = Elo()
        e.update("w", "l", "Hard")
        k = 250.0 / 5 ** 0.4
        self.assertAlmostEqual(e.r["w"], START_ELO + k * 0.5)
        self.assertAlmostEqual(e.r["l"], START_ELO - k * 0.5)
        self.assertAlmostEqual(e.rs["Hard"]["w"], START_ELO + k * 0.5)
        self.assertEqual((e.n["w"], e.n["l"], e.ns["Hard"]["w"]), (1, 1, 1))

    def test_unknown_surface_updates_only_overall(self):
        e = Elo()
        e.update("w", "l", "")
        e.update("w", "l", "Indoor")
        self.assertEqual(e.n["w"], 2)
        self.assertFalse(e.rs)                       # окремих рейтингів покриттів не створено
        self.assertAlmostEqual(e.rating("w", "Indoor"), e.r["w"])

    def test_zero_sum_when_equal_experience(self):
        e = Elo()
        for _ in range(5):
            e.update("a", "b", "Clay")
        self.assertAlmostEqual(e.r["a"] + e.r["b"], 2 * START_ELO, places=6)

    def test_retirement_moves_ratings_less(self):
        a, b = Elo(), Elo()
        a.update("w", "l", "Hard", ret=False)
        b.update("w", "l", "Hard", ret=True)
        self.assertAlmostEqual(b.r["w"] - START_ELO, 0.7 * (a.r["w"] - START_ELO))

    def test_upset_moves_more_than_expected_win(self):
        e = Elo()
        for _ in range(10):
            e.update("fav", "dog", "Hard")
        before = e.r["fav"]
        e2 = Elo.load(json.loads(json.dumps(e.dump())))
        e.update("fav", "dog", "Hard")          # очікувана перемога
        e2.update("dog", "fav", "Hard")         # сенсація
        self.assertGreater(abs(e2.r["fav"] - before), abs(e.r["fav"] - before))

    def test_prob_symmetry_and_monotonic(self):
        e = Elo()
        for _ in range(8):
            e.update("a", "b", "Hard")
        self.assertAlmostEqual(e.prob("a", "b", "Hard") + e.prob("b", "a", "Hard"), 1.0)
        self.assertGreater(e.prob("a", "b", "Hard"), 0.5)

    def test_surface_blend(self):
        e = Elo()
        e.r["a"], e.rs["Clay"]["a"] = 1600.0, 1800.0
        self.assertAlmostEqual(e.rating("a", "Clay"), (1 - SURF_WEIGHT) * 1600 + SURF_WEIGHT * 1800)
        self.assertAlmostEqual(e.rating("a", "Grass"), (1 - SURF_WEIGHT) * 1600 + SURF_WEIGHT * START_ELO)

    def test_k_decreases_with_experience(self):
        self.assertGreater(Elo._k(0), Elo._k(10))
        self.assertGreater(Elo._k(10), Elo._k(100))

    def test_dump_load_roundtrip_through_json(self):
        e = Elo()
        for i in range(20):
            e.update("a" if i % 3 else "b", "c", ("Clay", "Hard", "")[i % 3])
        e2 = Elo.load(json.loads(json.dumps(e.dump())))
        for p in ("a", "b", "c"):
            for s in ("Clay", "Hard", ""):
                self.assertAlmostEqual(e.rating(p, s), e2.rating(p, s))
            self.assertEqual(e.n[p], e2.n[p])


def feed(t, totals, tour="W", bo=3, surf="Hard", b=0):
    for x in totals:
        t.update(tour, bo, surf, b, x, "p1", "p2")


class TotalsTests(unittest.TestCase):
    def test_pbin_edges(self):
        self.assertEqual(Totals.pbin(0.50), 0)
        self.assertEqual(Totals.pbin(0.59), 0)
        self.assertEqual(Totals.pbin(0.61), 1)
        self.assertEqual(Totals.pbin(0.95), 4)
        self.assertEqual(Totals.pbin(1.0), 4)
        self.assertEqual(Totals.pbin(0.3), 0)         # нижче 0.5 обрізається

    def test_p_under_empirical_cdf(self):
        t = Totals()
        feed(t, [14] * 20 + [16] * 20 + [20] * 20)    # 60 матчів
        self.assertAlmostEqual(t.p_under_base("W", 3, 15.5), 1 / 3)
        self.assertAlmostEqual(t.p_under_base("W", 3, 16.5), 2 / 3)
        self.assertAlmostEqual(t.p_under_base("W", 3, 13.5), 0.0)
        self.assertAlmostEqual(t.p_under_base("W", 3, 99.5), 1.0)

    def test_too_few_matches_gives_none(self):
        t = Totals()
        feed(t, [14] * 29)
        self.assertIsNone(t.p_under_base("W", 3, 15.5))
        feed(t, [14])
        self.assertIsNotNone(t.p_under_base("W", 3, 15.5))

    def test_surface_key_falls_back_until_enough_data(self):
        t = Totals()
        feed(t, [12] * (MIN_SURFACE_N - 1), surf="Clay")
        self.assertEqual(t.key("W", "Clay", 0, 3), ("W", 3, "*", 0))
        feed(t, [12], surf="Clay")
        self.assertEqual(t.key("W", "Clay", 0, 3), ("W", 3, "Clay", 0))

    def test_mean(self):
        t = Totals()
        feed(t, [10, 20])
        self.assertAlmostEqual(t.mean(("W", 3, "*", 0)), 15.0)
        self.assertIsNone(t.mean(("M", 3, "*", 0)))

    def test_player_tendency_shift_sign_and_shrinkage(self):
        t = Totals(k=10.0)
        feed(t, [16] * 40)                            # типове середнє 16
        for _ in range(10):
            t.update("W", 3, "Hard", 0, 22, "long", "x")   # 'long' грає довші матчі
        self.assertGreater(t.shift("long", "z"), 0)
        # звуження до нуля: залишок 6 геймів * 10 матчів / (10 + k)
        self.assertLess(t.shift("long", "z"), 6 * 10 / (10 + 10) + 1e-9)
        base = t.p_under("W", 3, "Hard", 0, 17.5, "z1", "z2")
        shifted = t.p_under("W", 3, "Hard", 0, 17.5, "long", "z2")
        self.assertLess(shifted, base)

    def test_scale_zero_disables_shift(self):
        t = Totals(k=1.0, scale=0.0)
        feed(t, [16] * 40)
        t.update("W", 3, "Hard", 0, 30, "long", "x")
        self.assertEqual(t.shift("long", "x"), 0.0)

    def test_monotone_in_line(self):
        t = Totals()
        feed(t, [14] * 20 + [16] * 20 + [18] * 20)
        key = ("W", 3, "*", 0)
        ps = [t._pu(key, L, 0.0) for L in (12.5, 13.5, 14.5, 15.5, 16.5, 17.5, 18.5)]
        self.assertEqual(ps, sorted(ps))

    def test_p_game_fallback_and_learned(self):
        t = Totals()
        self.assertAlmostEqual(t.p_game("W", 0.8), 0.5 + 0.55 * 0.3)
        t.gshare["W|6"] = [500, 500 * 0.7]
        self.assertAlmostEqual(t.p_game("W", 0.8), 0.7)
        t.gshare["W|6"] = [199, 199 * 0.7]            # менше 200 -> знову запасна формула
        self.assertAlmostEqual(t.p_game("W", 0.8), 0.5 + 0.55 * 0.3)

    def test_dump_load_roundtrip(self):
        t = Totals(k=12.0, scale=0.5)
        feed(t, [14, 15, 16, 17, 18] * 10)
        t.update("W", 3, "Clay", 2, 19, "a", "b")
        t2 = Totals.load(json.loads(json.dumps(t.dump())))
        self.assertEqual((t2.k, t2.scale), (12.0, 0.5))
        for line in (14.5, 16.5, 18.5):
            self.assertAlmostEqual(t.p_under_base("W", 3, line), t2.p_under_base("W", 3, line))
        self.assertAlmostEqual(t.shift("a", "b"), t2.shift("a", "b"))
        self.assertEqual(t.n[("W", 3, "*", -1)], t2.n[("W", 3, "*", -1)])


def mk(w, l, total, ret=False, surf="Hard", date=1):
    return {"w": w, "l": l, "surface": surf, "tour": "W", "bo": 3, "total": total, "ret": ret, "date": date}


class WalkTests(unittest.TestCase):
    def test_hook_sees_state_before_update(self):
        seen = []
        walk([mk("a", "b", 16), mk("a", "b", 14)],
             hook=lambda m, elo, tot, p: seen.append((elo.n["a"], tot.n[("W", 3, "*", -1)], p)))
        self.assertEqual([s[0] for s in seen], [0, 1])          # перший матч бачить порожню історію
        self.assertEqual([s[1] for s in seen], [0, 1])
        self.assertAlmostEqual(seen[0][2], 0.5)
        self.assertGreater(seen[1][2], 0.5)                       # p_fav = max(p, 1-p)

    def test_retirement_not_added_to_totals_but_updates_elo(self):
        elo, tot, pt = walk([mk("a", "b", None, ret=True), mk("a", "b", 16)])
        self.assertEqual(tot.n[("W", 3, "*", -1)], 1)
        self.assertEqual(elo.n["a"], 2)
        self.assertEqual(pt, {"a": "W", "b": "W"})

    def test_none_total_skipped(self):
        _, tot, _ = walk([mk("a", "b", None)])
        self.assertEqual(tot.n[("W", 3, "*", -1)], 0)

    def test_no_lookahead_in_prob(self):
        probs = []
        walk([mk("a", "b", 14) for _ in range(10)], hook=lambda m, e, t, p: probs.append(p))
        self.assertAlmostEqual(probs[0], 0.5)
        self.assertEqual(probs, sorted(probs))


if __name__ == "__main__":
    unittest.main()

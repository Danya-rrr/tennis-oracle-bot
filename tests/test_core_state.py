"""core/state.py: PSR-рейтинг, профілі гравчинь, допоміжні функції дат і шкал."""
import datetime, json, unittest

from itfbot.core.state import (
    Core, P_BEAT, P_H, P_LAST, P_LWO, P_N, P_RET, P_U16, P_W, P_WO, _c01, _date_shift, _dord, _dstr, _lin, _new_prof, _sig,
)

DAY0 = datetime.date(2024, 3, 1).toordinal()


def match(w, l, gw=12, gl=3, surf="Hard", ret=False, sets=((6, 1), (6, 2))):
    return {"w": w, "l": l, "surface": surf, "gw": None if ret else gw, "gl": None if ret else gl, "ret": ret,
            "sets": None if ret else list(sets)}


class Scales(unittest.TestCase):
    def test_sig(self):
        self.assertAlmostEqual(_sig(0.0), 0.5)
        self.assertEqual(_sig(100.0), 1.0)
        self.assertEqual(_sig(-100.0), 0.0)
        self.assertAlmostEqual(_sig(1.3) + _sig(-1.3), 1.0)

    def test_lin_and_c01(self):
        self.assertEqual(_lin(5, 0, 10), 0.5)
        self.assertEqual(_lin(-1, 0, 10), 0.0)
        self.assertEqual(_lin(11, 0, 10), 1.0)
        self.assertEqual((_c01(-0.1), _c01(0.4), _c01(1.2)), (0.0, 0.4, 1.0))

    def test_dord_and_shift(self):
        self.assertEqual(_dord(20240229), datetime.date(2024, 2, 29).toordinal())
        self.assertEqual(_date_shift(20240301, -1), 20240229)
        self.assertEqual(_date_shift(20241231, 1), 20250101)
        self.assertEqual(_date_shift(20240101, 366), 20250101)

    def test_dord_invalid_dates_do_not_crash(self):
        # у вхідних даних трапляються дні 00 або 31 у короткому місяці
        self.assertIsInstance(_dord(20240200), int)
        self.assertIsInstance(_dord(20240231), int)

    def test_dstr(self):
        self.assertEqual(_dstr(datetime.date(2026, 11, 3).toordinal()), "03.11.2026")


class CoreRating(unittest.TestCase):
    def test_unknown_player_gets_prior(self):
        C = Core()
        r, var, r0 = C.rating("nobody", "Hard", DAY0)
        self.assertEqual((r, r0), (C.mu0, C.mu0))
        self.assertGreater(var, 0)

    def test_winner_up_loser_down(self):
        C = Core()
        C.observe(match("a", "b"), DAY0)
        self.assertGreater(C.g["a"][0], C.mu0)
        self.assertLess(C.g["b"][0], C.mu0)
        self.assertAlmostEqual(C.g["a"][0] + C.g["b"][0], 2 * C.mu0, places=9)      # рівні суперники: сума збережена

    def test_uncertainty_shrinks_with_matches_and_grows_with_idle_time(self):
        C = Core()
        v0 = C.rating("a", "Hard", DAY0)[1]
        for i in range(6):
            C.observe(match("a", "b"), DAY0 + i)
        v1 = C.rating("a", "Hard", DAY0 + 6)[1]
        self.assertLess(v1, v0)
        self.assertGreater(C.rating("a", "Hard", DAY0 + 600)[1], v1)

    def test_variance_capped(self):
        from itfbot.config import G_OFF_VAR0, G_VARMAX
        C = Core()
        C.observe(match("a", "b"), DAY0)
        _, var, _ = C.rating("a", "", DAY0 + 100000)
        self.assertLessEqual(var, G_VARMAX + 1e-12)

    def test_bigger_margin_moves_rating_more(self):
        c1, c2 = Core(), Core()
        c1.observe(match("a", "b", 12, 8, sets=((7, 5), (5, 3))), DAY0)
        c2.observe(match("a", "b", 12, 0, sets=((6, 0), (6, 0))), DAY0)
        self.assertGreater(c2.g["a"][0], c1.g["a"][0])

    def test_beating_stronger_opponent_gains_more(self):
        C = Core()
        for i in range(12):
            C.observe(match("strong", "weak"), DAY0 + i)
        base = Core.load(json.loads(json.dumps(C.dump(DAY0 + 20))))
        base.observe(match("newbie", "strong"), DAY0 + 30)          # сенсація
        other = Core.load(json.loads(json.dumps(C.dump(DAY0 + 20))))
        other.observe(match("newbie", "weak"), DAY0 + 30)           # очікувана перемога
        self.assertGreater(base.g["newbie"][0], other.g["newbie"][0])

    def test_tiny_matches_ignored_for_rating_but_counted(self):
        C = Core()
        C.observe(match("a", "b", 4, 2, sets=((4, 2),)), DAY0)       # < 8 геймів: не змінює рейтингів
        self.assertNotIn("a", C.g)
        self.assertEqual(C.prof["a"][P_N], 1)

    def test_retirement_counts_ret_for_loser_only_and_no_rating_update(self):
        C = Core()
        C.observe(match("a", "b", ret=True), DAY0)
        self.assertEqual(C.prof["b"][P_RET], 1)
        self.assertEqual(C.prof["a"][P_RET], 0)
        self.assertNotIn("a", C.g)

    def test_profile_counters(self):
        C = Core()
        C.observe(match("a", "b", 12, 3), DAY0)               # всього 15 <= 16
        C.observe(match("a", "c", 13, 12, sets=((7, 6), (6, 6))), DAY0 + 3)
        pa = C.prof["a"]
        self.assertEqual((pa[P_N], pa[P_W], pa[P_LAST], pa[P_U16]), (2, 2, DAY0 + 3, 1))
        self.assertEqual(len(pa[P_H]), 2)
        self.assertEqual(pa[P_H][0][1], "b")

    def test_history_bounded(self):
        from itfbot.config import HIST_N
        C = Core()
        for i in range(HIST_N + 5):
            C.observe(match("a", f"o{i}"), DAY0 + i)
        self.assertEqual(len(C.prof["a"][P_H]), HIST_N)

    def test_walkover_recorded_without_rating(self):
        C = Core()
        C.walkover("a", DAY0)
        self.assertEqual((C.prof["a"][P_WO], C.prof["a"][P_LWO]), (1, DAY0))
        self.assertNotIn("a", C.g)

    def test_is_dup_same_score_same_day(self):
        C = Core()
        m = match("a", "b", 12, 3)
        C.observe(m, DAY0)
        self.assertTrue(C.is_dup(m, DAY0))
        self.assertFalse(C.is_dup(m, DAY0 + 1))
        self.assertFalse(C.is_dup(match("a", "b", 12, 4), DAY0))
        self.assertFalse(C.is_dup(match("zz", "b"), DAY0))

    def test_psr_scale_and_clamp(self):
        C = Core()
        C.med, C.sd = 0.0, 0.6
        self.assertAlmostEqual(C.psr(0.0), 50.0)
        self.assertAlmostEqual(C.psr(0.6), 65.0)
        self.assertEqual(C.psr(100.0), 99.0)
        self.assertEqual(C.psr(-100.0), 1.0)
        self.assertAlmostEqual(C.psr_pm(0.36), 15.0)

    def test_surface_offset_learns_specialist(self):
        C = Core()
        for i in range(30):
            C.observe(match("clayqueen", "x", surf="Clay"), DAY0 + i)
            C.observe(match("x", "clayqueen", surf="Hard"), DAY0 + i)
        r_clay = C.rating("clayqueen", "Clay", DAY0 + 31)[0]
        r_hard = C.rating("clayqueen", "Hard", DAY0 + 31)[0]
        self.assertGreater(r_clay, r_hard)

    def test_pseudo_manual_results(self):
        C = Core()
        k = C.pseudo("m", "6-1 6-2 / 6-0 6-1", DAY0, "Hard")
        self.assertEqual(k, 2)
        self.assertEqual(C.prof["m"][P_W], 2)
        self.assertGreater(C.g["m"][0], C.med)
        k2 = C.pseudo("n", "1-6 2-6 / 0-6 1-6", DAY0, "Hard")
        self.assertEqual(C.prof["n"][P_W], 0)
        self.assertLess(C.g["n"][0], C.g["m"][0])
        self.assertEqual(C.pseudo("z", "", DAY0, "Hard"), 0)
        self.assertEqual(C.pseudo("z", "garbage", DAY0, "Hard"), 0)

    def test_dump_load_roundtrip(self):
        C = Core()
        for i in range(15):
            C.observe(match("a" if i % 2 else "b", "c", surf=("Clay", "Hard")[i % 2]), DAY0 + i)
        C.finish(DAY0 + 20)
        D = Core.load(json.loads(json.dumps(C.dump(DAY0 + 20))))
        for p in ("a", "b", "c"):
            for s in ("Clay", "Hard"):
                self.assertAlmostEqual(C.rating(p, s, DAY0 + 25)[0], D.rating(p, s, DAY0 + 25)[0], places=3)
        self.assertEqual(D.prof["a"][P_N], C.prof["a"][P_N])

    def test_new_prof_layout(self):
        pr = _new_prof()
        self.assertEqual(len(pr), 23)
        self.assertIsInstance(pr[P_BEAT], float)
        pr2 = _new_prof()
        pr2[P_H].append(1)
        self.assertEqual(pr[P_H], [])               # списки не спільні між профілями


if __name__ == "__main__":
    unittest.main()

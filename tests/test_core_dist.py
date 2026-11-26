"""core/distributions.py, core/scoring.py, dominance.py: розподіли, ринкові частоти, оцінка за категоріями, модель домінування."""
import array, math, unittest

from helpers import FAV_A, FAV_B, ModelCase, TmpCase, make_rows, write_db
from itfbot.config import CAT_W, CB_N, CF_NAMES, CORE_HCP, CORE_LINES, FLAG_TXT
from itfbot.core.distributions import (
    CoreCollector, _cls, _core_fit, _lm_p, _lm_z, _lo_step, _mkt_name, _mkt_p, _u_lo, core_bins_build, core_dist, core_market,
)
from itfbot.core.match import core_ctx
from itfbot.core.scoring import _ftxt, core_score, core_total
from itfbot.core.state import _dord, _side_full
from itfbot.data import load_matches
from itfbot.dominance import dom_share
from itfbot.model import load_model
from itfbot.ratings import walk


class SmallPieces(unittest.TestCase):
    def test_cls(self):
        self.assertEqual(_cls(50, 50), 0)
        self.assertEqual(_cls(50, 9), 1)
        self.assertEqual(_cls(9, 50), 2)
        self.assertEqual(_cls(9, 9), 2)                  # якщо фаворитка майже невідома, це гірший клас
        self.assertEqual(_cls(10, 10), 0)

    def test_mkt_p_definitions(self):
        d = {"T": {14: 0.2, 15: 0.2, 16: 0.2, 17: 0.4}, "M": {5: 0.5, 9: 0.3, 12: 0.2}, "S": {"6-0": 0.1, "6-1": 0.2}, "pw": 1, "sh": 1, "n": 1, "pooled": False}
        self.assertAlmostEqual(_mkt_p(d, "U", 16.5), 0.6)
        self.assertAlmostEqual(_mkt_p(d, "U", 14.0), 0.0)          # строго менше
        self.assertAlmostEqual(_mkt_p(d, "H", 8.5), 0.5)
        self.assertAlmostEqual(_mkt_p(d, "H", 9.0), 0.2)          # різниця строго більша
        self.assertAlmostEqual(_mkt_p(d, "S", "6-1"), 0.2)
        self.assertAlmostEqual(_mkt_p(d, "S", "6-4"), 0.0)

    def test_core_market_shape(self):
        d = {"T": {15: 0.5, 17: 0.5}, "M": {8: 1.0}, "S": {"6-0": 0.25, "6-1": 0.25}, "pw": 0.9, "sh": 0.7, "n": 400.0, "pooled": False}
        mk = core_market(d)
        self.assertEqual(set(mk["pu"]), set(CORE_LINES))
        self.assertEqual(set(mk["hc"]), set(CORE_HCP))
        self.assertAlmostEqual(mk["mean"], 16.0)
        self.assertEqual(mk["s1"], {"6-0": 0.25, "6-1": 0.25})
        self.assertAlmostEqual(mk["pu"][15.5], 0.5)

    def test_mkt_name(self):
        self.assertEqual(_mkt_name("U", 15.5), "менше 15.5")
        self.assertEqual(_mkt_name("U", 16.0), "менше 16")
        self.assertEqual(_mkt_name("H", 8.5), "фора −8.5")
        self.assertEqual(_mkt_name("S", "6-0"), "1-й сет 6:0")

    def test_u_lo_is_lower_but_not_below_half(self):
        for u in (0.55, 0.65, 0.8, 0.95):
            lo = _u_lo(u, 0.2, 0.2)
            self.assertLessEqual(lo, u)
            self.assertGreaterEqual(lo, 0.5)
        self.assertLess(_u_lo(0.7, 0.8, 0.8), _u_lo(0.7, 0.05, 0.05))      # більша невизначеність -> нижча оцінка

    def test_lo_step_terminates_and_goes_lower(self):
        calls = []

        def get(v):
            calls.append(v)
            return {"sh": 0.7}                      # «вічно» та сама вибірка: має зупинитись за ліміт кроків
        d = _lo_step(get, 0.7, 0.2, 0.2, 0.7)
        self.assertIsNotNone(d)
        self.assertLessEqual(len(calls), 14)
        self.assertLess(calls[-1], calls[0] + 1e-12)
        self.assertIsNone(_lo_step(lambda v: None, 0.7, 0.2, 0.2, 0.7))

    def test_lm_z_and_p(self):
        z = _lm_z(0.5, 0, False, 0.0, 0.0, 0.0)
        self.assertEqual(z, [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
        z2 = _lm_z(0.75, 1, True, 0.1, 0.2, 0.3)
        self.assertEqual((z2[3], z2[4]), (1.0, 1.0))
        self.assertAlmostEqual(_lm_p([0.0] * 8, z), 0.5)
        self.assertAlmostEqual(_lm_p([100.0] + [0.0] * 7, z), 1.0, places=6)
        self.assertGreaterEqual(_lm_p([-1e9] + [0.0] * 7, z), 0.0)          # без переповнення exp

    def test_ridge_fit_matches_closed_form(self):
        # одна ознака: w = Xty / (XtX + lam)
        XtX = [[4.0, 0.0], [0.0, 1.0]]
        Xty = [2.0, 0.0]
        w = _core_fit(XtX, Xty, [0], lam=1.0)
        self.assertAlmostEqual(w[0], 2.0 / 5.0)
        self.assertEqual(w[1], 0.0)                    # ознака поза idx не отримує ваги
        # дві ознаки з взаємодією
        XtX = [[2.0, 1.0], [1.0, 2.0]]
        w = _core_fit(XtX, [3.0, 3.0], [0, 1], lam=0.0)
        self.assertAlmostEqual(w[0], 1.0)
        self.assertAlmostEqual(w[1], 1.0)
        # вироджена система без регуляризації
        self.assertIsNone(_core_fit([[1.0, 1.0], [1.0, 1.0]], [1.0, 1.0], [0, 1], lam=0.0))

    def test_flag_texts_all_format(self):
        for key in FLAG_TXT:
            try:
                _ftxt((key, (0.5, 3, 4)))
            except IndexError:
                self.fail(f"FLAG_TXT[{key!r}] має більше місць підстановки, ніж 3")

    def test_core_total_weighted_average_ignores_missing(self):
        self.assertAlmostEqual(core_total([1.0] * 10), 100.0)
        self.assertAlmostEqual(core_total([0.0] * 10), 0.0)
        subs = [None] * 10
        subs[0], subs[1] = 1.0, 0.0
        self.assertAlmostEqual(core_total(subs), 100.0 * CAT_W[0] / (CAT_W[0] + CAT_W[1]))
        self.assertEqual(core_total([None] * 10), 0.0)
        self.assertEqual(len(CAT_W), 10)


class LeakageAndBins(TmpCase):
    def collect(self, rows):
        write_db(self.path("data"), rows)
        ms = load_matches()
        cc = CoreCollector()
        walk(ms, cc.hook)
        return ms, cc

    def test_features_of_early_matches_do_not_depend_on_future(self):
        rows = make_rows(years=(2023, 2024), n_players=60)
        ms, cc = self.collect(rows)
        n = len(cc.D)
        self.assertGreater(n, 500)
        # переписуємо результати всіх матчів 2024 року: ознаки 2023 року не змінюються
        rows2 = {2023: rows[2023], 2024: [dict(r, score="6-0 6-0", winner_name=r["loser_name"], loser_name=r["winner_name"]) for r in rows[2024]]}
        _, cc2 = self.collect(rows2)
        k = sum(1 for d in cc.D if d < 20240101)
        self.assertGreater(k, 100)
        K = cc.K
        self.assertEqual(list(cc.X[: k * K]), list(cc2.X[: k * K]))
        self.assertEqual(list(cc.D[:k]), list(cc2.D[:k]))
        self.assertEqual(list(cc.Y[:k]), list(cc2.Y[:k]))

    def test_target_is_share_minus_half_and_in_range(self):
        _, cc = self.collect(make_rows(years=(2024,), n_players=60))
        self.assertTrue(all(-0.5 <= y <= 0.5 for y in cc.Y))
        self.assertEqual(len(cc.X), len(cc.Y) * cc.K)
        self.assertEqual(len(cc.D), len(cc.Y))

    def test_bins_and_dist_invariants(self):
        _, cc = self.collect(make_rows(years=(2022, 2023, 2024), n_players=80))
        from itfbot.core.distributions import _core_fit
        w = _core_fit(cc.XtX, cc.Xty, list(range(cc.K)))
        self.assertIsNotNone(w)
        bins = core_bins_build(cc, w)
        total = sum(b[0] for (c, j), b in bins.items() if c == 9)
        self.assertEqual(total, len(cc.D))                              # «усі класи разом» містить кожен матч рівно раз
        self.assertEqual(sum(b[0] for (c, j), b in bins.items() if c != 9), total)
        for (c, j), b in bins.items():
            self.assertTrue(0 <= j < CB_N)
            self.assertEqual(sum(b[2].values()), b[0])                  # гістограма тоталів містить усі матчі біни
            self.assertEqual(sum(b[3].values()), b[0])
            self.assertEqual(sum(b[4].values()), b[0])
            self.assertTrue(0 <= b[1] <= b[0])
        # вікно дат: матчі розподіляються між [lo, hi) без втрат
        a = core_bins_build(cc, w, hi=20240101)
        b = core_bins_build(cc, w, lo=20240101)
        self.assertEqual(sum(x[0] for (c, j), x in a.items() if c == 9) + sum(x[0] for (c, j), x in b.items() if c == 9), total)
        d = core_dist(bins, 0.7, 0)
        self.assertIsNotNone(d)
        self.assertAlmostEqual(sum(d["T"].values()), 1.0, places=6)
        self.assertAlmostEqual(sum(d["M"].values()), 1.0, places=6)
        self.assertAlmostEqual(sum(d["S"].values()), 1.0, places=6)
        self.assertTrue(0.5 <= d["pw"] <= 1.0)
        self.assertTrue(0.5 <= d["sh"] <= 1.0)
        # чим більший розрив, тим вища частка геймів і менший очікуваний тотал
        lo, hi = core_dist(bins, 0.58, 0), core_dist(bins, 0.85, 0)
        self.assertLess(lo["sh"], hi["sh"])
        mean = lambda dd: sum(t * v for t, v in dd["T"].items())
        self.assertGreater(mean(lo), mean(hi))
        self.assertIsNone(core_dist({}, 0.7, 0))


class ScoringAndDominance(ModelCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.ctx = core_ctx()
        cls.day = cls.ctx["day"] + 3

    def sides(self, fav, dog, surf="Hard"):
        C = self.ctx["C"]
        return _side_full(C, fav, surf, self.day), _side_full(C, dog, surf, self.day)

    def test_scores_in_range_and_explained(self):
        F, D = self.sides(FAV_B, FAV_A)
        subs, why, pos, neg, data, excl = core_score(F, D, "Hard", 0.78, 0.7, 0.95, (1.1, 6.0), 1.0, 500.0, True, [(15.5, 2.1)])
        self.assertEqual(len(subs), 10)
        self.assertEqual(len(why), 10)
        for s in subs:
            self.assertTrue(s is None or 0.0 <= s <= 1.0, subs)
        self.assertTrue(0.0 <= core_total(subs) <= 100.0)
        for fl in pos + neg + data + excl:
            _ftxt(fl)                                              # усі прапорці мають текст і форматуються

    def test_bigger_gap_scores_higher_on_level_category(self):
        F, D = self.sides(FAV_B, FAV_A)
        lo = core_score(F, D, "Hard", 0.60)[0][0]
        hi = core_score(F, D, "Hard", 0.74)[0][0]
        self.assertLess(lo, hi)
        self.assertEqual(core_score(F, D, "Hard", None)[0][0], None)

    def test_unknown_favourite_is_excluded(self):
        F, D = self.sides(FAV_B, FAV_A)
        unknown = _side_full(self.ctx["C"], "Nobody Anywhere", "Hard", self.day)
        self.assertEqual(unknown["n"], 0)
        _, _, _, _, _, excl = core_score(unknown, D, "Hard", 0.7)
        self.assertIn("fav_unknown", [c for c, _ in excl])
        _, _, _, _, _, excl_ok = core_score(F, D, "Hard", 0.7)
        self.assertNotIn("fav_unknown", [c for c, _ in excl_ok])

    def test_dom_share_valid_and_symmetric(self):
        elo, tot, pt = load_model()
        s1, fav1, src1 = dom_share(elo, tot, FAV_A, FAV_B, "Hard", "W")
        s2, fav2, src2 = dom_share(elo, tot, FAV_B, FAV_A, "Hard", "W")
        self.assertTrue(0.5 <= s1 <= 0.95)
        self.assertAlmostEqual(s1, s2, places=9)
        self.assertFalse(fav1)
        self.assertTrue(fav2)
        self.assertEqual(src1, src2)

    def test_dom_model_learned_sensible_signs(self):
        elo, tot, _ = load_model()
        self.assertIsNotNone(tot.dom)
        w = dict(zip(["const", "elo", "elo2", "form", "exp", "new", "rank", "rank?"], tot.dom["w"]))
        self.assertGreater(w["elo"], 0.0)                         # сильніша за Elo фаворитка бере більшу частку геймів
        self.assertTrue(0.40 <= w["const"] <= 0.60)          # частка геймів рівних суперниць близька до 0.5


if __name__ == "__main__":
    unittest.main()

"""core/distributions.py, core/scoring.py, dominance.py: розподіли, ринкові частоти, оцінка за категоріями, модель домінування."""
import array, contextlib, csv, glob, io, os, random
import unittest
from unittest import mock

from helpers import COLS, FAV_A, FAV_B, ModelCase, TmpCase, make_rows, write_db
from itfbot.core import distributions as dist_mod
from itfbot.config import CAT_W, CB_N, CORE_HCP, CORE_LINES, FLAG_TXT
from itfbot.core.distributions import (
    CoreCollector, _cls, _core_fit, _lm_p, _lm_z, _lo_step, _mkt_name, _mkt_p, _u_lo, core_bins_build, core_dist, core_market,
)
from itfbot.core.match import core_ctx, item_stage
from itfbot.core.scoring import _ftxt, core_score, core_total
from itfbot.core.state import _side_full
from itfbot.data import load_matches
from itfbot.model import build, load_model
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


def _bin(n, totals, sh):
    """Корзина класу 1 без гістограм сетів: totals = {тотал: матчів}."""
    return [n, n, dict(totals), {6: n}, {"6-2": n}, sh * n]


class DogPriorPieces(unittest.TestCase):
    """Пріор малознаної слабкої: клітинки, суміш розподілів і відбір рядків."""
    BASE = {(1, 7): _bin(1000, {15: 400, 21: 600}, 0.65), (0, 7): _bin(1000, {18: 1000}, 0.65)}
    CELL = {(1, 7): _bin(90, {13: 90}, 0.75)}

    def test_switch_is_on_by_default(self):
        self.assertTrue(dist_mod.DOG_PRIOR)                              # рішення власника 05.12.2026

    def test_effective_size_of_nested_mixture_is_kish(self):
        parts = [(0.5, 1000.0), (0.3, 90.0), (0.2, 20.0)]
        inner = 0.5 / 1000 + 0.3 / 90 + 0.2 / 20                       # вага матчу з найвужчої клітинки
        middle, outer = 0.5 / 1000 + 0.3 / 90, 0.5 / 1000
        sq = 20 * inner ** 2 + 70 * middle ** 2 + 910 * outer ** 2
        self.assertAlmostEqual(20 * inner + 70 * middle + 910 * outer, 1.0)
        self.assertAlmostEqual(dist_mod._mix_n_eff(parts), 1.0 / sq)
        self.assertAlmostEqual(dist_mod._mix_n_eff([(1.0, 777.0)]), 777.0)
        rnd = random.Random(20261205)
        for _ in range(300):
            big = rnd.uniform(100.0, 5000.0)
            small = rnd.uniform(0.5, big)
            lam = rnd.random()
            n = dist_mod._mix_n_eff([(1.0 - lam, big), (lam, small)])
            self.assertTrue(small - 1e-6 <= n <= big + 1e-6, (big, small, lam, n))

    def test_effective_size_only_for_really_mixed_distribution(self):
        base = core_dist(self.BASE, 0.65, 1)
        plain = dist_mod.core_dist_prior(self.BASE, {}, 0.65, 1, False, 0, "lo")
        self.assertNotIn("n_eff", plain)
        self.assertEqual(dist_mod.core_market(plain)["n_eff"], base["n"])
        far = {"main": {(1, 0): _bin(90, {13: 90}, 0.52)}}                 # клітинка є, але не біля цієї частки геймів
        self.assertEqual(dist_mod.core_dist_prior(self.BASE, far, 0.9, 1, False, 0, None),
                         core_dist(self.BASE, 0.9, 1))
        d = dist_mod.core_dist_prior(self.BASE, {"main": self.CELL}, 0.65, 1, False, 5, None)
        cell = core_dist(self.CELL, 0.65, 1)
        lam = cell["n"] / (cell["n"] + dist_mod.DP_K)
        self.assertAlmostEqual(d["n_eff"], dist_mod._mix_n_eff([(1.0 - lam, base["n"]), (lam, cell["n"])]))
        self.assertLess(d["n_eff"], d["n"])
        self.assertEqual(dist_mod.core_market(d)["n_eff"], d["n_eff"])
        self.assertEqual(dist_mod.core_market(d)["n"], base["n"])

    def test_effective_size_never_exceeds_base_even_if_cell_is_larger(self):
        narrow = {(1, 7): _bin(310, {15: 310}, 0.65)}
        wide = {"main": {(1, 7): _bin(5000, {13: 5000}, 0.65)}}
        d = dist_mod.core_dist_prior(narrow, wide, 0.65, 1, False, 0, None)
        self.assertEqual(d["n_eff"], d["n"])

    def test_level_cells_mid_and_hi_are_mixed_with_their_own_constant(self):
        mid, hi = {(1, 7): _bin(60, {16: 60}, 0.7)}, {(1, 7): _bin(40, {19: 40}, 0.6)}
        prior = {"main": self.CELL, "main|0": self.CELL, "main|0|mid": mid, "main|0|hi": hi}
        base = core_dist(self.BASE, 0.65, 1)
        n_cell = core_dist(self.CELL, 0.65, 1)["n"]
        step = n_cell / (n_cell + dist_mod.DP_K)
        for level, total, other, cell in (("mid", 16, 19, mid), ("hi", 19, 16, hi)):
            d = dist_mod.core_dist_prior(self.BASE, prior, 0.65, 1, False, 0, level)
            n = core_dist(cell, 0.65, 1)["n"]
            lam = n / (n + 300.0)
            self.assertAlmostEqual(d["T"][total], lam, msg=level)
            self.assertNotIn(other, d["T"], level)
            self.assertAlmostEqual(d["T"][15], (1 - lam) * (1 - step) ** 2 * base["T"][15], msg=level)
            parts = [((1 - lam) * (1 - step) ** 2, base["n"]), ((1 - lam) * (1 - step) * step, n_cell),
                     ((1 - lam) * step, n_cell), (lam, n)]
            self.assertAlmostEqual(d["n_eff"], dist_mod._mix_n_eff(parts), msg=level)

    def test_cells_order_and_unknown_stage_or_level(self):
        keys = lambda *a: [k for k, _ in dist_mod._dp_cells(*a)]
        self.assertEqual(keys("main", 0, "lo"), ["main", "main|0", "main|0|lo"])
        self.assertEqual(keys("qual", 2, None), ["qual", "qual|1"])
        self.assertEqual(keys("any", 9, "hi"), ["any|2", "any|2|hi"])
        self.assertEqual([dist_mod._dp_band(n) for n in (0, 1, 2, 3, 9)], [0, 1, 1, 2, 2])

    def test_without_prior_or_for_other_classes_equals_core_dist(self):
        prior = {"main": self.CELL}
        mixed = lambda pr, cls, qual: dist_mod.core_dist_prior(self.BASE, pr, 0.65, cls, qual, 0, "lo")
        for cls in (0, 1):
            self.assertEqual(mixed(None, cls, False), core_dist(self.BASE, 0.65, cls))
        for cls in (0, 2):
            self.assertEqual(mixed(prior, cls, False), core_dist(self.BASE, 0.65, cls))
        self.assertEqual(mixed(prior, 1, True), core_dist(self.BASE, 0.65, 1))          # клітинки стадії немає
        self.assertIsNone(dist_mod.core_dist_prior({}, prior, 0.65, 1, False, 0, None))

    def test_mixture_weight_is_n_over_n_plus_k(self):
        d = dist_mod.core_dist_prior(self.BASE, {"main": self.CELL}, 0.65, 1, False, 5, None)
        base, cell = core_dist(self.BASE, 0.65, 1), core_dist(self.CELL, 0.65, 1)
        lam = cell["n"] / (cell["n"] + dist_mod.DP_K)
        self.assertAlmostEqual(d["T"][13], lam)
        self.assertAlmostEqual(d["T"][15], (1 - lam) * base["T"][15])
        self.assertAlmostEqual(sum(d["T"].values()), 1.0)
        self.assertAlmostEqual(d["sh"], (1 - lam) * base["sh"] + lam * cell["sh"])
        self.assertEqual(d["n"], base["n"])
        self.assertNotIn("P", d)


class StageOfScheduleItem(unittest.TestCase):
    def test_known_and_unknown_stage(self):
        for item, want in (({}, (False, False)),
                           ({"isQualification": None, "tournamentStage": None}, (False, False)),
                           ({"isQualification": ""}, (False, False)),
                           ({"isQualification": False}, (False, True)),
                           ({"isQualification": True}, (True, True)),
                           ({"isQualification": "true"}, (True, True)),
                           ({"tournamentStage": "Main Draw"}, (False, True)),
                           ({"tournamentStage": "Qualification"}, (True, True)),
                           ({"source": "oddspapi", "isQualification": False}, (False, False)),
                           ({"source": "oddspapi", "isQualification": True}, (True, True))):
            self.assertEqual(item_stage(item), want, item)


class DogPriorBuild(TmpCase):
    def men_rows(self):
        os.makedirs(self.path("data"), exist_ok=True)
        with open(self.path("data", "atp_matches_2024.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, COLS)
            w.writeheader()
            w.writerows(make_rows(years=(2024,), n_players=40)[2024])

    def unsuitable_women_rows(self):
        rows = make_rows(years=(2024,), n_players=40)
        for r in rows[2024]:
            r["score"] = "6-1 RET"                                       # жоден матч не годиться для розподілів
        write_db(self.path("data"), rows)

    def test_build_without_suitable_women_matches(self):
        for prepare in (self.men_rows, self.unsuitable_women_rows):
            for f in glob.glob(self.path("data", "*.csv")):
                os.remove(f)
            prepare()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                build(64.0, 0.75)
            self.assertIn("придатних матчів немає", out.getvalue())
            ctx = core_ctx()
            self.assertEqual(ctx["dog_prior"], {})

    def test_level_groups_get_their_own_cells(self):
        write_db(self.path("data"), make_rows(years=(2023, 2024), n_players=80))
        cc = CoreCollector()
        walk(load_matches(), cc.hook)
        w = _core_fit(cc.XtX, cc.Xty, list(range(cc.K)))
        count = lambda block, key: sum(bn[0] for bn in block["bins"].get(key, {}).values())
        for code, level in ((2, "mid"), (3, "hi")):
            with mock.patch.object(cc, "LG", array.array("B", [code] * len(cc.D))):
                block = dist_mod.core_prior_build(cc, w)
            levelled = [k for k in block["bins"] if k.count("|") == 2]
            self.assertTrue(levelled and all(k.endswith("|" + level) for k in levelled), levelled)
            for key in levelled:
                self.assertEqual(count(block, key), count(block, key.rsplit("|", 1)[0]))

    def test_cells_use_only_class_one_rows_of_last_years(self):
        write_db(self.path("data"), make_rows(years=(2016, 2024), n_players=80))
        cc = CoreCollector()
        walk(load_matches(), cc.hook)
        self.assertEqual(len(cc.LG), len(cc.D))
        w = _core_fit(cc.XtX, cc.Xty, list(range(cc.K)))
        new_old = array.array("b", cc.O)
        for i, d in enumerate(cc.D):                    # у старих роках слабкою оголошуємо дебютантку: не має вплинути
            if d < 20180000:
                new_old[10 * i + 5] = 0
        a = dist_mod.core_prior_build(cc, w)
        with mock.patch.object(cc, "O", new_old):
            b = dist_mod.core_prior_build(cc, w)
        self.assertEqual(a, b)
        self.assertGreater(a["since"], 20180000)
        recent = 0
        for i, d in enumerate(cc.D):
            s = 0.5 + sum(w[k] * cc.X[i * cc.K + k] for k in range(cc.K))
            na, nb = cc.O[10 * i + 5], cc.O[10 * i + 6]
            recent += d >= a["since"] and _cls(*((na, nb) if s >= 0.5 else (nb, na))) == 1
        self.assertEqual(a["n"], recent)
        for key, bins in a["bins"].items():
            self.assertTrue(all(k.startswith("1|") for k in bins), key)
        count = lambda key: sum(bn[0] for bn in a["bins"].get(key, {}).values())
        self.assertEqual(count("main") + count("qual"), a["n"])
        self.assertEqual(sum(count(f"any|{n}") for n in range(3)), a["n"])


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

    def test_dom_model_learned_sensible_signs(self):
        elo, tot, _ = load_model()
        self.assertIsNotNone(tot.dom)
        w = dict(zip(["const", "elo", "elo2", "form", "exp", "new", "rank", "rank?"], tot.dom["w"]))
        self.assertGreater(w["elo"], 0.0)                         # сильніша за Elo фаворитка бере більшу частку геймів
        self.assertTrue(0.40 <= w["const"] <= 0.60)          # частка геймів рівних суперниць близька до 0.5


if __name__ == "__main__":
    unittest.main()

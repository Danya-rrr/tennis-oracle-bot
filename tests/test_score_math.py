"""Розподіл геймів сету/матчу (dominance.py): перевірка проти замкнених формул."""
import unittest
from math import comb

from itfbot.dominance import _p_under, _set_dist, _total_dist


class SetDist(unittest.TestCase):
    P = (0.5, 0.63, 0.8, 0.95)

    def test_sums_to_one(self):
        for p in self.P:
            self.assertAlmostEqual(sum(_set_dist(p, 0, 0).values()), 1.0)

    def test_closed_forms_for_a_winning_6_k(self):
        for p in self.P:
            q = 1 - p
            d = _set_dist(p, 0, 0)
            for k in range(5):
                self.assertAlmostEqual(d[(6 + k, True)], comb(5 + k, k) * p ** 6 * q ** k, msg=(p, k))
                self.assertAlmostEqual(d[(6 + k, False)], comb(5 + k, k) * q ** 6 * p ** k, msg=(p, k))

    def test_closed_form_7_5_and_tiebreak(self):
        for p in self.P:
            q = 1 - p
            d = _set_dist(p, 0, 0)
            self.assertAlmostEqual(d[(12, True)], comb(10, 5) * p ** 7 * q ** 5)
            p66 = 2 * comb(10, 5) * p ** 6 * q ** 6
            self.assertAlmostEqual(d[(13, True)], p66 * p)
            self.assertAlmostEqual(d[(13, False)], p66 * q)

    def test_possible_totals_only(self):
        d = _set_dist(0.6, 0, 0)
        self.assertEqual(sorted({t for t, _ in d}), [6, 7, 8, 9, 10, 12, 13])    # 11 геймів у сеті неможливо

    def test_symmetry(self):
        d1, d2 = _set_dist(0.7, 0, 0), _set_dist(0.3, 0, 0)
        for (t, aw), pr in d1.items():
            self.assertAlmostEqual(pr, d2[(t, not aw)])

    def test_resume_from_score(self):
        # при 5:0 ще один гейм, і сет закінчено 6:0 з імовірністю p
        d = _set_dist(0.7, 5, 0)
        self.assertAlmostEqual(d[(6, True)], 0.7)
        self.assertAlmostEqual(sum(d.values()), 1.0)
        # завершений сет повертається як є
        self.assertEqual(_set_dist(0.7, 6, 3), {(9, True): 1.0})
        self.assertEqual(_set_dist(0.7, 2, 6), {(8, False): 1.0})

    def test_tiebreak_start_state(self):
        d = _set_dist(0.6, 6, 6)
        self.assertEqual(d, {(13, True): 0.6, (13, False): 0.4})

    def test_extremes(self):
        d1, d0 = _set_dist(1.0, 0, 0), _set_dist(0.0, 0, 0)
        self.assertEqual(d1[(6, True)], 1.0)
        self.assertEqual(sum(v for k, v in d1.items() if k != (6, True)), 0.0)
        self.assertEqual(d0[(6, False)], 1.0)


class TotalDist(unittest.TestCase):
    def test_sums_to_one(self):
        for p in (0.5, 0.7, 0.9):
            self.assertAlmostEqual(sum(_total_dist(p, 0, 0, 0, 0, 0).values()), 1.0)

    def test_min_total_12_closed_form(self):
        for p in (0.5, 0.7, 0.9):
            q = 1 - p
            d = _total_dist(p, 0, 0, 0, 0, 0)
            self.assertAlmostEqual(d[12], p ** 12 + q ** 12)
            self.assertAlmostEqual(d[13], 12 * (p ** 12 * q + q ** 12 * p))
            self.assertNotIn(11, d)

    def test_total_never_below_12_or_above_39(self):
        d = _total_dist(0.5, 0, 0, 0, 0, 0)
        self.assertGreaterEqual(min(d), 12)
        self.assertLessEqual(max(d), 39)             # 3 сети по 13

    def test_after_first_set_won_6_0(self):
        # лідер виграв 1-й сет 6:0 (base=6, сети 1:0); решта: або 2-й сет за лідера (всього 6+6..13), або три сети
        d = _total_dist(0.7, 1, 0, 6, 0, 0)
        self.assertAlmostEqual(sum(d.values()), 1.0)
        self.assertGreaterEqual(min(d), 12)
        self.assertAlmostEqual(d[12], 0.7 ** 6)

    def test_decided_match_returns_base_plus_current_set(self):
        # лідер уже 1:0 по сетах і веде 5:0 у другому: всього = base + сет
        d = _total_dist(0.5, 1, 0, 6, 5, 0)
        self.assertAlmostEqual(d[12], 0.5)           # 6:0 ...
        self.assertAlmostEqual(sum(d.values()), 1.0)

    def test_p_under_matches_sum_of_pmf_and_monotone(self):
        d = _total_dist(0.6, 0, 0, 0, 0, 0)
        for line in (12.5, 15.5, 18.5, 40.5):
            self.assertAlmostEqual(_p_under(0.6, 0, 0, 0, 0, 0, line), sum(v for t, v in d.items() if t < line))
        ps = [_p_under(0.6, 0, 0, 0, 0, 0, L) for L in (12.5, 14.5, 16.5, 18.5, 20.5)]
        self.assertEqual(ps, sorted(ps))
        self.assertAlmostEqual(_p_under(0.6, 0, 0, 0, 0, 0, 12.0), 0.0)
        self.assertAlmostEqual(_p_under(0.6, 0, 0, 0, 0, 0, 100), 1.0)

    def test_stronger_favourite_means_fewer_games(self):
        us = [_p_under(p, 0, 0, 0, 0, 0, 16.5) for p in (0.5, 0.6, 0.7, 0.8, 0.9)]
        self.assertEqual(us, sorted(us))

    def test_known_value_p05_under_165(self):
        # незалежний розрахунок P(total<=16) при p=0.5: два сети (2:0) <= 16 геймів; 3 сети мінімум 18
        p = 0.5
        d = _set_dist(p, 0, 0)
        two_set = sum(pa * pb for (ta, aa), pa in d.items() for (tb, ab), pb in d.items() if aa == ab and ta + tb <= 16)
        self.assertAlmostEqual(_p_under(p, 0, 0, 0, 0, 0, 16.5), two_set)


if __name__ == "__main__":
    unittest.main()

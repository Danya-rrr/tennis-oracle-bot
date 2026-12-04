"""tools/collapse_research.py and tools/hcal_research.py: set-score model under independent games, Beta posterior, bootstrap, BH, and an end-to-end
run on the synthetic isolated database (no network)."""
import contextlib, io, json, os, random, sys, unittest

import helpers
from helpers import make_rows, write_db

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))
import collapse_research as CR   # noqa: E402
import hcal_research as HC   # noqa: E402


class SetModelTests(unittest.TestCase):
    def test_set_probs_sum_and_symmetry(self):
        for p in (0.2, 0.5, 0.73):
            sp = CR.set_probs(p)
            self.assertAlmostEqual(sum(sp), 1.0, places=9)
        a, b = CR.set_probs(0.6), CR.set_probs(0.4)
        for (x, y), v in zip(CR.OUTCOMES, a):
            self.assertAlmostEqual(v, b[CR.OIDX[(y, x)]], places=12)

    def test_set_probs_bagel(self):
        self.assertAlmostEqual(CR.set_probs(0.7)[CR.OIDX[(6, 0)]], 0.7 ** 6, places=12)

    def test_tiebreak_counts_as_one_game(self):
        self.assertEqual(CR.GAMES[CR.OIDX[(7, 6)]], 13)

    def test_m1_large_kappa_tends_to_m0(self):
        a, b = CR.m1(0.65, 0, 0, 5000), CR.m0(0.65)
        for x, y in zip(a, b):
            self.assertAlmostEqual(x, y, delta=0.01)

    def test_m1_updates_towards_lopsided_first_set(self):
        prior = CR.mean_games(CR.m1(0.62, 0, 0, 20))
        after = CR.mean_games(CR.m1(0.62, 6, 0, 20))
        self.assertLess(after, prior)
        self.assertLess(CR.mean_games(CR.m1(0.62, 6, 0, 20, 0.5)), after)       # positive delta = shorter set 2

    def test_valid_set(self):
        for s in ((6, 0), (4, 6), (7, 5), (6, 7)):
            self.assertTrue(CR.valid_set(*s))
        for s in ((6, 5), (4, 1), (8, 6), (10, 8)):
            self.assertFalse(CR.valid_set(*s))


class StatsTests(unittest.TestCase):
    def test_bh(self):
        self.assertEqual(CR.bh([0.001, 0.02, 0.04, 0.9]), [True, True, False, False])
        self.assertEqual(CR.bh([0.5, 0.6]), [False, False])

    def test_boot_mean_negative_effect(self):
        rng = random.Random(1)
        items = [(i // 5, -1.0 + 0.1 * (i % 3)) for i in range(300)]
        m, lo, hi, p = CR.boot_mean(items, rng, n=300)
        self.assertLess(hi, 0)
        self.assertLess(p, 0.01)

    def test_boot_diff(self):
        rng = random.Random(2)
        items = [(i, 0, 8.0) for i in range(100)] + [(i, 1, 10.0) for i in range(100)]
        d, lo, hi, p, n0, n1 = CR.boot_diff(items, rng, n=200)
        self.assertAlmostEqual(d, -2.0)
        self.assertEqual((n0, n1), (100, 100))


class EndToEndTests(helpers.TmpCase):
    def test_runs_on_synthetic_db(self):
        write_db(self.path("data"), make_rows())
        rows, nfit = CR.extract(20990101)
        self.assertTrue(rows)
        for d, u, q, a1, b1, a2, b2 in rows:
            self.assertGreaterEqual(u, 0.5)
            self.assertTrue(CR.valid_set(a1, b1) and CR.valid_set(a2, b2))
        d0 = sorted(r[0] for r in rows)[len(rows) // 2]

        class A:
            disc_from, conf_from = 0, d0
        with contextlib.redirect_stdout(io.StringIO()):
            res = CR.analyse(rows, A)
        self.assertIn(res["verdict"], ("confirmed", "rejected", "inconclusive"))
        self.assertEqual(len(res["family"]), 9)
        json.dumps(res)


class HcalTests(helpers.TmpCase):
    def test_items_sign(self):
        rows = [(20240105, 0.7, 0, 0, 20, 14, [0.9, 0.9, 0.9, 0.9]), (20240105, 0.7, 0, 0, 20, 20, [0.2, 0.2, 0.2, 0.2])]
        it = HC.items(rows)
        self.assertEqual(len(it), 8)
        self.assertAlmostEqual(sum(v for _w, v in it) / 8, (4 * -10.0 + 4 * 20.0) / 8)

    def test_fold_and_analyse_on_synthetic_db(self):
        write_db(self.path("data"), make_rows())
        wo = []
        matches = HC.load_matches(wo_out=wo)
        rows, nfit = HC.fold_rows(matches, wo, False, 2025)
        self.assertTrue(rows)
        self.assertTrue(all(20250101 <= r[0] < 20260101 for r in rows))
        for r in rows:
            self.assertTrue(all(0.0 <= p <= 1.0 for p in r[6]))
            self.assertEqual(r[6], sorted(r[6]))                     # P(under L) grows with L
        res = HC.analyse(rows)
        self.assertEqual(len(res["family"]), 48)
        json.dumps(res)


if __name__ == "__main__":
    unittest.main()

"""Калибровка (reliability), Glicko-2 и нижняя граница разрыва: свойства на случайных входах с фиксированным seed."""
import math
import random
import unittest

from itfbot import glicko
from itfbot import reliability as rl


def _sample(n: int, a: float, b: float, seed: int) -> tuple[list[float], list[int]]:
    """Прогнозы q и исходы с истинной P = σ(a + b·logit q)."""
    rnd = random.Random(seed)
    p, y = [], []
    for _ in range(n):
        q = rnd.uniform(0.05, 0.95)
        p.append(q)
        y.append(int(rnd.random() < rl.sigmoid(a + b * rl.logit(q))))
    return p, y


class TestReliability(unittest.TestCase):
    def test_bins_and_wilson(self):
        p, y = _sample(5000, 0.0, 1.0, 1)
        bins = rl.reliability(p, y, (0.0, 0.25, 0.5, 0.75, 1.0))
        self.assertEqual(sum(b.n for b in bins), 5000)
        for b in bins:
            self.assertLessEqual(b.ci_lo, b.freq)
            self.assertGreaterEqual(b.ci_hi, b.freq)
            self.assertTrue(b.lo <= b.mean_p <= b.hi)
        self.assertLess(rl.ece(bins), 0.03)            # прогноз калиброван по построению

    def test_right_edge_included_and_outside_skipped(self):
        bins = rl.reliability([1.0, 0.4], [1, 0], (0.5, 1.0))
        self.assertEqual([(b.n, b.freq) for b in bins], [(1, 1.0)])

    def test_pav_monotone_and_mass(self):
        rnd = random.Random(3)
        for _ in range(50):
            n = rnd.randint(1, 60)
            p = [rnd.random() for _ in range(n)]
            y = [rnd.randint(0, 1) for _ in range(n)]
            w = [rnd.uniform(0.5, 2.0) for _ in range(n)]
            kn = rl.pav_fit(p, y, w)
            ys = [k[1] for k in kn]
            self.assertEqual(ys, sorted(ys))
            self.assertTrue(all(0.0 <= v <= 1.0 for v in ys))
            self.assertTrue(min(y) <= ys[0] and ys[-1] <= max(y))
            xs = sorted(rnd.random() for _ in range(20))
            out = [rl.iso_apply(kn, x) for x in xs]
            self.assertEqual(out, sorted(out))

    def test_pav_known_pooling(self):
        kn = rl.pav_fit([0.1, 0.2, 0.3], [1, 0, 1])
        self.assertEqual(len(kn), 2)
        self.assertAlmostEqual(kn[0][0], 0.15)
        self.assertAlmostEqual(kn[0][1], 0.5)
        self.assertEqual(kn[1], (0.3, 1.0))
        kn = rl.pav_fit([0.1, 0.2, 0.3], [0, 0, 1])          # равные соседи сливаются: результат тот же
        self.assertEqual([round(x, 9) for x, _ in kn], [0.15, 0.3])
        self.assertEqual([v for _, v in kn], [0.0, 1.0])

    def test_platt_recovers_distortion(self):
        p, y = _sample(20000, 0.4, 1.6, 5)
        a, b = rl.platt_fit(p, y)
        self.assertAlmostEqual(a, 0.4, delta=0.08)
        self.assertAlmostEqual(b, 1.6, delta=0.1)
        # после Platt log loss не хуже исходного
        self.assertLess(rl.log_loss([rl.platt_apply((a, b), q) for q in p], y), rl.log_loss(p, y))

    def test_platt_degenerate_is_identity(self):
        self.assertEqual(rl.platt_fit([0.7, 0.8], [1, 1]), (0.0, 1.0))

    def test_logit_fit_two_features(self):
        rnd = random.Random(11)
        x, y = [], []
        for _ in range(20000):
            f = [rnd.gauss(0, 1), float(rnd.random() < 0.3)]
            x.append(f)
            y.append(int(rnd.random() < rl.sigmoid(-0.2 + 0.8 * f[0] + 0.5 * f[1])))
        b = rl.logit_fit(x, y, l2=0.0)
        for got, want in zip(b, (-0.2, 0.8, 0.5)):
            self.assertAlmostEqual(got, want, delta=0.08)

    def test_block_bootstrap(self):
        p, y = _sample(2000, 0.0, 1.0, 9)
        weeks = [str(i // 40) for i in range(2000)]
        ci = rl.block_bootstrap(weeks, lambda ix: sum(y[i] for i in ix) / len(ix))
        mean = sum(y) / len(y)
        self.assertLessEqual(ci[0], mean)
        self.assertGreaterEqual(ci[1], mean)
        self.assertIsNone(rl.block_bootstrap(["a"] * 10, lambda ix: 0.0))

    def test_metrics_empty(self):
        self.assertIsNone(rl.log_loss([], []))
        self.assertIsNone(rl.brier([], []))
        self.assertIsNone(rl.ece([]))


class TestGlicko(unittest.TestCase):
    def test_symmetry_and_direction(self):
        g = glicko.Glicko2()
        rnd = random.Random(2)
        names = [f"p{i}" for i in range(12)]
        for day in range(300):
            a, b = rnd.sample(names, 2)
            mu_a, _, _ = g.state(a, day)
            mu_b, _, _ = g.state(b, day)
            g.update(a, b, day)
            self.assertGreater(g.state(a, day)[0], mu_a)
            self.assertLess(g.state(b, day)[0], mu_b)
            x, y = rnd.sample(names, 2)
            self.assertAlmostEqual(g.prob(x, y, day) + g.prob(y, x, day), 1.0, places=12)

    def test_rd_shrinks_with_matches_and_grows_idle(self):
        g = glicko.Glicko2()
        for d in range(20):
            g.update("a", f"o{d}", d)
        _, phi, n = g.state("a", 20)
        self.assertEqual(n, 20)
        self.assertLess(phi, glicko.PHI0)
        _, phi_idle, _ = g.state("a", 20 + 365)
        self.assertGreater(phi_idle, phi)
        self.assertLessEqual(g.state("a", 20 + 365 * 50)[1], glicko.PHI_MAX)

    def test_weight_dampens_update(self):
        g1, g2 = glicko.Glicko2(), glicko.Glicko2()
        g1.update("a", "b", 0, 1.0)
        g2.update("a", "b", 0, 0.4)
        self.assertGreater(g1.state("a", 0)[0], g2.state("a", 0)[0])
        self.assertLess(g1.state("a", 0)[1], g2.state("a", 0)[1])      # меньше информации — шире неопределённость

    def test_lcb_penalises_uncertain_dog(self):
        """Одинаковый точечный разрыв: у пары с малоизвестной слабой нижняя граница ниже."""
        g = glicko.Glicko2()
        g.p["fav"] = glicko.Player(1.0, 0.3, 0.06, 0, 50)
        g.p["dog_known"] = glicko.Player(0.0, 0.3, 0.06, 0, 50)
        g.p["dog_new"] = glicko.Player(0.0, 1.5, 0.06, 0, 1)
        gk, lk = g.gap("fav", "dog_known", 0)
        gn, ln = g.gap("fav", "dog_new", 0)
        self.assertAlmostEqual(gk, gn)
        self.assertLess(ln, lk)
        self.assertLessEqual(lk, gk)
        self.assertLess(g.gap("fav", "dog_known", 0, z=2.0)[1], lk)
        # неопределённость тянет вероятность к 0.5
        self.assertLess(g.prob("fav", "dog_new", 0), g.prob("fav", "dog_known", 0))

    def test_new_sigma_finite(self):
        rnd = random.Random(4)
        for _ in range(200):
            s = glicko._new_sigma(rnd.uniform(0.05, 2.0), rnd.uniform(0.01, 0.2), rnd.uniform(0.1, 50.0),
                                  rnd.uniform(-10, 10))
            self.assertTrue(math.isfinite(s) and s > 0)


if __name__ == "__main__":
    unittest.main()

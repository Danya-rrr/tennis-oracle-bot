"""Статистичне ядро контуру A (itfbot/qstats.py; ревізія 5: H3, H4, M1, M2, M4, M9).

Еталонні значення звірено з незалежним розрахунком numpy/scipy (явні матриці n×n для CR2 і ступенів свободи Белла–Маккаффрі)
під час ревізії 5; тут вони зафіксовані числами, тож тест не потребує numpy.
"""
import math, random, unittest

import helpers  # noqa: F401  (шлях до пакета, як в інших тестах)

from itfbot import qstats as Q


def sample(seed=1, n=900, G=9):
    rng = random.Random(seed)
    wk = [i % G for i in range(n)]
    x = [rng.uniform(0.05, 0.95) for _ in range(n)]
    u = [rng.gauss(0, 0.4) for _ in range(G)]
    y = [1 if rng.random() < Q._sigm(0.2 + 0.9 * Q.logit(p) + u[w]) else 0 for p, w in zip(x, wk)]
    return x, y, wk, u, rng


class Distributions(unittest.TestCase):
    def test_t_ppf_matches_scipy(self):
        for q, df, ref in ((0.975, 11, 2.200985160082949), (0.9875, 23, 2.3978750646569895), (0.975, 3.7, 2.8675207071912086),
                           (0.995, 35, 2.723805589208047)):
            self.assertAlmostEqual(Q.t_ppf(q, df), ref, places=9)
        self.assertAlmostEqual(Q.t_ppf(0.025, 11), -2.200985160082949, places=9)

    def test_clopper_pearson(self):
        self.assertAlmostEqual(Q.cp_upper(50, 2000), 0.031538027740025856, places=12)
        self.assertAlmostEqual(Q.cp_upper(0, 2000), 0.0014967448951882837, places=12)
        self.assertAlmostEqual(Q.cp_upper(80, 2000), 0.047976718944538796, places=12)
        self.assertEqual(Q.cp_upper(5, 5), 1.0)
        self.assertEqual(Q.cp_lower(0, 10), 0.0)


class Estimators(unittest.TestCase):
    def test_logistic_and_sandwiches_reference(self):
        x, y, wk, u, _ = sample()
        f = Q.fit_logistic(x, y)
        self.assertTrue(f.ok)
        self.assertAlmostEqual(f.beta[0], 0.13511233738185605, places=8)
        self.assertAlmostEqual(f.beta[1], 0.8609429115998081, places=8)
        self.assertAlmostEqual(Q.var_cr1(f, wk, [0, 1])[0], 0.0054436197886706325, places=10)
        v, G, df = Q.var_cr2(f, wk, [0, 1])
        self.assertAlmostEqual(v, 0.005492982240514382, places=10)
        self.assertAlmostEqual(df, 7.912315131447273, places=6)
        f0 = Q.fit_logistic(x, y, intercept=False)
        self.assertAlmostEqual(f0.beta[0], 0.8625347593807106, places=8)

    def test_mean_cr2_closed_form(self):
        x, y, wk, u, rng = sample()
        e = [rng.gauss(0.01, 0.4) + 0.1 * u[w] for w in wk]
        f = Q.fit_mean(e)
        m = sum(e) / len(e)
        S, N = {}, {}
        for v, w in zip(e, wk):
            S[w] = S.get(w, 0.0) + v - m
            N[w] = N.get(w, 0) + 1
        n = len(e)
        ref = sum(S[g] ** 2 / (1 - N[g] / n) for g in S) / n ** 2
        v, G, df = Q.var_cr2(f, wk, [1])
        self.assertAlmostEqual(v, ref, places=14)
        self.assertAlmostEqual(df, 8.0, places=6)            # рівні кластери: BM df = G − 1
        G1 = len(S)
        self.assertAlmostEqual(Q.var_cr1(f, wk, [1])[0], G1 / (G1 - 1) * (n - 1) / (n - 1) * sum(s * s for s in S.values()) / n ** 2, places=14)

    def test_twoway_equals_bruteforce(self):
        rng = random.Random(3)
        n = 300
        P = [f"p{i}" for i in range(30)]
        wk = [rng.randrange(6) for _ in range(n)]
        pl = [tuple(rng.sample(P, 2)) for _ in range(n)]
        pl[5] = pl[4]
        wk[5] = wk[4]
        pl[7] = (pl[4][1], pl[4][0])
        e = [rng.gauss(0, 1) for _ in range(n)]
        f = Q.fit_mean(e)
        v, G = Q.var_twoway_week_player(f, wk, pl, [1])
        z = [s[0] / n for s in f.score]
        bf = sum(z[i] * z[j] for i in range(n) for j in range(n) if wk[i] == wk[j] or set(pl[i]) & set(pl[j])) * G / (G - 1)
        self.assertAlmostEqual(v, max(bf, Q.var_cr1(f, wk, [1])[0]), places=14)

    def test_irls_failure_reasons(self):
        self.assertEqual(Q.fit_logistic([0.3, 0.4, 0.6], [1, 1, 1]).reason, "усі y однакові")
        self.assertEqual(Q.fit_logistic([0.3, 0.3, 0.3], [1, 0, 1]).reason, "дисперсія logit(p) < 1e-12")
        sep = Q.fit_logistic([0.2, 0.3, 0.7, 0.8] * 10, [0, 0, 1, 1] * 10)
        self.assertFalse(sep.ok)                               # повне розділення: |b| > 10
        self.assertEqual(Q.fit_logistic([], []).reason, "порожня вибірка")

    def test_order_invariance(self):
        x, y, wk, u, rng = sample()
        idx = list(range(len(x)))
        rng.shuffle(idx)
        f1 = Q.fit_logistic(x, y)
        f2 = Q.fit_logistic([x[i] for i in idx], [y[i] for i in idx])
        for m in ("W_CR1", "W_CR2", "W_CR2_BM"):
            a = Q.interval(f1, [0, 1], 0.95, m, weeks=wk)
            b = Q.interval(f2, [0, 1], 0.95, m, weeks=[wk[i] for i in idx])
            self.assertAlmostEqual(a[0], b[0], places=10)
            self.assertAlmostEqual(a[1], b[1], places=10)

    def test_bootstrap_deterministic_and_order_free(self):
        rng = random.Random(5)
        e = [rng.gauss(0, 1) for _ in range(200)]
        k = [i % 17 for i in range(200)]
        a = Q.boot_mean_ci(e, k, 0.95, 499, 20261116)
        b = Q.boot_mean_ci(e, k, 0.95, 499, 20261116)
        self.assertEqual(a, b)
        idx = list(range(200))
        rng.shuffle(idx)
        c = Q.boot_mean_ci([e[i] for i in idx], [k[i] for i in idx], 0.95, 499, 20261116)
        self.assertAlmostEqual(a[0], c[0], places=12)
        self.assertAlmostEqual(a[1], c[1], places=12)


class Decision(unittest.TestCase):
    def test_rule(self):
        self.assertEqual(Q.decide(-0.01, 0.02, -0.03, 0.03), "PASS")
        self.assertEqual(Q.decide(-0.01, 0.031, -0.03, 0.03), "UNDETERMINED")
        self.assertEqual(Q.decide(0.031, 0.05, -0.03, 0.03), "FAIL")
        self.assertEqual(Q.decide(0.75, 0.79, 0.8, 1.2), "FAIL")
        self.assertEqual(Q.decide(-0.01, 0.02, -0.03, 0.03, minimums_ok=False), "UNDETERMINED")
        self.assertEqual(Q.decide(0.031, 0.05, -0.03, 0.03, minimums_ok=False), "UNDETERMINED")
        self.assertEqual(Q.decide(float("nan"), 0.02, -0.03, 0.03), "UNDETERMINED")


class T2Orientation(unittest.TestCase):
    """M4: t2_fav / t2_p з p1_win за наперед зафіксованим правилом; поле fav Core не використовується."""

    def test_rule(self):
        self.assertEqual(Q.t2_orient(0.5), (None, None))
        self.assertEqual(Q.t2_orient(0.5 + 5e-10), (None, None))
        self.assertEqual(Q.t2_orient(0.5 - 5e-10), (None, None))
        fav, p = Q.t2_orient(0.5 + 2e-9)
        self.assertEqual(fav, "p1")
        self.assertGreater(p, 0.5)
        self.assertEqual(Q.t2_orient(0.3), ("p2", 0.7))
        self.assertEqual(Q.t2_orient(0.8), ("p1", 0.8))
        for bad in (None, float("nan"), -0.1, 1.1):
            self.assertEqual(Q.t2_orient(bad), (None, None))

    def test_swap_p1_p2_invariant(self):
        rng = random.Random(9)
        ps = [rng.uniform(0.02, 0.98) for _ in range(500)]
        win1 = [1 if rng.random() < p else 0 for p in ps]
        e1, e2 = [], []
        for p, w in zip(ps, win1):
            f1, q1 = Q.t2_orient(p)
            f2, q2 = Q.t2_orient(1 - p)                       # ті самі матчі, учасниці переставлені
            y1 = 1 if (f1 == "p1") == (w == 1) else 0
            y2 = 1 if (f2 == "p1") == (w == 0) else 0
            e1.append(q1 - y1)
            e2.append(q2 - y2)
        self.assertAlmostEqual(sum(e1), sum(e2), places=9)

    def test_tie_counted_separately_same_rule_for_shadow(self):
        """Тінь M0 рахує свою фаворитку тим самим правилом: функція одна, порогу немає в іншому місці."""
        main, shadow = Q.t2_orient(0.62), Q.t2_orient(0.45)
        self.assertEqual((main[0], shadow[0]), ("p1", "p2"))


if __name__ == "__main__":
    unittest.main()

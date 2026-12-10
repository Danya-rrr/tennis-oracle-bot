"""ratings.py: Elo, Totals (емпіричний розподіл геймів), хронологічний прохід walk."""
import copy, json, random, unittest
from collections import defaultdict
from unittest import mock

from itfbot import config
from itfbot.config import MIN_SURFACE_N, START_ELO, SURF_WEIGHT, SURFACES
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


# ---------- навчений старт новачка (config.ELO_ROOKIE, дослід 10.12.2026) ----------
class _LegacyElo:
    """Elo до появи ELO_ROOKIE (код ratings.Elo на коміті 2067fcd): еталон для «вимкнено — як раніше»."""

    def __init__(self):
        self.r = defaultdict(lambda: START_ELO)
        self.rs = defaultdict(lambda: defaultdict(lambda: START_ELO))
        self.n = defaultdict(int)
        self.ns = defaultdict(lambda: defaultdict(int))

    def rating(self, p, surface):
        if surface in SURFACES:
            return (1 - SURF_WEIGHT) * self.r[p] + SURF_WEIGHT * self.rs[surface][p]
        return self.r[p]

    def prob(self, a, b, surface):
        return 1.0 / (1.0 + 10 ** (-(self.rating(a, surface) - self.rating(b, surface)) / 400.0))

    def update(self, w, l, surface, ret=False):
        ks = 0.7 if ret else 1.0
        p = 1.0 / (1.0 + 10 ** (-(self.r[w] - self.r[l]) / 400.0))
        kw, kl = Elo._k(self.n[w]) * ks, Elo._k(self.n[l]) * ks
        self.r[w] += kw * (1 - p)
        self.r[l] -= kl * (1 - p)
        self.n[w] += 1
        self.n[l] += 1
        if surface in SURFACES:
            ps = 1.0 / (1.0 + 10 ** (-(self.rs[surface][w] - self.rs[surface][l]) / 400.0))
            ksw, ksl = Elo._k(self.ns[surface][w]) * ks, Elo._k(self.ns[surface][l]) * ks
            self.rs[surface][w] += ksw * (1 - ps)
            self.rs[surface][l] -= ksl * (1 - ps)
            self.ns[surface][w] += 1
            self.ns[surface][l] += 1


def synth(seed=20261210, n=3000):
    """Синтетична база: гравчині приходять поступово (є новачки весь час), покриття — і відомі, і ні, 5% знятих."""
    rnd = random.Random(seed)
    surfs = ("Clay", "Hard", "Grass", "Carpet", "", "Indoor")
    out, pool = [], []
    for _ in range(n):
        while rnd.random() < 0.08 or len(pool) < 4:
            pool.append(f"p{len(pool)}")
        a, b = rnd.sample(pool, 2)
        out.append({"w": a, "l": b, "surface": rnd.choice(surfs), "ret": rnd.random() < 0.05,
                    "total": None, "tour": "W", "bo": 3})
    return out


def elo_state(e):
    return (dict(e.r), dict(e.n), {s: dict(d) for s, d in e.rs.items()}, {s: dict(d) for s, d in e.ns.items()},
            e.start(), {s: e.start(s) for s in e.rs})


class EloRookieOffTests(unittest.TestCase):
    """Вимкнено (як у роботі): ті самі числа, що до появи ELO_ROOKIE."""

    def setUp(self):
        p = mock.patch.object(config, "ELO_ROOKIE", False)
        p.start()
        self.addCleanup(p.stop)

    def test_same_as_legacy_on_synthetic_base(self):
        ms = synth()
        e, _, _ = walk(ms)
        old = _LegacyElo()
        for m in ms:
            old.prob(m["w"], m["l"], m["surface"])               # як walk: читання перед оновленням
            old.update(m["w"], m["l"], m["surface"], m["ret"])
        self.assertEqual(dict(e.r), dict(old.r))                 # точна рівність, не наближена
        self.assertEqual(dict(e.n), dict(old.n))
        self.assertEqual({s: dict(d) for s, d in e.rs.items()}, {s: dict(d) for s, d in old.rs.items()})
        self.assertEqual({s: dict(d) for s, d in e.ns.items()}, {s: dict(d) for s, d in old.ns.items()})
        names = sorted(e.r)[:30] + ["ghost", "ghost2"]
        for a in names[:12]:
            for b in names:
                for s in ("Clay", "Grass", "", "Indoor"):
                    self.assertEqual(e.prob(a, b, s), old.prob(a, b, s))
        self.assertEqual(e.rookie, START_ELO)
        self.assertTrue(all(e.start(s) == START_ELO for s in SURFACES))

    def test_pinned_numbers_before_change(self):
        """Числа, записані на цій базі ДО правки ratings.Elo (10.12.2026)."""
        e, _, _ = walk(synth())
        self.assertEqual(len(e.r), 282)
        self.assertAlmostEqual(sum(e.r.values()), 424301.7950837082, places=6)
        self.assertAlmostEqual(e.r["p0"], 1483.4409862560299, places=9)
        self.assertAlmostEqual(e.rs["Clay"]["p1"], 1341.409715942961, places=9)


class EloRookieOnTests(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(config, "ELO_ROOKIE", True)
        p.start()
        self.addCleanup(p.stop)

    def test_level_learned_at_nth_match(self):
        e = Elo()
        at, rate = config.ELO_ROOKIE_AT, config.ELO_ROOKIE_RATE
        for i in range(at - 1):
            e.update("a", f"x{i}", "Hard")
        self.assertEqual((e.rookie, e.start("Hard")), (START_ELO, START_ELO))    # 9 матчів — рівень ще не рухався
        e.update("a", "y", "Hard")                                                 # 10-й матч «a»
        self.assertAlmostEqual(e.rookie, START_ELO + rate * (e.r["a"] - START_ELO))
        self.assertAlmostEqual(e.start("Hard"), START_ELO + rate * (e.rs["Hard"]["a"] - START_ELO))
        self.assertEqual(e.start("Clay"), START_ELO)                               # пул без матчів не вчиться
        before = e.rookie
        e.update("a", "z", "Hard")                                                 # 11-й — уже ні
        self.assertEqual(e.rookie, before)

    def test_newcomer_starts_from_learned_level(self):
        e, _, _ = walk(synth())
        self.assertNotEqual(e.rookie, START_ELO)                 # рівень навчився
        self.assertEqual(e.r["new"], e.rookie)
        self.assertAlmostEqual(e.rating("new", "Clay"), (1 - SURF_WEIGHT) * e.rookie + SURF_WEIGHT * e.start("Clay"))
        self.assertEqual(e.rating("new", "Indoor"), e.rookie)
        r_a, n_a, rk = e.r["p0"], e.n["p0"], e.rookie
        e.update("new", "p0", "")
        p = 1.0 / (1.0 + 10 ** (-(rk - r_a) / 400.0))
        self.assertAlmostEqual(e.r["new"], rk + Elo._k(0) * (1 - p))
        self.assertAlmostEqual(e.r["p0"], r_a - Elo._k(n_a) * (1 - p))

    def test_level_uses_only_past(self):
        """Рівень на дату матчу i не залежить від результатів матчів від i і далі."""
        ms = synth(n=1500)

        def levels(rows):
            out = []
            walk(rows, hook=lambda m, elo, tot, p: out.append((elo.rookie, tuple(elo.start(s) for s in SURFACES))))
            return out

        base = levels(ms)
        cut = 700
        flipped = [dict(m) for m in ms]
        for m in flipped[cut:]:
            m["w"], m["l"] = m["l"], m["w"]
        changed = levels(flipped)
        self.assertEqual(base[:cut + 1], changed[:cut + 1])
        self.assertNotEqual(base[-1], changed[-1])               # а надалі зміни видно: перевірка не порожня
        self.assertNotEqual(base[cut][0], START_ELO)

    def test_reading_unknown_does_not_change_state(self):
        e, _, _ = walk(synth(n=800))
        before = elo_state(e)
        for s in ("Clay", "Hard", "Grass", "Carpet", "", "Indoor", None):
            e.rating("ghost", s), e.prob("ghost", "p0", s), e.prob("p1", "ghost", s)
            e.surf_rating("ghost", s or "Hard")
        e.r["ghost"], e.start("Nowhere")
        self.assertEqual(elo_state(e), before)
        self.assertNotIn("ghost", e.r)
        self.assertEqual(e.r.get("ghost", -1.0), -1.0)

    def test_dump_load_keeps_levels(self):
        e, _, _ = walk(synth(n=1500))
        e2 = Elo.load(json.loads(json.dumps(e.dump())))
        self.assertEqual(elo_state(e2), elo_state(e))
        self.assertNotEqual(e2.rookie, START_ELO)
        for s in ("Clay", "Indoor", ""):
            self.assertEqual(e2.prob("ghost", "p3", s), e.prob("ghost", "p3", s))
        old = e.dump()
        del old["rookie"], old["rookie_s"]                       # model.json до 10.12.2026
        e3 = Elo.load(old)
        self.assertEqual(e3.rookie, START_ELO)
        self.assertTrue(all(e3.start(s) == START_ELO for s in e3.rs))

    def test_copy_keeps_level(self):
        e, _, _ = walk(synth(n=1500))
        for e2 in (copy.deepcopy(e), Elo.load(e.dump())):
            self.assertEqual(e2.r.copy()["ghost"], e.rookie)
            self.assertEqual(e2.rs["Clay"].copy()["ghost"], e.start("Clay"))

    def test_antisymmetric(self):
        e, _, _ = walk(synth(n=1500))
        rnd = random.Random(7)
        names = sorted(e.r) + ["ghost", "ghost2"]
        for _ in range(500):
            a, b = rnd.sample(names, 2)
            s = rnd.choice(("Clay", "Hard", "Grass", "Carpet", "", "Indoor"))
            self.assertAlmostEqual(e.prob(a, b, s) + e.prob(b, a, s), 1.0, places=12)


def feed(t, totals, tour="W", bo=3, surf="Hard", b=0):
    for x in totals:
        t.update(tour, bo, surf, b, x, "p1", "p2")


class EloRookieModelGuardTests(unittest.TestCase):
    """Модель, зібрана з іншим значенням ELO_ROOKIE, не застосовується мовчки (core_match._elo_check -> NoPrior)."""

    def _built(self, on: bool) -> Elo:
        with mock.patch.object(config, "ELO_ROOKIE", on):
            e = Elo()
            for i in range(30):
                e.update(f"a{i}", f"b{i}", "Hard")
            return Elo.load(json.loads(json.dumps(e.dump())))

    def test_mismatch_raises_match_passes(self):
        from itfbot.core.match import _elo_check
        from itfbot.core.state import NoPrior
        for built in (False, True):
            e = self._built(built)
            self.assertEqual(e.rookie_on, built)
            for flag in (False, True):
                with mock.patch.object(config, "ELO_ROOKIE", flag):
                    if flag == built:
                        _elo_check(e)
                    else:
                        with self.assertRaises(NoPrior):
                            _elo_check(e)

    def test_old_model_without_field_is_off(self):
        from itfbot.core.match import _elo_check
        from itfbot.core.state import NoPrior
        d = Elo().dump()
        for k in ("rookie", "rookie_s", "rookie_on"):
            d.pop(k)
        e = Elo.load(d)
        self.assertFalse(e.rookie_on)
        with mock.patch.object(config, "ELO_ROOKIE", False):
            _elo_check(e)
        with mock.patch.object(config, "ELO_ROOKIE", True), self.assertRaises(NoPrior):
            _elo_check(e)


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

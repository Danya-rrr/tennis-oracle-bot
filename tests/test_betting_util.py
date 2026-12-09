"""betting.py (податок, Келлі) і util.py (log loss, лінійна система, дати, назви)."""
import datetime, math, unittest

from itfbot.betting import devig, eff_odds, implied
from itfbot.config import WIN_TAX, WIN_TAX_FROM
from itfbot.util import _ascii, _days, _fnum, _item_when, _ll, _solve, _surf_norm, _tokset, _truthy, format_warning


class EffOdds(unittest.TestCase):
    def test_flat_tax(self):
        self.assertAlmostEqual(eff_odds(2.0, 0.12), 1.76)
        self.assertAlmostEqual(eff_odds(2.0, 0.0), 2.0)
        self.assertAlmostEqual(eff_odds(2.0, 0.06), 1.88)

    def test_no_stake_means_no_extra_tax(self):
        self.assertAlmostEqual(eff_odds(100.0, 0.12), 88.0)

    def test_extra_10pct_above_payout_limit(self):
        o = 2.0
        eff = o * 0.88
        s_ok = WIN_TAX_FROM / eff                 # виплата рівно на межі: додаткового податку нема
        self.assertAlmostEqual(eff_odds(o, 0.12, s_ok), eff)
        self.assertAlmostEqual(eff_odds(o, 0.12, s_ok + 1), eff * (1 - WIN_TAX))

    def test_monotone_in_odds(self):
        self.assertLess(eff_odds(1.5, 0.12, 10), eff_odds(1.6, 0.12, 10))


class LogLoss(unittest.TestCase):
    def test_values(self):
        self.assertAlmostEqual(_ll(0.5, 1), math.log(2))
        self.assertAlmostEqual(_ll(0.8, 1), -math.log(0.8))
        self.assertAlmostEqual(_ll(0.8, 0), -math.log(0.2))

    def test_clipped_not_infinite(self):
        self.assertTrue(math.isfinite(_ll(0.0, 1)))
        self.assertTrue(math.isfinite(_ll(1.0, 0)))
        self.assertAlmostEqual(_ll(0.0, 1), _ll(1e-4, 1))


class Solve(unittest.TestCase):
    def test_known_system(self):
        x = _solve([[2.0, 1.0], [1.0, 3.0]], [5.0, 10.0])
        self.assertAlmostEqual(x[0], 1.0)
        self.assertAlmostEqual(x[1], 3.0)

    def test_needs_pivoting(self):
        x = _solve([[0.0, 1.0], [1.0, 0.0]], [2.0, 3.0])
        self.assertEqual([round(v, 9) for v in x], [3.0, 2.0])

    def test_singular_returns_none(self):
        self.assertIsNone(_solve([[1.0, 2.0], [2.0, 4.0]], [1.0, 2.0]))

    def test_does_not_mutate_input(self):
        A, y = [[2.0, 1.0], [1.0, 3.0]], [5.0, 10.0]
        _solve(A, y)
        self.assertEqual((A, y), ([[2.0, 1.0], [1.0, 3.0]], [5.0, 10.0]))

    def test_3x3_residual(self):
        A = [[4.0, -2.0, 1.0], [-2.0, 4.0, -2.0], [1.0, -2.0, 4.0]]
        y = [11.0, -16.0, 17.0]
        x = _solve(A, y)
        for row, yy in zip(A, y):
            self.assertAlmostEqual(sum(a * b for a, b in zip(row, x)), yy)


class Helpers(unittest.TestCase):
    def test_truthy(self):
        for v in (True, "true", "True", " 1 ", "yes"):
            self.assertTrue(_truthy(v), v)
        for v in (False, None, "", "no", "0", "false", 0):
            self.assertFalse(_truthy(v), v)

    def test_ascii(self):
        self.assertEqual(_ascii("Świątek Łukasz"), "Swiatek Lukasz")
        self.assertEqual(_ascii("Zoë Hives"), "Zoe Hives")

    def test_days_matches_date(self):
        self.assertEqual(_days(20240229), datetime.date(2024, 2, 29).toordinal())
        self.assertEqual(_days(20250101) - _days(20241231), 1)

    def test_surf_norm(self):
        for raw, exp in (("Clay", "Clay"), ("red clay", "Clay"), ("Hard", "Hard"), ("indoor hard", "Hard"), ("GRASS", "Grass"),
                         ("Carpet", "Carpet"), ("", ""), (None, ""), ("грунт", "Clay"), ("трава", "Grass"), ("sand", "")):
            self.assertEqual(_surf_norm(raw), exp, raw)

    def test_tokset_drops_short_and_punctuation(self):
        self.assertEqual(_tokset("Bosio, V."), {"bosio"})
        self.assertEqual(_tokset("Ana-Maria De Silva"), {"ana", "maria", "silva"})

    def test_fnum(self):
        self.assertEqual(_fnum("2,11"), 2.11)
        self.assertEqual(_fnum(1.9), 1.9)
        for bad in ("", None, "x", "1.0", 1, "0.9"):
            self.assertIsNone(_fnum(bad), bad)

    def test_item_when_start_time_and_date_fallback(self):
        label, day, _ = _item_when({"startTime": "2026-11-14T09:00:00"})
        self.assertIn("14.11", label)
        label2, day2, wd2 = _item_when({"date": "2026-11-15"})
        self.assertEqual(label2, "Нд 15.11")
        self.assertEqual(wd2, 6)
        self.assertIn(day2 - day, (0, 1))

    def test_item_when_bad_values_fall_back_to_today(self):
        _, day, _ = _item_when({"startTime": "garbage", "date": "nonsense"})
        self.assertEqual(day, datetime.date.today().toordinal())


class FormatWarning(unittest.TestCase):
    """util.format_warning: зміна формату живої відповіді сервісу помітна, а не мовчки відкидає записи."""
    NEED = ("homePlayer", "awayPlayer", "score")

    def test_ok_and_empty_are_silent(self):
        ok = [{"homePlayer": "A", "awayPlayer": "B", "score": None}] * 3        # null — не зміна формату: ключ є
        self.assertIsNone(format_warning(ok, self.NEED, "Apify"))
        self.assertIsNone(format_warning([], self.NEED, "Apify"))
        self.assertIsNone(format_warning(None, self.NEED, "Apify"))

    def test_renamed_field_is_reported(self):
        items = [{"home": "A", "awayPlayer": "B", "score": "6-1"}] * 4 + [{"homePlayer": "A", "awayPlayer": "B", "score": ""}]
        w = format_warning(items, self.NEED, "Apify, результаты")
        self.assertIn("Apify, результаты", w)
        self.assertIn("homePlayer", w)
        self.assertNotIn("awayPlayer", w)

    def test_minority_of_odd_records_is_tolerated(self):
        items = [{"homePlayer": "A", "awayPlayer": "B", "score": "6-1"}] * 3 + [{"x": 1}]
        self.assertIsNone(format_warning(items, self.NEED, "Apify"))

    def test_non_objects_and_custom_getter(self):
        self.assertIn("не объекты", format_warning(["a", "b", {}], self.NEED, "Cito"))
        nested = [{"participants": {"homePlayer": "A", "awayPlayer": "B"}, "score": 1}] * 2
        get = lambda x, k: x.get(k) if k in x else x.get("participants", {}).get(k)
        self.assertIsNone(format_warning(nested, self.NEED, "OddsPapi", get=get))
        self.assertIn("homePlayer", format_warning(nested, self.NEED, "OddsPapi"))


class Devig(unittest.TestCase):
    def test_devig_proportional_sums_to_one(self):
        p = devig([1.80, 2.05])
        self.assertAlmostEqual(sum(p), 1.0, 12)
        self.assertAlmostEqual(p[0], (1 / 1.80) / (1 / 1.80 + 1 / 2.05), 12)

    def test_devig_power_sums_to_one_and_longshot_lower(self):
        pr, pw = devig([1.30, 3.60], "proportional"), devig([1.30, 3.60], "power")
        self.assertAlmostEqual(sum(pw), 1.0, 9)
        self.assertLess(pw[1], pr[1])                  # степеневий метод знімає більше маржі з аутсайдера (favourite-longshot)

    def test_zero_margin_pair_unchanged(self):
        for m in ("proportional", "power"):
            p = devig([1.5, 3.0], m)
            self.assertAlmostEqual(p[0], 2 / 3, 9)

    def test_invalid_inputs(self):
        for bad in (1.0, 0.5, float("nan"), None, "2"):
            with self.assertRaises(ValueError):
                implied(bad)
        with self.assertRaises(ValueError):
            devig([1.9])


if __name__ == "__main__":
    unittest.main()

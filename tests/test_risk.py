"""risk.py: ліміти ставок, стопи, заборона збільшення після програшу, свіжість кефа."""
import unittest

from helpers import ROOT  # noqa: F401  (додає корінь у sys.path)
from itfbot import risk

NOW = 1_000_000.0
START = NOW + 3600
B0 = 1000.0


def bet(stake, profit=None, match="m1", day="2026-11-14", ts=0.0, outcome=None):
    return {"stake": stake, "match_key": match, "day": day, "ts": ts, "profit": profit, "outcome": outcome}


def chk(req, bets=(), age=60, start=START, match="m9", day="2026-11-14", bank=B0):
    return risk.check_bet(req, age, start, NOW, bank, list(bets), match, day)


class Freshness(unittest.TestCase):
    def test_unknown_or_stale_odds_age_blocks(self):
        self.assertEqual(chk(10, age=None)[0], 0.0)
        self.assertEqual(chk(10, age=risk.MAX_ODDS_AGE_S + 1)[0], 0.0)
        self.assertGreater(chk(10, age=risk.MAX_ODDS_AGE_S)[0], 0.0)

    def test_unknown_start_or_too_late_blocks(self):
        self.assertEqual(chk(10, start=None)[0], 0.0)
        self.assertEqual(chk(10, start=NOW + risk.MIN_LEAD_S - 1)[0], 0.0)
        self.assertEqual(chk(10, start=NOW - 5)[0], 0.0)


class Caps(unittest.TestCase):
    def test_single_bet_cap(self):
        st, why = chk(500)
        self.assertEqual(st, 20.0)                       # 2 % від 1000
        self.assertTrue(why)

    def test_small_request_untouched(self):
        self.assertEqual(chk(7.9), (7.0, []))             # лише округлення вниз до цілих zł

    def test_match_exposure_cap_counts_all_markets_of_the_match(self):
        st, _ = chk(20, bets=[bet(15, match="m9")], match="m9")
        self.assertEqual(st, 5.0)
        self.assertEqual(chk(20, bets=[bet(20, match="m9")], match="m9")[0], 0.0)
        self.assertEqual(chk(20, bets=[bet(20, match="other")], match="m9")[0], 20.0)

    def test_void_stakes_do_not_count_as_exposure(self):
        self.assertEqual(chk(20, bets=[bet(20, 0.0, match="m9", outcome="V")], match="m9")[0], 20.0)

    def test_day_cap(self):
        bets = [bet(20, match=f"x{i}") for i in range(3)]       # 60 zł = 6 % за день
        self.assertEqual(chk(20, bets=bets)[0], 0.0)
        self.assertEqual(chk(20, bets=bets, day="2026-11-15")[0], 20.0)

    def test_minimum_stake(self):
        self.assertEqual(chk(1.5)[0], 0.0)


class Stops(unittest.TestCase):
    def test_daily_stop_after_losses(self):
        losses = [bet(20, -20.0, match=f"l{i}", ts=i) for i in range(3)]      # -60 = -6 % > 5 %
        st, why = chk(20, bets=losses)
        self.assertEqual(st, 0.0)
        self.assertIn("денний стоп", why[0])
        self.assertGreater(chk(20, bets=losses, day="2026-11-15")[0], 0.0)    # наступного дня знову можна

    def test_drawdown_stop_from_peak(self):
        bets = [bet(20, 100.0, match="w", day="d1", ts=1), bet(20, -20.0, match="a", day="d2", ts=2), bet(20, -20.0, match="b", day="d3", ts=3),
                bet(20, -20.0, match="c", day="d4", ts=4), bet(20, -20.0, match="d", day="d5", ts=5), bet(20, -20.0, match="e", day="d6", ts=6),
                bet(20, -20.0, match="f", day="d7", ts=7), bet(20, -20.0, match="g", day="d8", ts=8), bet(20, -20.0, match="h", day="d9", ts=9),
                bet(20, -20.0, match="i", day="d10", ts=10), bet(20, -20.0, match="j", day="d11", ts=11)]      # пік 1100, зараз 900 -> -20 % стартового
        st, why = chk(20, bets=bets)
        self.assertEqual(st, 0.0)
        self.assertIn("просадк", why[0])

    def test_no_stake_increase_after_a_loss(self):
        bets = [bet(12, -12.0, match="old", day="2026-11-13", ts=1)]
        st, why = chk(20, bets=bets)
        self.assertEqual(st, 12.0)
        self.assertTrue(any("після програшу" in w for w in why))

    def test_after_a_win_no_such_limit(self):
        bets = [bet(12, 12.0, match="old", day="2026-11-13", ts=1)]
        self.assertEqual(chk(20, bets=bets)[0], 20.0)

    def test_profit_does_not_grow_sizing_base(self):
        won = [bet(20, 500.0, match="old", day="2026-11-13", ts=1)]          # банк 1500, але ліміт від стартових 1000
        self.assertEqual(chk(100, bets=won)[0], 20.0)

    def test_loss_shrinks_sizing_base(self):
        lost = [bet(20, -20.0, match="old", day="2026-11-13", ts=1)] + [bet(20, -20.0, match=f"o{i}", day=f"2026-11-0{i}", ts=2 + i) for i in range(1, 6)]
        st, _ = chk(100, bets=lost)                                         # банк 880: 2 % = 17.6
        self.assertEqual(st, 17.0)


class EquityStats(unittest.TestCase):
    def test_peak_and_drawdown(self):
        eq, peak, dd = risk.equity_stats(100, [{"ts": 1, "profit": 50}, {"ts": 2, "profit": -80}, {"ts": 3, "profit": 10}])
        self.assertEqual((eq, peak, dd), (80, 150, 80))

    def test_order_by_time_not_by_input(self):
        a = risk.equity_stats(100, [{"ts": 2, "profit": -50}, {"ts": 1, "profit": 50}])
        self.assertEqual(a, (100, 150, 50))


if __name__ == "__main__":
    unittest.main()

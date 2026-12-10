"""tools/market_drift.py: цена без маржи, отбор «одна линия на матч среди кандидатов», консенсус без польских контор."""
import csv
import os
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))
import market_drift as MD   # noqa: E402


def _obs(match: str, line: float, o_open: float, verdict: str = "КАНДИДАТ", p: float = 0.8, book: str = "superbet.pl"):
    return MD.Obs("2026-01", match, verdict, line, p, p, 1, book, o_open, o_open, None, None, None)


class TestMarketDrift(unittest.TestCase):
    def test_novig(self):
        self.assertAlmostEqual(MD.novig(1.9, 1.9), 0.5)
        self.assertAlmostEqual(MD.novig(1.5, 3.0), (1 / 1.5) / (1 / 1.5 + 1 / 3.0))
        self.assertIsNone(MD.novig(None, 1.9))
        self.assertIsNone(MD.novig(1.0, 1.9))

    def test_picks_one_per_match_candidates_only(self):
        obs = [_obs("m1", 15.5, 2.0), _obs("m1", 16.5, 2.5), _obs("m1", 18.5, 9.0),       # 18.5 ставкой не бывает
               _obs("m2", 15.5, 3.0, verdict="СЛАБКИЙ"), _obs("m3", 14.0, 3.0),           # целая линия
               _obs("m4", 15.5, 1.01), _obs("m5", 15.5, 3.0, book="betclic.pl")]
        picks = MD._picks(obs, "superbet.pl", 0.12, cal=False)
        self.assertEqual([(o.match, o.line) for o, _ in picks], [("m1", 16.5)])
        self.assertEqual(picks[0][1], 0.8)
        cal = MD._picks(obs, "superbet.pl", 0.12, cal=True)
        self.assertTrue(all(o.match == "m1" for o, _ in cal))
        self.assertTrue(all(pp < 0.8 for _, pp in cal))        # поправка KNOTS при 0.8 снижает P

    def test_consensus_skips_polish_and_single_book(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "odds.csv")
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["match_id", "book", "line", "close_under", "close_over"])
                w.writerow(["a", "1xBet", "16.5", "1.8", "2.0"])
                w.writerow(["a", "Betway", "16.5", "1.9", "1.9"])
                w.writerow(["a", "Superbet.pl", "16.5", "1.1", "6.0"])
                w.writerow(["b", "1xBet", "16.5", "1.8", "2.0"])
            cons = MD.consensus(path)
        self.assertEqual(set(cons), {("a", 16.5)})
        self.assertAlmostEqual(cons[("a", 16.5)], (MD.novig(1.8, 2.0) + 0.5) / 2)


if __name__ == "__main__":
    unittest.main()

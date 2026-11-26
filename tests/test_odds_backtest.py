"""tools/odds_backtest.py: бектест правила на справжніх кефах без витоку (зріз моделі до дня матчу), податок контори, розрахунок
за фактичною кількістю геймів, найкраща з контор власника. Синтетична база в ізоляції; мережі немає."""
import contextlib, csv, io, os, shutil, sys, tempfile, unittest

import helpers
from helpers import FAV_A, FAV_B, make_rows, write_db

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))
import odds_backtest as OB   # noqa: E402

COLS = ["start", "match_id", "tournament", "qual", "p1", "p2", "winner", "total_games", "book", "line", "open_under", "close_under",
        "open_over", "close_over"]


class OddsBacktestTests(helpers.TmpCase):
    def setUp(self):
        super().setUp()
        write_db(self.path("data"), make_rows())
        self.csv = self.path("odds_history.csv")

    def write(self, rows):
        with open(self.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, COLS)
            w.writeheader()
            for r in rows:
                w.writerow(dict({"tournament": "W35 Test", "qual": "0", "winner": "1", "open_over": "", "close_over": ""}, **r))

    def row(self, mid, start, total, book, line, op, cl):
        return {"start": start, "match_id": mid, "p1": FAV_B, "p2": FAV_A, "total_games": total, "book": book, "line": line,
                "open_under": op, "close_under": cl}

    def test_bets_settled_with_book_tax_and_best_of_books(self):
        self.write([self.row("m1", "2025-08-01T10:00", 12, "Superbet.pl", "18.5", "3.0", "2.9"),
                    self.row("m1", "2025-08-01T10:00", 12, "Betclic.pl", "18.5", "3.2", "3.1"),
                    self.row("m2", "2025-08-02T10:00", 22, "Superbet.pl", "18.5", "3.0", "2.9"),
                    self.row("m0", "2025-01-01T10:00", 12, "Superbet.pl", "18.5", "3.0", "2.9"),      # до першої відсічки
                    self.row("mx", "2025-08-03T10:00", 12, "STS.pl", "18.5", "9.0", "9.0")])        # не контора власника
        with contextlib.redirect_stdout(io.StringIO()):
            res = OB.run(self.csv, ["2025-06-01"])
        self.assertEqual(res["matches"], 3)                                 # STS відкинуто
        self.assertEqual(res["skipped"]["before_first_cut"], 1)
        sb = res["bets"]["superbet.pl|close|core"]
        self.assertEqual(len(sb), 2, res["stats"])                          # обидва матчі пройшли правило за кефа 2.9
        by = {b["match"]: b for b in sb}
        self.assertAlmostEqual(by["m1"]["profit"], 2.9 * 0.88 - 1.0)        # 12 < 18.5 — виграш після податку
        self.assertEqual(by["m2"]["profit"], -1.0)                          # 22 > 18.5 — програш
        best = {b["match"]: b for b in res["bets"]["best|close|core"]}
        self.assertEqual(best["m1"]["book"], "betclic.pl")                 # 3.1 > 2.9 за однакового податку
        op = {b["match"]: b for b in res["bets"]["superbet.pl|open|core"]}
        self.assertAlmostEqual(op["m1"]["clv"], 3.0 / 2.9 - 1.0)
        s = res["scenarios"]["superbet.pl|close|core"]
        self.assertEqual((s["bets"], s["wins"]), (2, 1))
        self.assertIn("найкраща з трьох", OB.render(res))

    def test_out_inside_project_refused(self):
        with self.assertRaises(SystemExit):
            OB.main(["--odds", self.csv, "--out", self.path("bt")])


if __name__ == "__main__":
    unittest.main()

"""tools/odds_backtest.py: бектест правила на справжніх кефах без витоку (зріз моделі до дня матчу), податок контори, розрахунок
за фактичною кількістю геймів, найкраща з контор власника. Синтетична база в ізоляції; мережі немає."""
import contextlib, csv, io, os, sys, unittest
from unittest import mock

import helpers
from helpers import FAV_A, FAV_B, make_rows, write_db
from test_leakage import spoil_from, weekly_rows

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))
import calib_fit             # noqa: E402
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
        self.assertIn("ніби ставки незалежні", OB.render(res))

    def run_dump(self, rows_by_year, cuts):
        write_db(self.path("data"), rows_by_year)
        dump = []
        with contextlib.redirect_stdout(io.StringIO()):
            res = OB.run(self.csv, cuts, dump=dump)
        return res, dump

    @staticmethod
    def of_cut(res, dump, cut):
        return ([r for r in dump if r["cut"] == cut],
                {k: [b for b in v if b["cut"] == cut] for k, v in res["bets"].items()})

    def test_each_match_sees_only_rows_resolved_before_its_cut(self):
        """Без витоку: результати, невідомі на дату відсічки (буфер і пізніше), не змінюють прогнозів і ставок цієї відсічки."""
        first, second = "2024-04-01", "2024-09-02"                                  # понеділки
        self.write([self.row(mid, start + "T10:00", 12, "Superbet.pl", line, "3.0", "2.9")
                    for mid, start in (("a1", "2024-04-01"), ("a2", "2024-04-20"), ("b1", "2024-09-03"))
                    for line in ("16.5", "18.5")])
        base = weekly_rows()
        res, dump = self.run_dump(base, [first, second])
        early = self.of_cut(res, dump, first)
        self.assertEqual(len(early[0]), 4)
        self.assertTrue(early[1]["superbet.pl|close|core"], res["stats"])
        # 25.03 + 13 днів >= 01.04: буфер першої відсічки (дата раніша за неї); для другої ці рядки вже відомі
        res2, dump2 = self.run_dump(spoil_from(base, "20240325"), [first, second])
        self.assertEqual(self.of_cut(res2, dump2, first), early)
        self.assertNotEqual(self.of_cut(res2, dump2, second)[0], self.of_cut(res, dump, second)[0])
        # а останній тиждень, що вже визначився до відсічки (18.03 + 13 < 01.04), модель бачить
        res3, dump3 = self.run_dump(spoil_from(base, "20240318"), [first, second])
        self.assertNotEqual(self.of_cut(res3, dump3, first)[0], early[0])

    def line_probability(self, line):
        self.write([self.row("p", "2025-08-01T10:00", 12, "Superbet.pl", line, "2.9", "2.9")])
        _res, dump = self.run_dump(make_rows(), ["2025-06-01"])
        return dump[0]["p"], dump[0]["pl"]

    def best_with_zero_tax_betclic(self, first_book, second_book, odds):
        """Лінія 17.5 з безнадійним кефом у first_book і 18.5 з кефом odds у second_book; податок Betclic = 0."""
        self.write([self.row("m", "2025-08-01T10:00", 12, first_book, "17.5", "1.01", "1.01"),
                    self.row("m", "2025-08-01T10:00", 12, second_book, "18.5", odds, odds)])
        calls, real = [], OB.core_match

        def spy(*args, **kw):
            if len(args) > 9:
                calls.append(([o for _k, _L, o in args[9]], args[10]))
            return real(*args, **kw)

        with mock.patch.dict(OB.USER_BOOKS, {"betclic.pl": ("Betclic", 0.0)}), mock.patch.object(OB, "core_match", spy), \
                contextlib.redirect_stdout(io.StringIO()):
            res = OB.run(self.csv, ["2025-06-01"])
        return res, calls

    def test_best_scenario_uses_tax_of_each_lines_book(self):
        p, pl = self.line_probability("18.5")
        k = round(1.01 * max(1.1 / p, 1.0 / pl), 3)                   # проходить правило без податку, але не з податком 12 %
        self.assertLess(p * k * 0.88 - 1.0, 0.10)
        res, calls = self.best_with_zero_tax_betclic("Superbet.pl", "Betclic.pl", str(k))
        bets = res["bets"]["best|close|core"]
        self.assertEqual([(b["line"], b["book"]) for b in bets], [(18.5, "betclic.pl")], res["stats"])
        self.assertAlmostEqual(bets[0]["profit"], k - 1.0)
        for odds, tax in calls:                                       # кожен виклик: лише лінії контор з переданим податком
            self.assertEqual(len(odds), 1)
            self.assertIn((odds[0], tax), ((1.01, 0.12), (k, 0.0)))
        res, _calls = self.best_with_zero_tax_betclic("Betclic.pl", "Superbet.pl", str(k))
        self.assertEqual(res["bets"]["best|close|core"], [], "податок Betclic перенесено на лінію Superbet")

    def test_same_tax_keeps_one_group_with_all_lines(self):
        q = [("U", 17.5, 1.9), ("U", 18.5, 1.5)]
        src = {17.5: ("superbet.pl", 1.9, None, 1.9), 18.5: ("betclic.pl", 1.5, None, 1.5)}
        self.assertEqual(OB.tax_groups(q, src), [(0.12, q)])
        with mock.patch.dict(OB.USER_BOOKS, {"betclic.pl": ("Betclic", 0.06)}):
            self.assertEqual(OB.tax_groups(q, src), [(0.12, q[:1]), (0.06, q[1:])])

    def calib_output(self, days):
        path = self.path("dump.csv")
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["date", "p", "under"])
            for day in days:
                w.writerows([day, 0.3 + 0.05 * (i % 10), i % 2] for i in range(10))
        out = io.StringIO()
        with mock.patch.object(calib_fit.cal, "CAL_ID", "iso-2026-06-30"), contextlib.redirect_stdout(out):
            calib_fit.main([path])
        return out.getvalue()

    def test_calib_fit_marks_current_table_in_sample(self):
        old = [f"2026-06-{d:02d}" for d in range(11, 31)]
        new = [f"2026-07-{d:02d}" for d in range(1, 21)]
        mixed = self.calib_output(old + new)
        self.assertIn("IN-SAMPLE для 200 з 400 пар", mixed)
        self.assertIn("УВАГА: IN-SAMPLE", mixed)
        self.assertIn("чинна (за датами поза підбором таблиці)", mixed)          # тестова половина — лише пізніші дні
        later = self.calib_output(new + [f"2026-08-{d:02d}" for d in range(1, 21)])
        self.assertNotIn("IN-SAMPLE", later)

    def test_out_inside_project_refused(self):
        with self.assertRaises(SystemExit):
            OB.main(["--odds", self.csv, "--out", self.path("bt")])


if __name__ == "__main__":
    unittest.main()

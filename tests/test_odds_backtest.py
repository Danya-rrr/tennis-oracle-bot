"""tools/odds_backtest.py: бектест правила на справжніх кефах без витоку (зріз моделі до дня матчу), податок контори, розрахунок
за фактичною кількістю геймів, найкраща з контор власника. Синтетична база в ізоляції; мережі немає."""
import contextlib, csv, datetime, io, json, os, sys, unittest
from pathlib import Path
from unittest import mock

import helpers
from helpers import FAV_A, FAV_B, make_rows, write_db
from test_leakage import spoil_from, weekly_rows

from itfbot import calibration

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))
import calib_fit             # noqa: E402
import compare_forecasts as compare  # noqa: E402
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
        # 18.5 ставкою не стає (рішення власника 26.11 і 09.12.2026): лінія з поправкою, поріг — calibration.need
        (p1, pl1), (p2, pl2) = self.line_probability("16.5"), self.line_probability("16.5", "2025-08-02T10:00")
        k = round(1.02 * max(calibration.need(p1, pl1, 0.12), calibration.need(p2, pl2, 0.12)), 2)
        cl, op_, bc = str(k), str(round(k + 0.1, 2)), str(round(k + 0.2, 2))
        self.write([self.row("m1", "2025-08-01T10:00", 12, "Superbet.pl", "16.5", op_, cl),
                    self.row("m1", "2025-08-01T10:00", 12, "Betclic.pl", "16.5", bc, bc),
                    self.row("m2", "2025-08-02T10:00", 22, "Superbet.pl", "16.5", op_, cl),
                    self.row("m0", "2025-01-01T10:00", 12, "Superbet.pl", "16.5", op_, cl),      # до першої відсічки
                    self.row("mx", "2025-08-03T10:00", 12, "STS.pl", "16.5", "9.0", "9.0")])   # не контора власника
        with contextlib.redirect_stdout(io.StringIO()):
            res = OB.run(self.csv, ["2025-06-01"])
        self.assertEqual(res["matches"], 3)                                 # STS відкинуто
        self.assertEqual(res["skipped"]["before_first_cut"], 1)
        sb = res["bets"]["superbet.pl|close|core"]
        self.assertEqual(len(sb), 2, res["stats"])                          # обидва матчі пройшли правило за кефа k
        by = {b["match"]: b for b in sb}
        self.assertAlmostEqual(by["m1"]["profit"], k * 0.88 - 1.0)          # 12 < 16.5 — виграш після податку
        self.assertEqual(by["m2"]["profit"], -1.0)                          # 22 > 16.5 — програш
        # «обіцяно» — P рішення, тобто з поправкою calibration, а не сира P моделі
        self.assertAlmostEqual(by["m1"]["p"], calibration.under(p1))
        self.assertAlmostEqual(by["m1"]["pl"], calibration.under(pl1))
        best = {b["match"]: b for b in res["bets"]["best|close|core"]}
        self.assertEqual(best["m1"]["book"], "betclic.pl")                 # k + 0.2 > k за однакового податку
        self.assertAlmostEqual(best["m1"]["profit"], (k + 0.2) * 0.88 - 1.0)
        op = {b["match"]: b for b in res["bets"]["superbet.pl|open|core"]}
        self.assertAlmostEqual(op["m1"]["clv"], (k + 0.1) / k - 1.0)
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

    def line_probability(self, line, start="2025-08-01T10:00"):
        """Сирі P і песимістична P матчу FAV_B – FAV_A на лінії line (дамп; без округлення — як у core_match)."""
        self.write([self.row("p", start, 12, "Superbet.pl", line, "2.9", "2.9")])
        real, got = OB.core_match, []

        def spy(*args, **kw):
            ev = real(*args, **kw)
            got.append((ev["mk"]["pu"][float(line)], min(ev["ml"]["pu"][float(line)], ev["mk"]["pu"][float(line)])))
            return ev

        with mock.patch.object(OB, "core_match", spy):
            _res, dump = self.run_dump(make_rows(), ["2025-06-01"])
        self.assertEqual((dump[0]["p"], dump[0]["pl"]), (round(got[0][0], 5), round(got[0][1], 5)))
        return got[0]

    def best_with_zero_tax_betclic(self, first_book, second_book, odds):
        """Лінія 16.5 з безнадійним кефом у first_book і 17.5 з кефом odds у second_book; податок Betclic = 0."""
        self.write([self.row("m", "2025-08-01T10:00", 12, first_book, "16.5", "1.01", "1.01"),
                    self.row("m", "2025-08-01T10:00", 12, second_book, "17.5", odds, odds)])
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
        p, pl = self.line_probability("17.5")
        k = round(1.01 * calibration.need(p, pl, 0.0), 3)            # проходить правило без податку, але не з податком 12 %
        self.assertLess(k, calibration.need(p, pl, 0.12))
        res, calls = self.best_with_zero_tax_betclic("Superbet.pl", "Betclic.pl", str(k))
        bets = res["bets"]["best|close|core"]
        self.assertEqual([(b["line"], b["book"]) for b in bets], [(17.5, "betclic.pl")], res["stats"])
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

    def test_calib_fit_skips_late_and_unconfirmed_times(self) -> None:
        path = self.path("predictions.csv")
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["match_day", "late", "start", "total_games", "m16.5", "m17.5", "verdict"])
            for late, start in (("", "Пт 02.10 00:00"), ("1", "Пт 02.10 23:59"), ("?", "Пт 02.10 12:00"),
                                ("", "Пт 02.10"), ("", "24:00")):
                w.writerow(["2026-10-02", late, start, 17, 0.3, 0.6, "КАНДИДАТ"])
        counts = calib_fit.Counter()
        self.assertEqual(calib_fit.load(path, counts), [("2026-10-02", 0.3, 0), ("2026-10-02", 0.6, 1)])
        self.assertEqual([counts[key, "matches"] for key in ("early", "late", "unknown")], [1, 1, 3])
        self.assertEqual([counts[key, "lines"] for key in ("early", "late", "unknown")], [2, 2, 6])
        self.assertEqual([counts[key, "candidates"] for key in ("early", "late", "unknown")], [1, 1, 3])

    def test_compare_rejects_leak_duplicate_or_mixed_outcomes(self) -> None:
        path = Path(self.path("dump.csv"))
        history = {"m": {"start": "2026-10-01T10:00", "total": 16}}
        row = dict(match="m", line=16.5, date="2026-10-01", total=16, cut="2026-10-01", p=0.6, under=1)
        for data in ([row, row], [dict(row, cut="2026-10-02")], [dict(row, total=15)], [dict(row, under=0)]):
            with path.open("w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=list(row))
                w.writeheader()
                w.writerows(data)
            with self.assertRaises(ValueError):
                compare.read_dump(path, history, ["2026-10-01"])

    def test_compare_scores_only_shared_lines_by_original_group(self) -> None:
        row = dict(date="2026-10-01", dog_n="5", p="0.5", under="1")
        old = {("m", 15.5): row, ("m", 16.5): row}
        new = {("m", 15.5): dict(row, dog_n="42", p="0.6")}
        with contextlib.redirect_stdout(io.StringIO()) as out:
            compare.paired(old, new, {"m": {"qual": True}})
        self.assertIn("Δ Brier -0.09000000", out.getvalue())
        self.assertIn("до изменений <10", out.getvalue())
        self.assertNotIn("16.5", out.getvalue())

    def test_compare_delivered_versions_only(self) -> None:
        d = dict(status="sent", version="a", fav="X", day="2026-10-01", start=1790856000, late="",
                 picks=[["U16.5", 0.6], ["W", 0.8]], junior_n=3, qual=True, rel_color="B")
        r = dict(fav="X", total_games="15", fav_won="1", pick="U13.5", pick_p="0.2")
        history = [d, d, dict(d, status="failed", version="b"), dict(d, late="1", version="c")]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            compare.delivered([r, dict(r, deliveries=json.dumps(history))])
        for key in ("U16.5", "W"):
            for label in ("цвет B", "квалификация", "с юниорской историей"):
                self.assertIn(f"{key} · {label} 2026-10-01…2026-10-01 n=1", out.getvalue())
        self.assertNotIn("U13.5", out.getvalue())

    def test_compare_excludes_calibration_dates_and_verifies_profit(self) -> None:
        row = dict(match="m", date="2026-10-01", cut="2026-10-01", total=16, line=16.5, book="superbet.pl",
                   odds=2, profit=0.76)
        history = {"m": {"start": "2026-10-01T10:00", "total": 16}}
        bets = {"bets": {"core": [row, dict(row, date="2026-09-30")]}}
        out = io.StringIO()
        with mock.patch.object(calibration, "CAL_ID", "iso-2026-09-30"), contextlib.redirect_stdout(out):
            compare.returns(bets, "core", history)
            self.assertIn("n=1 из 2", out.getvalue())
            self.assertIn("ROI +0.76000000", out.getvalue())
            row["profit"] = 1.0
            with self.assertRaises(ValueError):
                compare.returns(bets, "core", history)

    def test_compare_rejects_bad_price_repeated_bet_and_wrong_cut(self) -> None:
        row = dict(match="m", date="2026-12-01", cut="2026-10-01", total=16, line=16.5, book="superbet.pl",
                   odds=2, profit=0.76)
        history = {"m": {"start": "2026-12-01T10:00", "total": 16,
                         "odds": {"superbet.pl": {16.5: {"close_under": 2}}}}}
        key = "best|close|core"
        with mock.patch.object(calibration, "CAL_ID", "iso-2026-09-30"), contextlib.redirect_stdout(io.StringIO()):
            for bets in ([row, row], [dict(row, odds=3, profit=1.64)], [dict(row, cut="2026-09-30")]):
                report = {"bets": {key: bets}, "cuts": ["2026-10-01"]}
                with self.assertRaises(ValueError):
                    compare.returns(report, key, history)

    def test_calib_fit_marks_current_table_in_sample(self):
        old = [f"2026-06-{d:02d}" for d in range(11, 31)]
        new = [f"2026-07-{d:02d}" for d in range(1, 21)]
        mixed = self.calib_output(old + new)
        self.assertIn("IN-SAMPLE для 200 з 400 пар", mixed)
        self.assertIn("УВАГА: IN-SAMPLE", mixed)
        self.assertIn("чинна (за датами поза підбором таблиці)", mixed)          # тестова половина — лише пізніші дні
        later = self.calib_output(new + [f"2026-08-{d:02d}" for d in range(1, 21)])
        self.assertNotIn("IN-SAMPLE", later)

    def write_surfaces(self, rows):
        """rows = [(назва турніру, РРРРММДД, покриття)] -> імпорт `_fs_` поверх синтетичної бази."""
        with open(self.path("data", "wta_matches_fs_20250801.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["tourney_name", "tourney_date", "surface", "winner_name", "loser_name", "score"])
            w.writerows([name, date, surf, "Some Winner", "Some Loser", "6-0 6-0"] for name, date, surf in rows)

    def spied_run(self, tournament):
        """Прогін одного матчу 01.08.2025 -> (аргументи surf і meta кожного виклику core_match, рівень у core_x, дамп, res)."""
        self.write([dict(self.row("m", "2025-08-01T10:00", 12, "Superbet.pl", "18.5", "2.9", "2.9"), tournament=tournament)])
        seen, real, dump = [], OB.core_match, []

        def spy(*args, **kw):
            ev = real(*args, **kw)
            seen.append((args[3], kw.get("meta"), ev["surf"], ev["meta"]))
            return ev

        with mock.patch.object(OB, "core_match", spy), contextlib.redirect_stdout(io.StringIO()):
            res = OB.run(self.csv, ["2025-06-01"], dump=dump)
        return seen, dump, res

    def test_level_and_surface_reach_core_match(self):
        self.write_surfaces([("W75 Trnava", "20250730", "clay")])
        seen, dump, res = self.spied_run("W75 Trnava")
        self.assertEqual(len(seen), 1 + 8)                          # дамп і сценарії з кефами Superbet та «найкраща», обидва правила
        for surf, meta, ev_surf, ev_meta in seen:
            self.assertEqual((surf, meta), ("Clay", {"t": "W75 Trnava"}))
            self.assertEqual((ev_surf, ev_meta), (surf, meta))
        self.assertEqual((dump[0]["surf"], dump[0]["tournament"]), ("Clay", "W75 Trnava"))
        self.assertEqual((res["stats"]["surface_empty"], res["stats"]["level_unknown"]), (0, 0))

    def test_level_changes_probability_like_daily_run(self):
        """P дампа дорівнює P core_match з meta['t'] (як core_cmds._evaluate), і рівень справді на неї впливає."""
        levels = []
        real = OB.core_match

        def spy(*args, **kw):
            ev = real(*args, **kw)
            plain = real(*args[:9])
            levels.append((ev["mk"]["pu"][18.5], plain["mk"]["pu"][18.5]))
            return ev

        self.write([dict(self.row("m", "2025-08-01T10:00", 12, "Superbet.pl", "18.5", "2.9", "2.9"), tournament="W15 Nowhere")])
        dump = []
        with mock.patch.object(OB, "core_match", spy), contextlib.redirect_stdout(io.StringIO()):
            OB.run(self.csv, ["2025-06-01"], dump=dump)
        with_level, without = levels[0]
        self.assertEqual(dump[0]["p"], round(with_level, 5))
        self.assertNotEqual(with_level, without)

    def test_unrecovered_surface_is_empty_and_counted(self):
        self.write_surfaces([("W75 Trnava", "20240730", "Clay"), ("W75 Trnava", "20250901", "Clay")])  # інший рік і майбутній турнір
        seen, dump, res = self.spied_run("W75 Trnava")
        self.assertEqual({(s, m["t"]) for s, m, _s, _m in seen}, {("", "W75 Trnava")})
        self.assertEqual(dump[0]["surf"], "")
        self.assertEqual(res["stats"]["surface_empty"], 1)
        self.assertIn("покриття не відновлено — 1 з 1 (100.0%)", OB.render(res))

    def surface_on(self, rows, tournament, date):
        self.write_surfaces(rows)
        return OB.surface_of(OB.surface_index(), tournament, datetime.date.fromisoformat(date).toordinal())

    def test_surface_window_excludes_other_year_and_later_tournaments(self):
        # синтетична база має лише W15 Town0..2, тож Trnava є тільки в доданих рядках
        for date in ("20240730", "20260730", "20250811", "20250804", "20250718"):
            self.assertEqual(self.surface_on([("W75 Trnava", date, "Clay")], "W75 Trnava", "2025-08-01"), "", date)
        for date in ("20250719", "20250728", "20250801", "20250803"):
            self.assertEqual(self.surface_on([("W75 Trnava", date, "Clay")], "W75 Trnava", "2025-08-01"), "Clay", date)

    def test_surface_prefers_past_rows_and_full_name(self):
        past_and_next = [("W75 Trnava", "20250728", "Hard"), ("W75 Trnava", "20250803", "Clay")]
        self.assertEqual(self.surface_on(past_and_next, "W75 Trnava", "2025-08-01"), "Hard")
        two = [("W15 Monastir 5", "20250728", "Hard"), ("W15 Monastir 6", "20250730", "Clay")]
        self.assertEqual(self.surface_on(two, "W15 Monastir 5", "2025-08-01"), "Hard")
        self.assertEqual(self.surface_on(two, "W15 Monastir 6", "2025-08-01"), "Clay")
        clash = [("W75 Trnava", "20250728", "Hard"), ("W75 Trnava", "20250728", "Clay")]
        self.assertEqual(self.surface_on(clash, "W75 Trnava", "2025-08-01"), "")

    def test_surface_matches_name_variants(self):
        self.assertEqual(self.surface_on([("W35+H Vigo", "20250728", "Hard")], "W35 Vigo", "2025-08-01"), "Hard")
        self.assertEqual(self.surface_on([("Antalya 2", "20250728", "Clay")],
                                         "Antalya 2 (Turkey) - Qualification", "2025-08-01"), "Clay")
        self.assertEqual(self.surface_on([("W50 Trnava 3", "20250728", "Clay")], "Trnava", "2025-08-01"), "Clay")
        self.assertEqual(self.surface_on([("W50 Trnava 3", "20250728", "Clay")], "W50 Trnava", "2025-08-01"), "Clay")
        self.assertEqual(self.surface_on([("W50 Trnava", "20250728", "Clay")], "W15 Trnava", "2025-08-01"), "")   # інший турнір
        self.assertEqual(self.surface_on([("W50 Trnava", "20250728", "")], "W50 Trnava", "2025-08-01"), "")
        self.assertEqual(self.surface_on([("W50 Trnava", "20250728", "Clay")], "", "2025-08-01"), "")

    def test_level_of_reads_tournament_name(self):
        self.assertEqual([OB.level_of(t) for t in ("W75 Trnava", "W35+H Vigo", "Newport", "", None)], [75, 35, None, None, None])

    def test_out_inside_project_refused(self):
        with self.assertRaises(SystemExit):
            OB.main(["--odds", self.csv, "--out", self.path("bt")])


if __name__ == "__main__":
    unittest.main()

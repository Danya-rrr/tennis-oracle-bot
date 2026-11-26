"""Бектести: відсутність підглядання в майбутнє (walk-forward) і якість моделі на синтетичній базі з відомою генеративною моделлю."""
import contextlib, io, re, unittest

from helpers import ModelCase, TmpCase, make_rows, run_cli, write_db
from itfbot.backtests import _roi_line, _start_index, eval_totals
from itfbot.data import load_matches
from itfbot.ratings import walk


def m(i, w, l, total=16, date=None):
    return {"w": w, "l": l, "surface": "Hard", "tour": "W", "bo": 3, "total": total, "ret": False, "date": date or 20240101 + i}


class NoLookahead(unittest.TestCase):
    def record(self, matches):
        rec = []
        walk(matches, hook=lambda mm, elo, tot, p: rec.append((round(elo.prob(mm["w"], mm["l"], "Hard"), 12), round(p, 12),
                                                                tot.p_under_base("W", 3, 15.5), tot.shift(mm["w"], mm["l"]))))
        return rec

    def test_changing_last_matches_never_changes_earlier_predictions(self):
        import random
        rnd = random.Random(1)
        names = [f"p{i}" for i in range(8)]
        base = []
        for i in range(120):
            a, b = rnd.sample(names, 2)
            base.append(m(i, a, b, total=rnd.randint(12, 26)))
        changed = [dict(x) for x in base]
        for j in range(100, 120):                       # переписуємо результати останніх 20 матчів
            changed[j]["w"], changed[j]["l"] = changed[j]["l"], changed[j]["w"]
            changed[j]["total"] = 30
        r1, r2 = self.record(base), self.record(changed)
        self.assertEqual(r1[:100], r2[:100])
        self.assertNotEqual(r1[100:], r2[100:])

    def test_prediction_for_match_ignores_its_own_outcome(self):
        a = [m(0, "x", "y"), m(1, "x", "y", total=14)]
        b = [m(0, "x", "y"), m(1, "y", "x", total=40)]                 # інший результат другого матчу
        self.assertEqual(self.record(a)[1][1:], self.record(b)[1][1:])


class StartIndex(unittest.TestCase):
    def test_by_date_and_fraction(self):
        ms = [{"date": d} for d in (20230101, 20230201, 20240101, 20240601)]
        self.assertEqual(_start_index(ms, 20240101, 0.2), 2)
        self.assertEqual(_start_index(ms, 20230102, 0.2), 1)
        self.assertEqual(_start_index(ms, None, 0.25), 3)
        self.assertEqual(_start_index(ms, 0, 0.5), 2)
        with self.assertRaises(SystemExit):
            _start_index(ms, 20250101, 0.2)


class RoiLine(unittest.TestCase):
    def test_numbers(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            _roi_line("all", [(0.1, 1.0, "W", "Under", 2024, 0), (0.1, -1.0, "W", "Under", 2024, 0), (0.1, 1.0, "W", "Under", 2024, 0),
                              (0.1, -1.0, "W", "Under", 2024, 0)])
            _roi_line("none", [])
        out = buf.getvalue()
        self.assertIn("ставок      4", out)
        self.assertIn("влучань 50.0%", out)
        self.assertIn("ROI +0.0%", out)
        self.assertIn("ставок 0", out)


class BacktestCommands(ModelCase):
    def test_elo_backtest_beats_coin_flip_and_is_calibrated(self):
        code, out, err = run_cli("backtest", "--test-fraction", "0.3")
        self.assertEqual(code, 0, err)
        ll = float(re.search(r"log loss (\d\.\d+) \(50/50", out).group(1))
        br = float(re.search(r"Brier (\d\.\d+)", out).group(1))
        self.assertLess(ll, 0.6931)
        self.assertLess(br, 0.25)
        for pred, real, n in re.findall(r": (\d+\.\d)% -> (\d+\.\d)%  \(n=(\d+)\)", out):
            if int(n) >= 150:
                self.assertAlmostEqual(float(pred), float(real), delta=12.0, msg=out)

    def test_totals_backtest_model_not_worse_than_base(self):
        code, out, err = run_cli("backtest-totals", "--test-fraction", "0.3")
        self.assertEqual(code, 0, err)
        mdl = float(re.search(r"log loss моделі:\s+(\d\.\d+)", out).group(1))
        base = float(re.search(r"log loss бази.*?:\s+(\d\.\d+)", out).group(1))
        self.assertLessEqual(mdl, base + 0.01)
        self.assertLess(mdl, 0.80)

    def test_simulate_and_tune_run(self):
        code, out, err = run_cli("simulate", "--eval-from", "20250101", "--offsets", "0")
        self.assertEqual(code, 0, err)
        self.assertIn("ставок", out)
        code, out, err = run_cli("tune", "--eval-from", "20250101", "--ks", "32,64", "--scales", "0.75")
        self.assertEqual(code, 0, err)

    def test_simulation_eval_start_after_all_data_exits(self):
        self.assertNotEqual(run_cli("simulate", "--eval-from", "20991231")[0], 0)

    def test_eval_totals_walk_forward_counts(self):
        ms = load_matches()
        start = _start_index(ms, 20250101, 0.2)
        S, bets, cal = eval_totals(ms, start, offsets=(0,))
        self.assertGreater(S["n"], 100)
        self.assertLessEqual(S["matches"], len(ms) - start)
        self.assertTrue(all(0 <= c[0] and 0 <= c[2] <= c[0] for c in cal.values()))
        self.assertLess(S["ll"] / S["n"], S["llb"] / S["n"] + 0.02)
        for e, profit, tour, side, year, off in bets:
            self.assertGreater(e, 0.03)
            self.assertIn(side, ("Under", "Over"))
            self.assertGreaterEqual(year, 2025)
            self.assertTrue(profit == -1.0 or profit > -1.0)

    def test_backtest_core_split_counts_match_data(self):
        code, out, err = run_cli("backtest-core", "--tune-from", "20240101", "--eval-from", "20250101")
        self.assertEqual(code, 0, err)
        ms = [x for x in load_matches() if x["tour"] == "W"]
        m1 = re.search(r"Рядків: (\d+)", out)
        m2 = re.search(r"навчання: до 20240101 \((\d+) матчів\)", out)
        self.assertIsNotNone(m2, out)
        train = sum(1 for x in ms if x["date"] < 20240101 and x["total"] is not None and not x["ret"])
        self.assertAlmostEqual(int(m2.group(1)), train, delta=max(50, 0.05 * train))
        self.assertIn("незалежний тест: від 20250101", out)
        self.assertIn("Тест вона не бачила", out)



class SmallData(TmpCase):
    def test_too_few_matches(self):
        write_db(self.path("data"), make_rows(years=(2024,), n_players=33, tournaments=1, per_t=2))
        code, _, err = run_cli("backtest")
        self.assertNotEqual(code, 0)
        self.assertIn("Замало", err)
        code, _, err = run_cli("backtest-totals")
        self.assertNotEqual(code, 0)

    def test_no_data_at_all(self):
        for cmd in (["build"], ["backtest"], ["backtest-totals"], ["simulate"]):
            self.assertNotEqual(run_cli(*cmd)[0], 0, cmd)


if __name__ == "__main__":
    unittest.main()

"""backtest-tails: защита от утечки (snapshot_at < start), независимость прошлых прогнозов от будущих исходов,
ориентация на фаворитку и риск снятия."""
import argparse
import contextlib
import csv
import io
import os
import random
import tempfile
import unittest

from itfbot import tails


def _ev(start: int, w: str, l: str, sack: bool = False, ret: bool = False, wo: bool = False) -> tails.Event:
    return tails.Event(start, start + (tails.SACK_LAG if sack else 0), w, l, "Hard", ret, wo, False, True, "w")


def _season(seed: int, n: int = 600) -> list[tails.Event]:
    rnd = random.Random(seed)
    names = [f"p{i}" for i in range(30)]
    out = []
    for _ in range(n):
        a, b = rnd.sample(names, 2)
        out.append(_ev(rnd.randint(0, 200), a, b, sack=rnd.random() < 0.5, ret=rnd.random() < 0.05,
                       wo=rnd.random() < 0.02))
    out.sort(key=lambda e: e.start)
    return out


class TestLeakageGuard(unittest.TestCase):
    def test_dates_and_stage_of_manual_imports(self) -> None:
        m = dict(tour="W", w="A", l="B", surface="Hard", ret=False, itf=True, date=20260928,
                 src="wta_matches_fs_manual_20261213.csv", fs=True)
        day = tails._ord(20260928)
        for rd in ("Q", "Q1", "Q2", "Q3", "Q4", "QF", "SF", "F"):
            qual = rd in {"Q", "Q1", "Q2", "Q3", "Q4"}
            for precision in (None, "week", "day"):
                e, = tails.events([dict(m, rd=rd, date_precision=precision)], [])
                self.assertEqual(e.qual, qual)
                self.assertEqual(e.start, day - (2 if qual and precision != "day" else 0))
                self.assertEqual(e.known_by, day + (0 if precision == "day" else 13))
        exact, = tails.events([dict(m, rd="QF", src="wta_matches_fs_20260928.csv")], [])
        self.assertEqual((exact.start, exact.known_by, exact.qual), (day, day, False))

    def test_fit_does_not_use_outcome_at_or_after_eval(self) -> None:
        from unittest.mock import patch
        a = argparse.Namespace(fit_from=20260901, eval_from=20261001, keep_seen=True)
        m = dict(tour="W", w="A", l="B", surface="Hard", ret=False, itf=True, rd="QF", fs=False)
        ms = [dict(m, date=d) for d in (20260924, 20260925, 20260928, 20261001)]
        with patch("itfbot.data.load_training", return_value=ms), patch.object(tails, "section_calibration") as fit, \
                patch.object(tails, "section_experience"), patch.object(tails, "section_lcb"), \
                patch.object(tails, "section_ret"), contextlib.redirect_stdout(io.StringIO()):
            tails.backtest_tails_cmd(a)
        train, test, _ = fit.call_args.args
        self.assertEqual([x.start for x in train], [tails._ord(20260924)])
        self.assertEqual([x.start for x in test], [tails._ord(20261001)])


    def test_check_snapshot(self):
        tails.check_snapshot(9, 10)
        with self.assertRaises(tails.LeakageError):
            tails.check_snapshot(10, 10)
        with self.assertRaises(tails.LeakageError):
            tails.check_snapshot(11, 10)

    def test_state_refuses_row_after_future_result(self):
        st = tails.State()
        st.push(_ev(10, "a", "b"))
        st.apply_known(11)
        with self.assertRaises(tails.LeakageError):
            st.row(_ev(10, "a", "c"))

    def test_walk_snapshot_always_before_start(self):
        evs = _season(1)
        seen = []
        orig = tails.check_snapshot

        def spy(snapshot_at: int, start: int) -> None:
            seen.append((snapshot_at, start))
            orig(snapshot_at, start)
        tails.check_snapshot = spy
        try:
            rows = tails.walk(evs, lambda e: True)
        finally:
            tails.check_snapshot = orig
        self.assertEqual(len(rows), len(evs))
        self.assertEqual(len(seen), len(evs))
        self.assertTrue(all(s < st for s, st in seen))

    def test_future_results_do_not_change_past_rows(self):
        """Поменять исходы матчей с дня D: прогнозы матчей, начавшихся раньше D, не меняются."""
        evs = _season(2)
        cut = 120
        flipped = [tails.Event(e.start, e.known_by, e.l, e.w, e.surface, e.ret, e.wo, e.qual, e.itf, e.week)
                   if e.start >= cut else e for e in evs]
        a = tails.walk(evs, lambda e: True)
        b = tails.walk(flipped, lambda e: True)
        past = [(x, y) for x, y in zip(a, b) if x.start < cut]    # строка дня cut сама перевёрнута
        self.assertTrue(past)
        for x, y in past:
            self.assertEqual((x.pe, x.pg, x.gap, x.sd, x.n_w, x.n_l, x.bad_w, x.bad_l), (y.pe, y.pg, y.gap, y.sd, y.n_w,
                                                                                         y.n_l, y.bad_w, y.bad_l))

    def test_sackmann_week_not_used_within_lag(self):
        st_rows = tails.walk([_ev(0, "a", "b", sack=True), _ev(3, "a", "c"), _ev(7, "a", "d")], lambda e: True)
        self.assertEqual(st_rows[1].n_w, 0)          # день 3: результат дня 0 (Sackmann) ещё неизвестен
        self.assertEqual(st_rows[2].n_w, 2)          # день 7: известны оба


class TestOrientAndRisk(unittest.TestCase):
    def _row(self, pe: float, pg: float) -> tails.Row:
        return tails.Row(0, "w", False, False, False, pe, pg, -0.5, 0.4, 30, 3, 1.0, 5.0, 0, 1, 30, 3)

    def test_orient_loser_favourite(self):
        f = tails.orient(self._row(0.3, 0.6), "elo")
        self.assertEqual((round(f.p, 9), f.y, f.n_fav, f.n_dog), (0.7, 0, 3, 30))
        self.assertAlmostEqual(f.gap, 0.5)
        self.assertAlmostEqual(f.lcb, 0.5 - 0.4)
        g = tails.orient(self._row(0.3, 0.6), "glicko")
        self.assertEqual((g.y, g.n_fav), (1, 30))
        self.assertIsNone(tails.orient(self._row(0.5, 0.5), "elo"))

    def test_ret_risk(self):
        for base in (0.0, 0.03, 0.2):
            self.assertAlmostEqual(tails.ret_risk(0, 0, 0, 0, base), base)
        r0 = tails.ret_risk(0, 50, 0, 50, 0.05)
        r1 = tails.ret_risk(5, 50, 0, 50, 0.05)
        self.assertLess(r0, 0.05)
        self.assertGreater(r1, r0)
        self.assertAlmostEqual(tails.ret_risk(5, 50, 1, 20, 0.05), tails.ret_risk(1, 20, 5, 50, 0.05))

    def test_section_ret_small_eval(self):
        rows = [tails.Row(i, "w", False, i == 1, False, 0.6, 0.6, 0.1, 0.3, 5, 5, 1.0, 1.0, 0, 0, 5, 5) for i in range(4)]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            tails.section_ret(rows, rows[:3])          # меньше 10 строк проверки: пустые децили пропускаются
        self.assertIn("дециль", out.getvalue())

    def test_sections_survive_tiny_data(self):
        a = argparse.Namespace(tail_p=0.7, tail_n=10, z=1.0)
        rows = [tails.Row(i, "w", False, False, False, 0.9, 0.9, 1.0, 0.3, 30, 2, 3.0, 0.1, 0, 0, 30, 2) for i in range(3)]
        with contextlib.redirect_stdout(io.StringIO()):
            tails.section_calibration(rows, rows, a)
            tails.section_experience(rows, rows, a)
            tails.section_lcb(rows, a)

    def test_paired_top_diff(self):
        fs = [tails.Fav(0.8, i % 2, 30, 3, 1.0, 0.1, 0.5, 1.0, str(i // 5)) for i in range(40)]
        out = tails._paired_top_diff(fs, {0, 2, 4}, {0, 2, 3})       # 0 из 3 выиграли против 1 из 3 -> −33.3
        self.assertIn("-33.3", out)
        self.assertIn("общих пар 2 из 3", out)

    def test_seen_pairs(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "j.csv")
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["match_day", "p1", "p2"])
                w.writerow(["2026-12-01", "A", "B"])
                w.writerow(["bad", "C", "D"])
            seen = tails.seen_pairs([path])
        day = tails._ord(20261201)
        self.assertIn((day + 3, frozenset(("B", "A"))), seen)
        self.assertNotIn((day + 4, frozenset(("A", "B"))), seen)
        self.assertEqual(len(seen), 7)
        sack = _ev(day - 9, "B", "A", sack=True)           # строка Sackmann, матч в конце той же недели
        self.assertTrue(tails.was_seen(sack, seen))
        self.assertFalse(tails.was_seen(_ev(day - 9, "B", "A"), seen))
        self.assertFalse(tails.was_seen(_ev(day, "A", "C"), seen))


if __name__ == "__main__":
    unittest.main()

"""«Реалістичні кефи» (itfbot/market_ref.py, tools/market_ref_fit.py): кошики, «немає даних», поріг вище p90, пріоритет
справжнього кефа, шар виводу й інструмент підбору на синтетичному дампі. Таблиця ринку в тестах
підмінена; мережі немає."""
import contextlib, csv, io, os, random, sys, unittest
from unittest import mock

import helpers
from helpers import run_cli
from test_core_cmds import CoreBase
from test_predictions import fake_ev, tg_ev, TODAY
from helpers import FAV_A, FAV_B
from itfbot import calibration as cal, market_ref as ref, multis as M
from itfbot.integrations import telegram as T

TAX = 0.12
sys.path.insert(0, os.path.join(helpers.ROOT, "tools"))
import market_ref_fit  # noqa: E402


def flat(p50, p90, n=100, lines=(13.5, 14.5, 15.5, 16.5, 17.5, 18.5)):
    """Однакова комірка в усіх кошиках зазначених ліній."""
    return {L: {b: (p50, p90, n) for b in range(ref.BINS)} for L in lines}


def table(cells):
    return mock.patch.object(ref, "CELLS", cells)


def market_filter(on: bool = True):
    """Фільтр за лініями контор у Telegram (з 08.12.2026 вимкнений за замовчуванням)."""
    return mock.patch.object(T, "MARKET_FILTER", on)


def tight_ev():
    """fake_ev з песимістичною P близько до основної: поріг 16.5 потрапляє в діапазон ★."""
    ev = fake_ev(TODAY, 0.75)
    ev["lines"] = [(L, p, p - 0.03, n) for L, p, _pl, n in ev["lines"]]
    return ev


class Lookup(unittest.TestCase):
    def test_bin_borders(self):
        got = [ref.bin_of(p) for p in (0.0, 0.0999, 0.1, 0.29999, 0.3, 0.6999, 0.7, 0.9, 0.9999, 1.0)]
        self.assertEqual(got, [0, 0, 1, 2, 3, 6, 7, 9, 9, 9])
        self.assertEqual([ref.bin_of(k / 10) for k in range(10)], list(range(10)))

    def test_no_data_is_none_not_false(self):
        with table({16.5: {5: (1.8, 2.4, 40)}}):
            self.assertEqual(ref.lookup(16.5, 0.55), (1.8, 2.4, 40))
            for line, p in ((16.5, 0.45), (16.5, 0.65), (13.5, 0.55)):
                self.assertIsNone(ref.lookup(line, p))
                self.assertIsNone(ref.reachable(line, p, 99.0))
            self.assertTrue(ref.reachable(16.5, 0.55, 2.4))                   # рівно p90 — ще буває
            self.assertFalse(ref.reachable(16.5, 0.55, 2.41))

    def test_small_samples_are_smoothed_upwards_only(self):
        with table({15.5: {3: (2.3, 2.81, 66), 4: (2.27, 2.80, 69), 5: (1.83, 2.83, 30)}}):
            self.assertEqual(ref.lookup(15.5, 0.35), (2.3, 2.83, 66))         # n — своєї комірки
            self.assertEqual(ref.lookup(15.5, 0.45), (2.27, 2.83, 69))
            self.assertEqual(ref.lookup(15.5, 0.55), (1.83, 2.83, 30))

    def test_shipped_constants_are_consistent_and_monotone(self):
        self.assertTrue(ref.REF_ID.startswith("mkt-"))
        self.assertLessEqual(set(ref.CELLS), set(ref.LINE_SHARE))
        for line, cells in ref.CELLS.items():
            for b, (p50, p90, n) in cells.items():
                self.assertTrue(0 <= b < ref.BINS and n >= ref.MIN_N and 1.0 < p50 <= p90, (line, b))
            got = [ref.lookup(line, (b + 0.5) / ref.BINS) for b in sorted(cells)]
            for col in (0, 1):
                self.assertEqual([g[col] for g in got], sorted((g[col] for g in got), reverse=True), line)
        rnd = random.Random(3)
        for _ in range(500):                                   # P росте — «досяжність» не з'являється з нічого
            line, k = rnd.choice(list(ref.CELLS)), rnd.uniform(1.2, 8.0)
            a, b = sorted((rnd.random(), rnd.random()))
            if ref.reachable(line, b, k) and ref.lookup(line, a):
                self.assertTrue(ref.reachable(line, a, k), (line, a, b, k))


class Advice(unittest.TestCase):
    def test_threshold_above_p90_is_not_advised(self):
        ev = fake_ev(TODAY, 0.75)
        with table(flat(1.01, 1.02)):
            self.assertEqual(cal.entries(ev, TAX), [])
            self.assertIsNone(cal.live_line(ev, TAX))
            txt = cal.table_text(ev, TAX)
            self.assertTrue(txt)
            for ln in txt:
                under, over = ln.split(" · ")
                if not under.endswith("—"):
                    self.assertIn("такого кэфа почти не бывает: обычно 1.01, до 1.02", under)
                    self.assertNotIn("★", under)
                self.assertNotIn("обычно", over)                              # «больше» не чіпаємо
            self.assertNotIn("ЛАЙВ", "\n".join(cal.brief(ev, TAX)))

    def test_only_unreachable_line_is_dropped(self):
        ev = fake_ev(TODAY, 0.75)
        with table({}):
            free = cal.entries(ev, TAX)
        with table(flat(1.01, 1.02, lines=(16.5,))):
            self.assertEqual(cal.entries(ev, TAX), [(L, k) for L, k in free if L != 16.5])
            self.assertNotEqual(cal.live_line(ev, TAX), 16.5)

    def test_no_data_keeps_line_and_says_so(self):
        ev = tight_ev()
        with table({}):
            self.assertIn(16.5, [L for L, _k in cal.entries(ev, TAX)])
            row = next(ln for ln in cal.table_text(ev, TAX) if ln.startswith("16.5"))
            self.assertRegex(row, r"^16\.5: меньше \d+% от \d\.\d\d★ "
                                  r"\(нет данных о рынке; линия в 41% матчей\) · больше")

    def test_reachable_threshold_shows_market_and_keeps_star(self):
        with table(flat(2.0, 9.0)):
            row = next(ln for ln in cal.table_text(tight_ev(), TAX) if ln.startswith("16.5"))
        self.assertRegex(row, r"меньше \d+% от \d\.\d\d★ \(обычно 2\.00, до 9\.00\) · больше")

    def test_real_odds_beat_the_table(self):
        ev = fake_ev(TODAY, 0.75)
        k = cal.need(0.75, 0.5, TAX)
        with table(flat(1.01, 1.02)):
            for odds, ok in ((k - 0.01, False), (k, True), (k + 0.5, True)):
                ev["bets"] = [{"kind": "U", "key": 16.5, "odds": odds}]
                self.assertEqual([L for L, _k in cal.entries(ev, TAX)], [16.5] if ok else [], odds)
            self.assertEqual(cal.live_line(ev, TAX), 16.5)
            row = next(ln for ln in cal.table_text(ev, TAX) if ln.startswith("16.5"))
            self.assertIn(f"(обычно 1.01, до 1.02; сейчас есть @{k + 0.5:.2f})", row)
            self.assertNotIn("почти не бывает", row)
            for bet in ({"kind": "O", "key": 16.5, "odds": 50.0}, {"kind": "H", "key": 16.5, "odds": 50.0}):
                ev["bets"] = [bet]                                            # інший ринок — не доказ
                self.assertEqual(cal.entries(ev, TAX), [])

    def test_quote_of_book_with_other_tax_is_compared_after_tax(self):
        ev = fake_ev(TODAY, 0.75)
        k = cal.need(0.75, 0.5, TAX)
        free = k * (1 - TAX)                                                  # мінімум у конторі без податку
        self.assertIsNone(cal.real_price(dict(ev, real=[(16.5, free - 0.01, 0.0)]), 16.5, k, TAX))
        self.assertAlmostEqual(cal.real_price(dict(ev, real=[(16.5, free + 0.01, 0.0)]), 16.5, k, TAX), free + 0.01)
        self.assertIsNone(cal.real_price(dict(ev, real=[(15.5, 50.0, 0.0)]), 16.5, k, TAX))

    @market_filter()
    def test_multis_take_no_unreachable_leg(self):
        e = tg_ev("12:00", 0.80)
        with table({}):
            leg = M.leg(e, TAX)
        self.assertIsNotNone(leg)
        with table(flat(1.01, 1.02)):
            self.assertIsNone(M.leg(e, TAX))
            self.assertEqual(T._mark(e, TAX), "⚪")
            e["bets"] = [{"kind": "U", "key": leg["line"], "odds": leg["need"] + 0.01}]
            self.assertEqual(M.leg(e, TAX)["line"], leg["line"])
            self.assertEqual(T._mark(e, TAX), "🟢")


class TelegramTotals(unittest.TestCase):
    def totals(self, e):
        tot = T._match_msg(e, TAX).split("📊 ТОТАЛ ГЕЙМОВ")[1].split("\n\n")[0]
        self.assertNotIn("%", tot)                                            # T-029: у тоталі без відсотків
        return tot

    @market_filter()
    def test_unreachable_under_is_hidden_over_stays(self):
        e = tg_ev("12:00", 0.55)
        with table({}):
            free = self.totals(e)
        with table(flat(1.01, 1.02)):
            tot = self.totals(e)
        self.assertIn("меньше → ", free)
        self.assertNotIn("меньше", tot)
        over = [s for ln in free.splitlines() for s in ln.split(": ", 1)[-1].split(" | ") if s.startswith("больше")]
        self.assertEqual(over, [ln.split(": ", 1)[-1] for ln in tot.splitlines() if ln])

    def test_filter_off_keeps_unreachable_under_and_green(self):
        e = tg_ev("12:00", 0.55)
        with table(flat(1.01, 1.02)), market_filter(False):
            tot = self.totals(e)
            self.assertEqual(M.leg(e, TAX), None)                             # експреси від перемикача не залежать
            self.assertEqual(T._mark(e, TAX), "🟢")
            self.assertEqual(T._mark(tg_ev("12:00", 0.55, n_dog=T.DOG_MIN_N - 1), TAX), "⚪")
            self.assertEqual(T._mark(tg_ev("12:00", 0.55, conf="низька"), TAX), "🟡")
        self.assertRegex(tot, r"15\.5: меньше → \d\.\d\d \(обычно 1\.01, до 1\.02\)")

    def test_market_note_and_no_data(self):
        e = tg_ev("12:00", 0.55)
        with table(flat(2.0, 9.0, lines=(16.5,))):
            tot = self.totals(e)
        self.assertRegex(tot, r"16\.5: меньше → \d\.\d\d \(обычно 2\.00, до 9\.00\) \| больше → \d\.\d\d(\n|$)")
        self.assertRegex(tot, r"15\.5: меньше → \d\.\d\d \(нет данных о рынке\) \| ")

    @market_filter()
    def test_real_odds_keep_the_side(self):
        e = tg_ev("12:00", 0.55)
        e["bets"] = [{"kind": "U", "key": 16.5, "odds": 4.0}]
        with table(flat(1.01, 1.02)):
            tot = self.totals(e)
        self.assertRegex(tot, r"16\.5: меньше → \d\.\d\d \(обычно 1\.01, до 1\.02; сейчас есть @4\.00\)")
        self.assertNotRegex(tot, r"15\.5: меньше")

    def test_match_message_fits_one_part(self):
        with table(flat(2.0, 9.0)):
            self.assertLess(len(T._match_msg(tg_ev("12:00", 0.55), TAX)), 3800)


class CardQuote(CoreBase):
    def test_quote_odds_reach_the_forecast_table(self):
        args = ("card", FAV_A, FAV_B, "--surface", "Hard", "--no-log")
        with table(flat(1.001, 1.002)):
            code, out, err = run_cli(*args)
            self.assertEqual(code, 0, err)
            self.assertIn("такого кэфа почти не бывает", out)
            code, out, err = run_cli(*args, "--quote", "superbet 14.5=30 15.5=30 16.5=30 17.5=30")
        self.assertEqual(code, 0, err)
        table_part = out.split("ПРОГНОЗ З ПОПРАВКОЮ")[1].split("ПОРІВНЯННЯ КОНТОР")[0]
        self.assertIn("сейчас есть @30.00", table_part)
        self.assertNotIn("такого кэфа почти не бывает: обычно 1.00, до 1.00) · больше", table_part.split("18.5")[0])


def write_dump(path, rows):
    cols = ["match", "date", "line", "p"] + [f"{b}_close_under" for b in ref.BOOKS]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(cols)
        w.writerows(rows)


class FitTool(helpers.TmpCase):
    def test_best_close_per_match_quantiles_thin_cells_and_share(self):
        rows = []
        for i in range(31):                                    # 16.5, кошик 0.5: найкращий кеф = 1.50 + i/100
            rows.append([f"m{i}", f"2026-01-{i % 28 + 1:02d}", 16.5, 0.55, f"{1.50 + i / 100:.2f}", "1.20", ""])
        for i in range(29):                                                   # 15.5: замало матчів
            rows.append([f"m{i}", "2026-02-01", 15.5, 0.35, "", "", "2.50"])
        rows.append(["x", "2026-03-01", 17.5, 0.9, "", "", ""])               # немає жодного кефа закриття
        path = self.path("dump.csv")
        write_dump(path, rows)
        res = market_ref_fit.fit(market_ref_fit.load(path))
        self.assertEqual(res["cells"], {16.5: {5: (1.65, 1.77, 31)}})
        self.assertEqual(res["thin"][(15.5, 3)], 29)
        self.assertEqual((res["matches"], res["pairs"], res["period"]), (32, 60, ("2026-01-01", "2026-03-01")))
        share = res["share"]
        self.assertEqual((share[16.5], share[15.5], share[17.5]), (round(31 / 32, 3), round(29 / 32, 3), 0.0))
        before = sorted(os.listdir(self.path()))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(market_ref_fit.main([path, "--id", "mkt-test"]), 0)
        self.assertEqual(sorted(os.listdir(self.path())), before)             # лише друк
        ns = {}
        exec(buf.getvalue().split("за рішенням власника):")[1], ns)           # надрукований блок — готовий Python
        self.assertEqual((ns["REF_ID"], ns["CELLS"], ns["LINE_SHARE"]), ("mkt-test", res["cells"], res["share"]))
        self.assertIn("з даними (n ≥ 30): 1, без даних: 59", buf.getvalue())

    def test_wrong_file_is_refused(self):
        path = self.path("other.csv")
        with open(path, "w", encoding="utf-8") as f:
            f.write("a,b\n1,2\n")
        with self.assertRaises(SystemExit):
            market_ref_fit.load(path)


if __name__ == "__main__":
    unittest.main()

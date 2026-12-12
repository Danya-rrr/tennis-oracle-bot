"""journals/positions.py: розбір ринку, розрахунок позицій і гроші; команди pos / pos-result / pos-review наскрізно."""
import csv, datetime, os, unittest
from unittest import mock

from helpers import COLS, FAV_A, FAV_B, ModelCase, TmpCase, run_cli
from itfbot.betting import eff_odds
from itfbot import name_links
from itfbot.journals import positions, resmatch
from itfbot.journals.positions import (
    POS_COLS, _parse_market, _pos_day, _pos_settle, _pos_won, _read_pos, _write_pos,
)

DAY = "2026-11-14"


class ParseMarket(unittest.TestCase):
    def test_accepted_forms(self):
        cases = {"u15.5": ("U", 15.5), "U15,5": ("U", 15.5), "<15.5": ("U", 15.5), "under 15.5": ("U", 15.5), "менше 16.5": ("U", 16.5),
                 "h8.5": ("H", 8.5), "-8.5": ("H", 8.5), "−8.5": ("H", 8.5), "h-8.5": ("H", 8.5), "фора 9.5": ("H", 9.5),
                 "s6-0": ("S", "6-0"), "6:0": ("S", "6-0"), "S6:1": ("S", "6-1"), "6-1": ("S", "6-1"), " u 15.5 ": ("U", 15.5)}
        for txt, exp in cases.items():
            self.assertEqual(_parse_market(txt), exp, txt)

    def test_rejected(self):
        for bad in ("", None, "abc", "u", "15.5", "x8.5", "u-5", "6-", "s66"):
            with self.assertRaises(SystemExit, msg=bad):
                _parse_market(bad)


class PosDay(unittest.TestCase):
    def test_values(self):
        self.assertEqual(_pos_day("2026-11-13"), datetime.date(2026, 11, 13).toordinal())
        self.assertEqual(_pos_day(""), datetime.date.today().toordinal())
        for q in ("?", "unknown", "невідомо"):
            self.assertIsNone(_pos_day(q))

    def test_invalid_exits(self):
        for bad in ("13.11.2026", "2026-13-40", "garbage!!!!!"):
            with self.assertRaises(SystemExit, msg=bad):
                _pos_day(bad)


class PosWon(unittest.TestCase):
    def test_under(self):
        self.assertTrue(_pos_won("U", "15.5", total=15))
        self.assertFalse(_pos_won("U", "15.5", total=16))
        self.assertTrue(_pos_won("U", 15.5, total="14"))
        self.assertIsNone(_pos_won("U", "15.5"))

    def test_handicap_fav_margin(self):
        self.assertTrue(_pos_won("H", "8.5", margin=9))
        self.assertFalse(_pos_won("H", "8.5", margin=8))
        self.assertFalse(_pos_won("H", "8.5", margin=-3))          # фаворитка програла
        self.assertIsNone(_pos_won("H", "8.5"))

    def test_first_set(self):
        self.assertTrue(_pos_won("S", "6-0", set1="6-0"))
        self.assertTrue(_pos_won("S", "6-0", set1="6:0"))
        self.assertFalse(_pos_won("S", "6-0", set1="6-1"))
        self.assertIsNone(_pos_won("S", "6-0", set1=""))
        self.assertIsNone(_pos_won("S", "6-0"))

    def test_bad_values_give_none(self):
        self.assertIsNone(_pos_won("U", "15.5", total="x"))
        self.assertIsNone(_pos_won("Z", "1"))

    def test_integer_line_push_is_not_a_loss(self):
        # тотал/фора з цілою лінією: рівно на лінії = повернення ставки, а не програш
        self.assertEqual(_pos_won("U", "16", total=16), "push")
        self.assertEqual(_pos_won("H", "8", margin=8), "push")
        self.assertTrue(_pos_won("U", "16", total=15))
        self.assertFalse(_pos_won("U", "16", total=17))
        self.assertFalse(_pos_won("H", "8", margin=7))
        self.assertIsNone(_pos_won("U", "16"))


class PosSettle(unittest.TestCase):
    def row(self, **kw):
        r = {"stake": "100", "odds": "2.0", "tax": "0.12"}
        r.update(kw)
        return r

    def test_win(self):
        r = self.row()
        _pos_settle(r, True)
        self.assertEqual((r["outcome"], r["payout"], r["profit"]), ("W", "176.00", "76.00"))

    def test_loss(self):
        r = self.row()
        _pos_settle(r, False)
        self.assertEqual((r["outcome"], r["payout"], r["profit"]), ("L", "0", "-100.00"))

    def test_win_with_extra_tax_over_limit(self):
        r = self.row(stake="1500")                    # виплата 2640 > 2280: ще -10%
        _pos_settle(r, True)
        pay = 1500 * eff_odds(2.0, 0.12, 1500)
        self.assertEqual(r["payout"], f"{pay:.2f}")
        self.assertAlmostEqual(pay, 1500 * 1.76 * 0.9)

    def test_push_is_refund(self):
        r = self.row()
        _pos_settle(r, "push")
        self.assertEqual((r["outcome"], r["payout"], r["profit"]), ("V", "100", "0"))

    def test_explicit_payout_overrides(self):
        r = self.row()
        _pos_settle(r, True, 190.5)
        self.assertEqual((r["payout"], r["profit"]), ("190.50", "90.50"))

    def test_empty_tax_defaults_to_12pct(self):
        r = self.row(tax="")
        _pos_settle(r, True)
        self.assertEqual(r["payout"], "176.00")


class ReadWrite(TmpCase):
    def test_roundtrip_with_bom_and_unknown_columns(self):
        self.assertEqual(_read_pos(), [])
        row = {c: "" for c in POS_COLS}
        row.update({"id": "1", "p1": "Zoë Łukasz", "p2": "B", "kind": "U", "key": "15.5", "note": "кирилиця, з комою", "extra": "чуже"})
        _write_pos([row])
        raw = open(positions.POS_FILE, "rb").read()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))                  # BOM: Excel показує кирилицю
        back, = _read_pos()
        self.assertEqual((back["p1"], back["note"]), ("Zoë Łukasz", "кирилиця, з комою"))
        self.assertEqual(back["extra"], "чуже")                           # чужа колонка не стирається
        self.assertEqual(list(back), POS_COLS + ["extra"])

    def test_rewrite_keeps_columns_of_the_file_at_the_end(self):
        with open(positions.POS_FILE, "w", newline="", encoding="utf-8-sig") as f:
            f.write("id,my_col,p1\n1,моє,A\n")
        _write_pos(_read_pos() + [{c: "" for c in POS_COLS} | {"id": "2", "p1": "B"}])
        rows = _read_pos()
        self.assertEqual(list(rows[0]), POS_COLS + ["my_col"])
        self.assertEqual([(r["id"], r["p1"], r["my_col"]) for r in rows], [("1", "A", "моє"), ("2", "B", "")])


class PositionsEndToEnd(ModelCase):
    def setUp(self):
        for f in ("positions.csv",):
            if os.path.exists(self.path(f)):
                os.remove(self.path(f))

    def pos(self, *extra, a=FAV_A, b=FAV_B, market="u15.5", odds="2.11", stake="90"):
        return run_cli("pos", a, b, "--market", market, "--odds", odds, "--stake", stake, "--date", DAY, *extra)

    def rows(self):
        return _read_pos()

    def test_pos_records_model_forecast_once(self):
        code, out, err = self.pos("--bankroll", "4500")
        self.assertEqual(code, 0, out + err)
        r, = self.rows()
        self.assertEqual((r["id"], r["kind"], r["key"], r["odds"], r["stake"], r["match_day"]), ("1", "U", "15.5", "2.11", "90", DAY))
        self.assertEqual(r["fav"], FAV_B)
        self.assertEqual(r["status"], "RATED")
        self.assertTrue(0 < float(r["model_p"]) <= 1)
        self.assertEqual(r["outcome"], "")
        self.assertIn("Позиція #1", out)

    def test_model_line_is_calibrated_and_explains_markets_without_calibration(self):
        """Рішення власника 09.12.2026: у рядку «Модель» P з поправкою поруч з очікуваним результатом (сира — у дужках);
        ринок без поправки (фора) — причина cal_why замість «правило не проходить». Формат журналу не змінено:
        model_p сира."""
        code, out, err = self.pos()
        self.assertEqual(code, 0, out + err)
        r, = self.rows()
        model = next(x for x in out.splitlines() if "Модель:" in x)
        self.assertIn("з поправкою", model)
        self.assertIn(f"сира модель {float(r['model_p']):.0%}", model)
        code, out, err = self.pos(market="h6.5", odds="9.0", stake="10")
        self.assertEqual(code, 0, out + err)
        model = next(x for x in out.splitlines() if "Модель:" in x)
        self.assertNotIn("з поправкою", model)
        self.assertIn("ставкою бота не стає: фора: поправки calibration немає", out)
        self.assertNotIn("правило бота НЕ проходить", out)

    def test_pos_review_mean_edge_split_by_calibration_date(self):
        """edge до 09.12.2026 — за сирою P, з 09.12.2026 — за P з поправкою: середнє рахується окремо
        (формат CSV той самий)."""
        import contextlib, io
        from itfbot.journals.positions import _print_mean_edge
        rated = [{"ts": "2026-12-08 10:00", "edge": "0.30", "stake": "10", "profit": "-10"},
                 {"ts": "2026-12-09 10:00", "edge": "0.12", "stake": "10", "profit": "7.6"},
                 {"ts": "2026-12-10 10:00", "edge": "0.10", "stake": "10", "profit": "-10"}]
        st = lambda sub: sum(float(r["stake"]) for r in sub)
        pf = lambda sub: sum(float(r["profit"]) for r in sub)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            _print_mean_edge(rated, pf, st)
        old, new = buf.getvalue().splitlines()
        self.assertIn("до 09.12.2026, за сирою P): 1 позицій, у середньому +30%", old)
        self.assertIn("з 09.12.2026, на «менше» .5 — з поправкою): 2 позицій, у середньому +11%", new)
        self.assertIn("ROI -12.0%", new)

    def test_ids_increment_and_same_match_warning(self):
        self.pos()
        code, out, _ = self.pos(market="h8.5", odds="1.9", stake="50", )
        self.assertEqual([r["id"] for r in self.rows()], ["1", "2"])
        self.assertIn("це вже позиція №2", out)

    def test_bankroll_caps_warn(self):
        code, out, _ = self.pos("--bankroll", "1000")                 # 90 zł = 9% банку на матч
        self.assertIn("Стеля бота", out)
        self.assertIn("Денна стеля", out)

    def test_invalid_inputs_rejected_without_writing(self):
        for odds, stake in (("1.0", "10"), ("0.5", "10"), ("2.0", "0"), ("2.0", "-5")):
            code, _, err = self.pos(odds=odds, stake=stake)
            self.assertNotEqual(code, 0, (odds, stake))
        code, _, err = self.pos(market="zzz")
        self.assertNotEqual(code, 0)
        code, _, err = self.pos(a=FAV_A, b=FAV_A)
        self.assertNotEqual(code, 0)
        self.assertEqual(self.rows(), [])

    def test_result_flag_settles_immediately(self):
        self.pos("--result", "W")
        r, = self.rows()
        self.assertEqual(r["outcome"], "W")
        self.assertAlmostEqual(float(r["profit"]), 90 * eff_odds(2.11, 0.12, 90) - 90, places=2)
        self.pos("--result", "v")
        r2 = self.rows()[1]
        self.assertEqual((r2["outcome"], r2["profit"], r2["payout"]), ("V", "0", "90"))

    def test_pos_result_manual_total_margin_set1(self):
        self.pos()
        self.pos(market="h8.5", odds="1.9", stake="50")
        self.pos(market="s6-0", odds="3", stake="20")
        code, out, _ = run_cli("pos-result", "1", "--total", "14", "--margin", "9", "--set1", "6-1")
        self.assertEqual(code, 0, out)
        run_cli("pos-result", "2", "--margin", "9")
        run_cli("pos-result", "3", "--set1", "6-1")
        r1, r2, r3 = self.rows()
        self.assertEqual((r1["outcome"], r2["outcome"], r3["outcome"]), ("W", "W", "L"))
        self.assertEqual((r1["total_games"], r2["fav_margin"], r3["set1"]), ("14", "9", "6-1"))
        self.assertEqual(r3["profit"], "-20.00")

    def test_pos_and_pos_result_keep_unknown_columns(self):
        self.pos()
        rows = [dict(r, my_col="моє") for r in self.rows()]
        with open(positions.POS_FILE, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=POS_COLS + ["my_col"])
            w.writeheader()
            w.writerows(rows)
        self.assertEqual(self.pos(market="h8.5", odds="1.9", stake="50")[0], 0)
        self.assertEqual(run_cli("pos-result", "1", "--close", "1.8")[0], 0)           # лише кеф закриття
        self.assertEqual(run_cli("pos-result", "1", "--won")[0], 0)
        r1, r2 = self.rows()
        self.assertEqual(list(r1), POS_COLS + ["my_col"])
        self.assertEqual((r1["my_col"], r1["outcome"], r2["my_col"]), ("моє", "W", ""))

    def test_integer_line_exactly_on_line_is_void_end_to_end(self):
        self.pos(market="u16", odds="1.9", stake="100")
        run_cli("pos-result", "1", "--total", "16")
        r, = self.rows()
        self.assertEqual((r["outcome"], r["profit"]), ("V", "0"))
        code, out, _ = run_cli("pos-review")
        self.assertIn("повернень 1", out)

    def test_pos_result_missing_data_and_unknown_id(self):
        self.pos()
        code, _, err = run_cli("pos-result", "1")
        self.assertNotEqual(code, 0)
        self.assertIn("--total", err)
        self.assertNotEqual(run_cli("pos-result", "99", "--won")[0], 0)
        self.assertEqual(self.rows()[0]["outcome"], "")

    def test_pos_result_void_won_lost_flags_and_close_odds(self):
        for _ in range(3):
            self.pos()
        run_cli("pos-result", "1", "--void")
        run_cli("pos-result", "2", "--won")
        run_cli("pos-result", "3", "--lost", "--close", "1.8")
        r1, r2, r3 = self.rows()
        self.assertEqual(r1["outcome"], "V")
        self.assertEqual((r2["outcome"], r3["outcome"], r3["close_odds"]), ("W", "L", "1.8"))

    def test_settled_position_needs_force_to_rewrite(self):
        """Рішення власника 09.12.2026: розраховану позицію pos-result без --force не переписує; кеф закриття — можна."""
        self.pos()
        run_cli("pos-result", "1", "--won")
        code, _, err = run_cli("pos-result", "1", "--lost")
        self.assertNotEqual(code, 0)
        self.assertIn("уже розраховано: W", err)
        self.assertIn("--force", err)
        self.assertEqual(self.rows()[0]["outcome"], "W")
        self.assertEqual(run_cli("pos-result", "1", "--close", "1.8")[0], 0)
        self.assertEqual((self.rows()[0]["outcome"], self.rows()[0]["close_odds"]), ("W", "1.8"))
        self.assertEqual(run_cli("pos-result", "1", "--lost", "--force")[0], 0)
        self.assertEqual(self.rows()[0]["outcome"], "L")

    def test_close_odds_alone_does_not_settle(self):
        self.pos()
        code, out, _ = run_cli("pos-result", "1", "--close", "1.75")
        self.assertEqual(code, 0)
        r, = self.rows()
        self.assertEqual((r["outcome"], r["close_odds"]), ("", "1.75"))

    def test_pos_result_empty_journal_exits(self):
        self.assertNotEqual(run_cli("pos-result", "1", "--won")[0], 0)
        self.assertNotEqual(run_cli("pos-review")[0], 0)

    def test_pos_result_auto_settles_from_database(self):
        self.pos()                                               # u15.5 на дату DAY
        self.pos(market="h8.5", odds="1.9", stake="50")
        self.pos(market="s6-0", odds="3", stake="20")
        extra = self.path("data", "wta_matches_fs_20261114.csv")
        with open(extra, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, COLS)
            w.writeheader()
            w.writerow({"tourney_id": "x", "tourney_name": "W15 X", "surface": "Hard", "tourney_level": "S", "tourney_date": "20261114",
                        "winner_name": FAV_B, "loser_name": FAV_A, "score": "6-0 6-3", "best_of": 3, "round": "R32"})
        code, out, _ = run_cli("pos-result", "--auto")
        self.assertEqual(code, 0, out)
        r1, r2, r3 = self.rows()
        self.assertEqual((r1["total_games"], r1["fav_margin"], r1["set1"]), ("15", "9", "6-0"))
        self.assertEqual((r1["outcome"], r2["outcome"], r3["outcome"]), ("W", "W", "W"))       # <15.5; 9>8.5; 6-0 з боку фаворитки
        self.assertIn("Розраховано з бази: 3", out)

    def _base_match(self, day, w, l, score="6-0 6-3"):
        """Матч в базе (файл с уникальным именем, убирается после теста: каталог общий на класс)."""
        stamp = day.replace("-", "")
        path = self.path("data", f"wta_matches_fs_{stamp}_{w[:3]}{l[:3]}{len(os.listdir(self.path('data')))}.csv")
        with open(path, "w", newline="", encoding="utf-8") as f:
            wr = csv.DictWriter(f, COLS)
            wr.writeheader()
            wr.writerow({"tourney_id": "x", "tourney_name": "W15 X", "surface": "Hard", "tourney_level": "S", "tourney_date": stamp,
                         "winner_name": w, "loser_name": l, "score": score, "best_of": 3, "round": "R32"})
        self.addCleanup(os.remove, path)

    def test_pos_result_auto_does_not_take_rematch_a_week_later(self):
        """Аудит 09.12.2026: окно было ±7 дней и бралась первая встреча пары; рематч через неделю закрывал чужую позицию."""
        self.pos()                                                   # u15.5 на DAY (2026-11-14)
        self._base_match("2026-11-21", FAV_B, FAV_A)
        code, out, _ = run_cli("pos-result", "--auto")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.rows()[0]["outcome"], "")
        self.assertIn("Розраховано з бази: 0", out)

    def test_pos_result_auto_takes_nearest_match_not_the_first(self):
        self.pos()
        self._base_match("2026-11-17", FAV_B, FAV_A, "6-4 6-4")      # на 3 дні пізніше
        self._base_match("2026-11-14", FAV_B, FAV_A, "6-0 6-3")      # у день позиції
        run_cli("pos-result", "--auto")
        r, = self.rows()
        self.assertEqual((r["total_games"], r["outcome"]), ("15", "W"))

    def test_pos_result_auto_does_not_reuse_match_of_settled_position(self):
        """Перенесений матч: позиція D+1 уже розрахована, позиція D відкрита — матч бази D+1 не її (11.12.2026)."""
        self.pos()                                                   # u15.5 на DAY (2026-11-14)
        self._base_match("2026-11-14", FAV_B, FAV_A)
        self.assertEqual(run_cli("pos-result", "--auto")[0], 0)
        self.assertEqual(self.rows()[0]["outcome"], "W")
        run_cli("pos", FAV_A, FAV_B, "--market", "u15.5", "--odds", "2.11", "--stake", "10", "--date", "2026-11-13")
        code, out, _ = run_cli("pos-result", "--auto")
        self.assertEqual(code, 0, out)
        self.assertEqual([r["outcome"] for r in self.rows()], ["W", ""])
        self.assertIn("Розраховано з бази: 0", out)

    def _bookmaker_spelling(self, name="Khind Kheddar"):
        """Позиція, записана до рішення власника: FAV_B у написанні контори."""
        with open(self.path("positions.csv"), encoding="utf-8-sig", newline="") as f:
            text = f.read()
        with open(self.path("positions.csv"), "w", encoding="utf-8", newline="") as f:
            f.write(text.replace(FAV_B, name))
        self.assertEqual(self.rows()[0]["fav"], name)

    def test_pos_result_auto_finds_match_by_owner_link_from_the_right_side(self):
        """name-link (12.12.2026): позиція під написанням контори знаходить результат під іменем бази, а фора й 1-й
        сет — з боку фаворитки. Без рішення — чекає."""
        self.addCleanup(lambda: os.path.exists(self.path("name_links.csv")) and os.remove(self.path("name_links.csv")))
        self.pos(market="h8.5", odds="1.9", stake="50")
        self._bookmaker_spelling()
        self._base_match("2026-11-14", FAV_B, FAV_A, "6-0 6-3")
        run_cli("pos-result", "--auto")
        self.assertEqual(self.rows()[0]["outcome"], "")
        name_links.append_link("Khind Kheddar", FAV_B, name_links.SAME)
        code, out, _ = run_cli("pos-result", "--auto")
        r, = self.rows()
        self.assertEqual((r["fav_margin"], r["set1"], r["outcome"]), ("9", "6-0", "W"), out)

    def test_two_spellings_of_one_match_both_settle_each_from_its_side(self):
        """Позиції на один матч до рішення (написання контори) і після (ім'я бази): розраховуються обидві, у будь-якому
        запуску; фаворитка програла — різниця від'ємна в обох."""
        self.addCleanup(lambda: os.path.exists(self.path("name_links.csv")) and os.remove(self.path("name_links.csv")))
        self.pos(market="h8.5", odds="1.9", stake="50")
        self._bookmaker_spelling()
        self.pos(market="h8.5", odds="1.9", stake="50")
        name_links.append_link("Khind Kheddar", FAV_B, name_links.SAME)
        self._base_match("2026-11-14", FAV_A, FAV_B, "6-1 6-2")
        run_cli("pos-result", "--auto")
        got = [(r["fav"], r["fav_margin"], r["set1"], r["outcome"]) for r in self.rows()]
        self.assertEqual(got, [("Khind Kheddar", "-9", "1-6", "L"), (FAV_B, "-9", "1-6", "L")])
        self.pos(market="u15.5", odds="1.9", stake="50")                   # нова позиція, матч уже зайнятий settled
        run_cli("pos-result", "--auto")
        self.assertEqual(self.rows()[2]["outcome"], "W")

    def test_base_namer_follows_chain_and_stops_on_cycle(self):
        """X -> Y -> Z веде до Z ще до build; цикл рішень не зациклює розрахунок."""
        self.addCleanup(lambda: os.path.exists(self.path("name_links.csv")) and os.remove(self.path("name_links.csv")))
        for a, b in (("Xa One", "Ya One"), ("Ya One", "Za One"), ("Aa Two", "Ba Two"), ("Ba Two", "Ca Two"),
                     ("Ca Two", "Aa Two")):
            name_links.append_link(a, b, name_links.SAME)
        to_base = resmatch.base_namer()
        self.assertEqual([to_base(n) for n in ("Xa One", "Ya One", "Za One", "No Body")],
                         ["Za One", "Za One", "Za One", "No Body"])
        self.assertIn(to_base("Aa Two"), ("Aa Two", "Ba Two", "Ca Two"))

    def test_second_position_on_linked_match_is_counted_in_match_cap(self):
        """Друга ставка на матч, перша — під написанням контори: pos бачить, що це позиція №2 (стеля на матч)."""
        self.addCleanup(lambda: os.path.exists(self.path("name_links.csv")) and os.remove(self.path("name_links.csv")))
        self.pos()
        self._bookmaker_spelling()
        self.assertNotIn("позиція №2", self.pos()[1])
        name_links.append_link("Khind Kheddar", FAV_B, name_links.SAME)
        self.assertIn("позиція №3", self.pos()[1])

    def _merged(self, names):
        return mock.patch.object(resmatch, "merged_names", lambda: names)

    def test_merged_spelling_without_decisions_same_day_and_next_day(self):
        """Без name_links.csv, лише core.merged: позиції одного дня до і після злиття build розраховуються обидві,
        позиція іншого дня той самий матч не отримує."""
        self.pos()
        self._bookmaker_spelling("Heddar H. K.")
        self.pos()
        run_cli("pos", FAV_A, FAV_B, "--market", "u15.5", "--odds", "2.11", "--stake", "10", "--date", "2026-11-13")
        self._base_match("2026-11-14", FAV_B, FAV_A)
        with self._merged({"Heddar H. K.": FAV_B}):
            run_cli("pos-result", "--auto")
            self.assertEqual([r["outcome"] for r in self.rows()], ["W", "W", ""])
            _code, out, _ = run_cli("pos-review")
        self.assertIn("матчів: 2, з них з кількома позиціями: 1", out)          # два написання — один матч

    def test_settled_linked_row_keeps_match_on_equal_distance(self):
        """День D під написанням контори розраховано матчем D+1; позиція D+2 під іменем бази на рівній відстані
        чекає."""
        m = {"w": "Masa Jankovic", "l": "B Two", "date": 20261109}
        row = lambda d, n: {"match_day": d, "p1": n, "p2": "B Two"}
        key = resmatch.pair_key(lambda n: "Masa Jankovic" if n == "Masha Jankovic" else n)
        got = resmatch.assign([row("2026-11-10", "Masa Jankovic")], lambda r: [m], today="2026-11-20", key=key,
                              settled=[row("2026-11-08", "Masha Jankovic")])
        self.assertEqual(got, {})

    def test_linked_spelling_does_not_give_one_match_to_two_days(self):
        """Перенесений матч: рядок D+1 (ім'я бази) уже зайняв матч, рядок D під написанням контори його не отримує."""
        self.addCleanup(lambda: os.path.exists(self.path("name_links.csv")) and os.remove(self.path("name_links.csv")))
        run_cli("pos", FAV_A, FAV_B, "--market", "u15.5", "--odds", "2.11", "--stake", "10", "--date", "2026-11-13")
        self._bookmaker_spelling()
        self.pos()                                                   # DAY = 2026-11-14, ім'я бази
        name_links.append_link("Khind Kheddar", FAV_B, name_links.SAME)
        self._base_match("2026-11-14", FAV_B, FAV_A)
        run_cli("pos-result", "--auto")
        self.assertEqual([r["outcome"] for r in self.rows()], ["", "W"])

    def test_pos_result_auto_skips_today_and_future_positions(self):
        today = datetime.date.today()
        for d in (today, today + datetime.timedelta(days=2)):
            run_cli("pos", FAV_A, FAV_B, "--market", "u15.5", "--odds", "2.11", "--stake", "10", "--date", d.isoformat())
        self._base_match((today - datetime.timedelta(days=1)).isoformat(), FAV_B, FAV_A)     # вчерашняя встреча пары
        code, out, _ = run_cli("pos-result", "--auto")
        self.assertEqual(code, 0, out)
        self.assertEqual([r["outcome"] for r in self.rows()], ["", ""])
        self.assertIn("Розраховано з бази: 0", out)

    def test_pos_result_auto_two_positions_on_one_pair_share_one_match(self):
        self.pos()
        self.pos(market="h8.5", odds="1.9", stake="50")
        self._base_match("2026-11-14", FAV_B, FAV_A, "6-0 6-3")
        self._base_match("2026-11-16", FAV_B, FAV_A, "6-4 6-4")      # рематч через два дня не должен ни занять, ни отнять результат
        code, out, _ = run_cli("pos-result", "--auto")
        r1, r2 = self.rows()
        self.assertEqual((r1["outcome"], r2["outcome"]), ("W", "W"), out)
        self.assertEqual((r1["total_games"], r2["total_games"]), ("15", "15"))
        self.assertIn("Розраховано з бази: 2", out)

    def test_pos_result_auto_never_rewrites_settled_position(self):
        self.pos("--result", "L")
        self._base_match("2026-11-14", FAV_B, FAV_A)
        run_cli("pos-result", "--auto")
        self.assertEqual(self.rows()[0]["outcome"], "L")

    def test_pos_result_auto_retirement_left_open(self):
        self.pos()
        extra = self.path("data", "wta_matches_fs_20261114.csv")
        with open(extra, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, COLS)
            w.writeheader()
            w.writerow({"tourney_id": "x", "tourney_name": "W15 X", "surface": "Hard", "tourney_level": "S", "tourney_date": "20261114",
                        "winner_name": FAV_B, "loser_name": FAV_A, "score": "6-0 2-1 RET", "best_of": 3, "round": "R32"})
        code, out, _ = run_cli("pos-result", "--auto")
        self.assertIn("не дограно", out)
        self.assertEqual(self.rows()[0]["outcome"], "")

    def test_pos_review_numbers(self):
        self.pos(odds="2.0", stake="100")
        self.pos(odds="2.0", stake="50", market="u16.5")
        run_cli("pos-result", "1", "--won")
        run_cli("pos-result", "2", "--lost")
        code, out, _ = run_cli("pos-review", "--bankroll", "4500")
        self.assertEqual(code, 0, out)
        # +76 на першій, -50 на другій: результат +26 на 150 zł, ROI +17.3%
        self.assertIn("результат +26.00 zł", out)
        self.assertIn("поставлено 150.00 zł", out)
        self.assertIn("ROI (yield) +17.3%", out)
        self.assertIn("виграно 1 з 2", out)

    def test_pos_review_open_only(self):
        self.pos()
        code, out, _ = run_cli("pos-review")
        self.assertEqual(code, 0)
        self.assertIn("Розрахованих позицій ще немає", out)

    def test_pos_review_all_void_does_not_crash(self):
        self.pos("--result", "V")
        code, out, err = run_cli("pos-review")
        self.assertEqual(code, 0, out + err)

    def test_pos_review_max_drawdown(self):
        # +76, -100, -100, +76: пік 76, дно -124 -> просадка 200
        for _ in range(4):
            self.pos(odds="2.0", stake="100")
        for i, flag in enumerate(("--won", "--lost", "--lost", "--won"), 1):
            run_cli("pos-result", str(i), flag)
        code, out, _ = run_cli("pos-review")
        self.assertIn("макс. просадка 200.00 zł", out)


if __name__ == "__main__":
    unittest.main()

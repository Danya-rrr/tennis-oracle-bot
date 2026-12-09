"""Кефи кількох контор вручну (itfbot/books.py; card/analyze --quote): розбір, податок кожної контори, вибір найкращої ціни,
жодної підміни контори. Синтетична база в ізоляції."""
import json, unittest

from helpers import FAV_A, FAV_B, ModelCase, run_cli
from itfbot import books as B
from itfbot.config import DEFAULT_TAX


class ParseTests(unittest.TestCase):
    def test_aliases_lines_hcp_and_tax(self):
        q = B.parse_quote("Fortuna 16.5=1,95 h8.5=2.10 tax=0.06")
        self.assertEqual((q["book"], q["name"], q["tax"]), ("efortuna.pl", "eFortuna", 0.06))
        self.assertEqual(q["quoted"], [("U", 16.5, 1.95), ("H", 8.5, 2.10)])
        self.assertEqual(B.parse_quote("sb 15.5=1.8")["tax"], DEFAULT_TAX)
        self.assertEqual(B.parse_quote("betclic.pl u17.5=2")["quoted"], [("U", 17.5, 2.0)])

    def test_errors(self):
        for bad in ("", "pzbuk 16.5=1.9", "betclic", "betclic 16.5", "betclic 16.5=x", "betclic x=1.9", "betclic 16.5=0.9",
                    "betclic 16.5=1.9 tax=0.7"):
            with self.assertRaises(B.QuoteError, msg=bad):
                B.parse_quote(bad)
        with self.assertRaises(B.QuoteError):
            B.parse_quotes(["superbet 16.5=1.9", "sb 17.5=2.0"])            # одна контора двічі

    def test_leading_minus_is_handicap_like_in_positions(self):
        """Аудит 09.12.2026: «betclic -8.5=1.90» читалось как тотал «меньше 8.5». Теперь, как positions._parse_market, это фора."""
        from itfbot.journals.positions import _parse_market
        for tok, kind, line in (("-8.5", "H", 8.5), ("−9.5", "H", 9.5), ("h-8.5", "H", 8.5), ("h8.5", "H", 8.5),
                                ("u16.5", "U", 16.5), ("<15.5", "U", 15.5), ("16,5", "U", 16.5)):
            self.assertEqual(B.parse_quote(f"betclic {tok}=1.90")["quoted"], [(kind, line, 1.9)], tok)
        for tok in ("-8.5", "h8.5"):
            self.assertEqual(B.parse_quote(f"sb {tok}=1.9")["quoted"][0][:2], _parse_market(tok))    # то же, что у pos
        for bad in ("+8.5", "u-8.5", "<-8.5", "h+8.5", "h", "-", "0", "h0"):
            with self.assertRaises(B.QuoteError, msg=bad):
                B.parse_quote(f"betclic {bad}=1.9")

    def test_compare_picks_best_after_tax_and_labels_every_offer(self):
        def ev(odds, ok=True):
            return {"bets": [{"kind": "U", "key": 16.5, "odds": odds, "e": 0.1, "el": 0.01, "ok": ok, "p": 0.7}], "best": None}
        sb, bc = B.parse_quote("superbet 16.5=1.80"), B.parse_quote("betclic 16.5=1.75 tax=0.06")
        cmp = B.compare([(sb, ev(1.80)), (bc, ev(1.75))])
        row = cmp["rows"][0]
        self.assertEqual(row["best"], "betclic.pl")                          # 1.75·0.94 = 1.645 > 1.80·0.88 = 1.584
        self.assertEqual([o["book"] for o in row["offers"]], ["betclic.pl", "superbet.pl"])
        self.assertIsNone(cmp["best_bet"])                                   # без рішення ядра «СТАВКА» найкращої ставки немає
        tie = B.compare([(B.parse_quote("betclic 16.5=1.80"), ev(1.80)), (sb, ev(1.80))])
        self.assertEqual(tie["rows"][0]["best"], "superbet.pl")             # рівність -> порядок config.USER_BOOKS

    def test_render_shows_why_market_without_calibration_is_not_a_bet(self):
        """Рішення власника 09.12.2026: ринок без поправки calibration ставкою не стає — у таблиці поруч із ✘
        видно чому."""
        why = "фора: поправки calibration немає"
        ev = {"bets": [{"kind": "H", "key": 6.5, "odds": 3.0, "e": 0.8, "el": 0.5, "ok": False, "p": 0.7, "cal": False,
                        "cal_why": why},
                       {"kind": "U", "key": 16.5, "odds": 1.9, "e": 0.02, "el": -0.05, "ok": False, "p": 0.7,
                        "pc": 0.61,
                        "cal": True, "cal_why": ""}], "best": None}
        cmp = B.compare([(B.parse_quote("superbet 16.5=1.90 h6.5=3.0"), ev)])
        txt = B.render(cmp)
        line_h = next(x for x in txt.splitlines() if "фора" in x)
        line_u = next(x for x in txt.splitlines() if "менше 16.5" in x)
        self.assertIn(f"ставкою не стає: {why}", line_h)
        self.assertNotIn("ставкою не стає", line_u)
        self.assertIn("з поправкою calibration", txt)


class QuoteCliTests(ModelCase):
    def test_card_compares_books_with_own_tax(self):
        code, out, err = run_cli("card", FAV_B, FAV_A, "--surface", "Hard", "--no-log",
                                 "--quote", "superbet 18.5=1.50", "--quote", "betclic 18.5=1.45 tax=0.06")
        self.assertEqual(code, 0, err)
        self.assertIn("ПОРІВНЯННЯ КОНТОР", out)
        line = next(l for l in out.splitlines() if "менше 18.5:" in l and "★" in l)
        self.assertLess(line.index("Betclic"), line.index("Superbet"))      # 1.45·0.94 > 1.50·0.88
        self.assertIn("★ Betclic", line)

    def test_card_compare_marks_line_18_5_as_not_a_bet(self):
        code, out, err = run_cli("card", FAV_B, FAV_A, "--surface", "Hard", "--no-log",
                                 "--quote", "superbet 18.5=3.00 16.5=3.00", "--quote", "betclic 18.5=3.00 tax=0.06")
        self.assertEqual(code, 0, err)
        cmp = out.split("ПОРІВНЯННЯ КОНТОР")[1]
        line = next(x for x in cmp.splitlines() if "менше 18.5:" in x)
        self.assertIn("ставкою не стає: лінія 18.5 ненадійна", line)
        self.assertIn("✘", line)
        self.assertNotIn("✔", line)
        self.assertIn("НАЙКРАЩА СТАВКА ЗА ПРАВИЛОМ: менше 16.5", cmp)

    def test_card_bad_quote_fails_before_work(self):
        code, out, err = run_cli("card", FAV_B, FAV_A, "--no-log", "--quote", "sts 16.5=1.9")
        self.assertNotEqual(code, 0)
        self.assertIn("не з переліку", err)

    def test_analyze_json_per_book_and_best(self):
        code, out, err = run_cli("analyze", FAV_B, FAV_A, "--surface", "Hard", "--odds-age-min", "1", "--json",
                                 "--quote", "superbet 18.5=1.50", "--quote", "efortuna 18.5=1.60")
        self.assertEqual(code, 0, err)
        d = json.loads(out)
        self.assertEqual(set(d["books"]), {"superbet.pl", "efortuna.pl"})
        self.assertEqual(d["compare"]["rows"][0]["best"], "efortuna.pl")
        for res in d["books"].values():
            self.assertIn("decision", res)

    def test_without_quote_card_unchanged(self):
        code, out, _ = run_cli("card", FAV_B, FAV_A, "--surface", "Hard", "--no-log", "--lines", "18.5=1.5")
        self.assertEqual(code, 0)
        self.assertNotIn("ПОРІВНЯННЯ КОНТОР", out)


if __name__ == "__main__":
    unittest.main()

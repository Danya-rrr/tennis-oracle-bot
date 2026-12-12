"""Експреси з 2 матчів (itfbot/multis.py, T-011; рішення власника 27.11.2026): ноги лише з порад, дві ноги, правило як в одиночної.
Синтетичні прогнози; мережі немає."""
import datetime, itertools, unittest
from unittest import mock

from helpers import run_cli
from test_core_cmds import CoreBase, sched_item
from itfbot import calibration as cal, multis as M
from itfbot.config import CORE_MIN_EDGE, ODDS_HI, ODDS_LO

TAX = 0.12
DAY = datetime.date(2026, 11, 25).toordinal()


def ev(fav, dog, p16=0.80, day=DAY, hhmm="12:00", bets=(), n_dog=20, conf="середня", gap=0.04):
    """Прогноз матчу: P(менше L) = p16 + 0.1·(L − 16.5), песимістична — на gap нижче."""
    lines = []
    for L in (13.5, 14.5, 15.5, 16.5, 17.5, 18.5):
        p = max(0.01, min(0.99, p16 + 0.1 * (L - 16.5)))
        lines.append((L, p, max(0.01, p - gap), 2.0))
    return {"day": day, "meta": {"when": f"Ср 25.11 {hhmm}", "t": "W35 Town", "src": "Superbet"}, "fav": fav, "dog": dog,
            "lines": lines, "bets": list(bets), "verdict": "КАНДИДАТ", "conf": conf, "D": {"n": n_dog}, "score": 80.0,
            "mk": {"pw": 0.97, "mean": 15.0}, "share": 0.82, "qual": False, "wd": 2}


class Legs(unittest.TestCase):
    def test_leg_is_cheapest_star_line_from_entries(self):
        e = ev("Anna Strong", "Bea Weak")
        lg = M.leg(e, TAX)
        star = [(L, k) for L, k in cal.entries(e, TAX) if ODDS_LO <= k <= ODDS_HI]
        self.assertTrue(star)
        self.assertEqual((lg["line"], lg["need"]), min(star, key=lambda t: t[1]))
        p = dict((L, p) for L, p, _pl, _n in e["lines"])[lg["line"]]
        self.assertAlmostEqual(lg["p"], cal.under(p))
        self.assertIsNone(lg["odds"])

    def test_no_star_line_no_leg(self):
        self.assertIsNone(M.leg(ev("Anna Strong", "Bea Weak", p16=0.30), TAX))          # потрібен кеф > 2.00

    def test_book_odds_for_the_leg_line(self):
        e = ev("Anna Strong", "Bea Weak")
        L = M.leg(e, TAX)["line"]
        e["bets"] = [{"kind": "U", "key": L, "odds": 1.80}, {"kind": "U", "key": L, "odds": 1.85}, {"kind": "O", "key": L, "odds": 3.0},
                     {"kind": "U", "key": L + 1, "odds": 2.5}]
        self.assertEqual(M.leg(e, TAX)["odds"], 1.85)


class Doubles(unittest.TestCase):
    def test_pair_probability_and_threshold_are_products(self):
        a, b = ev("Anna Strong", "Bea Weak"), ev("Cleo Top", "Dana Low", p16=0.75)
        d, = M.doubles([a, b], TAX)
        la, lb = M.leg(a, TAX), M.leg(b, TAX)
        self.assertAlmostEqual(d["p"], la["p"] * lb["p"])
        self.assertAlmostEqual(d["need"], la["need"] * lb["need"])
        self.assertIsNone(d["odds"])

    def test_threshold_passes_the_single_rule_for_the_coupon(self):
        """Кожна нога на своєму порозі -> купон проходить правило одиночної (+10 % і песимістично не в мінус).
        На цілком нижчому кефі (без податкової вигоди купона) — ні."""
        for pa, pb, gap in itertools.product((0.70, 0.78, 0.86), (0.72, 0.80, 0.90), (0.0, 0.04, 0.12)):
            la, lb = M.leg(ev("A A", "B B", pa, gap=gap), TAX), M.leg(ev("C C", "D D", pb, gap=gap), TAX)
            if not (la and lb):
                continue
            p, pl, need = la["p"] * lb["p"], la["pl"] * lb["pl"], la["need"] * lb["need"]
            self.assertTrue(M.passes(p, pl, need, TAX), (pa, pb, gap))
            rule = max((1 + CORE_MIN_EDGE) / (p * (1 - TAX)), 1 / (pl * (1 - TAX)))
            self.assertFalse(M.passes(p, pl, rule * 0.99, TAX))

    def test_only_different_matches_same_day_without_shared_players(self):
        a = ev("Anna Strong", "Bea Weak")
        self.assertEqual(M.doubles([a, ev("Cleo Top", "Dana Low", day=DAY + 1)], TAX), [])        # інший день
        self.assertEqual(M.doubles([a, ev("Bea Weak", "Anna Strong")], TAX), [])                   # той самий матч
        self.assertEqual(M.doubles([a, ev("Anna Strong", "Eva Next")], TAX), [])                   # 2-е коло тієї ж гравчині
        self.assertEqual(M.doubles([a], TAX), [])

    def test_predicate_excludes_not_advised_matches(self):
        evs = [ev("Anna Strong", "Bea Weak"), ev("Cleo Top", "Dana Low", n_dog=3)]
        self.assertEqual(len(M.doubles(evs, TAX)), 1)
        self.assertEqual(M.doubles(evs, TAX, ok=lambda e: e["D"]["n"] >= 10), [])

    def test_sorted_by_probability_limited_and_without_shared_legs(self):
        """Рішення власника 27.11.2026: експреси не ділять ноги — матч щонайбільше в одному експресі."""
        evs = [ev(f"Fav{i} X", f"Dog{i} Y", p16=0.72 + 0.03 * i) for i in range(7)]
        ds = M.doubles(evs, TAX, k=100)
        self.assertEqual(len(ds), 3)                                                                # 7 матчів -> 3 пари, один зайвий
        favs = [x["e"]["fav"] for d in ds for x in d["legs"]]
        self.assertEqual(len(favs), len(set(favs)))
        self.assertEqual([d["p"] for d in ds], sorted((d["p"] for d in ds), reverse=True))
        best = max(itertools.combinations([M.leg(e, TAX) for e in evs], 2), key=lambda t: t[0]["p"] * t[1]["p"])
        self.assertAlmostEqual(ds[0]["p"], best[0]["p"] * best[1]["p"])                             # перший — найкраща пара
        self.assertEqual(len(M.doubles(evs, TAX, k=2)), 2)

    def test_book_odds_give_combined_result_after_tax(self):
        a, b = ev("Anna Strong", "Bea Weak"), ev("Cleo Top", "Dana Low", p16=0.75)
        la, lb = M.leg(a, TAX), M.leg(b, TAX)
        a["bets"] = [{"kind": "U", "key": la["line"], "odds": round(la["need"] + 0.10, 2)}]
        b["bets"] = [{"kind": "U", "key": lb["line"], "odds": round(lb["need"] + 0.05, 2)}]
        d, = M.doubles([a, b], TAX)
        o = a["bets"][0]["odds"] * b["bets"][0]["odds"]
        self.assertAlmostEqual(d["odds"], o)
        self.assertAlmostEqual(d["ev"], d["p"] * o * (1 - TAX) - 1)
        self.assertTrue(d["ok"])
        b["bets"] = [{"kind": "U", "key": lb["line"], "odds": round(lb["need"] - 0.05, 2)}]   # одна нога нижче свого порогу
        d, = M.doubles([a, b], TAX)
        self.assertFalse(d["ok"])
        self.assertIn("не ставить", "\n".join(M.text([d], TAX, lambda e: e["fav"])))

    def test_odds_of_different_books_are_not_combined(self):
        """Рев'ю T-011: кефи ніг з різних контор в один купон не скласти — загальний кеф і результат не рахуються."""
        a, b = ev("Anna Strong", "Bea Weak"), ev("Cleo Top", "Dana Low", p16=0.75)
        a["bets"] = [{"kind": "U", "key": M.leg(a, TAX)["line"], "odds": 2.0}]
        b["bets"] = [{"kind": "U", "key": M.leg(b, TAX)["line"], "odds": 2.0}]
        b["meta"]["src"] = "Betclic"
        d, = M.doubles([a, b], TAX)
        self.assertEqual((d["odds"], d["ev"], d["ok"], d["mixed"]), (None, None, False, True))
        self.assertIn("из разных контор", "\n".join(M.text([d], TAX, lambda e: e["fav"])))
        b["meta"]["src"] = "Superbet"
        self.assertAlmostEqual(M.doubles([a, b], TAX)[0]["odds"], 4.0)

    def test_text_lists_legs_thresholds_and_warnings(self):
        ds = M.doubles([ev("Anna Strong", "Bea Weak", hhmm="11:30"), ev("Cleo Top", "Dana Low")], TAX)
        txt = "\n".join(M.text(ds, TAX, lambda e: e["fav"]))
        self.assertRegex(txt, r"• Anna Strong <\d+\.5 от \d\.\d\d \+ Cleo Top <\d+\.5 от \d\.\d\d → шанс \d+%, общий кэф от \d\.\d\d")
        self.assertIn("КАЖДЫЙ кэф не ниже своего порога", txt)
        self.assertIn("2280 zł", txt)
        self.assertIn("не больше чем в одном экспрессе", txt)
        self.assertIn("В дневной лимит ставок экспрессы не входят", txt)
        self.assertEqual(M.text([], TAX, str), [])


class Output(CoreBase):
    def tg(self, evs):
        from itfbot.integrations import telegram as T
        with mock.patch.object(T, "_db_gaps", lambda ctx: ""):
            return T._tg_messages({"усього": 40}, evs, 0, 0, {"day": DAY}, TAX, DAY)

    @mock.patch("itfbot.integrations.telegram._reliable", lambda e, col: True)   # тут перевіряється доставка
    def test_telegram_summary_has_no_doubles(self):
        """Рішення власника 08.12.2026: у Telegram немає кефів, тож і експресів; вони лишились у консолі."""
        evs = [ev("Anna Strong", "Bea Weak", hhmm="11:30"), ev("Cleo Top", "Dana Low", hhmm="13:00")]
        self.assertEqual(len(M.doubles(evs, TAX)), 1)                                            # експрес є ...
        head, *one = self.tg(evs)
        self.assertEqual(len(one), 2)
        self.assertNotIn("Экспресс", head)                                                       # ... але не в чаті
        self.assertFalse([ln for ln in head.splitlines() if ln.startswith("• ")])

    def test_core_console_prints_doubles_section(self):
        def strong(fav, dog, n_dog=20):
            e = ev(fav, dog, n_dog=n_dog)
            e.update(F={"n": 40, "age": 3}, mk=dict(e["mk"], n=600, n_eff=600))
            e["D"]["age"] = 3
            return e

        def fake(evs, tax, ok=None, k=5):
            self.assertTrue(evs)
            from itfbot.core.match import _is_sel
            self.assertTrue(all(_is_sel(x["verdict"]) for x in evs))                             # лише відібрані матчі (top)
            self.assertIsNotNone(ok)                                   # ноги лише з рейтингом даних 🟢 або 🟡 (08.12.2026)
            self.assertFalse(ok(strong("Eva Fine", "Fay Few", n_dog=0)))                          # 🔵: 0 матчів
            self.assertFalse(ok(strong("Eva Fine", "Fay Few", n_dog=9)))                          # 🔵 навіть з 90+
            self.assertTrue(ok(strong("Anna Strong", "Bea Weak")))
            red = strong("Anna Strong", "Bea Weak")
            red["meta"]["st"] = ("amb", "ok")                                                   # неоднозначне ім'я — 🔴
            self.assertFalse(ok(red))
            e = evs[0]
            lg = {"e": e, "line": 16.5, "need": 1.70}
            return [{"legs": (lg, lg), "p": 0.5, "need": 2.89, "odds": None, "ev": None, "ok": False}]
        p = self.write_schedule([sched_item("Blinkova A.", "Heddar H.")])
        with mock.patch.object(M, "doubles", fake):
            code, out, err = run_cli("core", p, "--no-log", "--min-share", "0.5", "--min-score", "0")
        self.assertEqual(code, 0, err)
        self.assertIn("=== ЕКСПРЕСИ: 1", out)
        self.assertRegex(out, r"<16\.5 от 1\.70 \+ .* → шанс 50%, общий кэф от 2\.89")


if __name__ == "__main__":
    unittest.main()

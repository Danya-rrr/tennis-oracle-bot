"""competition.py: незмінність журналу, прийом прогнозів лише до матчу, математика прибутку й метрик, порівняння моделей, CLI-сценарій."""
import calendar, json, os, time, unittest

from helpers import FAV_A, FAV_B, ModelCase, TmpCase, future_iso, run_cli
from itfbot import competition as C, oddsbook as O

RULES = {"name": "t", "initial_bankroll": 1000.0, "book": "PZBuk", "tax": 0.12, "push_refund": "after_tax", "from": "", "to": ""}
NOW = 1_900_000_000.0
START = NOW + 7200


def mkt(kind="U", key="16.5", odds=2.0, p=0.6, push=0.0, stake=0.0):
    return {"kind": kind, "key": key, "odds": odds, "p_win": p, "p_push": push, "ev": 0.1, "ev_low": 0.0, "stake": stake, "reasons": [], "odds_source": "book"}


class LedgerCase(TmpCase):
    def setUp(self):
        super().setUp()
        self.log = self.path("ledger.jsonl")

    def start(self, **kw):
        return C.append_record("start", dict(RULES, **kw), self.log, now=NOW - 1000)

    def pred(self, model="m", p1="Ann A", p2="Bea B", markets=None, start=START, now=NOW, **kw):
        return C.record_prediction(model, p1, p2, "2030-03-17", start, markets or [mkt()], "Ann A", 25, now=now, path=self.log, odds_age_s=60, **kw)

    def result(self, seq, **facts):
        return C.append_record("result", dict(facts, pred=seq), self.log, now=NOW + 99999)


class HashChain(LedgerCase):
    def test_chain_verifies_and_tampering_is_detected(self):
        self.start()
        self.pred()
        self.pred(p1="Cat C", p2="Dee D")
        ok, _ = C.verify_ledger(C.read_ledger(self.log))
        self.assertTrue(ok)
        lines = open(self.log, encoding="utf-8").read().splitlines()
        rec = json.loads(lines[1])
        rec["data"]["p_win"] = 0.99                                  # «підправили» прогноз після факту
        lines[1] = json.dumps(rec, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        open(self.log, "w", encoding="utf-8").write("\n".join(lines) + "\n")
        ok, msg = C.verify_ledger(C.read_ledger(self.log))
        self.assertFalse(ok)
        self.assertIn("змінено", msg)

    def test_deleted_record_is_detected(self):
        self.start()
        self.pred()
        self.pred(p1="Cat C", p2="Dee D")
        lines = open(self.log, encoding="utf-8").read().splitlines()
        open(self.log, "w", encoding="utf-8").write(lines[0] + "\n" + lines[2] + "\n")
        self.assertFalse(C.verify_ledger(C.read_ledger(self.log))[0])

    def test_rewritten_whole_record_with_fresh_hash_breaks_next_link(self):
        self.start()
        self.pred()
        self.pred(p1="Cat C", p2="Dee D")
        recs = C.read_ledger(self.log)
        recs[1]["data"]["odds"] = 5.0
        recs[1]["hash"] = C._hash(recs[1])                           # навіть з перерахованим власним хешем наступний запис не зійдеться
        open(self.log, "w", encoding="utf-8").write("\n".join(C._canon(r) for r in recs) + "\n")
        ok, msg = C.verify_ledger(C.read_ledger(self.log))
        self.assertFalse(ok)
        self.assertIn("розрив", msg)

    def test_append_refused_on_corrupt_ledger(self):
        self.start()
        self.pred()
        lines = open(self.log, encoding="utf-8").read().splitlines()
        rec = json.loads(lines[0])
        rec["data"]["initial_bankroll"] = 9e9
        lines[0] = json.dumps(rec)
        open(self.log, "w", encoding="utf-8").write("\n".join(lines) + "\n")
        with self.assertRaises(ValueError):
            self.pred(p1="Cat C", p2="Dee D")

    def test_empty_ledger_is_valid(self):
        self.assertTrue(C.verify_ledger([])[0])


class PredictionRules(LedgerCase):
    def test_requires_started_competition(self):
        with self.assertRaises(ValueError):
            self.pred()

    def test_only_before_match_start(self):
        self.start()
        with self.assertRaises(ValueError):
            self.pred(now=START)                                      # рівно в момент старту вже пізно
        with self.assertRaises(ValueError):
            self.pred(now=START + 5)
        with self.assertRaises(ValueError):
            self.pred(start=None)
        self.assertEqual(len(self.pred(now=START - 1)), 1)

    def test_prediction_cannot_be_redone_for_same_model_match_market(self):
        self.start()
        self.pred()
        with self.assertRaises(ValueError):
            self.pred(markets=[mkt(p=0.7)])
        with self.assertRaises(ValueError):
            self.pred(p1="Bea B", p2="Ann A")                          # той самий матч з іншим порядком імен
        self.assertEqual(len(self.pred(model="other")), 1)             # інша модель окремо
        self.assertEqual(len(self.pred(markets=[mkt(key="15.5")])), 1)  # інший ринок окремо

    def test_all_or_nothing_on_duplicate_market(self):
        self.start()
        self.pred()
        n = len(C.read_ledger(self.log))
        with self.assertRaises(ValueError):
            self.pred(markets=[mkt(key="17.5"), mkt(key="16.5")])
        self.assertEqual(len(C.read_ledger(self.log)), n)

    def test_odds_time_and_probabilities_are_stored(self):
        self.start()
        self.pred(markets=[mkt(odds=1.9, p=0.62, stake=10)])
        _, preds = C.build_view(C.read_ledger(self.log))
        p = preds[0]
        self.assertEqual((p["odds"], p["p_win"], p["stake"], p["decision"]), (1.9, 0.62, 10, "BET"))
        self.assertEqual(p["odds_ts"], NOW - 60)
        self.assertEqual(p["kind"] + p["key"], "U16.5")


class ProfitMath(unittest.TestCase):
    def test_win_loss_push_void(self):
        p = {"stake": 100.0, "odds": 2.0}
        self.assertAlmostEqual(C.settle_profit(p, "W", RULES), 100 * 2.0 * 0.88 - 100)       # 76
        self.assertAlmostEqual(C.settle_profit(p, "L", RULES), -100)
        self.assertAlmostEqual(C.settle_profit(p, "P", RULES), -12.0)                         # повернення ставки після податку
        self.assertAlmostEqual(C.settle_profit(p, "P", dict(RULES, push_refund="full")), 0.0)
        self.assertEqual(C.settle_profit(p, "V", RULES), 0.0)

    def test_large_payout_gets_extra_tax(self):
        p = {"stake": 1500.0, "odds": 2.0}                       # виплата 2640 > 2280
        self.assertAlmostEqual(C.settle_profit(p, "W", RULES), 1500 * 2.0 * 0.88 * 0.9 - 1500)

    def test_outcome_from_facts(self):
        u = {"kind": "U", "key": "16.5"}
        self.assertEqual(C.outcome_of(u, {"total": 15}), "W")
        self.assertEqual(C.outcome_of(u, {"total": 17}), "L")
        self.assertEqual(C.outcome_of({"kind": "U", "key": "16"}, {"total": 16}), "P")
        self.assertEqual(C.outcome_of({"kind": "H", "key": "8.5"}, {"fav_margin": 9}), "W")
        self.assertEqual(C.outcome_of({"kind": "S", "key": "6-0"}, {"set1": "6-0"}), "W")
        self.assertIsNone(C.outcome_of(u, {}))
        self.assertEqual(C.outcome_of(u, {"void": True}), "V")


class Metrics(LedgerCase):
    def setUp(self):
        super().setUp()
        self.start()
        # три ставки: виграш, програш, виграш (кеф 2.0, ставка 10) + один прогноз без ставки
        for i, (p, st) in enumerate([(0.6, 10), (0.7, 10), (0.4, 10), (0.5, 0)]):
            self.pred(p1=f"A{i}", p2=f"B{i}", markets=[mkt(p=p, stake=st)], start=START + i * 100)
        self.seqs = [r["seq"] for r in C.read_ledger(self.log) if r["type"] == "pred"]
        for seq, total in zip(self.seqs, (15, 18, 14, 18)):
            self.result(seq, total=total)

    def test_summary(self):
        rules, preds = C.build_view(C.read_ledger(self.log))
        s = C.summarize(preds, rules)
        win, lose = 10 * 2.0 * 0.88 - 10, -10.0
        self.assertEqual((s["bets"], s["wins"], s["decided_bets"]), (3, 2, 3))
        self.assertAlmostEqual(s["profit"], 2 * win + lose)
        self.assertAlmostEqual(s["staked"], 30.0)
        self.assertAlmostEqual(s["roi"], (2 * win + lose) / 30.0)
        self.assertAlmostEqual(s["end_bankroll"], 1000 + 2 * win + lose)
        self.assertAlmostEqual(s["max_drawdown"], 10.0)                    # єдина просадка: програш після першого виграшу
        by = ((0.6 - 1) ** 2 + (0.7 - 0) ** 2 + (0.4 - 1) ** 2 + (0.5 - 0) ** 2) / 4
        self.assertAlmostEqual(s["brier"], by)
        self.assertEqual(s["predictions"], 4)

    def test_open_positions_not_counted_as_profit(self):
        self.pred(p1="New", p2="Open", markets=[mkt(stake=10)], start=START + 9999)
        rules, preds = C.build_view(C.read_ledger(self.log))
        s = C.summarize(preds, rules)
        self.assertEqual(s["bets_open"], 1)
        self.assertEqual(s["bets"], 3)

    def test_report_text_and_per_market(self):
        txt = C.render_report(C.read_ledger(self.log))
        for needle in ("ROI=Yield", "Brier", "макс. просадка", "тотал менше", "менше 16.5", "Журнал: ланцюг цілий"):
            self.assertIn(needle, txt)


class ModelComparison(LedgerCase):
    def test_paired_brier_on_common_markets_only(self):
        self.start()
        for i in range(6):
            self.pred(model="good", p1=f"A{i}", p2=f"B{i}", markets=[mkt(p=0.9 if i % 2 == 0 else 0.1)], start=START + i)
            self.pred(model="bad", p1=f"A{i}", p2=f"B{i}", markets=[mkt(p=0.5)], start=START + i)
        self.pred(model="good", p1="Only", p2="Good", markets=[mkt(p=0.9)], start=START)
        for r in [r for r in C.read_ledger(self.log) if r["type"] == "pred"]:
            wins = r["data"]["p1"].startswith("A") and int(r["data"]["p1"][1:]) % 2 == 0
            self.result(r["seq"], total=15 if wins else 20)
        _, preds = C.build_view(C.read_ledger(self.log))
        n, bg, bb, d, se = C.compare_models(preds, "good", "bad")
        self.assertEqual(n, 6)                                            # «Only/Good» не спільний
        self.assertAlmostEqual(bg, 0.01)
        self.assertAlmostEqual(bb, 0.25)
        self.assertLess(d, 0)

    def test_too_few_common_markets(self):
        self.start()
        self.pred(model="x")
        _, preds = C.build_view(C.read_ledger(self.log))
        self.assertIsNone(C.compare_models(preds, "x", "y")[3])


class NormKey(unittest.TestCase):
    def test_order_case_and_diacritics_do_not_matter(self):
        self.assertEqual(C.make_match_key("Anna Błinkova", "Hind Heddar", "d"), C.make_match_key("hind  heddar", "Anna Blinkova", "d"))


class CliFlow(ModelCase):
    def setUp(self):
        self.log = C.COMP_LOG
        for f in (self.log, O.ODDS_BOOK):
            if os.path.exists(f):
                os.remove(f)
        self.start_iso = future_iso()
        self.start_ts = calendar.timegm(time.strptime(self.start_iso, "%Y-%m-%dT%H:%M:%S"))

    def seed(self, age=60, **lines):
        """Спостереження Superbet (OddsPapi) у книзі кефів: лінія -> кеф «менше»."""
        t = time.time()
        for line, odds in lines.items():
            O.add_obs(FAV_A, FAV_B, self.start_iso[:10], "superbet.pl", "U", line.replace("_", "."), "under", odds, t - age, self.start_ts, "oddspapi", now=t - age + 1)

    def test_log_is_inside_sandbox_not_in_project(self):
        self.assertTrue(self.log.startswith(self.tmp))

    def test_full_flow_start_decide_settle_report_verify(self):
        self.assertNotEqual(run_cli("comp-decide", "--draw", "main", FAV_A, FAV_B, "--lines", "16.5=1.9", "--start", future_iso())[0], 0)       # змагання не розпочато
        self.assertEqual(run_cli("comp-start", "--bankroll", "1000")[0], 0)
        self.assertNotEqual(run_cli("comp-start", "--bankroll", "5")[0], 0)                                                   # правила не змінити
        self.seed(**{"17_5": 2.0, "18_5": 9.0})
        code, out, err = run_cli("comp-decide", "--draw", "main", FAV_A, FAV_B, "--surface", "Hard", "--lines", "17.5=2.0 18.5=9.0", "--odds-age-min", "1",
                                 "--start", self.start_iso, "--level", "25")
        self.assertEqual(code, 0, err)
        preds = [r for r in C.read_ledger(self.log) if r["type"] == "pred"]
        self.assertTrue(all(r["data"]["odds_source"] == "book" and not r["data"].get("diagnostic") for r in preds))
        self.assertEqual(len(preds), 2)                                                                                       # обидва ринки зафіксовано для Brier
        self.assertLessEqual(sum(r["data"]["stake"] for r in preds), 20.0 + 1e-9)                                              # ліміт 2 % від 1000
        code, _, err = run_cli("comp-decide", "--draw", "main", FAV_A, FAV_B, "--surface", "Hard", "--lines", "17.5=3.0", "--odds-age-min", "1",
                               "--start", self.start_iso, "--level", "25")
        self.assertNotEqual(code, 0)
        self.assertIn("вже зафіксовано", err)
        seq = preds[0]["seq"]
        self.assertEqual(run_cli("comp-settle", seq, "--total", "15")[0], 0)
        self.assertNotEqual(run_cli("comp-settle", seq, "--total", "30")[0], 0)                                               # повторно не можна
        code, out, _ = run_cli("comp-report")
        self.assertEqual(code, 0)
        self.assertIn("Модель itfbot", out)
        code, out, _ = run_cli("comp-verify")
        self.assertEqual(code, 0)
        self.assertIn("OK", out)

    def test_decide_requires_start_time_and_dry_run_writes_nothing(self):
        run_cli("comp-start", "--bankroll", "1000")
        self.seed(**{"16_5": 1.9})
        self.assertNotEqual(run_cli("comp-decide", "--draw", "main", FAV_A, FAV_B, "--lines", "16.5=1.9", "--odds-age-min", "1")[0], 0)
        n = len(C.read_ledger(self.log))
        code, out, _ = run_cli("comp-decide", "--draw", "main", FAV_A, FAV_B, "--lines", "16.5=1.9", "--odds-age-min", "1", "--start", self.start_iso, "--dry")
        self.assertEqual(code, 0)
        self.assertIn("--dry", out)                                                                                       # дійшло саме до сухого прогону
        self.assertEqual(len(C.read_ledger(self.log)), n)

    def test_stale_odds_get_zero_stake_but_prediction_is_still_logged(self):
        """Ручний кеф лише як ДІАГНОСТИКА (явний прапорець): запис без ставки, з маркуванням, поза статистикою."""
        run_cli("comp-start", "--bankroll", "1000")
        code, _, err = run_cli("comp-decide", "--draw", "main", FAV_A, FAV_B, "--lines", "18.5=9.0", "--odds-age-min", "90", "--start", self.start_iso, "--level", "25",
                               "--allow-manual-odds")
        self.assertEqual(code, 0, err)
        p = [r["data"] for r in C.read_ledger(self.log) if r["type"] == "pred"]
        self.assertEqual([x["stake"] for x in p], [0.0])
        self.assertEqual([(x["diagnostic"], x["odds_source"]) for x in p], [(True, "manual")])

    def test_stale_superbet_book_odds_skip_the_decision(self):
        run_cli("comp-start", "--bankroll", "1000")
        self.seed(age=3600, **{"18_5": 9.0})                                                                              # старше за ліміт ризик-контролю
        code, out, err = run_cli("comp-decide", "--draw", "main", FAV_A, FAV_B, "--lines", "18.5=9.0", "--odds-age-min", "1", "--start", self.start_iso, "--level", "25")
        self.assertEqual(code, 0, err)
        self.assertIn("Не записано", out)
        self.assertEqual([r for r in C.read_ledger(self.log) if r["type"] == "pred"], [])

    def test_competitor_model_same_log_and_risk_rules(self):
        run_cli("comp-start", "--bankroll", "1000")
        start = future_iso()
        base = ("comp-add", "--draw", "main", FAV_A, FAV_B, "--model", "rival", "--market", "u16.5", "--p", "0.6", "--odds", "2.0", "--odds-age-min", "1", "--start", start, "--stake", "500")
        self.assertNotEqual(run_cli(*base)[0], 0)                                         # ручний кеф сторонньої моделі без явного прапорця не пишеться
        self.assertEqual([r for r in C.read_ledger(self.log) if r["type"] == "pred"], [])
        code, out, err = run_cli(*base, "--allow-manual-odds")
        self.assertEqual(code, 0, err)
        p = [r["data"] for r in C.read_ledger(self.log) if r["type"] == "pred"][0]
        self.assertEqual((p["model"], p["stake"], p["diagnostic"], p["odds_source"]), ("rival", 0.0, True, "manual"))      # діагностика: ставки немає
        flag = "--allow-manual-odds"
        self.assertNotEqual(run_cli("comp-add", "--draw", "main", FAV_A, FAV_B, "--model", "rival", "--market", "u16.5", "--p", "0.7", "--odds", "2.0", "--start", start, flag)[0], 0)   # дубль
        self.assertNotEqual(run_cli("comp-add", "--draw", "main", FAV_A, FAV_B, "--model", "r", "--market", "h8.5", "--p", "0.7", "--odds", "2.0", "--start", start, flag)[0], 0)   # немає --fav
        self.assertNotEqual(run_cli("comp-add", "--draw", "main", FAV_A, FAV_B, "--model", "r", "--market", "u16.5", "--p", "1.2", "--odds", "2.0", "--start", start, flag)[0], 0)

    def test_verify_fails_on_tampered_file(self):
        run_cli("comp-start", "--bankroll", "1000")
        s = open(self.log, encoding="utf-8").read().replace('"initial_bankroll":1000.0', '"initial_bankroll":9000.0')
        open(self.log, "w", encoding="utf-8").write(s)
        code, out, _ = run_cli("comp-verify")
        self.assertNotEqual(code, 0)
        self.assertIn("ПОРУШЕНО", out)

    def test_auto_settle_skips_matches_that_have_not_started(self):
        run_cli("comp-start", "--bankroll", "1000")
        C.record_prediction("itfbot", FAV_A, FAV_B, "2030-01-01", time.time() + 600, [mkt(stake=0.0)], FAV_B, 25, now=time.time(), path=self.log)
        code, out, _ = run_cli("comp-settle", "--auto")
        self.assertEqual(code, 0)
        self.assertIn("Розраховано прогнозів: 0", out)


if __name__ == "__main__":
    unittest.main()

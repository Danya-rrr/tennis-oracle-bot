"""Аудит ринкової частини (docs/MARKET_INTELLIGENCE_AUDIT.md): книга кефів, CLV, Competition Mode.

Усі дані ШТУЧНІ (тестові): вигадані гравчині, вигадані кефи, жодних реальних спостережень. Вони перевіряють математику й поведінку коду.
Класи Fixed*: дефекти D1-D11 і D15 виправлено (docs/ODDS_INFRASTRUCTURE_FIX_REPORT.md), тести лишились як регресійні.
Невиправлені дефекти (D12-D14 виправлено окремо у test_odds_stage3.py): якщо з'являться, позначаються @expectedFailure.
"""
import datetime, os, time, unittest

from helpers import TmpCase
from itfbot import clv as V, competition as C, ledger as L, oddsbook as O
from itfbot.integrations import oddspapi as OP

RULES = {"name": "t", "initial_bankroll": 1000.0, "book": "superbet.pl", "tax": 0.12, "push_refund": "after_tax", "from": "", "to": ""}
NOW = 1_900_000_000.0
START = NOW + 7200
DAY = "2030-03-17"


def mkt(key="16.5", odds=2.0, p=0.6, stake=20.0):
    return {"kind": "U", "key": key, "odds": odds, "p_win": p, "p_push": 0.0, "ev": 0.1, "ev_low": 0.0, "stake": stake, "reasons": [], "odds_source": "book"}


class Base(TmpCase):
    def setUp(self):
        super().setUp()
        self.cl, self.ob = self.path("c.jsonl"), self.path("ob.jsonl")
        C.append_record("start", dict(RULES), self.cl, now=NOW - 1000)

    def pred(self, key="16.5", odds=2.0, now=NOW, start=START, **kw):
        C.record_prediction("m", "Ann A", "Bea B", DAY, start, [mkt(key, odds, **kw)], "Ann A", 25, now=now, path=self.cl, odds_age_s=60)
        return C.build_view(C.read_ledger(self.cl))[1]

    def obs(self, odds, ts, line="16.5", sel="under", market="U", rec=None, start=START, book="superbet.pl", p1="Ann A", p2="Bea B"):
        return O.add_obs(p1, p2, DAY, book, market, line, sel, odds, ts, start, "oddspapi", self.ob, now=rec if rec is not None else ts + 1)


# ---------- CLV: математика (тестові приклади) ----------
class ClvMath(unittest.TestCase):
    def test_devig_proportional_sums_to_one(self):
        p = V.devig([1.80, 2.05])
        self.assertAlmostEqual(sum(p), 1.0, 12)
        self.assertAlmostEqual(p[0], (1 / 1.80) / (1 / 1.80 + 1 / 2.05), 12)

    def test_devig_power_sums_to_one_and_longshot_lower(self):
        pr, pw = V.devig([1.30, 3.60], "proportional"), V.devig([1.30, 3.60], "power")
        self.assertAlmostEqual(sum(pw), 1.0, 9)
        self.assertLess(pw[1], pr[1])                  # степеневий метод знімає більше маржі з аутсайдера (favourite-longshot)

    def test_zero_margin_pair_unchanged(self):
        for m in ("proportional", "power"):
            p = V.devig([1.5, 3.0], m)
            self.assertAlmostEqual(p[0], 2 / 3, 9)

    def test_example_symmetric_margin_raw_overstates(self):
        """ТЕСТОВИЙ приклад: закриття 1.90/1.90 (маржа 5.26 %), чесно 50/50. Узято 2.10 -> сирий CLV +10.5 %, чесний +5.0 %."""
        r = V.clv(2.10, (1.90, 1.90), 0)
        self.assertAlmostEqual(r["raw"], 2.10 / 1.90 - 1, 12)
        self.assertAlmostEqual(r["raw"], 0.10526, 4)
        self.assertAlmostEqual(r["fair"], 0.05, 9)
        self.assertAlmostEqual(r["margin_close"], 2 / 1.9 - 1, 12)

    def test_example_margin_change_without_price_move(self):
        """ТЕСТОВИЙ приклад: контора лише збільшила маржу (2.00/2.00 -> 1.90/1.90), чесна ймовірність не змінилась (50 %).
        Сирий CLV для кефа 2.00 = +5.3 % (хибний «сигнал»), чесний = 0."""
        r = V.clv(2.00, (1.90, 1.90), 0)
        self.assertGreater(r["raw"], 0.05)
        self.assertAlmostEqual(r["fair"], 0.0, 12)

    def test_example_real_move_detected_by_both(self):
        """ТЕСТОВИЙ приклад: ринок поїхав проти нас: узято under 2.00, закриття under 1.70 / over 2.25 (маржа 2.0 %)."""
        r = V.clv(2.00, (1.70, 2.25), 0)
        self.assertGreater(r["raw"], 0.15)
        self.assertGreater(r["fair"], 0.10)
        self.assertLess(r["fair"], r["raw"])

    def test_other_side_and_both_sides(self):
        a, b = V.clv_both_sides((2.00, 1.80), (1.90, 1.95))
        self.assertAlmostEqual(a["p_close_fair"] + b["p_close_fair"], 1.0, 12)
        self.assertAlmostEqual(b["raw"], 1.80 / 1.95 - 1, 12)

    def test_invalid_inputs(self):
        for bad in (1.0, 0.5, float("nan"), None, "2"):
            with self.assertRaises(ValueError):
                V.implied(bad)
        with self.assertRaises(ValueError):
            V.devig([1.9])
        with self.assertRaises(ValueError):
            V.clv(2.0, (1.9, 1.9), 2)


# ---------- вибір закриття (нова логіка) ----------
class ClosingQuote(unittest.TestCase):
    S = [{"obs_ts": 1000.0, "odds": 2.0, "rec_ts": 1001.0}, {"obs_ts": 5000.0, "odds": 1.9, "rec_ts": 5001.0}]

    def test_ok_is_last_before_start(self):
        o, code = V.closing_quote(self.S, 5100.0, 500.0)
        self.assertEqual((code, o["odds"]), ("CONFIRMED", 1.9))

    def test_after_start_ignored(self):
        s = self.S + [{"obs_ts": 5200.0, "odds": 1.2, "rec_ts": 5201.0}]
        self.assertEqual(V.closing_quote(s, 5100.0, 500.0)[0]["odds"], 1.9)

    def test_not_after_taken_is_no_obs(self):
        self.assertEqual(V.closing_quote(self.S, 5100.0, 5000.0), (None, "NO_OBS"))

    def test_stale(self):
        self.assertEqual(V.closing_quote(self.S, 9000.0, 500.0)[1], "LAST_PREMATCH_UNCONFIRMED")

    def test_late_recorded(self):
        s = [{"obs_ts": 5000.0, "odds": 1.9, "rec_ts": 99999.0}]
        self.assertEqual(V.closing_quote(s, 5100.0, 500.0)[1], "LATE_RECORDED")

    def test_no_start(self):
        self.assertEqual(V.closing_quote(self.S, None, 0.0)[1], "NO_START")


class LinkDiagnostics(Base):
    def test_codes(self):
        preds = self.pred()
        obs = lambda: V.read_obs_with_rec_ts(self.ob)
        self.assertEqual(O.link_diagnostics(preds, obs()), {"NO_OBS": 1})
        self.obs(1.9, START - 300, book="other.book")                     # інша контора
        self.assertEqual(O.link_diagnostics(preds, obs()), {"NO_BOOK": 1})
        self.obs(1.8, START - 300)
        self.assertEqual(O.link_diagnostics(preds, obs()), {"CONFIRMED": 1})

    def test_stale_and_late(self):
        preds = self.pred()
        self.obs(1.8, NOW + 100)
        self.assertEqual(O.link_diagnostics(preds, V.read_obs_with_rec_ts(self.ob)), {"LAST_PREMATCH_UNCONFIRMED": 1})
        self.obs(1.7, START - 60, rec=START + 86400)
        self.assertEqual(O.link_diagnostics(preds, V.read_obs_with_rec_ts(self.ob)), {"LAST_PREMATCH_UNCONFIRMED": 1})      # пізній запис відкинуто, лишилось старе


# ---------- Odds Book: те, що працює ----------
class OddsBookWorks(Base):
    def test_rejects_bad_values(self):
        for bad in (1.0, 0.9, 1001, float("inf"), float("nan"), "2"):
            with self.assertRaises(ValueError):
                self.obs(bad, NOW)
        with self.assertRaises(ValueError):
            O.add_obs("A", "B", DAY, "b", "ML", "", "p1", 2.0, time.time() + 3600, None, "x", self.ob)
        with self.assertRaises(ValueError):
            O.add_obs("A", "B", DAY, "b", "XX", "", "p1", 2.0, 1.0, None, "x", self.ob)

    def test_close_ignores_after_start_and_before_taken(self):
        preds = self.pred()
        self.obs(1.95, NOW - 500)                    # до кефа прогнозу
        self.obs(1.80, START - 100)
        self.obs(1.20, START + 100)                  # після старту: не закриття
        pairs = O.clv_pairs(preds, O.read_obs(self.ob))
        self.assertEqual(len(pairs), 1)
        self.assertAlmostEqual(pairs[0][3], 1.80)

    def test_import_is_idempotent(self):
        csvp = self.path("o.csv")
        with open(csvp, "w", encoding="utf-8") as f:
            f.write("ts,fixture,day,p1,p2,book,odds1,odds2,under_lines\n2026-01-05 10:00,i1,2026-01-05,Ann A,Bea B,superbet.pl,1.5,2.6,16.5@1.8\n")
        a = O.import_oddspapi(csvp, self.ob)
        b = O.import_oddspapi(csvp, self.ob)
        self.assertEqual((a[0], b[0], b[1]), (3, 0, 3))

    def test_history_kept_not_overwritten(self):
        self.obs(1.9, START - 3000)
        self.obs(1.8, START - 600)
        v = list(O.series(O.read_obs(self.ob)).values())[0]
        self.assertEqual([o["odds"] for o in v], [1.9, 1.8])

    def test_open_close(self):
        self.obs(1.9, START - 3000)
        self.obs(1.8, START - 600)
        o, c, reliable = O.open_close(list(O.series(O.read_obs(self.ob)).values())[0])
        self.assertEqual((o["odds"], c["odds"], reliable), (1.9, 1.8, True))

    def test_ledger_detects_edit_and_delete(self):
        for t in (1, 2, 3):
            self.obs(1.9 - t / 100, START - 4000 + t)
        recs = L.read_ledger(self.ob)
        self.assertTrue(L.verify_ledger(recs)[0])
        edited = [dict(r) for r in recs]
        edited[1] = dict(edited[1], data=dict(edited[1]["data"], odds=2.5))
        self.assertFalse(L.verify_ledger(edited)[0])
        self.assertFalse(L.verify_ledger(recs[:1] + recs[2:])[0])


# ---------- Competition Mode: те, що працює ----------
class CompetitionWorks(Base):
    def test_prediction_stores_probability_odds_and_times(self):
        p = self.pred(odds=2.0, p=0.61)[0]
        self.assertEqual((p["odds"], p["p_win"], p["start_ts"], p["decision"]), (2.0, 0.61, START, "BET"))
        self.assertAlmostEqual(p["odds_ts"], NOW - 60)
        self.assertEqual(p["rec_ts"], NOW)

    def test_no_prediction_after_start_or_without_start(self):
        for start, now in ((NOW - 1, NOW), (NOW, NOW), (None, NOW)):
            with self.assertRaises(ValueError):
                C.record_prediction("m", "A A", "B B", DAY, start, [mkt()], "A A", 25, now=now, path=self.cl, odds_age_s=1)

    def test_duplicate_forbidden_even_with_changed_odds(self):
        self.pred()
        with self.assertRaises(ValueError):
            self.pred(odds=2.5)

    def test_settlement_math_and_metrics_by_hand(self):
        """ТЕСТОВИЙ приклад: ставка 20 @2.00, податок 12 % -> виграш = 20·2·0.88 − 20 = 15.2; друга ставка 20 @2.00 програш -20."""
        self.pred()
        C.record_prediction("m", "Cy C", "Di D", DAY, START, [mkt(p=0.4)], "Cy C", 25, now=NOW, path=self.cl, odds_age_s=60)
        C.append_record("result", {"pred": 2, "total": 14, "source": "manual"}, self.cl, now=START + 9000)    # менше 16.5: виграш
        C.append_record("result", {"pred": 3, "total": 20, "source": "manual"}, self.cl, now=START + 9000)    # програш
        rules, preds = C.build_view(C.read_ledger(self.cl))
        s = C.summarize(preds, rules)
        self.assertAlmostEqual(preds[0]["profit"], 15.2, 9)
        self.assertAlmostEqual(preds[1]["profit"], -20.0, 9)
        self.assertAlmostEqual(s["profit"], -4.8, 9)
        self.assertAlmostEqual(s["roi"], -4.8 / 40, 9)
        self.assertAlmostEqual(s["brier"], ((0.6 - 1) ** 2 + (0.4 - 0) ** 2) / 2, 9)
        import math
        self.assertAlmostEqual(s["log_loss"], -(math.log(0.6) + math.log(0.6)) / 2, 9)

    def test_ledger_edit_detected_by_verify(self):
        self.pred()
        recs = L.read_ledger(self.cl)
        recs[1] = dict(recs[1], data=dict(recs[1]["data"], p_win=0.99))
        self.assertFalse(C.verify_ledger(recs)[0])

    def test_void_pays_zero(self):
        self.pred()
        C.append_record("result", {"pred": 2, "void": True, "source": "manual"}, self.cl, now=START + 1)
        _, preds = C.build_view(C.read_ledger(self.cl))
        self.assertEqual((preds[0]["outcome"], preds[0]["profit"]), ("V", 0.0))


# ---------- ЗНАЙДЕНІ ДЕФЕКТИ: тести потрібної поведінки, очікувано падають ----------
class FixedOddsBook(Base):
    def test_D1_report_explains_unlinked_predictions(self):
        """D1: у змаганні book=PZBuk, кефи з superbet.pl: CLV мовчки порожній. Звіт має сказати, скільки ставок без закриття й чому."""
        preds = self.pred()
        preds[0]["book"] = "PZBuk"
        self.obs(1.8, START - 300)
        txt = O.render_odds_report(O.read_obs(self.ob), preds)
        self.assertTrue("без закриття" in txt or "NO_BOOK" in txt)

    def test_D2_stale_closing_must_not_count(self):
        """D2: єдине спостереження за 2 год до старту не є кефом закриття."""
        preds = self.pred()
        self.obs(1.70, NOW + 100)
        self.assertEqual(O.clv_pairs(preds, O.read_obs(self.ob)), [])

    def test_D3_late_recorded_closing_must_not_count(self):
        """D3: спостереження внесено в журнал через добу після матчу, з заявленим часом до старту: перевірити неможливо."""
        preds = self.pred()
        self.obs(1.50, START - 60, rec=START + 86400)
        self.assertEqual(O.clv_pairs(preds, O.read_obs(self.ob)), [])

    def test_D4_integer_line_links_between_import_and_prediction(self):
        """D4: імпорт пише лінію «17» (формат :g), прогноз має ключ «17.0»: цілі лінії (з push) не зв'язуються."""
        t0 = time.mktime(time.strptime("2026-01-05 09:00", "%Y-%m-%d %H:%M"))
        start = time.mktime(time.strptime("2026-01-05 11:00", "%Y-%m-%d %H:%M"))
        C.record_prediction("m", "Ann A", "Bea B", "2026-01-05", start, [mkt(key="17.0")], "Ann A", 25, now=t0, path=self.cl, odds_age_s=60)
        preds = C.build_view(C.read_ledger(self.cl))[1]
        csvp = self.path("o.csv")
        with open(csvp, "w", encoding="utf-8") as f:
            f.write("ts,fixture,day,p1,p2,book,odds1,odds2,under_lines\n2026-01-05 10:50,i1,2026-01-05,Ann A,Bea B,superbet.pl,,,17@1.7\n")
        import unittest.mock as mock
        with mock.patch.object(O.time, "time", return_value=time.mktime(time.strptime("2026-01-05 10:51", "%Y-%m-%d %H:%M"))):
            O.import_oddspapi(csvp, self.ob)
        self.assertEqual(len(O.clv_pairs(preds, O.read_obs(self.ob))), 1)

    def test_D5_ml_series_keyed_by_player_not_by_argument_order(self):
        """D5: ML-ряд ключується як sel=p1/p2 за порядком аргументів, а match_key відсортований: кеф Ann і кеф Bea зливаються в один ряд."""
        O.add_obs("Ann A", "Bea B", DAY, "x", "ML", "", "p1", 1.50, NOW, None, "oddspapi", self.ob, now=NOW + 1)
        O.add_obs("Bea B", "Ann A", DAY, "x", "ML", "", "p1", 2.60, NOW + 60, None, "manual", self.ob, now=NOW + 61)
        self.assertEqual(len(O.series(O.read_obs(self.ob))), 2)

    def test_D6_identical_manual_observation_not_stored_twice(self):
        for _ in range(2):
            O.add_obs("Ann A", "Bea B", DAY, "x", "U", "16.5", "under", 1.8, NOW, None, "manual", self.ob, now=NOW + 1)
        self.assertEqual(len(O.read_obs(self.ob)), 1)

    def test_D13_void_match_excluded_from_clv(self):
        """D13: скасований матч (void) не має потрапляти в CLV-вибірку як нормальна ставка."""
        self.pred()
        self.obs(1.8, START - 300)
        C.append_record("result", {"pred": 2, "void": True, "source": "manual"}, self.cl, now=START + 1)
        preds = C.build_view(C.read_ledger(self.cl))[1]
        self.assertEqual(O.clv_pairs(preds, O.read_obs(self.ob)), [])



class FixedIngest(Base):
    def test_D7_day_of_fixture_is_utc(self):
        """D7: _op_day бере локальну добу, competition — UTC (_day_iso). Біля півночі ключі матчу розходяться."""
        off = datetime.datetime.fromtimestamp(NOW).astimezone().utcoffset()
        if not off:
            self.skipTest("локальна зона = UTC: дефект не проявляється на цій машині")
        f = {"startTime": "2030-03-17T23:30:00.000Z"}
        self.assertEqual(datetime.date.fromordinal(OP._op_day(f)).isoformat(), "2030-03-17")

    def test_D8_verify_rejects_decreasing_timestamps(self):
        """D8: verify_ledger не перевіряє, що ts не спадає: запис «заднім числом» проходить перевірку ланцюга."""
        C.append_record("result", {"pred": 99}, self.cl, now=NOW - 99999)
        self.assertFalse(C.verify_ledger(C.read_ledger(self.cl))[0])

    def test_D9_import_counts_every_row(self):
        """D9: рядок, відхилений валідацією (напр. «час з майбутнього»), зникає без жодного лічильника."""
        csvp = self.path("o.csv")
        with open(csvp, "w", encoding="utf-8") as f:
            f.write("ts,fixture,day,p1,p2,book,odds1,odds2,under_lines\n2099-01-05 10:00,i1,2099-01-05,Ann A,Bea B,superbet.pl,,,16.5@1.8\n")
        self.assertEqual(sum(O.import_oddspapi(csvp, self.ob)), 1)

    def test_D10_oddspapi_log_keeps_start_time(self):
        """D10: odds_oddspapi.csv не зберігає час старту матчу, тож у книзі start_ts завжди None, а закриття лише «наближення»."""
        import unittest.mock as mock
        g = {"fix": {"id": "1", "day": datetime.date(2026, 1, 5).toordinal(), "p1": "Ann A", "p2": "Bea B", "ts": 1.0},
             "book": "superbet.pl", "ml_raw": (1.5, 2.6), "all": {16.5: 1.8}, "others": {}}
        with mock.patch.object(OP, "OP_LOG", self.path("log.csv")):
            OP._op_log(g)
        with open(self.path("log.csv"), encoding="utf-8") as f:
            self.assertIn("start", f.readline())

    def test_D11_log_keeps_source_timestamp_with_zone(self):
        """D11: ts у CSV = локальний час опитування без зони й з точністю до хвилини, а не changedAt джерела (UTC, мікросекунди)."""
        import unittest.mock as mock
        g = {"fix": {"id": "1", "day": datetime.date(2026, 1, 5).toordinal(), "p1": "Ann A", "p2": "Bea B", "ts": 1.0},
             "book": "superbet.pl", "ml_raw": (1.5, 2.6), "all": {16.5: 1.8}, "others": {}}
        with mock.patch.object(OP, "OP_LOG", self.path("log.csv")):
            OP._op_log(g)
        with open(self.path("log.csv"), encoding="utf-8") as f:
            f.readline()
            ts = f.readline().split(",")[0]
        self.assertTrue(ts.endswith("Z") or "+" in ts)

    def test_D15_key_file_in_windows_encodings(self):
        """D15: .oddspapi_key, створений PowerShell (UTF-16) або Блокнотом (UTF-8 з BOM), читається ботом як зіпсований ключ або падає.
        Ключ тут ТЕСТОВИЙ, вигаданий."""
        import unittest.mock as mock
        crlf = chr(13) + chr(10)
        for raw in (("TESTKEY-123" + crlf).encode("utf-16"), bytes([0xEF, 0xBB, 0xBF]) + ("TESTKEY-123" + crlf).encode("ascii")):
            with open(self.path("k"), "wb") as f:
                f.write(raw)
            with mock.patch.object(OP, "OP_KEY_FILE", self.path("k")), mock.patch.dict(os.environ, {"ODDSPAPI_KEY": ""}):
                self.assertEqual(OP._op_key(), "TESTKEY-123")


if __name__ == "__main__":
    unittest.main()

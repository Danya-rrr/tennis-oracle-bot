"""Інфраструктура кефів після виправлень D1-D11, D15 (docs/ODDS_INFRASTRUCTURE_FIX_REPORT.md).

Усі дані ШТУЧНІ (тестові): вигадані гравчині, кефи й ключі. Перевіряється: закриття не може бути in-play або записаним після старту,
правила контор (основна / виключена / референсна), обидва боки тоталу окремо, формати CSV (старий і новий), межі Paper Trading (лише MAIN),
сумісність зі старими журналами.
"""
import calendar, csv, datetime, os, time, unittest
from unittest import mock

from helpers import FAV_A, FAV_B, ModelCase, TmpCase, future_iso, run_cli
from itfbot import clv as V, competition as C, ledger as L, oddsbook as O, scope as S
from itfbot.integrations import oddspapi as OP

RULES = {"name": "t", "initial_bankroll": 1000.0, "book": "superbet.pl", "tax": 0.12, "push_refund": "after_tax", "from": "", "to": ""}
NOW = 1_900_000_000.0
START = NOW + 7200
DAY = "2030-03-17"


def mkt(key="16.5", odds=2.0, stake=20.0):
    return {"kind": "U", "key": key, "odds": odds, "p_win": 0.6, "p_push": 0.0, "ev": 0.1, "ev_low": 0.0, "stake": stake, "reasons": [], "odds_source": "book"}


class Base(TmpCase):
    def setUp(self):
        super().setUp()
        self.cl, self.ob = self.path("c.jsonl"), self.path("ob.jsonl")
        C.append_record("start", dict(RULES), self.cl, now=NOW - 1000)

    def pred(self, book=None, key="16.5", **kw):
        if book:                       # інший правил контори = окремий журнал
            self.cl = self.path("c_" + book + ".jsonl")
            C.append_record("start", dict(RULES, book=book), self.cl, now=NOW - 1000)
        C.record_prediction("m", "Ann A", "Bea B", DAY, START, [mkt(key)], "Ann A", 25, now=NOW, path=self.cl, odds_age_s=60, **kw)
        return C.build_view(C.read_ledger(self.cl))[1]

    def obs(self, odds, ts, line="16.5", sel="under", market="U", rec=None, start=START, book="superbet.pl", source="oddspapi", p1="Ann A", p2="Bea B"):
        return O.add_obs(p1, p2, DAY, book, market, line, sel, odds, ts, start, source, self.ob, now=rec if rec is not None else ts + 1)


# ---------- закриття: in-play, запис після матчу, перенесення, поріг ----------
class ClosingRules(Base):
    def test_inplay_observations_never_become_closing(self):
        preds = self.pred()
        self.obs(1.80, START - 120)
        for k in range(100):                                   # in-play: ціна розлітається, спостережень сотні
            self.obs(5.0 + k, START + 60 + k * 30)
        d = O.clv_detail(preds, O.read_obs(self.ob))[0]
        self.assertEqual((d["status"], d["close"], d["n_after_start"]), ("CONFIRMED", 1.80, 100))
        self.assertEqual(O.clv_pairs(preds, O.read_obs(self.ob))[0][3], 1.80)

    def test_only_inplay_means_no_closing(self):
        preds = self.pred()
        self.obs(9.0, START + 30)
        self.assertEqual(O.clv_pairs(preds, O.read_obs(self.ob)), [])
        self.assertEqual(O.clv_detail(preds, O.read_obs(self.ob))[0]["status"], "NO_OBS")

    def test_record_after_match_cannot_become_prematch(self):
        preds = self.pred()
        self.obs(1.70, START - 60, rec=START + 5)              # спостереження «до старту», але в журнал записано після старту
        d = O.clv_detail(preds, O.read_obs(self.ob))[0]
        self.assertEqual((d["status"], d["close"]), ("LATE_RECORDED", None))
        self.assertEqual(O.clv_pairs(preds, O.read_obs(self.ob)), [])

    def test_provider_history_timestamps_are_provider_not_our_clock(self):
        preds = self.pred()
        self.obs(1.70, START - 60, rec=START + 86400, source="oddspapi_hist")
        d = O.clv_detail(preds, O.read_obs(self.ob))[0]
        self.assertEqual((d["status"], d["close"]), ("CONFIRMED", 1.70))

    def test_rescheduled_earlier_cuts_at_the_earlier_start(self):
        preds = self.pred()
        self.obs(1.80, START - 3000, start=START - 1800)       # джерело вже повідомило старт на 30 хв раніше
        self.obs(1.40, START - 600, start=START - 1800)        # це після зсунутого старту: in-play
        d = O.clv_detail(preds, O.read_obs(self.ob))[0]
        self.assertEqual(d["close"], 1.80)
        self.assertEqual(d["n_after_start"], 1)

    def test_last_prematch_vs_confirmed_and_provisional_threshold(self):
        preds = self.pred()
        self.obs(1.80, START - 2700)                           # 45 хв до старту
        det = O.clv_detail(preds, O.read_obs(self.ob))[0]
        self.assertEqual(det["status"], "LAST_PREMATCH_UNCONFIRMED")
        self.assertAlmostEqual(det["gap_s"], 2700)
        self.assertAlmostEqual(det["last_prematch_ts"], START - 2700)
        self.assertEqual(O.clv_pairs(preds, O.read_obs(self.ob)), [])
        self.assertEqual(len(O.clv_pairs(preds, O.read_obs(self.ob), max_gap_s=3600)), 1)       # поріг налаштовується аргументом
        with mock.patch.dict(os.environ, {"ITF_CLOSE_GAP_S": "7200"}):                          # і змінною середовища
            self.assertEqual(len(O.clv_pairs(preds, O.read_obs(self.ob))), 1)
        with mock.patch.dict(os.environ, {"ITF_CLOSE_GAP_S": "abc"}):
            self.assertEqual(V.close_max_gap_s(), V.CLOSE_MAX_GAP_S_DEFAULT)

    def test_no_future_leak_observation_before_taken_ignored(self):
        preds = self.pred()
        self.obs(1.95, NOW - 500, start=START)                 # до кефа прогнозу
        self.assertEqual(O.clv_detail(preds, O.read_obs(self.ob))[0]["status"], "NO_OBS")

    def test_report_prints_threshold_status_and_gap_distribution(self):
        preds = self.pred()
        self.obs(1.80, START - 300)
        txt = O.render_odds_report(O.read_obs(self.ob), preds)
        self.assertIn("ПРОВІЗОРНИЙ", txt)
        self.assertIn("CONFIRMED: 1", txt)
        self.assertIn("відстань останнього передматчевого", txt)


# ---------- правила контор ----------
class BookRules(Base):
    def test_roles(self):
        self.assertEqual([V.book_role(b) for b in ("superbet.pl", "efortuna.pl", "pinnacle", "888sport")], ["main", "excluded", "reference", "other"])

    def test_efortuna_never_counts_for_clv(self):
        preds = self.pred(book="efortuna.pl")
        self.obs(1.80, START - 60, book="efortuna.pl")
        self.assertEqual(O.clv_detail(preds, O.read_obs(self.ob))[0]["status"], "BOOK_EXCLUDED")
        self.assertEqual(O.clv_pairs(preds, O.read_obs(self.ob)), [])
        self.assertEqual(O.link_diagnostics(preds, O.read_obs(self.ob)), {"BOOK_EXCLUDED": 1})

    def test_books_never_mixed(self):
        preds = self.pred()                                    # змагання: superbet.pl
        self.obs(1.50, START - 60, book="pinnacle")            # референс окремо
        self.obs(1.60, START - 90, book="efortuna.pl")
        self.assertEqual(O.clv_detail(preds, O.read_obs(self.ob))[0]["status"], "NO_BOOK")
        self.obs(1.85, START - 120, book="superbet.pl")
        d = O.clv_detail(preds, O.read_obs(self.ob))[0]
        self.assertEqual((d["status"], d["close"]), ("CONFIRMED", 1.85))      # береться лише superbet.pl, хоч інші конторі «пізніші»

    def test_pinnacle_reference_can_be_its_own_series(self):
        self.obs(1.9, START - 600, book="pinnacle")
        self.obs(1.8, START - 300, book="pinnacle")
        ser = O.series(O.read_obs(self.ob))
        self.assertEqual(len(ser), 1)
        self.assertEqual(list(ser)[0][1], "pinnacle")

    def test_default_book_of_new_competition_is_superbet(self):
        with mock.patch("itfbot.competition.COMP_LOG", self.cl + ".new"):
            import itfbot.competition as comp
            self.assertEqual(run_cli("comp-start", "--bankroll", "1000")[0], 0)
            self.assertEqual(comp.get_rules(comp.read_ledger())["book"], "superbet.pl")


# ---------- обидва боки, ML, лінії ----------
class SidesAndKeys(Base):
    def test_over_and_under_stored_separately(self):
        self.obs(1.80, START - 600, sel="under")
        self.obs(2.00, START - 600, sel="over")
        ser = O.series(O.read_obs(self.ob))
        self.assertEqual(sorted(k[4] for k in ser), ["over", "under"])

    def test_line_normalisation(self):
        self.assertEqual({V.norm_line(x) for x in ("17", 17, "17.0", 17.0, "17,0")}, {"17.0"})
        self.assertEqual((V.norm_line("16.5"), V.norm_line(""), V.norm_line("6-0"), V.norm_line(None)), ("16.5", "", "6-0", ""))
        self.obs(1.8, START - 100, line="17")
        self.obs(1.8, START - 90, line="17.0")
        self.assertEqual(len(O.series(O.read_obs(self.ob))), 1)

    def test_ml_series_belongs_to_player_regardless_of_argument_order(self):
        O.add_obs("Ann A", "Bea B", DAY, "x", "ML", "", "p1", 1.50, NOW, None, "t", self.ob, now=NOW + 1)           # на Ann
        O.add_obs("Bea B", "Ann A", DAY, "x", "ML", "", "p2", 1.55, NOW + 60, None, "t", self.ob, now=NOW + 61)    # теж на Ann (у зворотному порядку)
        O.add_obs("Bea B", "Ann A", DAY, "x", "ML", "", "p1", 2.60, NOW + 60, None, "t", self.ob, now=NOW + 61)    # на Bea
        ser = O.series(O.read_obs(self.ob))
        self.assertEqual(sorted(len(v) for v in ser.values()), [1, 2])
        self.assertEqual(sorted(o["odds"] for v in ser.values() for o in v if len(v) == 2), [1.5, 1.55])

    def test_identical_observation_not_stored_twice_but_changed_odds_is(self):
        for odds in (1.8, 1.8, 1.7):
            O.add_obs("Ann A", "Bea B", DAY, "x", "U", "16.5", "under", odds, NOW, None, "manual", self.ob, now=NOW + 1)
        self.assertEqual(len(O.read_obs(self.ob)), 2)


# ---------- _op_book_full ----------
class OpBookFull(unittest.TestCase):
    @staticmethod
    def px(p):
        return {"players": {"0": {"price": p, "active": True}}}

    def books(self, under, over):
        return {"b": {"markets": {"1": {"outcomes": {"u": self.px(under), "o": self.px(over)}}}}}

    def test_over_returned_and_two_tuple_wrapper_unchanged(self):
        mk = {"1": {"fam": "tot", "line": 16.5, "under": "u", "other": "o", "guessed": False}}
        under, ml, over = OP._op_book_full(mk, self.books(1.8, 2.0), "b")
        self.assertEqual((under, ml, over), ({16.5: 1.8}, None, {16.5: 2.0}))
        self.assertEqual(OP._op_book(mk, self.books(1.8, 2.0), "b"), ({16.5: 1.8}, None))
        self.assertIsNone(OP._op_book_full(mk, {}, "b"))


# ---------- CSV: старий і новий формат, шапка, UTC ----------
class CsvFormats(Base):
    NEW = OP.OP_LOG_COLS

    def write(self, path, header, rows):
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(header)
            for r in rows:
                w.writerow(r)

    def test_new_format_utc_start_over_and_draw(self):
        src = self.path("n.csv")
        t = "2026-01-05T10:50:03Z"
        self.write(src, self.NEW, [[t, "f1", "2026-01-05", "Ann A", "Bea B", "superbet.pl", "1.5", "2.6", "16.5@1.8 17@1.7", "16.5@2.0", "2026-01-05T11:00:00Z", "UNKNOWN"]])
        with mock.patch.object(O.time, "time", return_value=calendar.timegm(time.strptime("2026-01-05T10:51:00", "%Y-%m-%dT%H:%M:%S"))):
            added, dup, skipped = O.import_oddspapi(src, self.ob)
        self.assertEqual((added, dup, skipped), (5, 0, 0))
        obs = O.read_obs(self.ob)
        self.assertTrue(all(o["obs_ts"] == calendar.timegm(time.strptime("2026-01-05T10:50:03", "%Y-%m-%dT%H:%M:%S")) for o in obs))     # UTC, секунди
        self.assertTrue(all(o["start_ts"] == calendar.timegm(time.strptime("2026-01-05T11:00:00", "%Y-%m-%dT%H:%M:%S")) for o in obs))
        self.assertEqual(sorted((o["market"], o["line"], o["sel"]) for o in obs if o["market"] == "U"), [("U", "16.5", "over"), ("U", "16.5", "under"), ("U", "17.0", "under")])
        self.assertTrue(all(o.get("draw") == "UNKNOWN" for o in obs))

    def test_legacy_csv_still_imports(self):
        src = self.path("old.csv")
        self.write(src, self.NEW[:9], [["2026-01-05 10:00", "f1", "2026-01-05", "Ann A", "Bea B", "superbet.pl", "1.5", "2.6", "16.5@1.8"]])
        with mock.patch.object(O.time, "time", return_value=time.mktime(time.strptime("2026-01-05 12:00", "%Y-%m-%d %H:%M"))):
            self.assertEqual(O.import_oddspapi(src, self.ob), (3, 0, 0))
        self.assertTrue(all(o["start_ts"] is None and "draw" not in o for o in O.read_obs(self.ob)))

    def test_every_rejected_row_is_counted_with_reason(self):
        src = self.path("bad.csv")
        self.write(src, self.NEW, [["2099-01-05T10:00:00Z", "f", "2099-01-05", "A A", "B B", "b", "", "", "16.5@1.8", "", "", ""],      # майбутнє
                                   ["xx", "f", "2026-01-05", "A A", "B B", "b", "1.5", "", "", "", "", ""],                                 # нерозбірливий час
                                   ["2026-01-05T10:00:00Z", "f", "", "A A", "B B", "b", "1.5", "", "", "", "", ""],                          # без дня
                                   ["2026-01-05T10:00:00Z", "f", "2026-01-05", "A A", "B B", "b", "", "", "16.5@0.5 junk", "", "", ""]])      # кеф ≤1 і сміття
        with mock.patch.object(O.time, "time", return_value=calendar.timegm(time.strptime("2026-01-05T12:00:00", "%Y-%m-%dT%H:%M:%S"))):
            added, dup, skipped = O.import_oddspapi(src, self.ob)
        self.assertEqual((added, dup, skipped), (0, 0, 5))
        self.assertEqual(sum(O.LAST_IMPORT.values()), 5)
        self.assertEqual(len(O.LAST_IMPORT), 5)

    def test_reimport_idempotent_new_format(self):
        src = self.path("n.csv")
        self.write(src, self.NEW, [["2026-01-05T10:50:03Z", "f1", "2026-01-05", "Ann A", "Bea B", "superbet.pl", "1.5", "2.6", "16.5@1.8", "16.5@2.0", "2026-01-05T11:00:00Z", "UNKNOWN"]])
        with mock.patch.object(O.time, "time", return_value=calendar.timegm(time.strptime("2026-01-05T10:51:00", "%Y-%m-%dT%H:%M:%S"))):
            a, b = O.import_oddspapi(src, self.ob), O.import_oddspapi(src, self.ob)
        self.assertEqual((a, b), ((4, 0, 0), (0, 4, 0)))

    def test_log_header_upgraded_in_place_old_rows_kept(self):
        log = self.path("log.csv")
        self.write(log, self.NEW[:9], [["2026-01-05 10:00", "f0", "2026-01-05", "Ann A", "Bea B", "superbet.pl", "1.5", "2.6", "16.5@1.8"]])
        g = {"fix": {"id": "f1", "day": datetime.date(2026, 1, 5).toordinal(), "p1": "Ann A", "p2": "Bea B", "ts": calendar.timegm(time.strptime("2026-01-05T11:00:00", "%Y-%m-%dT%H:%M:%S")),
                     "draw": "UNKNOWN"},
             "book": "superbet.pl", "ml_raw": (1.5, 2.6), "all": {16.5: 1.8}, "over": {16.5: 2.0}, "others": {},
             "rows": {"superbet.pl": ({16.5: 1.8}, (1.5, 2.6), {16.5: 2.0}), "efortuna.pl": ({19.5: 1.7}, (1.5, 2.6), {19.5: 2.1})},
             "refs": {"pinnacle": ({16.5: 1.75}, (1.45, 2.8), {16.5: 2.1})}}
        with mock.patch.object(OP, "OP_LOG", log):
            OP._op_log(g)
        with open(log, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(list(rows[0].keys()), self.NEW)
        self.assertEqual(rows[0]["fixture"], "f0")
        self.assertIn(rows[0]["start_utc"], (None, ""))        # у старого рядка нових колонок немає
        self.assertEqual([r["book"] for r in rows[1:]], ["superbet.pl", "efortuna.pl", "pinnacle"])
        main, ref = rows[1], rows[3]
        self.assertEqual((main["under_lines"], main["over_lines"], main["start_utc"], main["draw"]), ("16.5@1.8", "16.5@2", "2026-01-05T11:00:00Z", "UNKNOWN"))
        self.assertRegex(main["ts"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual((ref["odds1"], ref["under_lines"]), ("1.45", "16.5@1.75"))

    def test_foreign_header_file_is_moved_aside_not_destroyed(self):
        log = self.path("log2.csv")
        self.write(log, ["a", "b"], [["1", "2"]])
        with mock.patch.object(OP, "OP_LOG", log):
            self.assertTrue(OP._op_log_header())
        self.assertFalse(os.path.exists(log))
        self.assertTrue(any(n.startswith("log2.csv.") and n.endswith(".bak") for n in os.listdir(self.tmp)))


# ---------- ключ, доба, журнал ----------
class SecretsDayLedger(Base):
    def test_key_file_encodings(self):
        crlf = chr(13) + chr(10)
        for raw in (("TESTKEY-123" + crlf).encode("utf-16"), bytes([0xEF, 0xBB, 0xBF]) + ("TESTKEY-123" + crlf).encode("ascii"), b"TESTKEY-123", b'"TESTKEY-123"'):
            with open(self.path("k"), "wb") as f:
                f.write(raw)
            with mock.patch.object(OP, "OP_KEY_FILE", self.path("k")), mock.patch.dict(os.environ, {"ODDSPAPI_KEY": ""}):
                self.assertEqual(OP._op_key(), "TESTKEY-123")

    def test_fixture_day_is_utc(self):
        self.assertEqual(datetime.date.fromordinal(OP._op_day({"startTime": "2030-03-17T23:30:00.000Z"})).isoformat(), "2030-03-17")
        self.assertEqual(datetime.date.fromordinal(OP._op_day({"startTime": "2030-03-17T23:30:00+02:00"})).isoformat(), "2030-03-17")
        self.assertEqual(datetime.date.fromordinal(OP._op_day({"startTime": "2030-03-18T00:30:00+02:00"})).isoformat(), "2030-03-17")

    def test_ledger_timestamps_tolerance(self):
        C.append_record("result", {"pred": 1}, self.cl, now=NOW)
        C.append_record("result", {"pred": 2}, self.cl, now=NOW - 100)               # дрібний збій годинника: допустимо
        self.assertTrue(L.verify_ledger(L.read_ledger(self.cl))[0])
        C.append_record("result", {"pred": 3}, self.cl, now=NOW - 5000)              # запис заднім числом
        ok, msg = L.verify_ledger(L.read_ledger(self.cl))
        self.assertFalse(ok)
        self.assertIn("заднім числом", msg)

    def test_tail_truncation_is_still_not_detected(self):
        """Лишається відомим обмеженням: відрізаний хвіст ланцюг не виявляє (потрібен зовнішній якір головного хеша)."""
        self.pred()
        recs = L.read_ledger(self.cl)
        self.assertTrue(L.verify_ledger(recs[:-1])[0])


# ---------- межі Paper Trading: лише MAIN ----------
class DrawScope(Base):
    def test_classification_is_positive_only(self):
        self.assertEqual(S.classify_draw(None, "Brisbane", "ITF Women")[0], "UNKNOWN")               # відсутність ознаки ≠ основна сітка
        self.assertEqual(S.classify_draw(None, "W35 Brisbane Qualification")[0], "QUALIFYING")
        self.assertEqual(S.classify_draw(None, "Qualifying")[0], "QUALIFYING")
        self.assertEqual(S.classify_draw(True)[0], "QUALIFYING")
        self.assertEqual(S.classify_draw(False)[0], "MAIN")
        self.assertEqual(S.classify_draw(True, "Main draw")[0], "QUALIFYING")
        self.assertEqual(S.parse_draw("Main"), "MAIN")
        self.assertEqual((S.parse_draw(None), S.parse_draw("xxx")), ("UNKNOWN", "UNKNOWN"))
        self.assertFalse(S.in_paper_scope("UNKNOWN") or S.in_paper_scope("QUALIFYING"))

    def test_only_main_recorded(self):
        for d in ("QUALIFYING", "UNKNOWN"):
            with self.assertRaises(ValueError):
                self.pred(draw=d)
        self.assertEqual(len([r for r in C.read_ledger(self.cl) if r["type"] == "pred"]), 0)
        p = self.pred(draw="MAIN")
        self.assertEqual(p[0]["draw"], "MAIN")

    def test_legacy_journal_without_draw_still_reads_and_reports(self):
        p = self.pred()                                       # draw не передано: як у старих журналах
        self.assertNotIn("draw", p[0])
        txt = C.render_report(C.read_ledger(self.cl))
        self.assertIn("Клас сітки (матчів): не записано (старий журнал): 1", txt)
        self.assertIn("MAIN", txt)

    def test_oddspapi_fixture_without_flag_is_unknown(self):
        f = {"fixtureId": "1", "categoryName": "ITF Women", "tournamentName": "Brisbane", "participant1Name": "Ann A", "participant2Name": "Bea B",
             "startTime": "2030-03-17T09:00:00.000Z"}
        self.assertEqual(S.classify_draw(None, f["tournamentName"], f["categoryName"])[0], "UNKNOWN")


class DrawScopeCli(ModelCase):
    def setUp(self):
        self.log = C.COMP_LOG
        if os.path.exists(self.log):
            os.remove(self.log)
        self.assertEqual(run_cli("comp-start", "--bankroll", "1000")[0], 0)
        if os.path.exists(O.ODDS_BOOK):
            os.remove(O.ODDS_BOOK)
        self.start_iso = future_iso()
        t, st = time.time(), calendar.timegm(time.strptime(self.start_iso, "%Y-%m-%dT%H:%M:%S"))
        O.add_obs(FAV_A, FAV_B, self.start_iso[:10], "superbet.pl", "U", "17.5", "under", 2.0, t - 60, st, "oddspapi", now=t - 59)      # кеф Superbet у книзі

    def n_preds(self):
        return len([r for r in C.read_ledger(self.log) if r["type"] == "pred"])

    def test_comp_decide_requires_explicit_main(self):
        args = ("comp-decide", FAV_A, FAV_B, "--surface", "Hard", "--lines", "17.5=2.0", "--odds-age-min", "1", "--start", self.start_iso, "--level", "25")
        code, out, _ = run_cli(*args)
        self.assertEqual(code, 0)
        self.assertIn("Не записано: клас сітки UNKNOWN", out)
        self.assertEqual(self.n_preds(), 0)
        code, out, _ = run_cli(*args, "--draw", "qualifying")
        self.assertIn("клас сітки QUALIFYING", out)
        self.assertEqual(self.n_preds(), 0)
        self.assertEqual(run_cli(*args, "--draw", "main")[0], 0)
        self.assertGreater(self.n_preds(), 0)
        self.assertEqual(C.read_ledger(self.log)[-1]["data"]["draw"], "MAIN")

    def test_comp_add_requires_main(self):
        args = ("comp-add", FAV_A, FAV_B, "--model", "rival", "--market", "u16.5", "--p", "0.6", "--odds", "2.0", "--odds-age-min", "1", "--start", future_iso(), "--allow-manual-odds")
        code, _, err = run_cli(*args)
        self.assertNotEqual(code, 0)
        self.assertIn("клас сітки UNKNOWN", err)
        self.assertEqual(run_cli(*args, "--draw", "main")[0], 0)
        self.assertEqual(self.n_preds(), 1)


if __name__ == "__main__":
    unittest.main()

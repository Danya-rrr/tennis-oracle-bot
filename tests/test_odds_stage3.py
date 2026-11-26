"""D12, D13, D14 і імпорт закриття з історії провайдера (docs/ODDS_INFRASTRUCTURE_FIX_REPORT.md, частина 2).

Усі дані ШТУЧНІ (тестові): вигадані гравчині, fixtureId, кефи й відповіді API. Мережа не використовується.
"""
import calendar, json, os, time, unittest
from unittest import mock

from helpers import FAV_A, FAV_B, ModelCase, TmpCase, future_iso, run_cli
from itfbot import clv as V, competition as C, ledger as L, oddsbook as O, oddshist as H

RULES = {"name": "t", "initial_bankroll": 1000.0, "book": "superbet.pl", "tax": 0.12, "push_refund": "after_tax", "from": "", "to": ""}
NOW = 1_900_000_000.0
START = NOW + 7200
DAY = "2030-03-17"
MK = {"500": {"fam": "tot", "line": 16.5, "under": "10", "other": "11", "guessed": False, "handicap": 16.5},
      "501": {"fam": "tot", "line": 17.5, "under": "20", "other": "21", "guessed": False},
      "502": {"fam": "tot", "line": 18.5, "under": "30", "other": "31", "guessed": True},
      "121": {"fam": "ml", "o1": "1", "o2": "2"}}


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(ts))


def series_node(points):
    return {"players": {"0": [{"createdAt": iso(t), "price": p, "limit": 25.0, "active": act, "exchangeMeta": None} for t, p, act in points]}}


def payload(fid, books):
    return {"fixtureId": fid, "bookmakers": {b: {"markets": m} for b, m in books.items()}}


def mkt(key="16.5", odds=2.0, stake=20.0):
    return {"kind": "U", "key": key, "odds": odds, "p_win": 0.6, "p_push": 0.0, "ev": 0.1, "ev_low": 0.0, "stake": stake, "reasons": [], "odds_source": "book"}


class Base(TmpCase):
    def setUp(self):
        super().setUp()
        self.cl, self.ob = self.path("c.jsonl"), self.path("ob.jsonl")
        C.append_record("start", dict(RULES), self.cl, now=NOW - 1000)

    def pred(self, **kw):
        C.record_prediction("m", "Ann A", "Bea B", DAY, START, [mkt()], "Ann A", 25, now=NOW, path=self.cl, odds_age_s=60, **kw)
        return C.build_view(C.read_ledger(self.cl))[1]

    def obs(self, odds, ts, line="16.5", sel="under", market="U", rec=None, start=START, book="superbet.pl", source="oddspapi", fid="fx1", day=DAY):
        return O.add_obs("Ann A", "Bea B", day, book, market, line, sel, odds, ts, start, source, self.ob, now=rec if rec is not None else ts + 1, fixture_id=fid)


# ---------- імпорт закриття з історії ----------
class HistImport(Base):
    def setUp(self):
        super().setUp()
        self.obs(1.90, START - 7000)                                   # опитування дало імена, старт і fixture_id

    def imp(self, bk, **kw):
        return H.import_payload(payload("fx1", bk), "fx1", self.ob, MK, now=START + 86400, **kw)

    def sbk(self, pts_under, pts_over=None, line_mid="500", under="10", over="11"):
        m = {line_mid: {"outcomes": {under: series_node(pts_under)}}}
        if pts_over:
            m[line_mid]["outcomes"][over] = series_node(pts_over)
        return {"superbet.pl": m}

    def test_inplay_dropped_only_prematch_imported_and_closing_is_price_in_force(self):
        preds = self.pred()
        books = self.sbk([(START - 7200, 1.95, True), (START - 2400, 1.85, True), (START + 30, 9.0, True), (START + 90, 12.0, True)])
        added, dup, st = self.imp(books)
        self.assertEqual(added, 2)
        self.assertEqual(st["після старту (відкинуто, in-play)"], 2)
        hist = [o for o in O.read_obs(self.ob) if o["source"] == "oddspapi_hist"]
        self.assertTrue(all(o["obs_ts"] <= START for o in hist))
        self.assertEqual(sorted(o["odds"] for o in hist), [1.85, 1.95])
        d = O.clv_detail(preds, O.read_obs(self.ob))[0]
        # остання зміна була за 40 хв до старту, але ціна діяла до старту (змін не було): це й є закриття
        self.assertEqual((d["status"], d["close"]), ("CONFIRMED", 1.85))
        self.assertAlmostEqual(d["clv"], 2.0 / 1.85 - 1)

    def test_suspension_before_start_limits_validity(self):
        preds = self.pred()
        books = self.sbk([(START - 7200, 1.95, True), (START - 2400, 1.85, True), (START - 2000, 1.85, False)])
        self.imp(books)
        d = O.clv_detail(preds, O.read_obs(self.ob))[0]
        self.assertEqual((d["status"], d["gap_s"]), ("LAST_PREMATCH_UNCONFIRMED", 2000))      # ціна діяла лише до зняття ринку
        self.assertEqual(O.clv_detail(preds, O.read_obs(self.ob), max_gap_s=2500)[0]["status"], "CONFIRMED")

    def test_over_under_pinnacle_and_superbet_stay_separate(self):
        under = [(START - 3000, 1.80, True)]
        over = [(START - 3000, 2.05, True)]
        pin = {"500": {"outcomes": {"10": series_node([(START - 3000, 1.70, True)]), "11": series_node([(START - 3000, 2.20, True)])}}}
        books = {"superbet.pl": {"500": {"outcomes": {"10": series_node(under), "11": series_node(over)}}}, "pinnacle": pin}
        self.imp(books)
        keys = {(o["book"], o["sel"]): o["odds"] for o in O.read_obs(self.ob) if o["source"] == "oddspapi_hist"}
        self.assertEqual(keys, {("superbet.pl", "under"): 1.80, ("superbet.pl", "over"): 2.05, ("pinnacle", "under"): 1.70, ("pinnacle", "over"): 2.20})
        preds = self.pred()
        self.assertEqual(O.clv_detail(preds, O.read_obs(self.ob))[0]["close"], 1.80)          # CLV superbet не бачить ціну Pinnacle

    def test_efortuna_not_imported(self):
        books = dict(self.sbk([(START - 3000, 1.8, True)]), **{"efortuna.pl": {"500": {"outcomes": {"10": series_node([(START - 100, 1.5, True)])}}}})
        _, _, st = self.imp(books, books=("superbet.pl", "efortuna.pl"))
        self.assertEqual(st["контора виключена: efortuna.pl"], 1)
        self.assertNotIn("efortuna.pl", {o["book"] for o in O.read_obs(self.ob)})

    def test_lines_filter_and_unverified_direction_skipped(self):
        books = {"superbet.pl": {"500": {"outcomes": {"10": series_node([(START - 900, 1.8, True)])}},
                                 "501": {"outcomes": {"20": series_node([(START - 900, 1.5, True)])}},
                                 "502": {"outcomes": {"30": series_node([(START - 900, 1.3, True)])}}}}
        _, _, st = self.imp(books, lines={"16.5", "18.5"})
        lines = {o["line"] for o in O.read_obs(self.ob) if o["source"] == "oddspapi_hist"}
        self.assertEqual(lines, {"16.5"})                                                      # 17.5 не потрібна, 18.5 без підтвердженого напрямку
        self.assertEqual(st["напрямок виходу не підтверджено"], 1)

    def test_reimport_idempotent(self):
        books = self.sbk([(START - 3000, 1.8, True)], [(START - 3000, 2.0, True)])
        a = self.imp(books)
        b = self.imp(books)
        self.assertEqual((a[0], a[1], b[0], b[1]), (2, 0, 0, 2))

    def test_wrong_fixture_rejected_and_unknown_fixture_rejected(self):
        books = self.sbk([(START - 3000, 1.8, True)])
        with self.assertRaisesRegex(ValueError, "не належить цьому матчу"):
            H.import_payload(payload("OTHER", books), "fx1", self.ob, MK, now=START + 5)
        with self.assertRaisesRegex(ValueError, "немає в книзі"):
            H.import_payload(payload("fx9", books), "fx9", self.ob, MK, now=START + 5)
        self.assertEqual(len([o for o in O.read_obs(self.ob) if o["source"] == "oddspapi_hist"]), 0)

    def test_ml_follows_source_order_and_dry_writes_nothing(self):
        books = {"superbet.pl": {"121": {"outcomes": {"1": series_node([(START - 3000, 1.40, True)]), "2": series_node([(START - 3000, 3.10, True)])}}}}
        added, _, _ = self.imp(books, dry=True)
        self.assertEqual((added, len([o for o in O.read_obs(self.ob) if o["source"] == "oddspapi_hist"])), (2, 0))
        self.imp(books)
        ml = {(o["sel"], o["odds"]) for o in O.read_obs(self.ob) if o["market"] == "ML"}
        self.assertEqual(ml, {("p1", 1.40), ("p2", 3.10)})

    def test_record_after_match_is_ok_for_history_but_not_for_polling(self):
        preds = self.pred()
        self.imp(self.sbk([(START - 600, 1.8, True)]))                                          # записано через добу після матчу, час задає провайдер
        self.assertEqual(O.clv_detail(preds, O.read_obs(self.ob))[0]["status"], "CONFIRMED")
        ob2 = self.path("ob2.jsonl")                                                           # той самий запис, але як спостереження нашого опитування
        O.add_obs("Ann A", "Bea B", DAY, "superbet.pl", "U", "16.5", "under", 1.8, START - 600, START, "oddspapi", ob2, now=START + 86400, fixture_id="fx1")
        self.assertEqual(O.clv_detail(preds, O.read_obs(ob2))[0]["status"], "LATE_RECORDED")

    def test_command_without_fetch_requests_nothing_and_file_needs_fixture(self):
        self.pred()
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("мережа")):
            code, out, err = run_cli("odds-hist-import")
        self.assertEqual(code, 0, err)
        self.assertIn("Немає завершених матчів", out)                                          # матч прогнозу ще попереду: нічого й не планується
        code, out, err = run_cli("odds-hist-import", "--file", self.path("x.json"))
        self.assertNotEqual(code, 0)


class HistImportCli(TmpCase):
    def test_file_import_through_command(self):
        t0 = time.time() - 86400                                                              # матч учора: усі часи в минулому відносно годинника
        start = t0 + 7200
        O.add_obs("Ann A", "Bea B", "2026-01-05", "superbet.pl", "U", "16.5", "under", 1.9, t0, start, "oddspapi", now=t0 + 1, fixture_id="fx1")
        with open(self.path("cat.json"), "w", encoding="utf-8") as f:
            json.dump([{"marketId": 500, "marketName": "Total Games", "handicap": 16.5, "outcomes": [{"outcomeId": 10, "outcomeName": "Under"}, {"outcomeId": 11, "outcomeName": "Over"}]}], f)
        with open(self.path("resp.json"), "w", encoding="utf-8") as f:
            json.dump(payload("fx1", {"superbet.pl": {"500": {"outcomes": {"10": series_node([(start - 3000, 1.8, True)]), "11": series_node([(start - 3000, 2.0, True)])}}}}), f)
        from itfbot.integrations import oddspapi as OP
        os.replace(self.path("cat.json"), OP.OP_MARKETS_FILE)
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("мережа")):
            code, out, err = run_cli("odds-hist-import", "--file", self.path("resp.json"), "--fixture", "fx1", "--lines", "16.5")
        self.assertEqual(code, 0, err)
        self.assertIn("додано 2", out)
        self.assertEqual(len([o for o in O.read_obs() if o["source"] == "oddspapi_hist"]), 2)

    def test_plan_without_fetch_lists_finished_matches_and_requests_nothing(self):
        t0 = time.time() - 86400
        C.append_record("start", dict(RULES), now=t0 - 10)
        O.add_obs("Ann A", "Bea B", "2026-01-05", "superbet.pl", "U", "16.5", "under", 1.9, t0, t0 + 7200, "oddspapi", now=t0 + 1, fixture_id="fx1")
        C.record_prediction("m", "Ann A", "Bea B", "2026-01-05", t0 + 7200, [mkt()], "Ann A", 25, now=t0 + 5, odds_age_s=60)
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("мережа")):
            code, out, err = run_cli("odds-hist-import")
        self.assertEqual(code, 0, err)
        self.assertIn("fixture fx1", out)
        self.assertIn("Нічого не запитано", out)


# ---------- D12: кеф рішення з книги ----------
class DecisionOdds(Base):
    T = NOW + 100                                   # момент рішення

    def get(self, **kw):
        return O.decision_odds(O.read_obs(self.ob), O.make_match_key("Ann A", "Bea B", DAY), kw.pop("book", "superbet.pl"), kw.pop("line", "16.5"), kw.pop("now", self.T), **kw)

    def test_ok_picks_latest_machine_observation(self):
        self.obs(1.90, NOW - 200)
        self.obs(1.85, NOW + 50)
        rec, code = self.get(start_ts=START)
        self.assertEqual((code, rec["odds"]), ("OK", 1.85))
        self.assertEqual(self.get(line="16.50")[1], "OK")                                      # канонічна лінія

    def test_stale_no_obs_and_wrong_book_never_substituted(self):
        self.obs(1.85, NOW - 3600)
        self.assertEqual(self.get()[1], "STALE")
        self.assertEqual(self.get(book="pinnacle")[1], "NO_OBS")
        self.assertEqual(self.get(line="17.5")[1], "NO_OBS")

    def test_manual_entries_are_not_machine_source(self):
        self.obs(1.85, NOW + 50, source="manual")
        self.assertEqual(self.get()[1], "NOT_MACHINE_SOURCE")

    def test_observation_recorded_after_decision_or_from_history_not_used(self):
        self.obs(1.85, NOW + 50, rec=NOW + 5000)
        self.assertEqual(self.get()[1], "NO_OBS")
        self.obs(1.70, NOW + 60, source="oddspapi_hist")
        self.assertEqual(self.get()[1], "NOT_MACHINE_SOURCE")                                  # історія постфактум для рішення не годиться

    def test_ambiguity_same_timestamp_different_odds(self):
        self.obs(1.85, NOW + 50)
        self.obs(1.95, NOW + 50)
        self.assertEqual(self.get()[1], "AMBIGUOUS_ODDS")

    def test_ambiguity_two_fixtures_for_one_name_pair(self):
        self.obs(1.85, NOW + 50, fid="fxA")
        self.obs(1.85, NOW + 51, fid="fxB", line="17.5")
        self.assertEqual(self.get()[1], "AMBIGUOUS_FIXTURE")

    def test_start_mismatch(self):
        self.obs(1.85, NOW + 50)
        self.assertEqual(self.get(start_ts=START + 7200)[1], "START_MISMATCH")
        self.assertEqual(self.get(start_ts=START + 600)[1], "OK")


class DecisionOddsCli(ModelCase):
    def setUp(self):
        self.log = C.COMP_LOG
        for f in (self.log, O.ODDS_BOOK):
            if os.path.exists(f):
                os.remove(f)
        self.assertEqual(run_cli("comp-start", "--bankroll", "1000")[0], 0)
        self.start_iso = future_iso()
        self.start_ts = calendar.timegm(time.strptime(self.start_iso, "%Y-%m-%dT%H:%M:%S"))
        self.day = self.start_iso[:10]

    def decide(self, *extra):
        return run_cli("comp-decide", "--draw", "main", FAV_A, FAV_B, "--surface", "Hard", "--lines", "17.5=2.0", "--odds-age-min", "1", "--start", self.start_iso, "--level", "25", *extra)

    def preds(self):
        return [r["data"] for r in C.read_ledger(self.log) if r["type"] == "pred"]

    def book_obs(self, odds=2.2, age=60, **kw):
        t = time.time()
        return O.add_obs(FAV_A, FAV_B, self.day, "superbet.pl", "U", "17.5", "under", odds, t - age, self.start_ts, "oddspapi", now=t - age + 1, fixture_id="fx7", **kw)

    def test_book_odds_replace_typed_and_are_marked(self):
        self.book_obs(2.2)
        code, out, err = self.decide()
        self.assertEqual(code, 0, err)
        self.assertIn("з книги кефів", out)
        self.assertIn("розбіжності", out)
        p = [x for x in self.preds() if x["key"] == "17.5"][0]
        self.assertEqual((p["odds"], p["odds_source"], p["fixture_id"]), (2.2, "book", "fx7"))
        self.assertIn("odds_obs_seq", p)
        self.assertLess(p["odds_age_s"], 3 * 60)                                               # вік береться зі спостереження, а не з введеного
        self.assertAlmostEqual(p["odds_ts"], p["odds_obs_ts"], delta=5)

    def test_no_book_data_skips_decision_by_default(self):
        code, out, err = self.decide()
        self.assertEqual(code, 0, err)
        self.assertIn("введений вручну", out)
        self.assertIn("Не записано", out)
        self.assertEqual(self.preds(), [])

    def test_no_book_data_manual_is_diagnostic_only_with_explicit_flag(self):
        code, out, err = self.decide("--allow-manual-odds")
        self.assertEqual(code, 0, err)
        p = [x for x in self.preds() if x["key"] == "17.5"][0]
        self.assertEqual((p["odds"], p["odds_source"], p["odds_book_note"], p["diagnostic"], p["stake"]), (2.0, "manual", "NO_OBS", True, 0.0))

    def test_stale_book_value_not_substituted(self):
        self.book_obs(2.2, age=3600)
        self.decide()
        self.assertEqual(self.preds(), [])                                                       # застарілий кеф Superbet: рішення пропущено, ручний не підставлено
        self.decide("--allow-manual-odds")
        p = [x for x in self.preds() if x["key"] == "17.5"][0]
        self.assertEqual((p["odds"], p["odds_source"], p["odds_book_note"], p["diagnostic"]), (2.0, "manual", "STALE", True))

    def test_require_book_odds_refuses_when_not_unambiguous(self):
        code, out, err = self.decide("--require-book-odds")
        self.assertEqual(code, 0, err)
        self.assertIn("Не записано", out)
        self.assertEqual(self.preds(), [])


# ---------- D13: скасовані матчі ----------
class Void(Base):
    def test_void_excluded_from_clv_but_kept_in_audit_and_report(self):
        self.pred()
        self.obs(1.8, START - 100)
        C.append_record("result", {"pred": 2, "void": True, "source": "manual", "close_odds": 1.7}, self.cl, now=START + 1)
        rules, preds = C.build_view(C.read_ledger(self.cl))
        obs = O.read_obs(self.ob)
        self.assertEqual(O.clv_pairs(preds, obs), [])
        d = O.clv_detail(preds, obs)
        self.assertEqual((len(d), d[0]["status"], d[0]["seq"]), (1, "VOID", 2))
        self.assertIsNone(C.summarize(preds, rules)["clv"])                                    # і ручне close_odds скасованого матчу не рахується
        txt = O.render_odds_report(obs, preds)
        self.assertIn("VOID (матч скасовано): виключено з CLV, лишається в аудиті: #2", txt)
        self.assertEqual(O.link_diagnostics(preds, obs), {"VOID": 1})

    def test_void_positions_excluded_from_clv_pairs(self):
        pos = [{"odds": "2.0", "close_odds": "1.8", "outcome": "V", "p1": "A", "p2": "B", "kind": "U", "key": "16.5"},
               {"odds": "2.0", "close_odds": "1.8", "outcome": "W", "p1": "A", "p2": "B", "kind": "U", "key": "16.5"}]
        self.assertEqual(len(O.clv_pairs([], [], pos)), 1)


# ---------- D14: fixture_id і перенесені матчі ----------
class Rescheduled(Base):
    def test_fixture_id_saved_from_csv_and_book(self):
        import csv
        src = self.path("o.csv")
        with open(src, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["ts", "fixture", "day", "p1", "p2", "book", "odds1", "odds2", "under_lines"])
            w.writerow(["2026-01-05 10:00", "fxCSV", "2026-01-05", "Ann A", "Bea B", "superbet.pl", "1.5", "2.6", "16.5@1.8"])
        with mock.patch.object(O.time, "time", return_value=time.mktime(time.strptime("2026-01-05 12:00", "%Y-%m-%d %H:%M"))):
            O.import_oddspapi(src, self.ob)
        self.assertEqual({o["fixture_id"] for o in O.read_obs(self.ob)}, {"fxCSV"})

    def test_moved_to_next_day_is_recognised_by_fixture_not_names(self):
        preds = self.pred()
        self.obs(1.80, START - 600)                                                            # до перенесення
        day2 = "2030-03-18"
        self.obs(1.60, START + 86400 - 600, start=START + 86400, day=day2)                     # джерело перенесло матч на добу пізніше
        d = O.clv_detail(preds, O.read_obs(self.ob))[0]
        self.assertEqual((d["status"], d["fixture_id"]), ("RESCHEDULED", "fx1"))
        self.assertAlmostEqual(d["new_start_ts"], START + 86400)
        self.assertEqual(O.clv_pairs(preds, O.read_obs(self.ob)), [])                          # закриття нового часу з прогнозом не порівнюється
        self.assertIn("RESCHEDULED (джерело перенесло матч): виключено з CLV", O.render_odds_report(O.read_obs(self.ob), preds))

    def test_small_start_shift_uses_earlier_start(self):
        preds = self.pred()
        self.obs(1.80, START - 3100, start=START - 1200)
        self.obs(1.40, START - 300, start=START - 1200)                                        # після зсунутого старту: in-play
        d = O.clv_detail(preds, O.read_obs(self.ob))[0]
        self.assertEqual((d["status"], d["n_after_start"], d["gap_s"]), ("LAST_PREMATCH_UNCONFIRMED", 1, 1900))
        self.obs(1.75, START - 1300, start=START - 1200)                                       # ближче до зсунутого старту: тепер підтверджено
        d = O.clv_detail(preds, O.read_obs(self.ob))[0]
        self.assertEqual((d["status"], d["close"]), ("CONFIRMED", 1.75))

    def test_same_match_under_other_day_label_is_merged(self):
        C.record_prediction("m", "Ann A", "Bea B", DAY, START, [dict(mkt(), fixture_id="fx1")], "Ann A", 25, now=NOW, path=self.cl, odds_age_s=60)
        preds = C.build_view(C.read_ledger(self.cl))[1]
        self.obs(1.80, START - 600, day="2030-03-16")                                          # той самий матч, інша мітка доби (зона/джерело), старт той самий
        d = O.clv_detail(preds, O.read_obs(self.ob))[0]
        self.assertEqual((d["status"], d["close"]), ("CONFIRMED", 1.80))

    def test_homonyms_are_ambiguous(self):
        self.obs(1.80, START - 600, fid="fxA")
        self.obs(1.82, START - 500, fid="fxB")
        preds = self.pred()
        d = O.clv_detail(preds, O.read_obs(self.ob))[0]
        self.assertEqual(d["status"], "AMBIGUOUS_FIXTURE")
        self.assertEqual(O.clv_pairs(preds, O.read_obs(self.ob)), [])

    def test_legacy_observations_without_fixture_id_still_link(self):
        preds = self.pred()
        O.add_obs("Ann A", "Bea B", DAY, "superbet.pl", "U", "16.5", "under", 1.8, START - 100, START, "oddspapi", self.ob, now=START - 90)
        self.assertEqual(O.clv_detail(preds, O.read_obs(self.ob))[0]["status"], "CONFIRMED")

    def test_prediction_stores_fixture_id_when_known(self):
        C.record_prediction("m", "Ann A", "Bea B", DAY, START, [dict(mkt(), fixture_id="fx1", odds_source="book")], "Ann A", 25, now=NOW, path=self.cl, odds_age_s=60)
        p = C.build_view(C.read_ledger(self.cl))[1][0]
        self.assertEqual((p["fixture_id"], p["odds_source"]), ("fx1", "book"))

# ---------- міграція старих журналів ----------
class Migration(Base):
    """Записи у форматі ДО v0.8.3: лінія «17» без нормалізації, без fixture_id/valid_until/draw, ML за порядком аргументів."""

    def old_obs(self, line, sel, odds, ts, market="U", p1="Ann A", p2="Bea B", book="superbet.pl"):
        d = {"match_key": C.make_match_key(p1, p2, DAY), "p1": p1, "p2": p2, "day": DAY, "book": book, "market": market, "line": line, "sel": sel,
             "odds": odds, "obs_ts": ts, "start_ts": None, "source": "oddspapi"}
        return L.append_record(self.ob, "odds", d, ts + 1)

    def test_old_book_series_merge_with_new_canonical_lines(self):
        self.old_obs("17", "under", 1.80, START - 3000)                                        # старий формат
        O.add_obs("Ann A", "Bea B", DAY, "superbet.pl", "U", "17.0", "under", 1.75, START - 600, START, "oddspapi", self.ob, now=START - 590)
        ser = O.series(O.read_obs(self.ob))
        self.assertEqual(len(ser), 1)                                                         # «17» і «17.0» тепер один ряд
        self.assertEqual([o["odds"] for o in list(ser.values())[0]], [1.80, 1.75])
        self.assertEqual(O.add_obs("Ann A", "Bea B", DAY, "superbet.pl", "U", "17", "under", 1.80, START - 3000, None, "oddspapi", self.ob, now=START - 2990), None)    # дубль старого запису

    def test_old_prediction_without_new_fields_links_to_old_observations(self):
        C.record_prediction("m", "Ann A", "Bea B", DAY, START, [mkt(key="17.0")], "Ann A", 25, now=NOW, path=self.cl, odds_age_s=60)
        preds = C.build_view(C.read_ledger(self.cl))[1]
        self.old_obs("17", "under", 1.80, START - 300)
        self.assertEqual(O.clv_detail(preds, O.read_obs(self.ob))[0]["status"], "CONFIRMED")                   # старий запис без start_ts, але до старту й записаний до нього
        self.assertNotIn("fixture_id", preds[0])

    def test_old_ml_orientation_reads_by_player(self):
        self.old_obs("", "p1", 1.50, NOW, market="ML", p1="Ann A", p2="Bea B")
        self.old_obs("", "p1", 2.60, NOW + 60, market="ML", p1="Bea B", p2="Ann A")
        self.assertEqual(len(O.series(O.read_obs(self.ob))), 2)                                # раніше зливались в один ряд

    def test_old_book_without_fixture_id_cannot_be_hist_imported_but_fails_cleanly(self):
        self.old_obs("16.5", "under", 1.80, START - 300)
        with self.assertRaisesRegex(ValueError, "немає в книзі кефів"):
            H.import_payload(payload("fx1", {}), "fx1", self.ob, MK, now=START + 1)
        self.assertEqual(O.decision_odds(O.read_obs(self.ob), C.make_match_key("Ann A", "Bea B", DAY), "superbet.pl", "16.5", START - 200)[1], "OK")

    def test_old_ledgers_get_anchored_and_verified_without_rewriting(self):
        self.pred()
        before = open(self.cl, "rb").read()
        from itfbot import anchor as A
        rec, _ = A.make("competition", self.cl)
        self.assertEqual(open(self.cl, "rb").read(), before)                                   # якір журнал не змінює
        self.assertTrue(A.verify("competition", C.read_ledger(self.cl), [rec])[0])


if __name__ == "__main__":
    unittest.main()

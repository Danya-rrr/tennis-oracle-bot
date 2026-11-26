"""Крок 5 (план §3.4, §3.7, §3.8, §3.9a, §3.9b, §4.2, §4.3; §6 test_tracka.py, перелік [П] етапу A): qa-collect, qa-settle,
qa-verify. Лише синтетика в ізоляції; мережа — лише netfake; експеримент — у тимчасовій теці тесту."""
import calendar, contextlib, csv, datetime, io, json, os, shutil, tempfile, time, unittest
from unittest import mock

import helpers
from helpers import FAV_A, FAV_B, Sandbox, make_rows, write_db
from itfbot import b5, expguard as G, model, modelreg as R, provenance as P, tracka as T

NAMES = [FAV_A, FAV_B, "PlayerCa2 Surname2", "PlayerDa3 Surname3", "PlayerEa4 Surname4", "PlayerFa5 Surname5"]
CSV_COLS = ["tourney_id", "tourney_name", "surface", "draw_size", "tourney_level", "tourney_date", "winner_name", "loser_name",
            "score", "best_of", "round"]
_TEMPLATE = {}


def quiet(fn, *a, **k):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a, **k)


def iso(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fixture(fid, p1, p2, start, tname="W35 Heraklion", sid=0):
    return {"fixtureId": fid, "participant1Name": p1, "participant2Name": p2, "startTime": iso(start), "statusId": sid,
            "categoryName": "ITF Women", "tournamentName": tname, "tournamentId": 7, "hasOdds": True,
            "trueStartTime": None, "trueEndTime": None, "externalProviders": {"flashscoreId": "fs" + fid}}


def template():
    """Один раз: синтетична база (+ матч сьогодні для сторожа in_training), робоча модель."""
    if "dir" not in _TEMPLATE:
        d = tempfile.mkdtemp(prefix="tracka_tpl_")
        with Sandbox(d):
            write_db(os.path.join(d, "data"), make_rows())
            today = datetime.date.today()
            mon = today - datetime.timedelta(days=today.weekday())
            with open(os.path.join(d, "data", "wta_matches_cp_recent.csv"), "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, CSV_COLS)
                w.writeheader()
                w.writerow({"tourney_id": "RECENT", "tourney_name": "W35 Heraklion", "surface": "Hard", "draw_size": "32",
                            "tourney_level": "35", "tourney_date": mon.strftime("%Y%m%d"), "winner_name": NAMES[4],
                            "loser_name": NAMES[5], "score": "6-2 6-3", "best_of": "3", "round": "R32"})
            quiet(model.build, 64.0, 0.75)
        _TEMPLATE["dir"] = d
    return _TEMPLATE["dir"]


def tearDownModule():
    if "dir" in _TEMPLATE:
        shutil.rmtree(_TEMPLATE["dir"], ignore_errors=True)


class TrackaCase(helpers.TmpCase):
    def setUp(self):
        super().setUp()
        tpl = template()
        for n in os.listdir(tpl):
            s, d = os.path.join(tpl, n), self.path(n)
            if os.path.isdir(s):
                shutil.copytree(s, d, dirs_exist_ok=True)
            else:
                shutil.copy(s, d)
        self.now = time.time()
        self.t0 = self._monday()

    def _monday(self):
        d = datetime.datetime.now(datetime.timezone.utc).date()
        d -= datetime.timedelta(days=d.weekday())
        return d.strftime("%Y-%m-%dT00:00:00Z")

    def start(self, weekly=True, m0=True):
        if m0:
            R.register_existing("M0", m0=True)
        if weekly:
            quiet(R.build_version, "M1.t")
        G.start(self.t0, "a" * 64, "тест")
        time.sleep(0.01)
        self.now = time.time()                       # запуск після реєстрації версії (§3.4 п. 5: registered_at < початок запуску)

    def fx(self):
        s = self.now + 5 * 3600
        return [fixture("f1", NAMES[0], NAMES[1], s), fixture("f2", NAMES[2], NAMES[3], s + 600, tname="Monastir"),
                fixture("f3", NAMES[4], NAMES[5], s + 1200), fixture("dbl", "A / B", "C / D", s),
                dict(fixture("men", NAMES[2], NAMES[3], s), categoryName="ATP")]

    def journal_types(self):
        recs, _ = G.read_journal()
        return [r["type"] for r in recs]

    def import_result(self, fname, rows):
        """Імпорт результатів так само, як це робить щоденний імпорт: import_scope (запис imports_log і визнаний відбиток)."""
        with G.import_scope("test-import") as ctx:
            p = self.path("data", fname)
            with open(p, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, CSV_COLS)
                w.writeheader()
                w.writerows(rows)
            G.register_new_file(ctx, p, len(rows))


def res_row(w, l, day, score="6-4 6-3", rd="R32", tname="W35 Heraklion"):
    return {"tourney_id": "", "tourney_name": tname, "surface": "Hard", "draw_size": "32", "tourney_level": "35",
            "tourney_date": day.strftime("%Y%m%d"), "winner_name": w, "loser_name": l, "score": score, "best_of": "3", "round": rd}


class CollectTests(TrackaCase):
    def test_collect_writes_schema2_predictions_with_inputs_t2_dist(self):
        self.start()
        s = T.collect(now=self.now, fixtures=self.fx())
        self.assertEqual(s["counts"]["predictions_written"], 3)
        self.assertEqual(s["counts"]["excluded_doubles"], 1)
        v = T.journal_view()
        p = v["preds"]["A-f1"]
        self.assertEqual(p["schema"], 2)
        for k in ("model_label", "model_sha256", "model_registered_at", "code_manifest_sha256", "code_sha256", "aliases_sha256",
                  "identity_log_sha256", "identity_log_last_seq", "freeze", "experiment", "runtime", "protocol_sha256",
                  "data_fingerprint_sha256"):
            self.assertIn(k, p["inputs"])
        self.assertEqual(p["inputs"]["model_label"], "M1.t")
        m = p["model"]
        side, tp = __import__("itfbot.qstats", fromlist=["x"]).t2_orient(m["p1_win"])
        self.assertEqual((m["t2_fav"], m["t2_p"]), (side, tp))
        self.assertIn(m["fav"], (p["p1"], p["p2"]))                       # поля Core незмінні
        self.assertAlmostEqual(sum(m["dist_T"].values()), 1.0, delta=1e-9)
        for L in (13.5, 14.5, 15.5, 16.5, 17.5, 18.5):
            if L not in m["lm_used"]:
                self.assertAlmostEqual(sum(v_ for t, v_ in m["dist_T"].items() if int(t) < L), m["p_under"][f"{L:g}"], delta=1e-12)
        self.assertEqual(p["shadow"]["status"], "ok")
        self.assertEqual((p["shadow"]["t2_fav"], p["shadow"]["t2_p"]), __import__("itfbot.qstats", fromlist=["x"]).t2_orient(p["shadow"]["p1_win"]))
        self.assertEqual(p["week"], 1)
        self.assertLess(p["_ts"], p["start_ts"])
        self.assertIn("collect_run", self.journal_types())

    def test_in_training_sentinel(self):
        self.start()
        T.collect(now=self.now, fixtures=self.fx())
        v = T.journal_view()
        self.assertTrue(v["preds"]["A-f3"]["in_training"])                # пара вже є у знімку даних версії
        self.assertFalse(v["preds"]["A-f1"]["in_training"])

    def test_repeat_run_does_not_duplicate(self):
        self.start()
        T.collect(now=self.now, fixtures=self.fx())
        s = T.collect(now=self.now + 60, fixtures=self.fx())
        self.assertEqual(s["counts"].get("predictions_written", 0), 0)
        self.assertEqual(s["counts"]["already_recorded"], 3)

    def test_only_before_start(self):
        self.start()
        fx = [fixture("past", NAMES[0], NAMES[1], self.now - 60)]
        s = T.collect(now=self.now, fixtures=fx)
        self.assertEqual(s["counts"].get("predictions_written", 0), 0)

    def test_refusals_state_registry_freshness_shadow(self):
        before = None
        with self.assertRaises(G.ExperimentGuard):                       # INACTIVE
            T.collect(now=self.now, fixtures=self.fx())
        self.assertFalse(os.path.exists(G.JOURNAL))
        self.start(weekly=False)                                         # L3: реєстр без щотижневої версії, model.json є
        self.assertTrue(os.path.exists(self.path("model.json")))
        n0 = len(self.journal_types())
        with self.assertRaises(G.ExperimentGuard) as cm:
            T.collect(now=self.now, fixtures=self.fx())
        self.assertIn("L3", str(cm.exception))
        self.assertEqual(len(self.journal_types()), n0)

    def test_stale_version_refused(self):
        self.start()
        with self.assertRaises(G.ExperimentGuard) as cm:
            T.collect(now=self.now + 9 * 86400, fixtures=self.fx())
        self.assertIn("8", str(cm.exception))

    def test_missing_shadow_refused(self):
        self.start(m0=False)
        with self.assertRaises(G.ExperimentGuard) as cm:
            T.collect(now=self.now, fixtures=self.fx())
        self.assertIn("M0", str(cm.exception))

    def test_version_sha_mismatch_refused(self):
        self.start()
        v = R.find("M1.t")
        with open(self.path(v["files"]["dq"]), "a", encoding="utf-8") as f:
            f.write(" ")
        with self.assertRaises(model.ModelIntegrityError):
            T.collect(now=self.now, fixtures=self.fx())

    def test_unauthorized_input_change_locks(self):
        self.start()
        with open(self.path("data", "wta_matches_qual_itf_2024.csv"), "a", encoding="utf-8") as f:
            f.write("\n")
        with self.assertRaises(G.ExperimentGuard):
            T.collect(now=self.now, fixtures=self.fx())
        self.assertEqual(G.state()["status"], "LOCKED")
        self.assertNotIn("prediction", self.journal_types())

    def test_paid_request_only_fixtures_through_quota(self):
        from netfake import FakeNet
        from itfbot.integrations import oddspapi as OP
        self.start()
        calls = []

        def h(url, data, headers):
            calls.append(url)
            if "/fixtures" in url:
                return self.fx()
            raise AssertionError(url)
        with mock.patch.dict(os.environ, {"ODDSPAPI_KEY": "testkey"}), FakeNet(h) as net:
            s = T.collect(now=self.now)
        self.assertEqual(s["requests"]["fixtures"], 1)
        self.assertEqual(len([u for u in calls if "/fixtures" in u]), 1)
        self.assertFalse(any("/odds" in u for u in calls))
        mon = OP._keys()[0]
        self.assertEqual(json.load(open(OP.OP_USAGE_FILE, encoding="utf-8")).get(mon), 1)        # рівно один платний запит в обліку квоти


class SettleTests(TrackaCase):
    def setUp(self):
        super().setUp()
        self.start()
        T.collect(now=self.now, fixtures=self.fx())
        self.S = datetime.datetime.fromtimestamp(self.now + 5 * 3600, datetime.timezone.utc).date()
        self.later = self.now + 5 * 3600 + 4 * 3600

    def test_fact_written_once_with_basis(self):
        self.import_result("wta_matches_fs_res1.csv", [res_row(NAMES[1], NAMES[0], self.S, score="7-6(3) 6-4")])
        c = T.settle(now=self.later)
        self.assertEqual(c.get("status_FACT"), 2)                     # f1 і f3 (f3 — матч зі знімка навчання, позначений in_training)
        self.assertTrue(T.journal_view()["preds"]["A-f3"]["in_training"])
        v = T.journal_view()
        f = v["facts"]["A-f1"]
        self.assertEqual((f["status"], f["winner_side"], f["total_games"], f["complete"]), ("FACT", "p2", 7 + 6 + 6 + 4, True))
        self.assertEqual(sorted(f["pair"]), sorted([b5.norm_name(NAMES[0]), b5.norm_name(NAMES[1])]))
        for k in ("rule", "window", "data_manifest_sha256", "candidates", "tournament_check", "flags"):
            self.assertIn(k, f["match_basis"])
        T.settle(now=self.later + 60)
        self.assertEqual(sum(1 for t in self.journal_types() if t == "fact"), 2)

    def test_not_found_status_recorded_once(self):
        T.settle(now=self.later)
        T.settle(now=self.later + 60)
        v = T.journal_view()
        self.assertEqual(v["settle"]["A-f2"]["status"], "NOT_FOUND")
        self.assertEqual(sum(1 for t in self.journal_types() if t == "settle_status"), 2)       # f1, f2 — по одному запису (f3 — FACT)

    def test_walkover(self):
        self.import_result("wta_matches_fs_wo.csv", [res_row(NAMES[0], NAMES[1], self.S, score="W/O")])
        T.settle(now=self.later)
        self.assertEqual(T.journal_view()["facts"]["A-f1"]["status"], "WALKOVER")

    def test_new_candidate_for_settled_fact_is_fact_changed_not_overwrite(self):
        self.import_result("wta_matches_fs_res1.csv", [res_row(NAMES[1], NAMES[0], self.S)])
        T.settle(now=self.later)
        f0 = T.journal_view()["facts"]["A-f1"]
        self.import_result("wta_matches_fs_res2.csv", [res_row(NAMES[1], NAMES[0], self.S, rd="R16")])     # інший раунд -> AMBIGUOUS
        T.settle(now=self.later + 60)
        v = T.journal_view()
        self.assertEqual(v["facts"]["A-f1"]["_seq"], f0["_seq"])          # факт не перезаписано
        self.assertEqual([c["pred_id"] for c in v["changes"]], ["A-f1"])
        recs, _ = G.read_journal()
        self.assertTrue(any(r["type"] == "boundary" and r["data"].get("cause") in ("fact_changed", "data_rewritten") for r in recs))

    def test_settle_refused_when_inputs_changed(self):
        with open(self.path("aliases.csv"), "w", encoding="utf-8") as f:
            f.write("x,y\n")
        with self.assertRaises(G.ExperimentGuard):
            T.settle(now=self.later)


class VerifyTests(TrackaCase):
    def test_verify_clean_and_detects_order_violation(self):
        self.start()
        T.collect(now=self.now, fixtures=self.fx())
        self.assertEqual(T.verify(), [])
        real = R.versions

        def later(*a, **k):
            return [dict(v, registered_at=iso(self.now + 10 * 86400)) for v in real(*a, **k)]
        with mock.patch.object(R, "versions", later):
            probs = T.verify()
        self.assertTrue(probs and all("registered_at" in p for p in probs))


CATALOG = [
    {"marketId": 121, "marketName": "Winner", "period": "result", "outcomes": [{"outcomeId": 121, "outcomeName": "1"}, {"outcomeId": 122, "outcomeName": "2"}]},
    {"marketId": 1010, "marketName": "Total Games", "period": "result", "marketType": "totals", "handicap": 16.5,
     "outcomes": [{"outcomeId": 1011, "outcomeName": "Under"}, {"outcomeId": 1012, "outcomeName": "Over"}]},
]


def _node(*pts):
    return {"players": {"0": [{"createdAt": iso(ts), "price": pr, "active": act} for ts, pr, act in pts]}}


class CloseTests(TrackaCase):
    def setUp(self):
        super().setUp()
        from itfbot.integrations import oddspapi as OP
        self.OP = OP
        self.start()
        T.collect(now=self.now, fixtures=self.fx())
        self.S = self.now + 5 * 3600
        with open(OP.OP_MARKETS_FILE, "w", encoding="utf-8") as f:
            json.dump(CATALOG, f)
        old = time.time() - 30 * 86400                                   # каталог старший за 7 діб — оновлювати заборонено
        os.utime(OP.OP_MARKETS_FILE, (old, old))
        self.cat_bytes, self.cat_mtime = open(OP.OP_MARKETS_FILE, "rb").read(), os.path.getmtime(OP.OP_MARKETS_FILE)
        S = self.S
        self.hist = {"fixtureId": "f1", "bookmakers": {"pinnacle": {"markets": {
            "121": {"outcomes": {"121": _node((S - 7200, 1.60, True), (S - 600, 1.50, True), (S + 600, 1.10, True)),
                                 "122": _node((S - 7200, 2.40, True), (S - 600, 2.70, True))}},
            "1010": {"outcomes": {"1011": _node((S - 3000, 1.90, True)), "1012": _node((S - 3000, 1.90, True))}}}}}}
        self.calls = []

    def h(self, url, data, headers):
        self.calls.append(url)
        if "/v4/historical-odds?" in url:
            if "fixtureId=f1" in url:
                return self.hist
            return dict(self.hist, fixtureId="other")                     # не той матч -> FETCH_ERROR
        raise AssertionError(url)

    def run_close(self, **kw):
        from netfake import FakeNet
        with mock.patch.dict(os.environ, {"ODDSPAPI_KEY": "testkey"}), FakeNet(self.h, account=None):
            return T.close(now=self.S + 3600, **kw)

    def test_close_ref_spec_no_paid_requests_catalog_untouched(self):
        usage_before = os.path.exists(self.OP.OP_USAGE_FILE) and open(self.OP.OP_USAGE_FILE, "rb").read()
        c = self.run_close()
        self.assertEqual((c.get("OK"), c.get("FETCH_ERROR")), (1, 2))
        self.assertTrue(all("/v4/historical-odds?" in u for u in self.calls))
        self.assertFalse(any("/markets" in u for u in self.calls))
        self.assertEqual(open(self.OP.OP_MARKETS_FILE, "rb").read(), self.cat_bytes)
        self.assertEqual(os.path.getmtime(self.OP.OP_MARKETS_FILE), self.cat_mtime)
        self.assertEqual(os.path.exists(self.OP.OP_USAGE_FILE) and open(self.OP.OP_USAGE_FILE, "rb").read(), usage_before)
        rec = T.journal_view()["closes"]["A-f1"]
        self.assertEqual(rec["markets_catalog"]["sha256"], P.sha256_bytes(self.cat_bytes))
        self.assertTrue(rec["markets_catalog"]["read_only"])
        w = rec["winner"]
        self.assertEqual((w["p1"]["odds"], w["p2"]["odds"]), (1.50, 2.70))           # in-play 1.10 відкинуто
        self.assertGreaterEqual(rec["stats"]["dropped_after_S"], 1)
        from itfbot.analysis import devig
        fa, fb, mg = devig(1.50, 2.70, "power")
        self.assertAlmostEqual(w["fair_p1"], fa)
        t2 = T.journal_view()["preds"]["A-f1"]["model"]["t2_fav"]
        self.assertAlmostEqual(w["t2_fair"], fa if t2 == "p1" else fb)
        tot = rec["totals"][0]
        self.assertEqual((tot["line"], tot["status"]), (16.5, "OK"))
        self.assertAlmostEqual(tot["fair_under"], devig(1.90, 1.90, "power")[0])

    def test_final_statuses_not_retried_fetch_error_retried(self):
        self.run_close()
        self.calls.clear()
        c = self.run_close()
        self.assertEqual(c.get("FETCH_ERROR"), 2)                              # повтор лише після FETCH_ERROR
        self.assertFalse(any("fixtureId=f1" in u for u in self.calls))

    def test_gap_over_30_min_no_close(self):
        S = self.S
        self.hist["bookmakers"]["pinnacle"]["markets"]["121"]["outcomes"]["121"] = _node((S - 9000, 1.6, True), (S - 7200, 1.6, False))
        self.run_close()
        rec = T.journal_view()["closes"]["A-f1"]
        self.assertIsNone(rec["winner"]["p1"])
        self.assertEqual(rec["winner"]["status"], "NO_CLOSE")

    def test_no_catalog_no_request(self):
        os.remove(self.OP.OP_MARKETS_FILE)
        c = self.run_close()
        self.assertEqual(c.get("NO_CATALOG"), 3)
        self.assertEqual(self.calls, [])
        self.assertFalse(os.path.exists(self.OP.OP_MARKETS_FILE))


if __name__ == "__main__":
    unittest.main()

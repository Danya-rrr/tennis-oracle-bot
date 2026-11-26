"""B5: проспективна діагностика. Дублікати, фіксація прогнозу, незмінність, час, EV, відсутні кефи, UNKNOWN, live, факти, ізоляція від Competition Mode."""
import datetime, json, os, shutil, time, unittest
from unittest import mock

from helpers import FAV_A, FAV_B, ModelCase, run_cli
from netfake import FakeNet, http_error

from itfbot import b5, competition, config, oddsbook
from itfbot.config import CORE_LINES, DEFAULT_TAX
from itfbot.integrations import oddspapi as OP


def pname(i):
    return f"Player{chr(65 + i % 26)}{chr(97 + (i // 26) % 26)}{i} Surname{i}"


def iso(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


CATALOG = [
    {"marketId": 121, "marketName": "Winner", "period": "result", "outcomes": [{"outcomeId": 121, "outcomeName": "1"}, {"outcomeId": 122, "outcomeName": "2"}]},
    {"marketId": 1010, "marketName": "Total Games", "period": "result", "marketType": "totals", "handicap": 16.5,
     "outcomes": [{"outcomeId": 1011, "outcomeName": "Under"}, {"outcomeId": 1012, "outcomeName": "Over"}]},
    {"marketId": 1020, "marketName": "Total Games", "period": "result", "marketType": "totals", "handicap": 15.5,
     "outcomes": [{"outcomeId": 1021, "outcomeName": "Under"}, {"outcomeId": 1022, "outcomeName": "Over"}]},
]


def _node(price, ts):
    return {"players": {"0": {"price": price, "active": True, "changedAt": iso(ts), "bookmakerChangedAt": iso(ts)}}}


def book(ts, u165=1.90, o165=1.85, u155=2.30, o155=1.55, ml=(1.20, 4.20)):
    return {"bookmakerIsActive": True, "suspended": False, "markets": {
        "1010": {"marketActive": True, "outcomes": {"1011": _node(u165, ts), "1012": _node(o165, ts)}},
        "1020": {"marketActive": True, "outcomes": {"1021": _node(u155, ts), "1022": _node(o155, ts)}},
        "121": {"marketActive": True, "outcomes": {"121": _node(ml[0], ts), "122": _node(ml[1], ts)}}}}


def fixture(fid, p1, p2, start, cat="ITF Women", sid=None, has=True, **kw):
    f = {"fixtureId": fid, "participant1Name": p1, "participant2Name": p2, "startTime": iso(start), "statusId": sid, "categoryName": cat,
         "tournamentName": kw.pop("tname", "Monastir"), "tournamentId": 1, "hasOdds": has, "trueStartTime": None, "trueEndTime": None,
         "externalProviders": {"flashscoreId": "fs" + fid}}
    f.update(kw)
    return f


class B5Case(ModelCase):
    def setUp(self):
        for p in (b5.B5_LOG,):
            if os.path.exists(p):
                os.remove(p)
        shutil.rmtree(b5.B5_RAW, ignore_errors=True)
        with open(OP.OP_MARKETS_FILE, "w", encoding="utf-8") as f:
            json.dump(CATALOG, f)
        if os.path.exists(OP.OP_USAGE_FILE):
            os.remove(OP.OP_USAGE_FILE)
        self.env = mock.patch.dict(os.environ, {"ODDSPAPI_KEY": "testkey"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.now = time.time()
        self.used = 20
        self.payloads, self.scores = {}, {}
        self.fx = [
            fixture("w1", f"{FAV_B.split()[1]}, {FAV_B.split()[0]}", f"{FAV_A.split()[1]}, {FAV_A.split()[0]}", self.now + 5 * 3600, cat="WTA", sid=0, tname="WTA Finals"),
            fixture("i1", pname(2), pname(3), self.now + 6 * 3600),
            fixture("d1", pname(4) + " / " + pname(5), pname(6) + " / " + pname(7), self.now + 6 * 3600),
            fixture("a1", "Man One", "Man Two", self.now + 6 * 3600, cat="ATP", sid=0),
            fixture("f1", pname(8), pname(9), self.now - 2 * 3600, sid=2, trueEndTime=iso(self.now - 600)),
            fixture("l1", pname(10), pname(11), self.now - 1800, cat="WTA", sid=1),
            fixture("u1", "Nobody Atall", pname(12), self.now + 4 * 3600),
            fixture("p1", pname(13), pname(14), self.now - 3600),            # статус невідомий, плановий старт минув
        ]

    def handler(self, url, data, headers):
        path = url.split("/v4/")[1].split("?")[0]
        q = dict(x.split("=", 1) for x in url.split("?", 1)[1].split("&"))
        if path == "account":
            return {"subscriptions": [{"is_active": True, "request_limit": 250, "request_count": self.used, "plan": "free",
                                       "bookmakers": {"superbet.pl": {"has_live_odds": False}}}]}
        if path == "fixtures":
            return self.fx
        if path == "odds":
            if q["fixtureId"] not in self.payloads:
                raise http_error(url, 404, "no odds")
            return self.payloads[q["fixtureId"]]
        if path == "scores":
            if q["fixtureId"] not in self.scores:
                raise http_error(url, 404, '{"error":{"message":"No scores found"}}')
            return self.scores[q["fixtureId"]]
        raise AssertionError("неочікуваний запит " + path)

    def payload(self, fid, sid=0, books=None, **kw):
        p = {"fixtureId": fid, "statusId": sid, "trueStartTime": None, "startTime": iso(self.now + 5 * 3600),
             "bookmakerOdds": books if books is not None else {"superbet.pl": book(self.now - 120), "pinnacle": book(self.now - 60, 1.80, 2.05, 2.15, 1.70)}}
        p.update(kw)
        return p

    def collect(self, **kw):
        kw.setdefault("fetch_odds", False)
        with FakeNet(self.handler, account=None) as net:
            try:
                return b5.collect(**kw)
            finally:
                self.calls = [c[0] for c in net.calls]

    def ctx(self):
        ctx = b5.core_ctx()
        b5._core_index(ctx)
        return ctx


class Collect(B5Case):
    def test_scope_status_and_no_duplicates(self):
        s = self.collect()
        v = b5.load()
        self.assertEqual(sorted(v["preds"]), ["B5-i1", "B5-w1"])
        self.assertEqual(v["preds"]["B5-w1"]["timing"], b5.T_CONF)
        self.assertEqual(v["preds"]["B5-i1"]["timing"], b5.T_UNCONF)
        c = s["counts"]
        self.assertEqual(c["excluded_doubles"], 1)
        self.assertEqual(c["out_of_scope_category"], 1)
        self.assertEqual(c["excluded_not_prematch"], 3)          # завершений, live і «невідомий статус, старт минув»
        self.assertEqual(c["excluded_identity"], 1)
        s2 = self.collect()
        self.assertEqual(len(b5.load()["preds"]), 2)
        self.assertEqual(s2["counts"]["already_recorded"], 2)
        self.assertNotIn("predictions_written", s2["counts"])

    def test_same_match_new_fixture_id_not_duplicated(self):
        self.collect()
        self.fx = [dict(self.fx[1], fixtureId="i1-moved")]
        s = self.collect()
        self.assertEqual(s["counts"]["duplicate_match_key"], 1)
        self.assertEqual(len(b5.load()["preds"]), 2)

    def test_prediction_fields_and_timestamps(self):
        self.collect()
        p = b5.load()["preds"]["B5-w1"]
        self.assertEqual((p["p1"], p["p2"]), (FAV_B, FAV_A))                 # «Прізвище, Ім'я» -> ім'я з бази, порядок джерела
        self.assertLess(b5._parse_iso(p["predicted_at"]), p["start_ts"])
        self.assertGreater(p["lead_min"], 0)
        m = p["model"]
        self.assertAlmostEqual(m["p1_win"] + m["p2_win"], 1.0)
        self.assertGreater(m["p1_win"], 0.5)
        pu = [m["p_under"][f"{L:g}"] for L in CORE_LINES]
        self.assertEqual(pu, sorted(pu))
        for k in ("elo", "dq", "games_share_fav", "score_no_odds", "verdict_no_odds", "reliability", "src"):
            self.assertIn(k, m)
        self.assertTrue(p["inputs"]["model_sha256"] and p["inputs"]["code_sha256"])
        self.assertEqual(p["flashscore_id"], "fsw1")

    def test_tampering_is_detected_and_blocks_writes(self):
        self.collect()
        with open(b5.B5_LOG, encoding="utf-8") as f:
            txt = f.read()
        with open(b5.B5_LOG, "w", encoding="utf-8", newline="\n") as f:
            f.write(txt.replace('"p1_win":0.', '"p1_win":0.9', 1))
        v = b5.load()
        self.assertFalse(v["ok"])
        with self.assertRaises(SystemExit):
            self.collect()

    def test_real_quota_reserve_stops_before_requests(self):
        self.used = 245
        with self.assertRaises(SystemExit):
            self.collect()
        self.assertFalse(any("/fixtures" in c for c in self.calls))


class Odds(B5Case):
    def setUp(self):
        super().setUp()
        self.collect()
        self.v = b5.load()

    def snap(self, pid, payload):
        b5.record_odds(self.ctx(), self.v["preds"][pid], payload, b5.OP._op_markets(), time.time(), "T")
        return b5.load()["odds"][pid][0]

    def test_ev_matches_project_formula_and_model_probability(self):
        s = self.snap("B5-w1", self.payload("w1"))
        d = s["decision"]
        self.assertTrue(d["ev_computed"])
        self.assertEqual(s["status_at_odds"], b5.PRE)
        p = self.v["preds"]["B5-w1"]["model"]
        self.assertEqual({m["line"] for m in d["markets"]}, {15.5, 16.5})
        for m in d["markets"]:
            self.assertAlmostEqual(m["ev_model"], m["p_model"] * m["odds"] * (1 - DEFAULT_TAX) - 1)
            self.assertAlmostEqual(m["ev_model"], b5.ev_formula(m["p_model"], m["odds"]))
            self.assertAlmostEqual(m["p_model"], p["p_under"][f"{m['line']:g}"])          # кеф не змінює ймовірності
            self.assertAlmostEqual(m["implied"], 1 / m["odds"])
        q = {t["line"]: t for t in s["quotes"]["totals"]}
        self.assertEqual((q[16.5]["odds"], q[16.5]["odds_over"]), (1.90, 1.85))
        self.assertAlmostEqual(q[16.5]["quote_age_min"], 2.0, delta=0.5)
        self.assertEqual(s["bookmaker"], "superbet.pl")
        self.assertEqual(s["fair_reference"]["book"], "pinnacle")
        self.assertEqual(s["quotes"]["ml"]["p1"], 1.20)
        rep = b5.build_report(b5.load())
        self.assertEqual(rep["ev_check"], {"checked": 2, "mismatch": 0})

    def test_missing_superbet_not_replaced_by_other_books(self):
        bo = {"pinnacle": book(self.now), "efortuna.pl": book(self.now)}
        s = self.snap("B5-w1", self.payload("w1", books=bo))
        self.assertFalse(s["quotes"]["available"])
        self.assertFalse(s["decision"]["ev_computed"])
        self.assertEqual(s["decision"]["markets"], [])
        self.assertIn("Superbet", s["quotes"]["note"])

    def test_unknown_status_gives_no_ev_even_with_odds(self):
        s = self.snap("B5-i1", self.payload("i1", sid=None))
        self.assertEqual(s["status_at_odds"], b5.UNK)
        self.assertTrue(s["quotes"]["available"])
        self.assertFalse(s["decision"]["ev_computed"])
        self.assertIn("UNKNOWN", s["decision"]["why_not"][0])

    def test_live_odds_never_used(self):
        s = self.snap("B5-w1", self.payload("w1", sid=1))
        self.assertEqual(s["status_at_odds"], b5.LIVE)
        self.assertFalse(s["decision"]["ev_computed"])
        self.assertEqual(s["decision"]["markets"], [])
        ctx, mk, pred = self.ctx(), b5.OP._op_markets(), self.v["preds"]["B5-w1"]
        for kw in ({"sid": 0, "trueStartTime": iso(self.now - 60)}, {"sid": 2}, {"sid": None, "statusName": "Live"}):
            pl = self.payload("w1", **kw)
            st = b5.status_of(pl)
            self.assertIn(st, (b5.LIVE, b5.FIN), kw)
            d = b5.decide(ctx, pred, b5.superbet_quotes(pl, mk, time.time()), b5.pinnacle_reference(pl, mk), st, time.time())
            self.assertFalse(d["ev_computed"], kw)

    def test_live_and_finished_fixtures_never_requested(self):
        self.payloads = {fid: self.payload(fid) for fid in ("w1", "i1", "l1", "f1", "p1")}
        s = self.collect(fetch_odds=True, max_odds=10)
        asked = [c for c in self.calls if "/v4/odds?" in c]
        self.assertTrue(asked)
        for bad in ("fixtureId=l1", "fixtureId=f1", "fixtureId=p1"):
            self.assertFalse(any(bad in c for c in asked), bad)
        self.assertLessEqual(s["requests"]["odds"], 10)

    def test_second_snapshot_refused(self):
        self.snap("B5-w1", self.payload("w1"))
        with self.assertRaises(ValueError):
            self.snap("B5-w1", self.payload("w1"))

    def test_wrong_fixture_payload_refused(self):
        with self.assertRaises(ValueError):
            self.snap("B5-w1", self.payload("other"))

    def test_odds_queue_skips_matches_about_to_start(self):
        self.v["preds"]["B5-w1"]["start_ts"] = time.time() + 300
        self.assertNotIn("B5-w1", b5._odds_queue(self.v, time.time()))


class Results(B5Case):
    def test_score_parsing(self):
        itf = {"pred_id": "x", "p1": "A", "p2": "B", "category": "ITF Women"}
        wta = dict(itf, category="WTA")
        f = b5.facts_from_scores(itf, {"scores": {"periods": {"result": {"participant1Score": 2, "participant2Score": 1},
                                                             "p1": {"participant1Score": 6, "participant2Score": 2}, "p2": {"participant1Score": 3, "participant2Score": 6},
                                                             "p3": {"participant1Score": 10, "participant2Score": 8}}}})
        self.assertEqual((f["winner"], f["total_games"], f["complete"]), ("A", 18, True))      # матч-тайбрейк = 1 гейм
        f = b5.facts_from_scores(wta, {"scores": {"periods": {"p1": {"participant1Score": 4, "participant2Score": 6}, "p2": {"participant1Score": 6, "participant2Score": 7}}}})
        self.assertEqual((f["winner"], f["total_games"], f["score_winner_first"]), ("B", 23, "6-4 7-6"))
        f = b5.facts_from_scores(wta, {"scores": {"periods": {"result": {"participant1Score": 1, "participant2Score": 0},
                                                             "p1": {"participant1Score": 6, "participant2Score": 2}, "p2": {"participant1Score": 2, "participant2Score": 1}}}})
        self.assertFalse(f["complete"])
        self.assertIsNone(f["total_games"])

    def test_settle_oddspapi_wta_only_and_metrics(self):
        self.collect()
        v = b5.load()
        for pid in v["preds"]:
            v["preds"][pid]["start_ts"] -= 10 * 3600
        self.scores["w1"] = {"scores": {"periods": {"p1": {"participant1Score": 6, "participant2Score": 1}, "p2": {"participant1Score": 6, "participant2Score": 0}}}}
        with FakeNet(self.handler, account=None) as net, mock.patch.object(b5, "load", lambda path=None, _v=v: _v):
            n = b5.settle(use_oddspapi=True)
        self.assertEqual(n, 1)
        self.assertFalse(any("fixtureId=i1" in c[0] for c in net.calls))            # ITF Women за замовчуванням не запитується
        r = b5.load()["results"]["B5-w1"]
        self.assertEqual((r["winner"], r["total_games"], r["winner_side"]), (FAV_B, 13, "p1"))
        b5.settle_manual("B5-i1", "6-3 6-4", "p2")
        rep = b5.build_report(b5.load())
        m = rep["metrics"]
        self.assertEqual(m[b5.T_CONF]["winner"]["n"], 1)
        pw = b5.load()["preds"]["B5-w1"]["model"]["p1_win"]
        self.assertAlmostEqual(m[b5.T_CONF]["winner"]["brier"], (pw - 1) ** 2)
        self.assertEqual(m[b5.T_UNCONF]["winner"]["n"], 1)                        # класи не змішуються
        self.assertEqual(m[b5.T_CONF]["totals_under"]["13.5"]["freq"], 1.0)

    def test_manual_result_immutable_fix_is_explicit(self):
        self.collect()
        b5.settle_manual("B5-i1", "6-3 6-4", "p1")
        with self.assertRaises(ValueError):
            b5.settle_manual("B5-i1", "6-1 6-1", "p1")
        with self.assertRaises(ValueError):
            b5.settle_manual("B5-i1", "6-1 6-1", "p1", fix=True)                  # без причини
        b5.settle_manual("B5-i1", "6-1 6-1", "p1", fix=True, note="помилка введення")
        v = b5.load()
        self.assertEqual(v["results"]["B5-i1"]["total_games"], 19)               # первинний запис лишився
        self.assertEqual(b5.final_result(v, "B5-i1")["total_games"], 14)
        with self.assertRaises(ValueError):
            b5.settle_manual("B5-i1", "3-6 6-4", "p1", fix=True, note="x")        # рахунок суперечить переможниці


class Isolation(B5Case):
    def test_guard_refuses_production_files(self):
        for p in (competition.COMP_LOG, oddsbook.ODDS_BOOK, config.CORE_LOG, OP.OP_LOG, "positions.csv", "x.jsonl"):
            with self.assertRaises(RuntimeError):
                b5.append("prediction", {}, path=p)

    def test_full_cycle_never_touches_competition_or_odds_book(self):
        boom = mock.Mock(side_effect=AssertionError("заборонений запис"))
        patches = [mock.patch.object(competition, "append_record", boom), mock.patch.object(competition, "record_prediction", boom),
                   mock.patch.object(oddsbook, "add_obs", boom), mock.patch.object(OP, "_op_log", boom)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.payloads = {"w1": self.payload("w1"), "i1": self.payload("i1", sid=None)}
        self.collect(fetch_odds=True)
        b5.settle_manual("B5-w1", "6-1 6-1", "p1")
        b5.render(b5.build_report(b5.load()))
        boom.assert_not_called()
        root = os.path.dirname(b5.B5_LOG)
        for f in ("competition_log.jsonl", "odds_book.jsonl", "core_log.csv", "odds_oddspapi.csv", "positions.csv", "match_xref.jsonl"):
            self.assertFalse(os.path.exists(os.path.join(root, f)), f)

    def test_cli(self):
        self.collect()
        code, out, err = run_cli("b5-report")
        self.assertEqual(code, 0, err)
        self.assertIn("ДІАГНОСТИКА", out)
        code, out, err = run_cli("b5-verify")
        self.assertEqual(code, 0, out + err)
        code, out, err = run_cli("b5-clv")
        self.assertEqual(code, 0, err)


class Safety(B5Case):
    """B5.1: аудит безпеки B5."""

    def test_verify_detects_raw_file_change_and_ledger_change(self):
        self.collect()
        raw = os.path.join(os.path.dirname(b5.B5_LOG), b5.load()["runs"][0]["fixtures_raw"])
        with open(raw, encoding="utf-8") as f:
            txt = f.read()
        with open(raw, "w", encoding="utf-8") as f:
            f.write(txt.replace("Monastir", "Monastyr", 1))
        code, out, err = run_cli("b5-verify")
        self.assertEqual(code, 1)
        self.assertIn("змінено", out)
        with open(raw, "w", encoding="utf-8") as f:
            f.write(txt)
        self.assertEqual(run_cli("b5-verify")[0], 0)
        with open(b5.B5_LOG, encoding="utf-8") as f:
            lines = f.read().splitlines()
        with open(b5.B5_LOG, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines[:1] + lines[2:]) + "\n")           # видалено запис посередині
        self.assertEqual(run_cli("b5-verify")[0], 1)

    def test_uniqueness_enforced_on_fresh_ledger_state(self):
        self.collect()
        p = dict(b5.load()["preds"]["B5-w1"])
        for k in ("_seq", "_ts", "_hash"):
            p.pop(k)
        with self.assertRaises(ValueError):
            b5.append("prediction", p)                                    # той самий pred_id
        with self.assertRaises(ValueError):
            b5.append("prediction", dict(p, pred_id="B5-other"))          # той самий матч (ключ імен), інший id
        b5.settle_manual("B5-w1", "6-1 6-1", "p1")
        with self.assertRaises(ValueError):
            b5.append("result", {"pred_id": "B5-w1", "source": "x"})       # факт не перезаписується в обхід settle_manual

    def test_clv_does_not_touch_prediction_or_snapshot(self):
        self.collect()
        v = b5.load()
        b5.record_odds(self.ctx(), v["preds"]["B5-w1"], self.payload("w1"), b5.OP._op_markets(), time.time(), "T")
        before = b5.load()
        start = time.time() - 7200                                            # «матч уже зіграно»
        hist = {"fixtureId": "w1", "bookmakers": {"superbet.pl": {"markets": {"1010": {"outcomes": {
            "1011": {"players": {"0": [{"createdAt": iso(start - 600), "price": 1.80, "active": True}, {"createdAt": iso(start + 600), "price": 1.20, "active": True}]}},
            "1012": {"players": {"0": [{"createdAt": iso(start - 600), "price": 1.95, "active": True}]}}}}}}}}
        shifted = b5.load()
        for p in shifted["preds"].values():
            p["start_ts"] = start
        self.payloads["hist"] = hist

        def h(url, data, headers):
            if "/v4/historical-odds?" in url:
                return hist
            return self.handler(url, data, headers)
        with FakeNet(h, account=None), mock.patch.object(b5, "load", lambda path=None, _v=shifted: _v):
            self.assertEqual(b5.clv_fetch(), 1)
        after = b5.load()
        self.assertTrue(after["ok"])
        self.assertEqual(after["preds"]["B5-w1"], before["preds"]["B5-w1"])
        self.assertEqual(after["odds"]["B5-w1"], before["odds"]["B5-w1"])
        self.assertEqual(len(after["odds"]["B5-w1"]), 1)
        row = next(r for r in after["clv"]["B5-w1"]["rows"] if r["line"] == 16.5)
        self.assertEqual(row["superbet_close"]["odds"], 1.80)                 # in-play запис (1.20) відкинуто
        self.assertAlmostEqual(row["clv_superbet"], 1.90 / 1.80 - 1)

    def test_quota_unavailable_stops_collect_before_any_paid_request(self):
        def h(url, data, headers):
            if "/v4/account?" in url:
                raise http_error(url, 503, "maintenance")
            return self.handler(url, data, headers)
        with FakeNet(h, account=None) as net:
            with self.assertRaises(SystemExit) as cm:
                b5.collect(fetch_odds=False)
        self.assertIn("квоту неможливо перевірити", str(cm.exception))
        self.assertFalse(any("/v4/fixtures?" in c[0] or "/v4/odds?" in c[0] for c in net.calls))


if __name__ == "__main__":
    unittest.main()

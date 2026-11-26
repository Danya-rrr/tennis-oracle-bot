"""Крок 6 (план §3.9, §3.9a, §3.9b, §4.2a; §6 test_quality.py): правила критерію, мінімальні умови, підсумок A × B, продовження,
проміжна перевірка, T2, IRLS, виключення A/B, відтворюваний JSON і qa-report --verify, незалежність від порядку журналу,
швидка перевірка покриття методу рішення. Лише синтетика в ізоляції."""
import datetime, json, math, os, random, unittest

from helpers import TmpCase, run_cli
from itfbot import expguard as G, ledger, provenance as P, qstats as Q, quality as QL

T0 = "2026-06-01T00:00:00Z"
T0_TS = G.parse_t0(T0).timestamp()


def protocol_text(passed=True, methods=None):
    prm = dict(QL.APPROVED)
    prm["methods"] = methods or {c: "WP_CR1" for c in QL.CRITERIA}
    prm["coverage_check"] = {"passed": passed, "tool_sha256": "a" * 64, "qstats_sha256": "b" * 64, "hist_sha256": "c" * 64,
                             "result_sha256": "d" * 64}
    return "# протокол (тест)\n```json protocol\n" + json.dumps(prm, ensure_ascii=False) + "\n```\n"


def rows_synth(n, seed=1, weeks=12, tours=6, slope=1.0, bias=0.0, gap_share=0.4):
    rnd = random.Random(seed)
    out = []
    for i in range(n):
        wk = 1 + i % weeks
        p = rnd.uniform(0.2, 0.8)
        m = 1 / (1 + math.exp(-(slope * math.log(p / (1 - p)))))
        m = min(max(m + bias, 0.01), 0.99)
        y = 1 if rnd.random() < m else 0
        out.append({"pred_id": f"P{i:05d}", "wk": wk, "tid": f"T{wk}-{(i // weeks) % tours}", "pl": (f"N{rnd.randrange(400)}", f"N{rnd.randrange(400)}"),
                    "p1": p, "y1": y, "t2_fav": "p1", "p2": 1 - p / 2, "y2": 1 if rnd.random() < 1 - p / 2 else 0})
    return out


class PureTests(unittest.TestCase):
    def test_final_table_nine_cells(self):
        tab = {("PASS", "PASS"): "PASS", ("PASS", "UNDETERMINED"): "CONDITIONAL", ("PASS", "FAIL"): "FAIL",
               ("UNDETERMINED", "PASS"): "UNDETERMINED", ("UNDETERMINED", "UNDETERMINED"): "UNDETERMINED", ("UNDETERMINED", "FAIL"): "FAIL",
               ("FAIL", "PASS"): "FAIL", ("FAIL", "UNDETERMINED"): "FAIL", ("FAIL", "FAIL"): "FAIL"}
        for (a, b), want in tab.items():
            self.assertEqual(QL.final_status(a, b), want, (a, b))
        self.assertEqual(QL.status_A(["PASS"] * 4), "PASS")
        self.assertEqual(QL.status_A(["PASS", "PASS", "FAIL", "UNDETERMINED"]), "FAIL")
        self.assertEqual(QL.status_A(["PASS", "PASS", "PASS", "UNDETERMINED"]), "UNDETERMINED")

    def test_criterion_uses_qstats_interval_and_decides(self):
        rows = rows_synth(3600, seed=3)
        res, fit = QL.criterion("T1_bias", rows, "WP_CR1", 0.95, True)
        lo, hi, _ = Q.interval(fit, [1], 0.95, "WP_CR1", weeks=[r["wk"] for r in rows], players=[r["pl"] for r in rows])
        self.assertEqual(res["ci"], [lo, hi])
        self.assertEqual(res["status"], Q.decide(lo, hi, -0.03, 0.03))
        self.assertEqual(res["status"], "PASS")
        bad = rows_synth(3600, seed=3, bias=0.12)
        self.assertEqual(QL.criterion("T1_bias", bad, "WP_CR1", 0.95, True)[0]["status"], "FAIL")

    def test_each_minimum_alone_gives_undetermined_never_pass(self):
        good = rows_synth(3600, seed=3)
        self.assertEqual(QL.criterion("T1_bias", good, "WP_CR1", 0.95, True)[0]["status"], "PASS")
        cases = {
            "n": good[:900],
            "clusters_tw": [dict(r, tid=f"T{r['wk']}-x") for r in good][:3600],          # 12 кластерів < 50
            "weeks": [dict(r, wk=1 + r["wk"] % 7) for r in good],                          # 7 тижнів < 8
            "max_cluster_share": [dict(r, tid="BIG" if i < 300 else r["tid"], wk=1 if i < 300 else r["wk"]) for i, r in enumerate(good)],
            "max_week_share": [dict(r, wk=1) if i < 1000 else r for i, r in enumerate(good)],
        }
        for name, rows in cases.items():
            res, _ = QL.criterion("T1_bias", rows, "WP_CR1", 0.95, True)
            self.assertEqual(res["status"], "UNDETERMINED", name)
            self.assertEqual(res["reason"], "недостатня вибірка", name)
        res, _ = QL.criterion("T1_bias", good, "WP_CR1", 0.95, False)                    # немає перевірки покриття
        self.assertEqual(res["status"], "UNDETERMINED")
        self.assertIn("покриття", res["reason"])

    def test_irls_failure_undetermined(self):
        rows = [dict(r, y1=1) for r in rows_synth(3600, seed=5)]                          # усі y однакові
        res, fit = QL.criterion("T1_slope", rows, "WP_CR1", 0.95, True)
        self.assertFalse(fit.ok)
        self.assertEqual(res["status"], "UNDETERMINED")
        self.assertIn("не зійшлась", res["reason"])

    def test_t2_swap_p1_p2_does_not_change_bias_and_tie_excluded(self):
        rows = rows_synth(2000, seed=6)
        swapped = [dict(r, t2_fav="p2") for r in rows]                                    # та сама фаворитка з іншого боку
        a, _ = QL.criterion("T2_bias", rows, "WP_CR1", 0.95, True)
        b, _ = QL.criterion("T2_bias", swapped, "WP_CR1", 0.95, True)
        self.assertEqual(a["est"], b["est"])
        ties = rows[:10] and [dict(r, t2_fav=None, p2=None, y2=None) if i < 10 else r for i, r in enumerate(rows)]
        fit, rr, _, _ = QL._fit("T2_bias", ties)
        self.assertEqual(len(rr), len(rows) - 10)

    def test_quick_coverage_of_decision_method(self):
        """[R4, адаптовано A9]: швидка перевірка покриття методу рішення (≈ 100 симуляцій, покриття ≥ 0,90)."""
        hit = 0
        for s in range(100):
            rows = rows_synth(1500, seed=100 + s)
            res, _ = QL.criterion("T1_bias", rows, "WP_CR1", 0.95, True)
            lo, hi = res["ci"]
            hit += lo <= 0.0 <= hi                                                         # справжній зсув = 0
        self.assertGreaterEqual(hit / 100, 0.90)


class ReportCase(TmpCase):
    """Журнал експерименту з T0 у минулому: прогнози й факти записуються з ts до старту / після старту (ledger now=…)."""

    def setUp(self):
        super().setUp()
        os.makedirs(self.path("docs"), exist_ok=True)

    def write_protocol(self, **kw):
        txt = protocol_text(**kw)
        with open(self.path("docs", "TRACK_A_PROTOCOL.md"), "w", encoding="utf-8", newline="") as f:
            f.write(txt)
        return P.sha256_bytes(txt.encode("utf-8"))

    def make_journal(self, n=3600, seed=11, order_seed=None, gap_share=0.4, boundary_day=None, passed=True):
        sha = self.write_protocol(passed=passed)
        from unittest import mock
        with mock.patch("time.time", return_value=T0_TS - 2 * 86400):
            G.start(T0, sha, "тест")
        rnd = random.Random(seed)
        items = []
        for i in range(n):
            wk = i % 12
            S = T0_TS + wk * 7 * 86400 + 86400 * (1 + i % 5) + 3600 * (i % 10)
            pu = rnd.uniform(0.2, 0.8)
            p1w = rnd.uniform(0.15, 0.85)
            gsf = 0.7 if rnd.random() < gap_share else 0.58
            side, tp = Q.t2_orient(p1w)
            tot = 14 if rnd.random() < pu else 19
            win1 = rnd.random() < p1w
            pid = f"A-{i:05d}"
            pred = {"schema": 2, "pred_id": pid, "match_key": f"k{i}", "p1": f"N{rnd.randrange(500)}", "p2": f"M{rnd.randrange(500)}",
                    "start_ts": S, "start_utc": QL._iso(S), "tournament_id": f"T{wk}-{(i // 12) % 6}", "tournament_tokens": ["town"],
                    "in_training": False, "model": {"p_under": {"16.5": pu}, "p1_win": p1w, "games_share_fav": gsf, "t2_fav": side,
                                                    "t2_p": tp, "invalid_p": False, "elo": {"p1_win": p1w}},
                    "shadow": {"status": "ok", "p_under": {"16.5": pu}, "p1_win": p1w, "t2_fav": side, "t2_p": tp, "invalid_p": False},
                    "inputs": {"model_label": "M1.t", "model_sha256": "e" * 64, "dq_sha256": "f" * 64, "model_registered_at": QL._iso(T0_TS - 3600),
                               "shadow_label": "M0", "shadow_model_sha256": "0" * 64}}
            fact = {"pred_id": pid, "status": "FACT", "rule": "unique_tournament", "flags": [], "k4_key": ["FACT"], "pair": [pred["p1"], pred["p2"]],
                    "S": pred["start_utc"], "tokens": ["town"], "match_basis": {}, "winner_side": "p1" if win1 else "p2",
                    "total_games": tot, "ret": False, "complete": True}
            items.append((S - 3600, "prediction", pred))
            items.append((S + 86400, "fact", fact))
        if boundary_day is not None:
            items.append((T0_TS + boundary_day * 86400, "boundary", {"cause": "data_rewritten"}))
        if order_seed is None:
            items.sort(key=lambda x: x[0])
        else:                    # інший порядок записів: усі прогнози (перемішано) до T0, потім усі факти (перемішано) до report_not_before
            rr = random.Random(order_seed)
            pr = [x for x in items if x[1] == "prediction"]
            fa = [x for x in items if x[1] != "prediction"]
            rr.shuffle(pr)
            rr.shuffle(fa)
            items = [(T0_TS - 86400 + i, t, d) for i, (_, t, d) in enumerate(pr)] +                     [(T0_TS + 85 * 86400 + i, t, d) for i, (_, t, d) in enumerate(fa)]
        with G.locked():
            ledger.append_records(G.JOURNAL, [(t, d, ts) for ts, t, d in items])
        self.after = T0_TS + (84 + 15) * 86400


class ReportTests(ReportCase):
    def test_final12_statuses_exclusions_and_json(self):
        self.make_journal()
        rep = QL.compute("final12", now=self.after)
        self.assertEqual(rep["exclusions"]["n_A"], 3600)
        self.assertGreater(rep["exclusions"]["n_B"], 1000)
        self.assertEqual(rep["A"]["criteria"]["T1_bias"]["status"], "PASS")
        self.assertIn(rep["final"], ("PASS", "CONDITIONAL", "UNDETERMINED"))
        self.assertEqual(set(rep["exclusions"]["A"]), set(QL.EXCL_KEYS))
        for k in ("predictions_sha256", "facts_sha256", "data_manifest", "code_manifest", "runtime", "models", "coverage_check"):
            self.assertIn(k, rep["inputs"])
        self.assertIsNone(rep["method"]["bootstrap"])
        txt = QL.dumps(rep)
        self.assertEqual(txt, QL.dumps(json.loads(txt)))

    def test_no_coverage_check_never_pass(self):
        self.make_journal(passed=False)
        rep = QL.compute("final12", now=self.after)
        self.assertTrue(all(c["status"] == "UNDETERMINED" for c in rep["A"]["criteria"].values()))
        self.assertEqual(rep["final"], "UNDETERMINED")

    def test_report_not_before_and_interim_no_statuses(self):
        self.make_journal()
        with self.assertRaises(QL.ReportError):
            QL.compute("final12", now=T0_TS + 90 * 86400)
        rep = QL.compute("interim", now=T0_TS + 40 * 86400)
        self.assertIsNone(rep["final"])
        self.assertTrue(all(c["status"] is None for c in rep["A"]["criteria"].values()))
        self.assertIn("failure_signal", rep)

    def test_segment_shorter_than_12_weeks(self):
        self.make_journal(boundary_day=40)
        rep = QL.compute("final12", now=self.after)
        self.assertEqual(rep["final"], "UNDETERMINED")
        self.assertGreater(rep["exclusions"]["A"]["out_of_segment"], 0)
        self.assertEqual(rep["A"]["criteria"]["T1_bias"]["reason"], "сегмент коротший за 12 тижнів")

    def test_order_independence(self):
        self.make_journal(order_seed=None)
        a = QL.compute("final12", now=self.after)
        os.remove(G.JOURNAL)
        for p in (G.STATE_FILE,):
            if os.path.exists(p):
                os.remove(p)
        import shutil
        shutil.rmtree(self.path("data"), ignore_errors=True)
        os.makedirs(self.path("data"))
        if os.path.exists(self.path("anchors.jsonl")):
            os.remove(self.path("anchors.jsonl"))
        self.make_journal(order_seed=7)
        b = QL.compute("final12", now=self.after)
        for k in ("A", "B", "final", "exclusions"):
            self.assertEqual(QL.dumps(a[k]), QL.dumps(b[k]), k)
        # predictions_sha256 за §4.2a — з хешів записів ланцюга (вони містять позицію й час), тож залежить від порядку запису за визначенням
        self.assertEqual(a["inputs"]["n_predictions"], b["inputs"]["n_predictions"])

    def test_ext24_requires_conditional_after_12(self):
        self.make_journal()
        rep12 = QL.compute("final12", now=T0_TS + 200 * 86400)
        if rep12["final"] != "CONDITIONAL":
            with self.assertRaises(QL.ReportError):
                QL.compute("ext24", now=T0_TS + 200 * 86400)
        else:
            rep = QL.compute("ext24", now=T0_TS + 200 * 86400)
            self.assertEqual(rep["level"], 0.975)
            self.assertEqual(rep["a_carried_from"], "final12")

    def test_protocol_must_match_approved(self):
        self.make_journal()
        bad = protocol_text().replace('"gap_threshold": 0.64', '"gap_threshold": 0.6')
        with open(self.path("docs", "TRACK_A_PROTOCOL.md"), "w", encoding="utf-8", newline="") as f:
            f.write(bad)
        with self.assertRaises(QL.ReportError):                              # SHA вже інший
            QL.compute("final12", now=self.after)

    def test_report_verify_bytewise_and_cli(self):
        self.make_journal()
        rep, txt = QL.report("final12", now=self.after, out_path=self.path("rep.json"), anchors=self._anchors())
        same, _ = QL.verify_report(self.path("rep.json"), anchors=self._anchors())
        self.assertTrue(same)
        with self.assertRaises(QL.ReportError):
            QL.report("final12", now=self.after)                            # без зовнішніх якорів
        code, out, err = run_cli("qa-report", "--look", "interim")
        self.assertEqual(code, 0, err)
        self.assertIn("qa-report interim", out)

    def _anchors(self):
        from itfbot import anchor
        p = self.path("ext_anchors.txt")
        if not os.path.exists(p):
            a, _ = anchor.make("b5a")
            with open(p, "w", encoding="utf-8") as f:
                f.write(anchor.export_line(a) + "\n")
        return p


if __name__ == "__main__":
    unittest.main()

"""Data-Aware Decision Engine: стани покриття, оцінка історії гравчині, правила статусів, інтеграція в analyze/comp-decide/report, відсутність витоку."""
import calendar, copy, json, os, time, unittest
from unittest import mock

from helpers import FAV_A, FAV_B, ModelCase, TmpCase, future_iso, make_rows, run_cli, write_db
from itfbot import competition as C
from itfbot import oddsbook as O
from itfbot import dataquality as DQ
from itfbot import dq_walkforward as DW
from itfbot import walkforward
from itfbot.analysis import analyze_match, render
from itfbot.core.match import _core_index, core_ctx, core_match
from itfbot.data import load_matches


def mk(date, st="ITF_MAIN", w="A", l="B", lvl="W15", tid="t"):
    return {"date": date, "itf": st != "WTA_TOUR", "rd": "Q1" if st == "ITF_QUAL" else "R32", "w": w, "l": l, "lvl": lvl, "tour": "W", "tid": tid, "fs": False}


def fill(cov, years, qual_years, main=100, qual=100):
    for y in years:
        for mo in range(1, 13):
            for i in range(main):
                cov.add(mk(y * 10000 + mo * 100 + 5, "ITF_MAIN"))
            if y in qual_years:
                for i in range(qual):
                    cov.add(mk(y * 10000 + mo * 100 + 5, "ITF_QUAL"))


class CoverageStates(unittest.TestCase):
    def cov(self):
        c = DQ.Coverage()
        fill(c, (2022, 2023, 2024, 2025), (2022, 2023, 2024))              # у 2025 кваліфікацій немає, основна сітка є
        return c

    def test_available_when_reference_years_exist_and_rows_present(self):
        c = self.cov()
        self.assertEqual(c.cell(202406, "ITF_QUAL")[0], DQ.AVAILABLE)
        self.assertEqual(c.cell(202506, "ITF_MAIN")[0], DQ.AVAILABLE)

    def test_source_gap_when_stratum_stopped_but_source_alive(self):
        c = self.cov()
        self.assertEqual(c.cell(202506, "ITF_QUAL")[0], DQ.SOURCE_GAP)
        w = c.window(20260115, "ITF_QUAL")
        self.assertAlmostEqual(w[DQ.SOURCE_GAP], 1.0)

    def test_not_collected_when_never_collected_and_source_alive(self):
        c = DQ.Coverage()
        fill(c, (2013, 2014, 2015, 2016), ())
        self.assertEqual(c.cell(201505, "ITF_QUAL")[0], DQ.NOT_COLLECTED)

    def test_unknown_when_source_not_updated_or_no_reference(self):
        c = self.cov()
        self.assertEqual(c.cell(202601, "ITF_MAIN")[0], DQ.UNKNOWN)         # місяць без жодних даних: джерело не оновлювалось, це не доказ відсутності матчів
        self.assertEqual(c.cell(202601, "ITF_QUAL")[0], DQ.UNKNOWN)
        d = DQ.Coverage()
        for i in range(60):
            d.add(mk(20190305, "ITF_QUAL"))                                 # рядки є, еталона ще немає: повнота невідома
        self.assertEqual(d.cell(201903, "ITF_QUAL")[0], DQ.UNKNOWN)

    def test_partial_month_is_not_available(self):
        c = self.cov()
        for i in range(100 - 40):
            pass
        d = DQ.Coverage()
        fill(d, (2022, 2023, 2024), (2022, 2023, 2024))
        for i in range(40):
            d.add(mk(20250305, "ITF_MAIN"))
            d.add(mk(20250305, "ITF_QUAL"))
        self.assertEqual(d.cell(202503, "ITF_QUAL")[0], DQ.UNKNOWN)          # обидві страти низькі: джерело «не живе», причину не атрибутуємо
        for i in range(50):
            d.add(mk(20250305, "ITF_MAIN"))                                  # основна сітка 90 %: джерело живе -> прогалина кваліфікацій
        self.assertEqual(d.cell(202503, "ITF_QUAL")[0], DQ.SOURCE_GAP)

    def test_window_does_not_use_future_months(self):
        c = self.cov()
        before = c.window(20250615, "ITF_QUAL")
        for i in range(500):
            c.add(mk(20250910, "ITF_QUAL"))                                  # з'явились кваліфікації ПІСЛЯ моменту рішення
        c._cache.clear()
        self.assertEqual(before, c.window(20250615, "ITF_QUAL"))

    def test_dump_load_roundtrip(self):
        c = self.cov()
        d = DQ.Coverage.load(json.loads(json.dumps(c.dump())))
        self.assertEqual(d.window(20260115, "ITF_QUAL"), c.window(20260115, "ITF_QUAL"))
        self.assertEqual(d.last, c.last)


def hist_with(n_main, n_qual, last=20251101, name="Z"):
    h = DQ.History()
    for i in range(n_main):
        h.add(mk(last - i * 3 if i < 5 else 20240101 + i, "ITF_MAIN", w=name, l=f"O{i}"))
    for i in range(n_qual):
        h.add(mk(last - 100 - i, "ITF_QUAL", w=name, l=f"P{i}"))
    h.p[name]["dates"].sort()
    return h


class PlayerAssessment(unittest.TestCase):
    def blind(self):
        c = DQ.Coverage()
        fill(c, (2022, 2023, 2024, 2025), (2022, 2023, 2024))
        return c

    def full(self):
        c = DQ.Coverage()
        fill(c, (2022, 2023, 2024, 2025), (2022, 2023, 2024, 2025))
        return c

    def test_counts_and_gaps(self):
        a = DQ.assess_player(hist_with(4, 0), self.blind(), "Z", 20260115)
        self.assertEqual((a["n"], a["q"], a["main"]), (4, 0, 4))
        self.assertIn("QUAL_COVERAGE_GAP_12M", a["gaps"])
        self.assertIn("NO_QUAL_BASE_BLIND", a["gaps"])
        self.assertNotIn("NO_QUAL_CONFIRMED", a["gaps"])

    def test_zero_quals_is_confirmed_only_if_base_collected_quals(self):
        a = DQ.assess_player(hist_with(4, 0), self.full(), "Z", 20260115)
        self.assertIn("NO_QUAL_CONFIRMED", a["gaps"])
        self.assertNotIn("NO_QUAL_BASE_BLIND", a["gaps"])

    def test_unknown_base_is_not_treated_as_blind(self):
        c = DQ.Coverage()                                                  # порожня база: нічого не відомо
        a = DQ.assess_player(hist_with(4, 0), c, "Z", 20260115)
        self.assertIn("NO_QUAL_BASE_UNKNOWN", a["gaps"])
        self.assertNotIn("NO_QUAL_BASE_BLIND", a["gaps"])

    def test_no_history_recent_and_stale(self):
        c = self.full()
        self.assertIn("NO_HISTORY", DQ.assess_player(DQ.History(), c, "Nobody", 20260115)["gaps"])
        h = hist_with(3, 0, last=20240101)
        a = DQ.assess_player(h, c, "Z", 20260115)
        self.assertEqual(a["m12"], 0)
        self.assertIn("NO_MATCHES_12M", a["gaps"])
        self.assertIn("STALE_OVER_365D", a["gaps"])

    def test_history_dump_load_gives_same_assessment(self):
        c, h = self.blind(), hist_with(8, 3)
        h2 = DQ.History.load(json.loads(json.dumps(h.dump(20251101))))
        a, b = DQ.assess_player(h, c, "Z", 20251201), DQ.assess_player(h2, c, "Z", 20251201)
        for k in ("n", "q", "main", "m12", "since", "gaps"):
            self.assertEqual(a[k], b[k], k)


class Decisions(unittest.TestCase):
    def a(self, **kw):
        base = {"n": 50, "q": 5, "main": 45, "m12": 20, "since": 10, "gaps": [], "levels": {}}
        base.update(kw)
        return base

    def test_eligible_for_established_player(self):
        r = DQ.decide(self.a(), self.a(), "W25")
        self.assertEqual(r["status"], DQ.ELIGIBLE)
        self.assertEqual(r["reasons"], [])

    def test_no_history_and_no_recent_matches_block(self):
        self.assertEqual(DQ.decide(self.a(n=0, q=0, m12=0), self.a(), "W25")["status"], DQ.INSUFFICIENT)
        self.assertEqual(DQ.decide(self.a(m12=0), self.a(), "W25")["status"], DQ.INSUFFICIENT)

    def test_zero_quals_with_blind_base_blocks_new_players_and_cautions_mid_history(self):
        blind = ["NO_QUAL_BASE_BLIND", "QUAL_COVERAGE_GAP_12M"]
        self.assertEqual(DQ.decide(self.a(n=2, q=0, gaps=blind), self.a(), "W25")["status"], DQ.INSUFFICIENT)
        mid = DQ.decide(self.a(n=15, q=0, gaps=blind), self.a(), "W25")
        self.assertEqual(mid["status"], DQ.CAUTION)
        self.assertEqual([c for c, _, _ in mid["reasons"]], ["D2"])
        self.assertEqual(DQ.decide(self.a(n=60, q=0, gaps=blind), self.a(), "W25")["status"], DQ.ELIGIBLE)

    def test_zero_quals_confirmed_by_base_is_not_a_risk(self):
        r = DQ.decide(self.a(n=15, q=0, gaps=["NO_QUAL_CONFIRMED"]), self.a(), "W25")
        self.assertEqual(r["status"], DQ.ELIGIBLE)
        self.assertEqual(r["reasons"][0][0], "OK1")

    def test_unknown_base_gives_caution_not_insufficient(self):
        r = DQ.decide(self.a(n=15, q=0, gaps=["NO_QUAL_BASE_UNKNOWN"]), self.a(), "W25")
        self.assertEqual(r["status"], DQ.CAUTION)
        self.assertEqual(r["reasons"][0][0], "D7")

    def test_level_and_unknown_level_and_main_gap_are_cautions(self):
        self.assertEqual(DQ.decide(self.a(), self.a(), "75")["status"], DQ.CAUTION)
        self.assertEqual(DQ.decide(self.a(), self.a(), None)["status"], DQ.CAUTION)
        self.assertEqual(DQ.decide(self.a(gaps=["MAIN_COVERAGE_GAP_12M"]), self.a(), "W25")["status"], DQ.CAUTION)

    def test_unknown_favourite_blocks(self):
        self.assertEqual(DQ.decide(self.a(), self.a(n=3), "W25")["status"], DQ.INSUFFICIENT)

    def test_rulesets_strict_is_never_looser_and_soft_never_stricter_than_base(self):
        order = {DQ.ELIGIBLE: 0, DQ.CAUTION: 1, DQ.INSUFFICIENT: 2}
        cases = [self.a(), self.a(n=0), self.a(n=2, q=0, gaps=["NO_QUAL_BASE_BLIND"]), self.a(n=15, q=0, gaps=["NO_QUAL_BASE_BLIND"]), self.a(n=5),
                 self.a(m12=0), self.a(gaps=["MAIN_COVERAGE_GAP_12M"]), self.a(n=15, q=0, gaps=["NO_QUAL_BASE_UNKNOWN"])]
        for c in cases:
            for lvl in ("W25", None):
                b, s, so = (order[DQ.decide(c, self.a(), lvl, rs)["status"]] for rs in ("base", "strict", "soft"))
                self.assertGreaterEqual(s, b)
                self.assertLessEqual(so, b)

    def test_evidence_ruleset_blocks_zero_quals_regardless_of_base_state(self):
        for gaps in ([], ["NO_QUAL_CONFIRMED"], ["NO_QUAL_BASE_BLIND"], ["NO_QUAL_BASE_UNKNOWN"]):
            r = DQ.decide(self.a(n=15, q=0, gaps=gaps), self.a(), "W25", "evidence")
            self.assertEqual(r["status"], DQ.INSUFFICIENT)
            self.assertEqual([c for c, _, _ in r["reasons"]], ["D9"])
        self.assertEqual(DQ.decide(self.a(n=60, q=0), self.a(), "W25", "evidence")["status"], DQ.ELIGIBLE)
        self.assertEqual(DQ.decide(self.a(m12=0), self.a(), "W25", "evidence")["status"], DQ.ELIGIBLE)          # правила 0 матчів за 12 міс. дані не підтримали
        self.assertEqual(DQ.decide(self.a(n=0, q=0, m12=0), self.a(), "W25", "evidence")["status"], DQ.INSUFFICIENT)

    def test_every_reason_has_text_and_code(self):
        r = DQ.decide(self.a(n=0, q=0, m12=0, gaps=["NO_HISTORY"]), self.a(n=1), None)
        for code, st, text in r["reasons"]:
            self.assertTrue(code and text and st in (DQ.CAUTION, DQ.INSUFFICIENT))


class AnalyzeIntegration(ModelCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.ctx = core_ctx()
        _core_index(cls.ctx)

    def ev(self, quoted):
        return core_match(self.ctx, FAV_A, FAV_B, "Hard", self.ctx["day"] + 1, False, "ok", "ok", None, quoted, 0.12, 1000.0, 0.5, 0.0)

    def fake(self, status, codes=(("D0", "тест-причина"),)):
        return {"status": status, "reasons": [(c, status, t) for c, t in codes], "ruleset": "base", "version": DQ.RULES_VERSION, "dog": None, "fav": None, "window": None, "as_of": 1}

    def test_probability_and_ev_are_independent_of_status(self):
        ev = self.ev([("U", 18.5, 9.0)])
        none = analyze_match(ev, odds_age_s=60, level=25)
        for st in (DQ.ELIGIBLE, DQ.CAUTION, DQ.INSUFFICIENT):
            a = analyze_match(ev, odds_age_s=60, level=25, dq=self.fake(st))
            for k in ("p_win", "p_win_adjusted", "ev", "ev_pessimistic", "ev_lower_bound", "min_odds_to_bet"):
                self.assertEqual(a["markets"][0][k], none["markets"][0][k], k)
            self.assertEqual(a["data_quality"]["status"], st)

    def test_insufficient_never_becomes_a_bet_and_records_reason(self):
        ev = self.ev([("U", 18.5, 9.0), ("U", 17.5, 9.0)])
        base = analyze_match(ev, odds_age_s=60, level=25)
        a = analyze_match(ev, odds_age_s=60, level=25, dq=self.fake(DQ.INSUFFICIENT))
        self.assertEqual(a["decision"], "NO_BET")
        self.assertIsNone(a["stake"])
        self.assertTrue(all(x["decision"] == "NO_BET" for x in a["markets"]))
        self.assertTrue(any("INSUFFICIENT_DATA" in g and "тест-причина" in g for g in a["match_level_reasons"]))
        self.assertIn("ДАНІ: INSUFFICIENT_DATA", render(a))
        self.assertEqual(base["decision"] in ("BET", "NO_BET"), True)

    def test_caution_does_not_block_by_default_but_strict_does(self):
        ev = self.ev([("U", 18.5, 9.0)])
        none = analyze_match(ev, odds_age_s=60, level=25)
        a = analyze_match(ev, odds_age_s=60, level=25, dq=self.fake(DQ.CAUTION))
        self.assertEqual(a["decision"], none["decision"])
        self.assertIn("невизначеність", render(a))
        s = analyze_match(ev, odds_age_s=60, level=25, dq=self.fake(DQ.CAUTION), dq_strict=True)
        self.assertEqual(s["decision"], "NO_BET")

    def test_old_model_without_dq_block_is_marked_unassessed_not_eligible(self):
        u = DQ.unassessed()
        self.assertEqual(u["status"], DQ.CAUTION)
        self.assertIn("NA", [c for c, _, _ in u["reasons"]])

    def test_build_writes_dq_file_and_ctx_has_live(self):
        from itfbot.config import DQ_FILE
        self.assertTrue(os.path.exists(DQ_FILE))
        self.assertIsNotNone(self.ctx["dq"])
        r = self.ctx["dq"].decide_match(FAV_B, FAV_A, 20250601, 25)
        self.assertIn(r["status"], (DQ.ELIGIBLE, DQ.CAUTION, DQ.INSUFFICIENT))
        self.assertIsNotNone(r["window"])

    def test_cli_analyze_shows_data_status(self):
        code, out, err = run_cli("analyze", FAV_A, FAV_B, "--surface", "Hard", "--lines", "17.5=2.0", "--odds-age-min", "1", "--level", "25")
        self.assertEqual(code, 0, err)
        self.assertIn("ДАНІ:", out)
        code, out, _ = run_cli("analyze", FAV_A, FAV_B, "--lines", "17.5=2.0", "--odds-age-min", "1", "--level", "25", "--json")
        self.assertIn("data_quality", json.loads(out))


class CompetitionIntegration(ModelCase):
    def setUp(self):
        if os.path.exists(C.COMP_LOG):
            os.remove(C.COMP_LOG)

    def test_comp_decide_records_status_and_reasons_separately_from_probability(self):
        run_cli("comp-start", "--bankroll", "1000")
        start_iso = future_iso()
        t, st = time.time(), calendar.timegm(time.strptime(start_iso, "%Y-%m-%dT%H:%M:%S"))
        for line, odds in (("17.5", 2.0), ("18.5", 9.0)):
            O.add_obs(FAV_A, FAV_B, start_iso[:10], "superbet.pl", "U", line, "under", odds, t - 60, st, "oddspapi", now=t - 59)           # кеф Superbet у книзі
        code, out, err = run_cli("comp-decide", "--draw", "main", FAV_A, FAV_B, "--surface", "Hard", "--lines", "17.5=2.0 18.5=9.0", "--odds-age-min", "1", "--start", start_iso, "--level", "25")
        self.assertEqual(code, 0, err)
        preds = [r["data"] for r in C.read_ledger(C.COMP_LOG) if r["type"] == "pred"]
        self.assertEqual(len(preds), 2)
        for p in preds:
            self.assertIn(p["data_status"], (DQ.ELIGIBLE, DQ.CAUTION, DQ.INSUFFICIENT))
            self.assertEqual(p["data_rules"], DQ.RULES_VERSION)
            self.assertIsInstance(p["data_reasons"], list)
            self.assertIn("p_win", p)
            self.assertIn("ev", p)
            if p["data_status"] == DQ.INSUFFICIENT:
                self.assertEqual(p["stake"], 0.0)
        code, out, _ = run_cli("comp-report")
        self.assertIn("Якість даних", out)

    def test_old_ledger_records_without_status_still_report(self):
        C.append_record("start", {"name": "t", "initial_bankroll": 1000.0, "book": "PZBuk", "tax": 0.12, "push_refund": "after_tax", "from": "", "to": ""})
        C.record_prediction("m", "Ann A", "Bea B", "2030-03-17", 4_000_000_000.0, [{"kind": "U", "key": "16.5", "odds": 2.0, "p_win": 0.6, "p_push": 0.0, "ev": 0.1,
                                                                             "ev_low": 0.0, "stake": 0.0, "odds_source": "book"}], "Ann A", 25, now=1.0)
        txt = C.render_report(C.read_ledger())
        self.assertIn("не записано (старий журнал)", txt)

    def test_report_has_data_quality_section(self):
        code, out, err = run_cli("report")
        self.assertEqual(code, 0, err)
        self.assertIn("7. ЯКІСТЬ ДАНИХ ДЛЯ РІШЕНЬ", out)


class WalkForwardNoLeak(TmpCase):
    def test_statuses_of_rows_do_not_depend_on_later_matches_and_blocked_share_is_valid(self):
        write_db(self.path("data"), make_rows((2022, 2023, 2024, 2025)))
        import itfbot.data as dm
        with mock.patch.object(dm, "DATA_DIR", self.path("data")):
            matches = load_matches(identity=False)
        folds = [(20250101, 20250701)]

        def go(ms):
            ms = copy.deepcopy(ms)
            col = walkforward.collect(ms, [], True)
            return DW.annotate(ms, walkforward.run_walkforward(col, folds))
        base = go(matches)
        changed = copy.deepcopy(matches)
        for m in changed:
            if m["date"] >= 20250701:
                m["w"], m["l"] = m["l"], m["w"]
                m["rd"] = "Q1"
        alt = go(changed)
        self.assertGreater(len(base), 300)
        self.assertEqual(len(base), len(alt))
        for a, b in zip(base, alt):
            self.assertEqual({k: v["status"] for k, v in a["dq"].items()}, {k: v["status"] for k, v in b["dq"].items()})
            self.assertEqual(a["dq_dog"], b["dq_dog"])
        t = DW.variant_table(base)
        self.assertEqual(t["production"]["kept_share"], 1.0)
        for v in ("base", "base_eligible", "strict", "soft"):
            if not t[v].get("skipped"):
                self.assertLessEqual(t[v]["n"], t["production"]["n"])
        self.assertLessEqual(t["strict"]["n"], t["base_eligible"]["n"] if not t["strict"].get("skipped") else 10 ** 9)

    def test_allowed_is_monotone(self):
        r = {"dq": {rs: {"status": DQ.CAUTION} for rs in DQ.RULESETS}}
        self.assertTrue(DW.allowed(r, "production") and DW.allowed(r, "base") and DW.allowed(r, "soft"))
        self.assertFalse(DW.allowed(r, "base_eligible") or DW.allowed(r, "strict"))
        r["dq"]["base"]["status"] = DQ.INSUFFICIENT
        self.assertFalse(DW.allowed(r, "base"))


if __name__ == "__main__":
    unittest.main()


class StatusCmd(ModelCase):
    def test_data_quality_command_prints_coverage_and_player(self):
        code, out, err = run_cli("data-quality", "--player", FAV_A)
        self.assertEqual(code, 0, err)
        self.assertIn("ITF_QUAL", out)
        self.assertIn(FAV_A, out)

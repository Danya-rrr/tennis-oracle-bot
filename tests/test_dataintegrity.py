"""Аудит бази, знімки/відкат/імпорт, walk-forward без витоку, книга кефів і CLV, єдиний звіт."""
import copy, csv, json, os, time, unittest
from unittest import mock

from helpers import FAV_A, FAV_B, ModelCase, TmpCase, make_rows, run_cli, write_db
from itfbot import competition as C
from itfbot import dataaudit, oddsbook, walkforward
from itfbot.data import load_matches

COLS = ["tourney_id", "tourney_name", "surface", "draw_size", "tourney_level", "tourney_date", "match_num", "winner_id", "winner_name",
        "loser_id", "loser_name", "score", "round"]


def row(tid="2024-A", d=20240108, n=1, w="Ann A", l="Bea B", wid="1", lid="2", sc="6-1 6-2", rd="R32", lvl="W15", draw=32):
    return dict(zip(COLS, [tid, f"{lvl} Town", "Hard", draw, lvl, d, n, wid, w, lid, l, sc, rd]))


def write_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, COLS)
        w.writeheader()
        w.writerows(rows)


class AuditFindsInjectedFaults(TmpCase):
    def setUp(self):
        super().setUp()
        self.d = self.path("d")
        os.makedirs(self.d)

    def run_audit(self, rows, name="wta_matches_qual_itf_2024.csv"):
        write_csv(os.path.join(self.d, name), rows)
        return dataaudit.audit(self.d, today=__import__("datetime").date(2026, 11, 14))

    def test_each_fault_is_counted(self):
        rows = [row(n=1), row(n=1),                                         # точний дублікат
                row(n=2, w="Cat C", l="Dee D", wid="3", lid="4"),
                row(n=3, w="Cat C", l="Eve E", wid="3", lid="5", rd="R16"),  # Cat C грає далі: нормально
                row(n=4, w="Dee D", l="Fay F", wid="4", lid="6", rd="QF"),   # Dee D програла в R32 і грає в QF: суперечність
                row(n=5, w="Gia G", l="Gia G", wid="7", lid="7"),            # переможець = суперник
                row(n=6, w="Hed H", l="Ivy I", wid="8", lid="9", d=20241345),  # неіснуюча дата
                row(n=7, w="Ann A", l="Jo J", wid="99", lid="10", tid="2024-B"),   # те саме ім'я, інший ID
                row(n=8, w="Kim K", l="Lia L", wid="11", lid="12", sc="garbage"),
                row(n=9, w="Mia M", l="Nia N", wid="13", lid="14", sc="W/O"),
                row(n=10, w="Zoë Ż", l="Pat P", wid="15", lid="16"), row(n=11, w="Zoe Z", l="Pat P", wid="17", lid="16", tid="2024-C")]
        c = self.run_audit(rows)["counts"]
        self.assertEqual(c["точні дублікати рядків"], 1)
        self.assertEqual(c["дублікати (турнір+раунд+пара)"], 1)
        self.assertEqual(c["грає після поразки в тому самому турнірі"], 1)
        self.assertEqual(c["переможець = суперник"], 1)
        self.assertEqual(c["битий рядок (дата або імена)"], 1)
        self.assertEqual(c["імена з кількома ID"], 1)
        self.assertEqual(c["рахунок не розпізнано"], 1)
        self.assertEqual(c["W/O або DEF (виключаються з навчання)"], 1)
        self.assertGreaterEqual(c["різні написання з однаковим нормалізованим іменем"], 1)

    def test_clean_file_has_no_serious_problems_and_lucky_loser_is_not_flagged(self):
        rows = [row(n=1, rd="Q2", w="Ann A", l="Bea B"), row(n=2, rd="R32", w="Bea B", l="Cat C", wid="2", lid="3")]   # Bea B: lucky loser після поразки в Q2
        rep = self.run_audit(rows)
        self.assertNotIn("грає після поразки в тому самому турнірі", rep["counts"])
        self.assertEqual(rep["counts"].get("точні дублікати рядків", 0), 0)

    def test_missing_qualifying_is_reported_against_earlier_years(self):
        def year(y, q):
            rs = [row(tid=f"{y}-T{i}", d=y * 10000 + 108, n=i, w=f"P{i}", l=f"Q{i}", wid=str(i), lid=str(1000 + i), rd="Q1" if q else "R32") for i in range(6000)]
            return rs
        for y, q in ((2022, True), (2023, True), (2024, True), (2025, False)):
            write_csv(os.path.join(self.d, f"wta_matches_qual_itf_{y}.csv"), year(y, q))
        rep = dataaudit.audit(self.d, today=__import__("datetime").date(2026, 11, 14))
        self.assertTrue(any("2025" in p and "кваліфікац" in p for p in rep["problems"]))
        self.assertEqual(rep["qual_share"][2025][0], 0.0)

    def test_audit_does_not_modify_files(self):
        write_csv(os.path.join(self.d, "wta_matches_qual_itf_2024.csv"), [row()])
        before = dataaudit._sha(os.path.join(self.d, "wta_matches_qual_itf_2024.csv"))
        dataaudit.audit(self.d)
        self.assertEqual(before, dataaudit._sha(os.path.join(self.d, "wta_matches_qual_itf_2024.csv")))


class SnapshotRollbackImport(TmpCase):
    def setUp(self):
        super().setUp()
        self.data, self.snap = self.path("data"), self.path("snaps")
        os.makedirs(self.data, exist_ok=True)
        self.f = os.path.join(self.data, "wta_matches_qual_itf_2024.csv")
        write_csv(self.f, [row(n=1), row(n=2, w="Cat C", l="Dee D", wid="3", lid="4")])

    def test_snapshot_verify_and_rollback_restores_bytes(self):
        name, man = dataaudit.snapshot("t", self.data, self.snap)
        orig = dataaudit._sha(self.f)
        write_csv(self.f, [row(n=1)])                                       # «зіпсували» базу
        write_csv(os.path.join(self.data, "extra.csv"), [row(n=9)])
        ok, bad, _ = dataaudit.verify_snapshot(name, self.snap)
        self.assertTrue(ok)
        pre, n = dataaudit.rollback(name, self.data, self.snap)
        self.assertEqual(dataaudit._sha(self.f), orig)
        self.assertFalse(os.path.exists(os.path.join(self.data, "extra.csv")))
        self.assertTrue(dataaudit.verify_snapshot(pre, self.snap)[0])          # поточний стан перед відкатом теж збережено
        self.assertEqual(n, 1)

    def test_corrupt_snapshot_refuses_rollback(self):
        name, _ = dataaudit.snapshot("t", self.data, self.snap)
        with open(os.path.join(self.snap, name, "wta_matches_qual_itf_2024.csv"), "a") as fh:
            fh.write("tamper\n")
        with self.assertRaises(ValueError):
            dataaudit.rollback(name, self.data, self.snap)

    def test_import_plan_new_extend_lossy_and_apply_snapshots_first(self):
        src = self.path("src")
        os.makedirs(src)
        write_csv(os.path.join(src, "wta_matches_qual_itf_2025.csv"), [row(n=1, tid="2025-A")])                          # новий файл
        write_csv(os.path.join(src, "wta_matches_qual_itf_2024.csv"), [row(n=1), row(n=2, w="Cat C", l="Dee D", wid="3", lid="4"), row(n=3, w="X X", l="Y Y", wid="5", lid="6")])
        plan = {x["file"]: x for x in dataaudit.plan_import(src, self.data)}
        self.assertEqual(plan["wta_matches_qual_itf_2025.csv"]["action"], "new")
        self.assertEqual((plan["wta_matches_qual_itf_2024.csv"]["action"], plan["wta_matches_qual_itf_2024.csv"]["add"]), ("extend", 1))
        name, n = dataaudit.apply_import(src, list(plan.values()), self.data, self.snap)
        self.assertEqual(n, 2)
        self.assertTrue(os.path.exists(os.path.join(self.snap, name, "MANIFEST.json")))
        # імпорт, що втрачає рядки, відхиляється без --force
        write_csv(os.path.join(src, "wta_matches_qual_itf_2024.csv"), [row(n=1)])
        plan = dataaudit.plan_import(src, self.data)
        self.assertEqual([x["action"] for x in plan if x["file"].endswith("2024.csv")], ["lossy"])
        with self.assertRaises(ValueError):
            dataaudit.apply_import(src, plan, self.data, self.snap)

    def test_cli_rollback_needs_yes_and_import_is_dry_by_default(self):
        src = self.path("src2")
        os.makedirs(src)
        write_csv(os.path.join(src, "wta_matches_qual_itf_2030.csv"), [row(n=1)])
        code, out, _ = run_cli("data-import", src)
        self.assertEqual(code, 0)
        self.assertIn("Лише звіт", out)
        self.assertFalse(os.path.exists(os.path.join(self.data, "wta_matches_qual_itf_2030.csv")))
        self.assertEqual(run_cli("data-snapshot")[0], 0)
        name = sorted(os.listdir(dataaudit.SNAP_DIR))[0]
        self.assertNotEqual(run_cli("data-rollback", name)[0], 0)
        self.assertEqual(run_cli("data-rollback", name, "--yes")[0], 0)


class WalkForwardMath(unittest.TestCase):
    def test_folds_cover_range_without_overlap(self):
        f = walkforward.make_folds(20220101, 20230701, 6)
        self.assertEqual(f, [(20220101, 20220701), (20220701, 20230101), (20230101, 20230701)])
        self.assertEqual(walkforward.make_folds(20220101, 20220401, 6), [(20220101, 20220401)])

    def test_metrics_known_values(self):
        m = walkforward.metrics([(0.8, 1.0), (0.2, 0.0), (0.5, 1.0), (0.5, 0.0)])
        self.assertAlmostEqual(m["brier"], (0.04 + 0.04 + 0.25 + 0.25) / 4)
        self.assertAlmostEqual(m["bias"], (0.8 + 0.2 + 0.5 + 0.5 - 2.0) / 4)
        perfect = walkforward.metrics([(0.15, 0.0)] * 85 + [(0.15, 1.0)] * 15)
        self.assertAlmostEqual(perfect["ece"], 0.0, places=9)

    def test_bootstrap_is_deterministic_and_ci_contains_point_estimate(self):
        import random
        rnd = random.Random(3)
        rows = []
        for d in range(20240101, 20240131):
            for _ in range(40):
                p = rnd.uniform(0.2, 0.8)
                rows.append({"d": d, "y": {16.5: 1.0 if rnd.random() < p else 0.0}, "p": {"production": {16.5: p}, "alt": {16.5: 0.5}}})
        a = walkforward.block_bootstrap(rows, ["production", "alt"], 16.5)
        b = walkforward.block_bootstrap(rows, ["production", "alt"], 16.5)
        self.assertEqual(a, b)
        pt = walkforward.metrics([(r["p"]["production"][16.5], r["y"][16.5]) for r in rows])["brier"]
        lo, hi = a["production"]["brier"]
        self.assertLessEqual(lo, pt)
        self.assertGreaterEqual(hi, pt)
        self.assertLess(a["alt"]["d_brier_vs_prod"][0], a["alt"]["d_brier_vs_prod"][1])

    def test_shift_fit_direction_and_shrinkage(self):
        lg = walkforward._logit
        self.assertLess(walkforward.fit_shift([(lg(0.7), 0.0)] * 100, 5.0), -0.5)
        self.assertGreater(walkforward.fit_shift([(lg(0.3), 1.0)] * 100, 5.0), 0.5)
        self.assertAlmostEqual(walkforward.fit_shift([], 5.0), 0.0)


class WalkForwardNoLeak(TmpCase):
    def test_predictions_of_a_fold_do_not_depend_on_later_results(self):
        write_db(self.path("data"), make_rows((2022, 2023, 2024, 2025)))
        import itfbot.data as data_mod
        with mock.patch.object(data_mod, "DATA_DIR", self.path("data")):
            matches = load_matches()
        folds = [(20250101, 20250701)]

        def go(ms):
            col = walkforward.collect(copy.deepcopy(ms), [], True)
            return walkforward.run_walkforward(col, folds)
        base = go(matches)
        changed = copy.deepcopy(matches)
        for m in changed:
            if m["date"] >= 20250701:                             # переписуємо ТІЛЬКИ результати після фолду
                m["w"], m["l"] = m["l"], m["w"]
                m["total"] = 60
                if m.get("gw") is not None:
                    m["gw"], m["gl"] = m["gl"], m["gw"] + 9
        alt = go(changed)
        self.assertGreater(len(base), 500)
        self.assertEqual(len(base), len(alt))
        for a, b in zip(base, alt):
            self.assertEqual(a["p"], b["p"])
            self.assertEqual(a["y"], b["y"])
        # а зміна результатів ДО фолду прогнози змінює (тест чутливий)
        changed2 = copy.deepcopy(matches)
        for m in changed2:
            if m["date"] < 20250101:
                m["total"] = 8 if m["total"] is not None else None
        col = walkforward.collect(changed2, [], True)
        alt2 = walkforward.run_walkforward(col, folds)
        self.assertNotEqual([r["p"]["production"] for r in base[:50]], [r["p"]["production"] for r in alt2[:50]])

    def test_every_config_present_and_probabilities_valid(self):
        write_db(self.path("data"), make_rows((2022, 2023, 2024, 2025)))
        import itfbot.data as data_mod
        with mock.patch.object(data_mod, "DATA_DIR", self.path("data")):
            matches = load_matches()
        col = walkforward.collect(matches, [], True)
        rows = walkforward.run_walkforward(col, [(20240701, 20250101), (20250101, 20250701)])
        self.assertGreater(len(rows), 500)
        for r in rows[:300]:
            for cfg in walkforward.BASE_CFGS:
                for L, p in r["p"][cfg].items():
                    self.assertTrue(0.0 < p < 1.0, (cfg, L, p))
        ev = walkforward.evaluate(rows, [c for c in walkforward.BASE_CFGS if c in rows[0]["p"]])
        self.assertIn("production", ev["ITF основна сітка"]["cfg"])
        self.assertTrue(ev["WTA-тур (не ITF)"]["skipped"])


class OddsBook(TmpCase):
    def setUp(self):
        super().setUp()
        self.log = self.path("odds.jsonl")

    def add(self, odds, ts, book="PZBuk", line="16.5", start=None, **kw):
        now = kw.pop("now", 10_000)
        return oddsbook.add_obs("Ann A", "Bea B", "2030-03-17", book, "U", line, "under", odds, ts, start, "t", self.log, now=now, **kw)

    def test_validation_rejects_nonsense(self):
        for bad in (1.0, 0.5, float("nan"), 5000, "x", None):
            with self.assertRaises(ValueError):
                self.add(bad, 100)
        with self.assertRaises(ValueError):
            self.add(2.0, 100_000)                                      # з майбутнього
        with self.assertRaises(ValueError):
            oddsbook.add_obs("A", "B", "", "b", "U", "16.5", "under", 2.0, 1, None, "t", self.log, now=10)    # без дня
        with self.assertRaises(ValueError):
            oddsbook.add_obs("A", "B", "2030-01-01", "b", "ZZ", "1", "x", 2.0, 1, None, "t", self.log, now=10)

    def test_series_open_close_and_movement(self):
        for o, t in ((2.00, 1000), (1.90, 2000), (1.80, 3000)):
            self.add(o, t, start=5000)
        self.add(1.50, 6000, start=5000)                                  # після старту: не закриття, а порушення
        ser = oddsbook.series(oddsbook.read_obs(self.log))
        (v,) = ser.values()
        first, last, reliable = oddsbook.open_close(v)
        self.assertEqual((first["odds"], last["odds"], reliable), (2.0, 1.8, True))
        probs, _ = oddsbook.check_series(ser)
        self.assertEqual(probs["спостереження після старту матчу"], 1)

    def test_jump_and_single_observation_detected(self):
        self.add(2.0, 1000)
        self.add(3.5, 1060)                                               # +75 % за хвилину
        oddsbook.add_obs("C C", "D D", "2030-03-17", "PZBuk", "U", "15.5", "under", 2.0, 1000, None, "t", self.log, now=10_000)
        probs, ex = oddsbook.check_series(oddsbook.series(oddsbook.read_obs(self.log)))
        self.assertEqual(probs["стрибок кефа >35 % за <10 хв"], 1)
        self.assertEqual(probs["ряд з одним спостереженням (немає руху й закриття)"], 1)

    def test_clv_uses_only_real_later_observations(self):
        self.start_comp()
        # закриття пізніше за кеф прогнозу, записане до старту й близько до нього (після виправлення D2/D3 далі за поріг закриттям не є)
        self.add(1.80, 19_900, start=20_000, now=19_950)
        obs = oddsbook.read_obs(self.log)
        _, preds = C.build_view(C.read_ledger(self.clog))
        pairs = oddsbook.clv_pairs(preds, obs)
        self.assertEqual(len(pairs), 1)
        self.assertAlmostEqual(pairs[0][4], 2.0 / 1.8 - 1)
        st = oddsbook.clv_stats(pairs)
        self.assertEqual(st["n"], 1)
        self.assertIsNone(st["se"])
        self.assertEqual(oddsbook.clv_pairs(preds, []), [])                # закриття не було: CLV не вигадується
        before = [dict(o, obs_ts=500.0) for o in obs]                      # спостереження ДО прогнозу закриттям не є
        self.assertEqual(oddsbook.clv_pairs(preds, before), [])

    def start_comp(self):
        self.clog = self.path("comp.jsonl")
        C.append_record("start", {"name": "t", "initial_bankroll": 1000.0, "book": "PZBuk", "tax": 0.12, "push_refund": "after_tax", "from": "", "to": ""}, self.clog, now=1)
        C.record_prediction("m", "Ann A", "Bea B", "2030-03-17", 20_000, [{"kind": "U", "key": "16.5", "odds": 2.0, "p_win": 0.6, "p_push": 0.0, "ev": 0.1, "ev_low": 0.0, "stake": 10.0, "odds_source": "book"}],
                            "Ann A", 25, now=8000, path=self.clog, odds_age_s=60)

    def test_import_oddspapi_idempotent_and_skips_rows_without_day(self):
        src = self.path("op.csv")
        with open(src, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["ts", "fixture", "day", "p1", "p2", "book", "odds1", "odds2", "under_lines"])
            w.writerow(["2026-11-13 10:00", "f1", "2026-11-14", "Ann A", "Bea B", "superbet.pl", "1.2", "4.5", "15.5@2.1 16.5@1.8"])
            w.writerow(["2026-11-13 11:00", "f1", "", "Ann A", "Bea B", "superbet.pl", "1.2", "4.5", "16.5@1.8"])
        with mock.patch.object(oddsbook.time, "time", return_value=time.mktime(time.strptime("2026-11-14", "%Y-%m-%d"))):
            a1 = oddsbook.import_oddspapi(src, self.log)
            a2 = oddsbook.import_oddspapi(src, self.log)
        self.assertEqual(a1, (4, 0, 1))                                    # 2 ML + 2 лінії; рядок без дня пропущено
        self.assertEqual(a2, (0, 4, 1))
        self.assertTrue(C.verify_ledger(C.read_ledger(self.log))[0])

    def test_report_without_data_says_no_clv_and_no_fake(self):
        txt = oddsbook.render_odds_report([], [], [], True, "x")
        self.assertIn("Синтетичні кефи не підставляються", txt)
        self.assertIn("CLV: немає жодної позиції", txt)

    def test_positions_close_odds_enter_clv(self):
        pos = [{"odds": "2.0", "close_odds": "1.8", "outcome": "W", "p1": "A", "p2": "B", "kind": "U", "key": "16.5"},
               {"odds": "2.0", "close_odds": "", "outcome": "W", "p1": "A", "p2": "B", "kind": "U", "key": "15.5"}]
        pairs = oddsbook.clv_pairs([], [], pos)
        self.assertEqual(len(pairs), 1)


class OddsCli(ModelCase):
    def test_log_and_report_flow_in_sandbox(self):
        self.assertTrue(oddsbook.ODDS_BOOK.startswith(self.tmp))
        if os.path.exists(oddsbook.ODDS_BOOK):
            os.remove(oddsbook.ODDS_BOOK)
        code, out, err = run_cli("odds-log", "Ann A", "Bea B", "--book", "PZBuk", "--market", "u16.5", "--odds", "1.95", "--day", "2030-03-17", "--age-min", "5")
        self.assertEqual(code, 0, err)
        self.assertNotEqual(run_cli("odds-log", "Ann A", "Bea B", "--book", "PZBuk", "--market", "u16.5", "--odds", "0.9", "--day", "2030-03-17")[0], 0)
        self.assertNotEqual(run_cli("odds-log", "Ann A", "Bea B", "--book", "PZBuk", "--market", "ML", "--sel", "x", "--odds", "1.9", "--day", "2030-03-17")[0], 0)
        code, out, _ = run_cli("odds-report")
        self.assertEqual(code, 0)
        self.assertIn("спостережень 1", out)


class UnifiedReport(ModelCase):
    def test_report_runs_without_inputs_and_lists_problems_honestly(self):
        code, out, err = run_cli("report")
        self.assertEqual(code, 0, err)
        for needle in ("1. ПОВНОТА", "2-3.", "4. CLV", "5. ПРОГНОЗИ", "6. ВИЯВЛЕНІ ПРОБЛЕМИ", "walk-forward не запускався"):
            self.assertIn(needle, out)
        self.assertIn("немає жодного зафіксованого прогнозу", out)

    def test_report_with_walkforward_json_and_no_profit_claim(self):
        res = {"step_months": 6, "folds": [[20250101, 20250701]], "line": 16.5,
               "production_train": {"segments": {"ITF основна сітка": {"n": 1000, "cfg": {
                   "production": {"n": 1000, "brier": 0.19, "log_loss": 0.56, "ece": 0.01, "bias": 0.0, "ci": {"brier": [0.18, 0.2]}},
                   "alt": {"n": 1000, "brier": 0.18, "log_loss": 0.55, "ece": 0.01, "bias": 0.0, "ci": {"d_brier_vs_prod": [-0.02, -0.001]}}}}}, "folds": []}}
        p = self.path("wf.json")
        json.dump(res, open(p, "w"))
        code, out, _ = run_cli("report", "--wf-json", p)
        self.assertEqual(code, 0)
        self.assertIn("конфігурація alt краща за production", out)
        self.assertNotIn("Прибутковість доведена", out)


if __name__ == "__main__":
    unittest.main()

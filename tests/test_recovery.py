"""Імпорт з перевіркою якості й походженням, повнота ITF, ознаки повноти історії без витоку, вилучення даних, регресія з кластерними SE."""
import copy, csv, datetime, os, unittest
from unittest import mock

from helpers import TmpCase, make_rows, run_cli, write_db
from itfbot import backfill_guard as G
from itfbot import dataaudit, gapresearch as GR, ledger, recovery, walkforward
from itfbot.data import load_matches
from test_dataintegrity import COLS, row, write_csv


class Gate(TmpCase):
    def setUp(self):
        super().setUp()
        self.data, self.src, self.snap = self.path("data"), self.path("src"), self.path("snaps")
        os.makedirs(self.data, exist_ok=True)
        os.makedirs(self.src)
        write_csv(os.path.join(self.data, "wta_matches_qual_itf_2024.csv"), [row(n=1), row(n=2, w="Cat C", l="Dee D", wid="3", lid="4")])

    def gate(self):
        return G.gate(self.src, self.data, today=datetime.date(2026, 11, 14))

    def test_clean_new_file_has_no_blockers_and_counts_main_vs_qual(self):
        write_csv(os.path.join(self.src, "wta_matches_qual_itf_2025.csv"),
                  [row(tid="2025-A", d=20250106, n=1, w="Eve E", l="Fay F", wid="5", lid="6"), row(tid="2025-A", d=20250106, n=2, w="Gia G", l="Hed H", wid="7", lid="8", rd="Q1")])
        g = self.gate()
        self.assertEqual(g["blockers"], [])
        self.assertEqual((g["added_main"], g["added_qual"]), (1, 1))
        self.assertEqual(g["added_by_year"][2025], 2)

    def test_blockers_for_bad_dates_future_names_and_id_conflicts(self):
        write_csv(os.path.join(self.src, "wta_matches_qual_itf_2025.csv"),
                  [row(tid="2025-B", d=20251345, n=1, w="Eve E", l="Fay F", wid="5", lid="6"),
                   row(tid="2025-B", d=20270105, n=2, w="Eve E", l="Gia G", wid="5", lid="7"),
                   row(tid="2025-B", d=20250105, n=3, w="Zed Z", l="Zed Z", wid="9", lid="10"),
                   row(tid="2025-B", d=20250105, n=4, w="Wrong Name", l="Hed H", wid="1", lid="8")])        # ID 1 у базі = «Ann A»
        b = " ".join(self.gate()["blockers"])
        for needle in ("некоректні дати", "дати з майбутнього", "некоректні імена", "конфлікти ID"):
            self.assertIn(needle, b)

    def test_rows_already_present_are_not_counted_and_cross_file_duplicate_warned(self):
        write_csv(os.path.join(self.src, "wta_matches_qual_itf_2024.csv"), [row(n=1)])                     # той самий рядок
        write_csv(os.path.join(self.src, "wta_matches_qual_itf_2023.csv"), [row(tid="OTHER", n=9)])        # той самий матч під іншим tourney_id
        g = self.gate()
        self.assertEqual(g["files"]["wta_matches_qual_itf_2024.csv"]["вже є"], 1)
        self.assertTrue(any("той самий матч" in w for w in g["warnings"]))

    def test_cli_apply_requires_provenance_blocks_repeat_and_rolls_back(self):
        f = os.path.join(self.src, "wta_matches_qual_itf_2025.csv")
        write_csv(f, [row(tid="2025-A", d=20250106, n=1, w="Eve E", l="Fay F", wid="5", lid="6")])
        sha_before = dataaudit._sha(os.path.join(self.data, "wta_matches_qual_itf_2024.csv"))
        self.assertEqual(run_cli("data-import", self.src)[0], 0)                                           # лише звіт
        self.assertFalse(os.path.exists(os.path.join(self.data, "wta_matches_qual_itf_2025.csv")))
        code, _, err = run_cli("data-import", self.src, "--apply")
        self.assertNotEqual(code, 0)
        self.assertIn("--source", err)
        code, out, err = run_cli("data-import", self.src, "--apply", "--source", "TestSrc", "--license", "CC0", "--url", "http://x")
        self.assertEqual(code, 0, err)
        self.assertTrue(os.path.exists(os.path.join(self.data, "wta_matches_qual_itf_2025.csv")))
        prov = G.provenance()
        self.assertEqual((prov[0]["data"]["source"], prov[0]["data"]["license"]), ("TestSrc", "CC0"))
        self.assertTrue(ledger.verify_ledger(ledger.read_ledger(G.PROV_LOG))[0])
        code, out, err = run_cli("data-import", self.src, "--apply", "--source", "TestSrc", "--license", "CC0")        # повторний імпорт
        self.assertNotEqual(code, 0)
        self.assertEqual(dataaudit._sha(os.path.join(self.data, "wta_matches_qual_itf_2024.csv")), sha_before)
        snap = prov[0]["data"]["snapshot_before"]
        self.assertEqual(run_cli("data-rollback", snap, "--yes")[0], 0)
        self.assertFalse(os.path.exists(os.path.join(self.data, "wta_matches_qual_itf_2025.csv")))

    def test_blocked_import_changes_nothing(self):
        write_csv(os.path.join(self.src, "wta_matches_qual_itf_2025.csv"), [row(tid="2025-B", d=20250105, n=4, w="Wrong Name", l="Hed H", wid="1", lid="8")])
        code, _, err = run_cli("data-import", self.src, "--apply", "--source", "S", "--license", "L")
        self.assertNotEqual(code, 0)
        self.assertIn("заблоковано", err)
        self.assertFalse(os.path.exists(os.path.join(self.data, "wta_matches_qual_itf_2025.csv")))
        self.assertFalse(os.path.exists(G.PROV_LOG))


class Coverage(TmpCase):
    def test_scan_counts_main_qual_and_missing_predecessor(self):
        d = self.path("d")
        os.makedirs(d)
        rows = []
        for i in range(8):                                                        # R16: 8 матчів, переможниці p0..p7
            rows.append(row(tid="2024-X", d=20240108, n=i, w=f"P{i}", l=f"L{i}", wid=str(i), lid=str(100 + i), rd="R16", draw=16))
        for i in range(4):                                                        # QF: P0..P3, але один з них (P9) без виграного R16
            rows.append(row(tid="2024-X", d=20240108, n=20 + i, w=f"P{i}" if i < 3 else "P9", l=f"P{i + 4}", wid=str(i), lid=str(i + 4), rd="QF", draw=16))
        rows.append(row(tid="2024-X", d=20240108, n=40, w="Q1w", l="Q1l", wid="50", lid="51", rd="Q1", draw=16))
        write_csv(os.path.join(d, "wta_matches_qual_itf_2024.csv"), rows)
        sc = recovery.scan(d)
        t = list(sc["tourn"].values())[0]
        self.assertEqual((t["main"], t["qual"]), (12, 1))
        self.assertEqual(sc["flagged"][2024], 1)                                    # лише P9
        sm = recovery.summarize(sc, 2024, 12)
        self.assertEqual(sm["years"][2024]["tournaments_with_qual"], 1)
        self.assertIn("P9", [p for _, p, _ in sm["top_players"]])
        self.assertIn("ПОВНОТА ITF", recovery.render(sm, 2024))


class Research(TmpCase):
    def setUp(self):
        super().setUp()
        write_db(self.path("data"), make_rows((2022, 2023, 2024, 2025)))
        import itfbot.data as dm
        with mock.patch.object(dm, "DATA_DIR", self.path("data")):
            self.matches = load_matches(identity=False)

    def rows(self, matches):
        col = walkforward.collect(copy.deepcopy(matches), [], True)
        rows = walkforward.run_walkforward(col, [(20250101, 20250701)])
        return col, GR.player_features(col, rows)

    def test_features_use_only_the_past(self):
        col, base = self.rows(self.matches)
        self.assertGreater(len(base), 300)
        changed = copy.deepcopy(self.matches)
        for m in changed:
            if m["date"] >= 20250101:                     # змінюємо ВСЕ від початку фолду, окрім самого матчу не можна: беремо лише після фолду
                pass
        for m in changed:
            if m["date"] >= 20250701:
                m["w"], m["l"] = m["l"], m["w"]
        _, alt = self.rows(changed)
        keys = ("f_n", "f_m12", "f_season", "f_since", "f_q", "f_est", "g_rows12", "g_qshare12")
        for a, b in zip(base, alt):
            self.assertEqual([a[k] for k in keys], [b[k] for k in keys])

    def test_feature_values_are_consistent(self):
        _, rows = self.rows(self.matches)
        for r in rows[:200]:
            self.assertGreaterEqual(r["f_n"], r["f_m12"])
            self.assertGreaterEqual(r["f_m12"], 0)
            self.assertLessEqual(r["f_q"], r["f_n"])
            self.assertTrue(r["f_since"] is None or r["f_since"] >= 0)
            self.assertTrue(0.0 <= (r["g_qshare12"] or 0) <= 1.0)

    def test_thin_is_deterministic_and_only_after_cutoff(self):
        a = GR.thin(self.matches, 20240101, drop_qual=True, p_tourn=0.5, seed=5)
        b = GR.thin(self.matches, 20240101, drop_qual=True, p_tourn=0.5, seed=5)
        others = {len(GR.thin(self.matches, 20240101, drop_qual=True, p_tourn=0.5, seed=sd)) for sd in range(6, 12)}
        self.assertEqual(len(a), len(b))
        self.assertTrue(others - {len(a)} or len(others) > 1)                 # інше зерно дає іншу вибірку (у синтетиці лише 3 турніри на рік)
        self.assertEqual([m for m in a if m["date"] < 20240101], [m for m in self.matches if m["date"] < 20240101])
        self.assertFalse(any(m["rd"] in ("Q1", "Q2") and m["date"] >= 20240101 for m in a))
        self.assertTrue(any(m["rd"] in ("Q1", "Q2") and m["date"] < 20240101 for m in a))
        self.assertLess(len(a), len(self.matches))

    def test_ols_recovers_a_planted_effect_and_cluster_se_positive(self):
        import random
        rnd = random.Random(1)
        rows = []
        for w in range(60):
            for _ in range(40):
                few = rnd.random() < 0.3
                p = 0.5
                y = 1.0 if rnd.random() < (p - 0.15 * few) else 0.0              # у «слабких з малою історією» факт нижчий на 15 п.п.
                rows.append({"itf": True, "u": 0.7, "f_n": 1 if few else rnd.choice((10, 50)), "f_m12": rnd.choice((0, 3)), "f_q": rnd.choice((0, 2)), "f_est": rnd.choice((0, 2)),
                             "f_since": rnd.choice((20, 300)), "g_qshare12": rnd.choice((0.0, 0.3)), "lv": rnd.choice(("W15", "W35", "W50+")),
                             "d": 20250101 + w, "p": {"production": {16.5: p}}, "y": {16.5: y}})
        res = {n: (b, se) for n, b, se in GR.ols_cluster(rows)}
        b, se = res["слабка 0-2 матчі"]
        self.assertGreater(b, 0.08)
        self.assertGreater(se, 0.0)
        self.assertLess(abs(b - 0.15), 4 * se + 0.03)

    def test_regime_and_bias_table_shape(self):
        _, rows = self.rows(self.matches)
        bt = GR.bias_table(rows, min_u=0.0)
        self.assertIn("матчів слабшої всього", bt)
        for g in bt["матчів слабшої всього"].values():
            self.assertGreater(g["n"], 0)
            self.assertGreaterEqual(g["se"], 0.0)
        self.assertEqual(GR.regime({"g_qshare12": 0.4}), "кваліфікації в базі є (≥20 % за 12 міс.)")
        self.assertEqual(GR.regime({"g_qshare12": 0.0}), "кваліфікацій майже немає (<5 %)")


if __name__ == "__main__":
    unittest.main()

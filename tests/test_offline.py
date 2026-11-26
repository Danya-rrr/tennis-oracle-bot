"""Крок 8 (план §3.3, §3.8; §6 test_tracka.py, пункти [R4] qa-offline): спільна вибірка C = перетин; групи покриття не входять у
парні метрики; common_sha256 не залежить від результатів; класи E/L для оцінки й буфера; відмова при порушеному порядку
імпорту чи файлі без запису; позначка «оптимістична»; файли-пастки aliases.csv / identity_log.jsonl не впливають. Синтетика."""
import contextlib, csv, glob, io, os, unittest

from helpers import TmpCase, make_rows, write_db
from itfbot import expguard as G, ledger, model, modelreg as R, offline as O, provenance as P


def quiet(fn, *a, **k):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a, **k)


class OfflineCase(TmpCase):
    def setUp(self):
        super().setUp()
        rows = make_rows((2022, 2023, 2024, 2025))
        for yr in rows.values():                                              # турнір = один тиждень (як у Sackmann)
            for r in yr:
                r["tourney_id"] = f"{r['tourney_id']}-{r['tourney_date']}"
        write_db(self.path("data"), rows)
        quiet(model.build, 64.0, 0.75, until="2025-01-01")            # «M0»: робоча модель зі старшим горизонтом
        R.register_existing("M0")
        self.log_imports("2024-12-31")
        quiet(R.build_version, "M1cut", kind="retro", until="2025-03-01")

    def log_imports(self, horizon):
        with G.locked():
            for p in sorted(glob.glob(self.path("data", "*.csv"))):
                ledger.append_record(G.IMPORTS_LOG, "import", {"file": os.path.basename(p), "sha256": P.sha256_file(p), "rows": 1,
                                                               "cmd": "test", "resolver": {"label": "M0", "info_horizon": horizon}})

    def run_off(self, **kw):
        return O.run(["M0", "M1cut"], "2025-03-01", "2025-06-30", **kw)


class OfflineTests(OfflineCase):
    def test_common_sample_and_coverage(self):
        rep = self.run_off()
        self.assertGreater(rep["rows"]["evaluated"], 100)
        self.assertGreater(rep["common_n"], 0)
        tot = rep["coverage"]["total"]
        self.assertEqual(sum(tot.values()), rep["rows"]["evaluated"])
        self.assertEqual(tot.get("both", 0), rep["common_n"])                  # парні метрики — лише на C
        for lb in ("M0", "M1cut"):
            self.assertEqual(rep["paired_metrics_on_C"][lb]["n"], rep["common_completed"])
        self.assertEqual(rep["common_completed"] + sum(rep["excluded_in_C"].values()), rep["common_n"])
        self.assertIn("оптимістична", rep["note"])
        self.assertEqual([m["label"] for m in rep["models"]], ["M0", "M1cut"])

    def test_common_sha_independent_of_results(self):
        a = self.run_off()
        for p in glob.glob(self.path("data", "*2025.csv")):                      # інші рахунки в період оцінки
            rows = list(csv.DictReader(open(p, encoding="utf-8")))
            for r in rows:
                if r["tourney_date"] >= "20250301":
                    r["score"] = "6-0 6-0" if r["score"] != "6-0 6-0" else "7-6(2) 7-6(3)"
            with open(p, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, list(rows[0]))
                w.writeheader()
                w.writerows(rows)
        os.remove(G.IMPORTS_LOG)
        self.log_imports("2024-12-31")
        b = self.run_off()
        self.assertEqual(a["common_sha256"], b["common_sha256"])
        self.assertNotEqual(a["paired_metrics_on_C"]["M1cut"].get("brier_T1"), b["paired_metrics_on_C"]["M1cut"].get("brier_T1"))

    def test_trap_files_do_not_influence(self):
        a = self.run_off()
        some = make_rows((2025,))[2025][0]["winner_name"]
        with open(self.path("aliases.csv"), "w", encoding="utf-8") as f:
            f.write(f"{some},Anna Blinkova\n")
        from itfbot import identity
        identity.log_event("merge", {"canonical": "Anna Blinkova", "members": [some, "Anna Blinkova"]})
        b = self.run_off()
        for k in ("common_sha256", "paired_metrics_on_C", "coverage", "rows"):
            self.assertEqual(a[k], b[k], k)
        self.assertNotEqual(a["aliases_sha256"], b["aliases_sha256"])            # SHA пишуться для контролю

    def test_buffer_zone_counted_not_evaluated(self):
        rep = O.run(["M0", "M1cut"], "2025-04-01", "2025-06-30")
        self.assertGreater(rep["rows"]["buffer"], 0)                             # E < from, L ≥ until

    def test_refusals(self):
        with open(self.path("data", "wta_matches_cp_unlogged.csv"), "w", newline="", encoding="utf-8") as f:
            f.write("tourney_id,tourney_name,tourney_level,tourney_date,winner_name,loser_name,score\n")
        with self.assertRaises(O.OfflineError) as cm:
            self.run_off()
        self.assertIn("порядок імпорту", str(cm.exception))
        os.remove(self.path("data", "wta_matches_cp_unlogged.csv"))
        with self.assertRaises(O.OfflineError):
            O.run(["M0", "M1cut"], "2025-02-01", "2025-06-30")                   # until M1cut (03-01) пізніше за --from
        with self.assertRaises(O.OfflineError):
            O.run(["M0", "NOPE"], "2025-03-01", "2025-06-30")

    def test_backfill_must_precede_daily(self):
        with G.locked():
            ledger.append_record(G.IMPORTS_LOG, "import", {"file": "wta_matches_qual_itf_2025.csv", "sha256": "x", "rows": 1, "cmd": "auto",
                                                           "resolver": {}})
            ledger.append_record(G.IMPORTS_LOG, "import", {"file": "wta_matches_cp_bf.csv", "sha256": "y", "rows": 1, "cmd": "backfill",
                                                           "resolver": {}})
        self.log_imports("2024-12-31")
        with self.assertRaises(O.OfflineError) as cm:
            self.run_off()
        self.assertIn("backfill", str(cm.exception))


if __name__ == "__main__":
    unittest.main()

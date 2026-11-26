"""Крок 3 (план §3.4, §6 test_weekly): відсічка M1.wK = момент збірки; перебудова лише зі знімка; зміна data/ під час
збірки; «лише дописування»; час зміни файлу з майбутнього; ретроспективна версія і правило розпізнавача.
(Пункти «qa-verify ловить прогноз до registered_at» і «сторож in_training» — у test_tracka.py, крок 5.)"""
import contextlib, csv, io, os, time, unittest
from unittest import mock

from helpers import TmpCase, make_rows, write_db
from itfbot import model, modelreg as R, provenance as P


def quiet(fn, *a, **k):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a, **k)


class WeeklyCase(TmpCase):
    def setUp(self):
        super().setUp()
        write_db(self.path("data"), make_rows((2023, 2024), n_players=60, tournaments=2, per_t=12))

    def add_file(self, name, year=2024, seed=99):
        rows = make_rows((year,), n_players=60, tournaments=1, per_t=6, seed=seed)[year]
        with open(self.path("data", name), "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, list(rows[0]))
            w.writeheader()
            w.writerows(rows)


class WeeklyTests(WeeklyCase):
    def test_late_import_with_early_date_not_in_version_and_rebuild_from_store(self):
        v1 = quiet(R.build_version, "M1.a")
        self.add_file("wta_matches_cp_late.csv", year=2023)                   # рання tourney_date, імпортовано після built_at
        self.assertNotIn("wta_matches_cp_late.csv", v1["data_manifest"]["files"])
        res = R.rebuild_check("M1.a", out=lambda *_: None)                     # перебудова — зі сховища, не з поточних data/
        self.assertIn(res["model"], ("bytes_equal", "canonical_equal"))
        self.assertIn(res["dq"], ("bytes_equal", "canonical_equal"))
        v2 = quiet(R.build_version, "M1.b")
        self.assertIn("wta_matches_cp_late.csv", v2["data_manifest"]["files"])
        self.assertTrue(v2["append_only_vs_parent"])
        self.assertEqual(v2["parent"], "M1.a")
        self.assertNotEqual(v1["model_sha256"], v2["model_sha256"])

    def test_data_change_during_build_refused(self):
        real = model.build

        def build_and_touch(*a, **k):
            r = real(*a, **k)
            with open(self.path("data", "wta_matches_qual_itf_2024.csv"), "a", encoding="utf-8") as f:
                f.write("\n")
            return r
        with mock.patch.object(model, "build", build_and_touch):
            with self.assertRaises(R.RegistryError) as cm:
                quiet(R.build_version, "M1.a")
        self.assertIn("змінились під час збірки", str(cm.exception))
        self.assertEqual(R.versions(), [])

    def test_append_only_violation(self):
        quiet(R.build_version, "M1.a")
        p = self.path("data", "wta_matches_qual_itf_2024.csv")
        with open(p, "a", encoding="utf-8") as f:
            f.write("\n")
        with self.assertRaises(R.RegistryError):
            quiet(R.build_version, "M1.b")
        v = quiet(R.build_version, "M1.b", permit_ref="permit-1")
        self.assertTrue(v["data_rewritten"])
        self.assertFalse(v["append_only_vs_parent"])
        self.assertEqual(v["data_diff"], [{"file": "wta_matches_qual_itf_2024.csv", "change": "modified"}])

    def test_file_from_future_refused(self):
        p = self.path("data", "wta_matches_qual_itf_2024.csv")
        t = time.time() + 3600
        os.utime(p, (t, t))
        with self.assertRaises(R.RegistryError):
            quiet(R.build_version, "M1.a")

    def test_weekly_rejects_until_and_label_unique(self):
        with self.assertRaises(R.RegistryError):
            R.build_version("M1.a", kind="weekly", until="2025-01-01")
        quiet(R.build_version, "M1.a")
        with self.assertRaises(R.RegistryError):
            quiet(R.build_version, "M1.a")

    def test_latest_before_ts(self):
        v1 = quiet(R.build_version, "M1.a")
        t_between = time.time() + 0.5
        time.sleep(1.1)
        self.add_file("wta_matches_cp_x.csv")
        quiet(R.build_version, "M1.b")
        from itfbot.modelreg import _parse_iso
        self.assertEqual(R.latest("weekly", before_ts=_parse_iso(v1["registered_at"]) + 1.0)["label"], "M1.a")
        self.assertEqual(R.latest("weekly")["label"], "M1.b")


class RetroTests(WeeklyCase):
    def test_retro_requires_resolver_record(self):
        self.add_file("wta_matches_cp_new.csv", year=2024, seed=5)
        with self.assertRaises(R.RegistryError) as cm:                       # файл з рядками до until без запису розпізнавача
            quiet(R.build_version, "M1cut", kind="retro", until="2025-01-01")
        self.assertIn("розпізнавача", str(cm.exception))

    def test_retro_with_resolver_horizon(self):
        from itfbot import expguard as G, ledger
        names = sorted(P.data_manifest()["files"])
        with G.locked():
            for n in names:
                ledger.append_record(G.IMPORTS_LOG, "import", {"file": n, "sha256": P.sha256_file(self.path("data", n)), "rows": 1,
                                                               "cmd": "test", "resolver": {"label": "M0", "info_horizon": "2024-06-02"}})
        v = quiet(R.build_version, "M1cut", kind="retro", until="2025-01-01")
        self.assertEqual(v["info_horizon"], "2024-12-31")
        self.assertEqual(v["resolver_check"]["max_resolver_horizon"], "2024-06-02")
        self.assertGreater(v["rows"]["included"], 0)
        with G.locked():
            ledger.append_record(G.IMPORTS_LOG, "import", {"file": names[0], "sha256": P.sha256_file(self.path("data", names[0])),
                                                           "rows": 1, "cmd": "test", "resolver": {"label": "MX", "info_horizon": "2025-02-01"}})
        with self.assertRaises(R.RegistryError):
            quiet(R.build_version, "M1cut2", kind="retro", until="2025-01-01")


if __name__ == "__main__":
    unittest.main()

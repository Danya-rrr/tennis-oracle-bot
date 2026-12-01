"""Крок 3 (план §3.2, §3.3, §3.6, §6 test_freeze): поля model_freeze.json; відмова для незареєстрованої моделі; розбіжність SHA
будь-якого з двох файлів -> зупинка до розбору; відсутній dq.json -> зупинка; dq_status_cmd через перевірку; точки виклику
build (cli build, auto, apify fill/backfill) не змінюють файли при заморожуванні; NoCore -> зупинка; auto --no-build;
без заморожування поведінка як до змін; preflight показує стан. RA4: у виробництві заморожування не вмикається."""
import argparse, ast, contextlib, glob, io, json, os, unittest
from unittest import mock

from helpers import TmpCase, make_rows, run_cli, write_db
from itfbot import expguard as G, model, modelreg as R, provenance as P

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def quiet(fn, *a, **k):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a, **k)


class FreezeCase(TmpCase):
    def setUp(self):
        super().setUp()
        write_db(self.path("data"), make_rows((2023, 2024), n_players=60, tournaments=2, per_t=12))
        quiet(model.build, 64.0, 0.75)
        R.register_existing("M0", m0=True)

    def shas(self):
        return P.sha256_file(self.path("model.json")), P.sha256_file(self.path("dq.json"))


class FreezeTests(FreezeCase):
    def test_off_by_default_behaviour_unchanged(self):
        self.assertEqual(G.freeze_state()["status"], "OFF")
        quiet(model.load_model)
        quiet(model.build, 64.0, 0.75)                     # без заморожування перебудова як раніше

    def test_on_fields_and_unregistered_refused(self):
        with self.assertRaises(R.RegistryError):
            R.freeze_on("NOPE", "тест")
        with self.assertRaises(R.RegistryError):
            R.freeze_on("M0", "")
        d = R.freeze_on("M0", "тест RA4")
        cache = json.load(open(self.path("model_freeze.json"), encoding="utf-8"))
        for k in ("label", "model_sha256", "dq_sha256", "model_canonical_sha256", "set_at", "reason", "registry_seq", "registry_hash"):
            self.assertIn(k, cache)
        self.assertEqual(cache["registry_seq"], d["registry_seq"])
        self.assertEqual(G.freeze_state()["status"], "ON")
        quiet(model.load_model)                           # збігається — завантаження з перевіркою SHA
        R.freeze_off("кінець тесту")
        self.assertEqual(G.freeze_state()["status"], "OFF")
        self.assertFalse(os.path.exists(self.path("model_freeze.json")))

    def test_on_refused_if_working_files_differ_from_registry(self):
        with open(self.path("dq.json"), "a", encoding="utf-8") as f:
            f.write(" ")
        with self.assertRaises(R.RegistryError):
            R.freeze_on("M0", "тест")

    def test_sha_mismatch_of_either_file_stops_before_parse(self):
        R.freeze_on("M0", "тест")
        for name in ("model.json", "dq.json"):
            p = self.path(name)
            orig = open(p, "rb").read()
            with open(p, "wb") as f:
                f.write(orig + b" ")
            real, bad = json.loads, (orig + b" ").decode("utf-8")

            def guarded(s, *a, **k):
                if (s.decode("utf-8") if isinstance(s, bytes) else s) == bad:
                    raise AssertionError("розбір зміненого файлу до перевірки SHA")
                return real(s, *a, **k)
            with mock.patch.object(json, "loads", guarded):
                with self.assertRaises(SystemExit) as cm:
                    model.load_model()
            self.assertIn("SHA-256", str(cm.exception))
            with open(p, "wb") as f:
                f.write(orig)

    def test_missing_dq_stops(self):
        R.freeze_on("M0", "тест")
        os.remove(self.path("dq.json"))
        with self.assertRaises(SystemExit):
            model.load_model()

    def test_inconsistent_stops_load_and_build(self):
        R.freeze_on("M0", "тест")
        os.remove(self.path("model_freeze.json"))         # кеш зник, а реєстр каже ON
        self.assertEqual(G.freeze_state()["status"], "INCONSISTENT")
        with self.assertRaises(SystemExit):
            model.load_model()
        with self.assertRaises(model.ModelFrozen):
            model.build(64.0, 0.75)

    def test_dq_status_through_check(self):
        R.freeze_on("M0", "тест")
        code, out, err = run_cli("data-quality")
        self.assertEqual(code, 0, err)
        with open(self.path("dq.json"), "a", encoding="utf-8") as f:
            f.write(" ")
        code, out, err = run_cli("data-quality")
        self.assertNotEqual(code, 0)
        self.assertIn("SHA-256", err)

    def test_cli_build_frozen_files_unchanged(self):
        R.freeze_on("M0", "тест")
        before = self.shas()
        code, out, err = run_cli("build")
        self.assertNotEqual(code, 0)
        self.assertIn("заморожено", err)
        self.assertEqual(before, self.shas())

    def test_build_or_skip(self):
        a = argparse.Namespace(tendency_k=64.0, shift_scale=0.75, no_build=True)
        before = self.shas()
        self.assertFalse(model.build_or_skip(a, out=lambda *_: None))
        R.freeze_on("M0", "тест")
        a.no_build = False
        self.assertFalse(model.build_or_skip(a, out=lambda *_: None))
        self.assertEqual(before, self.shas())
        os.remove(self.path("model_freeze.json"))
        with self.assertRaises(SystemExit):
            model.build_or_skip(a, out=lambda *_: None)
        self.assertEqual(before, self.shas())

    def test_apify_fill_frozen_skips_build(self):
        from netfake import FakeNet
        open(self.path(".apify_token"), "w").write("tok")
        item = {"status": "finished", "format": "SINGLES", "sets": [[6, 1], [6, 2]], "winner": 1, "player1": "Heddar H.", "player2": "Blinkova A.",
                "gender": "WOMEN", "tournament": "W15 Foo (Spain)", "startTime": "2026-11-12T10:00:00", "matchId": "solF", "qualification": False}

        def h(url, data, headers):
            if "/runs" in url and data is not None:
                return {"data": {"id": "r1", "status": "SUCCEEDED", "defaultDatasetId": "d1", "usageTotalUsd": 0.03}}
            if "datasets/d1/items" in url:
                return [item]
            raise AssertionError(url)
        R.freeze_on("M0", "тест")
        before = self.shas()
        with FakeNet(h):
            code, out, err = run_cli("fill", "Heddar H.", "--yes")
        self.assertEqual(code, 0, err)
        self.assertIn("заморожено", out)
        self.assertEqual(before, self.shas())
        self.assertEqual(len(glob.glob(self.path("data", "*_fs_*.csv"))), 1)        # дані імпортовано, модель — ні

    def test_preflight_shows_freeze(self):
        R.freeze_on("M0", "тест")
        code, out, err = run_cli("preflight")
        self.assertIn("заморожування model.json: ON", out)


class CallSitesTests(unittest.TestCase):
    """План §3.6: усі 7 точок виклику build() під захистом. Статична перевірка: поза model.py build( викликається лише в
    cli._build_cmd (ModelFrozen -> зупинка) і в auto для NoCore (ModelFrozen -> зупинка); решта — build_or_skip."""

    def test_every_build_call_is_guarded(self):
        found = []
        for p in glob.glob(os.path.join(ROOT, "itfbot", "**", "*.py"), recursive=True):
            rel = os.path.relpath(p, ROOT).replace(os.sep, "/")
            if rel == "itfbot/model.py":
                continue
            tree = ast.parse(open(p, encoding="utf-8").read())
            for fn in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
                for c in ast.walk(fn):
                    if isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id in ("build", "build_or_skip"):
                        found.append((rel, fn.name, c.func.id))
        plain = sorted({(r, f) for r, f, k in found if k == "build"})
        self.assertEqual(plain, [("itfbot/auto.py", "_auto_run"), ("itfbot/cli.py", "_build_cmd")])
        self.assertEqual(sum(1 for r, f, k in found if k == "build_or_skip"), 5)       # 24.11.2026: гілку auto --results-source cp прибрано; 01.12.2026: + cito_cmd (T-026)
        src = open(os.path.join(ROOT, "itfbot", "auto.py"), encoding="utf-8").read()
        self.assertIn("except ModelFrozen as e:", src)

    def test_auto_has_no_build_flag(self):
        from itfbot import cli
        with mock.patch("sys.argv", ["x", "auto", "--no-build", "--help"]), contextlib.redirect_stdout(io.StringIO()) as out:
            with self.assertRaises(SystemExit):
                cli.main()
        self.assertIn("--no-build", out.getvalue())


if __name__ == "__main__":
    unittest.main()

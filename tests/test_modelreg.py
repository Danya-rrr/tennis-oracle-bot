"""Крок 3 (план §3.2, §4.1, §6 test_modelreg): реєстрація, повтор, підміна байта моделі/dq, відсутній dq, сироти, M0 з
блоком походження, model-build не змінює model.json/dq.json, канонічна рівність при різних PYTHONHASHSEED, паралельні
реєстрації під блокуванням. Лише синтетика в ізоляції."""
import contextlib, io, json, multiprocessing as mp, os, subprocess, sys, unittest

from helpers import TmpCase, make_rows, write_db
from itfbot import expguard as G, ledger, model, modelreg as R, provenance as P

HERE_TESTS = os.path.dirname(os.path.abspath(__file__))


def small_db(tmp):
    write_db(os.path.join(tmp, "data"), make_rows((2023, 2024), n_players=60, tournaments=2, per_t=12))


def quiet(fn, *a, **k):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a, **k)


def _child_register(root, label, q):
    sys.path.insert(0, HERE_TESTS)
    from helpers import Sandbox
    from itfbot import modelreg as R2
    with Sandbox(root):
        try:
            R2.register_existing(label)
            q.put("ok")
        except Exception as e:                        # noqa: BLE001
            q.put("err: " + str(e)[:80])


class RegistryCase(TmpCase):
    def setUp(self):
        super().setUp()
        small_db(self.tmp)
        quiet(model.build, 64.0, 0.75)


class RegisterTests(RegistryCase):
    def test_register_and_refuse_repeat(self):
        v = R.register_existing("X1")
        self.assertEqual(v["model_sha256"], P.sha256_file(self.path("model.json")))
        self.assertTrue(os.path.exists(self.path(v["files"]["model"])) and os.path.exists(self.path(v["files"]["dq"])))
        with self.assertRaises(R.RegistryError):
            R.register_existing("X1")
        recs = R.records()
        self.assertTrue(ledger.verify_ledger(recs)[0])
        self.assertEqual([r["type"] for r in recs], ["model_version"])

    def test_m0_provenance_and_empty_top_fields(self):
        v = R.register_existing("M0", m0=True)
        for k in ("build_params", "data_manifest", "code_manifest_sha256"):
            self.assertIsNone(v[k])
        self.assertEqual(v["kind"], "registered-existing")
        self.assertEqual(v["info_horizon"], R.M0_DB_END)
        self.assertEqual(set(v["provenance"]), {"confirmed", "reconstructed", "unknown"})
        self.assertEqual(v["provenance"]["confirmed"]["model_sha256"], v["model_sha256"])
        self.assertEqual(v["provenance"]["reconstructed"]["build_params"], {"tendency_k": 64.0, "shift_scale": 0.75})

    def test_missing_dq_refused(self):
        os.remove(self.path("dq.json"))
        with self.assertRaises(R.RegistryError):
            R.register_existing("X1")

    def test_byte_substitution_refused_before_parse(self):
        v = R.register_existing("X1")
        for kind in ("model", "dq"):
            p = self.path(v["files"][kind])
            orig = open(p, "rb").read()
            with open(p, "wb") as f:
                f.write(orig[:-1] + (b" " if orig[-1:] != b" " else b"\n"))
            with self.assertRaises(model.ModelIntegrityError) as cm:
                R.load_verified("X1")
            self.assertIn("SHA-256", str(cm.exception))
            self.assertTrue(any(kind in pr for pr in R.verify_all()))
            with open(p, "wb") as f:
                f.write(orig)
        self.assertEqual(R.load_verified("X1")["record"]["label"], "X1")

    def test_missing_version_file_refused(self):
        v = R.register_existing("X1")
        os.remove(self.path(v["files"]["dq"]))
        with self.assertRaises(model.ModelIntegrityError):
            R.load_verified("X1")

    def test_orphans_reported(self):
        R.register_existing("X1")
        with open(self.path("models", "model_deadbeef0000.json"), "w") as f:
            f.write("{}")
        self.assertTrue(any("сирота" in p for p in R.verify_all()))

    def test_l3_no_silent_fallback(self):
        self.assertTrue(os.path.exists(self.path("model.json")))
        with self.assertRaises(R.RegistryError):
            R.load_verified(kind="weekly")                   # реєстр порожній — підстановки model.json немає


class BuildVersionTests(RegistryCase):
    def test_model_build_does_not_touch_working_files(self):
        before = (P.sha256_file(self.path("model.json")), P.sha256_file(self.path("dq.json")))
        v = quiet(R.build_version)
        self.assertEqual(before, (P.sha256_file(self.path("model.json")), P.sha256_file(self.path("dq.json"))))
        self.assertEqual(v["kind"], "weekly")
        self.assertEqual(P.canonical_sha(self.path(v["files"]["model"])), P.canonical_sha(self.path("model.json")))
        self.assertTrue(all(os.path.exists(self.path("models", "data", f["sha256"] + ".csv")) for f in v["data_manifest"]["files"].values()))
        self.assertEqual(R.load_verified()["record"]["label"], v["label"])
        self.assertEqual(R.verify_all(), [])

    def test_build_refused_while_lock_held_by_other_process(self):
        with mock_lock_timeout(0.5):
            ctx = mp.get_context("spawn")
            ev, done = ctx.Event(), ctx.Event()
            p = ctx.Process(target=_child_hold_lock, args=(self.tmp, ev, done))
            p.start()
            try:
                self.assertTrue(ev.wait(60))
                from itfbot.util import LockTimeout
                with self.assertRaises(LockTimeout):
                    quiet(R.build_version)
                self.assertEqual(R.versions(), [])
            finally:
                done.set()
                p.join(60)


@contextlib.contextmanager
def mock_lock_timeout(t):
    from unittest import mock
    with mock.patch.object(G, "LOCK_TIMEOUT_S", t):
        yield


def _child_hold_lock(root, ev, done):
    sys.path.insert(0, HERE_TESTS)
    from helpers import Sandbox
    from itfbot import expguard as G2
    with Sandbox(root):
        with G2.locked():
            ev.set()
            done.wait(60)


class ParallelAndHashSeedTests(RegistryCase):
    def test_parallel_registrations_keep_chain(self):
        ctx = mp.get_context("spawn")
        q = ctx.Queue()
        ps = [ctx.Process(target=_child_register, args=(self.tmp, lbl, q)) for lbl in ("P1", "P2")]
        for p in ps:
            p.start()
        for p in ps:
            p.join(120)
        res = sorted(q.get(timeout=5) for _ in ps)
        self.assertEqual(res, ["ok", "ok"])
        recs = R.records()
        self.assertTrue(ledger.verify_ledger(recs)[0])
        self.assertEqual(sorted(v["label"] for v in R.versions(recs)), ["P1", "P2"])

    def test_canonical_equal_under_different_hashseeds(self):
        code = ("import sys,contextlib,io; sys.path.insert(0, %r); from helpers import Sandbox; from itfbot import model;"
                "root=%r\nwith Sandbox(root), contextlib.redirect_stdout(io.StringIO()):\n"
                "    model.build(64.0, 0.75, model_path=root+'/m_'+sys.argv[1]+'.json', dq_path=root+'/d_'+sys.argv[1]+'.json', data_dir=root+'/data')")
        for seed in ("1", "2"):
            env = dict(os.environ, PYTHONHASHSEED=seed)
            r = subprocess.run([sys.executable, "-c", code % (HERE_TESTS, self.tmp), seed], env=env, capture_output=True, timeout=600)
            self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace")[-500:])
        a, b = self.path("m_1.json"), self.path("m_2.json")
        self.assertIn(P.model_equivalent(a, b), ("bytes_equal", "canonical_equal"))
        self.assertEqual(P.sha256_file(self.path("d_1.json")), P.sha256_file(self.path("d_2.json")))


if __name__ == "__main__":
    unittest.main()

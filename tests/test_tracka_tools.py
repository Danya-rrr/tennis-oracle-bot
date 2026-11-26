"""Інструменти підготовки до запуску контуру A (поза пакетом, tools/): rebuild_crosscheck (умова 7), tracka_protocol
(перенесення результату K1′ і перевірка протоколу), tracka_dryrun (умови 4–5). Лише синтетика в ізоляції; мережі немає."""
import contextlib, csv, datetime, hashlib, io, json, os, shutil, sys, tempfile, unittest
from unittest import mock

import helpers
from helpers import FAV_A, FAV_B, Sandbox, make_rows, write_db
from itfbot import config, model, provenance as P, quality as QL

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))
import rebuild_crosscheck as RC   # noqa: E402
import tracka_dryrun as DR        # noqa: E402
import tracka_notify as TN        # noqa: E402
import tracka_protocol as TP      # noqa: E402

CSV_COLS = ["tourney_id", "tourney_name", "surface", "draw_size", "tourney_level", "tourney_date", "winner_name", "loser_name",
            "score", "best_of", "round"]
_TPL = {}


def quiet(fn, *a, **k):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a, **k)


def template():
    """Один раз: синтетична база і робоча модель (64 / 0.75, як у production)."""
    if "dir" not in _TPL:
        d = tempfile.mkdtemp(prefix="tracka_tools_tpl_")
        with Sandbox(d):
            write_db(os.path.join(d, "data"), make_rows())
            quiet(model.build, 64.0, 0.75)
        _TPL["dir"] = d
    return _TPL["dir"]


def tearDownModule():
    if "dir" in _TPL:
        shutil.rmtree(_TPL["dir"], ignore_errors=True)


def _sha_file(p):
    with open(p, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


class ToolCase(helpers.TmpCase):
    def setUp(self):
        super().setUp()
        tpl = template()
        for n in os.listdir(tpl):
            s, d = os.path.join(tpl, n), self.path(n)
            if os.path.isdir(s):
                shutil.copytree(s, d, dirs_exist_ok=True)
            else:
                shutil.copy(s, d)

    def snapshot(self):
        out = {}
        for dp, _, fn in os.walk(self.tmp):
            for f in fn:
                p = os.path.join(dp, f)
                out[os.path.relpath(p, self.tmp)] = _sha_file(p)
        return out

    def write_b3(self, tamper=None):
        os.makedirs(self.path("docs", "audit"), exist_ok=True)
        lines = ["# тестовий маніфест B3"]
        for n in sorted(os.listdir(self.path("data"))):
            h = _sha_file(self.path("data", n))
            lines.append(f"{'0' * 64 if n == tamper else h}  {n}  {os.path.getsize(self.path('data', n))}")
        with open(self.path("docs", "audit", "b3_data_manifest.sha256.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")


# ============================ rebuild_crosscheck ============================
class RebuildCrosscheckTests(ToolCase):
    def test_no_b3_manifest(self):
        before = self.snapshot()
        r = RC.check()
        self.assertEqual(r["verdict"], "NO_B3")
        self.assertEqual(self.snapshot(), before)

    def test_data_mismatch_refuses_rebuild(self):
        self.write_b3(tamper=sorted(os.listdir(self.path("data")))[0])
        with mock.patch.object(RC.model, "build", side_effect=AssertionError("перебудова при розбіжності даних")):
            r = RC.check()
        self.assertEqual(r["verdict"], "DATA_MISMATCH")
        self.assertEqual(len(r["data_vs_b3"]["changed"]), 1)

    def test_rebuild_compares_and_writes_nothing(self):
        self.write_b3()
        before = self.snapshot()
        r = RC.check()
        self.assertEqual(r["verdict"], "DIFFERENT")                    # синтетична модель ≠ контрольному SHA справжньої
        self.assertIn(r["vs_current"]["model"], ("bytes_equal", "canonical_equal"))
        self.assertIn(r["vs_current"]["dq"], ("bytes_equal", "canonical_equal"))
        self.assertEqual(r["rebuilt"]["model_canonical_sha256"], P.canonical_sha(config.MODEL_FILE))
        self.assertEqual(self.snapshot(), before)                       # ні model.json, ні реєстру, ні нових файлів
        with mock.patch.object(RC, "CONTROL_CANONICAL", r["rebuilt"]["model_canonical_sha256"]):
            self.assertEqual(RC.check()["verdict"], "MATCH")

    def test_daily_imports_need_b3_only_data_dir(self):
        self.write_b3()
        b3dir = self.path("b3data")
        shutil.copytree(self.path("data"), b3dir)
        with open(self.path("data", "wta_matches_fs_daily.csv"), "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow(CSV_COLS)
        r = RC.check()
        self.assertEqual(r["verdict"], "DATA_MISMATCH")
        self.assertEqual(r["data_vs_b3"]["extra"], ["wta_matches_fs_daily.csv"])
        r = RC.check(data_dir=b3dir)
        self.assertEqual(r["rebuilt"]["model_canonical_sha256"], P.canonical_sha(config.MODEL_FILE))
        self.assertIn("aliases_sha256", r["identity"])

    def test_json_inside_project_refused(self):
        with self.assertRaises(SystemExit):
            quiet(RC.main, ["--json", self.path("rebuild.json")])
        self.assertFalse(os.path.exists(self.path("rebuild.json")))


# ============================ tracka_protocol ============================
def k1_result(verdict="PASSED", method="WP_CR1", **head_over):
    head = {"tool_sha256": TP.FIXED["tool"], "quality_sha256": TP.FIXED["quality"], "qstats_sha256": TP.FIXED["qstats"],
            "hist_sha256": TP.FIXED["hist"], "allocation_sha256": TP.FIXED["allocation"], "seed": TP.SEED, "seed_tag": TP.SEED_TAG,
            "python": "3.13.2", "platform": "test"}
    head.update(head_over)
    meth = {c: method for c in QL.CRITERIA}
    cc = {"passed": verdict == "PASSED", "verdict": verdict, "tool_sha256": head["tool_sha256"],
          "quality_sha256": head["quality_sha256"], "qstats_sha256": head["qstats_sha256"], "hist_sha256": head["hist_sha256"],
          "result_sha256": "ab" * 32}
    res = {"head": head, "verdict": verdict, "selection": {c: {"method": method, "rule": "K4"} for c in QL.CRITERIA},
           "trajectory": {"FULL/CAL/NULL": {8: {"pass": 0.1}, 12: {"pass": 0.2}, 24: {"pass": 0.3}, 36: {"pass": 0.4}}},
           "finished_utc": "2026-11-20T22:39:25Z", "elapsed_s": 1.0, "protocol_block": {"methods": meth, "coverage_check": cc}}
    return seal(res)


def seal(res):
    """result_sha256 так, як рахує coverage_sim.run_all у пам'яті (ключі-цілі ще не перетворені JSON на рядки)."""
    det = {k: v for k, v in res.items() if k not in ("protocol_block", "finished_utc", "elapsed_s")}
    det["head"] = {k: v for k, v in res["head"].items() if k not in ("python", "platform")}
    res["protocol_block"]["coverage_check"]["result_sha256"] = hashlib.sha256(
        json.dumps(det, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()
    return res


def draft_protocol(src, dst):
    """Чернетка з протоколу репозиторію (стан до перенесення K1′): coverage_check не пройдено, заголовок — «ЧЕРНЕТКА».
    Тести не залежать від того, чи остаточна версія вже записана."""
    with open(src, "rb") as f:
        text = f.read().decode("utf-8")
    m = TP.BLOCK_RE.search(text)
    old = m.group(1)
    prm = json.loads(old)
    prm["methods"] = {c: "WP_CR1" for c in QL.CRITERIA}
    prm["methods_status"] = "попередні (RA14)"
    prm["coverage_check"] = {"passed": False, "tool_sha256": None, "qstats_sha256": None, "hist_sha256": None, "result_sha256": None}
    nl = "\r\n" if "\r\n" in text else "\n"
    text = text[:m.start(1)] + TP.format_block(prm, nl, "\r" if old.endswith("\r") else "") + text[m.end(1):]
    first, rest = text.split("\n", 1)
    if TP.DRAFT_MARK not in first:
        first = first.rstrip("\r") + " — " + TP.DRAFT_MARK + ("\r" if first.endswith("\r") else "")
    with open(dst, "wb") as f:
        f.write((first + "\n" + rest).encode("utf-8"))


class ProtocolToolTests(helpers.TmpCase):
    def setUp(self):
        super().setUp()
        os.makedirs(self.path("docs"), exist_ok=True)
        draft_protocol(os.path.join(REPO, "docs", "TRACK_A_PROTOCOL.md"), QL.PROTOCOL_FILE)
        p = mock.patch.object(TP, "match_fixed", return_value="bytes")      # незалежно від кінців рядків у checkout
        p.start()
        self.addCleanup(p.stop)
        self.res_path = self.path("coverage_k1prime.json")

    def write_res(self, res):
        with open(self.res_path, "w", encoding="utf-8") as f:
            json.dump(res, f)

    def read(self):
        with open(QL.PROTOCOL_FILE, "rb") as f:
            return f.read()

    def test_block_format_roundtrip_is_byte_identical(self):
        _, text, m = TP._read(QL.PROTOCOL_FILE)
        old = m.group(1)
        nl = "\r\n" if "\r\n" in text else "\n"
        self.assertEqual(TP.format_block(json.loads(old), nl, "\r" if old.endswith("\r") else ""), old)

    def test_draft_protocol_not_ready(self):
        r = TP.check()
        self.assertFalse(r["ok"])
        self.assertTrue(any("coverage_check" in p for p in r["problems"]))
        self.assertTrue(any(TP.DRAFT_MARK in p for p in r["problems"]))

    def test_apply_then_check_ready_and_accepted_by_qa_report(self):
        before = self.read().decode("utf-8")
        self.write_res(k1_result())
        quiet(TP.apply, self.res_path, write=True)
        after = self.read().decode("utf-8")
        m0, m1 = TP.BLOCK_RE.search(before), TP.BLOCK_RE.search(after)
        self.assertEqual(before[:m0.start(1)], after[:m1.start(1)])          # текст поза блоком не змінено
        self.assertEqual(before[m0.end(1):], after[m1.end(1):])
        prm0, prm1 = json.loads(m0.group(1)), json.loads(m1.group(1))
        self.assertEqual(list(prm0), list(prm1))                             # той самий склад і порядок ключів
        for k in QL.APPROVED:
            self.assertEqual(prm1[k], prm0[k])
        self.assertTrue(prm1["coverage_check"]["passed"])
        r = TP.check()
        self.assertEqual([p for p in r["problems"] if TP.DRAFT_MARK not in p], [])
        with open(QL.PROTOCOL_FILE, "wb") as f:
            f.write(after.replace(TP.DRAFT_MARK, "ОСТАТОЧНИЙ").encode("utf-8"))
        r = TP.check()
        self.assertTrue(r["ok"], r["problems"])
        self.assertEqual(r["sha256"], _sha_file(QL.PROTOCOL_FILE))
        prm = QL.load_protocol({"protocol_sha256": r["sha256"]})
        self.assertEqual(prm["methods"], {c: "WP_CR1" for c in QL.CRITERIA})

    def test_apply_without_write_changes_nothing(self):
        b = self.read()
        self.write_res(k1_result())
        quiet(TP.apply, self.res_path)
        self.assertEqual(self.read(), b)

    def assert_refused(self, res):
        b = self.read()
        self.write_res(res)
        with self.assertRaises(TP.ProtocolError):
            quiet(TP.apply, self.res_path, write=True)
        self.assertEqual(self.read(), b)

    def test_refuses_k5_and_fail(self):
        self.assert_refused(k1_result("K5_RAISE_MINIMUMS"))
        self.assert_refused(k1_result("FAIL"))

    def test_refuses_other_run_or_tampered_block(self):
        self.assert_refused(k1_result(tool_sha256="0" * 64))
        self.assert_refused(k1_result(seed_tag="stage1"))
        r = k1_result()
        r["protocol_block"]["coverage_check"]["quality_sha256"] = "1" * 64
        self.assert_refused(r)
        r = k1_result()
        r["selection"]["T1_bias"]["method"] = "W_CR1"
        self.assert_refused(seal(r))                                 # переопечатано: спрацьовує саме звірка з selection
        self.assert_refused(k1_result(method="ENVELOPE"))
        r = k1_result()
        r["protocol_block"]["coverage_check"]["passed"] = False
        self.assert_refused(r)

    def test_result_sha_roundtrip_and_tampered_content(self):
        r = k1_result()
        self.write_res(r)                                               # цілі ключі 8/12/24/36 стають рядками
        with open(self.res_path, encoding="utf-8") as f:
            self.assertEqual(TP.result_sha256(json.load(f)), r["protocol_block"]["coverage_check"]["result_sha256"])
        r["trajectory"]["FULL/CAL/NULL"][12]["pass"] = 0.9            # вміст змінено, блок — ні
        self.assert_refused(r)

    def test_refuses_when_component_changed(self):
        with mock.patch.object(TP, "match_fixed", return_value=None):
            self.assert_refused(k1_result())

    def test_check_detects_component_sha_mismatch_in_protocol(self):
        self.write_res(k1_result())
        quiet(TP.apply, self.res_path, write=True)
        t = self.read().decode("utf-8").replace(TP.DRAFT_MARK, "ОСТАТОЧНИЙ").replace(TP.FIXED["quality"], "2" * 64)
        with open(QL.PROTOCOL_FILE, "wb") as f:
            f.write(t.encode("utf-8"))
        r = TP.check()
        self.assertFalse(r["ok"])
        self.assertTrue(any("quality_sha256" in p for p in r["problems"]))


class MatchFixedTests(unittest.TestCase):
    def test_bytes_eol_changed(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        crlf = b"a = 1\r\nb = 2\r\n"
        p = os.path.join(d, "x.py")
        exp = hashlib.sha256(crlf).hexdigest()
        with open(p, "wb") as f:
            f.write(crlf)
        self.assertEqual(TP.match_fixed(p, exp), "bytes")
        with open(p, "wb") as f:
            f.write(crlf.replace(b"\r\n", b"\n"))
        self.assertEqual(TP.match_fixed(p, exp), "eol")
        with open(p, "wb") as f:
            f.write(b"a = 2\n")
        self.assertIsNone(TP.match_fixed(p, exp))

    def test_frozen_components_unchanged_in_repo(self):
        """coverage_sim.py, quality.py, qstats.py = зафіксованим до прогону K1′ (побайтно або з точністю до кінців рядків)."""
        self.assertEqual(TP.components_problems(), [])

    def test_repo_protocol_is_final_and_valid(self):
        """Остаточний протокол (20.11.2026, після K1′): проходить ту саму перевірку, що qa-report, і звірку SHA компонентів."""
        r = TP.check()
        self.assertTrue(r["ok"], r["problems"])
        self.assertEqual(r["methods"], {c: "WP_CR1" for c in QL.CRITERIA})


# ============================ tracka_dryrun ============================
def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


class DryRunTests(ToolCase):
    def setUp(self):
        super().setUp()
        self.day = datetime.datetime.now(datetime.timezone.utc).date() - datetime.timedelta(days=1)
        start = datetime.datetime.combine(self.day, datetime.time(10, 0), datetime.timezone.utc)
        base = {"statusId": 2, "tournamentName": "W35 Heraklion", "tournamentId": 7, "hasOdds": True,
                "trueStartTime": None, "trueEndTime": None}

        def fx(fid, p1, p2, cat="ITF Women", st=start):
            return dict(base, fixtureId=fid, participant1Name=p1, participant2Name=p2, categoryName=cat,
                        startTime=_iso(st) if st else None, externalProviders={"flashscoreId": "fs" + fid})
        self.fixtures = [fx("1", FAV_A, FAV_B), fx("2", FAV_A + "/X Y", FAV_B + "/Z W"), fx("3", FAV_A, FAV_B, cat="ITF Men"),
                         fx("4", "Nobody Unknown", FAV_B), fx("5", FAV_A, FAV_B, st=None)]
        with open(self.path("data", "wta_matches_fs_dry.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, CSV_COLS)
            w.writeheader()
            w.writerow({"tourney_id": "", "tourney_name": "W35 Heraklion", "surface": "Hard", "draw_size": "32",
                        "tourney_level": "35", "tourney_date": self.day.strftime("%Y%m%d"), "winner_name": FAV_B,
                        "loser_name": FAV_A, "score": "6-2 6-1", "best_of": "3", "round": "R32"})
        self.out = tempfile.mkdtemp(prefix="dryrun_out_")
        self.addCleanup(shutil.rmtree, self.out, True)

    def test_analyze_counts_k4_ids_and_fs_dates(self):
        before = self.snapshot()
        r = DR.analyze(self.fixtures)
        c = r["counts"]
        self.assertEqual((c["fixtures"], c["no_start_time"], c["excluded_doubles"], c["in_scope_singles"], c["excluded_identity"]),
                         (5, 1, 1, 2, 1))
        self.assertEqual(r["by_category"], {"ITF Women": 2})
        self.assertEqual(r["by_day"][self.day.isoformat()]["A"], 1)
        self.assertEqual(r["per_7_days"]["A"], 7.0)
        self.assertEqual(r["k4"]["status"], {"FACT": 1})
        self.assertEqual(r["id_spaces"], {"no_match_id": 1})
        self.assertEqual(r["fs_date_minus_S_utc_days"], {"0": 1})
        self.assertEqual(self.snapshot(), before)

    def test_fetch_without_yes_is_estimate_only(self):
        with mock.patch.object(DR.b5.OP, "_op_get", side_effect=AssertionError("запит без --yes")), \
                mock.patch.object(DR.b5, "account", side_effect=AssertionError("звірка квоти без --yes")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(DR.main(["--fetch", "--out", os.path.join(self.out, "x")]), 0)
        self.assertIn("Кошторис", out.getvalue())
        self.assertFalse(os.path.exists(os.path.join(self.out, "x")))

    def test_out_inside_project_refused(self):
        with self.assertRaises(SystemExit):
            quiet(DR.main, ["--fixtures", "x.json", "--out", self.path("dry")])

    def test_fetch_one_paid_request_through_quota(self):
        calls = []

        def get(path, **params):
            calls.append((path, params))
            return {"fixtures": self.fixtures}
        before = self.snapshot()
        with mock.patch.object(DR.b5, "account", return_value={"available": 100}), \
                mock.patch.object(DR.b5, "_budget", return_value=1), mock.patch.object(DR.b5.OP, "_op_get", get):
            self.assertEqual(quiet(DR.main, ["--fetch", "--days", "7", "--out", self.out, "--yes"]), 0)
        self.assertEqual(len(calls), 1)
        path, params = calls[0]
        self.assertEqual(path, "fixtures")
        d0, d1 = (datetime.date.fromisoformat(params[k]) for k in ("from", "to"))
        self.assertEqual((d1 - d0).days, 7)
        for n in ("fixtures_raw.json", "dryrun.json", "dryrun.md"):
            self.assertTrue(os.path.exists(os.path.join(self.out, n)), n)
        self.assertEqual(self.snapshot(), before)

    def test_fetch_refused_without_quota(self):
        with mock.patch.object(DR.b5, "account", return_value={"error": "x"}), mock.patch.object(DR.b5, "_budget", return_value=0), \
                mock.patch.object(DR.b5.OP, "_op_get", side_effect=AssertionError("запит без квоти")):
            with self.assertRaises(SystemExit):
                quiet(DR.main, ["--fetch", "--out", self.out, "--yes"])


if __name__ == "__main__":
    unittest.main()


# ============================ tracka_notify ============================
class NotifyTests(ToolCase):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(TN.TG, "tg_send", return_value=(True, "ok"))
        self.tg = p.start()
        self.addCleanup(p.stop)

    def start_experiment(self):
        from itfbot import expguard as G, modelreg as R, tracka as T
        d = datetime.datetime.now(datetime.timezone.utc).date()
        d -= datetime.timedelta(days=d.weekday())
        R.register_existing("M0", m0=True)
        quiet(R.build_version, "M1.t")
        G.start(d.strftime("%Y-%m-%dT00:00:00Z"), "a" * 64, "тест")
        self.now = datetime.datetime.now(datetime.timezone.utc).timestamp() + 1
        st = datetime.datetime.fromtimestamp(self.now + 5 * 3600, datetime.timezone.utc)
        fx = [{"fixtureId": "n1", "participant1Name": FAV_A, "participant2Name": FAV_B, "startTime": _iso(st), "statusId": 0,
               "categoryName": "ITF Women", "tournamentName": "W35 Heraklion", "tournamentId": 7, "hasOdds": True,
               "trueStartTime": None, "trueEndTime": None, "externalProviders": {"flashscoreId": "fsn1"}}]
        quiet(T.collect, now=self.now, fixtures=fx)

    def test_digest_inactive(self):
        text, alerts = TN.digest()
        self.assertIn("INACTIVE", text)
        self.assertTrue(any("не запущено" in a for a in alerts))

    def test_digest_active_then_stale(self):
        self.start_experiment()
        text, alerts = TN.digest(now=self.now + 60)
        self.assertIn("Прогнози: 1", text)
        self.assertEqual(alerts, [], text)
        self.assertIn("без тривог", text)
        text, alerts = TN.digest(now=self.now + 9 * 86400)
        joined = " ".join(alerts)
        self.assertIn("щотижнева версія старша", joined)
        self.assertIn("qa-collect не запускався", joined)
        self.assertIn("без факту", joined)

    def test_no_collect_alarm_before_t0(self):
        from itfbot import expguard as G, modelreg as R
        d = datetime.datetime.now(datetime.timezone.utc).date()
        d += datetime.timedelta(days=7 - d.weekday())                # наступний понеділок
        R.register_existing("M0", m0=True)
        quiet(R.build_version, "M1.t")
        G.start(d.strftime("%Y-%m-%dT00:00:00Z"), "a" * 64, "тест")
        text, alerts = TN.digest()
        self.assertIn("до T0", text)
        self.assertFalse(any("qa-collect" in a for a in alerts), alerts)

    def test_run_failure_and_state_alert_sent(self):
        cp = subprocess_result(2, "", "ВІДМОВА: квоту неможливо перевірити")
        with mock.patch.object(TN.subprocess, "run", return_value=cp) as sp:
            code = quiet(TN.run, ["qa-collect"])
        self.assertEqual(code, 2)
        self.assertIn("itf_bot.py", " ".join(sp.call_args[0][0]))
        texts = [c[0][0] for c in self.tg.call_args_list]
        self.assertTrue(any("код 2" in t and "ВІДМОВА" in t for t in texts))
        self.assertTrue(any("INACTIVE" in t for t in texts))        # стан без експерименту — теж тривога

    def test_run_success_is_silent_when_active(self):
        self.start_experiment()
        with mock.patch.object(TN.subprocess, "run", return_value=subprocess_result(0, "готово", "")):
            self.assertEqual(quiet(TN.run, ["qa-settle"]), 0)
        self.tg.assert_not_called()
        with mock.patch.object(TN.subprocess, "run", return_value=subprocess_result(0, "звіт interim", "")):
            quiet(TN.run, ["qa-report", "--look", "interim"], True)
        self.assertIn("звіт interim", self.tg.call_args[0][0])

    def test_only_experiment_commands(self):
        with self.assertRaises(SystemExit):
            quiet(TN.main, ["run", "auto"])
        with self.assertRaises(SystemExit):
            quiet(TN.main, ["run", "data-rollback"])


def subprocess_result(code, out, err):
    import subprocess
    return subprocess.CompletedProcess(args=[], returncode=code, stdout=out, stderr=err)

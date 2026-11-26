"""Контур A, захист експерименту (itfbot/expguard.py; ревізія 5 плану: H1, H2, M5, M6, M7, M8, M10).

Поведінкові тести: кожен обхід перевіряється тим, що ЗАХИЩЕНИЙ ФАЙЛ ПОБАЙТНО НЕ ЗМІНИВСЯ, а не лише кодом відмови.
Усе в ізольованій tmp-папці (helpers.Sandbox); мережі немає; експеримент «запускається» лише в пісочниці.
"""
import contextlib, csv, hashlib, io, json, multiprocessing as mp, os, shutil, sys, time, unittest
from unittest import mock

from helpers import TmpCase, run_cli
from itfbot import anchor as A, expguard as G, identity as I, ledger as L, players as P, provenance as PV, util as U
from itfbot import dataaudit as DA, data as D

PROTO = "a" * 64
T0 = "2026-12-07T00:00:00Z"                 # понеділок


def sha(path):
    if not os.path.exists(path):
        return None
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


HEADER = ["tourney_id", "tourney_name", "surface", "draw_size", "tourney_level", "tourney_date", "match_num", "winner_name", "loser_name",
          "winner_rank", "loser_rank", "score", "best_of", "round"]


def write_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(HEADER)
        w.writerows(rows)


def row(w, l, date="20261207", tname="W35 Heraklion", tid="2026-W-ITF-GRE-01", lvl="35", rnd="R32", score="6-2 6-3"):
    return [tid, tname, "Hard", "32", lvl, date, "1", w, l, "", "", score, "3", rnd]


class Base(TmpCase):
    def setUp(self):
        super().setUp()
        self.data = self.path("data")
        write_csv(os.path.join(self.data, "wta_matches_qual_itf_2026.csv"), [row("Anna A", "Bella B"), row("Cara C", "Dina D")])
        with open(self.path("aliases.csv"), "w", encoding="utf-8", newline="") as f:
            f.write("alias,name\nann,Anna A\n")

    def start(self):
        with contextlib.redirect_stdout(io.StringIO()):
            exp_id, line = G.start(T0, PROTO, "тест")
        return exp_id

    def protected_shas(self):
        out = {n: sha(os.path.join(self.data, n)) for n in sorted(os.listdir(self.data)) if n.endswith(".csv")}
        out["aliases"] = sha(self.path("aliases.csv"))
        out["identity"] = sha(I.IDENTITY_LOG)
        return out


# ============================== H1: втрата / пошкодження стану ==============================
class StateTests(Base):
    def test_no_experiment_is_inactive_and_writers_work(self):
        self.assertEqual(G.state()["status"], "INACTIVE")
        P.append_alias("bel", "Bella B")
        self.assertIn("bel,Bella B", open(self.path("aliases.csv"), encoding="utf-8").read())

    def test_start_creates_journal_cache_sentinel_anchor(self):
        exp = self.start()
        st = G.state()
        self.assertEqual(st["status"], "ACTIVE")
        self.assertEqual(st["exp_id"], exp)
        self.assertTrue(os.path.exists(G.JOURNAL) and os.path.exists(G.STATE_FILE) and os.path.exists(os.path.join(self.data, G.SENTINEL)))
        local, _ = A.read_local()
        self.assertTrue(any(a["ledger"] == "b5a" for a in local))
        rec = L.read_ledger(G.JOURNAL)[0]
        self.assertEqual(rec["type"], "experiment_start")
        self.assertEqual(rec["data"]["calendar"]["looks"]["12"]["cutoff"], "2027-03-01T00:00:00Z")

    def _assert_fail_closed(self):
        before = self.protected_shas()
        self.assertEqual(G.state()["status"], "INCONSISTENT")
        with self.assertRaises(G.ExperimentGuard):
            P.append_alias("x", "Anna A")
        with self.assertRaises(G.ExperimentGuard):
            G.verify_inputs("qa-collect")
        with self.assertRaises(G.ExperimentGuard):
            I.log_event("merge", {"a": "1", "b": "2"})
        self.assertEqual(before, self.protected_shas())

    def test_cache_deleted_fails_closed_then_recover(self):
        self.start()
        os.remove(G.STATE_FILE)
        self._assert_fail_closed()
        G.recover("кеш видалено випадково")
        self.assertEqual(G.state()["status"], "ACTIVE")
        types = [r["type"] for r in L.read_ledger(G.JOURNAL)]
        self.assertIn("recovery", types)

    def test_cache_corrupt_or_partial_write(self):
        self.start()
        good = open(G.STATE_FILE, encoding="utf-8").read()
        for bad in ("{", good[: len(good) // 2], "[]", "null", "\x00\x00"):
            with open(G.STATE_FILE, "w", encoding="utf-8") as f:
                f.write(bad)
            self._assert_fail_closed()

    def test_cache_mismatch_other_experiment_or_inactive(self):
        self.start()
        c = json.load(open(G.STATE_FILE, encoding="utf-8"))
        for mut in ({"exp_id": "other"}, {"active": False}, {"journal_seq": 99}, {"journal_hash": "0" * 64}):
            with open(G.STATE_FILE, "w", encoding="utf-8") as f:
                json.dump(dict(c, **mut), f)
            self._assert_fail_closed()

    def test_sentinel_deleted_or_foreign(self):
        self.start()
        sp = os.path.join(self.data, G.SENTINEL)
        os.remove(sp)
        self._assert_fail_closed()
        with open(sp, "w", encoding="utf-8") as f:
            json.dump({"exp_id": "other"}, f)
        self._assert_fail_closed()

    def test_journal_deleted_markers_remain(self):
        self.start()
        os.remove(G.JOURNAL)
        self._assert_fail_closed()
        with self.assertRaises(G.ExperimentGuard):
            G.recover("журнал зник")                         # без --abandon нічого не «лікується»
        with contextlib.redirect_stdout(io.StringIO()):
            G.recover("журнал втрачено, завершую", abandon=True)
        st = G.state()
        self.assertEqual(st["status"], "INACTIVE")
        self.assertEqual(L.read_ledger(G.JOURNAL)[-1]["type"], "experiment_lost")
        with self.assertRaises(G.ExperimentGuard):              # продовжити той самий експеримент неможливо
            G.verify_inputs("qa-collect")

    def test_everything_deleted_but_local_anchor_detects(self):
        self.start()
        for p in (G.JOURNAL, G.STATE_FILE, os.path.join(self.data, G.SENTINEL)):
            os.remove(p)
        st = G.state()
        self.assertEqual(st["status"], "INCONSISTENT")
        self.assertTrue(any("обрізано або втрачено" in r for r in st["reasons"]))

    def test_everything_including_anchors_deleted_cannot_continue_silently(self):
        self.start()
        for p in (G.JOURNAL, G.STATE_FILE, os.path.join(self.data, G.SENTINEL), A.ANCHOR_FILE):
            os.remove(p)
        self.assertEqual(G.state()["status"], "INACTIVE")
        with self.assertRaises(G.ExperimentGuard):              # qa-collect / qa-settle / qa-report відмовляють
            G.verify_inputs("qa-settle")

    def test_journal_truncated_vs_anchor(self):
        self.start()
        pid = G.issue_permit("alias", "тест")
        A.make("b5a")
        lines = open(G.JOURNAL, encoding="utf-8").read().splitlines(True)
        with open(G.JOURNAL, "w", encoding="utf-8", newline="\n") as f:
            f.writelines(lines[:-1])
        st = G.state()
        self.assertEqual(st["status"], "INCONSISTENT")
        self.assertTrue(any("обрізано" in r for r in st["reasons"]))

    def test_journal_rewritten_consistently_vs_anchor(self):
        self.start()
        recs = L.read_ledger(G.JOURNAL)
        out, prev = [], L.GENESIS
        for r in recs:
            r = json.loads(json.dumps(r))
            r["data"]["reason"] = "переписано"
            r["prev"] = prev
            r["hash"] = L._hash(r)
            prev = r["hash"]
            out.append(r)
        with open(G.JOURNAL, "w", encoding="utf-8", newline="\n") as f:
            for r in out:
                f.write(L._canon(r) + "\n")
        st = G.state()
        self.assertEqual(st["status"], "INCONSISTENT")
        self.assertTrue(any("переписано" in r for r in st["reasons"]))

    def test_torn_tail_after_crash_mid_append(self):
        self.start()
        with open(G.JOURNAL, "ab") as f:
            f.write(b'{"seq":2,"type":"perm')                 # обрив посередині запису: немає \n
        self._assert_fail_closed()
        with self.assertRaises(ValueError):
            L.append_record(G.JOURNAL, "x", {})               # дописування поверх обірваного хвоста заборонене
        ok, text = A.check("b5a")
        self.assertFalse(ok)
        self.assertIn("TORN_TAIL", text)
        G.recover("збій живлення")
        self.assertEqual(G.state()["status"], "ACTIVE")
        torn = [n for n in os.listdir(self.tmp) if n.startswith("b5a_log.jsonl.torn.")]
        self.assertEqual(len(torn), 1)
        self.assertEqual(open(self.path(torn[0]), "rb").read(), b'{"seq":2,"type":"perm')

    def test_journal_chain_broken_inside_is_not_auto_repaired(self):
        self.start()
        G.issue_permit("alias", "тест")
        lines = open(G.JOURNAL, encoding="utf-8").read().splitlines(True)
        r = json.loads(lines[0])
        r["data"]["reason"] = "змінено"
        lines[0] = L._canon(r) + "\n"
        with open(G.JOURNAL, "w", encoding="utf-8", newline="\n") as f:
            f.writelines(lines)
        self._assert_fail_closed()
        with self.assertRaises(G.ExperimentGuard):
            G.recover("спроба")

    def test_stop_returns_to_inactive(self):
        self.start()
        G.stop("кінець")
        self.assertEqual(G.state()["status"], "INACTIVE")
        P.append_alias("z", "Anna A")


# ============================== H2: зміни поза захищеними функціями ==============================
class BypassDetectionTests(Base):
    def _expect_locked_after(self, mutate):
        self.start()
        mutate()
        with self.assertRaises(G.ExperimentGuard):
            G.verify_inputs("qa-settle")
        st = G.state()
        self.assertEqual(st["status"], "LOCKED")
        self.assertEqual(L.read_ledger(G.JOURNAL)[-1]["type"], "unauthorized_change")
        for cmd in ("qa-collect", "qa-report"):
            with self.assertRaises(G.ExperimentGuard):
                G.verify_inputs(cmd)
        before = self.protected_shas()
        with self.assertRaises(G.ExperimentGuard):
            P.append_alias("q", "Anna A")
        self.assertEqual(before, self.protected_shas())
        G.ack("перевірено власником")
        self.assertEqual(G.state()["status"], "ACTIVE")
        G.verify_inputs("qa-collect")
        rp = G.state()["replay"]
        self.assertEqual(rp["boundaries"][-1]["cause"], "owner_ack")

    def test_data_csv_edited_directly(self):
        p = os.path.join(self.data, "wta_matches_qual_itf_2026.csv")
        self._expect_locked_after(lambda: open(p, "a", encoding="utf-8").write("x\n"))

    def test_unlogged_csv_added(self):
        self._expect_locked_after(lambda: write_csv(os.path.join(self.data, "wta_matches_fs_20261208.csv"), [row("E", "F")]))

    def test_data_csv_deleted(self):
        self._expect_locked_after(lambda: os.remove(os.path.join(self.data, "wta_matches_qual_itf_2026.csv")))

    def test_aliases_edited_directly(self):
        self._expect_locked_after(lambda: open(self.path("aliases.csv"), "a", encoding="utf-8").write("x,Anna A\n"))

    def test_identity_log_created_directly(self):
        self._expect_locked_after(lambda: L.append_record(I.IDENTITY_LOG, "merge", {"a": "1", "b": "2"}))

    def test_freshness(self):
        now = 2_000_000_000.0
        self.assertAlmostEqual(G.require_fresh(now - 7 * 86400, now), 7.0)
        with self.assertRaises(G.ExperimentGuard):
            G.require_fresh(now - 8.01 * 86400, now)          # тижнева збірка не пройшла: старий стан не використовується
        with self.assertRaises(G.ExperimentGuard):
            G.require_fresh(None, now)


# ============================== M5: обхід через шляхи ==============================
class PathBypassTests(Base):
    def setUp(self):
        super().setUp()
        self.start()

    def _refused(self, fn):
        before = self.protected_shas()
        with self.assertRaises((G.ExperimentGuard, SystemExit)):
            fn()
        self.assertEqual(before, self.protected_shas())

    def test_alias_variants(self):
        rel = os.path.relpath(self.path("aliases.csv"))
        variants = [rel, self.path("aliases.csv"), self.path("data", "..", "aliases.csv"), self.path(".", "aliases.csv")]
        if os.name == "nt":
            variants += [self.path("ALIASES.CSV"), self.path("aliases.csv."), self.path("aliases.csv "), self.path("aliases.csv::$DATA"),
                         self.path("aliases.csv:stream")]
        for v in variants:
            self._refused(lambda v=v: P.append_alias("x", "Anna A", path=v))

    def test_symlink_and_hardlink(self):
        link = self.path("al_link.csv")
        try:
            os.symlink(self.path("aliases.csv"), link)
        except (OSError, NotImplementedError):
            link = None
        if link:
            self._refused(lambda: P.append_alias("x", "Anna A", path=link))
        hard = self.path("al_hard.csv")
        try:
            os.link(self.path("aliases.csv"), hard)
        except (OSError, NotImplementedError):
            self.skipTest("жорсткі посилання недоступні")
        self._refused(lambda: P.append_alias("x", "Anna A", path=hard))

    def test_identity_log_alternative_spellings(self):
        variants = [os.path.relpath(I.IDENTITY_LOG), self.path("data", "..", "identity_log.jsonl")]
        if os.name == "nt":
            variants.append(I.IDENTITY_LOG.upper())
        for v in variants:
            self._refused(lambda v=v: I.log_event("merge", {"a": "1", "b": "2"}, v))

    def test_data_dir_alternative_spellings(self):
        snap, _ = DA.snapshot("тест")
        variants = [self.data, self.data + os.sep, os.path.join(self.data, "..", "data"), os.path.relpath(self.data)]
        if os.name == "nt":
            variants.append(self.data.upper())
        for v in variants:
            self._refused(lambda v=v: DA.rollback(snap, data_dir=v))
            src = self.path("incoming")
            os.makedirs(src, exist_ok=True)
            write_csv(os.path.join(src, "wta_matches_new.csv"), [row("G", "H")])
            plan = DA.plan_import(src, data_dir=v)
            self._refused(lambda v=v: DA.apply_import(src, plan, data_dir=v))

    def test_unprotected_other_paths_still_work(self):
        P.append_alias("x", "Anna A", path=self.path("other_aliases.csv"))
        I.log_event("merge", {"a": "1", "b": "2"}, self.path("sandbox_identity.jsonl"))
        self.assertTrue(os.path.exists(self.path("other_aliases.csv")))

    def test_cli_out_cannot_overwrite_protected(self):
        G.stop("для перевірки поза експериментом")             # --out заборонено ЗАВЖДИ, не лише під час експерименту
        target = os.path.join(self.data, "wta_matches_qual_itf_2026.csv")
        before = self.protected_shas()
        for argv in (("data-audit", "--out", target), ("data-audit", "--out", os.path.relpath(target)), ("report", "--out", target),
                     ("data-audit", "--out", self.path("aliases.csv")), ("data-audit", "--out", G.JOURNAL), ("data-audit", "--out", self.path("model.json"))):
            code, out, err = run_cli(*argv)
            self.assertNotEqual(code, 0, argv)
            self.assertIn("захищений файл", err)
        self.assertEqual(before, self.protected_shas())

    def test_cli_download_and_alias_refused_without_permit(self):
        before = self.protected_shas()
        code, out, err = run_cli("download", "--from-year", "2026", "--to-year", "2026")
        self.assertEqual(code, 2)
        self.assertIn("ЗАХИСТ ЕКСПЕРИМЕНТУ", err)
        code, out, err = run_cli("data-rollback", "x", "--yes")
        self.assertEqual(code, 2)
        self.assertEqual(before, self.protected_shas())


# ============================== M6: дозволи, паралельність, атомарність ==============================
def _child_use_permit(root, pid, q):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from helpers import Sandbox
    from itfbot import expguard as G2, players as P2
    with Sandbox(root):
        try:
            with G2.permit_scope("alias", pid):
                time.sleep(0.3)
                P2.append_alias("par", "Anna A")
            q.put("ok")
        except G2.ExperimentGuard as e:
            q.put("refused: " + str(e)[:60])


class PermitTests(Base):
    def setUp(self):
        super().setUp()
        self.start()

    def test_permit_single_use(self):
        pid = G.issue_permit("alias", "виправлення імені")
        with G.permit_scope("alias", pid):
            P.append_alias("one", "Anna A")
        with self.assertRaises(G.ExperimentGuard):
            with G.permit_scope("alias", pid):
                P.append_alias("two", "Anna A")
        txt = open(self.path("aliases.csv"), encoding="utf-8").read()
        self.assertIn("one,", txt)
        self.assertNotIn("two,", txt)
        rp = G.state()["replay"]
        self.assertEqual(rp["boundaries"][-1]["cause"], "alias_change")
        G.verify_inputs("qa-collect")                       # визнаний відбиток оновлено

    def test_permit_wrong_action_expired_unknown(self):
        pid = G.issue_permit("download", "оновлення")
        with self.assertRaises(G.ExperimentGuard):
            with G.permit_scope("alias", pid):
                pass
        with self.assertRaises(G.ExperimentGuard):
            with G.permit_scope("alias", "nope"):
                pass
        pid2 = G.issue_permit("alias", "тест", hours=1)
        with mock.patch.object(G, "_now", lambda: time.time() + 2 * 3600):
            with self.assertRaises(G.ExperimentGuard):
                with G.permit_scope("alias", pid2):
                    pass

    def test_permit_cannot_cover_other_writer(self):
        pid = G.issue_permit("alias", "тест")
        before = sha(I.IDENTITY_LOG)
        with self.assertRaises(G.ExperimentGuard):
            with G.permit_scope("alias", pid):
                I.log_event("merge", {"a": "1", "b": "2"})       # дозвіл alias не дає права писати identity_log
        self.assertEqual(before, sha(I.IDENTITY_LOG))

    def test_parallel_processes_same_permit(self):
        pid = G.issue_permit("alias", "паралельний тест")
        ctx = mp.get_context("spawn")
        q = ctx.Queue()
        ps = [ctx.Process(target=_child_use_permit, args=(self.tmp, pid, q)) for _ in range(2)]
        for p in ps:
            p.start()
        for p in ps:
            p.join(120)
        res = sorted(q.get(timeout=5) for _ in ps)
        self.assertEqual(sum(r == "ok" for r in res), 1, res)
        self.assertTrue(res[1].startswith("refused"), res)
        self.assertEqual(open(self.path("aliases.csv"), encoding="utf-8").read().count("par,"), 1)
        self.assertEqual(G.state()["status"], "ACTIVE")

    def test_exception_inside_permitted_op_is_recorded(self):
        pid = G.issue_permit("alias", "тест")
        with self.assertRaises(RuntimeError):
            with G.permit_scope("alias", pid):
                P.append_alias("half", "Anna A")
                raise RuntimeError("збій посередині")
        done = [r for r in L.read_ledger(G.JOURNAL) if r["type"] == "permit_done"][-1]["data"]
        self.assertFalse(done["ok"])
        self.assertEqual(done["classification"]["class"], "alias_change")
        self.assertEqual(G.state()["status"], "ACTIVE")
        G.verify_inputs("qa-collect")

    def test_killed_process_leaves_open_op_locked(self):
        pid = G.issue_permit("alias", "тест")
        with G.locked():
            G._append("permit_use", {"permit_id": pid, "action": "alias", "before_fp_sha256": "x"})   # процес убито після витрати дозволу
        st = G.state()
        self.assertEqual(st["status"], "LOCKED")
        self.assertIn(pid, st["reasons"][0])
        G.ack("перевірено: операція не відбулась")
        self.assertEqual(G.state()["status"], "ACTIVE")

    def test_atomic_new_csv(self):
        fn = os.path.join(self.data, "wta_matches_fs_x.csv")
        with self.assertRaises(IOError):
            with U.atomic_new_csv(fn, ["a"], expect_rows=2) as w:
                w.writerow([1])                               # перевірка не пройшла -> нічого не опубліковано
        self.assertFalse(os.path.exists(fn) or os.path.exists(fn + ".part"))
        open(fn, "w").write("existing\n")
        with self.assertRaises(FileExistsError):
            with U.atomic_new_csv(fn, ["a"], expect_rows=1) as w:
                w.writerow([1])
        self.assertEqual(open(fn).read(), "existing\n")       # наявний файл не перезаписано
        self.assertFalse(os.path.exists(fn + ".part"))

    def test_part_file_invisible_to_manifest(self):
        open(os.path.join(self.data, "wta_matches_fs_y.csv.part"), "w").write("x")
        self.assertNotIn("wta_matches_fs_y.csv.part", PV.data_manifest()["files"])

    def test_manifest_reader_ignores_new_and_refuses_changed(self):
        man = PV.data_manifest()
        write_csv(os.path.join(self.data, "wta_matches_fs_late.csv"), [row("L", "M")])
        got, extra = PV.read_manifest_files(man)
        self.assertEqual(sorted(got), sorted(man["files"]))
        self.assertEqual(extra, ["wta_matches_fs_late.csv"])
        open(os.path.join(self.data, "wta_matches_qual_itf_2026.csv"), "a").write("z\n")
        with self.assertRaises(PV.DataChanged):
            PV.read_manifest_files(man)


# ============================== імпорти й M7 ==============================
class ImportTests(Base):
    def _import(self, name, rows):
        with G.import_scope("test-import") as ctx:
            fn = os.path.join(self.data, name)
            G.guard_write("import", fn)
            with U.atomic_new_csv(fn, HEADER, len(rows)) as w:
                w.writerows(rows)
            G.register_new_file(ctx, fn, len(rows))

    def test_import_inactive_writes_imports_log_only(self):
        self._import("wta_matches_fs_20261208.csv", [row("E E", "F F")])
        recs = L.read_ledger(G.IMPORTS_LOG)
        self.assertEqual(recs[0]["data"]["file"], "wta_matches_fs_20261208.csv")
        self.assertFalse(os.path.exists(G.JOURNAL))

    def test_import_active_appended_and_accepted(self):
        self.start()
        self._import("wta_matches_fs_20261208.csv", [row("E E", "F F")])
        last = L.read_ledger(G.JOURNAL)[-1]
        self.assertEqual(last["type"], "import")
        self.assertEqual(last["data"]["classification"]["class"], "data_appended")
        G.verify_inputs("qa-settle")

    def test_import_cannot_overwrite(self):
        self.start()
        before = self.protected_shas()
        with self.assertRaises(G.ExperimentGuard):
            with G.import_scope("test-import"):
                G.guard_write("import", os.path.join(self.data, "wta_matches_qual_itf_2026.csv"))
        self.assertEqual(before, self.protected_shas())

    def test_import_refused_when_locked(self):
        self.start()
        open(self.path("aliases.csv"), "a").write("x,y\n")
        with self.assertRaises(G.ExperimentGuard):
            G.verify_inputs("qa-collect")
        with self.assertRaises(G.ExperimentGuard):
            self._import("wta_matches_fs_20261209.csv", [row("E", "F")])

    def test_import_overlapping_settled_fact_is_rewrite_with_boundary(self):
        self.start()
        from itfbot.util import norm_name
        with G.locked():
            G._append("fact", {"pred_id": "p1", "pair": [norm_name("Anna A"), norm_name("Bella B")], "S": "2026-12-09", "tokens": ["heraklion"]})
        # той самий матч з іншого джерела (дубль між джерелами) -> зафіксований факт міг би змінитись
        self._import("wta_matches_fs_20261209.csv", [["", "W35 Heraklion", "Hard", "", "35", "20261209", "", "Anna A", "Bella B", "", "", "6-2 6-3", "3", "R32"]])
        recs = L.read_ledger(G.JOURNAL)
        imp = [r for r in recs if r["type"] == "import"][-1]["data"]["classification"]
        self.assertEqual(imp["class"], "data_rewritten")
        self.assertEqual(recs[-1]["type"], "boundary")
        self.assertEqual(recs[-1]["data"]["cause"], "data_rewritten")

    def test_classify_append_rules(self):
        from itfbot.util import norm_name
        facts = [{"pred_id": "p", "pair": [norm_name("Anna A"), norm_name("Bella B")], "S": "2026-12-09", "tokens": ["heraklion"]}]
        mk = lambda w, l, d, t, cls="X": {"w": w, "l": l, "tourney_date": d, "cls": cls, "tokens": frozenset(t)}
        self.assertEqual(G.classify_append([mk("Bella B", "Anna A", 20261209, {"heraklion"})], facts)["class"], "data_rewritten")
        self.assertEqual(G.classify_append([mk("Anna A", "Bella B", 20261209, {"monastir"})], facts)["class"], "data_appended")   # конфлікт назви
        self.assertEqual(G.classify_append([mk("Anna A", "Bella B", 20261215, {"heraklion"})], facts)["class"], "data_appended")  # поза вікном X
        self.assertEqual(G.classify_append([mk("Anna A", "Bella B", 20261207, {"heraklion"}, "W1")], facts)["class"], "data_rewritten")
        self.assertEqual(G.classify_append([mk("Anna A", "Cara C", 20261209, {"heraklion"})], facts)["class"], "data_appended")
        ex = [mk("Anna A", "Bella B", 20261207, {"heraklion"}, "W1")]
        r = G.classify_append([mk("Anna A", "Bella B", 20261209, set())], [], ex)
        self.assertEqual((r["class"], r["overlap_existing_rows"]), ("data_appended", 1))     # перетин без факту — лише лічильник

    def test_permitted_download_like_rewrite_creates_boundary(self):
        self.start()
        pid = G.issue_permit("data-import", "оновлення Sackmann")
        src = self.path("incoming")
        os.makedirs(src)
        write_csv(os.path.join(src, "wta_matches_qual_itf_2026.csv"), [row("Anna A", "Bella B"), row("Cara C", "Dina D"), row("X", "Y")])
        plan = DA.plan_import(src)
        with G.permit_scope("data-import", pid):
            DA.apply_import(src, plan)
        recs = L.read_ledger(G.JOURNAL)
        done = [r for r in recs if r["type"] == "permit_done"][-1]["data"]
        self.assertEqual(done["classification"]["class"], "data_rewritten")
        self.assertEqual(recs[-1]["type"], "boundary")


# ============================== M8, M10 ==============================
class CalendarAnchorTests(Base):
    def test_calendar(self):
        cal = G.calendar(T0)
        self.assertEqual([cal["looks"][k]["cutoff"] for k in ("12", "24", "36")], ["2027-03-01T00:00:00Z", "2027-05-24T00:00:00Z", "2027-08-16T00:00:00Z"])
        self.assertEqual(cal["looks"]["12"]["report_not_before"], "2027-03-15T00:00:00Z")
        for bad in ("2026-12-08T00:00:00Z", "2026-12-07T01:00:00Z", "2026-12-07", None):
            with self.assertRaises(G.ExperimentGuard):
                G.calendar(bad)
        import calendar as C
        ts = lambda s: C.timegm(time.strptime(s, "%Y-%m-%dT%H:%M:%SZ"))
        self.assertEqual(G.week_index(T0, ts("2026-12-07T00:00:00Z")), 1)
        self.assertEqual(G.week_index(T0, ts("2026-12-13T23:59:59Z")), 1)
        self.assertEqual(G.week_index(T0, ts("2026-12-14T00:00:00Z")), 2)
        self.assertIsNone(G.week_index(T0, ts("2026-12-06T23:59:59Z")))
        self.assertEqual(G.week_index(T0, ts("2027-02-28T23:59:59Z")), 12)

    def test_track_a_ledgers_are_anchored(self):
        for n in ("b5a", "model_registry", "imports"):
            self.assertIn(n, A.ledgers())
        self.start()
        G.issue_permit("alias", "тест")
        rec, msg = A.make("b5a")
        self.assertIsNotNone(rec, msg)
        ok, text = A.check("b5a", extra_files=())
        self.assertTrue(ok, text)

    def test_repair_torn_tail_refuses_if_prefix_broken(self):
        p = self.path("x.jsonl")
        L.append_record(p, "a", {})
        L.append_record(p, "b", {})
        lines = open(p, encoding="utf-8").read().splitlines(True)
        r = json.loads(lines[0])
        r["data"] = {"z": 1}
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(L._canon(r) + "\n" + lines[1] + '{"seq":3')
        with self.assertRaises(ValueError):
            L.repair_torn_tail(p)


class CodeManifestTests(unittest.TestCase):
    def test_code_manifest_scope(self):
        man = PV.code_manifest(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        self.assertIn("itf_bot.py", man["files"])
        self.assertIn("itfbot/expguard.py", man["files"])
        self.assertIn("itfbot/qstats.py", man["files"])
        self.assertFalse(any(k.startswith(("tools/", "tests/", "archive/")) or not k.endswith(".py") for k in man["files"]))


if __name__ == "__main__":
    unittest.main()


class CliTests(Base):
    def test_qa_cli_flow(self):
        code, out, err = run_cli("qa-status")
        self.assertIn("INACTIVE", out)
        code, out, err = run_cli("qa-start", "--t0", "2026-12-08T00:00:00Z", "--protocol-sha256", PROTO, "--reason", "x")
        self.assertEqual(code, 2)                                    # не понеділок
        code, out, err = run_cli("qa-start", "--t0", T0, "--protocol-sha256", PROTO, "--reason", "тест у пісочниці")
        self.assertEqual(code, 0, err)
        self.assertIn("ITF-ANCHOR v1 b5a", out)
        code, out, err = run_cli("qa-permit", "--action", "alias", "--reason", "виправлення")
        pid = out.split()[1].rstrip(":")
        before = sha(self.path("aliases.csv"))
        code, out, err = run_cli("alias", "zz", "Anna A")            # без --permit: відмова до будь-якого запису
        self.assertEqual(code, 2)
        self.assertEqual(before, sha(self.path("aliases.csv")))
        code, out, err = run_cli("download", "--from-year", "2026", "--to-year", "2026", "--permit", pid)
        self.assertEqual(code, 2)                                    # дозвіл іншої дії
        os.remove(G.STATE_FILE)
        code, out, err = run_cli("qa-status")
        self.assertIn("INCONSISTENT", out)
        code, out, err = run_cli("qa-recover", "--reason", "кеш видалено")
        self.assertIn("ACTIVE", out)
        code, out, err = run_cli("qa-stop", "--reason", "кінець")
        self.assertEqual(code, 0)
        code, out, err = run_cli("qa-status")
        self.assertIn("INACTIVE", out)


class FreezeStateTests(Base):
    """H1 для model_freeze.json: реєстр — джерело істини, файл — кеш."""

    def _on(self):
        rec = L.append_record(G.REGISTRY_LOG, "freeze_on", {"label": "M0", "model_sha256": "m" * 64, "dq_sha256": "d" * 64})
        with open(G.FREEZE_FILE, "w", encoding="utf-8") as f:
            json.dump({"label": "M0", "model_sha256": "m" * 64, "dq_sha256": "d" * 64, "registry_seq": rec["seq"], "registry_hash": rec["hash"]}, f)
        return rec

    def test_off_by_default(self):
        self.assertEqual(G.freeze_state()["status"], "OFF")

    def test_on_and_lost_file_is_not_off(self):
        self._on()
        self.assertEqual(G.freeze_state()["status"], "ON")
        os.remove(G.FREEZE_FILE)
        self.assertEqual(G.freeze_state()["status"], "INCONSISTENT")

    def test_corrupt_partial_or_mismatched_file(self):
        self._on()
        good = open(G.FREEZE_FILE, encoding="utf-8").read()
        for bad in ("{", good[:20], json.dumps(dict(json.loads(good), model_sha256="x" * 64)), json.dumps(dict(json.loads(good), registry_seq=7))):
            with open(G.FREEZE_FILE, "w", encoding="utf-8") as f:
                f.write(bad)
            self.assertEqual(G.freeze_state()["status"], "INCONSISTENT", bad[:30])

    def test_file_without_registry_or_after_off(self):
        self._on()
        L.append_record(G.REGISTRY_LOG, "freeze_off", {"reason": "кінець"})
        self.assertEqual(G.freeze_state()["status"], "INCONSISTENT")      # кеш лишився після freeze_off
        os.remove(G.FREEZE_FILE)
        self.assertEqual(G.freeze_state()["status"], "OFF")
        os.remove(G.REGISTRY_LOG)
        with open(G.FREEZE_FILE, "w", encoding="utf-8") as f:
            f.write("{}")
        self.assertEqual(G.freeze_state()["status"], "INCONSISTENT")

    def test_registry_torn_or_truncated(self):
        self._on()
        A.make("model_registry")
        with open(G.REGISTRY_LOG, "ab") as f:
            f.write(b'{"seq":2')
        self.assertEqual(G.freeze_state()["status"], "INCONSISTENT")
        open(G.REGISTRY_LOG, "w").close()
        self.assertEqual(G.freeze_state()["status"], "INCONSISTENT")      # якір бачить зниклий запис


class K4PrimitiveTests(unittest.TestCase):
    """Класи рядків §3.3 і вікна §3.7, на яких стоїть класифікація M7."""

    def test_row_class_table(self):
        from itfbot import k4
        R = k4.row_class
        self.assertEqual(R("fs", "", "", 20261209), "X")
        self.assertEqual(R("sackmann", "35", "32", 20261207), "W1")       # ITF, понеділок
        self.assertEqual(R("sackmann", "35", "32", 20261208), "D")        # ITF, вівторок
        self.assertEqual(R("sackmann", "35", "128", 20261207), "W2")      # сітка ≥ 96
        self.assertEqual(R("sackmann", "35", "80", 20261207), "D")        # ITF із сіткою > 64
        self.assertEqual(R("sackmann", "C", "32", 20261208), "W1")        # C, вівторок
        self.assertEqual(R("sackmann", "I", "32", 20261213), "W2")        # I, неділя
        self.assertEqual(R("sackmann", "P", "32", 20261210), "D")         # P, четвер
        self.assertEqual(R("sackmann", "G", "128", 20261207), "W2")
        self.assertEqual(R("sackmann", "PM", "", 20261209), "W2")
        for lvl in ("", "D", "F", "O", "W", "?"):
            self.assertEqual(R("sackmann", lvl, "32", 20261207), "D", lvl)
        self.assertEqual(R("cp", "35", "32", 20261207), "D")              # _cp_ до перевірки семантики дати
        self.assertEqual(R("other", "35", "32", 20261207), "D")
        self.assertEqual(R("sackmann", "35", "32", 20261207, tid_multi_dates=True), "D")
        self.assertEqual(R("sackmann", "35", "32", 20261207, has_tid=False), "D")
        self.assertEqual(R("sackmann", "35", "x", "bad"), "D")
        self.assertEqual(k4.src_kind("wta_matches_qual_itf_2026.csv"), "sackmann")
        self.assertEqual(k4.src_kind("wta_matches_cp_20261201_1.csv"), "cp")
        self.assertEqual(k4.src_kind("wta_matches_fs_20261201.csv"), "fs")
        self.assertEqual(k4.src_kind("canonical_players.csv"), "other")

    def test_tokens_and_windows(self):
        from itfbot import k4
        self.assertEqual(k4.tourn_tokens("W35 Heraklion"), {"heraklion"})
        self.assertEqual(k4.tourn_tokens("WTA 125K Colina, Chile Women Singles"), {"colina", "chile"})
        self.assertEqual(k4.tourn_tokens("W15 Cayenne (French Guiana)"), {"cayenne", "french", "guiana"})
        self.assertEqual(k4.names_relation(frozenset(), {"x"}), "unknown")
        self.assertEqual(k4.names_relation({"monastir"}, {"heraklion"}), "conflict")
        d = __import__("datetime").date(2026, 12, 7).toordinal()
        self.assertEqual(k4.s_window("W1", 20261207), (d - 3, d + 8))
        self.assertEqual(k4.s_window("D", 20261207), (d - 8, d + 27))

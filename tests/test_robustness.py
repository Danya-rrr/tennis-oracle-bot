"""Стійкість до збоїв і некоректних файлів: журнали й модель не губляться при збої запису, пошкоджені входи дають зрозуміле повідомлення."""
import csv, json, os, unittest
from unittest import mock

from helpers import FAV_A, TmpCase, make_rows, run_cli, write_db
from itfbot import model as model_mod
from itfbot.journals import core_log, positions


class AtomicWrites(TmpCase):
    def test_positions_journal_survives_failed_rewrite(self):
        row = {c: "" for c in positions.POS_COLS}
        row.update({"id": "1", "p1": "A", "p2": "B", "stake": "100", "odds": "2"})
        positions._write_pos([row])
        before = open(positions.POS_FILE, "rb").read()
        with mock.patch.object(csv.DictWriter, "writerows", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                positions._write_pos([row, dict(row, id="2")])
        self.assertEqual(open(positions.POS_FILE, "rb").read(), before)
        self.assertEqual([r["id"] for r in positions._read_pos()], ["1"])
        self.assertEqual([f for f in os.listdir(self.tmp) if f.endswith(".tmp")], [])

    def test_core_log_rewrite_survives_failure_but_append_still_appends(self):
        core_log._write_core_log([{"p1": "A", "p2": "B"}], "w")
        before = open(core_log.CORE_LOG, "rb").read()
        with mock.patch.object(csv.DictWriter, "writerows", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                core_log._write_core_log([{"p1": "C"}], "w")
        self.assertEqual(open(core_log.CORE_LOG, "rb").read(), before)
        core_log._write_core_log([{"p1": "C"}], "a")
        self.assertEqual([r["p1"] for r in core_log._read_core_log()], ["A", "C"])

    def test_interrupted_build_keeps_previous_model(self):
        write_db(self.path("data"), make_rows(years=(2024,), n_players=40))
        import contextlib, io
        with contextlib.redirect_stdout(io.StringIO()):
            model_mod.build(64.0, 0.75)
        before = open(model_mod.MODEL_FILE, "rb").read()
        with mock.patch.object(model_mod.json, "dump", side_effect=KeyboardInterrupt()):
            with contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(KeyboardInterrupt):
                    model_mod.build(64.0, 0.75)
        self.assertEqual(open(model_mod.MODEL_FILE, "rb").read(), before)
        self.assertEqual(model_mod.load_model()[0].n[FAV_A] >= 0, True)


class CorruptInputs(TmpCase):
    def test_corrupt_model_json_gives_hint_not_traceback(self):
        for payload in ("{broken", "", "[]", "{}", '{"elo": 1}'):
            open(model_mod.MODEL_FILE, "w").write(payload)
            code, out, err = run_cli("find", "x")
            self.assertEqual(code, 1, payload)
            self.assertIn("build", err, payload)

    def test_corrupt_model_does_not_block_rebuild(self):
        open(model_mod.MODEL_FILE, "w").write("{broken")
        write_db(self.path("data"), make_rows(years=(2024,), n_players=40))
        self.assertEqual(run_cli("build")[0], 0)
        self.assertEqual(run_cli("find", "Blinkova")[0], 0)

    def test_invalid_schedule_json_gives_message(self):
        write_db(self.path("data"), make_rows(years=(2023, 2024), n_players=60))
        run_cli("build")
        p = self.path("bad.json")
        open(p, "w").write("<html>not json</html>")
        for cmd in ("core", "import-flashscore"):
            code, out, err = run_cli(cmd, p)
            self.assertEqual(code, 1, cmd)
            self.assertIn("bad.json", err, cmd)

    def test_schedule_json_wrong_shape_does_not_crash(self):
        write_db(self.path("data"), make_rows(years=(2023, 2024), n_players=60))
        run_cli("build")
        p = self.path("shape.json")
        json.dump({"items": []}, open(p, "w"))
        code, out, err = run_cli("core", p)
        self.assertEqual(code, 1)
        self.assertNotIn("Traceback", err)

    def test_schedule_items_with_missing_fields_are_tolerated(self):
        write_db(self.path("data"), make_rows(years=(2023, 2024), n_players=60))
        run_cli("build")
        p = self.path("odd.json")
        json.dump([{}, {"status": "scheduled"}, {"homePlayer": None, "awayPlayer": None, "status": "scheduled", "tour": "ITF Women"}, "junk", 5], open(p, "w"))
        code, out, err = run_cli("core", p, "--no-log")
        self.assertEqual(code, 0, err)

    def test_flashscore_items_with_garbage_values(self):
        write_db(self.path("data"), make_rows(years=(2023, 2024), n_players=60))
        run_cli("build")
        p = self.path("fs.json")
        json.dump([{"status": "finished", "winner": "home", "score": "x-y", "date": "2026-11-01", "homePlayer": "A", "awayPlayer": "B"},
                   {"status": "finished", "winner": "home", "score": None, "date": None}], open(p, "w"))
        code, out, err = run_cli("import-flashscore", p)
        self.assertEqual(code, 0, err)

    def test_positions_csv_with_blank_lines_and_bom_is_read(self):
        with open(positions.POS_FILE, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, positions.POS_COLS)
            w.writeheader()
            w.writerow({c: "" for c in positions.POS_COLS} | {"id": "7", "stake": "5", "odds": "2"})
            f.write("\n")
        rows = positions._read_pos()
        self.assertEqual([r["id"] for r in rows], ["7"])


if __name__ == "__main__":
    unittest.main()

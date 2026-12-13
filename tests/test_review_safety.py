"""Регресії аудиту 13.12.2026. Синтетичні входи, без доступу до робочих журналів та мережі."""
import argparse, csv, datetime, json, os, tarfile, tempfile, unittest
from pathlib import Path
from unittest import mock

from helpers import TmpCase
from itfbot import auto, betting, core_cmds, data, junior, matchgate, model, util
from itfbot.integrations import flashscore, oddspapi
from itfbot.journals import closing, predictions, resmatch
from tools import audit_data, make_vps_bundle


class ReviewInputs(TmpCase):
    def test_bad_queue_is_not_replaced(self) -> None:
        path = Path(oddspapi.OP_WATCH_FILE)
        for text in ("[1]", "{", '{"first":9}'):
            path.write_text(text)
            with self.assertRaises(SystemExit):
                oddspapi._op_watch_save([{"fid": 7}])
            self.assertEqual(path.read_text(), text)

    def test_linked_result_is_used_once(self) -> None:
        a = dict(match_day="2026-11-24", p1="Ana Smith", p2="Joanna Brown")
        b = dict(a, match_day="2026-11-25")
        m = dict(w=a["p1"], l=a["p2"], date=20261125, total=15, sets=[(6, 2), (6, 1)], match_id="xyz")
        other = dict(m, w="Smith A.", match_id="cito:itf_xyz")
        self.assertEqual(resmatch.result_id(m), resmatch.result_id(other))
        other["match_id"] = "different-source"
        resolved = resmatch.assign([a, b], lambda _: [m, other], today="2026-11-26",
                                   normalize=lambda name: "Ana Smith" if name == "Smith A." else name)
        self.assertEqual(list(resolved), [1])

    def test_import_date_precedes_week_for_the_same_result(self) -> None:
        monday = dict(match_day="2026-11-23", p1="Ana Smith", p2="Joanna Brown")
        tuesday = dict(monday, match_day="2026-11-24")
        weekly = dict(tour="W", w=monday["p1"], l=monday["p2"], date=20261123, total=15, sets=[(6, 2), (6, 1)],
                      src="wta_matches.csv", fs=False, ret=False)
        exact = dict(weekly, fs=True, date=20261124, src="wta_matches_fs_1.csv", match_id="abc")
        resolved = resmatch.assign([monday, tuesday], lambda _: [weekly, exact], today="2026-11-25")
        self.assertEqual(resolved, {1: exact})
        done = dict(tuesday, result_id=resmatch.result_id(exact), total_games="15")
        self.assertEqual(resmatch.assign([monday], lambda _: [weekly, exact], today="2026-11-25", settled=[done]), {})
        second = dict(weekly, date=20261130)
        third = dict(exact, date=20261128)
        matches = [weekly, second, third]
        rows = [monday, dict(monday, match_day="2026-11-28"), dict(monday, match_day="2026-11-30")]
        used = resmatch.assign(rows, lambda _: matches, today="2026-12-01")
        self.assertEqual(used, {0: weekly, 1: third})

    def test_late_arriving_close_is_collected(self) -> None:
        pair = dict(p1="Anne Adams", p2="Joanna Brown", match_day="2026-11-25", total_games="15", qual="0",
                    tournament="W15 ABC")
        offer = dict(pair, line="16.5", book="Superbet.pl", close_under="1.8", close_over="2.1",
                     start="2026-11-25T10:00")
        for change in (dict(tournament="W15 XYZ"), dict(qual="1"), dict(total_games="19")):
            self.assertEqual(closing.collect(pair, [offer | change]), ("", ""))
        with open(predictions.ODDS_HIST, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(offer))
            writer.writeheader()
            writer.writerow(offer)
        rows, result, waiting = predictions.fill_results([pair])
        self.assertEqual((result, waiting), (0, 0))
        self.assertEqual(rows[0]["close_over"], "16.5:Superbet.pl=2.1")

    def test_schedule_respects_zero_quota(self) -> None:
        for key in ("oddspapi_max", "oddspapi_month_cap"):
            with mock.patch.object(auto, "oddspapi_schedule") as schedule, self.assertRaises(SystemExit):
                auto._schedule_with_budget(argparse.Namespace(days=["today"], **{key: 0}))
            schedule.assert_not_called()

    def test_csv_uses_resolved_surname_and_full_name(self) -> None:
        self.assertFalse(core_cmds._csv_player("Maria", "Maria Smith", "Maria Smith"))
        self.assertFalse(core_cmds._csv_player("Maria Smith", "Smith M.", "Marta Smith"))
        self.assertTrue(core_cmds._csv_player("Smith", "Smith M.", "Marta Smith"))

    def test_provider_identity_survives_cache_loss(self) -> None:
        item = dict(date="2026-11-15", tournament="W15 ABC", homePlayer="Ann A", awayPlayer="Bea B",
                    winner="home", score="6-1 6-1", status="finished", matchId="x123")
        for mid, n in (("x123", 1), ("cito:itf_x123", 0)):
            args = argparse.Namespace(items=[dict(item, matchId=mid, homePlayer=mid)])
            self.assertEqual(flashscore.import_flashscore_cmd(args) or 0, n)
            Path(self.path("data", ".fs_seen")).unlink()

    def test_merged_rows_keep_delivery_attempts(self) -> None:
        r = dict(match_day="2026-12-01", p1="Ana Smith", p2="Bea Jo", total_games="")
        rows = [dict(r, deliveries=json.dumps([dict(status=s)])) for s in ("failed", "sent")]
        merged, removed = predictions.merge_dups(rows)
        self.assertEqual(removed, 1)
        self.assertEqual([x["status"] for x in json.loads(merged[0]["deliveries"])], ["failed", "sent"])

    def test_capped_week_does_not_repeat_paid_week(self) -> None:
        today = datetime.date.today()
        auto._mark_window(["last7days"], "limit", today, [])
        for _ in range(2):
            self.assertEqual(auto._results_days(argparse.Namespace()), ["yesterday", "today"])
            auto._mark_window(["yesterday", "today"], "ok", today, [])
        self.assertEqual(len(auto._coverage()["pending"]), 5)

    def test_closing_uses_one_book_and_both_sides(self) -> None:
        pair = dict(p1="Anne Adams", p2="Joanna Brown")
        quote = dict(pair, line="16.5", match_id="abc", book="Superbet.pl", close_under="1.8", close_over="2.1")
        self.assertEqual(closing.collect(pair, [quote]), ("16.5:Superbet.pl=1.8", "16.5:Superbet.pl=2.1"))
        self.assertEqual(closing.collect(pair, [quote, dict(quote, match_id="def")]), ("", ""))
        self.assertEqual(closing.collect(pair, [dict(quote, close_under="inf")]), ("", ""))
        under = {"Superbet.pl": 1.8, "Pinnacle": 2.0}
        self.assertEqual(closing.market(under, {"Betclic.pl": 2.0}), (0.5, False))
        p, fair = closing.market(under, {"Superbet.pl": 2.1})
        self.assertTrue(fair)
        self.assertAlmostEqual(p, 2.1 / 3.9)
        self.assertFalse(closing.superbet({}))
        self.assertFalse(closing.superbet({"quote_book": "csv"}))
        self.assertTrue(closing.superbet({"quote_book": "Superbet.pl"}))

    def test_conflicting_names_and_cities(self) -> None:
        for a, b in (("Smith A.", "Smith B."), ("Li X.", "Li Y."), ("Smith A.", "Bea Smith")):
            for other in ((b, "Eva Miller"), ("Eva Miller", b)):
                fixture = dict(id="1", p1=other[0], p2=other[1], ts=1800000000, tname="W15 San Diego")
                r = matchgate.match_fixture([fixture], [(a, "Eva Miller")], 1800000000, "San Diego", record=False)
                self.assertFalse(matchgate.passes(r["state"]))
        f = dict(id="2", p1="Ana Smith", p2="Eva Miller", ts=1800000000, tname="W15 San Diego")
        for city, start in (("San Antonio", 1800000000), ("San Diego", float("nan"))):
            r = matchgate.match_fixture([f], [(f["p2"], f["p1"])], start, city, record=False)
            self.assertFalse(matchgate.passes(r["state"]))

    def test_bad_amounts_never_reach_payout(self) -> None:
        for bad in (float("nan"), float("inf"), -float("inf"), -1.0):
            for args in ((bad, 0.1), (2, bad), (2, 0.1, bad)):
                with self.assertRaises(ValueError):
                    betting.eff_odds(*args)
        for args in ((1, 0.1), (2, 1), (2, 0.1, 0)):
            with self.assertRaises(ValueError):
                betting.eff_odds(*args)

    def test_offsets_and_date_only(self) -> None:
        self.assertEqual(util.parse_start_ts("2026-10-25T02:30:00+02:00"), util.parse_start_ts("2026-10-25T00:30Z"))
        self.assertNotEqual(util.parse_start_ts("2026-10-25T02:30+01:00"), util.parse_start_ts("2026-10-25T02:30+02:00"))
        for bad in ("2026-10-25", None, "2026-01-01T10:00garbage", "2026-02-31T00:00Z"):
            self.assertIsNone(util.parse_start_ts(bad))

    def test_exact_copies_only(self) -> None:
        row = dict(tour="W", date=20260302, w="Anna", l="Elena", tid="abc", rd="Q1", score_raw="6-1 6-2",
                   wr=None, lr=None, surface="Hard", bo=3, lvl="15", fs=False, itf=True, date_precision="week")
        rows = [row, row.copy(), dict(row, tid="def"), dict(row, rd="QF"), dict(row, score_raw="6-1 6-3"),
                dict(row, surface="Clay"), dict(row, score_raw=""), dict(row, score_raw="")]
        self.assertEqual(data._drop_exact(rows), 1)
        self.assertEqual(len(rows), 7)
        self.assertEqual(data._drop_exact(rows), 0)

    def test_junior_links_before_dedup(self) -> None:
        Path(self.path("name_links.csv")).write_text("name,base_name,decision\nAlias,Canonical,same\n", encoding="utf-8")
        folder = Path(self.path("data", "junior"))
        folder.mkdir(exist_ok=True)
        with (folder / "test.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["tourney_date", "winner_name", "loser_name", "score", "date_precision"])
            for winner in ("Alias", "Canonical"):
                w.writerow(["20260928", winner, "Opponent", "6-2 6-3", "week"])
            w.writerow(["20260928", "Alias", "Canonical", "6-1 6-4", "day"])
        seen = junior.load()
        self.assertTrue(junior._row({"tourney_date": "20260928", "winner_name": "Ann", "loser_name": "Eve",
                                     "score": "6-3 6-1"})["week"])
        self.assertIn("Canónical", junior.load(merged={"alias": "Canónical"}))
        self.assertEqual(set(seen), {"Canonical", "Opponent"})
        self.assertEqual(len(seen["Canonical"]), 1)
        core = argparse.Namespace(prof={})
        self.assertFalse(junior._eligible(core, seen, "Canonical", datetime.date(2026, 10, 1).toordinal()))
        self.assertTrue(junior._eligible(core, seen, "Canonical", datetime.date(2026, 10, 5).toordinal()))

    def test_capped_and_empty_responses_keep_window(self) -> None:
        a = argparse.Namespace(no_cito=True, results_days=["today"], max_results=1)
        with mock.patch.object(auto, "_apify_run", side_effect=[[{}], [], [{}]]), \
                mock.patch.object(auto, "format_warning", return_value=""), \
                mock.patch.object(auto, "import_flashscore_cmd", return_value=0):
            for status in ("limit", "empty", "ok"):
                a.max_results = 2 if status == "ok" else 1
                auto._fetch_results(a, "test", 0.1, [])
                self.assertEqual(auto._coverage()["status"], status)
                self.assertEqual(bool(auto._coverage()["pending"]), status != "ok")
        self.assertEqual(len(list(Path(auto.DATA_DIR).glob("fs_raw_*.json"))), 3)

    def test_interrupted_window(self) -> None:
        when = datetime.date.today() - datetime.timedelta(days=3)
        auto._mark_window(["today"], "running", when, [])
        self.assertEqual(auto._results_days(argparse.Namespace()), ["last7days"])
        auto._mark_window(["today"], "ok", datetime.date.today(), [])
        self.assertEqual(auto._coverage()["pending"], [when.isoformat()])

    def test_two_sources_require_score_orientation(self) -> None:
        a = dict(matchId="abc", tournament="W15 XYZ", date="2026-12-01", homePlayer="Anna Lee",
                 awayPlayer="Daria Mayer", surface="Hard", winner="away", score="4-6, 2-6")
        b = dict(a, matchId="cito:itf_abc", homePlayer="Daria Mayer", awayPlayer="Anna Lee",
                 winner="home", score="6-4 6-2")
        self.assertTrue(audit_data.confirmed_pair(a, b))
        for change in (dict(winner="away"), dict(score="6-1 6-2"), dict(date="2026-12-02"), dict(surface="Clay")):
            self.assertFalse(audit_data.confirmed_pair(a, b | change))


class Recovery(TmpCase):
    def test_pair_interruption_and_staleness(self) -> None:
        mp, dp = model.MODEL_FILE, model.DQ_FILE
        file = Path(self.path("data", "old.csv"))
        file.write_text("test")
        sig = model.input_digest()
        old = {"inputs": sig, "version": 1}
        model._save_pair(mp, dp, {}, {"n": 1}, old, sig)
        self.assertFalse(model.needs_build())
        names = Path(self.path("name_links.csv"))
        names.write_text("name,base_name,decision\n")
        os.utime(names, (100, 100))
        self.assertTrue(model.needs_build())
        names.unlink()
        self.assertFalse(model.needs_build())
        replace = os.replace

        def fail_second(src: str, dst: str) -> None:
            if dst == mp:
                raise OSError("interruption")
            replace(src, dst)

        with mock.patch.object(os, "replace", fail_second), self.assertRaises(OSError):
            model._save_pair(mp, dp, {}, {"n": 2}, dict(old, version=2), sig)
        self.assertEqual(json.loads(Path(mp).read_text())["generation"], old)
        self.assertEqual(model._read_dq(old)["n"], 1)
        self.assertTrue(model.needs_build())
        file.unlink()
        with self.assertRaises(SystemExit):
            model._save_pair(mp, dp, {}, {}, old, sig)

    def test_state_restore(self) -> None:
        root = Path(self.path())
        files = ["model.json", "data/adults.csv", "data/junior/a.csv", "name_links.csv", "data/.fs_seen",
                 "research_add_junior.csv", "oddspapi_watch.json", "data/.apify_coverage.json", "data/.cito_state.json"]
        for rel in files + ["data/fs_raw_123.json", ".env"]:
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(rel)
        with mock.patch.object(make_vps_bundle, "ROOT", str(root)), tempfile.TemporaryDirectory() as out:
            for full in (False, True):
                archive = str(Path(out, "state.tgz"))
                make_vps_bundle.save_state(archive, full)
                with tarfile.open(archive, "r:gz") as t:
                    self.assertEqual(set(t.getnames()), set(files + (["data/fs_raw_123.json"] if full else [])))
                    for rel in t.getnames():
                        self.assertEqual(t.extractfile(rel).read().decode(), rel)

    def test_independent_temporary_files(self) -> None:
        path = self.path("schedule.json")
        with util.atomic_write(path) as a:
            a.write("first")
            with util.atomic_write(path) as b:
                self.assertNotEqual(a.name, b.name)
                b.write("second")
            self.assertEqual(Path(path).read_text(), "second")
        self.assertEqual(Path(path).read_text(), "first")


if __name__ == "__main__":
    unittest.main()

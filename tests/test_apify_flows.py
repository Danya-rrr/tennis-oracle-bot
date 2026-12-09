"""integrations/apify.py наскрізно на заглушці мережі: fill / sol_fill."""
import csv, datetime, glob, json, os, unittest
from unittest import mock

from helpers import FAV_A, FAV_B, ModelCase, run_cli
from netfake import FakeNet
from itfbot.integrations import apify
from itfbot.integrations.apify import _fill_pick, _fill_tier2, _sol_save_odds


class ApifyBase(ModelCase):
    def setUp(self):
        for f in glob.glob(self.path("data", "*_fs_*")) + glob.glob(self.path("data", "sol_*_*")) + \
                [self.path("data", ".fs_seen"), self.path("data", ".sol_players.json"), self.path("odds_history.csv"),
                 self.path(".apify_token"), self.path("schedule.json")]:
            if os.path.exists(f):
                os.remove(f)

class Fill(ApifyBase):
    def test_names_estimate_without_yes(self):
        with FakeNet(lambda *a: self.fail("мережа не потрібна")) as net:
            code, out, _ = run_cli("fill", "Bosio V.", "Konishi Silva J.")
        self.assertEqual(code, 0)
        self.assertIn("Кошторис ≈ $0.30", out)              # 2 гравчині * 30 матчів * $0.005
        self.assertEqual(net.calls, [])

    def test_missing_schedule_exits(self):
        self.assertNotEqual(run_cli("fill")[0], 0)

    def test_run_imports_results_and_odds_history_and_remembers_players(self):
        open(self.path(".apify_token"), "w").write("tok")
        item = {"status": "finished", "format": "SINGLES", "sets": [[6, 1], [6, 2]], "winner": 1, "player1": "Heddar H.", "player2": "Blinkova A.",
                "gender": "WOMEN", "tournament": "W15 Foo (Spain)", "startTime": "2026-11-12T10:00:00", "matchId": "sol1", "qualification": False,
                "totalGames": 15, "totalGamesOdds": [{"bookmaker": "x", "line": 16.5, "openingUnder": 1.8, "lastUnder": 1.7, "openingOver": 2.0, "lastOver": 2.1}]}

        def h(url, data, headers):
            if "/runs" in url and data is not None:
                return {"data": {"id": "r1", "status": "SUCCEEDED", "defaultDatasetId": "d1", "usageTotalUsd": 0.03}}
            if "datasets/d1/items" in url:
                return [item]
            raise AssertionError(url)
        with FakeNet(h) as net:
            code, out, err = run_cli("fill", "Heddar H.", "--yes", "--no-build")
        self.assertEqual(code, 0, err)
        body = json.loads(net.calls[0][1])
        self.assertEqual(body["players"], ["Heddar H."])
        self.assertTrue(body["includeOdds"])
        rows = list(csv.DictReader(open(self.path("odds_history.csv"), encoding="utf-8")))
        self.assertEqual((rows[0]["match_id"], rows[0]["line"], rows[0]["close_under"]), ("sol1", "16.5", "1.7"))
        self.assertEqual(json.load(open(self.path("data", ".sol_players.json"), encoding="utf-8")), {"Heddar H.": __import__("datetime").date.today().isoformat()})
        self.assertEqual(_sol_save_odds([item]), 0)                          # той самий кеф вдруге не дописується
        fs = glob.glob(self.path("data", "*_fs_*.csv"))
        self.assertEqual(len(fs), 1)
        r, = list(csv.DictReader(open(fs[0], encoding="utf-8")))
        self.assertEqual((r["winner_name"], r["loser_name"], r["score"]), (FAV_B, FAV_A, "6-1 6-2"))

    def test_same_match_twice_in_one_call_writes_one_row(self):
        item = {"matchId": "dup1", "startTime": "2026-11-12T10:00:00", "tournament": "W15 Foo", "player1": "A A", "player2": "B B",
                "totalGamesOdds": [{"bookmaker": "x", "line": 16.5, "openingUnder": 1.8, "lastUnder": 1.7}]}
        self.assertEqual(_sol_save_odds([item, dict(item)]), 1)
        rows = list(csv.DictReader(open(self.path("odds_history.csv"), encoding="utf-8")))
        self.assertEqual(len(rows), 1)

    def test_odds_append_after_truncated_tail_starts_new_line(self):
        item = {"matchId": "m1", "startTime": "2026-11-12T10:00:00", "tournament": "W15 Foo", "player1": "A A", "player2": "B B",
                "totalGamesOdds": [{"bookmaker": "x", "line": 16.5}]}
        self.assertEqual(_sol_save_odds([item]), 1)
        with open(self.path("odds_history.csv"), "ab") as f:
            f.write(b"2026-11-12T10:00,half,W15")                          # обрив посеред рядка, без перевода строки

        item2 = dict(item, matchId="m2")
        self.assertEqual(_sol_save_odds([item2]), 1)
        lines = open(self.path("odds_history.csv"), encoding="utf-8").read().splitlines()
        self.assertEqual(lines[2], "2026-11-12T10:00,half,W15")
        self.assertIn("m2", lines[3])

    def test_players_without_matches_are_not_marked_fresh(self):
        open(self.path(".apify_token"), "w").write("tok")
        item = {"status": "finished", "format": "SINGLES", "sets": [[6, 1], [6, 2]], "winner": 1, "player1": "Heddar H.",
                "player2": "Nobody Else N.", "gender": "WOMEN", "tournament": "W15 Foo", "startTime": "2026-11-12T10:00:00",
                "matchId": "sol3"}

        def h(url, data, headers):
            if "/runs" in url and data is not None:
                return {"data": {"id": "r1", "status": "SUCCEEDED", "defaultDatasetId": "d1", "usageTotalUsd": 0.03}}
            if "datasets/d1/items" in url:
                return [item]
            raise AssertionError(url)
        with FakeNet(h):
            code, _out, err = run_cli("fill", "Heddar H.", "Zzyzx Q.", "--yes", "--no-build")
        self.assertEqual(code, 0, err)
        self.assertEqual(list(json.load(open(self.path("data", ".sol_players.json"), encoding="utf-8"))), ["Heddar H."])

    def test_failed_run_does_not_mark_players_fresh(self):
        """T-013: невдалий запуск не записує гравчинь у «свіжі» (інакше _fill_pick пропустив би їх на 21 день)."""
        open(self.path(".apify_token"), "w").write("tok")

        def h(url, data, headers):
            if "/runs" in url and data is not None:
                return {"data": {"id": "r1", "status": "FAILED", "defaultDatasetId": "d1", "usageTotalUsd": 0.01}}
            if "datasets/d1/items" in url:
                return []
            raise AssertionError(url)
        with FakeNet(h):
            code, out, err = run_cli("fill", "Heddar H.", "--yes", "--no-build")
        self.assertEqual(code, 0, err)
        self.assertFalse(os.path.exists(self.path("data", ".sol_players.json")))

    def run_with_broken(self, status, target, error):
        """fill --yes на заглушці, де крок після оплати падає. -> (код, помилки)."""
        open(self.path(".apify_token"), "w").write("tok")
        item = {"status": "finished", "format": "SINGLES", "sets": [[6, 1], [6, 2]], "winner": 1, "player1": "Heddar H.",
                "player2": "Blinkova A.", "gender": "WOMEN", "tournament": "W15 Foo", "startTime": "2026-11-12T10:00:00",
                "matchId": "sol2"}

        def h(url, data, headers):
            if "/runs" in url and data is not None:
                return {"data": {"id": "r1", "status": status, "defaultDatasetId": "d1", "usageTotalUsd": 0.03}}
            if "datasets/d1/items" in url:
                return [item]
            raise AssertionError(url)
        with FakeNet(h), mock.patch.object(apify, target, mock.Mock(side_effect=error)):
            code, _out, err = run_cli("fill", "Heddar H.", "--yes", "--no-build")
        return code, err

    def test_failure_after_paid_run_keeps_players_fresh_and_tells_how_to_import(self):
        for target, error in (("_sol_save_odds", PermissionError("excel")),
                              ("import_flashscore_cmd", SystemExit("model.json пошкоджено")),
                              ("import_flashscore_cmd", OSError("disk"))):
            self.setUp()
            code, err = self.run_with_broken("SUCCEEDED", target, error)
            self.assertNotEqual(code, 0, target)
            self.assertIn("Heddar H.", json.load(open(self.path("data", ".sol_players.json"), encoding="utf-8")))
            saved, = glob.glob(self.path("data", "sol_fs_*.json"))
            self.assertIn(f"import-flashscore data/{os.path.basename(saved)}", err)
            self.assertEqual(len(glob.glob(self.path("data", "sol_raw_*.json"))), 1)
        code, _out, err = run_cli("import-flashscore", saved)               # збережений файл імпортується без оплати
        self.assertEqual(code, 0, err)
        self.assertEqual(len(glob.glob(self.path("data", "*_fs_*.csv"))), 1)

    def test_failure_after_failed_run_does_not_mark_players(self):
        self.assertNotEqual(self.run_with_broken("FAILED", "import_flashscore_cmd", OSError("disk"))[0], 0)
        self.assertFalse(os.path.exists(self.path("data", ".sol_players.json")))

    def test_fill_pick_orders_by_gap_and_skips_recent(self):
        items = [{"tour": "ITF Women", "tournament": "W15 X", "status": "scheduled", "homePlayer": "Blinkova A.", "awayPlayer": "Heddar H.", "startTime": "2026-11-14T09:00:00"},
                 {"tour": "ITF Men", "tournament": "M15 X", "status": "scheduled", "homePlayer": "Blinkova A.", "awayPlayer": "Heddar H."},
                 {"tour": "ITF Women", "tournament": "W15 X", "status": "finished", "homePlayer": "Blinkova A.", "awayPlayer": "Heddar H."}]
        names, est = _fill_pick(items, 1.0, 21, 0.55)
        self.assertEqual(sorted(names), ["Blinkova A.", "Heddar H."])
        self.assertAlmostEqual(est, 2 * apify.SOL_PER_PLAYER * apify.SOL_PRICE)
        names2, _ = _fill_pick(items, 0.16, 21, 0.55)                                   # бюджет на одну гравчиню
        self.assertEqual(len(names2), 1)
        json.dump({"Blinkova A.": __import__("datetime").date.today().isoformat()}, open(self.path("data", ".sol_players.json"), "w"))
        names3, _ = _fill_pick(items, 1.0, 21, 0.55)
        self.assertEqual(names3, ["Heddar H."])                                            # недавно підтягнуту не беремо вдруге


def side(name, n=30, age=5, var=0.02):
    return {"name": name, "n": n, "age": age if n else None, "var": var}


def ev_of(share, fav, dog):
    return {"share": share, "F": fav, "D": dog}


class FillTier2(unittest.TestCase):
    """T-025: друга черга fill — застарілі або тонкі дані в парі, що після оновлення може стати кандидатом."""
    def test_stale_dog_in_plausible_pair_is_picked_alone(self):
        got = _fill_tier2(ev_of(0.60, side("F"), side("D", age=150, var=0.30)), 30)
        self.assertIsNotNone(got)
        self.assertGreaterEqual(got[0], apify.CORE_MIN_SHARE)
        self.assertEqual(got[1], ["D"])                                    # свіжу фаворитку не тягнемо

    def test_thin_or_unknown_player_counts_as_needing_data(self):
        self.assertEqual(_fill_tier2(ev_of(0.62, side("F", n=4), side("D")), 30)[1], ["F"])
        self.assertEqual(_fill_tier2(ev_of(0.62, side("F"), side("D", n=0, var=0.36)), 30)[1], ["D"])

    def test_fresh_pair_is_not_picked(self):
        self.assertIsNone(_fill_tier2(ev_of(0.62, side("F", age=30), side("D", age=3)), 30))   # рівно на межі ще свіжа

    def test_pair_that_cannot_reach_candidate_share_is_not_picked(self):
        self.assertIsNone(_fill_tier2(ev_of(0.52, side("F", age=200, var=0.0), side("D", age=200, var=0.0)), 30))

    def test_disabled(self):
        for off in (0, None, -1):
            self.assertIsNone(_fill_tier2(ev_of(0.60, side("F", age=400), side("D", age=400, var=0.3)), off))


class FillPickTiers(ApifyBase):
    """_fill_pick на керованих оцінках: перша черга (розрив) іде першою, друга — на залишок бюджету, лише потрібні гравчині."""
    EVS = {("Gap A.", "Gap B."): ev_of(0.80, side("Gap A."), side("Gap B.")),
           ("Old A.", "Old B."): ev_of(0.60, side("Old A."), side("Old B.", age=200, var=0.30)),
           ("Close A.", "Close B."): ev_of(0.62, side("Close A.", age=90, var=0.20), side("Close B.", n=0, var=0.36)),
           ("Fresh A.", "Fresh B."): ev_of(0.60, side("Fresh A."), side("Fresh B."))}

    def pick(self, budget, **kw):
        items = [{"tour": "ITF Women", "tournament": "W15 X", "status": "scheduled", "homePlayer": h, "awayPlayer": a,
                  "startTime": "2026-11-14T09:00:00"} for h, a in self.EVS]
        with mock.patch.object(apify, "core_ctx", lambda: {}), mock.patch.object(apify, "_core_index", lambda c: None),                 mock.patch.object(apify, "core_resolve_fs", lambda nm, c, slug=None: (nm, "ok")),                 mock.patch.object(apify, "core_match", lambda c, n1, n2, *a, **k: self.EVS[(n1, n2)]):
            return _fill_pick(items, budget, 21, 0.75, **kw)

    def test_gap_pairs_first_then_stale_by_optimistic_share(self):
        names, est = self.pick(100.0)
        self.assertEqual(names, ["Gap A.", "Gap B.", "Close A.", "Close B.", "Old B."])
        self.assertAlmostEqual(est, 5 * apify.SOL_PER_PLAYER * apify.SOL_PRICE)

    def test_budget_is_spent_on_gap_pairs_before_stale_players(self):
        names, _ = self.pick(3 * apify.SOL_PER_PLAYER * apify.SOL_PRICE + 1e-9)
        self.assertEqual(names, ["Gap A.", "Gap B.", "Close A."])

    def test_second_tier_can_be_disabled(self):
        self.assertEqual(self.pick(100.0, stale_days=0)[0], ["Gap A.", "Gap B."])

    def test_recently_filled_players_are_skipped_in_second_tier(self):
        json.dump({"Old B.": datetime.date.today().isoformat()}, open(self.path("data", ".sol_players.json"), "w"))
        self.assertNotIn("Old B.", self.pick(100.0)[0])


if __name__ == "__main__":
    unittest.main()

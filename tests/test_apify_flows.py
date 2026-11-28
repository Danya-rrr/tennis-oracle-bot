"""integrations/apify.py наскрізно на заглушці мережі: backfill (кошторис, --file, повний запуск), fill / sol_fill, імпорт без дублів."""
import csv, glob, json, os, unittest

from helpers import FAV_A, FAV_B, ModelCase, run_cli
from netfake import FakeNet
from itfbot.integrations import apify
from itfbot.integrations.apify import _cp_import, _fill_pick, _sol_save_odds


def cp_item(w, l, score="6-1 6-2", d="2026-11-10", mid="m1", **kw):
    base = {"tour": "itf-women", "tourney_id": "t1", "tourney_name": "W15 Foo", "tourney_date": d, "winner_name": w, "loser_name": l,
            "score": score, "round": "R32", "match_id": mid, "best_of": 3, "surface": "Hard"}
    base.update(kw)
    return base


class ApifyBase(ModelCase):
    def setUp(self):
        for f in glob.glob(self.path("data", "*_cp_*.csv")) + glob.glob(self.path("data", "*_fs_*")) + glob.glob(self.path("data", "sol_raw_*")) + \
                [self.path("data", ".cp_seen"), self.path("data", ".fs_seen"), self.path("data", ".sol_players.json"), self.path("odds_history.csv"),
                 self.path(".apify_token"), self.path("schedule.json")]:
            if os.path.exists(f):
                os.remove(f)

    def cp_files(self):
        rows = []
        for f in sorted(glob.glob(self.path("data", "wta_matches_cp_*.csv"))):
            rows += list(csv.DictReader(open(f, encoding="utf-8")))
        return rows


class CpImport(ApifyBase):
    def test_new_matches_written_with_known_names_and_stats(self):
        n = _cp_import([cp_item(FAV_B, FAV_A, mid="a"), cp_item("Hind Heddar", "Brand New", mid="b", d="2026-11-11")])
        self.assertEqual(n, 2)
        rows = self.cp_files()
        self.assertEqual(sorted((r["winner_name"], r["loser_name"]) for r in rows), sorted([(FAV_B, FAV_A), (FAV_B, "Brand New")]))
        r = [x for x in rows if x["match_id"] == "a"][0]
        self.assertEqual((r["tourney_date"], r["score"], r["round"], r["best_of"]), ("20261110", "6-1 6-2", "R32", "3"))

    def test_accent_and_shortened_names_mapped_to_database_names(self):
        n = _cp_import([cp_item("Heddar H.", "Blinkova A.", mid="c")])
        self.assertEqual(n, 1)
        r, = self.cp_files()
        self.assertEqual((r["winner_name"], r["loser_name"]), (FAV_B, FAV_A))

    def test_idempotent_by_match_id(self):
        _cp_import([cp_item(FAV_B, FAV_A, mid="a")])
        self.assertEqual(_cp_import([cp_item(FAV_B, FAV_A, mid="a")]), 0)
        self.assertEqual(len(self.cp_files()), 1)

    def test_duplicates_in_response_and_men_and_bad_rows_skipped(self):
        items = [cp_item(FAV_B, FAV_A, mid=""), cp_item(FAV_B, FAV_A, mid=""),                 # дубль у відповіді
                 cp_item("Man One", "Man Two", tour="atp", mid="m"), cp_item(FAV_B, FAV_A, d="bad", mid="d"),
                 cp_item("", FAV_A, mid="e"), cp_item(FAV_B, FAV_A, score="", mid="f")]
        self.assertEqual(_cp_import(items), 1)

    def test_match_already_in_database_within_10_days_skipped(self):
        extra = self.path("data", "wta_known.csv")
        with open(extra, "w", newline="", encoding="utf-8") as f:
            f.write("tourney_date,winner_name,loser_name,score,tourney_level,tourney_name,surface,best_of,round\n"
                    "20261105,Known Winner,Known Loser,6-1 6-1,W15,W15 Foo,Hard,3,R32\n")
        try:
            self.assertEqual(_cp_import([cp_item("Known Winner", "Known Loser", d="2026-11-10", mid="dup1")]), 0)       # 5 днів різниці
            self.assertEqual(_cp_import([cp_item("Known Winner", "Known Loser", d="2026-11-30", mid="dup2")]), 1)       # 25 днів: інший турнір
        finally:
            os.remove(extra)

    def test_qualification_counted(self):
        n = _cp_import([cp_item("New One", "New Two", round="Q1", mid="q")])
        self.assertEqual(n, 1)
        self.assertEqual(self.cp_files()[0]["round"], "Q1")


class Backfill(ApifyBase):
    def test_estimate_only_without_yes_makes_no_requests(self):
        with FakeNet(lambda *a: self.fail("мережа не потрібна")) as net:
            code, out, err = run_cli("backfill", "--from", "2026-11-01", "--to", "2026-11-13")
        self.assertEqual(code, 0, err)
        self.assertIn("Нічого не запущено", out)
        self.assertEqual(net.calls, [])
        self.assertIn("Очікувано", out)

    def test_bad_date_rejected(self):
        self.assertNotEqual(run_cli("backfill", "--from", "13.11.2026")[0], 0)

    def test_import_from_file(self):
        p = self.path("cp.json")
        json.dump([cp_item(FAV_B, FAV_A, mid="file1")], open(p, "w"))
        code, out, err = run_cli("backfill", "--file", p, "--no-build")
        self.assertEqual(code, 0, err)
        self.assertIn("Записано", out)
        self.assertEqual(len(self.cp_files()), 1)

    def test_full_run_with_cost_cap_and_import(self):
        open(self.path(".apify_token"), "w").write("tok")

        def h(url, data, headers):
            if "/runs" in url and data is not None:
                return {"data": {"id": "r1", "status": "SUCCEEDED", "defaultDatasetId": "d1", "usageTotalUsd": 0.04}}
            if "datasets/d1/items" in url:
                return [cp_item(FAV_B, FAV_A, mid="live1", d="2026-11-12")]
            raise AssertionError(url)
        with FakeNet(h) as net:
            code, out, err = run_cli("backfill", "--from", "2026-11-10", "--to", "2026-11-13", "--yes", "--no-build")
        self.assertEqual(code, 0, err)
        start = net.calls[0]
        self.assertIn("maxTotalChargeUsd=", start[0])
        self.assertEqual(json.loads(start[1])["tours"], apify.CP_TOURS)
        self.assertIn("Готово: SUCCEEDED, матчів 1", out)
        self.assertEqual(len(self.cp_files()), 1)

    def test_zero_rows_explained_without_crash(self):
        open(self.path(".apify_token"), "w").write("tok")

        def h(url, data, headers):
            if "/runs" in url and data is not None:
                return {"data": {"id": "r1", "status": "SUCCEEDED", "defaultDatasetId": "d1", "defaultKeyValueStoreId": "kv", "usageTotalUsd": 0.0}}
            if "datasets" in url:
                return []
            if "key-value-stores" in url:
                return {"warnings": ["upstream did not answer"]}
            raise AssertionError(url)
        with FakeNet(h):
            code, out, err = run_cli("backfill", "--from", "2026-11-10", "--to", "2026-11-13", "--yes", "--no-build")
        self.assertEqual(code, 0, err)
        self.assertIn("нічого не списано", out)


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


if __name__ == "__main__":
    unittest.main()

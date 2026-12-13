"""integrations/flashscore.py (імена, імпорт результатів) і парсери введення команд (core_cmds)."""
import argparse, contextlib, csv, glob, io, json, os, unittest
from unittest import mock

from helpers import FAV_B, ModelCase, TmpCase, run_cli
from itfbot.core_cmds import _odds_for, _parse_kv, _quoted
from itfbot.data import load_matches
from itfbot.integrations import flashscore
from itfbot.integrations.flashscore import _fs_index, _fs_parse_name, _fs_resolve
from itfbot.ratings import Elo
from itfbot.util import _tokset


class ParseKv(unittest.TestCase):
    def test_formats(self):
        self.assertEqual(_parse_kv("15.5=2.11 14.5=1.90"), [("15.5", 2.11), ("14.5", 1.9)])
        self.assertEqual(_parse_kv("15.5=2,11;16.5@1.8"), [("15.5", 2.11), ("16.5", 1.8)])
        self.assertEqual(_parse_kv("u15.5=2.0 <16.5=1.9 -8.5=2.1"), [("15.5", 2.0), ("16.5", 1.9), ("8.5", 2.1)])
        self.assertEqual(_parse_kv(""), [])
        self.assertEqual(_parse_kv(None), [])

    def test_errors_exit(self):
        for bad in ("15.5", "15.5=abc", "15.5="):
            with self.assertRaises(SystemExit, msg=bad):
                _parse_kv(bad)

    def test_quoted_builds_typed_tuples(self):
        q = _quoted("15.5=2.0", "8.5=1.9", "6:0=3.5")
        self.assertEqual(q, [("U", 15.5, 2.0), ("H", 8.5, 1.9), ("S", "6-0", 3.5)])
        self.assertEqual(_quoted("", "", ""), [])
        with self.assertRaises(SystemExit):
            _quoted("abc=2.0", "", "")


class OddsFor(unittest.TestCase):
    def test_match_order_and_swap(self):
        rows = [{"p1": "Blinkova", "p2": "Heddar"}, {"p1": "", "p2": "x"}]
        t1, t2 = _tokset("Anna Blinkova"), _tokset("Hind Heddar")
        self.assertEqual(_odds_for(rows, t1, t2), (rows[0], False))
        self.assertEqual(_odds_for(rows, t2, t1), (rows[0], True))
        self.assertEqual(_odds_for(rows, _tokset("Zzz Qqq"), t2), (None, False))


class FsNames(unittest.TestCase):
    def test_parse_name(self):
        self.assertEqual(_fs_parse_name("Martinez Puche B."), ("martinez puche", ["b"]))
        self.assertEqual(_fs_parse_name("Glaser E. S."), ("glaser", ["e", "s"]))
        self.assertEqual(_fs_parse_name("Anna Blinkova"), ("anna blinkova", []))
        self.assertEqual(_fs_parse_name("Smith, J."), ("smith", ["j"]))

    def elo(self, names):
        e = Elo()
        for n, c in names.items():
            e.n[n] = c
        return e

    def test_resolve_unique(self):
        idx = _fs_index(self.elo({"Julia Bosio": 20, "Victoria Bosio": 30, "Anna Blinkova": 10}))
        self.assertEqual(_fs_resolve("Bosio V.", idx), ("Victoria Bosio", True))
        self.assertEqual(_fs_resolve("Blinkova A.", idx), ("Anna Blinkova", True))

    def test_not_found_stays_abbreviated(self):
        idx = _fs_index(self.elo({"Anna Blinkova": 10}))
        self.assertEqual(_fs_resolve("Nobody X.", idx), ("Nobody X.", False))
        self.assertEqual(_fs_resolve("Anna Blinkova", idx), ("Anna Blinkova", False))      # вже повне ім'я: нічого не робимо

    def test_namesakes_prefer_much_more_experienced_only_if_clear(self):
        flashscore._FS_LAST.clear()
        idx = _fs_index(self.elo({"Maria Ivanova": 50, "Marta Ivanova": 8}))
        # 'Ivanova M.': обидві підходять; 50 >= 2*8 і >=5 -> однозначно та, що з більшим досвідом
        self.assertEqual(_fs_resolve("Ivanova M.", idx), ("Maria Ivanova", True))
        idx2 = _fs_index(self.elo({"Maria Ivanova": 12, "Marta Ivanova": 8}))
        self.assertEqual(_fs_resolve("Ivanova M.", idx2), ("Ivanova M.", False))           # неоднозначно: не вгадуємо

    def test_namesakes_recent_activity_breaks_tie(self):
        flashscore._FS_LAST.clear()
        flashscore._FS_LAST.update({"day": 10000, "last": {"Maria Ivanova": 9990, "Marta Ivanova": 100}})
        try:
            idx = _fs_index(self.elo({"Maria Ivanova": 12, "Marta Ivanova": 11}))
            self.assertEqual(_fs_resolve("Ivanova M.", idx), ("Maria Ivanova", True))
        finally:
            flashscore._FS_LAST.clear()

    def test_namesakes_slug_decides(self):
        """T-023: при імпорті slug вибирає тезку; не підходить жодній — ім'я лишається скороченим."""
        flashscore._FS_LAST.clear()
        idx = _fs_index(self.elo({"Astra Sharma": 50, "Ankita Sharma": 8, "Ji Lee": 20, "Jin A Lee": 20}))
        self.assertEqual(_fs_resolve("Sharma A.", idx), ("Astra Sharma", True))
        self.assertEqual(_fs_resolve("Sharma A.", idx, "sharma-ankita"), ("Ankita Sharma", True))
        self.assertEqual(_fs_resolve("Sharma A.", idx, "sharma-anandita"), ("Sharma A.", False))
        self.assertEqual(_fs_resolve("Lee J.", idx, "lee-ji-eun"), ("Lee J.", False))         # слабкий збіг: не вгадуємо
        idx = _fs_index(self.elo({"Ji Lee": 50, "Jin Lee": 3, "Jane Lee": 3}))
        self.assertEqual(_fs_resolve("Lee J.", idx, "lee-ji-jin"), ("Lee J.", False))         # кілька слабких — теж не вгадуємо
        idx = _fs_index(self.elo({"Julia Konishi Camargo Silva": 25, "Joana Silva": 25, "Aoife O'Connell": 9,
                                  "Anna Connell": 9}))
        self.assertEqual(_fs_resolve("Silva J.", idx, "joana-silva"), ("Joana Silva", True))
        self.assertEqual(_fs_resolve("O'Connell A.", idx, "oconnell-aoife"), ("Aoife O'Connell", True))   # апостроф

    def test_compound_surnames_and_diacritics(self):
        idx = _fs_index(self.elo({"Julia Konishi Camargo Silva": 25}))
        self.assertEqual(_fs_resolve("Konishi Silva J.", idx), ("Julia Konishi Camargo Silva", True))

    def test_tour_filter(self):
        e = self.elo({"Anna Smith": 5, "Adam Smith": 5})
        pt = {"Anna Smith": "W", "Adam Smith": "M"}
        self.assertEqual(_fs_resolve("Smith A.", _fs_index(e, pt, "W")), ("Anna Smith", True))
        self.assertEqual(_fs_resolve("Smith A.", _fs_index(e, pt, "M")), ("Adam Smith", True))


def item(**kw):
    base = {"isDoubles": False, "status": "finished", "winner": "home", "matchId": "m1", "score": "6-1 6-2", "homePlayer": FAV_B,
            "awayPlayer": "Zed Zorro", "tour": "ITF Women", "tournament": "W15 Foo", "date": "2026-11-12", "surface": "Clay"}
    base.update(kw)
    return base


class ImportFlashscore(ModelCase):
    def test_repeated_meeting_is_saved_but_not_its_copy(self) -> None:
        first = item()
        second = item(matchId="cito:m2", date="2026-11-19", winner="away", score="1-6 2-6")
        third = item(matchId="m3", date="2026-11-24", winner="away", score="2-6 4-6")
        for batch in ([first], [second, third, dict(third, matchId="copy")], [first, second, third]):
            self.assertEqual(self.run_import(batch)[0], 0)
        rows = self.fs_rows()
        self.assertCountEqual([r["match_id"] for r in rows], ["m1", "cito:m2", "m3"])
        self.assertTrue(all(r["date_precision"] == "day" for r in rows))

    def setUp(self):
        for f in glob.glob(self.path("data", "*_fs_*.csv")) + [self.path("data", ".fs_seen")]:
            if os.path.exists(f):
                os.remove(f)

    def run_import(self, items, name="fs.json"):
        p = self.path(name)
        json.dump(items, open(p, "w", encoding="utf-8"))
        return run_cli("import-flashscore", p)

    def fs_rows(self):
        out = []
        for f in sorted(glob.glob(self.path("data", "*_fs_*.csv"))):
            out += list(csv.DictReader(open(f, encoding="utf-8")))
        return out

    def test_adds_result_with_orientation_and_level(self):
        code, out, _ = self.run_import([item()])
        self.assertEqual(code, 0, out)
        r, = self.fs_rows()
        self.assertEqual((r["winner_name"], r["loser_name"], r["score"], r["tourney_date"], r["surface"], r["tourney_level"]),
                         (FAV_B, "Zed Zorro", "6-1 6-2", "20261112", "Clay", "15"))     # T-026: рівень із назви «W15 …», а не «S»
        self.assertIn("додано 1", out)

    def test_reversed_full_name_goes_to_main_identity(self):
        """Apify 'Heddar Hind' (порядок слів навпаки) пишеться на ім'я з історією в базі, а не новою гравчинею."""
        self.run_import([item(homePlayer="Heddar Hind")])
        r, = self.fs_rows()
        self.assertEqual(r["winner_name"], FAV_B)

    def test_reversed_name_never_makes_opponents_one_player(self):
        self.run_import([item(homePlayer="Heddar Hind", awayPlayer=FAV_B)])
        r, = self.fs_rows()
        self.assertEqual((r["winner_name"], r["loser_name"]), ("Heddar Hind", FAV_B))

    def test_away_winner_flips_score(self):
        self.run_import([item(winner="away", score="1-6 2-6")])
        r, = self.fs_rows()
        self.assertEqual((r["winner_name"], r["loser_name"], r["score"]), ("Zed Zorro", FAV_B, "6-1 6-2"))

    def test_idempotent_by_match_id(self):
        self.run_import([item()])
        code, out, _ = self.run_import([item()], "fs2.json")
        self.assertEqual(len(self.fs_rows()), 1)
        self.assertIn("вже імпортовані 1", out)

    def test_filters(self):
        items = [item(matchId="a", isDoubles=True), item(matchId="b", status="scheduled"), item(matchId="c", winner=""),
                 item(matchId="d", statusDetail="cancelled"), item(matchId="e", score=""), item(matchId="f", date="soon"),
                 item(matchId="g", statusDetail="walkover", score="")]
        code, out, _ = self.run_import(items)
        self.assertEqual(code, 0, out)
        for key in ("парні 1", "не завершені 1", "без переможця 1", "скасовані 1", "без рахунку 1", "без дати 1"):
            self.assertIn(key, out)
        rows = self.fs_rows()
        self.assertEqual([r["score"] for r in rows], ["W/O"])          # walkover потрапляє лише як W/O (в профіль)

    def test_impossible_date_skips_record_not_import(self):
        code, out, err = self.run_import([item(matchId="bad", date="2026-02-30"), item(matchId="ok1")])
        self.assertEqual(code, 0, err)
        self.assertIn("2026-02-30", out)
        self.assertIn("некоректна дата 1", out)
        r, = self.fs_rows()
        self.assertEqual(r["tourney_date"], "20261112")

    def test_retirement_marked_and_excluded_from_totals(self):
        self.run_import([item(statusDetail="retired", score="6-1 2-1")])
        r, = self.fs_rows()
        self.assertEqual(r["score"], "6-1 2-1 RET")
        ms = [m for m in load_matches() if m["fs"]]
        self.assertTrue(ms[0]["ret"])
        self.assertIsNone(ms[0]["total"])

    def test_duplicate_of_sackmann_row_skipped(self):
        # пара вже є в базі в межах 10 днів: не рахуємо двічі
        extra = self.path("data", "wta_dup.csv")
        with open(extra, "w", newline="", encoding="utf-8") as f:
            f.write("tourney_date,winner_name,loser_name,score,tourney_level,tourney_name,surface,best_of,round\n"
                    f"20261110,{FAV_B},Zed Zorro,6-1 6-2,W15,W15 Foo,Clay,3,R32\n")
        try:
            code, out, _ = self.run_import([item()])
            self.assertIn("вже є в базі Sackmann 1", out)
            self.assertEqual(self.fs_rows(), [])
        finally:
            os.remove(extra)

    def test_repeat_rule_compares_score_only_for_manual(self):
        """is_repeat: by_score (research-add) — дубль лише той самий матч (переможниця й рахунок) або той самий день і
        раунд не інший (Q2 і R32 того самого тижня — щасливий лузер);
        нерозібраний рахунок — за датою, як раніше; без by_score (Cito, Apify) — будь-який запис пари в межах 10 днів."""
        sig = flashscore.score_sig
        self.assertEqual(sig("7-6(3) 6-4"), sig("7-6(5) 6-4"))                # тай-брейк не важливий
        self.assertEqual(sig("6-3 4-6 [10-7]"), sig("6-3 4-6 1-0"))          # матч-тай-брейк = (1, 0)
        self.assertEqual((sig("6-2 1-0 RET"), sig("W/O"), sig("UNK")), ("RET", "W/O", None))
        seen = [(100, "A", sig("6-1 6-2"), "R32")]
        rep = flashscore.is_repeat
        self.assertTrue(rep(seen, 107, "A", sig("6-1 6-2")))                  # той самий матч
        self.assertFalse(rep(seen, 107, "A", sig("6-0 6-1")))                 # реванш: інший рахунок
        self.assertFalse(rep(seen, 107, "B", sig("6-1 6-2")))                 # реванш: інша переможниця
        self.assertTrue(rep(seen, 100, "B", sig("6-0 6-1"), rnd="R32"))       # той самий день — той самий турнір
        self.assertTrue(rep(seen, 100, "B", sig("6-0 6-1")))                  # раунд невідомий
        self.assertFalse(rep(seen, 100, "A", sig("6-0 6-1"), rnd="Q2"))       # щасливий лузер: Q2 і R32 тижня
        self.assertTrue(rep([(100, "A", sig("6-1 6-2"), "Q")], 100, "A", sig("6-0 6-1"), rnd="Q2"))
        self.assertFalse(rep([(100, "A", sig("6-1 6-2"), "Q")], 100, "A", sig("6-0 6-1"), rnd="QF"))   # QF — не квал.
        self.assertFalse(rep(seen, 111, "A", sig("6-1 6-2")))                 # поза вікном
        self.assertTrue(rep([(100, "A", None, "")], 107, "B", sig("6-0 6-1")))  # нерозібраний рахунок — як раніше
        self.assertTrue(rep(seen, 107, "A", None))
        self.assertTrue(rep(seen, 107, "B", sig("6-0 6-1"), by_score=False))

    def test_import_passes_winner_slug(self):
        """T-023: slug береться з того боку, що виграв (away -> awayPlayerSlug)."""
        it = item(homePlayer="Zorro Z.", awayPlayer="Sharma A.", winner="away", score="1-6 2-6",
                  homePlayerSlug="zorro-zed", awayPlayerSlug="sharma-ankita")
        with mock.patch.object(flashscore, "_fs_resolve", wraps=flashscore._fs_resolve) as res,                 contextlib.redirect_stdout(io.StringIO()):
            flashscore.import_flashscore_cmd(argparse.Namespace(file=None, items=[it]))
        self.assertEqual([c.args[2] for c in res.call_args_list], ["sharma-ankita", "zorro-zed"])

    def test_wta_levels_only_when_asked(self):
        # I/P/PM/G з поля level — лише з a.wta_levels (tools/import_wta.py); Cito й Apify, як і раніше, дають 'S'
        wta = item(level="P", tournament="Foo WTA", matchId="wta1", tour="WTA", tournamentCategory="WTA Women - Singles")
        with contextlib.redirect_stdout(io.StringIO()):
            flashscore.import_flashscore_cmd(argparse.Namespace(file=None, items=[wta]))
            flashscore.import_flashscore_cmd(argparse.Namespace(file=None, items=[dict(wta, matchId="wta2", date="2026-11-30")],
                                                                wta_levels=True))
        self.assertEqual(sorted((r["match_id"], r["tourney_level"]) for r in self.fs_rows()), [("wta1", "S"), ("wta2", "P")])
        lv = {m["date"]: (m["itf"], m["lvl"]) for m in load_matches() if m["fs"]}
        # 'S' з назвою без 'W15 …' load_matches читає як WTA (рішення власника 09.12.2026), а не ITF, як до того
        self.assertEqual(lv, {20261112: (False, "WTA"), 20261130: (False, "P")})

    def test_match_tiebreak_in_fs_rows_is_one_game(self):
        self.run_import([item(score="6-4 3-6 10-7")])
        m = [x for x in load_matches() if x["fs"]][0]
        self.assertEqual(m["total"], 6 + 4 + 3 + 6 + 1)

    def test_missing_file(self):
        code, _, err = run_cli("import-flashscore", self.path("nope.json"))
        self.assertNotEqual(code, 0)


class ImportWithoutModel(TmpCase):
    def test_works_without_model_json_with_warning(self):
        p = self.path("fs.json")
        json.dump([item()], open(p, "w", encoding="utf-8"))
        code, out, err = run_cli("import-flashscore", p)
        self.assertEqual(code, 0, err)
        self.assertIn("model.json нема", out)


if __name__ == "__main__":
    unittest.main()

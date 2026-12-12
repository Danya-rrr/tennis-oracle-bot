"""data.py: розбір рахунку (сума геймів, тайбрейки, матч-тайбрейк) і читання бази Sackmann."""
import contextlib, csv, io, json, os, random, unittest
from unittest import mock

from helpers import TmpCase, run_cli
from itfbot import data
from itfbot.data import (_is_mtb, _num, base_problems, load_matches, load_training, merge_copies, merge_map,
                         parse_games, parse_score, parse_sets, result_index, unfinished)


class ParseScore(unittest.TestCase):
    def test_plain_two_sets(self):
        self.assertEqual(parse_score("6-1 6-2"), (15, 2))

    def test_three_sets(self):
        self.assertEqual(parse_score("6-4 3-6 7-5"), (31, 3))

    def test_tiebreak_set_counts_as_13_games(self):
        # 7-6(5) = 13 геймів; очки тайбрейка в дужках не додаються
        self.assertEqual(parse_score("7-6(5) 6-4"), (23, 2))
        self.assertEqual(parse_score("7-6(10) 6-7(3) 6-3"), (13 + 13 + 9, 3))

    def test_bracketed_match_tiebreak_is_one_game_always(self):
        self.assertEqual(parse_score("6-4 3-6 [10-8]"), (10 + 9 + 1, 3))
        self.assertEqual(parse_score("6-4 3-6 [10-8]", mtb=True), (20, 3))

    def test_unbracketed_match_tiebreak_only_when_mtb_flag(self):
        # 10-7 третім «сетом»: у ITF з 2019 це матч-тайбрейк = 1 гейм; без прапора це сет на 17 геймів
        self.assertEqual(parse_score("6-4 3-6 10-7", mtb=True), (10 + 9 + 1, 3))
        self.assertEqual(parse_score("6-4 3-6 10-7", mtb=False), (10 + 9 + 17, 3))

    def test_old_long_third_set_not_mistaken_for_tiebreak(self):
        # 9-7 третім сетом при mtb=True: max(a,b) < 10, значить це звичайний довгий сет
        self.assertEqual(parse_score("6-4 3-6 9-7", mtb=True), (10 + 9 + 16, 3))

    def test_one_zero_third_set_is_match_tiebreak(self):
        self.assertEqual(parse_score("6-4 3-6 1-0", mtb=True), (20, 3))

    def test_mtb_only_third_token(self):
        # 10-8 на місці першого/другого сету не матч-тайбрейк
        self.assertFalse(_is_mtb("10-8", 0, True))
        self.assertFalse(_is_mtb("10-8", 1, True))
        self.assertTrue(_is_mtb("10-8", 2, True))
        self.assertFalse(_is_mtb("10-9", 2, True))        # різниця 1: не завершений тайбрейк
        self.assertTrue(_is_mtb("[10-9]", 0, False))      # дужки: завжди

    def test_unfinished_and_garbage_return_none(self):
        for s in ("", None, "6-4 RET", "6-4 3-2 RET", "W/O", "WO", "DEF", "ABN", "UNK", "Played and unfinished", "Unfinished", "abc", "6-x"):
            self.assertIsNone(parse_score(s), s)
            self.assertIsNone(parse_games(s), s)
            self.assertIsNone(parse_sets(s), s)

    def test_whitespace_tolerant(self):
        self.assertEqual(parse_score("  6-1   6-2  "), (15, 2))


class ParseGamesAndSets(unittest.TestCase):
    def test_games_winner_loser(self):
        self.assertEqual(parse_games("6-1 3-6 6-4"), (15, 11))

    def test_games_skip_match_tiebreak(self):
        self.assertEqual(parse_games("6-4 3-6 [10-8]"), (9, 10))
        self.assertEqual(parse_games("6-4 3-6 10-8", mtb=True), (9, 10))

    def test_games_tiebreak_set_is_7_6(self):
        self.assertEqual(parse_games("7-6(4) 6-3"), (13, 9))

    def test_sets_list(self):
        self.assertEqual(parse_sets("6-1 3-6 6-4"), [(6, 1), (3, 6), (6, 4)])

    def test_sets_match_tiebreak_is_1_0(self):
        self.assertEqual(parse_sets("6-4 3-6 [10-8]"), [(6, 4), (3, 6), (1, 0)])

    def test_total_consistency(self):
        for sc in ("6-1 6-2", "6-4 3-6 7-5", "7-6(5) 7-6(2)", "6-0 6-0"):
            gw, gl = parse_games(sc)
            self.assertEqual(parse_score(sc)[0], gw + gl)
            self.assertEqual(parse_score(sc)[1], len(parse_sets(sc)))


class AliasesBom(TmpCase):
    def test_bom_in_aliases_csv_is_ignored(self):
        from unittest import mock
        from itfbot import players
        p = self.path("aliases.csv")
        with open(p, "w", encoding="utf-8-sig", newline="") as f:          # Excel сохраняет с BOM
            f.write("alias,name" + chr(10) + "Blnkova A,Anna Blinkova" + chr(10))
        with mock.patch.object(players, "ALIASES_FILE", p):
            self.assertEqual(players.load_aliases(), {"blnkova a": "Anna Blinkova"})


class Num(unittest.TestCase):
    def test_values(self):
        self.assertEqual(_num("12"), 12.0)
        self.assertEqual(_num("3.5"), 3.5)
        for bad in ("", None, "x", "1,5"):
            self.assertIsNone(_num(bad))


HEAD = ["tourney_id", "tourney_name", "surface", "tourney_level", "tourney_date", "winner_name", "loser_name",
        "score", "best_of", "round", "winner_rank", "loser_rank"]


def _row(**kw):
    base = dict(tourney_id="1", tourney_name="W15 X", surface="Hard", tourney_level="W15", tourney_date="20240101",
                winner_name="A A", loser_name="B B", score="6-1 6-2", best_of="3", round="R32", winner_rank="100", loser_rank="200")
    base.update(kw)
    return base


class LoadMatches(TmpCase):
    def write(self, name, rows):
        os.makedirs(self.path("data"), exist_ok=True)
        with open(self.path("data", name), "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, HEAD)
            w.writeheader()
            w.writerows(rows)

    def test_empty_dir(self):
        self.assertEqual(load_matches(), [])

    def test_basic_fields(self):
        self.write("wta_x.csv", [_row()])
        m, = load_matches()
        self.assertEqual((m["w"], m["l"], m["tour"], m["date"], m["surface"]), ("A A", "B B", "W", 20240101, "Hard"))
        self.assertEqual((m["total"], m["gw"], m["gl"], m["bo"], m["rd"], m["wr"], m["lr"]), (15, 12, 3, 3, "R32", 100.0, 200.0))
        self.assertTrue(m["itf"])
        self.assertFalse(m["ret"])
        self.assertEqual(m["sets"], [(6, 1), (6, 2)])

    def test_tour_from_file_name(self):
        self.write("atp_x.csv", [_row()])
        self.assertEqual(load_matches()[0]["tour"], "M")

    def test_walkover_and_def_excluded_from_matches_wo_collected(self):
        self.write("wta_x.csv", [_row(score="W/O", winner_name="C C", loser_name="D D"),
                                 _row(score="DEF", winner_name="E E", loser_name="F F"), _row()])
        wo = []
        ms = load_matches(wo)
        self.assertEqual(len(ms), 1)
        self.assertEqual(wo, [(20240101, "C C", "D D", "W")])      # DEF в список не потрапляє

    def test_retirement_kept_with_flag_but_no_total(self):
        self.write("wta_x.csv", [_row(score="6-4 2-1 RET")])
        m, = load_matches()
        self.assertTrue(m["ret"])
        self.assertIsNone(m["total"])
        self.assertIsNone(m["gw"])

    def test_unfinished_score_without_ret_is_marked_ret(self):
        bad = ["6-3 2-0", "6-0 0-0", "6-2 4-4", "6-2", "7-6(4) 6-6", "3-6 7-5", "6-4 3-6 5-4"]
        self.write("wta_x.csv", [_row(score=sc, winner_name=f"A{i} A", loser_name=f"B{i} B") for i, sc in enumerate(bad)])
        for m in load_matches():
            self.assertTrue(m["ret"], m)
            self.assertIsNone(m["total"])
            self.assertIsNone(m["gw"])
            self.assertIsNone(m["sets"])

    def test_finished_scores_stay_finished(self):
        good = ["6-1 6-2", "7-6(4) 6-3", "6-4 3-6 10-8", "6-4 3-6 [10-8]", "7-5 6-7(3) 7-6(5)", "6-0 6-0", "6-4 3-6 1-0",
                "6-4 6-3 6-4", "7-6 6-1 6-3"]       # два последних: лишний сет — ошибка записи, не недоигран
        self.write("wta_x.csv", [_row(score=sc, winner_name=f"A{i} A", loser_name=f"B{i} B") for i, sc in enumerate(good)])
        ms = load_matches()
        self.assertEqual(len(ms), len(good))
        for m in ms:
            self.assertFalse(m["ret"], m)
            self.assertIsNotNone(m["total"], m)

    def test_unfinished_false_for_finished_scores(self):
        """Закріплено до правила «1-0 лише в решальному сеті»: завершені рахунки best-of-3 (у т.ч. матч-тайбрейк
        «1-0» третім сетом), best-of-5 і лишній сет лишаються завершеними."""
        win = [(6, 0), (6, 1), (6, 2), (6, 3), (6, 4), (7, 5), (7, 6), (8, 6), (9, 7)]
        rnd = random.Random(11)
        for _ in range(1000):
            a, b, c = rnd.choice(win), rnd.choice(win), rnd.choice(win + [(1, 0)])
            for sets in ([a, b], [a, b[::-1], c], [b[::-1], a, c], [a, b, c]):
                self.assertFalse(unfinished(sets), sets)
        self.assertFalse(unfinished([(6, 4), (4, 6), (6, 4), (4, 6), (6, 4)], 5))
        self.assertFalse(unfinished([(6, 4), (6, 3), (6, 2)], 5))

    def test_one_zero_outside_deciding_set_is_unfinished(self):
        """«1-0» (з боку переможниці) — запис матч-тайбрейка лише останнім можливим сетом (3-м у best-of-3, 5-м у
        best-of-5); раніше це недограний сет (58 рядків Sackmann 2021–2026, '6-2 1-0'): RET без рахунку. «0-1» —
        не тайбрейк ніде. З позначкою RET — RET; лишній сет — як раніше."""
        self.assertTrue(unfinished([(6, 2), (1, 0)]))
        self.assertTrue(unfinished([(1, 0), (6, 2)]))
        self.assertFalse(unfinished([(6, 4), (4, 6), (1, 0)]))
        self.assertTrue(unfinished([(6, 4), (6, 3), (0, 1)]))
        self.assertFalse(unfinished([(6, 4), (4, 6), (6, 4), (4, 6), (1, 0)], 5))    # bo5 з 1-0 у базі 0
        self.assertTrue(unfinished([(6, 4), (4, 6), (1, 0), (6, 4)], 5))
        cases = {"6-2 1-0": True, "6-1 1-0 RET": True, "6-4 4-6 1-0": False, "7-6 6-1 6-3": False}
        self.write("wta_x.csv", [_row(score=sc, winner_name=f"A{i} A", loser_name=f"B{i} B")
                                 for i, sc in enumerate(cases)])
        self.write("wta_old.csv", [_row(score="6-4 4-6 1-0", tourney_date="20150105", winner_name="C C")])   # без mtb
        got = {m["w"]: m for m in load_matches()}
        for i, (sc, ret) in enumerate(cases.items()):
            m = got[f"A{i} A"]
            self.assertEqual(m["ret"], ret, sc)
            self.assertEqual(m["total"] is None, ret, sc)
            self.assertEqual(m["sets"] is None, ret, sc)
        self.assertEqual((got["A2 A"]["total"], got["A2 A"]["sets"]), (21, [(6, 4), (4, 6), (1, 0)]))
        self.assertEqual((got["A3 A"]["total"], len(got["A3 A"]["sets"])), (13 + 7 + 9, 3))
        self.assertFalse(got["C C"]["ret"])

    def test_unfinished_helper(self):
        self.assertTrue(unfinished([(6, 2), (0, 0)]))
        self.assertFalse(unfinished([(6, 2), (6, 4)]))
        self.assertFalse(unfinished(None))
        self.assertTrue(unfinished([(6, 4), (6, 4)], 5))

    def test_malformed_rows_skipped(self):
        self.write("wta_x.csv", [_row(tourney_date="oops"), _row(winner_name=""), _row(loser_name="  "), _row()])
        self.assertEqual(len(load_matches()), 1)

    def test_names_stripped(self):
        self.write("wta_x.csv", [_row(winner_name="  A A ", loser_name="B B  ")])
        m, = load_matches()
        self.assertEqual((m["w"], m["l"]), ("A A", "B B"))

    def test_itf_detection(self):
        self.write("wta_x.csv", [_row(tourney_level="W25", tourney_name="x"), _row(tourney_level="P", tourney_name="WTA Brisbane"),
                                 _row(tourney_level="S", tourney_name="Futures"), _row(tourney_level="", tourney_name="W35 Foo"),
                                 _row(tourney_level="15", tourney_name="Foo")])
        self.assertEqual([m["itf"] for m in load_matches()], [True, False, True, True, True])

    def test_import_rows_with_unknown_level_and_non_itf_name_are_wta(self):
        """Рішення власника 09.12.2026: рядок імпорту з 'S' і назвою без 'W15 …' — WTA, не ITF; колясочний WIC відкидається.
        Sackmann-файли (без '_fs_') і назви 'W15 …' — як раніше."""
        names = ["W15 Foo", "Hong Kong", "Antalya 4", "Billie Jean King Cup - Group I", "BJK Cup Group II",
                 "Indian Wells Finals", "Wimbledon (United Kingdom) - Qualification", "US Open (USA) - WIC", "M15 Bar"]
        self.write("wta_matches_fs_1.csv", [_row(tourney_level="S", tourney_name=n, winner_name=f"W{i} W", loser_name=f"L{i} L")
                                            for i, n in enumerate(names)])
        self.write("wta_x.csv", [_row(tourney_level="S", tourney_name="Futures", winner_name="Q Q", loser_name="R R")])
        got = {m["w"]: (m["itf"], m["lvl"]) for m in load_matches()}
        self.assertEqual(got, {"W0 W": (True, "15"), "W1 W": (False, "WTA"), "W2 W": (False, "WTA"), "W3 W": (False, "D"),
                               "W4 W": (False, "D"), "W5 W": (False, "F"), "W6 W": (False, "G"), "W8 W": (True, "15"),
                               "Q Q": (True, "S")})

    def test_merge_copies_drops_import_copy_of_sackmann_match(self):
        """Рішення власника 09.12.2026: рядок імпорту з тим самим матчем, що в базі Sackmann (рахунок, вікно −3…+9 днів,
        імена — same_player), відкидається; інший рахунок, інша суперниця чи день поза вікном — ні."""
        self.write("wta_matches_qual_itf_2026.csv", [
            _row(tourney_date="20260112", winner_name="Mio Mushika", loser_name="Astrid Cirotte", score="6-1 6-4"),
            _row(tourney_date="20260302", winner_name="Gina Feistel", loser_name="Warona Mdlulwa", score="6-3 6-3")])
        self.write("wta_matches_fs_1.csv", [
            _row(tourney_date="20260115", winner_name="Mushika Mio", loser_name="Astrid Cirotte", score="6-1 6-4"),  # копія
            _row(tourney_date="20260305", winner_name="Gina Feistel", loser_name="Mdlulwa W.", score="6-3 6-3"),     # копія
            _row(tourney_date="20260305", winner_name="Gina Feistel", loser_name="Mdlulwa W.", score="6-3 6-4"),     # інший рахунок
            _row(tourney_date="20260305", winner_name="Gina Feistel", loser_name="Zed Other", score="6-3 6-3"),      # інша суперниця
            _row(tourney_date="20260320", winner_name="Gina Feistel", loser_name="Mdlulwa W.", score="6-3 6-3")])    # поза вікном
        ms = load_matches()
        st = merge_copies(ms)
        self.assertEqual(st["fs_copies"], 2)
        self.assertEqual(sorted((m["date"], m["l"], m["fs"]) for m in ms if m["fs"]),
                         [(20260305, "Mdlulwa W.", True), (20260305, "Zed Other", True), (20260320, "Mdlulwa W.", True)])

    def test_merge_copies_joins_reversed_names_to_bigger_history(self):
        self.write("wta_x.csv", [_row(tourney_date=f"2025{m:02d}01", winner_name="Mio Mushika", loser_name=f"Q{m} Q")
                                 for m in range(1, 4)] + [_row(winner_name="Hu Yahui"), _row(winner_name="Yahui Hu")])
        self.write("wta_matches_fs_1.csv", [_row(tourney_date="20261201", winner_name="Mushika Mio", loser_name="Z Z")])
        ms, wo = load_matches(), [(20261202, "Mushika Mio", "Y Y", "W"), (20261202, "Mushika Mio", "Y Y", "M")]
        st = merge_copies(ms, wo)
        self.assertEqual(st["renamed"], [("Mushika Mio", "Mio Mushika")])            # 'Hu Yahui'/'Yahui Hu' порівну — ні
        self.assertNotIn("Mushika Mio", {m["w"] for m in ms})
        self.assertLessEqual({"Hu Yahui", "Yahui Hu"}, {m["w"] for m in ms})
        self.assertEqual(wo, [(20261202, "Mio Mushika", "Y Y", "W"), (20261202, "Mushika Mio", "Y Y", "M")])

    def test_merge_copies_window_one_to_one_and_safety(self):
        """Вікно −3…+9 включно; рядок Sackmann забирає лише найближчу копію; рядки Sackmann не відкидаються ніколи;
        неіснуюча дата не валить build; ті, що грали одна з одною, не зливаються."""
        self.write("wta_s.csv", [_row(tourney_date="20260302", winner_name="A A", loser_name="B B", score="6-0 6-1"),
                                 _row(tourney_date="20260302", winner_name="A A", loser_name="B B", score="6-0 6-1", round="F"),
                                 _row(tourney_date="20260231", winner_name="C C", loser_name="D D", score="6-2 6-2"),
                                 _row(tourney_date="20250101", winner_name="Li Yu", loser_name="Yu Li"),
                                 _row(tourney_date="20250102", winner_name="Li Yu", loser_name="Q Q"),
                                 _row(tourney_date="20140601", winner_name="Na Li", loser_name="R R"),
                                 _row(tourney_date="20140602", winner_name="Na Li", loser_name="S S"),
                                 _row(tourney_date="20160808", winner_name="Li Na", loser_name="T T")])     # старше 5 років
        self.write("wta_matches_fs_1.csv", [
            _row(tourney_date=d, winner_name="A A", loser_name="B B", score="6-0 6-1")
            for d in ("20260226", "20260227", "20260311", "20260312")] + [
            _row(tourney_date="20260303", winner_name="C C", loser_name="D D", score="6-2 6-2")])
        ms = load_matches()
        st = merge_copies(ms)
        fs_left = sorted(m["date"] for m in ms if m["fs"])
        # 26.02 (−4) і 12.03 (+10) поза вікном; 27.02 (−3) і 11.03 (+9) — копії двох рядків Sackmann
        self.assertEqual(fs_left, [20260226, 20260303, 20260312])
        self.assertEqual(st["fs_copies"], 2)
        self.assertEqual(len([m for m in ms if not m["fs"]]), 8)
        self.assertEqual(st["renamed"], [])            # 'Li Yu'/'Yu Li' грали одна з одною; 'Li Na' — понад 5 років тому

    def test_merge_copies_drops_ret_copy_of_sackmann_match(self):
        """RET-копія (рахунок обнулено, і недограний без «RET» теж) відкидається без рахунку: та сама пара
        (same_player), вікно −3…+9, обидва рядки RET. RET імпорту проти завершеного Sackmann — ні; завершена копія —
        як раніше."""
        self.write("wta_matches_qual_itf_2026.csv", [
            _row(tourney_date="20260209", winner_name="Maria Garcia Cid", loser_name="Karla Popovic", score="6-2 3-0"),
            _row(tourney_date="20260518", winner_name="Gio Jang", loser_name="Anchisa Chanta", score="6-3 2-1 RET"),
            _row(tourney_date="20260309", winner_name="Sarah Nita", loser_name="Elena Cabezas", score="6-2 6-1"),
            _row(tourney_date="20260406", winner_name="Gina Feistel", loser_name="Warona Mdlulwa", score="6-3 6-3")])
        self.write("wta_matches_fs_1.csv", [
            _row(tourney_date="20260212", winner_name="Garcia Cid M.", loser_name="Karla Popovic",
                 score="6-2 3-0 RET"),                                                          # копія недограного
            _row(tourney_date="20260522", winner_name="Jang G.", loser_name="Anchisa Chanta", score="6-3 2-1"),  # копія
            _row(tourney_date="20260310", winner_name="Nita S.", loser_name="Elena Cabezas", score="6-2 1-1 RET"),
            _row(tourney_date="20260522", winner_name="Jang G.", loser_name="Zed Other", score="4-1 RET"),
            _row(tourney_date="20260408", winner_name="Gina Feistel", loser_name="Mdlulwa W.", score="6-3 6-3")])
        ms = load_matches()
        st = merge_copies(ms)
        self.assertEqual(st["fs_copies"], 3)
        self.assertEqual(sorted((m["date"], m["l"]) for m in ms if m["fs"]),
                         [(20260310, "Elena Cabezas"), (20260522, "Zed Other")])
        self.assertEqual(len([m for m in ms if not m["fs"]]), 4)

    def test_merge_copies_keeps_ambiguous_ret_rows(self):
        """Одна пара з RET у різні тижні: імпорт поза вікном — окремий матч; рядок імпорту у вікні двох рядків Sackmann
        і рядок Sackmann з двома RET-рядками імпорту у вікні — двозначно, нічого не відкидається."""
        self.write("wta_s.csv", [
            _row(tourney_date="20260302", winner_name="A A", loser_name="B B", score="6-1 2-0 RET"),
            _row(tourney_date="20260601", winner_name="C C", loser_name="D D", score="3-1 RET"),
            _row(tourney_date="20260608", winner_name="C C", loser_name="D D", score="6-4 1-0 RET"),
            _row(tourney_date="20260907", winner_name="E E", loser_name="F F", score="5-2 RET")])
        self.write("wta_matches_fs_1.csv", [
            _row(tourney_date="20260313", winner_name="A A", loser_name="B B", score="6-1 2-0 RET"),     # +11
            _row(tourney_date="20260609", winner_name="C C", loser_name="D D", score="6-4 1-0 RET"),     # +8 і +1
            _row(tourney_date="20260908", winner_name="E E", loser_name="F F", score="5-2 RET"),
            _row(tourney_date="20260915", winner_name="E E", loser_name="F F", score="2-0 RET")])         # +1 і +8
        ms = load_matches()
        self.assertEqual(merge_copies(ms)["fs_copies"], 0)
        self.assertEqual(len(ms), 8)

    def test_merge_copies_ret_copy_needs_whole_pair_unambiguous(self):
        """Однозначність RET-копії — за всіма рядками пари у вікні (будь-який рахунок і порядок імен): Sackmann RET і
        завершений; імпорт RET і завершений; w/l поміняні місцями — нічого не відкидається. Контроль — відкидається."""
        self.write("wta_s.csv", [
            _row(tourney_date="20260302", winner_name="A A", loser_name="B B", score="6-1 2-0 RET"),
            _row(tourney_date="20260303", winner_name="A A", loser_name="B B", score="6-1 6-2", tourney_id="2"),
            _row(tourney_date="20260601", winner_name="C C", loser_name="D D", score="4-1 RET"),
            _row(tourney_date="20260907", winner_name="E E", loser_name="F F", score="5-2 RET"),
            _row(tourney_date="20261005", winner_name="G G", loser_name="H H", score="6-3 1-1 RET"),
            _row(tourney_date="20261102", winner_name="I I", loser_name="J J", score="3-0 RET")])
        self.write("wta_matches_fs_1.csv", [
            _row(tourney_date="20260305", winner_name="A A", loser_name="B B", score="6-1 2-0 RET"),
            _row(tourney_date="20260603", winner_name="C C", loser_name="D D", score="4-1 RET"),
            _row(tourney_date="20260605", winner_name="C C", loser_name="D D", score="6-3 6-3"),
            _row(tourney_date="20260908", winner_name="F F", loser_name="E E", score="5-2 RET"),        # w/l поміняні
            _row(tourney_date="20261006", winner_name="G G", loser_name="H H", score="6-3 1-1 RET"),
            _row(tourney_date="20261008", winner_name="H H", loser_name="G G", score="6-4 6-4"),        # та сама пара
            _row(tourney_date="20261104", winner_name="I I", loser_name="J J", score="3-0 RET")])       # копія
        ms = load_matches()
        self.assertEqual(merge_copies(ms)["fs_copies"], 1)
        self.assertNotIn(("I I", True), {(m["w"], m["fs"]) for m in ms})
        self.assertEqual(len(ms), 12)

    def test_merge_copies_needs_recent_matches_on_both_sides(self):
        """Нова 'Li Na' (матч цього року) не зливається з 'Na Li', що грала понад 5 років тому (більше матчів)."""
        old = [_row(tourney_date=f"201406{d:02d}", winner_name="Na Li", loser_name=f"R{d} R") for d in range(1, 6)]
        self.write("wta_s.csv", old + [_row(tourney_date="20260105", winner_name="Li Na", loser_name="T T")])
        ms = load_matches()
        self.assertEqual(merge_copies(ms)["renamed"], [])

    def test_load_training_merges_matches_and_walkovers(self):
        """Бектести й калібрування беруть базу з тим самим злиттям, що build (load_training)."""
        rows = [_row(tourney_date=f"2025{m:02d}01", winner_name="Mio Mushika", loser_name=f"Q{m} Q") for m in (1, 2, 3)]
        rows.append(_row(tourney_date="20251201", winner_name="Y Y", loser_name="Mushika Mio", score="W/O"))
        self.write("wta_x.csv", rows)
        self.write("wta_matches_fs_1.csv", [_row(tourney_date="20251110", winner_name="Mushika Mio", loser_name="Z Z")])
        wo = []
        ms = load_training(wo_out=wo)
        self.assertNotIn("Mushika Mio", {m["w"] for m in ms})
        self.assertEqual([x[2] for x in wo], ["Mio Mushika"])
        self.assertEqual(len(load_training()), 4)

    def test_merge_copies_joins_abbreviated_record_to_single_full_namesake(self):
        """Рішення власника 09.12.2026: 'Mediorreal A. V.' -> єдина повна тезка з більшою історією; ініціали — перші
        літери інших слів повного імені. Кілька повних тезок, менша історія, гра між собою — не чіпаємо."""
        big = lambda name, k: [_row(tourney_date=f"2026{m:02d}01", winner_name=name, loser_name=f"Q{k}{m} Q")
                               for m in range(1, 6)]
        self.write("wta_s.csv", big("Valentina Mediorreal Arias", 1) + big("Marina Bassols Ribera", 2)
                   + big("Anna Smith", 3) + big("Alice Smith", 4) + big("Rosa Werner", 5) + big("Lin Kopp", 6))
        self.write("wta_matches_fs_1.csv", [
            _row(tourney_date="20261110", winner_name="Mediorreal A. V.", loser_name="Z1 Z"),
            _row(tourney_date="20261110", winner_name="Bassols M.", loser_name="Z2 Z", score="W/O"),
            _row(tourney_date="20261111", winner_name="Bassols M.", loser_name="Z3 Z"),
            _row(tourney_date="20261110", winner_name="Smith A.", loser_name="Z4 Z"),          # дві тезки
            _row(tourney_date="20261110", winner_name="Werner C.", loser_name="Z5 Z"),         # ініціал не той
            _row(tourney_date="20261110", winner_name="Kopp L.", loser_name="Lin Kopp")])      # грали між собою
        wo = []
        ms = load_matches(wo_out=wo)
        st = merge_copies(ms, wo)
        self.assertEqual(st["abbrev"], [("Bassols M.", "Marina Bassols Ribera"),
                                        ("Mediorreal A. V.", "Valentina Mediorreal Arias")])
        names = {m["w"] for m in ms}
        self.assertLessEqual({"Smith A.", "Werner C.", "Kopp L."}, names)
        self.assertFalse({"Bassols M.", "Mediorreal A. V."} & names)
        self.assertEqual([x[1] for x in wo], ["Marina Bassols Ribera"])

    def test_abbreviated_merge_guards(self):
        """Повтор ініціала — два різні слова; у скороченого більше матчів — ні; матч в один день — ні; сестри на одну
        повну тезку, що грали між собою, — жодна; ім'я без крапки чи не з імпорту — не джерело."""
        big = lambda name, k, n=5: [_row(tourney_date=f"2026{m:02d}01", winner_name=name, loser_name=f"Q{k}{m} Q")
                                    for m in range(1, n + 1)]
        self.write("wta_s.csv", big("Anna Smith", 1) + big("Rosa Werner", 2, 1) + big("Eva Lund", 3)
                   + big("Anna Maria Kovac", 4) + big("Lena Ostra", 5) + big("Nina Brook", 6)
                   + [_row(tourney_date="20260701", winner_name="Ostra L", loser_name="Q Q")])        # Sackmann, без крапки
        self.write("wta_matches_fs_1.csv", [
            _row(tourney_date="20261110", winner_name="Smith A. A.", loser_name="Z1 Z"),               # треба два слова на A
            _row(tourney_date="20261110", winner_name="Werner R.", loser_name="Z2 Z"),
            _row(tourney_date="20261111", winner_name="Werner R.", loser_name="Z3 Z"),                 # 2 > 1 матчу повної
            _row(tourney_date="20260101", winner_name="Lund E.", loser_name="Z4 Z"),                   # той самий день
            _row(tourney_date="20261110", winner_name="Kovac A.", loser_name="Kovac M."),              # сестри грали
            _row(tourney_date="20261110", winner_name="Brook N.", loser_name="Z5 Z")])
        ms = load_matches()
        st = merge_copies(ms)
        self.assertEqual(st["abbrev"], [("Brook N.", "Nina Brook")])
        names = {m["w"] for m in ms} | {m["l"] for m in ms}
        self.assertLessEqual({"Smith A. A.", "Werner R.", "Lund E.", "Kovac A.", "Kovac M.", "Ostra L"}, names)

    def test_result_index_finds_raw_and_merged_names(self):
        """core-review і pos-result шукають результат за парою імен із журналу: і за сирою ('Bassols M.', записи до
        злиття), і за злитою ('Marina Bassols Ribera'); у злитій копії w/l теж злиті (сторона фаворитки)."""
        self.write("wta_s.csv", [_row(tourney_date=f"2026{m:02d}01", winner_name="Marina Bassols Ribera",
                                      loser_name=f"Q{m} Q") for m in range(1, 6)])
        self.write("wta_matches_fs_1.csv", [_row(tourney_date="20261110", winner_name="Bassols M.", loser_name="Z Z")])
        ms = load_matches()
        res = result_index(ms, 20261101)
        raw, = res[frozenset(("Bassols M.", "Z Z"))]
        merged, = res[frozenset(("Marina Bassols Ribera", "Z Z"))]
        self.assertEqual((raw["w"], merged["w"], merged["total"]), ("Bassols M.", "Marina Bassols Ribera", raw["total"]))
        self.assertNotIn(frozenset(("Marina Bassols Ribera", "Q1 Q")), res)              # раніше since
        self.assertEqual(sum(m["w"] == "Bassols M." for m in ms), 1)                     # сира база не змінилась
        # злиття з model.json, якого свіжа карта вже не дає (з новими даними зникло): журнал усе одно знаходить матч
        old = result_index(ms, 20261101, {"Z Z": "Zoe Zed"})
        self.assertEqual(old[frozenset(("Marina Bassols Ribera", "Zoe Zed"))][0]["l"], "Zoe Zed")

    def test_merge_copies_without_import_rows(self):
        self.write("wta_s.csv", [_row(), _row(winner_name="C C")])
        ms = load_matches()
        self.assertEqual(merge_copies(ms), {"renamed": [], "abbrev": [], "fs_copies": 0, "fs_twins": [],
                                            "fs_reordered": [], "linked": [], "linked_skipped": [],
                                            "linked_same_day": []})
        self.assertEqual(len(ms), 2)

    def test_report_and_base_problems(self):
        """Цілісність бази перед build: файл без потрібних колонок — помилка; порожній файл, багато битих рядків і
        недописані .part — попередження. Справний файл нічого не дає."""
        self.write("wta_ok.csv", [_row()])
        self.write("wta_bad_rows.csv", [_row(tourney_date="x")] * 6 + [_row()] * 4)
        with open(self.path("data", "wta_nocol.csv"), "w", encoding="utf-8") as f:
            f.write("tourney_date,loser_name,score\n20240101,B B,6-1 6-1\n")
        with open(self.path("data", "wta_empty.csv"), "w", encoding="utf-8") as f:
            f.write(",".join(HEAD) + "\n")
        open(self.path("data", "wta_new.csv.part"), "w").close()
        open(self.path("data", "wta_zero.csv"), "w").close()                  # 0 байт — теж порожній файл, не помилка
        rep = {}
        self.assertEqual(len(load_matches(report=rep)), 5)
        self.assertEqual(rep["wta_ok.csv"], [1, 0, []])
        self.assertEqual(rep["wta_bad_rows.csv"], [10, 6, []])
        errs, warns = base_problems(rep, self.path("data"))
        self.assertEqual(errs, ["wta_nocol.csv: немає колонок winner_name"])
        self.assertEqual(len(warns), 4, warns)
        self.assertIn("wta_bad_rows.csv: відкинуто 6 з 10", warns[0])
        self.assertEqual("wta_empty.csv: жодного рядка", warns[1])
        self.assertEqual("wta_zero.csv: жодного рядка", warns[2])
        self.assertIn("wta_new.csv.part", warns[3])

    def test_build_refuses_damaged_base(self):
        self.write("wta_ok.csv", [_row()])
        with open(self.path("data", "wta_nocol.csv"), "w", encoding="utf-8") as f:
            f.write("tourney_date,loser_name\n20240101,B B\n")
        code, _out, err = run_cli("build")
        self.assertNotEqual(code, 0)
        self.assertIn("wta_nocol.csv: немає колонок winner_name, score", err)
        self.assertFalse(os.path.exists(self.path("model.json")))

    def test_match_tiebreak_rule_depends_on_itf_and_year(self):
        self.write("wta_x.csv", [_row(score="6-4 3-6 10-7", tourney_date="20240101"),
                                 _row(score="6-4 3-6 10-7", tourney_date="20180101"),
                                 _row(score="6-4 3-6 10-7", tourney_level="P", tourney_name="WTA Foo", tourney_date="20240101")])
        t = sorted((m["date"], m["itf"], m["total"]) for m in load_matches())
        self.assertEqual(t, [(20180101, True, 10 + 9 + 17), (20240101, False, 10 + 9 + 17), (20240101, True, 20)])

    def test_flashscore_file_uses_exact_mtb_rule_and_flag(self):
        self.write("wta_fs_2025.csv", [_row(score="6-4 3-6 10-7", tourney_level="", tourney_name="Foo", tourney_date="20240101")])
        m, = load_matches()
        self.assertTrue(m["fs"])
        self.assertEqual(m["total"], 20)

    def test_sorted_by_date_then_round_inside_week(self):
        # у Sackmann усі раунди тижня мають одну дату: пізніший раунд не може потрапити в рейтинг раніше
        self.write("wta_x.csv", [_row(round="F", winner_name="F1 F", loser_name="F2 F"), _row(round="Q1", winner_name="Q1 Q", loser_name="Q2 Q"),
                                 _row(round="R32", winner_name="R1 R", loser_name="R2 R"), _row(tourney_date="20231225", round="F", winner_name="O1 O", loser_name="O2 O")])
        order = [(m["date"], m["rd"]) for m in load_matches()]
        self.assertEqual(order, [(20231225, "F"), (20240101, "Q1"), (20240101, "R32"), (20240101, "F")])

    def test_surface_case_is_normalised(self):
        self.write("wta_x.csv", [_row(surface="clay"), _row(surface=" HARD "), _row(surface="Grass"), _row(surface="carpet"), _row(surface="Indoor Hard")])
        self.assertEqual([m["surface"] for m in load_matches()], ["Clay", "Hard", "Grass", "Carpet", "Indoor Hard"])

    def test_best_of_default_and_unknown_surface(self):
        self.write("wta_x.csv", [_row(best_of="", surface="")])
        m, = load_matches()
        self.assertEqual((m["bo"], m["surface"]), (3, ""))

    def test_non_utf8_bytes_tolerated(self):
        os.makedirs(self.path("data"), exist_ok=True)
        with open(self.path("data", "wta_x.csv"), "wb") as f:
            f.write((",".join(HEAD) + "\n").encode())
            f.write(b"1,W15 X,Hard,W15,20240101,Zo\xeb A,B B,6-1 6-2,3,R32,1,2\n")
        self.assertEqual(len(load_matches()), 1)

    def test_missing_columns_row_skipped(self):
        with open(self.path("data", "wta_bad.csv"), "w", newline="", encoding="utf-8") as f:
            f.write("foo,bar\n1,2\n")
        self.assertEqual(load_matches(), [])


def _big(name, k, n=5, year=2026):
    return [_row(tourney_date=f"{year}{m:02d}01", winner_name=name, loser_name=f"Q{k}{m} Q") for m in range(1, n + 1)]


class NameLinksMerge(TmpCase):
    """Рішення власника 11.12.2026: build склеює лише пари, підтверджені командою name-link (name_links.csv, same)."""
    write = LoadMatches.write

    def links(self, *rows):
        with open(self.path("name_links.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["name", "base_name", "decision", "date"])
            w.writerows([*r, "2026-12-11"] for r in rows)

    def test_abbreviated_spelling_with_other_surname_goes_under_base_name(self):
        """'Kokotuha D.' (імпорт) -> 'Dominika Kokotukha': матчі й W/O під Y, копія Sackmann/імпорту під двома
        написаннями відсіюється, карта злиття (merge_map, result_index) бачить X. Без рішення — нічого."""
        self.write("wta_s.csv", _big("Dominika Kokotukha", 1)
                   + [_row(tourney_date="20260608", winner_name="Dominika Kokotukha", loser_name="Lena Tor")])
        self.write("wta_matches_fs_1.csv", [
            _row(tourney_date="20260610", winner_name="Kokotuha D.", loser_name="Lena Tor"),            # копія
            _row(tourney_date="20261110", winner_name="Kokotuha D.", loser_name="Z1 Z"),
            _row(tourney_date="20261111", winner_name="Y Y", loser_name="Kokotuha D.", score="W/O")])
        wo = []
        ms = load_matches(wo_out=wo)
        st = merge_copies(ms, wo)
        self.assertEqual((st["linked"], st["fs_copies"]), ([], 0))
        self.assertIn("Kokotuha D.", {m["w"] for m in ms})
        self.links(("kokotuha d.", "Dominika Kokotukha", "same"))             # регістр і крапка не важать
        wo = []
        ms = load_matches(wo_out=wo)
        st = merge_copies(ms, wo)
        self.assertEqual(st["linked"], [("Kokotuha D.", "Dominika Kokotukha")])
        self.assertEqual((st["fs_copies"], st["linked_skipped"], st["linked_same_day"]), (1, [], []))
        self.assertNotIn("Kokotuha D.", {m["w"] for m in ms} | {m["l"] for m in ms})
        self.assertEqual(sum(m["w"] == "Dominika Kokotukha" for m in ms), 7)
        self.assertEqual(wo, [(20261111, "Y Y", "Dominika Kokotukha", "W")])
        raw = load_matches()
        self.assertEqual(merge_map(raw)["Kokotuha D."], "Dominika Kokotukha")
        merged, = result_index(raw, 20261101)[frozenset(("Dominika Kokotukha", "Z1 Z"))]
        self.assertEqual(merged["w"], "Dominika Kokotukha")
        self.assertEqual(len(load_training()), 7)

    def test_abbreviated_spelling_with_several_full_matches_is_not_merged(self):
        """'Ivanova M.' same 'Maria Ivanova', а в базі є й 'Margarita Ivanova': у скороченому записі можуть бути матчі
        обох — build не склеює, причина в звіті (розклад рішення все одно знаходить, core_resolve_fs)."""
        self.write("wta_s.csv", _big("Maria Ivanova", 1) + _big("Margarita Ivanova", 2)
                   + [_row(tourney_date="20261110", winner_name="Ivanova M.", loser_name="Z1 Z")])
        self.links(("Ivanova M.", "Maria Ivanova", "same"))
        ms = load_matches()
        st = merge_copies(ms)
        self.assertEqual(st["linked"], [])
        (x, y, why), = st["linked_skipped"]
        self.assertEqual((x, y), ("Ivanova M.", "Maria Ivanova"))
        self.assertIn("Margarita Ivanova", why)
        self.assertIn("Ivanova M.", {m["w"] for m in ms})

    def test_abbreviated_spelling_ignores_other_spellings_of_the_same_player(self):
        """Інші написання самої Y (поворот, ще одне рішення same у Y) склеюванню скороченого не заважають; повторене
        слово прізвища не роняє build."""
        self.write("wta_s.csv", _big("Maria Ivanova", 1) + _big("Ivanova Maria", 2, 2) + _big("Mariia Ivanova", 3, 2)
                   + _big("Li Li Yan", 4, 2)
                   + [_row(tourney_date="20261110", winner_name="Ivanova M.", loser_name="Z1 Z"),
                      _row(tourney_date="20261111", winner_name="Li Li Y.", loser_name="Z2 Z")])
        self.links(("Ivanova M.", "Maria Ivanova", "same"), ("Mariia Ivanova", "Maria Ivanova", "same"),
                   ("Li Li Y.", "Li Li Yan", "same"))
        st = merge_copies(load_matches())
        self.assertIn(("Ivanova M.", "Maria Ivanova"), st["linked"])
        self.assertIn(("Li Li Y.", "Li Li Yan"), st["linked"])
        self.assertEqual([s for s in st["linked_skipped"] if s[0] in ("Ivanova M.", "Li Li Y.")], [])

    def test_full_names_guards_and_report(self):
        """Обидва повні записи бази: склеюються в бік рішення (кількість матчів не важить), матч в один день — лише в
        перелік. Не склеюються: грали між собою; пізніше рішення other; X немає в базі."""
        self.write("wta_s.csv", _big("Nadiia Kolb", 1) + _big("Daria Volkova", 2) + _big("Darya Volkova", 3, 2, 2025)
                   + _big("Anna Petrova", 4) + _big("Mia Rossi", 5) + _big("Mia Rosi", 6)
                   + [_row(tourney_date="20260101", winner_name="Nadiya Kolb", loser_name="R1 R"),      # той самий день
                      _row(tourney_date="20260715", winner_name="Anna Petrowa", loser_name="Anna Petrova")])
        self.links(("Nadiya Kolb", "Nadiia Kolb", "same"), ("Daria Volkova", "Darya Volkova", "same"),
                   ("Anna Petrowa", "Anna Petrova", "same"), ("Mia Rosi", "Mia Rossi", "same"),
                   ("Mia Rossi", "Mia Rosi", "other"), ("Zara Nobody", "Nadiia Kolb", "same"))
        ms = load_matches()
        st = merge_copies(ms)
        self.assertEqual(st["linked"], [("Daria Volkova", "Darya Volkova"), ("Nadiya Kolb", "Nadiia Kolb")])
        self.assertEqual(st["linked_same_day"], [("Nadiya Kolb", "Nadiia Kolb", [20260101])])
        why = {(x, y): r for x, y, r in st["linked_skipped"]}
        self.assertEqual(set(why), {("Anna Petrowa", "Anna Petrova"), ("Zara Nobody", "Nadiia Kolb")})
        self.assertEqual(why[("Anna Petrowa", "Anna Petrova")], "грали між собою")
        self.assertIn("немає в жіночій частині бази", why[("Zara Nobody", "Nadiia Kolb")])
        names = {m["w"] for m in ms} | {m["l"] for m in ms}
        self.assertFalse({"Nadiya Kolb", "Daria Volkova"} & names)
        self.assertLessEqual({"Anna Petrowa", "Anna Petrova", "Mia Rossi", "Mia Rosi"}, names)
        self.assertEqual(sum(m["w"] == "Darya Volkova" for m in ms), 7)

    def test_chains_cycles_and_conflicts(self):
        """X -> Y -> Z: обидва під Z; цикл — ні; кінці ланцюга власник назвав різними — X ні, Y так; два написання,
        підтверджені як одна гравчиня, що грали між собою, — жодне."""
        self.write("wta_s.csv", _big("Yuliia Starodub", 1) + _big("Yulia Starodub", 2, 2) + _big("Julia Starodub", 3, 1)
                   + _big("Pa Pa", 4) + _big("Qa Qa", 5) + _big("Ra Ra", 6)
                   + _big("Sa One", 7) + _big("Sa Two", 8) + _big("Sa Three", 9)
                   + _big("Tina Base", 10)
                   + [_row(tourney_date="20260801", winner_name="Tina Ba", loser_name="Tina Bas")])
        self.links(("Julia Starodub", "Yulia Starodub", "same"), ("Yulia Starodub", "Yuliia Starodub", "same"),
                   ("Pa Pa", "Qa Qa", "same"), ("Qa Qa", "Ra Ra", "same"), ("Ra Ra", "Pa Pa", "same"),
                   ("Sa One", "Sa Two", "same"), ("Sa Two", "Sa Three", "same"), ("Sa One", "Sa Three", "other"),
                   ("Tina Ba", "Tina Base", "same"), ("Tina Bas", "Tina Base", "same"))
        ms = load_matches()
        st = merge_copies(ms)
        self.assertEqual(st["linked"], [("Julia Starodub", "Yuliia Starodub"), ("Sa Two", "Sa Three"),
                                        ("Yulia Starodub", "Yuliia Starodub")])
        why = {x: r for x, _y, r in st["linked_skipped"]}
        self.assertEqual(set(why), {"Pa Pa", "Qa Qa", "Ra Ra", "Sa One", "Tina Ba", "Tina Bas"})
        self.assertEqual({why[x] for x in ("Pa Pa", "Qa Qa", "Ra Ra")}, {"цикл рішень same"})
        self.assertIn("other", why["Sa One"])
        self.assertEqual(sum(m["w"] == "Yuliia Starodub" for m in ms), 8)
        self.assertLessEqual({"Pa Pa", "Qa Qa", "Ra Ra", "Sa One", "Tina Ba", "Tina Bas"}, {m["w"] for m in ms}
                             | {m["l"] for m in ms})

    def test_linked_map_points_to_final_name(self):
        """Y, яку далі злив етап скорочених записів, — у карті linked кінцеве ім'я (core_resolve_fs дивиться
        один раз)."""
        self.write("wta_s.csv", _big("Marina Bassols Ribera", 1))
        self.write("wta_matches_fs_1.csv", [
            _row(tourney_date="20261110", winner_name="Bassols M.", loser_name="Z1 Z"),
            _row(tourney_date="20261117", winner_name="Bassols M.", loser_name="Z2 Z"),
            _row(tourney_date="20261124", winner_name="Basols M.", loser_name="Z3 Z")])
        self.links(("Basols M.", "Bassols M.", "same"))
        ms = load_matches()
        st = merge_copies(ms)
        self.assertEqual(st["abbrev"], [("Bassols M.", "Marina Bassols Ribera")])
        self.assertEqual(st["linked"], [("Basols M.", "Marina Bassols Ribera")])
        self.assertEqual(sum(m["w"] == "Marina Bassols Ribera" for m in ms), 8)

    def test_build_reports_links_and_stores_them_in_core_merged(self):
        """build друкує склеєні пари й відмови (написання не з бази — лише числом) і кладе склеєні в core.merged: за ним
        core_resolve_fs знаходить написання з розкладу, а журнали — результати."""
        self.write("wta_s.csv", _big("Nadiia Kolb", 1) + [_row(tourney_date="20260601", winner_name="Nadiya Kolb")])
        self.links(("Nadiya Kolb", "Nadiia Kolb", "same"), ("Kolb N.", "Nadiia Kolb", "same"))
        code, out, err = run_cli("build")
        self.assertEqual(code, 0, err)
        self.assertIn("Рішення власника (name-link): склеєно 1: Nadiya Kolb -> Nadiia Kolb", out)
        self.assertIn("name-link: 1 рішень про написання, яких у базі немає", out)
        with open(self.path("model.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["core"]["merged"].get("Nadiya Kolb"), "Nadiia Kolb")

    def test_damaged_links_file_does_not_break_build(self):
        """name_links.csv у cp1250 (Excel): попередження один раз, без склеєнь за рішеннями; build і load_training
        працюють."""
        self.write("wta_s.csv", _big("Nadiia Kolb", 1) + [_row(tourney_date="20260601", winner_name="Nadiya Kolb")])
        with open(self.path("name_links.csv"), "wb") as f:
            f.write("name,base_name,decision,date\nNadiya Kolb,Nadiia Kolb,same,2026-12-11\nŠárka X,Šárka Y,same,\n"
                    .encode("cp1250"))
        out = io.StringIO()
        with mock.patch.object(data, "_LINKS_WARNED", set()), contextlib.redirect_stdout(out):
            self.assertEqual(merge_copies(load_matches())["linked"], [])
            self.assertEqual(len(load_training()), 6)
            self.assertNotIn("Nadiya Kolb", merge_map(load_matches()))
        self.assertEqual(out.getvalue().count("name_links.csv не прочитано"), 1, out.getvalue())
        with mock.patch.object(data, "_LINKS_WARNED", set()):
            code, out, err = run_cli("build")
        self.assertEqual(code, 0, err)
        self.assertIn("name_links.csv не прочитано", out)
        self.assertTrue(os.path.exists(self.path("model.json")))


F1, F2, F3, TML = "wta_matches_fs_1.csv", "wta_matches_fs_2.csv", "wta_matches_fs_3.csv", "wta_matches_tml_2026.csv"


def _fs(d, w, l_, score="6-1 6-1", **kw):
    return _row(tourney_date=d, winner_name=w, loser_name=l_, score=score, **kw)


class ImportCopies(TmpCase):
    """Рішення власника 11.12.2026: копії одного матчу у двох файлах імпорту (_fs_twins) і копії Sackmann з тими
    самими сетами в іншому порядку (_reordered_copies)."""
    write = LoadMatches.write
    links = NameLinksMerge.links

    def test_twin_from_other_import_file_is_dropped_after_owner_link(self):
        """Apify 'Lacinova A.' і Cito 'Adelina Lachinova': без рішення — різні гравчині, обидва рядки лишаються; з
        рішенням same — копія (лишається рядок з раундом). Написання, які пов'язує same_player, — і без рішення."""
        self.write(F1, [_fs("20261119", "Lacinova A.", "Mandegar Farzami", "6-1 6-3", round=""),
                        _fs("20261121", "Victoria Hu", "Ella Mcdonald", "2-6 7-5 10-8", round="")])
        self.write(F2, [_fs("20261119", "Adelina Lachinova", "Mandegar Farzami", "6-1 6-3", round="Q"),
                        _fs("20261121", "Victoria Hu", "Ella McDonald", "2-6 7-5 10-8", round="")])
        ms = load_matches()
        st = merge_copies(ms)
        self.assertEqual(st["fs_twins"], [(20261121, "Victoria Hu", "Ella McDonald", F2, F1)])
        self.assertEqual((st["fs_copies"], st["fs_reordered"], len(ms)), (0, [], 3))
        self.links(("Lacinova A.", "Adelina Lachinova", "same"))
        ms = load_matches()
        st = merge_copies(ms)
        self.assertEqual(st["fs_twins"], [(20261119, "Adelina Lachinova", "Mandegar Farzami", F1, F2),
                                          (20261121, "Victoria Hu", "Ella McDonald", F2, F1)])
        lach, = [m for m in ms if m["l"] == "Mandegar Farzami"]
        self.assertEqual((lach["w"], lach["rd"], lach["src"], len(ms)), ("Adelina Lachinova", "Q", F2, 2))
        self.assertEqual(st["linked_same_day"], [])     # «той самий день» був лише копією — не перевір

    def test_twin_ret_and_which_row_stays(self):
        """RET-копії — без рахунку (обидва RET). Лишається рядок з пізнішим днем, далі — з раундом, з відомим рівнем,
        з рейтингами; нічия — рядок із файлу, ранішого за назвою."""
        hk = dict(tourney_level="S", tourney_name="Hong Kong")                  # рівень невідомий ('WTA')
        self.write(F1, [_fs("20261112", "Kanon Sawashiro", "Werner C.", "6-2 2-1 RET"),
                        _fs("20261101", "Ann One", "Bea Two", round="Q"),
                        _fs("20261103", "Cat Three", "Dee Four", round=""),
                        _fs("20261105", "Eve Five", "Fay Six", **hk),
                        _fs("20261107", "Gia Seven", "Hal Eight", winner_rank=""),
                        _fs("20261109", "Ivy Nine", "Jo Ten")])
        self.write(F2, [_fs("20261112", "Kanon Sawashiro", "Caroline Werner", "3-1 RET"),
                        _fs("20261102", "Ann One", "Bea Two", round=""),
                        _fs("20261103", "Cat Three", "Dee Four", round="Q"),
                        _fs("20261105", "Eve Five", "Fay Six"),
                        _fs("20261107", "Gia Seven", "Hal Eight"),
                        _fs("20261109", "Ivy Nine", "Jo Ten")])
        ms = load_matches()
        st = merge_copies(ms)
        self.assertEqual([(d, w, drop, keep) for d, w, _l, drop, keep in st["fs_twins"]],
                         [(20261101, "Ann One", F1, F2), (20261103, "Cat Three", F1, F2),
                          (20261105, "Eve Five", F1, F2), (20261107, "Gia Seven", F1, F2),
                          (20261109, "Ivy Nine", F2, F1), (20261112, "Kanon Sawashiro", F2, F1)])
        self.assertEqual(len(ms), 6)
        self.assertEqual({m["w"]: m["src"] for m in ms}["Kanon Sawashiro"], F1)

    def test_twins_need_other_file_same_winner_score_window_and_one_to_one(self):
        """Не копії: той самий файл; день +4; інший рахунок; інша переможниця; RET проти завершеного; у рядка два
        рядки цієї пари в іншому файлі (квал. і основна в один тиждень); три файли (двозначно). Контроль: +3 дні."""
        self.write(F1, [_fs("20261101", "Ann One", "Bea Two"), _fs("20261101", "Ann One", "Bea Two"),
                        _fs("20261101", "Cat Three", "Dee Four"),
                        _fs("20261101", "Eve Five", "Fay Six"),
                        _fs("20261101", "Gia Seven", "Hal Eight"),
                        _fs("20261101", "Ivy Nine", "Jo Ten", "6-1 2-0 RET"),
                        _fs("20261120", "Kay One", "Lu Two", "6-3 6-2", round="Q"),
                        _fs("20261122", "Kay One", "Lu Two", "7-5 6-3"),
                        _fs("20261120", "Mo Three", "Nia Four"),
                        _fs("20261110", "Pia Five", "Rae Six")])
        self.write(F2, [_fs("20261105", "Cat Three", "Dee Four"),
                        _fs("20261101", "Eve Five", "Fay Six", "6-1 6-2"),
                        _fs("20261101", "Hal Eight", "Gia Seven"),
                        _fs("20261101", "Ivy Nine", "Jo Ten", "6-1 6-1"),
                        _fs("20261120", "Kay One", "Lu Two", "6-3 6-2"),
                        _fs("20261120", "Mo Three", "Nia Four"),
                        _fs("20261113", "Pia Five", "Rae Six")])
        self.write(F3, [_fs("20261120", "Mo Three", "Nia Four")])
        ms = load_matches()
        st = merge_copies(ms)
        self.assertEqual(st["fs_twins"], [(20261110, "Pia Five", "Rae Six", F1, F2)])
        self.assertEqual(len(ms), 17)

    def test_twins_go_before_sackmann_copies(self):
        """Матч у Sackmann і в двох файлах імпорту: відсіюються обидві копії імпорту (Sackmann забирає лише одну)."""
        self.write("wta_s.csv", [_fs("20260112", "Mio Mushika", "Astrid Cirotte", "6-1 6-4")])
        self.write(F1, [_fs("20260115", "Mio Mushika", "Astrid Cirotte", "6-1 6-4")])
        self.write(F2, [_fs("20260115", "Mio Mushika", "Astrid Cirotte", "6-1 6-4")])
        ms = load_matches()
        st = merge_copies(ms)
        self.assertEqual((st["fs_copies"], len(st["fs_twins"]), [m["src"] for m in ms]), (1, 1, ["wta_s.csv"]))

    def test_sackmann_copy_with_sets_in_other_order(self):
        """BJK Cup 22.11.2026: TML 'Bandecchi — Chanta 7-5 6-3', Cito '6-3 7-5' (Aunchisa — рішення власника) — копія;
        і три сети. Не копії: інший набір сетів; два рядки Sackmann пари у вікні; два рядки імпорту у вікні рядка
        Sackmann; інша переможниця; день +10."""
        self.links(("Aunchisa Chanta", "Anchisa Chanta", "same"))
        self.write(TML, [_fs("20261122", "Susan Bandecchi", "Anchisa Chanta", "7-5 6-3", tourney_level="D",
                             tourney_name="BJK Cup Finals", round="RR"),
                         _fs("20261102", "Ann One", "Bea Two", "6-3 3-6 6-4"),
                         _fs("20261102", "Cat Three", "Dee Four", "7-5 6-3"),
                         _fs("20261109", "Eve Five", "Fay Six", "7-5 6-3"),
                         _fs("20261111", "Eve Five", "Fay Six", "6-0 6-0", tourney_id="2"),
                         _fs("20261109", "Gia Seven", "Hal Eight", "7-5 6-3"),
                         _fs("20261109", "Ivy Nine", "Jo Ten", "7-5 6-3"),
                         _fs("20261109", "Kay One", "Lu Two", "7-5 6-3")])
        self.write(F1, [_fs("20261122", "Susan Bandecchi", "Aunchisa Chanta", "6-3 7-5", tourney_level="S",
                            tourney_name="Billie Jean King Cup - Finals", round=""),
                        _fs("20261104", "Ann One", "Bea Two", "3-6 6-3 6-4"),
                        _fs("20261104", "Cat Three", "Dee Four", "6-3 7-6"),
                        _fs("20261112", "Eve Five", "Fay Six", "6-3 7-5"),
                        _fs("20261110", "Gia Seven", "Hal Eight", "6-3 7-5"),
                        _fs("20261111", "Gia Seven", "Hal Eight", "6-0 6-1"),
                        _fs("20261110", "Jo Ten", "Ivy Nine", "6-3 7-5"),
                        _fs("20261119", "Kay One", "Lu Two", "6-3 7-5")])
        ms = load_matches()
        st = merge_copies(ms)
        self.assertEqual(st["fs_reordered"], [(20261104, "Ann One", "Bea Two", F1, TML),
                                              (20261122, "Susan Bandecchi", "Anchisa Chanta", F1, TML)])
        self.assertEqual((st["fs_copies"], st["fs_twins"]), (0, []))
        self.assertEqual((sum(m["src"] == TML for m in ms), sum(m["src"] == F1 for m in ms)), (8, 6))

    def test_copy_decisions_do_not_depend_on_later_results(self):
        """Копія — тотожність матчу, а не результат (load_training, бектести): рядки гравчинь копій до дня D після
        merge_copies однакові, хоч би які результати були після D (поза вікнами копій, у т.ч. ті самі пари з тим самим
        рахунком) і хоч би які рахунки інших пар у вікні. Рядок копії, що лишився, не раніший за відкинутий."""
        self.links(("Lacinova A.", "Adelina Lachinova", "same"), ("Aunchisa Chanta", "Anchisa Chanta", "same"))
        early_s = [_fs("20261116", "Susan Bandecchi", "Anchisa Chanta", "7-5 6-3")]
        early_1 = [_fs("20261119", "Lacinova A.", "Mandegar Farzami", "6-1 6-3"),
                   _fs("20261120", "Mia Hu", "Ola Ray", "6-4 6-4", round="Q"),
                   _fs("20261118", "Susan Bandecchi", "Aunchisa Chanta", "6-3 7-5")]
        early_2 = [_fs("20261119", "Adelina Lachinova", "Mandegar Farzami", "6-1 6-3"),
                   _fs("20261121", "Mia Hu", "Ola Ray", "6-4 6-4", round="")]
        who = {"Adelina Lachinova", "Mandegar Farzami", "Mia Hu", "Ola Ray", "Susan Bandecchi", "Anchisa Chanta"}
        players = sorted(who)

        def noise(rnd: random.Random, days: list[str], k: int) -> list[dict]:
            out = []
            for i in range(k):
                w, l_ = rnd.sample(players, 2) if rnd.random() < 0.7 else (f"Zed{i} Zed", f"Yan{i} Yan")
                out.append(_fs(rnd.choice(days), w, l_, f"6-{rnd.randint(0, 4)} 6-{rnd.randint(0, 4)}"))
            return out

        def run(seed: int | None) -> tuple:
            rnd = random.Random(seed)
            later = [] if seed is None else noise(rnd, [f"202612{d:02d}" for d in range(6, 29)], 40)
            later += [] if seed is None else [_fs("20261210", "Adelina Lachinova", "Mandegar Farzami", "6-1 6-3")]
            score = lambda: f"6-{rnd.randint(0, 4)} 6-{rnd.randint(0, 4)}"
            others = [] if seed is None else [_fs(f"202611{d}", f"Zed{d} Zed", f"Yan{d} Yan", score())
                                              for d in range(15, 25)]
            self.write("wta_s.csv", early_s + [r for r in later if r["tourney_date"] < "20261215"])
            self.write(F1, early_1 + others + [r for r in later if r["tourney_date"] >= "20261215"])
            self.write(F2, early_2)
            ms = load_matches()
            st = merge_copies(ms)
            rows = [(m["date"], m["w"], m["l"], m["sets"], m["src"], m["rd"]) for m in ms
                    if m["date"] <= 20261122 and (m["w"] in who or m["l"] in who)]
            return rows, st["fs_twins"], st["fs_reordered"]

        base = run(None)
        self.assertEqual((len(base[1]), len(base[2])), (2, 1))
        self.assertEqual([r[0] for r in base[1]], [20261119, 20261120])        # 20.11 відкинуто, лишився 21.11
        for seed in (1, 2, 3):
            got = run(seed)
            self.assertEqual(got[0], base[0], seed)
            self.assertEqual([x for x in got[1] if x[0] <= 20261122], base[1], seed)
            self.assertEqual(got[2], base[2], seed)


if __name__ == "__main__":
    unittest.main()

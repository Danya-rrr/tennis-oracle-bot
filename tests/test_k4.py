"""Крок 4 (план §3.7, §4.3, §6 test_k4): окреме читання CSV і правила зіставлення K4. Лише синтетика в ізоляції."""
import calendar, collections, csv, datetime, os, unittest

from helpers import TmpCase, make_rows, write_db
from itfbot import k4match as k4, provenance as P

COLS = ["tourney_id", "tourney_name", "surface", "draw_size", "tourney_level", "tourney_date", "match_id", "winner_name",
        "loser_name", "score", "best_of", "round"]
MON = datetime.date(2026, 11, 2)            # понеділок
assert MON.weekday() == 0


def ts(day, hour=10):
    return calendar.timegm(datetime.datetime(day.year, day.month, day.day, hour).timetuple())


def row(w, l, *, date=MON, tid="2026-W-ITF-HER", name="W35 Heraklion", lvl="35", draw="32", rd="R32", score="6-2 6-3", mid=""):
    return {"tourney_id": tid, "tourney_name": name, "surface": "Hard", "draw_size": draw, "tourney_level": lvl,
            "tourney_date": date.strftime("%Y%m%d"), "match_id": mid, "winner_name": w, "loser_name": l, "score": score,
            "best_of": "3", "round": rd}


class K4Case(TmpCase):
    def put(self, fname, rows):
        p = self.path("data", fname)
        with open(p, "w", newline="", encoding="utf-8") as f:
            wr = csv.DictWriter(f, COLS)
            wr.writeheader()
            wr.writerows(rows)
        return p

    def idx(self):
        rows, man, extra = k4.read_rows()
        return k4.Index(rows), rows, man

    def pred(self, p1="Anna Alpha", p2="Bella Beta", day=MON + datetime.timedelta(days=2), tournament="W35 Heraklion", fsid=None):
        return {"p1": p1, "p2": p2, "S": ts(day), "tournament": tournament, "flashscore_id": fsid}


class ReadRowsTests(K4Case):
    def test_fields_kind_line_sha(self):
        p = self.put("wta_matches_qual_itf_2026.csv", [row("Anna Alpha", "Bella Beta"), row("Cara Gamma", "Dana Delta", rd="R16")])
        self.put("wta_matches_fs_20261103.csv", [row("Eva Eps", "Fay Zeta", score="6-1 6-1", mid="AbC123")])
        rows, man, extra = k4.read_rows()
        self.assertEqual(extra, [])
        by = {(r["src"], r["line"]): r for r in rows}
        r = by[("wta_matches_qual_itf_2026.csv", 2)]
        self.assertEqual(r["src_kind"], "sackmann")
        self.assertEqual(r["file_sha256"], P.sha256_file(p))
        self.assertEqual((r["w"], r["rd_norm"], r["cls"], r["date_kind"]), ("Cara Gamma", "R16", "W1", "week"))
        self.assertEqual(r["tokens"], frozenset({"heraklion"}))
        f = by[("wta_matches_fs_20261103.csv", 1)]
        self.assertEqual((f["src_kind"], f["cls"], f["date_kind"], f["mid"]), ("fs", "X", "exact", "AbC123"))
        for k in ("src", "src_kind", "file_sha256", "line", "tid", "tourney", "tokens", "lvl", "draw", "date", "date_kind", "cls",
                  "rd", "rd_norm", "mid", "w_raw", "l_raw", "w", "l", "score", "sets", "ret", "wo"):
            self.assertIn(k, r)

    def test_file_changed_after_manifest_refused(self):
        p = self.put("wta_matches_qual_itf_2026.csv", [row("Anna Alpha", "Bella Beta")])
        man = P.data_manifest()
        with open(p, "a", encoding="utf-8") as f:
            f.write("x\n")
        with self.assertRaises(P.DataChanged):
            k4.read_rows(manifest=man)

    def test_new_file_outside_manifest_ignored(self):
        self.put("wta_matches_qual_itf_2026.csv", [row("Anna Alpha", "Bella Beta")])
        man = P.data_manifest()
        self.put("wta_matches_fs_20261110.csv", [row("Eva Eps", "Fay Zeta")])
        rows, _, extra = k4.read_rows(manifest=man)
        self.assertEqual(extra, ["wta_matches_fs_20261110.csv"])
        self.assertTrue(all(r["src"] != "wta_matches_fs_20261110.csv" for r in rows))

    def test_multiset_equals_load_matches_and_wo_kept(self):
        write_db(self.path("data"), make_rows((2024, 2025), n_players=60, tournaments=2, per_t=10))
        self.put("wta_matches_cp_x.csv", [row("Anna Alpha", "Bella Beta", score="W/O"), row("Cara Gamma", "Dana Delta", score="6-4 3-6 10-8")])
        from itfbot.data import load_matches
        lm = [m for m in load_matches() if m["tour"] == "W"]
        rows, _, _ = k4.read_rows()
        key = lambda d, w, l, s, r: (d, w, l, tuple(map(tuple, s)) if s else None, r)
        a = collections.Counter(key(r["date"], r["w"], r["l"], r["sets"], r["ret"]) for r in rows if not r["wo"])
        b = collections.Counter(key(m["date"], m["w"], m["l"], m["sets"], m["ret"]) for m in lm)
        self.assertEqual(a, b)
        self.assertEqual(sum(r["wo"] for r in rows), 1)

    def test_total_games_counts_match_tiebreak_as_one(self):
        self.put("wta_matches_qual_itf_2026.csv", [row("Anna Alpha", "Bella Beta", score="6-4 3-6 10-8")])
        rows, _, _ = k4.read_rows()
        self.assertEqual(rows[0]["total"], 6 + 4 + 3 + 6 + 1)


class RuleTests(K4Case):
    def test_unique_tournament_fact_and_orientation(self):
        self.put("wta_matches_qual_itf_2026.csv", [row("Bella Beta", "Anna Alpha", score="7-6(4) 6-2")])
        ix, _, man = self.idx()
        res = k4.match(ix, self.pred(), man["sha256"])
        self.assertEqual((res["status"], res["rule"]), ("FACT", "unique_tournament"))
        mb = res["match_basis"]
        self.assertEqual(mb["data_manifest_sha256"], man["sha256"])
        self.assertEqual([c["status"] for c in mb["candidates"]], ["chosen"])
        f = k4.fact_fields(self.pred(), res["row"])
        self.assertEqual((f["winner_side"], f["sets_p1_first"], f["total_games"], f["complete"]), ("p2", [[6, 7], [2, 6]], 21, True))

    def test_not_found_and_window_by_class(self):
        self.put("wta_matches_qual_itf_2026.csv", [row("Anna Alpha", "Bella Beta")])
        ix, _, _ = self.idx()
        self.assertEqual(k4.match(ix, self.pred(day=MON + datetime.timedelta(days=8)))["status"], "FACT")      # W1: до +8
        self.assertEqual(k4.match(ix, self.pred(day=MON + datetime.timedelta(days=9)))["status"], "NOT_FOUND")
        self.assertEqual(k4.match(ix, self.pred(day=MON - datetime.timedelta(days=4)))["status"], "NOT_FOUND")  # W1: від −3

    def test_doubtful_date_class_d(self):
        self.put("wta_matches_cp_2026.csv", [row("Anna Alpha", "Bella Beta")])                                    # _cp_ -> D
        ix, _, _ = self.idx()
        res = k4.match(ix, self.pred(day=MON + datetime.timedelta(days=20)))
        self.assertEqual(res["status"], "FACT")
        self.assertIn("doubtful_date", res["flags"])
        self.assertEqual(k4.match(ix, self.pred(day=MON + datetime.timedelta(days=28)))["status"], "NOT_FOUND")

    def test_same_pair_twice_in_one_file_ambiguous(self):
        self.put("wta_matches_qual_itf_2026.csv", [row("Anna Alpha", "Bella Beta", rd="Q1"), row("Anna Alpha", "Bella Beta", rd="R32")])
        ix, _, _ = self.idx()
        self.assertEqual(k4.match(ix, self.pred())["status"], "AMBIGUOUS")

    def test_duplicates_across_files_consistent_vs_different_round(self):
        self.put("wta_matches_qual_itf_2026.csv", [row("Anna Alpha", "Bella Beta", rd="R32")])
        self.put("wta_matches_fs_20261104.csv", [row("Anna Alpha", "Bella Beta", date=MON + datetime.timedelta(days=2), rd="R32")])
        ix, _, _ = self.idx()
        res = k4.match(ix, self.pred())
        self.assertEqual((res["status"], res["rule"]), ("FACT", "consistent_duplicates"))
        self.assertEqual(sorted(c["status"] for c in res["match_basis"]["candidates"]), ["chosen", "duplicate"])
        self.put("wta_matches_fs_20261104.csv", [row("Anna Alpha", "Bella Beta", date=MON + datetime.timedelta(days=2), rd="R16")])
        ix, _, _ = self.idx()
        self.assertEqual(k4.match(ix, self.pred())["status"], "AMBIGUOUS")

    def test_antalya_consecutive_weeks_ambiguous(self):
        self.put("wta_matches_qual_itf_2026.csv", [
            row("Anna Alpha", "Bella Beta", tid="A1", name="Antalya 125 1", lvl="C", date=MON),
            row("Anna Alpha", "Bella Beta", tid="A2", name="Antalya 125 2", lvl="C", date=MON + datetime.timedelta(days=7))])
        ix, _, _ = self.idx()
        self.assertEqual(k4.match(ix, self.pred(day=MON + datetime.timedelta(days=6), tournament="Antalya"))["status"], "AMBIGUOUS")

    def test_tournament_conflict_excluded(self):
        self.put("wta_matches_qual_itf_2026.csv", [row("Anna Alpha", "Bella Beta", name="W35 Monastir")])
        ix, _, _ = self.idx()
        res = k4.match(ix, self.pred())
        self.assertEqual(res["status"], "TOURNAMENT_MISMATCH")
        self.assertEqual(res["match_basis"]["candidates"][0]["status"], "excluded_tournament")

    def test_unknown_name_isolation_21_days(self):
        self.put("wta_matches_qual_itf_2026.csv", [row("Anna Alpha", "Bella Beta")])
        ix, _, _ = self.idx()
        res = k4.match(ix, self.pred(tournament=""))
        self.assertEqual((res["status"], res["rule"]), ("FACT", "unique_isolated"))
        self.assertIn("tournament_unchecked", res["flags"])
        self.put("wta_matches_qual_itf_2026.csv", [row("Anna Alpha", "Bella Beta"),
                                                   row("Anna Alpha", "Bella Beta", tid="X2", name="W15 Other", date=MON + datetime.timedelta(days=21))])
        ix, _, _ = self.idx()
        self.assertEqual(k4.match(ix, self.pred(tournament=""))["status"], "AMBIGUOUS")

    def test_walkover_void(self):
        self.put("wta_matches_cp_2026.csv", [row("Anna Alpha", "Bella Beta", score="W/O")])
        ix, _, _ = self.idx()
        self.assertEqual(k4.match(ix, self.pred())["status"], "WALKOVER")

    def test_played_and_walkover_in_window_ambiguous(self):
        self.put("wta_matches_qual_itf_2026.csv", [row("Anna Alpha", "Bella Beta")])
        self.put("wta_matches_cp_2026.csv", [row("Anna Alpha", "Bella Beta", score="W/O")])
        ix, _, _ = self.idx()
        self.assertEqual(k4.match(ix, self.pred())["status"], "AMBIGUOUS")

    def test_initials_rule(self):
        self.put("wta_matches_cp_2026.csv", [row("Alpha A.", "Bella Beta")])
        ix, _, _ = self.idx()
        res = k4.match(ix, self.pred())
        self.assertEqual((res["status"], res["rule"]), ("FACT", "initials_tournament"))
        self.assertEqual(k4.fact_fields(self.pred(), res["row"])["winner_side"], "p1")
        self.assertEqual(k4.match(ix, self.pred(tournament=""))["status"], "NOT_FOUND")             # назва має бути СУМІСНА
        self.put("wta_matches_cp_2026.csv", [row("Alpha A.", "Bella Beta"), row("Alpha A.", "Bella Beta", rd="R16")])
        ix, _, _ = self.idx()
        self.assertEqual(k4.match(ix, self.pred())["status"], "NOT_FOUND")                          # не рівно один кандидат

    def test_id_rule_disabled_and_id_conflict_excludes(self):
        self.assertFalse(k4.K4_ID_RULE)
        self.put("wta_matches_cp_2026.csv", [row("Anna Alpha", "Bella Beta", mid="F1", name="")])
        ix, _, _ = self.idx()
        res = k4.match(ix, self.pred(fsid="F1", tournament=""))
        self.assertNotEqual(res["rule"], "id_match")
        self.assertEqual(k4.match(ix, self.pred(fsid="F2"))["status"], "NOT_FOUND")
        self.assertEqual(k4.match(ix, self.pred(fsid="F2"))["match_basis"]["candidates"][0]["status"], "excluded_id")

    def test_name_normalisation_examples(self):
        self.assertEqual(k4.tourn_tokens("W35 Heraklion"), frozenset({"heraklion"}))
        self.assertEqual(k4.tourn_tokens("WTA 125K Colina, Chile Women Singles"), frozenset({"colina", "chile"}))
        self.assertEqual(k4.tourn_tokens("W15 Cayenne (French Guiana)"), frozenset({"cayenne", "french", "guiana"}))


if __name__ == "__main__":
    unittest.main()

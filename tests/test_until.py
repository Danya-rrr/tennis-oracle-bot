"""Крок 2 (план §3.3, §6 test_until): класи X/W1/W2/D, турнір цілком, строга відсічка L < until, лічильники, незмінність
моделі від рядків з L ≥ until, db_old не впливає на P. Лише синтетика в ізоляції."""
import contextlib, csv, datetime, io, os, unittest
from unittest import mock

from helpers import TmpCase, make_rows, write_db
from itfbot import k4match as k4, provenance as P

COLS = ["tourney_id", "tourney_name", "surface", "draw_size", "tourney_level", "tourney_date", "winner_name", "loser_name",
        "score", "best_of", "round"]
MON = datetime.date(2026, 8, 3)
assert MON.weekday() == 0


def r(w, l, date, *, tid="T1", name="W35 Town", lvl="35", draw="32", rd="R32", score="6-2 6-3"):
    return {"tourney_id": tid, "tourney_name": name, "surface": "Hard", "draw_size": draw, "tourney_level": lvl,
            "tourney_date": date if isinstance(date, str) else date.strftime("%Y%m%d"), "winner_name": w, "loser_name": l,
            "score": score, "best_of": "3", "round": rd}


class UntilCase(TmpCase):
    def put(self, fname, rows):
        with open(self.path("data", fname), "w", newline="", encoding="utf-8") as f:
            wr = csv.DictWriter(f, COLS)
            wr.writeheader()
            wr.writerows(rows)

    def classes(self):
        rows, _, _ = k4.read_rows(identity=False)
        return {(x["src"], x["line"]): x["cls"] for x in rows}


class ClassTests(UntilCase):
    def test_class_table(self):
        tue, wed, sun = MON + datetime.timedelta(1), MON + datetime.timedelta(2), MON - datetime.timedelta(1)
        self.put("wta_matches_2026.csv", [
            r("A a", "B b", MON, tid="I1", lvl="35"),                      # ITF понеділок -> W1
            r("A a", "B b", tue, tid="C1", lvl="C"),                       # C вівторок -> W1
            r("A a", "B b", wed, tid="P1", lvl="PM", draw="96"),           # PM середа, сітка 96 -> W2
            r("A a", "B b", MON, tid="G1", lvl="G", draw="128"),           # G -> W2
            r("A a", "B b", sun, tid="I2", lvl="I"),                       # I неділя -> W2
            r("A a", "B b", wed, tid="I3", lvl="35"),                      # ITF середа -> D
            r("A a", "B b", MON, tid="", lvl="35")])                       # без tourney_id -> D
        self.put("wta_matches_qual_itf_2026.csv", [r("Q q", "R r", MON, tid="G1", lvl="G", draw="128")])   # кваліфікація G
        self.put("wta_matches_cp_2026.csv", [r("A a", "B b", MON, tid="X1", lvl="35")])                   # _cp_ -> D
        c = self.classes()
        self.assertEqual([c[("wta_matches_2026.csv", i)] for i in range(1, 8)], ["W1", "W1", "W2", "W2", "W2", "D", "D"])
        self.assertEqual(c[("wta_matches_qual_itf_2026.csv", 1)], "W2")
        self.assertEqual(c[("wta_matches_cp_2026.csv", 1)], "D")

    def test_constants_L_E(self):
        self.assertEqual(k4.CLASS_L, {"X": 2, "W1": 13, "W2": 20, "D": 27})
        d = int(MON.strftime("%Y%m%d"))
        self.assertEqual(k4.row_E("W2", d, "G") - MON.toordinal(), -8)
        self.assertEqual(k4.row_E("W2", d, "PM") - MON.toordinal(), -3)
        self.assertEqual(k4.row_E("X", d) - MON.toordinal(), -1)


class FilterTests(UntilCase):
    def until(self, d):
        return d.isoformat()

    def test_tournament_whole_and_two_files_one_decision(self):
        self.put("wta_matches_2026.csv", [r("A a", "B b", MON, tid="T1")])
        self.put("wta_matches_qual_itf_2026.csv", [r("C c", "D d", MON, tid="T1")])
        u = MON + datetime.timedelta(13)                    # L(W1) = +13 -> не < until
        f = k4.until_filter(self.until(u))
        self.assertEqual(f["rows"]["buffer"], 2)
        self.assertEqual(f["rows"]["included"], 0)
        f = k4.until_filter(self.until(u + datetime.timedelta(1)))
        self.assertEqual(f["rows"]["included"], 2)

    def test_tournament_crossing_until_excluded_entirely(self):
        late = MON + datetime.timedelta(1)                  # той самий турнір, рядок з датою, що робить його D (кілька дат)
        self.put("wta_matches_2026.csv", [r("A a", "B b", MON, tid="T1"), r("C c", "D d", late, tid="T1")])
        u = MON + datetime.timedelta(20)                    # W1 (+13) вже пройшов би, але D (+27) — ні
        f = k4.until_filter(self.until(u))
        self.assertEqual((f["rows"]["included"], f["rows"]["buffer"]), (0, 2))
        from itfbot.data import load_matches
        self.assertEqual([m for m in load_matches(identity=False) if f["keep"](m)], [])

    def test_fs_two_vs_three_days(self):
        u = datetime.date(2026, 9, 1)
        self.put("wta_matches_fs_a.csv", [r("A a", "B b", u - datetime.timedelta(2), tid="")])
        self.put("wta_matches_fs_b.csv", [r("C c", "D d", u - datetime.timedelta(3), tid="")])
        f = k4.until_filter(u.isoformat())
        from itfbot.data import load_matches
        kept = {(m["w"], m["l"]) for m in load_matches(identity=False) if f["keep"](m)}
        self.assertEqual(kept, {("C c", "D d")})
        self.assertEqual(f["rows"]["by_class"]["X"], 1)

    def test_undated_row_not_included_and_counters(self):
        self.put("wta_matches_2026.csv", [r("A a", "B b", "20261340", tid="T9"), r("C c", "D d", MON, tid="T1"),
                                          r("E e", "F f", MON + datetime.timedelta(28), tid="T2")])
        f = k4.until_filter((MON + datetime.timedelta(20)).isoformat())
        self.assertEqual(f["rows"], {"included": 1, "buffer": 1, "undated": 1, "by_class": {"X": 0, "W1": 1, "W2": 0, "D": 0}})
        from itfbot.data import load_matches
        self.assertFalse(any(m["date"] == 20261340 and f["keep"](m) for m in load_matches(identity=False)))


class BuildUntilTests(TmpCase):
    def test_rows_with_late_L_do_not_change_model(self):
        write_db(self.path("data"), make_rows((2023, 2024), n_players=60, tournaments=2, per_t=12))
        until = "2025-01-01"
        mp, dp = self.path("m1.json"), self.path("d1.json")
        from itfbot import model
        with contextlib.redirect_stdout(io.StringIO()):
            st1 = model.build(64.0, 0.75, model_path=mp, dq_path=dp, until=until)
        late = make_rows((2025,), n_players=60, tournaments=2, per_t=12, seed=7)        # усі з L ≥ until
        late[2025] += [dict(late[2025][0], tourney_date="20241230", tourney_id="LATE")]   # D-рядок (рівень W15): L = +27 ≥ until
        write_db(self.path("data"), late)
        mp2, dp2 = self.path("m2.json"), self.path("d2.json")
        with contextlib.redirect_stdout(io.StringIO()):
            st2 = model.build(64.0, 0.75, model_path=mp2, dq_path=dp2, until=until)
        self.assertEqual(P.canonical_sha(mp), P.canonical_sha(mp2))
        self.assertEqual(P.canonical_sha(dp), P.canonical_sha(dp2))
        self.assertEqual(st1["rows"]["included"], st2["rows"]["included"])
        self.assertGreater(st2["rows"]["buffer"], st1["rows"]["buffer"])
        self.assertFalse(os.path.exists(self.path("model.json")))                      # MODEL_FILE не чіпається

    def test_default_build_unchanged_paths(self):
        write_db(self.path("data"), make_rows((2023, 2024), n_players=60, tournaments=2, per_t=12))
        from itfbot import model
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(model.build(64.0, 0.75))
        self.assertTrue(os.path.exists(self.path("model.json")) and os.path.exists(self.path("dq.json")))


class DbOldTests(unittest.TestCase):
    def test_db_old_flag_is_appended_after_probabilities(self):
        """План §3.3: db_old на P(менше) і P(перемоги) не впливає. Позначка додається до ev['data'] після розрахунку mk/ml;
        заміна її тексту не змінює жодної імовірності."""
        import helpers
        case = helpers.ModelCase
        case.setUpClass()
        try:
            from itfbot.core import match as M
            ctx = M.core_ctx()
            from itfbot import model
            elo, _, _ = model.load_model()
            top = sorted(elo.n, key=lambda n: -elo.n[n])[:2]
            day = ctx["day"] + 40
            a = M.core_match(ctx, top[0], top[1], "Hard", day)
            with mock.patch.object(M, "_dstr", lambda d: "ІНШИЙ ТЕКСТ"):
                b = M.core_match(ctx, top[0], top[1], "Hard", day)
            self.assertIn("db_old", [c for c, _ in a["data"]])
            self.assertEqual(a["mk"]["pu"], b["mk"]["pu"])
            self.assertEqual(a["mk"]["pw"], b["mk"]["pw"])
            self.assertEqual(a["ml"]["pu"], b["ml"]["pu"])
        finally:
            case.tearDownClass()


if __name__ == "__main__":
    unittest.main()

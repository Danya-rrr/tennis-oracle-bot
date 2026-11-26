"""Реєстр ідентичностей: діакритика, перестановка слів, тезки, різні ID однієї гравчині, конфлікт країн, перетин періодів,
повторний імпорт, скасування, збереження вихідних даних, сумісність (без реєстру нічого не змінюється)."""
import csv, datetime, io, os, unittest
from contextlib import redirect_stderr
from unittest import mock

from helpers import TmpCase, run_cli
from itfbot import identity as I
from itfbot import dataaudit
from itfbot.data import load_matches

COLS = ["tourney_id", "tourney_name", "surface", "draw_size", "tourney_level", "tourney_date", "match_num", "winner_id", "winner_name", "winner_hand",
        "winner_ioc", "winner_age", "loser_id", "loser_name", "loser_hand", "loser_ioc", "loser_age", "score", "round", "best_of"]


def mrow(tid, d, n, w, l, wc="ESP", lc="ESP", wa="", la="", wh="R", lh="R", rd="R32"):
    """w, l = (id, name)."""
    return dict(zip(COLS, [tid, "W15 Town", "Hard", 32, "W15", d, n, w[0], w[1], wh, wc, wa, l[0], l[1], lh, lc, la, "6-1 6-2", rd, 3]))


def write(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, COLS)
        w.writeheader()
        w.writerows(rows)


def wk(y, m, d, i):
    return int((datetime.date(y, m, d) + datetime.timedelta(days=7 * i)).strftime("%Y%m%d"))


OPP = [(str(9000 + i), f"Opp{chr(97 + i % 26)}{i} Zed") for i in range(40)]


def base_rows():
    """Одна гравчиня з двома ID (ID 1 до середини 2022, ID 2 після), діакритика (3/4), тезки з одного турніру (5/6), перестановка (7/8), різні країни (9/10)."""
    r, n = [], 0

    def add(tid, d, w, l, **kw):
        nonlocal n
        n += 1
        r.append(mrow(tid, d, n, w, l, **kw))
    for i in range(6):
        add(f"2022-{i}", wk(2022, 1, 3, i), ("1", "Ana Lopez"), OPP[i], wa=22.0, la=25.0)
        add(f"2023-{i}", wk(2023, 1, 2, i), ("2", "Ana Lopez"), OPP[i + 6], wa=23.0, la=25.0)
    for i in range(3):
        add(f"2022-d{i}", wk(2022, 1, 10, i), ("3", "Julia Muñoz"), OPP[i + 12])
        add(f"2023-d{i}", wk(2023, 1, 9, i), ("4", "Julia Munoz"), OPP[i + 15])
    for i in range(3):                                    # тезки: обидва в одному турнірі
        add(f"2022-t{i}", wk(2022, 1, 17, i), ("5", "Eva Kim"), OPP[i + 18])
        add(f"2022-t{i}", wk(2022, 1, 17, i), ("6", "Eva Kim"), OPP[i + 21], rd="R16")
    for i in range(4):
        add(f"2022-p{i}", wk(2022, 1, 24, i), ("7", "Han Mei"), OPP[i + 24])
        add(f"2023-p{i}", wk(2023, 1, 23, i), ("8", "Mei Han"), OPP[i + 28])
    for i in range(3):
        add(f"2022-c{i}", wk(2022, 1, 31, i), ("9", "Ina Popa"), OPP[i + 32], wc="ROU", lc="ESP")
        add(f"2023-c{i}", wk(2023, 1, 30, i), ("10", "Ina Popa"), OPP[i + 35], wc="MDA", lc="ESP")
    return r


class IdBase(TmpCase):
    def setUp(self):
        super().setUp()
        self.d = self.path("d")
        os.makedirs(self.d)
        self.csv = os.path.join(self.d, "wta_matches_qual_itf_2022.csv")
        write(self.csv, base_rows())
        self.log = self.path("id.jsonl")
        self.ents, self.played, _ = I.collect_entities(self.d)
        self.cands = I.find_candidates(self.ents, self.played)

    def cand(self, a, b):
        for c in self.cands:
            if {c["a"], c["b"]} == {a, b}:
                return c
        self.fail(f"немає кандидата {a}/{b}")

    def load(self, identity=True):
        import itfbot.data as dm
        with mock.patch.object(dm, "DATA_DIR", self.d):
            return load_matches(identity=self.log if identity else False)

    def count(self, ms, name):
        return sum((m["w"] == name) + (m["l"] == name) for m in ms)


class Classification(IdBase):
    def test_same_player_two_ids_is_high_with_explanations(self):
        c = self.cand("1", "2")
        self.assertEqual(c["verdict"], I.HIGH)
        self.assertEqual(c["relation"], "exact")
        txt = " ".join(c["reasons"])
        for needle in ("та сама країна", "не перетинаються", "послідовність"):
            self.assertIn(needle, txt)
        self.assertEqual(c["hard"], [])

    def test_diacritics_variant_is_found_and_high(self):
        c = self.cand("3", "4")
        self.assertEqual((c["relation"], c["verdict"]), ("fold", I.HIGH))

    def test_permutation_is_manual_never_automatic(self):
        c = self.cand("7", "8")
        self.assertEqual(c["relation"], "perm")
        self.assertEqual(c["verdict"], I.MANUAL)
        self.assertIsNone(I.decision_for(c))

    def test_same_name_different_players_hard_conflict(self):
        c = self.cand("5", "6")
        self.assertEqual(c["verdict"], I.DIFFERENT)
        self.assertTrue(any("одних і тих самих турнірах" in h for h in c["hard"]))
        self.assertEqual(I.decision_for(c), "split")

    def test_country_conflict_goes_to_manual_not_automatic(self):
        c = self.cand("9", "10")
        self.assertEqual(c["verdict"], I.MANUAL)
        self.assertIsNone(I.decision_for(c))
        self.assertTrue(any("різні країни" in r for r in c["reasons"]))

    def test_overlapping_time_is_a_hard_conflict(self):
        rows = []
        for i in range(4):                                 # обидва ID грають у ті самі тижні, але в різних турнірах
            rows.append(mrow(f"A{i}", wk(2022, 1, 3, i), i + 1, ("21", "Lea Roy"), OPP[i]))
            rows.append(mrow(f"B{i}", wk(2022, 1, 3, i), i + 10, ("22", "Lea Roy"), OPP[i + 5]))
        write(self.csv, rows)
        ents, played, _ = I.collect_entities(self.d)
        c = [x for x in I.find_candidates(ents, played) if {x["a"], x["b"]} == {"21", "22"}][0]
        self.assertEqual(c["verdict"], I.DIFFERENT)
        self.assertTrue(any("одночасно" in h for h in c["hard"]))

    def test_players_who_met_each_other_are_different(self):
        rows = [mrow("T", 20220103, 1, ("31", "Zoe Ray"), ("32", "Zoe Ray")), mrow("U", 20220110, 2, ("31", "Zoe Ray"), OPP[0])]
        write(self.csv, rows)
        ents, played, _ = I.collect_entities(self.d)
        c = I.find_candidates(ents, played)[0]
        self.assertEqual(c["verdict"], I.DIFFERENT)

    def test_age_conflict_is_hard(self):
        rows = [mrow("A", 20220103, 1, ("41", "Mia Fox"), OPP[0], wa=20.0), mrow("A2", 20220110, 2, ("41", "Mia Fox"), OPP[1], wa=20.0),
                mrow("B", 20230103, 3, ("42", "Mia Fox"), OPP[2], wa=40.0), mrow("B2", 20230110, 4, ("42", "Mia Fox"), OPP[3], wa=40.0)]
        write(self.csv, rows)
        ents, played, _ = I.collect_entities(self.d)
        c = I.find_candidates(ents, played)[0]
        self.assertEqual(c["verdict"], I.DIFFERENT)
        self.assertTrue(any("років народження" in h for h in c["hard"]))

    def test_name_relations(self):
        self.assertEqual(I.relation("Zoë Ż", "Zoe Z"), "fold")
        self.assertEqual(I.relation("Li Na", "Na Li"), "perm")
        self.assertEqual(I.relation("Anastasiya Poplavska", "Anastasiia Poplavska"), "edit1")
        self.assertEqual(I.relation("Anna Maria Smith", "Anna Smith"), "subset")
        self.assertIsNone(I.relation("Anna Smith", "Berta Jones"))
        self.assertIsNone(I.relation("Ann Li", "Anh Li"))                      # коротке ім'я: друкарську помилку не припускаємо


class ApplyAndResolve(IdBase):
    def test_auto_apply_merges_and_splits_but_not_manual(self):
        m, s, sk = I.apply_auto(self.cands, self.log)
        self.assertEqual((m, s), (2, 1))                                        # 1+2, 3+4; split 5/6; 7/8 і 9/10 чекають людини
        ms = self.load()
        self.assertEqual(self.count(ms, "Julia Muñoz"), 6)                      # діакритика злита під видимішим написанням
        self.assertEqual(self.count(ms, "Julia Munoz"), 0)
        self.assertEqual(self.count(ms, "Ana Lopez"), 12)
        self.assertEqual(self.count(ms, "Han Mei") + self.count(ms, "Mei Han"), 8)
        self.assertEqual(self.count(ms, "Han Mei"), 4)                          # перестановку без підтвердження не злито
        self.assertEqual(self.count(ms, "Eva Kim"), 3)                          # тезки розділено: у меншого ID власне ім'я
        self.assertEqual(self.count(ms, "Eva Kim [6]") + self.count(ms, "Eva Kim [5]"), 3)

    def test_without_registry_nothing_changes(self):
        raw = self.load(identity=False)
        again = self.load(identity=self.path("nonexistent.jsonl"))
        self.assertEqual([(m["w"], m["l"]) for m in raw], [(m["w"], m["l"]) for m in again])
        self.assertEqual(self.count(raw, "Eva Kim"), 6)                         # до розділення модель зливала тезок

    def test_repeated_apply_is_idempotent(self):
        I.apply_auto(self.cands, self.log)
        n = len(I._read(self.log))
        self.assertEqual(I.apply_auto(self.cands, self.log)[:2], (0, 0))
        self.assertEqual(len(I._read(self.log)), n)
        self.assertTrue(I._ledger.verify_ledger(I._read(self.log))[0])

    def test_confirm_manual_merges_and_undo_rolls_back(self):
        I.apply_auto(self.cands, self.log)
        r = I.confirm(self.cand("7", "8"), self.log)
        self.assertEqual(self.count(self.load(), "Han Mei") + self.count(self.load(), "Mei Han"), 8)
        names = {m["w"] for m in self.load() if m["w"] in ("Han Mei", "Mei Han")}
        self.assertEqual(len(names), 1)                                         # один профіль
        I.undo(r["seq"], self.log)
        self.assertEqual(self.count(self.load(), "Han Mei"), 4)
        with self.assertRaises(ValueError):
            I.undo(r["seq"], self.log)                                          # повторне скасування
        with self.assertRaises(ValueError):
            I.undo(9999, self.log)

    def test_undo_of_split_restores_implicit_name_merge(self):
        I.apply_auto(self.cands, self.log)
        seq = [r["seq"] for r in I._read(self.log) if r["type"] == "split"][0]
        I.undo(seq, self.log)
        self.assertEqual(self.count(self.load(), "Eva Kim"), 6)

    def test_reject_is_recorded_and_blocks_conflicting_cluster_report(self):
        c = self.cand("9", "10")
        I.reject(c, self.log)
        st = I.replay(I._read(self.log))
        self.assertEqual([set(x) for x in st["rejects"]], [{"9", "10"}])
        I.confirm(c, self.log)                                                  # суперечить відхиленню
        conflicts = I.check_conflicts(I.replay(I._read(self.log)), self.ents, self.played)
        self.assertTrue(any("відхилену вручну" in x for x in conflicts))
        self.assertTrue(any("різні країни" in x for x in conflicts))

    def test_hard_conflict_blocks_manual_confirm_unless_forced(self):
        c = self.cand("5", "6")
        with self.assertRaises(ValueError):
            I.confirm(c, self.log)
        I.confirm(c, self.log, force=True)
        conflicts = I.check_conflicts(I.replay(I._read(self.log)), self.ents, self.played)
        self.assertTrue(any("грають в одних турнірах" in x for x in conflicts))

    def test_original_csv_bytes_never_change(self):
        before = dataaudit._sha(self.csv)
        I.apply_auto(self.cands, self.log)
        I.confirm(self.cand("7", "8"), self.log)
        self.load()
        run_cli("identity-compare", "--data-dir", self.d, "--log", self.log)
        self.assertEqual(before, dataaudit._sha(self.csv))
        self.assertEqual(os.listdir(self.d), ["wta_matches_qual_itf_2022.csv"])

    def test_corrupt_log_is_ignored_with_warning(self):
        I.apply_auto(self.cands, self.log)
        s = open(self.log, encoding="utf-8").read().replace("Julia", "Xulia", 1)
        open(self.log, "w", encoding="utf-8").write(s)
        err = io.StringIO()
        with redirect_stderr(err):
            ms = self.load()
        self.assertIn("пошкоджено", err.getvalue())
        self.assertEqual(self.count(ms, "Eva Kim"), 6)                          # як без реєстру

    def test_canonical_ids_and_conflict_free_state_after_auto(self):
        I.apply_auto(self.cands, self.log)
        st = I.replay(I._read(self.log))
        self.assertEqual(I.canonical_id(st, "2"), I.canonical_id(st, "1"))
        self.assertEqual(I.canonical_id(st, "1"), "P1")
        self.assertEqual(I.canonical_id(st, "7"), "P7")                           # поза рішеннями: сам ID
        conflicts = I.check_conflicts(st, self.ents, self.played)
        # залишаються лише неявні злиття іменем, які чекають на рішення (Ina Popa: різні країни)
        self.assertTrue(all("Ina Popa" in c for c in conflicts), conflicts)

    def test_lookup_alias_spellings(self):
        I.apply_auto(self.cands, self.log)
        r = I.get_resolver(self.log)
        self.assertEqual(r.lookup("julia munoz"), "Julia Muñoz")
        self.assertEqual(r.lookup("JULIA MUÑOZ"), "Julia Muñoz")
        self.assertIsNone(r.lookup("Unknown Person"))


class IdentityCli(IdBase):
    def test_scan_apply_status_compare_export_flow(self):
        a = ["--data-dir", self.d, "--log", self.log, "--cand", self.path("c.json")]
        code, out, err = run_cli("identity-scan", *a)
        self.assertEqual(code, 0, err)
        self.assertIn("ПОТРЕБУЮТЬ РУЧНОЇ ПЕРЕВІРКИ", out)
        code, out, _ = run_cli("identity-apply", *a)                              # без --yes лише план
        self.assertIn("Лише план", out)
        self.assertFalse(os.path.exists(self.log))
        self.assertEqual(run_cli("identity-apply", *a, "--yes")[0], 0)
        self.assertEqual(run_cli("identity-confirm", "7", "8", "--log", self.log, "--cand", self.path("c.json"))[0], 0)
        self.assertNotEqual(run_cli("identity-confirm", "5", "6", "--log", self.log, "--cand", self.path("c.json"))[0], 0)    # жорстка суперечність
        self.assertNotEqual(run_cli("identity-confirm", "1", "999", "--log", self.log, "--cand", self.path("c.json"))[0], 0)
        code, out, _ = run_cli("identity-status", *a)
        self.assertEqual(code, 0)
        self.assertIn("OK", out)
        self.assertIn("Очікують ручного підтвердження: 1", out)                      # лишилась Ina Popa (різні країни)
        code, out, _ = run_cli("identity-compare", *a)
        self.assertIn("Унікальних гравчинь", out)
        outdir = self.path("exp")
        self.assertEqual(run_cli("identity-export", outdir, *a)[0], 0)
        rows = list(csv.DictReader(open(os.path.join(outdir, "canonical_players.csv"), encoding="utf-8")))
        ana = [r for r in rows if r["canonical_name"] == "Ana Lopez"][0]
        self.assertEqual(ana["source_ids"], "1 2")
        self.assertEqual(ana["matches"], "12")
        seq = [r["seq"] for r in I._read(self.log) if r["type"] == "merge"][0]
        self.assertEqual(run_cli("identity-undo", seq, "--log", self.log)[0], 0)
        self.assertNotEqual(run_cli("identity-undo", seq, "--log", self.log)[0], 0)


class ModelIntegration(IdBase):
    def test_build_uses_registry_through_load_matches(self):
        """build бере імена з load_matches: після apply профілі однієї гравчині в моделі збігаються."""
        import itfbot.data as dm
        I.apply_auto(self.cands, self.log)
        with mock.patch.object(dm, "DATA_DIR", self.d), mock.patch.object(I, "IDENTITY_LOG", self.log):
            ms = load_matches()
        self.assertEqual(self.count(ms, "Julia Muñoz"), 6)


if __name__ == "__main__":
    unittest.main()

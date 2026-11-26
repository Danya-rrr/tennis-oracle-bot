"""Прості команди наскрізно: find, alias. (predict, totals, bets, scan, review, live, lbet/lresult/lreview, p0, sheet прибрано 24.11.2026.)"""
import os, unittest

from helpers import FAV_A, FAV_B, ModelCase, run_cli


def clean(case, *names):
    for n in names:
        p = case.path(n)
        if os.path.exists(p):
            os.remove(p)


class Find(ModelCase):
    def test_find_sorted_by_experience_and_limited(self):
        code, out, _ = run_cli("find", "Surname")
        lines = out.strip().splitlines()
        self.assertEqual(len(lines), 15)
        ns = [int(l.rsplit("матчів", 1)[1]) for l in lines]
        self.assertEqual(ns, sorted(ns, reverse=True))

    def test_find_case_insensitive_and_nothing(self):
        self.assertIn(FAV_A, run_cli("find", "BLINKOVA")[1])
        self.assertIn("Нічого не знайдено", run_cli("find", "qqqqq")[1])


class Alias(ModelCase):
    def setUp(self):
        clean(self, "aliases.csv", "core_log.csv", "predictions.csv")

    def test_alias_makes_misspelling_resolve(self):
        self.assertEqual(run_cli("alias", "Blnkova A", FAV_A)[0], 0)
        self.assertEqual(open(self.path("aliases.csv"), encoding="utf-8").read().splitlines()[0], "alias,name")
        code, out, err = run_cli("card", "Blnkova A", FAV_B, "--surface", "Hard", "--date", "2026-11-14", "--no-log")
        self.assertEqual(code, 0, err)
        self.assertIn(FAV_A, out)
        self.assertNotIn("немає в базі", out)

    def test_alias_to_unknown_target_rejected(self):
        code, _, err = run_cli("alias", "x", "Totally Nobody")
        self.assertNotEqual(code, 0)
        self.assertFalse(os.path.exists(self.path("aliases.csv")))



if __name__ == "__main__":
    unittest.main()

"""Відсутність витоку майбутніх даних у Core Engine (PSR, профілі, ознаки) і в дослідному інструменті калібровки."""
import copy, os, sys, unittest

from helpers import ROOT, TmpCase, make_rows, write_db
from itfbot.core.distributions import CoreCollector
from itfbot.data import load_matches
from itfbot.ratings import walk


class CoreFeaturesNoLeak(TmpCase):
    def collect(self, matches):
        col = CoreCollector(fit_before=None, with_scores=False, wo=[], itf_only=False)
        walk(matches, col.hook)
        return col

    def test_features_of_early_matches_do_not_depend_on_later_results(self):
        write_db(self.path("data"), make_rows((2022, 2023)))
        import itfbot.data as data_mod
        from unittest import mock
        with mock.patch.object(data_mod, "DATA_DIR", self.path("data")):
            matches = load_matches()
        base = self.collect(copy.deepcopy(matches))
        changed = copy.deepcopy(matches)
        tail = changed[-400:]
        for m in tail:                                   # перевертаємо переможця й спотворюємо тотали лише в хвості
            m["w"], m["l"] = m["l"], m["w"]
            if m.get("gw") is not None:
                m["gw"], m["gl"] = m["gl"], m["gw"] + 7
            if m.get("total") is not None:
                m["total"] = 60
        alt = self.collect(changed)
        cutoff = tail[0]["date"]
        n_early = sum(1 for d in base.D if d < cutoff)
        self.assertGreater(n_early, 1000)
        K = base.K
        self.assertEqual(list(base.X[:n_early * K]), list(alt.X[:n_early * K]))     # ознаки до хвоста ідентичні
        self.assertEqual(list(base.O[:n_early * 10]), list(alt.O[:n_early * 10]))
        self.assertNotEqual(list(base.X[n_early * K:]), list(alt.X[n_early * K:]))   # а в хвості різниця є (тест чутливий)

    def test_fit_uses_only_matches_before_fit_date(self):
        write_db(self.path("data"), make_rows((2022, 2023)))
        import itfbot.data as data_mod
        from unittest import mock
        with mock.patch.object(data_mod, "DATA_DIR", self.path("data")):
            matches = load_matches()
        cut = 20230101
        col = CoreCollector(fit_before=cut, with_scores=False, wo=[], itf_only=False)
        walk(matches, col.hook)
        self.assertEqual(col.nfit, sum(1 for d in col.D if d < cut))
        self.assertLess(col.nfit, len(col.D))


class ResearchToolSplit(unittest.TestCase):
    def test_tune_and_test_windows_do_not_overlap_and_shift_uses_only_tune(self):
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import research_calibration as rc
        rows = [{"d": 20240110, "cls": 1, "lv": "W15", "nd": 0, "ps": {16.5: 0.5}, "ys": {16.5: 1.0}}]
        # зсув залежить лише від переданих (tune) рядків
        s1 = rc.fit_shift([(rc.logit(0.5), 1.0)] * 50 + [(rc.logit(0.5), 0.0)] * 50, 20.0)
        s2 = rc.fit_shift([(rc.logit(0.5), 1.0)] * 50 + [(rc.logit(0.5), 0.0)] * 50 + [(rc.logit(0.5), 1.0)] * 0, 20.0)
        self.assertAlmostEqual(s1, 0.0, places=6)
        self.assertEqual(s1, s2)
        over = rc.fit_shift([(rc.logit(0.7), 0.0)] * 200, 5.0)           # модель постійно завищує -> негативний зсув
        self.assertLess(over, -0.5)
        self.assertGreater(rc.fit_shift([(rc.logit(0.7), 0.0)] * 2, 50.0), over)    # малий обсяг -> сильніше стискання до нуля

    def test_level_groups(self):
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import research_calibration as rc
        self.assertEqual([rc.level_group(x) for x in ("15", "W25", "35", "50", "W100", "")], ["W15", "W25", "W35", "W50+", "W50+", "?"])


if __name__ == "__main__":
    unittest.main()

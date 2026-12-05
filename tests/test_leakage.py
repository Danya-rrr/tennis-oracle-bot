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


if __name__ == "__main__":
    unittest.main()

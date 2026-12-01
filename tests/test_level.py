"""Рівень турніру в моделі (T-026): розбір рівня, дві ознаки в core_x, передача з назви турніру, рівень у свіжих імпортах."""
import unittest

from helpers import FAV_A, FAV_B, ModelCase
from itfbot.config import CF_NAMES
from itfbot.data import _lvl_of
from itfbot.integrations.flashscore import _fs_level
from itfbot.util import level_group


class Parse(unittest.TestCase):
    def test_level_group(self):
        cases = {"10": "lo", "15": "lo", "25": "mid", "40": "mid", "50": "hi", "50+H": "hi", "100": "hi", 25: "mid",
                 "W15 Antalya 9": "lo", "ITF W75 Trnava": "hi", "W35 Heraklion 4": "mid",
                 None: None, "": None, "S": None, "C": None, "Quito 125": None, "W150X": None}
        for x, g in cases.items():
            self.assertEqual(level_group(x), g, x)

    def test_old_imports_get_level_from_name(self):
        self.assertEqual(_lvl_of("S", "W15 Antalya 10"), "15")
        self.assertEqual(_lvl_of("S", "Quito 125"), "S")
        self.assertEqual(_lvl_of("25", "W15 Wrong"), "25")                 # явний рівень бази важливіший за назву
        self.assertEqual(_lvl_of("", "W60 Foo"), "60")

    def test_import_writes_level(self):
        self.assertEqual(_fs_level({"level": "75", "tournament": "W15 X"}), "75")
        self.assertEqual(_fs_level({"level": "C", "tournament": "Quito 125"}), "C")
        self.assertEqual(_fs_level({"tournament": "W35 Heraklion 4"}), "35")
        self.assertEqual(_fs_level({"tournament": "Something"}), "S")


class Features(ModelCase):
    def setUp(self):
        from itfbot.core.match import core_ctx
        self.ctx = core_ctx()

    def x(self, a, b, lvl):
        from itfbot.core.state import core_x
        return core_x(self.ctx["C"], self.ctx["elo"], a, b, "Hard", self.ctx["day"] + 1, False, None, lvl)[0]

    def test_two_level_features_at_the_end(self):
        self.assertEqual(CF_NAMES[-2:], ["PSR × W50+", "PSR × W10–15"])
        self.assertEqual(len(self.ctx["w"]), len(CF_NAMES))
        mid, hi, lo, unk = (self.x(FAV_A, FAV_B, t) for t in ("W25 X", "W100 X", "W15 X", None))
        fg = mid[2]
        self.assertNotEqual(fg, 0.0)
        self.assertEqual((mid[-2], mid[-1]), (0.0, 0.0))
        self.assertEqual((hi[-2], hi[-1]), (fg, 0.0))
        self.assertEqual((lo[-2], lo[-1]), (0.0, fg))
        self.assertEqual(unk, mid)                                          # невідомий рівень = як W25–W40
        self.assertEqual(hi[:-2], mid[:-2])                                 # решта ознак від рівня не залежить

    def test_antisymmetric_with_level(self):
        ab, ba = self.x(FAV_A, FAV_B, "W100 X"), self.x(FAV_B, FAV_A, "W100 X")
        for u, v in zip(ab, ba):
            self.assertAlmostEqual(u, -v, places=9)

    def test_core_match_takes_level_from_tournament_name(self):
        from itfbot.core.match import core_match
        day = self.ctx["day"] + 1
        by_meta = core_match(self.ctx, FAV_A, FAV_B, "Hard", day, meta={"t": "W100 Town"})["share"]
        by_arg = core_match(self.ctx, FAV_A, FAV_B, "Hard", day, lvl="W100 Town")["share"]
        plain = core_match(self.ctx, FAV_A, FAV_B, "Hard", day)["share"]
        self.assertEqual(by_meta, by_arg)
        w_hi = self.ctx["w"][-2]
        self.assertEqual(by_arg == plain, w_hi == 0.0)                      # різниця є рівно тоді, коли вага ознаки ненульова


if __name__ == "__main__":
    unittest.main()

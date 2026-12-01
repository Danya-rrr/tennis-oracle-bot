"""tools/feature_research.py (T-025): рівень турніру, H2H лише з минулого, прогін на синтетичній базі без запису на диск."""
import contextlib, io, os, sys, unittest
from unittest import mock

from helpers import TmpCase, make_rows, write_db

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))
import feature_research as FR   # noqa: E402


class LevelAndH2H(unittest.TestCase):
    def test_level_groups(self):
        for lvl, g in (("10", "lo"), ("15", "lo"), ("25", "mid"), ("40", "mid"), ("50", "hi"), ("50+H", "hi"), ("100", "hi"),
                       ("S", None), ("", None), (None, None)):
            self.assertEqual(FR.level_group(lvl), g, lvl)

    def test_h2h_is_antisymmetric_and_shrunk(self):
        h = FR.H2H()
        self.assertEqual(h.share("A", "B"), (0.0, 0))                     # зустрічей не було: ознака 0
        h.add("B", "A", 12, 2)                                             # B виграла 12:2
        sb, n = h.share("B", "A")
        sa, _ = h.share("A", "B")
        self.assertEqual(n, 14)
        self.assertAlmostEqual(sb, (12 + FR.H2H_PRIOR) / (14 + 2 * FR.H2H_PRIOR) - 0.5)
        self.assertAlmostEqual(sa, -sb)


class RunOnSyntheticBase(TmpCase):
    def test_main_runs_and_writes_nothing(self):
        write_db(self.path("data"), make_rows((2022, 2023, 2024, 2025)))
        before = sorted(os.listdir(self.tmp))
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["feature_research.py", "--eval-from", "20250101"]), contextlib.redirect_stdout(out):
            FR.main()
        txt = out.getvalue()
        self.assertIn("базова (16 ознак)", txt)
        self.assertIn("+ усі три", txt)
        self.assertEqual(sorted(os.listdir(self.tmp)), before)

    def test_h2h_feature_uses_only_earlier_meetings(self):
        rows = make_rows((2022, 2023))
        write_db(self.path("data"), rows)
        from itfbot.data import load_matches
        wo = []
        matches = load_matches(wo_out=wo)
        col, ex, meta = FR.collect(matches, wo, itf_only=False)
        E = len(FR.EXTRA)
        self.assertEqual(len(ex), E * len(col.Y))
        first = {}
        for i in range(len(col.Y)):
            if not meta[i][1]:
                self.assertEqual(ex[i * E], 0.0)                            # перша зустріч пари: H2H ще немає
            first.setdefault(meta[i][1], i)
        self.assertIn(False, first)


if __name__ == "__main__":
    unittest.main()

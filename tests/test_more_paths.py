"""Зіставлення тезок (core_resolve_fs), друк картки, опитування запуску Apify."""
import re, unittest

from helpers import FAV_A, FAV_B, ModelCase, TmpCase, run_cli
from netfake import FakeNet
from itfbot.core.match import _core_index, core_ctx, core_match, core_print, core_resolve_fs
from itfbot.core.state import Core, P_LAST, P_N, _new_prof
from itfbot.integrations import apify
from itfbot.ratings import Elo


def fake_ctx(players, day=10000):
    """players: {имя: (матчів в Elo, день останнього матчу)}."""
    elo = Elo()
    C = Core()
    for name, (n, last) in players.items():
        elo.n[name] = n
        pr = _new_prof()
        pr[P_N], pr[P_LAST] = n, last
        C.prof[name] = pr
    ctx = {"elo": elo, "pt": {k: "W" for k in players}, "C": C, "day": day}
    _core_index(ctx)
    return ctx


class ResolveNamesakes(unittest.TestCase):
    def test_exact_unique_and_none(self):
        ctx = fake_ctx({"Anna Blinkova": (30, 9990)})
        self.assertEqual(core_resolve_fs("Blinkova A.", ctx), ("Anna Blinkova", "ok"))
        self.assertEqual(core_resolve_fs("anna blinkova", ctx), ("Anna Blinkova", "ok"))
        self.assertEqual(core_resolve_fs("Nobody X.", ctx), ("Nobody X.", "none"))

    def test_namesakes_one_recent_is_heuristic(self):
        ctx = fake_ctx({"Maria Ivanova": (20, 9990), "Marta Ivanova": (20, 100)})
        self.assertEqual(core_resolve_fs("Ivanova M.", ctx), ("Maria Ivanova", "heur"))

    def test_namesakes_much_more_experienced_wins_heuristically(self):
        ctx = fake_ctx({"Maria Ivanova": (60, 9990), "Marta Ivanova": (9, 9990)})
        self.assertEqual(core_resolve_fs("Ivanova M.", ctx), ("Maria Ivanova", "heur"))

    def test_equally_plausible_namesakes_are_ambiguous(self):
        ctx = fake_ctx({"Maria Ivanova": (20, 9990), "Marta Ivanova": (18, 9990)})
        nm, st = core_resolve_fs("Ivanova M.", ctx)
        self.assertEqual(st, "amb")

    def test_second_initial_narrows_candidates(self):
        ctx = fake_ctx({"Maria Anna Ivanova": (20, 9990), "Maria Boris Ivanova": (20, 9990)})
        self.assertEqual(core_resolve_fs("Ivanova M. A.", ctx), ("Maria Anna Ivanova", "ok"))

    def test_shortened_record_and_full_names_both_in_database(self):
        ctx = fake_ctx({"Ivanova M.": (3, 9990), "Maria Ivanova": (40, 9990)})
        nm, st = core_resolve_fs("Ivanova M.", ctx)
        self.assertIn(st, ("ok", "heur"))


class CardPrint(ModelCase):
    def test_card_text_contains_profiles_odds_and_verdict(self):
        ctx = core_ctx()
        _core_index(ctx)
        ev = core_match(ctx, FAV_A, FAV_B, "Hard", ctx["day"] + 3, False, "ok", "ok", (9.5, 1.03), [("U", 15.5, 2.11), ("U", 14.5, 1.9), ("H", 8.5, 2.1)], 0.12, 4500.0)
        import contextlib, io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            core_print(ev, ctx["C"])
        out = buf.getvalue()
        self.assertIn(FAV_B, out)
        self.assertIn(FAV_A, out)
        self.assertIn(ev["verdict"], out)
        for L in (13.5, 14.5, 15.5, 16.5, 17.5, 18.5):
            self.assertIn(f"{L:g}", out)
        self.assertIn("2.11", out)

    def test_card_with_unknown_opponent_tells_how_to_fix(self):
        code, out, _ = run_cli("card", FAV_B, "Totally Unknown Person", "--date", "2026-11-14", "--no-log")
        self.assertIn("--results2", out)
        self.assertEqual(code, 0)

    def test_card_old_date_warns_not_honest_backtest(self):
        code, out, _ = run_cli("card", FAV_A, FAV_B, "--date", "2023-01-02", "--no-log")
        self.assertIn("не чесна перевірка", out)

    def test_card_far_future_warns_database_is_old(self):
        code, out, _ = run_cli("card", FAV_A, FAV_B, "--date", "2026-11-14", "--no-log")
        self.assertIn("База закінчується", out)


class CpRunPolling(TmpCase):
    def test_polls_until_finished_and_remembers_run_id(self):
        states = iter(["RUNNING", "RUNNING", "SUCCEEDED"])

        def h(url, data, headers):
            if "/runs" in url and data is not None:
                return {"data": {"id": "run9", "status": "READY"}}
            if "actor-runs/run9" in url:
                return {"data": {"id": "run9", "status": next(states), "defaultDatasetId": "d", "usageTotalUsd": 0.02}}
            raise AssertionError(url)
        with FakeNet(h) as net:
            run = apify._cp_run({"x": 1}, "TOK", 0.5, wait_min=5, quiet=True)
        self.assertEqual(run["status"], "SUCCEEDED")
        self.assertEqual(open(apify.CP_LAST_RUN).read(), "run9")
        self.assertEqual(len(net.calls), 4)

    def test_missing_run_id_exits(self):
        with FakeNet(lambda *a: {"data": {}}):
            with self.assertRaises(SystemExit):
                apify._cp_run({}, "TOK", 0.5, quiet=True)

    def test_backfill_run_still_running_exits_with_hint(self):
        open(apify.TOKEN_FILE, "w").write("tok")
        with FakeNet(lambda *a: {"data": {"status": "RUNNING"}}):
            code, _, err = run_cli("backfill", "--run", "abc")
        self.assertNotEqual(code, 0)
        self.assertIn("ще йде", err)

    def test_cp_items_paginates(self):
        pages = {0: [{"i": n} for n in range(5000)], 5000: [{"i": 5000}]}

        def h(url, *a):
            off = int(re.search(r"offset=(\d+)", url).group(1))
            return pages.get(off, [])
        with FakeNet(h) as net:
            items = apify._cp_items("d1", "TOK")
        self.assertEqual(len(items), 5001)
        self.assertEqual(len(net.calls), 2)


if __name__ == "__main__":
    unittest.main()

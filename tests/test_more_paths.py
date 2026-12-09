"""Зіставлення тезок (core_resolve_fs), друк картки, опитування запуску Apify."""
import re, unittest
from unittest import mock

from helpers import FAV_A, FAV_B, ModelCase, TmpCase, run_cli
from netfake import FakeNet
from itfbot.core.match import _core_index, core_ctx, core_match, core_print, core_resolve_any, core_resolve_fs
from itfbot.integrations.flashscore import swap_order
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

    def test_record_merged_in_build_resolves_to_full_name(self):
        """Скорочений запис злито в build (model.json core.merged): розклад з «Mediorreal A. V.» знаходить повне ім'я,
        а не «немає в базі»; ціль, якої в моделі немає, не підставляється."""
        ctx = fake_ctx({"Valentina Mediorreal Arias": (55, 9990)})
        self.assertEqual(core_resolve_fs("Mediorreal A. V.", ctx)[1], "none")                    # без карти
        ctx["merged"] = {"mediorreal a. v.": "Valentina Mediorreal Arias", "ghost g.": "Gone Ghost"}
        self.assertEqual(core_resolve_fs("Mediorreal A. V.", ctx), ("Valentina Mediorreal Arias", "ok"))
        self.assertEqual(core_resolve_any("Mediorreal A. V.", ctx)[:2], ("Valentina Mediorreal Arias", "ok"))
        self.assertEqual(core_resolve_fs("Ghost G.", ctx)[1], "none")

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

    def test_slug_picks_namesake(self):
        """T-023: slug гравчині з розкладу Apify вибирає серед тезок, а не досвід чи свіжість."""
        ctx = fake_ctx({"Astra Sharma": (60, 9990), "Ankita Sharma": (5, 9990), "Annabelle Xu": (20, 9990),
                        "Alice Xu": (20, 9990), "Ji Lee": (20, 9990), "Jin A Lee": (20, 9990)})
        self.assertEqual(core_resolve_fs("Sharma A.", ctx), ("Astra Sharma", "heur"))            # без slug — як раніше
        self.assertEqual(core_resolve_fs("Sharma A.", ctx, "sharma-ankita"), ("Ankita Sharma", "ok"))
        self.assertEqual(core_resolve_fs("Sharma A.", ctx, "sharma-anandita"), ("Sharma A.", "none"))   # іншої в базі немає
        self.assertEqual(core_resolve_fs("Xu A.", ctx, "xu-annabele"), ("Annabelle Xu", "ok"))   # інше написання
        self.assertEqual(core_resolve_fs("Lee J.", ctx, "lee-ji-eun"), ("Ji Lee", "heur"))        # лише вкладення слів
        self.assertEqual(core_resolve_fs("Sharma A.", ctx, "sharma"), ("Astra Sharma", "heur"))  # slug з одного слова не діє

    def test_slug_does_not_override_single_candidate(self):
        """Одна тезка: розбіжність slug — інше написання чи зміна прізвища ('Bednarz Z.' зі slug 'kolonus-zuzanna')."""
        ctx = fake_ctx({"Zuzanna Bednarz": (30, 9990)})
        self.assertEqual(core_resolve_fs("Bednarz Z.", ctx, "kolonus-zuzanna"), ("Zuzanna Bednarz", "ok"))

    def test_slug_shorter_than_database_name_is_weak_match(self):
        """Слова slug входять в ім'я бази (у базі друге прізвище): слабкий збіг, а не «немає в базі»."""
        ctx = fake_ctx({"Julia Konishi Camargo Silva": (25, 9990), "Joana Silva": (25, 9990)})
        self.assertEqual(core_resolve_fs("Silva J.", ctx, "konishi-silva-julia"), ("Julia Konishi Camargo Silva", "heur"))

    def test_slug_with_initial_or_extra_base_initial(self):
        """Slug з однією літерою ('lee-j') нічого не вирішує; зайвий ініціал у базі ('Jin A Lee' при 'lee-jin') — слабкий збіг."""
        ctx = fake_ctx({"Ji Lee": (20, 9990), "Jin Lee": (20, 9990)})
        self.assertEqual(core_resolve_fs("Lee J.", ctx, "lee-j"), core_resolve_fs("Lee J.", ctx))
        ctx = fake_ctx({"Jin A Lee": (20, 9990), "Joy Lee": (20, 9990)})
        self.assertEqual(core_resolve_fs("Lee J.", ctx, "lee-jin"), ("Jin A Lee", "heur"))

    def test_reversed_full_name_takes_main_identity(self):
        """'Mushika Mio' (4 матчі) і 'Mio Mushika' (214) — одна гравчиня: береться та, під якою більше історії."""
        ctx = fake_ctx({"Mio Mushika": (214, 9990), "Mushika Mio": (4, 9990), "Yui Ohwaki": (53, 9990)})
        self.assertEqual(core_resolve_fs("Mushika Mio", ctx), ("Mio Mushika", "ok"))
        self.assertEqual(core_resolve_fs("Mio Mushika", ctx), ("Mio Mushika", "ok"))
        self.assertEqual(core_resolve_fs("Ohwaki Yui", ctx), ("Yui Ohwaki", "ok"))          # у базі лише інший порядок
        self.assertEqual(core_resolve_any("Mushika Mio", ctx)[:2], ("Mio Mushika", "ok"))     # card, analyze, pos

    def test_reversed_name_edge_cases(self):
        ctx = fake_ctx({"Hu Yahui": (4, 9990), "Yahui Hu": (4, 9990), "Anastasiya Konstantinovna Soboleva": (35, 9990),
                        "Konstantinovna Soboleva Anastasiya": (3, 9990), "Mio Mushika": (214, 9990)})
        self.assertEqual(core_resolve_fs("Hu Yahui", ctx), ("Hu Yahui", "ok"))                # порівну — не чіпаємо
        self.assertEqual(core_resolve_fs("Konstantinovna Soboleva Anastasiya", ctx)[0], "Anastasiya Konstantinovna Soboleva")
        self.assertEqual(core_resolve_fs("Soboleva Anastasiya Konstantinovna", ctx)[0], "Anastasiya Konstantinovna Soboleva")
        self.assertEqual(swap_order("Mushika M.", ctx["low"], ctx["elo"].n), None)             # скорочене — не поворот

    def test_slug_ignores_shortened_record(self):
        """Скорочений запис бази ('Bednarz Z.' з імпорту) не робить тезку другою, і slug ним не перевіряється."""
        ctx = fake_ctx({"Zuzanna Bednarz": (30, 9990), "Bednarz Z.": (3, 9990)})
        self.assertEqual(core_resolve_fs("Bednarz Z.", ctx, "kolonus-zuzanna"), core_resolve_fs("Bednarz Z.", ctx))
        self.assertEqual(core_resolve_fs("Bednarz Z.", ctx, "bednarz-zuzanna"), ("Zuzanna Bednarz", "ok"))  # підтвердження
        ctx = fake_ctx({"Astra Sharma": (60, 9990), "Ankita Sharma": (5, 9990), "Sharma A.": (4, 9990)})
        self.assertEqual(core_resolve_fs("Sharma A.", ctx, "sharma-ankita"), ("Ankita Sharma", "ok"))
        # жодна повна тезка не підходить: лишається скорочений запис, куди імпорт і писав нерозпізнану гравчиню
        self.assertEqual(core_resolve_fs("Sharma A.", ctx, "sharma-anandita"), ("Sharma A.", "heur"))
        ctx = fake_ctx({"Astra Sharma": (60, 9990), "Ankita Sharma": (5, 9990)})
        self.assertEqual(core_resolve_fs("Sharma A.", ctx, "sharma-anandita"), ("Sharma A.", "none"))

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


class ActorRunPolling(TmpCase):
    def test_polls_until_finished_and_remembers_run_id(self):
        states = iter(["RUNNING", "RUNNING", "SUCCEEDED"])

        def h(url, data, headers):
            if "/runs" in url and data is not None:
                return {"data": {"id": "run9", "status": "READY"}}
            if "actor-runs/run9" in url:
                return {"data": {"id": "run9", "status": next(states), "defaultDatasetId": "d", "usageTotalUsd": 0.02}}
            raise AssertionError(url)
        with FakeNet(h) as net:
            run = apify._actor_run("some~actor", {"x": 1}, "TOK", 0.5, wait_min=5, quiet=True)
        self.assertEqual(run["status"], "SUCCEEDED")
        self.assertEqual(open(apify.LAST_RUN).read(), "run9")
        self.assertEqual(len(net.calls), 4)

    def test_poll_failure_and_timeout_name_the_run_and_warn_about_billing(self):
        def h(url, data, headers):
            if "/runs" in url and data is not None:
                return {"data": {"id": "run77", "status": "RUNNING"}}
            raise TimeoutError("timed out")
        with FakeNet(h), mock.patch("time.sleep"), self.assertRaises(SystemExit) as cm:
            apify._actor_run("some~actor", {}, "TOK", 0.5, wait_min=5, quiet=True)
        msg = str(cm.exception)
        self.assertIn("run77", msg)
        self.assertIn("тарифікуватись", msg)
        self.assertNotIn("TOK", msg.replace("TOKEN", ""))
        with FakeNet(lambda *a: {"data": {"id": "run78", "status": "RUNNING"}}), mock.patch("time.sleep"),                 self.assertRaises(SystemExit) as cm:
            apify._actor_run("some~actor", {}, "TOK", 0.5, wait_min=-1, quiet=True)
        self.assertIn("run78", str(cm.exception))
        self.assertIn("тарифікуватись", str(cm.exception))

    def test_run_sync_warns_when_result_limit_reached(self):
        import contextlib, io
        err = io.StringIO()
        with FakeNet(lambda *a: [{"i": 1}, {"i": 2}]), contextlib.redirect_stderr(err):
            self.assertEqual(len(apify._apify_run({"maxResults": 2}, "TOK", 1.0)), 2)
            self.assertIn("maxResults=2", err.getvalue())
            err.truncate(0)
            apify._apify_run({"maxResults": 3}, "TOK", 1.0)
        self.assertEqual(err.getvalue(), "")

    def test_token_file_utf16_is_decoded(self):
        old = apify.TOKEN_FILE
        apify.TOKEN_FILE = self.path("tok16")
        try:
            with open(apify.TOKEN_FILE, "wb") as f:
                f.write(("abc123" + chr(13) + chr(10)).encode("utf-16"))
            with mock.patch.dict("os.environ", {"APIFY_TOKEN": ""}):
                self.assertEqual(apify._apify_token(), "abc123")
        finally:
            apify.TOKEN_FILE = old

    def test_missing_run_id_exits(self):
        with FakeNet(lambda *a: {"data": {}}):
            with self.assertRaises(SystemExit):
                apify._actor_run("some~actor", {}, "TOK", 0.5, quiet=True)

    def test_actor_items_paginates(self):
        pages = {0: [{"i": n} for n in range(5000)], 5000: [{"i": 5000}]}

        def h(url, *a):
            off = int(re.search(r"offset=(\d+)", url).group(1))
            return pages.get(off, [])
        with FakeNet(h) as net:
            items = apify._actor_items("d1", "TOK")
        self.assertEqual(len(items), 5001)
        self.assertEqual(len(net.calls), 2)


if __name__ == "__main__":
    unittest.main()

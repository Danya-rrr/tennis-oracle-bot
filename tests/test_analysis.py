"""analysis.py: де-віг, аналітичне заключення (відмова за замовчуванням), свіжість кефів, суперечливі сигнали; фільтр застарілого розкладу; recheck скасовує сигнал."""
import datetime, json, os, time, unittest
from unittest import mock

from helpers import FAV_A, FAV_B, ModelCase, future_iso, run_cli
from netfake import FakeNet
from itfbot.analysis import (
    LEVEL_HAIRCUT, MAX_ODDS_AGE_S, MIN_EFF_SAMPLE, _z_one_sided, analyze_match, data_haircut, devig, render,
)
from itfbot.core import distributions as dist_mod
from itfbot.core.match import _core_index, core_ctx, core_match
from itfbot.integrations import oddspapi


class Devig(unittest.TestCase):
    def test_proportional_sums_to_one_and_margin(self):
        pa, pb, m = devig(1.5, 2.8, "proportional")
        self.assertAlmostEqual(pa + pb, 1.0)
        self.assertAlmostEqual(m, 1 / 1.5 + 1 / 2.8 - 1)
        self.assertAlmostEqual(pa, (1 / 1.5) / (1 / 1.5 + 1 / 2.8))

    def test_power_sums_to_one_and_gives_favourite_more_than_proportional(self):
        pa, pb, _ = devig(1.2, 5.0, "power")
        qa, qb, _ = devig(1.2, 5.0, "proportional")
        self.assertAlmostEqual(pa + pb, 1.0, places=9)
        self.assertGreater(pa, qa)                    # зсув фаворит-аутсайдер: аутсайдера пропорційний метод завищує
        self.assertLess(pb, qb)

    def test_fair_book_unchanged_and_symmetric(self):
        pa, pb, _ = devig(2.0, 2.0, "power")
        self.assertEqual((pa, pb), (0.5, 0.5))
        pa, pb, _ = devig(1.9, 1.9, "power")
        self.assertAlmostEqual(pa, 0.5)

    def test_invalid(self):
        for a, b in ((1.0, 2.0), (None, 2.0), (0.5, 2.0)):
            with self.assertRaises(ValueError):
                devig(a, b)

    def test_underround_handled(self):
        pa, pb, m = devig(2.2, 2.2, "power")
        self.assertLess(m, 0)
        self.assertAlmostEqual(pa + pb, 1.0, places=9)

    def test_z_grows_with_number_of_offers(self):
        self.assertAlmostEqual(_z_one_sided(1), 1.6449, places=3)
        self.assertLess(_z_one_sided(1), _z_one_sided(3))
        self.assertLess(_z_one_sided(3), _z_one_sided(10))


class PriorInAnalysis(ModelCase):
    """Пара з домішаним пріором слабкої: без ступенів за слабку, похибка — за ефективною вибіркою суміші."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        ctx = core_ctx()
        cls.ev = core_match(ctx, FAV_B, "Nobody Anywhere", "Hard", ctx["day"] + 1, False, "ok", "ok", None,
                            [("U", 17.5, 2.0)], 0.12, 1000.0, 0.5, 0.0)

    def test_dog_steps_are_skipped_only_when_prior_applied(self):
        self.assertEqual(data_haircut(80, 0, True), 0.0)
        self.assertEqual(data_haircut(80, 29, True), 0.0)
        self.assertEqual(data_haircut(5, 0, True), 0.06)                # поправка за невідому фаворитку лишається
        self.assertEqual(self.ev["dog_prior"], "dog-2026-12-05")
        plain = dict(self.ev, dog_prior=None, no_prior=None)
        for level, base in ((25, 0.0), (75, LEVEL_HAIRCUT), (None, LEVEL_HAIRCUT)):
            used = analyze_match(self.ev, odds_age_s=60, level=level)
            old = analyze_match(plain, odds_age_s=60, level=level)
            self.assertAlmostEqual(used["assumptions"]["haircut"], base, msg=level)
            self.assertAlmostEqual(used["assumptions"]["haircut_no_prior"], base + 0.10, msg=level)
            self.assertAlmostEqual(old["assumptions"]["haircut"], base + 0.10, msg=level)
            self.assertIsNone(old["assumptions"]["haircut_no_prior"])
            m = used["markets"][0]
            self.assertAlmostEqual(m["p_win_adjusted"], min(m["p_adjusted_with_prior"], m["p_adjusted_no_prior"]))
            self.assertEqual(m["p_source"], "no_prior" if m["p_adjusted_no_prior"] < m["p_adjusted_with_prior"] else "prior")
        self.assertIn("суворішу з двох оцінок", render(used))
        self.assertIn("взято оцінку", render(used))
        self.assertNotIn("пріор", render(old).replace("пріоритет", ""))

    def test_sampling_error_uses_effective_sample(self):
        # імовірність задана вручну: поріг кефа тоді визначає саме похибка вибірки, а не поріг двигуна
        ev = dict(self.ev, bets=[dict(self.ev["bets"][0], p=0.6, pl=0.6, pp=0.0, need=2.09)], lines=[(17.5, 0.6, 0.6, 2.09)],
                  no_prior=None)
        big = dict(ev, mk=dict(ev["mk"], n=5000.0, n_eff=5000.0))
        small = dict(ev, mk=dict(ev["mk"], n=5000.0, n_eff=MIN_EFF_SAMPLE - 50.0))
        a, b = (analyze_match(e, odds_age_s=60, level=25) for e in (big, small))
        x, y = a["markets"][0], b["markets"][0]
        n, z, p = MIN_EFF_SAMPLE - 50.0, b["assumptions"]["z"], y["p_win_adjusted"]
        self.assertAlmostEqual(y["p_win_lower"], max(p - z * (p * (1 - p) / n) ** 0.5, 0.0))
        self.assertLess(y["p_win_lower"], x["p_win_lower"])
        self.assertGreater(y["min_odds_to_bet"], x["min_odds_to_bet"])
        self.assertGreater(b["alternative_lines"][-1]["min_odds_to_bet"], a["alternative_lines"][-1]["min_odds_to_bet"])
        self.assertEqual(b["reliability"]["level"], "недостатня")
        self.assertIn("ефективна вибірка суміші з пріором мала (≈100)", b["reliability"]["reasons"])
        self.assertEqual((b["model"]["effective_sample"], b["model"]["similar_matches"]), (100.0, 5000.0))
        self.assertEqual((b["model"]["score"], b["model"]["engine_verdict"]), (a["model"]["score"], a["model"]["engine_verdict"]))
        self.assertIn("ефективна вибірка ≈100", render(b))


class AnalyzeMatch(ModelCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.ctx = core_ctx()
        _core_index(cls.ctx)

    def ev(self, quoted, **kw):
        return core_match(self.ctx, FAV_A, FAV_B, "Hard", self.ctx["day"] + 1, False, "ok", "ok", None, quoted, 0.12, 1000.0,
                          kw.get("min_share", 0.5), kw.get("min_score", 0.0))

    def test_no_odds_age_means_no_bet(self):
        a = analyze_match(self.ev([("U", 18.5, 5.0)]), odds_age_s=None)
        self.assertEqual(a["decision"], "NO_BET")
        self.assertTrue(any("невідомо, коли отримано кефи" in g for g in a["match_level_reasons"]))

    def test_stale_odds_block_bet(self):
        a = analyze_match(self.ev([("U", 18.5, 5.0)]), odds_age_s=MAX_ODDS_AGE_S + 60)
        self.assertEqual(a["decision"], "NO_BET")
        self.assertTrue(any("застаріли" in g for g in a["match_level_reasons"]))

    def test_started_or_imminent_match_blocks_bet(self):
        now = time.time()
        self.assertEqual(analyze_match(self.ev([("U", 18.5, 5.0)]), odds_age_s=60, start_ts=now - 3600, now=now)["decision"], "NO_BET")
        self.assertEqual(analyze_match(self.ev([("U", 18.5, 5.0)]), odds_age_s=60, start_ts=now + 120, now=now)["decision"], "NO_BET")

    def test_low_odds_have_no_edge_and_explain_why(self):
        a = analyze_match(self.ev([("U", 18.5, 1.05)]), odds_age_s=60)
        m = a["markets"][0]
        self.assertEqual((a["decision"], m["decision"]), ("NO_BET", "NO_BET"))
        self.assertLess(m["ev"], 0.10)
        self.assertTrue(any("поріг" in r for r in m["reasons"]))

    def test_probabilities_add_up_and_integer_line_has_push(self):
        a = analyze_match(self.ev([("U", 16.0, 2.0), ("U", 16.5, 2.0)]), odds_age_s=60)
        x16, x165 = a["markets"]
        for x in (x16, x165):
            self.assertAlmostEqual(x["p_win"] + x["p_push"] + x["p_loss"], 1.0, places=9)
        self.assertGreater(x16["p_push"], 0.0)
        self.assertEqual(x165["p_push"], 0.0)

    def test_lower_bound_below_point_ev_and_stricter_with_more_offers(self):
        one = analyze_match(self.ev([("U", 17.5, 2.0)]), odds_age_s=60)["markets"][0]
        many = analyze_match(self.ev([("U", 17.5, 2.0), ("U", 16.5, 2.0), ("U", 15.5, 2.0), ("U", 18.5, 2.0)]), odds_age_s=60)["markets"][0]
        self.assertLessEqual(one["ev_lower_bound"], one["ev"] + 1e-12)
        self.assertLess(many["ev_lower_bound"], one["ev_lower_bound"])

    def test_incomplete_player_data_lowers_the_lower_bound(self):
        known = analyze_match(self.ev([("U", 17.5, 2.0)]), odds_age_s=60, level=15)
        with mock.patch.object(dist_mod, "DOG_PRIOR", False):          # ступені за слабку діють лише там, де пріора немає
            ctx = core_ctx()
        _core_index(ctx)
        ev2 = core_match(ctx, FAV_B, "Nobody Anywhere", "Hard", self.ctx["day"] + 1, False, "ok", "ok", None, [("U", 17.5, 2.0)], 0.12, 1000.0, 0.0, 0.0)
        unknown = analyze_match(ev2, odds_age_s=60, level=15)
        self.assertEqual(known["assumptions"]["haircut"], 0.0)
        self.assertGreater(unknown["assumptions"]["haircut"], 0.0)
        # той самий ринок і кеф, але поправка робить нижню межу меншою за точкову на величину поправки·eff
        m = unknown["markets"][0]
        self.assertLess(m["ev_lower_bound"], m["ev"] - unknown["assumptions"]["haircut"] * 2.0 * 0.88 * 0.99)

    def test_high_level_and_unknown_level_get_haircut_w15_does_not(self):
        e = self.ev([("U", 17.5, 2.0)])
        h = lambda lvl: analyze_match(e, odds_age_s=60, level=lvl)["assumptions"]["haircut"]
        self.assertEqual(h(15), 0.0)
        self.assertGreater(h(75), 0.0)
        self.assertEqual(h(None), h(75))
        lb = lambda lvl: analyze_match(e, odds_age_s=60, level=lvl)["markets"][0]["ev_lower_bound"]
        self.assertLess(lb(75), lb(15))

    def test_at_most_one_bet_per_match(self):
        a = analyze_match(self.ev([("U", 18.5, 6.0), ("U", 17.5, 6.0), ("U", 16.5, 6.0)]), odds_age_s=60)
        self.assertLessEqual(sum(1 for x in a["markets"] if x["decision"] == "BET"), 1)

    def test_bet_has_stake_within_caps_and_positive_lower_bound(self):
        a = analyze_match(self.ev([("U", 18.5, 6.0), ("H", 6.5, 6.0)]), odds_age_s=60)
        if a["decision"] == "BET":
            self.assertLessEqual(a["stake"], 0.02 * 1000 + 1e-9)
            self.assertGreater(a["chosen"]["ev_lower_bound"], 0)
        else:
            self.assertIsNone(a["stake"])

    def test_unknown_opponent_never_bet(self):
        ev = core_match(self.ctx, FAV_B, "Nobody Anywhere", "Hard", self.ctx["day"] + 1, False, "ok", "new", None, [("U", 18.5, 9.0)], 0.12, 1000.0, 0.0, 0.0)
        a = analyze_match(ev, odds_age_s=60)
        self.assertEqual(a["decision"], "NO_BET")
        self.assertIn(a["reliability"]["level"], ("недостатня", "низька"))

    def test_conflict_with_prior_signal_reported(self):
        ev = self.ev([("U", 18.5, 9.0)])
        a = analyze_match(ev, odds_age_s=60, prior=[{"verdict": "СТАВКА", "best_kind": "H", "best_key": "8.5", "best": "фора −8.5", "best_odds": "2", "run_ts": "x"}])
        if a["decision"] == "BET":
            self.assertTrue(a["conflicts"])

    def test_render_and_json_serialisable(self):
        a = analyze_match(self.ev([("U", 17.5, 2.0)]), odds_age_s=60)
        self.assertIn("ВИСНОВОК", render(a))
        json.dumps(a, default=str)

    def test_no_quotes_yields_no_bet_and_alternatives(self):
        a = analyze_match(self.ev([]), odds_age_s=None)
        self.assertEqual(a["decision"], "NO_BET")
        self.assertTrue(a["alternative_lines"])
        self.assertIn("ставки немає", render(a))


class AnalyzeCli(ModelCase):
    def test_cli_json_and_no_side_effects(self):
        before = set(os.listdir(self.tmp))
        code, out, err = run_cli("analyze", FAV_A, FAV_B, "--surface", "Hard", "--lines", "16.5=1.9", "--odds-age-min", "1", "--json")
        self.assertEqual(code, 0, err)
        d = json.loads(out)
        self.assertEqual(d["favourite"], FAV_B)
        self.assertIn(d["decision"], ("BET", "NO_BET"))
        self.assertEqual(set(os.listdir(self.tmp)), before)                       # спостереження: журналів не створено

    def test_cli_without_odds_age_never_recommends(self):
        code, out, _ = run_cli("analyze", FAV_A, FAV_B, "--lines", "18.5=9.0")
        self.assertIn("ставки немає", out)

    def test_cli_input_errors(self):
        self.assertNotEqual(run_cli("analyze", FAV_A, FAV_A)[0], 0)
        self.assertNotEqual(run_cli("analyze", FAV_A, FAV_B, "--date", "bad")[0], 0)
        self.assertNotEqual(run_cli("analyze", FAV_A, FAV_B, "--start", "bad")[0], 0)


class StaleSchedule(ModelCase):
    def item(self, **kw):
        base = {"tour": "ITF Women", "tournament": "W15 X", "status": "scheduled", "homePlayer": "Blinkova A.", "awayPlayer": "Heddar H.",
                "startTime": future_iso(), "isDoubles": False}
        base.update(kw)
        return base

    def test_live_and_long_past_are_skipped_but_delayed_match_is_kept(self):
        fmt = "%Y-%m-%dT%H:%M:%S"
        old = time.strftime(fmt, time.gmtime(time.time() - 3 * 86400))
        delayed = time.strftime(fmt, time.gmtime(time.time() - 2 * 3600))
        p = self.path("s.json")
        json.dump([self.item(startTime=old), self.item(status="live"), self.item(startTime=delayed), self.item()], open(p, "w"))
        code, out, _ = run_cli("core", p, "--no-log", "--min-share", "0.5", "--min-score", "0")
        self.assertEqual(code, 0)
        self.assertIn("'вже стартували або розклад застарів': 2", out)
        self.assertIn("'усього': 4", out)


class RecheckCancelsSignal(ModelCase):
    def test_morning_bet_is_rechecked_and_cancelled_when_odds_fall(self):
        open(self.path(".oddspapi_key"), "w").write("K")
        day = datetime.date.today().toordinal()
        w = {"fid": "F1", "p1": "Hind Heddar", "p2": "Anna Blinkova", "fday": day, "swap": False, "h": "Heddar H.", "w": "Blinkova A.",
             "n1": FAV_B, "n2": FAV_A, "s1": "ok", "s2": "ok", "q": False, "surf": "Hard", "day": day, "start": time.time() + 3600,
             "when": "x", "t": "W15", "score": 70.0, "best": True, "book": "superbet.pl", "lines": {"18.5": 3.5}, "checked": "", "rechecked": ""}
        oddspapi._op_watch_save([w], {})

        def h(url, *a):
            if "/markets" in url:
                return [{"marketId": 500, "marketName": "Total Games", "period": "result", "handicap": "18.5",
                         "outcomes": [{"outcomeId": 10, "outcomeName": "Over"}, {"outcomeId": 11, "outcomeName": "Under"}]}]
            pr = lambda p: {"players": {"0": {"price": p, "active": True}}}
            return {"bookmakerOdds": {"superbet.pl": {"markets": {"500": {"outcomes": {"10": pr(3.0), "11": pr(1.15)}}}}}}
        with FakeNet(h):
            code, out, err = run_cli("recheck", "--min-share", "0.5", "--min-score", "0")
        self.assertEqual(code, 0, err)
        self.assertIn("СИГНАЛ СКАСОВАНО", out)
        self.assertFalse(oddspapi._op_watch_load()["F1"]["best"])


if __name__ == "__main__":
    unittest.main()


class DataHaircut(unittest.TestCase):
    def test_graded_by_weaker_players_match_count(self):
        from itfbot.analysis import data_haircut
        self.assertEqual(data_haircut(80, 0), 0.10)
        self.assertEqual(data_haircut(80, 2), 0.10)
        self.assertEqual(data_haircut(80, 3), 0.03)
        self.assertEqual(data_haircut(80, 29), 0.03)
        self.assertEqual(data_haircut(80, 30), 0.0)
        self.assertEqual(data_haircut(5, 200), 0.06)               # невідома фаворитка
        self.assertEqual(data_haircut(5, 0), 0.10)                  # береться більша з двох

    def test_monotone_in_data(self):
        from itfbot.analysis import data_haircut
        hs = [data_haircut(80, n) for n in range(0, 60)]
        self.assertTrue(all(a >= b for a, b in zip(hs, hs[1:])))


class RichAnalysis(ModelCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.ctx = core_ctx()
        _core_index(cls.ctx)

    def ev(self, quoted, odds12=None):
        return core_match(self.ctx, FAV_A, FAV_B, "Hard", self.ctx["day"] + 1, False, "ok", "ok", odds12, quoted, 0.12, 1000.0, 0.5, 0.0)

    def test_min_odds_to_bet_satisfies_both_thresholds_exactly(self):
        from itfbot.config import CORE_MIN_EDGE
        a = analyze_match(self.ev([("U", 17.5, 2.0)]), odds_age_s=60, level=25)
        m = a["markets"][0]
        tax, z, n = 0.12, a["assumptions"]["z"], a["model"]["effective_sample"]
        p = m["p_win_adjusted"]
        p_low = max(p - z * (p * (1 - p) / max(n, 1)) ** 0.5, 0)
        o = m["min_odds_to_bet"]
        ev_at = lambda pr, odds: pr * odds * (1 - tax) + m["p_push"] * (1 - tax) - 1
        self.assertGreaterEqual(ev_at(p, o), CORE_MIN_EDGE - 1e-9)
        self.assertGreaterEqual(ev_at(p_low, o), -1e-9)
        # трохи нижче порога хоча б одна умова ламається
        self.assertTrue(ev_at(p, o * 0.995) < CORE_MIN_EDGE or ev_at(p_low, o * 0.995) < 0)

    def test_winner_market_demargined_both_ways(self):
        a = analyze_match(self.ev([("U", 17.5, 2.0)], odds12=(7.0, 1.10)), odds_age_s=60, level=25)
        w = a["winner_market"]
        self.assertAlmostEqual(w["margin"], 1 / 7.0 + 1 / 1.10 - 1)
        self.assertGreater(w["fav_p_power"], w["fav_p_proportional"])
        self.assertIn("Ринок на перемогу", render(a))
        self.assertIsNone(analyze_match(self.ev([("U", 17.5, 2.0)]), odds_age_s=60, level=25)["winner_market"])

    def test_over_quote_gives_no_vig_market_probability_and_flag_is_consistent(self):
        from itfbot.analysis import MARKET_GAP_PP, parse_over
        self.assertEqual(parse_over("16.5=1.8 15,5=1.6"), {16.5: 1.8, 15.5: 1.6})
        a = analyze_match(self.ev([("U", 17.5, 2.0)]), odds_age_s=60, level=25, over={17.5: 1.25})
        m = a["markets"][0]
        mv = m["market_view"]
        pu, po, margin = devig(2.0, 1.25, "power")
        self.assertAlmostEqual(mv["market_p"], pu)
        self.assertAlmostEqual(mv["margin"], margin)
        self.assertAlmostEqual(mv["gap_pp"], m["p_win_adjusted"] - pu)
        flagged = any("оптимістичніша за ринок" in r for r in m["reasons"])
        self.assertEqual(flagged, mv["gap_pp"] > MARKET_GAP_PP)
        self.assertIsNone(analyze_match(self.ev([("U", 17.5, 2.0)]), odds_age_s=60, level=25)["markets"][0]["market_view"])

    def test_market_disagreement_blocks_bet(self):
        a = analyze_match(self.ev([("U", 17.5, 9.0)]), odds_age_s=60, level=25, over={17.5: 1.02})
        self.assertEqual(a["decision"], "NO_BET")

    def test_invalidation_has_numbers_and_alternative_lines_have_bet_threshold(self):
        a = analyze_match(self.ev([("U", 17.5, 2.0)]), odds_age_s=120, start_ts=time.time() + 3600, level=25)
        txt = " ".join(a["invalidation"])
        self.assertIn("опустився нижче", txt)
        self.assertIn("хв", txt)
        self.assertTrue(any(l.get("min_odds_to_bet") for l in a["alternative_lines"]))
        self.assertTrue(all(l["min_odds_to_bet"] >= l["min_odds"] - 1e-9 for l in a["alternative_lines"] if l.get("min_odds_to_bet")))

    def test_cli_over_and_odds_flags(self):
        code, out, err = run_cli("analyze", FAV_A, FAV_B, "--surface", "Hard", "--lines", "17.5=2.0", "--over", "17.5=1.7", "--odds1", "7.0", "--odds2", "1.1",
                                 "--odds-age-min", "1", "--level", "25")
        self.assertEqual(code, 0, err)
        self.assertIn("Ринок на перемогу", out)
        self.assertIn("ринок без маржі", out)
        self.assertNotEqual(run_cli("analyze", FAV_A, FAV_B, "--over", "bad")[0], 0)

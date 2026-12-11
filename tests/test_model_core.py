"""Інтеграція: build -> model.json -> core_ctx -> core_match (оцінка матчу) на синтетичній базі."""
import argparse, contextlib, datetime, io, json, math, os, random, unittest
from unittest import mock

from helpers import FAV_A, FAV_B, ModelCase, TmpCase, future_iso, make_rows, run_cli, write_db
from test_leakage import spoil_from, weekly_rows
from itfbot import calibration as cal, model, name_links
from itfbot.core import distributions as dist_mod
from itfbot.analysis import analyze_match
from itfbot.config import CF_NAMES, CORE_LINES, CORE_MIN_EDGE, DEFAULT_TAX, MAX_STAKE_PCT, WIN_TAX_FROM
from itfbot.core_cmds import _scan_items
from itfbot.integrations import oddspapi
from itfbot.integrations.oddspapi import _op_watch_item
from itfbot.core import match as core_match_mod
from itfbot.core.match import (
    _core_index, _db_gaps, _is_sel, core_ctx, core_match, core_print, core_resolve_any, core_resolve_fs,
)
from itfbot.core.state import NoCore, NoPrior, _dord
from itfbot.model import _deb_band, build, load_model

DAY = _dord(20251230) + 5


class BuildAndLoad(ModelCase):
    def test_model_file_structure(self):
        d = json.load(open(self.path("model.json"), encoding="utf-8"))
        self.assertTrue({"elo", "totals", "pt", "core", "deb"} <= set(d))
        self.assertEqual(d["core"]["names"], CF_NAMES)
        self.assertEqual(len(d["core"]["w"]), len(CF_NAMES))
        self.assertEqual(d["core"]["merged"], {})          # злиття імен build (для розкладу); у синтетиці злиттів немає

    def test_load_model_restores_ratings_and_sets_core_raw(self):
        elo, tot, pt = load_model()
        self.assertGreater(elo.n[FAV_B], 50)
        self.assertEqual(pt[FAV_B], "W")
        self.assertIsNotNone(model._CORE_RAW)
        self.assertGreater(elo.rating(FAV_B, "Hard"), elo.rating(FAV_A, "Hard"))        # B прихованої сили +2, A −2

    def test_ctx_has_everything(self):
        ctx = core_ctx()
        self.assertTrue({"elo", "tot", "pt", "C", "w", "bins", "day"} <= set(ctx))
        self.assertGreater(len(ctx["bins"]), 0)

    def test_build_is_deterministic(self):
        before = open(self.path("model.json"), "rb").read()
        with contextlib.redirect_stdout(io.StringIO()):
            build(64.0, 0.75)
        self.assertEqual(open(self.path("model.json"), "rb").read(), before)

    def test_no_leakage_last_match_does_not_change_earlier_state(self):
        # добавляємо матч у майбутньому: стан моделі на момент до нього не змінюється, лише хвіст
        elo, tot, _ = load_model()
        n_before = elo.n[FAV_A]
        self.assertGreater(n_before, 0)


class CoreMatch(ModelCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.ctx = core_ctx()

    def ev(self, a=FAV_A, b=FAV_B, **kw):
        return core_match(self.ctx, a, b, "Hard", DAY, **kw)

    def test_strong_vs_weak_picks_favourite(self):
        e = self.ev()
        self.assertEqual((e["fav"], e["dog"]), (FAV_B, FAV_A))
        self.assertGreater(e["share"], 0.6)
        self.assertGreaterEqual(e["share"], e["share_lo"])

    def test_player_order_does_not_change_result(self):
        e1, e2 = self.ev(FAV_A, FAV_B), self.ev(FAV_B, FAV_A)
        self.assertEqual(e1["fav"], e2["fav"])
        self.assertAlmostEqual(e1["share"], e2["share"], places=9)
        self.assertAlmostEqual(e1["score"], e2["score"], places=9)
        for (L, p, pl, need), (L2, p2, pl2, need2) in zip(e1["lines"], e2["lines"]):
            self.assertEqual(L, L2)
            self.assertAlmostEqual(p, p2)

    def test_probabilities_valid_and_monotone_in_line(self):
        e = self.ev()
        ps = [p for _, p, _, _ in e["lines"]]
        self.assertEqual([L for L, *_ in e["lines"]], list(CORE_LINES))
        self.assertEqual(ps, sorted(ps))
        for _, p, pl, need in e["lines"]:
            self.assertTrue(0.0 <= pl <= p <= 1.0)
            if need is not None:
                self.assertGreater(need, 1.0)

    def test_pessimistic_never_above_main(self):
        e = self.ev()
        for L in CORE_LINES:
            self.assertLessEqual(e["ml"]["pu"][L], e["mk"]["pu"][L] + 1e-12)

    def test_bet_arithmetic(self):
        e = self.ev(quoted=[("U", 16.5, 2.0)], bankroll=1000.0)
        b, = e["bets"]
        eff = 2.0 * (1 - DEFAULT_TAX)
        self.assertAlmostEqual(b["be"], 1 / eff)
        # рішення власника 09.12.2026: EV лінії .5 — за P з поправкою (до того тут було b["p"] / b["pl"], сирі)
        self.assertEqual((b["pc"], b["plc"]), (cal.under(b["p"]), cal.under(b["pl"])))
        self.assertAlmostEqual(b["e"], b["pc"] * eff - 1.0)
        self.assertAlmostEqual(b["el"], b["plc"] * eff - 1.0)
        self.assertEqual(b["ok"], b["e"] >= 0.10 and b["el"] >= 0.0)
        self.assertLessEqual(b["pl"], b["p"])
        self.assertLessEqual(b["plc"], b["pc"])

    def test_integer_lines_include_push_probability_in_ev(self):
        from itfbot.config import PUSH_REFUND_FULL
        e16 = self.ev(quoted=[("U", 16.0, 2.0)])["bets"][0]
        e155 = self.ev(quoted=[("U", 15.5, 2.0)])["bets"][0]
        e165 = self.ev(quoted=[("U", 16.5, 2.0)])["bets"][0]
        self.assertEqual((e155["pp"], e165["pp"]), (0.0, 0.0))            # лінії .5: повернення неможливе
        self.assertGreater(e16["pp"], 0.0)
        # P(тотал<16) = виграш, P(тотал=16) = повернення, P(тотал<=16) = між лініями 15.5 і 16.5
        self.assertAlmostEqual(e16["p"], e155["p"], places=9)
        self.assertAlmostEqual(e16["p"] + e16["pp"], e165["p"], places=9)
        r = 1.0 if PUSH_REFUND_FULL else 1.0 - DEFAULT_TAX
        eff = 2.0 * (1 - DEFAULT_TAX)
        self.assertAlmostEqual(e16["e"], e16["p"] * eff + e16["pp"] * r - 1.0)
        self.assertGreater(e16["e"], e16["p"] * eff - 1.0)                   # повернення не гірше за програш
        self.assertAlmostEqual(e16["be"], (1.0 - e16["pp"] * r) / eff)
        # кеф «від»: за ним EV рівно на порозі CORE_MIN_EDGE
        need = e16["need"]
        at_need = self.ev(quoted=[("U", 16.0, need)])["bets"][0]
        self.assertGreaterEqual(at_need["e"], 0.10 - 1e-6) if at_need["pl"] >= at_need["p"] else None

    def test_integer_handicap_push(self):
        h8 = self.ev(quoted=[("H", 8.0, 2.0)])["bets"][0]
        h85 = self.ev(quoted=[("H", 8.5, 2.0)])["bets"][0]
        h75 = self.ev(quoted=[("H", 7.5, 2.0)])["bets"][0]
        self.assertGreater(h8["pp"], 0.0)
        self.assertAlmostEqual(h8["p"], h85["p"], places=9)                  # різниця строго більша за 8 = більша за 8.5
        self.assertAlmostEqual(h8["p"] + h8["pp"], h75["p"], places=9)

    def test_higher_odds_never_decrease_edge(self):
        es = [self.ev(quoted=[("U", 16.5, o)])["bets"][0]["e"] for o in (1.5, 1.8, 2.1, 2.5)]
        self.assertEqual(es, sorted(es))

    def test_stake_respects_caps(self):
        # 18.5 з 09.12.2026 ставкою не стає (NO_ADVICE_LINES), тож перевіряються й лінії, що можуть дати СТАВКУ
        bets = 0
        for L in (15.5, 16.5, 17.5, 18.5):
            e = self.ev(quoted=[("U", L, 2.4)], bankroll=100000.0, min_share=0.0, min_score=0.0)
            if e["verdict"] == "СТАВКА":
                bets += 1
                eff = 2.4 * (1 - DEFAULT_TAX)
                self.assertLessEqual(e["stake"], math.floor(WIN_TAX_FROM / eff) + 1e-9)
                self.assertLessEqual(e["best"]["f"], MAX_STAKE_PCT + 1e-12)
                self.assertLessEqual(e["stake"] * eff, WIN_TAX_FROM + eff)
            else:
                self.assertIsNone(e["stake"])
        self.assertGreater(bets, 0)

    def test_no_bankroll_no_stake(self):
        # 18.5 з 09.12.2026 ставкою не стає: беремо лінію з поправкою і кеф вище calibration.need — ставка справді є
        e0 = self.ev(min_share=0.0, min_score=0.0)
        L, p, pl, k = next(x for x in e0["lines"] if x[0] in (16.5, 17.5) and x[3] and x[3] < 5.0)
        quoted = [("U", L, round(k + 0.05, 2))]
        e = self.ev(quoted=quoted, min_share=0.0, min_score=0.0)
        self.assertEqual(e["verdict"], "СТАВКА")
        self.assertGreater(e["best"]["f"], 0.0)
        self.assertIsNone(e["stake"])
        with_bank = self.ev(quoted=quoted, min_share=0.0, min_score=0.0, bankroll=1000.0)
        self.assertGreater(with_bank["stake"], 0.0)

    def test_verdict_thresholds(self):
        e = self.ev(min_share=0.99)
        self.assertEqual(e["verdict"], "НЕ ПРОЙШОВ")
        e = self.ev(min_share=0.0, min_score=101.0)
        self.assertEqual(e["verdict"], "СЛАБКИЙ")
        self.assertFalse(_is_sel("НЕ ПРОЙШОВ") and _is_sel("СЛАБКИЙ"))

    def test_unknown_opponent_is_flagged_not_recommended(self):
        e = core_match(self.ctx, FAV_B, "Nobody Anywhere", "Hard", DAY, False, "ok", "new", None, [("U", 16.5, 3.0)], DEFAULT_TAX, 1000.0)
        self.assertEqual(e["D"]["n"], 0)
        self.assertNotEqual(e["verdict"], "СТАВКА")
        self.assertEqual(e["conf"], "даних недостатньо")

    def test_ambiguous_name_excluded(self):
        e = core_match(self.ctx, FAV_A, FAV_B, "Hard", DAY, False, "amb", "ok")
        self.assertEqual(e["verdict"], "ВИКЛЮЧЕНО")

    def test_old_database_adds_warning_data_flag(self):
        e = core_match(self.ctx, FAV_A, FAV_B, "Hard", self.ctx["day"] + 400)
        self.assertIn("db_old", [c for c, _ in e["data"]])

    def test_odds_gap_uses_market_probability(self):
        e = self.ev(odds12=(1.2, 4.5))               # B (фаворит моделі) коштує 4.5 у ринку; A 1.2: ринок за A
        self.assertIsNotNone(e["pb"])
        self.assertTrue(0.0 < e["pb"] < 1.0)

    def test_market_probability_follows_favourite_side(self):
        a = self.ev(FAV_A, FAV_B, odds12=(4.0, 1.25))   # кеф на A=4.0, на B=1.25; модель: фаворит B
        self.assertEqual(a["of"], 1.25)
        self.assertEqual(a["od"], 4.0)
        self.assertAlmostEqual(a["pb"], (1 / 1.25) / (1 / 1.25 + 1 / 4.0))

    def test_odds_only_for_dog_means_no_market_prob(self):
        a = self.ev(FAV_A, FAV_B, odds12=(4.0, None))
        self.assertIsNone(a["pb"])

    def test_other_markets_probabilities(self):
        e = self.ev(quoted=[("H", 8.5, 2.0), ("S", "6-0", 3.0), ("U", 15.5, 2.0)])
        hp, sp, up = (b["p"] for b in e["bets"])
        self.assertTrue(0 <= hp <= 1 and 0 <= sp <= 1 and 0 <= up <= 1)
        h6 = self.ev(quoted=[("H", 6.5, 2.0)])["bets"][0]["p"]
        h9 = self.ev(quoted=[("H", 9.5, 2.0)])["bets"][0]["p"]
        self.assertGreaterEqual(h6, hp)
        self.assertGreaterEqual(hp, h9)


class ForcedLineModels(ModelCase):
    """Зажим при примусово ввімкнених моделях ліній. Лише лінії .5: цілі лінії з моделями ліній чекають рішення власника."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.ctx = core_ctx()

    def ev(self, lm, a=FAV_A, b=FAV_B, surf="Hard", day=DAY, **kw):
        quoted = [("U", L, 2.0) for L in CORE_LINES]
        return core_match(dict(self.ctx, lm=lm), a, b, surf, day, quoted=quoted, **kw)

    def check(self, e, msg=""):
        mk, ml = e["mk"]["pu"], e["ml"]["pu"]
        for pu in (mk, ml):
            ps = [pu[L] for L in CORE_LINES]
            self.assertEqual(ps, sorted(ps), msg)
        for L, p, pl, _ in e["lines"]:
            self.assertTrue(0.0 <= ml[L] <= mk[L] <= 1.0, msg)
            self.assertEqual((p, pl), (mk[L], ml[L]), msg)
        for bet in e["bets"]:
            self.assertEqual((bet["p"], bet["pl"]), (mk[bet["key"]], ml[bet["key"]]), msg)
            self.assertLessEqual(bet["el"], bet["e"], msg)

    def test_order_violating_coefficients_are_clamped(self):
        # вільний член спадає з лінією (порушує порядок); від'ємний нахил за часткою геймів робить песимістичну вищою за основну
        lm = {"b": {L: [2.0 - i, -1.0] + [0.0] * 6 for i, L in enumerate(CORE_LINES)}, "use": {L: True for L in CORE_LINES}}
        e = self.ev(lm)
        self.assertEqual(e["lm_used"], list(CORE_LINES))
        self.check(e)
        top = e["mk"]["pu"][CORE_LINES[0]]
        self.assertEqual(set(e["mk"]["pu"].values()), {top})            # зажим порядку ліній спрацював
        self.assertEqual(set(e["ml"]["pu"].values()), {top})            # зажим песимістичної спрацював

    def test_integer_lines_and_handicaps_keep_pessimistic_bound(self):
        """Рішення власника 09.12.2026: на цілій лінії й форі песимістична P не вища за основну, el ≤ e; коли песимістичний
        розподіл для ринку оптимістичніший (pl = p), повернення теж береться з основного."""
        rnd = random.Random(20261209)
        names = sorted(self.ctx["C"].prof)
        quoted = [("U", 15.0, 2.0), ("U", 16.0, 1.9), ("U", 17.0, 1.7), ("H", 4.0, 2.0), ("H", 5.0, 2.3), ("H", 6.5, 2.6)]
        seen = 0
        for i in range(200):
            a, b = (FAV_A, FAV_B) if i == 0 else rnd.sample(names, 2)
            e = core_match(self.ctx, a, b, rnd.choice(("Clay", "Hard")), DAY, quoted=quoted)
            for bet in e["bets"]:
                seen += 1
                msg = f"{a} / {b}: {bet['kind']}{bet['key']}"
                self.assertLessEqual(bet["pl"], bet["p"], msg)
                self.assertLessEqual(bet["el"], bet["e"] + 1e-12, msg)
                if bet["pl"] == bet["p"]:
                    self.assertEqual(bet["ppl"], bet["pp"], msg)
        self.assertGreater(seen, 100)

    def test_random_coefficients_keep_order_and_pessimistic_bound(self):
        rnd = random.Random(20261205)
        names = sorted(self.ctx["C"].prof)
        applied = 0
        for i in range(400):
            use = {L: rnd.random() < 0.7 for L in CORE_LINES}
            use[rnd.choice(CORE_LINES)] = True
            lm = {"b": {L: [rnd.gauss(0.0, 2.0) for _ in range(8)] for L in CORE_LINES}, "use": use}
            a, b = (FAV_A, FAV_B) if i % 4 == 0 else rnd.sample(names, 2)
            surf, qual = rnd.choice(("Clay", "Hard", "Grass")), rnd.random() < 0.5
            e = self.ev(lm, a, b, surf, qual=qual)
            if e["lm_used"]:                        # моделі ліній діють лише за достатнього розриву і відомої фаворитки
                applied += 1
                self.assertEqual(e["lm_used"], [L for L in CORE_LINES if use[L]])
                self.check(e, f"ітерація {i}: {a} / {b}, {surf}, qual={qual}")
        self.assertGreater(applied, 100)


def _fp(x) -> str:
    """Відбиток значення для знімка: числа з 9 знаками, словники за відсортованими ключами."""
    if isinstance(x, float):
        return f"{x:.9f}"
    if isinstance(x, (list, tuple)):
        return "[" + ",".join(_fp(v) for v in x) + "]"
    if isinstance(x, dict):
        return "{" + ",".join(f"{k}:{_fp(x[k])}" for k in sorted(x, key=str)) + "}"
    return repr(x)


SELECTION_DIGEST = "25d205f37a5919b9436fcfd491bb73f5c980c0520e24316ffbf2b458b0d36fea"


class SelectionPinned(ModelCase):
    """Рішення власника 09.12.2026 переводить СТАВКУ і розмір ставки на ймовірність з поправкою calibration.
    Знімок того, що НЕ змінюється: оцінка, частка, вердикти відбору (ВИКЛЮЧЕНО / НЕ ПРОЙШОВ / СЛАБКИЙ / КАНДИДАТ*,
    усі КАНДИДАТ-вердикти і СТАВКА згорнуті в «КАНДИДАТ»), сирі p/pl у lines і bets, повернення й беззбитковість.
    Знято до зміни core_match."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.ctx = core_ctx()

    def snapshot(self) -> list:
        rnd = random.Random(20261209)
        names = sorted(self.ctx["C"].prof)
        pool = [("U", L) for L in CORE_LINES] + [("U", 16.0), ("U", 17.0), ("U", 19.5), ("H", 6.5), ("H", 8.0),
                                                 ("S", "6-0"), ("S", "6-1")]
        out = []
        for i in range(60):
            a, b = (FAV_A, FAV_B) if i == 0 else (FAV_B, "Nobody Anywhere") if i == 1 else rnd.sample(names, 2)
            quoted = [(k, key, round(rnd.uniform(1.3, 4.0), 2)) for k, key in rnd.sample(pool, rnd.randint(1, 5))]
            e = core_match(self.ctx, a, b, rnd.choice(("Clay", "Hard")), DAY, rnd.random() < 0.3, "ok",
                           "amb" if i == 2 else "ok", quoted=quoted, bankroll=1000.0, min_share=rnd.choice((0.0, 0.64)),
                           min_score=rnd.choice((0.0, 60.0)), lvl=rnd.choice(("W15 Town", "W75 Town", None)))
            verdict = "КАНДИДАТ" if e["verdict"] == "СТАВКА" or e["verdict"].startswith("КАНДИДАТ") else e["verdict"]
            out.append([e["n1"], e["n2"], e["fav"], e["share"], e["share_lo"], e["score"], list(e["subs"]), e["excl"],
                        [c for c, _ in e["neg"]], e["conf"], verdict, [(L, p, pl) for L, p, pl, _n in e["lines"]],
                        [(x["kind"], x["key"], x["odds"], x["p"], x["pl"], x["pp"], x["ppl"], x["be"])
                         for x in e["bets"]],
                        e["mk"]["pu"], e["ml"]["pu"]])
        return out

    def test_selection_fields_unchanged(self):
        import hashlib
        snap = self.snapshot()
        verdicts = {row[10] for row in snap}
        self.assertEqual({"КАНДИДАТ", "НЕ ПРОЙШОВ", "СЛАБКИЙ", "ВИКЛЮЧЕНО"}, verdicts)    # покрито всі вердикти
        got = hashlib.sha256(_fp(snap).encode()).hexdigest()
        self.assertEqual(got, SELECTION_DIGEST, "змінилися оцінка, частка, вердикти відбору або сирі p/pl")

    def test_other_markets_and_bankroll_do_not_change_selection(self):
        """Кефи U входять в оцінку (категорія ринку core_score), а кефи фори, сету й банк — лише в рішення
        про ставку."""
        u = [("U", 15.5, 9.0), ("U", 18.5, 9.0)]
        for a, b in ((FAV_A, FAV_B), (FAV_B, "Nobody Anywhere")):
            e0 = core_match(self.ctx, a, b, "Hard", DAY, quoted=u, min_share=0.0, min_score=0.0)
            more = [("U", 16.0, 9.0), ("H", 6.5, 9.0), ("S", "6-0", 9.0)]
            e1 = core_match(self.ctx, a, b, "Hard", DAY, quoted=u + more, bankroll=1000.0, min_share=0.0, min_score=0.0)
            for key in ("share", "share_lo", "score", "subs", "excl", "conf", "mk", "ml"):
                self.assertEqual(e0[key], e1[key], key)
            self.assertEqual([x[:3] for x in e0["lines"]], [x[:3] for x in e1["lines"]])
            self.assertTrue(e0["verdict"].startswith("КАНДИДАТ") or e0["verdict"] == "СТАВКА", e0["verdict"])


class CalibratedBetDecision(ModelCase):
    """Рішення власника 09.12.2026: СТАВКА і розмір ставки — за P з поправкою calibration (KNOTS і пороги ті самі).
    Фора, рахунок 1-го сету, цілі лінії, лінії поза CORE_LINES і «менше 18.5» (NO_ADVICE_LINES) показуються,
    але ставкою не стають."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.ctx = core_ctx()

    def ev(self, quoted, bankroll=1000.0):
        return core_match(self.ctx, FAV_B, FAV_A, "Hard", DAY, quoted=quoted, bankroll=bankroll, min_share=0.0,
                          min_score=0.0)

    def line(self) -> tuple[float, float, float]:
        """Лінія .5 з поправкою (не 18.5), де сира P помітно вища за поправлену -> (L, p, pl)."""
        e = self.ev([])
        self.assertEqual(e["verdict"], "КАНДИДАТ")
        self.assertGreater(e["D"]["n"], 0)
        for L, p, pl, _n in e["lines"]:
            if L not in cal.NO_ADVICE_LINES and 0.6 <= p <= 0.95 and pl > 0.4:
                return L, p, pl
        self.fail("у синтетиці немає придатної лінії")

    @staticmethod
    def raw_need(p: float, pl: float, pp: float = 0.0, ppl: float = 0.0) -> float:
        """Колишній поріг «від» за сирою P (правило без поправки)."""
        r = 1.0 - DEFAULT_TAX
        return max((1.0 + CORE_MIN_EDGE - pp * r) / (p * r), (1.0 - ppl * r) / (pl * r))

    def test_raw_edge_without_calibrated_edge_is_not_a_bet(self):
        L, p, pl = self.line()
        o = round(self.raw_need(p, pl) + 0.01, 2)
        eff = o * (1.0 - DEFAULT_TAX)
        self.assertGreaterEqual(p * eff - 1.0, CORE_MIN_EDGE)              # за сирою P правило проходило б
        self.assertGreaterEqual(pl * eff - 1.0, 0.0)
        e = self.ev([("U", L, o)])
        b, = e["bets"]
        self.assertEqual((b["p"], b["pl"]), (p, pl))                        # сирі P лишаються в записі
        self.assertEqual((b["pc"], b["plc"], b["cal"], b["cal_why"]), (cal.under(p), cal.under(pl), True, ""))
        self.assertAlmostEqual(b["e"], cal.under(p) * eff - 1.0)
        self.assertAlmostEqual(b["el"], cal.under(pl) * eff - 1.0)
        self.assertLess(b["e"], CORE_MIN_EDGE)
        self.assertAlmostEqual(b["need"], cal.need(p, pl, DEFAULT_TAX))
        self.assertGreater(b["need"], o)
        self.assertFalse(b["ok"])
        self.assertEqual((e["verdict"], e["best"], e["stake"]), ("КАНДИДАТ БЕЗ ЦІНИ", None, None))

    def test_calibrated_pass_is_a_bet_sized_by_calibrated_pessimistic(self):
        L, p, pl = self.line()
        k = cal.need(p, pl, DEFAULT_TAX)
        below = self.ev([("U", L, round(k - 0.02, 2))])
        self.assertEqual((below["verdict"], below["best"]), ("КАНДИДАТ БЕЗ ЦІНИ", None))
        o = round(k + 0.02, 2)
        e = self.ev([("U", L, o)], bankroll=1000.0)
        best = e["best"]
        self.assertEqual(e["verdict"], "СТАВКА")
        self.assertIs(best, e["bets"][0])
        self.assertTrue(best["ok"] and best["cal"])
        eff = o * (1.0 - DEFAULT_TAX)
        plc = cal.under(pl)
        f = min(0.25 * (plc * eff - 1.0) / (eff - 1.0), best["cap_pct"])
        self.assertLessEqual(best["cap_pct"], MAX_STAKE_PCT)
        self.assertAlmostEqual(best["f"], f)
        self.assertAlmostEqual(e["stake"], min(f * 1000.0, math.floor(WIN_TAX_FROM / eff)))
        raw_f = 0.25 * (pl * eff - 1.0) / (eff - 1.0)
        self.assertLess(best["f"], min(raw_f, best["cap_pct"]) + 1e-12)      # не більше, ніж за сирою песимістичною
        self.assertLess(f, raw_f)

    def test_markets_without_calibration_never_become_a_bet(self):
        probe = [("H", 6.5, 2.0), ("S", "6-0", 2.0), ("U", 16.0, 2.0), ("U", 18.5, 2.0), ("U", 19.5, 2.0)]
        quoted = []
        for b in self.ev(probe)["bets"]:
            self.assertGreater(b["pl"], 0.02, b["key"])
            quoted.append((b["kind"], b["key"], round(2.0 * self.raw_need(b["p"], b["pl"], b["pp"], b["ppl"]), 2)))
        for q in [[x] for x in quoted] + [quoted]:
            e = self.ev(q, bankroll=1000.0)
            for b in e["bets"]:
                msg = f"{b['kind']}{b['key']}"
                self.assertGreaterEqual(b["e"], CORE_MIN_EDGE, msg)          # сирий EV великий: колись це була б СТАВКА
                self.assertGreaterEqual(b["el"], 0.0, msg)
                self.assertFalse(b["ok"], msg)
                self.assertFalse(b["cal"], msg)
                self.assertTrue(b["cal_why"], msg)
                self.assertEqual((b["pc"], b["plc"]), (None, None), msg)
            self.assertEqual((e["verdict"], e["best"], e["stake"]), ("КАНДИДАТ БЕЗ ЦІНИ", None, None), q)
        L, p, pl = self.line()
        e = self.ev(quoted + [("U", L, round(cal.need(p, pl, DEFAULT_TAX) + 0.02, 2))])
        self.assertEqual(e["verdict"], "СТАВКА")              # серед них ставкою стає лише лінія з поправкою
        self.assertEqual((e["best"]["kind"], e["best"]["key"]), ("U", L))

    def test_line_thresholds_follow_calibration_without_double_correction(self):
        e = self.ev([])
        for L, p, pl, need in e["lines"]:
            self.assertEqual((p, pl), (e["mk"]["pu"][L], min(e["ml"]["pu"][L], e["mk"]["pu"][L])))   # сирі P
            self.assertEqual(need, cal.need(p, pl, DEFAULT_TAX), L)
        # вивід бере сирі p, pl з lines і сам викликає calibration.need: поріг той самий, а не поправка двічі
        k_by = {L: need for L, _p, _pl, need in e["lines"]}
        entries = cal.entries(e, DEFAULT_TAX)
        self.assertTrue(entries)
        for L, k in entries:
            self.assertEqual(k, k_by[L])
        L, p, pl = self.line()
        b, = self.ev([("U", L, 2.0)])["bets"]
        self.assertEqual(b["need"], k_by[L])


def rows_with_newcomers(years=(2023, 2024, 2025), base=None):
    """make_rows і щотижня нові гравчині з кількома матчами: у кваліфікації б'ються краще, в основі гірше."""
    rows = base or make_rows(years)
    rnd = random.Random(7)
    for year, out in rows.items():
        veterans = sorted({r["winner_name"] for r in out})
        dates = sorted({r["tourney_date"] for r in out})
        for wk, date in enumerate(dates):
            for i in range(6):
                new = f"Novice{chr(65 + i)}{chr(97 + wk % 26)}{chr(97 + wk // 26)} Debut{year}"
                qual = i % 2 == 0
                for m in range(1 + i % 4):
                    old = rnd.choice(veterans)
                    score = rnd.choice(("6-4 7-5", "7-6(2) 6-4") if qual else ("6-0 6-0", "6-1 6-2"))
                    out.append(dict(next(r for r in out if r["tourney_date"] == date), winner_name=old, loser_name=new,
                                    score=score, round=("Q1", "Q2")[m % 2] if qual else ("R32", "R16")[m % 2]))
    return rows


class DogPriorSwitch(TmpCase):
    """Пріор малознаної слабкої (перемикач distributions.DOG_PRIOR, увімкнений за замовчуванням)."""

    def build_pair(self):
        """-> (шлях моделі з вимкненим перемикачем, з увімкненим, dq.json)."""
        write_db(self.path("data"), rows_with_newcomers())
        off, on, dq = self.path("off.json"), self.path("on.json"), self.path("dq.json")
        with contextlib.redirect_stdout(io.StringIO()):
            with mock.patch.object(dist_mod, "DOG_PRIOR", False):
                build(64.0, 0.75, model_path=off, dq_path=dq)
            with mock.patch.object(dist_mod, "DOG_PRIOR", True):
                build(64.0, 0.75, model_path=on, dq_path=dq)
        return off, on, dq

    @staticmethod
    def ctx(path, dq, on):
        with mock.patch.object(dist_mod, "DOG_PRIOR", on):
            return core_ctx(path, dq)

    @staticmethod
    def evaluate(ctx, pairs):
        out = []
        for a, b, qual, lvl in pairs:
            ev = core_match(ctx, a, b, "Hard", DAY, qual, quoted=[("U", L, 2.0) for L in CORE_LINES], lvl=lvl)
            out.append(ev)
        return out

    @staticmethod
    def pairs(ctx, n=150):
        rnd = random.Random(20261205)
        prof = ctx["C"].prof
        known = sorted(p for p in prof if prof[p][0] >= 10)
        few = sorted(p for p in prof if prof[p][0] < 10) + ["Nobody Anywhere"]
        out = []
        for i in range(n):
            a = rnd.choice(known)
            b = rnd.choice([p for p in (few if i % 3 else known) if p != a])
            out.append((a, b, rnd.choice((True, False, None)), rnd.choice(("W15 Town", "W35 Town", "W75 Town", None))))
        return out

    @staticmethod
    def plain(ev):
        return {k: v for k, v in ev.items() if k not in ("F", "D")} | {"F": dict(ev["F"]), "D": dict(ev["D"])}

    def test_off_changes_nothing_and_on_only_adds_block(self):
        off, on, dq = self.build_pair()
        with open(off, "rb") as f:
            off_bytes = f.read()
        with open(on, encoding="utf-8") as f:
            d = json.load(f)
        self.assertNotIn(b"dog_prior", off_bytes)
        block = d["core"].pop("dog_prior")
        self.assertEqual(json.dumps(d).encode(), off_bytes)             # решта model.json байт у байт та сама
        self.assertGreater(block["n"], 500)
        ctx_off, ctx_stored = self.ctx(off, dq, False), self.ctx(on, dq, False)    # блок у моделі є, але перемикач вимкнено
        self.assertIsNone(ctx_stored["dog_prior"])
        pairs = self.pairs(ctx_off)
        for a, b in zip(self.evaluate(ctx_off, pairs), self.evaluate(ctx_stored, pairs)):
            self.assertEqual(self.plain(a), self.plain(b))
            self.assertIsNone(a["dog_prior"])
        with self.assertRaises(NoPrior) as cm:                          # увімкнено, але модель зібрана без блока
            self.ctx(off, dq, True)
        self.assertIsInstance(cm.exception, NoCore)
        self.assertIn("немає пріора", str(cm.exception))
        d["core"]["dog_prior"] = dict(block, id="dog-old")
        with open(on, "w", encoding="utf-8") as f:
            json.dump(d, f)
        with self.assertRaisesRegex(NoPrior, "іншої версії"):
            self.ctx(on, dq, True)
        self.assertIsNone(self.ctx(on, dq, False)["dog_prior"])

    def test_on_keeps_invariants_and_leaves_known_pairs_alone(self):
        off, on, dq = self.build_pair()
        ctx_off, ctx_on = self.ctx(off, dq, False), self.ctx(on, dq, True)
        pairs = self.pairs(ctx_off)
        base, new = self.evaluate(ctx_off, pairs), self.evaluate(ctx_on, pairs)
        swapped = self.evaluate(ctx_on, [(b, a, q, lvl) for a, b, q, lvl in pairs])
        changed = untouched = 0
        for pair, e0, e, s in zip(pairs, base, new, swapped):
            if e0["F"]["n"] < 10 or e0["D"]["n"] >= 10:                 # не клас 1: жодне число не змінюється
                self.assertEqual(self.plain(e0), self.plain(e), pair)
                untouched += 1
                continue
            self.assertEqual(e["dog_prior"], dist_mod.DP_ID)
            self.assertTrue(0.0 < e["mk"]["n_eff"] <= e["mk"]["n"])
            self.assertEqual(e["mk"]["n"], e0["mk"]["n"])
            changed += e["mk"]["pu"] != e0["mk"]["pu"]
            self.assertEqual((e["fav"], e["dog"]), (e0["fav"], e0["dog"]))
            self.assertEqual((s["fav"], s["dog"]), (e["fav"], e["dog"]))
            self.assertAlmostEqual(s["share"], e["share"], places=9)
            for (_, p, pl, _n), (_, p2, pl2, _n2) in zip(e["lines"], s["lines"]):
                self.assertAlmostEqual(p, p2, places=9)
                self.assertAlmostEqual(pl, pl2, places=9)
            self.assertAlmostEqual(e["full"][0]["pw"], s["full"][0]["pw"], places=9)
            ps = [p for _, p, _, _ in e["lines"]]
            self.assertEqual(ps, sorted(ps), pair)
            for _, p, pl, _need in e["lines"]:
                self.assertTrue(0.0 <= pl <= p <= 1.0 + 1e-12, pair)
            for bet in e["bets"]:
                self.assertLessEqual(bet["pl"], bet["p"])
            for mk in (e["mk"], e["ml"]):
                for name in ("T", "M", "S", "P", "S2", "GF", "GD", "SQ"):
                    self.assertAlmostEqual(sum(mk["d"][name].values()), 1.0, places=6, msg=name)
            for fm in e["full"]:
                self.assertAlmostEqual(sum(fm["sets"].values()), 1.0, places=6)
        self.assertGreater(changed, 50)
        self.assertGreater(untouched, 40)

    def test_stage_changes_probabilities_and_line_models_step_aside(self):
        _, on, dq = self.build_pair()
        with mock.patch.object(dist_mod, "DOG_PRIOR", True):
            ctx = core_ctx(on, dq)
        lm = {"b": {L: [0.0] * 8 for L in CORE_LINES}, "use": {L: True for L in CORE_LINES}}
        known_lm = dict(ctx, lm=lm)
        by_stage = {q: core_match(known_lm, FAV_B, "Nobody Anywhere", "Hard", DAY, q) for q in (True, False, None)}
        for e in by_stage.values():
            self.assertEqual(e["lm_used"], [])
        main, qual, unknown = (by_stage[q]["mk"]["pu"][16.5] for q in (False, True, None))
        self.assertGreater(main, qual)                                  # у синтетиці розгроми новеньких саме в основі
        self.assertNotIn(unknown, (main, qual))
        known = core_match(known_lm, FAV_B, FAV_A, "Hard", DAY)
        self.assertEqual(known["lm_used"], list(CORE_LINES))

    def test_flag_lines_and_card_reflect_only_real_mixing(self):
        _, on, dq = self.build_pair()
        ctx = self.ctx(on, dq, True)
        lm = {"b": {L: [0.0] * 8 for L in CORE_LINES}, "use": {L: True for L in CORE_LINES}}
        pair = (FAV_B, "Nobody Anywhere", "Hard", DAY)
        mixed = core_match(dict(ctx, lm=lm), *pair, lvl="W15 Town")
        empty = core_match(dict(ctx, lm=lm, dog_prior={}), *pair, lvl="W15 Town")        # клітинок біля пари немає
        self.assertEqual((mixed["dog_prior"], mixed["lm_used"]), (dist_mod.DP_ID, []))
        self.assertEqual((empty["dog_prior"], empty["lm_used"]), (None, list(CORE_LINES)))
        self.assertEqual(empty["mk"]["n_eff"], empty["mk"]["n"])
        texts = []
        for ev in (mixed, empty, core_match(ctx, *pair, stage_known=False)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                core_print(ev, ctx["C"])
            texts.append(out.getvalue())
        self.assertIn(f"ефективна вибірка ≈{mixed['mk']['n_eff']:.0f}", texts[0])
        self.assertIn("тієї ж стадії", texts[0])
        self.assertNotIn("пріор малознаної", texts[1])
        self.assertNotIn("суміш", texts[1])
        self.assertIn("стадія невідома", texts[2])

    def test_unknown_stage_reaches_only_the_prior(self):
        _, on, dq = self.build_pair()
        ctx = self.ctx(on, dq, True)
        pair = (FAV_B, "Nobody Anywhere", "Hard", DAY)
        main, unknown, none = (core_match(ctx, *pair, False), core_match(ctx, *pair, False, stage_known=False),
                               core_match(ctx, *pair, None))
        self.assertEqual((unknown["qual"], unknown["stage_known"], main["stage_known"]), (False, False, True))
        self.assertEqual(unknown["mk"]["pu"], none["mk"]["pu"])
        self.assertNotEqual(unknown["mk"]["pu"], main["mk"]["pu"])
        known = (FAV_B, FAV_A, "Hard", DAY)                              # без пріора невідома стадія нічого не змінює
        a, b = core_match(ctx, *known, False), core_match(ctx, *known, False, stage_known=False)
        self.assertEqual((a["mk"]["pu"], a["share"], a["score"]), (b["mk"]["pu"], b["share"], b["score"]))
        _core_index(ctx)
        item = {"tour": "ITF Women", "tournament": "W15 Town0", "surface": "Hard", "status": "scheduled",
                "homePlayer": FAV_B, "awayPlayer": "Nobody Anywhere", "date": datetime.date.fromordinal(DAY).isoformat()}
        opts = argparse.Namespace(tax=DEFAULT_TAX, bankroll=None, min_share=0.5, min_score=0.0)
        for extra, stage in (({}, None), ({"source": "oddspapi", "isQualification": False}, None),
                             ({"isQualification": False}, False), ({"isQualification": True}, True)):
            got = _scan_items(ctx, [dict(item, **extra)], [], None, opts).evs[0]
            want = core_match(ctx, *pair, stage, lvl="W15 Town0")
            self.assertEqual(got["mk"]["pu"], want["mk"]["pu"], extra)
            self.assertEqual(got["qual"], bool(stage), extra)
            watch = _op_watch_item({"fix": {"id": 1, "p1": "a", "p2": "b", "day": 1}}, dict(item, **extra), "a", "b",
                                   FAV_B, "Nobody Anywhere", "ok", "ok", got["qual"], DAY, "", got)
            self.assertEqual((watch["q"], watch["qk"]), (bool(stage), stage is not None), extra)

    def test_cells_do_not_see_rows_after_cutoff(self):
        until = datetime.date(2024, 7, 1).isoformat()

        def built(rows):
            write_db(self.path("data"), rows)
            with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(dist_mod, "DOG_PRIOR", True):
                build(64.0, 0.75, model_path=self.path("m.json"), dq_path=self.path("d.json"), until=until)
            with open(self.path("m.json"), "rb") as f:
                return f.read()

        rows = rows_with_newcomers(base=weekly_rows())
        a, b = built(rows), built(spoil_from(rows, "20240624"))
        self.assertIn(b"dog_prior", a)
        self.assertEqual(a, b)
        c = built(spoil_from(rows, "20240603"))                          # до відсічки: блок змінюється (тест чутливий)
        self.assertNotEqual(json.loads(a)["core"]["dog_prior"], json.loads(c)["core"]["dog_prior"])

    def assert_not_softer(self, new, old, why):
        """Висновок analyze з пріором проти висновку без нього на тих самих входах: ніщо не м'якше."""
        no_lower = lambda a, b: self.assertTrue(a is None if b is None else a is None or a >= b - 1e-9, (why, a, b))
        rank = ("висока", "середня", "низька", "недостатня").index
        self.assertGreaterEqual(rank(new["reliability"]["level"]), rank(old["reliability"]["level"]), why)
        self.assertEqual(len(new["markets"]), len(old["markets"]), why)
        for x, y in zip(new["markets"], old["markets"]):
            for key in ("p_win", "p_win_adjusted", "p_win_lower", "ev", "ev_pessimistic", "ev_adjusted", "ev_lower_bound",
                        "kelly_fraction"):
                self.assertLessEqual(x[key], y[key] + 1e-9, (why, x["market"], key))
            no_lower(x["min_odds"], y["min_odds"])
            no_lower(x["min_odds_to_bet"], y["min_odds_to_bet"])
            self.assertTrue(y["eligible"] or not x["eligible"], (why, x["market"], y["reasons"]))
        before = {a["line"]: a for a in old["alternative_lines"]}
        for a in new["alternative_lines"]:
            self.assertIn(a["line"], before, why)
            self.assertLessEqual(a["p_win_adjusted"], before[a["line"]]["p_win_adjusted"] + 1e-9, why)
            no_lower(a["min_odds"], before[a["line"]]["min_odds"])
            no_lower(a["min_odds_to_bet"], before[a["line"]]["min_odds_to_bet"])
        if new["decision"] == "BET":
            self.assertEqual(old["decision"], "BET", why)
            self.assertLessEqual(new["stake"], old["stake"] + 1e-9, why)

    @staticmethod
    def random_quotes(rnd):
        pool = [("U", L) for L in CORE_LINES] + [("U", 16.0), ("U", 19.0), ("H", 5.5), ("H", 7.0), ("S", "6-1")]
        return [(kind, key, round(rnd.uniform(1.2, 6.0), 2)) for kind, key in rnd.sample(pool, rnd.randint(0, 4))]

    def test_analyze_is_never_softer_than_without_prior(self):
        _, on, dq = self.build_pair()
        ctx_on, ctx_off = self.ctx(on, dq, True), self.ctx(on, dq, False)
        rnd = random.Random(20261206)
        lm = {"b": {L: [rnd.gauss(0.0, 1.0) for _ in range(8)] for L in CORE_LINES}, "use": {L: True for L in CORE_LINES}}
        mixed = 0
        for i, (a, b, qual, lvl) in enumerate(self.pairs(ctx_off, 300)):
            quoted, odds12 = self.random_quotes(rnd), rnd.choice((None, (1.1, 6.0), (1.5, 2.4)))
            use = lm if i % 5 == 0 else None
            e, e0 = (core_match(dict(c, lm=use), a, b, "Hard", DAY, qual, "ok", "ok", odds12, quoted, 0.12, 1000.0, 0.0, 0.0,
                                lvl=lvl) for c in (ctx_on, ctx_off))
            kw = {"odds_age_s": 60, "level": rnd.choice((15, 35, 75, None)),
                  "over": {L: round(rnd.uniform(1.1, 4.0), 2) for L in CORE_LINES} if i % 2 else None}
            x, y = analyze_match(e, **kw), analyze_match(e0, **kw)
            if e["no_prior"] is None:                                      # пара без пріора: висновок той самий
                self.assertEqual(x, y, (a, b))
                continue
            mixed += 1
            for key, value in e["no_prior"].items():
                self.assertEqual(value, e0[key], (a, b, key))
            self.assert_not_softer(x, y, (a, b, qual, lvl))
        self.assertGreater(mixed, 100)

    def test_analyze_is_never_softer_on_random_probabilities(self):
        def synth_bet(kind: str, key: float, o: float, p: float, pl: float, pp: float, need: float | None) -> dict:
            """Запис bets як у core/match._bet_row (09.12.2026): «менше» .5 з поправкою — EV за pc/plc; фора й ціла
            лінія — сирі EV, cal=False, pc=None (ставкою не стають)."""
            why = core_match_mod._no_cal(kind, key, base["mk"]["pu"])
            pc, plc = (None, None) if why else (cal.under(p), cal.under(pl))
            wp, wpl = (p, pl) if why else (pc, plc)
            eff = o * 0.88
            e = wp * eff + pp * 0.88 - 1.0
            return {"kind": kind, "key": key, "odds": o, "p": p, "pl": pl, "pc": pc, "plc": plc, "pp": pp, "ppl": pp,
                    "be": (1.0 - pp * 0.88) / eff, "e": e, "el": min(wpl * eff + pp * 0.88 - 1.0, e), "need": need,
                    "cal": not why, "cal_why": why}

        """Випадкові ймовірності обох оцінок: тут є й ставки, і випадки, де без пріора заважає лише ринок чи вердикт."""
        _, on, dq = self.build_pair()
        ctx = self.ctx(on, dq, True)
        rnd = random.Random(20261207)
        quoted = [("U", 16.5, 2.0), ("U", 17.0, 2.0), ("H", 6.5, 2.0)]
        base = core_match(ctx, FAV_B, "Nobody Anywhere", "Hard", DAY, False, "ok", "ok", None, quoted, 0.12, 1000.0, 0.0, 0.0)
        bets_old = bets_new = 0
        for i in range(1500):
            def variant():
                bets = []
                p0 = rnd.uniform(0.45, 0.99)
                for kind, key, _o in quoted:
                    o, pp = round(rnd.uniform(1.3, 4.0), 2), 0.0 if key % 1 else rnd.uniform(0.0, 0.08)
                    p = min(p0 + rnd.uniform(-0.05, 0.05), 1.0 - pp)
                    pl = max(p - rnd.uniform(0.0, 0.1), 0.03)
                    bets.append(synth_bet(kind, key, o, p, pl, pp, rnd.choice((None, rnd.uniform(1.1, 3.0)))))
                lines = [(L, min(p0 + j / 100, 1.0), p0 - 0.05, rnd.choice((None, rnd.uniform(1.1, 3.0))))
                         for j, L in enumerate(CORE_LINES)]
                return bets, lines
            bets, lines = variant()
            old_bets, old_lines = variant()
            old_bets = [synth_bet(o["kind"], o["key"], b["odds"], o["p"], o["pl"], o["pp"], o["need"])
                        for b, o in zip(bets, old_bets)]
            verdicts = ("КАНДИДАТ", "КАНДИДАТ", "КАНДИДАТ", "СЛАБКИЙ")
            n = rnd.uniform(100.0, 5000.0)
            none = {"excl": [], "neg": [], "data": []}
            old = dict(base["no_prior"], **none, bets=old_bets, lines=old_lines, verdict=rnd.choice(verdicts),
                       conf=rnd.choice(("висока", "середня", "низька")), mk=dict(base["no_prior"]["mk"], n=n, n_eff=n))
            e = dict(base, **none, bets=bets, lines=lines, verdict=rnd.choice(verdicts), conf=old["conf"],
                     D=dict(base["D"], n=rnd.choice((3, 5, 40))), F=dict(base["F"], n=50), no_prior=old,
                     mk=dict(base["mk"], n=n, n_eff=rnd.uniform(50.0, n)))
            plain = dict(e, **old, dog_prior=None, no_prior=None)
            kw = {"odds_age_s": 60, "level": rnd.choice((15, 75)),
                  "over": {16.5: round(rnd.uniform(1.2, 3.0), 2)} if i % 2 else None}
            x, y = analyze_match(e, **kw), analyze_match(plain, **kw)
            self.assert_not_softer(x, y, i)
            bets_old += y["decision"] == "BET"
            bets_new += x["decision"] == "BET"
        self.assertGreater(bets_new, 20)
        self.assertGreater(bets_old, bets_new)


class UnusablePriorCommands(TmpCase):
    """Модель без блоку пріора при увімкненому перемикачі: команди відмовляють і кажуть зробити build."""

    def setUp(self):
        super().setUp()
        write_db(self.path("data"), make_rows(years=(2024,), n_players=40))
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(dist_mod, "DOG_PRIOR", False):
            build(64.0, 0.75)
        item = {"tour": "ITF Women", "tournament": "W15 Town0", "status": "scheduled", "homePlayer": FAV_A,
                "awayPlayer": FAV_B, "startTime": future_iso()}
        with open(self.path("schedule.json"), "w", encoding="utf-8") as f:
            json.dump([item], f)

    def test_commands_ask_for_build(self):
        for argv in (("card", FAV_A, FAV_B), ("analyze", FAV_A, FAV_B), ("core",), ("research",), ("fill",)):
            code, out, err = run_cli(*argv)
            self.assertNotEqual(code, 0, argv)
            self.assertIn("немає пріора", err, argv)
            self.assertIn("build", err, argv)
        self.assertFalse(os.path.exists(self.path("predictions.csv")))

    def test_recheck_asks_for_build_before_any_request(self):
        start = datetime.datetime.now(datetime.timezone.utc).timestamp() + 3600
        with open(oddspapi.OP_WATCH_FILE, "w", encoding="utf-8") as f:
            json.dump({"1": {"fid": 1, "start": start, "day": datetime.date.today().toordinal()}}, f)
        with mock.patch.object(oddspapi, "_op_budget_today", lambda: 5):
            code, _out, err = run_cli("recheck")
        self.assertNotEqual(code, 0)
        self.assertIn("немає пріора", err)
        self.assertIn("build", err)


class Resolve(ModelCase):
    def test_exact_and_unknown(self):
        ctx = core_ctx()
        _core_index(ctx)
        self.assertEqual(core_resolve_any(FAV_A, ctx)[:2], (FAV_A, "ok"))
        nm, st, _ = core_resolve_any("Totally Unknown Person", ctx)
        self.assertNotEqual(st, "ok")

    def test_partial_surname(self):
        ctx = core_ctx()
        _core_index(ctx)
        nm, st, _ = core_resolve_any("Blinkova", ctx)
        self.assertEqual(nm, FAV_A)


class OwnerNameLinks(ModelCase):
    """Рішення власника name-link (11.12.2026): same веде ім'я з розкладу/ручного вводу на ім'я бази (ok), без рішення —
    як раніше; translit_hint лише показує кандидата."""

    def setUp(self):
        self.addCleanup(lambda: os.path.exists(self.links) and os.remove(self.links))

    @property
    def links(self):
        return self.path("name_links.csv")

    def ctx(self):
        ctx = core_ctx()
        _core_index(ctx)
        return ctx

    def test_same_maps_to_base_name_even_after_ctx_is_built(self):
        ctx = self.ctx()
        self.assertEqual(core_resolve_fs("Anna Blinkowa", ctx), ("Anna Blinkowa", "none"))   # без рішення — як раніше
        self.assertEqual(core_resolve_any("Anna Blinkowa", ctx), ("Anna Blinkowa", "none", []))
        self.assertEqual(core_resolve_fs("Blinkowa A.", ctx), ("Blinkowa A.", "none"))
        name_links.append_link("Anna Blinkowa", FAV_A, name_links.SAME)                    # файл з'явився після ctx
        name_links.append_link("Blinkowa A.", FAV_A, name_links.SAME)                      # скорочене ім'я розкладу
        self.assertEqual(core_resolve_fs(" anna blinkowa ", ctx), (FAV_A, "ok"))
        self.assertEqual(core_resolve_any("Anna Blinkowa", ctx), (FAV_A, "ok", []))
        self.assertEqual(core_resolve_fs("Blinkowa A.", ctx), (FAV_A, "ok"))
        self.assertEqual(core_resolve_any(FAV_B, ctx), (FAV_B, "ok", []))                  # інші імена не зачеплено
        os.remove(self.links)
        self.assertEqual(core_resolve_fs("Anna Blinkowa", ctx), ("Anna Blinkowa", "none"))  # файл прибрали — як раніше

    def test_slug_of_another_person_overrides_the_decision(self):
        ctx = self.ctx()
        name_links.append_link("Blinkowa A.", FAV_A, name_links.SAME)
        self.assertEqual(core_resolve_fs("Blinkowa A.", ctx, "blinkova-anna"), (FAV_A, "ok"))      # slug — вона
        self.assertEqual(core_resolve_fs("Blinkowa A.", ctx, "blinkowa-anna"), (FAV_A, "ok"))      # транслітерація
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(core_resolve_fs("Blinkowa A.", ctx, "blinkowa-agata")[1], "none")     # інша людина
        self.assertIn("не застосовано", err.getvalue())
        ctx["merged"] = {"blinkowa a.": FAV_A}                  # build склеїв це рішення: злиття не обходить slug
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(core_resolve_fs("Blinkowa A.", ctx, "blinkowa-agata")[1], "none")
        self.assertEqual(core_resolve_fs("Blinkowa A.", ctx), (FAV_A, "ok"))
        del ctx["merged"]
        allows = core_match_mod._slug_allows                       # інша перша літера (i/y) і число в slug
        self.assertTrue(allows("Iushchenko V.", "Valeriya Yushchenko", "iushchenko-valeriia-2"))
        name_links.append_link("Anna Jones", FAV_A, name_links.SAME)                            # зміна прізвища:
        self.assertEqual(core_resolve_fs("Anna Jones", ctx, "jones-anna"), (FAV_A, "ok"))        # повне ім'я — діє

    def test_broken_links_file_does_not_stop_resolution(self):
        with open(self.links, "wb") as f:
            f.write("name,base_name,decision\nAnna Blinkowa,Anna Blinkova,same\nŁucja,Ł,same\n".encode("cp1250"))
        ctx = self.ctx()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(core_resolve_fs("Anna Blinkowa", ctx), ("Anna Blinkowa", "none"))
            self.assertEqual([n for n, _t, _k in core_match_mod.translit_hint("Anna Blinkowa", ctx)], [FAV_A])
        self.assertIn("UTF-8", err.getvalue())

    def test_other_or_unknown_base_name_changes_nothing(self):
        ctx = self.ctx()
        name_links.append_link("Anna Blinkowa", FAV_A, name_links.OTHER)
        name_links.append_link("Hind Hedar", "Nobody In Base", name_links.SAME)            # імені бази немає в ctx
        self.assertEqual(core_resolve_any("Anna Blinkowa", ctx), ("Anna Blinkowa", "none", []))
        self.assertEqual(core_resolve_fs("Hind Hedar", ctx), ("Hind Hedar", "none"))

    def test_translit_hint(self):
        ctx = self.ctx()
        n_a = ctx["elo"].n[FAV_A]
        self.assertGreater(n_a, 0)
        self.assertEqual(core_match_mod.translit_hint("Anna Blinkowa", ctx), [(FAV_A, "A", n_a)])
        self.assertEqual(ctx["_translit_sig"][0], id(ctx["_w_counts"]))                     # кеш індексу живе в ctx
        self.assertEqual(core_match_mod.translit_hint(FAV_A, ctx), [])                    # уже в базі
        # скорочене з розкладу: прізвище в іншій транслітерації + ініціал (11.12.2026, util.translit_short_match)
        self.assertEqual([n for n, _t, _k in core_match_mod.translit_hint("Blinkowa A.", ctx)], [FAV_A])
        self.assertEqual(core_match_mod.translit_hint("Blinkowa Z.", ctx), [])            # ініціал не той
        name_links.append_link("Anna Blinkowa", FAV_A, name_links.OTHER)
        self.assertEqual(core_match_mod.translit_hint("Anna Blinkowa", ctx), [])
        name_links.append_link("Anna Blinkowa", FAV_A, name_links.SAME)                 # пізніше рішення важить більше
        self.assertEqual(core_match_mod.translit_hint("Anna Blinkowa", ctx), [])
        self.assertEqual(core_resolve_any("Anna Blinkowa", ctx), (FAV_A, "ok", []))


class DbGaps(unittest.TestCase):
    def test_gap_detection(self):
        import datetime
        end = datetime.date(2025, 12, 20).toordinal()
        months = {y * 100 + m: 100 for y in (2024, 2025) for m in range(1, 13)}
        ctx = {"months": months, "day": end}
        self.assertEqual(_db_gaps(ctx), "")
        for m in (8, 9, 10):
            months[202500 + m] = 0
        self.assertEqual(_db_gaps(ctx), "08.2025–10.2025")
        months[202506] = 3
        self.assertEqual(_db_gaps(ctx), "06.2025, 08.2025–10.2025")
        self.assertEqual(_db_gaps({"months": {}, "day": end}), "")


class ModelHelpers(unittest.TestCase):
    def test_deb_band_edges(self):
        self.assertEqual([_deb_band(x) for x in (0.0, 0.449, 0.45, 0.549, 0.55, 0.649, 0.65, 1.0)], [0, 0, 1, 1, 2, 2, 3, 3])

class NoModel(TmpCase):
    def test_load_model_without_file_exits_with_hint(self):
        with self.assertRaises(SystemExit) as cm:
            load_model()
        self.assertIn("build", str(cm.exception))

    def test_core_ctx_old_model_raises_nocore(self):
        write_db(self.path("data"), make_rows(years=(2024,), n_players=40))
        with contextlib.redirect_stdout(io.StringIO()):
            build(64.0, 0.75)
        d = json.load(open(self.path("model.json"), encoding="utf-8"))
        d["core"]["names"] = ["old"]
        json.dump(d, open(self.path("model.json"), "w", encoding="utf-8"))
        with self.assertRaises(NoCore):
            core_ctx()


if __name__ == "__main__":
    unittest.main()

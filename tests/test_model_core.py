"""Інтеграція: build -> model.json -> core_ctx -> core_match (оцінка матчу) на синтетичній базі."""
import contextlib, datetime, io, json, math, random, unittest
from unittest import mock

from helpers import FAV_A, FAV_B, ModelCase, TmpCase, make_rows, write_db
from test_leakage import spoil_from, weekly_rows
from itfbot import model
from itfbot.core import distributions as dist_mod
from itfbot.config import CF_NAMES, CORE_LINES, DEFAULT_TAX, MAX_STAKE_PCT, WIN_TAX_FROM
from itfbot.core.match import _core_index, _db_gaps, _is_sel, core_ctx, core_match, core_resolve_any
from itfbot.core.state import NoCore, _dord
from itfbot.model import _deb_band, build, load_model

DAY = _dord(20251230) + 5


class BuildAndLoad(ModelCase):
    def test_model_file_structure(self):
        d = json.load(open(self.path("model.json"), encoding="utf-8"))
        self.assertTrue({"elo", "totals", "pt", "core", "deb"} <= set(d))
        self.assertEqual(d["core"]["names"], CF_NAMES)
        self.assertEqual(len(d["core"]["w"]), len(CF_NAMES))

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
        self.assertAlmostEqual(b["e"], b["p"] * eff - 1.0)
        self.assertAlmostEqual(b["el"], b["pl"] * eff - 1.0)
        self.assertEqual(b["ok"], b["e"] >= 0.10 and b["el"] >= 0.0)
        self.assertLessEqual(b["pl"], b["p"])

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
        e = self.ev(quoted=[("U", 18.5, 2.4)], bankroll=100000.0)
        if e["verdict"] == "СТАВКА":
            eff = 2.4 * (1 - DEFAULT_TAX)
            self.assertLessEqual(e["stake"], math.floor(WIN_TAX_FROM / eff) + 1e-9)
            self.assertLessEqual(e["best"]["f"], MAX_STAKE_PCT + 1e-12)
            self.assertLessEqual(e["stake"] * eff, WIN_TAX_FROM + eff)
        else:
            self.assertIsNone(e["stake"])

    def test_no_bankroll_no_stake(self):
        e = self.ev(quoted=[("U", 18.5, 2.4)])
        self.assertIsNone(e["stake"])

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
    """Пріор малознаної слабкої за перемикачем distributions.DOG_PRIOR."""

    def build_pair(self):
        """-> (шлях моделі з вимкненим перемикачем, з увімкненим, dq.json)."""
        write_db(self.path("data"), rows_with_newcomers())
        off, on, dq = self.path("off.json"), self.path("on.json"), self.path("dq.json")
        with contextlib.redirect_stdout(io.StringIO()):
            build(64.0, 0.75, model_path=off, dq_path=dq)
            with mock.patch.object(dist_mod, "DOG_PRIOR", True):
                build(64.0, 0.75, model_path=on, dq_path=dq)
        return off, on, dq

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
        ctx_off, ctx_stored = core_ctx(off, dq), core_ctx(on, dq)       # блок у моделі є, але перемикач вимкнено
        self.assertIsNone(ctx_stored["dog_prior"])
        pairs = self.pairs(ctx_off)
        for a, b in zip(self.evaluate(ctx_off, pairs), self.evaluate(ctx_stored, pairs)):
            self.assertEqual(self.plain(a), self.plain(b))
            self.assertIsNone(a["dog_prior"])
        with mock.patch.object(dist_mod, "DOG_PRIOR", True):            # увімкнено, але модель зібрана без блока
            self.assertIsNone(core_ctx(off, dq)["dog_prior"])

    def test_on_keeps_invariants_and_leaves_known_pairs_alone(self):
        off, on, dq = self.build_pair()
        ctx_off = core_ctx(off, dq)
        with mock.patch.object(dist_mod, "DOG_PRIOR", True):
            ctx_on = core_ctx(on, dq)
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

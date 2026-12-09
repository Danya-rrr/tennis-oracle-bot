"""Повний розклад ринків (T-027): гістограми сетів у бінах, core/markets.py, картка, короткий блок консолі, повідомлення
Telegram, журнал і перевірка факту."""
import datetime, unittest

from helpers import FAV_A, FAV_B, ModelCase, run_cli
from test_predictions import fake_ev
from itfbot.core import markets as MK
from itfbot.core.distributions import core_dist
from itfbot.core.match import _ctx_from, core_ctx, core_match
from itfbot.integrations import telegram as TG
from itfbot.journals import predictions as P

TODAY = datetime.date.today()


def dist(**kw):
    """Розподіл як з core_dist: 50 % 6:2 6:3, 25 % 6:4 6:4, 25 % 3:6 6:3 6:2 (усе з боку фаворитки)."""
    d = {"n": 400.0, "pw": 1.0, "sh": 0.7, "pooled": False,
         "T": {17: 0.5, 20: 0.25, 26: 0.25}, "M": {7: 0.5, 4: 0.25, 6: 0.25},
         "S": {"6-2": 0.5, "6-4": 0.25, "3-6": 0.25}, "P": {"2-0": 0.75, "2-1": 0.25},
         "S2": {"6-3": 0.75, "6-4": 0.25}, "GF": {12: 0.75, 15: 0.25}, "GD": {5: 0.5, 8: 0.25, 11: 0.25},
         "SQ": {"WW": 0.75, "LWW": 0.25}}
    d.update(kw)
    return d


class ComputeTests(unittest.TestCase):
    def test_compute_reads_every_market_from_histograms(self):
        fm = MK.compute(dist())
        self.assertAlmostEqual(fm["sets"]["2-0"], 0.75)
        self.assertAlmostEqual(fm["p3"], 0.25)
        self.assertAlmostEqual(fm["set_w"][0], 0.75)                 # 1-й сет: 6:2 і 6:4 за фавориткою, 3:6 ні
        self.assertAlmostEqual(fm["set_w"][1], 1.0)
        self.assertAlmostEqual(fm["set_w"][2], 1.0)                  # у трисетових фаворитка завжди виграла 3-й
        self.assertAlmostEqual(fm["hcp"][5.5], 0.75)                 # різниця 7 і 6 > 5.5, 4 ні
        self.assertAlmostEqual(fm["hcp"][6.5], 0.5)
        self.assertAlmostEqual(fm["s1tot"][8.5], 0.5)                # 6:2 = 8 геймів
        self.assertAlmostEqual(fm["s1tot"][10.5], 1.0)
        self.assertAlmostEqual(fm["gd"][5.5], 0.5)
        self.assertAlmostEqual(fm["gf"][12.5], 0.75)
        self.assertEqual(fm["s1"][0], ("6-2", 0.5))
        self.assertAlmostEqual(fm["even"], 0.5)                      # 20 і 26 парні, 17 ні
        self.assertEqual(fm["combo"], {"FF": 0.75, "FD": 0.0, "DF": 0.25, "DD": 0.0})   # 3:6 6:3 6:2: 1-й сет слабшої, матч сильної
        self.assertAlmostEqual(fm["dog_set"], 0.25)
        self.assertAlmostEqual(fm["fav_set"], 1.0)
        d = dist()
        del d["SQ"]
        self.assertIsNone(MK.compute(d)["combo"])                    # модель T-027: решта розкладу є, «1-й сет / матч» немає

    def test_compute_returns_distribution_copies(self):
        d = dist()
        fm = MK.compute(d)
        self.assertEqual(fm["T"], {17: 0.5, 20: 0.25, 26: 0.25})     # тотал геймів матчу
        self.assertEqual(fm["M"], {7: 0.5, 4: 0.25, 6: 0.25})        # різниця геймів фаворитка − слабша
        self.assertEqual(fm["GF"], {12: 0.75, 15: 0.25})
        self.assertEqual(fm["GD"], {5: 0.5, 8: 0.25, 11: 0.25})
        for k in ("T", "M", "GF", "GD"):
            self.assertIsNot(fm[k], d[k])                            # копії, а не посилання на розподіл core_dist
            self.assertTrue(all(isinstance(x, int) for x in fm[k]))
        fm["T"][17] = 0.0
        fm["M"].clear()
        self.assertEqual(d["T"][17], 0.5)                            # зміна копії не зачіпає розподіл
        self.assertEqual(d["M"], {7: 0.5, 4: 0.25, 6: 0.25})
        self.assertEqual(MK.compute(d)["T"][17], 0.5)

    def test_no_set_histograms_means_no_breakdown(self):
        d = dist()
        del d["P"]
        self.assertIsNone(MK.compute(d))
        self.assertIsNone(MK.compute(None))

    def test_pess_moves_against_the_event_on_either_side(self):
        self.assertAlmostEqual(MK.pess(0.8, 0.7), 0.7)               # подія фаворитки: песимістичний розподіл її зменшує
        self.assertAlmostEqual(MK.pess(0.2, 0.3), 0.1)               # подія слабшої: той самий зсув, але проти неї
        self.assertEqual(MK.pess(0.05, 0.2), 0.0)
        self.assertIsNone(MK.pess(None, 0.2))

    def test_need_same_rule_as_totals(self):
        self.assertAlmostEqual(MK.need(0.8, 0.7, 0.12), max(1.10 / (0.8 * 0.88), 1 / (0.7 * 0.88)))
        self.assertIsNone(MK.need(0.5, 0.01, 0.12))

    def test_outcomes_pairs_sum_to_one(self):
        fm = MK.compute(dist())
        rows = MK.outcomes(fm, fm, "Fav", "Dog")
        groups = {g for g, *_ in rows}
        for g in ("winner", "sets", "nsets", "sethcp", "set1", "set2", "set3", "s1score", "s2score", "combo", "parity", "anyset"):
            self.assertIn(g, groups)
        for g in MK.PAIRED:
            ps = [p for gg, _n, p, _pl in rows if gg == g]
            for i in range(0, len(ps), 2):
                self.assertAlmostEqual(ps[i] + ps[i + 1], 1.0)
        dog_set = [n for g, n, _p, _pl in rows if g == "s1score" and n.startswith("Dog")]
        self.assertEqual(dog_set, ["Dog 6:3"])                       # рахунок сету слабшої — з її боку


class BinsTests(ModelCase):
    def test_model_bins_carry_set_histograms_and_old_bins_still_load(self):
        ctx = core_ctx()
        bn = next(iter(ctx["bins"].values()))
        self.assertEqual(len(bn), 11)
        self.assertTrue(all(isinstance(k, int) for k in bn[8]))      # гейми — цілі ключі після JSON
        for bn in ctx["bins"].values():
            self.assertEqual(sum(bn[6].values()), bn[0])            # кожен матч біни має рахунок за сетами
            self.assertEqual(sum(bn[7].values()), bn[0])
            self.assertEqual(sum(bn[10].values()), bn[0])           # і послідовність сетів (T-029)
            for k, v in bn[10].items():                             # послідовність узгоджена з рахунком за сетами
                self.assertIn(k, ("WW", "WLW", "LWW", "LL", "WLL", "LWL"))
            self.assertEqual(bn[10].get("WW", 0), bn[6].get("2-0", 0))
            self.assertEqual(bn[10].get("LL", 0), bn[6].get("0-2", 0))
            self.assertEqual(bn[10].get("WLW", 0) + bn[10].get("LWW", 0), bn[6].get("2-1", 0))
        d = core_dist(ctx["bins"], 0.7, 0)
        self.assertAlmostEqual(sum(d["P"].values()), 1.0)
        self.assertAlmostEqual(sum(d["GD"].values()), 1.0)
        self.assertAlmostEqual(sum(d["SQ"].values()), 1.0)
        d10 = core_dist({k: v[:10] for k, v in ctx["bins"].items()}, 0.7, 0)    # модель T-027: без послідовності
        self.assertIn("P", d10)
        self.assertNotIn("SQ", d10)
        old = {k: v[:6] for k, v in ctx["bins"].items()}            # модель до T-027: розподіли є, сетів немає
        d0 = core_dist(old, 0.7, 0)
        self.assertNotIn("P", d0)
        self.assertAlmostEqual(d0["pw"], d["pw"])                    # старі поля не змінились
        self.assertEqual(d0["T"], d["T"])

    def test_old_model_json_bins_load_and_match_has_no_breakdown(self):
        from itfbot import model
        raw = dict(model._CORE_RAW)
        raw["bins"] = {k: v[:6] for k, v in raw["bins"].items()}
        ctx = core_ctx()
        c0 = _ctx_from(raw, model._DQ_RAW, ctx["elo"], ctx["tot"], ctx["pt"])
        ev = core_match(c0, FAV_B, FAV_A, "Hard", TODAY.toordinal())
        self.assertIsNone(ev["full"])
        self.assertIn("перебудуй", "\n".join(MK.card_lines(dict(ev))).lower())

    def test_breakdown_uses_shifted_share(self):
        from unittest import mock
        ctx = core_ctx()
        with mock.patch("itfbot.core.match.FULL_SHIFT", 0.0):
            ev0 = core_match(ctx, FAV_B, FAV_A, "Hard", TODAY.toordinal())
        ev = core_match(ctx, FAV_B, FAV_A, "Hard", TODAY.toordinal())
        self.assertAlmostEqual(ev0["full"][0]["pw"], ev0["mk"]["pw"])          # без зсуву розклад = основний розподіл
        self.assertLess(ev["full"][0]["sets"]["2-0"], ev0["full"][0]["sets"]["2-0"])   # поправка зменшує перевагу сильної
        self.assertAlmostEqual(ev["mk"]["pw"], ev0["mk"]["pw"])                # тотали й відбір без змін
        self.assertEqual(ev["lines"], ev0["lines"])
        self.assertEqual(ev["verdict"], ev0["verdict"])

    def test_card_prints_full_breakdown(self):
        code, out, _ = run_cli("card", FAV_A, FAV_B, "--surface", "Hard", "--date", "2026-11-14", "--no-log")
        self.assertEqual(code, 0)
        for s in ("ПОВНИЙ РОЗКЛАД", "Рахунок за сетами", "Кількість сетів", "Переможниця 1-го сету", "Переможниця 2-го сету",
                  "Фора за геймами", "Точний рахунок 1-го сету", "Точний рахунок 2-го сету", "Індивідуальний тотал слабкої"):
            self.assertIn(s, out)
        self.assertIn("ТОТАЛИ", out)                                 # старі розділи лишились
        self.assertIn("ПРОГНОЗ З ПОПРАВКОЮ", out)

    def test_telegram_match_message_all_markets_without_odds(self):
        """Рішення власника 08.12.2026: усі ринки як у конторі, без кефів — найімовірніший результат і його P."""
        import re
        ev = core_match(core_ctx(), FAV_B, FAV_A, "Hard", TODAY.toordinal())
        ev["meta"], ev["wd"] = {"when": "", "t": "W15"}, 2
        msg = TG._match_msg(ev)
        for s in ("Победитель:", "Счёт по сетам: ", "Сетов: ", "Гандикап по сетам: ", "1-й сет: ", "2-й сет: ",
                  "Всего геймов: ≈", "Геймы ", "Фора по геймам: ", "Чёт/нечет: "):
            self.assertIn(s, msg)
        self.assertRegex(msg, r"\n➡ (ГЛАВНЫЙ ВЫБОР: .+ — (\d+|<1|>99) %|Главного выбора нет)")
        self.assertNotIn("→", msg)                                    # мінімальних кефів немає
        self.assertNotRegex(msg, r"\d\.\d\d")                         # і жодного кефа взагалі
        self.assertNotIn("18.5", msg)                                # лінію 18.5 не радимо (рішення 26.11.2026)
        self.assertLessEqual(len(msg), 3800)
        fm = ev["full"][0]
        sets = re.search(r"Счёт по сетам: (\d:\d) — ", msg)[1]
        self.assertEqual(sets.replace(":", "-"), max(fm["sets"], key=fm["sets"].get))    # найімовірніший рахунок першим
        ev["full"] = None                                            # стара модель: лише тотал і головний вибір
        msg0 = TG._match_msg(ev)
        self.assertIn("Всего геймов: ≈", msg0)
        self.assertNotIn("Победитель", msg0)
        self.assertIn("➡ ", msg0)

    def test_telegram_short_block(self):
        ev = core_match(core_ctx(), FAV_B, FAV_A, "Hard", TODAY.toordinal())
        ev["meta"] = {"when": "", "t": "W15"}
        txt = "\n".join(TG.full_short(ev, 0.12))
        for s in ("РАСКЛАД", "Победа", "2:0", "3 сета", "Сеты за", "Счёт 1-го сета"):
            self.assertIn(s, txt)
        self.assertLessEqual(len(TG.full_short(ev, 0.12)), 6)
        ev["full"] = None
        self.assertEqual(TG.full_short(ev, 0.12), [])


class JournalTests(unittest.TestCase):
    def row(self, result, fav_won="1", **kw):
        fm = MK.compute(dist())
        r = {"total_games": "17", "fav_won": fav_won, "result": result}
        r.update(P._fm_cells((fm, fm)))
        r.update(kw)
        return r

    def test_cells_cover_columns(self):
        fm = MK.compute(dist())
        cells = P._fm_cells((fm, fm))
        self.assertEqual(set(cells), set(P.FM_COLS))
        self.assertEqual(cells["p20"], "0.750")
        self.assertTrue(cells["s1top"].startswith("6-2:0.500"))
        self.assertEqual(P._fm_cells(None), {})
        self.assertTrue(set(P.FM_COLS) <= set(P.COLS))

    def test_fact_from_result_with_match_tiebreak(self):
        f = P._fm_fact(self.row("6-2 3-6 1-0"))
        self.assertEqual(f["pat"], "2-1")
        self.assertEqual((f["s1"], f["s2"]), ("6-2", "3-6"))
        self.assertEqual(f["mar"], 4 - 3 + 0)                        # матч-тайбрейк у гейми не входить
        self.assertEqual(f["gd"], 8)
        self.assertEqual(f["s1g"], 8)
        self.assertEqual(P._fm_fact(self.row("2-6 2-6", fav_won="0"))["pat"], "0-2")

    def test_no_fact_when_direction_unknown_or_inconsistent(self):
        self.assertIsNone(P._fm_fact(self.row("6-2 6-3", fav_won="")))
        self.assertIsNone(P._fm_fact(self.row("6-2 6-3", fav_won="0")))
        self.assertIsNone(P._fm_fact(self.row("6-2 6-3", total_games="RET")))

    def test_new_t029_columns_graded(self):
        got = P.fm_outcomes(self.row("6-2 6-3", total_games="17"))
        combo = {p: y for n, p, y in got if n == "1-й сет / матч"}
        self.assertEqual(combo, {0.75: 1, 0.0: 0, 0.25: 0})          # FF зайшло (FD і DD по 0.0 — обидва не зайшли)
        self.assertEqual([y for n, _p, y in got if n == "тотал чётный"], [0])        # 17 — непарне
        gf = {p: y for n, p, y in got if n == "сильная меньше"}
        self.assertTrue(gf)
        f = P._fm_fact(self.row("2-6 6-3 6-1"))
        self.assertEqual((f["gf"], f["won"]), (14, True))

    def test_outcomes_graded(self):
        got = {(n, p): y for n, p, y in P.fm_outcomes(self.row("6-2 6-3"))}
        self.assertEqual(got[("2:0", 0.75)], 1)
        self.assertEqual(got[("3 сета", 0.25)], 0)
        self.assertEqual(got[("1-й сет фаворитки", 0.75)], 1)
        self.assertEqual(got[("счёт 1-го сета (самый вероятный)", 0.5)], 1)
        hc = [(p, y) for n, p, y in P.fm_outcomes(self.row("6-2 6-3")) if n == "фора фаворитки"]
        self.assertEqual(len(hc), len(P.FM_HCP))
        self.assertTrue(all(y == 1 for _p, y in hc[:3]))             # різниця 7: −3.5, −4.5, −5.5 зайшли
        self.assertEqual(hc[-1][1], 0)                               # −8.5 ні

    def test_review_shows_other_markets(self):
        r = self.row("6-2 6-3", match_day=(TODAY - datetime.timedelta(days=1)).isoformat(), verdict="КАНДИДАТ", fav="F", dog="D", start="")
        r.update({"u16.5": "0.65", "m16.5": "0.70"})
        txt = P.review_text([r])
        self.assertIn("Остальные рынки", txt)
        self.assertIn("2:0 75% ✔", txt)
        old = {k: v for k, v in r.items() if k not in P.FM_COLS}    # рядок до T-027: розбір як раніше, без нових рядків
        self.assertNotIn("Остальные рынки", P.review_text([old]))


class RecordTests(ModelCase):
    def test_record_writes_market_columns(self):
        ev = core_match(core_ctx(), FAV_B, FAV_A, "Hard", (TODAY + datetime.timedelta(days=1)).toordinal())
        ev["meta"] = {"when": "", "t": "W15"}
        P.record([ev])
        row = P.read()[0]
        for c in P.FM_COLS:
            self.assertNotEqual(row[c], "", c)
        old = fake_ev(TODAY + datetime.timedelta(days=2), n1="Cara Delta", n2="Dana Echo")   # подія без розкладу (стара модель)
        P.record([old])
        row2 = [r for r in P.read() if r["p1"] == "Cara Delta"][0]
        self.assertEqual(row2["p20"], "")


if __name__ == "__main__":
    unittest.main()

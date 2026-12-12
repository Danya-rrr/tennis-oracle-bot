"""Прогноз без кефів (itfbot/pick.py, рішення власника 08.12.2026): медіана й найвужчий проміжок, головний вибір,
рейтинг надійності даних, повідомлення матчу, колонки журналу й розбір, юніорські матчі в оцінці розкладу. Мережі немає."""
import argparse, csv, datetime, os, random, shutil, unittest
from unittest import mock

import helpers
from helpers import FAV_B, future_iso
from test_core_cmds import CoreBase, sched_item
from test_markets import dist
from test_predictions import TODAY, YDAY, fake_ev, tg_ev
from itfbot import calibration as cal, core_cmds, junior, pick as PK
from itfbot import junior as J
from itfbot.config import DEFAULT_TAX, PICK_P, REL_BLUE_DOG_N, REL_BLUE_W, REL_FRESH_DAYS, REL_GREEN, REL_YELLOW
from itfbot.core import markets as MK
from itfbot.core.match import _core_index, core_ctx
from itfbot.integrations import telegram as T
from itfbot.journals import predictions as P


def mass(h, a, b):
    return sum(v for k, v in h.items() if a <= k <= b)


def rand_dist(rnd):
    """Випадковий розподіл: 1–25 цілих з пропусками, частина ваг нульова, сума не обов'язково 1."""
    keys = rnd.sample(range(-15, 40), rnd.randint(1, 25))
    h = {k: (0.0 if rnd.random() < 0.15 else rnd.random() ** 2) for k in keys}
    if not any(h.values()):
        h[keys[0]] = 1.0
    return h


class MedianRange(unittest.TestCase):
    def test_examples(self):
        h = {14: 0.1, 15: 0.2, 16: 0.3, 17: 0.25, 19: 0.15}
        self.assertEqual(PK.median(h), 16)
        self.assertEqual(PK.top_range(h), (16, 17))                # (15, 16) теж ширини 1, але 0.5 < 0.55
        self.assertEqual(PK.top_range(h, 0.56), (15, 17))          # ширина 2: 0.75 проти 0.6 у (14, 16)
        self.assertEqual(PK.top_range({3: 1.0}), (3, 3))
        self.assertEqual(PK.top_range(h, 1.0), (14, 19))
        self.assertEqual(PK.median({5: 0.0, 7: 2.0}), 7)            # нульова маса не рахується
        with self.assertRaises(ValueError):
            PK.median({1: 0.0})

    def test_tie_same_width_and_mass_prefers_closer_to_median_then_left(self):
        h = {0: 0.25, 1: 0.25, 2: 0.25, 3: 0.25}
        self.assertEqual(PK.median(h), 1)
        self.assertEqual(PK.top_range(h), (0, 1))                  # (0,1) і (1,2) однаково близько до 1 -> лівіше
        h = {0: 0.1, 1: 0.2, 2: 0.4, 3: 0.2, 4: 0.1}
        self.assertEqual(PK.top_range(h, 0.6), (1, 2))             # (1,2) і (2,3) по 0.6, медіана 2 -> лівіше
        self.assertEqual(PK.top_range(h, 0.8), (1, 3))

    def test_range_always_contains_median(self):
        """Обидві половини рівно по 0.5: найвужчий проміжок з масою 0.5 без умови був би (11, 12) — справа від
        медіани, і в повідомленні вийшло б «≈10 (чаще 11–12)». Тепер проміжок обов'язково містить медіану."""
        h = {0: 0.3, 10: 0.2, 11: 0.25, 12: 0.25}
        self.assertEqual(PK.median(h), 10)
        self.assertEqual(PK.top_range(h, 0.5), (10, 12))
        self.assertEqual(PK.top_range(h, 0.6), (10, 12))
        M = {7: 0.5, 4: 0.25, 6: 0.25}                             # раніше «≈6 (чаще 7)»
        self.assertEqual((PK.median(M), PK.top_range(M)), (6, (6, 7)))

    def test_properties_on_random_distributions(self):
        rnd = random.Random(20261208)
        for _ in range(400):
            h = rand_dist(rnd)
            tot = sum(h.values())
            support = sorted(k for k, v in h.items() if v > 0)
            m = PK.median(h)
            self.assertIn(m, support)
            self.assertGreaterEqual(mass(h, -999, m), tot / 2 - 1e-9)          # медіана: ≥ половини з кожного боку
            self.assertGreaterEqual(mass(h, m, 999), tot / 2 - 1e-9)
            for target in (0.0, 0.3, 0.5, 0.6, 0.8, 1.0):
                a, b = PK.top_range(h, target)
                self.assertTrue(a <= b and a in support and b in support)
                self.assertTrue(a <= m <= b, (h, target))                      # медіана всередині за будь-якої mass
                got = mass(h, a, b)
                self.assertGreaterEqual(got, target * tot - 1e-9)
                for x in support:                       # немає вужчого з медіаною і тією ж масою
                    for y in support:
                        if x <= m <= y and mass(h, x, y) >= target * tot - 1e-12:
                            self.assertGreaterEqual(y - x, b - a, (h, target))
                            if y - x == b - a:                                 # при рівній ширині маса не більша
                                self.assertLessEqual(mass(h, x, y), got + 1e-9)


def lines(p_by_line):
    return [(L, p, max(p - 0.04, 0.01), 2.0) for L, p in p_by_line.items()]


LOW = {13.5: 0.30, 14.5: 0.40, 15.5: 0.50, 16.5: 0.55, 17.5: 0.60, 18.5: 0.65}   # жодна «менше» з поправкою не дає 70 %


class MainPick(unittest.TestCase):
    def ev(self, p_lines=LOW, hcp=None, T=None, pw=0.6, full_pw=None):
        e = {"fav": "Anna Strong", "dog": "Bea Weak", "lines": lines(p_lines), "mk": {"pw": pw, "d": {"T": T or {}}}}
        if hcp is not None or full_pw is not None:
            fm = {"hcp": {h: 0.0 for h in MK.HCP_LINES}, "pw": full_pw if full_pw is not None else pw}
            fm["hcp"].update(hcp or {})
            e["full"] = (fm, fm)
        return e

    def test_step1_lowest_under_line_with_calibrated_p(self):
        e = self.ev({**LOW, 15.5: 0.80, 16.5: 0.85, 17.5: 0.9}, hcp={5.5: 0.95})
        code, txt, p = PK.main_pick(e)
        self.assertEqual((code, txt), ("U15.5", "меньше 15.5"))
        self.assertAlmostEqual(p, cal.under(0.80))
        self.assertGreaterEqual(p, PICK_P)
        self.assertIsNone(PK.main_pick(self.ev({**LOW, 13.5: 0.95})))        # 13.5 не в PICK_LOW_LINES

    def test_step2_biggest_handicap_from_min_without_calibration(self):
        e = self.ev(hcp={2.5: 0.97, 3.5: 0.9, 4.5: 0.8, 5.5: 0.70, 6.5: 0.69})
        self.assertEqual(PK.main_pick(e), ("H5.5", "Strong −5.5 по геймам", 0.70))
        e = self.ev(hcp={2.5: 0.97}, full_pw=0.5)                    # фора нижче PICK_HCP_MIN не береться
        self.assertIsNone(PK.main_pick(e))

    def test_step3_high_lines_from_total_distribution_skip_18_5(self):
        T = {15: 0.4, 18: 0.45, 22: 0.15}                                           # сира P(<19.5) = 0.85
        code, txt, p = PK.main_pick(self.ev(T=T))
        self.assertEqual((code, txt), ("U19.5", "меньше 19.5"))
        self.assertAlmostEqual(p, cal.under(0.85))
        with mock.patch.object(PK, "PICK_HIGH_LINES", (18.5, 19.5)):
            self.assertEqual(PK.main_pick(self.ev(T=T))[0], "U19.5")               # 18.5 — NO_ADVICE_LINES
        T2 = {15: 0.4, 20: 0.45, 22: 0.15}                                          # 19.5: 0.4, 20.5: 0.85
        self.assertEqual(PK.main_pick(self.ev(T=T2))[0], "U20.5")

    def test_no_advice_lines_skipped_on_steps_1_and_3(self):
        """Лінії calibration.NO_ADVICE_LINES головним вибором не стають ні на ступені 1 (14.5–17.5), ні на ступені 3."""
        e = self.ev({**LOW, 15.5: 0.80, 16.5: 0.85})
        self.assertEqual(PK.main_pick(e)[0], "U15.5")
        with mock.patch.object(cal, "NO_ADVICE_LINES", (15.5,)):
            self.assertEqual(PK.main_pick(e)[0], "U16.5")
        with mock.patch.object(cal, "NO_ADVICE_LINES", (15.5, 16.5)):
            self.assertIsNone(PK.main_pick(e))                                     # 17.5 = 0.60 < порога
        T = {15: 0.4, 18: 0.45, 22: 0.15}                                           # сира P(<19.5) = P(<20.5) = 0.85
        self.assertEqual(PK.main_pick(self.ev(T=T))[0], "U19.5")
        with mock.patch.object(cal, "NO_ADVICE_LINES", (19.5,)):
            self.assertEqual(PK.main_pick(self.ev(T=T))[0], "U20.5")
        with mock.patch.object(cal, "NO_ADVICE_LINES", PK.PICK_HIGH_LINES):
            self.assertIsNone(PK.main_pick(self.ev(T=T)))

    def test_step4_favourite_win_and_none(self):
        self.assertEqual(PK.main_pick(self.ev(full_pw=0.9, hcp={})), ("W", "победа Strong", 0.9))
        self.assertEqual(PK.main_pick(self.ev(pw=1.0)), ("W", "победа Strong", 0.99))     # без розкладу — mk["pw"] ≤ 0.99
        self.assertIsNone(PK.main_pick(self.ev(pw=0.69)))
        self.assertIsNone(PK.main_pick({"fav": "A B", "lines": [], "mk": {}}))

    def test_code_text(self):
        self.assertEqual([PK.code_text(c) for c in ("U19.5", "H4.5", "W")],
                         ["меньше 19.5", "фора −4.5", "победа фаворитки"])


def rel_ev(n_fav=40, n_dog=40, age=3, n_eff=600, st=None, neg=(), data=(), junior_=None, excl=()):
    e = {"fav": "Anna Strong", "dog": "Bea Weak", "F": {"n": n_fav, "age": age if n_fav else None},
         "D": {"n": n_dog, "age": age if n_dog else None}, "mk": {"n": n_eff, "n_eff": n_eff}, "meta": {},
         "neg": list(neg), "data": list(data), "excl": list(excl)}
    if st is not None:
        e["meta"]["st"] = st
    if junior_:
        e["junior"] = junior_
    return e


class Reliability(unittest.TestCase):
    def test_full_data_is_100_and_formula(self):
        self.assertEqual(PK.reliability(rel_ev()), (100, "🟢", []))
        s, _c, why = PK.reliability(rel_ev(n_dog=15, age=97, n_eff=250))
        fresh = (180 - 97) / (180 - 14)                                             # лінійно між 14 і 180 днями
        sF, sD = 0.6 * 1 + 0.4 * fresh, 0.6 * 0.5 + 0.4 * fresh     # у фаворитки n ≥ 30, свіжість та сама
        self.assertEqual(s, round(80 * (0.7 * min(sF, sD) + 0.3 * max(sF, sD)) + 10 * 0.5 + 10))
        self.assertIn("мало матчей у Weak: 15", why)
        self.assertIn("Weak давно не играла: 97 дн.", why)
        self.assertIn("мало похожих матчей: 250", why)

    def test_unknown_player_counts_zero(self):
        """Слабкої немає в базі: 0 дорослих матчів < REL_BLUE_DOG_N — 🔵, її частка схеми 🔵 нульова."""
        s, c, why = PK.reliability(rel_ev(n_dog=0, n_eff=600))
        self.assertEqual((s, c), (60 + 0 + 10 + 10, "🔵"))
        self.assertIn("Weak: нет в базе", why)
        s, c, _why = PK.reliability(rel_ev(n_fav=0, n_dog=40, n_eff=600))       # фаворитки немає — звичайна схема
        self.assertEqual((s, c), (round(80 * 0.3 + 10 + 10), "🔴"))

    def test_borders_70_and_45(self):
        self.assertEqual(PK.reliability(rel_ev(n_eff=0, neg=[("odds_gap", (0.4, 0.8))]))[:2], (70, "🟢"))
        self.assertEqual(PK.reliability(rel_ev(n_dog=29, n_eff=0, neg=[("odds_gap", ())]))[:2], (69, "🟡"))
        self.assertEqual(PK.reliability(rel_ev(n_eff=0, st=("heur", "ok"), neg=[("odds_gap", ())]))[:2], (45, "🟡"))
        self.assertEqual(PK.reliability(rel_ev(n_eff=0, st=("heur", "ok"), neg=[("odds_gap", ())],
                                                data=[("db_old", ())]))[:2], (35, "🔴"))
        self.assertEqual([PK.color(x) for x in (REL_GREEN, REL_GREEN - 1, REL_YELLOW, REL_YELLOW - 1)],
                         ["🟢", "🟡", "🟡", "🔴"])

    def test_penalties_and_name_status(self):
        base = PK.reliability(rel_ev())[0]
        self.assertEqual(PK.reliability(rel_ev(st=("ok", "ok")))[0], base)                # поле є і точне = поля немає
        s, _c, why = PK.reliability(rel_ev(st=("ok", "heur")))
        self.assertEqual(s, base - 10 - 15)                                                # без бонусу точності і штраф
        self.assertIn("имя угадано среди тёзок", why)
        self.assertEqual(PK.reliability(rel_ev(data=[("db_old", ("01.10.2026", 60))]))[0], base - 10)
        s, _c, why = PK.reliability(rel_ev(junior_={"Bea Weak": 7}))
        self.assertEqual(s, base - 10)
        self.assertIn("учтены юниорские матчи", why)
        worst = rel_ev(n_fav=0, n_dog=0, n_eff=0, st=("heur", "heur"), neg=[("odds_gap", ())])
        self.assertEqual(PK.reliability(worst)[0], 0)                               # обрізано знизу

    def test_blue_formula_and_threshold(self):
        """Рішення власника 08.12.2026: у слабкої < REL_BLUE_DOG_N дорослих матчів — 🔵 і своя схема
        60·фаворитка + 20·слабка (повна від 10 матчів) + 10·вибірка + 10 за імена, штрафи ті самі."""
        lo, hi = REL_FRESH_DAYS
        for n_dog, age, n_eff in ((5, 97, 250), (9, 3, 600), (1, 200, 0)):
            fresh = 1.0 if age <= lo else max(0.0, (hi - age) / (hi - lo))
            sF, sD = 0.6 + 0.4 * fresh, 0.6 * min(n_dog / REL_BLUE_DOG_N, 1) + 0.4 * fresh
            w = REL_BLUE_W
            want = round(w[0] * sF + w[1] * sD + w[2] * min(n_eff / 500, 1) + w[3])
            s, c, why = PK.reliability(rel_ev(n_dog=n_dog, age=age, n_eff=n_eff))
            self.assertEqual((s, c), (want, PK.BLUE), (n_dog, age, n_eff))
            self.assertIn(f"мало матчей у Weak: {n_dog}", why)
        self.assertEqual(PK.reliability(rel_ev(n_dog=9))[:2], (99, PK.BLUE))           # 60 + 20·0.94 + 10 + 10
        self.assertEqual(PK.reliability(rel_ev(n_dog=10))[1], PK.GREEN)            # 10 дорослих — звичайна схема
        base = PK.reliability(rel_ev(n_dog=5))[0]
        s, c, _why = PK.reliability(rel_ev(n_dog=5, st=("ok", "heur"), data=[("db_old", ())]))
        self.assertEqual((s, c), (base - 10 - 15 - 10, PK.BLUE))                    # без бонусу імен і штрафи
        self.assertEqual(PK.reliability(rel_ev(n_fav=0, n_dog=0, n_eff=0, st=("heur", "heur"),
                                               neg=[("odds_gap", ())]))[:2], (0, PK.BLUE))   # обрізано знизу

    def test_blue_counts_adult_matches_but_scores_with_juniors(self):
        """Колір — за дорослими матчами (ev["alt"]["D"]["n"]), частка слабкої в числі — з юніорськими (ev["D"]["n"])."""
        e = rel_ev(n_dog=12, junior_={"Bea Weak": 20})
        e["alt"] = rel_ev(n_dog=4)
        s, c, why = PK.reliability(e)
        self.assertEqual((s, c), (60 + 20 + 10 + 10 - 10, PK.BLUE))                # nD = 12 ≥ 10; штраф junior
        self.assertIn("учтены юниорские матчи", why)
        e["alt"] = rel_ev(n_dog=10)                                                  # дорослих 10: не 🔵
        self.assertNotEqual(PK.reliability(e)[1], PK.BLUE)
        e2 = rel_ev(n_dog=12, junior_={"Anna Strong": 20})                          # без юніорських фаворитка інша
        e2["alt"] = dict(rel_ev(n_fav=40, n_dog=3), fav="Bea Weak", dog="Anna Strong")
        self.assertEqual(J.adult_dog_n(e2), 3)
        self.assertEqual(PK.reliability(e2)[1], PK.BLUE)
        e2["alt"] = dict(rel_ev(n_fav=6, n_dog=40), fav="Bea Weak", dog="Anna Strong")
        self.assertEqual(J.adult_dog_n(e2), 6)                                       # слабка ev — фаворитка alt
        self.assertEqual(PK.reliability(e2)[1], PK.BLUE)

    def test_ambiguous_name_is_always_red(self):
        for e in (rel_ev(st=("amb", "amb")), rel_ev(excl=[("amb", ())]), rel_ev(n_dog=0, st=("ok", "amb"))):
            s, c, why = PK.reliability(e)
            self.assertEqual(c, "🔴")
            self.assertLess(s, REL_YELLOW)
            self.assertIn("имя неоднозначно: несколько тёзок в базе", why)


def full_ev(**kw):
    e = tg_ev("12:00", 0.55)
    fm = MK.compute(dist(**kw))
    e["full"] = (fm, fm)
    return e


class MatchMessage(unittest.TestCase):
    def test_all_rows_from_breakdown_without_odds(self):
        msg = T._match_msg(full_ev())
        lines = msg.splitlines()
        self.assertTrue(lines[0].startswith("🟢 89/100 · 12:00 · W35 Town"), lines[0])
        self.assertEqual(lines[1:3], ["STRONG (сильная) — Weak (слабая)", ""])
        rows = ["Победитель: Strong", "Счёт по сетам: 2:0", "Гандикап по сетам: Strong −1.5", "Всего геймов: 17",
                "Геймы Strong: 12", "Геймы Weak: 5"]
        start = lines.index(rows[0])
        self.assertEqual(lines[start:start + len(rows)], rows)
        self.assertEqual(lines[start + len(rows)], "Гандикап по геймам: Strong −" + PK.handicap_pick(full_ev())[0][1:])
        self.assertTrue(lines[3].startswith("➡️ ГЛАВНЫЙ ВЫБОР: "), lines[3])
        for gone in ("%", "чаще", "≈", "Сетов:", "1-й сет", "2-й сет", "3-й сет", "Чёт/нечет"):
            self.assertNotIn(gone, msg)
        self.assertNotIn("→", msg)
        self.assertNotRegex(msg, r"\d\.\d\d")
        self.assertNotIn("18.5", msg)                                # лінію 18.5 не радимо (рішення 26.11.2026)
        self.assertLessEqual(len(msg), 3800)

    def test_weaker_side_shown_when_more_likely(self):
        e = full_ev(S={"3-6": 0.75, "6-2": 0.25}, P={"2-0": 0.2, "0-2": 0.8}, S2={"2-6": 0.8, "6-1": 0.2}, pw=0.2)
        msg = T._match_msg(e)
        for row in ("Победитель: Weak", "Гандикап по сетам: Weak +1.5", "Счёт по сетам: 0:2"):
            self.assertIn(row, msg.splitlines())

    def test_main_choice_shows_two_lines(self):
        e = tg_ev("12:00", 0.80)                                     # «меньше 16.5» набирает поріг і
        fm = MK.compute(dist())                                      # фора −5.5 теж
        e["full"] = (fm, fm)
        self.assertEqual(T._match_msg(e).splitlines()[3:6],
                         ["➡️ ГЛАВНЫЙ ВЫБОР: Strong −5.5 по геймам", "           Сумма геймов <16.5", ""])
        self.assertEqual(PK.main_pick(e)[0], "U16.5")                # у журнал — один, за старим порядком

    def test_high_total_is_shown_only_without_handicap_and_low_total(self):
        e = full_ev()                                                # фора є, низьке «меньше» порогу не набирає
        e["mk"]["d"] = {"T": {16: 1.0}}                              # а високе «меньше 19.5» набирає
        self.assertEqual([p[0] for p in PK.shown_picks(e)], [PK.handicap_pick(e)[0]])
        e["full"] = None                                             # форы нема: лишається вибір журналу
        self.assertEqual([p[0] for p in PK.shown_picks(e)], ["U19.5"])
        self.assertEqual(PK.main_pick(e)[0], "U19.5")

    def test_main_choice_single_line_and_wording(self):
        e = full_ev()
        hcp, under = PK.handicap_pick(e), PK.main_pick(e)
        got = PK.shown_picks(e)
        self.assertIn(under, got)                                    # вибір журналу завжди серед показаних
        self.assertEqual(got[0], hcp)
        want = [f"➡️ ГЛАВНЫЙ ВЫБОР: {T._pick_text(got[0])}"] + [f"           {T._pick_text(p)}" for p in got[1:]]
        self.assertEqual(T._match_msg(e).splitlines()[3:3 + len(want)], want)
        self.assertEqual(T._pick_text(("U16.5", "меньше 16.5", 0.8)), "Сумма геймов <16.5")
        self.assertEqual(T._pick_text(("W", "победа Strong", 0.8)), "Победа Strong")
        none = tg_ev("12:00", 0.20)
        none["mk"]["pw"] = 0.55
        self.assertIn("➡️ Главного выбора нет", T._match_msg(none).splitlines())

    def test_margin_wording(self):
        self.assertEqual(T._margin({-3: 0.6, 1: 0.4}, "Strong", "Weak"),
                         ["Фора по геймам: Weak выигрывает на ≈3 (чаще 3)"])
        self.assertEqual(T._margin({-1: 0.3, 2: 0.4, 5: 0.3}, "Strong", "Weak"),
                         ["Фора по геймам: Strong выигрывает на ≈2 (чаще от -1 до +2 в её пользу)"])
        self.assertIn("поровну", T._margin({-1: 0.3, 0: 0.4, 1: 0.3}, "Strong", "Weak")[0])
        self.assertEqual(T._margin({}, "Strong", "Weak"), [])

    def test_red_and_blue_rating_explain_reasons(self):
        msg = T._match_msg(tg_ev("12:00", 0.80, n_dog=12, age=170, n_eff=0, st=("heur", "ok")))
        self.assertTrue(msg.startswith("🔴 "), msg)
        self.assertIn("ℹ Рейтинг снижен: Strong давно не играла: 170 дн.", msg)
        self.assertIn("имя угадано среди тёзок", msg)
        msg = T._match_msg(tg_ev("12:00", 0.80, n_dog=0))
        self.assertTrue(msg.startswith("🔵 80/100 "), msg)
        self.assertIn("ℹ Рейтинг снижен: Weak: нет в базе", msg)

    def test_suspicious_odds_warning_without_numbers(self):
        """Рішення власника 08.12.2026: попередження про підозріло високий кеф повернуто, але без чисел кефа."""
        e = tg_ev("12:00", 0.80)
        e["bets"] = [{"kind": "U", "key": 16.5, "odds": 2.40}]                       # P з поправкою − 1/2.40 ≥ 0.15
        self.assertGreaterEqual(cal.under(0.80) - 1 / 2.40, T.SUSPECT_GAP)
        msg = T._match_msg(e)
        self.assertIn("⚠ Рынок оценивает «меньше 16.5» намного ниже модели — проверь новости и состав", msg)
        self.assertNotIn("2.40", msg)
        self.assertNotIn("2.4", msg)
        self.assertNotRegex(msg, r"\d\.\d\d")
        e["bets"] = [{"kind": "U", "key": 16.5, "odds": 1.30}, {"kind": "H", "key": 4.5, "odds": 9.0}]
        self.assertNotIn("Рынок оценивает", T._match_msg(e))

    def test_percent_format(self):
        self.assertEqual([T._pct(x) for x in (0.004, 0.5, 0.864, 0.996)], ["<1 %", "50 %", "86 %", ">99 %"])


class JournalColumns(helpers.TmpCase):
    def future(self):
        return (datetime.datetime.now() + datetime.timedelta(hours=5)).timestamp()

    def test_new_columns_written(self):
        e = fake_ev(TODAY, 0.75, self.future())
        e2 = fake_ev(TODAY, 0.75, self.future(), n1="Xena Yellow", n2="Zoe Wills")
        e2["junior"], e2["alt"] = {"Zoe Wills": 5, "Xena Yellow": 2}, fake_ev(TODAY, 0.60, self.future())
        P.record([e, e2])
        rows = {r["p1"]: r for r in P.read()}
        r = rows[helpers.FAV_A]
        pk = PK.main_pick(e)
        self.assertEqual((r["rel"], r["pick"], r["pick_p"]), (str(PK.reliability(e)[0]), pk[0], f"{pk[2]:.3f}"))
        self.assertEqual((r["junior_n"], r["alt_pick"], r["alt_pick_p"], r["alt_fav"]), ("", "", "", ""))
        self.assertEqual(r["rel_color"], P.REL_CODES[PK.reliability(e)[1]])
        r2 = rows["Xena Yellow"]
        apk = PK.main_pick(e2["alt"])
        self.assertEqual((r2["junior_n"], r2["alt_pick"], r2["alt_pick_p"]), ("7", apk[0], f"{apk[2]:.3f}"))
        self.assertEqual(r2["alt_fav"], e2["alt"]["fav"])                    # коди H*/W в alt_pick — про неї
        self.assertIn(r2["rel_color"], "GYBR")
        self.assertEqual(list(r2)[-len(P.PICK_COLS):], P.PICK_COLS)

    def test_old_journal_without_new_columns_is_read_and_rewritten_without_loss(self):
        old_cols = [c for c in P.COLS if c not in P.PICK_COLS] + ["note"]
        P.record([fake_ev(TODAY, 0.75, self.future())])
        r, = P.read()
        r = {k: v for k, v in r.items() if k in old_cols}
        r["note"] = "ручна"
        with open(P.PRED_LOG, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=old_cols)
            w.writeheader()
            w.writerow(r)
        before = P.read()[0]
        self.assertNotIn("rel", before)
        P.record([fake_ev(TODAY, 0.70, self.future(), n1="Xena Yellow", n2="Zoe Wills")])   # інший матч
        got = {x["p1"]: x for x in P.read()}
        old = got[helpers.FAV_A]
        self.assertEqual({k: old[k] for k in before}, before)
        self.assertEqual([old[c] for c in P.PICK_COLS], [""] * len(P.PICK_COLS))
        self.assertTrue(got["Xena Yellow"]["pick"])
        with open(P.PRED_LOG, encoding="utf-8-sig") as f:
            self.assertEqual(f.readline().strip().split(","), P.COLS + ["note"])


def done_row(pick, total, result="", fav_won="1", rel="80", junior_n="", verdict="КАНДИДАТ", rel_color=None):
    r = {"match_day": YDAY.isoformat(), "start": "", "fav": "F", "dog": "D", "verdict": verdict, "pick": pick,
         "pick_p": "0.750", "total_games": total, "result": result, "fav_won": fav_won, "rel": rel,
         "junior_n": junior_n,
         "u16.5": "0.65", "m16.5": "0.70"}
    if rel_color is not None:
        r["rel_color"] = rel_color
    return r


class PickReview(unittest.TestCase):
    def rows(self):
        return [done_row("U16.5", "15", "6-2 6-1"),                                     # зайшло
                done_row("U16.5", "18", "6-4 6-2", rel="50"),                           # ні
                done_row("H4.5", "15", "6-1 6-2", rel="30", junior_n="9"),              # різниця 9 > 4.5: зайшло
                done_row("H4.5", "15", "6-1 6-2", fav_won=""),                          # напрям рахунку невідомий
                done_row("W", "20", "4-6 3-6", fav_won="0", junior_n="9"),              # ні
                done_row("U19.5", "RET", "не доиграно"),                                # не рахується
                done_row("", "15", "6-1 6-2"),                                          # вибору немає
                done_row("U16.5", "14", "6-1 6-1", rel="80", rel_color="B")]            # 🔵 з колонки, не з числа

    def test_hits(self):
        self.assertEqual([P.pick_hit(r) for r in self.rows()], [True, False, True, None, False, None, None, True])
        self.assertIsNone(P.pick_hit(done_row("U16.5", "")))                           # результату ще немає

    def test_lines_overall_by_colour_and_junior(self):
        out = P.pick_lines(self.rows())
        self.assertEqual(out[0], "  Главный выбор: зашло 3 из 5 (60%)")
        self.assertEqual(out[1], "    по рейтингу: 🟢 1 из 2 (50%) · 🟡 0 из 1 (0%) · 🔵 1 из 1 (100%) · 🔴 1 из 1 (100%)")
        self.assertEqual(out[2], "    с юниорскими матчами: 1 из 2 (50%)")
        self.assertEqual(P.pick_lines([done_row("", "15")]), [])

    def test_chat_review_lists_only_pairs_that_were_sent(self):
        """Рішення власника 12.12.2026: у чатовому розборі дня — ті самі умови, що для прогнозів."""
        rows = [dict(done_row("U16.5", "15", "6-2 6-1", rel=rel, rel_color=col), fav=name, p20=p20)
                for name, rel, col, p20 in (("Green", "80", "G", "0.700"), ("Blue", "92", "B", "0.700"),
                                            ("Yellow", "60", "Y", "0.700"), ("Lowblue", "67", "B", "0.700"),
                                            ("Coin", "90", "G", "0.400"))]
        day = YDAY.isoformat()
        chat, full = P.review_text(rows, day, chat=True), P.review_text(rows, day)
        self.assertIn(": 2 (по условиям чата)", chat.splitlines()[0])
        self.assertIn(": 5 (кандидаты отбора)", full.splitlines()[0])
        listed = [ln for ln in chat.splitlines() if ln.startswith(("  ✔", "  ✘"))]
        self.assertEqual(sorted(ln.split()[1] for ln in listed), ["Blue", "Green"])
        self.assertIn("Главный выбор за день: зашло 2 из 2", chat)
        self.assertIn("Главный выбор (накоплено): зашло 5 из 5", chat)              # накопичене — по всіх

    def test_review_text_has_day_and_accumulated_lines(self):
        txt = P.review_text(self.rows(), YDAY.isoformat())
        self.assertIn("Главный выбор за день: зашло 3 из 5 (60%)", txt)
        self.assertIn("Главный выбор (накоплено): зашло 3 из 5 (60%)", txt)
        self.assertIn("🔵 1 из 1 (100%)", txt)
        self.assertIn("выбор меньше 16.5 75% ✔", txt)


def write_junior(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, ["tourney_date", "tourney_name", "surface", "winner_name", "loser_name", "score",
                               "round"])
        w.writeheader()
        w.writerows(rows)


class JuniorInScan(CoreBase):
    NEW = "Newbie Kid"

    def scan(self, items):
        ctx = core_ctx()
        _core_index(ctx)
        opts = argparse.Namespace(tax=DEFAULT_TAX, bankroll=None, min_share=0.5, min_score=0.0)
        return core_cmds._scan_items(ctx, items, [], None, opts).evs

    def item(self):
        return sched_item("Heddar H.", self.NEW, startTime=future_iso())

    def test_without_files_no_junior_fields(self):
        ev, = self.scan([self.item()])
        self.assertNotIn("junior", ev)
        self.assertNotIn("alt", ev)
        self.assertEqual(ev["meta"]["st"], ("ok", "none"))

    def test_with_file_both_forecasts_and_mark(self):
        d = self.path("data", "junior")
        self.addCleanup(shutil.rmtree, d, True)
        day = datetime.date.today()
        rows = [{"tourney_date": (day - datetime.timedelta(days=k)).strftime("%Y%m%d"), "tourney_name": "J60 Town",
                 "surface": "Hard", "winner_name": self.NEW, "loser_name": f"Kid {k}", "score": "6-1 6-1",
                 "round": "R16"}
                for k in (300, 200, 100)]
        base, = self.scan([self.item()])                                             # файлу ще немає
        write_junior(os.path.join(d, "a.csv"), rows)
        with mock.patch.object(junior, "load", wraps=junior.load) as load:
            evs = self.scan([self.item(), sched_item("Heddar H.", "Blinkova A.", startTime=future_iso())])
        self.assertEqual(load.call_count, 1)                                         # один раз на запуск
        ev = evs[0]
        self.assertEqual(ev["junior"], {self.NEW: 3})
        self.assertNotIn("junior", ev["alt"])
        self.assertNotEqual(ev["share"], ev["alt"]["share"])                         # юніорські справді рухають оцінку
        self.assertEqual(base["share"], ev["alt"]["share"])          # alt — та сама оцінка без юніорських
        self.assertEqual(base["mk"]["pu"], ev["alt"]["mk"]["pu"])
        self.assertNotIn("junior", evs[1])                                           # у Blinkova юніорських немає
        msg = T._match_msg(ev)
        self.assertIn(f"{FAV_B.split()[-1].upper()} (сильная) — Kid (слабая) 🎓", msg)
        self.assertIn("🎓 с юниорскими матчами Kid (3, вес 0.4). Без них: победитель Heddar", msg)
        out = []
        with mock.patch("builtins.print", lambda *a, **k: out.append(" ".join(map(str, a)))):
            core_cmds._print_prediction(1, ev, DEFAULT_TAX)
        self.assertTrue(any("🎓 з юніорськими матчами: Newbie Kid (3); без них: менше 16.5" in ln for ln in out), out)
        # захисти за дорослими матчами: у Newbie Kid дорослих 0 — «даних недостатньо», «немає в базі», 🔵
        self.assertEqual((ev["alt"]["D"]["n"], ev["alt"]["conf"]), (0, "даних недостатньо"))
        self.assertGreater(ev["D"]["n"], 0)
        self.assertEqual(ev["conf"], "даних недостатньо")
        self.assertTrue(any("суперниці немає в базі" in ln for ln in out), out)
        self.assertEqual(PK.reliability(ev)[1], PK.BLUE)
        self.check_core_log(evs)

    def check_core_log(self, evs):
        """core_log.csv: колонка junior_n у кінці; старий журнал без неї переписується без втрат."""
        from itfbot.journals import core_log as CL
        old_cols = [c for c in CL.CORE_COLS if c != "junior_n"] + ["note"]
        with open(CL.CORE_LOG, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=old_cols)
            w.writeheader()
            w.writerow({"run_ts": "2026-12-01 08:00", "match_day": "2026-12-01", "p1": "Old A", "p2": "Old B",
                        "verdict": "КАНДИДАТ", "note": "ручна"})
        CL.core_log(evs)
        with open(CL.CORE_LOG, newline="", encoding="utf-8-sig") as f:
            self.assertEqual(f.readline().strip().split(","), CL.CORE_COLS + ["note"])
        rows = CL._read_core_log()
        self.assertEqual(CL.CORE_COLS[-1], "junior_n")
        self.assertEqual((rows[0]["p1"], rows[0]["note"], rows[0]["junior_n"]), ("Old A", "ручна", ""))
        self.assertEqual([r["junior_n"] for r in rows[1:]], ["3", ""])

    def test_junior_text_when_favourite_changes(self):
        """Без юніорських фаворитка інша: так і сказано, частки геймів різних гравчинь не порівнюються."""
        e = {"junior": {"Bea Weak": 6}, "fav": "Bea Weak", "share": 0.70, "lines": lines({16.5: 0.70}),
             "alt": {"fav": "Anna Strong", "share": 0.66, "lines": lines({16.5: 0.60})}}
        txt, = core_cmds._junior_text(e)
        self.assertIn("без них фаворитка інша — Anna Strong (частка її геймів 66%)", txt)
        self.assertIn(f"менше 16.5 — {cal.under(0.60):.0%} (з ними {cal.under(0.70):.0%})", txt)
        self.assertNotIn("частка геймів фаворитки", txt)
        e["alt"]["fav"] = "Bea Weak"
        self.assertIn("частка геймів фаворитки 66% (з ними 70%)", core_cmds._junior_text(e)[0])


if __name__ == "__main__":
    unittest.main()

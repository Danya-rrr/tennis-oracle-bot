"""Поправка ймовірностей (itfbot/calibration.py), журнал прогнозів predictions.csv, огляд учорашніх прогнозів,
auto без Apify (результати пропускаються, розклад з OddsPapi). Синтетична база в ізоляції; мережа — заглушка."""
import argparse, csv, datetime, json, os, re, unittest
from unittest import mock
from urllib.parse import parse_qs

import helpers
from helpers import COLS, FAV_A, FAV_B, run_cli, write_db
from netfake import FakeNet, http_error
from test_core_cmds import CoreBase, sched_item
from itfbot import calibration as cal
from itfbot.journals import predictions as P

TODAY = datetime.date.today()
YDAY = TODAY - datetime.timedelta(days=1)


def fake_ev(day, p16=0.75, ts=None, n1=FAV_A, n2=FAV_B, verdict="КАНДИДАТ", bets=()):
    lines = [(L, max(0.01, min(0.99, p16 + 0.1 * (L - 16.5))), 0.5, 2.0) for L in (13.5, 14.5, 15.5, 16.5, 17.5, 18.5)]
    return {"day": day.toordinal(), "meta": {"when": "Пн 01.01 10:00", "t": "W15 Town0", "ts": ts, "src": "Superbet"},
            "mk": {"pw": 0.95, "mean": 15.2}, "n1": n1, "n2": n2, "fav": n2, "dog": n1, "verdict": verdict, "score": 80.0,
            "conf": "середня", "share": 0.8, "surf": "Hard", "qual": False, "lines": lines, "bets": list(bets)}


class CalibrationTests(unittest.TestCase):
    def test_monotone_with_fixed_ends(self):
        ps = [i / 200 for i in range(201)]
        ys = [cal.under(p) for p in ps]
        self.assertEqual((ys[0], ys[-1]), (0.0, 1.0))
        self.assertTrue(all(b >= a for a, b in zip(ys, ys[1:])))
        self.assertIsNone(cal.under(None))

    def test_high_probabilities_are_pulled_down(self):
        self.assertAlmostEqual(cal.under(0.774), 0.681, places=3)          # вузол таблиці
        self.assertLess(cal.under(0.75), 0.70)
        self.assertLess(cal.under(0.90), 0.87)
        self.assertAlmostEqual(cal.fair(0.5), 2.0)
        self.assertIsNone(cal.fair(0))

    def test_brief_shows_calibrated_and_book_value_after_tax_in_russian(self):
        ev = fake_ev(TODAY, bets=[{"kind": "U", "key": 16.5, "odds": 1.9}])
        txt = "\n".join(cal.brief(ev, 0.12))
        pc = cal.under(0.75)
        self.assertIn(f"16.5: меньше {pc:.0%}", txt)
        self.assertNotIn("без поправки", txt)                                      # сиру модель не показуємо (рішення власника)
        self.assertIn(f"<16.5 @1.90 → {100 * (pc * 1.9 * 0.88 - 1):+.0f}%", txt)
        self.assertIn("кэфы Superbet", txt)

    def test_min_odds_rule_uses_calibrated_probabilities_and_same_thresholds(self):
        p, pl = 0.75, 0.70
        pc, plc = cal.under(p), cal.under(pl)
        k = cal.need(p, pl, 0.12)
        self.assertAlmostEqual(k, max(1.10 / (pc * 0.88), 1 / (plc * 0.88)))
        self.assertGreater(k, 1.10 / (p * 0.88))                                  # з поправкою поріг вищий, ніж за сирою P
        self.assertAlmostEqual(pc * k * 0.88 - 1, 0.10, delta=0.10)               # на порозі: очікувано ≥ +10 % або песимістично ≥ 0
        self.assertGreaterEqual(plc * k * 0.88 - 1, -1e-9)
        self.assertIsNone(cal.need(0.01, 0.01, 0.12))

    def test_entries_line_without_stake(self):
        ev = fake_ev(TODAY)
        ev.update(bankroll=100.0, D={"n": 12}, conf="середня")
        en = cal.entries(ev, 0.12)
        self.assertEqual([k for _L, k in en], sorted(k for _L, k in en))
        self.assertTrue(all(k <= 5.0 for _L, k in en))
        txt = "\n".join(cal.brief(ev, 0.12))
        self.assertIn("с какого кэфа ставить", txt)
        self.assertNotIn("zł", txt)                                               # суму ставки не показуємо (рішення власника)

    def test_live_table_starts_at_prematch_and_moves_with_score(self):
        ev = fake_ev(TODAY)
        ev["share_lo"] = 0.76
        L = 16.5
        tab = dict(cal.live_needs(ev, 0.12, L))
        p, pl = next((p, pl) for x, p, pl, _n in ev["lines"] if x == L)
        self.assertAlmostEqual(tab["0:0"], cal.need(p, pl, 0.12), places=6)       # 0:0 = передматчевий поріг
        self.assertLess(tab["1:0"], tab["0:0"])                                    # фаворитка взяла гейм — «менше» ймовірніше
        self.assertGreater(tab["0:1"], tab["0:0"])                                 # віддала — потрібен вищий кеф
        self.assertLess(tab["2:0"], tab["1:0"])
        self.assertGreater(tab["0:2"], tab["0:1"])
        self.assertIn("ЛАЙВ <", "\n".join(cal.brief(ev, 0.12)))
        self.assertEqual(cal.live_needs(ev, 0.12, 99.5), [])

    def test_over_is_complement_and_min_odds_use_mirrored_margin(self):
        p, pl = 0.60, 0.52
        self.assertAlmostEqual(cal.over(p), 1 - cal.under(p))
        self.assertIsNone(cal.over(None))
        po, plo = cal.over(p), cal.over(p + (p - pl))                       # песимістично для «больше»: «меньше» вище на той самий запас
        self.assertLess(plo, po)
        self.assertAlmostEqual(cal.need_over(p, pl, 0.12), max(1.10 / (po * 0.88), 1 / (plo * 0.88)))
        self.assertAlmostEqual(cal.need_over(p, 0.70, 0.12), cal.need_over(p, p, 0.12))    # pl вища за p не робить оцінку оптимістичнішою
        self.assertIsNone(cal.need_over(0.99, 0.5, 0.12))

    def test_table_gives_both_sides_for_every_line_and_flags_18_5(self):
        ev = fake_ev(TODAY, 0.80)
        ev["lines"] = [(L, p, p - 0.03, n) for L, p, _pl, n in ev["lines"]]
        rows = cal.table(ev, 0.12)
        self.assertEqual([r[0] for r in rows], [14.5, 15.5, 16.5, 17.5, 18.5])               # 13.5 не показываем
        raw = {L: (p, pl) for L, p, pl, _n in ev["lines"]}
        for L, pu, ku, po, ko in rows:
            p, pl = raw[L]
            self.assertAlmostEqual(pu + po, 1.0)
            self.assertEqual((ku, ko), (cal.need(p, pl, 0.12), cal.need_over(p, pl, 0.12)))
        txt = cal.table_text(ev, 0.12)
        self.assertTrue(all("меньше " in ln and "больше " in ln for ln in txt))
        self.assertTrue(txt[-1].startswith("18.5 (ненадёжна): "), txt)
        self.assertNotIn("★", txt[-1])
        for (_L, _pu, ku, _po, ko), ln in zip(rows, txt):                                     # кэф > 5 не предлагается
            under_part, over_part = ln.split(" · ")
            self.assertEqual(under_part.endswith("—"), not ku or ku > cal.TABLE_MAX_ODDS, ln)
            self.assertEqual(over_part.endswith("—"), not ko or ko > cal.TABLE_MAX_ODDS, ln)
        self.assertIn("кэф ниже порога — не ставить", "\n".join(cal.brief(ev, 0.12)))

    def test_main_line_closest_to_65(self):
        self.assertEqual(cal.main_line({15.5: 0.52, 16.5: 0.63, 17.5: 0.74}), 16.5)
        self.assertIsNone(cal.main_line({}))


class NoAdviceLineTests(unittest.TestCase):
    def test_18_5_not_advised_but_still_in_journal(self):
        ev = fake_ev(TODAY, 0.80)
        ev["lines"] = [(L, p, p - 0.03, n) for L, p, _pl, n in ev["lines"]]
        self.assertIn(18.5, cal.NO_ADVICE_LINES)
        self.assertNotIn(18.5, [L for L, _k in cal.entries(ev, 0.12)])
        self.assertNotEqual(cal.live_line(ev, 0.12), 18.5)


class JournalTests(helpers.TmpCase):
    def db_with_result(self, day, w, l, score):
        rows = {day.year: [{"tourney_id": "x", "tourney_name": "W15 Town0", "surface": "Hard", "tourney_level": "W15",
                            "tourney_date": day.strftime("%Y%m%d"), "winner_name": w, "loser_name": l, "score": score, "best_of": 3,
                            "round": "R32", "winner_rank": "", "loser_rank": ""}]}
        write_db(self.path("data"), rows)

    def test_record_update_freeze_at_start_and_after_result(self):
        future = (datetime.datetime.now() + datetime.timedelta(hours=5)).timestamp()
        past = (datetime.datetime.now() - datetime.timedelta(hours=1)).timestamp()
        t0 = datetime.datetime(2026, 1, 1, 8, 0)
        self.assertEqual(P.record([fake_ev(TODAY, 0.75, future)], now=t0), (1, 0))
        r, = P.read()
        self.assertEqual(r["m16.5"], "0.750")
        self.assertEqual(r["u16.5"], f"{cal.under(0.75):.3f}")
        self.assertEqual(r["cal"], cal.CAL_ID)
        self.assertTrue(r["u18.5"])                                          # 18.5 не радимо, але в журналі вона є
        self.assertEqual(list(r), P.COLS)
        self.assertEqual(P.record([fake_ev(TODAY, 0.70, future)], now=datetime.datetime(2026, 1, 1, 9, 0)), (0, 1))   # до старту — оновлення
        r, = P.read()
        self.assertEqual((r["m16.5"], r["first_ts"], r["last_ts"]), ("0.700", "2026-01-01 08:00", "2026-01-01 09:00"))
        self.assertEqual(P.record([fake_ev(TODAY, 0.60, past)]), (0, 0))                                  # після старту — ні
        self.assertEqual(P.read()[0]["m16.5"], "0.700")
        self.assertEqual(P.record([fake_ev(TODAY, 0.60, past, n1="Xena Yellow", n2="Zoe Wills")]), (1, 0))   # новий після часу за розкладом —
        late, = [r for r in P.read() if r["p1"] == "Xena Yellow"]                                                    # один раз, з позначкою
        self.assertEqual(late["late"], "1")
        self.assertEqual(P.record([fake_ev(TODAY, 0.90, past, n1="Xena Yellow", n2="Zoe Wills")]), (0, 0))   # і далі не оновлюється

    def test_save_keeps_columns_unknown_to_this_version(self):
        """T-004: журнал з колонкою, якої немає в COLS (інша версія бота, змінені CORE_LINES), не втрачає її при перезапису."""
        future = (datetime.datetime.now() + datetime.timedelta(hours=5)).timestamp()
        P.record([fake_ev(TODAY, 0.75, future), fake_ev(TODAY, 0.70, future, n1="Xena Yellow", n2="Zoe Wills")],
                 now=datetime.datetime(2026, 1, 1, 8, 0))
        rows = P.read()
        for r, v in zip(rows, ("0.611", "0.502")):
            r["u19.5"], r["note"] = v, "ручна"
        with open(P.PRED_LOG, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=P.COLS + ["u19.5", "note"])
            w.writeheader()
            w.writerows(rows)
        self.assertEqual(P.record([fake_ev(TODAY, 0.65, future)], now=datetime.datetime(2026, 1, 1, 9, 0)), (0, 1))   # оновлення рядка
        got = {r["p1"]: r for r in P.read()}
        self.assertEqual(list(got[FAV_A]), P.COLS + ["u19.5", "note"])
        self.assertEqual((got[FAV_A]["m16.5"], got[FAV_A]["u19.5"], got[FAV_A]["note"]), ("0.650", "0.611", "ручна"))
        self.assertEqual((got["Xena Yellow"]["u19.5"], got["Xena Yellow"]["note"]), ("0.502", "ручна"))
        P.fill_results()                                                                                    # інший шлях запису
        self.assertEqual([r["note"] for r in P.read()], ["ручна", "ручна"])

    def test_review_keeps_unknown_and_late_out_of_early_counts(self) -> None:
        now = datetime.datetime.combine(TODAY, datetime.time())
        P.record([fake_ev(TODAY, ts=now.timestamp() + 1),
                  fake_ev(TODAY, ts=now.timestamp(), n1="Xena Yellow"),
                  fake_ev(TODAY, ts=None, n1="Zoey Brown")], now=now)
        rows = [dict(r, total_games="15", result="6-1 6-2", fav_won="1") for r in P.read()]
        self.assertEqual(list(map(P.timing, rows)), ["early", "late", "unknown"])
        self.assertEqual(P.timing(dict(start="Пт 01.01", late="")), "unknown")
        txt = P.review_text(rows, TODAY.isoformat())
        self.assertIn("До старта · 1 с результатом", txt)
        self.assertIn("Время старта неизвестно · 1 с результатом", txt)
        self.assertIn("После времени старта · 1 с результатом", txt)
        self.assertNotIn("матчей с результатом 3", txt)

    def test_fill_results_oriented_to_favourite_and_frozen_after(self):
        self.db_with_result(YDAY, FAV_B, FAV_A, "6-1 6-2")
        P.record([fake_ev(YDAY, 0.75, None)])
        rows, filled, left = P.fill_results()
        self.assertEqual((filled, left), (1, 0))
        r, = P.read()
        self.assertTrue(r["result_id"])
        self.assertEqual((r["total_games"], r["fav_won"], r["result"]), ("15", "1", "6-1 6-2"))
        self.assertEqual(P.record([fake_ev(YDAY, 0.30, None)]), (0, 0))                                   # з результатом — не змінюється
        txt = P.review_text(P.read(), YDAY.isoformat())
        L = cal.main_line({x: cal.under(p) for x, p, _a, _b in fake_ev(YDAY, 0.75)["lines"]})
        self.assertIn(("✔" if 15 < L else "✘") + f" {FAV_B} — {FAV_A}: 15 геймов (6-1 6-2)", txt)
        self.assertIn("Накоплено с", txt)
        self.assertIn("Пока мало", txt)

    def test_postponed_match_result_goes_to_one_row_only(self):
        """T-013: матч перенесли на день — у журналі два рядки (D і D+1), у базі один матч (D+1). Результат — лише рядку D+1."""
        d0 = YDAY - datetime.timedelta(days=1)
        self.db_with_result(YDAY, FAV_B, FAV_A, "6-1 6-2")
        P.record([fake_ev(d0, 0.75, None)])
        P.record([fake_ev(YDAY, 0.70, None)])
        self.assertEqual(len(P.read()), 2)
        rows, filled, left = P.fill_results()
        self.assertEqual((filled, left), (1, 1))
        got = {r["match_day"]: r["total_games"] for r in P.read()}
        self.assertEqual(got, {d0.isoformat(): "", YDAY.isoformat(): "15"})
        # наступний запуск: рядок D+1 уже з результатом, але матч бази все одно його (11.12.2026: Allen — Mushika)
        rows, filled, left = P.fill_results()
        self.assertEqual((filled, left), (0, 1))
        got = {r["match_day"]: r["total_games"] for r in P.read()}
        self.assertEqual(got, {d0.isoformat(): "", YDAY.isoformat(): "15"})

    def test_favourite_lost_and_missing_result(self):
        self.db_with_result(YDAY, FAV_A, FAV_B, "6-4 3-6 7-5")
        P.record([fake_ev(YDAY, 0.75, None), fake_ev(YDAY, 0.75, None, n1="Nobody One", n2="Nobody Two")])
        P.fill_results()
        rows = {r["p1"]: r for r in P.read()}
        self.assertEqual((rows[FAV_A]["fav_won"], rows[FAV_A]["result"], rows[FAV_A]["total_games"]), ("0", "4-6 6-3 5-7", "31"))
        txt = P.review_text(P.read(), YDAY.isoformat())
        self.assertIn("фаворитка проиграла", txt)
        self.assertIn("Nobody Two — Nobody One: результата ещё нет в базе", txt)

    def test_pred_review_command(self):
        self.assertEqual(run_cli("pred-review")[0], 0)                                                    # порожній журнал
        self.db_with_result(YDAY, FAV_B, FAV_A, "6-0 6-0")
        P.record([fake_ev(YDAY, 0.75, None)])
        code, out, err = run_cli("pred-review", "--day", YDAY.isoformat())
        self.assertEqual(code, 0, err)
        self.assertIn("Результатов дописано: 1", out)
        self.assertIn("12 геймов", out)


class NamesAndMarketTests(helpers.TmpCase):
    """Одна пара під різними написаннями імен (OddsPapi — повні, Apify — 'Прізвище І.'), кефи закриття і CLV (25–26.11.2026)."""

    def test_same_player(self):
        s = P.same_player
        self.assertTrue(s("Felitsata Dorofeeva-Rybas", "Dorofeeva-Rybas F."))
        self.assertTrue(s("Giorgia Pedone", "Georgia Pedone"))
        self.assertTrue(s("Astrid Wanja Brune Olsen", "Brune A."))
        self.assertTrue(s("Kraljevic N. W.", "Nina Kraljevic"))
        self.assertFalse(s("Anna Kubareva", "Kubareva M."))
        self.assertFalse(s("Mirra Andreeva", "Erika Andreeva"))                  # сестри
        self.assertFalse(s("Anna Smith", "Anna Jones"))

    def test_same_player_short_surnames(self):
        """T-001: прізвища з 2 літер (Li, Ng, Ma) раніше відкидались як не-прізвища, і пара не збігалась."""
        s = P.same_player
        self.assertTrue(s("Li Y.", "Yu Li"))
        self.assertTrue(s("Ng K.", "Kristie Ng"))
        self.assertTrue(s("Ma C.", "Connie Ma"))
        self.assertTrue(s("Lin F.", "Fang An Lin"))
        self.assertTrue(s("Le T.", "Thi Le"))                                     # в'єтнамське прізвище, що збігається з часткою
        self.assertFalse(s("Li Y.", "Kristie Ng"))
        self.assertFalse(s("Yu Li", "Yu Wang"))
        self.assertFalse(s("Ma C.", "Ma A."))
        self.assertFalse(s("Yu Li", "Yu Liu"))                                    # повні імена: спільне лише 2-літерне слово
        self.assertFalse(s("Ai Yamaguchi", "Ai Yamamoto"))
        self.assertTrue(s("Yu Li", "Li Yu"))                                      # той самий порядок слів навпаки
        self.assertTrue(s("Hsieh Y.", "Yu-Chieh Hsieh"))
        self.assertFalse(s("Connie Ma", "Garcia Cid Ma."))                       # 'Ma.' — скорочення імені María (Apify)
        self.assertTrue(s("Garcia Cid Ma.", "Maria Garcia Cid"))

    def test_same_player_full_names_sharing_first_name(self):
        """T-017: у двох повних імен спільне лише ім'я — це різні гравчині; інше написання того самого слова — та сама."""
        s = P.same_player
        self.assertFalse(s("Maria Smith", "Maria Santilli"))
        self.assertFalse(s("Anastasia Potapova", "Anastasia Putilina"))
        self.assertFalse(s("Maria Sakkari", "Maria Pujol Serra"))
        self.assertFalse(s("Anandita Sharma", "Astra Sharma"))
        self.assertFalse(s("Jelena Kovac", "Jelena Kovacevic"))
        self.assertFalse(s("Diana La", "Diana Tkachenko"))                         # частка теж слово імені
        self.assertFalse(s("Maria Silva", "Silvia Maria Costache"))
        self.assertFalse(s("Barbara Rush", "Barbara Rusu"))                        # коротке слово: лише транслітерація
        self.assertTrue(s("Daria Lodikova", "Darya Lodikova"))
        self.assertTrue(s("Alexandra Melnikova", "Aleksandra Melnikova"))
        self.assertTrue(s("Anastasiia Poplavska", "Anastasiya Poplavska"))
        self.assertTrue(s("Maria Mikhailova", "Maria Mikhaylova"))
        self.assertTrue(s("Mia Brayotta", "Mia Celeste Brayotta"))                 # слова одного імені входять в інше
        self.assertTrue(s("Ya-Hsuan Lee", "Yahsuan Lee"))                           # злите чи дефісне ім'я
        self.assertTrue(s("Anna-Lena Friedsam", "Annalena Friedsam"))
        self.assertTrue(s("Smith A.", "Anna Smith"))                               # скорочені імена — як раніше
        self.assertTrue(s("Sharma A.", "Astra Sharma"))

    def test_same_player_middle_initial_keeps_full_name_rule(self):
        """Однолітерне слово всередині повного імені без крапки ('Maria S Smith') — не скорочене ім'я: правило T-017 діє
        (11.12.2026: 'Ana M Becerra' і 'Ana Bianca Mihaila', 'Snehadevi S Reddy' і 'Sri Vaishnavi Peddi Reddy' збігались)."""
        s = P.same_player
        self.assertFalse(s("Maria S Smith", "Maria Santilli"))
        self.assertFalse(s("Ana M Becerra", "Ana Bianca Mihaila"))
        self.assertFalse(s("Snehadevi S Reddy", "Sri Vaishnavi Peddi Reddy"))
        self.assertTrue(s("Maria S Smith", "Maria Smith"))                        # слова одного входять в інше
        self.assertTrue(s("Laura D Arciniegas", "Laura Daniela Arciniegas Patino"))
        self.assertFalse(s("Laura D Arciniegas", "Laura Maria Arciniegas"))        # ініціал і далі перевіряється
        self.assertTrue(s("Smith M.", "Maria S Smith"))                            # скорочене ім'я з крапкою — як раніше

    def test_same_player_particles_alone_do_not_match(self):
        """Спільна лише частка (de, el, van) — це не спільне прізвище."""
        s = P.same_player
        self.assertFalse(s("Noemy De Bessa", "Nina De Souza"))
        self.assertFalse(s("Aya El Sayed", "Amira El Masry"))
        self.assertFalse(s("Anna van Dijk", "Anouk van Berg"))
        self.assertTrue(s("Noemy De Bessa", "De Bessa N."))
        self.assertTrue(s("Samira De Stefano", "De Stefano S."))
        self.assertFalse(s("Ana Clara Duarte", "Ana Paula De La Pena"))          # частка не дає «спільної першої літери»
        self.assertTrue(s("Anna St. John", "St John A."))                         # 'St.' посеред імені — не скорочення імені

    def test_merge_dups_keeps_two_matches_with_confusable_names(self):
        a = dict(match_day="2026-01-01", p1="Yu Li", p2="Ai Yamaguchi", late="", last_ts="1", total_games="")
        b = dict(match_day="2026-01-01", p1="Yu Liu", p2="Ai Yamamoto", late="", last_ts="2", total_games="")
        c = dict(match_day="2026-01-01", p1="Li Y.", p2="Yamaguchi A.", late="", last_ts="3", total_games="")
        self.assertEqual(P.merge_dups([dict(a), dict(b)])[1], 0)                  # b — інший матч
        self.assertEqual(P.merge_dups([dict(a), dict(c)])[1], 1)                  # c — той самий матч, що a

    @staticmethod
    def _dup(last_ts, total="", late="", p1="Yu Li", p2="Ai Yamaguchi"):
        return dict(match_day="2026-01-01", p1=p1, p2=p2, late=late, first_ts=last_ts, last_ts=last_ts, total_games=total)

    def test_merge_dups_row_with_result_beats_later_row_without_it(self):
        """Інваріант spec.md: рядок з результатом не губиться, навіть якщо дубль без результату записаний пізніше чи до старту."""
        cases = ((self._dup("1", "15"), self._dup("2", p1="Li Y.", p2="Yamaguchi A.")),
                 (self._dup("1", "RET"), self._dup("2")),
                 (self._dup("2", "15", late="1"), self._dup("1")))
        for done, empty in cases:
            for pair in ((done, empty), (empty, done)):
                (kept,), gone = P.merge_dups([dict(x) for x in pair])
                self.assertEqual(gone, 1)
                self.assertEqual((kept["total_games"], kept["last_ts"], kept["p1"]), (done["total_games"], done["last_ts"], done["p1"]))
                self.assertEqual(kept["first_ts"], "1")

    def test_merge_dups_order_among_rows_with_same_result_state(self):
        """Серед рядків з однаковою ознакою результату — як раніше: записаний до старту, далі пізніший, далі з числовим тоталом."""
        for total in ("", "15"):
            for win, lose in ((self._dup("2", total), self._dup("1", total)), (self._dup("1", total), self._dup("2", total, late="1"))):
                for pair in ((win, lose), (lose, win)):
                    (kept,), _gone = P.merge_dups([dict(x) for x in pair])
                    self.assertEqual((kept["last_ts"], kept["late"]), (win["last_ts"], win["late"]))
        for pair in ((self._dup("1", "RET"), self._dup("1", "15")), (self._dup("1", "15"), self._dup("1", "RET"))):
            (kept,), _gone = P.merge_dups(list(pair))
            self.assertEqual(kept["total_games"], "15")

    def test_record_and_fill_results_do_not_lose_result_of_duplicate_row(self):
        """Обидва шляхи, що склеюють дублі (record і fill_results), лишають у файлі рядок з результатом без змін."""
        from unittest import mock
        for step in (lambda: P.record([fake_ev(YDAY, 0.40, None)]), P.fill_results):
            if os.path.exists(P.PRED_LOG):
                os.remove(P.PRED_LOG)
            P.record([fake_ev(YDAY, 0.75, None)], now=datetime.datetime(2026, 1, 1, 8, 0))
            done, = P.read()
            done.update(total_games="15", fav_won="1", result="6-1 6-2", close="16.5:Superbet.pl=1.72")
            empty = dict(done, total_games="", fav_won="", result="", close="", last_ts="2026-01-01 09:00")
            empty["m16.5"] = "0.100"
            P._save([done, empty])
            with mock.patch.object(P, "load_matches", lambda: []):
                step()
            r, = P.read()
            self.assertEqual((r["total_games"], r["result"], r["m16.5"], r["last_ts"]), ("15", "6-1 6-2", "0.750", "2026-01-01 08:00"))

    def test_fill_results_same_surname_opponents_take_direction_from_pair(self):
        """Рев'ю T-001: 'Wang Y.' нечітко схожа на обох Wang — переможця визначає пара, що збіглась, а не лише фаворитка."""
        from unittest import mock
        P.record([fake_ev(YDAY, 0.75, None, n1="Yafan Wang", n2="Xin Yu Wang")])     # фаворитка — n2
        base = [{"tour": "W", "date": int(YDAY.strftime("%Y%m%d")), "w": "Wang Y.", "l": "Wang X.", "total": 15,
                 "ret": False, "sets": [(6, 3), (6, 0)], "gw": 12, "gl": 3}]
        with mock.patch.object(P, "load_matches", lambda: base):
            rows, filled, left = P.fill_results()
        self.assertEqual((filled, left), (1, 0))
        r, = P.read()
        self.assertEqual((r["total_games"], r["fav_won"], r["result"]), ("15", "0", "3-6 0-6"))

    def _fill_wang_pair(self, *base):
        """Рядок Yafan Wang — Yuxin Wang (фаворитка n2), база з матчів base -> (filled, left, рядок)."""
        from unittest import mock
        P.record([fake_ev(YDAY, 0.75, None, n1="Yafan Wang", n2="Yuxin Wang")])
        with mock.patch.object(P, "load_matches", lambda: list(base)):
            rows, filled, left = P.fill_results()
        r, = P.read()
        return filled, left, r

    @staticmethod
    def _base(w, l, total=15, sets=((6, 3), (6, 0)), ret=False, days_before=0):
        day = YDAY - datetime.timedelta(days=days_before)
        return {"tour": "W", "date": int(day.strftime("%Y%m%d")), "w": w, "l": l, "total": total, "ret": ret,
                "sets": list(sets), "gw": 12, "gl": 3}

    def test_fill_results_ambiguous_direction_keeps_total_and_nearest_match(self):
        """Повторне рев'ю T-001: 'Wang Y.' проти 'Wang Y.' — хто виграв, не ясно, але тотал від напрямку не залежить.
        Рядок заповнюється тоталом найближчого матчу; дальшу зустріч тієї ж пари (точні імена) не беремо."""
        filled, left, r = self._fill_wang_pair(self._base("Wang Y.", "Wang Y."),
                                               self._base("Yafan Wang", "Yuxin Wang", total=22, sets=((7, 5), (6, 4)), days_before=3))
        self.assertEqual((filled, left), (1, 0))
        self.assertEqual((r["total_games"], r["fav_won"], r["result"]), ("15", "", "6-3 6-0"))
        txt = P.review_text(P.read(), YDAY.isoformat())
        self.assertIn("кто выиграл, не ясно", txt)
        self.assertNotIn("фаворитка проиграла", txt)

    def test_fill_results_ambiguous_direction_retirement_is_marked(self):
        filled, left, r = self._fill_wang_pair(self._base("Wang Y.", "Wang Y.", total=None, sets=(), ret=True))
        self.assertEqual((filled, left), (1, 0))
        self.assertEqual((r["total_games"], r["fav_won"], r["result"]), ("RET", "", "не доиграно"))

    def test_fav_won_branches(self):
        f = P._fav_won
        row = {"p1": "Yafan Wang", "p2": "Yuxin Wang"}
        fav1 = dict(row, fav="Yafan Wang")
        # лише одна орієнтація пари (ініціали різні)
        xrow = {"p1": "Yafan Wang", "p2": "Xinyu Wang"}
        xfav1, xfav2 = dict(xrow, fav="Yafan Wang"), dict(xrow, fav="Xinyu Wang")
        self.assertIs(f({"w": "Wang Y.", "l": "Wang X."}, xfav1), True)
        self.assertIs(f({"w": "Wang Y.", "l": "Wang X."}, xfav2), False)
        self.assertIs(f({"w": "Wang X.", "l": "Wang Y."}, xfav1), False)
        self.assertIs(f({"w": "Wang X.", "l": "Wang Y."}, xfav2), True)
        # обидві орієнтації: точне ім'я переможниці або переможеної вирішує, інакше None
        self.assertIsNone(f({"w": "Wang Y.", "l": "Wang Y."}, fav1))
        self.assertIs(f({"w": "Yafan Wang", "l": "Wang Y."}, fav1), True)
        self.assertIs(f({"w": "Wang Y.", "l": "Yafan Wang"}, fav1), False)
        self.assertIs(f({"w": "Yuxin Wang", "l": "Wang Y."}, fav1), False)
        # фаворитка записана іншим написанням, ніж p1/p2 (старі рядки) — нечітко за переможницею
        self.assertIs(f({"w": "Li Y.", "l": "Ng K."}, {"p1": "Kristie Ng", "p2": "Yu Li", "fav": "Li Yu"}), True)

    def test_same_player_letters_without_decomposition(self):
        """T-001: ø, đ, æ, ß не розкладаються NFKD і раніше просто випадали з імені ('Sørensen' -> 'rensen')."""
        s = P.same_player
        self.assertTrue(s("Sørensen L.", "Louise Sorensen"))
        self.assertTrue(s("Đorđević A.", "Ana Dordevic"))
        self.assertTrue(s("Ærøe M.", "Maja Aeroe"))
        self.assertTrue(s("Weiß J.", "Julia Weiss"))
        self.assertFalse(s("Sørensen L.", "Louise Rensen"))

    def test_fill_results_finds_short_surname_pair(self):
        """T-001: у fill_results кандидати шукаються за словами прізвища — 2-літерні прізвища там теж мають бути."""
        from unittest import mock
        P.record([fake_ev(YDAY, 0.75, None, n1="Kristie Ng", n2="Yu Li")])
        base = [{"tour": "W", "date": int(YDAY.strftime("%Y%m%d")), "w": "Li Y.", "l": "Ng K.", "total": 14,
                 "ret": False, "sets": [(6, 2), (6, 4)], "gw": 12, "gl": 6}]
        with mock.patch.object(P, "load_matches", lambda: base):
            rows, filled, left = P.fill_results()
        self.assertEqual((filled, left), (1, 0))
        r, = P.read()
        self.assertEqual((r["total_games"], r["fav_won"], r["result"]), ("14", "1", "6-2 6-4"))

    def test_fill_results_finds_result_under_owner_linked_spelling(self):
        """name-link 'Kokotuha D.' -> 'Dominika Kokotukha' (11.12.2026): журнал пише ім'я бази, результат приходить під
        написанням розкладу — спільних слів немає, знаходить карта злиття з model.json (core.merged)."""
        from unittest import mock
        P.record([fake_ev(YDAY, 0.75, None, n1="Dominika Kokotukha", n2="Yu Li")])
        base = [{"tour": "W", "date": int(YDAY.strftime("%Y%m%d")), "w": "Li Y.", "l": "Kokotuha D.", "total": 14,
                 "ret": False, "sets": [(6, 2), (6, 4)], "gw": 12, "gl": 6}]
        with mock.patch.object(P, "load_matches", lambda: base):
            with mock.patch.object(P, "merged_names", lambda: {}):
                self.assertEqual(P.fill_results()[1:], (0, 1))                    # без карти — чекає
            with mock.patch.object(P, "merged_names", lambda: {"Kokotuha D.": "Dominika Kokotukha"}):
                self.assertEqual(P.fill_results()[1:], (1, 0))
        r, = P.read()
        self.assertEqual((r["total_games"], r["fav_won"]), ("14", "1"))

    def test_fill_results_uses_owner_link_for_spelling_absent_from_base(self):
        """Прогноз записан до решения владельца под написанием конторы, которого в базе нет (и в core.merged его нет):
        результат находится по name_links, победа фаворитки — с её стороны."""
        from unittest import mock
        from itfbot import name_links as NL
        P.record([fake_ev(YDAY, 0.75, None, n1="Yu Li", n2="Iuliia Kheddarova")])           # fav = n2
        base = [{"tour": "W", "date": int(YDAY.strftime("%Y%m%d")), "w": "Julia Haddarova", "l": "Li Y.", "total": 14,
                 "ret": False, "sets": [(6, 2), (6, 4)], "gw": 12, "gl": 6}]
        links = NL.Links({frozenset(("a", "b")): (1, "Iuliia Kheddarova", "Julia Haddarova", NL.SAME)})
        with mock.patch.object(P, "load_matches", lambda: base):
            self.assertEqual(P.fill_results()[1:], (0, 1))
            with mock.patch.object(NL, "load_links_safe", lambda *a: links):
                self.assertEqual(P.fill_results()[1:], (1, 0))
        r, = P.read()
        self.assertEqual((r["total_games"], r["fav_won"], r["result"]), ("14", "1", "6-2 6-4"))

    def test_owner_link_joins_two_spellings_of_one_match(self):
        """Прогноз до решения — 'Masha Jankovic', после — 'Masa Jankovic', день один: в журнале одна строка с последним
        прогнозом, кто бы ни выиграл."""
        from unittest import mock
        from itfbot import name_links as NL
        links = NL.Links({frozenset(("a", "b")): (1, "Masha Jankovic", "Masa Jankovic", NL.SAME)})
        early, later = datetime.datetime(2026, 1, 1, 8), datetime.datetime(2026, 1, 1, 9)
        first = fake_ev(YDAY, 0.75, None, n1="Yu Li", n2="Masha Jankovic")
        second = fake_ev(YDAY, 0.55, None, n1="Yu Li", n2="Masa Jankovic")
        P.record([first], now=early)
        P.record([second], now=later)
        self.assertEqual(len(P.read()), 2)                                        # без решения — два матча, как раньше
        with mock.patch.object(NL, "load_links_safe", lambda *a: links):
            rows, gone = P.merge_dups(P.read())
            self.assertEqual((gone, [r["p2"] for r in rows]), (1, ["Masa Jankovic"]))
            P.record([second], now=later)
            self.assertEqual([r["p2"] for r in P.read()], ["Masa Jankovic"])

    def test_record_under_base_name_updates_row_of_bookmaker_spelling(self):
        """Одна строка 'Masha' и новый прогноз 'Masa': строка обновляется, а с результатом — не меняется. Матч в базе
        ещё под сырым написанием (build решения не применил) — результат находится и для строки с именем базы."""
        from unittest import mock
        from itfbot import name_links as NL
        links = NL.Links({frozenset(("a", "b")): (1, "Masha Jankovic", "Masa Jankovic", NL.SAME)})
        early, later = datetime.datetime(2026, 1, 1, 8), datetime.datetime(2026, 1, 1, 9)
        first = fake_ev(YDAY, 0.75, None, n1="Yu Li", n2="Masha Jankovic")
        second = fake_ev(YDAY, 0.55, None, n1="Yu Li", n2="Masa Jankovic")
        base = [{"tour": "W", "date": int(YDAY.strftime("%Y%m%d")), "w": "Yu Li", "l": "Masha Jankovic", "total": 14,
                 "ret": False, "sets": [(6, 2), (6, 4)], "gw": 12, "gl": 6}]
        P.record([first], now=early)
        with mock.patch.object(NL, "load_links_safe", lambda *a: links), \
                mock.patch.object(P, "load_matches", lambda: base):
            self.assertEqual(P.record([second], now=later), (0, 1))
            r, = P.read()
            self.assertEqual((r["p2"], r["first_ts"][-5:], r["last_ts"][-5:]), ("Masa Jankovic", "08:00", "09:00"))
            self.assertEqual(P.fill_results()[1:], (1, 0))
            r, = P.read()
            self.assertEqual((r["total_games"], r["fav_won"]), ("14", "0"))
            P.record([dict(first, score=1.0)], now=later)                          # после результата не меняется
            self.assertEqual(P.read(), [r])

    def test_fill_results_merged_name_match_goes_to_one_row_only(self):
        """Матч слитой записи ('Mediorreal A. V.' -> полное имя, core.merged) — один кандидат, хотя same_player узнаёт
        оба написания: перенесённый матч (строки D и D+1) получает одна строка, как без слияния (T-013)."""
        from unittest import mock
        dby = YDAY - datetime.timedelta(days=1)
        P.record([fake_ev(dby, 0.75, None, n1="Valentina Mediorreal Arias", n2="Yu Li")])
        P.record([fake_ev(YDAY, 0.75, None, n1="Valentina Mediorreal Arias", n2="Yu Li")])
        self.assertEqual(len(P.read()), 2)
        base = [{"tour": "W", "date": int(YDAY.strftime("%Y%m%d")), "w": "Li Y.", "l": "Mediorreal A. V.", "total": 14,
                 "ret": False, "sets": [(6, 2), (6, 4)], "gw": 12, "gl": 6}]
        with mock.patch.object(P, "load_matches", lambda: base), \
                mock.patch.object(P, "merged_names", lambda: {"Mediorreal A. V.": "Valentina Mediorreal Arias"}):
            self.assertEqual(P.fill_results()[1:], (1, 1))
            self.assertEqual(P.fill_results()[1:], (0, 1))                      # і наступний запуск не віддає його D
        done = {r["match_day"]: r["total_games"] for r in P.read()}
        self.assertEqual(done, {YDAY.isoformat(): "14", dby.isoformat(): ""})

    def test_duplicate_names_merge_into_one_row_and_result_is_found(self):
        from unittest import mock
        P.record([fake_ev(YDAY, 0.75, None, n1="Elina Nepliy", n2="Felitsata Dorofeeva-Rybas")], now=datetime.datetime(2026, 1, 1, 0, 12))
        P.record([fake_ev(YDAY, 0.55, None, n1="Elina Nepliy", n2="Dorofeeva-Rybas F.", verdict="НЕ ПРОЙШОВ")],
                 now=datetime.datetime(2026, 1, 1, 9, 47))
        r, = P.read()                                                             # одна строка, последний прогноз до старта
        self.assertEqual((r["m16.5"], r["first_ts"]), ("0.550", "2026-01-01 00:12"))
        base = [{"tour": "W", "date": int(YDAY.strftime("%Y%m%d")), "w": "Dorofeeva-Rybas F.", "l": "Elina Nepliy", "total": 25,
                 "ret": False, "sets": [(6, 2), (3, 6), (6, 2)], "gw": 15, "gl": 10}]
        with mock.patch.object(P, "load_matches", lambda: base):
            rows, filled, left = P.fill_results()
        self.assertEqual((filled, left), (1, 0))
        r, = P.read()
        self.assertEqual((r["total_games"], r["fav_won"]), ("25", "1"))           # фаворитка (у fake_ev — n2) виграла під іншим написанням
        # старый файл с двумя строками одного матча склеивается при чтении журнала ботом
        rows = P.read()
        dup = dict(rows[0], p2="Felitsata Dorofeeva-Rybas", total_games="", result="", last_ts="2026-01-01 00:12")
        P._save(rows + [dup])
        P.fill_results()
        self.assertEqual(len(P.read()), 1)

    def test_closing_odds_clv_and_metrics(self):
        from unittest import mock
        ev = fake_ev(YDAY, 0.75, None, bets=[{"kind": "U", "key": 16.5, "odds": 1.80}])
        P.record([ev])
        base = [{"tour": "W", "date": int(YDAY.strftime("%Y%m%d")), "w": FAV_B, "l": FAV_A, "total": 14, "ret": False,
                 "sets": [(6, 2), (6, 2)], "gw": 12, "gl": 4}]
        with open(P.ODDS_HIST, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["start", "match_id", "tournament", "qual", "p1", "p2", "winner", "total_games", "book", "line",
                        "open_under", "close_under", "open_over", "close_over"])
            w.writerow([YDAY.isoformat() + "T10:00", "m1", "W15 Town0", 0, FAV_A, FAV_B, 2, 14, "Superbet.pl", 16.5, 1.85, 1.60, 1.9, 2.2])
            w.writerow([YDAY.isoformat() + "T10:00", "m1", "W15 Town0", 0, FAV_A, FAV_B, 2, 14, "STS.pl", 16.5, 1.85, 1.65, 1.9, 2.1])
            w.writerow([YDAY.isoformat() + "T10:00", "m1", "W15 Town0", 0, FAV_A, FAV_B, 2, 14, "1xBet", 16.5, 1.85, 1.99, 1.9, 2.1])
        with mock.patch.object(P, "load_matches", lambda: base):
            P.fill_results()
        r, = P.read()
        self.assertEqual(P._close(r), {16.5: {"STS.pl": 1.65, "Superbet.pl": 1.60}})   # лише польські контори й Pinnacle
        self.assertEqual(P._taken(r), {16.5: 1.80})
        out = " | ".join(P.metrics(P.read()))
        self.assertIn("Brier", out)
        self.assertIn("CLV Superbet в среднем +12.5%", out)                        # 1.80 / 1.60 - 1
        self.assertIn("W15 ", out)


class JournalLeaksTests(helpers.TmpCase):
    """Аудит 09.12.2026: прогноз не перезаписывается расчётом без времени старта после старта; кэф открытия — не кэф закрытия;
    налог по умолчанию — из config; порядок сопоставления детерминирован."""

    def test_record_without_start_time_does_not_overwrite_started_match(self):
        at = lambda h: datetime.datetime.combine(TODAY, datetime.time(h, 0))          # время в fake_ev: «Пн 01.01 10:00»
        self.assertEqual(P.record([fake_ev(TODAY, 0.75, None)], now=at(8)), (1, 0))
        self.assertEqual(P.record([fake_ev(TODAY, 0.70, None)], now=at(9)), (0, 1))      # до 10:00 — обновление, как раньше
        self.assertEqual(P.record([fake_ev(TODAY, 0.20, None)], now=at(11)), (0, 0))     # 10:00 прошло, нового времени нет
        self.assertEqual(P.read()[0]["m16.5"], "0.700")
        old = datetime.datetime.combine(TODAY + datetime.timedelta(days=2), datetime.time(0, 5))
        self.assertEqual(P.record([fake_ev(TODAY, 0.10, None)], now=old), (0, 0))        # прошедший день — тоже начался
        self.assertEqual(P.read()[0]["m16.5"], "0.700")

    def test_record_with_result_is_never_overwritten_even_without_start_time(self):
        P.record([fake_ev(YDAY, 0.75, None)])
        rows = P.read()
        rows[0].update(total_games="15", fav_won="1", result="6-1 6-2")
        P._save(rows)
        self.assertEqual(P.record([fake_ev(YDAY, 0.30, None)]), (0, 0))
        self.assertEqual((P.read()[0]["m16.5"], P.read()[0]["total_games"]), ("0.750", "15"))

    def _history(self, **cells):
        row = {"start": YDAY.isoformat() + " 10:00", "book": "Superbet.pl", "p1": FAV_A, "p2": FAV_B, "line": "16.5"}
        row.update(cells)
        with open(P.ODDS_HIST, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, list(row))
            w.writeheader()
            w.writerow(row)

    def _done_row(self):
        return {"match_day": YDAY.isoformat(), "p1": FAV_A, "p2": FAV_B, "total_games": "15", "close": ""}

    def test_fill_close_takes_only_closing_odds_not_opening(self):
        self._history(open_under="1.85", close_under="")
        rows = [self._done_row()]
        self.assertEqual(P.fill_close(rows), 0)                                   # только кэф открытия — закрытия нет
        self.assertEqual(rows[0]["close"], "")
        self._history(open_under="1.85", close_under="1.72")
        self.assertEqual(P.fill_close(rows), 1)
        self.assertEqual(rows[0]["close"], "16.5:Superbet.pl=1.72")

    def test_default_tax_comes_from_config(self):
        from itfbot.config import DEFAULT_TAX
        P.record([fake_ev(TODAY, 0.75, None)])
        r, = P.read()
        self.assertEqual(r["k16.5"], f"{cal.need(0.75, 0.5, DEFAULT_TAX):.2f}")
        ev = fake_ev(TODAY, 0.75, None, n1="Xena Yellow", n2="Zoe Wills")
        ev["tax"] = 0.06
        P.record([ev])
        low = {x["p1"]: x for x in P.read()}["Xena Yellow"]
        self.assertEqual(low["k16.5"], f"{cal.need(0.75, 0.5, 0.06):.2f}")
        self.assertNotEqual(low["k16.5"], r["k16.5"])

    def test_assign_order_is_deterministic_and_nearest_first(self):
        from itfbot.journals import resmatch
        row = {"match_day": "2026-11-14", "p1": "A One", "p2": "B Two"}
        m1 = {"w": "A One", "l": "B Two", "date": 20261114}
        m2 = {"w": "B Two", "l": "A One", "date": 20261114}
        m3 = {"w": "A One", "l": "B Two", "date": 20261117}
        for order in ([m1, m2, m3], [m3, m2, m1], [m2, m3, m1]):
            got = resmatch.assign([row], lambda r, o=order: list(o), today="2026-12-09")
            self.assertIs(got[0], m1)                                             # ближайший, затем по (w, l): не по адресу объекта
        self.assertEqual(resmatch.assign([row], lambda r: [m3], today="2026-12-09")[0], m3)
        far = {"w": "A One", "l": "B Two", "date": 20261118}
        self.assertEqual(resmatch.assign([row], lambda r: [far], today="2026-12-09"), {})      # вне окна ±3 дня

    def test_assign_skips_future_and_optionally_today_and_groups_rows_of_one_match(self):
        from itfbot.journals import resmatch
        m = {"w": "A One", "l": "B Two", "date": 20261109}
        mk = lambda d: {"match_day": d, "p1": "A One", "p2": "B Two"}
        self.assertEqual(resmatch.assign([mk("2026-11-10")], lambda r: [m], today="2026-11-09"), {})        # будущий день
        self.assertEqual(resmatch.assign([mk("2026-11-09")], lambda r: [m], today="2026-11-09", include_today=False), {})
        self.assertEqual(resmatch.assign([mk("2026-11-09")], lambda r: [m], today="2026-11-09"), {0: m})
        rows = [mk("2026-11-09"), mk("2026-11-09"), mk("2026-11-08")]            # два рядка одного матча и соседний день
        got = resmatch.assign(rows, lambda r: [m], today="2026-11-20")
        self.assertEqual(sorted(got), [0, 1])                                    # матч базы — одной группе, но всей группе
        self.assertIs(got[0], got[1])

    def test_assign_settled_rows_keep_their_match(self):
        """Рядок, що вже має результат, займає свій матч і в наступних запусках; рядок того ж дня й пари отримує той самий."""
        from itfbot.journals import resmatch
        m = {"w": "A One", "l": "B Two", "date": 20261109}
        mk = lambda d: {"match_day": d, "p1": "A One", "p2": "B Two"}
        cands = lambda r: [m]
        self.assertEqual(resmatch.assign([mk("2026-11-08")], cands, today="2026-11-20"), {0: m})              # як раніше
        self.assertEqual(resmatch.assign([mk("2026-11-08")], cands, today="2026-11-20", settled=[mk("2026-11-09")]), {})
        self.assertEqual(resmatch.assign([mk("2026-11-09")], cands, today="2026-11-20", settled=[mk("2026-11-09")]), {0: m})
        self.assertEqual(resmatch.assign([mk("2026-11-09")], cands, today="2026-11-20", settled=[mk("2026-11-01")]), {0: m})
        # на рівній відстані (D-1 заповнений, D+1 чекає, матч на D) матч лишається за заповненим
        self.assertEqual(resmatch.assign([mk("2026-11-10")], cands, today="2026-11-20", settled=[mk("2026-11-08")]), {})
        # заповнений рядок за сьогодні (позицію розрахували вручну) тримає матч і при include_today=False
        self.assertEqual(resmatch.assign([mk("2026-11-08")], cands, today="2026-11-09", include_today=False,
                                         settled=[mk("2026-11-09")]), {})

    def test_settled_before_nearer_row_and_new_rematch(self) -> None:
        from itfbot.journals import resmatch
        old = dict(match_day="2026-11-24", p1="A One", p2="B Two", total_games="15")
        new = dict(old, match_day="2026-11-25", total_games="")
        m = dict(w="A One", l="B Two", date=20261125, total=15)
        later = dict(m, date=20261124, total=17)

        def lookup(matches: list[dict]) -> dict:
            return resmatch.assign([new], lambda r: matches, today="2026-12-01", settled=[old])

        self.assertEqual(lookup([m]), {})
        self.assertEqual(lookup([m, later]), {0: later})
        old["result_id"] = resmatch.result_id(m)
        same_score = dict(later, total=15)
        self.assertEqual(lookup([same_score, dict(m), m]), {0: same_score})
        self.assertEqual(lookup([dict(m, w="Alias", _raw=(m["w"], m["l"]))]), {})

    def test_settled_near_bounds(self):
        from itfbot.journals import resmatch
        mk = lambda d, t="": {"match_day": d, "p1": "A One", "p2": "B Two", "total_games": t}
        done = lambda r: bool(r["total_games"])
        rows = [mk("2026-11-01", "15"), mk("2026-11-02", "16"), mk("2026-11-05", "RET"), mk("2026-11-11"), mk("", "17")]
        got = resmatch.settled_near(rows, [rows[3], mk("")], done)
        self.assertEqual([r["match_day"] for r in got], ["2026-11-02", "2026-11-05"])        # межа: 11.11 − 9 днів
        self.assertEqual(resmatch.settled_near(rows, [mk("")], done), [])


class JournalWriteFailureTests(CoreBase):
    """Ошибка записи журнала (файл открыт в Excel -> PermissionError) — предупреждение, а не остановка (аудит 09.12.2026)."""

    def _core(self, *extra):
        p = self.write_schedule([sched_item("Blinkova A.", "Heddar H.")])
        return run_cli("core", p, "--min-share", "0.5", "--min-score", "0", *extra)

    @mock.patch("itfbot.integrations.telegram._reliable", lambda e, col: True)   # тут перевіряється доставка
    def test_permission_errors_do_not_stop_run_and_telegram_still_arrives(self):
        from itfbot import core_cmds
        open(self.path(".telegram_token"), "w").write("1:T")
        open(self.path(".telegram_chat"), "w").write("5")
        denied = PermissionError(13, "Permission denied")
        with mock.patch.object(core_cmds, "core_log", side_effect=denied), \
                mock.patch.object(core_cmds, "_append_run", side_effect=denied), \
                mock.patch.object(core_cmds._pred, "record", side_effect=denied), \
                FakeNet(lambda *a: {"ok": True}) as net:
            code, out, err = self._core("--telegram")
        self.assertEqual(code, 0, err + out)
        for name in ("core_log.csv", "core_runs.csv", "predictions.csv"):
            self.assertIn(f"{name} не записано", out)
        msgs = [parse_qs(c[1].decode("utf-8"))["text"][0] for c in net.calls if "telegram" in c[0]]
        self.assertEqual(len(msgs), 2)                                            # зведення + матч: прогнозы дошли
        self.assertIn("Журналы не записаны", msgs[0])
        self.assertIn("predictions.csv", msgs[0])

    def test_rerun_after_failed_prediction_write_does_not_duplicate_predictions(self):
        from itfbot import core_cmds
        with mock.patch.object(core_cmds._pred, "record", side_effect=PermissionError(13, "denied")):
            self.assertEqual(self._core()[0], 0)
        self.assertEqual(len(self.log()), 1)                                      # core_log дописан, predictions нет
        self.assertEqual(P.read(), [])
        self.assertEqual(self._core()[0], 0)
        self.assertEqual(len(P.read()), 1)                                        # повтор записал прогноз ровно один раз
        self.assertEqual(len(self.log()), 2)                                      # core_log — по снимку на запуск (так и задумано)
        self.assertEqual(self._core()[0], 0)
        self.assertEqual(len(P.read()), 1)                                        # дальше predictions обновляется, не дублируется

    def test_card_survives_locked_core_log(self):
        from itfbot import core_cmds
        with mock.patch.object(core_cmds, "core_log", side_effect=PermissionError(13, "denied")):
            code, out, err = run_cli("card", FAV_A, FAV_B, "--date", "2026-11-14")
        self.assertEqual(code, 0, err)
        self.assertIn("core_log.csv не записано", out)

    def test_review_yesterday_failure_is_a_note_not_a_stop(self):
        from itfbot import auto
        P.record([fake_ev(YDAY, 0.75, None)])
        notes = []
        with mock.patch.object(auto._pred, "fill_results", side_effect=PermissionError(13, "denied")):
            auto._review_safely(None, notes)
        self.assertEqual(len(notes), 1)
        self.assertIn("predictions.csv не обновлён", notes[0])
        notes.clear()
        with mock.patch.object(auto._pred, "fill_results", side_effect=ValueError("boom")):
            auto._review_safely(None, notes)
        self.assertIn("Разбор вчерашних прогнозов не удался", notes[0])


class AutoAuditTests(helpers.TmpCase):
    """auto: окно результатов, перестройка модели после неудачного build, сбой импорта, пустое расписание (аудит 09.12.2026)."""

    def _import_file(self, day):
        with open(self.path("data", f"wta_matches_fs_{day.strftime('%Y%m%d')}.csv"), "w", encoding="utf-8") as f:
            f.write("x\n")

    def test_results_window_default_explicit_and_gap(self):
        from itfbot import auto
        ns = lambda days=None: argparse.Namespace(results_days=days)
        self.assertEqual(auto._results_days(ns()), ["yesterday", "today"])               # нет файлов импорта — как раньше
        self._import_file(TODAY - datetime.timedelta(days=1))
        self.assertEqual(auto._results_days(ns()), ["yesterday", "today"])               # импорт вчера — окно и так закрывает всё
        self._import_file(TODAY + datetime.timedelta(days=3))                            # дата из будущего игнорируется
        self.assertEqual(auto._results_days(ns()), ["yesterday", "today"])
        os.remove(self.path("data", f"wta_matches_fs_{(TODAY + datetime.timedelta(days=3)).strftime('%Y%m%d')}.csv"))
        os.remove(self.path("data", f"wta_matches_fs_{(TODAY - datetime.timedelta(days=1)).strftime('%Y%m%d')}.csv"))
        self._import_file(TODAY - datetime.timedelta(days=4))                            # пропущены дни
        self.assertEqual(auto._results_days(ns()), ["last7days"])
        self.assertEqual(auto._results_days(ns(["2026-11-01"])), ["2026-11-01"])         # явный --results-days не трогаем

    def test_raw_response_without_new_rows_counts_as_import_day(self):
        """День без новых матчей: CSV не создаётся, но fs_raw_*.json есть — окно не раздувается до last7days каждый день."""
        from itfbot import auto
        ns = argparse.Namespace(results_days=None)
        self._import_file(TODAY - datetime.timedelta(days=4))
        with open(self.path("data", f"fs_raw_{(TODAY - datetime.timedelta(days=1)).strftime('%Y%m%d')}_0800.json"), "w") as f:
            f.write("[]")
        self.assertEqual(auto._results_days(ns), ["yesterday", "today"])

    def test_cli_default_for_results_days_is_unset(self):
        from itfbot import cli
        self.assertIsNone(cli.build_parser().parse_args(["auto"]).results_days)
        self.assertEqual(cli.build_parser().parse_args(["auto", "--results-days", "last7days"]).results_days, ["last7days"])

    def test_after_results_builds_when_data_is_newer_than_model(self):
        from itfbot import auto
        a = argparse.Namespace(fill_usd=0)
        with mock.patch.object(auto, "build_or_skip") as build, mock.patch.object(auto, "_data_newer_than_model", return_value=True):
            self.assertFalse(auto._after_results(a, 0, False, []))
            build.assert_called_once()
        with mock.patch.object(auto, "build_or_skip") as build, mock.patch.object(auto, "_data_newer_than_model", return_value=False):
            self.assertFalse(auto._after_results(a, 0, False, []))
            build.assert_not_called()
        with mock.patch.object(auto, "build_or_skip") as build, mock.patch.object(auto, "_data_newer_than_model", return_value=True):
            self.assertTrue(auto._after_results(argparse.Namespace(fill_usd=1.0), 0, False, []))   # с --fill-usd: после добора
            build.assert_not_called()

    def test_import_failure_does_not_stop_the_run(self):
        from itfbot import auto
        a = argparse.Namespace(results_days=["yesterday"], max_results=10, no_cito=True)
        notes = []
        for boom in (SystemExit("битый файл"), ValueError("плохой JSON")):
            with mock.patch.object(auto, "_apify_run", return_value=[]), \
                    mock.patch.object(auto, "import_flashscore_cmd", side_effect=boom):
                added, _cost = auto._fetch_results(a, "tok", 1.0, notes)
            self.assertEqual(added, 0)
        self.assertEqual(len(notes), 2)
        self.assertIn("не импортированы", notes[0])
        self.assertIn("import-flashscore", notes[0])

    def test_empty_apify_schedule_tries_oddspapi_and_never_raises(self):
        from itfbot import auto
        a = argparse.Namespace(days=["today"], max_results=10)
        item = {"homePlayer": "A", "awayPlayer": "B"}
        notes = []
        with mock.patch.object(auto, "_apify_run", return_value=[]), \
                mock.patch.object(auto, "oddspapi_schedule", return_value=[item]):
            sch, _ = auto._fetch_schedule(a, "apify", "tok", 1.0, notes)
        self.assertEqual(sch, [item])
        self.assertIn("Расписание Apify пустое; взято из OddsPapi", notes[-1])
        with mock.patch.object(auto, "_apify_run", return_value=[]), \
                mock.patch.object(auto, "oddspapi_schedule", side_effect=SystemExit("нет ключа")):
            sch, _ = auto._fetch_schedule(a, "apify", "tok", 1.0, notes)
        self.assertEqual(sch, [])
        self.assertIn("OddsPapi недоступен", notes[-1])
        with mock.patch.object(auto, "_apify_run", return_value=[item]), \
                mock.patch.object(auto, "oddspapi_schedule", side_effect=AssertionError("не нужен")):
            sch, _ = auto._fetch_schedule(a, "apify", "tok", 1.0, notes)               # непустой ответ — OddsPapi не трогаем
        self.assertEqual(sch, [item])


def op_fixture(p1, p2, status=0, cat="ITF Women", tn="Town0", days=1):
    st = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=days)).replace(hour=9, minute=0, second=0, microsecond=0)
    return {"fixtureId": f"f-{p1}", "participant1Name": p1, "participant2Name": p2, "statusId": status, "categoryName": cat,
            "tournamentName": tn, "startTime": st.strftime("%Y-%m-%dT%H:%M:%S.000Z"), "sportId": 12}


class AutoWithoutApifyTests(CoreBase):
    def setUp(self):
        super().setUp()
        open(self.path(".apify_token"), "w").write("tok")

    def test_schedule_falls_back_to_oddspapi_when_apify_has_no_funds(self):
        open(self.path(".oddspapi_key"), "w").write("K")
        fx = [op_fixture(FAV_A, FAV_B), op_fixture("Done A", "Done B", status=2), op_fixture("Utr A", "Utr B", cat="UTR Women"),
              op_fixture("Dbl A / X", "Dbl B / Y")]

        def h(url, data, headers):
            if "apify" in url:
                raise http_error(url, 403, '{"error":{"type":"platform-feature-disabled","message":"monthly usage limit"}}')
            if "fixtures" in url:
                return fx
            raise AssertionError(url)
        with FakeNet(h) as net:
            code, out, err = run_cli("auto", "--no-results", "--min-share", "0.5", "--min-score", "0")
        self.assertEqual(code, 0, err + out)
        self.assertIn("Беру розклад з OddsPapi", out)
        sch = json.load(open(self.path("schedule.json"), encoding="utf-8"))
        self.assertEqual([(s["homePlayer"], s["source"], s["tournament"]) for s in sch], [(FAV_A, "oddspapi", "ITF Town0")])
        self.assertEqual(len([c for c in net.calls if "fixtures" in c[0]]), 1)
        r, = self.log()
        self.assertEqual({r["p1"], r["p2"]}, {FAV_A, FAV_B})                    # повне ім'я з OddsPapi зіставлено з базою
        self.assertEqual(len(P.read()), 1)

    def test_no_schedule_anywhere_stops_with_both_reasons(self):
        def h(url, data, headers):
            raise http_error(url, 403, "limit")
        with FakeNet(h):
            code, out, err = run_cli("auto", "--no-results")
        self.assertNotEqual(code, 0)
        self.assertIn("Apify", err)
        self.assertIn("OddsPapi", err)

    @mock.patch("itfbot.integrations.telegram._reliable", lambda e, col: True)   # тут перевіряється доставка
    def test_results_failure_is_skipped_and_reported(self):
        open(self.path(".telegram_token"), "w").write("1:T")
        open(self.path(".telegram_chat"), "w").write("5")
        P.record([fake_ev(YDAY, 0.75, None)])

        def h(url, data, headers):
            if "telegram" in url:
                return {"ok": True}
            if json.loads(data.decode()).get("matchStatus") == ["finished"]:
                raise http_error(url, 403, "monthly usage limit")
            return [sched_item("Blinkova A.", "Heddar H.")]
        with FakeNet(h) as net:
            code, out, err = run_cli("auto", "--min-share", "0.5", "--min-score", "0", "--telegram")
        self.assertEqual(code, 0, err)
        self.assertIn("Результаты не получены", out)
        tg = [parse_qs(c[1].decode("utf-8"))["text"][0] for c in net.calls if "telegram" in c[0]]
        self.assertEqual(len(tg), 3, tg)                                       # огляд учорашніх (з попередженням) + зведення + матч
        self.assertIn("Результаты не получены", tg[0])
        self.assertIn("ПРОГНОЗЫ ЗА", tg[0])
        self.assertIn("ITF · прогнозы", tg[1])

    @mock.patch("itfbot.integrations.telegram._reliable", lambda e, col: True)   # тут перевіряється доставка
    def test_evening_run_without_results_does_not_repeat_review(self):
        open(self.path(".telegram_token"), "w").write("1:T")
        open(self.path(".telegram_chat"), "w").write("5")
        P.record([fake_ev(YDAY, 0.75, None)])

        def h(url, data, headers):
            return {"ok": True} if "telegram" in url else [sched_item("Blinkova A.", "Heddar H.")]
        with FakeNet(h) as net:
            code, out, err = run_cli("auto", "--no-results", "--min-share", "0.5", "--min-score", "0", "--telegram")
        self.assertEqual(code, 0, err)
        tg = [parse_qs(c[1].decode("utf-8"))["text"][0] for c in net.calls if "telegram" in c[0]]
        self.assertEqual(len(tg), 2)                                           # зведення + матч, без огляду
        self.assertNotIn("ПРОГНОЗЫ ЗА", "".join(tg))

    def test_schedule_source_oddspapi_needs_no_apify_call(self):
        open(self.path(".oddspapi_key"), "w").write("K")

        def h(url, data, headers):
            if "fixtures" in url:
                return {"fixtures": [op_fixture(FAV_A, FAV_B, tn="Town0 Qualification")]}
            raise AssertionError(url)
        with FakeNet(h):
            code, out, err = run_cli("auto", "--no-results", "--schedule-source", "oddspapi", "--min-share", "0.5", "--min-score", "0")
        self.assertEqual(code, 0, err)
        s, = json.load(open(self.path("schedule.json"), encoding="utf-8"))
        self.assertTrue(s["isQualification"])

    def _evening_fill(self, *extra):
        from unittest import mock
        from itfbot import auto
        open(self.path(".oddspapi_key"), "w").write("K")
        pick = mock.Mock(return_value=(["Fav A."], 0.15))
        fill = mock.Mock(return_value=(0, 0.15))

        def h(url, data, headers):
            if "fixtures" in url:
                return {"fixtures": [op_fixture(FAV_A, FAV_B)]}
            raise AssertionError(url)                                            # жодного запиту Apify, крім fill (він підмінений)
        with FakeNet(h), mock.patch.object(auto, "_fill_pick", pick), mock.patch.object(auto, "sol_fill", fill):
            code, out, err = run_cli("auto", "--no-results", "--schedule-source", "oddspapi", "--fill-usd", "1",
                                     "--min-share", "0.5", "--min-score", "0", *extra)
        return code, out, err, pick, fill

    def test_evening_oddspapi_schedule_still_fills_with_top_pairs_threshold(self):
        from itfbot.config import FILL_MIN_SHARE
        code, out, err, pick, fill = self._evening_fill()
        self.assertEqual(code, 0, err + out)
        self.assertEqual(pick.call_args.kwargs["min_share"], FILL_MIN_SHARE)
        self.assertEqual(fill.call_args.args[:3], (["Fav A."], "tok", 1.0))       # ключ Apify узято, хоча результатів і розкладу Apify немає
        code, out, err, pick, fill = self._evening_fill("--fill-min-share", "0.7")
        self.assertEqual(pick.call_args.kwargs["min_share"], 0.7)

    def test_evening_fill_without_apify_key_is_skipped_not_fatal(self):
        os.remove(self.path(".apify_token"))
        code, out, err, pick, fill = self._evening_fill()
        self.assertEqual(code, 0, err + out)
        self.assertIn("Подтягивание игроков пропущено", out)
        pick.assert_not_called()
        fill.assert_not_called()
        self.assertEqual(len(P.read()), 1)                                         # прогнози все одно є


def tg_ev(hhmm, p16, n_dog=20, conf="середня", fav="Anna Strong", dog="Bea Weak", n_fav=40, age=3, n_eff=600,
          st=("ok", "ok")):
    """Відібраний матч для Telegram. Рейтинг надійності за замовчуванням 🟢 (89): у слабкої 20 матчів,
    обидві грали 3 дні тому."""
    lines = [(L, max(0.01, min(0.99, p16 + 0.1 * (L - 16.5))), max(0.01, min(0.99, p16 + 0.1 * (L - 16.5))) - 0.04, 2.0)
             for L in (13.5, 14.5, 15.5, 16.5, 17.5, 18.5)]
    h, mi = map(int, hhmm.split(":"))
    return {"day": TODAY.toordinal(), "meta": {"when": f"Ср {TODAY.strftime('%d.%m')} {hhmm}", "t": "W35 Town", "ts": h * 3600 + mi * 60,
                                               "src": "Superbet", "st": st},
            "mk": {"pw": 0.97, "mean": 15.0, "n": n_eff, "n_eff": n_eff}, "fav": fav, "dog": dog, "verdict": "КАНДИДАТ",
            "score": 80.0, "conf": conf, "share": 0.82, "share_lo": 0.79, "qual": False, "lines": lines, "bets": [],
            "wd": 2, "F": {"n": n_fav, "age": age, "name": fav}, "D": {"n": n_dog, "age": age, "name": dog},
            "neg": [], "data": [], "excl": []}


class TelegramLayoutTests(helpers.TmpCase):
    """Telegram: зведення дня + окреме повідомлення на кожен матч у порядку початку (25.11.2026); без кефів, з рейтингом
    надійності даних і головним вибором (рішення власника 08.12.2026)."""

    def msgs(self, evs):
        from unittest import mock
        from itfbot.integrations import telegram as T
        with mock.patch.object(T, "_db_gaps", lambda ctx: ""):
            return T._tg_messages({"усього": 40}, evs, 3, 1, {"day": TODAY.toordinal()}, 0.12, TODAY.toordinal())

    def test_delivered_versions_survive_updates_and_partial_failure(self) -> None:
        from itfbot.integrations import telegram as T
        start = (datetime.datetime.now() + datetime.timedelta(hours=1)).timestamp()
        events = [fake_ev(TODAY, ts=start, n1=n) for n in ("Ada Alpha", "Bea Beta", "Cara Gamma")]
        P.record(events)
        msgs = ["Сводка", "Карточка 1", "Карточка 2", "Карточка 3"]

        def report(i: int, status: str) -> None:
            if i:
                self.assertTrue(P.log_delivery(events[i - 1], msgs[i], status))

        sent = [(True, ""), (True, ""), (False, "сбой")]
        picks = [("U16.5", "", 0.72), ("H5.5", "", 0.73)]
        with mock.patch.object(T, "tg_send", side_effect=sent), mock.patch.object(T, "TG_PAUSE", 0), \
                mock.patch.object(P._pick, "shown_picks", return_value=picks):
            self.assertFalse(T.tg_send_many(msgs, report)[0])
        P.record([dict(events[0], lines=[], score=10)])
        rows = P.read()
        ds = [json.loads(r["deliveries"])[0] for r in rows]
        self.assertEqual([d["status"] for d in ds], ["sent", "failed", "skipped"])
        self.assertEqual(ds[0]["day"], TODAY.isoformat())
        self.assertEqual(len(ds[0]["version"]), 64)
        self.assertEqual(ds[0]["picks"], [["U16.5", 0.72], ["H5.5", 0.73]])
        rows[0].update(result="6-1 6-2", total_games="15", fav_won="1")
        flipped = dict(rows[0], fav=rows[0]["dog"], dog=rows[0]["fav"], result="1-6 2-6", fav_won="0")
        card, = P.published_cards([flipped])
        self.assertEqual((card["result"], card["fav_won"]), ("6-1 6-2", "1"))
        self.assertEqual((card["snapshot"]["junior_n"], card["snapshot"]["qual"]), (0, False))
        txt = P.review_text(rows, TODAY.isoformat(), chat=True)
        self.assertIn("зашло 2 из 2", txt)
        self.assertIn("Ada Alpha", txt)
        self.assertNotIn("Bea Beta", txt)
        self.assertNotIn("Cara Gamma", txt)

    def test_limit_and_unrounded_two_nil(self) -> None:
        from itfbot.integrations import telegram as T
        evs = [tg_ev(f"{h:02d}:00", 0.8) for h in range(1, 18)]
        evs[0]["full"] = ({"sets": {"2-0": 0.4999}, "hcp": {}, "pw": 0.9},) * 2
        selected, _, _ = T._tg_select(evs)
        self.assertEqual(selected, evs[1:16])
        self.assertIn(TODAY.isoformat(), T._match_msg(selected[0]))
        with mock.patch.object(T, "_tg_conf", return_value=("fake", "1")), \
                mock.patch.object(T, "_tg_call", return_value={"ok": False}):
            self.assertFalse(T.tg_send("Проверка")[0])

    def test_only_reliable_pairs_go_to_chat_in_start_order(self):
        """Рішення власника 12.12.2026 замінює «усі відібрані» (08.12.2026): неточний прогноз у чат не йде."""
        evs = [tg_ev("13:00", 0.80), tg_ev("11:30", 0.80, fav="Cleo Early", dog="Dana Low"), tg_ev("12:00", 0.80, n_dog=0),
               tg_ev("12:30", 0.80, n_dog=15, age=100), tg_ev("14:00", 0.45),
               tg_ev("12:45", 0.80, n_dog=12, age=170, n_eff=0, st=("heur", "ok"))]
        head, *one = self.msgs(evs)
        self.assertEqual(len(one), 4)                                             # 🟡 і 🔴 відсіяні, 🔵 80 — ні
        self.assertIn("ITF · прогнозы", head)
        self.assertIn("В расписании 40 матчей, в прогнозе 4", head)
        self.assertIn("Не отправлены как ненадёжные: 2 (видно в консоли)", head)
        rows = [ln for ln in head.splitlines() if re.match(r"^(🟢|🟡|🔵|🔴) \d+ ", ln)]
        self.assertEqual([r.split()[2] for r in rows], ["11:30", "12:00", "13:00", "14:00"])
        self.assertEqual(rows[0], "🟢 89 11:30 Early — Low")
        self.assertTrue(one[0].startswith("🟢 89/100 · 11:30 · W35 Town"), one[0])
        self.assertIn("в чат идут только 🟢 и 🔵 от 70", head)
        self.assertIn("отдельные рынки, а не один связный сценарий", head)
        self.assertIn("Ставки делаешь только ты", head)
        self.assertNotIn("Экспресс", head)                                       # экспрессы — только в консоли
        self.assertNotIn("→", "\n".join([head] + one))

    def test_pair_without_choice_or_with_unlikely_two_nil_is_not_sent(self):
        from itfbot import pick as PK
        with mock.patch.object(PK, "shown_picks", return_value=[]):
            msgs = self.msgs([tg_ev("12:00", 0.80)])
        self.assertEqual(len(msgs), 1)
        self.assertIn("Надёжных прогнозов по этому расписанию нет", msgs[0])
        from itfbot.integrations import telegram as T
        e = tg_ev("12:00", 0.80)
        for p20, ok in ((0.45, False), (0.50, True)):
            e["full"] = ({"sets": {"2-0": p20}, "hcp": {}, "pw": 0.9},) * 2
            self.assertEqual(T._reliable(e, (100, "🟢", [])), ok, p20)

    def test_summary_says_how_many_were_cut_by_from(self):
        from unittest import mock
        from itfbot.integrations import telegram as T
        with mock.patch.object(T, "_db_gaps", lambda ctx: ""):
            head = T._tg_messages({"усього": 40, "раніше --from": 30}, [], 0, 0, {"day": TODAY.toordinal()}, 0.12,
                                  TODAY.toordinal())[0]
        self.assertIn("В расписании 40 матчей, в прогнозе 0 (начало раньше --from: 30, не оценивались)", head)
        self.assertNotIn("--from", self.msgs([tg_ev("13:00", 0.80)])[0])

    def test_more_than_limit_takes_rating_then_earlier(self):
        """При избытку — за рейтингом, потім раніше за часом; показ — за початком."""
        from itfbot.integrations import telegram as T
        evs = [tg_ev("10:00", 0.80, fav="Anna Lower", dog="Dog One", age=30),
               tg_ev("16:00", 0.80, fav="Anna Lategreen", dog="Dog Two"),
               tg_ev("11:00", 0.80, fav="Anna Earlygreen", dog="Dog Three")]
        with mock.patch.object(T, "TG_MAX_MATCHES", 2):
            head, *one = self.msgs(evs)
        self.assertEqual([m.splitlines()[1].split()[0] for m in one], ["EARLYGREEN", "LATEGREEN"])
        self.assertIn("… и ещё 1 надёжных ниже по рейтингу", head)
        with mock.patch.object(T, "TG_MAX_MATCHES", 1):
            _h, only = self.msgs(evs)
        self.assertIn("11:00", only.splitlines()[0])                             # равный рейтинг — раньше по времени

    def test_profitability_caveat_is_in_summary(self):
        head, one = self.msgs([tg_ev("12:00", 0.80)])
        self.assertIn("прибыльность не доказана", head)
        self.assertIn("➡️ ГЛАВНЫЙ ВЫБОР: Сумма геймов <16.5", one.splitlines())

    def test_token_file_is_read_with_decode_secret(self):
        """Файл из PowerShell (UTF-16 с BOM) и пробелы/кавычки не портят токен."""
        from itfbot.integrations import telegram as T
        with open(T.TG_TOKEN_FILE, "wb") as f:
            f.write(b"\xff\xfe" + "123:ABC_def\r\n".encode("utf-16-le"))
        with open(T.TG_CHAT_FILE, "wb") as f:
            f.write(b'\xef\xbb\xbf" -1001 "\n')
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TELEGRAM_TOKEN", None)
            os.environ.pop("TELEGRAM_CHAT", None)
            self.assertEqual(T._tg_conf(), ("123:ABC_def", "-1001"))

    def test_no_candidates_is_said_plainly(self):
        msgs = self.msgs([])
        self.assertEqual(len(msgs), 1)
        self.assertIn("прогнозов нет", msgs[0])

    def test_message_without_full_breakdown_has_total_and_pick(self):
        e = tg_ev("12:00", 0.80)
        e["mk"]["d"] = {"T": {14: 0.3, 16: 0.4, 19: 0.3}}
        _head, one = self.msgs([e])
        lines = one.splitlines()
        self.assertEqual(lines[1], "STRONG (сильная) — Weak (слабая)")
        self.assertIn("Всего геймов: 16", lines)
        self.assertIn("➡️ ГЛАВНЫЙ ВЫБОР: Сумма геймов <16.5", lines)            # 14.5, 15.5 < 70 %
        self.assertNotIn("%", one)
        self.assertNotIn("Победитель", one)
        self.assertNotIn("ℹ", one)                                               # 🟢 — причин не пишем
        self.assertNotIn("18.5", one)                                            # лінію 18.5 не радимо (26.11.2026)

    def test_junior_matches_marked_and_shown_without_them(self):
        e = tg_ev("12:00", 0.80)
        e["junior"], e["alt"] = {"Bea Weak": 12}, tg_ev("12:00", 0.10)           # без юниорских «меньше» не набирает
        _head, one = self.msgs([e])
        lines = one.splitlines()
        self.assertEqual(lines[1], "STRONG (сильная) — Weak (слабая) 🎓")
        jl = next(ln for ln in lines if ln.startswith("🎓"))
        self.assertIn("с юниорскими матчами Weak (12, вес 0.4)", jl)
        self.assertIn("Без них: победитель Strong, выбор «Победа Strong»", jl)         # інший розрахунок
        self.assertIn("➡️ ГЛАВНЫЙ ВЫБОР: Сумма геймов <16.5", lines)
        self.assertNotIn("%", one)
        self.assertTrue(lines[0].startswith("🟢 79/100 "), lines[0])              # 89 − штраф REL_PENALTY["junior"]

    def test_same_surname_keeps_full_names(self):
        _head, one = self.msgs([tg_ev("12:00", 0.80, fav="Mirra Andreeva", dog="Erika Andreeva")])
        self.assertIn("MIRRA ANDREEVA (сильная) — Erika Andreeva (слабая)", one)

    def test_warnings_retirement_and_fatigue(self):
        from itfbot.integrations.telegram import _warns
        e = tg_ev("12:00", 0.80)
        d = e["day"]
        e["F"] = {"m7": 5, "h": [[d - 10, "X", 0, 3, 2, 2, "", 0, 0, 1, ""], [d - 1, "Y", 1, 12, 10, 3, "", 0, 0, 0, ""]]}
        e["D"] = {"n": 20, "h": [[d - 3, "Z", 0, 1, 4, 1, "", 0, 0, 1, ""]]}
        e["bets"] = [{"kind": "U", "key": 16.5, "odds": 2.40}]                     # рынок ≈42%, модель намного выше
        w = " | ".join(_warns(e))
        self.assertIn("снялась по ходу матча 10 дн. назад", w)
        self.assertIn("вчера играла 3 сета", w)
        self.assertIn("Соперница недавно снялась", w)
        self.assertIn("5 матчей за 7 дней", w)
        self.assertNotIn("подозрительно высокий", w)                           # кэфов в сообщении нет (08.12.2026)
        self.assertIn("⚠ Рынок оценивает «меньше 16.5» намного ниже модели — проверь новости и состав", w)
        self.assertNotIn("2.40", w)                                             # предупреждение без чисел кэфа
        e2 = tg_ev("12:00", 0.80)
        e2["F"], e2["bets"] = {"m7": 1, "h": [[d - 4, "Y", 1, 12, 3, 2, "", 0, 0, 0, ""]]}, [{"kind": "U", "key": 16.5, "odds": 1.30}]
        self.assertEqual(_warns(e2), [])

    def test_short_names(self):
        from itfbot.integrations.telegram import _short
        self.assertEqual(_short("Katarina Zavatska"), "Zavatska")
        self.assertEqual(_short("Kraljevic N. W."), "Kraljevic")
        self.assertEqual(_short("Noemy De Bessa"), "De Bessa")

    def test_send_many_paces_and_reports_partial_failure(self):
        from itfbot.integrations import telegram as T
        open(T.TG_TOKEN_FILE, "w").write("1:T")
        open(T.TG_CHAT_FILE, "w").write("5")
        n = {"i": 0}

        def h(url, data, headers):
            n["i"] += 1
            if n["i"] == 2:
                raise http_error(url, 429, '{"ok":false,"parameters":{"retry_after":7}}')      # «слишком часто» -> повтор
            if n["i"] == 5:
                raise http_error(url, 400, "bad")
            return {"ok": True}
        with FakeNet(h) as net:
            ok, msg = T.tg_send_many(["a", "b", "c", "d"])
        self.assertFalse(ok)
        self.assertIn("отправлено 3 из 4", msg)
        self.assertEqual(len(net.calls), 5)


class FillPickTests(CoreBase):
    def test_threshold_limits_paid_fill_to_wide_gap_pairs(self):
        from itfbot.config import FILL_MIN_SHARE
        from itfbot.core.match import _core_index, core_ctx, core_match, core_resolve_fs
        from itfbot.integrations.apify import _fill_pick
        it = sched_item("Blinkova A.", "Heddar H.")
        ctx = core_ctx()
        _core_index(ctx)
        (n1, s1), (n2, s2) = core_resolve_fs("Blinkova A.", ctx), core_resolve_fs("Heddar H.", ctx)
        sh = core_match(ctx, n1, n2, "Hard", TODAY.toordinal(), False, s1, s2, lvl=it.get("tournament"))["share"]   # рівень, як у _fill_pick
        self.assertEqual(len(_fill_pick([it], 100, min_share=sh - 0.01, stale_days=0)[0]), 2)
        self.assertEqual(_fill_pick([it], 100, min_share=sh + 0.01, stale_days=0)[0], [])     # друга черга вимкнена (T-025)
        self.assertEqual(_fill_pick.__defaults__[-1], FILL_MIN_SHARE)


class TourIndexTests(helpers.TmpCase):
    def test_level_and_surface_from_recent_base(self):
        from itfbot import auto
        d = (TODAY - datetime.timedelta(days=5)).strftime("%Y%m%d")
        with open(self.path("data", "wta_matches_fs_20260101.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, COLS)
            w.writeheader()
            w.writerow({"tourney_name": "W75 Florianópolis", "surface": "Clay", "tourney_date": d, "winner_name": "a", "loser_name": "b", "score": "6-0 6-0"})
        idx = auto._tour_index()
        self.assertEqual(idx[auto._tkey("Florianopolis")][1:], ("W75 Florianópolis", "Clay"))
        self.assertEqual(auto._tkey("Heraklion 2"), "heraklion")
        self.assertEqual(auto._tkey("W35 Heraklion 4"), "heraklion")


class ToolsTests(unittest.TestCase):
    def test_calib_fit_pulls_overconfident_model_down_and_is_monotone(self):
        import random, sys
        sys.path.insert(0, os.path.join(helpers.ROOT, "tools"))
        import calib_fit
        rnd = random.Random(1)
        data = []
        for i in range(3000):
            p = rnd.random()
            data.append((f"d{i % 40:02d}", p, int(rnd.random() < 0.5 + 0.6 * (p - 0.5))))    # модель надто впевнена
        kn = calib_fit.fit(data)
        ys = [cal.under(i / 100, kn) for i in range(101)]
        self.assertTrue(all(b >= a for a, b in zip(ys, ys[1:])))
        self.assertLess(cal.under(0.9, kn), 0.85)
        self.assertGreater(cal.under(0.1, kn), 0.15)

    def test_bundle_never_contains_keys_and_has_lf_script(self):
        import sys, tarfile, tempfile, contextlib, io
        sys.path.insert(0, os.path.join(helpers.ROOT, "tools"))
        import make_vps_bundle as MB
        from itfbot.config import SECRET_SOURCES
        self.assertLessEqual({f for _env, f in SECRET_SOURCES}, MB.SECRETS)        # кожен ключ проєкту виключено (T-026: .cito_key)
        with tempfile.TemporaryDirectory() as d:
            with contextlib.redirect_stdout(io.StringIO()):
                MB.main([d, "--code-only"])
            names = tarfile.open(os.path.join(d, "itf_bot_code.tar")).getnames()
            self.assertIn("itfbot/calibration.py", names)
            with tarfile.open(os.path.join(d, "itf_bot_code.tar")) as bundle:
                self.assertNotIn(b"\r\n", bundle.extractfile("tools/vps_bot.sh").read())
            self.assertFalse([n for n in names if os.path.basename(n) in MB.SECRETS or "__pycache__" in n])
            self.assertNotIn(b"\r\n", open(os.path.join(d, "vps_bot.sh"), "rb").read())
            self.assertTrue(os.path.exists(os.path.join(d, "SHA256SUMS")))
        with self.assertRaises(SystemExit):
            MB.main([os.path.join(helpers.ROOT, "tmp_bundle")])                  # усередині проєкту — відмова


if __name__ == "__main__":
    unittest.main()

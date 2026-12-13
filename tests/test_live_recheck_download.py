"""recheck (повторна перевірка кефів) і download (мережа підмінена). (live прибрано 24.11.2026.)"""
import datetime, os, re, time, unittest

from helpers import FAV_A, FAV_B, ModelCase, TmpCase, run_cli
from netfake import FakeNet, http_error
from itfbot.core.match import core_ctx
from itfbot.integrations import oddspapi
from itfbot.integrations.oddspapi import _op_watch_load, _op_watch_save


def p_under_row(out):
    m = re.search(r"оцінка\s+\|\s+(\d+\.\d)%", out)
    return float(m.group(1)) if m else None


class Recheck(ModelCase):
    def setUp(self):
        for f in ("oddspapi_watch.json", "oddspapi_usage.json", "oddspapi_markets.json", "oddspapi_fixtures.json", "odds_oddspapi.csv",
                  ".oddspapi_key", ".telegram_token", ".telegram_chat"):
            if os.path.exists(self.path(f)):
                os.remove(self.path(f))
        open(self.path(".oddspapi_key"), "w").write("KEY\n")
        core_ctx()
        self.day = datetime.date.today().toordinal()

    def watch(self, start_in_h=1.0, **kw):
        w = {"fid": "F1", "p1": "Hind Heddar", "p2": "Anna Blinkova", "fday": self.day, "swap": False, "h": "Heddar H.", "w": "Blinkova A.",
             "n1": FAV_B, "n2": FAV_A, "s1": "ok", "s2": "ok", "q": False, "surf": "Hard", "day": self.day,
             "start": time.time() + start_in_h * 3600, "when": "Нд 15.11 10:00", "t": "W15 Town0", "score": 70.0, "best": False, "book": "superbet.pl",
             "lines": {"16.5": 2.0}, "checked": "2026-11-13 08:00", "rechecked": ""}
        w.update(kw)
        oddspapi._op_watch_save([w], {})
        return w

    def handler(self, under=1.8, line="16.5"):
        # «менше 16.5»: з 09.12.2026 ставкою стає лише лінія .5 з поправкою calibration (13.5–17.5, рішення власника);
        # для цієї пари поріг «від» за P з поправкою ≈ 1.77, тож @3.20 правило проходить, а @1.20 — ні
        def h(url, *a):
            if "/markets" in url:
                return [{"marketId": 500, "marketName": "Total Games", "period": "result", "handicap": line,
                         "outcomes": [{"outcomeId": 10, "outcomeName": "Over"}, {"outcomeId": 11, "outcomeName": "Under"}]},
                        {"marketId": 121, "marketName": "Winner", "period": "result", "outcomes": [{"outcomeId": 1, "outcomeName": "1"}, {"outcomeId": 2, "outcomeName": "2"}]}]
            if "/odds" in url:
                pr = lambda p: {"players": {"0": {"price": p, "active": True}}}
                return {"bookmakerOdds": {"superbet.pl": {"markets": {"500": {"outcomes": {"10": pr(1.3), "11": pr(under)}},
                                                                      "121": {"outcomes": {"1": pr(1.05), "2": pr(8.0)}}}}}}
            raise AssertionError(url)
        return h

    def test_retry_telegram_without_rebuying_prices(self) -> None:
        import csv
        from unittest import mock

        w = self.watch(best=True, draw="MAIN", fts=int(time.time()) + 4200)
        args = ("recheck", "--min-share", "0.5", "--min-score", "0", "--telegram")
        with mock.patch.object(oddspapi, "tg_send", return_value=(False, "offline")) as failed, \
                FakeNet(self.handler(under=1.2)):
            _, _, err = run_cli(*args)
        self.assertIn("offline", err)
        self.assertIn("СИГНАЛ ОТМЕНЁН", failed.call_args.args[0])
        with open(oddspapi.OP_LOG, encoding="utf-8") as fh:
            row, = csv.DictReader(fh)
        expected = datetime.datetime.fromtimestamp(w["fts"], datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertEqual((row["start_utc"], row["draw"], row["book"]), (expected, "MAIN", "superbet.pl"))
        self.assertTrue(row["ts"])
        _op_watch_save([w])
        with mock.patch.object(oddspapi, "tg_send", return_value=(True, "")) as sent, \
                FakeNet(lambda *a: self.fail("цены уже получены")) as net:
            for _ in range(2):
                self.assertEqual(run_cli(*args, "--oddspapi-max", "0")[0], 0)
        sent.assert_called_once_with(*failed.call_args.args)
        self.assertEqual(net.calls + net.account_calls, [])
        self.assertNotIn("pending_tg", _op_watch_load()["F1"])

    def test_partial_delivery_retries_only_the_failed_message(self) -> None:
        from unittest import mock

        watches = [{"fid": fid, "pending_tg": {"text": fid, "until": time.time() + 1800}, "rechecked": "yes"}
                   for fid in ("already sent", "retry me")]
        _op_watch_save(watches, {})
        answers = [(True, ""), (False, "offline"), (True, "")]
        with mock.patch.object(oddspapi, "tg_send", side_effect=answers) as send, \
                FakeNet(lambda *a: self.fail("цены уже получены")):
            for _ in range(2):
                self.assertEqual(run_cli("recheck", "--telegram")[0], 0)
        self.assertEqual(send.call_count, 3)
        self.assertIn("already sent", send.call_args_list[0].args[0])
        self.assertIn("retry me", send.call_args_list[1].args[0])
        self.assertEqual(send.call_args_list[1], send.call_args_list[2])
        self.assertTrue(all("pending_tg" not in w for w in _op_watch_load().values()))

    def test_expired_price_notification_is_not_replayed(self) -> None:
        from unittest import mock
        self.watch(start_in_h=0.1, rechecked="yes", pending_tg={"text": "old", "until": time.time() - 10})
        with mock.patch.object(oddspapi, "tg_send") as send, FakeNet(lambda *a: self.fail("повторный запрос")):
            self.assertEqual(run_cli("recheck", "--telegram")[0], 0)
        send.assert_not_called()
        self.assertNotIn("pending_tg", _op_watch_load()["F1"])

    def test_nothing_due(self):
        code, out, _ = run_cli("recheck")
        self.assertIn("Немає кандидатів", out)
        self.watch(start_in_h=10)
        with FakeNet(lambda *a: self.fail("запитів бути не повинно")) as net:
            code, out, _ = run_cli("recheck", "--hours", "3")
        self.assertIn("Запитів не витрачено", out)
        self.assertIn("Наступний о", out)
        self.assertEqual(net.calls, [])

    def test_too_close_to_start_is_skipped(self):
        self.watch(start_in_h=0.05)                           # менше 10 хв: ставити вже пізно
        with FakeNet(lambda *a: self.fail("не повинно бути запитів")):
            code, out, _ = run_cli("recheck")
        self.assertIn("Немає кандидатів", out)

    def test_recheck_finds_bet_marks_checked_and_notifies(self):
        self.watch(lines={"16.5": 2.0})                       # попередній кеф тієї самої лінії: має бути видно рух
        open(self.path(".telegram_token"), "w").write("1:T")
        open(self.path(".telegram_chat"), "w").write("5")
        calls = []

        def h(url, *a):
            if "telegram" in url:
                calls.append(url)
                return {"ok": True}
            return self.handler(under=3.2)(url)
        from unittest import mock
        with mock.patch("itfbot.pick.reliability", return_value=(80, "🟢", [])), FakeNet(h):
            code, out, err = run_cli("recheck", "--min-share", "0.5", "--min-score", "0", "--bankroll", "5000", "--telegram")
        self.assertEqual(code, 0, err)
        self.assertIn("✔ СТАВКА", out)
        self.assertIn("менше 16.5 @3.20", out)
        self.assertIn("очікуваний результат (з поправкою)", out)
        self.assertEqual(len(calls), 1)
        w = _op_watch_load()["F1"]
        self.assertTrue(w["best"])
        self.assertTrue(w["rechecked"])
        self.assertEqual(w["lines"], {"16.5": 3.2})
        self.assertIn("рух: <16.5 2.00→3.20", out)
        # другий запуск: цей матч уже перевірено, запитів немає
        with FakeNet(lambda *a: self.fail("повторний запит")):
            code, out2, _ = run_cli("recheck")
        self.assertIn("Немає кандидатів", out2)

    def test_line_18_5_is_not_a_bet_even_at_high_odds(self):
        """Решение владельца 09.12.2026: «меньше 18.5» (NO_ADVICE_LINES) поправки не имеет и ставкой не становится —
        раньше этот фейк (<18.5 @3.20) давал СТАВКУ. В чат ничего не уходит, кэф и движение видны в консоли."""
        from unittest import mock
        self.watch(lines={"18.5": 2.0})
        sent = []
        with mock.patch("itfbot.integrations.oddspapi.tg_send", lambda t: sent.append(t) or (True, "")), \
                mock.patch("itfbot.pick.reliability", return_value=(80, "🟢", [])), \
                FakeNet(lambda url, *a: self.handler(under=3.2, line="18.5")(url)):
            code, out, err = run_cli("recheck", "--min-share", "0.5", "--min-score", "0", "--bankroll", "5000",
                                     "--telegram")
        self.assertEqual(code, 0, err)
        self.assertIn("рух: <18.5 2.00→3.20", out)
        self.assertNotIn("✔ СТАВКА", out)
        self.assertIn("Нових ставок за правилом немає", out)
        self.assertFalse(_op_watch_load()["F1"]["best"])
        self.assertEqual(sent, [])

    def test_telegram_texts_are_russian_and_rule_unproven_noted(self):
        """Тексты Telegram recheck — на русском (нет і/ї/є), без процента по сырой модели, с оговоркой о прибыльности."""
        from unittest import mock
        for best, under in ((False, 3.2), (True, 1.2)):                      # ставка; отмена утренней ставки
            self.setUp()
            self.watch(best=best)
            sent = []
            with mock.patch("itfbot.integrations.oddspapi.tg_send", lambda t: sent.append(t) or (True, "")), \
                    mock.patch("itfbot.pick.reliability", return_value=(80, "🟢", [])), FakeNet(
                        lambda url, *a: self.handler(under=under)(url)):
                code, out, err = run_cli("recheck", "--min-share", "0.5", "--min-score", "0", "--bankroll", "5000", "--telegram")
            self.assertEqual(code, 0, err)
            txt, = sent
            self.assertIsNone(re.search("[іїєІЇЄ]", txt), txt)
            self.assertIn("Прибыльность правила не подтверждена", txt)
            self.assertNotIn("очікуван", txt)
            if best:
                self.assertIn("ОТМЕНЁН", txt)
            else:
                self.assertIn("меньше 16.5 @3.20", txt)
                self.assertIn("откалиброванной", txt)
                self.assertNotIn("песимист", txt)

    def test_recheck_bet_text_calibrated_percent_only_for_half_lines(self):
        """С 09.12.2026 core_match сам считает e по P с поправкой (решение владельца): текст берёт b["e"],
        а не сырую P."""
        from itfbot import calibration as cal
        from itfbot.integrations.oddspapi import _recheck_bet_text
        pc = cal.under(0.6)
        b = {"kind": "U", "key": 16.5, "odds": 2.0, "p": 0.6, "pc": pc, "cal": True, "pp": 0.0,
             "e": pc * 2.0 * 0.88 - 1.0, "el": -0.1}
        t = _recheck_bet_text(b, "Superbet", 100)
        self.assertIn("откалиброванной", t)
        self.assertIn(f"{100 * b['e']:+.0f}%", t)
        self.assertNotIn(f"{100 * (0.6 * 2.0 * 0.88 - 1.0):+.0f}%", t)             # не по сырой P модели
        no_cal = dict(b, pc=None, cal=False, e=0.5)
        self.assertNotIn("откалиброванной", _recheck_bet_text(dict(no_cal, kind="H", key=4.5), "Superbet", None))
        self.assertNotIn("откалиброванной", _recheck_bet_text(dict(no_cal, key=17.0, pp=0.1), "Superbet", None))
        self.assertNotIn("+50%", _recheck_bet_text(dict(no_cal, key=18.5), "Superbet", None))

    def test_recheck_sends_only_reliable_green_and_blue(self):
        """Рішення власника 12.12.2026: у чат — 🟢 і 🔵 з рейтингом від 70 (pick.chat_ok); консоль — все."""
        from unittest import mock
        open(self.path(".telegram_token"), "w").write("1:T")
        open(self.path(".telegram_chat"), "w").write("5")
        for score, col, sent in ((30, "🔴", 0), (69, "🟡", 0), (67, "🔵", 0), (80, "🔵", 1), (80, "🟢", 1)):
            self.watch()
            calls = []

            def h(url, *a):
                if "telegram" in url:
                    calls.append(url)
                    return {"ok": True}
                return self.handler(under=3.2)(url)
            with mock.patch("itfbot.pick.reliability", return_value=(score, col, [])), FakeNet(h):
                code, out, err = run_cli("recheck", "--min-share", "0.5", "--min-score", "0", "--bankroll", "5000", "--telegram")
            self.assertEqual(code, 0, err)
            self.assertIn("✔ СТАВКА", out)                                  # консоль показує все
            self.assertEqual(len(calls), sent, (score, col))

    def test_red_cancellation_still_goes_to_chat(self):
        """Скасування ранкового сигналу — у чат за будь-якого кольору (09.12.2026): колір міг змінитися через свіжі кефи."""
        from unittest import mock
        open(self.path(".telegram_token"), "w").write("1:T")
        open(self.path(".telegram_chat"), "w").write("5")
        self.watch(best=True)
        sent = []

        def h(url, *a):
            if "telegram" in url:
                sent.append(a)
                return {"ok": True}
            return self.handler(under=1.2)(url)                            # кеф упав: ставка більше не проходить
        with mock.patch("itfbot.pick.reliability", return_value=(20, "🔴", [])), FakeNet(h):
            code, out, err = run_cli("recheck", "--min-share", "0.5", "--min-score", "0", "--bankroll", "5000", "--telegram")
        self.assertEqual(code, 0, err)
        self.assertIn("СИГНАЛ СКАСОВАНО", out)
        self.assertEqual(len(sent), 1)

    def test_recheck_uses_junior_matches_and_adult_guards(self):
        """Рішення власника 08.12.2026: recheck рахує так само, як ранковий відбір — з юніорськими матчами (junior.load
        один раз), захисти за дорослими: у слабкої 0 дорослих матчів — СТАВКА стає «перевір суперницю»."""
        from unittest import mock
        from itfbot import junior
        w = self.watch()
        oddspapi._op_watch_save([dict(w, fid="F2")])                       # два матчі: юніорські читаються раз
        info = {"n": 0}

        def fake_apply(ctx, n1, n2, surf, day, juniors):
            info["n"] += 1
            return ctx, {n2: 4}
        with mock.patch.object(junior, "load", return_value={}) as load,                 mock.patch.object(junior, "apply", fake_apply),                 mock.patch.object(junior, "adult_dog_n", return_value=0), FakeNet(self.handler(under=3.2)):
            code, out, err = run_cli("recheck", "--min-share", "0.5", "--min-score", "0", "--bankroll", "5000")
        self.assertEqual(code, 0, err)
        self.assertEqual(load.call_count, 1)
        self.assertEqual(info["n"], 2)
        self.assertNotIn("✔ СТАВКА", out)
        self.assertIn("КАНДИДАТ, ПЕРЕВІР СУПЕРНИЦЮ", out)
        self.assertFalse(_op_watch_load()["F1"]["best"])
        self.assertFalse(_op_watch_load()["F2"]["best"])

    def test_recheck_without_bet_reports_line_movement(self):
        self.watch(lines={"16.5": 1.9})
        with FakeNet(self.handler(under=1.2)):
            code, out, err = run_cli("recheck", "--min-share", "0.5", "--min-score", "0")
        self.assertEqual(code, 0, err)
        self.assertIn("рух: <16.5 1.90→1.20", out)
        self.assertIn("Нових ставок за правилом немає", out)

    def test_api_failure_retried_once_then_marked_checked(self):
        """T-014 (рішення власника 09.12.2026): збій запиту кефів не позначає матч перевіреним — наступний recheck повторює;
        після OP_RECHECK_TRIES (2) невдалих спроб матч позначається, щоб не витрачати квоту. Падіння немає."""
        self.watch()

        def h(url, *a):
            if "/markets" in url:
                return self.handler()(url)
            raise http_error(url, 500, "down")
        with FakeNet(h):
            code, out, err = run_cli("recheck")
        self.assertEqual(code, 0, err)
        w = _op_watch_load()["F1"]
        self.assertEqual((w["rechecked"], w["fails"]), ("", 1))
        self.assertIn("спроба 1 з 2", out)
        with FakeNet(h):
            code, out, err = run_cli("recheck")
        self.assertEqual(code, 0, err)
        w = _op_watch_load()["F1"]
        self.assertEqual(w["fails"], 2)
        self.assertTrue(w["rechecked"])
        with FakeNet(h) as net:
            code, out, err = run_cli("recheck")
        self.assertEqual(code, 0, err)
        self.assertIn("Запитів не витрачено", out)
        self.assertEqual(net.calls, [])

    def test_failed_request_then_success_marks_checked(self):
        self.watch()

        def bad(url, *a):
            if "/markets" in url:
                return self.handler()(url)
            raise http_error(url, 500, "down")
        with FakeNet(bad):
            run_cli("recheck", "--min-share", "0.5", "--min-score", "0")
        with FakeNet(self.handler(under=1.2)):
            code, out, err = run_cli("recheck", "--min-share", "0.5", "--min-score", "0")
        self.assertEqual(code, 0, err)
        self.assertTrue(_op_watch_load()["F1"]["rechecked"])
        self.assertIn("Нових ставок за правилом немає", out)

    def test_old_entries_pruned_on_save(self):
        today = datetime.date.today().toordinal()
        _op_watch_save([{"fid": "old", "day": today - 5, "rechecked": "", "best": False}, {"fid": "new", "day": today, "rechecked": "", "best": False}], {})
        d = _op_watch_load()
        self.assertEqual(set(d), {"new"})

    def test_resave_keeps_recheck_state(self):
        today = datetime.date.today().toordinal()
        _op_watch_save([{"fid": "a", "day": today, "rechecked": "2026-11-13 09:00", "best": True}], {})
        _op_watch_save([{"fid": "a", "day": today, "rechecked": "", "best": False}])
        w = _op_watch_load()["a"]
        self.assertEqual((w["rechecked"], w["best"]), ("2026-11-13 09:00", True))


class Download(TmpCase):
    def test_saves_available_files_skips_404_and_counts(self):
        def h(url, *a):
            if url.endswith("wta_matches_qual_itf_2021.csv"):
                return "tourney_date,winner_name,loser_name,score\n20210104,A,B,6-1 6-1\n"
            raise http_error(url, 404, "")
        with FakeNet(h) as net:
            code, out, err = run_cli("download", "--from-year", "2021", "--to-year", "2021")
        self.assertEqual(code, 0, err)
        self.assertIn("ok   wta_matches_qual_itf_2021.csv", out)
        self.assertIn("Завантажено файлів: 1", out)
        self.assertTrue(os.path.exists(self.path("data", "wta_matches_qual_itf_2021.csv")))
        urls = [c[0] if isinstance(c, (tuple, list)) else c for c in net.calls]
        self.assertEqual(len(urls), 2)                   # лише 2 жіночі файли на рік: чоловічі турніри боту не потрібні
        for u in urls:
            self.assertTrue(str(u).startswith("https://raw.githubusercontent.com/Aneeshers/tennis-sackmann-archive/main/wta/wta_"), u)

    def test_non_csv_answer_keeps_existing_file(self):
        """Дзеркало відповіло 200, але не CSV (HTML, вказівник LFS): наявний файл бази не замінюється."""
        good = "tourney_date,winner_name,loser_name,score\n20210104,A,B,6-1 6-1\n"
        os.makedirs(self.path("data"), exist_ok=True)
        with open(self.path("data", "wta_matches_qual_itf_2021.csv"), "w", encoding="utf-8") as f:
            f.write(good)
        with FakeNet(lambda url, *a: "version https://git-lfs.github.com/spec/v1\noid sha256:abc\n"):
            code, out, err = run_cli("download", "--from-year", "2021", "--to-year", "2021")
        self.assertEqual(code, 0, err)
        self.assertIn("не схожа на CSV Sackmann", out)
        self.assertIn("Завантажено файлів: 0", out)
        with open(self.path("data", "wta_matches_qual_itf_2021.csv"), encoding="utf-8") as f:
            self.assertEqual(f.read(), good)

    def test_to_year_defaults_to_current_year(self):
        import datetime
        with FakeNet(lambda url, *a: (_ for _ in ()).throw(http_error(url, 404, ""))) as net:
            run_cli("download", "--from-year", str(datetime.date.today().year))
        self.assertEqual(len(net.calls), 2)

    def test_no_connection_reports_and_continues(self):
        import urllib.error

        def h(url, *a):
            raise urllib.error.URLError("down")
        with FakeNet(h):
            code, out, err = run_cli("download", "--from-year", "2021", "--to-year", "2021")
        self.assertEqual(code, 0)
        self.assertIn("Завантажено файлів: 0", out)
        self.assertIn("Нічого не завантажилось", out)

    def test_server_error_other_than_404_is_reported(self):
        def h(url, *a):
            raise http_error(url, 500, "")
        with FakeNet(h):
            code, out, _ = run_cli("download", "--from-year", "2021", "--to-year", "2021")
        self.assertIn("err ", out)


if __name__ == "__main__":
    unittest.main()

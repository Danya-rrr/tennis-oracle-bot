"""integrations/: Apify, OddsPapi, Telegram на заглушці мережі: повтори, помилки, приховування токенів, розбір відповідей."""
import datetime, json, os, urllib.error, unittest

from helpers import TmpCase, run_cli
from netfake import FakeNet, http_error
from itfbot.integrations import apify, oddspapi, telegram
from itfbot.integrations.apify import _apify_call, _apify_token, _cp_level, _cp_name, _cp_orient, _sol_to_fs
from itfbot.integrations.oddspapi import (
    OddsApiError, _op_book, _op_day, _op_find, _op_fx, _op_get, _op_list, _op_market_map, _op_norm, _op_price, _op_ts,
    _op_usage, oddspapi_prepare, oddspapi_quotes,
)
from itfbot.integrations.telegram import tg_send


class Args:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class TelegramTests(TmpCase):
    def setUp(self):
        super().setUp()
        for k in ("TELEGRAM_TOKEN", "TELEGRAM_CHAT"):
            os.environ.pop(k, None)

    def conf(self, tok="111:SECRET", chat="42"):
        open(telegram.TG_TOKEN_FILE, "w").write(tok + "\n")
        open(telegram.TG_CHAT_FILE, "w").write(chat + "\n")

    def test_not_configured_makes_no_request(self):
        with FakeNet(lambda *a: {"ok": True}) as net:
            ok, msg = tg_send("hi")
        self.assertFalse(ok)
        self.assertIn("не настроен", msg)
        self.assertEqual(net.calls, [])

    def test_send_ok_posts_chat_and_text(self):
        self.conf()
        with FakeNet(lambda *a: {"ok": True}) as net:
            ok, msg = tg_send("привіт")
        self.assertTrue(ok, msg)
        url, data, _ = net.calls[0]
        self.assertIn("bot111:SECRET/sendMessage", url)
        self.assertIn(b"chat_id=42", data)
        self.assertIn("сообщений: 1", msg)

    def test_long_text_split_without_losing_anything(self):
        self.conf()
        text = "\n".join(f"line {i} " + "x" * 90 for i in range(200)) + "\n" + "y" * 9000
        with FakeNet(lambda *a: {"ok": True}) as net:
            ok, _ = tg_send(text)
        self.assertTrue(ok)
        import urllib.parse
        sent = [urllib.parse.parse_qs(d.decode())["text"][0] for _, d, _ in net.calls]
        self.assertGreater(len(sent), 1)
        self.assertTrue(all(len(p) <= 3800 for p in sent))
        self.assertEqual("".join(sent).replace("\n", ""), text.replace("\n", ""))

    def test_http_error_returns_false_and_does_not_leak_token(self):
        self.conf()

        def h(url, *a):
            raise http_error(url, 401, '{"ok":false,"description":"Unauthorized"}')
        with FakeNet(h):
            ok, msg = tg_send("x")
        self.assertFalse(ok)
        self.assertIn("401", msg)
        self.assertNotIn("SECRET", msg)

    def test_network_down_returns_false_never_raises(self):
        self.conf()

        def h(url, *a):
            raise urllib.error.URLError("boom")
        with FakeNet(h):
            ok, msg = tg_send("x")
        self.assertFalse(ok)
        self.assertIn("Нет связи", msg)

    def test_env_overrides_files(self):
        self.conf("1:FILE", "1")
        os.environ["TELEGRAM_TOKEN"], os.environ["TELEGRAM_CHAT"] = "2:ENV", "2"
        try:
            self.assertEqual(telegram._tg_conf(), ("2:ENV", "2"))
        finally:
            del os.environ["TELEGRAM_TOKEN"], os.environ["TELEGRAM_CHAT"]

    def test_tg_test_command_flows(self):
        code, out, err = run_cli("tg-test")
        self.assertNotEqual(code, 0)
        self.assertIn("BotFather", err)
        self.conf()
        with FakeNet(lambda *a: {"ok": True}):
            code, out, _ = run_cli("tg-test")
        self.assertEqual(code, 0)
        self.assertIn("✔", out)
        with FakeNet(lambda url, *a: {"result": [{"message": {"chat": {"id": 777, "first_name": "Me"}}}]}):
            code, out, _ = run_cli("tg-test", "--find-chat")
        self.assertIn("777", out)
        with FakeNet(lambda *a: {"result": []}):
            code, out, err = run_cli("tg-test", "--find-chat")
        self.assertNotEqual(code, 0)
        def down(url, *a):
            raise urllib.error.URLError("down")
        with FakeNet(down):
            code, out, err = run_cli("tg-test")
        self.assertNotEqual(code, 0)
        self.assertIn("✘", out)


class SecretRedaction(TmpCase):
    """T-005: токени й ключі не потрапляють у Telegram і в повідомлення про помилки, навіть коли їх містить текст винятку."""
    TG, APIFY, OP = "111:TGSECRETTOKEN", "apify_api_FILESECRET01", "op-key-0123456789"

    def setUp(self):
        super().setUp()
        for k in ("TELEGRAM_TOKEN", "TELEGRAM_CHAT", "APIFY_TOKEN", "ODDSPAPI_KEY"):
            os.environ.pop(k, None)
        open(telegram.TG_TOKEN_FILE, "w").write(self.TG + "\n")
        open(telegram.TG_CHAT_FILE, "w").write("42\n")
        open(apify.TOKEN_FILE, "w").write(self.APIFY + "\n")
        with open(oddspapi.OP_KEY_FILE, "wb") as f:                 # як із PowerShell `>`: UTF-16 з BOM
            f.write((self.OP + "\r\n").encode("utf-16"))

    def sent(self, net):
        import urllib.parse
        return "\n".join(urllib.parse.parse_qs(d.decode())["text"][0] for _, d, _ in net.calls)

    def test_redact_masks_known_values_and_url_forms(self):
        from itfbot.util import redact
        s = redact(f"a {self.APIFY} b {self.OP} c https://api.telegram.org/bot{self.TG}/x "
                   "GET /v4/odds?apiKey=zz9&fixtureId=1 Authorization: Bearer abc.def x NEWVALUE", "NEWVALUE")
        for secret in (self.APIFY, self.OP, "TGSECRET", "zz9", "abc.def", "NEWVALUE"):
            self.assertNotIn(secret, s)
        self.assertIn("fixtureId=1", s)

    def test_redact_keeps_ordinary_text(self):
        from itfbot.util import redact
        text = "Менше 16.5 — кеф 1.95, P 61 %; monkey=3, key point, бот W25 Bucha"
        self.assertEqual(redact(text), text)

    def test_tg_send_masks_secrets_in_message(self):
        with FakeNet(lambda *a: {"ok": True}) as net:
            ok, _ = tg_send(f"Ошибка: GET https://x/v4/odds?apiKey={self.OP} токен {self.APIFY}")
        self.assertTrue(ok)
        out = self.sent(net)
        self.assertNotIn(self.OP, out)
        self.assertNotIn(self.APIFY, out)
        self.assertIn("Ошибка", out)

    def test_auto_crash_message_is_masked(self):
        from unittest import mock
        from itfbot import auto
        a = Args(telegram=True)
        with FakeNet(lambda *a: {"ok": True}) as net, \
                mock.patch.object(auto, "_auto_run", side_effect=RuntimeError(f"bad url ?apiKey={self.OP}&x=1 {self.APIFY}")):
            with self.assertRaises(RuntimeError):
                auto.auto_cmd(a)
        out = self.sent(net)
        self.assertIn("RuntimeError", out)
        self.assertNotIn(self.OP, out)
        self.assertNotIn(self.APIFY, out)

    def test_secret_cut_by_truncation_is_still_masked(self):
        """Обрізання до маскування лишило б у тексті початок ключа: спершу redact, потім обрізка."""
        from unittest import mock
        from itfbot import auto
        long_err = "x" * 393 + self.OP                                   # ключ перетинає межу 400 символів
        with FakeNet(lambda *a: {"ok": True}) as net, \
                mock.patch.object(auto, "_auto_run", side_effect=RuntimeError(long_err)):
            with self.assertRaises(RuntimeError):
                auto.auto_cmd(Args(telegram=True))
        self.assertNotIn("op-key", self.sent(net))                        # без фрагмента ключа

        def h(url, *a):
            raise http_error(url, 400, "y" * 292 + self.APIFY)           # обрізка на 300 — посеред ключа
        with FakeNet(h), self.assertRaises(SystemExit) as cm:
            apify._apify_run({}, self.APIFY, 1.0)
        self.assertNotIn("apify_ap", str(cm.exception))

    def test_apify_run_http_error_body_is_masked(self):
        def h(url, *a):
            raise http_error(url, 400, f'{{"error": "invalid token {self.APIFY}"}}')
        with FakeNet(h):
            with self.assertRaises(SystemExit) as cm:
                apify._apify_run({}, self.APIFY, 1.0)
        self.assertIn("400", str(cm.exception))
        self.assertNotIn(self.APIFY, str(cm.exception))


class ApifyFailureModes(TmpCase):
    """T-013: обрив відповіді не валить auto (SystemExit -> запасний шлях); платний запуск актора не повторюється наосліп."""

    def test_run_sync_response_timeout_becomes_system_exit(self):
        import http.client
        for exc in (TimeoutError("timed out"), ConnectionResetError("reset"), http.client.IncompleteRead(b"x")):
            def h(url, *a, exc=exc):
                raise exc
            with FakeNet(h), self.assertRaises(SystemExit) as cm:
                apify._apify_run({}, "TOK", 1.0)
            self.assertIn("Apify не дав відповіді", str(cm.exception))
        with FakeNet(lambda *a: b"not json"), self.assertRaises(SystemExit):
            apify._apify_run({}, "TOK", 1.0)

    def test_run_start_not_retried_after_ambiguous_failure(self):
        for err in (lambda url: http_error(url, 502, "bad gateway"), lambda url: TimeoutError("timed out")):
            def h(url, *a, err=err):
                raise err(url)
            with FakeNet(h) as net, self.assertRaises(SystemExit) as cm:
                apify._cp_run({}, "TOK", 1.0, quiet=True)
            self.assertEqual(len(net.calls), 1)
            self.assertIn("Запуск міг уже початись", str(cm.exception))

    def test_run_start_retried_when_request_surely_not_executed(self):
        n = {"i": 0}

        def h(url, *a):
            n["i"] += 1
            if n["i"] == 1:
                raise http_error(url, 429, "slow down")
            if n["i"] == 2:
                raise urllib.error.URLError("connection refused")
            return {"data": {"id": "r1"}}
        with FakeNet(h) as net:
            r = apify._apify_call("POST", "acts/x/runs", "TOK", {}, idempotent=False)
        self.assertEqual((r["data"]["id"], len(net.calls)), ("r1", 3))

    def test_reads_still_retried_on_5xx_and_timeouts(self):
        n = {"i": 0}

        def h(url, *a):
            n["i"] += 1
            if n["i"] == 1:
                raise TimeoutError("timed out")
            return {"ok": 1}
        with FakeNet(h) as net:
            self.assertEqual(_apify_call("GET", "x", "TOK"), {"ok": 1})
        self.assertEqual(len(net.calls), 2)


class ApifyTests(TmpCase):
    def setUp(self):
        super().setUp()
        os.environ.pop("APIFY_TOKEN", None)

    def test_token_sources_and_missing(self):
        with self.assertRaises(SystemExit):
            _apify_token()
        open(apify.TOKEN_FILE, "w").write("  filetok \n")
        self.assertEqual(_apify_token(), "filetok")
        os.environ["APIFY_TOKEN"] = "envtok"
        try:
            self.assertEqual(_apify_token(), "envtok")
        finally:
            del os.environ["APIFY_TOKEN"]

    def test_call_success_sends_auth_and_body(self):
        with FakeNet(lambda *a: {"data": {"id": "r1"}}) as net:
            r = _apify_call("POST", "acts/x/runs", "TOK", {"a": 1}, {"maxTotalChargeUsd": "1.00"})
        self.assertEqual(r, {"data": {"id": "r1"}})
        url, data, headers = net.calls[0]
        self.assertIn("acts/x/runs?maxTotalChargeUsd=1.00", url)
        self.assertEqual(json.loads(data), {"a": 1})
        self.assertEqual(headers.get("Authorization"), "Bearer TOK")

    def test_retries_on_5xx_then_succeeds(self):
        n = {"i": 0}

        def h(url, *a):
            n["i"] += 1
            if n["i"] < 3:
                raise http_error(url, 503, "busy")
            return {"ok": 1}
        with FakeNet(h) as net:
            self.assertEqual(_apify_call("GET", "x", "TOK"), {"ok": 1})
        self.assertEqual(len(net.calls), 3)

    def test_gives_up_after_four_attempts_and_hides_token(self):
        def h(url, *a):
            raise http_error(url, 500, "internal TOK failure")
        with FakeNet(h) as net:
            with self.assertRaises(SystemExit) as cm:
                _apify_call("GET", "x", "TOK")
        self.assertEqual(len(net.calls), 4)
        self.assertIn("500", str(cm.exception))
        self.assertNotIn("TOK", str(cm.exception).replace("Apify", ""))

    def test_client_error_not_retried(self):
        def h(url, *a):
            raise http_error(url, 404, "nope")
        with FakeNet(h) as net:
            with self.assertRaises(SystemExit):
                _apify_call("GET", "x", "TOK")
        self.assertEqual(len(net.calls), 1)

    def test_connection_error_retried_then_exit_with_message(self):
        def h(url, *a):
            raise urllib.error.URLError("dns")
        with FakeNet(h) as net:
            with self.assertRaises(SystemExit) as cm:
                _apify_call("GET", "x", "TOK")
        self.assertEqual(len(net.calls), 4)
        self.assertIn("Немає зв'язку з Apify", str(cm.exception))


class ApifyParsing(unittest.TestCase):
    def test_cp_name_exact_ascii_and_rotated(self):
        known = {"Victoria Bosio", "Zoë Hives"}
        low = {"victoria bosio": "Victoria Bosio", "zoe hives": "Zoë Hives"}
        st = {}
        from collections import defaultdict
        st = defaultdict(int)
        self.assertEqual(_cp_name("Victoria Bosio", known, low, {}, st), "Victoria Bosio")
        self.assertEqual(_cp_name("Zoe Hives", known, low, {}, st), "Zoë Hives")
        self.assertEqual(_cp_name("Bosio Victoria", known, low, {}, st), "Victoria Bosio")
        self.assertEqual(_cp_name("  Somebody   New ", known, low, {}, st), "Somebody New")
        self.assertEqual(_cp_name("", known, low, {}, st), "")
        self.assertEqual(st["як є"], 2)
        self.assertEqual(st["нове ім'я"], 1)

    def test_cp_orient_follows_majority_rotation(self):
        self.assertEqual(_cp_orient("Kovacs Anna", {"переставлено:1": 5, "як є": 1}), "Anna Kovacs")
        self.assertEqual(_cp_orient("Kovacs Anna", {"як є": 5}), "Kovacs Anna")
        self.assertEqual(_cp_orient("Kovacs Anna", {"переставлено:1": 2, "як є": 4}), "Kovacs Anna")
        self.assertEqual(_cp_orient("Kovacs A.", {"переставлено:1": 5}), "Kovacs A.")

    def test_cp_level(self):
        self.assertEqual(_cp_level({"tour": "ITF Women", "tourney_name": "W35 Antalya"}), "35")
        self.assertEqual(_cp_level({"tour": "itf", "tourney_name": "Foo", "tourney_level": "25"}), "25")
        self.assertEqual(_cp_level({"tour": "itf", "tourney_name": "Foo", "tourney_level": "?"}), "S")
        self.assertEqual(_cp_level({"tour": "WTA", "tourney_level": "P"}), "P")

    def test_sol_to_fs_valid_and_rejections(self):
        ok = {"status": "finished", "format": "singles", "sets": [[6, 1], [6, 2]], "winner": 2, "player1": "A", "player2": "B",
              "gender": "WOMEN", "tournament": "W15 Foo (Turkey)", "startTime": "2026-11-12T10:00:00", "matchId": 7, "qualification": True}
        r = _sol_to_fs(ok)
        self.assertEqual((r["winner"], r["score"], r["tour"], r["tournament"], r["date"], r["isQualification"]),
                         ("away", "6-1 6-2", "ITF Women", "W15 Foo", "2026-11-12", True))
        self.assertEqual(_sol_to_fs(dict(ok, status="retired"))["statusDetail"], "retired")
        for bad in (dict(ok, status="scheduled"), dict(ok, format="DOUBLES"), dict(ok, sets=[]), dict(ok, sets=[["x", 1]]),
                    dict(ok, winner=3), dict(ok, winner=None)):
            self.assertIsNone(_sol_to_fs(bad), bad)


class OddsPapiBase(TmpCase):
    def setUp(self):
        super().setUp()
        os.environ.pop("ODDSPAPI_KEY", None)
        oddspapi.OP_MONTH_CAP = 240
        self.addCleanup(setattr, oddspapi, "OP_MONTH_CAP", 240)
        open(oddspapi.OP_KEY_FILE, "w").write("SECRETKEY\n")


class OddsPapiStateFiles(OddsPapiBase):
    """Стан OddsPapi (лічильник, кеш, список recheck): збій запису видно в stderr, а файл не лишається обрізаним."""

    def test_usage_save_failure_is_reported(self):
        import contextlib, io
        from unittest import mock
        err = io.StringIO()
        with mock.patch.object(oddspapi, "_usage_save", side_effect=PermissionError("locked")), contextlib.redirect_stderr(err):
            self.assertEqual(oddspapi._op_usage(add=1), 1)
        self.assertIn("Лічильник запитів OddsPapi не збережено", err.getvalue())

    def test_watch_save_failure_is_reported_and_old_file_kept(self):
        import contextlib, io
        from unittest import mock
        oddspapi._op_watch_save(d={"1": {"fid": "1", "day": datetime.date.today().toordinal()}})
        before = open(oddspapi.OP_WATCH_FILE, encoding="utf-8").read()
        err = io.StringIO()
        with mock.patch("json.dump", side_effect=OSError("disk full")), contextlib.redirect_stderr(err):
            oddspapi._op_watch_save(d={"2": {"fid": "2", "day": datetime.date.today().toordinal()}})
        self.assertIn("recheck не збережено", err.getvalue())
        self.assertEqual(open(oddspapi.OP_WATCH_FILE, encoding="utf-8").read(), before)
        self.assertFalse(os.path.exists(oddspapi.OP_WATCH_FILE + ".tmp"))


class OddsPapiClient(OddsPapiBase):
    def test_no_key(self):
        os.remove(oddspapi.OP_KEY_FILE)
        with self.assertRaises(OddsApiError):
            _op_get("x")

    def test_success_counts_usage(self):
        with FakeNet(lambda *a: {"a": 1}) as net:
            self.assertEqual(_op_get("fixtures", sportId=12), {"a": 1})
            self.assertEqual(_op_get("fixtures", sportId=12), {"a": 1})
        self.assertIn("apiKey=SECRETKEY", net.calls[0][0])
        self.assertEqual(_op_usage(), 2)
        self.assertEqual(_op_usage(day=True), 2)

    def test_not_json(self):
        with FakeNet(lambda *a: "<html>"):
            with self.assertRaises(OddsApiError):
                _op_get("x")

    def test_auth_errors_do_not_leak_key(self):
        def h(url, *a):
            raise http_error(url, 401, "bad SECRETKEY")
        with FakeNet(h):
            with self.assertRaises(OddsApiError) as cm:
                _op_get("x")
        self.assertNotIn("SECRETKEY", str(cm.exception))

    def test_other_http_error_redacts_key_in_body(self):
        def h(url, *a):
            raise http_error(url, 500, "oops SECRETKEY oops")
        with FakeNet(h):
            with self.assertRaises(OddsApiError) as cm:
                _op_get("x")
        self.assertIn("HTTP 500", str(cm.exception))
        self.assertNotIn("SECRETKEY", str(cm.exception))

    def test_429_retried_then_ok(self):
        n = {"i": 0}

        def h(url, *a):
            n["i"] += 1
            if n["i"] == 1:
                raise http_error(url, 429, "slow down")
            return {"ok": True}
        with FakeNet(h) as net:
            self.assertEqual(_op_get("x"), {"ok": True})
        self.assertEqual(len(net.calls), 2)

    def test_network_error_message_hides_key(self):
        def h(url, *a):
            raise urllib.error.URLError("host SECRETKEY unreachable")
        with FakeNet(h):
            with self.assertRaises(OddsApiError) as cm:
                _op_get("x")
        self.assertNotIn("SECRETKEY", str(cm.exception))

    def test_monthly_cap_blocks_requests(self):
        oddspapi.OP_MONTH_CAP = 2
        _op_usage(2)
        with FakeNet(lambda *a: {}) as net:
            with self.assertRaises(OddsApiError) as cm:
                _op_get("x")
        self.assertIn("стеля", str(cm.exception))
        self.assertEqual(net.calls, [])

    def test_usage_prunes_old_month_day_counters(self):
        mon = datetime.date.today().strftime("%Y-%m")
        json.dump({"2020-01": 5, "d:2020-01-03": 2, mon: 7, f"d:{mon}-01": 1}, open(oddspapi.OP_USAGE_FILE, "w"))
        _op_usage(1)
        d = json.load(open(oddspapi.OP_USAGE_FILE))
        self.assertNotIn("d:2020-01-03", d)
        self.assertEqual(d[mon], 8)

    def test_budget_never_negative_and_bounded_by_cap(self):
        oddspapi.OP_MONTH_CAP = 10
        _op_usage(10)
        self.assertEqual(oddspapi.__dict__["_op_budget_today"](), 0)
        oddspapi.OP_MONTH_CAP = 240
        self.assertTrue(0 <= oddspapi._op_budget_today() <= 240)

    def test_corrupt_usage_file_tolerated(self):
        open(oddspapi.OP_USAGE_FILE, "w").write("{broken")
        self.assertEqual(_op_usage(), 0)


class OddsPapiParsing(unittest.TestCase):
    def test_list_and_fx_and_norm(self):
        self.assertEqual(_op_list([{"a": 1}, 5, {"b": 2}]), [{"a": 1}, {"b": 2}])
        self.assertEqual(_op_list({"markets": [{"x": 1}]}, "markets"), [{"x": 1}])
        self.assertEqual(_op_list({"data": [{"x": 1}]}), [{"x": 1}])
        self.assertEqual(_op_list("junk"), [])
        self.assertEqual(_op_fx({"startTime": 5}, "startTime"), 5)
        self.assertEqual(_op_fx({"tournament": {"categoryName": "ITF Women"}}, "categoryName"), "ITF Women")
        self.assertIsNone(_op_fx({}, "x"))
        self.assertEqual(_op_norm(" Total—Games! "), "total games")

    def test_ts_and_day(self):
        self.assertAlmostEqual(_op_ts({"startTime": "2026-11-14T09:00:00Z"}), datetime.datetime(2026, 11, 14, 9, tzinfo=datetime.timezone.utc).timestamp())
        self.assertAlmostEqual(_op_ts({"startTime": 1_700_000_000_000}), 1_700_000_000.0)
        self.assertAlmostEqual(_op_ts({"startTime": 1_700_000_000}), 1_700_000_000.0)
        self.assertIsNone(_op_ts({"startTime": "garbage"}))
        self.assertIsNone(_op_ts({}))
        self.assertIsNone(_op_day({"startTime": "garbage"}))
        self.assertIsInstance(_op_day({"startTime": "2026-11-14T09:00:00Z"}), int)

    CAT = [
        {"marketId": 121, "marketName": "Winner", "period": "result", "outcomes": [{"outcomeId": 1, "outcomeName": "1"}, {"outcomeId": 2, "outcomeName": "2"}]},
        {"marketId": 500, "marketName": "Total Games", "period": "result", "handicap": "16.5",
         "outcomes": [{"outcomeId": 10, "outcomeName": "Over"}, {"outcomeId": 11, "outcomeName": "Under"}]},
        {"marketId": 501, "marketName": "Total Games", "period": "result", "handicap": "17.5",
         "outcomes": [{"outcomeId": 20}, {"outcomeId": 21}]},
        {"marketId": 502, "marketName": "Total Games Player 1", "period": "result", "handicap": "9.5", "outcomes": [{"outcomeName": "Under", "outcomeId": 1}]},
        {"marketId": 503, "marketName": "Total Games Set 1", "period": "p1", "handicap": "9.5", "outcomes": [{"outcomeName": "Under", "outcomeId": 1}]},
        {"marketId": 504, "marketName": "Total Games", "period": "result", "handicap": "x", "outcomes": [{"outcomeName": "Under", "outcomeId": 1}]},
        {"marketName": "no id"},
    ]

    def test_market_map(self):
        mk = _op_market_map(self.CAT)
        self.assertEqual(mk["121"], {"fam": "ml", "o1": 1, "o2": 2})
        self.assertEqual(mk["500"], {"fam": "tot", "line": 16.5, "under": 11, "other": 10, "guessed": False})    # «більше» тепер теж запам'ятовується (раніше лишалось None, тому другий бік тоталу не логувався)
        self.assertEqual((mk["501"]["under"], mk["501"]["other"], mk["501"]["guessed"]), (21, 20, True))
        for excluded in ("502", "503", "504"):
            self.assertNotIn(excluded, mk)               # тотал гравчині, 1-го сету, зіпсована лінія

    def test_ml_without_unambiguous_sides_skipped(self):
        cat = [{"marketId": 9, "marketName": "Winner", "period": "result", "outcomes": [{"outcomeId": 1, "outcomeName": "x"}, {"outcomeId": 2, "outcomeName": "y"}]}]
        self.assertEqual(_op_market_map(cat), {})

    @staticmethod
    def price(p, active=True):
        return {"players": {"0": {"price": p, "active": active}}}

    def test_price_extraction(self):
        m = {"outcomes": {"11": self.price(1.9), "12": {"players": {"0": [{"price": "2.1"}]}}, "13": self.price(1.9, False), "14": self.price(1.0)}}
        self.assertEqual(_op_price(m, 11), 1.9)
        self.assertEqual(_op_price(m, 12), 2.1)
        for oid in (13, 14, 99):
            self.assertIsNone(_op_price(m, oid), oid)

    def test_book_under_lines_and_moneyline(self):
        mk = _op_market_map(self.CAT)
        books = {"superbet.pl": {"markets": {
            "500": {"outcomes": {"10": self.price(1.7), "11": self.price(2.1)}},
            "121": {"outcomes": {"1": self.price(1.2), "2": self.price(4.5)}}}}}
        under, ml = _op_book(mk, books, "superbet.pl")
        self.assertEqual(under, {16.5: 2.1})
        self.assertEqual(ml, (1.2, 4.5))
        self.assertIsNone(_op_book(mk, books, "unknown.pl"))
        self.assertIsNone(_op_book(mk, {"x": "junk"}, "x"))

    def test_book_flips_guessed_sides_when_prices_run_wrong_way(self):
        # виходи без назв: кеф на «менше» має рости з падінням лінії; якщо ні, це кефи «більше», беремо інші
        cat = [{"marketId": 1, "marketName": "Total Games", "period": "result", "handicap": "15.5", "outcomes": [{"outcomeId": 1}, {"outcomeId": 2}]},
               {"marketId": 2, "marketName": "Total Games", "period": "result", "handicap": "16.5", "outcomes": [{"outcomeId": 1}, {"outcomeId": 2}]}]
        mk = _op_market_map(cat)               # under = id 2, other = id 1
        # id2 (позначений «менше»): 15.5 -> 1.5, 16.5 -> 1.9: росте з лінією (неправильно); id1: 2.4 і 1.9
        books = {"b": {"markets": {"1": {"outcomes": {"1": self.price(2.4), "2": self.price(1.5)}},
                                    "2": {"outcomes": {"1": self.price(1.9), "2": self.price(1.9)}}}}}
        under, _ = _op_book(mk, books, "b")
        self.assertEqual(under, {15.5: 2.4, 16.5: 1.9})

    def test_book_drops_named_under_if_prices_run_wrong_way(self):
        cat = [{"marketId": 1, "marketName": "Total Games", "period": "result", "handicap": "15.5", "outcomes": [{"outcomeId": 1, "outcomeName": "Under"}]},
               {"marketId": 2, "marketName": "Total Games", "period": "result", "handicap": "16.5", "outcomes": [{"outcomeId": 1, "outcomeName": "Under"}]}]
        mk = _op_market_map(cat)
        books = {"b": {"markets": {"1": {"outcomes": {"1": self.price(1.5)}}, "2": {"outcomes": {"1": self.price(1.9)}}}}}
        self.assertIsNone(_op_book(mk, books, "b"))

    def test_find_fixture_by_names_with_swap_and_ties(self):
        from itfbot.util import _tokset
        fx = [{"id": 1, "t1": _tokset("Anna Blinkova"), "t2": _tokset("Hind Heddar"), "day": 100},
              {"id": 2, "t1": _tokset("Maria Smith"), "t2": _tokset("Eva Jones"), "day": 100}]
        op = {"fx": fx}
        f, swap = _op_find(op, _tokset("Blinkova"), _tokset("Heddar"), 100)
        self.assertEqual((f["id"], swap), (1, False))
        f, swap = _op_find(op, _tokset("Heddar"), _tokset("Blinkova"), 101)
        self.assertEqual((f["id"], swap), (1, True))
        self.assertIsNone(_op_find(op, _tokset("Blinkova"), _tokset("Heddar"), 105))     # дата задалеко
        self.assertIsNone(_op_find(op, _tokset("Nobody"), _tokset("Heddar"), 100))
        op2 = {"fx": fx + [dict(fx[0], id=3)]}
        self.assertIsNone(_op_find(op2, _tokset("Blinkova"), _tokset("Heddar"), 100))     # неоднозначно: не вгадуємо


class OddsPapiSameNamePairs(unittest.TestCase):
    def test_start_time_separates_same_surname_pairs(self):
        from itfbot.util import _tokset
        fx = [{"id": "A", "t1": _tokset("Garcia Maria"), "t2": _tokset("Lopez Carla"), "day": 100, "ts": 1_000_000.0},
              {"id": "B", "t1": _tokset("Garcia Lucia"), "t2": _tokset("Lopez Elena"), "day": 100, "ts": 1_000_000.0 + 9 * 3600}]
        op = {"fx": fx}
        t1, t2 = _tokset("Garcia"), _tokset("Lopez")
        self.assertIsNone(_op_find(op, t1, t2, 100))                              # без часу: два однаково добрих збіги, не вгадуємо
        self.assertEqual(_op_find(op, t1, t2, 100, 1_000_000.0 + 600)[0]["id"], "A")
        self.assertEqual(_op_find(op, t1, t2, 100, 1_000_000.0 + 9 * 3600)[0]["id"], "B")
        self.assertIsNone(_op_find(op, t1, t2, 100, 1_000_000.0 + 40 * 3600))      # жодного матчу в цей час


F1_TS = datetime.datetime(2026, 11, 14, 9, 0, tzinfo=datetime.timezone.utc).timestamp()      # старт фікстури F1 у OddsPapiFlow


def _m(p1, p2, tournament="ITF Women Brisbane"):
    """Опис матчу для строгого зіставлення (B2): імена, турнір. Старт передається окремо (ts)."""
    return {"names": [(p1, p2)], "tournament": tournament}


class OddsPapiFlow(OddsPapiBase):
    def handler(self, url, *a):
        if "/markets" in url:
            return OddsPapiParsing.CAT
        if "/fixtures" in url:
            return [{"fixtureId": "F1", "participant1Name": "Hind Heddar", "participant2Name": "Anna Blinkova", "categoryName": "ITF Women",
                     "tournamentName": "Brisbane", "startTime": "2026-11-14T09:00:00Z"},
                    {"fixtureId": "F2", "participant1Name": "A/B", "participant2Name": "C/D", "categoryName": "ITF Women", "startTime": "2026-11-14T09:00:00Z"},
                    {"fixtureId": "F3", "participant1Name": "Men One", "participant2Name": "Men Two", "categoryName": "ITF Men", "startTime": "2026-11-14T09:00:00Z"}]
        if "/odds" in url:
            return {"bookmakerOdds": {"superbet.pl": {"markets": {
                "500": {"outcomes": {"10": OddsPapiParsing.price(1.7), "11": OddsPapiParsing.price(2.1)}},
                "121": {"outcomes": {"1": OddsPapiParsing.price(1.2), "2": OddsPapiParsing.price(4.5)}}}}}}
        raise AssertionError(url)

    def test_prepare_and_quotes_orient_odds_to_requested_order(self):
        from itfbot.util import _tokset
        day = datetime.date(2026, 11, 14).toordinal()
        with FakeNet(self.handler) as net:
            op = oddspapi_prepare(day, day, Args(oddspapi_books="superbet.pl", oddspapi_max=3, oddspapi_month_cap=None))
            self.assertEqual([f["id"] for f in op["fx"]], ["F1"])               # парні і чоловічі відсіяні
            g = oddspapi_quotes(op, _tokset("Anna Blinkova"), _tokset("Hind Heddar"), day, F1_TS, match=_m("Anna Blinkova", "Hind Heddar"))
        self.assertEqual(g["gate"], "EXACT")
        self.assertEqual(g["quoted"], [("U", 16.5, 2.1)])
        # у OddsPapi перший Heddar (1.2), другий Blinkova (4.5); ми питали Blinkova-Heddar: кефи міняються місцями
        self.assertEqual(g["odds12"], (4.5, 1.2))
        self.assertTrue(g["swap"])
        self.assertEqual(g["book"], "superbet.pl")
        self.assertTrue(os.path.exists(oddspapi.OP_LOG))
        self.assertEqual(op["asked"], 1)
        # каталог і список матчів кешуються: другий виклик не ходить за ними
        n_before = len(net.calls)
        with FakeNet(self.handler) as net2:
            oddspapi_prepare(day, day, Args(oddspapi_books="superbet.pl", oddspapi_max=3, oddspapi_month_cap=None))
        self.assertEqual(net2.calls, [])

    def test_broken_read_after_paid_request_is_an_oddspapi_error(self):
        """T-016: обрив під час читання відповіді (IncompleteRead) — звичайна OddsApiError, а не виняток, що валить auto."""
        import http.client

        def h(url, *a):
            raise http.client.IncompleteRead(b"{")
        with FakeNet(h), self.assertRaises(OddsApiError):
            _op_get("odds", fixtureId="F1")

    def test_odds_kept_when_odds_journal_cannot_be_written(self):
        """T-016: odds_oddspapi.csv відкритий в Excel: кефи вже оплачено й отримано — використовуємо, попередження в stderr."""
        import contextlib, io
        from unittest import mock
        from itfbot.util import _tokset
        day = datetime.date(2026, 11, 14).toordinal()
        err = io.StringIO()
        with FakeNet(self.handler), contextlib.redirect_stderr(err), \
                mock.patch.object(oddspapi, "_op_log", side_effect=PermissionError("used by another process")):
            op = oddspapi_prepare(day, day, Args(oddspapi_books="superbet.pl", oddspapi_max=3, oddspapi_month_cap=None))
            g = oddspapi_quotes(op, _tokset("Anna Blinkova"), _tokset("Hind Heddar"), day, F1_TS, match=_m("Anna Blinkova", "Hind Heddar"))
        self.assertEqual(g["quoted"], [("U", 16.5, 2.1)])
        self.assertIn("Кефи OddsPapi не записано", err.getvalue())

    def test_empty_fixtures_list_is_not_cached(self):
        """T-013: порожній список матчів (збій постачальника) не закріплюється в кеші на 3 години."""
        day = datetime.date(2026, 11, 14).toordinal()

        def empty(url, *a):
            return {"fixtures": []} if "/fixtures" in url else self.handler(url, *a)
        args = Args(oddspapi_books="superbet.pl", oddspapi_max=3, oddspapi_month_cap=None)
        with FakeNet(empty):
            oddspapi_prepare(day, day, args)
        self.assertFalse(os.path.exists(oddspapi.OP_FIX_FILE))
        with FakeNet(self.handler) as net:
            op = oddspapi_prepare(day, day, args)
        self.assertEqual(len([c for c in net.calls if "/fixtures" in c[0]]), 1)
        self.assertEqual([f["id"] for f in op["fx"]], ["F1"])

    def test_unknown_pair_counts_nofix(self):
        from itfbot.util import _tokset
        day = datetime.date(2026, 11, 14).toordinal()
        with FakeNet(self.handler):
            op = oddspapi_prepare(day, day, Args(oddspapi_books="superbet.pl", oddspapi_max=3, oddspapi_month_cap=None))
            self.assertIsNone(oddspapi_quotes(op, _tokset("Nobody Here"), _tokset("Other Person"), day, F1_TS, match=_m("Nobody Here", "Other Person")))
        self.assertEqual(op["nofix"], 1)
        self.assertEqual(op["rej"], 1)

    def test_budget_exhausted_skips_without_request(self):
        from itfbot.util import _tokset
        day = datetime.date(2026, 11, 14).toordinal()
        with FakeNet(self.handler) as net:
            op = oddspapi_prepare(day, day, Args(oddspapi_books="superbet.pl", oddspapi_max=1, oddspapi_month_cap=None))
            oddspapi_quotes(op, _tokset("Anna Blinkova"), _tokset("Hind Heddar"), day, F1_TS, match=_m("Anna Blinkova", "Hind Heddar"))
            n = len(net.calls)
            g = oddspapi_quotes(op, _tokset("Anna Blinkova"), _tokset("Hind Heddar"), day, F1_TS, match=_m("Anna Blinkova", "Hind Heddar"))
        self.assertTrue(g["skip"])
        self.assertEqual(len(net.calls), n)

    def test_api_failure_degrades_gracefully(self):
        def h(url, *a):
            raise http_error(url, 500, "down")
        day = datetime.date(2026, 11, 14).toordinal()
        with FakeNet(h):
            self.assertIsNone(oddspapi_prepare(day, day, Args(oddspapi_books="superbet.pl", oddspapi_max=3, oddspapi_month_cap=None)))

    def test_odds_test_command(self):
        with FakeNet(lambda url, *a: [{"slug": "superbet.pl"}, {"slug": "x"}]):
            code, out, err = run_cli("odds-test", "--oddspapi-books", "superbet.pl,efortuna.pl")
        self.assertEqual(code, 0, err)
        self.assertIn("superbet.pl: є", out)
        self.assertIn("efortuna.pl: НЕМАЄ", out)
        open(oddspapi.OP_KEY_FILE, "w", encoding="utf-8").write("ТВІЙ_КЛЮЧ")
        code, _, err = run_cli("odds-test")
        self.assertNotEqual(code, 0)


if __name__ == "__main__":
    unittest.main()

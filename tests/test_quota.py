"""Облік реальної квоти OddsPapi. Джерело істини /v4/account, max(локальний, реальний), резерв під блокуванням між процесами,
fail-closed при недоступній квоті, тайм-аут без повтору, аварійне завершення, зміна місяця, спільний облік усіх шляхів. Усе на заглушках."""
import argparse, datetime, json, os, socket, subprocess, sys, textwrap, time, unittest, urllib.error
from unittest import mock

from helpers import ROOT, ModelCase, TmpCase
from netfake import FakeNet, account_body, http_error

from itfbot.integrations import oddspapi as OP
from itfbot.util import file_lock


CATALOG = [{"marketId": 121, "marketName": "Winner", "period": "result", "outcomes": [{"outcomeId": 121, "outcomeName": "1"}, {"outcomeId": 122, "outcomeName": "2"}]}]


def paid_calls(net):
    return [c[0] for c in net.calls if "/v4/account" not in c[0]]


class QuotaBase(TmpCase):
    def setUp(self):
        super().setUp()
        self.env = mock.patch.dict(os.environ, {"ODDSPAPI_KEY": "SECRETKEY"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(setattr, OP, "OP_MONTH_CAP", 240)
        OP.OP_MONTH_CAP = 240
        self.api = {"used": 0, "limit": 250}
        self.acc_mode = "ok"
        self.paid = lambda url: {"ok": True}

    def handler(self, url, data, headers):
        if "/v4/account?" in url:
            if self.acc_mode == "http500":
                raise http_error(url, 500, "boom")
            if self.acc_mode == "neterr":
                raise urllib.error.URLError("down")
            if self.acc_mode == "notjson":
                return "<html>maintenance</html>"
            if self.acc_mode == "nofield":
                return {"subscriptions": [{"is_active": True, "request_limit": 250, "plan": "free"}]}
            if self.acc_mode == "noactive":
                return account_body(self.api["used"], self.api["limit"], active=False)
            return account_body(self.api["used"], self.api["limit"])
        return self.paid(url)

    def net(self):
        return FakeNet(self.handler, account=None)

    def state(self):
        with open(OP.OP_USAGE_FILE) as f:
            return json.load(f)


class SourceOfTruth(QuotaBase):
    def test_01_local_below_api_uses_api(self):
        OP._op_usage(5)
        self.api["used"] = 100
        with self.net():
            q = OP.quota_status()
            self.assertEqual((q["local_used"], q["api_used"], q["effective_used"]), (5, 100, 100))
            OP._op_get("odds", fixtureId="x")
            q = OP.quota_status(sync=False)
        self.assertEqual(q["effective_used"], 101)
        self.assertEqual(q["available"], 240 - 101)

    def test_02_local_above_api_uses_local_and_never_decreases(self):
        OP._op_usage(120)
        self.api["used"] = 50
        with self.net():
            q = OP.quota_status()
        self.assertEqual(q["effective_used"], 120)
        self.assertEqual(OP._op_usage(), 120)                          # API не зменшує локальний лічильник

    def test_safe_cap_is_min_of_project_cap_and_provider_limit(self):
        self.api.update(limit=100, used=0)
        with self.net():
            q = OP.quota_status()
        self.assertEqual((q["provider_limit"], q["project_cap"], q["safe_cap"]), (100, 240, 90))
        OP.OP_MONTH_CAP = 400                                          # --oddspapi-month-cap не піднімає межу вище ліміту провайдера
        self.api.update(limit=250)
        with self.net():
            self.assertEqual(OP.quota_status()["safe_cap"], 240)


class Unavailable(QuotaBase):
    def _blocked(self, mode, text):
        self.acc_mode = mode
        with self.net() as net:
            with self.assertRaises(OP.QuotaUnavailable) as cm:
                OP._op_get("odds", fixtureId="x")
        self.assertEqual(paid_calls(net), [])
        self.assertIn(text, str(cm.exception))
        self.assertNotIn("SECRETKEY", str(cm.exception))
        self.assertEqual(OP._op_usage(), 0)                             # нічого не зарезервовано й не скинуто

    def test_03_account_http_error(self):
        self._blocked("http500", "HTTP 500")

    def test_04_account_not_json(self):
        self._blocked("notjson", "не JSON")

    def test_05_account_missing_field(self):
        self._blocked("nofield", "request_count")
        self._blocked("noactive", "активних підписок")

    def test_17_no_reliable_quota_blocks_paid_request(self):
        OP._op_usage(7)
        self._blocked_keep_local("neterr")

    def _blocked_keep_local(self, mode):
        self.acc_mode = mode
        with self.net() as net:
            with self.assertRaises(OP.QuotaUnavailable) as cm:
                OP._op_get("fixtures", sportId=12)
        self.assertEqual(paid_calls(net), [])
        self.assertIn("немає зв'язку", str(cm.exception))
        self.assertEqual(OP._op_usage(), 7)                             # не обнулено


class Limits(QuotaBase):
    def test_06_almost_exhausted_allows_last_then_blocks(self):
        self.api["used"] = 239
        with self.net() as net:
            OP._op_get("odds", fixtureId="a")
            with self.assertRaises(OP.OddsApiError) as cm:
                OP._op_get("odds", fixtureId="b")
        self.assertEqual(len(paid_calls(net)), 1)
        self.assertIn("стеля", str(cm.exception))

    def test_07_next_request_would_exceed(self):
        self.api["used"] = 240
        with self.net() as net:
            with self.assertRaises(OP.OddsApiError):
                OP._op_get("odds", fixtureId="a")
        self.assertEqual(paid_calls(net), [])
        self.assertEqual(OP._op_usage(), 0)

    def test_free_flag_cannot_bypass_and_free_paths_need_no_quota(self):
        self.api["used"] = 240
        with self.net() as net:
            with self.assertRaises(OP.OddsApiError):
                OP._op_get("odds", _free=True, fixtureId="a")
            self.assertEqual(OP._op_get("historical-odds", _free=True, fixtureId="a"), {"ok": True})
        self.assertFalse(any("/v4/odds?" in c for c in paid_calls(net)))
        self.assertEqual(len([c for c in paid_calls(net) if "/v4/historical-odds?" in c]), 1)

    def test_provider_limit_exceeded_not_retried_and_blocks_month(self):
        def paid(url):
            raise http_error(url, 429, '{"code":"REQUEST_LIMIT_EXCEEDED"}')
        self.paid = paid
        with self.net() as net:
            with self.assertRaises(OP.OddsApiError) as cm:
                OP._op_get("odds", fixtureId="a")
            self.assertIn("REQUEST_LIMIT_EXCEEDED", str(cm.exception))
            with self.assertRaises(OP.OddsApiError):
                OP._op_get("odds", fixtureId="b")
        self.assertEqual(len(paid_calls(net)), 1)

    def test_rate_limit_retry_reserves_each_attempt(self):
        n = {"i": 0}

        def paid(url):
            n["i"] += 1
            if n["i"] == 1:
                raise http_error(url, 429, "slow down")
            return {"ok": True}
        self.paid = paid
        with self.net() as net:
            self.assertEqual(OP._op_get("odds", fixtureId="a"), {"ok": True})
        self.assertEqual(len(paid_calls(net)), 2)
        self.assertEqual(OP._op_usage(), 2)


class Outcomes(QuotaBase):
    def test_08_timeout_counted_uncertain_not_retried(self):
        def paid(url):
            raise socket.timeout("timed out")
        self.paid = paid
        with self.net() as net:
            with self.assertRaises(OP.OddsApiError) as cm:
                OP._op_get("odds", fixtureId="a")
        self.assertIn("немає зв'язку", str(cm.exception))
        self.assertEqual(len(paid_calls(net)), 1)                      # без автоматичного повтору
        st = self.state()
        mon = datetime.date.today().strftime("%Y-%m")
        self.assertEqual((st[mon], st["uncertain:" + mon], st["pending"]), (1, 1, {}))

    def test_09_error_counted_once(self):
        def paid(url):
            raise http_error(url, 500, "server SECRETKEY")
        self.paid = paid
        with self.net() as net:
            with self.assertRaises(OP.OddsApiError) as cm:
                OP._op_get("odds", fixtureId="a")
        self.assertNotIn("SECRETKEY", str(cm.exception))
        self.assertEqual(len(paid_calls(net)), 1)
        self.assertEqual(OP._op_usage(), 1)
        self.assertEqual(self.state()["pending"], {})

    def test_10_success(self):
        self.api["used"] = 30
        with self.net() as net:
            self.assertEqual(OP._op_get("odds", fixtureId="a"), {"ok": True})
            self.assertEqual(OP._op_get("odds", fixtureId="b"), {"ok": True})
        self.assertEqual(len(net.calls) - len(paid_calls(net)), 1)      # знімок /v4/account свіжий: друга звірка не потрібна
        q = OP.quota_status(sync=False)
        self.assertEqual((q["local_used"], q["effective_used"], q["reserved"]), (2, 32, 0))

    def test_12_crash_recovery(self):
        with self.net():
            tok = OP._quota_reserve("odds")                            # «процес упав»: завершення не було
        self.assertIn(tok, self.state()["pending"])
        later = time.time() + OP.OP_PENDING_STALE_S + 60
        with self.net():
            OP._quota_reserve("odds", now=later)
        st = self.state()
        mon = datetime.date.today().strftime("%Y-%m")
        self.assertNotIn(tok, st["pending"])
        self.assertEqual((st[mon], st["uncertain:" + mon]), (2, 1))     # завислий резерв лишився врахованим
        script = textwrap.dedent(f"""
            import os, sys
            sys.path.insert(0, {ROOT!r})
            from itfbot.util import file_lock
            with file_lock({OP.OP_LOCK_FILE!r}):
                os._exit(3)
        """)
        r = subprocess.run([sys.executable, "-c", script], timeout=60)
        self.assertEqual(r.returncode, 3)
        t0 = time.time()
        with file_lock(OP.OP_LOCK_FILE, timeout=5):                    # ОС зняла блокування аварійно завершеного процесу
            pass
        self.assertLess(time.time() - t0, 5)

    def test_13_month_change(self):
        self.api["used"] = 240
        with self.net():
            with self.assertRaises(OP.OddsApiError):
                OP._op_get("odds", fixtureId="a")
        OP._op_usage(240)
        with mock.patch.object(OP, "_keys", lambda today=None: ("2099-01", "d:2099-01-01")):
            with self.net():                                           # провайдер ще не скинув (інший часовий пояс): блокуємо
                with self.assertRaises(OP.OddsApiError):
                    OP._op_get("odds", fixtureId="a")
            self.api["used"] = 0
            with mock.patch.object(OP, "OP_SYNC_TTL_S", -1), self.net() as net:
                OP._op_get("odds", fixtureId="a")                      # скинуто: новий місяць з нуля
            self.assertEqual(len(paid_calls(net)), 1)
            self.assertEqual(OP.quota_status(sync=False)["effective_used"], 1)


class Concurrency(QuotaBase):
    def test_parallel_watch_updates_keep_both_fixtures(self) -> None:
        code = textwrap.dedent(f"""
            import sys, time
            sys.path.insert(0, {ROOT!r})
            from itfbot.integrations import oddspapi as OP
            OP.OP_WATCH_FILE = {OP.OP_WATCH_FILE!r}
            load = OP._op_watch_load
            def delayed_load():
                current = load()
                time.sleep(0.5)
                return current
            OP._op_watch_load = delayed_load
            OP._op_watch_save([{{"fid": sys.argv[1]}}])
        """)
        ps = [subprocess.Popen([sys.executable, "-B", "-c", code, name]) for name in ("A", "B")]
        self.assertEqual([p.wait(timeout=30) for p in ps], [0, 0])
        self.assertEqual(set(OP._op_watch_load()), {"A", "B"})

    def test_11_two_processes_race_for_last_request(self):
        script = textwrap.dedent(f"""
            import sys, time
            sys.path.insert(0, {ROOT!r})
            from itfbot.integrations import oddspapi as OP
            OP.OP_USAGE_FILE, OP.OP_LOCK_FILE, OP.OP_MONTH_CAP = {OP.OP_USAGE_FILE!r}, {OP.OP_LOCK_FILE!r}, 240
            def acc():
                time.sleep(0.6)                       # «мережа» під блокуванням: інший процес мусить чекати
                return {{"limit": 250, "used": 239, "plan": "free", "live_odds_books": 0, "superbet_live": False}}
            OP._op_account_fetch = acc
            t0 = float(sys.argv[1])
            while time.time() < t0:
                time.sleep(0.005)
            try:
                OP._quota_reserve("odds")
                print("OK")
            except OP.OddsApiError:
                print("BLOCKED")
        """)
        path = os.path.join(self.tmp, "race.py")
        with open(path, "w", encoding="utf-8") as f:
            f.write(script)
        t0 = str(time.time() + 2.5)
        ps = [subprocess.Popen([sys.executable, path, t0], stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(2)]
        outs = sorted(p.communicate(timeout=120)[0].decode().strip() for p in ps)
        self.assertEqual(outs, ["BLOCKED", "OK"])
        self.assertEqual(self.state()[datetime.date.today().strftime("%Y-%m")], 1)


class AllPathsShareOneGuard(QuotaBase):
    def test_explicit_zero_never_opens_connection(self) -> None:
        for per_run, monthly in ((0, 240), (1, 0), (-1, 240)):
            args = argparse.Namespace(oddspapi_max=per_run, oddspapi_month_cap=monthly)
            with self.net() as net:
                self.assertIsNone(OP.oddspapi_prepare(739000, 739000, args))
            self.assertEqual(net.calls, [])
            self.assertEqual(OP.OP_MONTH_CAP, monthly)

    def test_rate_limit_retry_counts_against_run_limit(self) -> None:
        def slow(url: str) -> None:
            raise http_error(url, 429, "slow down")

        self.paid = slow
        for limit in (0, 1, 2):
            op = {"left": limit, "asked": 0}
            with self.net() as net:
                self.assertIsNone(OP._op_board(op, {"id": "test"}, False))
            self.assertEqual((len(paid_calls(net)), op["asked"], op["left"]), (limit, limit, 0))
            self.assertTrue(all("_budget" not in url for url in paid_calls(net)))

    def test_15_auto_core_card_path_cannot_bypass(self):
        """auto -> core_scan_cmd і core/card --oddspapi -> oddspapi_prepare / oddspapi_quotes -> _op_board -> _op_get."""
        self.api["used"] = 240
        a = argparse.Namespace(oddspapi_books=None, oddspapi_max=25, oddspapi_month_cap=None)
        with self.net() as net:
            op = OP.oddspapi_prepare(739000, 739000, a)
        self.assertIsNone(op)
        self.assertEqual(paid_calls(net), [])
        with open(OP.OP_MARKETS_FILE, "w") as f:
            json.dump(CATALOG, f)
        op = {"mk": {}, "books": ["superbet.pl"], "left": 5, "asked": 0, "found": 0, "low": 0, "err": ""}
        with self.net() as net:
            self.assertIsNone(OP._op_board(op, {"id": "f1", "p1": "A", "p2": "B", "day": 739000}, False))
        self.assertIn("стеля", op["err"])
        self.assertEqual(paid_calls(net), [])

class RecheckGuard(ModelCase):
    def test_16_recheck_cannot_bypass(self):
        env = mock.patch.dict(os.environ, {"ODDSPAPI_KEY": "K"})
        env.start()
        self.addCleanup(env.stop)
        with open(OP.OP_MARKETS_FILE, "w") as f:
            json.dump(CATALOG, f)
        start = time.time() + 3600
        w = {"fid": "f1", "p1": "A", "p2": "B", "fday": None, "swap": False, "h": "", "w": "", "n1": "Hind Heddar", "n2": "Anna Blinkova", "s1": "ok", "s2": "ok",
             "q": False, "surf": "", "day": datetime.date.today().toordinal(), "start": start, "when": "", "t": "W15", "score": 70, "best": False, "book": "", "lines": {},
             "checked": "", "rechecked": ""}
        with open(OP.OP_WATCH_FILE, "w", encoding="utf-8") as f:
            json.dump({"f1": w}, f)
        a = argparse.Namespace(hours=3.0, oddspapi_max=10, oddspapi_books=None, oddspapi_month_cap=None, tax=0.12, bankroll=None, min_share=0.64, min_score=60.0,
                               telegram=False)

        def h(url, *x):
            raise AssertionError("платний запит не мав піти: " + url)
        with FakeNet(h, account=(240, 250)) as net:
            OP.recheck_cmd(a)
        self.assertEqual(net.calls, [])
        self.assertTrue(net.account_calls)


if __name__ == "__main__":
    unittest.main()

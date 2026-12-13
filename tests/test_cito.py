"""integrations/cito.py (T-026): перетворення рядків Cito, сторінки, стеля кредитів, стан, імпорт без дублів, ключ не світиться."""
import csv, datetime, glob, io, json, os, unittest, urllib.error
from unittest import mock

from helpers import FAV_A, FAV_B, ModelCase
from netfake import FakeNet
from itfbot.integrations import cito
from itfbot.integrations.cito import CitoError, _to_fs, cito_daily, cito_pull

YDAY = datetime.date.today() - datetime.timedelta(days=1)


def row(w, l, mid, d=YDAY, outcome="COMPLETED", sets=((6, 1), (6, 2)), rnd="R32", level="15", tn="W15 Antalya 9", **kw):
    r = {"id": mid, "tour": "WTA", "match_date": d.isoformat(), "tournament_name": tn, "level": level, "category": "itf",
         "round": rnd, "qualifying_round": None, "outcome": outcome, "status": outcome, "surface": "Clay",
         "winner": {"name": w}, "loser": {"name": l}, "winner_partner_id": None, "loser_partner_id": None,
         "sets": [{"winner_games": a, "loser_games": b} for a, b in sets]}
    r.update(kw)
    return r


def page(items, has_next=False, total_pages=1):
    return {"success": True, "items": items, "has_next": has_next, "total_pages": total_pages, "page": 1}


class ToFs(unittest.TestCase):
    def test_quarterfinal_is_main_draw(self) -> None:
        for rd, qual in (("QF", False), ("Quarterfinal", False), ("Q2", True)):
            self.assertEqual(_to_fs(row("A A", "B B", "m", rnd=rd))["isQualification"], qual)

    def test_completed_match(self):
        x = _to_fs(row("Anna A", "Bea B", "m1"))
        self.assertEqual((x["homePlayer"], x["awayPlayer"], x["winner"], x["score"], x["matchId"]), ("Anna A", "Bea B", "home", "6-1 6-2", "cito:m1"))
        self.assertEqual((x["level"], x["isQualification"], x["statusDetail"], x["tour"]), ("15", False, "", "ITF Women"))

    def test_retirement_walkover_qualifying(self):
        self.assertEqual(_to_fs(row("A A", "B B", "r", outcome="RETIREMENT", sets=((6, 1), (2, 0))))["statusDetail"], "retired")
        wo = _to_fs(row("A A", "B B", "w", outcome="WALKOVER", sets=()))
        self.assertEqual((wo["statusDetail"], wo["score"]), ("walkover", ""))
        self.assertTrue(_to_fs(row("A A", "B B", "q", rnd="Q"))["isQualification"])

    def test_skipped_rows(self):
        self.assertIsNone(_to_fs(row("A A", "B B", "d", winner_partner_id="wta_1")))          # парні
        self.assertIsNone(_to_fs(row("A A", "B B", "s", outcome="SCHEDULED")))
        self.assertIsNone(_to_fs(row("A A", "B B", "n", sets=())))                           # завершений без рахунку
        self.assertIsNone(_to_fs(row("", "B B", "e")))


class Pull(ModelCase):
    def test_reserve_applies_between_weeks(self) -> None:
        with mock.patch.object(cito, "_get", return_value=(page([]), cito.CITO_CREDIT_RESERVE)) as req:
            self.assertEqual(cito_pull(YDAY - datetime.timedelta(days=7), YDAY, quiet=True), (0, 1, False))
        self.assertEqual(req.call_count, 1)
        self.assertEqual(cito._state()["done"], (YDAY - datetime.timedelta(days=1)).isoformat())

    def setUp(self):
        for f in glob.glob(self.path("data", "*_fs_*.csv")) + glob.glob(self.path("data", "cito_raw_*")) + \
                [self.path("data", ".fs_seen"), self.path("data", ".cito_state.json"), self.path(".cito_key")]:
            if os.path.exists(f):
                os.remove(f)
        p = mock.patch.dict(os.environ, {"CITO_API_KEY": "sekret-key-123"})
        p.start()
        self.addCleanup(p.stop)

    def fs_rows(self):
        out = []
        for f in sorted(glob.glob(self.path("data", "wta_matches_fs_*.csv"))):
            with open(f, encoding="utf-8") as fh:
                out += list(csv.DictReader(fh))
        return out

    def test_pages_import_and_state(self):
        pages = [page([row(FAV_B, FAV_A, "a")], has_next=True, total_pages=2), page([row("New Player", FAV_A, "b", rnd="Q", level="75", tn="W75 Trnava 5")])]

        def h(url, data, headers):
            self.assertEqual(headers.get("X-api-key"), "sekret-key-123")
            self.assertIn("tour=WTA", url)
            return pages.pop(0)
        with FakeNet(h) as net:
            added, used, full = cito_pull(YDAY, YDAY, max_credits=5, quiet=True)
        self.assertEqual((added, used, full, len(net.calls)), (2, 2, True, 2))
        rows = {r["match_id"]: r for r in self.fs_rows()}
        self.assertEqual((rows["cito:a"]["tourney_level"], rows["cito:a"]["score"], rows["cito:a"]["round"]), ("15", "6-1 6-2", ""))
        self.assertEqual((rows["cito:b"]["tourney_level"], rows["cito:b"]["round"]), ("75", "Q"))
        with open(self.path("data", ".cito_state.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["done"], YDAY.isoformat())
        with FakeNet(lambda u, d, hh: page([row(FAV_B, FAV_A, "a")])):                        # той самий матч удруге не додається
            self.assertEqual(cito_pull(YDAY, YDAY, max_credits=5, quiet=True)[0], 0)
        self.assertEqual(len(self.fs_rows()), 2)

    def test_same_match_with_abbreviated_name_is_not_imported_twice(self):
        with FakeNet(lambda u, d, h: page([row("Zed Unknownova", FAV_A, "f1", sets=((6, 3), (7, 5)))])):
            self.assertEqual(cito_pull(YDAY, YDAY, quiet=True)[0], 1)
        other = [{"isDoubles": False, "status": "finished", "winner": "away", "matchId": "fsX", "score": "3-6 5-7",
                  "homePlayer": FAV_A, "awayPlayer": "Unknownova Z.", "tour": "ITF Women", "tournament": "W15 Antalya 9",
                  "date": (YDAY - datetime.timedelta(days=1)).isoformat(), "surface": "Clay"},
                 {"isDoubles": False, "status": "finished", "winner": "away", "matchId": "fsY", "score": "6-3 5-7 1-6",   # інший рахунок
                  "homePlayer": FAV_A, "awayPlayer": "Unknownova Z.", "tour": "ITF Women", "tournament": "W15 Antalya 9",
                  "date": YDAY.isoformat(), "surface": "Clay"}]
        fn = self.path("data", "fs_raw_test.json")
        with open(fn, "w", encoding="utf-8") as f:
            json.dump(other, f)
        from itfbot.integrations.flashscore import import_flashscore_cmd
        import argparse, contextlib
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(import_flashscore_cmd(argparse.Namespace(file=fn)), 1)
        self.assertIn("вже є під іншим написанням імен 1", out.getvalue())
        self.assertEqual(sorted(r["match_id"] for r in self.fs_rows()), ["cito:f1", "fsY"])

    def test_credit_cap_stops_and_keeps_state(self):
        with FakeNet(lambda u, d, h: page([row(FAV_B, FAV_A, "c")], has_next=True, total_pages=9)) as net:
            added, used, full = cito_pull(YDAY, YDAY, max_credits=1, quiet=True)
        self.assertEqual((used, full, len(net.calls)), (1, False, 1))
        self.assertFalse(os.path.exists(self.path("data", ".cito_state.json")))              # день не позначено завантаженим

    def test_crash_before_raw_saved_keeps_days_unmarked(self):
        """Обрив між завантаженням і записом сирих даних чи під час імпорту: дні не позначено, наступний запуск
        завантажить їх знову (дублі відсіче .fs_seen)."""
        for target, raw_left in (("_to_fs", False), ("import_flashscore_cmd", True)):
            with self.subTest(target), FakeNet(lambda u, d, h: page([row(FAV_B, FAV_A, "z")])), \
                    mock.patch.object(cito, target, side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                cito_pull(YDAY, YDAY, max_credits=5, quiet=True)
            self.assertFalse(os.path.exists(self.path("data", ".cito_state.json")))
            self.assertEqual(bool(glob.glob(self.path("data", "cito_raw_*"))), raw_left)

    def test_error_in_second_week_marks_first_week(self):
        """Діапазон довший за тиждень: збій у другому шматку — позначено кінець першого, як і раніше."""
        d1 = YDAY - datetime.timedelta(days=10)
        n = []

        def h(url, data, headers):
            n.append(url)
            if len(n) == 1:
                return page([row(FAV_B, FAV_A, "w1")])
            raise urllib.error.HTTPError(url, 500, "down", {}, io.BytesIO(b"x"))
        with FakeNet(h), self.assertRaises(CitoError):
            cito_pull(d1, YDAY, max_credits=9, quiet=True)
        with open(self.path("data", ".cito_state.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["done"], (d1 + datetime.timedelta(days=6)).isoformat())

    def test_empty_answer_still_marks_day(self):
        with FakeNet(lambda u, d, h: page([])):
            self.assertEqual(cito_pull(YDAY, YDAY, max_credits=5, quiet=True)[0], 0)
        with open(self.path("data", ".cito_state.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["done"], YDAY.isoformat())

    def test_monthly_reserve_stops(self):
        class Resp(io.BytesIO):
            headers = {"X-Cito-Credits-Remaining": "50"}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        calls = []

        def op(req, timeout=None):
            calls.append(req.full_url)
            return Resp(json.dumps(page([row(FAV_B, FAV_A, "r")], has_next=True)).encode())
        with mock.patch("urllib.request.urlopen", op):
            _, used, full = cito_pull(YDAY, YDAY, max_credits=10, quiet=True)
        self.assertEqual((used, full, len(calls)), (1, False, 1))                              # залишок 50 = резерв: далі не йдемо

    def test_range_clamped_to_free_window_and_yesterday(self):
        urls = []
        with FakeNet(lambda u, d, h: urls.append(u) or page([])):
            cito_pull(datetime.date.today() - datetime.timedelta(days=400), datetime.date.today(), max_credits=50, quiet=True)
        first = urls[0]
        self.assertIn("date_start=" + (datetime.date.today() - datetime.timedelta(days=cito.CITO_MAX_DAYS_BACK)).isoformat(), first)
        self.assertIn("date_end=" + YDAY.isoformat(), urls[-1])

    def test_http_error_hides_key(self):
        def h(url, data, headers):
            raise urllib.error.HTTPError(url, 401, "no", {}, io.BytesIO(b"bad key sekret-key-123"))
        with FakeNet(h), self.assertRaises(CitoError) as cm:
            cito_pull(YDAY, YDAY, quiet=True)
        self.assertNotIn("sekret-key-123", str(cm.exception))
        self.assertIn("401", str(cm.exception))

    def test_non_ascii_key_is_cito_error_not_crash(self):
        def h(url, data, headers):
            raise UnicodeEncodeError("latin-1", "ключ", 0, 1, "ordinal not in range")
        with FakeNet(h), self.assertRaises(CitoError) as cm:
            cito_pull(YDAY, YDAY, quiet=True)
        self.assertIn(".cito_key", str(cm.exception))

    def test_key_file_utf16_is_decoded(self):
        old = cito.CITO_KEY_FILE
        cito.CITO_KEY_FILE = self.path("cito16")
        try:
            with open(cito.CITO_KEY_FILE, "wb") as f:
                f.write(("k-123" + chr(13) + chr(10)).encode("utf-16"))
            with mock.patch.dict("os.environ", {"CITO_API_KEY": ""}):
                self.assertEqual(cito.cito_key(), "k-123")
        finally:
            cito.CITO_KEY_FILE = old

    def test_error_midway_keeps_fetched_pages(self):
        n = []

        def h(url, data, headers):
            n.append(url)
            if len(n) == 1:
                return page([row(FAV_B, FAV_A, "k")], has_next=True, total_pages=3)
            raise urllib.error.HTTPError(url, 403, "window", {}, io.BytesIO(b'{"error":{"code":"HISTORY_WINDOW_EXCEEDED"}}'))
        with FakeNet(h), self.assertRaises(CitoError):
            cito_pull(YDAY, YDAY, quiet=True)
        self.assertEqual([r["match_id"] for r in self.fs_rows()], ["cito:k"])                 # перша сторінка імпортована
        self.assertFalse(os.path.exists(self.path("data", ".cito_state.json")))

    def test_daily_without_key_does_nothing(self):
        with mock.patch.dict(os.environ, {"CITO_API_KEY": ""}), FakeNet(lambda u, d, h: self.fail("мережа без ключа")):
            self.assertEqual(cito_daily(quiet=True), (0, 0))

    def put_state(self, d):
        with open(self.path("data", ".cito_state.json"), "w", encoding="utf-8") as fh:
            json.dump({"done": d.isoformat()}, fh)

    def test_daily_starts_after_last_done_day_but_rechecks_two_days(self):
        os.makedirs(self.path("data"), exist_ok=True)
        self.put_state(YDAY - datetime.timedelta(days=10))
        urls = []
        with FakeNet(lambda u, d, h: urls.append(u) or page([])):
            cito_daily(quiet=True)
        self.assertIn("date_start=" + (YDAY - datetime.timedelta(days=9)).isoformat(), urls[0])
        self.put_state(YDAY)
        urls.clear()
        with FakeNet(lambda u, d, h: urls.append(u) or page([])):
            cito_daily(quiet=True)
        self.assertIn("date_start=" + (YDAY - datetime.timedelta(days=1)).isoformat(), urls[0])


if __name__ == "__main__":
    unittest.main()

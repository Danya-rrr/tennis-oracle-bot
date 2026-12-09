"""T-008: межі дня й переходи літнього часу за Europe/Warsaw (у проді TZ сервера — Europe/Warsaw, docs/DEPLOY.md).

Розклад приходить у UTC; день матчу, «вчора» в огляді й позначка late рахуються за місцевим часом. На Unix тест ставить
TZ=Europe/Warsaw сам; на Windows змінити пояс процесу не можна, тож тести йдуть, лише якщо місцевий пояс поводиться як варшавський.
"""
import contextlib, datetime, os, time, unittest

from helpers import FAV_A, FAV_B, ModelCase, TmpCase, run_cli
from netfake import FakeNet
from itfbot import auto
from itfbot.journals import predictions as P
from itfbot.util import _item_when, start_from

UTC = datetime.timezone.utc
# (UTC, місцевий час за Варшавою): зима +1, літо +2, обидва переходи 2026 року (29.03 о 01:00Z, 25.10 о 01:00Z)
REFERENCE = [("2026-01-15T12:00:00", "2026-01-15 13:00"), ("2026-07-15T12:00:00", "2026-07-15 14:00"),
             ("2026-03-29T00:30:00", "2026-03-29 01:30"), ("2026-03-29T01:30:00", "2026-03-29 03:30"),
             ("2026-10-25T00:30:00", "2026-10-25 02:30"), ("2026-10-25T01:30:00", "2026-10-25 02:30")]


def utc(s):
    return datetime.datetime.strptime(s, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=UTC)


def _local_is_warsaw():
    return all(utc(u).astimezone().strftime("%Y-%m-%d %H:%M") == loc for u, loc in REFERENCE)


@contextlib.contextmanager
def warsaw():
    if hasattr(time, "tzset"):
        old = os.environ.get("TZ")
        os.environ["TZ"] = "Europe/Warsaw"
        time.tzset()
        try:
            if not _local_is_warsaw():
                raise unittest.SkipTest("у системі немає бази поясів для Europe/Warsaw")
            yield
        finally:
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()
    elif _local_is_warsaw():
        yield
    else:
        raise unittest.SkipTest("місцевий пояс не Europe/Warsaw, а змінити його на цій ОС не можна")


def ev(day, ts, n1="Anna Alpha", n2="Bella Beta"):
    lines = [(L, 0.6, 0.5, 2.0) for L in (13.5, 14.5, 15.5, 16.5, 17.5, 18.5)]
    return {"day": day.toordinal(), "meta": {"when": "", "t": "W15 Town", "ts": ts}, "mk": {"pw": 0.9, "mean": 15.0},
            "n1": n1, "n2": n2, "fav": n2, "dog": n1, "verdict": "x", "score": 70.0, "conf": "", "share": 0.7, "surf": "Hard",
            "qual": False, "lines": lines, "bets": []}


class ScheduleDay(unittest.TestCase):
    def test_late_evening_utc_is_next_local_day(self):
        with warsaw():
            lbl, day, wd = _item_when({"startTime": "2026-07-14T22:30:00.000Z"})          # літо: 00:30 15.07
            self.assertEqual((datetime.date.fromordinal(day), wd, lbl[-5:]), (datetime.date(2026, 7, 15), 2, "00:30"))
            lbl, day, _ = _item_when({"startTime": "2026-01-14T22:30:00.000Z"})           # зима: ще 23:30 14.01
            self.assertEqual((datetime.date.fromordinal(day), lbl[-5:]), (datetime.date(2026, 1, 14), "23:30"))
            lbl, day, _ = _item_when({"startTime": "2026-01-14T23:30:00.000Z"})
            self.assertEqual((datetime.date.fromordinal(day), lbl[-5:]), (datetime.date(2026, 1, 15), "00:30"))

    def test_dst_change_days(self):
        with warsaw():
            self.assertEqual(_item_when({"startTime": "2026-03-29T00:30:00Z"})[0][-5:], "01:30")   # до переходу
            self.assertEqual(_item_when({"startTime": "2026-03-29T01:30:00Z"})[0][-5:], "03:30")   # 02:xx не існує
            a, b = _item_when({"startTime": "2026-10-25T00:30:00Z"}), _item_when({"startTime": "2026-10-25T01:30:00Z"})
            self.assertEqual((a[0][-5:], b[0][-5:]), ("02:30", "02:30"))                              # годину повторено
            self.assertEqual(a[1], b[1])


class StartFrom(unittest.TestCase):
    """--from у core/forecast: місцевий час; без дати — сьогодні, ДД.ММ — поточний рік."""
    NOW = datetime.datetime(2026, 12, 9, 15, 40)

    def test_formats(self):
        f = lambda t: datetime.datetime.fromtimestamp(start_from(t, self.NOW))
        self.assertEqual(f("now"), self.NOW)
        self.assertEqual(f("12:00"), datetime.datetime(2026, 12, 9, 12, 0))
        self.assertEqual(f("2026-12-10"), datetime.datetime(2026, 12, 10))
        self.assertEqual(f("2026-12-10 08:00"), datetime.datetime(2026, 12, 10, 8, 0))
        self.assertEqual(f(" 10.12  8:30 "), datetime.datetime(2026, 12, 10, 8, 30))
        self.assertEqual(f("1.1"), datetime.datetime(2027, 1, 1))          # минуло понад пів року — наступний рік
        self.assertEqual(f("15.06"), datetime.datetime(2026, 6, 15))        # менше пів року тому — ще цей рік
        new_year = datetime.datetime(2026, 12, 31, 21, 0)
        self.assertEqual(datetime.datetime.fromtimestamp(start_from("01.01 08:00", new_year)),
                         datetime.datetime(2027, 1, 1, 8, 0))

    def test_bad_input(self):
        for t in ("", "tomorrow", "31.02", "25:00", "12", "2026-13-01", "10.12.2026"):
            with self.assertRaises(ValueError, msg=t):
                start_from(t, self.NOW)


class LateFlag(TmpCase):
    """late=1: матч уперше записано вже після часу за розкладом (прогноз не «до старту»)."""

    def test_match_before_midnight_recorded_after_midnight_is_late(self):
        with warsaw():
            start = datetime.datetime(2026, 7, 14, 23, 50).timestamp()                     # місцевий час
            now = datetime.datetime.fromtimestamp(start + 20 * 60)                       # 00:10 наступного дня
            self.assertEqual(now.date(), datetime.date(2026, 7, 15))
            P.record([ev(datetime.date(2026, 7, 14), start)], now=now)
            r, = P.read()
            self.assertEqual((r["match_day"], r["late"]), ("2026-07-14", "1"))

    def test_repeated_hour_on_autumn_change_uses_real_instant(self):
        with warsaw():
            start = utc("2026-10-25T01:30:00").timestamp()                               # друга 02:30 (CET)
            first = datetime.datetime.fromtimestamp(utc("2026-10-25T00:45:00").timestamp())    # перша 02:45 (CEST): до старту
            second = datetime.datetime.fromtimestamp(utc("2026-10-25T01:45:00").timestamp())   # друга 02:45 (CET): після
            self.assertEqual((first.strftime("%H:%M"), second.strftime("%H:%M")), ("02:45", "02:45"))
            day = datetime.date(2026, 10, 25)
            P.record([ev(day, start)], now=first)
            P.record([ev(day, start, "Cara Gamma", "Dana Delta")], now=second)
            late = {r["p1"]: r["late"] for r in P.read()}
            self.assertEqual(late, {"Anna Alpha": "", "Cara Gamma": "1"})

    def test_spring_change_morning_run(self):
        with warsaw():
            start = datetime.datetime(2026, 3, 29, 10, 0).timestamp()
            self.assertEqual(start - utc("2026-03-29T08:00:00").timestamp(), 0)            # 10:00 CEST = 08:00Z
            P.record([ev(datetime.date(2026, 3, 29), start)], now=datetime.datetime(2026, 3, 29, 9, 59))
            P.record([ev(datetime.date(2026, 3, 29), start, "Cara Gamma", "Dana Delta")], now=datetime.datetime(2026, 3, 29, 10, 1))
            self.assertEqual({r["p1"]: r["late"] for r in P.read()}, {"Anna Alpha": "", "Cara Gamma": "1"})


class ReviewDay(TmpCase):
    def test_fill_results_waits_for_today_but_not_tomorrow(self):
        rows = [{"match_day": d, "p1": f"Anna A{d[-2:]}", "p2": "Bella Beta", "fav": "Bella Beta", "total_games": ""}
                for d in ("2026-07-14", "2026-07-15", "2026-07-16")]
        _, filled, left = P.fill_results(rows, today="2026-07-15")
        self.assertEqual((filled, left), (0, 2))                                          # 14 і 15 чекають результату, 16 — ні

    def test_review_text_takes_rows_of_the_given_day_only(self):
        base = {"p2": "Bella Beta", "fav": "Bella Beta", "verdict": "КАНДИДАТ", "total_games": "15", "fav_won": "1",
                "result": "6-3 6-2", "u16.5": "0.600", "m16.5": "0.650"}
        rows = [dict(base, match_day="2026-07-14", p1="Anna Alpha", dog="Anna Alpha"),
                dict(base, match_day="2026-07-15", p1="Cara Gamma", dog="Cara Gamma")]
        txt = P.review_text(rows, day="2026-07-14", sel_only=False)
        self.assertIn("Alpha", txt)
        self.assertNotIn("Gamma", txt)


class CardDateDay(ModelCase):
    """card --date з часом (UTC): день матчу — за Варшавою, як у розкладі (T-013, знахідка рев'ю T-006)."""

    def day_of(self, date):
        from unittest import mock
        from itfbot import core_cmds
        real, seen = core_cmds.core_match, []

        def spy(ctx, n1, n2, surf, day, *a, **k):
            seen.append(day)
            return real(ctx, n1, n2, surf, day, *a, **k)
        with mock.patch.object(core_cmds, "core_match", spy):
            code, out, err = run_cli("card", FAV_A, FAV_B, "--surface", "Hard", "--date", date, "--no-log")
        self.assertEqual(code, 0, err)
        return datetime.date.fromordinal(seen[0])

    def test_late_utc_time_is_next_local_day(self):
        with warsaw():
            self.assertEqual(self.day_of("2026-07-14T22:30:00"), datetime.date(2026, 7, 15))
            self.assertEqual(self.day_of("2026-07-14T21:30:00"), datetime.date(2026, 7, 14))
            self.assertEqual(self.day_of("2026-07-14"), datetime.date(2026, 7, 14))


class OddsPapiFallbackDay(TmpCase):
    """Запасний розклад з OddsPapi: день матчу за Варшавою, а не за UTC (інакше нічні матчі Америки випадають із «завтра»)."""

    def test_after_midnight_local_match_belongs_to_next_day(self):
        with warsaw():
            open(self.path(".oddspapi_key"), "w").write("K")
            tomorrow = datetime.date.today() + datetime.timedelta(days=1)
            late = datetime.datetime.combine(tomorrow, datetime.time(0, 30)).astimezone(UTC)        # 00:30 завтра за Варшавою
            after = datetime.datetime.combine(tomorrow + datetime.timedelta(days=1), datetime.time(0, 30)).astimezone(UTC)

            def fx(name, when):
                return {"fixtureId": name, "participant1Name": name + " A", "participant2Name": name + " B", "statusId": 0,
                        "categoryName": "ITF Women", "tournamentName": "Cancun", "startTime": when.strftime("%Y-%m-%dT%H:%M:%S.000Z")}
            calls = []

            bad = dict(fx("Broken", late), startTime=1e20)                                 # битий час: пропустити лише його

            def h(url, *a):
                calls.append(url)
                return {"fixtures": [fx("Night", late), fx("Later", after), bad]}
            with FakeNet(h):
                items = auto.oddspapi_schedule(["tomorrow"])
            self.assertEqual([(i["homePlayer"], i["date"]) for i in items], [("Night A", tomorrow.isoformat())])
            self.assertIn("from=" + (tomorrow - datetime.timedelta(days=1)).isoformat(), calls[0])   # UTC-день цього матчу — сьогодні


if __name__ == "__main__":
    unittest.main()

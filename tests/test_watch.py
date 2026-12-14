"""watch: розбір сторінки лайву Betclic, відбір жіночого ITF, прогноз пари, відсутність повторів і поведінка при збоях.
Форма даних — зі справжньої сторінки https://www.betclic.pl/live (14.12.2026)."""
import csv, datetime, gzip, http.client, json, os, unittest
from unittest import mock

from helpers import TmpCase, run_cli
from netfake import FakeNet, http_error
from itfbot import watch
from itfbot.name_links import Links

TODAY = datetime.date.today()


def raw(mid="1", p1="Sameeksha Shroff", p2="Pei Chi Lee", comp="ITF W15 Singapore Kwalifikacje", live=True, sport="tennis",
        cur=("0", "0"), pts=("0", "0"), ended=()):
    sb = {"endedPeriodScore": [{"score": {"contestant1": a, "contestant2": b}} for a, b in ended],
          "currentScore": {"contestant1": pts[0], "contestant2": pts[1]}}
    if cur:
        sb["currentPeriodScore"] = {"score": {"contestant1": cur[0], "contestant2": cur[1]}}
    return {"matchId": mid, "name": f"{p1} - {p2}", "matchDateUtc": "2026-12-14T09:02:00.0000000Z", "isLive": live,
            "contestants": [{"name": p1}, {"name": p2}], "competition": {"name": comp, "sport": {"code": sport}}, "scoreboard": sb}


def page(*matches):
    state = {"header-state": {}, "grpc:1": {"response": {"payload": {"sports": []}}},
             "grpc:2": {"response": {"payload": {"matches": list(matches), "filters": {}}}}}
    return f'<html><script id="ng-state" type="application/json">{json.dumps(state)}</script></html>'


class Parsing(unittest.TestCase):
    def test_only_women_itf_singles_in_play(self):
        for comp, ok in (("ITF W50 Punta Cana Kwalifikacje", True), ("ITF W15 Antalya", True), ("ITF M15 Monastir Kwalifikacje", False),
                         ("UTR Ołomuniec Kobiety", False), ("Limoges WTA Challenger", False), ("ITF W35 Lima Debel", False),
                         ("ITF J300 Merida", False)):
            self.assertEqual(watch.to_live(raw(comp=comp)) is not None, ok, comp)
        self.assertIsNone(watch.to_live(raw(live=False)))
        self.assertIsNone(watch.to_live(raw(sport="football")))
        self.assertIsNone(watch.to_live(raw(p1="Avdeeva J / Iatcenko P", p2="Falkowska W / Haverlag I")))

    def test_fields(self):
        m = watch.to_live(raw(cur=("3", "5"), pts=("30", "A"), ended=(("6", "1"),)))
        self.assertEqual((m.tournament, m.qual, m.score, m.just_started), ("W15 Singapore", True, "6:1 3:5 (30:A)", False))
        self.assertFalse(watch.to_live(raw(comp="ITF W15 Antalya")).qual)

    def test_just_started_up_to_one_game(self):
        for cur, ended, ok in ((("0", "0"), (), True), (None, (), True), (("1", "0"), (), True), (("1", "1"), (), False),
                               (("0", "0"), (("6", "0"),), False)):
            self.assertEqual(watch.to_live(raw(cur=cur, ended=ended)).just_started, ok, (cur, ended))

    def test_changed_format_is_error_not_empty_list(self):
        for html in ("<html></html>", '<script id="ng-state" type="application/json">{bad</script>',
                     '<script id="ng-state" type="application/json">{"a": {"response": {"payload": {"sports": []}}}}</script>'):
            with self.assertRaises(watch.WatchError):
                watch.page_matches(html)
        self.assertEqual(watch.page_matches(page()), [])
        block = '<script id="ng-state" type="application/json">{"g": {"response": {"payload": {"filters": %s}}}}</script>'
        self.assertEqual(watch.page_matches(block % "{}"), [])
        with self.assertRaises(watch.WatchError):                  # виды спорту в лайві є, а списку матчів немає
            watch.page_matches(block % '{"sports": [{"sportCode": "tennis"}]}')
        renamed = [{("live" if k == "isLive" else k): v for k, v in raw(str(i)).items()} for i in range(3)]
        with self.assertRaises(watch.WatchError):
            watch.page_matches(page(*renamed))

    def test_all_match_blocks_are_joined(self):
        st = {str(i): {"response": {"payload": {"matches": [raw(str(i))]}}} for i in range(2)}
        html = f'<script id="ng-state" type="application/json">{json.dumps(st)}</script>'
        self.assertEqual([x["matchId"] for x in watch.page_matches(html)], ["0", "1"])


class Forecast(unittest.TestCase):
    def find(self, rows, links=None, **kw):
        return watch.forecast_for(watch.to_live(raw(**kw)), rows, links or Links(), TODAY)

    def row(self, p1, p2, days=0, **kw):
        return {"match_day": (TODAY + datetime.timedelta(days=days)).isoformat(), "p1": p1, "p2": p2, **kw}

    def test_any_order_and_short_names(self):
        r = self.row("Lee P. C.", "Shroff S.")
        self.assertIs(self.find([r]), r)

    def test_one_common_player_is_not_enough(self):
        self.assertIsNone(self.find([self.row("Pei Chi Lee", "Anna Blinkova")]))

    def test_postponed_found_old_ignored_latest_wins(self):
        old, moved, last = (self.row("Sameeksha Shroff", "Pei Chi Lee", d) for d in (-watch.PRED_DAYS - 1, -2, -1))
        self.assertIsNone(self.find([old, {"match_day": "", "p1": "Sameeksha Shroff", "p2": "Pei Chi Lee"}]))
        self.assertIs(self.find([old, last, moved]), last)

    def test_played_match_is_not_the_rematch(self):
        self.assertIsNone(self.find([self.row("Sameeksha Shroff", "Pei Chi Lee", -1, result="L")]))

    def test_owner_name_link(self):
        links = Links()
        links.pairs[frozenset(("a", "b"))] = (0, "Olena Iushchenko", "Yushchenko O.", "same")
        r = self.row("Yushchenko O.", "Pei Chi Lee")
        self.assertIsNone(self.find([r], p1="Olena Iushchenko"))
        self.assertIs(self.find([r], links, p1="Olena Iushchenko"), r)

    def test_text(self):
        r = self.row("Sameeksha Shroff", "Pei Chi Lee", fav="Pei Chi Lee", verdict="КАНДИДАТ", score="85.4", pick="H4.5", rel="90",
                     rel_color="G", p20="0.7")
        t = watch.match_text(watch.to_live(raw()), r)
        for part in ("⭐ Начался: Sameeksha Shroff — Pei Chi Lee", "W15 Singapore · квалификация · счёт 0:0 (0:0)",
                     "КАНДИДАТ · сильнее Lee · оценка 85 · главный выбор: фора −4.5 · надёжность данных 90"):
            self.assertIn(part, t)
        for weak in ({"rel": "60", "rel_color": "Y"}, {"p20": "0.4"}, {"verdict": "СЛАБКИЙ"}):      # як у ранковому чаті
            t = watch.match_text(watch.to_live(raw()), r | weak)
            self.assertNotIn("⭐", t)
            self.assertNotIn("главный выбор", t)
        t = watch.match_text(watch.to_live(raw()), r | {"verdict": "КАНДИДАТ, ПЕРЕВІР СУПЕРНИЦЮ"})
        self.assertIn("КАНДИДАТ, ПРОВЕРЬ СОПЕРНИЦУ", t)
        self.assertIn("⭐", t)
        t = watch.match_text(watch.to_live(raw(cur=("4", "2"))), None)
        self.assertIn("🎾 Уже идёт:", t)
        self.assertIn("Прогноза бота нет", t)


class Loop(TmpCase):
    """Опитування через CLI: мережа й Telegram підмінені."""

    def run_watch(self, pages, *args, sent=None, ok=True):
        """pages — відповіді сайту по черзі; вичерпано -> Ctrl+C. Повертає (код, вивід, повідомлення Telegram)."""
        sent = [] if sent is None else sent
        it = iter(pages)

        def site(url, _data, _headers):
            self.assertIn(url, (watch.LIVE_URL, watch.TENNIS_URL))
            body = next(it, None)
            if body is None:
                raise KeyboardInterrupt
            if isinstance(body, Exception):
                raise body
            return body

        def tg(text):
            sent.append(text)
            return (ok if isinstance(ok, bool) else ok(len(sent))), "причина"

        with FakeNet(site) as net, mock.patch.object(watch, "tg_send", tg), \
                mock.patch.object(watch, "_tg_conf", lambda: ("t", "c")):
            code, out, err = run_cli("watch", *args)
        self.net = net
        return code, out + err, sent

    def test_each_match_reported_once_even_after_restart(self):
        a, b = raw("1"), raw("2", p1="Rira Kosaka", p2="Shiho Shibata")
        _c, _o, sent = self.run_watch([page(), page(a), page(a, b), page(b)], "--telegram")
        self.assertEqual(len(sent), 2)
        self.assertIn("Shroff", sent[0])
        self.assertNotIn("Shroff", sent[1])
        self.assertEqual(self.run_watch([page(a, b)], "--telegram", "--once")[2], [])

    def test_failed_telegram_is_retried(self):
        _c, out, sent = self.run_watch([page(raw())] * 3, "--telegram", ok=lambda n: n > 1)
        self.assertEqual(len(sent), 2)
        self.assertIn("повторю", out)

    def test_console_run_does_not_mark_as_sent(self):
        _c, out, sent = self.run_watch([page(raw())], "--once")
        self.assertIn("Shroff", out)
        self.assertEqual(sent, [])
        self.assertFalse(os.path.exists(watch.SEEN_FILE))
        self.assertEqual(len(self.run_watch([page(raw())], "--once", "--telegram")[2]), 1)

    def test_filters(self):
        main = raw("2", p1="Rira Kosaka", p2="Shiho Shibata", comp="ITF W15 Antalya")
        sent = self.run_watch([page(raw(), main)], "--once", "--telegram", "--qual")[2]
        self.assertNotIn("Kosaka", sent[0])
        with open(self.path("predictions.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerows([["match_day", "p1", "p2"], [TODAY.isoformat(), "Rira Kosaka", "Shiho Shibata"]])
        os.remove(watch.SEEN_FILE)
        sent = self.run_watch([page(raw(), main)], "--once", "--telegram", "--mine")[2]
        self.assertIn("Kosaka", sent[0])
        self.assertNotIn("Shroff", sent[0])

    def test_outage_reported_once_then_recovery_and_no_lost_match(self):
        down = [http_error("u", 503)] * (watch.FAILS_ALERT + 3)
        _c, _o, sent = self.run_watch([page(), *down, page(raw())], "--telegram")
        self.assertEqual([("не работает" in s, "Shroff" in s, "снова работает" in s) for s in sent],
                         [(True, False, False), (False, True, False), (False, False, True)])

    def test_broken_answers_do_not_stop_the_process(self):
        broken = [http.client.IncompleteRead(b"x"), b"\x1f\x8b" + b"\x00" * 20, gzip.compress(b"x" * 999)[:-9], ValueError("?")]
        code, out, sent = self.run_watch([*broken, page(raw())], "--telegram")
        self.assertEqual(code, 0, out)
        self.assertIn("Shroff", sent[-1])

    def test_rate_limit_is_respected_and_reported_at_once(self):
        e = http_error("u", 429)
        e.headers = {"Retry-After": "7200"}
        _c, out, sent = self.run_watch([e], "--telegram")
        self.assertIn("повтор через 7200 с", out)
        self.assertEqual(len(sent), 1)

    def test_one_bad_record_and_second_page_failure_keep_the_rest(self):
        bad = {**raw("b", sport="football"), "contestants": [None]}
        many = [raw(str(i), sport="football") for i in range(watch.LIVE_CHECKED)]
        for err in (http_error("u", 403), http_error("u", 500)):
            with mock.patch.object(watch, "load_seen", return_value={}):
                _c, _o, sent = self.run_watch([page(bad, raw("w"), *many), err], "--once", "--telegram")
            self.assertEqual(len(sent), 1)

    def test_long_list_sent_in_parts_without_repeats(self):
        ms = [raw(str(i), p1=f"Anna Player{i}") for i in range(watch.BATCH + 2)]
        _c, _o, sent = self.run_watch([page(*ms)] * 2, "--telegram", ok=lambda n: n != 2)
        self.assertEqual([s.count("🎾") for s in sent], [watch.BATCH, 2, 2])

    def test_busy_journal_is_said_not_hidden(self):
        with mock.patch.object(watch._pred, "read", side_effect=PermissionError):
            sent = self.run_watch([page(raw())], "--once", "--telegram")[2]
            self.assertIn("не прочитан", sent[0])
            os.remove(watch.SEEN_FILE)
            self.assertEqual(self.run_watch([page(raw())], "--once", "--telegram", "--mine")[2], [])
        self.assertFalse(os.path.exists(watch.SEEN_FILE))

    def test_telegram_not_configured_stops_at_start(self):
        code, _out, err = run_cli("watch", "--telegram")
        self.assertEqual(code, 1)
        self.assertIn("Telegram не настроен", err)

    def test_refusal_stops_watching(self):
        code, out, sent = self.run_watch([http_error("u", 403), page(raw())], "--telegram")
        self.assertEqual((code, len(self.net.calls), len(sent)), (1, 1, 1))
        self.assertIn("остановлено", out)

    def test_gzip_and_long_list_asks_tennis_page(self):
        many = [raw(str(i), sport="football") for i in range(watch.LIVE_CHECKED + 1)]
        both = [gzip.compress(page(*many).encode()), page(raw("99"))]
        self.assertEqual(len(self.run_watch(both, "--once", "--telegram")[2]), 1)
        self.assertEqual([c[0] for c in self.net.calls], [watch.LIVE_URL, watch.TENNIS_URL])

    def test_request_is_honest_and_interval_limited(self):
        self.run_watch([page()], "--once")
        self.assertEqual(self.net.calls[0][2].get("User-agent"), "itf-bot")
        code, out, _s = self.run_watch([page()], "--interval", "5")
        self.assertEqual((code, self.net.calls), (1, []))

    def test_second_copy_refused(self):
        with watch.file_lock(watch.SEEN_FILE + ".lock", timeout=0):
            code, out, _s = self.run_watch([page()], "--once")
        self.assertEqual(code, 1)
        self.assertIn("уже запущен", out)


if __name__ == "__main__":
    unittest.main()

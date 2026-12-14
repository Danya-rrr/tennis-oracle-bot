"""watch: відбір жіночого ITF у лайві Polymarket Gamma, пара в розкладі й прогнозах, відсутність повторів і поведінка при
збоях. Форма даних — зі справжньої відповіді /events?series_id=11634 (14.12.2026)."""
import csv, datetime, gzip, http.client, json, os, unittest
from unittest import mock

from helpers import TmpCase, run_cli
from netfake import FakeNet, http_error
from itfbot import watch
from itfbot.name_links import Links, _key

TODAY = datetime.date.today()


def gev(eid="1", p1="Sameeksha Shroff", p2="Pei Chi Lee", tour="W15 Singapore", live=True, qual=True, teams=True,
        start="2026-12-14T15:37:31.323Z"):
    """Подія Gamma у формі справжньої відповіді /events?series_id=11634 (14.12.2026)."""
    x = {"id": eid, "title": f"{tour}: {p1} vs {p2}", "live": live, "ended": False if live else None, "score": "6-2, 2-0",
         "period": "S2", "startTime": start, "eventDate": start[:10], "eventMetadata": {"league": tour},
         "description": f"This market refers to the tennis match between {p1} and {p2} in the {tour}"
                        + (", Qualifying, originally scheduled" if qual else ", originally scheduled")}
    if live is None:
        del x["live"]                                                  # у матчу, що не почався, поля немає
    if teams:
        x["teams"] = [{"name": p1, "league": "itf"}, {"name": p2, "league": "itf"}]
    return x


def live(**kw):
    return watch.gamma_to_live(gev(**kw))


class Forecast(unittest.TestCase):
    def find(self, rows, links=None, **kw):
        return watch.forecast_for(live(**kw), rows, links or Links(), TODAY)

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

    def plan(self, rows, links=None, **kw):
        return watch.find_plan(live(**kw), watch.plans_from_rows(rows), links or Links(), TODAY)

    def test_owner_name_link(self):
        """Без рішення власника інша транслітерація знаходиться як TRANSLIT, з рішенням same — як SAME."""
        links = Links()
        links.pairs[frozenset(("a", "b"))] = (0, "Olena Iushchenko", "Yushchenko O.", "same")
        r = self.row("Yushchenko O.", "Pei Chi Lee")
        f = self.plan([r], p1="Olena Iushchenko")
        self.assertEqual((f.plan.row, f.level), (r, watch.TRANSLIT))
        self.assertEqual(f.diff, (("Olena Iushchenko", "Yushchenko O.", "translit"),))
        self.assertEqual(self.plan([r], links, p1="Olena Iushchenko").level, watch.SAME)

    def test_owner_other_decision_beats_similarity(self):
        links = Links()
        a, b = "Olena Iushchenko", "Olena Yushchenko"
        links.pairs[frozenset((_key(a), _key(b)))] = (0, a, b, "other")
        r = self.row("Olena Yushchenko", "Pei Chi Lee")
        self.assertIsNone(self.plan([r], links, p1="Olena Iushchenko"))
        self.assertEqual(self.plan([r], p1="Olena Iushchenko").level, watch.TRANSLIT)

    def test_transliterations(self):
        for live, ours in (("Maryiana Makeichyk", "Mariana Makeychik"), ("Anastasia Zakharova", "Anastasiya Zaharova")):
            self.assertEqual(self.plan([self.row(ours, "Pei Chi Lee")], p1=live).level, watch.TRANSLIT, live)
        self.assertEqual(self.plan([self.row("Mckenna Schaefbauer", "pei chi lee")], p1="McKenna Schaefbauer").level,
                         watch.SAME)

    def test_probable_needs_same_tournament_and_recent_day(self):
        r = self.row("Sameeksha Shroff", "Anna Blinkova", tournament="W15 Singapore")
        f = self.plan([r])
        self.assertEqual((f.level, f.diff), (watch.PROBABLE, (("Pei Chi Lee", "Anna Blinkova", ""),)))
        self.assertIsNone(self.plan([r | {"tournament": "W35 Singapore"}]))
        self.assertIsNone(self.plan([r | {"tournament": "W15 Antalya"}]))
        for days in (-1, 1, -2):                                           # кваліфікація: учора — інше коло
            self.assertIsNone(self.plan([self.row("Sameeksha Shroff", "Anna Blinkova", days, tournament="W15 Singapore")]))
        full = self.row("Shroff S.", "Lee P. C.", -1)
        self.assertIs(self.plan([r, full]).plan.row, full)                 # обидві гравчині — краще за «ймовірно»

    def test_same_tournament(self):
        for a, b, ok in (("W15 Mogi das Cruzes", "ITF W15 Mogi das Cruzes Kwalifikacje", True),
                         ("W15 Olomouc", "W15 Ołomuniec", True), ("W15 Antalya", "W35 Antalya", False),
                         ("W15 Antalya", "W15 Monastir", False), ("Antalya", "Antalya", False),
                         ("W15 San Jose", "W15 San Diego", False), ("W15 Antalya 2", "W15 Monastir 2", False)):
            self.assertEqual(watch.same_tournament(a, b), ok, (a, b))

    def test_probable_forecast_dropped_when_schedule_knows_the_pair(self):
        """Учора A–B без результату, сьогодні A–C: прогноз A–B не підписується під матч A–C."""
        m = live()
        old = watch.plans_from_rows([self.row("Sameeksha Shroff", "Anna Blinkova", tournament="W15 Singapore",
                                              verdict="КАНДИДАТ")])
        sched = [watch.Planned("Shroff S.", "Lee P. C.", TODAY, "W15 Singapore")]
        fc, sc = watch.lookup(m, old, sched, Links(), TODAY)
        self.assertEqual((fc, sc.level), (None, watch.SAME))
        t = watch.match_text(m, fc, sc)
        self.assertNotIn("КАНДИДАТ", t)
        self.assertIn("В расписании бота, прогноза нет", t)
        fc, sc = watch.lookup(m, old, [], Links(), TODAY)                  # розкладу немає — прогноз з попередженням
        self.assertEqual(fc.level, watch.PROBABLE)
        self.assertIn("⚠ Вероятно", watch.match_text(m, fc, sc))
        self.assertIsNone(watch.forecast_for(m, [old[0].row], Links(), TODAY))

    def test_typo_level_gets_no_star(self):
        self.assertEqual(watch.player_level("Valeriya Strakhova", "Valeria Strachova", Links()), watch.TYPO)
        r = self.row("Valeria Strachova", "Pei Chi Lee", fav="Pei Chi Lee", verdict="КАНДИДАТ", score="85", pick="H4.5",
                     rel="90", rel_color="G", p20="0.7")
        m = live(p1="Valeriya Strakhova")
        fc = watch.Found(watch.Planned(r["p1"], r["p2"], TODAY, "", r), watch.TRANSLIT,
                         (("Valeriya Strakhova", "Valeria Strachova", watch.TYPO),))
        t = watch.match_text(m, fc)
        self.assertNotIn("⭐", t)
        self.assertIn("Valeria Strachova (в лайве Valeriya Strakhova)", t)

    def test_link_hints_only_with_base_names(self):
        m = live(p1="Olena Iushchenko")
        diff = (("Olena Iushchenko", "Yushchenko O.", watch.TRANSLIT),)
        sc = watch.Found(watch.Planned("Yushchenko O.", "Pei Chi Lee", TODAY, ""), watch.TRANSLIT, diff)
        self.assertEqual(watch.link_hints([(m, None, sc)], Links()), [])          # з розкладу name-link не прийме
        links = Links()
        links.pairs[frozenset(("a", "b"))] = (0, "Yushchenko O.", "Olena Yushchenko", "same")
        self.assertEqual(watch.link_hints([(m, None, sc)], links),
                         ['python itf_bot.py name-link "Olena Iushchenko" "Olena Yushchenko"'])
        fc = watch.Found(watch.Planned("Olena Yushchenko", "Pei Chi Lee", TODAY, "", {}), watch.TRANSLIT,
                         (("Olena Iushchenko", "Olena Yushchenko", watch.TRANSLIT),))
        self.assertEqual(len(watch.link_hints([(m, fc, sc)], links)), 1)

    def test_schedule_day_is_local_start_day(self):
        utc = datetime.datetime(TODAY.year, TODAY.month, TODAY.day, 12, tzinfo=datetime.timezone.utc)
        item = {"homePlayer": "A Bb", "awayPlayer": "C Dd", "date": "2000-01-01", "startTime": utc.isoformat()}
        self.assertEqual(watch.plans_from_schedule([item])[0].day, utc.astimezone().date())
        self.assertEqual(watch.plans_from_schedule([item | {"startTime": "?"}])[0].day, datetime.date(2000, 1, 1))
        apify = utc.strftime("%Y-%m-%dT23:30:00.000Z")                     # формат Apify у schedule.json
        local = datetime.datetime(utc.year, utc.month, utc.day, 23, 30, tzinfo=datetime.timezone.utc).astimezone().date()
        self.assertEqual(watch.plans_from_schedule([item | {"startTime": apify}])[0].day, local)
        self.assertEqual(watch.plans_from_schedule([item | {"startTime": "9999-12-31T23:59:00Z"}])[0].day,
                         datetime.date(2000, 1, 1))                         # дата за межею — без падіння опитування

    def test_schedule_items(self):
        items = [{"homePlayer": "A Bb", "awayPlayer": "C Dd", "date": "2026-12-14", "tournament": "W15 X"},
                 {"homePlayer": "A Bb / E Ff", "awayPlayer": "C Dd / G Hh", "date": "2026-12-14"},
                 {"homePlayer": "A Bb", "awayPlayer": "C Dd", "date": "2026-12-14", "isDoubles": True},
                 {"homePlayer": "A Bb", "awayPlayer": "", "date": "2026-12-14"},
                 {"homePlayer": "A Bb", "awayPlayer": "C Dd"},
                 "мусор"]
        self.assertEqual(watch.plans_from_schedule(items),
                         [watch.Planned("A Bb", "C Dd", datetime.date(2026, 12, 14), "W15 X")])

    def test_text(self):
        r = self.row("Sameeksha Shroff", "Pei Chi Lee", fav="Pei Chi Lee", verdict="КАНДИДАТ", score="85.4", pick="H4.5", rel="90",
                     rel_color="G", p20="0.7")
        m = live()

        def fc(row, level=watch.SAME):
            return watch.Found(watch.Planned(row["p1"], row["p2"], TODAY, "", row), level)
        t = watch.match_text(m, fc(r))
        for part in ("⭐ В лайве: Sameeksha Shroff — Pei Chi Lee", "W15 Singapore · квалификация · начало ",
                     "КАНДИДАТ · сильнее Lee · оценка 85 · главный выбор: фора −4.5 · надёжность данных 90"):
            self.assertIn(part, t)
        for weak in ({"rel": "60", "rel_color": "Y"}, {"p20": "0.4"}, {"verdict": "СЛАБКИЙ"}):      # як у ранковому чаті
            t = watch.match_text(m, fc(r | weak))
            self.assertNotIn("⭐", t)
            self.assertNotIn("главный выбор", t)
        t = watch.match_text(m, fc(r | {"verdict": "КАНДИДАТ, ПЕРЕВІР СУПЕРНИЦЮ"}))
        self.assertIn("КАНДИДАТ, ПРОВЕРЬ СОПЕРНИЦУ", t)
        self.assertIn("⭐", t)
        t = watch.match_text(m, None)
        self.assertIn("🎾 В лайве:", t)
        self.assertNotIn("счёт", t)
        self.assertIn("Нет в расписании бота", t)
        sched = watch.Found(watch.Planned("Shroff S.", "Lee P. C.", TODAY, ""), watch.SAME)
        self.assertIn("В расписании бота, прогноза нет", watch.match_text(m, None, sched))
        self.assertIn("расписание не прочитано", watch.match_text(m, None, None, read_sched=False))
        self.assertIn("predictions.csv занят", watch.match_text(m, None, sched, read_pred=False))

    def test_text_other_spelling_and_probable_pair(self):
        m = live(p1="Olena Iushchenko")
        r = self.row("Olena Yushchenko", "Pei Chi Lee", fav="Pei Chi Lee", verdict="КАНДИДАТ", score="85", pick="H4.5",
                     rel="90", rel_color="G", p20="0.7")
        diff = (("Olena Iushchenko", "Olena Yushchenko", "translit"),)
        t = watch.match_text(m, watch.Found(watch.Planned(r["p1"], r["p2"], TODAY, "", r), watch.TRANSLIT, diff))
        self.assertIn("⭐", t)
        self.assertIn("Имена у бота: Olena Yushchenko (в лайве Olena Iushchenko)", t)
        p = r | {"p2": "Anna Blinkova"}
        t = watch.match_text(m, watch.Found(watch.Planned(p["p1"], p["p2"], TODAY, "", p), watch.PROBABLE, ()))
        self.assertIn("⚠ Вероятно, у бота это пара Olena Yushchenko — Anna Blinkova", t)
        self.assertNotIn("⭐", t)
        self.assertNotIn("главный выбор", t)
        self.assertIn("КАНДИДАТ", t)


def page(*events):
    return list(events)


class Loop(TmpCase):
    """Опитування через CLI: мережа й Telegram підмінені."""

    def run_watch(self, pages, *args, sent=None, ok=True):
        """pages — відповіді сайту по черзі; вичерпано -> Ctrl+C. Повертає (код, вивід, повідомлення Telegram)."""
        sent = [] if sent is None else sent
        it = iter(pages)
        watch._LAST_SCHEDULE.clear()                                       # кожен запуск — новий процес

        def site(url, _data, _headers):
            self.assertTrue(url.startswith(watch.GAMMA_URL), url)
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
        a, b = gev("1"), gev("2", p1="Rira Kosaka", p2="Shiho Shibata")
        _c, _o, sent = self.run_watch([page(), page(a), gzip.compress(json.dumps(page(a, b)).encode()), page(b)],
                                      "--telegram")                       # відповідь у gzip — як справжня
        self.assertEqual(len(sent), 2)
        self.assertIn("Shroff", sent[0])
        self.assertNotIn("Shroff", sent[1])
        self.assertEqual(self.run_watch([page(a, b)], "--telegram", "--once")[2], [])

    def test_failed_telegram_is_retried(self):
        _c, out, sent = self.run_watch([page(gev())] * 3, "--telegram", ok=lambda n: n > 1)
        self.assertEqual(len(sent), 2)
        self.assertIn("повторю", out)

    def test_console_run_does_not_mark_as_sent(self):
        _c, out, sent = self.run_watch([page(gev())], "--once")
        self.assertIn("Shroff", out)
        self.assertEqual(sent, [])
        self.assertFalse(os.path.exists(watch.SEEN_FILE))
        self.assertEqual(len(self.run_watch([page(gev())], "--once", "--telegram")[2]), 1)

    def test_filters(self):
        main = gev("2", p1="Rira Kosaka", p2="Shiho Shibata", tour="W15 Antalya", qual=False)
        sent = self.run_watch([page(gev(), main)], "--once", "--telegram", "--qual")[2]
        self.assertNotIn("Kosaka", sent[0])
        with open(self.path("predictions.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerows([["match_day", "p1", "p2"], [TODAY.isoformat(), "Rira Kosaka", "Shiho Shibata"]])
        os.remove(watch.SEEN_FILE)
        sent = self.run_watch([page(gev(), main)], "--once", "--telegram", "--mine")[2]
        self.assertIn("Kosaka", sent[0])
        self.assertNotIn("Shroff", sent[0])

    def test_outage_reported_once_then_recovery_and_no_lost_match(self):
        down = [http_error("u", 503)] * (watch.FAILS_ALERT + 3)
        _c, _o, sent = self.run_watch([page(), *down, page(gev())], "--telegram")
        self.assertEqual([("не работает" in s, "Shroff" in s, "снова работает" in s) for s in sent],
                         [(True, False, False), (False, True, False), (False, False, True)])

    def test_broken_answers_do_not_stop_the_process(self):
        broken = [http.client.IncompleteRead(b"x"), b"\x1f\x8b" + b"\x00" * 20, gzip.compress(b"x" * 999)[:-9], ValueError("?")]
        code, out, sent = self.run_watch([*broken, page(gev())], "--telegram")
        self.assertEqual(code, 0, out)
        self.assertIn("Shroff", sent[-1])

    def test_one_bad_event_does_not_break_the_poll(self):
        _c, out, sent = self.run_watch([page({**gev("b"), "teams": 5}, gev(), gev())], "--once", "--telegram")
        self.assertEqual((len(sent), sent[0].count("🎾")), (1, 1))                 # повтор id — одне повідомлення
        self.assertIn("Shroff", sent[0])
        self.assertIn("событие b пропущено", out)

    def test_rate_limit_is_respected_and_reported_at_once(self):
        e = http_error("u", 429)
        e.headers = {"Retry-After": "7200"}
        _c, out, sent = self.run_watch([e], "--telegram")
        self.assertIn("повтор через 7200 с", out)
        self.assertEqual(len(sent), 1)

    def test_long_list_sent_in_parts_without_repeats(self):
        ms = [gev(str(i), p1=f"Anna Player{i}") for i in range(watch.BATCH + 2)]
        _c, _o, sent = self.run_watch([page(*ms)] * 2, "--telegram", ok=lambda n: n != 2)
        self.assertEqual([s.count("🎾") for s in sent], [watch.BATCH, 2, 2])

    def test_busy_journal_is_said_not_hidden(self):
        with mock.patch.object(watch._pred, "read", side_effect=PermissionError):
            sent = self.run_watch([page(gev())], "--once", "--telegram")[2]
            self.assertIn("не прочитан", sent[0])
            os.remove(watch.SEEN_FILE)
            self.assertEqual(self.run_watch([page(gev())], "--once", "--telegram", "--mine")[2], [])
        self.assertFalse(os.path.exists(watch.SEEN_FILE))

    def write_schedule(self, *pairs, text=None):
        items = [{"homePlayer": a, "awayPlayer": b, "date": TODAY.isoformat(), "tournament": "W15 Singapore"}
                 for a, b in pairs]
        with open(watch.SCHEDULE_FILE, "w", encoding="utf-8") as f:
            f.write(json.dumps(items) if text is None else text)

    def test_mine_takes_schedule_pairs_and_hints_name_link(self):
        self.write_schedule(("Sameeksha Shroff", "Pei Chi Lee"), ("Olena Yushchenko", "Shiho Shibata"))
        other = gev("2", p1="Olena Iushchenko", p2="Shiho Shibata")
        stranger = gev("3", p1="Rira Kosaka", p2="Anna Player")
        _c, out, sent = self.run_watch([page(gev(), other, stranger)], "--once", "--telegram", "--mine")
        self.assertEqual(sent[0].count("🎾"), 2)
        self.assertIn("В расписании бота, прогноза нет", sent[0])
        self.assertIn("Olena Yushchenko (в лайве Olena Iushchenko)", sent[0])
        self.assertNotIn("Kosaka", sent[0])
        self.assertNotIn("name-link", out)                                 # у розкладі не ім'я бази
        self.assertFalse(os.path.exists(self.path("name_links.csv")))      # рішення — лише за власником
        _c, _o, sent = self.run_watch([page(stranger)], "--once", "--telegram")
        self.assertIn("Нет в расписании бота", sent[0])

    def test_broken_schedule_with_mine_waits_for_next_poll(self):
        self.write_schedule(text="{bad")
        _c, out, sent = self.run_watch([page(gev())], "--once", "--telegram", "--mine")
        self.assertEqual(sent, [])
        self.assertIn("schedule.json не прочитан", out)
        self.assertFalse(os.path.exists(watch.SEEN_FILE))
        sent = self.run_watch([page(gev())], "--once", "--telegram")[2]
        self.assertIn("расписание не прочитано", sent[0])

    def test_busy_schedule_uses_last_read(self):
        self.write_schedule(("Sameeksha Shroff", "Pei Chi Lee"))
        watch._LAST_SCHEDULE.clear()
        first = watch._read_schedule()
        with mock.patch.object(watch, "journal_lock", side_effect=watch.LockTimeout("busy")):
            self.assertEqual(watch._read_schedule(), first)
            watch._LAST_SCHEDULE.clear()
            self.assertIsNone(watch._read_schedule())
        self.write_schedule(text='{"a": 1}')
        self.assertIsNone(watch._load_schedule())
        os.remove(watch.SCHEDULE_FILE)
        self.assertEqual(watch._load_schedule(), [])

    def test_old_and_broken_seen_records(self):
        old = (TODAY - datetime.timedelta(days=watch.SEEN_DAYS + 1)).isoformat()
        with open(watch.SEEN_FILE, "w", encoding="utf-8") as f:
            json.dump({"1": old, "2": TODAY.isoformat()}, f)
        self.assertEqual(watch.load_seen(TODAY), {"2": TODAY.isoformat()})
        with open(watch.SEEN_FILE, "w", encoding="utf-8") as f:
            f.write("[1, 2")
        self.assertEqual(watch.load_seen(TODAY), {})

    def test_telegram_not_configured_stops_at_start(self):
        code, _out, err = run_cli("watch", "--telegram")
        self.assertEqual(code, 1)
        self.assertIn("Telegram не настроен", err)

    def test_refusal_stops_watching(self):
        code, out, sent = self.run_watch([http_error("u", 403), page(gev())], "--telegram")
        self.assertEqual((code, len(self.net.calls), len(sent)), (1, 1, 1))
        self.assertIn("остановлено", out)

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


class Gamma(TmpCase):
    def test_event_to_match(self):
        m = watch.gamma_to_live(gev())
        self.assertEqual((m.id, m.p1, m.p2, m.tournament, m.qual), ("pm:1", "Sameeksha Shroff", "Pei Chi Lee", "W15 Singapore", True))
        start = datetime.datetime(2026, 12, 14, 15, 37, 31, tzinfo=datetime.timezone.utc).astimezone().strftime("%H:%M")
        self.assertEqual(m.start, start)
        self.assertFalse(watch.gamma_to_live(gev(qual=False)).qual)
        self.assertEqual(watch.gamma_to_live(gev(teams=False, p2="LARISSA BRIGIDO DOUEK")).p2, "LARISSA BRIGIDO DOUEK")
        self.assertEqual(watch.gamma_to_live(gev(start="?")).start, "")

    def test_only_women_singles_in_play(self):
        for kw in ({"live": False}, {"live": None}, {"tour": "M15 Fayetteville, AR"}, {"tour": "J300 Merida"},
                   {"p1": "Avdeeva J / Iatcenko P"}):
            self.assertIsNone(watch.gamma_to_live(gev(**kw)), kw)
        self.assertIsNone(watch.gamma_to_live({"id": "1", "title": "Will X retire?", "live": True}))
        self.assertIsNotNone(watch.gamma_to_live(gev(tour="W100 Dubai")))
        self.assertIsNone(watch.gamma_to_live(gev() | {"ended": True}))
        x = gev()
        x["eventMetadata"] = {"league": "itf"}                              # league не «W…» — турнір із title
        self.assertEqual(watch.gamma_to_live(x).tournament, "W15 Singapore")

    def test_url(self):
        now = datetime.datetime(2026, 12, 14, 12, tzinfo=datetime.timezone.utc)
        u = watch.gamma_url(200, now)
        for part in ("series_id=11634", "closed=false", "order=id&ascending=true", "limit=100", "offset=200",
                     "start_date_min=2026-12-11T12:00:00Z"):
            self.assertIn(part, u)

    def site(self, pages):
        it = iter(pages)

        def handler(url, _data, _headers):
            self.assertTrue(url.startswith(watch.GAMMA_URL), url)
            body = next(it, None)
            if body is None:
                raise KeyboardInterrupt
            if isinstance(body, Exception):
                raise body
            return body
        return handler

    def test_pages_and_format_errors(self):
        full = [gev(str(i), live=None) for i in range(watch.GAMMA_PAGE)]
        with FakeNet(self.site([full, [gev("x")]])) as net:
            self.assertEqual([m.id for m in watch.gamma_matches()], ["pm:x"])
        self.assertEqual(len(net.calls), 2)
        self.assertIn("offset=100", net.calls[1][0])
        with FakeNet(self.site([full] * watch.GAMMA_PAGES)) as net, mock.patch.object(watch, "_say") as say:
            watch.gamma_events()
        self.assertEqual(len(net.calls), watch.GAMMA_PAGES)
        self.assertIn("обрезаться", say.call_args[0][0])
        for bad in ({"error": "x"}, "<html>", [{"title": "a"}, {"title": "b"}, gev()]):
            with FakeNet(self.site([bad])), self.assertRaises(watch.WatchError):
                watch.gamma_events()

    def run_watch(self, pages, *args):
        sent = []

        def tg(text):
            sent.append(text)
            return True, ""
        with FakeNet(self.site(pages)), mock.patch.object(watch, "tg_send", tg), \
                mock.patch.object(watch, "_tg_conf", lambda: ("t", "c")):
            code, out, err = run_cli("watch", *args)
        return code, out + err, sent

    def test_reports_once_without_score(self):
        watch._LAST_SCHEDULE.clear()
        _c, out, sent = self.run_watch([[gev(), gev("2", live=False, p1="Rira Kosaka")]], "--once", "--telegram")
        self.assertEqual(len(sent), 1)
        self.assertIn("🎾 В лайве: Sameeksha Shroff — Pei Chi Lee", sent[0])
        self.assertIn("W15 Singapore · квалификация · начало ", sent[0])
        self.assertNotIn("Kosaka", sent[0])
        for gone in ("счёт", "betclic", "Начался", "Уже идёт"):                         # власнику важливий лише факт лайву
            self.assertNotIn(gone, sent[0])
        with open(watch.SEEN_FILE, encoding="utf-8") as f:
            self.assertEqual(list(json.load(f)), ["pm:1"])
        self.assertEqual(self.run_watch([[gev()]], "--once", "--telegram")[2], [])

    def test_refusal_and_no_connection(self):
        code, out, sent = self.run_watch([http_error("u", 403)], "--telegram")
        self.assertEqual(code, 1)
        self.assertIn("Polymarket отказал в доступе", sent[0])
        code, out, _s = self.run_watch([OSError("getaddrinfo failed")], "--once")
        self.assertEqual(code, 1)
        self.assertIn("нет связи с Polymarket (VPN включён?)", out)
        self.assertIn("Polymarket: HTTP 503", self.run_watch([http_error("u", 503)], "--once")[1])


if __name__ == "__main__":
    unittest.main()

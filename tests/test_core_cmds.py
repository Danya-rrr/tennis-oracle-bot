"""Core Engine наскрізно: card, core (розклад), журнал відбору, core-review, schedule, auto (з заглушкою Apify), recheck."""
import contextlib, csv, datetime, io, json, os, re, unittest
from unittest import mock

from helpers import COLS, FAV_A, FAV_B, ModelCase, future_iso, run_cli
from netfake import FakeNet
import test_integrations as TI
from itfbot import core_cmds
from itfbot.core.state import _me
from itfbot.util import start_from
from itfbot.journals.core_log import CORE_COLS, _bet_won, _read_core_log, _write_core_log

TODAY = datetime.date.today()


def sched_item(h, a, **kw):
    base = {"tour": "ITF Women", "tournament": "W15 Town0", "status": "scheduled", "homePlayer": h, "awayPlayer": a,
            "startTime": future_iso(), "isDoubles": False, "isQualification": False, "surface": "Hard"}
    base.update(kw)
    return base


class CoreBase(ModelCase):
    def setUp(self):
        for f in ("core_log.csv", "core_runs.csv", "positions.csv", "live_log.csv", "schedule.json", "odds.csv", "oddspapi_watch.json",
                  "odds_oddspapi.csv", "oddspapi_usage.json", ".apify_token", ".telegram_token", ".telegram_chat", "predictions.csv",
                  ".oddspapi_key", "oddspapi_fixtures.json"):
            if os.path.exists(self.path(f)):
                os.remove(self.path(f))

    def write_schedule(self, items, name="schedule.json"):
        p = self.path(name)
        json.dump(items, open(p, "w", encoding="utf-8"), ensure_ascii=False)
        return p

    def log(self):
        return _read_core_log()


class CardTests(CoreBase):
    def card(self, *extra, a=FAV_A, b=FAV_B):
        return run_cli("card", a, b, "--surface", "Hard", "--date", "2026-11-14", *extra)

    def test_card_with_odds_logs_one_row_with_correct_fields(self):
        code, out, err = self.card("--odds1", "9.5", "--odds2", "1.03", "--lines", "15.5=2.11 14.5=1.90", "--bankroll", "4500")
        self.assertEqual(code, 0, err)
        r, = self.log()
        self.assertEqual((r["p1"], r["p2"], r["fav"], r["dog"], r["surface"], r["match_day"]), (FAV_A, FAV_B, FAV_B, FAV_A, "Hard", "2026-11-14"))
        self.assertEqual(r["odds_fav"], "1.03")
        self.assertEqual(r["odds_dog"], "9.5")
        self.assertEqual(r["quotes"], "U15.5@2.11 U14.5@1.9")
        self.assertEqual((r["o15.5"], r["o14.5"]), ("2.11", "1.9"))
        for L in (13.5, 14.5, 15.5, 16.5, 17.5, 18.5):
            self.assertTrue(0 <= float(r[f"p{L:g}"]) <= 1)
        pb = (1 / 1.03) / (1 / 1.03 + 1 / 9.5)
        self.assertAlmostEqual(float(r["p_book"]), pb, places=3)
        self.assertEqual(list(r), CORE_COLS)

    def test_no_log_flag(self):
        self.card("--no-log")
        self.assertEqual(self.log(), [])

    def test_repeated_card_computes_odds_movement_from_first_record(self):
        self.card("--odds1", "9.5", "--odds2", "1.03")
        self.card("--odds1", "9.5", "--odds2", "1.10")
        r1, r2 = self.log()
        self.assertEqual(r2["odds_fav_open"], "1.03")
        self.assertEqual(r2["odds_move"], "+0.07")

    def test_input_validation(self):
        self.assertNotEqual(run_cli("card", FAV_A, FAV_B, "--date", "14.11.2026")[0], 0)
        code, _, err = self.card(a=FAV_A, b=FAV_A)
        self.assertNotEqual(code, 0)
        self.assertNotEqual(self.card("--lines", "15.5")[0], 0)
        self.assertNotEqual(self.card("--lines", "abc=2")[0], 0)

    def test_unknown_player_warns_and_manual_results_are_used(self):
        code, out, _ = self.card(b="Totally Unknown Person")
        self.assertIn("немає в базі", out)
        code, out, _ = run_cli("card", FAV_B, "Totally Unknown Person", "--date", "2026-11-14", "--results2", "6-1 6-2 / 6-0 6-1")
        self.assertIn("Додано вручну", out)
        self.assertEqual(self.log()[-1]["verdict"] in ("КАНДИДАТ", "СЛАБКИЙ", "НЕ ПРОЙШОВ", "ВИКЛЮЧЕНО", "КАНДИДАТ БЕЗ ЦІНИ", "СТАВКА", "КАНДИДАТ, ПЕРЕВІР СУПЕРНИЦЮ"), True)

    def test_card_with_oddspapi_flag_degrades_when_net_down(self):
        code, out, err = self.card("--oddspapi")
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.log()), 1)


class CoreScanTests(CoreBase):
    ITEMS = [sched_item("Blinkova A.", "Heddar H."),
             sched_item("Surname10 P.", "Surname20 P.", startTime=future_iso(hour=10, min_days=2)),
             sched_item("Blinkova A.", "Heddar H.", isDoubles=True),
             sched_item("Men One", "Men Two", tour="ITF Men", tournament="M15 X"),
             sched_item("Surname30 P.", "Surname31 P.", status="finished"),
             sched_item("", "Heddar H."),
             sched_item("Blinkova A.", "Blinkova A.")]

    def test_filters_counts_and_log_rows(self):
        p = self.write_schedule(self.ITEMS)
        code, out, err = run_cli("core", p, "--min-share", "0.5", "--min-score", "10")
        self.assertEqual(code, 0, err)
        head = re.search(r"розклад (\{.*\})", out).group(1)
        st = eval(head)
        self.assertEqual(st["усього"], 7)
        self.assertEqual(st["парні"], 1)
        self.assertEqual(st["не жіночі"], 1)
        self.assertEqual(st["не майбутні"], 1)
        rows = self.log()
        self.assertEqual(len(rows), 3)                                  # 2 нормальні + пара «одна й та сама» (ВИКЛЮЧЕНО)
        self.assertEqual(sum(1 for r in rows if r["verdict"] == "ВИКЛЮЧЕНО"), 1)
        run = list(csv.DictReader(open(self.path("core_runs.csv"), encoding="utf-8")))[0]
        self.assertEqual((run["found"], run["analyzed"]), ("7", "3"))

    def test_from_skips_earlier_matches_and_keeps_unknown_time(self):
        """--from: матч раніше межі не оцінюється і не пишеться в журнал; матч без часу старту оцінюється."""
        later = (datetime.date.today() + datetime.timedelta(days=3)).isoformat()
        p = self.write_schedule([sched_item("Blinkova A.", "Heddar H.", startTime=future_iso(hour=10, min_days=1)),
                                 sched_item("Surname10 P.", "Surname20 P.", startTime=future_iso(hour=10, min_days=4)),
                                 sched_item("Surname30 P.", "Surname31 P.", startTime="")])
        code, out, err = run_cli("core", p, "--from", later, "--min-share", "0.5", "--min-score", "10")
        self.assertEqual(code, 0, err)
        st = eval(re.search(r"розклад (\{.*\})", out).group(1))
        self.assertEqual(st["раніше --from"], 1)
        rows = self.log()
        self.assertEqual(len(rows), 2)                                  # день +4 і матч без часу оцінені
        self.assertEqual({r["p1"] for r in rows} & {"Anna Blinkova", "Hind Heddar"}, set())
        run = list(csv.DictReader(open(self.path("core_runs.csv"), encoding="utf-8")))[0]
        self.assertEqual((run["found"], run["analyzed"]), ("3", "2"))
        self.assertNotEqual(run_cli("core", p, "--from", "31.02")[0], 0)
        code, _, err = run_cli("core", p, "--from", "2020-01-01")        # давно минуле: межа нічого б не відсікла
        self.assertNotEqual(code, 0)
        self.assertIn("--from", err)

    def test_from_boundary_and_utc_start(self):
        """Старт рівно на межі лишається; межа — місцевий час, startTime — UTC."""
        start = future_iso(hour=10, min_days=2)
        ts = datetime.datetime.strptime(start, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc).timestamp()
        it = sched_item("Blinkova A.", "Heddar H.", startTime=start)
        local = datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
        self.assertFalse(core_cmds._before_from(it, mock.Mock(start_from=start_from(local))))
        self.assertTrue(core_cmds._before_from(it, mock.Mock(start_from=ts + 60)))
        self.assertFalse(core_cmds._before_from(it, mock.Mock(spec=[])))      # auto, research: без --from

    def test_schedule_missing_file(self):
        code, _, err = run_cli("core")
        self.assertNotEqual(code, 0)
        self.assertIn("розкладу", err)

    def test_candidates_sorted_priority_days_first(self):
        p = self.write_schedule([sched_item("Surname10 P.", "Surname20 P.", startTime=future_iso(weekday=5, hour=10)),     # субота
                                 sched_item("Blinkova A.", "Heddar H.", startTime=future_iso(weekday=6))])        # неділя
        code, out, _ = run_cli("core", p, "--min-share", "0.5", "--min-score", "0")
        self.assertEqual(code, 0)
        lines = [l for l in out.splitlines() if re.match(r"^\s*\d+\. ", l)]
        self.assertTrue(lines[0].lstrip().split(".", 1)[1].lstrip().startswith("★"), lines)

    def test_odds_file_applied_with_swapped_order(self):
        p = self.write_schedule([sched_item("Blinkova A.", "Heddar H.")])
        open(self.path("odds.csv"), "w", encoding="utf-8").write("p1,p2,odds1,odds2,u15.5,u16.5\nHeddar,Blinkova,1.10,7.0,2.0,1.7\n")
        run_cli("core", p, "--odds", self.path("odds.csv"), "--min-share", "0.5", "--min-score", "0")
        r, = self.log()
        self.assertEqual((r["odds_fav"], r["odds_dog"]), ("1.1", "7"))          # у файлі Heddar (фаворитка) першою: кефи не переплутані
        self.assertEqual(r["quotes"], "U15.5@2 U16.5@1.7")

    def test_bad_prices_never_reach_log(self) -> None:
        p = self.write_schedule([sched_item("Blinkova A.", "Heddar H.")])
        for bad in ("0", "1", "nan", "inf", "-inf"):
            with self.subTest(bad=bad):
                with open(self.path("odds.csv"), "w", encoding="utf-8-sig") as f:
                    f.write(f"p1,p2,u15.5\nHeddar,Blinkova,{bad}\n")
                self.assertNotEqual(run_cli("core", p, "--odds", self.path("odds.csv"))[0], 0)
                self.assertNotEqual(run_cli("card", FAV_A, FAV_B, "--lines", f"15.5={bad}")[0], 0)
        self.assertFalse(self.log())

    def test_csv_match_is_one_to_one(self) -> None:
        pair = core_cmds.Pair({"tournament": "W15 San Diego"}, "Smith A.", "Li X.", "Anna Smith", "Xia Li",
                              "ok", "ok", False, "", TODAY.toordinal(), None)
        row = dict(p1="Li X.", p2="Smith A.", odds1=4.5, odds2=1.1, date=TODAY.isoformat())
        self.assertEqual(core_cmds._csv_prices([pair], [row])[0].odds12, (1.1, 4.5))
        for bad in (dict(p1="Li Y."), dict(p2="Smith B."), dict(tournament="W15 San Antonio"),
                    dict(date="2001-01-01")):
            self.assertFalse(core_cmds._csv_prices([pair], [dict(row, **bad)]))
        for pairs, rows in (([pair, pair], [row]), ([pair], [row, row])):
            prices = core_cmds._csv_prices(pairs, rows)
            self.assertEqual(len(prices), len(pairs))
            for offer in prices.values():
                self.assertEqual((offer.odds12, offer.quoted, offer.src), (None, [], "amb"))

    def test_odds_file_missing(self):
        p = self.write_schedule([sched_item("Blinkova A.", "Heddar H.")])
        self.assertNotEqual(run_cli("core", p, "--odds", self.path("nope.csv"))[0], 0)

    @mock.patch("itfbot.integrations.telegram._reliable", lambda e, col: True)   # тут перевіряється доставка
    def test_busy_journals_do_not_stop_the_telegram_report(self):
        """Журнали довго тримає інша команда (LockTimeout): прогнози все одно йдуть у Telegram, попередження в консолі."""
        from unittest import mock
        from itfbot import config
        from itfbot.journals import core_log as core_log_mod
        from itfbot.journals import predictions as P
        from itfbot.util import file_lock
        p = self.write_schedule([sched_item("Blinkova A.", "Heddar H.")])
        open(self.path(".telegram_token"), "w").write("1:T")
        open(self.path(".telegram_chat"), "w").write("5")
        with mock.patch.object(config, "JOURNAL_LOCK_TIMEOUT_S", 0.2), file_lock(P.PRED_LOG + ".lock"), \
                file_lock(core_log_mod.CORE_LOG + ".lock"), FakeNet(lambda *a: {"ok": True}) as net:
            code, out, err = run_cli("core", p, "--min-share", "0.5", "--min-score", "0", "--telegram")
        self.assertEqual(code, 0, err)
        self.assertIn("predictions.csv не записано", out)
        self.assertIn("core_log.csv не записано", out)
        self.assertEqual(len(net.calls), 2)
        self.assertFalse(os.path.exists(P.PRED_LOG))

    @mock.patch("itfbot.integrations.telegram._reliable", lambda e, col: True)   # тут перевіряється доставка
    def test_telegram_flag_sends_summary_and_survives_failure(self):
        p = self.write_schedule([sched_item("Blinkova A.", "Heddar H.")])
        open(self.path(".telegram_token"), "w").write("1:T")
        open(self.path(".telegram_chat"), "w").write("5")
        with FakeNet(lambda *a: {"ok": True}) as net:
            code, out, _ = run_cli("core", p, "--min-share", "0.5", "--min-score", "0", "--telegram")
        self.assertEqual(code, 0)
        self.assertIn("✔", out)
        from urllib.parse import parse_qs
        msgs = [parse_qs(c[1].decode())["text"][0] for c in net.calls]
        self.assertEqual(len(msgs), 2)                                     # зведення дня + окреме повідомлення на матч (25.11.2026)
        head, one = msgs
        self.assertIn("ITF · прогнозы", head)                              # текст для чату — російською (рішення власника 24.11.2026)
        self.assertIn("Ставки делаешь только ты", head)
        self.assertNotIn("→", one)                                         # без мінімальних кефів (08.12.2026)
        self.assertNotIn("без поправки", one + head)                       # сиру «менше» у чат не надсилаємо
        for s in ("Победитель:", "Счёт по сетам:", "Всего геймов: "):       # компактно: по одному результату на ринок
            self.assertIn(s, one)
        self.assertRegex(one, r"\n➡️ (ГЛАВНЫЙ ВЫБОР: .+|Главного выбора нет)")
        self.assertNotIn("%", one)                                         # без відсотків (рішення власника 12.12.2026)
        self.assertRegex(one.splitlines()[0], r"^(🟢|🟡|🔵|🔴) \d+/100 · ")   # рейтинг надійності даних з кольором
        code, out, _ = run_cli("core", p, "--no-log", "--telegram")           # без мережі
        self.assertEqual(code, 0)
        self.assertIn("✘", out)

    def test_day_cap_warning_with_bankroll(self):
        items = [sched_item("Blinkova A.", "Heddar H.", startTime=future_iso(weekday=6))]
        p = self.write_schedule(items)
        open(self.path("odds.csv"), "w", encoding="utf-8").write("p1,p2,odds1,odds2,u18.5\nHeddar,Blinkova,1.1,7.0,3.5\n")
        code, out, _ = run_cli("core", p, "--odds", self.path("odds.csv"), "--bankroll", "100", "--min-share", "0.5", "--min-score", "0")
        self.assertEqual(code, 0)



class NameHintTests(CoreBase):
    """Ім'я без бази, схоже на гравчиню бази в іншій транслітерації (рішення власника 11.12.2026): бот показує кандидата
    і команду name-link до прогнозу, сам нічого не підставляє; після рішення other рядка немає."""
    ALT = "Anna Blinkowa"                                                 # FAV_A у базі — «Anna Blinkova»
    CMD = f'name-link "{ALT}" "{FAV_A}"'

    def setUp(self):
        super().setUp()
        if os.path.exists(self.path("name_links.csv")):
            os.remove(self.path("name_links.csv"))

    def reject(self):
        from itfbot import name_links
        name_links.append_link(self.ALT, FAV_A, "other")
        self.assertTrue(os.path.exists(self.path("name_links.csv")))      # пише в tmp-папку тесту, не в базу власника

    def card(self, a):
        code, out, err = run_cli("card", a, FAV_B, "--surface", "Hard", "--date", "2026-11-14", "--no-log")
        self.assertEqual(code, 0, err)
        return out

    def test_card_shows_candidate_and_command(self):
        out = self.card(self.ALT)
        self.assertIn(f"'{self.ALT}' немає в базі", out)
        self.assertIn(self.CMD, out)
        self.assertIn(self.CMD + " --other", out)
        self.assertIn("ПРОГНОЗ З ПОПРАВКОЮ", out)                          # оцінка йде як і раніше
        self.assertNotIn("name-link", self.card(FAV_A))
        self.reject()
        out = self.card(self.ALT)
        self.assertIn(f"'{self.ALT}' немає в базі", out)
        self.assertNotIn("name-link", out)

    def test_analyze_shows_candidate(self):
        code, out, err = run_cli("analyze", self.ALT, FAV_B, "--surface", "Hard")
        self.assertEqual(code, 0, err)
        self.assertIn(self.CMD, out)
        code, out, err = run_cli("analyze", self.ALT, FAV_B, "--surface", "Hard", "--json")
        self.assertEqual(code, 0, err)
        self.assertIn(self.CMD, json.loads(out)["name_hints"][0])
        code, out, err = run_cli("analyze", FAV_A, FAV_B, "--surface", "Hard")
        self.assertEqual(code, 0, err)
        self.assertNotIn("name-link", out)

    def scan(self, items, *extra):
        code, out, err = run_cli("core", self.write_schedule(items), "--min-share", "0.5", "--min-score", "0", *extra)
        self.assertEqual(code, 0, err)
        return out

    def test_core_block_once_per_name_before_predictions(self):
        items = [sched_item(self.ALT, "Hind Heddar"),
                 sched_item("Surname10 P.", self.ALT, startTime=future_iso(hour=11))]
        out = self.scan(items, "--no-log")
        self.assertIn("ІМЕНА ПІД ПИТАННЯМ: 1", out)
        self.assertEqual(out.count(self.CMD + ";"), 1)                     # одне ім'я — один рядок за запуск
        self.assertLess(out.index("ІМЕНА ПІД ПИТАННЯМ"), out.index("=== ПРОГНОЗИ"))
        self.assertNotIn("ІМЕНА ПІД ПИТАННЯМ", self.scan([sched_item("Blinkova A.", "Heddar H.")], "--no-log"))
        self.reject()
        out = self.scan(items, "--no-log")
        self.assertNotIn("ІМЕНА ПІД ПИТАННЯМ", out)
        self.assertNotIn("name-link", out)

    def test_core_telegram_summary_has_russian_hint(self):
        from urllib.parse import parse_qs
        open(self.path(".telegram_token"), "w").write("1:T")
        open(self.path(".telegram_chat"), "w").write("5")
        for items, want in (([sched_item(self.ALT, "Hind Heddar")], True),
                            ([sched_item("Blinkova A.", "Heddar H.")], False)):
            with FakeNet(lambda *a: {"ok": True}) as net:
                self.scan(items, "--no-log", "--telegram")
            head = parse_qs(net.calls[0][1].decode())["text"][0]
            self.assertEqual("Имена под вопросом: 1" in head, want)
            self.assertEqual(self.CMD in head, want)
            for msg in [parse_qs(c[1].decode())["text"][0] for c in net.calls[1:]]:
                self.assertNotIn("name-link", msg)                         # лише в зведенні, не в кожному матчі


class ScanOutputTests(unittest.TestCase):
    """Друк відбору без моделі: денна стеля і підказка команди card."""

    @staticmethod
    def captured(fn, *args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            fn(*args)
        return buf.getvalue()

    def test_day_cap_warning_text_per_day_over_cap(self):
        d = datetime.date(2026, 11, 15).toordinal()
        top = [{"day": d, "stake": 45.0}, {"day": d, "stake": 45.0}, {"day": d + 1, "stake": 60.0}, {"day": d + 1, "stake": None}]
        self.assertEqual(self.captured(core_cmds._print_day_cap, top, 1000.0),          # 60 zł — рівно стеля, не понад неї
                         "  ⚠ Порад на 15.11 набралось на 90 zł (9.0% банку). Денна стеля 6% = 60 zł: "
                         "бери найкращі або зменш кожну ставку в 1.5 раза.\n")
        for bankroll in (None, 0, 100000.0):
            self.assertEqual(self.captured(core_cmds._print_day_cap, top, bankroll), "", bankroll)

    def test_card_hint_uses_first_match_with_surface_and_qualification(self):
        first = {"n1": "Anna A", "n2": "Berta B", "surf": "Clay", "qual": True}
        second = {"n1": "Cora C", "n2": "Dina D", "surf": "", "qual": False}
        tail = ' --odds1 1.55 --odds2 2.40 --lines "15.5=2.11 14.5=1.90" --bankroll 4500\n'
        head = "\nЯк перевірити кеф: відкрий матч у букмекера і введи те, що бачиш, наприклад:\n"
        for top, call in (([first, second], 'card "Anna A" "Berta B" --surface Clay --qual'),
                          ([second, first], 'card "Cora C" "Dina D"')):
            self.assertEqual(self.captured(core_cmds._print_cards, top, None, 0), f"{head}  {_me()} {call}{tail}")
        self.assertEqual(self.captured(core_cmds._print_cards, [], None, 3), "")


class CoreScanOddsPapi(CoreBase):
    """core --oddspapi на заглушці мережі: список для recheck і вичерпаний бюджет запитів."""
    PAIRS = (("F1", "Hind Heddar", "Anna Blinkova", "Blinkova A.", "Heddar H."),
             ("F2", "PlayerKa10 Surname10", "PlayerUa20 Surname20", "Surname10 P.", "Surname20 P."))

    def setUp(self):
        super().setUp()
        for f in ("oddspapi_markets.json", "match_xref.jsonl"):
            if os.path.exists(self.path(f)):
                os.remove(self.path(f))
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("ODDSPAPI_KEY", None)
        with open(self.path(".oddspapi_key"), "w") as f:
            f.write("KEY")
        self.starts = [future_iso(hour=9), future_iso(hour=11)]

    def handler(self, url, *a):
        if "/markets" in url:
            return TI.OddsPapiParsing.CAT
        if "/fixtures" in url:
            return [{"fixtureId": fid, "participant1Name": p1, "participant2Name": p2, "categoryName": "ITF Women",
                     "tournamentName": "Town0", "startTime": start + "Z"}
                    for (fid, p1, p2, _h, _w), start in zip(self.PAIRS, self.starts)]
        price = TI.OddsPapiParsing.price
        return {"bookmakerOdds": {"superbet.pl": {"markets": {"500": {"outcomes": {"10": price(1.45), "11": price(2.10)}},
                                                              "121": {"outcomes": {"1": price(1.05), "2": price(8.0)}}}}}}

    def scan(self, count, *extra):
        items = [sched_item(h, w, startTime=start) for (_f, _p1, _p2, h, w), start in zip(self.PAIRS[:count], self.starts)]
        p = self.write_schedule(items)
        with FakeNet(self.handler) as net:
            code, out, err = run_cli("core", p, "--oddspapi", "--min-share", "0.5", "--min-score", "0", "--no-log", *extra)
        self.assertEqual(code, 0, err)
        with open(self.path("oddspapi_watch.json"), encoding="utf-8") as f:
            watch = json.load(f)
        return out, [c for c in net.calls if "/odds" in str(c[0])], watch

    def test_candidate_with_odds_is_saved_for_recheck(self):
        out, odds_calls, watch = self.scan(1)
        self.assertEqual(len(odds_calls), 1)
        self.assertEqual(list(watch), ["F1"])
        w = watch["F1"]
        self.assertEqual((w["fid"], w["h"], w["w"], w["n1"], w["n2"]), ("F1", "Blinkova A.", "Heddar H.", FAV_A, FAV_B))
        self.assertEqual((w["book"], w["lines"], w["swap"], w["t"], w["rechecked"]), ("superbet.pl", {"16.5": 2.1}, True, "W15 Town0", ""))
        self.assertTrue(w["checked"])
        start = datetime.datetime.fromisoformat(self.starts[0]).replace(tzinfo=datetime.timezone.utc)
        self.assertEqual(w["start"], start.timestamp())

    def test_preselection_for_paid_request_uses_tournament_level(self):
        real, seen = core_cmds.core_match, []

        def spy(*args, **kw):
            seen.append(args[14] if len(args) > 14 else kw.get("meta"))   # 14 = meta
            return real(*args, **kw)

        with mock.patch.object(core_cmds, "core_match", spy):
            self.scan(1)
        self.assertEqual(len(seen), 2)                                                  # передвідбір і підсумкова оцінка
        self.assertEqual([(m or {}).get("t") for m in seen], ["W15 Town0", "W15 Town0"])

    def test_exhausted_request_budget_marks_candidate_as_not_asked(self):
        out, odds_calls, watch = self.scan(2, "--oddspapi-max", "1")
        self.assertEqual(len(odds_calls), 1)                                           # другий кандидат платного запиту не отримує
        self.assertEqual(out.count("кефи: зараз не запитано (денний бюджет), recheck перевірить ближче до старту"), 1)
        self.assertIn("без кефів через денний бюджет: 1", out)
        self.assertEqual(sorted(watch), ["F1", "F2"])
        self.assertTrue(watch["F1"]["checked"])
        self.assertEqual((watch["F2"]["checked"], watch["F2"]["book"], watch["F2"]["lines"]), ("", "", {}))


class CoreReview(CoreBase):
    def test_empty_journal_exits(self):
        self.assertNotEqual(run_cli("core-review")[0], 0)

    def test_results_found_in_database_and_compared(self):
        run_cli("card", FAV_A, FAV_B, "--surface", "Hard", "--date", "2026-11-14", "--odds1", "9.5", "--odds2", "1.03", "--lines", "15.5=2.11")
        with open(self.path("data", "wta_matches_fs_20261114.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, COLS)
            w.writeheader()
            w.writerow({"tourney_id": "x", "tourney_name": "W15 X", "surface": "Hard", "tourney_level": "S", "tourney_date": "20261114",
                        "winner_name": FAV_B, "loser_name": FAV_A, "score": "6-1 6-2", "best_of": 3, "round": "R32"})
        code, out, err = run_cli("core-review")
        self.assertEqual(code, 0, err)
        self.assertIn("дописано: 1", out)
        r, = self.log()
        self.assertEqual((r["total_games"], r["fav_margin"], r["set1"]), ("15", "9", "6-1"))
        self.assertIn("фаворитка виграла", r["result"])
        self.assertIn("Матчів у журналі: 1 | з результатом: 1", out)
        code, out2, _ = run_cli("core-review")
        self.assertNotIn("дописано", out2)                                  # усе вже заповнено: повторний запуск нічого не чіпає
        self.assertEqual(len(self.log()), 1)
        self.assertEqual(self.log()[0]["total_games"], "15")

    def _base_match(self, day, w, l, score="6-1 6-2"):
        stamp = day.replace("-", "")
        path = self.path("data", f"wta_matches_fs_{stamp}.csv")
        with open(path, "w", newline="", encoding="utf-8") as f:
            wr = csv.DictWriter(f, COLS)
            wr.writeheader()
            wr.writerow({"tourney_id": "x", "tourney_name": "W15 X", "surface": "Hard", "tourney_level": "S", "tourney_date": stamp,
                         "winner_name": w, "loser_name": l, "score": score, "best_of": 3, "round": "R32"})
        self.addCleanup(os.remove, path)

    def test_rematch_a_week_later_is_not_taken_as_the_result(self):
        """Аудит 09.12.2026: окно ±7 дней брало первую встречу пары; теперь узкое окно и ближайший по дате матч."""
        run_cli("card", FAV_A, FAV_B, "--date", "2026-11-14")
        self._base_match("2026-11-21", FAV_B, FAV_A)
        code, out, _ = run_cli("core-review")
        self.assertEqual(code, 0)
        self.assertEqual(self.log()[0]["total_games"], "")
        self.assertIn("дописано: 0", out)
        self._base_match("2026-11-15", FAV_B, FAV_A, "6-4 6-4")        # встреча на следующий день ближе недельной
        run_cli("core-review")
        self.assertEqual(self.log()[0]["total_games"], "20")

    def test_core_review_finds_result_by_owner_link(self):
        """name-link (12.12.2026): рядок журналу під написанням контори отримує результат з бази, різниця — з боку
        фаворитки."""
        from itfbot import name_links
        self.addCleanup(lambda: os.path.exists(self.path("name_links.csv")) and os.remove(self.path("name_links.csv")))
        run_cli("card", FAV_A, FAV_B, "--date", "2026-11-14")
        with open(self.path("core_log.csv"), encoding="utf-8-sig", newline="") as f:
            text = f.read()
        with open(self.path("core_log.csv"), "w", encoding="utf-8", newline="") as f:
            f.write(text.replace(FAV_B, "Khind Kheddar"))
        self._base_match("2026-11-14", FAV_B, FAV_A, "6-0 6-3")
        name_links.append_link("Khind Kheddar", FAV_B, name_links.SAME)
        run_cli("core-review")
        r = self.log()[0]
        self.assertEqual((r["total_games"], r["fav_margin"]), ("15", "9"))
        run_cli("card", FAV_A, FAV_B, "--date", "2026-11-14")               # той самий матч і день, уже під іменем бази
        _code, out, _ = run_cli("core-review")
        self.assertEqual([(r["total_games"], r["fav_margin"]) for r in self.log()], [("15", "9")] * 2)
        self.assertIn("Матчів у журналі: 1 | з результатом: 1", out)               # два написання — один матч у звіті

    def test_retirement_marked(self):
        run_cli("card", FAV_A, FAV_B, "--date", "2026-11-14")
        with open(self.path("data", "wta_matches_fs_20261114.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, COLS)
            w.writeheader()
            w.writerow({"tourney_id": "x", "tourney_name": "W15 X", "surface": "Hard", "tourney_level": "S", "tourney_date": "20261114",
                        "winner_name": FAV_B, "loser_name": FAV_A, "score": "6-1 2-0 RET", "best_of": 3, "round": "R32"})
        run_cli("core-review")
        self.assertEqual(self.log()[0]["total_games"], "RET")

    def test_bot_bets_split_by_calibration_date(self):
        """Рішення власника 09.12.2026: з цього дня СТАВКА й edge — за P з поправкою; core-review не складає ROI порад
        до і після в одне число."""
        from itfbot.journals.core_log import _print_bot_bets
        row = lambda ts, total: {"run_ts": ts, "verdict": "СТАВКА", "best_kind": "U", "best_key": "16.5",
                                 "best_odds": "2.0", "total_games": total}
        done = [row("2026-12-01 08:00", "20"), row("2026-12-08 08:00", "20"), row("2026-12-09 08:00", "15"),
                {"run_ts": "2026-12-10 08:00", "verdict": "КАНДИДАТ", "best_odds": "", "total_games": "15"}]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            _print_bot_bets(done, 0.12)
        old, new = [x for x in buf.getvalue().splitlines() if x.startswith("Ставки за порадою бота")]
        self.assertIn("до 09.12.2026, правило за сирою P): 2 | влучань 0%", old)
        self.assertIn("з 09.12.2026, правило за P з поправкою): 1 | влучань 100%", new)
        self.assertIn("-100.0%", old)
        self.assertIn("+76.0%", new)

    def test_full_short_marks_other_markets_as_display_only(self):
        """«от» у 2:0 і форі (РАСКЛАД) — довідковий: ці ринки ставкою не стають (09.12.2026); текст — російською."""
        from itfbot.core.match import core_ctx, core_match
        from itfbot.integrations import telegram as TG
        ev = core_match(core_ctx(), FAV_B, FAV_A, "Hard", datetime.date.today().toordinal())
        txt = "\n".join(TG.full_short(ev, 0.12))
        self.assertIn("только показ: ставкой не становится", txt)
        self.assertIsNone(re.search("[іїєІЇЄ]", txt), txt)

    def test_links_with_position_journal(self):
        run_cli("card", FAV_A, FAV_B, "--date", "2026-11-14")
        run_cli("pos", FAV_A, FAV_B, "--market", "u15.5", "--odds", "2.0", "--stake", "10", "--date", "2026-11-14", "--result", "W")
        code, out, _ = run_cli("core-review")
        self.assertIn("Твої реальні ставки: 1", out)


class CoreLog(CoreBase):
    def test_column_mismatch_rewrites_with_current_columns(self):
        with open(self.path("core_log.csv"), "w", newline="", encoding="utf-8-sig") as f:
            f.write("run_ts,p1,p2,old_col\n2026-01-01 10:00,A,B,x\n")
        _write_core_log([{"run_ts": "2026-02-01 10:00", "p1": "C", "p2": "D"}], "a")
        rows = _read_core_log()
        self.assertEqual([r["p1"] for r in rows], ["A", "C"])
        self.assertEqual(list(rows[0]), CORE_COLS + ["old_col"])        # поточні колонки на місці, чужа — в кінці, а не стерта
        self.assertEqual([r["old_col"] for r in rows], ["x", ""])

    def add_columns(self, **cells):
        """Дописує в журнал чужі колонки (інша версія бота або колонка, додана руками) з однаковим значенням у кожному рядку."""
        rows = [dict(r, **cells) for r in _read_core_log()]
        with open(self.path("core_log.csv"), "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=CORE_COLS + list(cells))
            w.writeheader()
            w.writerows(rows)

    def test_append_and_rewrite_keep_columns_unknown_to_this_version(self):
        _write_core_log([{"p1": "A"}], "a")
        self.add_columns(note="ручна", u19="0.5")
        before = open(self.path("core_log.csv"), "rb").read()
        _write_core_log([{"p1": "B"}], "a")
        self.assertTrue(open(self.path("core_log.csv"), "rb").read().startswith(before))      # шапка вже підходить: лише дописано
        _write_core_log(_read_core_log(), "w")
        rows = _read_core_log()
        self.assertEqual(list(rows[0]), CORE_COLS + ["note", "u19"])
        self.assertEqual([(r["p1"], r["note"], r["u19"]) for r in rows], [("A", "ручна", "0.5"), ("B", "", "")])

    def test_append_new_column_from_rows_rewrites_header(self):
        _write_core_log([{"p1": "A"}], "a")
        _write_core_log([{"p1": "B", "note": "x"}], "a")
        rows = _read_core_log()
        self.assertEqual(list(rows[0]), CORE_COLS + ["note"])
        self.assertEqual([(r["p1"], r["note"]) for r in rows], [("A", ""), ("B", "x")])

    def test_card_and_core_review_keep_unknown_columns(self):
        run_cli("card", FAV_A, FAV_B, "--date", "2026-11-14")
        self.add_columns(note="ручна")
        self.assertEqual(run_cli("card", FAV_A, FAV_B, "--date", "2026-11-14")[0], 0)
        path = self.path("data", "wta_matches_fs_20261114.csv")
        self.addCleanup(os.remove, path)
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, COLS)
            w.writeheader()
            w.writerow({"tourney_id": "x", "tourney_name": "W15 X", "surface": "Hard", "tourney_level": "S", "tourney_date": "20261114",
                        "winner_name": FAV_B, "loser_name": FAV_A, "score": "6-1 6-2", "best_of": 3, "round": "R32"})
        code, out, err = run_cli("core-review")
        self.assertEqual(code, 0, err)
        self.assertEqual([(r["total_games"], r["note"]) for r in self.log()], [("15", "ручна"), ("15", "")])

    def test_bom_header_written_once(self):
        _write_core_log([{"p1": "A"}], "a")
        _write_core_log([{"p1": "B"}], "a")
        raw = open(self.path("core_log.csv"), "rb").read()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(raw.count(b"run_ts"), 1)
        self.assertEqual([r["p1"] for r in _read_core_log()], ["A", "B"])

    def test_bet_won(self):
        self.assertTrue(_bet_won({"best_kind": "U", "best_key": "15.5", "total_games": "14"}))
        self.assertFalse(_bet_won({"best_kind": "U", "best_key": "15.5", "total_games": "16"}))
        self.assertTrue(_bet_won({"best_kind": "H", "best_key": "8.5", "fav_margin": "9"}))
        self.assertFalse(_bet_won({"best_kind": "H", "best_key": "8.5", "fav_margin": "-2"}))
        self.assertTrue(_bet_won({"best_kind": "S", "best_key": "6-0", "set1": "6-0"}))
        self.assertIsNone(_bet_won({"best_kind": "S", "best_key": "6-0", "set1": ""}))
        self.assertIsNone(_bet_won({"best_kind": "U", "best_key": "15.5", "total_games": "RET"}))
        self.assertIsNone(_bet_won({"best_kind": "U", "best_key": "16", "total_games": "16"}))      # ціла лінія: повернення
        self.assertIsNone(_bet_won({}))


class AutoTests(CoreBase):
    """auto з підміненим Apify: результати -> імпорт -> (перебудова) -> розклад -> відбір."""

    def handler(self, url, data, headers):
        inp = json.loads(data.decode())
        if inp.get("matchStatus") == ["finished"]:
            return [{"isDoubles": False, "status": "finished", "winner": "home", "matchId": "auto-1", "score": "6-1 6-2", "homePlayer": "Heddar H.",
                     "awayPlayer": "Blinkova A.", "tour": "ITF Women", "tournament": "W15 Town0", "date": "2026-11-13", "surface": "Hard"}]
        return [sched_item("Blinkova A.", "Heddar H.")]

    def test_no_token_stops_with_instruction(self):
        code, _, err = run_cli("auto", "--no-results")
        self.assertNotEqual(code, 0)
        self.assertIn("токен", err)

    def test_auto_no_results_uses_schedule_and_costs(self):
        open(self.path(".apify_token"), "w").write("tok")
        with FakeNet(self.handler) as net:
            code, out, err = run_cli("auto", "--no-results", "--min-share", "0.5", "--min-score", "0")
        self.assertEqual(code, 0, err)
        self.assertEqual(len(net.calls), 1)
        body = json.loads(net.calls[0][1].decode())
        self.assertEqual(body["matchStatus"], ["scheduled"])
        self.assertEqual(json.load(open(self.path("schedule.json"), encoding="utf-8"))[0]["homePlayer"], "Blinkova A.")
        self.assertIn("Витрачено на Apify цього разу ≈ $0.01", out)            # 0.002 + 0.004 * 1
        self.assertEqual(len(self.log()), 1)

    def test_auto_apify_calls_carry_spend_cap(self):
        """T-002: кожен run-sync результатів і розкладу має стелю maxTotalChargeUsd = (старт + матч × max-results) × запас."""
        from urllib.parse import parse_qs, urlparse
        from itfbot.integrations.apify import apify_cap
        self.assertEqual(apify_cap(400), 1.77)                                    # (0.002 + 0.004 × 400) × 1.10 = 1.762, вгору
        self.assertEqual(apify_cap(100), 0.45)
        for n in range(0, 1001):                                                  # рев'ю T-002: стеля не нижча за ціну запиту
            self.assertGreaterEqual(apify_cap(n), 0.002 + 0.004 * n, n)
        self.assertEqual(apify_cap(0), 0.01)
        open(self.path(".apify_token"), "w").write("tok")
        from unittest import mock
        with FakeNet(self.handler) as net, mock.patch("itfbot.auto.import_flashscore_cmd", lambda a: 0):   # базу класу не міняємо
            code, out, err = run_cli("auto", "--max-results", "100", "--min-share", "0.5", "--min-score", "0")
        self.assertEqual(code, 0, err)
        self.assertEqual(len(net.calls), 2)                                       # результати + розклад
        for url, _data, _h in net.calls:
            self.assertIn("run-sync-get-dataset-items", url)
            self.assertEqual(parse_qs(urlparse(url).query)["maxTotalChargeUsd"], ["0.45"])
        self.assertIn("(стеля запиту результатів/розкладу $0.45)", out)

    def test_auto_imports_results_rebuilds_model_once(self):
        open(self.path(".apify_token"), "w").write("tok")
        with FakeNet(self.handler) as net:
            code, out, err = run_cli("auto", "--min-share", "0.5", "--min-score", "0")
        self.assertEqual(code, 0, err)
        self.assertIn("2/3 Перебудова моделі", out)
        self.assertEqual(out.count("Модель збережена"), 1)
        self.assertEqual(len(net.calls), 2)
        self.assertTrue(any("_fs_" in os.path.basename(f) for f in os.listdir(self.path("data"))))

    def test_auto_failure_is_reported_to_telegram(self):
        open(self.path(".apify_token"), "w").write("tok")
        open(self.path(".telegram_token"), "w").write("1:T")
        open(self.path(".telegram_chat"), "w").write("5")
        import urllib.error

        def h(url, data, headers):
            if "telegram" in url:
                return {"ok": True}
            raise urllib.error.URLError("down")
        with FakeNet(h) as net:
            code, out, err = run_cli("auto", "--no-results", "--telegram")
        self.assertNotEqual(code, 0)
        tg = [c for c in net.calls if "telegram" in c[0]]
        self.assertEqual(len(tg), 1)
        from urllib.parse import parse_qs
        self.assertIn("остановился", parse_qs(tg[0][1].decode("utf-8"))["text"][0])


class RecheckTests(CoreBase):
    def test_nothing_to_check(self):
        code, out, err = run_cli("recheck")
        self.assertEqual(code, 0, err)


if __name__ == "__main__":
    unittest.main()

"""Ранок у два кроки (рішення власника 08.12.2026): auto --prepare (список пар без прогнозів) і forecast (ручні матчі ->
build за потреби -> прогнози по schedule.json). Мережа підроблена (netfake), build і платні виклики підмінені."""
import csv, datetime, glob, json, os, re, time, unittest, urllib.parse
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

from helpers import FAV_A, FAV_B, ModelCase, run_cli
from netfake import FakeNet
from test_auto_research import JOURNALS, SCHEDULE, AutoResearchBase
from itfbot import auto, research
from itfbot.core.state import NoCore
from itfbot.integrations.flashscore import FS_HEADER

TODAY = datetime.date.today()
OTHER = "PlayerFa5 Surname5"                     # гравчиня синтетичної бази (helpers.make_rows, i=5)


def ago(days: int) -> str:
    return (TODAY - datetime.timedelta(days=days)).isoformat()


def read_sheet(path: str) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def write_junior(path: str, rows: list[list]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(FS_HEADER)
        w.writerows(rows)


# ---------- auto --prepare ----------
class Prepare(AutoResearchBase):
    def setUp(self):
        super().setUp()
        for f in glob.glob(self.path("data", "junior", "*.csv")):
            os.remove(f)
        self.calls_seen: list[str] = []

    def run_prepare(self, *argv, **kw):
        kw.setdefault("prepare_list", mock.Mock(side_effect=self._prep_spy(research.prepare_list)))
        spy = kw.pop("prepare_list")
        with mock.patch.object(research, "prepare_list", spy):
            return self.run_auto("--prepare", *argv, **kw)

    def _prep_spy(self, real):
        def call(*a, **k):
            self.log.append("list")
            return real(*a, **k)
        return call

    def test_steps_without_scan_journals_or_oddspapi(self):
        self.telegram_on()
        code, out, err, m = self.run_prepare("--telegram", imported=3)
        self.assertEqual(code, 0, err + out)
        self.assertEqual(self.log, ["import", "build", "list", "sheet", "template"])   # без core_scan
        m["scan"].assert_not_called()
        m["sol_fill"].assert_not_called()
        for j in JOURNALS:
            self.assertFalse(os.path.exists(self.path(j)), j)
        urls = [u for u, _d, _h in self.net.calls]
        self.assertFalse([u for u in urls if "oddspapi" in u.lower()], urls)
        self.assertEqual(len([u for u in urls if "run-sync-get-dataset-items" in u]), 2)   # результати + розклад
        self.assertTrue(os.path.exists(self.path("schedule.json")))
        self.assertTrue(os.path.exists(self.path("research_add.csv")))
        self.assertTrue(os.path.exists(self.path("research_add_junior.csv")))
        self.assertIn("Без --fill-usd платного добору немає: лише список пар.", out)

    def test_sheet_has_both_players_and_new_columns(self):
        code, out, err, _m = self.run_prepare()
        self.assertEqual(code, 0, err + out)
        rows = read_sheet(self.path("research.csv"))
        self.assertEqual(list(rows[0]), research.SHEET_COLS)
        by = {r["player"]: r for r in rows}
        self.assertEqual((by[FAV_B]["role"], by[FAV_A]["role"]), ("сильная", "слабая"))
        self.assertLessEqual({FAV_A, FAV_B, "Newgirl Z."}, set(by))       # обидві гравчині кожної пари, а не лише з пробілами
        self.assertEqual(len(rows), len(by))                              # рядок на гравчиню
        self.assertEqual(by[FAV_B]["db_name"], FAV_B)
        self.assertEqual(by[FAV_A]["junior_hint"], "")                   # багато дорослих матчів
        self.assertEqual(by[FAV_A]["junior_n"], "0")
        self.assertEqual((by["Newgirl Z."]["junior_hint"], by["Newgirl Z."]["matches_in_db"]), ("1", "0"))

    def test_telegram_text(self):
        self.telegram_on()
        write_junior(self.path("data", "junior", "wta_junior_x.csv"),
                     [[ago(400).replace("-", ""), "J300 X", "J300", "Hard", FAV_A, "Kid Q", "6-1 6-2", 3, "", "", "R32", ""]])
        code, out, err, _m = self.run_prepare("--telegram")
        self.assertEqual(code, 0, err + out)
        texts = [t for t in self.sent() if t.startswith("🗒 ITF · пары на ")]
        self.assertEqual(len(texts), 1, self.sent())
        text = texts[0]
        lines = text.split("\n")
        self.assertRegex(lines[0], r"^🗒 ITF · пары на (Пн|Вт|Ср|Чт|Пт|Сб|Вс) \d\d\.\d\d: [1-9]\d*$")
        self.assertRegex(text, rf"\n  {FAV_B} — \d+ м\., посл\. \d\d\.\d\d(\.\d\d)?\n")
        self.assertIn(f"  {FAV_A} — ", text)
        self.assertRegex(text, rf"  {FAV_A} — \d+ м\., посл\. [\d.]+ \(юниорских внесено: 1\)")
        self.assertIn("  Newgirl Z. — нет в базе 🎓? (юниорских внесено: 0)", text)
        self.assertIn("Впиши матчи в research_add.csv (WTA — с колонкой level), юниорские — в research_add_junior.csv.",
                      text)
        self.assertRegex(lines[-1], r"^Потом: .*itf_bot\.py forecast --oddspapi --telegram$")
        self.assertNotIn("SECRET", "".join(self.sent()))
        self.assertFalse([t for t in self.sent() if "прогнозы на" in t])
        self.assertIn("Гравчинь у списку:", out)                         # консоль: той самий список докладніше

    def test_paid_fill_by_list_then_build(self):
        code, out, err, m = self.run_prepare("--fill-usd", "1", imported=3, filled=2)
        self.assertEqual(code, 0, err + out)
        self.assertEqual(self.log, ["import", "build", "list", "fill", "build", "list", "sheet", "template"])
        names, token, budget = m["sol_fill"].call_args.args
        self.assertIn("Newgirl Z.", names)
        self.assertEqual((token, budget), ("tok-SECRET-123456", 1.0))
        m["fill_pick"].assert_not_called()
        m["scan"].assert_not_called()
        self.assertIn("Витрачено на Apify цього разу ≈ $0.17", out)

    def test_no_new_matches_no_build(self):
        code, out, err, _m = self.run_prepare("--fill-usd", "1")
        self.assertEqual(code, 0, err + out)
        self.assertEqual(self.log, ["import", "list", "fill", "list", "sheet", "template"])

    def test_failures_do_not_stop(self):
        self.telegram_on()
        code, out, err, _m = self.run_prepare("--telegram", prepare_list=mock.Mock(side_effect=RuntimeError("boom")))
        self.assertEqual(code, 0, err + out)
        self.assertIn("Список пар не составлен (RuntimeError: boom)", out)
        self.assertTrue([t for t in self.sent() if "Список пар не составлен" in t])
        code, out, err, _m = self.run_prepare("--telegram", sheet=mock.Mock(side_effect=PermissionError("busy")))
        self.assertEqual(code, 0, err + out)
        self.assertIn("research.csv не записан (открыт в Excel?)", self.sent()[-1])
        self.assertTrue(self.sent()[-1].startswith("🗒 ITF · пары на "))

    def test_unusable_model_is_rebuilt(self):
        real, calls = research.prepare_list, []

        def old_once(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                raise NoCore()
            return real(*a, **k)
        code, out, err, m = self.run_prepare(prepare_list=mock.Mock(side_effect=old_once))
        self.assertEqual(code, 0, err + out)
        m["build"].assert_called_once()
        self.assertEqual(len(calls), 2)

    def test_incompatible_flags(self):
        self.telegram_on()
        for extra in (("--research",), ("--oddspapi",)):
            self.log.clear()
            code, out, err, _m = self.run_prepare("--telegram", *extra)
            self.assertNotEqual(code, 0, extra)
            self.assertIn("--prepare несумісний з --research і --oddspapi", err)
            self.assertEqual(self.log, [])
            self.assertEqual(self.net.calls, [])                          # ні Apify, ні Telegram

    def test_selection_threshold_and_order(self):
        from itfbot.core.match import core_ctx
        ctx = core_ctx()
        items = [dict(SCHEDULE[1], startTime=SCHEDULE[1]["startTime"].replace("T09", "T15")),
                 dict(SCHEDULE[0], startTime=SCHEDULE[0]["startTime"].replace("T09", "T08"))]
        res = research.prepare_list(items, ctx=ctx, min_share=0.5, min_score=0)
        self.assertEqual([rp.players[0].name for rp in res.pairs][-1], FAV_B)          # пізніший матч — останній
        shares = [rp.ev["share"] for rp in res.pairs]
        self.assertTrue(all(s >= 0.5 for s in shares), shares)
        self.assertEqual(research.prepare_list(items, ctx=ctx, min_share=0.999).pairs, [])
        for rp in res.pairs:
            self.assertFalse(rp.players[0].weak)
            self.assertTrue(rp.players[1].weak)


class PrepareText(unittest.TestCase):
    """Текст без моделі: формат рядків, тезки, час для сьогоднішніх матчів."""
    def ev(self, day, hhmm="12:00", qual=False, t="W15 Monastir"):
        d = datetime.date.fromordinal(day)
        when = f"{('Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Нд')[d.weekday()]} {d:%d.%m} {hhmm}"
        return {"day": day, "qual": qual, "meta": {"when": when, "t": t, "ts": None}}

    def test_lines(self):
        today = datetime.date(2026, 12, 8).toordinal()                   # вівторок
        P = research.Player
        strong = P("Ivanova A.", "Anna Ivanova", False, 34, today - 3, (), "")
        weak = P("Petrova B.", "Bella Petrova", True, 3, today - 18, ("few",), "x", junior_hint=True)
        amb = P("Li X.", "Li X.", True, 0, 0, ("amb",), "", (("Xin Li", 40), ("Xue Li", 2)))
        other = P("Old C.", "Cara Old", False, 50, datetime.date(2025, 3, 1).toordinal(), ("stale",), "", junior_n=2)
        res = research.Research([research.ResearchPair(self.ev(today, qual=True), "", (strong, weak)),
                                 research.ResearchPair(self.ev(today + 1, "09:30", t="W35 Sharm"), "", (other, amb))],
                                {}, 2, {}, [])
        self.assertEqual(research.prepare_text(res, today).split("\n")[:7], [
            "🗒 ITF · пары на Вт 08.12 и Ср 09.12: 2",
            "12:00 W15 Monastir · квал",
            "  Ivanova A. — 34 м., посл. 05.12",
            "  Petrova B. — 3 м., посл. 20.11 🎓? (юниорских внесено: 0)",
            "Ср 09.12 09:30 W35 Sharm",
            "  Old C. — 50 м., посл. 01.03.25 (юниорских внесено: 2)",
            "  Li X. — тезки в базе: Xin Li (40), Xue Li (2)",
        ])
        empty = research.prepare_text(research.Research([], {}, 0, {}, []), today)
        self.assertTrue(empty.startswith("🗒 ITF · пары на Вт 08.12: 0\nПар «сильная — слабая» в расписании нет."))

    def test_rows_one_per_player_with_role(self):
        P = research.Player
        a, b = P("A A.", "Ann A", False, 30, 1, (), ""), P("B B.", "B B.", True, 0, 0, ("none",), "немає в базі",
                                                            junior_hint=True)
        ev = {"fav": "Ann A", "dog": "B B.", "meta": {"t": "W15 X", "when": "w"}, "score": 70.0, "verdict": "КАНДИДАТ"}
        rows = research.prepare_rows(research.Research([research.ResearchPair(ev, "", (a, b)),
                                                        research.ResearchPair(ev, "", (a, b))], {}, 2, {}, []))
        self.assertEqual(len(rows), 2)
        self.assertEqual([len(r) for r in rows], [len(research.SHEET_COLS)] * 2)
        self.assertEqual([r[-4:-1] for r in rows], [["сильная", "", 0], ["слабая", "1", 0]])
        self.assertEqual([r[-1] for r in rows], ["", 1])                  # priority: лише в кого є пробіл
        self.assertEqual(rows[1][1], "")                                  # немає в базі — db_name порожнє


# ---------- forecast ----------
class Forecast(ModelCase):
    def setUp(self):
        for pat in (*JOURNALS, "research*.csv", "schedule.json", "*.lock", ".telegram_*", "data/*_fs_manual_*",
                    "data/.fs_seen", "data/junior/*.csv", "oddspapi*.json"):
            for f in glob.glob(self.path(*pat.split("/"))):
                os.remove(f)
        later = time.time() + 5                                           # model.json новіша за всі data/*.csv
        os.utime(self.path("model.json"), (later, later))
        with open(self.path("schedule.json"), "w", encoding="utf-8") as f:
            json.dump(SCHEDULE, f)
        self.log: list[str] = []
        self.net: FakeNet

    def handler(self, url, data, headers):
        if "telegram" in url:
            return {"ok": True}
        raise AssertionError(url)

    def telegram_on(self):
        for name, text in ((".telegram_token", "1:T"), (".telegram_chat", "5")):
            with open(self.path(name), "w", encoding="utf-8") as f:
                f.write(text)

    def sent(self):
        return [urllib.parse.parse_qs(d.decode())["text"][0] for u, d, _h in self.net.calls if "sendMessage" in u]

    def add_file(self, name, rows):
        with open(self.path(name), "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(research.ADD_COLS + research.ADD_OPTIONAL)
            w.writerows(rows)

    def spy(self, tag, real=None):
        def call(*a, **k):
            self.log.append(tag)
            return real(*a, **k) if real else True
        return mock.Mock(side_effect=call)

    def run_forecast(self, *argv):
        with ExitStack() as stack, FakeNet(self.handler) as net:
            self.net = net
            build = self.spy("build")
            stack.enter_context(mock.patch.object(auto, "build_or_skip", build))
            stack.enter_context(mock.patch.object(auto, "build", self.spy("build-core")))
            stack.enter_context(mock.patch.object(auto, "core_scan_cmd", self.spy("scan", auto.core_scan_cmd)))
            code, out, err = run_cli("forecast", "--min-share", "0.5", "--min-score", "0", *argv)
        return code, out, err, build

    def manual(self):
        return glob.glob(self.path("data", "wta_matches_fs_manual_*.csv"))

    def test_without_files_only_scan(self):
        self.telegram_on()
        code, out, err, build = self.run_forecast("--telegram")
        self.assertEqual(code, 0, err + out)
        self.assertEqual(self.log, ["scan"])
        build.assert_not_called()
        self.assertIn("research_add.csv: немає, пропускаю.", out)
        self.assertTrue(os.path.exists(self.path("predictions.csv")))
        self.assertTrue([t for t in self.sent() if "прогнозы на" in t])
        self.assertFalse(self.manual())

    def test_import_then_build_then_scan_and_repeat_does_not_double(self):
        self.add_file("research_add.csv", [[ago(2), "W15 Town0", "Hard", FAV_B, OTHER, "6-1 6-2", "R32", "", "", ""]])
        code, out, err, build = self.run_forecast()
        self.assertEqual(code, 0, err + out)
        self.assertEqual(self.log, ["build", "scan"])
        self.assertIn("Додано матчів: 1", out)
        files = self.manual()
        self.assertEqual(len(files), 1)
        # Одного нового mtime більше недостатньо. Справжня збірка на тестовій базі має врахувати доданий CSV.
        for name in ("model.json", "dq.json"):
            path = Path(self.path(name))
            self.addCleanup(path.write_bytes, path.read_bytes())
        self.assertTrue(auto._data_newer_than_model())
        auto.build(64.0, 0.75)
        self.assertFalse(auto._data_newer_than_model())
        self.log.clear()
        code, out, err, build = self.run_forecast()
        self.assertEqual(code, 0, err + out)
        self.assertEqual(self.log, ["scan"])                             # нічого нового: без build
        self.assertIn("Нових матчів немає", out)
        self.assertEqual(self.manual(), files)
        with open(self.path("research_add.csv"), encoding="utf-8-sig") as f:
            self.assertIn(OTHER, f.read())                                # файл власника не чиститься

    def test_data_newer_than_model_rebuilds(self):
        with open(self.path("data", "wta_matches_fs_manual_old.csv"), "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow(FS_HEADER)
        earlier = time.time() - 100                                       # імпорт без build: data/*.csv новіший
        os.utime(self.path("model.json"), (earlier, earlier))
        code, out, err, build = self.run_forecast()
        self.assertEqual(code, 0, err + out)
        self.assertEqual(self.log, ["build", "scan"])

    def test_junior_file_needs_no_build(self):
        self.add_file("research_add_junior.csv",
                      [[ago(30), "J300 Offenbach", "Hard", FAV_A, "Kid Juniorova", "6-3 6-4", "R32", "", "", "J300"]])
        code, out, err, _b = self.run_forecast()
        self.assertEqual(code, 0, err + out)
        self.assertEqual(self.log, ["scan"])
        self.assertEqual(len(glob.glob(self.path("data", "junior", "*.csv"))), 1)

    def test_error_in_file_stops_and_writes_nothing(self):
        self.telegram_on()
        self.add_file("research_add.csv", [[ago(2), "W15 Town0", "Hard", FAV_B, OTHER, "6-1 6-2", "R32", "", "", ""],
                                           ["2026-13-40", "W15 Town0", "Hard", FAV_B, OTHER, "6-1", "R32", "", "", ""]])
        code, out, err, build = self.run_forecast("--telegram")
        self.assertNotEqual(code, 0)
        self.assertIn("помилки, нічого не записано", err)
        self.assertEqual(self.log, [])
        self.assertFalse(self.manual())
        for j in JOURNALS:
            self.assertFalse(os.path.exists(self.path(j)), j)
        msg, = self.sent()
        self.assertTrue(msg.startswith("ITF bot: запуск forecast остановился.\n"), msg)
        self.assertIn("рядок 3", msg)

    def test_error_in_junior_file_stops_before_predictions(self):
        self.add_file("research_add_junior.csv",
                      [[ago(30), "J300 X", "Hard", "Kid One", "Kid Two", "6-3 6-4", "R32", "", "", ""]])
        code, out, err, _b = self.run_forecast()
        self.assertNotEqual(code, 0)
        self.assertIn("жодної гравчині з бази", err)
        self.assertEqual(self.log, [])
        self.assertFalse(os.path.exists(self.path("predictions.csv")))

    def test_missing_schedule(self):
        os.remove(self.path("schedule.json"))
        self.add_file("research_add.csv", [[ago(2), "W15 Town0", "Hard", FAV_B, OTHER, "6-1 6-2", "R32", "", "", ""]])
        code, out, err, _b = self.run_forecast()
        self.assertNotEqual(code, 0)
        self.assertRegex(err, r"Нет расписания schedule\.json: сначала .*auto --prepare")
        self.assertEqual(self.log, [])
        self.assertFalse(self.manual())

    def test_explicit_missing_file_is_an_error(self):
        code, out, err, _b = self.run_forecast("--add", self.path("nope.csv"))
        self.assertNotEqual(code, 0)
        self.assertTrue(re.search(r"Нет файла .*nope\.csv", err), err)


if __name__ == "__main__":
    unittest.main()

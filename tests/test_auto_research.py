"""auto --research: порядок кроків, прохід 1 без журналів і платних викликів, відмови, незмінність auto без прапорця.
Мережа підроблена (netfake), build, sol_fill та імпорт результатів підмінені: синтетичну базу класу не змінюємо."""
import glob, json, os, unittest, urllib.parse
from contextlib import ExitStack
from unittest import mock

from helpers import FAV_A, FAV_B, ModelCase, future_iso, run_cli
from netfake import FakeNet, http_error
from itfbot import auto, research
from itfbot.integrations import apify
from itfbot.config import FILL_MIN_SHARE, FILL_STALE_DAYS
from itfbot.core.state import NoCore, NoPrior

SCHEDULE = [{"tour": "ITF Women", "tournament": "W15 Town0", "surface": "Hard", "status": "scheduled",
             "homePlayer": h, "awayPlayer": w, "startTime": future_iso()}
            for h, w in (("Newgirl Z.", FAV_B), (FAV_A, FAV_B), ("Other Q.", "Nobody Q."))]
RESULT = {"matchId": "x", "status": "finished", "winner": "home", "score": "6-1, 6-2", "homePlayer": "Aa A.",
          "awayPlayer": "Bb B.", "date": "2026-11-12", "tournament": "W15 Town0"}           # імпорт у цих тестах підмінено
JOURNALS = ("predictions.csv", "core_log.csv", "core_runs.csv")


class AutoResearchBase(ModelCase):
    def setUp(self):
        for pat in (*JOURNALS, "research*.csv", "schedule.json", ".telegram_*", ".apify_token", "data/fs_raw_*",
                    "data/.sol_players.json", "data/sol_*", "data/.cp_last_run",
                    "odds_history.csv", "*.lock"):
            for f in glob.glob(self.path(*pat.split("/"))):
                os.remove(f)
        self.write(".apify_token", "tok-SECRET-123456")
        self.log: list[str] = []
        self.seen_at_fill: dict = {}
        self.net: FakeNet

    def write(self, name, text):
        with open(self.path(name), "w", encoding="utf-8") as f:
            f.write(text)

    def telegram_on(self):
        self.write(".telegram_token", "1:T")
        self.write(".telegram_chat", "5")

    def handler(self, url, data, headers):
        if "telegram" in url:
            return {"ok": True}
        if "run-sync-get-dataset-items" in url:
            status = json.loads(data)["matchStatus"]
            return SCHEDULE if status == ["scheduled"] else [RESULT]
        raise AssertionError(url)

    def sent(self):
        return [urllib.parse.parse_qs(d.decode())["text"][0] for u, d, _h in self.net.calls if "sendMessage" in u]

    def spy(self, tag, real=None, result=None, error=None):
        def call(*a, **k):
            self.log.append(tag)
            if error is not None:
                raise error
            return real(*a, **k) if real else result
        return mock.Mock(side_effect=call)

    def run_auto(self, *argv, imported=0, filled=0, **override):
        """-> (код, вивід, помилки, моки). override: ім'я мока -> свій мок."""
        def fill(*a, **k):
            self.log.append("fill")
            self.seen_at_fill = {"journals": [j for j in JOURNALS if os.path.exists(self.path(j))],
                                 "calls": [u for u, _d, _h in self.net.calls]}
            return filled, 0.15

        mocks = {
            "import": (auto, "import_flashscore_cmd", self.spy("import", result=imported)),
            "build_or_skip": (auto, "build_or_skip", self.spy("build", result=True)),
            "build": (auto, "build", self.spy("build-core")),
            "sol_fill": (auto, "sol_fill", mock.Mock(side_effect=fill)),
            "fill_pick": (auto, "_fill_pick", self.spy("old-pick", result=(["Old P."], 0.15))),
            "scan": (auto, "core_scan_cmd", self.spy("scan", real=auto.core_scan_cmd)),
            "assess": (research, "assess_schedule", self.spy("assess", real=research.assess_schedule)),
            "sheet": (research, "write_sheet", self.spy("sheet", real=research.write_sheet)),
            "template": (research, "ensure_template", self.spy("template", real=research.ensure_template)),
        }
        used = {}
        with ExitStack() as stack, FakeNet(self.handler) as net:
            self.net = net
            for key, (mod, attr, m) in mocks.items():
                used[key] = override.get(key, m)
                stack.enter_context(mock.patch.object(mod, attr, used[key]))
            code, out, err = run_cli("auto", "--min-share", "0.5", "--min-score", "0", *argv)
        return code, out, err, used


class Order(AutoResearchBase):
    def test_new_results_build_before_first_pass_and_again_after_fill(self):
        code, out, err, m = self.run_auto("--research", "--fill-usd", "1", imported=3, filled=2)
        self.assertEqual(code, 0, err + out)
        self.assertEqual(self.log,
                         ["import", "build", "assess", "fill", "build", "scan", "assess", "sheet", "template"])
        m["fill_pick"].assert_not_called()
        names, token, budget = m["sol_fill"].call_args.args
        self.assertIn("Newgirl Z.", names)
        self.assertEqual((token, budget), ("tok-SECRET-123456", 1.0))
        self.assertIn("Витрачено на Apify цього разу ≈ $0.17", out)          # результати + розклад + добір 0.15

    def test_no_new_matches_means_no_build(self):
        code, out, err, _m = self.run_auto("--research", "--fill-usd", "1")
        self.assertEqual(code, 0, err + out)
        self.assertEqual(self.log, ["import", "assess", "fill", "scan", "assess", "sheet", "template"])

    def test_one_build_when_only_one_source_adds(self):
        self.run_auto("--research", "--fill-usd", "1", imported=3)
        self.assertEqual(self.log.count("build"), 1)
        self.log.clear()
        self.run_auto("--research", "--fill-usd", "1", filled=2)
        self.assertEqual(self.log, ["import", "assess", "fill", "build", "scan", "assess", "sheet", "template"])

    def test_first_pass_writes_no_journals_and_sends_nothing(self):
        self.telegram_on()
        code, out, err, _m = self.run_auto("--research", "--fill-usd", "1", "--telegram", "--oddspapi")
        self.assertEqual(code, 0, err + out)
        self.assertEqual(self.seen_at_fill["journals"], [])
        self.assertTrue(all("run-sync-get-dataset-items" in u for u in self.seen_at_fill["calls"]),
                        self.seen_at_fill["calls"])                        # лише результати й розклад Apify
        self.assertTrue(os.path.exists(self.path("predictions.csv")))
        with open(self.path("core_runs.csv"), encoding="utf-8") as f:
            self.assertEqual(len(f.read().strip().splitlines()), 2)        # шапка і один запуск: тільки прохід 2

    def test_without_fill_usd_nothing_paid_but_two_passes_and_sheet(self):
        code, out, err, m = self.run_auto("--research")
        self.assertEqual(code, 0, err + out)
        m["sol_fill"].assert_not_called()
        m["fill_pick"].assert_not_called()
        self.assertEqual(self.log, ["import", "assess", "scan", "assess", "sheet", "template"])
        self.assertEqual(len(self.net.calls), 2)
        self.assertIn("Без --fill-usd платного добору немає", out)
        self.assertTrue(os.path.exists(self.path("research.csv")))
        self.assertTrue(os.path.exists(self.path("research_add.csv")))

    def test_ignored_fill_options_are_reported_only_if_given(self):
        code, out, err, _m = self.run_auto("--research", "--fill-usd", "1")
        self.assertNotIn("не діють", out)
        for extra in (("--fill-min-share", "0.7"), ("--fill-stale-days", "0")):
            code, out, err, m = self.run_auto("--research", "--fill-usd", "1", *extra)
            self.assertEqual(code, 0, err + out)
            self.assertIn("--fill-min-share і --fill-stale-days не діють", out)
            m["fill_pick"].assert_not_called()


class Telegram(AutoResearchBase):
    def test_one_short_line_after_predictions(self):
        self.telegram_on()
        code, out, err, _m = self.run_auto("--research", "--telegram")
        self.assertEqual(code, 0, err + out)
        texts = self.sent()
        gap = [t for t in texts if "пробелы в данных" in t]
        self.assertEqual(gap, [texts[-1]])
        self.assertRegex(gap[0],
                         r"^ITF bot: пробелы в данных остались у игроков: [1-9]\d*\. Список — в research\.csv\.$")

    def test_no_gaps_no_line(self):
        self.telegram_on()
        code, out, err, _m = self.run_auto("--research", "--telegram", sheet=mock.Mock(return_value=0))
        self.assertIn("пробелы в данных", self.sent()[-1])                   # пробіли рахуються з оцінки, не з запису
        with mock.patch.object(research, "paid_gaps_left", lambda res: 0):   # лише hole чи без пробілів
            code, out, err, _m = self.run_auto("--research", "--telegram")
        self.assertEqual(code, 0, err + out)
        self.assertTrue(self.sent())
        self.assertFalse([t for t in self.sent() if "пробелы в данных" in t])

    def test_changed_apify_format_goes_to_chat(self):
        """Формат живої відповіді Apify змінився (поля перейменовано): попередження в консоль і в Telegram, запуск іде далі."""
        self.telegram_on()
        with mock.patch(f"{__name__}.RESULT", {"id": "x", "home": "Aa A.", "away": "Bb B."}):
            code, out, err, _m = self.run_auto("--telegram")
        self.assertEqual(code, 0, err + out)
        want = "⚠ Apify, результаты: в большинстве из 1 записей нет полей status, winner, score, homePlayer"
        self.assertIn(want, out)
        self.assertTrue([t for t in self.sent() if want in t], self.sent())


class Failures(AutoResearchBase):
    def assert_delivered(self, code, out, err):
        self.assertEqual(code, 0, err + out)
        self.assertTrue(os.path.exists(self.path("predictions.csv")))
        self.assertTrue([t for t in self.sent() if "прогнозы на" in t], self.sent())

    def test_apify_fill_failure(self):
        self.telegram_on()
        for error in (SystemExit("Apify відповів помилкою 402 tok-SECRET-123456"), OSError("disk tok-SECRET-123456")):
            code, out, err, m = self.run_auto("--research", "--fill-usd", "1", "--telegram",
                                              sol_fill=mock.Mock(side_effect=error))
            self.assert_delivered(code, out, err)
            self.assertIn("Подтягивание игроков не удалось", out)
            self.assertTrue(any("Подтягивание игроков не удалось" in t for t in self.sent()))
            self.assertNotIn("SECRET", out + "".join(self.sent()))
            m["build_or_skip"].assert_not_called()

    def test_busy_sheet(self):
        self.telegram_on()
        code, out, err, _m = self.run_auto("--research", "--telegram",
                                           sheet=mock.Mock(side_effect=PermissionError("busy")))
        self.assert_delivered(code, out, err)
        self.assertIn("research.csv не записан (открыт в Excel?)", out)
        self.assertIn("research.csv не обновлён (открыт в Excel?)", self.sent()[-1])

    def test_template_failure(self):
        self.telegram_on()
        code, out, err, _m = self.run_auto("--research", "--telegram", template=mock.Mock(side_effect=OSError("ro")))
        self.assert_delivered(code, out, err)
        self.assertIn("Шаблон research_add.csv не создан", out)
        self.assertIn("Список — в research.csv", self.sent()[-1])

    def test_failed_build_after_results_and_after_fill(self):
        self.telegram_on()
        for error in (SystemExit("Немає даних"), MemoryError()):
            self.log.clear()
            code, out, err, _m = self.run_auto("--research", "--fill-usd", "1", "--telegram", imported=1, filled=1,
                                               build_or_skip=self.spy("build", error=error))
            self.assert_delivered(code, out, err)
            self.assertEqual(self.log.count("build"), 2)
            self.assertIn("Модель не перестроилась", out)
            self.assertTrue(any("Модель не перестроилась" in t for t in self.sent()))

    def test_first_pass_failure_skips_fill_only(self):
        self.telegram_on()
        real, calls = research.assess_schedule, []

        def flaky(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("boom")
            return real(*a, **k)
        code, out, err, m = self.run_auto("--research", "--fill-usd", "1", "--telegram",
                                          assess=mock.Mock(side_effect=flaky))
        self.assert_delivered(code, out, err)
        m["sol_fill"].assert_not_called()
        self.assertIn("Первый проход не удался", out)
        self.assertEqual(len(calls), 2)

    def test_second_assessment_failure(self):
        self.telegram_on()
        real, calls = research.assess_schedule, []

        def flaky(*a, **k):
            calls.append(1)
            if len(calls) == 2:
                raise SystemExit("model.json пошкоджено")
            return real(*a, **k)
        code, out, err, m = self.run_auto("--research", "--telegram", assess=mock.Mock(side_effect=flaky))
        self.assert_delivered(code, out, err)
        self.assertIn("research.csv не обновлён: повторная оценка не удалась", out)
        m["sheet"].assert_not_called()

    def test_old_model_is_rebuilt_in_first_pass(self):
        real, calls = research.assess_schedule, []

        def old_once(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                raise NoCore()
            return real(*a, **k)
        code, out, err, m = self.run_auto("--research", "--fill-usd", "1", assess=mock.Mock(side_effect=old_once))
        self.assertEqual(code, 0, err + out)
        m["build"].assert_called_once()
        m["sol_fill"].assert_called_once()
        self.assertEqual(self.log, ["import", "build-core", "fill", "scan", "sheet", "template"])


class UnusableModelWithoutResearch(AutoResearchBase):
    def test_model_is_rebuilt_before_picking_players_even_with_no_build(self):
        for extra in ((), ("--no-build",)):
            self.log.clear()
            calls = []

            def pick(*a, **k):
                self.log.append("old-pick")
                calls.append(1)
                if len(calls) == 1:
                    raise NoPrior("У model.json немає пріора малознаної слабкої.")
                return ["Old P."], 0.15
            code, out, err, m = self.run_auto("--fill-usd", "1", *extra, imported=3, fill_pick=mock.Mock(side_effect=pick))
            self.assertEqual(code, 0, err + out)
            self.assertIn("немає пріора", out)
            self.assertEqual(self.log, ["import", "old-pick", "build-core", "old-pick", "fill", "scan"])


class PaidRunFailures(AutoResearchBase):
    """Справжній apify.sol_fill на заглушці мережі: падає не він увесь, а крок після запуску платного актора."""
    ITEM = {"status": "finished", "format": "SINGLES", "sets": [[6, 1], [6, 2]], "winner": 1, "player1": "Newgirl Z.",
            "player2": "Heddar H.", "gender": "WOMEN", "tournament": "W15 Foo", "startTime": "2026-11-12T10:00:00",
            "matchId": "sol-r1"}

    def setUp(self):
        super().setUp()
        self.telegram_on()
        self.usage: object = 0.03
        self.post_error: int | None = None
        self.items_error: int | None = None

    def handler(self, url, data, headers):
        if "/runs" in url and "sports-odds-lab" in url:
            if self.post_error:
                raise http_error(url, self.post_error, "x" * 400)
            return {"data": {"id": "r1", "status": "SUCCEEDED", "defaultDatasetId": "d1",
                             "usageTotalUsd": self.usage}}
        if "datasets/d1/items" in url:
            if self.items_error:
                raise http_error(url, self.items_error, "gone")
            return [self.ITEM]
        return super().handler(url, data, headers)

    def run_paid(self):
        code, out, err, _m = self.run_auto("--research", "--fill-usd", "1", "--telegram", sol_fill=apify.sol_fill)
        self.assertEqual(code, 0, err + out)
        self.assertTrue(os.path.exists(self.path("predictions.csv")))
        note, = [t for t in self.sent() if "Подтягивание игроков не удалось" in t]
        for text in (out, note):
            self.assertIn("Платный запуск Apify мог состояться и деньги списаны", text)
            self.assertIn("console.apify.com -> Runs", text)
            self.assertNotIn("SECRET", text)
        self.assertIn("Витрати на Apify цього разу НЕВІДОМІ", out)
        self.assertNotIn("Витрачено на Apify цього разу", out)
        self.assertTrue([t for t in self.sent() if "прогнозы на" in t])
        return note

    def cached(self):
        return apify._sol_cache()

    def test_step_after_paid_run_fails(self):
        for target, error in (("_sol_save_odds", PermissionError("excel " + "y" * 200)),
                              ("import_flashscore_cmd", SystemExit("model.json пошкоджено " + "y" * 200))):
            self.setUp()
            with mock.patch.object(apify, target, mock.Mock(side_effect=error)):
                note = self.run_paid()
            saved, = glob.glob(self.path("data", "sol_fs_*.json"))
            command = f"import-flashscore data/{os.path.basename(saved)} , потім build"
            self.assertIn(command, note)
            self.assertIn("y" * 200, note)                                  # причину не обрізано
            self.assertIn("data/sol_raw_", note)
            self.assertIn("Newgirl Z.", self.cached())                      # вдруге платити не запропонує

    def test_ambiguous_start_warning_is_not_cut(self):
        self.post_error = 500
        note = self.run_paid()
        self.assertIn(apify._AMBIGUOUS_RUN.strip(), note)
        self.assertEqual(self.cached(), {})
        self.assertEqual(len([u for u, _d, _h in self.net.calls if "sports-odds-lab" in u]), 1)

    def test_items_download_fails_after_start(self):
        self.items_error = 404
        self.assertIn("Apify відповів помилкою 404", self.run_paid())
        self.assertEqual(self.cached(), {})

    def test_not_system_exit_after_start_names_error_type(self):
        self.usage = "n/a"                                                  # float() падає вже після запуску
        self.assertIn("Причина: ValueError: ", self.run_paid())
        self.assertEqual(self.cached(), {})

    def test_failure_before_launch_does_not_claim_payment(self):
        with mock.patch.object(research, "fill_list", mock.Mock(side_effect=ValueError("bad cache"))):
            code, out, err, _m = self.run_auto("--research", "--fill-usd", "1", "--telegram", sol_fill=apify.sol_fill)
        self.assertEqual(code, 0, err + out)
        self.assertIn("Подтягивание игроков не запускалось", out)
        self.assertNotIn("деньги списаны", out)
        self.assertIn("Витрачено на Apify цього разу ≈", out)
        self.assertFalse([u for u, _d, _h in self.net.calls if "sports-odds-lab" in u])

    def test_success_with_real_sol_fill_reports_exact_cost(self):
        with mock.patch.object(apify, "import_flashscore_cmd", mock.Mock(return_value=0)):
            code, out, err, _m = self.run_auto("--research", "--fill-usd", "1", sol_fill=apify.sol_fill)
        self.assertEqual(code, 0, err + out)
        self.assertIn("Витрачено на Apify цього разу ≈ $0.05", out)        # результати + 3 матчі розкладу + 0.03
        self.assertIn("Newgirl Z.", self.cached())


class WithoutFlag(AutoResearchBase):
    def test_old_flow_untouched(self):
        self.telegram_on()
        code, out, err, m = self.run_auto("--fill-usd", "1", "--telegram", imported=3, filled=2)
        self.assertEqual(code, 0, err + out)
        self.assertEqual(self.log, ["import", "old-pick", "fill", "build", "scan"])
        self.assertEqual(m["fill_pick"].call_args.kwargs, {"min_share": FILL_MIN_SHARE, "stale_days": FILL_STALE_DAYS})
        self.assertNotIn("Прохід 1", out)
        self.assertFalse(glob.glob(self.path("research*.csv")))
        self.assertFalse([t for t in self.sent() if "пробелы в данных" in t])

    def test_explicit_fill_options_still_apply(self):
        _c, _o, _e, m = self.run_auto("--fill-usd", "1", "--fill-min-share", "0.7", "--fill-stale-days", "0")
        self.assertEqual(m["fill_pick"].call_args.kwargs, {"min_share": 0.7, "stale_days": 0})

    def test_failed_build_still_stops_the_run(self):
        code, out, err, m = self.run_auto(imported=1, build_or_skip=mock.Mock(side_effect=SystemExit("Немає даних")))
        self.assertNotEqual(code, 0)
        m["scan"].assert_not_called()


if __name__ == "__main__":
    unittest.main()

"""T-003: журнали (predictions.csv, positions.csv, core_log.csv) переписуються під блокуванням файлу: cron і ручна команда
не затирають зміни одне одного."""
import argparse, os, subprocess, sys, textwrap, time, unittest
from unittest import mock

from helpers import TmpCase
from itfbot import auto, config, util
from itfbot.journals import core_log, positions
from itfbot.journals import predictions as P

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class LockWiring(TmpCase):
    def blocked(self, path, fn):
        """Поки блокування path утримує інший власник, fn не починає роботу, а за тайм-аутом зупиняється."""
        with mock.patch.object(config, "JOURNAL_LOCK_TIMEOUT_S", 0.2), util.file_lock(path + ".lock"):
            with self.assertRaises(util.LockTimeout):
                fn()

    def test_every_journal_transaction_takes_the_lock(self):
        self.blocked(P.PRED_LOG, lambda: P.record([]))
        self.blocked(P.PRED_LOG, lambda: P.fill_results([]))
        self.blocked(P.PRED_LOG, lambda: P.pred_review_cmd(None))
        self.blocked(P.PRED_LOG, lambda: auto._review_yesterday(None, []))
        self.blocked(positions.POS_FILE, lambda: positions.pos_cmd(None))
        self.blocked(positions.POS_FILE, lambda: positions.pos_result_cmd(None))
        self.blocked(core_log.CORE_LOG, lambda: core_log.core_log([]))
        self.blocked(core_log.CORE_LOG, lambda: core_log.core_review_cmd(None))

    def test_pred_review_sends_telegram_without_holding_the_lock(self):
        from itfbot.integrations import telegram
        seen = []

        def fake_send(txt):
            with util.file_lock(P.PRED_LOG + ".lock", 0.2):                   # інший процес міг би взяти журнал
                seen.append(txt)
            return True, "ok"
        with open(P.PRED_LOG, "w", encoding="utf-8") as f:
            f.write(",".join(P.COLS) + "\n" + ",".join(["2030-01-01", "", "", "", "", "Anna Alpha", "Bella Beta"]
                                                     + [""] * (len(P.COLS) - 7)) + "\n")
        from unittest import mock
        with mock.patch.object(telegram, "tg_send", fake_send):
            P.pred_review_cmd(argparse.Namespace(telegram=True, day="2029-12-31", all=True))
        self.assertEqual(len(seen), 1)

    def test_nested_use_in_one_process_does_not_deadlock(self):
        with mock.patch.object(config, "JOURNAL_LOCK_TIMEOUT_S", 0.2):
            with util.journal_lock(P.PRED_LOG):
                self.assertEqual(P.fill_results([]), ([], 0, 0))          # fill_results бере те саме блокування
                with util.journal_lock(P.PRED_LOG):
                    pass
            with util.journal_lock(P.PRED_LOG):                           # після виходу блокування вільне
                pass

    def test_lock_is_released_after_an_error(self):
        with self.assertRaises(RuntimeError), util.journal_lock(P.PRED_LOG):
            raise RuntimeError("x")
        with mock.patch.object(config, "JOURNAL_LOCK_TIMEOUT_S", 0.2), util.journal_lock(P.PRED_LOG):
            pass


WRITER = textwrap.dedent('''
    import datetime, os, sys, time
    sys.path.insert(0, sys.argv[1])
    from itfbot.journals import predictions as P
    P.PRED_LOG, base, n, go = sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), sys.argv[5]
    open(go + str(base), "w").close()          # готовий: пакет імпортовано
    while not os.path.exists(go):
        time.sleep(0.01)
    d0 = datetime.date(2030, 1, 1).toordinal()
    for i in range(n):
        lines = [(L, 0.6, 0.5, 2.0) for L in (13.5, 14.5, 15.5, 16.5, 17.5, 18.5)]
        ev = {"day": d0 + base + i, "meta": {"when": "", "t": "W15 Town", "ts": None}, "mk": {"pw": 0.9, "mean": 15.0},
              "n1": "Anna Alpha", "n2": "Bella Beta", "fav": "Bella Beta", "dog": "Anna Alpha", "verdict": "x", "score": 70.0,
              "conf": "", "share": 0.7, "surf": "Hard", "qual": False, "lines": lines, "bets": []}
        P.record([ev], now=datetime.datetime(2029, 12, 31, 8, 0))
''')


class ConcurrentWriters(TmpCase):
    def test_two_processes_lose_no_rows(self):
        script, go, n = self.path("writer.py"), self.path("go"), 25
        with open(script, "w", encoding="utf-8") as f:
            f.write(WRITER)
        procs = [subprocess.Popen([sys.executable, script, ROOT, P.PRED_LOG, str(base), str(n), go],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) for base in (0, 1000)]
        t0 = time.time()                                  # чекаємо, поки обидва процеси імпортують пакет, і стартуємо разом
        while not all(os.path.exists(go + str(b)) for b in (0, 1000)) and time.time() - t0 < 120:
            time.sleep(0.05)
        open(go, "w").close()
        for p in procs:
            out, err = p.communicate(timeout=180)
            self.assertEqual(p.returncode, 0, err.decode("utf-8", "replace")[-2000:])
        self.assertEqual(len(P.read()), 2 * n)


if __name__ == "__main__":
    unittest.main()

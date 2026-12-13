"""OddsPapi без запитів: розбір ринків контори, формат odds_oddspapi.csv, ключ, доба фікстури, клас сітки.

Усі дані ШТУЧНІ (тестові): вигадані гравчині, кефи й ключі.
"""
import calendar, csv, datetime, os, time, unittest
from unittest import mock

from helpers import TmpCase
from itfbot import scope as S
from itfbot.integrations import oddspapi as OP


# ---------- _op_book_full ----------
class OpBookFull(unittest.TestCase):
    @staticmethod
    def px(p):
        return {"players": {"0": {"price": p, "active": True}}}

    def books(self, under, over):
        return {"b": {"markets": {"1": {"outcomes": {"u": self.px(under), "o": self.px(over)}}}}}

    def test_over_returned(self):
        mk = {"1": {"fam": "tot", "line": 16.5, "under": "u", "other": "o", "guessed": False}}
        under, ml, over = OP._op_book_full(mk, self.books(1.8, 2.0), "b")
        self.assertEqual((under, ml, over), ({16.5: 1.8}, None, {16.5: 2.0}))
        self.assertIsNone(OP._op_book_full(mk, {}, "b"))


# ---------- журнал кефів ----------
class OddsLogCsv(TmpCase):
    NEW = OP.OP_LOG_COLS

    def write(self, path, header, rows):
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(header)
            for r in rows:
                w.writerow(r)

    def test_reference_only_price_is_logged_without_becoming_a_decision(self) -> None:
        mk = {"1": {"fam": "tot", "line": 16.5, "under": "u", "other": "o", "guessed": False}}
        op = {"left": 1, "asked": 0, "mk": mk, "books": ["superbet.pl"], "found": 0, "low": 0}
        fx = {"id": "test", "p1": "Ann A", "p2": "Bea B", "day": 739000}
        odds = {"bookmakers": {"pinnacle": OpBookFull().books(1.9, 2.0)["b"]}}
        with mock.patch.object(OP, "_op_get", return_value=odds):
            g = OP._op_board(op, fx, False)
        self.assertEqual((g["quoted"], g["book"], g["odds12"], op["found"]), ([], "", None, 0))
        self.assertIn(16.5, g["fair"])
        self.assertFalse(os.path.exists(OP.OP_LOG))
        with open(OP.OP_REFS_LOG, encoding="utf-8") as fh:
            row, = csv.DictReader(fh)
        self.assertEqual((row["book"], row["under_lines"], row["over_lines"]), ("pinnacle", "16.5@1.9", "16.5@2"))

    def test_log_header_upgraded_in_place_old_rows_kept(self):
        log = self.path("log.csv")
        self.write(log, self.NEW[:9], [["2026-01-05 10:00", "f0", "2026-01-05", "Ann A", "Bea B", "superbet.pl", "1.5", "2.6", "16.5@1.8"]])
        g = {"fix": {"id": "f1", "day": datetime.date(2026, 1, 5).toordinal(), "p1": "Ann A", "p2": "Bea B", "ts": calendar.timegm(time.strptime("2026-01-05T11:00:00", "%Y-%m-%dT%H:%M:%S")),
                     "draw": "UNKNOWN"},
             "book": "superbet.pl", "ml_raw": (1.5, 2.6), "all": {16.5: 1.8}, "over": {16.5: 2.0}, "others": {},
             "rows": {"superbet.pl": ({16.5: 1.8}, (1.5, 2.6), {16.5: 2.0}), "efortuna.pl": ({19.5: 1.7}, (1.5, 2.6), {19.5: 2.1})},
             "refs": {"pinnacle": ({16.5: 1.75}, (1.45, 2.8), {16.5: 2.1})}}
        with mock.patch.object(OP, "OP_LOG", log):
            OP._op_log(g)
        with open(log, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(list(rows[0].keys()), self.NEW)
        self.assertEqual(rows[0]["fixture"], "f0")
        self.assertIn(rows[0]["start_utc"], (None, ""))        # у старого рядка нових колонок немає
        self.assertEqual([r["book"] for r in rows[1:]], ["superbet.pl", "efortuna.pl", "pinnacle"])
        main, ref = rows[1], rows[3]
        self.assertEqual((main["under_lines"], main["over_lines"], main["start_utc"], main["draw"]), ("16.5@1.8", "16.5@2", "2026-01-05T11:00:00Z", "UNKNOWN"))
        self.assertRegex(main["ts"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual((ref["odds1"], ref["under_lines"]), ("1.45", "16.5@1.75"))

    def test_foreign_header_file_is_moved_aside_not_destroyed(self):
        log = self.path("log2.csv")
        self.write(log, ["a", "b"], [["1", "2"]])
        with mock.patch.object(OP, "OP_LOG", log):
            self.assertTrue(OP._op_log_header())
        self.assertFalse(os.path.exists(log))
        self.assertTrue(any(n.startswith("log2.csv.") and n.endswith(".bak") for n in os.listdir(self.tmp)))


# ---------- ключ і доба ----------
class SecretsAndDay(TmpCase):
    def test_key_file_encodings(self):
        crlf = chr(13) + chr(10)
        for raw in (("TESTKEY-123" + crlf).encode("utf-16"), bytes([0xEF, 0xBB, 0xBF]) + ("TESTKEY-123" + crlf).encode("ascii"), b"TESTKEY-123", b'"TESTKEY-123"'):
            with open(self.path("k"), "wb") as f:
                f.write(raw)
            with mock.patch.object(OP, "OP_KEY_FILE", self.path("k")), mock.patch.dict(os.environ, {"ODDSPAPI_KEY": ""}):
                self.assertEqual(OP._op_key(), "TESTKEY-123")

    def test_fixture_day_is_utc(self):
        self.assertEqual(datetime.date.fromordinal(OP._op_day({"startTime": "2030-03-17T23:30:00.000Z"})).isoformat(), "2030-03-17")
        self.assertEqual(datetime.date.fromordinal(OP._op_day({"startTime": "2030-03-17T23:30:00+02:00"})).isoformat(), "2030-03-17")
        self.assertEqual(datetime.date.fromordinal(OP._op_day({"startTime": "2030-03-18T00:30:00+02:00"})).isoformat(), "2030-03-17")


# ---------- клас сітки ----------
class DrawClass(unittest.TestCase):
    def test_classification_is_positive_only(self):
        self.assertEqual(S.classify_draw(None, "Brisbane", "ITF Women")[0], "UNKNOWN")               # відсутність ознаки ≠ основна сітка
        self.assertEqual(S.classify_draw(None, "W35 Brisbane Qualification")[0], "QUALIFYING")
        self.assertEqual(S.classify_draw(None, "Qualifying")[0], "QUALIFYING")
        self.assertEqual(S.classify_draw(True)[0], "QUALIFYING")
        self.assertEqual(S.classify_draw(False)[0], "MAIN")
        self.assertEqual(S.classify_draw(True, "Main draw")[0], "QUALIFYING")


    def test_oddspapi_fixture_without_flag_is_unknown(self):
        f = {"fixtureId": "1", "categoryName": "ITF Women", "tournamentName": "Brisbane", "participant1Name": "Ann A", "participant2Name": "Bea B",
             "startTime": "2030-03-17T09:00:00.000Z"}
        self.assertEqual(S.classify_draw(None, f["tournamentName"], f["categoryName"])[0], "UNKNOWN")


if __name__ == "__main__":
    unittest.main()

"""tools/import_wta.py на синтетиці: рівні TML і сезонного файлу, itf=False у load_matches, відсів дублів,
план без --yes нічого не пише. Мережі немає (helpers.Sandbox)."""
import contextlib, csv, datetime, glob, io, os, sys, unittest

from helpers import FAV_A, FAV_B, ModelCase, ROOT, TmpCase
from itfbot.data import load_matches

sys.path.insert(0, os.path.join(ROOT, "tools"))
import import_wta as W  # noqa: E402

BASE_HEADER = ["tourney_id", "tourney_name", "surface", "draw_size", "tourney_level", "tourney_date", "match_num",
               "winner_name", "loser_name", "score", "best_of", "round", "winner_rank", "loser_rank"]
TML_HEADER = ["tourney_id", "tourney_name", "surface", "draw_size", "tourney_level", "indoor", "tourney_date",
              "winner_name", "loser_name", "score", "best_of", "round", "winner_rank", "loser_rank"]
SEASON_HEADER = ["match_id", "tour_type_human", "date_timestamp", "tournament", "round", "surface", "status",
                 "status_extra", "home_name", "away_name", "winner_code"] + \
                [f"{s}_set_{i}_score" for i in (1, 2, 3) for s in ("home", "away")]


def write_csv(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, header, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def tml(tid, name, level, date, w, l, score="6-4 6-3", rnd="R32"):
    return {"tourney_id": tid, "tourney_name": name, "surface": "Hard", "draw_size": "32", "tourney_level": level,
            "indoor": "O", "tourney_date": date, "winner_name": w, "loser_name": l, "score": score, "best_of": "3",
            "round": rnd, "winner_rank": "10", "loser_rank": "20"}


def season(mid, tour, day, tournament, home, away, win, sets, extra="FINISHED", rnd="1/16-finals"):
    ts = int(datetime.datetime(*day, 12, tzinfo=datetime.timezone.utc).timestamp())
    r = {"match_id": mid, "tour_type_human": tour, "date_timestamp": ts, "tournament": tournament, "round": rnd,
         "surface": "hard", "status": "FINISHED", "status_extra": extra, "home_name": home, "away_name": away,
         "winner_code": win}
    for i, (h, a) in enumerate(sets, 1):
        r[f"home_set_{i}_score"], r[f"away_set_{i}_score"] = h, a
    return r


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = W.main(list(argv))
    return code, out.getvalue()


class Levels(unittest.TestCase):
    def test_tml_level_map(self):
        for lv, want in (("250", "I"), ("500", "P"), ("1000", "PM"), ("G", "G"), ("D", "D"), ("F", "F"), ("O", "O")):
            self.assertEqual(W.tml_level(lv, "Somewhere"), want)
            self.assertFalse(W.would_be_itf(want, "Somewhere"))
        for lv, name in (("15", "Foo"), ("W25", "Foo"), ("S", "Foo"), ("", "Foo"), ("250", "W50 Foo")):
            self.assertIsNone(W.tml_level(lv, name), (lv, name))

    def test_warsaw_date(self):
        utc = datetime.timezone.utc
        for when, want in (((2026, 7, 1, 22, 30), (2026, 7, 2)), ((2026, 7, 1, 21, 30), (2026, 7, 1)),
                           ((2026, 12, 1, 23, 30), (2026, 12, 2)), ((2026, 12, 1, 22, 30), (2026, 12, 1))):
            ts = datetime.datetime(*when, tzinfo=utc).timestamp()
            self.assertEqual(W.warsaw_date(int(ts)), datetime.date(*want))

    def test_expand_split_initials(self):
        self.assertEqual(W.expand_name("Friedsam A-L.", set(), {}), "Friedsam A. L.")
        self.assertEqual(W.expand_name("Goenadi M.S.", set(), {}), "Goenadi M. S.")
        self.assertEqual(W.expand_name("Huang Yujia", {"Yujia Huang"}, {}), "Yujia Huang")
        self.assertEqual(W.expand_name("Ruzic A.", set(), {}), "Ruzic A.")

    def test_loose_resolve_only_if_unique(self):
        recent = ["Elena Gabriela Ruse", "Guiomar Maristany Zuleta De Reales", "Xin Yu Wang", "Xiyu Wang"]
        self.assertEqual(W.loose_resolve("Ruse G.", recent), "Elena Gabriela Ruse")
        self.assertEqual(W.loose_resolve("Maristany G.", recent), "Guiomar Maristany Zuleta De Reales")
        self.assertIsNone(W.loose_resolve("Wang X.", recent))                   # дві тезки
        self.assertIsNone(W.loose_resolve("Ruse A.", recent))                   # ініціал не збігся


class TmlStep(TmpCase):
    def setUp(self):
        super().setUp()
        write_csv(self.path("data", "wta_matches_2026.csv"), BASE_HEADER,
                  [dict(tml("2026-1", "Paris", "G", "20260525", FAV_A, FAV_B, "6-1 6-1"), tourney_level="G"),
                   tml("2026-0", "Doha", "P", "20260105", "Caty Mcnally", "Ivy Ri")])
        write_csv(self.path("data", "wta_matches_fs_20260627.csv"), BASE_HEADER,      # той самий матч, точна дата
                  [tml("", "Bonn", "S", "20260627", "Kx J.", "Mn L.", "6-2 6-2", "")])
        self.src = self.path("2026_wta.csv")
        write_csv(self.src, TML_HEADER, [
            tml("2026-1", "Paris", "G", "20260601", FAV_A, FAV_B, "6-1 6-1", "R16"),      # дубль бази (±10 днів)
            tml("2026-2", "Berlin", "500", "20260608", "Cat Zc", "Dee Wd", "6-4 7-6(5)"),
            tml("2026-3", "Townsville", "15", "20260608", "Eve Ve", "Fay Uf"),             # рівень ITF
            tml("2026-4", "W50 Foo", "250", "20260615", "Eve Ve", "Fay Uf"),               # назва ITF
            tml("2026-5", "BJK Cup Finals", "D", "20260922", "Gia Tg", "Hal Sh", "W/O"),
            tml("2026-6", "Rome", "1000", "20260520", "Gia Tg", "Hal Sh"),                 # раніше вікна
            tml("2026-7", "Rome", "1000", "20260615", "Jo Kx", "Lu Mn", "6-2 6-2"),        # дубль з іншим написанням
            tml("2026-8", "Nice", "250", "20260615", "Caty McNally", "Dee Wd"),           # написання бази: Mcnally
        ])
        self.out = self.path("data", W.TML_FILE)

    def test_dry_run_writes_nothing(self):
        code, out = run("tml", "--tml", self.src)
        self.assertEqual(code, 0)
        self.assertFalse(os.path.exists(self.out))
        self.assertIn("Буде додано з TML: 3", out)
        self.assertIn("дубль бази (пара) 1", out)
        self.assertIn("дубль бази (інше написання) 1", out)
        self.assertIn("Caty McNally -> Caty Mcnally 1", out)

    def test_write_levels_and_not_itf(self):
        run("tml", "--tml", self.src, "--yes")
        with open(self.out, newline="", encoding="utf-8") as f:
            rd = csv.reader(f)
            self.assertEqual(next(rd), BASE_HEADER)
        with open(self.out, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([(r["winner_name"], r["tourney_level"], r["round"], r["score"]) for r in rows],
                         [("Cat Zc", "P", "R32", "6-4 7-6(5)"), ("Gia Tg", "D", "R32", "W/O"),
                          ("Caty Mcnally", "I", "R32", "6-4 6-3")])
        ms = [m for m in load_matches() if m["w"] == "Cat Zc"]
        self.assertEqual([(m["itf"], m["lvl"], m["fs"]) for m in ms], [(False, "P", False)])
        code, out = run("tml", "--tml", self.src, "--yes")                       # повтор: нового немає
        self.assertIn("нових матчів немає", out)
        self.assertEqual(glob.glob(self.path("data", "wta_matches_tml_*")), [self.out])


class SeasonStep(ModelCase):
    def setUp(self):
        for f in glob.glob(self.path("data", "*_fs_*.csv")) + glob.glob(self.path("data", "wta_extra*.csv")) + \
                [self.path("data", ".fs_seen")]:
            if os.path.exists(f):
                os.remove(f)
        write_csv(self.path("data", "wta_extra.csv"), BASE_HEADER,
                  [tml("x-1", "Bar", "P", "20261102", FAV_B, FAV_A, "6-3 6-4"),
                   tml("x-2", "Qux", "C", "20261116", "Cat Zc", "Dee Wd", "6-4 2-1 RET")])
        self.tml = self.path("tml.csv")
        write_csv(self.tml, TML_HEADER, [tml("2026-9", "Foo", "1000", "20261102", "Ann Xa", "Bea Yb"),
                                         tml("2026-9", "Foo", "1000", "20261102", "Cat Zc", "Dee Wd")])
        self.src = self.path("season.csv")
        write_csv(self.src, SEASON_HEADER, [
            season("1", "WTA Tour", (2026, 11, 4), "Foo WTA", "Xa A.", "Yb B.", "1", [(6, 4), (6, 3)]),
            season("2", "WTA Tour", (2026, 11, 2), "Foo WTA - Qualification", "Zc C.", "Wd D.", "2", [(4, 6), (6, 7)],
                   rnd="Qualifier"),
            season("3", "WTA Chall", (2026, 11, 25), "Baz Chall. Women - Qualification", "Blinkova A.", "Heddar H.",
                   "2", [(2, 6), (7, 6)], extra="RETIRED", rnd="Qualifier"),
            season("4", "WTA Tour", (2026, 11, 5), "Bar WTA", "Blinkova A.", "Heddar H.", "1", [(6, 1), (6, 1)]),
            season("5", "WTA Tour", (2026, 11, 14), "Bar WTA", "Heddar H.", "Blinkova A.", "1", [(6, 3), (6, 4)]),
            season("6", "WTA Chall", (2026, 11, 20), "Baz Chall. Women", "Xa A.", "Yb B.", "", [], extra="CANCELED"),
            season("7", "WTA Tour", (2026, 11, 20), "US Open WTA - WIC", "Lam S.", "Clarke C.", "1", [(6, 1), (6, 1)]),
            season("8", "WTA Tour", (2026, 5, 20), "Old WTA", "Xa A.", "Yb B.", "1", [(6, 1), (6, 1)]),
            season("9", "WTA Chall", (2026, 11, 19), "Qux Chall. Women", "Zc C.", "Wd D.", "1", [(6, 4), (2, 1)],
                   extra="RETIRED"),                                    # RET того самого матчу з повними іменами
        ])

    def fs_rows(self):
        out = []
        for fn in sorted(glob.glob(self.path("data", "wta_matches_fs_wta_*.csv"))):
            with open(fn, newline="", encoding="utf-8") as f:
                out += list(csv.DictReader(f))
        return out

    def test_dry_run_writes_nothing(self):
        code, out = run("season", "--season", self.src, "--tml", self.tml)
        self.assertEqual(code, 0)
        self.assertEqual(self.fs_rows(), [])
        self.assertFalse(os.path.exists(self.path("data", ".fs_seen")))
        self.assertIn("Буде додано з сезонного файлу: 3", out)
        self.assertIn("дубль (пара) 2", out)
        self.assertIn("дубль (інше написання) 1", out)
        self.assertIn("Foo WTA -> PM (Foo, 4/4)", out)
        self.assertIn("Bar WTA -> P (—", out)

    def test_too_many_unresolved_names_stop(self):
        code, out = run("season", "--season", self.src, "--tml", self.tml, "--yes")
        self.assertEqual(code, 2)
        self.assertIn("не пишу", out)
        self.assertEqual(self.fs_rows(), [])

    def test_write_levels_dups_and_not_itf(self):
        code, out = run("season", "--season", self.src, "--tml", self.tml, "--yes", "--max-unresolved", "1")
        self.assertEqual(code, 0, out)
        got = sorted((r["tourney_date"], r["tourney_name"], r["tourney_level"], r["winner_name"], r["loser_name"],
                      r["score"], r["round"], r["match_id"]) for r in self.fs_rows())
        self.assertEqual(got, [
            ("20261102", "Foo WTA", "PM", "Wd D.", "Zc C.", "6-4 7-6", "Q", "tml-season:2"),
            ("20261104", "Foo WTA", "PM", "Xa A.", "Yb B.", "6-4 6-3", "", "tml-season:1"),
            ("20261125", "Baz Chall. Women", "C", FAV_B, FAV_A, "6-2 6-7 RET", "Q", "tml-season:3"),
        ])
        ms = [m for m in load_matches() if m["fs"] and m["date"] >= 20261101]
        self.assertEqual(len(ms), 3)
        self.assertTrue(all(not m["itf"] for m in ms))
        code, out = run("season", "--season", self.src, "--tml", self.tml, "--yes", "--max-unresolved", "1")
        self.assertIn("вже імпортовані (.fs_seen) 3", out)
        self.assertEqual(len(self.fs_rows()), 3)


if __name__ == "__main__":
    unittest.main()

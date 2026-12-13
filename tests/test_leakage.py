"""Відсутність витоку майбутніх даних: Core Engine (PSR, профілі, ознаки), відсічка cutoff і model.build(until=)."""
import contextlib, copy, csv, datetime, io, json, os, unittest

from helpers import COLS, TmpCase, make_rows, write_db
from itfbot import cutoff
from itfbot.core.distributions import CoreCollector
from itfbot.data import load_matches
from itfbot.model import build
from itfbot.ratings import walk


def _day(d):
    return datetime.datetime.strptime(str(d), "%Y%m%d").date()


def _ymd(d, days=0):
    return (d + datetime.timedelta(days=days)).strftime("%Y%m%d")


def _row(date, w, l, score="6-1 6-2", tid=None, level="15", rd="R32"):
    return {"tourney_id": f"{date}-x" if tid is None else tid, "tourney_name": "W15 Test", "surface": "Hard",
            "tourney_level": level, "tourney_date": str(date), "winner_name": w, "loser_name": l, "score": score,
            "best_of": 3, "round": rd, "winner_rank": 500, "loser_rank": 600}


def weekly_rows(years=(2022, 2023, 2024)):
    """make_rows, але кожен турнірний тиждень — окремий турнір із понеділковою датою (клас W1, L = дата + 13), як у
    Sackmann: у make_rows один tourney_id на цілий рік, тож відсічка бачить його як один сумнівний турнір на рік.
    Кожен 40-й матч — W/O, щоб відмови теж були в базі."""
    out = make_rows(years)
    for rows in out.values():
        for i, r in enumerate(rows):
            d = _day(r["tourney_date"])
            r["tourney_date"] = _ymd(d, -d.weekday())
            r["tourney_id"] = f'{r["tourney_date"]}-{r["tourney_id"]}'
            r["tourney_level"] = "15"
            if i % 40 == 7:
                r["score"] = "W/O"
    return out


def spoil_from(rows_by_year, first):
    """Копія бази, спотворена в рядках з датою >= first (РРРРММДД): переписані переможці й рахунки, W/O, нові турніри з
    дебютантками проти досвідчених. Ранні рядки не змінюються."""
    out = copy.deepcopy(rows_by_year)
    for rows in out.values():
        late = [r for r in rows if r["tourney_date"] >= first]
        for i, r in enumerate(late):
            r["winner_name"], r["loser_name"] = r["loser_name"], r["winner_name"]
            r["score"] = "W/O" if i % 5 == 0 else "6-0 6-0"
        extra = []
        for i, r in enumerate(late[::3]):
            extra.append(_row(r["tourney_date"], r["winner_name"], f"Newbie Debut{i}", "6-0 6-1",
                              tid=f'{r["tourney_date"]}-new'))
            extra.append(_row(r["tourney_date"], r["loser_name"], r["winner_name"], "W/O",
                              tid=f'{r["tourney_date"]}-new'))
        rows.extend(extra)
    return out


class CoreFeaturesNoLeak(TmpCase):
    def collect(self, matches):
        col = CoreCollector(fit_before=None, with_scores=False, wo=[], itf_only=False)
        walk(matches, col.hook)
        return col

    def test_features_of_early_matches_do_not_depend_on_later_results(self):
        write_db(self.path("data"), make_rows((2022, 2023)))
        import itfbot.data as data_mod
        from unittest import mock
        with mock.patch.object(data_mod, "DATA_DIR", self.path("data")):
            matches = load_matches()
        base = self.collect(copy.deepcopy(matches))
        changed = copy.deepcopy(matches)
        tail = changed[-400:]
        for m in tail:                                   # перевертаємо переможця й спотворюємо тотали лише в хвості
            m["w"], m["l"] = m["l"], m["w"]
            if m.get("gw") is not None:
                m["gw"], m["gl"] = m["gl"], m["gw"] + 7
            if m.get("total") is not None:
                m["total"] = 60
        alt = self.collect(changed)
        cutoff = tail[0]["date"]
        n_early = sum(1 for d in base.D if d < cutoff)
        self.assertGreater(n_early, 1000)
        K = base.K
        self.assertEqual(list(base.X[:n_early * K]), list(alt.X[:n_early * K]))     # ознаки до хвоста ідентичні
        self.assertEqual(list(base.O[:n_early * 10]), list(alt.O[:n_early * 10]))
        self.assertNotEqual(list(base.X[n_early * K:]), list(alt.X[n_early * K:]))   # а в хвості різниця є (тест чутливий)

    def test_fit_uses_only_matches_before_fit_date(self):
        write_db(self.path("data"), make_rows((2022, 2023)))
        import itfbot.data as data_mod
        from unittest import mock
        with mock.patch.object(data_mod, "DATA_DIR", self.path("data")):
            matches = load_matches()
        cut = 20230101
        col = CoreCollector(fit_before=cut, with_scores=False, wo=[], itf_only=False)
        walk(matches, col.hook)
        self.assertEqual(col.nfit, sum(1 for d in col.D if d < cut))
        self.assertLess(col.nfit, len(col.D))


class RowClass(unittest.TestCase):
    MON, TUE, WED, SUN = 20240304, 20240305, 20240306, 20240303

    def test_margins_are_pinned(self):
        self.assertEqual(cutoff.CLASS_L, {"X": 2, "W1": 13, "W2": 20, "D": 27})

    def test_source_kind_from_file_name(self):
        for name, kind in (("wta_matches_2024.csv", "sackmann"), ("wta_matches_qual_itf_2024.csv", "sackmann"),
                           ("wta_matches_fs_2026.csv", "fs"), ("WTA_matches_FS_2026_1.csv", "fs"),
                           ("wta_matches_cp_2026.csv", "cp"), ("wta_matches_2024_fix.csv", "other")):
            self.assertEqual(cutoff.src_kind(name), kind, name)

    def test_exact_date_and_doubtful_sources(self):
        self.assertEqual(cutoff.row_class("fs", "G", "128", "не дата", tid_multi_dates=True, has_tid=False), "X")
        for kind in ("cp", "other"):
            self.assertEqual(cutoff.row_class(kind, "15", "32", self.MON), "D")
        self.assertEqual(cutoff.row_class("sackmann", "15", "32", self.MON, tid_multi_dates=True), "D")
        self.assertEqual(cutoff.row_class("sackmann", "15", "32", self.MON, has_tid=False), "D")
        for bad in (20240231, "abc", None):
            self.assertEqual(cutoff.row_class("sackmann", "15", "32", bad), "D", bad)

    def test_sackmann_levels_draws_and_weekdays(self):
        cases = (("G", "", self.WED, "W2"), ("PM", "32", self.MON, "W2"), ("I", "96", self.MON, "W2"),
                 ("15", "128", self.MON, "W2"), ("15", "", self.MON, "W1"), ("100", "64", self.MON, "W1"),
                 ("15", "65", self.MON, "D"), ("15", "32", self.TUE, "D"), ("15", "abc", self.MON, "W1"),
                 ("I", "32", self.MON, "W1"), ("C", "32", self.TUE, "W1"), ("P", "32", self.SUN, "W2"),
                 ("I", "32", self.WED, "D"), ("W15", "32", self.MON, "D"), ("F", "8", self.MON, "D"),
                 ("", "32", self.MON, "D"), (None, None, self.MON, "D"))
        for level, draw, date, want in cases:
            self.assertEqual(cutoff.row_class("sackmann", level, draw, date), want, (level, draw, date))


class UntilFilter(TmpCase):
    def test_manual_week_not_known_on_thursday(self) -> None:
        self.write("wta_matches_fs_manual_20261213.csv",
                   [_row(20260928, "Alice One", "Eve Two", rd="QF"),
                    _row(20260928, "Cara Three", "Alice One", rd="SF")])
        names, cut = self.kept(_day(20261001))
        self.assertEqual(names, [])
        self.assertEqual(cut["rows"]["buffer"], 2)
        self.check_boundary(["Alice One", "Cara Three"], 20260928, 13)

    def test_fs_precision_agrees_with_raw_counts(self) -> None:
        src = "wta_matches_fs_manual_20261213.csv"
        with open(self.path("data", src), "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, [*COLS, "date_precision"])
            w.writeheader()
            for precision in ("day", "week", "", "?"):
                w.writerow(dict(_row(20260928, "Alice One", "Eva Two"), date_precision=precision))
        cut = cutoff.until_filter("2026-10-01")
        self.assertEqual(cut["rows"]["included"], 1)
        m = {"src": src, "fs": True, "date": 20260928}
        for precision in ("day", "week", "", "?"):
            self.assertEqual(cut["keep"](dict(m, date_precision=precision)), precision == "day")


    def write(self, name, rows):
        with open(self.path("data", name), "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, COLS)
            w.writeheader()
            w.writerows(rows)

    def kept(self, until):
        cut = cutoff.until_filter(until.isoformat())
        wo = []
        return sorted(m["w"] for m in load_matches(wo_out=wo) if cut["keep"](m)), cut

    def check_boundary(self, names, date, margin):
        """Рядки names входять тоді й лише тоді, коли date + margin < until."""
        last = _day(date) + datetime.timedelta(days=margin)
        at, _ = self.kept(last)
        after, _ = self.kept(last + datetime.timedelta(days=1))
        for n in names:
            self.assertNotIn(n, at, (n, margin))
            self.assertIn(n, after, (n, margin))

    def test_boundary_for_every_class(self):
        self.write("wta_matches_2024.csv", [_row(20240304, "W One", "L A", tid="B1"),
                                            _row(20240304, "W Two", "L B", tid="B2", level="G"),
                                            _row(20240305, "Doubt Tue", "L C", tid="B3"),
                                            _row(20240304, "No Tid", "L D", tid="")])
        self.write("wta_matches_fs_2024.csv", [_row(20240304, "Exact Day", "L E")])
        self.write("wta_matches_cp_2024.csv", [_row(20240304, "Other Source", "L F", tid="cp-1")])
        self.check_boundary(["Exact Day"], 20240304, 2)
        self.check_boundary(["W One"], 20240304, 13)
        self.check_boundary(["W Two"], 20240304, 20)
        self.check_boundary(["Doubt Tue"], 20240305, 27)
        self.check_boundary(["No Tid", "Other Source"], 20240304, 27)

    def test_tournament_enters_whole_with_most_conservative_class_across_files(self):
        self.write("wta_matches_qual_itf_2024.csv", [_row(20240304, "Qual Winner", "L A", tid="T1", rd="Q1")])
        self.write("wta_matches_2024.csv", [_row(20240304, "Main Winner", "L B", tid="T1", level="G")])
        self.check_boundary(["Qual Winner", "Main Winner"], 20240304, 20)
        _, cut = self.kept(datetime.date(2024, 4, 1))
        self.assertEqual(cut["rows"]["by_class"], {"X": 0, "W1": 0, "W2": 2, "D": 0})

    def test_tournament_with_two_dates_waits_for_the_latest_one(self):
        self.write("wta_matches_2024.csv", [_row(20240304, "Early Row", "L A", tid="T2"),
                                            _row(20240311, "Late Row", "L B", tid="T2")])
        self.check_boundary(["Early Row", "Late Row"], 20240311, 27)

    def test_non_wta_rows_do_not_inherit_womens_tournament_with_same_id(self):
        self.write("wta_matches_2024.csv", [_row(20240304, "Wta Row", "L A", tid="2024-580")])
        self.write("atp_matches_2024.csv", [_row(20241104, "Atp Late", "L B", tid="2024-580")])
        names, _ = self.kept(datetime.date(2024, 4, 1))
        self.assertEqual(names, ["Wta Row"])
        self.check_boundary(["Wta Row"], 20240304, 13)
        self.check_boundary(["Atp Late"], 20241104, 27)

    def test_non_wta_tournament_enters_whole_by_its_own_rows(self):
        self.write("atp_matches_2024.csv", [_row(20240304, "Atp Early", "L A", tid="M1"),
                                            _row(20240304, "Atp No Tid", "L B", tid="")])
        self.write("atp_matches_qual_chall_2024.csv", [_row(20240311, "Atp Next", "L C", tid="M1"),
                                                       _row(20240318, "Atp Gone", "L D", "W/O", tid="M1")])
        self.write("atp_matches_fs_2024.csv", [_row(20240304, "Atp Exact", "L E", tid="M1")])
        self.write("wta_matches_2024.csv", [_row(20240415, "Wta Later", "L F", tid="M1")])     # на чоловічий турнір не впливає
        self.check_boundary(["Atp Early", "Atp Next"], 20240318, 27)
        self.check_boundary(["Atp No Tid"], 20240304, 27)
        self.check_boundary(["Atp Exact"], 20240304, 2)
        self.check_boundary(["Wta Later"], 20240415, 13)
        _, cut = self.kept(datetime.date(2024, 6, 1))
        self.assertEqual(cut["rows"], {"included": 1, "buffer": 0, "undated": 0,          # лічильники — лише wta*, як раніше
                                       "by_class": {"X": 0, "W1": 1, "W2": 0, "D": 0}})

    def test_walkovers_bad_dates_and_counters(self):
        self.write("wta_matches_2024.csv", [_row(20240304, "Played", "L A"), _row(20240304, "Gone", "L B", "W/O"),
                                            _row(20240231, "Bad Date", "L C", tid="T3"),
                                            _row(20240401, "Future", "L D")])
        names, cut = self.kept(datetime.date(2024, 3, 25))
        self.assertEqual(names, ["Played"])
        self.assertEqual(cut["rows"], {"included": 1, "buffer": 1, "undated": 1,
                                       "by_class": {"X": 0, "W1": 1, "W2": 0, "D": 0}})
        x = (20240304, "Gone", "L B", "W")                # W/O не має файлу й турніру: завжди найширший запас D = 27
        self.assertFalse(cutoff.until_filter("2024-03-31")["keep_wo"](x))
        self.assertTrue(cutoff.until_filter("2024-04-01")["keep_wo"](x))
        self.assertFalse(cutoff.until_filter("2024-04-01")["keep_wo"]((20240231, "Gone", "L B", "W")))
        self.assertFalse(cutoff.until_filter("2024-04-01")["keep"]({"date": 20240231, "tid": "T3", "fs": False}))


UNTIL = "2024-07-01"                  # понеділок
LAST_IN, FIRST_OUT = "20240617", "20240624"      # останній понеділок з L < UNTIL і перший з буфера (дата < UNTIL, L >= UNTIL)


class BuildUntilNoLeak(TmpCase):
    """model.build(until=): рядки, результат яких міг стати відомим не раніше відсічки, не впливають ні на що в
    model.json і dq.json. Перевірка — спотворенням і додаванням таких рядків."""

    def built(self, rows, until, fs_rows=()):
        """-> (байти model.json, байти dq.json)."""
        data = self.path("data")
        write_db(data, rows)
        with open(os.path.join(data, "wta_matches_fs_2024.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, COLS)
            w.writeheader()
            w.writerows(fs_rows)
        mp, dp = self.path("m.json"), self.path("d.json")
        with contextlib.redirect_stdout(io.StringIO()):
            build(64.0, 0.75, model_path=mp, dq_path=dp, until=until)
        with open(mp, "rb") as f, open(dp, "rb") as g:
            return f.read(), g.read()

    @staticmethod
    def parts(blobs):
        m, d = json.loads(blobs[0]), json.loads(blobs[1])
        core = m["core"]
        return {"elo": m["elo"], "tot_h": m["totals"]["h"], "gshare": m["totals"]["gshare"], "dom": m["totals"]["dom"],
                "live_hist": m["totals"]["live_hist"], "pt": m["pt"], "deb": m["deb"], "weights": core["w"],
                "bins": core["bins"], "lm": core["lm"], "months": core["months"], "state": core["state"], "dq": d}

    def assert_same(self, a, b):
        pa, pb = self.parts(a), self.parts(b)
        for k in pa:
            self.assertEqual(pa[k], pb[k], f"витік після відсічки в «{k}»")
        self.assertEqual(a, b)

    def test_rows_after_cutoff_and_in_buffer_change_nothing(self):
        base = weekly_rows()
        spoiled = spoil_from(base, FIRST_OUT)
        late_fs = [_row(20240629, "Anna Blinkova", "Fs Debut", "6-0 6-0"),        # X: 29.06 + 2 = відсічка, не входить
                   _row(20240610, "Hind Heddar", "Anna Blinkova", "W/O"),         # W/O: запас 27 днів, не входить
                   _row(20240805, "Anna Blinkova", "Hind Heddar", "W/O")]
        self.assert_same(self.built(base, UNTIL), self.built(spoiled, UNTIL, late_fs))
        full, full_spoiled = self.parts(self.built(base, None)), self.parts(self.built(spoiled, None, late_fs))
        for k in ("elo", "tot_h", "gshare", "dom", "live_hist", "pt", "deb", "weights", "bins", "months", "state", "dq"):
            self.assertNotEqual(full[k], full_spoiled[k], f"спотворення не видно в «{k}»: тест нічого не доводить")

    def test_walkovers_after_cutoff_alone_change_nothing(self):
        base = weekly_rows()
        wo = copy.deepcopy(base)
        wo[2024] += [_row(d, "Hind Heddar", "Anna Blinkova", "W/O") for d in (20240610, 20240624, 20240715)]
        self.assert_same(self.built(base, UNTIL), self.built(wo, UNTIL))
        self.assertNotEqual(self.parts(self.built(base, None))["state"], self.parts(self.built(wo, None))["state"])
        early = copy.deepcopy(base)
        early[2024].append(_row(20240603, "Hind Heddar", "Anna Blinkova", "W/O"))        # 03.06 + 27 < відсічки: входить
        self.assertNotEqual(self.parts(self.built(base, UNTIL))["state"], self.parts(self.built(early, UNTIL))["state"])

    def test_merge_copies_sees_only_rows_kept_by_cutoff(self):
        """merge_copies (злиття імен, відсів копій імпорту) — після відсічки: рахує й порівнює лише те, що лишилось."""
        from unittest import mock
        from itfbot import model
        seen = []
        real = model.merge_copies

        def spy(ms, wo=None):
            seen.append(max(m["date"] for m in ms))
            return real(ms, wo)
        with mock.patch.object(model, "merge_copies", spy):
            self.built(weekly_rows(), UNTIL)
        self.assertEqual(len(seen), 1)
        self.assertLess(seen[0], int(UNTIL.replace("-", "")))

    def test_last_week_before_cutoff_is_used(self):
        base = weekly_rows()
        a, b = self.parts(self.built(base, UNTIL)), self.parts(self.built(spoil_from(base, LAST_IN), UNTIL))
        for k in ("elo", "deb", "bins", "state", "dq"):
            self.assertNotEqual(a[k], b[k], k)


if __name__ == "__main__":
    unittest.main()

"""research / research-add на синтетичній базі: відбір пар, пробіли, бюджет, research.csv, ручне введення матчів.
Мережа заблокована helpers.Sandbox; FakeNet тут не потрібен: жодна з команд у мережу не ходить."""
import argparse, contextlib, csv, datetime, glob, io, json, os, unittest
from unittest import mock

from helpers import FAV_A, FAV_B, ModelCase, TmpCase, future_iso, run_cli
from itfbot import auto, core_cmds, data, junior, research
from itfbot import name_links as L
from itfbot.integrations.flashscore import FS_HEADER
from itfbot import research_names as nm
from itfbot.core.match import _core_index, core_ctx
from itfbot.data import load_matches
from itfbot.integrations import apify

PRICE = apify.SOL_PER_PLAYER * apify.SOL_PRICE
TODAY = datetime.date.today()
NEW = "Zed Newgirl"


def ago(days):
    return (TODAY - datetime.timedelta(days=days)).isoformat()


def item(home, away, **kw):
    return dict({"tour": "ITF Women", "tournament": "W15 Town0", "surface": "Hard", "status": "scheduled",
                 "homePlayer": home, "awayPlayer": away, "startTime": future_iso()}, **kw)


class ResearchBase(ModelCase):
    def setUp(self):
        for pat in (("data", "*_fs_*"), ("data", ".fs_seen"), ("data", ".sol_players.json"), ("research*.csv",),
                    ("schedule.json",), ("add.csv",), ("data", "junior", "*.csv")):
            for f in glob.glob(self.path(*pat)):
                os.remove(f)

    def schedule(self, items):
        with open(self.path("schedule.json"), "w", encoding="utf-8") as f:
            json.dump(items, f)

    def add_file(self, rows, header=None, delimiter=","):
        with open(self.path("add.csv"), "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f, delimiter=delimiter)
            w.writerow(header or research.ADD_COLS + research.ADD_OPTIONAL)
            w.writerows(rows)
        return self.path("add.csv")

    def manual_files(self):
        return sorted(glob.glob(self.path("data", "wta_matches_fs_manual_*.csv")))

    def manual_rows(self):
        out = []
        for fn in self.manual_files():
            with open(fn, newline="", encoding="utf-8") as f:
                out += list(csv.DictReader(f))
        return out

    def write_data(self, matches, name="wta_matches_fs_x.csv"):
        """Свіжий імпорт, про який model.json ще не знає: [(дата, переможниця, суперниця, рахунок)]."""
        with open(self.path("data", name), "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["tourney_date", "tourney_name", "tourney_level", "surface", "winner_name", "loser_name",
                        "score"])
            for d, win, lose, score in matches:
                w.writerow([d.replace("-", ""), "W15 Old", "15", "Hard", win, lose, score])


def side(name, n=30, age=5, day=0):
    return {"name": name, "n": n, "last": day - age if n else 0}


class Selection(ResearchBase):
    """Відбір і пробіли на керованих оцінках: core_match і зіставлення імен підмінені."""
    DAY = datetime.date.fromisoformat(future_iso()[:10]).toordinal()

    def setUp(self):
        super().setUp()
        d = self.DAY
        # (дім, гості): вердикт, оцінка, профіль фаворитки (дім), профіль слабшої (гості)
        self.table = {
            ("Cand A.", "Cand B."): ("КАНДИДАТ", 62, side("Cand A.", age=90, day=d), side("Cand B.", n=0)),
            ("Best A.", "Best B."): ("КАНДИДАТ", 80, side("Best A.", day=d), side("Best B.", n=4, day=d)),
            ("High A.", "High B."): ("ВИКЛЮЧЕНО", 70, side("High A.", n=3, day=d), side("High B.", age=31, day=d)),
            ("Mid A.", "Mid B."): ("СЛАБКИЙ", 50, side("Mid A.", n=0), side("Mid B.", n=0)),
            ("Low A.", "Low B."): ("НЕ ПРОЙШОВ", 20, side("Low A.", n=0), side("Low B.", n=0)),
            ("Edge A.", "Edge B."): ("СЛАБКИЙ", 30, side("Edge A.", age=30, day=d), side("Edge B.", day=d)),
            ("Tail A.", "Tail B."): ("НЕ ПРОЙШОВ", 10, side("Tail A.", n=0), side("Tail B.", n=0)),
        }

    def assess(self, keys=None):
        def fake_match(ctx, n1, n2, surf, day, *a, **k):
            verdict, score, fav, dog = self.table[(n1, n2)]
            meta = a[-1] if a else k.get("meta")
            return {"n1": n1, "n2": n2, "fav": n1, "dog": n2, "F": fav, "D": dog, "day": day, "score": score,
                    "verdict": verdict, "meta": meta, "wd": 0}
        with mock.patch.object(core_cmds, "core_match", fake_match), \
                mock.patch.object(core_cmds, "_resolve_sched", lambda nm, ctx, slug=None: (nm, "ok")):
            return research.assess_schedule([item(*k) for k in (keys or self.table)], ctx=core_ctx())

    def test_candidates_first_then_strictly_above_median(self):
        res = self.assess()
        self.assertEqual(res.medians, {self.DAY: 50})                       # 10, 20, 30, 50, 62, 70, 80
        self.assertEqual([(p.ev["n1"], p.reason) for p in res.pairs],
                         [("Best A.", research.WHY_CANDIDATE), ("Cand A.", research.WHY_CANDIDATE),
                          ("High A.", research.WHY_MEDIAN)])                # Mid = медіана: не береться
        self.assertEqual(res.evaluated, 7)

    def test_gaps_and_priority_inside_pair(self):
        by = {p.ev["n1"]: p for p in self.assess().pairs}
        gaps = {k: [(p.name, p.gaps) for p in rp.players] for k, rp in by.items()}
        self.assertEqual(gaps["Cand A."], [("Cand B.", ("none",)), ("Cand A.", ("stale",))])
        self.assertEqual(gaps["Best A."], [("Best B.", ("few",)), ("Best A.", ())])
        self.assertEqual(gaps["High A."], [("High A.", ("few",)), ("High B.", ("stale",))])

    def test_weak_player_wins_the_tie(self):
        self.table = {("T A.", "T B."): ("КАНДИДАТ", 70, side("T A.", n=0), side("T B.", n=0))}
        self.assertEqual([p.name for p in self.assess().pairs[0].players], ["T B.", "T A."])

    def test_fill_list_order_budget_duplicates_and_recent(self):
        res = self.assess()
        names, est = research.fill_list(res, 100.0)
        self.assertEqual(names, ["Best B.", "Cand B.", "Cand A.", "High A.", "High B."])
        self.assertAlmostEqual(est, 5 * PRICE)
        three, spent = research.fill_list(res, 3 * PRICE)
        self.assertEqual(three, names[:3])
        self.assertAlmostEqual(spent, 3 * PRICE)
        self.assertEqual(research.fill_list(res, PRICE - 0.001), ([], 0.0))
        res.pairs.append(res.pairs[0])                                      # та сама пара вдруге: імена не повторюються
        self.assertEqual(research.fill_list(res, 100.0)[0], names)
        with open(self.path("data", ".sol_players.json"), "w", encoding="utf-8") as f:
            json.dump({"Best B.": ago(20), "Cand B.": ago(21)}, f)
        self.assertEqual(research.fill_list(res, 100.0)[0], names[1:])     # 20 днів тому: пропустити, 21: уже можна

    def test_fill_list_takes_worse_gap_first_even_if_strong_listed_first(self):
        """--prepare кладе в пару сильну першою (_prep_pair); бюджет усе одно йде спершу на серйозніший пробіл."""
        strong = research.Player("S A.", "S A.", False, 5, 1, ("stale",), "давно")
        weak = research.Player("W B.", "W B.", True, 0, 0, ("none",), "немає в базі")
        res = research.Research([research.ResearchPair({"score": 70}, research.WHY_SHARE, (strong, weak))], {}, 1, {}, [])
        self.assertEqual(research.fill_list(res, PRICE)[0], ["W B."])

    def test_gaps_use_adult_matches_when_juniors_applied(self):
        """Рішення власника 08.12.2026: пробіли, research.csv і fill_list — за дорослим профілем (ev["alt"]). Гравчиня
        з 8 дорослими матчами (останній 200 дн. тому) і 6 свіжими юніорськими лишається з пробілами few і stale."""
        d, marker = self.DAY, {"juniors": "так"}
        fav, adult = side("Jun A.", day=d), side("Jun B.", n=8, age=200, day=d)
        with_jun = side("Jun B.", n=8 + 2, age=10, day=d)                 # floor(0.4·6) = 2 і свіжий останній матч

        def fake_match(ctx, n1, n2, surf, day, *a, **k):
            D = with_jun if ctx is marker else adult
            return {"n1": n1, "n2": n2, "fav": n1, "dog": n2, "F": fav, "D": D, "day": day, "score": 80,
                    "verdict": "КАНДИДАТ", "meta": k.get("meta") or a[-1], "wd": 0, "excl": [], "conf": "середня",
                    "best": None}
        with mock.patch.object(core_cmds, "core_match", fake_match),                 mock.patch.object(core_cmds, "_resolve_sched", lambda nm, ctx, slug=None: (nm, "ok")),                 mock.patch.object(junior, "apply", lambda ctx, n1, n2, s, day, j: (marker, {"Jun B.": 6})):
            res = research.assess_schedule([item("Jun A.", "Jun B.")], ctx=core_ctx())
        rp, = res.pairs
        self.assertEqual(rp.ev["D"], with_jun)                              # прогноз — з юніорськими
        weak = next(p for p in rp.players if p.weak)
        self.assertEqual((weak.name, weak.gaps, weak.n, weak.last), ("Jun B.", ("few", "stale"), 8, d - 200))
        self.assertEqual(research.fill_list(res, 100.0)[0], ["Jun B."])
        self.assertEqual(research.write_sheet(res), 1)
        with open(self.path("research.csv"), newline="", encoding="utf-8-sig") as f:
            r, = list(csv.DictReader(f))
        self.assertEqual((r["player"], r["matches_in_db"], r["last_match"]),
                         ("Jun B.", "8", datetime.date.fromordinal(d - 200).isoformat()))
        self.assertIn("матчів у базі 8", r["gaps"])

    def test_sheet(self):
        res = self.assess()
        self.assertEqual(research.write_sheet(res), 5)
        with open(self.path("research.csv"), newline="", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(list(rows[0]), research.SHEET_COLS)
        r = {x["player"]: x for x in rows}
        new = r["Cand B."]
        self.assertEqual((new["matches_in_db"], new["last_match"], new["db_name"]), ("0", "", ""))
        self.assertEqual(r["Cand A."]["last_match"], datetime.date.fromordinal(self.DAY - 90).isoformat())
        self.assertEqual((r["Best B."]["match"], r["Best B."]["score"], r["Best B."]["verdict"]),
                         ("Best A. — Best B.", "80", "КАНДИДАТ"))
        self.assertIn("матчів у базі 4", r["Best B."]["gaps"])
        self.assertNotIn("Best A.", r)


class Ambiguous(ResearchBase):
    def namesakes(self):
        ctx = core_ctx()
        _core_index(ctx)
        for (sur, ini), c in sorted(ctx["idx"].items()):
            if sur != "#" and len({x[0] for x in c}) == 1:
                return ctx, c[0][0]
        self.fail("немає гравчині в базі")

    def test_ambiguous_name_is_shown_but_not_paid_for(self):
        ctx = core_ctx()
        twins = {"Mira Twin": 3, "Mona Twin": 3}
        ctx["elo"].n.update(twins)
        res = research.assess_schedule([item("Twin M.", FAV_B)], ctx=ctx)
        rp, = res.pairs
        self.assertEqual((rp.reason, rp.ev["verdict"]), (research.WHY_AMB, "ВИКЛЮЧЕНО"))
        amb = rp.players[0]
        self.assertEqual((amb.name, amb.gaps), ("Twin M.", ("amb",)))
        self.assertIn("Mira Twin", amb.why)
        self.assertIn("Mona Twin", amb.why)
        self.assertEqual(research.fill_list(res, 100.0), ([], 0.0))
        research.write_sheet(res)
        with open(self.path("research.csv"), newline="", encoding="utf-8-sig") as f:
            self.assertEqual(next(csv.DictReader(f))["matches_in_db"], "")


class ResearchCommand(ResearchBase):
    def test_offline_no_journals_and_outputs(self):
        # друга пара (обидві невідомі) має нижчу оцінку, тож перша стає вищою за медіану дня
        self.schedule([item("Newgirl Z.", FAV_B), item("Other Q.", "Nobody Q."), item(FAV_A, FAV_B, isDoubles=True)])
        code, out, err = run_cli("research", "--usd", "1")
        self.assertEqual(code, 0, err)
        self.assertIn("Newgirl Z.", out)
        self.assertIn("немає в базі", out)
        self.assertIn('fill "Newgirl Z."', out)
        for f in ("predictions.csv", "core_log.csv", "core_runs.csv", "oddspapi_watch.json"):
            self.assertFalse(os.path.exists(self.path(f)), f)
        self.assertTrue(os.path.exists(self.path("research.csv")))
        with open(self.path("research_add.csv"), encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), "date,tournament,surface,winner,loser,score,round,qual,new,level")

    def test_existing_template_is_kept(self):
        self.schedule([])
        with open(self.path("research_add.csv"), "w", encoding="utf-8") as f:
            f.write("мої дані")
        self.assertEqual(run_cli("research")[0], 0)
        with open(self.path("research_add.csv"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "мої дані")

    def test_missing_schedule(self):
        code, _out, err = run_cli("research")
        self.assertNotEqual(code, 0)
        self.assertIn("schedule.json", err)


def row(winner=NEW, loser=FAV_A, score="6-1 6-2", date=None, rnd="R32", qual="", tn="W15 Antalya", surf="clay",
        new="", level=""):
    return [date or ago(3), tn, surf, winner, loser, score, rnd, qual, new, level]


def known(*names):
    """Індекс імен для зіставлення."""
    return nm.index({n: 1 for n in names})


class ResearchAdd(ResearchBase):
    def test_success_and_repeat_does_not_double(self):
        second = row(winner="Heddar H.", loser=NEW, score="6:4 3:6 [10-7]", date=ago(20), rnd="", qual="1")
        fn = self.add_file([row(), second,
                            row(loser="Nina Other", score="W/O", date=ago(40)),
                            row(loser="Olga Fresh", score="6-2 2-0 ret.", date=ago(55), rnd="q2")])
        code, out, err = run_cli("research-add", fn)
        self.assertEqual(code, 0, err)
        self.assertIn("build", out)
        self.assertIn("Додано матчів: 4", out)
        rows = self.manual_rows()
        self.assertEqual([(r["winner_name"], r["loser_name"], r["score"], r["round"], r["surface"]) for r in rows],
                         [(NEW, FAV_A, "6-1 6-2", "R32", "Clay"), (FAV_B, NEW, "6-4 3-6 10-7", "Q", "Clay"),
                          (NEW, "Nina Other", "W/O", "R32", "Clay"), (NEW, "Olga Fresh", "6-2 2-0 RET", "Q2", "Clay")])
        self.assertEqual((rows[0]["tourney_level"], rows[0]["tourney_date"]), ("15", ago(3).replace("-", "")))
        mtb = [m for m in load_matches() if m["w"] == FAV_B and m["l"] == NEW]
        self.assertEqual(mtb[0]["total"], 20)                                 # матч-тайбрейк = 1 гейм
        code, out, err = run_cli("research-add", fn)
        self.assertEqual(code, 0, err)
        self.assertIn("Нових матчів немає", out)
        self.assertEqual(len(self.manual_rows()), 4)

    def test_repeat_inside_one_file_is_added_once(self):
        code, out, err = run_cli("research-add", self.add_file([row(), row(), row(winner=FAV_A, loser=NEW)]))
        self.assertEqual(code, 0, err)
        self.assertIn("рядок 3 пропущено", out)
        self.assertEqual(len(self.manual_rows()), 1)

    def test_errors_write_nothing_and_name_rows(self):
        tomorrow = (TODAY + datetime.timedelta(days=1)).isoformat()
        bad = [row(date=tomorrow), row(date="12.11.2026"), row(score="6-1"), row(score="1-6 2-6"),
               row(score="6-1 6-2 DEF"),
               row(score="6-5 6-2"), row(winner=""), row(loser=NEW), row(tn=""), row(surf="пісок"), row(rnd="1/16"),
               row(rnd="R32", qual="1"), row(loser="Blinkova"), row(loser="A. / B. Pair")]
        code, _out, err = run_cli("research-add", self.add_file([row()] + bad))
        self.assertNotEqual(code, 0)
        self.assertIn("нічого не записано", err)
        for n in range(3, 3 + len(bad)):
            self.assertIn(f"рядок {n}:", err)
        self.assertNotIn("рядок 2:", err)
        self.assertEqual(self.manual_files(), [])
        self.assertFalse(os.path.exists(self.path("data", ".fs_seen")))

    def test_empty_template_and_missing_column(self):
        code, out, err = run_cli("research-add", self.add_file([]))
        self.assertEqual(code, 0, err)
        self.assertIn("додавати нічого", out)
        code, _out, err = run_cli("research-add", self.add_file([["a", "b"]], header=["date", "winner"]))
        self.assertNotEqual(code, 0)
        self.assertIn("бракує колонок", err)

    def test_semicolon_file_from_excel(self):
        code, _out, err = run_cli("research-add", self.add_file([row()], delimiter=";"))
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.manual_rows()), 1)

    def refused(self, rows, *needles):
        before = self.manual_rows()
        code, _out, err = run_cli("research-add", self.add_file(rows))
        self.assertNotEqual(code, 0, rows)
        for needle in needles:
            self.assertIn(needle, err)
        self.assertEqual(self.manual_rows(), before)

    def added(self, rows):
        code, out, err = run_cli("research-add", self.add_file(rows))
        self.assertEqual(code, 0, err)
        return out

    def test_ambiguous_name_is_reported_not_guessed(self):
        self.write_data([(ago(200 + 20 * i), "Maria Ivanova", FAV_A, "6-1 6-1") for i in range(6)]
                        + [(ago(100), "Marina Ivanova", FAV_A, "6-1 6-1")])
        # імпорт узяв би Maria (матчів набагато більше); тут не вгадуємо
        self.refused([row(loser="Ivanova M.")], "рядок 2:", "Marina Ivanova", "Maria Ivanova")

    def test_other_spellings_map_to_the_known_player(self):
        self.write_data([(ago(300), "Maria Ivanova", "Iga Swiatek", "6-1 6-1"),
                         (ago(280), "Petrova O.", "Felitsata Dorofeeva Rybas", "6-1 6-1")])
        out = self.added([row(winner="M. Ivanova", loser="Świątek I.", date=ago(60)),
                          row(winner="Petrova, O.", loser="Dorofeeva-Rybas F.", date=ago(40))])
        self.assertEqual([(r["winner_name"], r["loser_name"]) for r in self.manual_rows()],
                         [("Maria Ivanova", "Iga Swiatek"), ("Petrova O.", "Felitsata Dorofeeva Rybas")])
        for line in ("«M. Ivanova» -> Maria Ivanova", "«Świątek I.» -> Iga Swiatek", "«Petrova, O.» -> Petrova O.",
                     "«Dorofeeva-Rybas F.» -> Felitsata Dorofeeva Rybas"):
            self.assertIn(line, out)
        self.assertNotIn("Нових для бази імен", out)

    def test_matching_rules(self):
        base = known("Ivanova M.", "Anna Maria Smith", "Iga Świątek", "Dorofeeva-Rybas F.", "A Reum Kim",
                     "Julia Konishi Camargo Silva")
        same = {"Ivanova, M.": "Ivanova M.", "M. Ivanova": "Ivanova M.", "ivanova m": "Ivanova M.",
                "anna maria smith": "Anna Maria Smith", "Smith A.": "Anna Maria Smith", "Swiatek I.": "Iga Świątek",
                "I.Swiatek": "Iga Świątek", "Dorofeeva Rybas F.": "Dorofeeva-Rybas F.", "A Reum Kim": "A Reum Kim",
                "Konishi Silva J.": "Julia Konishi Camargo Silva"}
        for typed, want in same.items():
            self.assertEqual(nm.resolve(typed, base), (want, False), typed)
        for bad in ("Maria Ivanova", "Ivanova Maria", "Felitsata Dorofeeva-Rybas", "Smith Anna Maria", "Anna Smith",
                    "Swiatek Iga", "Konishi J.", "Julia Silva", "Ivanova", "Newgirl, Zed", "A. / B. Pair"):
            with self.assertRaises(ValueError, msg=bad):
                nm.resolve(bad, base)
        self.assertEqual(nm.resolve("Li Na", base), ("Li Na", True))
        self.assertEqual(nm.resolve("Z. Newgirl", base), ("Newgirl Z.", True))
        self.assertEqual(nm.resolve("Newgirl, Z", base), ("Newgirl Z.", True))

    def test_real_base_names_resolve_to_themselves_and_by_initial(self):
        base = research._base_names(load_matches(), [])
        for name in list(base.count)[:60]:
            self.assertEqual(nm.resolve(name, base), (name, False))
            first, last = name.split()
            for typed in (f"{last} {first[0]}.", f"{first[0]}. {last}", f"{last}, {first[0]}."):
                self.assertEqual(nm.resolve(typed, base), (name, False), typed)

    def test_two_spellings_of_new_player_in_one_file_are_refused(self):
        for other in ("Newgirl Zed", "Newgirl Z.", "Z. Newgirl"):
            self.refused([row(), row(winner=FAV_B, loser=other, date=ago(40))], "рядок 3:")
            self.refused([row(winner=other), row(winner=FAV_B, loser=NEW, date=ago(40))], "рядок")

    def test_case_and_diacritics_of_new_player_are_merged(self):
        out = self.added([row(), row(winner=FAV_B, loser="ZED NEWGIRL", date=ago(40)),
                          row(winner="Żed Newgirl", loser="Playerzz Rival", date=ago(60))])
        names = {r[k] for r in self.manual_rows() for k in ("winner_name", "loser_name")}
        self.assertEqual(names, {NEW, FAV_A, FAV_B, "Playerzz Rival"})
        self.assertIn("«ZED NEWGIRL» -> Zed Newgirl (нова)", out)

    def test_abbreviated_new_player_spellings_are_merged(self):
        self.added([row(winner="Newgirl Z."), row(winner="Z. Newgirl", loser=FAV_B, date=ago(40)),
                    row(winner="Newgirl, Z", loser="Playerzz Rival", date=ago(60))])
        self.assertEqual({r["winner_name"] for r in self.manual_rows()}, {"Newgirl Z."})
        self.refused([row(winner="Other Q.", loser="Other, Q", date=ago(90))], "рядок 2:", "та сама гравчиня")

    def test_repeat_inside_file_is_found_by_resolved_names(self):
        out = self.added([row(loser=FAV_A), row(loser="Blinkova A.", date=ago(4)),
                          row(winner="zed newgirl", loser="A. Blinkova", date=ago(5))])
        self.assertIn("рядок 3 пропущено", out)
        self.assertIn("рядок 4 пропущено", out)
        self.assertEqual(len(self.manual_rows()), 1)

    def test_rematch_next_week_inside_file_is_written(self):
        """Сторінка ITF датує матч понеділком тижня: реванш на сусідньому тижні того самого курорту — рівно 7 днів
        (Mincheva — Osafune, W15 Hong Kong, 11.12.2026). Дубль — та сама пара в межах 10 днів і той самий матч: та сама
        переможниця й той самий рахунок, або той самий день (той самий турнір)."""
        out = self.added([row(loser=FAV_A, date=ago(14)),
                          row(loser=FAV_A, date=ago(7), score="6-0 6-1"),              # реванш: інший рахунок
                          row(winner=FAV_A, loser=NEW, date=ago(21)),                  # реванш: інша переможниця
                          row(loser="Blinkova A.", date=ago(12)),                      # той самий матч, що рядок 2
                          row(winner=FAV_A, loser=NEW, date=ago(21), score="6-4 6-4")])  # той самий день, що рядок 4
        self.assertIn("рядок 5 пропущено: той самий матч у межах 10 днів, як у рядку 2", out)
        self.assertIn("рядок 6 пропущено: той самий матч у межах 10 днів, як у рядку 4", out)
        self.assertEqual(sorted((r["winner_name"], r["tourney_date"], r["score"]) for r in self.manual_rows()),
                         sorted([(NEW, ago(14).replace("-", ""), "6-1 6-2"), (NEW, ago(7).replace("-", ""), "6-0 6-1"),
                                 (FAV_A, ago(21).replace("-", ""), "6-1 6-2")]))

    def test_lucky_loser_rematch_in_one_week_is_written(self):
        """Q2 і R32 одного тижня (той самий понеділок на сторінці ITF, щасливий лузер: Mushika — Allen, W35 Weston,
        07.12.2026) — два матчі; той самий день і той самий раунд з іншим рахунком — копія."""
        out = self.added([row(loser=FAV_A, rnd="q2", qual="1"), row(loser=FAV_A, score="7-5 4-1 ret."),
                          row(winner=FAV_A, loser=NEW, score="6-4 6-4")])
        self.assertIn("рядок 4 пропущено: той самий матч у межах 10 днів, як у рядку 3", out)
        self.assertEqual(sorted((r["round"], r["score"]) for r in self.manual_rows()),
                         [("Q2", "6-1 6-2"), ("R32", "7-5 4-1 RET")])

    def test_rematch_against_base_is_written(self):
        """Проти бази — те саме правило (flashscore.is_repeat, лише для research-add); нерозібраний рахунок бази —
        за парою й датою, як раніше."""
        self.write_data([(ago(30), FAV_B, FAV_A, "6-3 6-3"), (ago(60), FAV_B, FAV_A, "UNK")])
        out = self.added([row(winner=FAV_B, loser=FAV_A, date=ago(36), score="6-3 6-3"),    # той самий матч
                          row(winner=FAV_A, loser=FAV_B, date=ago(23), score="6-2 6-2"),    # реванш через тиждень
                          row(winner=FAV_B, loser=FAV_A, date=ago(30), score="6-0 6-0"),    # той самий день
                          row(winner=FAV_B, loser=FAV_A, date=ago(55), score="6-4 6-4")])   # рахунок бази не розібрано
        self.assertIn("вже є в базі Sackmann 3", out)
        self.assertEqual([(r["winner_name"], r["score"]) for r in self.manual_rows()], [(FAV_A, "6-2 6-2")])

    def test_new_names_are_checked_against_data_before_build(self):
        self.added([row()])
        self.refused([row(winner="Newgirl Zed", loser=FAV_B, date=ago(40))], "Zed Newgirl")
        out = self.added([row(winner="Newgirl Z.", loser=FAV_B, date=ago(60))])
        self.assertIn("«Newgirl Z.» -> Zed Newgirl", out)
        self.assertEqual([r["winner_name"] for r in self.manual_rows()], [NEW, NEW])

    def test_walkover_is_not_doubled_by_another_spelling(self):
        self.added([row(loser=FAV_A, score="W/O")])
        out = self.added([row(winner="Newgirl Z.", loser="Blinkova A.", score="WO")])
        self.assertIn("такий W/O уже є в базі", out)
        self.assertEqual(len(self.manual_rows()), 1)
        # W/O з іншого джерела (без номера в .fs_seen) і з сусідньою датою теж рахується
        self.write_data([(ago(100), FAV_B, FAV_A, "W/O")])
        out = self.added([row(winner="Heddar H.", loser="Blinkova A.", score="W/O", date=ago(98))])
        self.assertIn("такий W/O уже є в базі", out)
        self.assertEqual(len(self.manual_rows()), 1)

    def test_walkover_id_comes_from_resolved_names(self):
        self.added([row(winner="Heddar H.", loser="Blinkova A.", score="W/O")])
        first = self.manual_rows()[0]["match_id"]
        self.assertTrue(first.startswith("manual:"))
        for f in self.manual_files():
            os.remove(f)
        out = self.added([row(winner=FAV_B, loser=FAV_A, score="W/O")])       # той самий номер: .fs_seen ловить
        self.assertIn("вже імпортовані 1", out)

    def test_new_column_declares_a_namesake(self):
        self.write_data([(ago(300), "Ivanova M.", "Marina Ivanova", "6-1 6-1")])
        self.refused([row(winner="Maria Ivanova")], "колонці new")
        self.refused([row(winner="Ivanova X.", new="winner")], "повне ім'я")
        self.refused([row(winner="Maria Ivanova", new="так")], "new «так»")
        # нова тезка в тому ж файлі робить скорочене ім'я неоднозначним
        self.refused([row(winner="Maria Ivanova", new="winner"), row(winner="Ivanova M.", date=ago(40))], "рядок 3:")
        rows = [row(winner="Maria Ivanova", new="winner"), row(winner=FAV_B, loser="maria ivanova", date=ago(40))]
        out = self.added(rows)
        self.assertIn("Нових для бази імен: Maria Ivanova", out)
        got = self.manual_rows()
        self.assertEqual((got[0]["winner_name"], got[1]["loser_name"]), ("Maria Ivanova", "Maria Ivanova"))
        out = self.added(rows)                                   # повтор того самого файлу не помиляється й не подвоює
        self.assertIn("Нових матчів немає", out)
        self.assertEqual(len(self.manual_rows()), 2)

    def links_cleanup(self):
        path = self.path("name_links.csv")
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))

    def test_translit_candidate_is_a_similar_record_until_owner_decides(self):
        self.links_cleanup()
        base = known("Darya Volkova", "Karman Thandi", "Vaidehi Chaudhari")
        for bad in ("Daria Volkova", "Karman Kaur Thandi", "Vaidehee Chaudhari"):
            with self.assertRaises(ValueError, msg=bad) as e:
                nm.resolve(bad, base)
            self.assertIn(f'name-link "{bad}"', str(e.exception))
        self.assertIn("(інша транслітерація)", str(self.raises(lambda: nm.resolve("Daria Volkova", base))))
        self.assertEqual(nm.resolve("Daria Volkova", base, links=False, translit=False), ("Daria Volkova", True))
        L.append_link("Daria Volkova", "Darya Volkova", L.SAME)
        L.append_link("Karman Kaur Thandi", "Karman Thandi", L.OTHER)
        base = known("Darya Volkova", "Karman Thandi", "Vaidehi Chaudhari")      # рішення читаються раз на індекс
        self.assertEqual(nm.resolve("Daria Volkova", base), ("Darya Volkova", False))
        self.assertEqual(nm.resolve("DARIA volkova", base), ("Darya Volkova", False))
        self.assertEqual(nm.resolve("Karman Kaur Thandi", base), ("Karman Kaur Thandi", True))
        with self.assertRaises(ValueError):
            nm.resolve("Karman Kaur Thandi", base, links=False)
        self.assertEqual(research._resolve_junior("Daria Volkova", base), ("Darya Volkova", True))

    def raises(self, fn):
        with self.assertRaises(ValueError) as e:
            fn()
        return e.exception

    def test_research_add_with_translit_name_and_decision(self):
        self.links_cleanup()
        self.write_data([(ago(300), "Darya Volkova", FAV_A, "6-1 6-1")])
        self.refused([row(winner="Daria Volkova")], 'name-link "Daria Volkova" "Darya Volkova"')
        L.append_link("Daria Volkova", "Darya Volkova", L.SAME)
        out = self.added([row(winner="Daria Volkova")])
        self.assertIn("«Daria Volkova» -> Darya Volkova", out)
        self.assertEqual(self.manual_rows()[0]["winner_name"], "Darya Volkova")

    def test_match_under_abbreviated_record_is_not_doubled(self):
        """Імпорт записав «Roussou F.» з днем матчу; рядок сторінки ITF — понеділок тижня, повне ім'я з new."""
        self.write_data([(ago(30), "Roussou F.", FAV_A, "6-1 6-1")])
        out = self.added([row(winner="Fani Roussou", new="winner", date=ago(35), score="6-1 6-1"),
                          row(winner="Fani Roussou", loser=FAV_B, new="winner", date=ago(35), score="6-3 6-3")])
        self.assertIn("рядок 2 пропущено: матч уже є в базі під іншим записом гравчині (Anna Blinkova — Roussou F.)",
                      out)
        self.assertEqual([(r["winner_name"], r["loser_name"]) for r in self.manual_rows()], [("Fani Roussou", FAV_B)])

    def test_abbreviation_with_other_initial_is_not_the_same_match(self):
        """Той самий рахунок, але скорочення іншої людини ('Roussou M.' не підходить до 'Fani Roussou') — не дубль:
        м'яке правило відсіву — прізвище + ініціал, а не будь-яка 'Roussou X.' (11.12.2026)."""
        self.write_data([(ago(30), "Roussou M.", FAV_A, "6-1 6-1"), (ago(400), "Fiona Roussou", FAV_B, "6-1 6-1")])
        out = self.added([row(winner="Fani Roussou", new="winner", date=ago(35), score="6-1 6-1")])
        self.assertNotIn("під іншим записом", out)
        self.assertEqual([r["winner_name"] for r in self.manual_rows()], ["Fani Roussou"])

    def test_match_under_linked_spelling_is_not_doubled(self):
        self.links_cleanup()
        self.write_data([(ago(30), "Daria Volkova", FAV_A, "6-1 6-1"), (ago(200), "Darya Volkova", FAV_B, "6-1 6-1")])
        L.append_link("Daria Volkova", "Darya Volkova", L.SAME)
        out = self.added([row(winner="Darya Volkova", date=ago(35), score="6-1 6-1"),
                          row(winner="Darya Volkova", date=ago(80))])
        self.assertIn("рядок 2 пропущено: матч уже є в базі під іншим записом гравчині", out)
        self.assertEqual(len(self.manual_rows()), 1)                    # другий рядок — інший тиждень

    def test_rematch_under_abbreviated_record_is_kept(self):
        """Під іншим записом той самий матч — лише та сама переможниця й той самий рахунок: реванш у вікні −16…+10 днів
        (інший рахунок чи інша переможниця) — інший матч, рядок не губиться."""
        self.write_data([(ago(30), "Roussou F.", FAV_A, "6-1 6-1"), (ago(30), FAV_B, "Roussou F.", "6-2 6-2")])
        out = self.added([row(winner="Fani Roussou", new="winner", date=ago(35), score="6-3 6-4"),
                          row(winner="Fani Roussou", loser=FAV_B, new="winner", date=ago(35), score="6-2 6-2")])
        self.assertNotIn("під іншим записом", out)
        self.assertEqual(sorted((r["winner_name"], r["loser_name"], r["score"]) for r in self.manual_rows()),
                         [("Fani Roussou", FAV_A, "6-3 6-4"), ("Fani Roussou", FAV_B, "6-2 6-2")])

    def test_same_match_under_abbreviation_with_other_full_namesakes_is_not_doubled(self):
        """«Чи матч уже є в базі» — не «чи зіллє build записи»: «Anna Filipa Roussou» чи «Fiona Roussou» теж підходять
        до «Roussou F.», і build запис не зіллє, але та сама переможниця й той самий рахунок у тижневому вікні — той
        самий матч: рядок не пишеться (інакше в FAV_A дві поразки, а копію _fs_ build не відсіє)."""
        for other in ("Anna Filipa Roussou", "Fiona Roussou"):
            for f in self.manual_files():
                os.remove(f)
            self.write_data([(ago(30), "Roussou F.", FAV_A, "6-1 6-1"), (ago(400), other, FAV_B, "6-1 6-1")])
            out = self.added([row(winner="Fani Roussou", new="winner", date=ago(35), score="6-1 6-1")])
            self.assertIn("рядок 2 пропущено: матч уже є в базі під іншим записом гравчині", out, other)
            self.assertEqual(self.manual_rows(), [], other)

    def test_retired_and_match_tiebreak_under_abbreviated_record(self):
        """_score_sig: RET збігається з RET (сети недограного матчу в базі обнулено), але не з дограним матчем;
        матч-тай-брейк «10-7» і «[10-7]» — той самий сет (1, 0)."""
        self.write_data([(ago(30), "Roussou F.", FAV_A, "6-2 2-0 RET"), (ago(30), "Roussou F.", FAV_B, "6-3 4-6 10-7")])
        out = self.added([row(winner="Fani Roussou", new="winner", date=ago(35), score="6-2 1-0 ret."),
                          row(winner="Fani Roussou", loser=FAV_B, new="winner", date=ago(35), score="6-3 4-6 [10-7]")])
        self.assertEqual(out.count("під іншим записом гравчині"), 2, out)
        self.assertEqual(self.manual_rows(), [])
        for f in glob.glob(self.path("data", ".fs_seen")):
            os.remove(f)
        out = self.added([row(winner="Fani Roussou", new="winner", date=ago(35), score="6-2 6-0")])
        self.assertNotIn("під іншим записом", out)                         # дограний матч проти RET — інший
        self.assertEqual(len(self.manual_rows()), 1)

    def test_refused_link_is_not_an_alias(self):
        """Рішення same для скороченого запису, якому підходить ще одна повна тезка, не діє і для відсіву дублів
        (link_refusal, як у resolve). «Volkowa D.» — інше написання, тож за самим скороченням (short_of) аліасом
        «Darya Volkova» він не буває: лише через рішення власника."""
        self.links_cleanup()
        L.append_link("Volkowa D.", "Darya Volkova", L.SAME)
        alone = known("Volkowa D.", "Darya Volkova")
        self.assertEqual(research._aliases("Darya Volkova", alone), {"darya volkova", "volkowa d"})
        rival = known("Volkowa D.", "Darya Volkova", "Diana Volkowa")
        self.assertTrue(nm.link_refusal("Volkowa D.", "Darya Volkova", rival))
        self.assertEqual(research._aliases("Darya Volkova", rival), {"darya volkova"})

    def test_link_for_abbreviation_that_fits_two_full_names_is_not_applied(self):
        """Рішення same для скороченого «Ivanova M.» не діє, якщо скороченню підходить ще одна повна тезка (як у build,
        data._abbrev_others): помилка з поясненням, а не мовчазне злиття історій."""
        self.links_cleanup()
        L.append_link("Ivanova M.", "Maria Ivanova", L.SAME)
        self.assertEqual(nm.linked("Ivanova M.", known("Maria Ivanova", FAV_A)), "Maria Ivanova")
        base = known("Maria Ivanova", "Margarita Ivanova")
        self.assertIsNone(nm.linked("Ivanova M.", base))
        msg = str(self.raises(lambda: nm.resolve("Ivanova M.", base)))
        self.assertIn("неоднозначно", msg)
        self.assertIn("рішення name-link «Ivanova M.» -> «Maria Ivanova» не застосовано", msg)
        self.assertIn("Margarita Ivanova", msg)
        base = known("Maria Ivanova", "Anna Margarita Ivanova")          # ініціал не першого слова: build теж бачить
        self.assertIsNone(nm.linked("Ivanova M.", base))
        self.assertEqual(nm.resolve("Ivanova M.", base), ("Maria Ivanova", False))   # правило research-add — як було

    def test_broken_name_links_file_does_not_stop_research_add_or_prepare(self):
        """name_links.csv, збережений Excel у cp1250: research-add і список пар auto --prepare працюють без рішень,
        попередження — одне."""
        self.links_cleanup()
        with open(self.path("name_links.csv"), "wb") as f:
            f.write("name,base_name,decision,date\r\nŠárka Nováková,Sarka Novakova,same,2026-12-11\r\n"
                    .encode("cp1250"))
        with mock.patch.object(data, "_LINKS_WARNED", set()):
            out = self.added([row(), row(winner=FAV_B, loser="Daria Volkova", date=ago(9))])
        self.assertEqual(out.count("name_links.csv не прочитано"), 1, out)
        self.assertEqual(len(self.manual_rows()), 2)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            res = research.prepare_list([item("Newgirl Z.", FAV_B), item("Daria Volkowa", FAV_A)],
                                        min_share=0.0, min_score=0.0)
        gaps = {p.name: p.gaps for rp in res.pairs for p in rp.players}
        self.assertIn("Newgirl Z.", gaps)

    def test_two_new_marks_with_swapped_words_are_refused(self):
        self.refused([row(winner=NEW, new="winner"), row(winner="Newgirl Zed", new="winner", date=ago(40))], "рядок 3:")


class ResearchAddLevel(ResearchBase):
    """Колонка level: матч WTA має записатися з кодом рівня WTA, а не 'S' (load_matches вважав би 'S' за ITF)."""

    def test_levels_are_mapped_and_wta_is_not_itf(self):
        cases = [("WTA250", "I"), ("wta 500", "P"), ("WTA 1000", "PM"), ("Grand Slam", "G"), ("gs", "G"),
                 ("WTA125", "C"), ("pm", "PM"), ("i", "I"), ("W15", "15"), ("15", "15"), ("W100", "100")]
        rows = [row(winner=FAV_B, loser=FAV_A, tn=f"Open{i}", level=lv, date=ago(3 + 15 * i))
                for i, (lv, _code) in enumerate(cases)]
        code, out, err = run_cli("research-add", self.add_file(rows))
        self.assertEqual(code, 0, err)
        self.assertIn(f"Додано матчів: {len(cases)}", out)
        got = {r["tourney_name"]: r["tourney_level"] for r in self.manual_rows()}
        self.assertEqual(got, {f"Open{i}": code for i, (_lv, code) in enumerate(cases)})
        by = {m["date"]: m for m in load_matches() if m["fs"] and m["w"] == FAV_B and m["l"] == FAV_A}
        for i, (lv, want) in enumerate(cases):
            m = by[int(ago(3 + 15 * i).replace("-", ""))]
            self.assertEqual((m["lvl"], m["itf"]), (want, want.isdigit()), lv)

    def test_itf_without_level_is_as_before(self):
        code, _out, err = run_cli("research-add", self.add_file([row(), row(winner=FAV_B, tn="w35 Monastir",
                                                                            date=ago(30))]))
        self.assertEqual(code, 0, err)
        self.assertEqual([r["tourney_level"] for r in self.manual_rows()], ["15", "35"])
        self.assertTrue(all(m["itf"] for m in load_matches() if m["fs"]))

    def test_bad_or_missing_level_writes_nothing(self):
        bad = [row(tn="WTA Hua Hin"), row(tn="Hua Hin", level="WTA300"), row(tn="Hua Hin", level="125"),
               row(tn="W15 Antalya", level="J300")]
        code, _out, err = run_cli("research-add", self.add_file([row()] + bad))
        self.assertNotEqual(code, 0)
        self.assertIn("рядок 3: турнір «WTA Hua Hin» не схожий на ITF (W15 …): вкажи level (WTA250…, GS, BJK, W15)", err)
        self.assertIn("рядок 4: level «WTA300»", err)
        self.assertIn("рядок 5: level «125»", err)
        self.assertIn("рядок 6: level «J300»", err)
        self.assertNotIn("рядок 2:", err)
        self.assertEqual(self.manual_files(), [])

    def test_wta_codes_only_for_manual_import(self):
        from itfbot.integrations.flashscore import _fs_level
        for lv in ("I", "P", "PM", "G"):                  # Cito та інші джерела: як раніше, за назвою або 'S'
            self.assertEqual(_fs_level({"level": lv, "tournament": "Hua Hin"}), "S")
            self.assertEqual(_fs_level({"level": lv, "tournament": "W35 Hua Hin"}), "35")
            self.assertEqual(_fs_level({"level": lv, "tournament": "Hua Hin"}, True), lv)
        self.assertEqual(_fs_level({"level": "C", "tournament": "Hua Hin"}), "C")
        self.assertEqual(_fs_level({"level": "D", "tournament": "Hua Hin"}, True), "D")       # BJK Cup (09.12.2026)
        self.assertEqual(_fs_level({"level": "D", "tournament": "Hua Hin"}), "S")             # Cito — як раніше
        self.assertEqual(_fs_level({"level": "X", "tournament": "Hua Hin"}, True), "S")
        # Cito: I/D/F — лише з категорією турніру, що їх підтверджує (09.12.2026)
        for lv, cat in (("I", "wta_tour"), ("D", "billie_jean_king_cup"), ("F", "tour_finals")):
            self.assertEqual(_fs_level({"level": lv, "tournament": "Hong Kong", "tournamentCategory": cat}), lv)
            self.assertEqual(_fs_level({"level": lv, "tournament": "Hong Kong", "tournamentCategory": "itf"}), "S")
        self.assertEqual(_fs_level({"level": "P", "tournament": "Hua Hin", "tournamentCategory": "wta_tour"}), "S")

    def test_bjk_cup_and_finals_levels(self):
        rows = [row(winner=FAV_B, loser=FAV_A, tn="BJK Cup Group II", level="BJK"),
                row(winner=FAV_B, loser=FAV_A, tn="WTA Finals", level="finals", date=ago(30))]
        code, _out, err = run_cli("research-add", self.add_file(rows))
        self.assertEqual(code, 0, err)
        self.assertEqual(sorted(r["tourney_level"] for r in self.manual_rows()), ["D", "F"])
        self.assertFalse(any(m["itf"] for m in load_matches() if m["fs"]))

    def test_old_row_without_level_already_in_base_is_skipped(self):
        """forecast щодня проганяє весь research_add.csv: старий рядок без level (до 08.12.2026), чий матч уже в базі,
        не повинен блокувати файл; новий такий рядок — як і раніше, помилка."""
        self.write_data([(ago(5), FAV_B, FAV_A, "6-1 6-2")])
        old = row(winner=FAV_B, loser=FAV_A, tn="BJK Cup Group II", date=ago(3))
        code, out, err = run_cli("research-add", self.add_file([old, row(date=ago(40))]))
        self.assertEqual(code, 0, err)
        self.assertIn("рядок 2 пропущено: матч уже є в базі (level для нього не потрібен)", out)
        self.assertEqual([r["tourney_name"] for r in self.manual_rows()], ["W15 Antalya"])
        far = row(winner=FAV_B, loser=FAV_A, tn="BJK Cup Group II", date=ago(30))      # пари в базі поруч немає
        code, _out, err = run_cli("research-add", self.add_file([far]))
        self.assertNotEqual(code, 0)
        self.assertIn("рядок 2: турнір «BJK Cup Group II» не схожий на ITF", err)


KID = "Kid Juniorova"


class ResearchAddJunior(ResearchBase):
    def junior_files(self):
        return sorted(glob.glob(self.path("data", "junior", "*.csv")))

    def junior_rows(self):
        out = []
        for fn in self.junior_files():
            with open(fn, newline="", encoding="utf-8") as f:
                out += list(csv.DictReader(f))
        return out

    def add(self, rows):
        return run_cli("research-add", self.add_file(rows), "--junior")

    def refused(self, rows, *needles):
        before = self.junior_rows()
        code, _out, err = self.add(rows)
        self.assertNotEqual(code, 0, rows)
        for needle in needles:
            self.assertIn(needle, err)
        self.assertEqual(self.junior_rows(), before)

    def test_written_apart_from_the_base(self):
        rows = [row(winner=FAV_B, loser=KID, tn="J300 Offenbach", level="j300", score="6-3 4-6 10-7"),
                row(winner="Blinkova A.", loser="Kid Other", tn="WTA Hua Hin", date=ago(20))]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            added = research.research_add_cmd(argparse.Namespace(file=self.add_file(rows), junior=True))
        out = out.getvalue()
        self.assertEqual(added, 2)
        fn, = self.junior_files()
        self.assertEqual(os.path.basename(fn), f"wta_junior_{TODAY.strftime('%Y%m%d')}.csv")
        with open(fn, newline="", encoding="utf-8") as f:
            self.assertEqual(next(csv.reader(f)), FS_HEADER)
        got = [(r["winner_name"], r["loser_name"], r["tourney_level"], r["score"], r["round"])
               for r in self.junior_rows()]
        self.assertEqual(got, [(FAV_B, KID, "J300", "6-3 4-6 10-7", "R32"), (FAV_A, "Kid Other", "", "6-1 6-2", "R32")])
        for line in (f"«{FAV_B}» -> {FAV_B} (база)", f"«Blinkova A.» -> {FAV_A} (база)",
                     f"«{KID}» — немає в базі, юніорська суперниця", "Записано юніорських матчів: 2",
                     "build для них не потрібен"):
            self.assertIn(line, out)
        # у базу нічого: ні data/*.csv, ні .fs_seen, і load_matches юніорок не бачить
        self.assertEqual(self.manual_files(), [])
        self.assertEqual(glob.glob(self.path("data", "*junior*")), [self.path("data", "junior")])
        self.assertFalse(os.path.exists(self.path("data", ".fs_seen")))
        self.assertFalse({KID, "Kid Other"} & {n for m in load_matches() for n in (m["w"], m["l"])})
        jun = junior.load()
        self.assertEqual([(m["w"], m["l"], m["gw"], m["gl"]) for m in jun[KID]], [(FAV_B, KID, 10, 9)])
        self.assertEqual(len(jun[FAV_A]), 1)

    def test_repeat_is_not_written_and_spelling_is_kept(self):
        rows = [row(winner=FAV_B, loser=KID)]
        self.assertEqual(self.add(rows)[0], 0)
        code, out, err = self.add(rows)
        self.assertEqual(code, 0, err)
        self.assertIn("рядок 2 пропущено: той самий матч у межах 10 днів уже є в junior/", out)
        self.assertIn("Нових юніорських матчів немає", out)
        code, out, err = self.add([row(winner="Heddar H.", loser="KID JUNIOROVA", date=ago(8)),
                                   row(winner=FAV_B, loser="kid juniorova", date=ago(60)),
                                   row(winner=FAV_B, loser=KID, date=ago(62))])
        self.assertEqual(code, 0, err)
        self.assertIn("рядок 2 пропущено", out)
        self.assertIn("рядок 4 пропущено: той самий матч у межах 10 днів, як у рядку 3", out)
        self.assertIn("«kid juniorova» -> Kid Juniorova — немає в базі", out)
        self.assertEqual([(r["winner_name"], r["loser_name"]) for r in self.junior_rows()],
                         [(FAV_B, KID), (FAV_B, KID)])
        self.assertEqual(len(self.junior_files()), 2)

    def test_rematch_against_junior_is_written(self):
        """Проти data/junior — те саме правило, що для бази: реванш (інша переможниця чи інший рахунок) пишеться, той
        самий матч — ні; нерозібраний рахунок у data/junior — за парою й датою, як раніше."""
        self.assertEqual(self.add([row(winner=FAV_B, loser=KID, date=ago(14))])[0], 0)
        os.makedirs(self.path("data", "junior"), exist_ok=True)
        with open(self.path("data", "junior", "wta_junior_old.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(FS_HEADER)
            w.writerow([ago(40).replace("-", ""), "J300 Old", "J300", "Clay", FAV_B, KID, "UNK", 3, "", "", "R32", ""])
        code, out, err = self.add([row(winner=KID, loser=FAV_B, date=ago(7)),                 # інша переможниця
                                   row(winner=FAV_B, loser=KID, date=ago(21), score="6-3 6-3"),  # інший рахунок
                                   row(winner=FAV_B, loser=KID, date=ago(12)),                # той самий матч
                                   row(winner=KID, loser=FAV_B, date=ago(42), score="6-4 6-4")])  # рахунок UNK
        self.assertEqual(code, 0, err)
        self.assertIn("рядок 4 пропущено: той самий матч у межах 10 днів уже є в junior/", out)
        self.assertIn("рядок 5 пропущено: той самий матч у межах 10 днів уже є в junior/", out)
        self.assertEqual(sorted((r["winner_name"], r["score"]) for r in self.junior_rows() if r["score"] != "UNK"),
                         [(FAV_B, "6-1 6-2"), (FAV_B, "6-3 6-3"), (KID, "6-1 6-2")])

    def test_junior_match_is_not_doubled_after_owner_link(self):
        """Юніорський матч записано під «Maria Ivanowa», потім власник зв'язав її з «Maria Ivanova» (name-link): той
        самий рядок під новим іменем — повтор, реванш — ні."""
        path = self.path("name_links.csv")
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        self.write_data([(ago(300), "Maria Ivanova", FAV_A, "6-1 6-1")])
        self.assertEqual(self.add([row(winner=FAV_B, loser="Maria Ivanowa", date=ago(40))])[0], 0)
        self.assertEqual(self.junior_rows()[0]["loser_name"], "Maria Ivanowa")
        L.append_link("Maria Ivanowa", "Maria Ivanova", L.SAME)
        code, out, err = self.add([row(winner=FAV_B, loser="Maria Ivanova", date=ago(40)),
                                   row(winner=FAV_B, loser="Maria Ivanowa", date=ago(40)),
                                   row(winner="Maria Ivanova", loser=FAV_B, date=ago(33))])
        self.assertEqual(code, 0, err)
        self.assertEqual([(r["winner_name"], r["loser_name"]) for r in self.junior_rows()],
                         [(FAV_B, "Maria Ivanowa"), ("Maria Ivanova", FAV_B)], out)

    def test_similar_record_is_a_junior_opponent_not_an_error(self):
        self.write_data([(ago(300), "Maria Ivanova", FAV_A, "6-1 6-1")])
        code, out, err = self.add([row(winner=FAV_B, loser="Ivanova Maria")])
        self.assertEqual(code, 0, err)
        self.assertIn("«Ivanova Maria» — немає в базі", out)
        self.assertEqual(self.junior_rows()[0]["loser_name"], "Ivanova Maria")

    def test_errors(self):
        self.refused([row(winner="Kid One", loser=KID)], "рядок 2: жодної гравчині з бази: юніорські матчі потрібні "
                                                         "лише для гравчинь бази")
        self.refused([row(winner=FAV_B, loser=KID, new="loser")], "рядок 2: new «loser»: у режимі --junior")
        self.refused([row(winner=FAV_B, loser=KID, date="12.11.2026")], "рядок 2: дата")
        self.refused([row(winner=FAV_B, loser="Kid")], "рядок 2:", "«Kid»")
        self.write_data([(ago(200), "Maria Ivanova", FAV_A, "6-1 6-1"), (ago(100), "Marina Ivanova", FAV_A, "6-1 6-1")])
        self.refused([row(winner="Ivanova M.", loser=KID)], "рядок 2:", "неоднозначно", "Maria Ivanova",
                     "Marina Ivanova")
        self.assertEqual(self.junior_files(), [])

    def test_player_known_only_by_abbreviated_record(self):
        """Гравчиня з дорослих рядків (research_add.csv), яка в базі лише «Roussou F.» (build зіллє запис з «Fani
        Roussou»): юніорський рядок — під цим записом. Ім'я не з дорослих рядків до скороченого запису не прив'язується:
        юніорська суперниця «Fiona Roussou» не йде в історію дорослої «Roussou F.», а «Fani Roussou» проти юніорки —
        як і раніше, жодної гравчині з бази."""
        self.write_data([(ago(300), "Roussou F.", FAV_A, "6-1 6-1")])
        self.refused([row(winner="Fani Roussou", loser=KID)], "жодної гравчині з бази")
        code, out, err = self.add([row(winner=FAV_B, loser="Fiona Roussou", date=ago(50))])
        self.assertEqual(code, 0, err)
        self.assertIn("«Fiona Roussou» — немає в базі, юніорська суперниця", out)
        self.write_adult([row(winner="Fani Roussou", new="winner", date=ago(35), score="6-1 6-1")])
        code, out, err = self.add([row(winner="Fani Roussou", loser=KID)])
        self.assertEqual(code, 0, err)
        self.assertIn("«Fani Roussou» -> Roussou F. (база)", out)
        self.assertEqual([(r["winner_name"], r["loser_name"]) for r in self.junior_rows()],
                         [(FAV_B, "Fiona Roussou"), ("Roussou F.", KID)])

    def write_adult(self, rows):
        with open(self.path("research_add.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(research.ADD_COLS + research.ADD_OPTIONAL)
            w.writerows(rows)

    def test_forecast_import_when_adult_rows_of_the_page_player_were_skipped(self):
        """Сценарій forecast: research-itf записав дорослі й юніорські рядки «Fani Roussou»; research-add пропустив усі
        її дорослі рядки (той самий матч уже є під «Roussou F.»). research-add --junior не зупиняє запуск: рядок іде під
        «Roussou F.» (запис не однозначний — test_junior_row_of_player_from_adult_file_waits)."""
        self.write_data([(ago(30), "Roussou F.", FAV_A, "6-1 6-1")])
        self.write_adult([row(winner="Fani Roussou", new="winner", date=ago(35), score="6-1 6-1")])
        with open(self.path("research_add_junior.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(research.ADD_COLS + research.JUNIOR_OPTIONAL)
            w.writerow(row(winner="Fani Roussou", loser=KID, date=ago(400), tn="J60 Town")[:8] + [""])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(auto._forecast_import(argparse.Namespace()), 0)
        self.assertIn("під іншим записом гравчині", out.getvalue())
        self.assertEqual(self.manual_rows(), [])
        self.assertEqual([r["winner_name"] for r in self.junior_rows()], ["Roussou F."])

    def test_forecast_add_passes_its_adult_file_to_junior_rows(self):
        """forecast --add my.csv --junior-add …: юніорські рядки чекають гравчинь саме з my.csv, а не з research_add.csv
        (якого тут немає): «Fani Roussou» з my.csv знаходиться під однозначним «Roussou F.», запуск не зупиняється."""
        self.write_data([(ago(30), "Roussou F.", FAV_A, "6-1 6-1")])
        adult, junior = self.path("my_add.csv"), self.path("my_junior.csv")
        self.addCleanup(lambda: [os.remove(p) for p in (adult, junior) if os.path.exists(p)])
        with open(adult, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(research.ADD_COLS + research.ADD_OPTIONAL)
            w.writerow(row(winner="Fani Roussou", new="winner", date=ago(35), score="6-1 6-1"))
        with open(junior, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(research.ADD_COLS + research.JUNIOR_OPTIONAL)
            w.writerow(row(winner="Fani Roussou", loser=KID, date=ago(400), tn="J60 Town")[:8] + [""])
        self.assertFalse(os.path.exists(self.path("research_add.csv")))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(auto._forecast_import(argparse.Namespace(add=adult, junior_add=junior)), 0)
        self.assertEqual([r["winner_name"] for r in self.junior_rows()], ["Roussou F."])

    def test_junior_row_of_player_from_adult_file_waits(self):
        """Гравчиня з research_add.csv, якої ще немає в базі (її дорослі рядки не внесено) і запис якої не знайдено:
        юніорський рядок пропускається з поясненням і лишається у файлі, запуск не зупиняється."""
        self.write_data([(ago(30), "Roussou F.", FAV_A, "6-1 6-1"), (ago(200), "Fiona Roussou", FAV_B, "6-1 6-1")])
        self.write_adult([row(winner="Fani Roussou", new="winner", date=ago(35), score="6-1 6-1")])
        code, out, err = self.add([row(winner="Fani Roussou", loser=KID, date=ago(400))])
        self.assertEqual(code, 0, err)
        self.assertIn("рядок 2 пропущено: «Fani Roussou» ще немає в базі: внеси її дорослі рядки", out)
        self.assertIn("Нових юніорських матчів немає: 1 рядків чекають гравчиню в базі", out)
        self.assertNotIn("усе вже записано", out)
        self.assertNotIn("Зіставлено: «Fani Roussou»", out)
        self.assertEqual(self.junior_rows(), [])
        self.refused([row(winner="Kid One", loser=KID)], "жодної гравчині з бази")     # не з research_add.csv — помилка
        os.remove(self.path("research_add.csv"))                       # forecast --add: дорослі рядки з іншого файлу
        self.refused([row(winner="Fani Roussou", loser=KID, date=ago(400))], "жодної гравчині з бази")
        other = self.path("my_add.csv")
        self.addCleanup(lambda: os.path.exists(other) and os.remove(other))
        os.rename(self.add_file([row(winner="Fani Roussou", new="winner", date=ago(35), score="6-1 6-1")]), other)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            got = research.research_add_cmd(argparse.Namespace(
                file=self.add_file([row(winner="Fani Roussou", loser=KID, date=ago(400))]), junior=True,
                adult_file=other))
        self.assertEqual(got, 0)
        self.assertIn("«Fani Roussou» ще немає в базі", out.getvalue())

    def test_junior_template(self):
        self.assertTrue(research.ensure_junior_template())
        with open(self.path("research_add_junior.csv"), encoding="utf-8") as f:
            head = f.read().strip()
        self.assertEqual(head, ",".join(research.ADD_COLS + ["qual", "level"]))        # без new: у --junior це помилка
        self.assertNotIn("new", head.split(","))
        r = row(winner=FAV_B, loser=KID, tn="J60 Town", level="J60")
        with open(self.path("research_add_junior.csv"), "a", newline="", encoding="utf-8") as f:   # шаблон, заповнений
            csv.writer(f).writerow(r[:8] + r[9:])                                                # без колонки new
        code, out, err = run_cli("research-add", self.path("research_add_junior.csv"), "--junior")
        self.assertEqual(code, 0, err)
        self.assertIn("Записано юніорських матчів: 1", out)
        self.assertEqual([(x["winner_name"], x["loser_name"], x["tourney_level"]) for x in self.junior_rows()],
                         [(FAV_B, KID, "J60")])
        with open(self.path("research_add_junior.csv"), "w", encoding="utf-8") as f:
            f.write("мої дані")
        self.assertFalse(research.ensure_junior_template())
        with open(self.path("research_add_junior.csv"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "мої дані")


class ImportRound(ResearchBase):
    def test_ordinary_import_ignores_round_code(self):
        match = {"status": "finished", "winner": "home", "tour": "ITF Women", "homePlayer": FAV_B, "awayPlayer": FAV_A,
                 "score": "6-1 6-2", "date": ago(5), "tournament": "W15 X", "isQualification": True, "roundCode": "1/8"}
        with open(self.path("add.json"), "w", encoding="utf-8") as f:
            json.dump([match], f)
        code, _out, err = run_cli("import-flashscore", self.path("add.json"))
        self.assertEqual(code, 0, err)
        fn, = glob.glob(self.path("data", "wta_matches_fs_2*.csv"))
        with open(fn, newline="", encoding="utf-8") as f:
            self.assertEqual(next(csv.DictReader(f))["round"], "Q")


class FillListRecent(unittest.TestCase):
    def test_recent_is_skipped_by_schedule_and_base_name(self):
        def player(name, base):
            return research.Player(name, base, True, 0, 0, ("none",), "немає")
        sides = (player("Newgirl Z.", NEW), player("Rival R.", "Rival R."))
        pair = research.ResearchPair({}, research.WHY_MEDIAN, sides)
        res = research.Research([pair], {}, 1, {}, [])
        for key in ("Newgirl Z.", NEW):
            with mock.patch.object(apify, "_sol_cache", lambda: {key: ago(1)}):
                self.assertEqual(research.fill_list(res, 100.0)[0], ["Rival R."], key)


def ymd(y, m, d):
    return datetime.date(y, m, d).toordinal()


def months_ctx(bad=(202606, 202607, 202608, 202609, 202610), dq=None):
    """ctx без моделі: база до 09.12.2026, 3000 матчів на місяць, у місяцях bad — 300 (< 25 %: _db_gaps їх бачить)."""
    months = {}
    for y in (2024, 2025, 2026):
        for m in range(1, 13):
            if y * 100 + m <= 202611:
                months[y * 100 + m] = 300 if y * 100 + m in bad else 3000
    return {"months": months, "day": ymd(2026, 12, 9), "dq": dq}


def itf_cov():
    """dataquality.Coverage: ITF_MAIN 1500 на місяць, за 06–10.2026 — 100; кваліфікацій ITF (1000 на місяць) немає з
    01.2025 до 10.2026. Загальний лічильник months при цьому рівний (як після імпорту WTA 06–11.2026)."""
    from itfbot.dataquality import Coverage
    cov = Coverage()
    for y in (2022, 2023, 2024, 2025, 2026):
        for m in range(1, 13):
            ym = y * 100 + m
            if ym > 202611:
                continue
            cov.cnt[(ym, "ITF_MAIN")] = 100 if 202606 <= ym <= 202610 else 1500
            cov.cnt[(ym, "ITF_QUAL")] = 0 if 202501 <= ym <= 202610 else 1000
    return argparse.Namespace(cov=cov)


def prof(days, n=30):
    """Профіль core_match: n матчів, історія h — дні матчів (ordinal), останній — найпізніший."""
    days = sorted(days)
    return {"n": n, "last": days[-1] if days else 0, "h": [[d, "Opp", 1] for d in days]}


class Hole(unittest.TestCase):
    """Пробіл hole (рішення власника 10.12.2026): проміжок > HOLE_DAYS між сусідніми матчами (або останнім і днем
    матчу), що зачіпає місяці неповної бази."""
    DAY = ymd(2026, 12, 10)
    BEFORE = [ymd(2026, 4, 6), ymd(2026, 4, 20), ymd(2026, 5, 4), ymd(2026, 5, 11), ymd(2026, 5, 25)]
    AFTER = [ymd(2026, 11, 2), ymd(2026, 11, 9), ymd(2026, 11, 16), ymd(2026, 11, 30), ymd(2026, 12, 7)]

    def player(self, days, ctx=None, n=30):
        return research._player(ctx or months_ctx(), "Hole H.", "Hanna Hole", "ok", prof(days, n), True, self.DAY)

    def test_matches_before_and_after_the_gap_months(self):
        p = self.player(self.BEFORE + self.AFTER)
        self.assertEqual((p.gaps, p.hole), (("hole",), "06.2026–10.2026"))
        self.assertEqual(p.why, "у базі немає її матчів за 06.2026–10.2026 (база за ці місяці неповна) — внеси "
                                "сторінку ITF")

    def test_matches_inside_the_gap_months(self):
        inside = [ymd(2026, 6, 15), ymd(2026, 7, 20), ymd(2026, 8, 24), ymd(2026, 9, 28)]   # проміжки < 45 днів
        self.assertEqual(self.player(self.BEFORE[-1:] + inside + self.AFTER).gaps, ())
        self.assertLessEqual(max(b - a for a, b in zip(self.BEFORE[-1:] + inside, inside + self.AFTER[:1])),
                             research.HOLE_DAYS)

    def test_months_with_her_match_are_not_named(self):
        p = self.player(self.BEFORE + [ymd(2026, 8, 12)] + self.AFTER)
        self.assertEqual(p.hole, "06.2026–07.2026, 09.2026–10.2026")

    def test_whole_history_after_the_gap(self):
        late = [ymd(2026, 11, d) for d in (2, 4, 6, 9, 11, 16, 18, 23, 25)] + [ymd(2026, 12, 7)]
        self.assertEqual(self.player(late).gaps, ())

    def test_no_gap_months_in_base(self):
        self.assertEqual(research._db_gaps(months_ctx(bad=())), "")
        self.assertEqual(self.player(self.BEFORE + self.AFTER, months_ctx(bad=())).gaps, ())

    def test_last_match_before_the_gap_is_stale_and_hole(self):
        p = self.player(self.BEFORE)
        self.assertEqual((p.gaps, p.hole), (("stale", "hole"), "06.2026–10.2026"))
        self.assertGreater(SEVERITY_OF(p, "stale"), SEVERITY_OF(p, "hole"))

    def test_none_and_few_keep_their_order(self):
        self.assertEqual(self.player([], n=0).gaps, ("none",))
        self.assertEqual(self.player(self.BEFORE + self.AFTER, n=8).gaps, ("few", "hole"))

    def test_itf_gap_hidden_by_wta_in_months_is_found_by_dq(self):
        """Загальний лічильник рівний (_db_gaps порожній), але ITF за 06–10.2026 < 25 % еталона (dataquality)."""
        ctx = months_ctx(bad=(), dq=itf_cov())
        self.assertEqual(research._db_gaps(ctx), "")
        self.assertEqual(research._itf_low_months(ctx), {202606, 202607, 202608, 202609, 202610})
        self.assertEqual(self.player(self.BEFORE + self.AFTER, ctx).hole, "06.2026–10.2026")
        notes = research._db_notes(ctx)
        self.assertIn("Жіночих матчів ITF у базі за 06.2026–10.2026 майже немає", notes[0])
        self.assertTrue(notes[1].startswith("Кваліфікацій ITF за 01.2025–10.2026 у базі майже немає — сторінка ITF "
                                            "гравчині їх містить"), notes)

    def test_db_gap_note_is_not_repeated_for_itf(self):
        notes = research._db_notes(months_ctx(dq=itf_cov()))
        self.assertTrue(notes[0].startswith("У базі майже немає матчів за 06.2026–10.2026"), notes)
        self.assertFalse([n for n in notes if n.startswith("Жіночих матчів ITF")], notes)


def SEVERITY_OF(_p, gap):
    return research.SEVERITY[gap]


class NameGap(TmpCase):
    """Пробіл name? (11.12.2026): імені розкладу немає в базі, але є кандидат іншого написання — власник вирішує
    name-link до прогнозу (auto --prepare); платно не добирається."""
    DAY = ymd(2026, 12, 10)

    def ctx(self):
        n = {"Darya Volkova": 43, "Hind Heddar": 80, "Other P.": 3}
        return {"elo": argparse.Namespace(n=n), "low": {k.lower(): k for k in n}, "pt": {}}

    def player(self, name, ctx=None, status="none", weak=True):
        return research._player(ctx or self.ctx(), name, name, status, {"n": 0, "last": 0}, weak, self.DAY)

    def test_gap_text_and_order(self):
        p = self.player("Daria Volkova")
        self.assertEqual((p.gaps, p.alts), (("name?",), (("Darya Volkova", "A", 43),)))
        self.assertIn('name-link "Daria Volkova" "Darya Volkova"', p.why)
        self.assertGreater(research.SEVERITY["amb"], research.SEVERITY["name?"])
        self.assertGreater(research.SEVERITY["name?"], research.SEVERITY["none"])
        self.assertEqual(self.player("Zed Newgirl").gaps, ("none",))
        self.assertEqual(self.player("Daria Volkova", status="ok").gaps, ("none",))   # статус ok — не питаємо
        L.append_link("Daria Volkova", "Darya Volkova", L.OTHER)
        self.assertEqual(self.player("Daria Volkova").gaps, ("none",))

    def test_prepare_text_sheet_and_no_paid_fill(self):
        ctx = self.ctx()
        ev = {"verdict": "КАНДИДАТ", "day": self.DAY, "score": 60, "meta": {"when": "", "t": "W15 X"}, "fav": "",
              "dog": "", "qual": False, "share": 0.6, "excl": []}
        strong = research.Player("Hind Heddar", "Hind Heddar", False, 80, self.DAY - 3, ("few",), "мало")
        rp = research.ResearchPair(ev, "", (self.player("Daria Volkova", ctx), strong))
        res = research.Research([rp], {}, 1, {}, [])
        text = research.prepare_text(res, self.DAY)
        self.assertIn("Daria Volkova — нет в базе, похоже на Darya Volkova (43 м.)", text)
        self.assertIn('name-link "Daria Volkova" "Darya Volkova" (другая — с --other)', text)
        self.assertEqual(research.fill_list(res, 100.0)[0], ["Hind Heddar"])
        self.assertEqual(research.paid_gaps_left(res), 1)
        self.assertIn("name-link", research.sheet_rows(res)[0][7])
        self.assertIn('name-link "Daria Volkova"', "\n".join(research.entry_lines(res)))


class EntryOrder(unittest.TestCase):
    """Блок «кого вносити першою»: гравчині з пробілом; спершу слабка кандидатів."""
    def pairs(self):
        P, day = research.Player, ymd(2026, 12, 10)
        ev = lambda verdict: {"verdict": verdict, "day": day, "score": 60, "meta": {"when": "", "t": "W15 X"},
                              "fav": "", "dog": "", "qual": False}
        early = research.ResearchPair(ev("СЛАБКИЙ"), "", (P("Strong N.", "Strong N.", False, 0, 0, ("none",), "немає"),
                                                         P("Weak F.", "Weak F.", True, 4, day - 3, ("few",), "мало")))
        clean = research.ResearchPair(ev("СЛАБКИЙ"), "", (P("Clean A.", "Clean A.", False, 90, day - 2, (), ""),
                                                         P("Clean B.", "Clean B.", True, 90, day - 2, (), "")))
        cand = research.ResearchPair(ev("КАНДИДАТ"), "", (
            P("Cand S.", "Cand S.", False, 40, day - 60, ("stale",), "давно"),
            P("Cand W.", "Cand W.", True, 40, day - 3, ("hole",), "діра", hole="06.2026–10.2026")))
        again = research.ResearchPair(ev("СЛАБКИЙ"), "", (cand.players[1], early.players[1]))
        return research.Research([early, clean, cand, again], {}, 4, {}, [])

    def test_order_and_ranks(self):
        res = self.pairs()
        self.assertEqual([p.name for _rp, p in research.entry_order(res)],
                         ["Cand W.", "Cand S.", "Weak F.", "Strong N."])
        lines = research.entry_lines(res)
        self.assertEqual(lines[0], "Внести сторінки ITF (спершу важливіші):")
        self.assertEqual(lines[1], " 1. слабка Cand W. (кандидат): діра")
        self.assertEqual(lines[4], " 4. сильна Strong N.: немає")
        rows = {r[0]: r[-1] for r in research.prepare_rows(res)}
        self.assertEqual(rows, {"Strong N.": 4, "Weak F.": 3, "Clean A.": "", "Clean B.": "", "Cand S.": 2,
                                "Cand W.": 1})
        self.assertEqual({r[0]: r[-1] for r in research.sheet_rows(res)},
                         {"Strong N.": 4, "Weak F.": 3, "Cand S.": 2, "Cand W.": 1})
        empty = research.Research([res.pairs[1]], {}, 1, {}, [])
        self.assertEqual(research.entry_order(empty), [])
        self.assertIn("нікого", research.entry_lines(empty)[0])

    def test_telegram_folds_hole_only_players_and_paid_count(self):
        res = self.pairs()
        day, P = res.pairs[0].ev["day"], research.Player
        ev = {"verdict": "СЛАБКИЙ", "day": day, "score": 50, "meta": {"when": "", "t": "W15 Y"}, "fav": "", "dog": "",
              "qual": False}
        res.pairs.append(research.ResearchPair(ev, "", (
            P("Hole A.", "Hole A.", False, 60, day - 2, ("hole",), "діра", hole="07.2026"),
            P("Hole B.", "Hole B.", True, 60, day - 2, ("hole",), "діра", hole="08.2026"))))
        lines = research._tg_entries(res)
        self.assertEqual(lines[2], "1. Cand W. — слабая, кандидат: нет её матчей за 06.2026–10.2026 (база неполная)")
        self.assertEqual(len(lines), 2 + 4 + 1)
        self.assertEqual(lines[-1], "Ещё нет их матчей за месяцы, когда база неполная: Hole B., Hole A.")
        self.assertEqual(research.paid_gaps_left(res), 3)     # Strong N., Weak F., Cand S.; hole не рахується

    def short_of_matches(self, res, **kw):
        """Пара, яку виключено лише через нестачу матчів сильної."""
        day, P = res.pairs[0].ev["day"], research.Player
        ev = dict({"verdict": "ВИКЛЮЧЕНО", "day": day, "score": 66, "share": 0.7, "min_share": 0.64, "min_score": 60,
                   "excl": [("fav_unknown", (2, 10))], "meta": {"when": "", "t": "W50 X"}, "fav": "Few S.",
                   "dog": "Few W.", "F": {"n": 2}, "D": {"n": 5}, "qual": False}, **kw)
        return research.ResearchPair(ev, research.WHY_SHARE, (
            P("Few S.", "Few S.", False, 2, day - 3, ("few",), "мало"),
            P("Few W.", "Few W.", True, 5, day - 3, ("few",), "мало")))

    def test_pair_short_only_of_matches_goes_with_candidates(self):
        res = self.pairs()
        res.pairs.append(self.short_of_matches(res))
        order = ["Few S.", "Cand W.", "Few W.", "Cand S.", "Weak F.", "Strong N."]
        self.assertEqual([p.name for _rp, p in research.entry_order(res)], order)
        usual = ["Cand W.", "Cand S.", "Weak F.", "Few W.", "Strong N.", "Few S."]
        for kw in ({"score": 59.9}, {"share": 0.639}, {"excl": [("fav_unknown", (2, 10)), ("dog_dead", (400,))]},
                   {"excl": [("fav_dead", (400,))]}):
            res.pairs[-1] = self.short_of_matches(res, **kw)
            self.assertEqual([p.name for _rp, p in research.entry_order(res)], usual, kw)

    def test_blocker_is_found_by_adult_matches(self):
        """Оцінка з юніорськими: без них фаворитка інша — пару блокує нестача її дорослих матчів."""
        rp = self.short_of_matches(self.pairs(), F={"n": 30}, D={"n": 12},
                                   alt={"fav": "Few W.", "dog": "Few S.", "F": {"n": 4}, "D": {"n": 15}})
        self.assertEqual(core_cmds.few_matches(rp.ev), [("Few W.", 4, 10)])
        self.assertEqual([p.name for _rp, p in research.entry_order(research.Research([rp], {}, 1, {}, []))],
                         ["Few W.", "Few S."])

    def test_unknown_strength_after_candidates_before_hopeless(self):
        res, P = self.pairs(), research.Player
        day = res.pairs[0].ev["day"]
        ev = {"verdict": "НЕ ПРОЙШОВ", "day": day, "score": 30, "meta": {"when": "", "t": "W15 Z"}, "fav": "",
              "dog": "", "qual": False}
        res.unknown = [research.ResearchPair(ev, research.WHY_UNKNOWN, (
            P("Dunno S.", "Dunno S.", False, 0, 0, ("name?",), "схоже", alts=(("Dunno Sue", "A", 43),)),
            P("Dunno W.", "Dunno W.", True, 0, 0, ("name?",), "схоже", alts=(("Dunno Will", "A", 3),)))),
            research.ResearchPair(ev, research.WHY_UNKNOWN, (
                P("Known S.", "Known S.", False, 6, day - 3, ("few",), "мало"),
                P("Weak F.", "Weak F.", True, 4, day - 3, ("few",), "мало")))]
        self.assertEqual([p.name for _rp, p in research.entry_order(res)],
                         ["Cand W.", "Cand S.", "Dunno W.", "Dunno S.", "Weak F.", "Known S.", "Strong N."])
        block = "\n".join(research._tg_unknown(res, day))
        self.assertIn('name-link "Dunno S." "Dunno Sue" (другая — с --other)', block)

    def test_hole_alone_is_not_paid_for(self):
        res = self.pairs()
        # у парі спершу серйозніший пробіл (none > few); Cand W. лише з hole — платно не добирається
        self.assertEqual(research.fill_list(res, 100.0)[0], ["Strong N.", "Weak F.", "Cand S."])


class UnknownStrength(ModelCase):
    """13.12.2026, W50 Tauranga: у сітці «Emma Tran», у базі лише «Tran E.» (2 матчі) — пара випала зі списку --prepare,
    а після name-link її мовчки виключив прогноз. База: синтетична + ці дві гравчині."""
    EMMA, ASH, TODAY = "Emma Tran", "Ashleigh Harvey", TODAY

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from itfbot.model import build
        rows = [(ago(6), "Tran E.", FAV_B, "6-1 6-1"), (ago(5), "Tran E.", "PlayerFa5 Surname5", "6-0 6-1")]
        rows += [(ago(30 - 2 * i), ("PlayerGa6 Surname6", "PlayerFa5 Surname5")[i % 2], cls.ASH, s)
                 for i, s in enumerate(("7-5 6-4", "6-4 6-4", "6-4 7-5", "6-4 6-4", "6-4 6-4"))]
        with open(os.path.join(cls.tmp, "data", "wta_matches_fs_tran.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["tourney_date", "tourney_name", "tourney_level", "surface", "winner_name", "loser_name",
                        "score"])
            w.writerows([d.replace("-", ""), "W15 Old", "15", "Hard", a, b, s] for d, a, b, s in rows)
        with contextlib.redirect_stdout(io.StringIO()):
            build(64.0, 0.75)

    def setUp(self):
        for f in ("name_links.csv", "schedule.json", "predictions.csv", "core_log.csv", "core_runs.csv"):
            if os.path.exists(self.path(f)):
                os.remove(self.path(f))

    def pair(self, **kw):
        return item(self.ASH, self.EMMA, **dict({"tournament": "W50 Tauranga", "isQualification": True}, **kw))

    def weak_pair(self):
        """Пара нижче порога без невідомих: у списку --prepare її немає й бути не повинно."""
        return item("PlayerFa5 Surname5", "PlayerGa6 Surname6")

    def forecast(self, items, *extra):
        with open(self.path("schedule.json"), "w", encoding="utf-8") as f:
            json.dump(items, f)
        code, out, err = run_cli("core", *extra)
        self.assertEqual(code, 0, err)
        return out

    def test_unknown_pair_is_listed_and_after_name_link_leads_and_reaches_the_forecast(self):
        items = [item(FAV_A, FAV_B), self.pair()]
        day = datetime.date.fromisoformat(future_iso()[:10]).toordinal()
        res = research.prepare_list(items)
        text, con = research.prepare_text(res, day), "\n".join(research.prepare_report(res))
        self.assertIn("Сила неизвестна", text)
        self.assertIn(f"{self.EMMA} — нет в базе", text.split("Сила неизвестна")[1])
        self.assertIn("СИЛА НЕВІДОМА: 1", con)
        self.assertNotIn(self.EMMA, con.split("СИЛА НЕВІДОМА")[0])           # не змішана з парами, що пройшли поріг
        rows = {r[0]: r for r in research.prepare_rows(res)}
        self.assertTrue(rows[self.EMMA][7].startswith("[сила невідома] немає в базі"), rows[self.EMMA])

        L.append_link(self.EMMA, "Tran E.", L.SAME)
        res = research.prepare_list(items)
        self.assertEqual(res.unknown, [])
        self.assertEqual(research.entry_order(res)[0][1].name, self.EMMA)     # сильна: саме її матчів бракує
        self.assertIn(f" 1. сильна {self.EMMA} (бракує матчів): матчів у базі 2 (< 10)", research.entry_lines(res))
        self.assertIn(f"1. {self.EMMA} — сильная, не хватает матчей: 2 м. в базе (< 10)", research._tg_entries(res))
        self.assertIn(f"2. {self.ASH} — слабая, пара ждёт матчей соперницы: 5 м. в базе (< 10)",
                      research._tg_entries(res))

        out = self.forecast([self.pair()])
        self.assertIn("=== ПРОГНОЗИ: 0 матчів", out)                          # відібраних немає, а блок є
        self.assertIn("=== ПІДХОДЯТЬ, АЛЕ БРАКУЄ МАТЧІВ: 1", out)
        self.assertIn(f"внести: {self.EMMA} (у базі «Tran E.») — матчів 2, потрібно 10", out)

    def test_started_match_and_pairs_with_other_reasons_are_not_in_the_forecast_block(self):
        started = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=2)).isoformat()
        self.assertNotIn("БРАКУЄ МАТЧІВ", self.forecast([self.pair()]))       # без name-link частка нижча за поріг
        L.append_link(self.EMMA, "Tran E.", L.SAME)
        self.assertIn("БРАКУЄ МАТЧІВ: 1", self.forecast([self.pair()]))
        self.assertNotIn("БРАКУЄ МАТЧІВ", self.forecast([self.pair(startTime=started)]))
        self.assertNotIn("БРАКУЄ МАТЧІВ", self.forecast([self.pair()], "--min-score", "99"))
        self.assertNotIn("БРАКУЄ МАТЧІВ", self.forecast([self.pair()], "--min-share", "0.95"))
        self.assertNotIn("БРАКУЄ МАТЧІВ", self.forecast([item(FAV_A, FAV_B)]))

    def test_telegram_summary_without_predictions(self):
        """Прогнозів немає: зведення одне, з блоком; без таких пар — як раніше."""
        L.append_link(self.EMMA, "Tran E.", L.SAME)
        sent = []
        with mock.patch.object(core_cmds, "tg_send_many",
                               lambda msgs, report=None: (sent.append(msgs), (True, "ok"))[1]):
            self.forecast([self.pair()], "--telegram")
            self.forecast([self.weak_pair()], "--telegram")
        (text,), (usual,) = sent
        when = core_cmds._item_when(self.pair())[0].replace("Нд", "Вс")
        self.assertIn("⏳ Подходят, но не хватает матчей — внести (это не прогноз):\n"
                      f"• {self.EMMA} (в базе «Tran E.») — 2 м., нужно 10 · {self.EMMA} — {self.ASH} · {when}\n", text)
        self.assertTrue(text.endswith("\nПрогнозов по этому расписанию нет."), text)
        self.assertNotIn("не хватает матчей", usual)
        self.assertTrue(usual.endswith("Подходящих пар «сильная против слабой» нет — по этому расписанию прогнозов "
                                       "нет."), usual)

    def test_time_of_the_match_decides(self):
        ev = {"excl": [("fav_unknown", (2, 10))], "share": 0.7, "score": 66, "min_share": 0.64, "min_score": 60,
              "fav": "Tran E.", "dog": "Ashleigh Harvey", "F": {"n": 2}, "D": {"n": 5}, "day": TODAY.toordinal()}
        now = 1_000_000.0
        evs = [dict(ev, meta={"ts": ts}) for ts in (now + 60, now, now - 60, None, now + 5)]
        self.assertEqual([e["meta"]["ts"] for e in core_cmds._waiting(evs, now, TODAY.toordinal())],
                         [now + 5, now + 60, None])                            # час невідомий — не ховаємо
        past = dict(ev, meta={"ts": None}, day=TODAY.toordinal() - 1)
        self.assertEqual(core_cmds._waiting([past], now, TODAY.toordinal()), [])

    def test_usual_blocks_do_not_change(self):
        """Пара з невідомою силою нічого не змінює в парах, що пройшли поріг, і в платному доборі."""
        usual = [item(FAV_A, FAV_B), self.weak_pair()]
        plain, both = research.prepare_list(usual), research.prepare_list(usual + [self.pair()])
        self.assertEqual((len(plain.pairs), plain.unknown, len(both.unknown)), (1, [], 1))
        day = plain.pairs[0].ev["day"]
        self.assertNotIn("неизвестна", research.prepare_text(plain, day))
        self.assertNotIn("невідома", "\n".join(research.prepare_report(plain)).lower())
        self.assertEqual([[p.name for p in rp.players] for rp in both.pairs],
                         [[p.name for p in rp.players] for rp in plain.pairs])
        head = research.prepare_text(plain, day).split("\n\n")[0]
        self.assertTrue(research.prepare_text(both, day).startswith(head + "\n\n"))
        n = len(research.prepare_rows(plain))
        self.assertEqual([r[:-1] for r in research.prepare_rows(both)][:n],
                         [r[:-1] for r in research.prepare_rows(plain)])
        self.assertEqual(research.fill_list(research.by_priority(both), 100.0),
                         research.fill_list(research.by_priority(plain), 100.0))
        self.assertEqual(research.paid_gaps_left(both), research.paid_gaps_left(plain))

    def test_player_is_described_once_across_blocks(self):
        """Гравчиня, яка є і в парі, що пройшла поріг, і в парі з невідомою силою: докладно — лише в першому блоці."""
        res = research.prepare_list([item("Newgirl Z.", FAV_A), item("Newgirl Z.", self.ASH), self.pair()])
        self.assertEqual((len(res.pairs), len(res.unknown)), (1, 2))
        names = [r[0] for r in research.prepare_rows(res)]
        self.assertEqual(sorted(names), sorted(["Newgirl Z.", FAV_A, self.ASH, self.EMMA]))
        order = [p.name for _rp, p in research.entry_order(res)]
        self.assertEqual(len(order), len(set(order)))
        text = research.prepare_text(res, res.pairs[0].ev["day"]).split("Внести страницы ITF")[0]
        con = "\n".join(research.prepare_report(res)).split("Внести сторінки ITF")[0]
        for name in ("Newgirl Z.", self.ASH):
            self.assertEqual(len([x for x in text.split("\n") if x.startswith(f"  {name} — ") and "см. выше" not in x]),
                             1, text)
            self.assertEqual(len([x for x in con.split("\n") if f" {name}: " in x and "див. вище" not in x]), 1, con)


class Scenario(ResearchBase):
    def test_research_add_build_closes_the_gap(self):
        self.schedule([item("Newgirl Z.", FAV_B), item("Other Q.", "Nobody Q.")])
        self.assertEqual(run_cli("research")[0], 0)
        with open(self.path("research.csv"), newline="", encoding="utf-8-sig") as f:
            self.assertIn("Newgirl Z.", [r["player"] for r in csv.DictReader(f)])
        rows = [row(winner=f"Playera{chr(97 + i)} Rival{i}", loser=NEW, score="6-1 6-2", date=ago(2 + 2 * i))
                for i in range(12)]
        rows.append(row(winner=FAV_B, loser=NEW, date=ago(1)))
        code, _out, err = run_cli("research-add", self.add_file(rows))
        self.assertEqual(code, 0, err)
        from itfbot.model import build
        with contextlib.redirect_stdout(io.StringIO()):
            build(64.0, 0.75)
        code, _out, err = run_cli("research")
        self.assertEqual(code, 0, err)
        with open(self.path("research.csv"), newline="", encoding="utf-8-sig") as f:
            left = [r["player"] for r in csv.DictReader(f)]
        self.assertNotIn("Newgirl Z.", left)
        res = research.assess_schedule([item("Newgirl Z.", FAV_B)], min_share=0.0, min_score=0.0)
        rp, = res.pairs                                      # пороги 0: пара у відборі, видно пробіли
        got = {p.name: (p.base, p.n, p.gaps) for p in rp.players}
        self.assertEqual(got["Newgirl Z."], (NEW, 13, ()))          # уся її історія — після провалу: hole немає
        # синтетична база закінчується 12.2025, тож місяці до сьогодні в ній порожні (провал і для _db_gaps), а в FAV_B
        # між матчами 2025 і вчорашнім ручним — рік: пробіл hole (але не stale і не few)
        self.assertEqual(got[FAV_B][2], ("hole",))

if __name__ == "__main__":
    unittest.main()

"""research / research-add на синтетичній базі: відбір пар, пробіли, бюджет, research.csv, ручне введення матчів.
Мережа заблокована helpers.Sandbox; FakeNet тут не потрібен: жодна з команд у мережу не ходить."""
import contextlib, csv, datetime, glob, io, json, os, unittest
from unittest import mock

from helpers import FAV_A, FAV_B, ModelCase, future_iso, run_cli
from itfbot import core_cmds, research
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
                    ("schedule.json",), ("add.csv",)):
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
                mock.patch.object(core_cmds, "_resolve_sched", lambda nm, ctx: (nm, "ok")):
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
            self.assertEqual(f.read().strip(), "date,tournament,surface,winner,loser,score,round,qual,new")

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
        new=""):
    return [date or ago(3), tn, surf, winner, loser, score, rnd, qual, new]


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

    def write_data(self, matches, name="wta_matches_fs_x.csv"):
        """Свіжий імпорт, про який model.json ще не знає: [(дата, переможниця, суперниця, рахунок)]."""
        with open(self.path("data", name), "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["tourney_date", "tourney_name", "tourney_level", "surface", "winner_name", "loser_name",
                        "score"])
            for d, win, lose, score in matches:
                w.writerow([d.replace("-", ""), "W15 Old", "15", "Hard", win, lose, score])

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

    def test_two_new_marks_with_swapped_words_are_refused(self):
        self.refused([row(winner=NEW, new="winner"), row(winner="Newgirl Zed", new="winner", date=ago(40))], "рядок 3:")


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
        self.assertEqual(got["Newgirl Z."], (NEW, 13, ()))
        self.assertEqual(got[FAV_B][2], ())

if __name__ == "__main__":
    unittest.main()

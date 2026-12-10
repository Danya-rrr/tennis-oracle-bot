"""research-itf: текст сторінки гравчині з сайту ITF -> рядки research_add.csv. Фікстура — у форматі зразка власника
(08.12.2026), імена вигадані. Мережі немає: команда сайт не відкриває."""
import codecs, csv, datetime, glob, io, os, random, unittest

from helpers import FAV_A, ModelCase, run_cli
from itfbot import itf_page as ip
from itfbot import research
from itfbot import research_names as nm
from itfbot.data import parse_score

TODAY = datetime.date(2026, 12, 10)

PAGE_A = """
<pasted_content id="t1">
Blinkova Anna Women's Singles Overview
Current rankings
World Tennis Singles Ranking (30 November 2026)
705
Professional win-loss record
2026
Overall
33% Win rate
Wins: 3

W15 Futuria
07 Dec to 13 Dec 2099
City/Town: Futuria
Nation:
BRA
Tournament type: ITF World Tennis Tour
Surface: Clay
Draw: Main Draw
Type: Singles
Entry: DA
2nd Round
H2H
v
ITA
MirianaTona
1st Round
W
H2H
v
ITA
FuturaPlayer
6-1
6-1
W35 Sao Paulo
16 Nov to 22 Nov 2026
City/Town: São Paulo
Nation:
BRA
Tournament type: ITF World Tennis Tour
Surface: Clay
Draw: Qualifying Draw
Type: Singles
Entry: DA
1st Round
L
H2H
v
BRA
IsadoraSigrist
6-3
2-6
4-10
W15 Belem
21 Sep to 27 Sep 2026
City/Town: Belem
Nation:
BRA
Tournament type: ITF World Tennis Tour
Surface: Hard
Draw: Main Draw
Type: Singles
Entry: Q
Final
W
H2H
v
FRA
Marie-ClaireDe Vries
6-75
7-63
10-8
Semi-final
W
H2H
v
USA
SarahMcLean
RET.
6-2
2-0
Quarter-final
W
H2H
v
ROU
Alexia LaviniaPuiac
W/O
2nd Round
W
H2H
v
ARG
Luna MariaCinalli
6-4
6-0
1st Round
W
H2H
v
BRA
ValentinaDe Andrade Silva Barros
7-66
6-3
Draw: Qualifying Draw
Type: Singles
Entry: DA
2nd Round
W
H2H
v
CHI
Martina MacarenaTorrales Tebes
6-3
7-63
1st Round
H2H
v
Bye
W15 Oddtown
03 Aug to 09 Aug 2026
City/Town: Oddtown
Nation:
SRB
Tournament type: ITF World Tennis Tour
Surface: Clay
Draw: Main Draw
Type: Singles
Entry: DA
2nd Round
L
H2H
v
SRB
GalenaKrastenova
DEF.
6-2
1st Round
W
H2H
v
SRB
StelaDzimovic
7-5
3-6
1st Round
H2H
v
SUI
MatiraFerrarini
W/O
2026 Billie Jean King Cup by Gainbridge
04 Jul to 04 Jul 2026
City/Town:
Nation:
Tournament type: Billie Jean King Cup
Surface:
Draw: Promotion Play-off
Type:
Entry:
Group II
W
v
PAR
CatalinaDelmas Schaerer
4-6
7-63
6-2
WTA 125 Montevideo
16 Mar to 22 Mar 2026
City/Town: Montevideo
Nation:
URU
Tournament type: WTA
Surface: Clay
Draw: Main Draw
Type: Singles
Entry: DA
1st Round
L
H2H
v
URU
TalyLicht
2-6
1-6
W15 Winterhaven
29 Dec to 04 Jan 2026
City/Town: Winterhaven
Nation:
NZL
Tournament type: ITF World Tennis Tour
Surface: Hard
Draw: Main Draw
Type: Singles
Entry: DA
1st Round
L
H2H
v
LaraMoreira Kanadani
65-7
4-6
J30 Juniorville
10 Mar to 16 Mar 2025
City/Town: Juniorville
Nation:
ESP
Tournament type: ITF Juniors
Surface: Clay
Draw: Main Draw
Type: Singles
Entry: DA
1st Round
W
H2H
v
ESP
LuciaJunior Perez
6-2
6-3

Blinkova Anna Women's Singles World Tennis Points
Singles
Countable Tournaments
Tournament
W15 Belem
W15
Brazil
21 Sep 2026
Hard
R32
2
Total Points:    6
</pasted_content id="t1">
"""

PAGE_B = """
<pasted_content id="t2">
Isadora Sigrist Women's Singles Overview
Current rankings
W35 Sao Paulo
16 Nov to 22 Nov 2026
City/Town: São Paulo
Nation:
BRA
Tournament type: ITF World Tennis Tour
Surface: Clay
Draw: Qualifying Draw
Type: Singles
Entry: DA
2nd Round
L
H2H
v
BRA
PaulaNova
4-6
4-6
1st Round
W
H2H
v
BRA
BlinkovaAnna
3-6
6-2
10-4
</pasted_content id="t2">
"""

# (дата, турнір, переможниця, суперниця, рахунок, коло, qual) — очікувані рядки research_add.csv
EXPECTED = {
    ("2025-12-29", "W15 Winterhaven", "Lara Moreira Kanadani", FAV_A, "7-6(5) 6-4", "R32", ""),
    ("2026-09-21", "W15 Belem", FAV_A, "Martina Macarena Torrales Tebes", "6-3 7-6(3)", "Q2", "1"),
    ("2026-09-21", "W15 Belem", FAV_A, "Valentina De Andrade Silva Barros", "7-6(6) 6-3", "R32", ""),
    ("2026-09-21", "W15 Belem", FAV_A, "Luna Maria Cinalli", "6-4 6-0", "R16", ""),
    ("2026-09-21", "W15 Belem", FAV_A, "Alexia Lavinia Puiac", "W/O", "QF", ""),
    ("2026-09-21", "W15 Belem", FAV_A, "Sarah McLean", "6-2 2-0 RET", "SF", ""),
    ("2026-09-21", "W15 Belem", FAV_A, "Marie-Claire De Vries", "6-7(5) 7-6(3) 10-8", "F", ""),
    ("2026-11-16", "W35 Sao Paulo", "Isadora Sigrist", FAV_A, "3-6 6-2 10-4", "Q1", "1"),
    ("2026-11-16", "W35 Sao Paulo", "Paula Nova", "Isadora Sigrist", "6-4 6-4", "Q2", "1"),
}
EXPECTED_JUNIOR = {("2025-03-10", "J30 Juniorville", FAV_A, "Lucia Junior Perez", "6-2 6-3", "R32", "")}


def as_tuples(rows):
    return {(r["date"], r["tournament"], r["winner"], r["loser"], r["score"], r["round"], r.get("qual", ""))
            for r in rows}


def convert(text, base=None, today=TODAY):
    pages = [ip.parse_page(p, body) for p, body in ip.split_pages(text.splitlines())]
    return ip.convert(pages, base or nm.index({FAV_A: 50}), today)


class Names(unittest.TestCase):
    def test_glued_names(self):
        cases = {
            "MirianaTona": "Miriana Tona",
            "Luna MariaCinalli": "Luna Maria Cinalli",
            "ValentinaDe Andrade Silva Barros": "Valentina De Andrade Silva Barros",
            "LaraMoreira Kanadani": "Lara Moreira Kanadani",
            "Martina MacarenaTorrales Tebes": "Martina Macarena Torrales Tebes",   # «Mac…» усередині імені — не частка
            "SarahMcLean": "Sarah McLean",
            "SarahMacKenzie": "Sarah MacKenzie",
            "AnnaDeLuca": "Anna DeLuca",
            "JoAnnSmith": "JoAnn Smith",                       # склейка одна — розділяється остання межа
            "Marie-ClaireDe Vries": "Marie-Claire De Vries",
            "Anna-SmithMcLean": "Anna-Smith McLean",
            "PriyaD'Souza": "Priya D'Souza",
            "MaryO'Brien": "Mary O'Brien",
            "Hsin-YuChan": "Hsin-Yu Chan",
            "ÉloïseÁlvarez": "Éloïse Álvarez",
            "WENFEIYU": "WENFEIYU",                             # межі немає — як є
            "Anna Smith": "Anna Smith",
        }
        for glued, want in cases.items():
            self.assertEqual(ip.split_glued(glued), want, glued)

    def test_several_boundaries_are_flagged(self):
        self.assertEqual(ip.glued_cuts("NataliaNicoleConstantin"), 2)
        self.assertEqual(ip.glued_cuts("SarahMcLean"), 1)
        res = convert(PAGE_A.replace("SarahMcLean", "JoAnnSmith"))
        self.assertTrue(any("JoAnnSmith" in w and "перевір" in w for w in res.warnings), res.warnings)

    def test_unsplittable_or_ambiguous_name_takes_same_letters_from_base(self):
        base = nm.index({FAV_A: 50, "Natalia Nicole Constantin": 3, "Wenfei Yu": 7, "Ann Lee": 1, "Annl Ee": 1})
        sq = ip.squashed_index(base)
        self.assertEqual(ip.opponent_name("NataliaNicoleConstantin", sq)[0], "Natalia Nicole Constantin")
        self.assertEqual(ip.opponent_name("WENFEIYU", sq)[0], "Wenfei Yu")
        self.assertEqual(ip.opponent_name("ANNLEE", sq), ("ANNLEE", ""))                  # двоє з тими ж літерами
        self.assertEqual(ip.opponent_name("JoAnnSmith", sq)[0], "JoAnn Smith")           # у базі немає — остання межа
        self.assertEqual(ip.opponent_name("SarahMcLean", sq), ("Sarah McLean", ""))      # одна межа — база не потрібна
        text = PAGE_A.replace("SarahMcLean", "NataliaNicoleConstantin").replace("LuciaJunior Perez", "WENFEIYU")
        res = convert(text, base)
        self.assertIn(FAV_A, {r["winner"] for r in res.rows["adult"] if r["loser"] == "Natalia Nicole Constantin"})
        self.assertEqual([r["loser"] for r in res.rows["junior"]], ["Wenfei Yu"])
        self.assertEqual(ip.name_key("NataliaNicole Constantin"), ip.name_key("Constantin Natalia Nicole"))
        res = convert(PAGE_A.replace("LuciaJunior Perez", "WENFEIYU"))                    # без бази — пропуск
        self.assertEqual(res.rows["junior"], [])
        self.assertIn("«WENFEIYU» не розділено", "\n".join(res.warnings))

    def test_opponent_with_swapped_words_takes_base_spelling(self):
        base = nm.index({FAV_A: 50, "Kanadani Lara Moreira": 2, "Cinalli Luna Maria": 3, "Maria Cinalli Luna": 3})
        res = convert(PAGE_A, base)
        losers = {r["winner"] for r in res.rows["adult"] if r["loser"] == FAV_A}
        self.assertIn("Kanadani Lara Moreira", losers)                    # «LaraMoreira Kanadani» -> як у базі
        self.assertEqual(res.renamed, ["«Lara Moreira Kanadani» -> «Kanadani Lara Moreira» (у базі, матчів: 2)"])
        beaten = {r["loser"] for r in res.rows["adult"] if r["winner"] == FAV_A}
        self.assertIn("Luna Maria Cinalli", beaten)                       # нічия 3 = 3 — як на сторінці
        self.assertEqual([w for w in res.warnings if "Luna Maria Cinalli" in w and "кілька написань" in w],
                         [next(w for w in res.warnings if "кілька написань" in w)])
        same = convert(PAGE_A, nm.index({FAV_A: 50, "Luna Maria Cinalli": 3}))
        self.assertEqual(same.renamed, [])                                 # уже як у базі — нічого не друкується

    def test_page_player_takes_base_spelling(self):
        base = nm.index({"Maia Manuela Citolino": 30, FAV_A: 50})
        self.assertEqual(ip.resolve_player("Manuela Maia Citolino", base)[0], "Maia Manuela Citolino")
        self.assertEqual(ip.resolve_player("Blinkova Anna", base)[0], FAV_A)
        self.assertEqual(ip.resolve_player("Nowa Zawodniczka", base), ("Nowa Zawodniczka", "нова для бази"))
        tie = nm.index({"Ann Bee Cee": 5, "Cee Ann Bee": 5})                 # нічия між варіантами — не вибираємо
        name, note = ip.resolve_player("Bee Ann Cee", tie)
        self.assertEqual(name, "Bee Ann Cee")
        self.assertIn("кілька", note)
        more = nm.index({"Mio Mushika": 214, "Mushika Mio": 4})            # як swap_order: більше матчів
        self.assertEqual(ip.resolve_player("Mushika Mio", more)[0], "Mio Mushika")

    def test_known_opponent_is_not_swapped(self):
        """Суперниця, чиє написання вже є в базі, не замінюється на переставлені слова (це може бути інша гравчиня)."""
        base = nm.index({"Li Yan": 50, "Yan Li": 5})
        self.assertIsNone(ip.swap_spelling("Li Yan", base, keep_known=True))
        name, note = ip.swap_spelling("Yan Li", base, keep_known=True)
        self.assertEqual(name, "Yan Li")
        self.assertIn("лишаю як на сторінці", note)
        self.assertEqual(ip.swap_spelling("Yan Li", base), ("Li Yan", ""))     # гравчиня сторінки — як swap_order


class Repeats(unittest.TestCase):
    """Повтор рядка власника, вписаного руками скороченим ім'ям і, можливо, з фактичним днем матчу."""
    ROW = {"date": "2025-06-02", "winner": "Carolina Gasparini", "loser": "Montserrat Marron Baruqui",
           "score": "6-1 6-4"}

    def old(self, **kw):
        return dict(self.ROW, **kw)

    def test_same_name(self):
        for a, b in (("Montserrat Marron Baruqui", "Marron Baruqui M."),
                     ("Montserrat Marron Baruqui", "M. Marron Baruqui"),
                     ("Carolina Gasparini", "Gasparini C."), ("Carolina Gasparini", "gasparini, c."),
                     ("Maia Manuela Citolino", "Manuela Maia Citolino")):
            self.assertTrue(ip.same_name(a, b), (a, b))
            self.assertTrue(ip.same_name(b, a), (b, a))
        for a, b in (("Montserrat Marron Baruqui", "Marron Baruqui A."), ("Carolina Gasparini", "Gasparini"),
                     ("Carolina Gasparini", "Rossi C."), ("Gasparini C.", "Gasparini A."), ("Anna Li", "")):
            self.assertFalse(ip.same_name(a, b), (a, b))

    def test_same_match(self):
        new = dict(self.ROW)
        self.assertTrue(ip._same_match(new, self.old(winner="Gasparini C.", loser="Marron Baruqui M.")))
        self.assertTrue(ip._same_match(new, self.old(loser="Marron Baruqui M.", date="2025-06-04")))
        self.assertFalse(ip._same_match(new, self.old(loser="Marron Baruqui M.", date="2025-06-12")))
        self.assertFalse(ip._same_match(new, self.old(winner="Marron Baruqui M.", loser="Carolina Gasparini")))
        self.assertFalse(ip._same_match(new, self.old(loser="Marron Baruqui M.", date="02.06.2025")))


class Score(unittest.TestCase):
    def entry(self, result, sets, status=""):
        return ip.Entry(1, "W15 X", TODAY, "Clay", "Main Draw", "1st Round", result=result, opponent="Some One",
                        status=status, sets=list(sets))

    def test_tiebreak_both_ways_and_match_tiebreak(self):
        self.assertEqual(ip.set_token("7-63"), (7, 6, 3))
        self.assertEqual(ip.set_token("6-75"), (6, 7, 5))
        self.assertEqual(ip.set_token("65-7"), (6, 7, 5))
        self.assertEqual(ip.set_token("7-610"), (7, 6, 10))
        self.assertEqual(ip.set_token("4-10"), (4, 10, None))
        self.assertEqual(ip.set_token("6-10"), (6, 10, None))
        self.assertEqual(ip.set_token("10-7"), (10, 7, None))
        self.assertEqual(ip.winner_score(self.entry("W", ["7-63", "6-4"])), "7-6(3) 6-4")
        self.assertEqual(ip.winner_score(self.entry("L", ["6-75", "4-6"])), "7-6(5) 6-4")
        self.assertEqual(ip.winner_score(self.entry("L", ["7-63", "3-6", "8-10"])), "6-7(3) 6-3 10-8")
        self.assertEqual(ip.winner_score(self.entry("L", ["6-3", "2-6", "4-10"])), "3-6 6-2 10-4")
        self.assertEqual(parse_score("3-6 6-2 10-4", mtb=True), (18, 3))      # матч-тай-брейк — 1 гейм

    def test_retired_walkover_and_rejects(self):
        self.assertEqual(ip.winner_score(self.entry("L", ["2-6", "0-2"], "retired")), "6-2 2-0 RET")
        self.assertEqual(ip.winner_score(self.entry("W", [], "walkover")), "W/O")
        for bad in (["6-3", "3-6"], ["3-6", "2-6"], ["6-3", "6-8"]):    # не дограно / не той бік / сету немає
            with self.assertRaises(ValueError, msg=bad):
                ip.winner_score(self.entry("W", bad))

    def test_random_scores_keep_total_and_sets(self):
        """Властивість: сторінка (будь-який бік, обидва записи тай-брейку) -> рядок -> parse_score дає ті самі тотал
        геймів і кількість сетів, а рахунок — точно з боку переможниці."""
        rnd = random.Random(20261210)
        plain = [(6, 0), (6, 1), (6, 2), (6, 3), (6, 4), (7, 5)]
        for _ in range(3000):
            sets, total = [], 0
            for i, won in enumerate(rnd.choice([(1, 1), (1, 0, 1), (0, 1, 1)])):
                if i == 2 and rnd.random() < 0.5:
                    hi = rnd.randint(10, 14)
                    s = (hi, hi - 2 if hi > 10 else rnd.randint(0, 8), None)
                    total += 1
                else:
                    s = (7, 6, rnd.randint(0, 12)) if rnd.random() < 0.25 else (*rnd.choice(plain), None)
                    total += s[0] + s[1]
                sets.append(s if won else (s[1], s[0], s[2]))
            side = rnd.choice("WL")
            toks = []
            for x, y, tb in sets:
                a, b = (x, y) if side == "W" else (y, x)
                if tb is None:
                    toks.append(f"{a}-{b}")
                else:
                    toks.append(f"{a}-{b}{tb}" if rnd.random() < 0.7 else f"{a}{tb}-{b}")
            want = " ".join(f"{x}-{y}" + (f"({tb})" if tb is not None else "") for x, y, tb in sets)
            got = ip.winner_score(self.entry(side, toks))
            self.assertEqual(got, want, (side, toks))
            self.assertEqual(parse_score(got, mtb=True), (total, len(sets)), got)


class Pages(unittest.TestCase):
    def test_rows_reasons_and_dedup_between_pages(self):
        res = convert(PAGE_A + PAGE_B)
        self.assertEqual(as_tuples(res.rows["adult"]), EXPECTED)
        self.assertEqual(as_tuples(res.rows["junior"]), EXPECTED_JUNIOR)
        a, b = res.lines[1], res.lines[3]
        for part in ("матчів: 17", "Bye 1", "не зіграно 1", "майбутня дата 1", "незрозумілий запис 1",
                     "незрозумілий рахунок 1", "W/O без W/L 1", "не рівень ITF 2", "придатних 9",
                     "Billie Jean King Cup", "WTA 125 Montevideo"):
            self.assertIn(part, a)
        self.assertIn("матчів: 2", b)
        self.assertIn("дубль 1", b)                       # Sigrist — Blinkova з обох сторінок — один рядок
        self.assertIn("у базі як «Anna Blinkova»", res.lines[0])
        warn = "\n".join(res.warnings)
        self.assertRegex(warn, r"рядок \d+: «DEF\.» не розібрано")
        self.assertIn("W/O без W/L", warn)

    def test_new_year_week_and_future(self):
        self.assertEqual(ip._week("29 Dec to 04 Jan 2027"), datetime.date(2026, 12, 29))
        self.assertEqual(ip._week("28 Sep to 04 Oct 2026"), datetime.date(2026, 9, 28))
        self.assertEqual(ip._week("04 Jul to 04 Jul 2026"), datetime.date(2026, 7, 4))
        rows = convert(PAGE_A, today=datetime.date(2025, 12, 28)).rows["adult"]
        self.assertFalse([r for r in rows if r["date"] > "2025-12-28"])       # тиждень Winterhaven ще не настав

    def test_week_with_start_year(self):
        self.assertEqual(ip._week("29 Dec 2026 to 04 Jan 2027"), datetime.date(2026, 12, 29))
        text = PAGE_A.replace("29 Dec to 04 Jan 2026", "29 Dec 2025 to 04 Jan 2026")
        self.assertEqual(as_tuples(convert(text).rows["adult"]), as_tuples(convert(PAGE_A).rows["adult"]))

    def test_unrecognized_week_does_not_merge_into_previous_tournament(self):
        text = "\n".join([
            "Anna Blinkova Women's Singles Overview",
            "W15 Alpha", "05 Oct to 11 Oct 2026", "City/Town: Alpha", "Tournament type: ITF World Tennis Tour",
            "Surface: Clay", "Draw: Main Draw", "Type: Singles", "Entry: DA",
            "1st Round", "W", "H2H", "v", "ITA", "FirstOpponent", "6-1", "6-1",
            "W60 Beta", "12.10.2026 - 18.10.2026", "City/Town: Beta", "Tournament type: ITF World Tennis Tour",
            "Surface: Hard", "Draw: Main Draw", "Type: Singles", "Entry: DA",
            "1st Round", "W", "H2H", "v", "ESP", "SecondOpponent", "6-2", "6-2"])
        res = convert(text)
        self.assertEqual(res.rows["adult"], [])               # нічого не приписано турніру Alpha
        warn = "\n".join(res.warnings)
        self.assertIn("початок турніру без розпізнаного рядка тижня", warn)
        self.assertIn("турнір не розпізнано", warn)

    def test_played_qualifying_before_the_week_and_sets_without_result(self):
        e = ip.Entry(5, "W15 X", TODAY + datetime.timedelta(days=2), "Clay", "Qualifying Draw", "1st Round",
                     result="W", opponent="Some One", sets=["6-1", "6-1"], rnd="Q1", qual=True)
        row, reason, _w = ip.entry_row(e, FAV_A, TODAY)
        self.assertEqual((row["date"], reason), (TODAY.isoformat(), ""))
        e.week = TODAY + datetime.timedelta(days=ip.EARLY_QUAL_DAYS + 1)
        self.assertEqual(ip.entry_row(e, FAV_A, TODAY)[1], ip.FUTURE)
        e.week, e.result = TODAY, ""
        row, reason, warn = ip.entry_row(e, FAV_A, TODAY)
        self.assertEqual((row, reason), (None, ip.BAD_ENTRY))
        self.assertIn("сети є, а W/L немає", warn)

    def test_main_draw_of_64_and_qualifying_rounds(self):
        text = PAGE_A.replace("Final\nW\nH2H\nv\nFRA", "3rd Round\nW\nH2H\nv\nFRA")
        rows = {r["loser"]: r["round"] for r in convert(text).rows["adult"]}
        self.assertEqual(rows["Marie-Claire De Vries"], "R16")
        self.assertEqual(rows["Luna Maria Cinalli"], "R32")
        self.assertEqual(rows["Valentina De Andrade Silva Barros"], "R64")
        self.assertEqual(rows["Martina Macarena Torrales Tebes"], "Q2")

    def test_no_page_header(self):
        self.assertEqual(ip.split_pages(["W15 Belem", "21 Sep to 27 Sep 2026"]), [])


class Command(ModelCase):
    def setUp(self):
        for pat in (("research_add*.csv",), ("data", "*_fs_manual_*"), ("data", ".fs_seen"),
                    ("data", "junior", "*.csv"), ("page.txt",)):
            for f in glob.glob(self.path(*pat)):
                os.remove(f)
        self.txt = self.path("page.txt")
        with open(self.txt, "w", encoding="utf-8") as f:
            f.write(PAGE_A + "\n\n" + PAGE_B)
        self.add, self.junior = self.path("research_add.csv"), self.path("research_add_junior.csv")

    def read(self, path):
        with open(path, newline="", encoding="utf-8-sig") as f:
            text = f.read()
        return list(csv.DictReader(io.StringIO(text), delimiter=";" if ";" in text.splitlines()[0] else ","))

    def run_itf(self, *extra):
        code, out, err = run_cli("research-itf", self.txt, *extra)
        self.assertEqual(code, 0, err + out)
        return out

    def test_writes_both_files_with_template_header_and_no_repeat(self):
        out = self.run_itf()
        self.assertIn("Записано рядків: 10", out)
        with open(self.add, newline="", encoding="utf-8") as f:
            self.assertEqual(next(csv.reader(f)), research.ADD_COLS + research.ADD_OPTIONAL)
        with open(self.junior, newline="", encoding="utf-8") as f:
            self.assertEqual(next(csv.reader(f)), research.ADD_COLS + research.JUNIOR_OPTIONAL)
        self.assertEqual(as_tuples(self.read(self.add)), EXPECTED)
        self.assertEqual(as_tuples(self.read(self.junior)), EXPECTED_JUNIOR)
        before = open(self.add, "rb").read(), open(self.junior, "rb").read()
        out = self.run_itf()
        self.assertIn("Нових рядків немає", out)
        self.assertIn("уже у файлі 9", out)
        self.assertEqual((open(self.add, "rb").read(), open(self.junior, "rb").read()), before)

    def test_owner_rows_kept_byte_for_byte(self):
        owner = ("date;tournament;surface;winner;loser;score;round;qual;new;level\r\n"
                 "2026-01-05;W15 Own;Hard;Hind Heddar;Anna Blinkova;6-1 6-1;R32;;;\r\n"
                 "2025-12-29;W15 Winterhaven;Hard;Kanadani Lara Moreira;Anna Blinkova;7-6 6-4;R32;;;\r\n")
        raw = codecs.BOM_UTF8 + owner.encode("utf-8")
        with open(self.add, "wb") as f:
            f.write(raw)
        out = self.run_itf()
        self.assertIn("уже у файлі 1", out)                # той самий матч, інший порядок слів і без очок тай-брейку
        data = open(self.add, "rb").read()
        self.assertTrue(data.startswith(raw))
        tail = data[len(raw):].decode("utf-8")
        self.assertEqual(tail.count("\r\n"), 8)
        self.assertNotIn(",W15", tail)                       # роздільник власника
        self.assertEqual(len(self.read(self.add)), 10)

    def test_owner_short_names_and_match_day_are_repeats(self):
        """Власник вписав матч руками: «Прізвище І.», фактичний день (не понеділок) — не дублюється."""
        owner = ("date,tournament,surface,winner,loser,score,round,qual,new\r\n"
                 "2026-11-18,W35 Sao Paulo,Clay,Sigrist I.,Blinkova A.,3-6 6-2 10-4,Q1,1,\r\n"
                 "2026-11-18,W35 Sao Paulo,Clay,Sigrist I.,Blinkova A.,6-0 6-0,Q1,1,\r\n")
        with open(self.add, "w", encoding="utf-8", newline="") as f:
            f.write(owner)
        out = self.run_itf("--dry")
        self.assertIn("уже у файлі 1", out)
        self.assertNotIn("2026-11-16,W35 Sao Paulo,Clay,Isadora Sigrist,Anna Blinkova", out)

    def test_dry_writes_nothing(self):
        out = self.run_itf("--dry")
        self.assertIn("--dry: нічого не записано", out)
        self.assertIn("2026-11-16,W35 Sao Paulo,Clay,Isadora Sigrist,Anna Blinkova,3-6 6-2 10-4,Q1,1,,", out)
        self.assertFalse(os.path.exists(self.add) or os.path.exists(self.junior))

    def test_row_research_add_would_reject_is_not_written(self):
        """Юніорський рядок без жодної гравчині з бази зупинив би research-add --junior (і forecast): не пишеться."""
        with open(self.txt, "w", encoding="utf-8") as f:
            f.write("\n".join(["Zoja Nieznana Women's Singles Overview", "J30 Juniorville", "10 Mar to 16 Mar 2025",
                               "Surface: Hard", "Draw: Main Draw", "1st Round", "W", "H2H", "v", "ESP",
                               "LuciaPerez", "6-2", "6-3"]))
        out = self.run_itf()
        self.assertIn("НЕ записано", out)
        self.assertIn("жодної гравчині з бази", out)
        self.assertIn("Нових рядків немає", out)
        self.assertFalse(os.path.exists(self.junior))

    def test_output_passes_research_add(self):
        self.run_itf()
        code, out, err = run_cli("research-add", self.add)
        self.assertEqual(code, 0, err + out)
        self.assertIn("Додано матчів", out)
        got = set()
        for fn in glob.glob(self.path("data", "wta_matches_fs_manual_*.csv")):
            with open(fn, newline="", encoding="utf-8") as f:
                got |= {(r["winner_name"], r["loser_name"]) for r in csv.DictReader(f)}
        self.assertEqual(got, {(w, l) for _d, _t, w, l, *_ in EXPECTED})
        code, out, err = run_cli("research-add", self.junior, "--junior")
        self.assertEqual(code, 0, err + out)
        self.assertIn("Записано юніорських матчів: 1", out)
        code2, out2, _ = run_cli("research-add", self.add)             # повторний прогін (як щодня forecast)
        self.assertEqual(code2, 0)
        self.assertIn("Нових матчів немає", out2)


if __name__ == "__main__":
    unittest.main()

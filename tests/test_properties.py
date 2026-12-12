"""Властивості порівняння імен і розбору ліній та рахунків на випадкових входах.
Без Hypothesis: генератор random з фіксованим seed, тож прогін відтворюваний; вхід, що впав, видно в повідомленні."""
import random, string, unittest

import helpers  # noqa: F401  (додає корінь проєкту в sys.path)
from itfbot import books as B, util as U
from itfbot.analysis import parse_over
from itfbot.config import USER_BOOKS
from itfbot.core_cmds import _parse_kv
from itfbot.data import parse_games, parse_score, parse_sets
from itfbot.journals.positions import _parse_market

N = 2000


def word(rnd: random.Random, lo: int = 2, hi: int = 9) -> str:
    """Випадкова частина імені, що не є часткою прізвища (de, van, le …)."""
    while True:
        w = "".join(rnd.choice(string.ascii_lowercase) for _ in range(rnd.randint(lo, hi))).capitalize()
        if w.lower() not in U._PARTICLES:
            return w


def person(rnd: random.Random) -> tuple[str, str]:
    first, last = word(rnd, 3), word(rnd)
    while last == first:
        last = word(rnd)
    return first, last


def messy_name(rnd: random.Random) -> str:
    """Довільна «брудна» назва: частки, ініціали, дефіси, крапки, літери з діакритикою."""
    pool = ["de", "van", "le", "Li", "Yu", "Ng", "Ma.", "A.", "B.", "Anna", "Ann", "Wang", "Sørensen", "Weiß", "Dorofeeva-Rybas", "St."]
    return " ".join(rnd.choice(pool) for _ in range(rnd.randint(0, 4)))


class SamePlayer(unittest.TestCase):
    def test_reflexive_and_symmetric(self):
        rnd = random.Random(1)
        for _ in range(N):
            a, b = messy_name(rnd), messy_name(rnd)
            self.assertTrue(U.same_player(a, a), repr(a))
            self.assertEqual(U.same_player(a, b), U.same_player(b, a), (a, b))

    def test_full_name_matches_surname_with_initial(self):
        rnd = random.Random(2)
        for _ in range(N):
            first, last = person(rnd)
            full, short = f"{first} {last}", f"{last} {first[0]}."
            self.assertTrue(U.same_player(full, short), (full, short))
            self.assertTrue(U.same_player(full, f"{last.upper()} {first.upper()}"), full)

    def test_foreign_initial_does_not_match(self):
        rnd = random.Random(3)
        for _ in range(N):
            first, last = person(rnd)
            other = rnd.choice([c for c in string.ascii_uppercase if c not in (first[0], last[0])])
            self.assertFalse(U.same_player(f"{first} {last}", f"{last} {other}."), (first, last, other))

    def test_initial_not_satisfied_by_shared_surname(self):
        # инициал не может совпасть с самой общей фамилией: 'Martinez M.' и 'Carla Martinez' — разные игроки
        for a, b in (("Martinez M.", "Carla Martinez"), ("Yang Y.", "Amy Yang"), ("Kim K.", "Min Kim")):
            self.assertFalse(U.same_player(a, b), (a, b))
        for a, b in (("Dorofeeva-Rybas F.", "Felitsata Dorofeeva-Rybas"), ("Kim J.", "Ji Kim")):
            self.assertTrue(U.same_player(a, b), (a, b))

    def test_shared_first_name_alone_does_not_match(self):
        """T-017: повні імена зі спільним ім'ям і прізвищами, що різняться більш ніж на дві літери, — різні гравчині."""
        rnd = random.Random(11)
        for _ in range(N):
            first, l1 = person(rnd)
            l2 = word(rnd, 4)
            if l2.lower() in (first.lower(), l1.lower()) or abs(len(l1) - len(l2)) <= 2 and sum(
                    x != y for x, y in zip(l1.lower(), l2.lower())) <= 2:
                continue
            self.assertFalse(U.same_player(f"{first} {l1}", f"{first} {l2}"), (first, l1, l2))

    def test_names_without_common_word_never_match(self):
        rnd = random.Random(4)
        for _ in range(N):
            (f1, l1), (f2, l2) = person(rnd), person(rnd)
            if {f1, l1} & {f2, l2}:
                continue
            self.assertFalse(U.same_player(f"{f1} {l1}", f"{f2} {l2}"), (f1, l1, f2, l2))


# згортки транслітерації: (частина слова, інше написання тієї ж частини)
_VARIANTS = [("ia", "ya"), ("ie", "ye"),
             ("ks", "x"), ("kh", "h"), ("sh", "s"), ("ph", "f"), ("j", "i"), ("w", "v"), ("ii", "iy")]


class Translit(unittest.TestCase):
    """util.translit_match — лише кандидати для власника (рішення 11.12.2026); тут — інваріанти самого порівняння."""

    def test_symmetric_and_case_diacritics_invariant(self):
        rnd = random.Random(21)
        pool = messy_name, lambda r: " ".join(person(r))
        for _ in range(N):
            a, b = rnd.choice(pool)(rnd), rnd.choice(pool)(rnd)
            self.assertEqual(U.translit_match(a, b), U.translit_match(b, a), (a, b))
            self.assertEqual(U.translit_match(a, b), U.translit_match(a.upper(), b.lower()), (a, b))

    def test_same_fold_is_not_translit(self):
        """Регістр, дефіс і порядок слів — не транслітерація (їх ведуть swap_order і merge_copies)."""
        rnd = random.Random(22)
        for _ in range(N):
            first, last = person(rnd)
            for other in (f"{last} {first}", f"{first.upper()} {last}", f"{first}-{last}"):
                self.assertEqual(U.translit_match(f"{first} {last}", other), "", (first, last, other))

    def test_variant_spelling_of_long_words_is_a_candidate(self):
        rnd = random.Random(23)
        for _ in range(N):
            first, last = person(rnd)
            a, b = rnd.choice(_VARIANTS)
            stem = first + "a"                 # голосна: варіант не зливається з попередньою літерою ('k' + 'sh')
            alt, other = stem + a + "na", stem + b + "na"
            self.assertEqual(U.translit_match(f"{alt.capitalize()} {last}", f"{other.capitalize()} {last}"), "A",
                             (alt, other, last))

    def test_initials_and_short_words_never_match(self):
        for a, b in (("Roussou F.", "Fani Roussou"), ("Zi Yang", "Ziyi Yang"), ("Anna Petkovic", "Ana Petkovic"),
                     ("Yu Li", "Yu Liu"), ("Maria S Smith", "Maria Smith"), ("Mio Mushika", "Mushika Mio")):
            self.assertEqual(U.translit_match(a, b), "", (a, b))

    def test_known_spellings(self):
        for a, b, t in (("Daria Volkova", "Darya Volkova", "A"), ("Masha Jankovic", "Masa Jankovic", "A"),
                        ("Valeriia Iushchenko", "Valeriya Yushchenko", "A"),
                        ("Ilona Georgiana Ghioroaie", "Ylona Georgiana Ghioroaie", "A"),
                        ("Saumrita Jagadeo Verma", "Saumrita Jagatdeo Verma", "B"),
                        ("Kate Birchoff", "Kate Bierhoff", "B")):
            self.assertEqual(U.translit_match(a, b), t, (a, b))

    def test_fold_is_stable_under_y_to_i(self):
        rnd = random.Random(25)
        for _ in range(N):
            w = "".join(rnd.choice("aeiouyjklmnstvhcz") for _ in range(rnd.randint(2, 10)))
            self.assertEqual(U.translit_word(w), U.translit_word(w.replace("y", "i")), w)
        self.assertEqual(U.translit_match("Yelena Ivanova", "Ielena Ivanova"), "A")

    def test_short_name_candidates(self):
        """Скорочене ім'я розкладу проти повного: прізвище в іншій транслітерації + ініціал (11.12.2026)."""
        rnd = random.Random(26)
        for _ in range(N):
            first, last = person(rnd)
            alt = last + "iana"
            full, short = f"{first} {last}yana", f"{alt.capitalize()} {first[0]}."
            self.assertEqual(U.translit_match(short, full), "A", (short, full))
            self.assertEqual(U.translit_match(full, short), "A", (short, full))
            near = {first[0].lower(), U.translit_word(first.lower())[0]}   # 'W.' і 'V.' — одна буква після згортки
            other = rnd.choice([c for c in string.ascii_uppercase if U.translit_word(c.lower()) not in near])
            self.assertEqual(U.translit_match(f"{alt.capitalize()} {other}.", full), "", (short, full, other))
        for a, b in (("Volkova D.", "Darya Volkova"), ("Li M.", "Mei Li"), ("Kokotukha D.", "Kokotuha D."),
                     ("Ivanova Y.", "Iuliia Ivanova")):
            self.assertEqual(U.translit_match(a, b), "", (a, b))
        for a, b in (("Iwanowa J.", "Yulia Ivanova"), ("Kowalska W.", "Viktoria Kovalska")):   # згортка й ініціала
            self.assertEqual(U.translit_match(a, b), "A", (a, b))
            self.assertEqual(U.translit_match(b, a), "A", (a, b))

    def test_short_candidates_agree_with_match(self):
        """Кандидати для скороченого імені — ті самі, що translit_match, і з опечаткою на початку прізвища."""
        rnd = random.Random(27)
        names = [" ".join(person(rnd)) for _ in range(300)]
        idx = U.translit_index(names)
        for n in names[:120]:
            first, last = n.split(" ", 1)
            sur = rnd.choice([last.replace("a", "ya", 1), last[:1] + "q" + last[2:], last + "h"])
            q = f"{sur.capitalize()} {first[0]}."
            got = {m for m, _t in U.translit_candidates(q, idx)}
            want = {m for m in names if U.translit_match(q, m)}
            self.assertEqual(got, want, q)

    def test_candidates_agree_with_match(self):
        rnd = random.Random(24)
        names = [" ".join(person(rnd)) for _ in range(300)]
        names += [n.replace("a", "ya", 1) for n in names[:100]]
        idx = U.translit_index(names)
        for q in names[:150]:
            got = {n for n, _t in U.translit_candidates(q, idx)}
            want = {n for n in names if n != q and U.translit_match(q, n)}
            self.assertEqual(got, want, q)
            for n in got:                                        # симетрія саме на парах-кандидатах (A і B)
                self.assertEqual(U.translit_match(q, n), U.translit_match(n, q), (q, n))


def price(rnd: random.Random) -> float:
    return rnd.randint(101, 2000) / 100


def total_line(rnd: random.Random) -> float:
    return rnd.randint(12, 38) + 0.5


def dec(rnd: random.Random, x: float) -> str:
    """Число з крапкою або комою."""
    return str(x).replace(".", rnd.choice(".,"))


class LineParsers(unittest.TestCase):
    def test_parse_quote_roundtrip(self):
        rnd = random.Random(5)
        for _ in range(N):
            book = rnd.choice(list(USER_BOOKS))
            want = [(rnd.choice("UH"), total_line(rnd), price(rnd)) for _ in range(rnd.randint(1, 4))]
            tax = rnd.randint(0, 49) / 100
            toks = [("h" if k == "H" else rnd.choice(["", "u", "<"])) + f"{ln}={dec(rnd, o)}" for k, ln, o in want]
            text = rnd.choice([" ", "; "]).join([book, *toks, f"tax={dec(rnd, tax)}"])
            got = B.parse_quote(text)
            self.assertEqual((got["book"], got["quoted"], got["tax"]), (book, want, tax), text)

    def test_parse_quote_rejects_price_not_above_one(self):
        rnd = random.Random(6)
        for _ in range(200):
            text = f"superbet {total_line(rnd)}={rnd.randint(-300, 100) / 100}"
            with self.assertRaises(B.QuoteError, msg=text):
                B.parse_quote(text)

    def test_lines_option_and_over_option_roundtrip(self):
        rnd = random.Random(7)
        for _ in range(N):
            want = {total_line(rnd): price(rnd) for _ in range(rnd.randint(1, 4))}
            text = " ".join(f"{ln}={dec(rnd, o)}" for ln, o in want.items())
            self.assertEqual([(float(k), o) for k, o in _parse_kv(text)], list(want.items()), text)
            self.assertEqual(parse_over(text), want, text)

    def test_parse_market_roundtrip(self):
        rnd = random.Random(8)
        for _ in range(N):
            ln = total_line(rnd)
            for kind, prefixes in (("U", ["u", "<", "under ", "менше "]), ("H", ["h", "-", "−", "фора "])):
                text = rnd.choice(prefixes) + dec(rnd, ln)
                self.assertEqual(_parse_market(text), (kind, ln), text)
            a, b = rnd.randint(0, 7), rnd.randint(0, 7)
            text = rnd.choice(["s", ""]) + f"{a}{rnd.choice('-:')}{b}"
            self.assertEqual(_parse_market(text), ("S", f"{a}-{b}"), text)


def finished_sets(rnd: random.Random) -> list[tuple[int, int]]:
    """2–3 дограні сети з погляду переможниці матчу."""
    def won() -> tuple[int, int]:
        return rnd.choice([(6, rnd.randint(0, 4)), (7, 5), (7, 6)])
    sets = [won(), won()]
    if rnd.random() < 0.5:
        sets.insert(rnd.randint(0, 1), won()[::-1])
    return sets


class ScoreParsers(unittest.TestCase):
    def test_three_parsers_agree_on_finished_scores(self):
        rnd = random.Random(9)
        for _ in range(N):
            sets = finished_sets(rnd)
            text = " ".join(f"{a}-{b}" + (f"({rnd.randint(0, 12)})" if {a, b} == {6, 7} else "") for a, b in sets)
            self.assertEqual(parse_sets(text), sets, text)
            self.assertEqual(parse_games(text), (sum(a for a, _ in sets), sum(b for _, b in sets)), text)
            self.assertEqual(parse_score(text), (sum(a + b for a, b in sets), len(sets)), text)

    def test_unfinished_marker_rejects_everywhere(self):
        rnd = random.Random(10)
        for _ in range(500):
            text = " ".join(f"{a}-{b}" for a, b in finished_sets(rnd)) + " " + rnd.choice(["RET", "W/O", "DEF", "ABN"])
            self.assertEqual((parse_score(text), parse_games(text), parse_sets(text)), (None, None, None), text)


if __name__ == "__main__":
    unittest.main()

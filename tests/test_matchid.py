"""Ідентичність матчів (match_xref).

Усі дані ШТУЧНІ (тестові): вигадані гравчині, id та кефи. Мережа не використовується, платних запусків немає.
"""
import unittest

from helpers import TmpCase
from itfbot import ledger as L, matchid as M, scope

T0 = 1_900_000_000.0
def D(source, sid, p1="Ann Alpha", p2="Bea Beta", start=T0, tour="Brisbane", cat="ITF Women", **kw):
    return M.make_desc(source, sid, p1, p2, start, tournament=tour, category=cat, **kw)


def uid_for_decision(source, source_id, path=None, view=None):
    """match_uid лише для рівнів, які matchgate пропускає далі (exact, verified)."""
    uid, lvl = M.lookup(source, source_id, path, view)
    return uid if lvl in (M.EXACT, M.VERIFIED) else None


class Base(TmpCase):
    def setUp(self):
        super().setUp()
        self.x = self.path("x.jsonl")

    def reg(self, d, now=None):
        return M.register(d, path=self.x, now=T0 if now is None else now)

    def n(self):
        return len(L.read_ledger(self.x))


class Evaluate(unittest.TestCase):
    def test_names_in_any_order_with_same_tournament_and_time_are_exact(self):
        a = D("oddspapi", "1")
        b = D("apify_pinnacle", "9", p1="Bea Beta", p2="Alpha Ann", start=T0 + 1200, tour="ITF Women Brisbane - Final", cat=None)
        self.assertEqual(M.evaluate(a, b)[0], M.EXACT)

    def test_names_alone_never_merge(self):
        a = D("oddspapi", "1")
        no_tour = D("apify_pinnacle", "9", tour=None, cat=None)
        self.assertEqual(M.evaluate(a, no_tour)[0], M.FUZZY)                                    # немає турніру: недостатньо свідчень
        other_tour = D("apify_pinnacle", "9", tour="Chihuahua")
        self.assertNotEqual(M.evaluate(a, other_tour)[0], M.EXACT)                              # той самий день і імена, інше місце
        no_time = D("apify_pinnacle", "9", start=None)
        self.assertEqual(M.evaluate(a, no_time)[0], M.FUZZY)

    def test_time_gender_stage_doubles_and_partial_names(self):
        a = D("oddspapi", "1")
        self.assertEqual(M.evaluate(a, D("x", "2", start=T0 + 4 * 3600))[0], M.FUZZY)           # можливе перенесення: перегляд
        self.assertEqual(M.evaluate(a, D("x", "2", start=T0 + 5 * 86400))[0], M.NONE)
        self.assertEqual(M.evaluate(a, D("x", "2", cat="ITF Men"))[0], M.NONE)                  # стать суперечить
        q = D("x", "2", tour="Brisbane Qualification")
        self.assertEqual(M.evaluate(D("oddspapi", "1", stage=scope.MAIN), q)[0], M.FUZZY)       # кваліфікація проти основної сітки
        self.assertEqual(M.evaluate(a, D("x", "2", p1="Ann/Cat Alpha", p2="Bea Beta"))[0], M.NONE)
        self.assertEqual(M.evaluate(a, D("x", "2", p1="A. Alpha"))[0], M.FUZZY)                 # скорочене ім'я: частково

class Letters(unittest.TestCase):
    """T-010: ø, đ, æ, ß, ł не розкладаються NFKD і раніше просто випадали ('Sørensen' -> 'srensen')."""

    def test_names_with_letters_without_decomposition(self):
        rel = M.name_relation
        self.assertEqual(rel("Sørensen L.", "Louise Sorensen"), "partial")
        self.assertEqual(rel("Đorđević A.", "Ana Dordevic"), "partial")
        self.assertEqual(rel("Weiß J.", "Julia Weiss"), "partial")
        self.assertEqual(rel("Ærøe M.", "Maja Aeroe"), "partial")
        self.assertEqual(rel("Łucja Michałowska", "Lucja Michalowska"), "equal")
        self.assertEqual(rel("Sørensen L.", "Louise Rensen"), "different")
        self.assertEqual(M.name_tokens("SØRENSEN Louise"), frozenset(("sorensen", "louise")))
        self.assertEqual(rel("Işık", "Isik"), "equal")
        self.assertEqual(rel("Þórsdóttir", "Thorsdottir"), "equal")
        self.assertEqual(rel("Ǿstergaard L.", "Lea Ostergaard"), "partial")     # ǿ розкладається на ø + наголос

    def test_new_fold_only_extends_the_old_one(self):
        """Поза літерами, які стара згортка викидала цілком, результат той самий: зв'язки контуру A для звичайних імен не змінюються."""
        for c in map(chr, range(0x20, 0x250)):
            old = M._fold_key(c)
            if old:
                self.assertEqual(M._fold(c), old, ascii(c))

    def test_same_match_with_and_without_special_letters_is_exact(self):
        a = D("oddspapi", "1", p1="Louise Sørensen", p2="Ana Đorđević", tour="Sønderborg")
        b = D("apify", "x", p1="Ana Dordevic", p2="Louise Sorensen", tour="Sonderborg")
        self.assertEqual(M.place_tokens("ITF W15 Sønderborg"), frozenset(("sonderborg",)))
        self.assertEqual(M.evaluate(a, b)[0], M.EXACT)

    def test_schedule_key_is_unchanged(self):
        """Ключ розкладу вже записаний у match_xref.jsonl (журнал лише дописується): нова згортка імен його не змінює."""
        from itfbot import matchgate as G
        self.assertEqual(G.schedule_key(None, [("Sørensen L.", "Łucja Michałowska")], T0), ("schedule", "083de3ef78f0"))
        self.assertEqual(G.schedule_key(None, [("Ann Alpha", "Bea Beta")], T0), ("schedule", "9133528304d3"))


class Register(Base):
    def test_new_match_gets_stable_uid_and_second_source_links_to_it(self):
        r1 = self.reg(D("oddspapi", "fx1"))
        self.assertEqual((r1["action"], r1["level"]), ("created", "exact"))
        r2 = self.reg(D("apify_pinnacle", "999", start=T0 + 600, tour="ITF Women Brisbane - Final", cat=None))
        self.assertEqual((r2["action"], r2["uid"]), ("linked", r1["uid"]))
        v = M.load(self.x)
        self.assertEqual(len(v["uids"]), 1)
        self.assertEqual(set(v["uids"][r1["uid"]]["links"]), {("oddspapi", "fx1"), ("apify_pinnacle", "999")})
        self.assertEqual(uid_for_decision("apify_pinnacle", "999", view=v), r1["uid"])
        self.assertEqual(r1["uid"], M._uid_for("oddspapi", "fx1"))                              # uid детермінований: не залежить від порядку імпорту

    def test_repeated_import_adds_nothing(self):
        self.reg(D("oddspapi", "fx1"))
        self.reg(D("apify_pinnacle", "999", tour="Brisbane"))
        n = self.n()
        for _ in range(3):
            self.assertEqual(self.reg(D("oddspapi", "fx1"))["action"], "known")
            self.assertEqual(self.reg(D("apify_pinnacle", "999", tour="Brisbane"))["action"], "known")
        self.assertEqual(self.n(), n)
        self.assertTrue(L.verify_ledger(L.read_ledger(self.x))[0])

    def test_external_id_cannot_join_two_different_matches(self):
        r = self.reg(D("oddspapi", "fxA"))
        r2 = self.reg(D("oddspapi", "fxA", p1="Cat Gamma", p2="Dee Delta"))                       # той самий id, інші гравчині
        self.assertEqual((r2["action"], r2["uid"]), ("conflict", None))
        self.assertEqual(len(M.load(self.x)["conflicts"]), 1)
        n = self.n()
        self.reg(D("oddspapi", "fxA", p1="Cat Gamma", p2="Dee Delta"))                            # повтор: конфлікт не дублюється
        self.assertEqual(self.n(), n)
        self.assertEqual(uid_for_decision("oddspapi", "fxA", path=self.x), r["uid"])            # id лишається за першим матчем
        self.assertEqual(len(M.load(self.x)["uids"]), 1)

    def test_homonyms_on_one_day_are_separate_matches(self):
        a = self.reg(D("oddspapi", "1", tour="Brisbane"))
        b = self.reg(D("oddspapi", "2", tour="Chihuahua"))                                        # ті самі імена й день, інший турнір
        self.assertNotEqual(a["uid"], b["uid"])
        self.assertEqual(len(M.load(self.x)["uids"]), 2)

    def test_moved_match_same_id_keeps_uid_and_history(self):
        r = self.reg(D("oddspapi", "fx1"))
        n_uids = len(M.load(self.x)["uids"])
        r2 = self.reg(D("oddspapi", "fx1", start=T0 + 86400), now=T0 + 10)
        self.assertEqual((r2["action"], r2["uid"]), ("moved", r["uid"]))
        v = M.load(self.x)
        self.assertEqual(len(v["uids"]), n_uids)
        h = v["uids"][r["uid"]]["history"]
        self.assertEqual([(x["kind"], x["old_start"], x["new_start"], x["found_ts"]) for x in h], [("moved", T0, T0 + 86400, T0 + 10)])
        self.assertEqual(self.reg(D("oddspapi", "fx1", start=T0 + 86400))["action"], "known")      # повтор нового часу нічого не додає
        self.assertEqual(uid_for_decision("oddspapi", "fx1", view=M.load(self.x)), r["uid"])

    def test_moved_match_with_new_id_goes_to_review_not_duplicate(self):
        self.reg(D("oddspapi", "fx1"))
        r = self.reg(D("oddspapi", "fx1b", start=T0 + 5 * 3600))                                  # джерело видало інший id для перенесеного матчу
        self.assertEqual(r["action"], "review")
        v = M.load(self.x)
        self.assertEqual(len(v["uids"]), 1)                                                       # дубліката match_uid немає
        self.assertIsNone(uid_for_decision("oddspapi", "fx1b", view=v))                         # до рішення людини не допускається
        self.assertEqual(M.summary(view=v)["open_reviews"], 1)

    def test_ambiguity_goes_to_review_and_manual_resolution(self):
        u1 = self.reg(D("oddspapi", "1"))["uid"]
        self.assertEqual(self.reg(D("oddspapi", "2"))["action"], "review")                        # те саме джерело дало інший id: не зливати автоматично
        rid0 = next(iter(M.load(self.x)["reviews"]))
        u2 = M.resolve(rid0, "reject", path=self.x, now=T0 + 1)                                    # людина: це окремий матч
        self.assertNotEqual(u1, u2)
        r = self.reg(D("apify_pinnacle", "77", tour="ITF Women Brisbane - Final", cat=None), now=T0 + 2)
        self.assertEqual(r["action"], "review")                                                    # два однаково придатні кандидати
        v = M.load(self.x)
        self.assertIsNone(uid_for_decision("apify_pinnacle", "77", view=v))
        rid = [k for k, x in v["reviews"].items() if x["status"] == "open"][0]
        self.assertEqual(M.resolve(rid, "confirm", uid=u1, path=self.x, now=T0 + 5), u1)
        v = M.load(self.x)
        self.assertEqual(M.lookup("apify_pinnacle", "77", view=v), (u1, "verified"))
        self.assertIsNotNone(uid_for_decision("apify_pinnacle", "77", view=v))
        self.assertEqual(v["reviews"][rid]["status"], "confirm")
        with self.assertRaises(ValueError):
            M.resolve(rid, "confirm", uid=u1, path=self.x)                                         # перегляд уже закрито

    def test_reject_creates_separate_match(self):
        self.reg(D("oddspapi", "1"))
        self.assertEqual(self.reg(D("apify_pinnacle", "5", start=T0 + 5 * 3600, tour="Brisbane"))["action"], "review")
        rid = next(iter(M.load(self.x)["reviews"]))
        new = M.resolve(rid, "reject", path=self.x, now=T0 + 1)
        v = M.load(self.x)
        self.assertEqual(len(v["uids"]), 2)
        self.assertEqual(M.lookup("apify_pinnacle", "5", view=v), (new, "exact"))

    def test_doubles_are_skipped(self):
        r = self.reg(D("oddspapi", "d", p1="Ann A/Cat C", p2="Bea B/Dee D"))
        self.assertEqual(r["action"], "skipped")
        self.assertEqual(self.n(), 0)

    def test_unknown_record_types_and_missing_fields_are_tolerated(self):
        self.reg(D("oddspapi", "1"))
        L.append_record(self.x, "future_type", {"x": 1}, now=T0 + 1)
        v = M.load(self.x)
        self.assertEqual(len(v["uids"]), 1)
        self.assertEqual(self.reg(D("oddspapi", "1"))["action"], "known")


class ConcurrentWriters(Base):
    """Два процеси пишуть в один журнал: без блокування seq/prev розходяться, і verify_ledger падає назавжди."""

    CODE = ("import sys; sys.path.insert(0, sys.argv[1]); from itfbot import ledger as L, matchid as M\n"
            "for i in range(15):\n"
            "    t = sys.argv[3] + str(i)\n"
            "    M.register(M.make_desc('oddspapi', t, 'Ann ' + t + 'qq', 'Bea Zz' + t,\n"
            "                           1_900_000_000.0 + 86400 * (i + 100 * ord(sys.argv[3])), tournament='Tour ' + t,\n"
            "                           category='ITF Women'),\n"
            "               path=sys.argv[2], now=1_900_000_000.0 + i)\n"
            "    L.append_record(sys.argv[2], 'note', {'i': i}, now=1_900_000_000.0 + i)\n")

    def test_parallel_processes_keep_chain_valid(self):
        import os, subprocess, sys
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        procs = [subprocess.Popen([sys.executable, "-c", self.CODE, root, self.x, tag]) for tag in ("a", "b", "c")]
        for pr in procs:
            self.assertEqual(pr.wait(timeout=120), 0)
        recs = L.read_ledger(self.x)
        self.assertEqual(sum(1 for r in recs if r["type"] == "note"), 3 * 15)          # ни одна запись не потеряна
        self.assertTrue(L.verify_ledger(recs)[0], L.verify_ledger(recs)[1])

    def test_nested_calls_in_one_process_do_not_deadlock(self):
        self.reg(D("oddspapi", "1"))
        self.reg(D("oddspapi", "2", p1="Cat Gamma"))
        self.assertTrue(L.verify_ledger(L.read_ledger(self.x))[0])


# ---------- метадані Apify ----------
# ---------- сумісність зі старими журналами ----------


if __name__ == "__main__":
    unittest.main()

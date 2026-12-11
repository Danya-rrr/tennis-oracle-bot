"""name_links: рішення власника про написання імен (11.12.2026) — читання, дописування, команда name-link."""
import os, unittest

from helpers import FAV_A, FAV_B, ModelCase, TmpCase, run_cli
from itfbot import name_links as L


class Links(TmpCase):
    def test_no_file_means_no_decisions(self):
        self.assertEqual(L.load_links().pairs, {})
        self.assertIsNone(L.same_as("Daria Volkova"))
        self.assertEqual(L.decided("Daria Volkova", "Darya Volkova"), "")

    def test_same_and_other_are_read_without_case_and_diacritics(self):
        L.append_link("Daria Volkova", "Darya Volkova", L.SAME)
        L.append_link("Camila Rodero", "Camila Romero", L.OTHER)
        self.assertEqual(L.same_as("DARIA  volkova"), "Darya Volkova")
        self.assertEqual(L.same_as("Dária Volkova"), "Darya Volkova")
        self.assertTrue(L.is_other("Camila Romero", "Camila Rodero"))            # в будь-якому порядку
        self.assertEqual(L.decided("camila rodero", "Camila Romero"), L.OTHER)
        self.assertIsNone(L.same_as("Camila Rodero"))

    def test_later_row_overrides_and_text_is_kept(self):
        path = self.path("name_links.csv")
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            f.write("name,base_name,decision,date\r\nKate Birchoff,Kate Bierhoff,other,2026-12-11")   # без \n у кінці
        L.append_link("Kate Birchoff", "Kate Bierhoff", L.SAME)
        self.assertEqual(L.same_as("Kate Birchoff"), "Kate Bierhoff")
        with open(path, encoding="utf-8-sig", newline="") as f:
            text = f.read()
        head = "name,base_name,decision,date\r\nKate Birchoff,Kate Bierhoff,other,2026-12-11\r\n"
        self.assertTrue(text.startswith(head))
        self.assertEqual(text.count("\r\n"), 3)                     # кінці рядків файлу збережено

    def test_hints_skip_known_confirmed_and_rejected(self):
        counts = {"Darya Volkova": 43, "Camila Romero": 236, "Camila Rodero": 39, "Masa Jankovic": 10}
        cache: dict = {}
        self.assertEqual(L.hints("Daria Volkova", counts, cache), [("Darya Volkova", "A", 43)])
        self.assertEqual(cache["_translit_sig"], (id(counts), len(counts)))   # індекс зберігся для наступних імен
        self.assertEqual(L.hints("darya volkova", counts, cache), [])           # уже є в базі
        L.append_link("Daria Volkova", "Darya Volkova", L.SAME)
        self.assertEqual(L.hints("Daria Volkova", counts, cache), [])           # власник підтвердив
        self.assertEqual([n for n, _t, _k in L.hints("Camila Ronero", counts)], ["Camila Romero", "Camila Rodero"])
        L.append_link("Camila Ronero", "Camila Rodero", L.OTHER)
        self.assertEqual([n for n, _t, _k in L.hints("Camila Ronero", counts)], ["Camila Romero"])
        text = L.hint_text("Masha Jankovic", L.hints("Masha Jankovic", counts))
        self.assertIn('name-link "Masha Jankovic" "Masa Jankovic"', text)

    def test_repeated_same_returns_to_earlier_link(self):
        for base in ("Kate Bierhoff", "Kate Birch", "Kate Bierhoff"):
            L.append_link("Kate Birchoff", base, L.SAME)
        self.assertEqual(L.same_as("Kate Birchoff"), "Kate Bierhoff")

    def test_later_reverse_row_wins(self):
        L.append_link("Anna Iakovleva", "Anna Jakovleva", L.SAME)
        L.append_link("Anna Jakovleva", "Anna Iakovleva", L.OTHER)
        self.assertEqual(L.decided("Anna Iakovleva", "Anna Jakovleva"), L.OTHER)
        self.assertTrue(L.is_other("Anna Iakovleva", "Anna Jakovleva"))
        self.assertIsNone(L.same_as("Anna Iakovleva"))

    def test_excel_bom_and_semicolon_are_kept(self):
        path = self.path("name_links.csv")
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            f.write("name;base_name;decision;date\r\nMasha Jankovic;Masa Jankovic;same;2026-12-11\r\n")
        self.assertEqual(L.same_as("Masha Jankovic"), "Masa Jankovic")
        L.append_link("Daria Volkova", "Darya Volkova", L.SAME)
        with open(path, "rb") as f:
            raw = f.read()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"\r\nDaria Volkova;Darya Volkova;same;", raw)
        self.assertEqual(L.same_as("Daria Volkova"), "Darya Volkova")

    def test_hint_text_without_candidates_is_empty(self):
        self.assertEqual(L.hint_text("Daria Volkova", []), "")

    def test_cache_rebuilds_when_counts_grow(self):
        counts = {"Darya Volkova": 43}
        cache: dict = {}
        self.assertEqual(L.hints("Masha Jankovic", counts, cache), [])
        counts["Masa Jankovic"] = 10
        self.assertEqual(L.hints("Masha Jankovic", counts, cache), [("Masa Jankovic", "A", 10)])

    def test_safe_load_survives_excel_codepage(self):
        with open(self.path("name_links.csv"), "wb") as f:
            f.write("name,base_name,decision\nŁucja Kowalska,Lucja Kowalska,same\n".encode("cp1250"))
        with self.assertRaises(UnicodeDecodeError):
            L.load_links()
        lk = L.load_links_safe()
        self.assertEqual(lk.pairs, {})
        self.assertIn("UTF-8", lk.error)
        self.assertIsNone(L.same_as("Łucja Kowalska"))

    def test_unknown_decision_is_refused(self):
        with self.assertRaises(ValueError):
            L.append_link("A B", "C D", "maybe")
        self.assertFalse(os.path.exists(self.path("name_links.csv")))


class Command(ModelCase):
    def setUp(self):
        if os.path.exists(self.path("name_links.csv")):
            os.remove(self.path("name_links.csv"))

    def test_link_to_base_name(self):
        code, out, _err = run_cli("name-link", "Anna Blinkowa", FAV_A.lower())
        self.assertEqual(code, 0, out)
        self.assertEqual(L.same_as("Anna Blinkowa"), FAV_A)  # написання бази, а не як введено
        code, out, _err = run_cli("name-link", "Hind Hedar", FAV_B, "--other")
        self.assertEqual(code, 0, out)
        self.assertTrue(L.is_other("Hind Hedar", FAV_B))

    def test_unknown_base_name_writes_nothing(self):
        code, _out, err = run_cli("name-link", "Daria Volkova", "Nobody Atall")
        self.assertNotEqual(code, 0)
        self.assertIn("немає серед гравчинь у model.json", err)
        self.assertFalse(os.path.exists(self.path("name_links.csv")))

    def test_same_spelling_needs_no_decision(self):
        code, _out, err = run_cli("name-link", FAV_A.upper(), FAV_A)
        self.assertIn("те саме написання", err)
        self.assertFalse(os.path.exists(self.path("name_links.csv")))


if __name__ == "__main__":
    unittest.main()

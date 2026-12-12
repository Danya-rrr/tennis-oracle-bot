"""names-check: пари транслітерацій серед жіночих повних імен бази з доказами (лише друк, 11.12.2026)."""
import argparse, contextlib, csv, io, os, unittest

from helpers import TmpCase
from itfbot import name_links as L
from itfbot import names_check as nc


def m(date, w, l, tid="T1", rd="R32", fs=False, tour="W"):
    return {"date": date, "w": w, "l": l, "tid": "" if fs else tid, "rd": rd, "fs": fs, "tour": tour}


MATCHES = [
    m(20230102, "Darya Volkova", "Some One"), m(20240108, "Darya Volkova", "Some Two"),
    m(20250106, "Some Three", "Darya Volkova"), m(20250602, "Daria Volkova", "Some Four", fs=True),
    # грали між собою й мають інші матчі в один день — дві різні гравчині
    m(20240115, "Camila Romero", "Camila Rodero"), m(20240122, "Camila Romero", "Some One", tid="T2"),
    m(20240122, "Camila Rodero", "Some Two", tid="T3"),
    # той самий понеділок і турнір: одна в кваліфікації, друга в основній сітці — ознака тієї самої
    m(20240205, "Ilona Ghioroaie", "Some Five", tid="T9", rd="Q1"),
    m(20240205, "Ylona Ghioroaie", "Some Six", tid="T9", rd="R32"),
    m(20240212, "Ylona Ghioroaie", "Some Seven", tid="T10"),
    m(20240101, "Ivan Volkov", "Ivan Volkoff", tour="M"),                       # чоловіки не беруться
]


class NamesCheck(TmpCase):
    def setUp(self):
        super().setUp()
        with open(self.path("data", "wta_matches_2024.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["tourney_date", "winner_name", "winner_ioc", "loser_name", "loser_ioc", "score"])
            w.writerow([20240108, "Darya Volkova", "RUS", "Some Two", "ESP", "6-1 6-1"])
            w.writerow([20230102, "Darya Volkova", "RUS", "Some One", "ESP", "6-1 6-1"])
            w.writerow([20250106, "Some Three", "KAZ", "Darya Volkova", "KAZ", "6-1 6-1"])

    def report(self, names=None):
        return "\n".join(nc.report(MATCHES, names, data_dir=self.path("data")))

    def test_pairs_with_evidence(self):
        out = self.report()
        self.assertIn("A 2, B 1", out)                                           # Romero/Rodero — одна літера
        lines = out.splitlines()
        heads = [x for x in lines if x[:2] in ("A ", "B ")]
        self.assertEqual(heads[0], "A «Darya Volkova» 3 м., 2023–2025, RUS  |  «Daria Volkova» 1 м., 2025, ?")
        # поровну матчів — за абеткою
        self.assertTrue(heads[-1].startswith("B «Camila Rodero» 2 м., 2024, ?  |  «Camila Romero» 2 м."), heads)
        self.assertNotIn("Volkov", "\n".join(x for x in lines if "Ivan" in x))
        self.assertIn("грали між собою: так; матчі в один день: 2", out)          # 15.01 (між собою) і 22.01
        ghi = lines[lines.index(next(x for x in heads if "Ghioroaie" in x)) + 1]
        self.assertIn("матчі в один день: 0; квал. однієї й основа другої в одному турнірі: 1", ghi)
        self.assertIn('та сама: name-link "Daria Volkova" "Darya Volkova"', out)

    def test_owner_decision_is_shown_and_no_command(self):
        L.append_link("Camila Rodero", "Camila Romero", L.OTHER)
        out = self.report()
        self.assertIn("рішення власника: інша", out)
        self.assertNotIn('name-link "Camila Rodero"', out)

    def test_given_names(self):
        out = self.report(["Valeriia Iushchenko", "Dária Volkova", "Nobody Here"])
        self.assertIn("«Dária Volkova» — немає в базі", out)
        self.assertIn("«Valeriia Iushchenko»: кандидатів немає", out)
        self.assertIn("«Nobody Here»: кандидатів немає", out)

    def test_abbreviated_records_are_not_pairs(self):
        """Пари — лише повних імен: «Yang Y.» / «Ya Jiang» (згортка y/j -> i для піньїня хибна) іде окремим коротким
        розділом у кінці; понад SHORT_MAX скорочених записів — лише кількість."""
        extra = [m(20240304, "Yang Y.", "Ya Jiang"), m(20240311, "Su Jeong Jang", "Some One"),
                 m(20240318, "Zhang J.", "Jiaxue Zang")]
        out = "\n".join(nc.report(MATCHES + extra, data_dir=self.path("data")))
        self.assertIn("A 2, B 1", out)                                           # як без скорочених записів
        heads = [x for x in out.splitlines() if x[:2] in ("A ", "B ")]
        self.assertFalse([x for x in heads if "Yang" in x or "Zhang" in x], heads)
        self.assertNotIn('name-link "Yang Y."', out)
        tail = out[out.index("Скорочені записи з кандидатом"):]
        self.assertIn("Скорочені записи з кандидатом іншого написання: 2", tail)
        self.assertIn("«Yang Y.» 1 м. — «Su Jeong Jang» 1 м., «Ya Jiang» 1 м.", tail)
        self.assertIn("«Zhang J.» 1 м. — «Jiaxue Zang» 1 м.", tail)
        many = [m(20240401 + i, f"Zhang {c}.", f"{c}iaxue Zang") for i, c in enumerate("JKLMNOPQRSTUVWXYZ")]
        lines = nc.report(MATCHES + many, data_dir=self.path("data"))
        short = [x for x in lines if "Скорочені записи" in x]
        self.assertEqual(len(short), 1)
        self.assertIn(f"Скорочені записи з кандидатом іншого написання: {len('JKLMNOPQRSTUVWXYZ')}", short[0])
        self.assertIn("Список не друкую", short[0])
        self.assertFalse([x for x in lines if x.startswith("    «Zhang")])
        given = "\n".join(nc.report(MATCHES + extra, ["Yang Y."], data_dir=self.path("data")))
        self.assertIn("«Yang Y.» 1 м. — «Su Jeong Jang» 1 м., «Ya Jiang» 1 м.", given)
        self.assertNotIn("кандидатів немає", given)

    def test_command_reads_base_and_writes_nothing(self):
        before = sorted(os.listdir(self.tmp))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            nc.names_check_cmd(argparse.Namespace(names=None))
        self.assertIn("A 0, B 0", buf.getvalue())                     # у файлі лише одна Volkova
        self.assertEqual(sorted(os.listdir(self.tmp)), before)


if __name__ == "__main__":
    unittest.main()

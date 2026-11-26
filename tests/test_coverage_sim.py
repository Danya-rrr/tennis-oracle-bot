"""Інструмент обов'язкового прогону K1′ (tools/coverage_sim.py): код рішень з quality.py, розподіл траєкторій, K1′(а)/(б), K2,
K4, K5, нові зерна, контрольні точки (продовження, відмова при іншому SHA), детермінованість. Синтетичний дизайн, без data/."""
import contextlib, io, json, math, os, random, shutil, sys, tempfile, unittest
from unittest import mock

import helpers  # noqa: F401
from itfbot import qstats as Q, quality as QL

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import coverage_sim as C  # noqa: E402


def synth_hist(path, weeks=40, per_week=40, seed=3):
    """Дизайн у форматі --dump: d, tid, lvl, rd, u, c, w, l, p, y, pw_w."""
    import datetime
    rnd = random.Random(seed)
    d0 = datetime.date(2024, 6, 3)
    out = []
    for k in range(weeks):
        day = d0 + datetime.timedelta(days=7 * k)
        for i in range(per_week):
            p = rnd.uniform(0.2, 0.8)
            out.append({"d": int(day.strftime("%Y%m%d")), "tid": f"T{k}-{i % 6}", "lvl": "25", "rd": "R32",
                        "u": rnd.uniform(0.5, 0.8), "c": 1, "w": f"N{rnd.randrange(300)}", "l": f"M{rnd.randrange(300)}",
                        "p": p, "y": 1 if rnd.random() < p else 0, "pw_w": rnd.uniform(0.1, 0.9)})
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f)


class ConstantsTests(unittest.TestCase):
    def test_decision_code_and_constants_from_quality(self):
        self.assertEqual(C.CRITERIA, QL.CRITERIA)
        self.assertNotIn("T2_slope0", C.CRITERIA)                                   # RA13
        self.assertEqual(C.METHODS, QL.DECISION_METHODS)
        self.assertEqual(C.LEVEL, {8: 0.95, 12: 0.95, 24: 0.975, 36: 0.975})
        self.assertEqual(C.GAP, QL.GAP)
        self.assertEqual((C.POOL_FACTOR, C.CELL_FACTOR, C.MIN_EVAL, C.FAIL_MAX), (1.2, 1.6, 200, 0.01))
        self.assertEqual(C.SEED_TAG, "k1prime")
        self.assertEqual(C.CANDIDATE, "WP_CR1")
        self.assertEqual({k: C.MIN_K5[k] for k in ("n", "clusters_tw", "weeks")}, {"n": 2000, "clusters_tw": 100, "weeks": 12})

    def test_allocation_rule_and_operating_characteristic(self):
        al = C.allocation()
        self.assertEqual(len(al), 52)
        self.assertEqual(sum(al.values()), 292000)
        self.assertTrue(all(n >= 2000 for n in al.values()))
        self.assertEqual(al[("FULL", "CAL", "NULL")], 5000)
        self.assertEqual(al[("V300", "STRESS", "NULL")], 6000)
        self.assertEqual(al[("FULL", "WEEK", "NULL")], 30000)
        self.assertEqual(al[("V150", "PLAYER", "NULL")], 2000)
        fam = 1 - (1 - C.k1_false_reject(60000, 0.025)) ** 80 * (1 - C.k1_false_reject(60000, 0.0125)) ** 80
        self.assertLess(fam, 0.015)                                                   # docstring: ≤ 1,2 %
        self.assertGreater(C.k1_false_reject(8000, 0.0125), 0.3)                      # чому 2 000 на комірку замало для K1′(а)


def acc_entry(n_eval, lo, up, nan=0, width=0.03, nall=None, k5=None):
    nall = nall if nall is not None else n_eval + nan
    a = [n_eval, lo, up, nan, width * n_eval, 0, 0, n_eval, nall, 0, 0, 0]
    if k5:
        a[9], a[10], a[11] = k5
    return a


def synthetic_acc(rate=0.0125, overrides=None):
    """Накопичувачі для всіх комірок, переглядів, критеріїв і методів з частками промахів = rate (номінал 97,5 % або 95 %)."""
    acc = {}
    for cell, n in C.allocation().items():
        key = "/".join(cell)
        d = {}
        for look in C.LOOKS:
            lvl = C.LEVEL[look]
            nom = (1 - lvl) / 2
            for crit in C.CRITERIA:
                for m in C.METHODS:
                    ne = n if cell[0] in ("FULL", "V300") else 0
                    r = (overrides or {}).get((cell, look, crit, m), nom)
                    w = 0.03 + 0.001 * C.TIE_ORDER.index(m)
                    d[f"{look}|{crit}|{lvl}|{m}"] = acc_entry(ne, round(ne * r), round(ne * r), width=w, nall=n)
        acc[key] = d
    return acc


class EvaluateTests(unittest.TestCase):
    def test_nominal_methods_all_eligible_narrowest_chosen(self):
        ev = C.evaluate(synthetic_acc())
        self.assertEqual(ev["verdict"], "PASSED")
        self.assertTrue(all(all(ev["eligible"][c].values()) for c in C.CRITERIA))
        self.assertEqual(ev["selection"]["T1_bias"]["method"], "W_CR1")             # найвужчий

    def test_pooled_undercoverage_rejects_method(self):
        ov = {(cell, look, crit, "W_CR1"): 0.018 for cell in C.allocation() if cell[1] == "PLAYER" for look in (24, 36)
              for crit in C.CRITERIA}
        ev = C.evaluate(synthetic_acc(overrides=ov))
        self.assertFalse(ev["eligible"]["T1_bias"]["W_CR1"])
        self.assertEqual(ev["selection"]["T1_bias"]["method"], "W_CR2")
        fails = [r for r in ev["pooled"] if r["status"] == "fail"]
        self.assertTrue(all(r["method"] == "W_CR1" and r["regime"] == "PLAYER" for r in fails))

    def test_cell_gross_undercoverage_rejects(self):
        ov = {(("FULL", "CAL", "BIAS_HI"), 12, "T2_bias", "W_CR1"): 0.06}
        ev = C.evaluate(synthetic_acc(overrides=ov))
        self.assertFalse(ev["eligible"]["T2_bias"]["W_CR1"])
        self.assertIn("T2_bias|W_CR1", ev["cell_violations"])

    def test_k2_rejects(self):
        acc = synthetic_acc()
        a = acc["FULL/CAL/NULL"]["12|T1_slope|0.95|W_CR1"]
        a[3], a[8] = 100, a[8] + 100                                                   # > 1 % невдалих оцінок
        ev = C.evaluate(acc)
        self.assertFalse(ev["eligible"]["T1_slope"]["W_CR1"])

    def test_k5_and_fail(self):
        ov = {(cell, look, "B_bias", m): 0.0175 for cell in C.allocation() if cell[1] == "STRESS" for look in (24, 36) for m in C.METHODS}
        acc = synthetic_acc(overrides=ov)
        ev = C.evaluate(acc)
        self.assertEqual(ev["selection"]["B_bias"]["rule"], "FAIL")
        self.assertEqual(ev["verdict"], "FAIL")
        for cell, d in acc.items():                                                    # при MIN_K5 — у номіналі
            for k, a in d.items():
                look, crit, lvl, m = k.split("|")
                nom = (1 - float(lvl)) / 2
                a[9], a[10], a[11] = a[0], round(a[0] * nom), round(a[0] * nom)
        ev = C.evaluate(acc)
        self.assertEqual(ev["cell_violations"], {})                                     # лише K1′(а): K5 може допомогти
        self.assertEqual(ev["selection"]["B_bias"]["rule"], "K5")
        self.assertEqual(ev["verdict"], "K5_RAISE_MINIMUMS")

    def test_not_evaluated_pool_below_min_eval(self):
        ev = C.evaluate(synthetic_acc())
        self.assertTrue(all(r["status"] != "fail" for r in ev["pooled"]))


class RunTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.mkdtemp(prefix="covsim_")
        self.addCleanup(shutil.rmtree, self.td, True)
        self.hist = os.path.join(self.td, "hist.json")
        synth_hist(self.hist)
        C._C.clear()
        self.sel = [("V150", "CAL", "NULL"), ("FULL", "WEEK", "NULL")]

    def run_(self, ck, **kw):
        return C.run_all(self.hist, os.path.join(self.td, ck), procs=1, seed_tag=kw.pop("seed_tag", "testtag"), sel=self.sel, sims=6,
                         log=lambda *_: None, **kw)

    def test_end_to_end_resume_and_determinism(self):
        a = self.run_("ck1")
        self.assertEqual(a["sims"], {"V150/CAL/NULL": 6, "FULL/WEEK/NULL": 6})
        self.assertIn(a["verdict"], ("PASSED", "K5_RAISE_MINIMUMS", "FAIL"))
        pb = a["protocol_block"]["coverage_check"]
        for k in ("tool_sha256", "quality_sha256", "qstats_sha256", "hist_sha256", "result_sha256"):
            self.assertTrue(pb[k])
        os.remove(os.path.join(self.td, "ck1", "FULL_WEEK_NULL__0.json"))             # обрив: продовження з місця зупинки
        b = self.run_("ck1")
        c = self.run_("ck2")                                                            # з нуля в іншу теку
        for x in (b, c):
            self.assertEqual(json.dumps(x["table"], sort_keys=True), json.dumps(a["table"], sort_keys=True))
            self.assertEqual(x["selection"], a["selection"])
            self.assertEqual(x["protocol_block"]["coverage_check"]["result_sha256"], a["protocol_block"]["coverage_check"]["result_sha256"])

    def test_forbidden_seed_tags_and_header_mismatch(self):
        for tag in ("stage1", "stage2"):
            with self.assertRaises(SystemExit):
                self.run_("ckx", seed_tag=tag)
        self.run_("ck3")
        rp = os.path.join(self.td, "ck3", "run.json")
        d = json.load(open(rp, encoding="utf-8"))
        d["head"]["tool_sha256"] = "0" * 64
        json.dump(d, open(rp, "w", encoding="utf-8"))
        with self.assertRaises(SystemExit):
            self.run_("ck3")
        with self.assertRaises(SystemExit):
            C.run_all(self.hist, os.path.join(self.td, "ck4"), procs=1, seed_tag="t", sel=self.sel, sims=2, expect_hist="f" * 64,
                      log=lambda *_: None)

    def test_decisions_use_quality_minimums(self):
        with mock.patch.object(QL, "minimums", return_value=(False, {"n": 0, "clusters_tw": 0, "weeks": 0,
                                                                      "max_cluster_share": None, "max_week_share": None})) as mm:
            r = self.run_("ck5")
        self.assertTrue(mm.called)
        self.assertTrue(all(row["n_eval"] == 0 for row in r["table"]))                 # без мінімумів — жодної оцінки покриття

    def test_summary_md_structure(self):
        md = C.summary_md(self.run_("ck6"))
        for h in ("# Обов'язковий прогін K1′", "## Вибір методу", "## K1′(а)", "## K1′(б) і K2", "## Блок для протоколу"):
            self.assertIn(h, md)


if __name__ == "__main__":
    unittest.main()

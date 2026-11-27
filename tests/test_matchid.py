"""Ідентичність матчів (match_xref), метадані Apify, захист від витоку.

Усі дані ШТУЧНІ (тестові): вигадані гравчині, id та кефи. Мережа не використовується, платних запусків немає.
"""
import csv, json, os, time, unittest

from helpers import TmpCase
from itfbot import apify_meta as AM, asof, competition as C, ledger as L, matchid as M, oddsbook as O, scope

T0 = 1_900_000_000.0
RULES = {"name": "t", "initial_bankroll": 1000.0, "book": "superbet.pl", "tax": 0.12, "push_refund": "after_tax", "from": "", "to": ""}


def D(source, sid, p1="Ann Alpha", p2="Bea Beta", start=T0, tour="Brisbane", cat="ITF Women", **kw):
    return M.make_desc(source, sid, p1, p2, start, tournament=tour, category=cat, **kw)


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

    def test_levels_and_decision_grade(self):
        self.assertEqual(M.LEVELS, ("exact", "verified", "fuzzy", "none"))
        self.assertTrue(M.decision_grade("exact") and M.decision_grade("verified"))
        self.assertFalse(M.decision_grade("fuzzy") or M.decision_grade("none") or M.decision_grade(None))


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
        self.assertEqual(set(M.external_ids(r1["uid"], view=v)), {("oddspapi", "fx1"), ("apify_pinnacle", "999")})
        self.assertEqual(M.uid_for_decision("apify_pinnacle", "999", view=v), r1["uid"])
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
        self.assertEqual(M.uid_for_decision("oddspapi", "fxA", path=self.x), r["uid"])            # id лишається за першим матчем
        self.assertEqual(len(M.load(self.x)["uids"]), 1)
        self.assertEqual(M.link_external(r["uid"], "flashscore", "FS1", M.EXACT, [], path=self.x, now=T0), "linked")
        r3 = self.reg(D("other", "z", p1="Cat Gamma", p2="Dee Delta", tour="Chihuahua"))
        self.assertEqual(M.link_external(r3["uid"], "flashscore", "FS1", M.EXACT, [], path=self.x, now=T0), "conflict")
        self.assertEqual(M.lookup("flashscore", "FS1", path=self.x)[0], r["uid"])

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
        self.assertEqual(M.uid_for_decision("oddspapi", "fx1", view=M.load(self.x)), r["uid"])

    def test_moved_match_with_new_id_goes_to_review_not_duplicate(self):
        self.reg(D("oddspapi", "fx1"))
        r = self.reg(D("oddspapi", "fx1b", start=T0 + 5 * 3600))                                  # джерело видало інший id для перенесеного матчу
        self.assertEqual(r["action"], "review")
        v = M.load(self.x)
        self.assertEqual(len(v["uids"]), 1)                                                       # дубліката match_uid немає
        self.assertIsNone(M.uid_for_decision("oddspapi", "fx1b", view=v))                         # до рішення людини не допускається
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
        self.assertIsNone(M.uid_for_decision("apify_pinnacle", "77", view=v))
        rid = [k for k, x in v["reviews"].items() if x["status"] == "open"][0]
        self.assertEqual(M.resolve(rid, "confirm", uid=u1, path=self.x, now=T0 + 5), u1)
        v = M.load(self.x)
        self.assertEqual(M.lookup("apify_pinnacle", "77", view=v), (u1, "verified"))
        self.assertTrue(M.decision_grade(M.lookup("apify_pinnacle", "77", view=v)[1]))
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


class Gate(Base):
    """fuzzy і none не потрапляють у CLV, EV і рішення."""
    START = T0 + 7200

    def setUp(self):
        super().setUp()
        self.ob, self.cl = self.path("ob.jsonl"), self.path("cl.jsonl")
        C.append_record("start", dict(RULES), self.cl, now=T0 - 1000)
        C.record_prediction("m", "Ann Alpha", "Bea Beta", "2030-03-17", self.START, [dict(kind="U", key="16.5", odds=2.0, p_win=0.6, p_push=0.0, ev=0.1, ev_low=0.0, stake=20.0, reasons=[], fixture_id="fx1", odds_source="book")],
                            "Ann Alpha", 25, now=T0, path=self.cl, odds_age_s=60)
        self.preds = C.build_view(C.read_ledger(self.cl))[1]
        O.add_obs("Ann Alpha", "Bea Beta", "2030-03-17", "superbet.pl", "U", "16.5", "under", 1.8, self.START - 600, self.START, "oddspapi", self.ob, now=self.START - 590, fixture_id="fx1")

    def _link(self, level):
        uid = self.reg(D("oddspapi", "fx1", start=self.START))["uid"]                              # походження: exact
        if level == "exact":
            return uid
        # уражений рівень: інше джерело з підвищеним ризиком, лінк із заданим рівнем
        self.assertEqual(M.link_external(uid, "oddspapi", "fx1", level, [], path=self.x, now=T0), "known")
        return uid

    def test_fuzzy_link_never_reaches_clv(self):
        obs = O.read_obs(self.ob)
        recs = L.read_ledger(self.x)
        for lvl in ("fuzzy", "none"):
            path = self.path(f"x_{lvl}.jsonl")
            L.append_record(path, "uid", {"uid": "m_t", "desc": D("oddspapi", "fx1", start=self.START)}, now=T0)
            L.append_record(path, "link", {"uid": "m_t", "source": "oddspapi", "source_id": "fx1", "level": lvl, "evidence": []}, now=T0)
            keep, rej = M.decision_obs(obs, path=path)
            self.assertEqual((keep, rej["not_decision_grade"]), ([], 1))
            self.assertEqual(O.clv_pairs(self.preds, keep), [])                                    # у CLV нічого не потрапляє
            self.assertIsNone(M.uid_for_decision("oddspapi", "fx1", path=path))
        self.assertEqual(recs, [])

    def test_fuzzy_link_never_reaches_ev_decision_odds(self):
        path = self.path("x_f.jsonl")
        L.append_record(path, "uid", {"uid": "m_t", "desc": D("oddspapi", "fx1", start=self.START)}, now=T0)
        L.append_record(path, "link", {"uid": "m_t", "source": "oddspapi", "source_id": "fx1", "level": "fuzzy", "evidence": []}, now=T0)
        keep, _ = M.decision_obs(O.read_obs(self.ob), path=path)
        mk = O.make_match_key("Ann Alpha", "Bea Beta", "2030-03-17")
        self.assertEqual(O.decision_odds(keep, mk, "superbet.pl", "16.5", self.START - 300)[1], "NO_OBS")   # кефа для EV немає

    def test_exact_and_verified_pass_and_unlinked_do_not(self):
        self.reg(D("oddspapi", "fx1", start=self.START))
        keep, rej = M.decision_obs(O.read_obs(self.ob), path=self.x)
        self.assertEqual(len(keep), 1)
        self.assertEqual(len(O.clv_pairs(self.preds, keep)), 1)
        keep, rej = M.decision_obs(O.read_obs(self.ob), path=self.path("none.jsonl"))
        self.assertEqual((keep, rej["not_linked"]), ([], 1))
        old = [dict(o, fixture_id=None) for o in O.read_obs(self.ob)]                              # старі записи без fixture_id не допускаються
        self.assertEqual(M.decision_obs(old, path=self.x)[1]["no_fixture_id"], 1)


class AsOf(unittest.TestCase):
    def test_post_hoc_and_future_data_not_used(self):
        self.assertEqual(asof.usable_for_decision(100, 200), (True, "OK"))
        self.assertEqual(asof.usable_for_decision(100, 200, post_hoc=True), (False, "POST_HOC"))
        self.assertEqual(asof.usable_for_decision(100, 200, source="oddspapi_hist"), (False, "POST_HOC"))
        self.assertEqual(asof.usable_for_decision(300, 200), (False, "RECEIVED_AFTER_DECISION"))
        self.assertEqual(asof.usable_for_decision(None, 200), (False, "NO_REC_TS"))
        keep, rej = asof.filter_asof([{"rec_ts": 1}, {"rec_ts": 1, "post_hoc": True}, {"rec_ts": 5}, {"rec_ts": 1, "source": "oddspapi_hist"}], 2)
        self.assertEqual((len(keep), rej), (1, {"POST_HOC": 2, "RECEIVED_AFTER_DECISION": 1}))

    def test_event_time_does_not_prove_knowledge(self):
        self.assertFalse(asof.usable_for_decision(None, 200)[0])                                  # старт матчу в минулому не означає, що ми знали кеф


# ---------- метадані Apify ----------
def sample_run(dirpath, run_id="run1", observed="2026-11-14T20:39:19.659605+00:00", start="2026-11-15T01:00:00Z"):
    items = []
    for i, (market, line, outc, price) in enumerate([("games-total", 21, "over", 1.83), ("games-total", 21, "under", 1.95), ("games-handicap", -3, "away", 1.90), ("games-handicap", 3, "home", 1.88)]):
        items.append({"recordType": "odds", "book": "pinnacle", "bookEventId": "E1", "bookMarketId": "E1:" + market, "matchId": "FS777", "joinConfidence": "exact",
                      "tour": "ITF", "tournament": "ITF Women Brisbane - Final", "isDoubles": False, "homePlayer": "Ann Alpha", "awayPlayer": "Bea Beta", "startTime": start,
                      "isLive": False, "market": market, "line": line, "outcome": outc, "priceDecimal": price, "limitUsd": 550 if market == "games-handicap" else 375,
                      "observedAt": observed, "deliveryId": f"d{i}"})
    items.append({"recordType": "status", "inputRef": "kambi", "status": "NO_ODDS", "message": "none"})
    os.makedirs(dirpath, exist_ok=True)
    for name, obj in (("items_raw.json", items),
                      ("run.json", {"id": run_id, "status": "SUCCEEDED", "buildNumber": "0.1.5", "usageTotalUsd": 0.006, "chargedEventCounts": {"odds": 4}}),
                      ("meta.json", {"actor": "architekture~tennis-odds-scraper", "run_id": run_id, "input": {"tours": ["ITF"]}, "started_utc": "2026-11-14T20:39:00+00:00",
                                     "finished_utc": "2026-11-14T20:40:00+00:00", "fetch_ts_utc": "2026-11-14T20:40:05+00:00"})):
        with open(os.path.join(dirpath, name), "w", encoding="utf-8") as f:
            json.dump(obj, f)


class ApifyMeta(Base):
    def setUp(self):
        super().setUp()
        self.meta = self.path("meta.jsonl")
        self.d = self.path("run")
        sample_run(self.d)

    def test_metadata_extracted_without_prices(self):
        st = AM.import_saved(self.d, meta_path=self.meta, xref_path=self.x, now=T0)
        self.assertEqual((st["run_added"], st["events_added"]), (1, 2))
        recs = L.read_ledger(self.meta)
        run = [r for r in recs if r["type"] == "apify_run"][0]["data"]
        self.assertEqual((run["run_id"], run["actor"], run["actor_build"], run["usage_usd"]), ("run1", "architekture~tennis-odds-scraper", "0.1.5", 0.006))
        ev = [r["data"] for r in recs if r["type"] == "apify_event"]
        self.assertEqual({e["flashscore_match_id"] for e in ev}, {"FS777"})
        self.assertEqual({e["limit_usd"] for e in ev}, {375, 550})
        self.assertTrue(all(e["stage"] == scope.UNKNOWN for e in ev))                              # «Final» без позитивної ознаки основної сітки не робить матч MAIN
        self.assertTrue(all(e["observed_at"] and e["observed_ts"] for e in ev))
        blob = json.dumps(recs)
        for forbidden in ("priceDecimal", "price", "odds_decimal", "1.83", "1.95"):
            self.assertNotIn(forbidden, blob.replace("price_per_row", ""))                         # ціни в метаданих відсутні

    def test_repeated_import_does_not_duplicate(self):
        AM.import_saved(self.d, meta_path=self.meta, xref_path=self.x, now=T0)
        n_meta, n_x = len(L.read_ledger(self.meta)), self.n()
        st = AM.import_saved(self.d, meta_path=self.meta, xref_path=self.x, now=T0 + 99)
        self.assertEqual((st["run_added"], st["events_added"], st["events_dup"]), (0, 0, 2))
        self.assertEqual((len(L.read_ledger(self.meta)), self.n()), (n_meta, n_x))

    def test_flashscore_linked_only_when_apify_join_exact_and_own_match_exact(self):
        AM.import_saved(self.d, meta_path=self.meta, xref_path=self.x, now=T0)
        self.assertIsNotNone(M.uid_for_decision("flashscore", "FS777", path=self.x))
        d2 = self.path("run2")
        sample_run(d2, run_id="run2")
        items = json.load(open(os.path.join(d2, "items_raw.json"), encoding="utf-8"))
        for it in items:
            if it.get("recordType") == "odds":
                it.update(bookEventId="E2", bookMarketId="E2:" + it["market"], matchId="FS888", joinConfidence="fuzzy", homePlayer="Cat Gamma", awayPlayer="Dee Delta", tournament="ITF Women Chihuahua - Final")
        json.dump(items, open(os.path.join(d2, "items_raw.json"), "w", encoding="utf-8"))
        st = AM.import_saved(d2, meta_path=self.meta, xref_path=self.x, now=T0 + 5)
        self.assertEqual(st["flashscore_not_linked"], 1)
        self.assertIsNone(M.lookup("flashscore", "FS888", path=self.x)[0])                         # fuzzy-приєднання Flashscore не робиться

    def test_post_hoc_flag_when_observed_after_start_or_live(self):
        d3 = self.path("run3")
        sample_run(d3, run_id="run3", observed="2026-11-15T02:00:00+00:00")
        AM.import_saved(d3, meta_path=self.meta, xref_path=self.x, now=T0, register=False)
        ev = [r["data"] for r in L.read_ledger(self.meta) if r["type"] == "apify_event"]
        self.assertTrue(all(e["post_hoc"] for e in ev))
        self.assertEqual(asof.usable_for_decision(ev[0]["observed_ts"], ev[0]["observed_ts"] + 10, ev[0]["post_hoc"]), (False, "POST_HOC"))

    def test_apify_is_not_a_closing_source_and_does_not_touch_odds_book(self):
        ob = self.path("ob.jsonl")
        AM.import_saved(self.d, meta_path=self.meta, xref_path=self.x, now=T0)
        self.assertFalse(os.path.exists(ob))
        self.assertEqual(O.read_obs(ob), [])


# ---------- сумісність зі старими журналами ----------
class BackCompat(Base):
    def test_other_ledgers_untouched_and_readable(self):
        ob, cl = self.path("ob.jsonl"), self.path("cl.jsonl")
        C.append_record("start", dict(RULES), cl, now=T0 - 10)
        O.add_obs("Ann Alpha", "Bea Beta", "2030-03-17", "superbet.pl", "U", "16.5", "under", 1.8, T0, T0 + 7200, "oddspapi", ob, now=T0 + 1)
        before = (open(ob, "rb").read(), open(cl, "rb").read())
        self.reg(D("oddspapi", "1"))
        AM.import_saved(self.path("nope"), meta_path=self.path("m.jsonl"), xref_path=self.x) if False else None
        self.assertEqual((open(ob, "rb").read(), open(cl, "rb").read()), before)
        self.assertEqual(len(O.read_obs(ob)), 1)                                                   # старі записи без fixture_id читаються
        self.assertIsNone(O.read_obs(ob)[0].get("fixture_id"))

    def test_xref_not_part_of_identity_registry(self):
        import itfbot.matchid as m
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        src = open(os.path.join(root, "itfbot", "matchid.py"), encoding="utf-8").read()
        self.assertNotIn("import identity", src)
        self.assertNotIn("from . import identity", src)
        self.assertNotEqual(os.path.basename(m.XREF_FILE), "identity_log.jsonl")

    def test_missing_ledger_is_empty_view(self):
        v = M.load(self.path("none.jsonl"))
        self.assertEqual((v["uids"], v["links"]), ({}, {}))
        self.assertEqual(M.summary(view=v)["matches"], 0)


if __name__ == "__main__":
    unittest.main()

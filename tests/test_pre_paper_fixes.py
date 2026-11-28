"""Исправления перед Paper Trading (docs/PRE_PAPER_TRADING_FIXES_REPORT.md): B1 роли контор, B2 строгая идентичность матча, EV-узгодженість журналу.

Усі дані ШТУЧНІ (тестові): вигадані гравчині, fixtureId, кефи, відповіді API. Мережа не використовується (netfake).
"""
import calendar, datetime, os, time, unittest

from helpers import FAV_A, FAV_B, ModelCase, TmpCase, future_iso, run_cli
from netfake import FakeNet
import test_core_cmds as TC
import test_integrations as TI
import test_odds_stage3 as S3
from test_integrations import Args, F1_TS
from test_odds_stage3 import START
from itfbot import analysis as A, clv as V, competition as C, config, fairprice as F, matchgate as G, matchid as M, oddsbook as O, paper
from itfbot.integrations import oddspapi
from itfbot.integrations.oddspapi import _op_fair, decision_books, oddspapi_prepare, oddspapi_quotes

T0 = 1_900_000_000.0


def fx(fid, p1, p2, ts=T0, tname="Brisbane", day=None, draw="UNKNOWN"):
    return {"id": fid, "p1": p1, "p2": p2, "ts": ts, "tname": tname, "day": day, "draw": draw}


def gate(fixtures, names, ts=T0, tournament="ITF Women Brisbane", **kw):
    return G.match_fixture(fixtures, names, ts, tournament, record=False, **kw)


# ======================= B1: ролі контор =======================
class BookRoles(unittest.TestCase):
    def test_roles_are_defined_once_in_config_and_used_by_clv(self):
        self.assertEqual((config.DECISION_BOOK, config.FAIR_PRICE_BOOK), ("superbet.pl", "pinnacle"))
        self.assertIn("efortuna.pl", config.DECISION_EXCLUDED_BOOKS)
        self.assertEqual(V.MAIN_BOOK, config.DECISION_BOOK)
        self.assertEqual(V.REFERENCE_BOOKS, frozenset({config.FAIR_PRICE_BOOK}))
        self.assertEqual(V.EXCLUDED_BOOKS, frozenset(config.DECISION_EXCLUDED_BOOKS))
        self.assertEqual((V.book_role("superbet.pl"), V.book_role("pinnacle"), V.book_role("efortuna.pl")), ("main", "reference", "excluded"))
        self.assertEqual(oddspapi.OP_BOOKS, config.DECISION_BOOK)                     # типове значення --oddspapi-books: одна книга, без запасних

    def test_decision_books_only_superbet_efortuna_and_others_dropped_with_notice(self):
        self.assertEqual(decision_books("superbet.pl,efortuna.pl"), (["superbet.pl"], ["efortuna.pl: виключена з рішень"]))
        self.assertEqual(decision_books("efortuna.pl")[0], [])                      # без Superbet рішення немає, а не підміна
        books, notes = decision_books("unibet.se,superbet.pl")
        self.assertEqual(books, ["superbet.pl"])
        self.assertTrue(any("unibet.se" in n and "запасних контор немає" in n for n in notes))
        self.assertEqual(decision_books(None)[0], ["superbet.pl"])
        self.assertEqual(decision_books("PINNACLE")[0], [])                         # Pinnacle не може стати книгою ставки


class CompStartGuard(TmpCase):
    def test_comp_start_refuses_efortuna_as_competition_book(self):
        code, out, err = run_cli("comp-start", "--bankroll", "1000", "--book", "efortuna.pl")
        self.assertNotEqual(code, 0)
        self.assertFalse(os.path.exists(C.COMP_LOG))
        self.assertEqual(run_cli("comp-start", "--bankroll", "1000", "--book", "superbet.pl")[0], 0)


def odds_payload(superbet=None, pinnacle=None, efortuna=None, sb_extra=None):
    price = TI.OddsPapiParsing.price
    books = {}
    if superbet is not None:
        books["superbet.pl"] = {"markets": {"500": {"outcomes": {"10": price(superbet[1]), "11": price(superbet[0])}}}} if superbet else {"markets": {}}
        books["superbet.pl"].update(sb_extra or {})
    if pinnacle:
        books["pinnacle"] = {"markets": {"500": {"outcomes": {"10": price(pinnacle[1]), "11": price(pinnacle[0])}}}}
    if efortuna:
        books["efortuna.pl"] = {"markets": {"500": {"outcomes": {"10": price(efortuna[1]), "11": price(efortuna[0])}}}}
    return {"bookmakerOdds": books}


class OddsRouting(TI.OddsPapiBase):
    """Суперечностей між конфігурацією й поведінкою немає: кеф ставки лише Superbet, Pinnacle лише справедлива ціна, eFortuna не бере участі."""
    odds = {}

    def handler(self, url, *a):
        if "/markets" in url:
            return TI.OddsPapiParsing.CAT
        if "/fixtures" in url:
            return [{"fixtureId": "F1", "participant1Name": "Hind Heddar", "participant2Name": "Anna Blinkova", "categoryName": "ITF Women",
                     "tournamentName": "Brisbane", "startTime": "2026-11-14T09:00:00Z"}]
        if "/odds" in url:
            return self.odds
        raise AssertionError(url)

    def quotes(self, books="superbet.pl,efortuna.pl"):
        day = datetime.date(2026, 11, 14).toordinal()
        with FakeNet(self.handler) as net:
            op = oddspapi_prepare(day, day, Args(oddspapi_books=books, oddspapi_max=3, oddspapi_month_cap=None))
            g = oddspapi_quotes(op, set(), set(), day, F1_TS, match={"names": [("Anna Blinkova", "Hind Heddar")], "tournament": "ITF Women Brisbane"})
        return op, g, net

    def test_pinnacle_is_fair_price_superbet_is_bet_price(self):
        self.odds = odds_payload(superbet=(2.10, 1.70), pinnacle=(2.05, 1.80), efortuna=(2.40, 1.55))
        op, g, _ = self.quotes()
        self.assertEqual(op["books"], ["superbet.pl"])
        self.assertEqual((g["book"], g["quoted"]), ("superbet.pl", [("U", 16.5, 2.1)]))          # кеф ставки: лише Superbet (eFortuna 2.40 не взято)
        f = g["fair"][16.5]
        self.assertEqual((f["pin_under"], f["pin_over"]), (2.05, 1.80))                          # справедлива ціна: лише Pinnacle
        self.assertAlmostEqual(f["p_under_prop"], (1 / 2.05) / (1 / 2.05 + 1 / 1.80), places=12)
        self.assertEqual(sorted(g["refs"]), ["pinnacle"])
        self.assertNotIn("efortuna.pl", g["rows"])

    def test_superbet_without_markets_means_no_odds_and_no_fallback_to_efortuna_or_pinnacle(self):
        self.odds = odds_payload(superbet={}, pinnacle=(2.05, 1.80), efortuna=(2.40, 1.55))
        op, g, _ = self.quotes()
        self.assertEqual(g["quoted"], [])
        self.assertEqual(g["book"], "")                                                           # ні eFortuna, ні Pinnacle не підставлено
        self.assertEqual(g["all"], {})
        self.assertFalse(os.path.exists(oddspapi.OP_LOG))                                         # нічого не записано як кефи ставки

    def test_superbet_absent_in_response_is_not_replaced(self):
        self.odds = odds_payload(pinnacle=(2.05, 1.80), efortuna=(2.40, 1.55))
        op, g, _ = self.quotes()
        self.assertEqual((g["quoted"], g["book"]), ([], ""))

    def test_suspended_bookmaker_gives_no_odds(self):
        self.odds = odds_payload(superbet=(2.10, 1.70), pinnacle=(2.05, 1.80), sb_extra={"suspended": True})
        _, g, _ = self.quotes()
        self.assertEqual((g["quoted"], g["book"]), ([], ""))
        self.odds = odds_payload(superbet=(2.10, 1.70), sb_extra={"bookmakerIsActive": False})
        _, g, _ = self.quotes()
        self.assertEqual(g["quoted"], [])

    def test_inactive_market_is_skipped(self):
        self.odds = odds_payload(superbet=(2.10, 1.70))
        self.odds["bookmakerOdds"]["superbet.pl"]["markets"]["500"]["marketActive"] = False
        _, g, _ = self.quotes()
        self.assertEqual(g["quoted"], [])

    def test_fair_price_rejects_invalid_odds_and_whole_lines_flagged(self):
        self.assertEqual(_op_fair({16.5: 1.0}, {16.5: 1.9}), {})                                  # кеф ≤ 1: пропуск, не помилка
        self.assertEqual(_op_fair({16.5: 2.0}, {17.5: 1.9}), {})                                  # різні лінії не склеюються
        self.assertEqual(_op_fair({16.5: 2.0}, {}), {})
        f = _op_fair({17.0: 2.0}, {17.0: 1.9})
        self.assertTrue(f[17.0]["push_possible"])


# ======================= B2: шлюз ідентичності =======================
class MatchGateStates(unittest.TestCase):
    def test_exact(self):
        r = gate([fx("A", "Hind Heddar", "Anna Blinkova")], [("Anna Blinkova", "Hind Heddar")])
        self.assertEqual((r["state"], r["fixture"]["id"], r["swap"]), (G.EXACT, "A", True))
        r = gate([fx("A", "Anna Blinkova", "Hind Heddar")], [("Anna Blinkova", "Hind Heddar")])
        self.assertEqual((r["state"], r["swap"]), (G.EXACT, False))
        self.assertTrue(G.passes(r["state"]))

    def test_exact_with_diacritics_and_name_order(self):
        r = gate([fx("A", "Šárka Nováková", "Zoë Żak")], [("Zoe Zak", "Sarka Novakova")])
        self.assertEqual(r["state"], G.EXACT)

    def test_audit_false_match_is_rejected(self):
        """Приклад аудиту: «Maria Lopez — Ana Park» НЕ є «Maria Garcia — Ana Kim» (спільні лише імена)."""
        r = gate([fx("A", "Maria Garcia", "Ana Kim")], [("Maria Lopez", "Ana Park")])
        self.assertEqual((r["state"], r["fixture"]), (G.REJECTED, None))
        self.assertFalse(G.passes(r["state"]))

    def test_same_surname_different_players_rejected(self):
        r = gate([fx("A", "Lucia Garcia", "Eva Kim")], [("Maria Garcia", "Ana Kim")])
        self.assertEqual(r["state"], G.REJECTED)

    def test_same_surname_compatible_initial_is_ambiguous_not_exact(self):
        r = gate([fx("A", "Marta Garcia", "Ana Kim")], [("Maria Garcia", "Ana Kim")])
        self.assertEqual(r["state"], G.AMBIGUOUS)                                                  # можливо та сама, можливо тезка: вирішує людина
        self.assertFalse(G.passes(r["state"]))

    def test_transliteration_difference_is_ambiguous_not_guessed(self):
        r = gate([fx("A", "Anastasiia Poplavska", "Eva Kim")], [("Anastasiya Poplavska", "Eva Kim")])
        self.assertEqual(r["state"], G.AMBIGUOUS)

    def test_abbreviated_schedule_name_is_ambiguous(self):
        r = gate([fx("A", "Hind Heddar", "Anna Blinkova")], [("Heddar H.", "Blinkova A.")])
        self.assertEqual(r["state"], G.AMBIGUOUS)

    def test_resolved_full_name_alternative_makes_it_exact(self):
        r = gate([fx("A", "Hind Heddar", "Anna Blinkova")], [("Hind Heddar", "Anna Blinkova"), ("Heddar H.", "Blinkova A.")])
        self.assertEqual(r["state"], G.EXACT)

    def test_different_tournament_place_rejected(self):
        r = gate([fx("A", "Anna Blinkova", "Hind Heddar", tname="Monastir")], [("Anna Blinkova", "Hind Heddar")])
        self.assertEqual(r["state"], G.REJECTED)

    def test_missing_tournament_or_time_never_exact(self):
        self.assertEqual(gate([fx("A", "Anna Blinkova", "Hind Heddar", tname="")], [("Anna Blinkova", "Hind Heddar")])["state"], G.AMBIGUOUS)
        self.assertEqual(gate([fx("A", "Anna Blinkova", "Hind Heddar")], [("Anna Blinkova", "Hind Heddar")], ts=None)["state"], G.AMBIGUOUS)
        self.assertEqual(gate([fx("A", "Anna Blinkova", "Hind Heddar")], [("Anna Blinkova", "Hind Heddar")], tournament="")["state"], G.AMBIGUOUS)

    def test_wrong_date_and_timezone_tolerance(self):
        f = [fx("A", "Anna Blinkova", "Hind Heddar")]
        n = [("Anna Blinkova", "Hind Heddar")]
        self.assertEqual(gate(f, n, ts=T0 + 3600)["state"], G.EXACT)                                # рівно 1 год: допуск
        self.assertEqual(gate(f, n, ts=T0 + 3601)["state"], G.AMBIGUOUS)                            # годину і секунда: можливий перенос, не гадаємо
        self.assertEqual(gate(f, n, ts=T0 + 2 * 3600)["state"], G.AMBIGUOUS)                        # зсув часової зони на 2 год: не ТОЙ САМИЙ час
        self.assertEqual(gate(f, n, ts=T0 + 5 * 86400)["state"], G.REJECTED)                        # хибна дата: інший матч

    def test_rescheduled_match_is_ambiguous_until_confirmed(self):
        r = gate([fx("A", "Anna Blinkova", "Hind Heddar", ts=T0 + 86400)], [("Anna Blinkova", "Hind Heddar")])
        self.assertEqual(r["state"], G.AMBIGUOUS)
        self.assertTrue(any("перенесення" in x for x in r["reasons"]))

    def test_duplicate_ids_of_same_match_are_ambiguous(self):
        r = gate([fx("A", "Anna Blinkova", "Hind Heddar"), fx("B", "Anna Blinkova", "Hind Heddar")], [("Anna Blinkova", "Hind Heddar")])
        self.assertEqual(r["state"], G.AMBIGUOUS)
        self.assertEqual(sorted(r["candidates"]), ["A", "B"])

    def test_repeat_meeting_picks_the_one_at_the_right_time(self):
        f = [fx("A", "Anna Blinkova", "Hind Heddar"), fx("B", "Hind Heddar", "Anna Blinkova", ts=T0 + 5 * 86400)]
        n = [("Anna Blinkova", "Hind Heddar")]
        self.assertEqual((gate(f, n)["state"], gate(f, n)["fixture"]["id"]), (G.EXACT, "A"))
        self.assertEqual(gate(f, n, ts=T0 + 5 * 86400)["fixture"]["id"], "B")
        self.assertEqual(gate(f, n, ts=None)["state"], G.AMBIGUOUS)                                  # без часу повторну зустріч не відрізнити

    def test_doubles_and_cancelled_listing_rejected(self):
        self.assertEqual(gate([fx("A", "A One/B Two", "C Three/D Four")], [("A One", "C Three")])["state"], G.REJECTED)
        self.assertEqual(gate([], [("Anna Blinkova", "Hind Heddar")])["state"], G.REJECTED)         # матч зник зі списку (скасовано): кефів немає

    def test_qualifying_vs_main_conflict_not_exact(self):
        f = [fx("A", "Anna Blinkova", "Hind Heddar", tname="Brisbane Qualification", draw="QUALIFYING")]
        r = gate(f, [("Anna Blinkova", "Hind Heddar")], tournament="ITF Women Brisbane", stage_flag=False, stage_texts=("Main Draw",))
        self.assertEqual(r["state"], G.EXACT)                                                         # розклад не стверджує MAIN: суперечності немає
        r = gate(f, [("Anna Blinkova", "Hind Heddar")], stage_flag=True)
        self.assertEqual(r["state"], G.EXACT)                                                         # обидва кваліфікація
        f2 = [fx("A", "Anna Blinkova", "Hind Heddar", draw="MAIN")]
        self.assertEqual(gate(f2, [("Anna Blinkova", "Hind Heddar")], stage_flag=True)["state"], G.AMBIGUOUS)


class MatchGateVerified(TmpCase):
    def test_ambiguous_goes_to_review_then_human_confirm_gives_verified(self):
        xref = self.path("xref.jsonl")
        fixtures = [fx("FX1", "Hind Heddar", "Anna Blinkova")]
        names = [("Heddar H.", "Blinkova A.")]
        key = ("flashscore", "777")
        r = G.match_fixture(fixtures, names, T0, "ITF Women Brisbane", key=key, xref_path=xref, now=T0)
        self.assertEqual(r["state"], G.AMBIGUOUS)
        self.assertEqual(r["review"], "review")
        view = M.load(xref)
        open_ = [rv for rv in view["reviews"].values() if rv["status"] == "open"]
        self.assertEqual(len(open_), 1)
        uid = M.lookup("oddspapi", "FX1", view=view)[0]
        # повторний прогін нічого не дублює
        G.match_fixture(fixtures, names, T0, "ITF Women Brisbane", key=key, xref_path=xref, now=T0 + 1)
        self.assertEqual(len([rv for rv in M.load(xref)["reviews"].values()]), 1)
        # до підтвердження: не допущено
        self.assertFalse(G.passes(G.match_fixture(fixtures, names, T0, "ITF Women Brisbane", key=key, view=M.load(xref), record=False)["state"]))
        M.resolve(open_[0]["rid"], "confirm", uid=uid, path=xref, note="перевірено на сайті", now=T0 + 2)
        r = G.match_fixture(fixtures, names, T0, "ITF Women Brisbane", key=key, view=M.load(xref), record=False)
        self.assertEqual((r["state"], r["fixture"]["id"], r["swap"]), (G.VERIFIED, "FX1", False))
        self.assertTrue(G.passes(r["state"]))

    def test_rejected_writes_nothing(self):
        xref = self.path("xref.jsonl")
        r = G.match_fixture([fx("A", "Maria Garcia", "Ana Kim")], [("Maria Lopez", "Ana Park")], T0, "ITF Women Brisbane", key=("flashscore", "1"), xref_path=xref)
        self.assertEqual(r["state"], G.REJECTED)
        self.assertFalse(os.path.exists(xref))

    def test_unwritable_review_log_does_not_break_screening(self):
        r = G.match_fixture([fx("A", "Marta Garcia", "Ana Kim")], [("Maria Garcia", "Ana Kim")], T0, "ITF Women Brisbane", key=("flashscore", "1"),
                            xref_path=os.path.join(self.tmp, "no_such_dir", "x.jsonl"))
        self.assertEqual(r["state"], G.AMBIGUOUS)
        self.assertTrue(any("match_xref" in x for x in r["reasons"]))


class PipelineBlocksFalseMatches(TI.OddsPapiBase):
    """Ложное совпадение блокируется ДО запроса кефов: сигнал в скрининге/Telegram невозможен."""
    handler = OddsRouting.handler
    odds = odds_payload(superbet=(2.10, 1.70))

    def run_quotes(self, p1, p2, ts=F1_TS, match="auto"):
        day = datetime.date(2026, 11, 14).toordinal()
        with FakeNet(self.handler) as net:
            op = oddspapi_prepare(day, day, Args(oddspapi_books="superbet.pl", oddspapi_max=3, oddspapi_month_cap=None))
            m = {"names": [(p1, p2)], "tournament": "ITF Women Brisbane"} if match == "auto" else match
            g = oddspapi_quotes(op, set(), set(), day, ts, match=m)
        return op, g, net

    def odds_requests(self, net):
        return [c for c in net.calls if "/odds" in str(c)]

    def test_false_pair_sharing_first_names_gets_no_odds_and_no_request(self):
        # у списку є «Hind Heddar — Anna Blinkova»; запит про «Hind Lopez — Anna Park» (спільні лише імена) не має отримати їхні кефи
        op, g, net = self.run_quotes("Hind Lopez", "Anna Park")
        self.assertIsNone(g)
        self.assertEqual((op["rej"], op["amb"], op["asked"]), (1, 0, 0))
        self.assertEqual(self.odds_requests(net), [])

    def test_ambiguous_pair_gets_no_odds_and_is_listed_for_review(self):
        op, g, net = self.run_quotes("Heddar H.", "Blinkova A.")
        self.assertIsNone(g)
        self.assertEqual((op["amb"], op["asked"]), (1, 0))
        self.assertEqual(self.odds_requests(net), [])
        self.assertIn("Heddar H.", op["review"][0])

    def test_no_match_info_fails_closed(self):
        op, g, net = self.run_quotes("Anna Blinkova", "Hind Heddar", match=None)
        self.assertIsNone(g)
        self.assertEqual((op["amb"], op["asked"]), (1, 0))
        self.assertEqual(self.odds_requests(net), [])

    def test_missing_start_time_blocks(self):
        op, g, net = self.run_quotes("Anna Blinkova", "Hind Heddar", ts=None)
        self.assertIsNone(g)
        self.assertEqual(op["amb"], 1)

    def test_exact_pair_passes_and_reports_gate(self):
        op, g, net = self.run_quotes("Anna Blinkova", "Hind Heddar")
        self.assertEqual((g["gate"], op["asked"]), ("EXACT", 1))


# ======================= EV: узгодженість розрахунку й журналу =======================
def synth_ev(p_raw, odds, d_n=2, f_n=80, tax=0.12, n_eff=400.0):
    eff = odds * (1 - tax)
    b = {"kind": "U", "key": 16.5, "odds": odds, "p": p_raw, "pl": p_raw - 0.04, "pp": 0.0, "ppl": 0.0, "be": 1 / eff, "e": p_raw * eff - 1,
         "el": (p_raw - 0.04) * eff - 1, "need": 1 / ((p_raw - 0.04) * (1 - tax)), "ok": True, "q": 0.1}
    return {"mk": {"n": n_eff, "pooled": False, "pw": 0.8}, "excl": [], "D": {"n": d_n}, "F": {"n": f_n}, "data": [], "neg": [], "conf": "висока", "verdict": "СТАВКА",
            "tax": tax, "bets": [b], "lines": [], "bankroll": 1000, "n1": "A", "n2": "B", "fav": "A", "dog": "B", "surf": "Hard",
            "day": datetime.date(2026, 11, 20).toordinal(), "share": 0.7, "share_lo": 0.68, "score": 70.0, "pb": 0.8, "of": None, "od": None}


def analyze(ev, **kw):
    return A.analyze_match(ev, odds_age_s=120, start_ts=T0 + 3 * 3600, now=T0, level=25, **kw)


class EvConsistency(unittest.TestCase):
    def test_every_ev_is_tied_to_its_own_probability(self):
        """Відтворення з аудиту: p=0.78, кеф 1.95, слабка має 2 матчі (поправка 0.10)."""
        m = analyze(synth_ev(0.78, 1.95))["markets"][0]
        eff = 1.95 * (1 - 0.12)
        self.assertAlmostEqual(m["p_model"], 0.78, places=12)
        self.assertAlmostEqual(m["p_win_adjusted"], 0.68, places=12)
        self.assertAlmostEqual(m["ev"], 0.78 * eff - 1, places=12)                 # ev (як і раніше) = EV(p_model)
        self.assertEqual(m["ev"], m["ev_model"])
        self.assertAlmostEqual(m["ev_adjusted"], m["p_win_adjusted"] * eff - 1, places=12)
        self.assertAlmostEqual(m["ev_model"], 0.3385, places=4)
        self.assertAlmostEqual(m["ev_adjusted"], 0.1669, places=4)                 # саме те, що раніше «не сходилось» із записаним p_win
        self.assertEqual(m["decision"], "BET")                                     # рішення НЕ змінилось

    def test_decision_rule_unchanged_threshold_acts_on_ev_model(self):
        """Фіксує поточне правило (рішення власника потрібне для зміни): CORE_MIN_EDGE перевіряє ev_model, межа похибки складена з p_win."""
        m = analyze(synth_ev(0.73, 1.95))["markets"][0]
        self.assertGreaterEqual(m["ev_model"], config.CORE_MIN_EDGE)
        self.assertLess(m["ev_adjusted"], config.CORE_MIN_EDGE)
        self.assertGreater(m["ev_lower_bound"], 0)
        self.assertEqual(m["decision"], "BET")

    def test_no_haircut_gives_equal_evs(self):
        m = analyze(synth_ev(0.66, 1.95, d_n=40))["markets"][0]
        self.assertEqual(m["p_model"], m["p_win_adjusted"])
        self.assertAlmostEqual(m["ev_model"], m["ev_adjusted"], places=12)

    def test_push_line_included_in_both_evs(self):
        ev = synth_ev(0.5, 2.0)
        ev["bets"][0].update(pp=0.1, ppl=0.1, key=17.0)
        m = analyze(ev)["markets"][0]
        r_push = 1.0 if config.PUSH_REFUND_FULL else 1.0 - 0.12
        self.assertAlmostEqual(m["ev_adjusted"], m["p_win_adjusted"] * 2.0 * 0.88 + 0.1 * r_push - 1, places=12)


class EvJournal(TmpCase):
    RULES = {"name": "t", "initial_bankroll": 1000.0, "book": "superbet.pl", "tax": 0.12, "push_refund": "after_tax", "from": "", "to": ""}

    def test_journal_record_carries_consistent_fields(self):
        log = self.path("c.jsonl")
        C.append_record("start", dict(self.RULES), log, now=T0 - 1000)
        m = analyze(synth_ev(0.78, 1.95))["markets"][0]
        row = {"kind": "U", "key": "16.5", "odds": m["odds"], "p_win": m["p_win_adjusted"], "p_push": m["p_push"], "ev": m["ev"], "ev_low": m["ev_lower_bound"],
               "p_model": m["p_model"], "ev_model": m["ev_model"], "ev_adjusted": m["ev_adjusted"], "stake": 10.0, "reasons": [], "odds_source": "book",
               "p_fair_pinnacle": 0.55, "pinnacle_under": 2.05, "pinnacle_over": 1.8, "fair_note": None}
        C.record_prediction("m", "Ann A", "Bea B", "2030-03-17", T0 + 7200, [row], "Ann A", 25, now=T0, path=log, odds_age_s=60)
        p = [r["data"] for r in C.read_ledger(log) if r["type"] == "pred"][0]
        eff = p["odds"] * (1 - p["tax"])
        self.assertAlmostEqual(p["ev_model"], p["p_model"] * eff - 1, places=12)
        self.assertAlmostEqual(p["ev_adjusted"], p["p_win"] * eff - 1, places=12)
        self.assertEqual(p["ev"], p["ev_model"])
        self.assertEqual((p["fair_book"], p["book"], p["p_fair_pinnacle"]), ("pinnacle", "superbet.pl", 0.55))
        self.assertNotIn("fair_note", p)                                           # None не пишеться

    def test_old_records_without_new_fields_still_read(self):
        log = self.path("c.jsonl")
        C.append_record("start", dict(self.RULES), log, now=T0 - 1000)
        C.record_prediction("m", "Ann A", "Bea B", "2030-03-17", T0 + 7200, [{"kind": "U", "key": "16.5", "odds": 2.0, "p_win": 0.6, "p_push": 0.0, "ev": 0.1, "ev_low": 0.0, "stake": 0.0, "odds_source": "book"}],
                            "Ann A", 25, now=T0, path=log, odds_age_s=60)
        rules, preds = C.build_view(C.read_ledger(log))
        self.assertEqual(len(preds), 1)
        self.assertNotIn("p_model", preds[0])
        self.assertTrue(C.verify_ledger(C.read_ledger(log))[0])


class MarketViewSource(unittest.TestCase):
    """Справедлива ціна лише з Pinnacle; кеф ставки (Superbet) для неї не використовується."""
    B = {"kind": "U", "key": 16.5, "odds": 2.10}

    def test_pinnacle_fair_used_when_available_even_if_over_typed(self):
        fair = {16.5: {"p_under_power": 0.50, "pin_over": 1.80, "margin": 0.05, "push_possible": False}}
        mv = A._market_view(self.B, {16.5: 1.70}, 0.60, 0.0, fair)
        self.assertEqual((mv["source"], mv["market_p"], round(mv["gap_pp"], 12)), ("pinnacle", 0.50, 0.10))

    def test_manual_over_path_is_labelled_not_pinnacle(self):
        mv = A._market_view(self.B, {16.5: 1.70}, 0.60, 0.0, None)
        self.assertEqual(mv["source"], "quoted_book_manual")

    def test_whole_line_fair_ignored(self):
        fair = {16.5: {"p_under_power": 0.50, "push_possible": True}}
        self.assertIsNone(A._market_view(self.B, None, 0.6, 0.0, fair))

    def test_no_data_no_view(self):
        self.assertIsNone(A._market_view(self.B, None, 0.6, 0.0, None))
        self.assertIsNone(A._market_view({"kind": "H", "key": 8.5, "odds": 2.0}, {8.5: 1.8}, 0.6, 0.0, {8.5: {"p_under_power": .5}}))


# ======================= Резолвер Paper Trading: кеф Superbet + справедлива ціна Pinnacle =======================
class Resolver(TmpCase):
    BOOK = "superbet.pl"

    def setUp(self):
        super().setUp()
        self.now = T0
        self.rules = {"name": "t", "initial_bankroll": 1000.0, "book": "superbet.pl", "tax": 0.12, "push_refund": "after_tax", "from": "", "to": ""}
        self.a = Args(lines="17.5=2.0")
        self.ev = {"n1": "Ann A", "n2": "Bea B"}
        self.res = {"start_ts": T0 + 7200}

    def put(self, book, sel, odds, age=60, line="17.5", fid="fx1", source="oddspapi", rec_delay=1):
        return O.add_obs("Ann A", "Bea B", C._day_iso(T0 + 7200), book, "U", line, sel, odds, T0 - age, T0 + 7200, source, now=T0 - age + rec_delay, fixture_id=fid)

    def resolve(self, rules=None):
        return paper.book_resolver(self.a, self.ev, self.res, rules or self.rules, self.now)

    def test_bet_odds_from_superbet_fair_from_pinnacle(self):
        self.put("superbet.pl", "under", 2.2)
        self.put("pinnacle", "under", 2.05)
        self.put("pinnacle", "over", 1.80)
        r = self.resolve()
        self.assertEqual(r["lines"], "17.5=2.2")                                                    # кеф ставки: Superbet, не Pinnacle 2.05
        m = r["meta"]["17.5"]
        self.assertEqual(m["odds_source"], "book")
        p = (1 / 2.05) / (1 / 2.05 + 1 / 1.80)
        self.assertAlmostEqual(m["p_fair_pinnacle_prop"], p, places=12)
        self.assertEqual((m["pinnacle_under"], m["pinnacle_over"]), (2.05, 1.80))
        self.assertIn(17.5, r["fair"])
        self.assertAlmostEqual(r["fair"][17.5]["p_under_power"], V.devig([2.05, 1.80], "power")[0], places=12)

    def test_superbet_missing_pinnacle_present_decision_not_substituted(self):
        self.put("pinnacle", "under", 2.05)
        self.put("pinnacle", "over", 1.80)
        r = self.resolve()
        self.assertIsNone(r["lines"])                                                               # Pinnacle як кеф ставки не береться
        self.assertEqual((r["meta"]["17.5"]["odds_source"], r["meta"]["17.5"]["odds_book_note"]), ("manual", "NO_OBS"))
        self.assertIsNotNone(r["meta"]["17.5"]["p_fair_pinnacle"])                                  # справедлива ціна лишається окремо

    def test_efortuna_never_used_even_if_present(self):
        self.put("efortuna.pl", "under", 2.4)
        r = self.resolve()
        self.assertIsNone(r["lines"])
        self.assertEqual(r["meta"]["17.5"]["odds_book_note"], "NO_OBS")
        r = self.resolve(dict(self.rules, book="efortuna.pl"))                                      # навіть якщо змагання помилково вказало eFortuna
        self.assertIsNone(r["lines"])
        self.assertEqual(r["meta"]["17.5"]["odds_book_note"], "BOOK_NOT_DECISION")
        self.assertIn("виключена з рішень", r["info"])

    def test_non_decision_book_in_rules_gives_manual_only(self):
        self.put("pinnacle", "under", 2.05)
        r = self.resolve(dict(self.rules, book="pinnacle"))
        self.assertIsNone(r["lines"])
        self.assertEqual(r["meta"]["17.5"]["odds_book_note"], "BOOK_NOT_DECISION")

    def test_stale_or_half_pair_or_late_recorded_pinnacle_gives_no_fair_but_does_not_block(self):
        self.put("pinnacle", "under", 2.05, age=3600)                                               # старі записи йдуть першими: журнал хронологічний
        self.put("pinnacle", "over", 1.80, age=3600)
        self.put("superbet.pl", "under", 2.2)
        r = self.resolve()
        self.assertEqual(r["lines"], "17.5=2.2")
        self.assertEqual((r["meta"]["17.5"]["p_fair_pinnacle"], r["meta"]["17.5"]["fair_note"]), (None, "STALE"))
        self.assertEqual(r["fair"], {})

    def test_pinnacle_pair_from_different_polls_rejected(self):
        self.put("pinnacle", "under", 2.05, age=60)
        self.put("pinnacle", "over", 1.80, age=200)
        self.assertEqual(self.resolve()["meta"]["17.5"]["fair_note"], "PAIR_MISMATCH")

    def test_pinnacle_recorded_after_decision_ignored(self):
        self.put("pinnacle", "under", 2.05, age=60, rec_delay=500)                                  # записано в журнал після моменту рішення
        self.put("pinnacle", "over", 1.80, age=60, rec_delay=500)
        self.assertEqual(self.resolve()["meta"]["17.5"]["fair_note"], "NO_OBS")

    def test_history_after_the_fact_not_used_for_fair(self):
        self.put("pinnacle", "under", 2.05, source="oddspapi_hist")
        self.put("pinnacle", "over", 1.80, source="oddspapi_hist")
        self.assertEqual(self.resolve()["meta"]["17.5"]["fair_note"], "NOT_MACHINE_SOURCE")

    def test_partial_book_data_is_not_mixed_with_typed_odds(self):
        self.a = Args(lines="17.5=2.0 18.5=9.0")
        self.put("superbet.pl", "under", 2.2)                                                       # є лише одна з двох ліній
        r = self.resolve()
        self.assertIsNone(r["lines"])
        self.assertEqual({v["odds_source"] for v in r["meta"].values()}, {"manual"})                # жодна лінія не позначена як книга

    def test_whole_line_has_no_two_way_fair(self):
        f, code = F.pinnacle_fair([], "k", 17.0, T0)
        self.assertEqual((f, code), (None, "PUSH_LINE"))


# ======================= CLV за Pinnacle =======================
class ClvPinnacle(S3.Base):
    def setUp(self):
        super().setUp()
        self.pred()                                                                                 # кеф 2.0 на under 16.5 у книзі рішення

    def close(self, sb=1.8, pu=1.85, po=2.05, rec=None):
        self.obs(sb, START - 100)
        if pu:
            self.obs(pu, START - 100, book="pinnacle", sel="under", rec=rec)
        if po:
            self.obs(po, START - 100, book="pinnacle", sel="over", rec=rec)
        return O.clv_detail(C.build_view(C.read_ledger(self.cl))[1], O.read_obs(self.ob))[0]

    def test_clv_pin_uses_pinnacle_devigged_close_and_does_not_replace_raw_clv(self):
        d = self.close()
        self.assertEqual(d["status"], "CONFIRMED")
        self.assertAlmostEqual(d["clv"], 2.0 / 1.8 - 1, places=12)                                   # сирий CLV за книгою рішення: без змін
        p = V.devig([1.85, 2.05], "power")[0]
        self.assertEqual(d["pin_status"], "CONFIRMED")
        self.assertAlmostEqual(d["pin_p_close"], p, places=12)
        self.assertAlmostEqual(d["clv_pin"], 2.0 * p - 1, places=12)

    def test_missing_pinnacle_side_gives_no_pin_clv(self):
        d = self.close(po=None)
        self.assertEqual((d["pin_status"], d["clv_pin"]), ("NO_PIN", None))
        self.assertIsNotNone(d["clv"])

    def test_pinnacle_recorded_after_start_not_used(self):
        d = self.close(rec=START + 50)
        self.assertEqual(d["pin_status"], "LATE_RECORDED")
        self.assertIsNone(d["clv_pin"])

    def test_report_mentions_pinnacle_clv(self):
        self.close()
        rules, preds = C.build_view(C.read_ledger(self.cl))
        txt = O.render_odds_report(O.read_obs(self.ob), preds)
        self.assertIn("CLV за справедливою ціною pinnacle", txt)
        self.assertIn("n=1", txt)


# ======================= Скринінг (core --oddspapi): хибна пара не доходить до кефів, сигналів і спостереження =======================
class ScanBlocksFalseMatches(TC.CoreBase):
    """Розклад із гравчинями бази (скорочені імена, як в Apify); фікстури OddsPapi: або той самий матч, або пара зі спільними іменами."""
    fixtures = []

    def setUp(self):
        super().setUp()
        for f in ("oddspapi_fixtures.json", "oddspapi_markets.json", "oddspapi_usage.json", "match_xref.jsonl"):
            if os.path.exists(self.path(f)):
                os.remove(self.path(f))
        open(self.path(".oddspapi_key"), "w").write("KEY")
        self.start_iso = future_iso()

    def handler(self, url, *a):
        if "/markets" in url:
            return TI.OddsPapiParsing.CAT
        if "/fixtures" in url:
            return self.fixtures
        if "/odds" in url:
            price = TI.OddsPapiParsing.price
            return {"bookmakerOdds": {"superbet.pl": {"markets": {"500": {"outcomes": {"10": price(1.45), "11": price(2.10)}}, "121": {"outcomes": {"1": price(1.05), "2": price(8.0)}}}},
                                      "efortuna.pl": {"markets": {"500": {"outcomes": {"10": price(1.40), "11": price(2.50)}}}},
                                      "pinnacle": {"markets": {"500": {"outcomes": {"10": price(1.50), "11": price(2.05)}}}}}}
        raise AssertionError(url)

    def fx(self, fid, p1, p2, tournament="Town0"):
        return {"fixtureId": fid, "participant1Name": p1, "participant2Name": p2, "categoryName": "ITF Women", "tournamentName": tournament, "startTime": self.start_iso + "Z"}

    def scan(self):
        p = self.write_schedule([TC.sched_item("Blinkova A.", "Heddar H.", startTime=self.start_iso)])
        with FakeNet(self.handler) as net:
            code, out, err = run_cli("core", p, "--oddspapi", "--min-share", "0.5", "--min-score", "0", "--no-log")
        self.assertEqual(code, 0, err)
        return out, net

    def odds_calls(self, net):
        return [c for c in net.calls if "/odds" in str(c[0])]

    def card(self, date):
        with FakeNet(self.handler) as net:
            code, out, err = run_cli("card", FAV_A, FAV_B, "--surface", "Hard", "--date", date, "--tournament", "W15 Town0", "--oddspapi", "--no-log")
        self.assertEqual(code, 0, err)
        return out, net

    def test_card_without_start_time_gets_no_oddspapi_odds(self):
        self.fixtures = [self.fx("F1", "Hind Heddar", "Anna Blinkova")]
        out, net = self.card(self.start_iso[:10])                                                   # лише дата, без часу: матч не зіставити
        self.assertEqual(self.odds_calls(net), [])
        self.assertIn("без часу старту", out)

    def test_card_without_start_time_makes_no_paid_request(self):
        """T-013: без часу старту матч не зіставити — і список матчів (платний запит) не запитується зовсім."""
        self.fixtures = [self.fx("F1", "Hind Heddar", "Anna Blinkova")]
        out, net = self.card(self.start_iso[:10])
        self.assertEqual([c for c in net.calls if "/fixtures" in str(c[0])], [])

    def test_card_with_start_time_in_date_matches_exactly(self):
        self.fixtures = [self.fx("F1", "Hind Heddar", "Anna Blinkova")]
        out, net = self.card(self.start_iso)                                                        # `--date 2026-11-14T09:00:00`
        self.assertEqual(len(self.odds_calls(net)), 1)
        self.assertIn("Кефи superbet.pl (OddsPapi)", out)

    def test_true_match_gets_superbet_odds_only(self):
        self.fixtures = [self.fx("F1", "Hind Heddar", "Anna Blinkova")]
        out, net = self.scan()
        self.assertEqual(len(self.odds_calls(net)), 1)
        self.assertIn("OddsPapi (superbet.pl)", out)
        log = open(self.path("odds_oddspapi.csv"), encoding="utf-8").read()
        self.assertIn("superbet.pl", log)
        self.assertIn("pinnacle", log)                                                              # справедлива ціна пишеться окремим рядком
        self.assertNotIn("efortuna", log)                                                           # eFortuna не бере участі

    def test_false_pair_sharing_first_names_gets_nothing(self):
        self.fixtures = [self.fx("F9", "Hind Lopez", "Anna Park")]                                  # раніше `_op_find` зіставляв їх із розкладом
        out, net = self.scan()
        self.assertEqual(self.odds_calls(net), [])
        self.assertFalse(os.path.exists(self.path("odds_oddspapi.csv")))
        self.assertFalse(os.path.exists(self.path("oddspapi_watch.json")))                          # кандидата для recheck/Telegram-сигналу немає
        self.assertNotIn("✔ СТАВКА", out)

    def test_different_tournament_blocks_even_with_identical_names(self):
        self.fixtures = [self.fx("F2", "Hind Heddar", "Anna Blinkova", tournament="Elsewhere")]
        out, net = self.scan()
        self.assertEqual(self.odds_calls(net), [])
        self.assertFalse(os.path.exists(self.path("oddspapi_watch.json")))

    def test_two_identical_listings_go_to_manual_review(self):
        self.fixtures = [self.fx("F1", "Hind Heddar", "Anna Blinkova"), self.fx("F2", "Hind Heddar", "Anna Blinkova")]
        out, net = self.scan()
        self.assertEqual(self.odds_calls(net), [])
        self.assertIn("потребує ручної перевірки", out)
        self.assertTrue(os.path.exists(self.path("match_xref.jsonl")))                              # черга ручної перевірки


# ======================= Наскрізно: comp-decide пише узгоджені поля =======================
class DecideBase(ModelCase):
    def setUp(self):
        self.log = C.COMP_LOG
        for f in (self.log, O.ODDS_BOOK, os.path.join(os.path.dirname(O.ODDS_BOOK), "match_xref.jsonl")):
            if os.path.exists(f):
                os.remove(f)
        self.assertEqual(run_cli("comp-start", "--bankroll", "1000")[0], 0)
        self.t0 = None
        self.start_iso = future_iso()
        self.start_ts = calendar.timegm(time.strptime(self.start_iso, "%Y-%m-%dT%H:%M:%S"))
        self.day = self.start_iso[:10]

    def decide(self, *extra):
        return run_cli("comp-decide", "--draw", "main", FAV_A, FAV_B, "--surface", "Hard", "--lines", "17.5=2.0", "--odds-age-min", "1", "--start", self.start_iso, "--level", "25", *extra)

    def obs(self, book, sel, odds, age=60):
        t = self.t0 = getattr(self, "t0", None) or time.time()                                       # обидва боки одного опитування мають однаковий час
        return O.add_obs(FAV_A, FAV_B, self.day, book, "U", "17.5", sel, odds, t - age, self.start_ts, "oddspapi", now=t - age + 1, fixture_id="fx7")

    def preds(self):
        return [r["data"] for r in C.read_ledger(self.log) if r["type"] == "pred"]


class DecideEndToEnd(DecideBase):
    def test_decision_journal_has_superbet_odds_pinnacle_fair_and_consistent_ev(self):
        self.obs("superbet.pl", "under", 2.2)
        self.obs("pinnacle", "under", 2.05)
        self.obs("pinnacle", "over", 1.80)
        code, out, err = self.decide()
        self.assertEqual(code, 0, err)
        p = [x for x in self.preds() if x["key"] == "17.5"][0]
        self.assertEqual((p["book"], p["odds"], p["odds_source"], p["fair_book"]), ("superbet.pl", 2.2, "book", "pinnacle"))
        self.assertAlmostEqual(p["p_fair_pinnacle"], V.devig([2.05, 1.80], "power")[0], places=12)
        eff = p["odds"] * (1 - p["tax"])
        self.assertAlmostEqual(p["ev_model"], p["p_model"] * eff - 1, places=9)
        self.assertAlmostEqual(p["ev_adjusted"], p["p_win"] * eff - 1, places=9)
        self.assertEqual(p["ev"], p["ev_model"])
        self.assertTrue(C.verify_ledger(C.read_ledger(self.log))[0])

    def test_without_superbet_decision_is_skipped_and_pinnacle_price_is_not_used(self):
        self.obs("pinnacle", "under", 2.05)
        self.obs("pinnacle", "over", 1.80)
        code, out, err = self.decide()
        self.assertEqual(code, 0, err)
        self.assertIn("Не записано", out)
        self.assertEqual(self.preds(), [])                                                           # Pinnacle не стає кефом ставки, ручний не береться

    def test_manual_odds_only_as_explicit_diagnostic_with_pinnacle_fair_recorded(self):
        self.obs("pinnacle", "under", 2.05)
        self.obs("pinnacle", "over", 1.80)
        code, out, err = self.decide("--allow-manual-odds")
        self.assertEqual(code, 0, err)
        p = [x for x in self.preds() if x["key"] == "17.5"][0]
        self.assertEqual((p["odds"], p["odds_source"], p["odds_book_note"], p["diagnostic"], p["stake"]), (2.0, "manual", "NO_OBS", True, 0.0))
        self.assertIn("p_fair_pinnacle", p)                                                          # справедлива ціна записана окремо


# ======================= Ручні кефи: лише діагностика, у всіх шляхах =======================
class ManualOddsPolicy(TmpCase):
    RULES = {"name": "t", "initial_bankroll": 1000.0, "book": "superbet.pl", "tax": 0.12, "push_refund": "after_tax", "from": "", "to": ""}

    def setUp(self):
        super().setUp()
        self.log = self.path("c.jsonl")
        C.append_record("start", dict(self.RULES), self.log, now=T0 - 1000)

    def rec(self, markets, **kw):
        return C.record_prediction("m", "Ann A", "Bea B", "2030-03-17", T0 + 7200, markets, "Ann A", 25, now=T0, path=self.log, odds_age_s=60, **kw)

    @staticmethod
    def mk(source, stake=10.0, key="16.5"):
        d = {"kind": "U", "key": key, "odds": 2.0, "p_win": 0.6, "p_push": 0.0, "ev": 0.1, "ev_low": 0.05, "stake": stake, "reasons": []}
        if source is not None:
            d["odds_source"] = source
        return d

    def test_library_refuses_manual_or_unmarked_odds_by_default(self):
        for src in (None, "manual", "typed", "efortuna"):
            with self.assertRaises(ValueError):
                self.rec([self.mk(src)])
        self.assertEqual(C.read_ledger(self.log)[-1]["type"], "start")                               # нічого не записано

    def test_diagnostic_record_has_no_stake_is_marked_and_does_not_block_a_real_one(self):
        r = self.rec([self.mk("manual", stake=50.0)], allow_manual=True)[0]["data"]
        self.assertEqual((r["stake"], r["decision"], r["diagnostic"], r["odds_source"]), (0.0, "NO_BET", True, "manual"))
        self.assertIn(C.MANUAL_NOTE, r["reasons"])
        real = self.rec([self.mk("book", stake=10.0)])[0]["data"]                                    # той самий ринок, але з книги: дозволено
        self.assertEqual((real["stake"], real.get("diagnostic")), (10.0, None))
        with self.assertRaises(ValueError):                                                          # а дубль того ж класу заборонений
            self.rec([self.mk("book")])
        with self.assertRaises(ValueError):
            self.rec([self.mk("manual")], allow_manual=True)

    def test_statistics_and_bankroll_exclude_diagnostic_records(self):
        self.rec([self.mk("book", stake=10.0, key="16.5"), self.mk("manual", stake=0.0, key="17.5")], allow_manual=True)
        C.append_record("result", {"pred": 2, "total": 15, "source": "manual"}, self.log, now=T0 + 99999)       # 16.5 під: виграш
        C.append_record("result", {"pred": 3, "total": 15, "source": "manual"}, self.log, now=T0 + 99999)
        recs = C.read_ledger(self.log)
        rules, preds = C.build_view(recs)
        s = C.summarize(preds, rules)
        self.assertEqual((s["predictions"], s["bets"]), (1, 1))                                      # діагностичний запис не рахується
        txt = C.render_report(recs)
        self.assertIn("Діагностичних записів", txt)
        self.assertIn("НЕ входять", txt)
        eq, _ = C.bankroll_state(rules, preds, "m")
        self.assertAlmostEqual(eq, 1000.0 + preds[0]["profit"], places=9)

    def test_only_diagnostic_records_give_empty_statistics(self):
        self.rec([self.mk("manual")], allow_manual=True)
        txt = C.render_report(C.read_ledger(self.log))
        self.assertIn("Прогнозів ще немає", txt)
        self.assertIn("Діагностичних записів", txt)

    def test_old_ledger_records_without_marking_count_as_before(self):
        C.append_record("pred", {"model": "m", "match_key": "a|b@2030-03-17", "p1": "A", "p2": "B", "day": "2030-03-17", "start_ts": T0 + 7200, "fav": "A", "level": 25,
                                 "kind": "U", "key": "16.5", "odds": 2.0, "odds_age_s": 60, "odds_ts": T0 - 60, "p_win": 0.6, "p_push": 0.0, "ev": 0.1, "ev_low": 0.0,
                                 "stake": 10.0, "decision": "BET", "reasons": [], "tax": 0.12, "book": "superbet.pl"}, self.log, now=T0)
        rules, preds = C.build_view(C.read_ledger(self.log))
        s = C.summarize(preds, rules)
        self.assertEqual((s["predictions"], s["bets_open"]), (1, 1))


class ManualOddsCliPaths(DecideBase):
    """Усі шляхи ухвалення рішення: comp-decide (з резолвером і без), comp-add, сумісний --require-book-odds."""

    def test_require_book_odds_flag_still_accepted_and_changes_nothing(self):
        code, out, err = self.decide("--require-book-odds")
        self.assertEqual(code, 0, err)
        self.assertIn("Не записано", out)
        self.assertEqual(self.preds(), [])

    def test_no_resolver_path_refuses_manual_too(self):
        """Прямий виклик competition.comp_decide_cmd без резолвера (не через paper) теж не приймає ручний кеф."""
        from unittest import mock
        from itfbot import cli
        with mock.patch.object(cli, "comp_decide_cmd", lambda a: C.comp_decide_cmd(a)):
            code, out, err = self.decide()
        self.assertEqual(code, 0, err)
        self.assertIn("Не записано", out)
        self.assertEqual(self.preds(), [])

    def test_efortuna_or_pinnacle_only_does_not_pass(self):
        for book, sel in (("efortuna.pl", "under"), ("pinnacle", "under")):
            self.t0 = None
            self.obs(book, sel, 2.2)
        code, out, err = self.decide()
        self.assertIn("Не записано", out)
        self.assertEqual(self.preds(), [])

    def test_typed_handicap_and_set_markets_are_not_considered_by_default(self):
        self.obs("superbet.pl", "under", 2.2)
        code, out, err = self.decide("--hcp", "8.5=2.0", "--s1", "6-0=3.0")
        self.assertEqual(code, 0, err)
        self.assertIn("не розглядаються", out)
        self.assertEqual({(p["kind"], p["odds_source"]) for p in self.preds()}, {("U", "book")})

    def test_comp_add_refuses_without_flag(self):
        code, out, err = run_cli("comp-add", "--draw", "main", FAV_A, FAV_B, "--model", "rival", "--market", "u17.5", "--p", "0.6", "--odds", "2.0", "--start", self.start_iso)
        self.assertNotEqual(code, 0)
        self.assertIn("не потрапляє", err)
        self.assertEqual(self.preds(), [])

    def test_book_decision_still_works_and_is_main_statistics(self):
        self.obs("superbet.pl", "under", 2.2)
        code, out, err = self.decide()
        self.assertEqual(code, 0, err)
        p = [x for x in self.preds() if x["key"] == "17.5"][0]
        self.assertEqual((p["odds_source"], p.get("diagnostic")), ("book", None))


if __name__ == "__main__":
    unittest.main()

"""Ролі контор, куди йдуть кефи OddsPapi, строгий шлюз ідентичності матчу, джерело справедливої ціни в analyze.

Усі дані ШТУЧНІ (тестові): вигадані гравчині, fixtureId, кефи, відповіді API. Мережа не використовується (netfake).
"""
import calendar, datetime, os, time, unittest

from helpers import FAV_A, FAV_B, ModelCase, TmpCase, future_iso, run_cli
from netfake import FakeNet
import test_core_cmds as TC
import test_integrations as TI
from test_integrations import Args, F1_TS
from itfbot import analysis as A, config, matchgate as G, matchid as M
from itfbot.integrations import oddspapi
from itfbot.integrations.oddspapi import _op_fair, decision_books, oddspapi_prepare, oddspapi_quotes

T0 = 1_900_000_000.0


def fx(fid, p1, p2, ts=T0, tname="Brisbane", day=None, draw="UNKNOWN"):
    return {"id": fid, "p1": p1, "p2": p2, "ts": ts, "tname": tname, "day": day, "draw": draw}


def gate(fixtures, names, ts=T0, tournament="ITF Women Brisbane", **kw):
    return G.match_fixture(fixtures, names, ts, tournament, record=False, **kw)


# ======================= B1: ролі контор =======================


class BookRoles(unittest.TestCase):
    def test_roles_are_defined_once_in_config(self):
        self.assertEqual((config.DECISION_BOOK, config.FAIR_PRICE_BOOK), ("superbet.pl", "pinnacle"))
        self.assertIn("efortuna.pl", config.DECISION_EXCLUDED_BOOKS)
        self.assertEqual(oddspapi.OP_BOOKS, config.DECISION_BOOK)                     # типове значення --oddspapi-books: одна книга, без запасних

    def test_decision_books_only_superbet_efortuna_and_others_dropped_with_notice(self):
        self.assertEqual(decision_books("superbet.pl,efortuna.pl"), (["superbet.pl"], ["efortuna.pl: виключена з рішень"]))
        self.assertEqual(decision_books("efortuna.pl")[0], [])                      # без Superbet рішення немає, а не підміна
        books, notes = decision_books("unibet.se,superbet.pl")
        self.assertEqual(books, ["superbet.pl"])
        self.assertTrue(any("unibet.se" in n and "запасних контор немає" in n for n in notes))
        self.assertEqual(decision_books(None)[0], ["superbet.pl"])
        self.assertEqual(decision_books("PINNACLE")[0], [])                         # Pinnacle не може стати книгою ставки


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
            g = oddspapi_quotes(op, day, F1_TS, match={"names": [("Anna Blinkova", "Hind Heddar")], "tournament": "ITF Women Brisbane"})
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
            g = oddspapi_quotes(op, day, ts, match=m)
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


# ======================= CLV за Pinnacle =======================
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


# ======================= Ручні кефи: лише діагностика, у всіх шляхах =======================


if __name__ == "__main__":
    unittest.main()

"""tools/eval_his_bets.py: a bettor's real bets vs the pre-match model snapshot built strictly before the match day (no leakage);
tax from payouts, dates from the file / same pair / database, pricing of totals and handicaps, skip reasons. Synthetic DB, no network."""
import contextlib, csv, datetime, io, os, sys, unittest

import helpers
from helpers import make_rows, write_db

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))
import eval_his_bets as EH   # noqa: E402

COLS = ["id", "bookmaker", "match_date", "match_time", "bet_placed_at", "live", "minutes_after_start", "tournament", "player1",
        "player2", "doubles", "market", "selection", "line", "odds", "stake_pln", "payout_pln", "profit_pln", "result", "score",
        "payout_without_promo_pln", "promo", "ref", "note"]


def bet(i, **kw):
    r = {c: "" for c in COLS}
    r.update({"id": str(i), "bookmaker": "BookA", "live": "yes", "doubles": "no", "market": "total_games", "selection": "under",
              "line": "16.5", "odds": "1.80", "stake_pln": "100", "result": "won"})
    r.update(kw)
    if r["result"] == "won" and not r["payout_pln"]:
        r["payout_pln"] = str(round(float(r["stake_pln"]) * float(r["odds"]) * 0.88, 2))
    return r


class PureTests(unittest.TestCase):
    def rows(self, *bets):
        out = []
        for b in bets:
            b = dict(b)
            for k, f in (("odds_f", "odds"), ("stake_f", "stake_pln"), ("payout_f", "payout_pln"), ("line_f", "line"), ("profit_f", "profit_pln")):
                b[k] = EH._f(b[f])
            out.append(b)
        return out

    def test_realised_tax_and_book_median(self):
        rows = self.rows(bet(1, odds="2.0", payout_pln="188.0"), bet(2, odds="2.0", payout_pln="176.0"),
                         bet(3, odds="2.0", payout_pln="176.0"), bet(4, result="lost", payout_pln="0"),
                         bet(5, odds="2.0", stake_pln="2000", payout_pln="3168.0"))          # extra 10% PIT: excluded from the median
        self.assertAlmostEqual(EH.realised_tax(rows[0]), 0.06)
        self.assertIsNone(EH.realised_tax(rows[3]))
        self.assertAlmostEqual(EH.book_taxes(rows)["BookA"], 0.12)

    def test_dates_from_file_pair_db_and_undated(self):
        rows = self.rows(bet(1, match_date="2026-10-11", bet_placed_at="2026-10-11 13:36", player1="Anna Blinkova", player2="Farah Heddar"),
                         bet(2, player1="A Blinkova", player2="F Heddar"),
                         bet(3, player1="Polona Hercog", player2="Zoe Hitt"),
                         bet(4, player1="Unknown One", player2="Unknown Two"),
                         bet(5, match_date="2026-10-26", bet_placed_at="2026-10-25 17:29", player1="X Y", player2="Z W"))
        db = [{"date": 20261102, "w": "Zoe Hitt", "l": "Polona Hercog"}]
        cut0 = datetime.date(2026, 9, 1)
        EH.assign_dates(rows, db, cut0)
        self.assertEqual((rows[0]["date_src"], rows[0]["cut"]), ("file", datetime.date(2026, 10, 11)))
        self.assertEqual((rows[1]["date_src"], rows[1]["player1"]), ("pair_in_file", "Anna Blinkova"))   # full names adopted
        self.assertEqual((rows[2]["date_src"], rows[2]["date"]), ("db", datetime.date(2026, 11, 2)))
        self.assertEqual((rows[3]["date_src"], rows[3]["cut"]), ("undated", cut0))
        self.assertEqual(rows[4]["cut"], datetime.date(2026, 10, 25))                     # bet placed the day before: earlier cut

    def test_price_sides(self):
        d = {"T": {12: 0.5, 20: 0.5}, "M": {8: 0.3, 2: 0.3, -9: 0.4}}
        dl = {"T": {12: 0.4, 20: 0.6}, "M": {8: 0.2, 2: 0.3, -9: 0.5}}
        ev = {"mk": {"d": d, "pu": {}}, "ml": {"d": dl, "pu": {}}}
        self.assertEqual(EH.price(ev, "total_games", "under", 16.5), (0.5, 0.4))
        po, pol = EH.price(ev, "total_games", "over", 16.5)
        self.assertAlmostEqual(po, 0.5)
        self.assertAlmostEqual(pol, 0.4)                                                  # pessimistic = minus the same distance
        self.assertAlmostEqual(EH.price(ev, "game_handicap", "fav", 6.5)[0], 0.3)
        self.assertAlmostEqual(EH.price(ev, "game_handicap", "dog", 8.5)[0], 0.4)

    def test_check_fact(self):
        self.assertEqual(EH.check_fact({"market": "total_games", "selection": "under", "line": 16.5, "result": "won", "score": "6-0 6-2"}), "ok")
        self.assertEqual(EH.check_fact({"market": "total_games", "selection": "under", "line": 13.5, "result": "won", "score": "6-0 6-2"}),
                         "mismatch")
        self.assertEqual(EH.check_fact({"market": "total_games", "selection": "under", "line": 13.5, "result": "won", "score": "2-0 sets"}), "")


class EndToEndTests(helpers.TmpCase):
    def test_snapshot_before_match_day_and_skips(self):
        rows = make_rows()
        write_db(self.path("data"), rows)
        last = [r for r in rows[2025] if r["tourney_date"] >= "20250602"][0]
        p1, p2, d = last["winner_name"], last["loser_name"], last["tourney_date"]
        iso = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        bets = [bet(1, match_date=iso, player1=p1, player2=p2, line="18.5", odds="1.9"),
                bet(2, match_date=iso, player1=p1, player2=p2, market="game_handicap", selection=p1, line="-3.5", odds="1.9",
                    result="lost", payout_pln="0"),
                bet(3, match_date=iso, player1="Gabriel Man", player2="Tomas Man"),
                bet(4, match_date=iso, player1=p1, player2=p2, market="set2_exact_score", selection="6:0", line=""),
                bet(5, match_date=iso, player1=p1 + " / X", player2=p2 + " / Y", doubles="yes")]
        path = self.path("bets.csv")
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, COLS)
            w.writeheader()
            w.writerows(bets)
        with contextlib.redirect_stdout(io.StringIO()):
            out, res = EH.run(path, datetime.date(2025, 1, 1), log=lambda *_: None)
        by = {x["id"]: x for x in out}
        self.assertLess(int(by["1"]["db_end"]), int(d))                                   # the snapshot never saw the match's tournament
        self.assertTrue(0.0 <= by["1"]["p_model"] <= 1.0 and by["1"]["y"] == 1)
        self.assertAlmostEqual(by["1"]["breakeven"], 1.0 / (1.9 * 0.88), places=4)
        self.assertEqual((by["2"].get("y"), by["2"].get("flat")), (0, -1.0), by["2"])
        self.assertEqual(by["3"]["skip"], "both_unknown")
        self.assertEqual(by["4"]["skip"], "market_not_priced")
        self.assertEqual(by["5"]["skip"], "doubles")
        self.assertEqual(res["groups"]["all_priced"]["bets"], 2)
        self.assertIn("| Группа |", EH.render(out, res))


if __name__ == "__main__":
    unittest.main()

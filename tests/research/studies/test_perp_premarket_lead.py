import unittest

import pandas as pd

from lab.research.studies import perp_premarket_lead as ppl


def _series(points: dict[str, float]) -> pd.Series:
    return pd.Series(points.values(), index=pd.to_datetime(list(points), utc=True))


class PerpPremarketLeadTests(unittest.TestCase):
    def setUp(self):
        # The perp is up 2% overnight, the stock's pre-market only 0.5%: residual +1.5%, then the stock opens +1%.
        self.marks = _series({"2026-03-02 20:00": 100.0, "2026-03-03 12:00": 102.0})
        self.hours = _series({"2026-03-02 20:00": 50.0, "2026-03-03 12:00": 50.25})
        self.bars = pd.DataFrame({"open": [49.0, 50.7525]}, index=pd.to_datetime(["2026-03-02", "2026-03-03"]))

    def test_spec_matches_preregistration(self):
        cfg = ppl.spec()
        self.assertEqual(cfg["grid"]["threshold_bp"], [25, 50])
        self.assertAlmostEqual(cfg["cost_per_side"], 0.002)

    def test_hour_bars_are_indexed_by_their_end(self):
        s = ppl.parse_hour_bars([{"t": "2026-03-03T11:00:00Z", "c": 50.25}])
        self.assertEqual(s.index[0], pd.Timestamp("2026-03-03 12:00", tz="UTC"))

    def test_residual_is_perp_move_minus_stock_move_and_ret_runs_to_the_open(self):
        f = ppl.name_sessions(self.marks, self.hours, self.bars)
        self.assertAlmostEqual(f.loc["2026-03-03", "residual"], 0.02 - 0.005)
        self.assertAlmostEqual(f.loc["2026-03-03", "ret"], 50.7525 / 50.25 - 1)

    def test_a_session_with_no_pre_market_trade_is_skipped(self):
        f = ppl.name_sessions(self.marks, self.hours.iloc[:1], self.bars)
        self.assertTrue(f.empty)

    def test_book_trades_toward_the_perp_net_of_both_sides(self):
        sessions = {"X": ppl.name_sessions(self.marks, self.hours, self.bars)}
        self.assertAlmostEqual(ppl.book(sessions, 50, 0.002).iloc[0], (50.7525 / 50.25 - 1) - 0.004)
        self.assertEqual(ppl.book(sessions, 200, 0.002).iloc[0], 0.0)

    def test_holdout_refused_below_develop_bar(self):
        with self.assertRaises(SystemExit):
            ppl.holdout({"rules": {"cleared_develop_bar": False, "selected": {"threshold_bp": 25}}}, ppl.spec(), False)


if __name__ == "__main__":
    unittest.main()

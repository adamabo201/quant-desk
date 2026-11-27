import unittest

import numpy as np
import pandas as pd

from lab.strategies.library import EXECUTION, STRATEGIES
from lab.strategies.signals import golden_cross, high_52w_trend, low_52w_rebound, macd_histogram, macd_trend

IDX = pd.bdate_range('2015-01-05', periods=600)


def panel(**series):
    close = pd.DataFrame(series, index=IDX)
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def hump(n=600, up=300, rate=0.004):
    """Rises ``up`` rows, then falls: a trend that reverses."""
    r = np.r_[np.full(up, rate), np.full(n - up, -rate)]
    return 100 * np.cumprod(1 + r)


class Registered(unittest.TestCase):
    def test_registered_next_open(self):
        for name in ('golden_cross', 'macd_trend', 'high_52w_trend', 'low_52w_rebound'):
            self.assertIn(name, STRATEGIES)
            self.assertEqual(EXECUTION[name], 'next_open')


class GoldenCross(unittest.TestCase):
    def test_cash_until_warm_long_in_uptrend_cash_after_death_cross(self):
        w = golden_cross(panel(A=hump()))['A']
        self.assertTrue((w.iloc[:199] == 0).all())  # slow average needs 200 closes
        self.assertEqual(w.iloc[250], 1.0)  # inside the rise
        self.assertEqual(w.iloc[-1], 0.0)  # death cross after the fall
        close = panel(A=hump())['close']['A']
        fast, slow = close.rolling(50).mean(), close.rolling(200).mean()
        dead = (fast < slow) & (fast.shift() >= slow.shift())
        first_dead = dead[dead].index[0]
        self.assertEqual(w.loc[first_dead], 0.0)
        self.assertGreater(w.loc[:first_dead].iloc[-2], 0.0)

    def test_equal_weight_is_one_over_live_funds_and_never_levered(self):
        w = golden_cross(panel(A=hump(), B=hump(up=450), C=hump(rate=0.002)))
        self.assertLessEqual(w.sum(axis=1).max(), 1.0 + 1e-12)
        self.assertAlmostEqual(w.loc[IDX[250]].sum(), 1.0)
        self.assertAlmostEqual(w.loc[IDX[250], 'A'], 1 / 3)

    def test_no_lookahead(self):
        base = panel(A=hump())
        cut = 400
        altered = {k: v.copy() for k, v in base.items()}
        for v in altered.values():
            v.iloc[cut:] = v.iloc[cut:] * 0.3
        a, b = golden_cross(base), golden_cross(altered)
        pd.testing.assert_frame_equal(a.iloc[:cut], b.iloc[:cut])


class Macd(unittest.TestCase):
    def test_histogram_matches_the_definition_and_is_nan_until_warm(self):
        close = panel(A=hump())['close']
        h = macd_histogram(close)['A']
        self.assertTrue(h.iloc[:34].isna().all())
        self.assertTrue(h.iloc[34:].notna().all())
        macd = close['A'].ewm(span=12, adjust=False).mean() - close['A'].ewm(span=26, adjust=False).mean()
        ref = macd - macd.ewm(span=9, adjust=False).mean()
        self.assertAlmostEqual(h.iloc[300], ref.iloc[300], places=6)

    def test_long_in_rising_trend_cash_in_falling_trend(self):
        w = macd_trend(panel(A=hump()))['A']
        self.assertTrue((w.iloc[:34] == 0).all())
        self.assertEqual(w.iloc[250], 1.0)
        self.assertEqual(w.iloc[320], 0.0)  # soon after the turn (a steady decline has a flat MACD)

    def test_no_lookahead(self):
        base = panel(A=hump())
        altered = {k: v.copy() for k, v in base.items()}
        for v in altered.values():
            v.iloc[300:] = v.iloc[300:] * 2
        pd.testing.assert_frame_equal(macd_trend(base).iloc[:300], macd_trend(altered).iloc[:300])


class High52(unittest.TestCase):
    def test_long_within_ten_percent_of_the_high_cash_below(self):
        c = np.r_[np.linspace(100, 200, 300), np.linspace(200, 150, 100), np.linspace(150, 120, 200)]
        w = high_52w_trend(panel(A=c))['A']
        self.assertTrue((w.iloc[:251] == 0).all())  # window of 252 closes
        self.assertEqual(w.iloc[300], 1.0)  # at a new high
        self.assertEqual(w.iloc[320], 1.0)  # about 5% below
        self.assertEqual(w.iloc[390], 0.0)  # 25% below the high
        self.assertEqual(w.iloc[-1], 0.0)

    def test_boundary_is_inclusive_of_the_level(self):
        c = np.r_[np.full(299, 100.0), [90.0], np.full(300, 100.0)]
        c[0] = 100.0
        w = high_52w_trend(panel(A=c), near=0.90)['A']
        self.assertEqual(w.iloc[299], 1.0)  # exactly 90% of the high


class Low52(unittest.TestCase):
    def test_buys_the_new_low_and_holds_the_hold_then_cash(self):
        c = np.r_[np.linspace(100, 150, 300), np.linspace(150, 80, 100), np.linspace(80, 130, 200)]
        w = low_52w_rebound(panel(A=c), hold=21)['A']
        self.assertTrue((w.iloc[:299] == 0).all())  # no 52-week low is in a rise
        lows = (pd.Series(c) <= pd.Series(c).rolling(252).min())
        last_low = lows[lows].index[-1]  # the bottom
        self.assertEqual(w.iloc[last_low], 1.0)
        self.assertEqual(w.iloc[last_low + 20], 1.0)
        self.assertEqual(w.iloc[last_low + 21], 0.0)  # 21 sessions held, then out
        self.assertEqual(w.iloc[-1], 0.0)

    def test_never_levered_and_no_lookahead(self):
        base = panel(A=hump(), B=hump(rate=0.003)[::-1].copy())
        self.assertLessEqual(low_52w_rebound(base).sum(axis=1).max(), 1.0 + 1e-12)
        altered = {k: v.copy() for k, v in base.items()}
        for v in altered.values():
            v.iloc[450:] = v.iloc[450:] * 0.5
        pd.testing.assert_frame_equal(low_52w_rebound(base).iloc[:450], low_52w_rebound(altered).iloc[:450])


if __name__ == '__main__':
    unittest.main()

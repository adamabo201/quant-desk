"""bitcoin-hash-ribbons (queue row 42): the ribbon state with its lag, the filter and the published (Edwards) entry and
exit, no lookahead, and the committed snapshot. Offline: prices and hash rates are synthetic except the snapshot."""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from lab.strategies.library import STRATEGIES
from lab.strategies.ls import btc_hashrate, ribbon_up

RULE = STRATEGIES['hash_ribbons']
INDEX = pd.date_range('2020-01-01', periods=40, freq='D')


def hashrate(values) -> pd.Series:
    return pd.Series(values, index=pd.date_range('2020-01-01', periods=len(values), freq='D'), dtype=float)


def panel(px) -> dict:
    close = pd.DataFrame({'BTC/USD': px}, index=INDEX[:len(px)])
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


# 2-vs-4 averages: rising, a capitulation dip on days 10-14, then recovery.
HR = hashrate([10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 12, 8, 6, 5, 5, 9, 14, 18, 20, 22] + [22] * 20)


class Ribbon(unittest.TestCase):
    def test_lagged_state_and_warm_up(self):
        up = ribbon_up(HR, INDEX, fast=2, slow=4, lag_days=2)
        self.assertTrue(up.iloc[:5].isna().all())        # the 4-value average is warm on day 3, used from day 5
        self.assertEqual(up.iloc[5], 1.0)
        down = up[up == 0.0]
        self.assertEqual(down.index[0], pd.Timestamp('2020-01-13'))   # the dip of day 11 (Jan 11) shows on Jan 13

    def test_snapshot_loads_daily_from_2009(self):
        s = btc_hashrate()
        self.assertEqual(s.index[0], pd.Timestamp('2009-01-09'))
        self.assertGreater(len(s), 6000)
        self.assertTrue(s.index.is_monotonic_increasing)


class Rule(unittest.TestCase):
    def test_filter_is_cash_in_capitulation_and_before_warm(self):
        w = RULE(panel(np.full(40, 100.0)), variant='filter', fast=2, slow=4, lag_days=2, hash_loader=lambda: HR)
        up = ribbon_up(HR, INDEX, 2, 4, 2)
        np.testing.assert_array_equal(w['BTC/USD'].to_numpy(), (up == 1.0).astype(float).to_numpy())

    def test_edwards_needs_a_cross_and_the_price_check(self):
        up = ribbon_up(HR, INDEX, 2, 4, 2)
        flat = RULE(panel(np.full(40, 100.0)), variant='edwards', fast=2, slow=4, price_fast=2, price_slow=3,
                    lag_days=2, hash_loader=lambda: HR)
        self.assertEqual(flat['BTC/USD'].sum(), 0.0)      # flat price: 2-day average never above the 3-day
        rising = RULE(panel(100 * 1.01 ** np.arange(40)), variant='edwards', fast=2, slow=4, price_fast=2,
                      price_slow=3, lag_days=2, hash_loader=lambda: HR)
        held = rising['BTC/USD']
        self.assertEqual(held.loc[:'2020-01-12'].sum(), 0.0)   # no position before the first capitulation
        first = held[held == 1.0].index[0]
        self.assertEqual(up.loc[first], 1.0)
        self.assertEqual(up.loc[:first].iloc[-2], 0.0)          # entry is on the recovery day itself (price check passes)
        self.assertTrue((held.loc[first:] == 1.0).all())

    def test_no_lookahead(self):
        later = HR.copy()
        later.iloc[30:] = 1.0                                  # a crash in the hash rate on day 31
        a = RULE(panel(np.full(40, 100.0)), variant='filter', fast=2, slow=4, lag_days=2, hash_loader=lambda: HR)
        b = RULE(panel(np.full(40, 100.0)), variant='filter', fast=2, slow=4, lag_days=2, hash_loader=lambda: later)
        pd.testing.assert_frame_equal(a.iloc[:32], b.iloc[:32])

    def test_unknown_variant(self):
        with self.assertRaises(ValueError):
            RULE(panel(np.full(40, 100.0)), variant='x', hash_loader=lambda: HR)


if __name__ == '__main__':
    unittest.main()

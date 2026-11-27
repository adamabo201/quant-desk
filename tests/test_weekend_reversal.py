"""crypto_weekend_reversal (crypto-weekend-reversal): no look-ahead, Sunday decisions, hold, sign, gross."""
import unittest

import numpy as np
import pandas as pd

from lab.research import backtest, registry
from lab.strategies.library import EXECUTION, STRATEGIES

FN = STRATEGIES['crypto_weekend_reversal']


def _panel(close):
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def _random_close(n=400, seed=7):
    idx = pd.date_range('2019-01-01', periods=n, freq='D')  # a Tuesday; UTC calendar days
    rng = np.random.default_rng(seed)
    close = pd.DataFrame(100 * np.cumprod(1 + rng.normal(0, 0.03, (n, 2)), axis=0), idx, ['BTC/USD', 'ETH/USD'])
    close.iloc[:120, 1] = np.nan  # a late listing
    return close


class WeekendReversal(unittest.TestCase):
    def test_registered_next_open_and_experiment_loads(self):
        self.assertEqual(EXECUTION['crypto_weekend_reversal'], 'next_open')
        exp = registry.Experiment.load('crypto-weekend-reversal')
        self.assertEqual(exp.instrument, 'perp')
        self.assertFalse(exp.live)
        self.assertEqual(len(exp.configs()), 4)

    def test_uses_only_past_prices(self):
        p = _panel(_random_close())
        for kw in ({'z': 0.0, 'hold': 1}, {'z': 1.0, 'hold': 5}):
            full = FN(p, **kw)
            for cut in (150, 223, 300, 351):
                part = FN({k: v.iloc[:cut] for k, v in p.items()}, **kw)
                pd.testing.assert_frame_equal(full.iloc[:cut], part, obj=f'{kw} cut {cut}')

    def test_future_shock_never_changes_past_targets(self):
        close = _random_close()
        base = FN(_panel(close), z=0.0, hold=5)
        shocked = close.copy()
        shocked.iloc[250:] *= 2.0
        after = FN(_panel(shocked), z=0.0, hold=5)
        pd.testing.assert_frame_equal(base.iloc[:250], after.iloc[:250])

    def test_decides_on_sundays_and_holds_from_monday(self):
        close = _random_close()
        for hold in (1, 5):
            w = FN(_panel(close), z=0.0, hold=hold)
            active = w.abs().sum(axis=1) > 0
            offset = (w.index.dayofweek + 1) % 7  # Sun 0 ... Sat 6
            self.assertTrue(active.any())
            self.assertTrue((offset[active.to_numpy()] < hold).all(), f'hold {hold}: target outside Sun..Sun+{hold - 1}')
            # Within a week the target is one constant decision (the Sunday one).
            for sunday in w.index[(w.index.dayofweek == 6) & active.to_numpy()][:10]:
                block = w.loc[sunday:sunday + pd.Timedelta(days=hold - 1)]
                self.assertTrue((block.sub(block.iloc[0], axis=1).abs() < 1e-15).all().all())
            # Next-open legs: the Sunday target is held on Monday .. Monday + hold - 1 and never on a weekend.
            legs = backtest.to_legs(w)
            held = legs.intraday.abs().sum(axis=1) > 0
            self.assertTrue(held.any())
            self.assertTrue((held.index[held].dayofweek < hold).all())

    def test_fades_the_weekend_move(self):
        idx = pd.date_range('2020-01-01', periods=120, freq='D')
        rng = np.random.default_rng(3)
        base = 100 * np.cumprod(1 + rng.normal(0, 0.01, 120))
        close = pd.DataFrame({'BTC/USD': base, 'ETH/USD': base.copy()}, idx)
        sunday = idx[(idx.dayofweek == 6)][-2]
        pos = idx.get_loc(sunday)
        close.iloc[pos - 1:, 0] *= 1.10  # BTC rallies on Saturday: +10% weekend
        close.iloc[pos - 1:, 1] *= 0.90  # ETH falls on Saturday: -10% weekend
        w = FN(_panel(close), z=1.0, hold=1)
        self.assertLess(w.loc[sunday, 'BTC/USD'], 0)
        self.assertGreater(w.loc[sunday, 'ETH/USD'], 0)
        self.assertAlmostEqual(w.loc[sunday].abs().sum(), 1.0)
        self.assertEqual(w.loc[sunday + pd.Timedelta(days=1)].abs().sum(), 0)  # hold 1: Monday only

    def test_threshold_skips_small_weekends_and_gross_at_most_one(self):
        close = _random_close()
        loose, strict = FN(_panel(close), z=0.0, hold=5), FN(_panel(close), z=1.0, hold=5)
        self.assertLessEqual(loose.abs().sum(axis=1).max(), 1 + 1e-12)
        self.assertLessEqual(strict.abs().sum(axis=1).max(), 1 + 1e-12)
        self.assertGreater((loose != 0).sum().sum(), (strict != 0).sum().sum())
        self.assertTrue((loose.iloc[:61] == 0).all().all())  # min_history before the first trade
        self.assertTrue((loose['ETH/USD'].iloc[:180] == 0).all())  # the late listing waits for its own history

    def test_missing_sunday_row_means_no_trade_that_week(self):
        close = _random_close()
        sunday = close.index[(close.index.dayofweek == 6)][30]
        w = FN(_panel(close.drop(index=sunday)), z=0.0, hold=5)
        week = w.loc[sunday:sunday + pd.Timedelta(days=6)]
        self.assertEqual(week.abs().sum().sum(), 0)


if __name__ == '__main__':
    unittest.main()

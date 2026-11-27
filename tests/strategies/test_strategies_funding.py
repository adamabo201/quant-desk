"""funding_contrarian (crypto-funding-contrarian): known-answer triggers, sign rule, floor, hold, sizing, no look-ahead."""
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.research import backtest, registry
from lab.strategies.library import EXECUTION, STRATEGIES
from lab.strategies.funding import funding_triggers, funding_zscore

FN = STRATEGIES['funding_contrarian']
COINS = ['BTC/USD', 'ETH/USD']
BASE = 0.0003  # the 0.01%/8h base rate, summed over a UTC day's three prints


def _panel(close):
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def _close(n=200, seed=5, cols=COINS):
    idx = pd.date_range('2020-01-01', periods=n, freq='D')
    rng = np.random.default_rng(seed)
    return pd.DataFrame(100 * np.cumprod(1 + rng.normal(0, 0.03, (n, len(cols))), axis=0), idx, cols)


def _noisy_funding(index, cols=COINS, level=BASE, sd=0.0001, seed=11):
    """Daily funding around `level`; at the default sd (a third of the floor) no day is extreme by chance."""
    rng = np.random.default_rng(seed)
    return pd.DataFrame(level + rng.normal(0, sd, (len(index), len(cols))), index, cols)


KW = {'lookback': 30, 'z_entry': 2.0, 'hold': 3, 'vol_window': 20, 'sigma_floor': BASE}


class Registration(unittest.TestCase):
    def test_registered_next_open_and_experiment_loads(self):
        self.assertEqual(EXECUTION['funding_contrarian'], 'next_open')
        exp = registry.Experiment.load('crypto-funding-contrarian')
        self.assertEqual(exp.strategy, 'funding_contrarian')
        self.assertEqual(exp.instrument, 'perp')
        self.assertFalse(exp.live)
        self.assertEqual(len(exp.configs()), 8)  # the pre-registered grid: every point is a trial
        self.assertEqual(exp.promotion, registry.DEFAULT_PROMOTION)  # the bar is the registry default
        self.assertEqual(exp.stress_cost_bps, 15)
        for config in exp.configs():
            self.assertEqual(config['sigma_floor'], 0.0003)


class KnownAnswers(unittest.TestCase):
    def setUp(self):
        self.close = _close()
        self.f = _noisy_funding(self.close.index)
        self.day = self.close.index[120]

    def test_extreme_positive_funding_shorts_for_hold_days(self):
        self.f.loc[self.day, 'BTC/USD'] = 0.006  # longs pay ~2%/day for a day: crowded
        w = FN(_panel(self.close), funding=self.f, **KW)
        pos = self.close.index.get_loc(self.day)
        btc = w['BTC/USD']
        self.assertTrue((btc.iloc[pos:pos + 3] < 0).all(), 'short on the trigger day and the next two')
        self.assertEqual(btc.iloc[pos + 3], 0.0, 'flat once hold (3) days have passed')
        self.assertEqual(btc.iloc[pos - 1], 0.0, 'nothing before the trigger')
        self.assertFalse((w['ETH/USD'] != 0).any(), 'ETH funding never left its normal range')

    def test_extreme_negative_funding_goes_long(self):
        self.f.loc[self.day, 'ETH/USD'] = -0.006  # shorts pay: crowded shorts
        w = FN(_panel(self.close), funding=self.f, **KW)
        self.assertGreater(w.loc[self.day, 'ETH/USD'], 0)
        self.assertFalse((w['BTC/USD'] != 0).any())

    def test_sign_rule_the_crowded_side_must_be_paying(self):
        f = _noisy_funding(self.close.index, level=-0.003, sd=0.0004)  # shorts pay every day
        f.loc[self.day, 'BTC/USD'] = -0.0001   # z far above its history, but longs still receive
        f.loc[self.day, 'ETH/USD'] = 0.0001    # z far above, and longs pay: a crowded-long extreme
        trig = funding_triggers(f, 30, 2.0, BASE)
        self.assertGreater(funding_zscore(f, 30, BASE).loc[self.day, 'BTC/USD'], 2.0)
        self.assertEqual(trig.loc[self.day, 'BTC/USD'], 0.0)
        self.assertEqual(trig.loc[self.day, 'ETH/USD'], -1.0)

    def test_below_threshold_never_fires(self):
        self.f.loc[self.day, 'BTC/USD'] = BASE + 0.0004  # about 1.3 floored sd: elevated, not extreme at z 2
        z = funding_zscore(self.f, 30, BASE).loc[self.day, 'BTC/USD']
        self.assertLess(z, 2.0)
        self.assertEqual(funding_triggers(self.f, 30, 2.0, BASE).loc[self.day, 'BTC/USD'], 0.0)

    def test_floor_ignores_a_trivial_move_off_a_pinned_rate(self):
        f = pd.DataFrame(BASE, self.close.index, COINS)  # pinned at the base rate: std 0
        f.loc[self.day, 'BTC/USD'] = BASE + 0.00005           # trivial: z 0.17 with the floor, inf without
        f.loc[self.day, 'ETH/USD'] = BASE + 0.0012            # material: z 4 with the floor
        trig = funding_triggers(f, 30, 2.0, BASE)
        self.assertEqual(trig.loc[self.day, 'BTC/USD'], 0.0)
        self.assertEqual(trig.loc[self.day, 'ETH/USD'], -1.0)
        self.assertAlmostEqual(funding_zscore(f, 30, BASE).loc[self.day, 'ETH/USD'], 4.0)

    def test_zscore_compares_day_t_with_the_days_before_it(self):
        z = funding_zscore(self.f, 30, BASE)
        pos = 150
        window = self.f['BTC/USD'].iloc[pos - 30:pos]
        expect = (self.f['BTC/USD'].iloc[pos] - window.mean()) / max(window.std(), BASE)
        self.assertAlmostEqual(z['BTC/USD'].iloc[pos], expect)
        self.assertTrue(z.iloc[:30].isna().all().all(), 'no z-score before lookback days of history')

    def test_a_new_trigger_restarts_the_clock_and_can_flip(self):
        pos = self.close.index.get_loc(self.day)
        self.f.iloc[pos, 0] = 0.006
        self.f.iloc[pos + 2, 0] = -0.006
        w = FN(_panel(self.close), funding=self.f, **{**KW, 'hold': 3})
        btc = w['BTC/USD']
        self.assertTrue((btc.iloc[pos:pos + 2] < 0).all())
        self.assertTrue((btc.iloc[pos + 2:pos + 5] > 0).all(), 'the flip holds its own three days')
        self.assertEqual(btc.iloc[pos + 5], 0.0)

    def test_hold_one_is_the_trigger_day_only(self):
        self.f.loc[self.day, 'BTC/USD'] = 0.006
        btc = FN(_panel(self.close), funding=self.f, **{**KW, 'hold': 1})['BTC/USD']
        self.assertEqual(int((btc != 0).sum()), 1)
        self.assertLess(btc.loc[self.day], 0)

    def test_inverse_vol_share_of_the_coins_with_a_signal(self):
        self.f.loc[self.day, ['BTC/USD', 'ETH/USD']] = [0.006, -0.006]
        w = FN(_panel(self.close), funding=self.f, **KW)
        rets = self.close.pct_change()
        iv = 1 / rets.rolling(20).std().loc[self.day]
        share = iv / iv.sum()
        self.assertAlmostEqual(w.loc[self.day, 'BTC/USD'], -share['BTC/USD'])
        self.assertAlmostEqual(w.loc[self.day, 'ETH/USD'], share['ETH/USD'])
        self.assertAlmostEqual(w.loc[self.day].abs().sum(), 1.0)

    def test_gross_never_exceeds_one_and_no_weight_without_a_price(self):
        close = _close(400, seed=2, cols=['BTC/USD', 'ETH/USD', 'SOL/USD'])
        close.iloc[:150, 2] = np.nan  # a late listing
        f = _noisy_funding(close.index, cols=list(close.columns), sd=0.002, seed=4)  # wild: many triggers
        f.iloc[:150, 2] = np.nan
        w = FN(_panel(close), funding=f, **{**KW, 'z_entry': 1.0})
        self.assertTrue((w != 0).any().any())
        self.assertLessEqual(float(w.abs().sum(axis=1).max()), 1.0 + 1e-12)
        self.assertTrue((w.iloc[:150, 2] == 0).all())
        self.assertTrue((w.iloc[150:180, 2] == 0).all(), 'no position before lookback days of funding')


class NoLookAhead(unittest.TestCase):
    def setUp(self):
        self.close = _close(400, seed=9)
        self.f = _noisy_funding(self.close.index, sd=0.002, seed=13)

    def test_truncated_inputs_give_the_same_past_targets(self):
        for kw in ({**KW, 'z_entry': 1.0}, {**KW, 'lookback': 90, 'z_entry': 1.5, 'hold': 10}):
            full = FN(_panel(self.close), funding=self.f, **kw)
            self.assertTrue((full != 0).any().any())
            for cut in (120, 233, 301, 377):
                part = FN({k: v.iloc[:cut] for k, v in _panel(self.close).items()}, funding=self.f.iloc[:cut], **kw)
                pd.testing.assert_frame_equal(full.iloc[:cut], part, obj=f'{kw} cut {cut}')

    def test_a_future_shock_never_changes_past_targets(self):
        base = FN(_panel(self.close), funding=self.f, **KW)
        close, f = self.close.copy(), self.f.copy()
        close.iloc[250:] *= 3.0
        f.iloc[250:] = 0.04  # every later day an extreme
        after = FN(_panel(close), funding=f, **KW)
        pd.testing.assert_frame_equal(base.iloc[:250], after.iloc[:250])
        self.assertFalse(after.iloc[250:].equals(base.iloc[250:]))

    def test_funding_beyond_the_price_rows_is_never_read(self):
        """develop hands the strategy prices up to the dev window's end; funding after it must not matter."""
        cut = 300
        prices = {k: v.iloc[:cut] for k, v in _panel(self.close).items()}
        later = self.f.copy()
        later.iloc[cut:] = -0.04
        pd.testing.assert_frame_equal(FN(prices, funding=self.f, **KW), FN(prices, funding=later, **KW))

    def test_default_reads_lab_data_funding_on_the_price_rows(self):
        calls = []

        def fake(symbol, refresh=False):
            calls.append(symbol)
            return self.f[symbol]

        with patch('lab.data.loaders.funding', side_effect=fake):
            w = FN(_panel(self.close), **KW)
        self.assertEqual(calls, COINS)
        pd.testing.assert_frame_equal(w, FN(_panel(self.close), funding=self.f, **KW))


class FundingCashflow(unittest.TestCase):
    def test_the_short_receives_the_funding_the_crowded_longs_pay(self):
        close = _close(200)
        f = _noisy_funding(close.index)
        day = close.index[120]
        f.loc[day:, 'BTC/USD'] = 0.006  # longs keep paying 0.6%/day after the trigger
        w = FN(_panel(close), funding=f, **KW)
        res = backtest.run(_panel(close), w, 'next_open', 0.0, 0.0, f)
        held = res.daily['funding'].loc[day + pd.Timedelta(days=1):day + pd.Timedelta(days=3)]
        self.assertTrue((held < 0).all(), 'a negative funding charge is income: net = gross - cost - funding')


if __name__ == '__main__':
    unittest.main()

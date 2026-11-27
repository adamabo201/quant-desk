"""spy-vrp-timing: the variance risk premium signal (known answers), its rule, no look-ahead, and the data check."""
import math
import unittest

import numpy as np
import pandas as pd

from lab.research import backtest, registry
from lab.strategies.library import EXECUTION, STRATEGIES
from lab.strategies.vrp import exposure, expanding_percentile, realised_variance, variance_risk_premium
from lab.research.studies import vrp_timing as study


def panel(closes, index):
    close = pd.DataFrame(closes, index=index)
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def zigzag(n, step=0.01, start=100.0):
    """Closes whose daily log return alternates +step, -step: every squared return is step**2."""
    logs = np.log(start) + step * (np.arange(n) % 2)
    return np.exp(logs)


def synthetic(n=700, seed=7):
    """A random SPY walk and a VIX that wanders around 15-35, on business days."""
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range('2000-01-03', periods=n)
    spy = 100 * np.exp(np.cumsum(rng.normal(0.0003, 0.012, n)))
    vix = 22 + 8 * np.sin(np.arange(n) / 40) + rng.normal(0, 1.5, n)
    return panel({'SPY': spy, '^VIX': vix}, idx)


class Signal(unittest.TestCase):
    def test_realised_variance_is_annualised_mean_squared_log_return(self):
        idx = pd.bdate_range('2020-01-01', periods=30)
        close = pd.Series(zigzag(30), index=idx)
        rv = realised_variance(close, 21)
        self.assertTrue(rv.iloc[:21].isna().all())  # needs 21 returns, i.e. 22 closes
        self.assertAlmostEqual(rv.iloc[21], 252 * 0.01 ** 2)
        self.assertAlmostEqual(rv.iloc[-1], 0.0252)

    def test_vrp_is_vix_squared_minus_realised_variance(self):
        idx = pd.bdate_range('2020-01-01', periods=30)
        close = pd.Series(zigzag(30), index=idx)
        vrp = variance_risk_premium(pd.Series(20.0, index=idx), close, 21)
        self.assertAlmostEqual(vrp.iloc[-1], 0.04 - 0.0252)  # (20/100)^2 - 252 * 1e-4
        calm = variance_risk_premium(pd.Series(10.0, index=idx), close, 21)
        self.assertLess(calm.iloc[-1], 0)  # realised 15.9% vol above an implied 10%: a negative premium

    def test_expanding_percentile_known_answer(self):
        x = pd.Series([np.nan, 1.0, 3.0, 2.0, np.nan, 5.0, 4.0])
        self.assertEqual(expanding_percentile(x, 1).round(6).tolist()[1:4], [1.0, 1.0, round(2 / 3, 6)])
        pct = expanding_percentile(x, 3)
        self.assertTrue(pct.iloc[:3].isna().all())  # fewer than 3 values so far
        self.assertTrue(math.isnan(pct.iloc[4]))  # no value that day
        self.assertEqual(pct.iloc[5], 1.0)
        self.assertAlmostEqual(pct.iloc[6], 0.8)  # 4 is the 4th of {1, 3, 2, 5, 4}

    def test_exposure_rules(self):
        pct = pd.Series([np.nan, 0.2, 0.5, 0.8])
        self.assertEqual(exposure(pct, 'switch', 'flat').tolist(), [0.0, 0.0, 1.0, 1.0])
        self.assertEqual(exposure(pct, 'switch', 'short').tolist(), [0.0, -1.0, 1.0, 1.0])
        self.assertEqual(exposure(pct, 'scale', 'flat').tolist(), [0.0, 0.2, 0.5, 0.8])
        np.testing.assert_allclose(exposure(pct, 'scale', 'short').to_numpy(), [0.0, -0.6, 0.0, 0.6])
        with self.assertRaises(ValueError):
            exposure(pct, 'band', 'flat')


class Strategy(unittest.TestCase):
    CONFIGS = registry.Experiment.load('spy-vrp-timing').configs()

    def test_high_premium_holds_and_low_premium_steps_aside(self):
        # SPY's realised variance is constant (zig-zag), so the premium moves with the VIX alone: 300 days at 20,
        # then the VIX drops to 12 (premium -> 0.0144 - 0.0252 < 0: the lowest seen) for 60 days.
        n = 360
        idx = pd.bdate_range('2001-01-01', periods=n)
        vix = np.r_[20 + 0.001 * np.arange(300), np.full(60, 12.0)]
        p = panel({'SPY': zigzag(n), '^VIX': vix}, idx)
        kw = dict(rv_window=21, smooth=1, threshold=0.5, min_history=100, rebalance=1)
        w = STRATEGIES['vrp_timing'](p, rule='switch', off='short', **kw)['SPY']
        self.assertTrue((w.iloc[:120] == 0).all())  # rank not ready: 21 returns + 100 values
        self.assertTrue((w.iloc[150:300] == 1).all())  # a rising premium is always at its expanding maximum
        self.assertTrue((w.iloc[305:] == -1).all())  # the drop is the lowest premium on record
        flat = STRATEGIES['vrp_timing'](p, rule='switch', off='flat', **kw)['SPY']
        self.assertTrue((flat.iloc[305:] == 0).all())
        scale = STRATEGIES['vrp_timing'](p, rule='scale', off='flat', **kw)['SPY']
        self.assertLess(scale.iloc[-1], 0.2)
        self.assertEqual(scale.iloc[299], 1.0)

    def test_only_the_asset_is_traded_and_gross_is_at_most_one(self):
        p = synthetic()
        for config in self.CONFIGS:
            w = STRATEGIES['vrp_timing'](p, **config)
            self.assertEqual(list(w.columns), ['SPY'], config)
            self.assertLessEqual(w.abs().max().max(), 1 + 1e-12, config)
            self.assertFalse(w.isna().any().any(), config)
            if config['off'] == 'flat':
                self.assertGreaterEqual(w.min().min(), 0, config)
            first = study.warmup_rows(config) - 1  # the first row with a percentile
            self.assertTrue((w.iloc[:first] == 0).all().all(), f'{config}: traded before the signal was ready')

    def test_no_lookahead_truncation_and_future_perturbation(self):
        p = synthetic()
        cut = 520
        for config in self.CONFIGS:
            full = STRATEGIES['vrp_timing'](p, **config)
            part = STRATEGIES['vrp_timing']({k: v.iloc[:cut] for k, v in p.items()}, **config)
            pd.testing.assert_frame_equal(full.iloc[:cut], part, obj=str(config))
            shocked = {k: v.copy() for k, v in p.items()}
            for k in ('open', 'high', 'low', 'close'):
                shocked[k].iloc[cut:, :] *= 1.7  # a future crash in SPY and spike in VIX
            moved = STRATEGIES['vrp_timing'](shocked, **config)
            pd.testing.assert_frame_equal(full.iloc[:cut], moved.iloc[:cut], obj=str(config))

    def test_rebalance_holds_targets_between_decision_rows(self):
        p = synthetic()
        w = STRATEGIES['vrp_timing'](p, rule='scale', off='flat', rebalance=21)['SPY']
        changes = w.diff().fillna(0).to_numpy().nonzero()[0]
        self.assertTrue(len(changes) > 5)
        self.assertTrue(all(i % 21 == 0 for i in changes))

    def test_executes_at_the_next_open(self):
        self.assertEqual(EXECUTION['vrp_timing'], 'next_open')
        idx = pd.bdate_range('2020-01-01', periods=5)
        close = pd.DataFrame({'SPY': [100.0, 101.0, 102.0, 103.0, 104.0]}, index=idx)
        opens = close - 0.5
        p = {'open': opens, 'high': close, 'low': opens, 'close': close, 'volume': close * 0 + 1}
        target = pd.DataFrame({'SPY': [0.0, 1.0, 1.0, 1.0, 1.0]}, index=idx)  # decided on day 1's close
        d = backtest.run(p, target, EXECUTION['vrp_timing'], 0).daily
        self.assertEqual(d.index[0], idx[2])  # first traded at day 2's open, not day 1's close
        self.assertAlmostEqual(d.loc[idx[2], 'gross'], 102.0 / 101.5 - 1)  # day 2's intraday leg only


class Experiment(unittest.TestCase):
    def test_spec_is_registered_preregistered_and_not_live(self):
        exp = registry.Experiment.load('spy-vrp-timing')
        self.assertEqual(exp.strategy, 'vrp_timing')
        self.assertIn('vrp_timing', STRATEGIES)
        self.assertEqual(len(exp.configs()), 8)
        self.assertFalse(exp.live)
        self.assertEqual((exp.universe, exp.signal_symbols, exp.benchmark), (['SPY'], ['^VIX'], 'SPY'))
        self.assertEqual(exp.holdout, ('2018-01-01', None))
        self.assertGreater(exp.stress_cost_bps, exp.cost_bps)
        self.assertIn('Bollerslev, Tauchen & Zhou 2009', exp.hypothesis)
        self.assertEqual(study.warmup_rows(exp.fixed), 277)


class DataCheck(unittest.TestCase):
    def setUp(self):
        self.days = pd.bdate_range('2000-01-03', periods=400)
        self.spy = pd.Series(100.0, index=self.days)
        self.vix = pd.Series(np.linspace(15, 25, 400), index=self.days)
        self.dev, self.hold = ('2000-06-01', '2000-12-29'), ('2001-01-01', None)

    def test_clean_series_are_usable(self):
        out = study.check(self.vix, self.spy, self.vix.round(2), self.dev, self.hold, warmup=50)
        self.assertTrue(out['usable'])
        self.assertEqual(out['windows']['dev']['coverage'], 1.0)
        self.assertEqual(out['windows']['dev']['agreement'], 1.0)
        self.assertNotIn('agreement', out['windows']['holdout'])  # holdout levels are never compared

    def test_a_long_gap_a_late_warmup_or_a_disagreeing_source_fails(self):
        gappy = self.vix.drop(self.days[300:305])  # five holdout days missing in a row
        self.assertFalse(study.check(gappy, self.spy, self.vix, self.dev, self.hold, warmup=50)['usable'])
        self.assertFalse(study.check(self.vix, self.spy, self.vix, self.dev, self.hold, warmup=200)['usable'])
        off = self.vix.copy()
        off.loc['2000-07-03':'2000-07-31'] += 0.5
        out = study.check(self.vix, self.spy, off, self.dev, self.hold, warmup=50)
        self.assertFalse(out['usable'])
        self.assertLess(out['windows']['dev']['agreement'], 0.99)


if __name__ == '__main__':
    unittest.main()

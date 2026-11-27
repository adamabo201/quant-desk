"""tsmom_turning_ls (momentum-turning-points): no look-ahead, state logic, learned speed."""
import unittest

import numpy as np
import pandas as pd

from lab.research import registry
from lab.strategies.library import EXECUTION, STRATEGIES
from lab.strategies.ls import _learned_sign


def _panel(close):
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def _random_close(n=800, seed=11):
    idx = pd.bdate_range('2012-01-02', periods=n)
    rng = np.random.default_rng(seed)
    close = pd.DataFrame(100 * np.cumprod(1 + rng.normal(0.0002, 0.012, (n, 4)), axis=0), idx, list('ABCD'))
    close.iloc[:300, 0] = np.nan  # a late listing
    return close


class TurningPoints(unittest.TestCase):
    def test_registered_next_open(self):
        self.assertEqual(EXECUTION['tsmom_turning_ls'], 'next_open')

    def test_uses_only_past_prices_both_rules(self):
        close = _random_close()
        p = _panel(close)
        for rule in ('static', 'dynamic'):
            kw = {'rule': rule, 'rebalance': 5, 'min_obs': 50}
            full = STRATEGIES['tsmom_turning_ls'](p, **kw)
            for cut in (420, 560, 700):
                part = STRATEGIES['tsmom_turning_ls']({k: v.iloc[:cut] for k, v in p.items()}, **kw)
                pd.testing.assert_frame_equal(full.iloc[:cut], part, obj=f'{rule} cut {cut}')
            self.assertLessEqual(full.abs().sum(axis=1).max(), 1 + 1e-9, rule)
            self.assertLess(full.min().min(), 0, f'{rule} never shorts')
            self.assertTrue((full.iloc[:552, 0] == 0).all(), f'{rule} traded A before 252 days of history')

    def test_future_prices_never_change_todays_learned_sign(self):
        close = _random_close()
        state = close.notna() & (close.pct_change(fill_method=None) > 0)
        base = _learned_sign(close, state, 21, 63, 50)
        shocked = close.copy()
        shocked.iloc[600:] *= 3.0  # a jump at row 600 can only be seen from row 600 on
        after = _learned_sign(shocked, state, 21, 63, 50)
        pd.testing.assert_series_equal(base.iloc[:600], after.iloc[:600])

    def test_static_is_flat_when_slow_and_fast_disagree(self):
        idx = pd.bdate_range('2015-01-01', periods=400)
        up = np.linspace(100, 200, 400)
        dip = up.copy()
        dip[-15:] = dip[-16] * np.linspace(0.99, 0.9, 15)  # a 12-month uptrend with a 1-month fall: correction
        close = pd.DataFrame({'UP': up, 'DIP': dip}, idx)
        w = STRATEGIES['tsmom_turning_ls'](_panel(close), rule='static', rebalance=1, vol_window=20)
        self.assertGreater(w['UP'].iloc[-1], 0)  # bull: long
        self.assertEqual(w['DIP'].iloc[-1], 0)   # correction: intermediate speed = flat

    def test_dynamic_follows_the_learned_side_in_a_correction(self):
        """Corrections that kept falling teach the rule to go with the fast (short) side; the
        position switches only once enough closed forward windows exist."""
        idx = pd.bdate_range('2010-01-01', periods=600)
        close = pd.DataFrame({'A': np.linspace(100, 160, 600), 'B': np.linspace(100, 150, 600)}, idx)
        corr = pd.DataFrame(False, idx, close.columns)
        corr.iloc[300:320] = True  # 40 pooled correction days, followed by falls
        close.iloc[300:, :] = close.iloc[300:, :].mul(np.linspace(1, 0.5, 300), axis=0)
        learned = _learned_sign(close, corr, horizon=21, vol_window=20, min_obs=40)
        self.assertTrue((learned.iloc[:340] == 0).all())  # the 40th observation's window closes at row 340
        self.assertEqual(learned.iloc[340], -1.0)
        self.assertTrue((_learned_sign(close, corr, 21, 20, 41) == 0).all())  # never enough observations

    def test_unknown_rule_is_refused(self):
        with self.assertRaises(ValueError):
            STRATEGIES['tsmom_turning_ls'](_panel(_random_close(300)), rule='fast')

    def test_experiment_spec_loads_and_runs_its_grid(self):
        exp = registry.Experiment.load('momentum-turning-points')
        self.assertEqual(exp.strategy, 'tsmom_turning_ls')
        self.assertEqual(len(exp.configs()), 4)
        p = _panel(_random_close(400))
        for config in exp.configs():
            STRATEGIES[exp.strategy](p, **config)


if __name__ == '__main__':
    unittest.main()

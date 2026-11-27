"""QA: the CPCV and allocator studies never hand a post-dev price to a backtest, and skfolio purges both sides.

The study tests cover the scoring; these pin the data cut that keeps both studies on the development window
(cpcv_gate.dev_returns, allocators.sleeve_returns) and the purge before a test fold, which the split test in
test_cpcv_allocators.py does not check (it checks the purge + embargo after one).
"""
import importlib.util
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pandas as pd

from lab.research import registry
from lab.research.studies import allocators, cpcv_gate

HAS_SKFOLIO = importlib.util.find_spec('skfolio') is not None
DEV = ('2016-01-04', '2017-12-29')


def fake_experiment(dev=DEV, configs=({'k': 1.0}, {'k': 2.0}), stress=8.0):
    idx = pd.bdate_range('2015-01-01', '2019-12-31')  # two years of rows after the dev end: a holdout
    close = pd.DataFrame({'A': np.linspace(100, 300, len(idx))}, index=idx)
    prices = {'open': close.copy(), 'close': close}
    return SimpleNamespace(dev=dev, prices=lambda: prices, configs=lambda: list(configs), stress_cost_bps=stress)


class SpySimulate:
    """Stands in for registry.simulate and records the last price row and the cost each call received."""

    def __init__(self):
        self.calls = []

    def __call__(self, exp, prices, config, cost_bps):
        self.calls.append({'last_row': prices['close'].index.max(), 'cost': cost_bps, 'config': dict(config)})
        return SimpleNamespace(net=prices['close']['A'].pct_change().fillna(0.0) * config['k'])


class CpcvDevReturns(unittest.TestCase):
    def test_every_configuration_is_backtested_on_prices_cut_at_the_dev_end_at_the_stressed_cost(self):
        exp, spy = fake_experiment(), SpySimulate()
        with mock.patch.object(registry.Experiment, 'load', return_value=exp), \
                mock.patch.object(registry, 'simulate', side_effect=spy):
            R, configs = cpcv_gate.dev_returns('any')
        self.assertEqual(len(spy.calls), 2)
        for call in spy.calls:
            self.assertLessEqual(call['last_row'], pd.Timestamp(DEV[1]))  # no holdout row reaches the backtest
            self.assertEqual(call['cost'], 8.0)
        self.assertEqual(configs, [{'k': 1.0}, {'k': 2.0}])
        self.assertEqual(list(R.columns), [0, 1])
        self.assertGreaterEqual(R.index.min(), pd.Timestamp(DEV[0]))
        self.assertLessEqual(R.index.max(), pd.Timestamp(DEV[1]))


class AllocatorSleeveReturns(unittest.TestCase):
    def test_the_selected_configuration_runs_on_prices_cut_at_the_dev_end_and_is_sliced_to_the_window(self):
        exp, spy = fake_experiment(), SpySimulate()
        with mock.patch.object(registry.Experiment, 'load', return_value=exp), \
                mock.patch.object(registry, 'load_state', return_value={'selected': {'k': 2.0}}), \
                mock.patch.object(registry, 'simulate', side_effect=spy):
            r = allocators.sleeve_returns('any', ('2016-06-01', '2017-06-30'))
        self.assertEqual(len(spy.calls), 1)
        self.assertEqual(spy.calls[0]['config'], {'k': 2.0})  # the dev-selected configuration, not a new pick
        self.assertEqual(spy.calls[0]['cost'], 8.0)
        self.assertLessEqual(spy.calls[0]['last_row'], pd.Timestamp(DEV[1]))
        self.assertGreaterEqual(r.index.min(), pd.Timestamp('2016-06-01'))
        self.assertLessEqual(r.index.max(), pd.Timestamp('2017-06-30'))

    def test_a_window_outside_the_dev_window_is_refused(self):
        exp = fake_experiment()
        with mock.patch.object(registry.Experiment, 'load', return_value=exp), \
                mock.patch.object(registry, 'load_state', return_value={'selected': {'k': 1.0}}), \
                mock.patch.object(registry, 'simulate', side_effect=AssertionError('must not simulate')):
            for window in (('2016-06-01', '2018-06-30'), ('2015-06-01', '2017-06-30')):
                with self.assertRaises(SystemExit, msg=window):
                    allocators.sleeve_returns('any', window)

    def test_no_selected_configuration_is_refused(self):
        with mock.patch.object(registry.Experiment, 'load', return_value=fake_experiment()), \
                mock.patch.object(registry, 'load_state', return_value={}):
            with self.assertRaises(SystemExit):
                allocators.sleeve_returns('any', ('2016-06-01', '2017-06-30'))


class SkfolioPurge(unittest.TestCase):
    @unittest.skipUnless(HAS_SKFOLIO, 'skfolio is a research-only dependency (requirements-research.txt)')
    def test_purge_removes_rows_before_a_test_block_and_purge_plus_embargo_after_it(self):
        n, purge, embargo = 1000, 5, 21
        splits, _, _ = cpcv_gate.make_splits(n, 10, 2, purge, embargo)
        checked = 0
        for train, tests in splits:
            test_rows = set(np.concatenate(tests).tolist())
            train_rows = set(train.tolist())
            self.assertFalse(train_rows & test_rows)
            starts = sorted(int(t.min()) for t in tests)
            ends = sorted(int(t.max()) for t in tests)
            for lo in starts:
                if lo == 0 or (lo - 1) in test_rows:
                    continue  # the first fold, or a test block continuing from the previous fold
                self.assertFalse(set(range(lo - purge, lo)) & train_rows, (lo, 'purge before'))
                self.assertIn(lo - purge - 1, train_rows)
                checked += 1
            for hi in ends:
                if hi == n - 1 or (hi + 1) in test_rows:
                    continue
                self.assertFalse(set(range(hi + 1, hi + 1 + purge + embargo)) & train_rows, (hi, 'purge+embargo after'))
                self.assertIn(hi + 1 + purge + embargo, train_rows)
        self.assertGreater(checked, 0)


if __name__ == '__main__':
    unittest.main()

"""The row 46 year split books the trial and BTC per calendar year over dev only. Offline, synthetic."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

import pandas as pd

from lab.research.studies import stablecoin_supply_years as study


class Years(unittest.TestCase):
    def test_years_and_weights(self):
        days = pd.date_range('2015-12-30', '2017-01-03', freq='D')
        close = pd.DataFrame({'BTC/USD': 100.0}, index=days)
        close.loc['2016-06-01':, 'BTC/USD'] = 110.0
        net = pd.Series(0.0, index=days)
        net.loc['2016-03-01'] = 0.5
        weights = pd.DataFrame({'BTC/USD': 1.0}, index=days)
        exp = SimpleNamespace(dev=('2016-01-01', '2016-12-31'), benchmark='BTC/USD', stress_cost_bps=40)
        result = SimpleNamespace(net=net, weights=weights)
        with mock.patch.object(study.registry, 'load_state', return_value={'selected': {'window': 28}}), \
                mock.patch.object(study.registry, 'simulate', return_value=result):
            out = study.study(exp, {'close': close})
        self.assertEqual(list(out['years']), ['2016'])
        self.assertEqual(out['years']['2016'], {'rule': 0.5, 'btc': 0.1, 'in_btc': 1.0})


if __name__ == '__main__':
    unittest.main()

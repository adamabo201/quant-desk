"""fx-carry-etf-ls (#1008): the FRED loader, the publication lag, the ranking and no lookahead."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from lab.research import registry
from lab.data import loaders as data
from lab.strategies.library import STRATEGIES
from lab.strategies.ls import lagged_rate

ASSETS = ['FXA', 'FXB', 'FXC', 'FXE', 'FXF', 'FXY']
RATES = {a: f'R_{a}' for a in ASSETS}


def monthly(level: float, start='2005-01-01', end='2012-12-01') -> pd.Series:
    idx = pd.date_range(start, end, freq='MS')
    return pd.Series(level, index=idx, dtype=float)


def panel(close: pd.DataFrame) -> dict:
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


class LaggedRate(unittest.TestCase):
    def test_a_month_is_used_only_from_two_months_later(self):
        values = pd.Series([1.0, 2.0, 3.0], index=pd.to_datetime(['2010-01-01', '2010-02-01', '2010-03-01']))
        idx = pd.bdate_range('2010-02-25', '2010-05-10')
        got = lagged_rate(values, idx, 2, 12)
        self.assertTrue(got.loc[:'2010-02-26'].isna().all())  # January's value is not published until March
        self.assertEqual(got.loc['2010-03-01'], 1.0)
        self.assertEqual(got.loc['2010-03-31'], 1.0)
        self.assertEqual(got.loc['2010-04-01'], 2.0)
        self.assertEqual(got.loc['2010-05-03'], 3.0)

    def test_a_stale_series_drops_out(self):
        values = pd.Series([1.0], index=pd.to_datetime(['2010-01-01']))
        idx = pd.bdate_range('2010-12-01', '2011-02-28')
        got = lagged_rate(values, idx, 2, 12)
        self.assertEqual(got.loc['2010-12-31'], 1.0)
        self.assertTrue(got.loc['2011-01-03':].isna().all())  # observed more than 12 months before the day


class FxCarry(unittest.TestCase):
    def setUp(self):
        self.idx = pd.bdate_range('2007-01-01', periods=900)
        rng = np.random.default_rng(3)
        self.close = pd.DataFrame(100 * np.cumprod(1 + rng.normal(0, 0.006, (900, 7)), axis=0), self.idx,
                                  ASSETS + ['SPY'])
        # AUD 6%, GBP 5%, CAD 4%, USD 3%, EUR 2%, CHF 1%, JPY 0%
        self.levels = {'R_FXA': 6.0, 'R_FXB': 5.0, 'R_FXC': 4.0, 'R_FXE': 2.0, 'R_FXF': 1.0, 'R_FXY': 0.0,
                       'R_USD': 3.0}

    def carry(self, close=None, levels=None, **kw):
        levels = levels or self.levels
        series = {k: monthly(v) if not isinstance(v, pd.Series) else v for k, v in levels.items()}
        args = {'assets': ASSETS, 'rates': RATES, 'usd_rate': 'R_USD', 'rebalance': 1, 'rate_loader': series.get}
        args.update(kw)
        return STRATEGIES['fx_carry_ls'](panel(self.close if close is None else close), **args)

    def test_long_the_high_yielders_short_the_low_and_usd_is_cash(self):
        w = self.carry(k=2).iloc[-1]
        self.assertEqual(w.to_dict(), {'FXA': 0.25, 'FXB': 0.25, 'FXC': 0.0, 'FXE': 0.0, 'FXF': -0.25,
                                       'FXY': -0.25})
        w = self.carry(k=1).iloc[-1]
        self.assertEqual(w.to_dict(), {'FXA': 0.5, 'FXB': 0.0, 'FXC': 0.0, 'FXE': 0.0, 'FXF': 0.0, 'FXY': -0.5})

    def test_a_usd_slot_in_a_leg_stays_cash(self):
        levels = dict(self.levels, R_USD=7.0)  # USD the highest yielder: the long leg keeps only AUD and GBP's slot
        w = self.carry(levels=levels, k=2).iloc[-1]
        self.assertEqual(w.to_dict(), {'FXA': 0.25, 'FXB': 0.0, 'FXC': 0.0, 'FXE': 0.0, 'FXF': -0.25, 'FXY': -0.25})
        self.assertLessEqual(self.carry(levels=levels, k=3).abs().sum(axis=1).max(), 1 + 1e-12)
        self.assertNotIn('USD', w.index)

    def test_flat_until_enough_currencies_are_ranked_and_a_fund_counts_once_listed(self):
        close = self.close.copy()
        close.iloc[:400, close.columns.get_loc('FXY')] = np.nan  # FXY lists late
        w = self.carry(close=close, k=3)
        self.assertTrue((w['FXY'].iloc[:400] == 0).all())
        self.assertLess(w['FXF'].iloc[399], 0)  # CHF is the bottom-3 slot JPY takes once FXY lists
        self.assertLess(w['FXY'].iloc[-1], 0)
        self.assertTrue((self.carry(k=4) == 0).all().all())  # 7 currencies < 2k: never trades
        late = {k: monthly(v, start='2007-06-01') for k, v in self.levels.items()}
        self.assertTrue((self.carry(levels=late, k=1).loc[:'2007-07-31'] == 0).all().all())  # no rate published yet

    def test_uses_only_the_past(self):
        noisy = {k: monthly(v) + np.sin(np.arange(96) * (i + 1)) for i, (k, v) in enumerate(self.levels.items())}
        noisy = {k: pd.Series(v.to_numpy(), index=monthly(0).index) for k, v in noisy.items()}
        full = self.carry(levels=noisy, k=2, rebalance=21)
        part = STRATEGIES['fx_carry_ls'](panel(self.close.iloc[:600]), assets=ASSETS, rates=RATES, usd_rate='R_USD',
                                         k=2, rebalance=21,
                                         rate_loader=lambda s: noisy[s].loc[:self.idx[599] - pd.DateOffset(months=2)])
        pd.testing.assert_frame_equal(full.iloc[:600], part)
        self.assertGreater(full.abs().sum().sum(), 0)


class FredLoader(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for name, value in (('CACHE', Path(self.tmp.name)), ('FRED_SNAPSHOTS', Path(self.tmp.name) / 'snap')):
            patcher = mock.patch.object(data, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_parse_drops_missing_values(self):
        s = data.parse_fred_csv('observation_date,X\n2020-01-01,1.5\n2020-02-01,.\n2020-03-01,-0.25\n')
        self.assertEqual(s.to_dict(), {pd.Timestamp('2020-01-01'): 1.5, pd.Timestamp('2020-03-01'): -0.25})

    def test_cached_and_served_stale_when_offline(self):
        body = b'observation_date,X\n2020-01-01,1.5\n'
        with mock.patch.object(data, '_get_bytes', return_value=body) as get:
            self.assertEqual(data.fred('X').tolist(), [1.5])
            self.assertEqual(data.fred('X').tolist(), [1.5])
            self.assertEqual(get.call_count, 1)
        with mock.patch.object(data, '_get_bytes', side_effect=OSError('offline')):
            self.assertEqual(data.fred('X', refresh=True).tolist(), [1.5])
            with self.assertRaises(OSError):
                data.fred('Y')


    def test_a_committed_snapshot_is_read_without_the_network(self):
        snap = data.FRED_SNAPSHOTS
        snap.mkdir(parents=True)
        (snap / 'X.csv').write_text('observation_date,X\n2020-01-01,2.5\n')
        with mock.patch.object(data, '_get_bytes', side_effect=AssertionError('no network')):
            self.assertEqual(data.fred('X').tolist(), [2.5])


class Spec(unittest.TestCase):
    def test_every_rate_series_has_a_committed_snapshot(self):
        exp = registry.Experiment.load('fx-carry-etf-ls')
        for series in [*exp.fixed['rates'].values(), exp.fixed['usd_rate']]:
            s = data.parse_fred_csv((data.FRED_SNAPSHOTS / f'{series}.csv').read_text())
            self.assertLessEqual(s.index[0], pd.Timestamp('2006-01-01'), series)
            self.assertGreaterEqual(s.index[-1], pd.Timestamp('2026-01-01'), series)

    def test_the_pre_registered_spec_loads_with_three_trials_and_a_pinned_holdout(self):
        exp = registry.Experiment.load('fx-carry-etf-ls')
        self.assertFalse(exp.live)
        self.assertFalse(getattr(exp, 'refused', None))
        self.assertEqual(len(exp.configs()), 3)
        self.assertEqual(list(exp.holdout), ['2018-01-01', '2026-09-30'])
        self.assertEqual(set(exp.fixed['rates']), set(exp.universe))


if __name__ == '__main__':
    unittest.main()

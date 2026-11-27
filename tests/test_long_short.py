import unittest

import numpy as np
import pandas as pd

from lab.research import backtest, metrics, registry
from lab.strategies.library import STRATEGIES
from lab.strategies.ls import quantile_long_short


def panel(closes, index=None, opens=None):
    close = pd.DataFrame(closes, index=index if index is not None else pd.bdate_range('2020-01-06', periods=len(next(iter(closes.values())))))
    open_ = close if opens is None else pd.DataFrame(opens, index=close.index)
    return {'open': open_, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


class ShortBacktest(unittest.TestCase):
    def test_short_earns_minus_the_return_and_pays_borrow_per_calendar_day(self):
        idx = pd.to_datetime(['2020-01-09', '2020-01-10', '2020-01-13', '2020-01-14'])  # Thu, Fri, Mon, Tue
        p = panel({'A': [100.0, 100.0, 110.0, 110.0]}, idx)
        target = pd.DataFrame({'A': [-1.0, -1.0, -1.0, -1.0]}, index=idx)
        d = backtest.run(p, target, 'close', 0, borrow=0.0365).daily
        self.assertAlmostEqual(d.loc['2020-01-13', 'gross'], -0.10)
        self.assertAlmostEqual(d.loc['2020-01-13', 'borrow'], 0.0365 * 3 / 365)  # Fri -> Mon: three nights
        self.assertAlmostEqual(d.loc['2020-01-14', 'borrow'], 0.0365 / 365)
        self.assertEqual(d.loc['2020-01-09', 'borrow'], 0)  # sold short at that close, nothing held overnight yet
        self.assertAlmostEqual(d.loc['2020-01-13', 'net'], -0.10 - 0.0365 * 3 / 365)
        self.assertEqual(d['short'].iloc[1], 1.0)
        self.assertEqual(d['long'].sum(), 0.0)

    def test_longs_pay_no_borrow_and_flipping_sides_costs_two_units_of_turnover(self):
        p = panel({'A': [100.0] * 5})
        flip = pd.DataFrame({'A': [1.0, -1.0, -1.0, 1.0, 1.0]}, index=p['close'].index)
        d = backtest.run(p, flip, 'close', 10, borrow=0.05).daily
        self.assertEqual(d['turnover'].tolist(), [1.0, 2.0, 0.0, 2.0, 0.0])
        self.assertAlmostEqual(d['cost'].sum(), 5 * 10 / 1e4)
        self.assertEqual(d['borrow'].iloc[1], 0)  # the long held into day 1 pays nothing
        self.assertGreater(d['borrow'].iloc[2], 0)
        long_only = backtest.run(p, flip.clip(lower=0), 'close', 0, borrow=0.05).daily
        self.assertEqual(long_only['borrow'].sum(), 0)

    def test_long_and_short_books_are_reported_separately(self):
        p = panel({'A': [100.0, 110.0, 121.0], 'B': [100.0, 90.0, 99.0]})
        w = pd.DataFrame({'A': [0.5] * 3, 'B': [-0.5] * 3}, index=p['close'].index)
        d = backtest.run(p, w, 'close', 0).daily
        self.assertAlmostEqual(d['gross_long'].iloc[1], 0.05)
        self.assertAlmostEqual(d['gross_short'].iloc[1], 0.05)   # B fell 10%: the short earned
        self.assertAlmostEqual(d['gross_short'].iloc[2], -0.05)  # B rose 10%: the short lost
        self.assertAlmostEqual(d['gross'].iloc[1], d['gross_long'].iloc[1] + d['gross_short'].iloc[1])
        s = metrics.summary(d['net'].iloc[1:], d)  # day 0 only opens the book at its close
        self.assertAlmostEqual(s['avg_long'], 0.5)
        self.assertAlmostEqual(s['avg_short'], 0.5)
        self.assertIn('borrow_drag_per_year', s)

    def test_perp_funding_is_paid_by_longs_and_earned_by_shorts(self):
        idx = pd.date_range('2021-01-01', periods=3, freq='D')
        p = panel({'A': [1.0] * 3, 'B': [1.0] * 3}, idx)
        w = pd.DataFrame({'A': [1.0] * 3, 'B': [-1.0] * 3}, index=idx) * 0.5
        rate = pd.DataFrame({'A': [0.001] * 3, 'B': [0.001] * 3}, index=idx)
        d = backtest.run(p, w, 'close', 0, funding=rate).daily
        self.assertAlmostEqual(d['funding'].iloc[1], 0.0)  # +0.5 pays what -0.5 earns
        short_only = {k: v[['B']] for k, v in p.items()}
        d = backtest.run(short_only, w[['B']] * 2, 'close', 0, funding=rate[['B']]).daily
        self.assertAlmostEqual(d['funding'].iloc[1], -0.001)
        self.assertAlmostEqual(d['net'].iloc[1], 0.001)


class ShortRegistry(unittest.TestCase):
    def exp(self, universe, strategy='sma_trend_ls', **kw):
        return registry.Experiment(name='t', hypothesis='', strategy=strategy, universe=universe, benchmark=universe[0],
                                   dev=('2020-01-01', '2020-12-31'), holdout=('2021-01-01', None), **kw)

    def test_default_borrow_is_stressed_by_security_type(self):
        rates = self.exp(['SPY', 'AAPL']).borrow_rates()
        self.assertEqual((rates['SPY'], rates['AAPL']), (registry.BORROW['etf'], registry.BORROW['stock']))
        rates = self.exp(['IBIT', 'ETHA'], borrow={'default': 0.05, 'ETHA': 0.08}).borrow_rates()
        self.assertEqual((rates['IBIT'], rates['ETHA']), (0.05, 0.08))

    def test_spot_crypto_cannot_be_shorted_but_perps_can(self):
        idx = pd.date_range('2020-01-01', periods=300, freq='D')
        falling = panel({'BTC/USD': np.linspace(100, 50, 300)}, idx)
        with self.assertRaises(ValueError):
            registry.simulate(self.exp(['BTC/USD']), falling, {'window': 20}, 10)
        exp = self.exp(['BTC/USD'], instrument='perp')
        exp.funding = lambda index: pd.DataFrame({'BTC/USD': 0.0003}, index=index)
        r = registry.simulate(exp, falling, {'window': 20}, 10)
        self.assertLess(r.weights['BTC/USD'].iloc[-1], 0)
        self.assertGreater(r.daily['funding'].sum() * -1, 0)  # the short earned funding

    def test_proxy_splice_meets_the_first_real_close(self):
        idx = pd.bdate_range('2023-12-25', periods=10)
        btc = pd.Series(np.linspace(40000, 49000, 10), idx)
        etf = pd.Series([np.nan] * 5 + list(np.linspace(25, 29, 5)), idx)
        prices = {f: pd.DataFrame({'IBIT': etf, 'BTC/USD': btc}) for f in ('open', 'high', 'low', 'close', 'volume')}
        out = registry.splice_proxies(prices, {'IBIT': 'BTC/USD'})
        close = out['close']['IBIT']
        self.assertEqual(close.iloc[5], 25)
        np.testing.assert_allclose(close.iloc[:5].to_numpy(), btc.iloc[:5].to_numpy() * 25 / btc.iloc[5])
        self.assertTrue((out['open']['IBIT'].iloc[:5] == close.iloc[:5]).all())  # a proxy day fills at its close
        self.assertTrue(np.isnan(prices['close']['IBIT'].iloc[0]))  # the input panel is untouched


class MixedCalendar(unittest.TestCase):
    def test_crypto_and_etf_panel_keeps_exchange_days_only(self):
        from unittest.mock import patch
        from lab.data import loaders as data
        days = pd.date_range('2024-01-01', '2024-01-14', freq='D')
        frames = {'BTC/USD': pd.DataFrame({f: np.arange(14.0) + 1 for f in ('open', 'high', 'low', 'close', 'volume')}, days),
                  'IBIT': pd.DataFrame({f: np.arange(10.0) + 1 for f in ('open', 'high', 'low', 'close', 'volume')},
                                       pd.bdate_range('2024-01-01', '2024-01-12'))}
        with patch.object(data, 'bars', lambda s, refresh=False: frames[s]):
            p = data.panel(['BTC/USD', 'IBIT'])
        self.assertTrue((p['close'].index.dayofweek < 5).all())  # no flat weekend ETF rows
        self.assertEqual(p['close'].loc['2024-01-08', 'BTC/USD'], 8.0)  # Monday's UTC close (weekend moves land here)


class LongShortStrategies(unittest.TestCase):
    def test_quantile_book_is_dollar_neutral_and_sides_never_overlap(self):
        score = pd.DataFrame([[1, 2, 3, 4, 5, np.nan], [np.nan, 1, np.nan, np.nan, np.nan, 2]], columns=list('abcdef'), dtype=float)
        w = quantile_long_short(score, 0.2)
        self.assertEqual(w.iloc[0].to_dict(), {'a': -0.5, 'b': 0.0, 'c': 0.0, 'd': 0.0, 'e': 0.5, 'f': 0.0})
        self.assertAlmostEqual(w.iloc[1].abs().sum(), 1.0)
        self.assertEqual((w.iloc[1]['f'], w.iloc[1]['b']), (0.5, -0.5))
        self.assertEqual(quantile_long_short(score.iloc[:, :1], 0.2).abs().sum().sum(), 0)  # one name: no book
        self.assertEqual(quantile_long_short(score, 0.2, long_only=True).iloc[0]['e'], 1.0)

    def test_sma_trend_ls_goes_short_below_the_average(self):
        idx = pd.bdate_range('2020-01-01', periods=120)
        p = panel({'UP': np.linspace(50, 100, 120), 'DOWN': np.linspace(100, 50, 120)}, idx)
        w = STRATEGIES['sma_trend_ls'](p, window=20, rebalance=1, band=0.0)
        self.assertEqual(w.iloc[-1].to_dict(), {'UP': 0.5, 'DOWN': -0.5})
        self.assertEqual(STRATEGIES['sma_trend_ls'](p, window=20, rebalance=1, band=0.0, long_only=True).iloc[-1]['DOWN'], 0)

    def test_signals_use_only_past_prices_and_respect_gross_limits(self):
        idx = pd.bdate_range('2015-01-01', periods=700)
        rng = np.random.default_rng(3)
        names = [f'S{i}' for i in range(12)]
        close = pd.DataFrame(100 * np.cumprod(1 + rng.normal(0.0003, 0.02, (700, 12)), axis=0), idx, names)
        close.iloc[:300, 0] = np.nan  # a late listing
        p = {'open': close, 'high': close * 1.01, 'low': close * 0.99, 'close': close, 'volume': close * 0 + 1}
        cases = {'tsmom_ls': {}, 'sma_trend_ls': {}, 'xs_momentum_ls': {'quantile': 0.25},
                 'high52_ls': {'quantile': 0.25}, 'st_reversal_ls': {'quantile': 0.25}, 'sector_rs_ls': {'top': 3},
                 'crypto_trend_ls': {'lookback': 40, 'rebalance': 5}}
        cut = 550
        for name, kw in cases.items():
            full = STRATEGIES[name](p, **kw)
            part = STRATEGIES[name]({k: v.iloc[:cut] for k, v in p.items()}, **kw)
            pd.testing.assert_frame_equal(full.iloc[:cut], part, obj=name)
            self.assertLessEqual(full.abs().sum(axis=1).max(), 1 + 1e-9, name)
            self.assertLess(full.min().min(), 0, f'{name} never shorts')
            self.assertTrue((full.iloc[:300, 0] == 0).all(), f'{name} traded a symbol before it listed')

    def test_new_cross_asset_strategies_use_only_past_prices(self):
        idx = pd.bdate_range('2015-01-01', periods=700)
        rng = np.random.default_rng(5)
        names = ['A', 'B', 'C', 'D', 'SIG', 'BENCH']
        close = pd.DataFrame(100 * np.cumprod(1 + rng.normal(0.0002, 0.015, (700, 6)), axis=0), idx, names)
        close['^VIX'] = 15 + 5 * np.sin(np.arange(700) / 30)
        close['^VIX3M'] = 17.0
        close.iloc[:300, 0] = np.nan  # a late listing
        p = {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}
        assets = ['A', 'B', 'C', 'D']
        cases = {'trend_carry_ls': {'assets': assets, 'carry': True, 'pairs': {'A': 'SIG'}, 'lookback': 126},
                 'trend_multi_ls': {'assets': assets, 'rebalance': 5},
                 'vix_regime_ls': {'assets': ['A', 'B'], 'off': 'short', 'smooth': 3}}
        for name, kw in cases.items():
            full = STRATEGIES[name](p, **kw)
            part = STRATEGIES[name]({k: v.iloc[:550] for k, v in p.items()}, **kw)
            pd.testing.assert_frame_equal(full.iloc[:550], part, obj=name)
            self.assertLessEqual(full.abs().sum(axis=1).max(), 1 + 1e-9, name)
            self.assertLess(full.min().min(), 0, f'{name} never shorts')
            self.assertTrue((full.iloc[:300]['A'] == 0).all(), f'{name} traded a symbol before it listed')
            self.assertFalse({'SIG', 'BENCH', '^VIX', '^VIX3M'} & set(full.columns), f'{name} trades a signal series')

    def test_carry_halves_or_cancels_the_trend_position(self):
        idx = pd.bdate_range('2020-01-01', periods=200)
        up = np.linspace(100, 150, 200)
        # USO rises but lags its 12-month sibling (contango, negative carry); GLD has no sibling.
        p = panel({'USO': up, 'USL': up * np.linspace(1, 1.2, 200), 'GLD': up}, idx)
        kw = {'assets': ['USO', 'GLD'], 'lookback': 60, 'rebalance': 1, 'vol_window': 20, 'pairs': {'USO': 'USL'}}
        plain = STRATEGIES['trend_carry_ls'](p, carry=False, **kw)
        tilted = STRATEGIES['trend_carry_ls'](p, carry=True, carry_window=20, **kw)
        self.assertGreater(plain['USO'].iloc[-1], 0)
        self.assertEqual(tilted['USO'].iloc[-1], 0)  # trend up, carry down: flat
        self.assertGreater(tilted['GLD'].iloc[-1], 0)  # no sibling: trend alone

    def test_vix_regime_holds_in_contango_and_shorts_in_backwardation(self):
        idx = pd.bdate_range('2020-01-01', periods=6)
        p = panel({'SPY': [100.0] * 6, 'QQQ': [200.0] * 6, '^VIX': [15, 15, 30, 30, np.nan, 15],
                   '^VIX3M': [20, 20, 25, 25, 25, 20]}, idx)
        w = STRATEGIES['vix_regime_ls'](p, off='short')
        self.assertEqual(w['SPY'].tolist(), [0.5, 0.5, -0.5, -0.5, -0.5, 0.5])  # a missing VIX close keeps the state
        self.assertEqual(STRATEGIES['vix_regime_ls'](p, off='flat')['QQQ'].tolist(), [0.5, 0.5, 0, 0, 0, 0.5])

    def test_crypto_trend_ls_maps_coin_signals_to_etfs(self):
        idx = pd.bdate_range('2020-01-01', periods=200)
        p = panel({'BTC/USD': np.linspace(100, 50, 200) * (1 + 0.01 * np.sin(np.arange(200))), 'IBIT': np.linspace(10, 5, 200)}, idx)
        w = STRATEGIES['crypto_trend_ls'](p, lookback=20, rebalance=1, signals={'IBIT': 'BTC/USD'})
        self.assertEqual(list(w.columns), ['IBIT'])
        self.assertLess(w['IBIT'].iloc[-1], 0)


if __name__ == '__main__':
    unittest.main()

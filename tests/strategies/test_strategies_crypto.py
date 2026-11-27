import unittest

import numpy as np
import pandas as pd

from lab.research import backtest
from lab.strategies.library import EXECUTION, STRATEGIES
from lab.strategies.crypto import crypto_risk_regime, crypto_trend_basket, crypto_xsmom

COINS = ['BTC/USD', 'ETH/USD', 'AAA/USD', 'BBB/USD', 'CCC/USD', 'NEW/USD']
LISTED = 300  # NEW/USD has no prices before this row


def panel(n=700, seed=1):
    rng = np.random.default_rng(seed)
    idx = pd.date_range('2020-01-01', periods=n, freq='D')
    rets = rng.normal(0.001, 0.04, (n, len(COINS)))
    close = pd.DataFrame(100 * np.cumprod(1 + rets, axis=0), idx, COINS)
    close.iloc[:LISTED, COINS.index('NEW/USD')] = np.nan
    return {'open': close.shift(1).fillna(close), 'close': close, 'high': close, 'low': close}


def cut(p, n):
    return {k: v.iloc[:n] for k, v in p.items()}


CASES = [
    (crypto_xsmom, dict(lookback=28, top=2, market_filter=True, market_sma=50, min_history=60)),
    (crypto_xsmom, dict(lookback=14, top=3, market_filter=False, min_history=60)),
    (crypto_trend_basket, dict(window=50, band=0.05, rebalance=7, min_history=60)),
    (crypto_risk_regime, dict(window=50, breadth_min=0.5, rebalance=7, min_history=60)),
]


class NoLookAhead(unittest.TestCase):
    def test_weights_depend_only_on_past_prices(self):
        p = panel()
        for fn, kw in CASES:
            full = fn(p, **kw)
            for n in (200, 333, 500):
                with self.subTest(fn=fn.__name__, n=n):
                    pd.testing.assert_frame_equal(full.iloc[:n], fn(cut(p, n), **kw))

    def test_changing_the_future_leaves_past_weights_unchanged(self):
        p = panel()
        shocked = {k: v.copy() for k, v in p.items()}
        for k in shocked:
            shocked[k].iloc[400:] *= np.linspace(0.2, 5, len(COINS))  # wildly different future
        for fn, kw in CASES:
            with self.subTest(fn=fn.__name__):
                a, b = fn(p, **kw), fn(shocked, **kw)
                pd.testing.assert_frame_equal(a.iloc[:400], b.iloc[:400])
                self.assertFalse(a.iloc[400:].equals(b.iloc[400:]))


class UnlistedCoins(unittest.TestCase):
    def test_unlisted_and_young_coins_get_zero_weight(self):
        p = panel()
        for fn, kw in CASES:
            w = fn(p, **kw)
            with self.subTest(fn=fn.__name__):
                # Nothing before listing, nothing until min_history days exist (plus up to
                # one rebalance period of holding the previous target).
                self.assertEqual(w['NEW/USD'].iloc[:LISTED + kw['min_history'] - 1].abs().sum(), 0)
                self.assertFalse(w.isna().any().any())

    def test_new_coin_can_enter_after_enough_history(self):
        p = panel()
        p['close'].iloc[LISTED + 100:, COINS.index('NEW/USD')] *= np.linspace(1, 50, len(p['close']) - LISTED - 100)
        w = crypto_xsmom(p, lookback=14, top=2, min_history=60)
        self.assertGreater(w['NEW/USD'].iloc[LISTED + 150:].max(), 0)

    def test_long_only_and_never_levered(self):
        p = panel()
        for fn, kw in CASES:
            w = fn(p, **kw)
            with self.subTest(fn=fn.__name__):
                self.assertGreaterEqual(w.min().min(), 0)
                self.assertLessEqual(w.sum(axis=1).max(), 1 + 1e-9)


class Behaviour(unittest.TestCase):
    def test_xsmom_holds_the_strongest_coins_equal_weight(self):
        idx = pd.date_range('2021-01-01', periods=120, freq='D')
        growth = {'BTC/USD': 1.000, 'ETH/USD': 1.010, 'AAA/USD': 1.005, 'BBB/USD': 0.995}
        close = pd.DataFrame({c: 100 * g ** np.arange(120) for c, g in growth.items()}, idx)
        w = crypto_xsmom({'close': close}, lookback=28, top=2, rebalance=1, min_history=30)
        self.assertEqual(w.iloc[-1].to_dict(), {'BTC/USD': 0.0, 'ETH/USD': 0.5, 'AAA/USD': 0.5, 'BBB/USD': 0.0})

    def test_market_filter_goes_to_cash_when_btc_falls(self):
        idx = pd.date_range('2021-01-01', periods=200, freq='D')
        close = pd.DataFrame({'BTC/USD': 100 * 0.99 ** np.arange(200),
                              'ETH/USD': 100 * 1.01 ** np.arange(200)}, idx)
        w = crypto_xsmom({'close': close}, lookback=14, top=1, rebalance=1, market_filter=True,
                         market_sma=50, min_history=30)
        self.assertEqual(w.iloc[60:].sum().sum(), 0)
        r = crypto_risk_regime({'close': close}, window=50, rebalance=1, min_history=30)
        self.assertEqual(r.iloc[60:].sum().sum(), 0)

    def test_risk_regime_holds_btc_when_breadth_is_narrow(self):
        idx = pd.date_range('2021-01-01', periods=200, freq='D')
        close = pd.DataFrame({'BTC/USD': 100 * 1.01 ** np.arange(200),
                              'ETH/USD': 100 * 0.99 ** np.arange(200),
                              'AAA/USD': 100 * 0.99 ** np.arange(200)}, idx)
        w = crypto_risk_regime({'close': close}, window=50, breadth_min=0.5, rebalance=1, min_history=30)
        self.assertEqual(w.iloc[-1].to_dict(), {'BTC/USD': 1.0, 'ETH/USD': 0.0, 'AAA/USD': 0.0})

    def test_trend_basket_leaves_downtrending_share_in_cash(self):
        idx = pd.date_range('2021-01-01', periods=200, freq='D')
        rng = np.random.default_rng(3)
        noise = rng.normal(0, 0.01, (200, 2))
        close = pd.DataFrame({'BTC/USD': 100 * np.cumprod(1.01 + noise[:, 0]),
                              'ETH/USD': 100 * np.cumprod(0.99 + noise[:, 1])}, idx)
        w = crypto_trend_basket({'close': close}, window=50, rebalance=1, min_history=30)
        self.assertEqual(w['ETH/USD'].iloc[-1], 0)
        self.assertTrue(0 < w['BTC/USD'].iloc[-1] < 1)

    def test_registered_and_backtestable(self):
        p = panel()
        for name in ('crypto_xsmom', 'crypto_trend_basket', 'crypto_risk_regime'):
            self.assertIn(name, STRATEGIES)
            res = backtest.run(p, STRATEGIES[name](p, min_history=60), EXECUTION[name], 30)
            self.assertTrue(np.isfinite(res.net).all())


if __name__ == '__main__':
    unittest.main()

"""RSI divergence (lab/strategies/divergence.py, #605/#606): known-answer divergences that must and must not fire,
the k-bar confirmation lag (no look-ahead), exits, the trend filter, the short side, and the two pre-registrations."""
import tomllib
import unittest

import numpy as np
import pandas as pd

from lab.research import backtest, registry
from lab.data import loaders as data
from lab.strategies.library import EXECUTION, STRATEGIES, _rsi
from lab.strategies.divergence import divergence_events, hold_positions, rsi_divergence

LOW_A, LOW_B = 79, 114  # the two swing lows of ``path``


def path(second_low=86.0):
    """A gentle rise (warm-up), a steep drop to swing low A = 87 at bar 79 (RSI deeply oversold), a bounce, a slow
    drift to swing low B at bar 114, then a steady rise. With ``second_low`` < 87, B is a lower low in price
    whose RSI is higher (the drift into it is gentle): a bullish regular divergence."""
    return np.concatenate([
        100 + 0.1 * np.arange(70),                # 0..69, swing high at 69
        np.linspace(105, 87, 10),                 # 70..79, swing low A
        np.linspace(87.7, 97, 15),                # 80..94, swing high at 94 (a lower high: no bearish event)
        np.linspace(96.4, second_low, 20),        # 95..114, swing low B
        second_low + 0.5 * np.arange(1, 47),      # 115..160
    ])


def series(x, start='2020-01-01'):
    return pd.Series(x, index=pd.bdate_range(start, periods=len(x)))


def prices(close: pd.DataFrame) -> dict:
    return {'open': close.shift(1).fillna(close), 'close': close, 'high': close, 'low': close}


def events(x, pivot=5, **kw):
    s = series(x)
    return divergence_events(s.to_numpy(), _rsi(s, 14).to_numpy(), pivot, **{'start': 60, **kw})


class KnownAnswers(unittest.TestCase):
    def test_the_constructed_path_is_a_lower_low_with_a_higher_rsi(self):
        x = path()
        rsi = _rsi(series(x), 14).to_numpy()
        self.assertLess(x[LOW_B], x[LOW_A])
        self.assertGreater(rsi[LOW_B], rsi[LOW_A] + 5)

    def test_a_bullish_divergence_fires_once_at_the_confirmation_bar(self):
        for k in (3, 5):
            with self.subTest(pivot=k):
                ev = events(path(), pivot=k)
                self.assertEqual(np.flatnonzero(ev).tolist(), [LOW_B + k])
                self.assertEqual(ev[LOW_B + k], 1)

    def test_a_higher_low_is_not_a_divergence(self):
        self.assertFalse(events(path(second_low=88.0)).any())

    def test_a_lower_low_whose_rsi_is_also_lower_is_not_a_divergence(self):
        s = series(path())
        rsi = _rsi(s, 14).to_numpy().copy()
        rsi[LOW_B] = rsi[LOW_A] - 1  # same prices, RSI confirms the new low instead of diverging
        self.assertFalse(divergence_events(s.to_numpy(), rsi, 5, start=60).any())

    def test_swings_outside_the_gap_window_do_not_pair(self):
        gap = LOW_B - LOW_A
        self.assertFalse(events(path(), max_gap=gap - 1).any())
        self.assertFalse(events(path(), min_gap=gap + 1).any())
        self.assertTrue(events(path(), min_gap=gap, max_gap=gap).any())

    def test_swings_inside_the_warm_up_are_ignored(self):
        self.assertFalse(events(path(), start=LOW_A + 1).any())

    def test_the_mirror_image_is_a_bearish_divergence(self):
        # RSI(200 - x) = 100 - RSI(x): lows become highs, a lower low a higher high, a higher RSI low a lower RSI high.
        ev = events(200 - path())
        self.assertEqual(np.flatnonzero(ev).tolist(), [LOW_B + 5])
        self.assertEqual(ev[LOW_B + 5], -1)

    def test_pivot_must_be_positive(self):
        with self.assertRaises(ValueError):
            divergence_events(np.arange(10.0), np.arange(10.0), 0)


class NoLookAhead(unittest.TestCase):
    def test_the_event_is_unknown_one_bar_before_confirmation(self):
        x = path()
        for k in (3, 5):
            with self.subTest(pivot=k):
                self.assertFalse(events(x[:LOW_B + k], pivot=k).any())   # closes up to LOW_B + k - 1
                self.assertTrue(events(x[:LOW_B + k + 1], pivot=k).any())

    def test_weights_on_truncated_data_equal_the_full_run(self):
        rng = np.random.default_rng(7)
        n = 900
        close = pd.DataFrame(100 * np.cumprod(1 + rng.normal(0.0005, 0.015, (n, 4)), axis=0),
                             index=pd.bdate_range('2010-01-01', periods=n), columns=list('ABCD'))
        close.iloc[:250, 3] = np.nan  # D lists later
        p = prices(close)
        for kw in (dict(pivot=3, max_hold=10), dict(pivot=5, max_hold=20, trend_window=200)):
            full = rsi_divergence(p, **kw)
            self.assertTrue((full.iloc[:457] != 0).any().any(), f'{kw}: must trade early for this test to mean anything')
            for cut in (300, 457, 701):
                with self.subTest(kw=kw, cut=cut):
                    part = rsi_divergence({k: v.iloc[:cut] for k, v in p.items()}, **kw)
                    pd.testing.assert_frame_equal(full.iloc[:cut], part)

    def test_changing_the_future_leaves_past_weights_unchanged(self):
        rng = np.random.default_rng(11)
        n = 800
        close = pd.DataFrame(100 * np.cumprod(1 + rng.normal(0, 0.015, (n, 3)), axis=0),
                             index=pd.bdate_range('2010-01-01', periods=n), columns=list('XYZ'))
        shocked = close.copy()
        shocked.iloc[500:] *= np.linspace(0.3, 3.0, n - 500)[:, None]
        a, b = rsi_divergence(prices(close), pivot=3), rsi_divergence(prices(shocked), pivot=3)
        self.assertTrue((a.iloc[:500] != 0).any().any())
        pd.testing.assert_frame_equal(a.iloc[:500], b.iloc[:500])
        self.assertFalse(a.iloc[500:].equals(b.iloc[500:]))


class Positions(unittest.TestCase):
    def setUp(self):
        self.x = path()
        self.rsi = _rsi(series(self.x), 14).to_numpy()
        self.ev = events(self.x)
        self.ok = np.ones(len(self.x), dtype=bool)

    def test_long_from_confirmation_until_rsi_reaches_50(self):
        pos = hold_positions(self.ev, self.rsi, self.ok, self.ok, max_hold=20)
        held = np.flatnonzero(pos)
        entry = LOW_B + 5
        self.assertEqual(held[0], entry)
        self.assertTrue((pos[held] == 1).all())
        out = held[-1] + 1
        self.assertGreaterEqual(self.rsi[out], 50)
        self.assertTrue((self.rsi[entry:out] < 50).all())
        self.assertEqual(held.tolist(), list(range(entry, out)))

    def test_max_hold_closes_it_first(self):
        pos = hold_positions(self.ev, self.rsi, self.ok, self.ok, max_hold=2)
        self.assertEqual(np.flatnonzero(pos).tolist(), [LOW_B + 5, LOW_B + 6])

    def test_no_entry_once_rsi_is_past_50(self):
        rsi = self.rsi.copy()
        rsi[LOW_B + 5] = 55.0
        self.assertFalse(hold_positions(self.ev, rsi, self.ok, self.ok, max_hold=20).any())

    def test_the_trend_filter_blocks_a_long_below_the_moving_average(self):
        s = series(self.x)
        w = rsi_divergence(prices(s.to_frame('A')), pivot=5, trend_window=50)
        self.assertLess(s.iloc[LOW_B + 5], s.rolling(50).mean().iloc[LOW_B + 5])
        self.assertFalse((w != 0).any().any())
        self.assertTrue((rsi_divergence(prices(s.to_frame('A')), pivot=5) > 0).any().any())

    def test_an_opposite_divergence_flips_and_long_only_drops_shorts(self):
        ev = np.zeros(10, dtype=int)
        ev[1], ev[4] = 1, -1
        rsi = np.array([40, 40, 45, 45, 55, 55, 55, 55, 55, 55], dtype=float)
        pos = hold_positions(ev, rsi, np.ones(10, bool), np.ones(10, bool), max_hold=20)
        self.assertEqual(pos.tolist(), [0, 1, 1, 1, -1, -1, -1, -1, -1, -1])
        pos = hold_positions(ev, rsi, np.ones(10, bool), np.ones(10, bool), max_hold=20, long_only=True)
        self.assertEqual(pos.tolist(), [0, 1, 1, 1, 0, 0, 0, 0, 0, 0])


class Weights(unittest.TestCase):
    def test_registered_next_open_with_one_slot_per_listed_symbol(self):
        self.assertIs(STRATEGIES['rsi_divergence'], rsi_divergence)
        self.assertEqual(EXECUTION['rsi_divergence'], 'next_open')
        x = path()
        close = pd.DataFrame({'A': x, 'FLAT': 100 + 0.01 * np.arange(len(x)), 'LATE': np.nan},
                             index=pd.bdate_range('2020-01-01', periods=len(x)))
        close.iloc[150:, 2] = 50.0
        w = rsi_divergence(prices(close), pivot=5)
        entry = LOW_B + 5
        self.assertAlmostEqual(w['A'].iloc[entry], 0.5)  # two symbols have a price on that day
        self.assertTrue((w[['FLAT', 'LATE']] == 0).all().all())
        self.assertLessEqual(w.abs().sum(axis=1).max(), 1.0)
        res = backtest.run(prices(close), w, EXECUTION['rsi_divergence'], cost_bps=0)
        self.assertEqual(res.weights['A'].loc[:close.index[entry]].abs().sum(), 0)  # filled the next open
        self.assertGreater(res.weights['A'].iloc[res.weights.index.get_loc(close.index[entry + 1])], 0)

    def test_the_bearish_mirror_is_a_short(self):
        close = series(200 - path()).to_frame('A')
        w = rsi_divergence(prices(close), pivot=5)
        self.assertEqual(w['A'].iloc[LOW_B + 5], -1.0)
        self.assertFalse((rsi_divergence(prices(close), pivot=5, long_only=True) != 0).any().any())


class PreRegistration(unittest.TestCase):
    GRID = {'pivot': [3, 5], 'max_hold': [10, 20], 'trend_window': [0, 200]}
    FIXED = {'rsi_n': 14, 'min_gap': 10, 'max_gap': 60, 'exit_level': 50.0, 'min_history': 60}

    def test_both_experiments_are_pre_registered_with_the_same_small_grid(self):
        for name in ('rsi-divergence-etf', 'rsi-divergence-crypto'):
            with self.subTest(name=name):
                exp = registry.Experiment.load(name)
                raw = tomllib.loads((registry.EXPERIMENTS / f'{name}.toml').read_text())
                self.assertEqual(exp.strategy, 'rsi_divergence')
                self.assertEqual((raw['grid'], raw['fixed']), (self.GRID, self.FIXED))
                self.assertEqual(len(exp.configs()), 8)
                self.assertIs(raw['live'], False)  # written out: Experiment.live defaults to True
                self.assertNotIn('promotion', raw)  # the default bars, never loosened
                self.assertEqual(exp.promotion, registry.DEFAULT_PROMOTION)
                self.assertLess(pd.Timestamp(exp.dev[1]), pd.Timestamp(exp.holdout[0]))
                h = exp.hypothesis
                self.assertEqual(h.count('. '), 0)
                self.assertTrue(h.endswith('.'))
                for words in ('RSI divergence', 'Wilder 1978', 'Brock, Lakonishok & LeBaron 1992', 'reversal',
                              'after stressed'):
                    self.assertIn(words, h)

    def test_the_etf_universe_pays_etf_borrow_and_crypto_trades_as_perps(self):
        etf = registry.Experiment.load('rsi-divergence-etf')
        self.assertEqual((etf.instrument, etf.benchmark, etf.dev, etf.holdout),
                         ('spot', 'SPY', ('2000-01-01', '2017-12-31'), ('2018-01-01', None)))
        self.assertLessEqual(set(etf.universe), registry.ETFS)
        self.assertEqual(set(etf.borrow_rates()), {registry.BORROW['etf']})
        coins = registry.Experiment.load('rsi-divergence-crypto')
        self.assertEqual((coins.instrument, coins.benchmark, coins.dev, coins.holdout),
                         ('perp', 'BTC/USD', ('2018-01-01', '2021-12-31'), ('2022-01-01', None)))
        self.assertLessEqual(set(coins.universe), set(data.CRYPTO))
        self.assertEqual((coins.cost_bps, coins.stress_cost_bps), (8, 15))


if __name__ == '__main__':
    unittest.main()

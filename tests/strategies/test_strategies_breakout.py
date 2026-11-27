"""Donchian channel breakout (lab/strategies/breakout.py, experiment donchian-breakout-ls): known-answer paths,
sizing at entry, the gross cap, and no look-ahead."""
import tomllib
import unittest

import numpy as np
import pandas as pd

from lab.research import backtest, registry
from lab.strategies.library import EXECUTION, STRATEGIES
from lab.strategies.breakout import breakout_state, donchian_channels, donchian_ls, entry_sized


def bars(closes, spread=0.5, columns=('A',)):
    """OHLC from close paths (one list, or a list of equal-length paths): high/low = close +/- spread, open = the
    previous close."""
    data = np.asarray(closes, float)
    data = data[:, None] if data.ndim == 1 else data.T
    close = pd.DataFrame(data, pd.bdate_range('2020-01-01', periods=len(data)), list(columns))
    return {'open': close.shift(1).fillna(close), 'high': close + spread, 'low': close - spread, 'close': close}


def state_of(p, entry, exit_):
    eu, el = donchian_channels(p['high'], p['low'], entry)
    xu, xl = donchian_channels(p['high'], p['low'], exit_)
    return breakout_state(p['close'], eu, el, xu, xl)['A']


class Channels(unittest.TestCase):
    def test_channels_exclude_today_and_wait_for_history(self):
        p = bars([10, 11, 12, 13, 50, 14])
        up, lo = donchian_channels(p['high'], p['low'], 3)
        self.assertTrue(up['A'].iloc[:3].isna().all())       # three earlier sessions needed
        self.assertEqual(up['A'].iloc[3], 12.5)              # max high of rows 0-2, not row 3's own 13.5
        self.assertEqual(lo['A'].iloc[3], 9.5)
        self.assertEqual(up['A'].iloc[4], 13.5)              # row 4's spike is not in its own channel
        self.assertEqual(up['A'].iloc[5], 50.5)              # ... but is in the next day's


class KnownAnswer(unittest.TestCase):
    """One asset, entry N=5, exit M=3, highs/lows = close +/- 0.5."""
    # rows 0-5 flat at 100: channel 100.5 / 99.5
    PATH = ([100] * 6
            + [102]                  # row 6: close 102 > prior 5-day high 100.5 -> long
            + [103, 104, 102.0]      # rows 7-9: pullback to 102 stays above prior 3-day low (101.5) -> hold
            + [101.0]                # row 10: 101 < prior 3-day low min(102.5,103.5,101.5)=101.5 -> exit flat
            + [101.2, 101.4]         # rows 11-12: inside the 5-day channel -> flat
            + [97.0]                 # row 13: 97 < prior 5-day low (100.5) -> short
            + [96, 95, 96.5]         # rows 14-16: 96.5 is below the prior 3-day high (97.5) -> hold short
            + [99.0]                 # row 17: 99 > prior 3-day high (97.0) -> cover; < 5-day high 101.9 -> flat
            + [99.5, 100, 100.4]     # rows 18-20: inside -> flat
            + [103.0])               # row 21: 103 > prior 5-day high -> long

    def test_long_hold_exit_short_cover_long(self):
        s = state_of(bars(self.PATH), 5, 3)
        want = [0] * 6 + [1, 1, 1, 1, 0, 0, 0, -1, -1, -1, -1, 0, 0, 0, 0, 1]
        self.assertEqual(s.tolist(), want)

    def test_close_equal_to_the_channel_does_not_fire(self):
        path = [100] * 6 + [100.5, 99.5]  # exactly at the prior 5-day high, then exactly at the low
        self.assertEqual(state_of(bars(path), 5, 3).tolist(), [0] * 8)

    def test_breaking_only_the_exit_channel_from_flat_does_not_enter(self):
        # From flat, a close above the 3-day high but inside the 5-day high must not open a long.
        path = [100, 104, 100, 100, 100, 100, 102.0]
        s = state_of(bars(path), 5, 3)
        self.assertEqual(s.iloc[-1], 0.0)

    def test_reversal_through_the_opposite_entry_channel(self):
        path = [100] * 6 + [102, 103, 103.5, 90.0]   # long, then one close far below the 5-day low
        s = state_of(bars(path), 5, 3)
        self.assertEqual(s.tolist()[-4:], [1, 1, 1, -1])  # exits the long and opens the short the same day

    def test_missing_inputs_are_flat_and_drop_the_position(self):
        p = bars([100] * 6 + [102, 103, 104])
        eu, el = donchian_channels(p['high'], p['low'], 5)
        xu, xl = donchian_channels(p['high'], p['low'], 3)
        ready = pd.DataFrame(True, p['close'].index, ['A'])
        ready.iloc[7] = False
        s = breakout_state(p['close'], eu, el, xu, xl, ready=ready)['A']
        self.assertEqual(s.tolist(), [0] * 6 + [1, 0, 1])  # dropped on the unready day, re-entered as a new break


class Sizing(unittest.TestCase):
    def test_size_is_fixed_at_entry_and_reset_on_reversal(self):
        idx = pd.bdate_range('2020-01-01', periods=6)
        state = pd.DataFrame({'A': [0, 1, 1, 1, -1, -1]}, idx, dtype=float)
        atr_pct = pd.DataFrame({'A': [0.01, 0.02, 0.04, 0.08, 0.05, 0.01]}, idx)
        w = entry_sized(state, atr_pct, 0.002)['A']
        np.testing.assert_allclose(w.to_numpy(), [0, 0.1, 0.1, 0.1, -0.04, -0.04])

    def test_weight_at_entry_is_risk_over_atr_pct(self):
        p = bars(KnownAnswer.PATH)
        w = donchian_ls(p, channels=(5, 3), atr_window=3, risk=0.002)['A']
        close = p['close']['A']
        prev = close.shift(1)
        tr = np.maximum(p['high']['A'] - p['low']['A'],
                        np.maximum((p['high']['A'] - prev).abs(), (p['low']['A'] - prev).abs()))
        atr_pct = tr.rolling(3).mean() / close
        self.assertAlmostEqual(w.iloc[6], 0.002 / atr_pct.iloc[6])
        self.assertTrue((w.iloc[6:10] == w.iloc[6]).all())         # held at the entry size while ATR moves
        self.assertAlmostEqual(w.iloc[13], -0.002 / atr_pct.iloc[13])
        self.assertEqual(w.iloc[10], 0.0)

    def test_gross_is_capped_pro_rata(self):
        n = 120
        rng = np.random.default_rng(3)
        paths = [100 * np.cumprod(1 + 0.001 + rng.normal(0, 0.002, n)) for _ in range(4)]  # calm uptrends
        p = bars(paths, spread=0.05, columns=('A', 'B', 'C', 'D'))
        free = donchian_ls(p, channels=(20, 10), risk=0.01, max_gross=1e9)
        capped = donchian_ls(p, channels=(20, 10), risk=0.01, max_gross=1.0)
        self.assertGreater(free.abs().sum(axis=1).max(), 1.0)           # the cap binds in this case
        self.assertLessEqual(capped.abs().sum(axis=1).max(), 1.0 + 1e-12)
        busy = free.abs().sum(axis=1) > 1
        ratio = (capped[busy] / free[busy]).replace([np.inf, -np.inf], np.nan)
        spread = ratio.max(axis=1) - ratio.min(axis=1)                  # one scale per day across positions
        self.assertLess(spread.max(), 1e-12)


def panel(n=900, seed=7, symbols=('A', 'B', 'C', 'NEW'), listed=400):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range('2010-01-01', periods=n)
    drift = np.sin(np.arange(n) / 60.0)[:, None] * 0.002            # alternating trends, both directions
    rets = drift + rng.normal(0, 0.01, (n, len(symbols)))
    close = pd.DataFrame(100 * np.cumprod(1 + rets, axis=0), idx, list(symbols))
    if 'NEW' in symbols:
        close.iloc[:listed, list(symbols).index('NEW')] = np.nan
    span = close * rng.uniform(0.002, 0.012, close.shape)
    return {'open': close.shift(1).fillna(close), 'high': close + span, 'low': close - span, 'close': close}


def cut(p, n):
    return {k: v.iloc[:n] for k, v in p.items()}


CASES = [dict(channels=(55, 20)), dict(channels=(20, 10)), dict(channels=[20, 10], atr_window=10, risk=0.004)]


class NoLookAhead(unittest.TestCase):
    def test_weights_on_a_truncated_history_match(self):
        p = panel()
        for kw in CASES:
            full = donchian_ls(p, **kw)
            for n in (150, 401, 640):
                with self.subTest(kw=kw, n=n):
                    pd.testing.assert_frame_equal(full.iloc[:n], donchian_ls(cut(p, n), **kw))

    def test_changing_the_future_leaves_past_weights_unchanged(self):
        p = panel()
        shocked = {k: v.copy() for k, v in p.items()}
        for k in shocked:
            shocked[k].iloc[500:] *= np.linspace(0.3, 3.0, shocked[k].shape[1])
        for kw in CASES:
            with self.subTest(kw=kw):
                a, b = donchian_ls(p, **kw), donchian_ls(shocked, **kw)
                pd.testing.assert_frame_equal(a.iloc[:500], b.iloc[:500])
                self.assertFalse(a.iloc[500:].equals(b.iloc[500:]))

    def test_trades_both_ways_and_unlisted_assets_wait(self):
        p = panel()
        w = donchian_ls(p, channels=(55, 20))
        self.assertGreater(w.max().max(), 0)
        self.assertLess(w.min().min(), 0)
        self.assertFalse(w.isna().any().any())
        self.assertEqual(w['NEW'].iloc[:400 + 55].abs().sum(), 0)   # nothing before 55 listed sessions
        self.assertGreater(w['NEW'].iloc[400 + 55:].abs().sum(), 0)

    def test_next_open_execution_holds_the_breakout_from_the_next_session(self):
        p = bars(KnownAnswer.PATH)
        target = donchian_ls(p, channels=(5, 3), atr_window=3)
        res = backtest.run(p, target, EXECUTION['donchian_ls'], cost_bps=0.0)
        held = res.weights['A'].reindex(p['close'].index).fillna(0.0)
        self.assertEqual(held.iloc[6], 0.0)                            # decided at row 6's close
        self.assertAlmostEqual(held.iloc[7], target['A'].iloc[6])       # held from row 7's open


class Registration(unittest.TestCase):
    def test_registered_next_open(self):
        self.assertIs(STRATEGIES['donchian_ls'], donchian_ls)
        self.assertEqual(EXECUTION['donchian_ls'], 'next_open')

    def test_experiment_is_the_pre_registered_two_trial_grid_and_not_live(self):
        exp = registry.Experiment.load('donchian-breakout-ls')
        raw = tomllib.loads((registry.EXPERIMENTS / 'donchian-breakout-ls.toml').read_text())
        self.assertEqual(exp.strategy, 'donchian_ls')
        self.assertFalse(exp.live)
        self.assertIn('live', raw)
        self.assertEqual([c['channels'] for c in exp.configs()], [[55, 20], [20, 10]])
        self.assertEqual({k: v for k, v in exp.configs()[0].items() if k != 'channels'},
                         {'atr_window': 20, 'risk': 0.002, 'max_gross': 1.0})
        self.assertEqual((exp.dev, exp.holdout), (('2006-06-01', '2017-12-31'), ('2018-01-01', None)))
        self.assertGreater(exp.stress_cost_bps, exp.cost_bps)
        self.assertTrue((exp.borrow_rates() >= 0.01).all())

    def test_registry_simulates_it_on_a_synthetic_panel(self):
        exp = registry.Experiment.load('donchian-breakout-ls')
        p = panel(symbols=tuple(exp.universe))
        p['volume'] = p['close'] * 0 + 1e6
        res = registry.simulate(exp, p, exp.configs()[1], exp.stress_cost_bps, funding=None)
        self.assertGreater(res.daily['turnover'].sum(), 0)
        self.assertGreater(res.daily['borrow'].sum(), 0)              # shorts pay borrow
        self.assertLessEqual(res.daily['exposure'].max(), 1.0 + 1e-9)


if __name__ == '__main__':
    unittest.main()

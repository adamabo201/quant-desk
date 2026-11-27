"""Cross-sectional funding carry study: ranking, point-in-time signal, delisting exit, liquidation rule."""
import unittest

import numpy as np
import pandas as pd

from lab.research import registry
from lab.research.studies import funding_carry_xs as fx

RULE = {'venue': 'okx', 'lookback_days': 3, 'top_k': 2, 'enter_apr': 0.05}


def _frame(days, f, px=100.0, hi=None, end=None, delisted=False):
    n = len(days)
    s = pd.Series(px, index=days, dtype=float) if np.isscalar(px) else pd.Series(px, index=days, dtype=float)
    df = pd.DataFrame({'s': s, 'p': s.copy(), 'hi': s.copy() if hi is None else pd.Series(hi, index=days, dtype=float),
                       'f': pd.Series(f, index=days, dtype=float) if not np.isscalar(f) else pd.Series(f, index=days)})
    df.attrs = {'end': end, 'delisted': delisted}
    assert len(df) == n
    return df


def _panel(n=40, start='2022-01-01'):
    days = pd.date_range(start, periods=n, freq='D')
    # daily funding: A 0.1%/day (36.5% APR), B 0.05%/day, C 0.01%/day (3.65% APR, below enter), D negative
    return days, {'A': _frame(days, 0.001), 'B': _frame(days, 0.0005), 'C': _frame(days, 0.0001), 'D': _frame(days, -0.0002)}


class Ranking(unittest.TestCase):
    def test_top_k_above_threshold(self):
        apr = {'A': 0.30, 'B': 0.20, 'C': 0.04, 'D': -0.1}
        self.assertEqual(fx.select(set(), apr, 2, 0.05), ['A', 'B'])
        self.assertEqual(fx.select(set(), apr, 3, 0.05), ['A', 'B'])      # C is below the entry threshold
        self.assertEqual(fx.select(set(), apr, 2, 0.25), ['A'])

    def test_hysteresis_keeps_a_held_coin_within_the_buffer(self):
        apr = {'A': 0.5, 'B': 0.4, 'C': 0.3, 'D': 0.2, 'E': 0.1, 'F': 0.05}
        self.assertEqual(fx.select({'D'}, apr, 2, 0.05, buffer=2), ['D', 'A'])   # rank 4 <= 2 + 2 stays
        self.assertEqual(fx.select({'E'}, apr, 2, 0.05, buffer=2), ['A', 'B'])   # rank 5 leaves

    def test_held_coin_exits_below_zero_apr_and_entrants_need_the_threshold(self):
        apr = {'A': 0.5, 'B': -0.01}
        self.assertEqual(fx.select({'B'}, apr, 2, 0.05), ['A'])
        self.assertEqual(fx.select({'B'}, {'A': 0.5, 'B': 0.01}, 2, 0.05), ['B', 'A'])  # held: exit only below 0

    def test_never_more_than_k_and_ties_are_deterministic(self):
        apr = {c: 0.2 for c in 'EDCBA'}
        self.assertEqual(fx.select(set(), apr, 3, 0.05), ['A', 'B', 'C'])
        self.assertEqual(len(fx.select({'A', 'B', 'C'}, {**apr, 'Z': 0.9}, 3, 0.05)), 3)


class PointInTime(unittest.TestCase):
    def test_future_data_never_changes_past_returns(self):
        days, panel = _panel(60)
        base = fx.simulate(panel, RULE, 'okx', days[:-1])
        j = 30
        rng = np.random.default_rng(3)
        for x in panel.values():
            x.loc[days[j + 1]:, 'f'] = rng.normal(0, 0.003, len(days) - j - 1)       # funding paid after day j
            x.loc[days[j + 2]:, ['s', 'p', 'hi']] = 100 * np.exp(rng.normal(0, 0.05, (len(days) - j - 2, 1)))
        changed = fx.simulate(panel, RULE, 'okx', days[:-1])
        pd.testing.assert_series_equal(base['ret'].iloc[:j + 1], changed['ret'].iloc[:j + 1])
        self.assertFalse(np.allclose(base['ret'].iloc[j + 1:], changed['ret'].iloc[j + 1:]))

    def test_holds_the_top_k_once_the_lookback_is_warm(self):
        days, panel = _panel()
        sim = fx.simulate(panel, RULE, 'okx', days[:-1])
        self.assertEqual(sim['held'].iloc[:2].sum(), 0)          # the 3-day mean needs 2 prior days
        self.assertEqual(sim['held'].iloc[2], 2)
        self.assertTrue((sim['held'].iloc[5:] == 2).all())        # A and B, never C (below enter) or D
        # flat prices: daily return = funding on notional (capital / 1.5), A and B on half the book each
        expect = (0.001 + 0.0005) / 2 / fx.CAP_PER_NOTIONAL
        self.assertAlmostEqual(sim['ret'].iloc[10], expect, places=6)

    def test_truncate_at_gap_drops_reused_tickers(self):
        idx = pd.date_range('2022-05-01', periods=10, freq='D').append(pd.date_range('2022-05-31', periods=5, freq='D'))
        s = pd.Series(1.0, index=idx)
        self.assertEqual(fx.truncate_at_gap(s).index.max(), pd.Timestamp('2022-05-10'))
        short = s.drop(pd.to_datetime(['2022-05-04', '2022-05-05']))[:8]   # a two-day hole is kept
        self.assertEqual(len(fx.truncate_at_gap(short)), len(short))

    def test_listing_check(self):
        idx = pd.date_range('2021-12-10', periods=10, freq='D')
        a = pd.Series(1.0, index=idx)
        self.assertTrue(fx.listed_on(a, a, '2021-12-17'))
        self.assertFalse(fx.listed_on(a, a[a.index > '2021-12-17'], '2021-12-17'))


class DelistingAndLiquidation(unittest.TestCase):
    def test_delisted_coin_is_closed_at_its_last_price_with_the_extra_cost(self):
        days, panel = _panel(40)
        last = days[20]
        a = panel['A']
        a.loc[days > last, ['s', 'p', 'hi', 'f']] = np.nan
        a.attrs = {'end': last, 'delisted': True}
        sim = fx.simulate(panel, RULE, 'okx', days[:-1])
        self.assertEqual(sim['delist_exits'].sum(), 1)
        day = sim.index[sim['delist_exits'] > 0][0]
        self.assertEqual(day, days[20])                       # D = end has no D+1 price: forced exit that day
        # the day's cost includes 10% of A's notional (half the book / 1.5) on top of the stressed fills
        self.assertGreater(sim.loc[day, 'cost'], fx.DELIST * 0.5 / fx.CAP_PER_NOTIONAL * 0.99)
        # a short gap in a coin that is not delisted is a normal exit
        days2, panel2 = _panel(40)
        panel2['A'].loc[days2[20], ['s', 'p']] = np.nan
        self.assertEqual(fx.simulate(panel2, RULE, 'okx', days2[:-1])['delist_exits'].sum(), 0)

    def test_liquidation_price(self):
        self.assertAlmostEqual(fx.liquidation_price(100.0, 0.5, 0.05), 150 / 1.05)
        self.assertGreater(fx.liquidation_price(100.0), 140)

    def test_intraday_spike_through_the_liquidation_price_loses_the_margin(self):
        days, panel = _panel(40)
        a = panel['A']
        j = 15
        a.loc[days[j], 'hi'] = 150.0             # wick to +50% within day j, back to 100 at the close
        sim = fx.simulate(panel, RULE, 'okx', days[:-1])
        self.assertEqual(sim['liquidations'].sum(), 1)
        self.assertEqual(sim['liquidations'].iloc[j], 1)
        # A is half the book; its perp margin is 0.5 x notional = 0.5 / 1.5 of the slot: a loss of ~1/6 of equity
        self.assertAlmostEqual(sim['ret'].iloc[j], -(0.5 * 0.5 / 1.5) - 0.5 / 1.5 * fx.fill_cost('okx', 'spot', 'A')
                               + 0.0005 / 2 / 1.5, delta=2e-3)   # slot equity drifted with funding and costs
        self.assertEqual(sim['held'].iloc[j], 1)
        self.assertEqual(sim['held'].iloc[j + 1], 2)              # A re-enters by the rule the next day
        # a wick below the liquidation price changes nothing
        days2, panel2 = _panel(40)
        panel2['A'].loc[days2[j], 'hi'] = 140.0
        self.assertEqual(fx.simulate(panel2, RULE, 'okx', days2[:-1])['liquidations'].sum(), 0)


class Spec(unittest.TestCase):
    def test_grid_and_costs_follow_the_toml(self):
        exp = registry.Experiment.load(fx.EXPERIMENT)
        self.assertFalse(exp.live)
        self.assertEqual(registry.gate_problems(exp), [])
        self.assertEqual(len(fx.configs()), 16)
        self.assertEqual(fx.SELECTABLE, ('okx',))
        self.assertAlmostEqual(fx.fill_cost('okx', 'spot', 'NEAR'), 2 * (10.0 + 5.0) / 1e4)
        self.assertAlmostEqual(fx.fill_cost('okx', 'perp', 'BTC'), 2 * (5.0 + 0.5) / 1e4)
        self.assertTrue(all(e >= 0.035 for e in exp.grid['enter_apr']))

    def test_selection_ignores_the_diagnostic_venue(self):
        cfgs = fx.configs()
        stats = {fx.label(c): {'sharpe': 9.0 if c['venue'] == 'binance' else float(c['top_k'])} for c in cfgs}
        best = fx.pick(stats, cfgs)
        self.assertEqual(best['venue'], 'okx')
        self.assertEqual(best['top_k'], 5)


if __name__ == '__main__':
    unittest.main()

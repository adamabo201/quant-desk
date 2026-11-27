import math
import unittest

import numpy as np
import pandas as pd

from lab.research import backtest, registry
from lab.strategies.library import EXECUTION, STRATEGIES
from lab.strategies.pairs import formation_rows, pair_positions, pairs_distance_ls, select_pairs

IDX = pd.bdate_range('2019-01-01', periods=700)
FORMATION = 60


def first_formation() -> int:
    return int(formation_rows(IDX, 6)[0])


def linked_pair(seed=0, shocks=None):
    """A and B share one random walk; their log spread alternates +-0.005 around 0 (mean 0 over any even window),
    except on the rows in ``shocks`` ({row: spread}), so z-scores are known in advance."""
    rng = np.random.default_rng(seed)
    common = np.cumsum(rng.normal(0, 0.01, len(IDX)))
    spread = np.where(np.arange(len(IDX)) % 2 == 0, 0.005, -0.005)
    for row, value in (shocks or {}).items():
        spread[row] = value
    a = 100 * np.exp(common + spread / 2)
    b = 100 * np.exp(common - spread / 2)
    return a, b


def panel(columns: dict) -> dict:
    close = pd.DataFrame(columns, index=IDX)
    return {'open': close.shift(1).fillna(close), 'high': close, 'low': close, 'close': close}


def random_panel(n_assets=6, seed=3):
    rng = np.random.default_rng(seed)
    common = np.cumsum(rng.normal(0, 0.01, len(IDX)))
    cols = {}
    for i in range(n_assets):  # every asset loads on the same factor plus its own noise, so pairs drift and revert
        cols[f'S{i}'] = 50 * np.exp(common + np.cumsum(rng.normal(0, 0.004, len(IDX))) * 0.3
                                    + rng.normal(0, 0.01, len(IDX)))
    return panel(cols)


RANDOM_PAIRS = [['S0', 'S1'], ['S2', 'S3'], ['S4', 'S5'], ['S0', 'S2'], ['S1', 'S3']]
KW = dict(pairs=RANDOM_PAIRS, formation=FORMATION, trade_months=6, n_pairs=3, entry=1.5, exit=0.0, stop=4.0,
          max_hold=20)


def cut(p, n):
    return {k: v.iloc[:n] for k, v in p.items()}


class PairPositions(unittest.TestCase):
    """Known answers for the per-pair rule on a hand-written z path."""

    def positions(self, z, max_hold=63):
        return pair_positions(np.array(z, dtype=float), 2.0, 0.0, 4.0, max_hold).tolist()

    def test_opens_beyond_entry_and_closes_at_the_mean(self):
        z = [0, 1.5, 2.5, 2.0, 0.5, -0.1, -2.2, -1.0, 0.3, 4.5, 3.0]
        self.assertEqual(self.positions(z), [0, 0, -1, -1, -1, 0, 1, 1, 0, 0, -1])

    def test_inside_the_band_never_opens(self):
        self.assertEqual(self.positions([0.0, 1.9, -1.99, 2.0, -2.0, 0.4]), [0] * 6)

    def test_stop_closes_and_locks_the_pair_out(self):
        self.assertEqual(self.positions([2.5, 3.0, 4.2, 2.5, 0.0, 3.0, -3.0]), [-1, -1, 0, 0, 0, 0, 0])

    def test_max_hold_closes_and_locks_the_pair_out(self):
        self.assertEqual(self.positions([2.5, 2.4, 2.3, 2.2, 2.1, 2.6], max_hold=3), [-1, -1, -1, 0, 0, 0])

    def test_missing_price_closes_and_locks_the_pair_out(self):
        self.assertEqual(self.positions([-2.5, -2.4, math.nan, -2.5]), [1, 1, 0, 0])

    def test_a_jump_through_the_mean_reverses(self):
        self.assertEqual(self.positions([2.5, -2.5, 0.1]), [-1, 1, 0])


class FormationDates(unittest.TestCase):
    def test_first_trading_day_of_january_and_july(self):
        rows = formation_rows(IDX, 6)
        days = IDX[rows]
        self.assertTrue(set(days.month) <= {1, 7})
        self.assertTrue(all(IDX[r - 1].month != IDX[r].month for r in rows))
        self.assertEqual(str(days[0].date()), '2019-07-01')  # 2019-01-01 is the first row: no previous row

    def test_dates_depend_only_on_the_index_so_far(self):
        full = formation_rows(IDX, 3)
        for n in (100, 131, 400):
            self.assertEqual(list(formation_rows(IDX[:n], 3)), [r for r in full if r < n])

    def test_block_must_divide_a_year(self):
        with self.assertRaises(ValueError):
            formation_rows(IDX, 5)


class KnownDivergence(unittest.TestCase):
    """A constructed divergence that must fire, and a pair that never diverges and must not."""

    def setUp(self):
        self.f = first_formation()
        self.shock = range(self.f + 10, self.f + 15)  # A rich by 0.0125 in log terms: z ~ +2.5
        a, b = linked_pair(shocks={r: 0.0125 for r in self.shock} | {self.f + 15: -0.005})
        c, d = linked_pair(seed=7)  # same construction, no divergence: |z| ~ 1 throughout
        self.p = panel({'A': a, 'B': b, 'C': c, 'D': d})
        self.kw = dict(pairs=[['A', 'B'], ['C', 'D']], formation=FORMATION, n_pairs=2, entry=2.0, exit=0.0,
                       stop=4.0, max_hold=63)

    def test_divergence_shorts_the_rich_leg_and_closes_on_reversion(self):
        w = pairs_distance_ls(self.p, **self.kw)
        slot = 0.5 / 2
        for r in self.shock:
            self.assertAlmostEqual(w['A'].iloc[r], -slot)
            self.assertAlmostEqual(w['B'].iloc[r], slot)
        self.assertEqual(w['A'].iloc[self.f + 9], 0.0)
        self.assertEqual(w['A'].iloc[self.f + 15], 0.0)  # z ~ -1: back through the mean
        self.assertEqual(float(w[['A', 'B']].abs().sum().sum()), 2 * slot * len(self.shock))

    def test_no_divergence_no_trade(self):
        w = pairs_distance_ls(self.p, **self.kw)
        self.assertEqual(float(w[['C', 'D']].abs().sum().sum()), 0.0)

    def test_nothing_before_the_first_formation_date(self):
        w = pairs_distance_ls(self.p, **self.kw)
        self.assertEqual(float(w.iloc[:self.f].abs().sum().sum()), 0.0)

    def test_divergence_inside_the_formation_window_only_sets_the_parameters(self):
        f2 = int(formation_rows(IDX, 6)[1])
        a, b = linked_pair(shocks={f2 - 5: 0.0125})  # diverges before the second formation date, no trade then
        w = pairs_distance_ls(panel({'A': a, 'B': b}), pairs=[['A', 'B']], formation=FORMATION, n_pairs=1)
        self.assertAlmostEqual(w['A'].iloc[f2 - 5], -0.5)  # traded in the first period, where it is a divergence
        self.assertEqual(float(w.iloc[f2:].abs().sum().sum()), 0.0)


class Selection(unittest.TestCase):
    def test_closest_pair_first_and_n_pairs_kept(self):
        a, b = linked_pair()
        rng = np.random.default_rng(11)
        far = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, len(IDX))))
        close = pd.DataFrame({'A': a, 'B': b, 'X': far}, index=IDX)
        f = first_formation()
        picked = select_pairs(close, [('A', 'X'), ('A', 'B')], f, FORMATION, 1)
        self.assertEqual([(row[1], row[2]) for row in picked], [('A', 'B')])
        self.assertEqual(len(select_pairs(close, [('A', 'X'), ('A', 'B')], f, FORMATION, 5)), 2)

    def test_pair_without_a_full_window_is_not_selected(self):
        a, b = linked_pair()
        close = pd.DataFrame({'A': a, 'B': b}, index=IDX)
        f = first_formation()
        close.iloc[:f - FORMATION + 2, 1] = np.nan  # B lists one row inside the window
        self.assertEqual(select_pairs(close, [('A', 'B')], f, FORMATION, 1), [])
        self.assertEqual(len(select_pairs(close, [('A', 'B')], f + 1, FORMATION, 1)), 1)
        w = pairs_distance_ls({'close': close}, pairs=[['A', 'B']], formation=FORMATION, n_pairs=1)
        self.assertEqual(float(w.iloc[:formation_rows(IDX, 6)[1]].abs().sum().sum()), 0.0)  # not traded until re-formed

    def test_mean_and_std_are_the_formation_windows(self):
        a, b = linked_pair()
        close = pd.DataFrame({'A': a, 'B': b}, index=IDX)
        f = first_formation()
        _, _, _, mean, std = select_pairs(close, [('A', 'B')], f, FORMATION, 1)[0]
        spread = np.log(close['A'] / close['B']).iloc[f - FORMATION + 1:f + 1]
        self.assertAlmostEqual(mean, float(spread.mean()), places=12)
        self.assertAlmostEqual(std, float(spread.std()), places=12)

    def test_bad_arguments(self):
        p = random_panel()
        for bad in (dict(pairs=[['S0', 'S0']]), dict(pairs=[['S0', 'S1'], ['S1', 'S0']]), dict(entry=4.0),
                    dict(exit=2.0), dict(n_pairs=0)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                pairs_distance_ls(p, **{**KW, **bad})


class Book(unittest.TestCase):
    def test_dollar_neutral_and_gross_at_most_one(self):
        w = pairs_distance_ls(random_panel(), **KW)
        self.assertGreater(float(w.abs().sum().sum()), 0)  # it does trade on this panel
        self.assertLess(float(w.sum(axis=1).abs().max()), 1e-12)
        self.assertLessEqual(float(w.abs().sum(axis=1).max()), 1 + 1e-12)

    def test_short_leg_pays_borrow_in_the_backtest(self):
        p = random_panel()
        w = pairs_distance_ls(p, **KW)
        res = backtest.run(p, w, EXECUTION['pairs_distance_ls'], 12.0, 0.02)
        self.assertGreater(float(res.daily['borrow'].sum()), 0)
        self.assertGreater(float(res.daily['short'].max()), 0)


class NoLookAhead(unittest.TestCase):
    def test_weights_depend_only_on_past_prices(self):
        p = random_panel()
        full = pairs_distance_ls(p, **KW)
        for n in (150, 261, 390, 520):
            with self.subTest(n=n):
                pd.testing.assert_frame_equal(full.iloc[:n], pairs_distance_ls(cut(p, n), **KW))

    def test_changing_the_future_leaves_past_weights_unchanged(self):
        p = random_panel()
        shocked = {k: v.copy() for k, v in p.items()}
        for k in shocked:
            shocked[k].iloc[400:] *= np.linspace(0.6, 1.8, shocked[k].shape[1])
        a, b = pairs_distance_ls(p, **KW), pairs_distance_ls(shocked, **KW)
        pd.testing.assert_frame_equal(a.iloc[:400], b.iloc[:400])
        self.assertFalse(a.iloc[400:].equals(b.iloc[400:]))


class Registration(unittest.TestCase):
    def test_registered_next_open(self):
        self.assertIs(STRATEGIES['pairs_distance_ls'], pairs_distance_ls)
        self.assertEqual(EXECUTION['pairs_distance_ls'], 'next_open')

    def test_experiment_spec(self):
        exp = registry.Experiment.load('etf-pairs-statarb')
        self.assertEqual(exp.strategy, 'pairs_distance_ls')
        self.assertFalse(exp.live)  # a result only makes it eligible; allocation is a separate decision
        legs = {s for pair in exp.fixed['pairs'] for s in pair}
        self.assertEqual(set(exp.universe), legs)
        self.assertEqual(len(exp.configs()), 4)
        self.assertGreater(exp.stress_cost_bps, exp.cost_bps)
        self.assertTrue((exp.borrow_rates() >= 0.02).all())
        self.assertLess(pd.Timestamp(exp.dev[1]), pd.Timestamp(exp.holdout[0]))


if __name__ == '__main__':
    unittest.main()

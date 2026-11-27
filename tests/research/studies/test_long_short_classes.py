"""#617: the per-asset-class long/short decomposition adds up to the book, and a proxy-spliced experiment's
development run (and the study's development decomposition) never reads a row after the development window.

Offline: synthetic panels only; results and trials are written to a temporary directory."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.research import backtest, registry
from lab.strategies.library import STRATEGIES
from lab.research.studies import long_short

CONFIG = {'lookback': 126, 'rebalance': 5, 'target_vol': 0.10, 'max_gross': 1.0}
SPEC = 'etf-tsmom-ls-presample-replication'


def _panel(close: pd.DataFrame, seed: int = 7) -> dict:
    """OHLCV with opens between the previous close and today's, so overnight and intraday legs both move."""
    rng = np.random.default_rng(seed)
    split = pd.DataFrame(rng.uniform(0.2, 0.8, close.shape), index=close.index, columns=close.columns)
    prev = close.shift(1).fillna(close)
    open_ = prev * (close / prev) ** split
    return {'open': open_, 'high': np.maximum(open_, close), 'low': np.minimum(open_, close), 'close': close,
            'volume': close * 0 + 1e6}


def _trend(days: pd.DatetimeIndex, drifts: list[float], seed: int) -> pd.Series:
    """A random walk whose drift changes sign by segment, so the trend signal goes long and short."""
    rng = np.random.default_rng(seed)
    seg = np.repeat(drifts, int(np.ceil(len(days) / len(drifts))))[:len(days)]
    return pd.Series(100 * np.exp(np.cumsum(seg + rng.normal(0, 0.01, len(days)))), index=days)


def _experiment(name, universe, dev, holdout, **kw):
    return registry.Experiment(name=name, hypothesis='offline fixture', strategy='tsmom_ls', universe=universe,
                               benchmark=universe[0], dev=dev, holdout=holdout, cost_bps=3, stress_cost_bps=8,
                               borrow={'default': 0.01}, fixed=dict(CONFIG), live=False, **kw)


class ClassSums(unittest.TestCase):
    """A synthetic two-asset panel, one asset per class: the class sums equal the book's own figures."""

    def setUp(self):
        days = pd.bdate_range('2015-01-01', periods=900)
        close = pd.DataFrame({'A': _trend(days, [0.002, -0.002, 0.002, -0.002], 1),
                              'B': _trend(days, [-0.0015, 0.0015, -0.0015, 0.0015, -0.0015], 2)})
        self.prices = _panel(close)
        self.exp = _experiment('two', ['A', 'B'], (str(days[250].date()), str(days[899].date())),
                               (str(days[899].date()), None))
        self.classes = {'A': 'equity', 'B': 'treasury'}
        self.start, self.end = self.exp.dev
        self.table = long_short.class_sides(self.exp, self.prices, CONFIG, 8, self.start, self.end, self.classes)
        self.book = registry.simulate(self.exp, self.prices, CONFIG, 8).daily.loc[self.start:self.end]

    def total(self, side, key):
        return sum(self.table['classes'][c][side][key] for c in ('equity', 'treasury'))

    def test_both_sides_trade_in_both_classes(self):
        for cls in ('equity', 'treasury'):
            for side in ('long', 'short'):
                self.assertGreater(self.table['classes'][cls][side]['avg_exposure'], 0.05, (cls, side))
                self.assertNotEqual(self.table['classes'][cls][side]['gross'], 0.0, (cls, side))

    def test_class_sums_equal_the_books_gross_long_and_gross_short(self):
        self.assertAlmostEqual(self.total('long', 'gross'), self.book['gross_long'].mean() * 252, delta=3e-6)
        self.assertAlmostEqual(self.total('short', 'gross'), self.book['gross_short'].mean() * 252, delta=3e-6)
        self.assertAlmostEqual(self.table['book']['long']['gross'], self.book['gross_long'].mean() * 252, delta=1e-6)
        self.assertAlmostEqual(self.table['book']['short']['gross'], self.book['gross_short'].mean() * 252, delta=1e-6)

    def test_side_costs_and_borrow_add_up_and_only_shorts_borrow(self):
        cost = self.total('long', 'cost') + self.total('short', 'cost')
        self.assertAlmostEqual(cost, self.book['cost'].mean() * 252, delta=3e-6)
        self.assertEqual(self.total('long', 'borrow'), 0.0)
        self.assertAlmostEqual(self.total('short', 'borrow'), self.book['borrow'].mean() * 252, delta=3e-6)
        short = self.table['book']['short']
        self.assertAlmostEqual(short['net'], short['gross'] - short['cost'] - short['borrow'], delta=3e-6)
        self.assertEqual(self.table['short_book_pays'], short['gross'] >= short['cost'] + short['borrow'])

    def test_each_class_matches_its_asset_derived_independently(self):
        """From the target and the backtester's documented legs (next_open: overnight = target two rows back,
        intraday = one row back), not from long_short's own code path."""
        target = STRATEGIES['tsmom_ls'](self.prices, **CONFIG).fillna(0.0)
        on, intra = target.shift(2).fillna(0.0), target.shift(1).fillna(0.0)
        close, open_ = self.prices['close'], self.prices['open']
        r_on, r_id = (open_ / close.shift(1) - 1).fillna(0.0), (close / open_ - 1).fillna(0.0)
        days = self.book.index
        for symbol, cls in self.classes.items():
            for side, sign in (('long', 1), ('short', -1)):
                part = (((on[symbol] * sign).clip(lower=0) * r_on[symbol]
                         + (intra[symbol] * sign).clip(lower=0) * r_id[symbol]) * sign).loc[days]
                self.assertAlmostEqual(self.table['classes'][cls][side]['gross'], part.mean() * 252, delta=1e-6)
                held = (-on[symbol]).clip(lower=0) if side == 'short' else on[symbol] * 0
                gaps = pd.Series(close.index, index=close.index).diff().dt.days.fillna(1)
                borrow = (held * 0.01 * gaps / 365).loc[days]
                self.assertAlmostEqual(self.table['classes'][cls][side]['borrow'], borrow.mean() * 252, delta=1e-6)

    def test_a_decomposition_that_does_not_add_up_is_refused(self):
        real = long_short.selected_target
        with patch.object(long_short, 'selected_target', side_effect=lambda *a: real(*a) * 0.5):
            with self.assertRaisesRegex(AssertionError, 'does not add up to the book'):
                long_short.class_sides(self.exp, self.prices, CONFIG, 8, self.start, self.end, self.classes)

    def test_a_symbol_without_a_class_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'no asset class'):
            long_short.class_sides(self.exp, self.prices, CONFIG, 8, self.start, self.end, {'A': 'equity'})

    def test_the_etf_universes_map_to_the_four_classes(self):
        self.assertEqual(set(long_short.ASSET_CLASSES.values()), {'equity', 'treasury', 'credit', 'real assets'})
        for name in ('etf-tsmom-ls', 'etf-sma-trend-ls', SPEC):
            self.assertLessEqual(set(registry.Experiment.load(name).universe), set(long_short.ASSET_CLASSES), name)


class SplicedDevelop(unittest.TestCase):
    """A proxy-splice fixture: QQQ lists after the development window and is proxied by PRX before it."""

    DAYS = pd.bdate_range('2019-01-01', periods=800)
    DEV = (str(DAYS[300].date()), str(DAYS[499].date()))
    HOLDOUT = (str(DAYS[500].date()), None)
    LISTS = 600  # QQQ's first real close, inside the holdout

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.exp = _experiment('spliced', ['SPY', 'QQQ'], self.DEV, self.HOLDOUT, proxies={'QQQ': 'PRX'})

    def panel(self, later: float = 1.0) -> dict:
        """``later`` rescales and bends every row after the development end, including QQQ's first real close,
        which sets the splice's scale factor."""
        spy = _trend(self.DAYS, [0.001, -0.001, 0.001], 3)
        prx = _trend(self.DAYS, [-0.001, 0.0015, -0.001], 4)
        qqq = prx * 0.37
        qqq.iloc[:self.LISTS] = np.nan
        close = pd.DataFrame({'SPY': spy, 'QQQ': qqq, 'PRX': prx})
        after = close.index > pd.Timestamp(self.DEV[1])
        bend = pd.Series(np.linspace(1.0, later, after.sum()), index=close.index[after])
        close.loc[after] = close.loc[after].mul(bend, axis=0) * later
        close.loc[after, 'QQQ'] *= later  # QQQ's first real close moves against PRX: a different splice factor
        return _panel(close, seed=11)

    def run_develop(self, panel: dict, name: str):
        out = self.root / name
        out.mkdir()
        seen = []
        real_run = backtest.run

        def recording_run(prices, *args, **kwargs):
            seen.append(prices['close'].index.max())
            return real_run(prices, *args, **kwargs)

        served = lambda symbols, field=None, start=None, refresh=False: {  # noqa: E731
            f: v[list(symbols)].copy() for f, v in panel.items()}
        with patch.object(registry, 'RESULTS', out), patch.object(registry, 'TRIALS', out / 'trials.jsonl'), \
                patch.object(registry.Experiment, 'load', side_effect=lambda n: self.exp), \
                patch.object(registry.data, 'panel', side_effect=served), \
                patch.object(backtest, 'run', side_effect=recording_run):
            state = registry.develop('spliced')
            dev_seen = list(seen)
            seen.clear()
            classes = long_short.decomposition('spliced')
            with self.assertRaisesRegex(SystemExit, 'never opens a holdout'):
                long_short.decomposition('spliced', 'holdout')
        return state, classes, dev_seen, list(seen)

    def test_no_row_after_the_window_end_reaches_develop_or_the_dev_decomposition(self):
        state, classes, dev_seen, study_seen = self.run_develop(self.panel(), 'base')
        end = pd.Timestamp(self.DEV[1])
        self.assertTrue(dev_seen and study_seen)
        self.assertTrue(all(day <= end for day in dev_seen + study_seen), (dev_seen, study_seen))
        self.assertEqual(state['trials'], 1)
        self.assertEqual(state['dev_stats']['end'], self.DEV[1])
        self.assertEqual(classes['window'][1], self.DEV[1])
        self.assertEqual(classes['label'], 'development window')
        # the proxy did reach develop: QQQ (spliced from PRX) is traded in the window
        self.assertGreater(classes['classes']['equity']['long']['avg_exposure']
                           + classes['classes']['equity']['short']['avg_exposure'], 0)

    def test_development_results_do_not_depend_on_any_later_row(self):
        base, base_classes, _, _ = self.run_develop(self.panel(), 'base')
        moved, moved_classes, _, _ = self.run_develop(self.panel(later=3.0), 'moved')
        for key, value in base['dev_stats'].items():
            if isinstance(value, float):
                self.assertAlmostEqual(moved['dev_stats'][key], value, places=9, msg=key)
            else:
                self.assertEqual(moved['dev_stats'][key], value, key)
        self.assertAlmostEqual(moved['dev_dsr'], base['dev_dsr'], places=9)
        for cls, sides in base_classes['classes'].items():
            for side in ('long', 'short'):
                for key, value in sides[side].items():
                    self.assertAlmostEqual(moved_classes['classes'][cls][side][key], value, delta=2e-6,
                                           msg=(cls, side, key))

    def test_the_fixture_changes_the_splice_factor(self):
        def factor(panel):
            spliced = registry.splice_proxies(panel, {'QQQ': 'PRX'})['close']
            return spliced['QQQ'].iloc[0] / panel['close']['PRX'].iloc[0]
        self.assertNotAlmostEqual(factor(self.panel()), factor(self.panel(later=3.0)), places=3)


class PreRegistration(unittest.TestCase):
    """The committed spec is the issue's: etf-tsmom-ls's selected configuration, frozen, on 1997-2006 proxies."""

    def test_the_spec_freezes_etf_tsmom_ls_on_the_presample_windows(self):
        exp, base = registry.Experiment.load(SPEC), registry.Experiment.load('etf-tsmom-ls')
        self.assertEqual(exp.strategy, 'tsmom_ls')
        self.assertEqual(exp.universe, base.universe)
        self.assertEqual(exp.configs(), [registry.load_state('etf-tsmom-ls')['selected']])
        self.assertEqual(exp.grid, {})
        self.assertEqual((exp.dev, exp.holdout), (('1997-01-02', '2001-12-31'), ('2002-01-02', '2006-05-31')))
        self.assertLess(pd.Timestamp(exp.holdout[1]), pd.Timestamp(base.dev[0]))
        self.assertEqual((exp.cost_bps, exp.stress_cost_bps, exp.benchmark, exp.live), (3, 8, 'SPY', False))
        self.assertEqual(set(exp.borrow_rates()), {0.01})
        self.assertEqual(set(exp.proxies), set(exp.universe) - {'SPY'})
        self.assertEqual(exp.promotion, registry.DEFAULT_PROMOTION)
        self.assertIn(SPEC, long_short.EXPERIMENTS)


def setUpModule():  # synthetic tomls without `registered`: the spent-window rule is tested elsewhere (#2933)
    from tests import spent_rule
    spent_rule.off_for_module()


if __name__ == '__main__':
    unittest.main()

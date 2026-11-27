"""ADR 0042 item A (#3585): a backtest toml registered on or after ``registry.ADR_0042_FROM`` gets its develop
Deflated Sharpe on returns over T-bills, with the trials' Sharpes on the same basis; one registered before, or with
no ``registered`` date, computes exactly as before.

The synthetic cases write only to temp dirs (``TempLab``). ``CommittedResults`` reads the repo's own lab/experiments,
lab/results and trials.jsonl and writes nothing; it needs no data download.
"""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.research import metrics, registry
from tests.research.test_registry_tightening import TempLab, experiment, trial

RF = 0.05  # a flat 5% T-bill yield
DEV = ('2020-01-01', '2020-06-30')


def long_biased(mean=0.0003, sd=0.002, seed=11):
    """126 sessions whose daily mean is exactly ``mean``: about 1.5x the 5% T-bill's daily rate (0.0002)."""
    index = pd.bdate_range(DEV[0], DEV[1])
    z = np.random.default_rng(seed).normal(size=len(index))
    return pd.Series(mean + sd * (z - z.mean()) / z.std(ddof=1), index=index)


def tbill(start='2019-12-01', end='2020-08-31'):
    return pd.Series(RF, index=pd.date_range(start, end))


class DevelopBasis(TempLab):
    def setUp(self):
        super().setUp()
        self.net = long_biased()
        self.prices = {f: pd.DataFrame({'SPY': np.linspace(100, 120, len(self.net))}, index=self.net.index)
                       for f in ('open', 'high', 'low', 'close', 'volume')}

    def develop(self, exp, rf=None, tbill_source=None):
        source = tbill_source or (lambda: (_ for _ in ()).throw(OSError('no T-bill cache')))
        with patch.object(registry.Experiment, 'load', return_value=exp), \
             patch.object(registry.Experiment, 'prices', return_value=self.prices), \
             patch.object(registry, '_require_gate'), \
             patch.object(registry, '_tbill', side_effect=source), \
             patch.dict(registry.EXECUTION, guard_fixture='close'), \
             patch.object(registry, 'simulate', return_value=SimpleNamespace(net=self.net, daily=None)):
            return registry.develop(exp.name, rf=rf)

    def trial_file(self):
        return [json.loads(line) for line in registry.TRIALS.read_text().splitlines()] if registry.TRIALS.exists() else []

    def test_the_switch_is_one_date_and_keys_on_registered(self):
        self.assertEqual(registry.ADR_0042_FROM, '2026-11-24')
        for registered, basis in (('2026-11-24', 'over_tbills'), ('2027-01-05', 'over_tbills'),
                                  ('2026-11-23', 'raw'), ('', 'raw'), ('not a date', 'raw')):
            with self.subTest(registered):
                self.assertEqual(registry.dsr_basis(experiment('solo', registered=registered)), basis)
        with patch.object(registry, 'ADR_0042_FROM', None):
            self.assertEqual(registry.dsr_basis(experiment('solo', registered='2026-11-24')), 'raw')

    def test_a_long_biased_series_clears_raw_but_fails_over_tbills_from_the_date(self):
        r = self.net
        x = metrics.excess_returns(r, tbill())
        self.assertGreaterEqual(metrics.dsr(r, [0.0]), 0.90)  # one trial: the DSR is the plain PSR
        self.assertLess(metrics.dsr(x, [0.0]), 0.90)

        new = self.develop(experiment('new', registered='2026-11-24'), rf=tbill())
        self.assertEqual(new['dev_dsr_basis'], 'over_tbills')
        self.assertEqual(new['dev_dsr'], round(metrics.dsr(x, [0.0], hac=True), 4))  # ADR 0042 F too
        self.assertLess(new['dev_dsr'], 0.90)
        ok, reason = registry.dev_bar_check(experiment('new', registered='2026-11-24'), new)
        self.assertFalse(ok)
        self.assertIn('dev DSR over T-bills', reason)
        board, _, _ = registry.board_verdict(experiment('new', registered='2026-11-24'), new)
        self.assertEqual(board, 'FAIL')  # DEVELOP-FAIL: its holdout is never run
        self.assertIsNotNone(new['dev_excess'])
        rows = self.trial_file()
        self.assertEqual([row['sr_basis'] for row in rows], ['over_tbills'])
        self.assertAlmostEqual(rows[0]['sr_per_period_over_tbills'], float(x.mean() / x.std()), places=12)
        self.assertEqual(rows[0]['sr_per_period'], metrics.summary(r)['sr_per_period'])  # the raw figure stays

    def test_before_the_date_or_with_no_date_the_develop_is_exactly_as_before(self):
        r = self.net
        before = self.develop(experiment('old', registered='2026-11-23'), rf=tbill())
        undated = self.develop(experiment('undated'))  # no rf at all: the raw basis never needs one
        for state in (before, undated):
            self.assertEqual(state['dev_dsr'], round(metrics.dsr(r, [metrics.summary(r)['sr_per_period']]), 4))
            self.assertGreaterEqual(state['dev_dsr'], 0.90)
            self.assertNotIn('dev_dsr_basis', state)
            self.assertNotIn('deflation', state)
            ok, reason = registry.dev_bar_check(experiment(state['experiment']), state)
            self.assertTrue(ok)
            self.assertTrue(reason.startswith('dev DSR 0.'))
        self.assertTrue(all('sr_basis' not in row and 'sr_per_period_over_tbills' not in row
                            for row in self.trial_file()))
        strip = {'experiment', 'developed_at', 'dev_excess', 'dev_lookahead'}  # names, clocks and the rf input
        self.assertEqual({k: v for k, v in before.items() if k not in strip},
                         {k: v for k, v in undated.items() if k not in strip})

    def test_missing_tbill_coverage_refuses_before_any_trial_is_written(self):
        exp = experiment('new', registered='2026-11-24')
        cases = {'starts late': dict(rf=tbill(start='2020-03-01')),
                 'ends early': dict(rf=tbill(end='2020-04-30')),
                 'starts after the first session': dict(rf=tbill(start='2020-01-06')),
                 'a month-long gap': dict(rf=tbill().drop(pd.date_range('2020-02-01', '2020-02-29'))),
                 'empty': dict(rf=pd.Series(dtype=float)),
                 'unavailable': dict(),
                 'loaded and short': dict(tbill_source=lambda: tbill(end='2020-02-28'))}
        for label, kw in cases.items():
            with self.subTest(label), self.assertRaises(SystemExit) as caught:
                self.develop(exp, **kw)
            self.assertIn('not developed', str(caught.exception))
            self.assertIn('ADR 0042 A', str(caught.exception))
        self.assertEqual(self.trial_file(), [])
        self.assertFalse((self.results / 'new.json').exists())
        loaded = self.develop(exp, tbill_source=tbill)  # no rf passed: develop reads the cache itself
        self.assertEqual(loaded['dev_dsr_basis'], 'over_tbills')

    def test_a_family_of_raw_basis_trials_counts_in_n_and_floors_the_variance_unrecomputed(self):
        raw = [0.01, 0.12, 0.05]
        self.rows(*(trial('sib', sr, config={'k': i}) for i, sr in enumerate(raw)))
        self.toml('sib')  # same strategy: the default family (#2244), every row written before ADR 0042 A
        exp = experiment('new', registered='2026-11-24')
        self.assertEqual(registry.strategy_family(exp), ['sib'])
        thin = patch.object(registry, 'thin_grid', return_value=False)  # ADR 0042 C floors: test_registry_small_grid
        thin.start()
        self.addCleanup(thin.stop)
        state = self.develop(exp, rf=tbill())
        x = metrics.excess_returns(self.net, tbill())
        over = [self.trial_file()[-1]['sr_per_period_over_tbills']]
        floor = float(np.var(raw, ddof=1))
        self.assertEqual(state['dev_dsr'], round(metrics.dsr(x, over, n_trials=4, var_floor=floor, hac=True), 4))
        self.assertLess(state['dev_dsr'], round(metrics.dsr(x, over, hac=True), 4))  # the raw trials only tighten
        self.assertEqual(state['trials'], 4)
        self.assertEqual(state['deflation']['raw_basis']['trials'], 3)
        self.assertEqual(state['deflation']['raw_basis']['var'], floor)
        self.assertIn('not recomputed', state['deflation']['raw_basis']['note'])
        self.assertEqual({k: state['deflation'][k] for k in ('trial_family', 'experiment_trials', 'family_trials',
                                                             'n_trials', 'var_floor', 'default_family')},
                         {'trial_family': ['sib'], 'experiment_trials': 1, 'family_trials': 4, 'n_trials': 4,
                          'var_floor': floor, 'default_family': 'strategy'})
        # The sibling's rows are untouched: still raw, read raw by everything that is not this develop.
        self.assertEqual(registry.trial_srs('sib'), raw)
        # The recorded deflation reproduces the stored DSR.
        then = registry.dev_deflation(exp, state, recorded=True)
        self.assertEqual(then['basis'], 'over_tbills')  # a reader that recomputes raw returns can refuse it
        self.assertEqual(round(metrics.dsr(x, then['srs'], **then['args'], hac=then['hac']), 4), state['dev_dsr'])

    def test_a_raw_toml_in_a_family_with_over_tbills_trials_keeps_reading_raw_sharpes(self):
        self.develop(experiment('new', registered='2026-11-24'), rf=tbill())
        self.toml('new')
        old = self.develop(experiment('old'))  # default family: 'new', on the raw basis as before
        raw = [row['sr_per_period'] for row in self.trial_file()]
        self.assertEqual(old['dev_dsr'], round(metrics.dsr(self.net, raw), 4))
        self.assertNotIn('raw_basis', old['deflation'])


class CommittedResults(unittest.TestCase):
    """Golden, from committed files only: no committed results file or trial row is on the new basis, and every
    stored backtest ``dev_dsr`` reproduces from its results file and the recorded deflation, through the code path
    develop now takes. The DSR is the PSR at the luck benchmark, and the PSR's z is the Sharpe over its standard error,
    so the stored ``dev_stats.psr`` (the PSR at zero) gives it: dsr = Phi(Phi^-1(psr) (sr - sr*) / sr)."""

    TOLERANCE = 2e-4  # the stored figures are rounded; the largest gap on 2026-11-24 was 1.0e-4

    def test_no_committed_trial_row_or_toml_is_on_the_new_basis(self):
        rows = registry._trial_rows()
        self.assertFalse([r for r in rows if 'sr_basis' in r or 'sr_per_period_over_tbills' in r])
        for name in registry.list_experiments():
            exp = registry.Experiment.load(name)
            if exp.kind == 'backtest' and 'dev_dsr' in registry.load_state(name):
                with self.subTest(name):
                    self.assertEqual(registry.dsr_basis(exp), 'raw')
                    self.assertNotIn('dev_dsr_basis', registry.load_state(name))

    def test_every_stored_dev_dsr_reproduces(self):
        checked = 0
        for name in registry.list_experiments():
            exp = registry.Experiment.load(name)
            state = registry.load_state(name) if exp.kind == 'backtest' else {}
            if 'dev_dsr' not in state:
                continue
            stats = state['dev_stats']
            sr, psr = stats['sr_per_period'], stats['psr']
            d = registry.dev_deflation(exp, state, recorded=True)
            star = metrics.expected_max_sr(d['srs'], **d['args'])
            with self.subTest(name):
                self.assertEqual(d['basis'], 'raw')
                self.assertNotIn('raw_basis', d)
                if not sr or not 1e-12 < psr < 1 - 1e-12:  # a saturated PSR carries no z to rebuild from
                    self.assertLessEqual(state['dev_dsr'], round(psr, 4))
                    continue
                expected = metrics.N.cdf(metrics.N.inv_cdf(psr) * (sr - star) / sr)
                self.assertAlmostEqual(state['dev_dsr'], expected, delta=self.TOLERANCE)
                checked += 1
        self.assertGreater(checked, 100)


if __name__ == '__main__':
    unittest.main()

"""Synthetic-only holdout source guards; no experiment, cache, outcome or network reads."""
import copy
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pandas as pd

from lab.research import registry


MISSING = object()


class HoldoutFixture(unittest.TestCase):
    """The synthetic perps experiment and its patches; the tests are in the subclasses."""
    PANEL = ('2020-01-01', '2020-01-10')   # the price calendar (first and last day)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        specs = self.root / 'specs'
        specs.mkdir()
        (specs / 'synthetic.toml').write_text('synthetic spec bytes; never parsed')
        self.exp = registry.Experiment(
            name='synthetic', hypothesis='synthetic funding guard', strategy='funding_fixture',
            universe=['BTC/USD', 'ETH/USD'], benchmark=registry.EQUAL_WEIGHT,
            dev=('2020-01-01', '2020-01-04'), holdout=('2020-01-05', None),
            instrument='perp', promotion=registry.DEFAULT_PROMOTION.copy())
        self.index = pd.date_range(*self.PANEL)
        close = pd.DataFrame(100.0, index=self.index, columns=self.exp.universe)
        self.prices = {key: close.copy() for key in ('open', 'high', 'low', 'close', 'volume')}
        self.sources = dict.fromkeys(self.exp.universe, 'binance')
        self.stats = dict(sharpe=2.0, sr_per_period=.2, t_stat=3.0, max_dd=-.05,
                          days=500, alpha_t=3.0, beta=.2, cagr=.1)
        self.strategy = Mock(return_value=close * 0)
        self.run = Mock(side_effect=self.backtest)
        self.summary = Mock(side_effect=lambda *args: self.stats.copy())
        self.benchmark = Mock(return_value=pd.Series(.01, index=self.index))
        self.get_funding = Mock(side_effect=self.rates)
        self.publish = Mock(wraps=registry.baselines.publish)
        for patcher in [
            patch.object(registry, 'RESULTS', self.root),
            patch.object(registry, 'TRIALS', self.root / 'trials.jsonl'),
            patch.object(registry, 'EXPERIMENTS', specs),
            patch.object(registry.Experiment, 'load', return_value=self.exp),
            patch.object(self.exp, 'prices', return_value=self.prices),
            patch.object(self.exp, 'benchmark_returns', self.benchmark),
            patch.object(registry.data, 'panel', side_effect=AssertionError('no data reads')),
            patch.object(registry.data, 'funding', self.get_funding),
            patch.object(registry.data, 'funding_label', create=True,
                         side_effect=AssertionError('no process-global funding provenance')),
            patch.object(registry.data, 'DATA_VERSION', 2),
            patch.dict(registry.STRATEGIES, funding_fixture=self.strategy),
            patch.dict(registry.EXECUTION, funding_fixture='close'),
            patch.object(registry.backtest, 'run', self.run),
            patch.object(registry.metrics, 'summary', self.summary),
            patch.object(registry.metrics, 'equity_curve', return_value=[]),
            patch.object(registry.baselines, 'publish', self.publish),
            patch.object(registry, '_checkout_provenance', return_value=('a' * 40, 'pinned')),
            patch.object(registry, '_LOADED_PROVENANCE', ('a' * 40, 'pinned')),
        ]:
            patcher.start()
            self.addCleanup(patcher.stop)
        registry.TRIALS.write_text('{"synthetic_existing_trial": true}\n')
        self.seed()

    def rates(self, symbol):
        out = pd.Series(.0001, index=self.index)
        if self.sources[symbol] is not MISSING:
            out.attrs['source'] = self.sources[symbol]
        return out

    def backtest(self, trade, target, execution, cost, borrow, funding):
        daily = pd.DataFrame({'net': .01}, index=self.index)
        if funding is not None:
            daily.attrs.update(funding.attrs)
        return SimpleNamespace(net=daily['net'], daily=daily)

    def seed(self, source=MISSING, previous=None):
        state = {'selected': {}, 'dev_dsr': .99, 'trials': 1, 'dev_stats': {}}
        if source is not MISSING:
            state['dev_stats']['funding_source'] = source
        if previous is not None:
            state['holdout'] = copy.deepcopy(previous)
        registry._save_state(self.exp.name, state)

    def evaluate(self, **kwargs):
        return registry.holdout(self.exp.name, **kwargs)

    def assert_refused(self, **kwargs):
        path = registry._state_path(self.exp.name)
        before = path.read_bytes(), registry.TRIALS.read_bytes()
        with patch.object(registry, '_save_state', wraps=registry._save_state) as save:
            with self.assertRaises(SystemExit):
                self.evaluate(**kwargs)
            save.assert_not_called()
        for operation in (self.strategy, self.run, self.benchmark, self.summary, self.publish):
            operation.assert_not_called()
        self.assertEqual((path.read_bytes(), registry.TRIALS.read_bytes()), before)


class FundingSourceHoldout(HoldoutFixture):
    def test_legacy_binance_resolves_once_and_reuses_frame_for_base_stress_and_baseline(self):
        with patch.object(self.exp, 'funding', wraps=self.exp.funding) as load:
            state = self.evaluate()
        load.assert_called_once()
        self.assertEqual(self.get_funding.call_count, 2)  # one request per symbol, not per simulation
        self.assertEqual(self.run.call_count, 2)
        base, stress = [call.args[-1] for call in self.run.call_args_list]
        self.assertIs(base, stress)
        self.assertEqual(base.attrs['funding_source'], 'binance')
        self.assertEqual(state['holdout']['funding_comparison'], {
            'development': 'binance', 'holdout': 'binance', 'development_source_assumed': True,
            'status': 'comparable', 'override': None})
        self.assertEqual(state['verdict'], 'PASS')
        for label in ('base', 'stress'):
            self.assertEqual(state['holdout'][label]['funding_source'], 'binance')
        payload = registry.baselines.read(state['holdout']['baseline'], self.root / 'baselines')['payload']
        self.assertEqual(payload['cost']['funding_source'], 'binance')
        self.assertEqual(payload['cost']['funding_comparison']['status'], 'comparable')
        self.assertEqual(payload['inputs']['hashes']['funding'], registry.baselines.frame_hash(stress))
        self.assertFalse(payload['contaminated'])

    def test_source_mismatch_refuses_before_any_holdout_outcomes(self):
        self.sources = dict.fromkeys(self.exp.universe, 'okx')
        self.assert_refused()

    def test_force_does_not_authorize_funding_mismatch(self):
        self.sources = dict.fromkeys(self.exp.universe, 'okx')
        self.assert_refused(force=True)

    def test_mixed_label_order_is_not_a_source_change(self):
        self.sources['ETH/USD'] = 'okx'
        self.seed('ETH/USD=okx BTC/USD=binance')
        state = self.evaluate()
        self.assertEqual(state['verdict'], 'PASS')
        self.assertEqual(state['holdout']['funding_comparison']['development'],
                         'BTC/USD=binance ETH/USD=okx')

    def test_matching_okx_is_comparable_but_swapping_mixed_venues_is_not(self):
        self.sources = dict.fromkeys(self.exp.universe, 'okx')
        self.seed('okx')
        self.assertEqual(self.evaluate()['verdict'], 'PASS')
        for operation in (self.strategy, self.run, self.benchmark, self.summary, self.publish):
            operation.reset_mock()
        self.sources = {'BTC/USD': 'okx', 'ETH/USD': 'binance'}
        self.seed('BTC/USD=binance ETH/USD=okx')
        self.assert_refused()

    def test_changed_or_missing_symbols_and_duplicate_labels_refuse(self):
        for source in ('BTC/USD=binance SOL/USD=okx', 'BTC/USD=binance',
                       'BTC/USD=binance BTC/USD=binance ETH/USD=okx',
                       'BTC/USD=binance ETH/USD=unknown'):
            with self.subTest(source=source):
                self.seed(source)
                self.assert_refused(allow_funding_source_change='binance')

    def test_explicit_invalid_development_source_is_not_legacy_binance(self):
        for source in (None, '', 'unknown', 'Binance', 1, {}, ' binance '):
            with self.subTest(source=source):
                self.seed(source)
                self.assert_refused(allow_funding_source_change='binance')

    def test_unknown_or_unlabelled_current_source_is_not_overridable(self):
        for source in (MISSING, None, '', 'unknown', 'future-venue', {'source': 'okx'}):
            with self.subTest(source=source):
                self.sources['ETH/USD'] = source
                self.assert_refused(allow_funding_source_change='binance')

    def test_unlabelled_or_incomplete_current_frame_refuses(self):
        frames = [pd.DataFrame(.001, index=self.index, columns=self.exp.universe),
                  pd.DataFrame(.001, index=self.index, columns=['BTC/USD'])]
        frames[1].attrs['funding_source'] = 'binance'
        for frame in frames:
            with self.subTest(columns=list(frame)), patch.object(self.exp, 'funding', return_value=frame):
                self.assert_refused(allow_funding_source_change='binance')

    def test_override_must_name_the_actual_resolved_source(self):
        self.sources = dict.fromkeys(self.exp.universe, 'okx')
        for override in ('binance', 'unknown', '', 'BTC/USD=okx'):
            with self.subTest(override=override):
                self.assert_refused(allow_funding_source_change=override)

    def test_specific_override_records_contamination_and_cannot_pass_or_incubate_on_reassess(self):
        self.sources = dict.fromkeys(self.exp.universe, 'okx')
        state = self.evaluate(allow_funding_source_change='okx')
        hold = state['holdout']
        self.assertEqual(hold['looks'], 1)  # do not invent an extra look
        self.assertEqual(hold['funding_comparison']['override'], 'okx')
        self.assertEqual(hold['funding_comparison']['status'], 'incomparable')
        self.assertTrue(hold['funding_source_contaminated'])
        payload = registry.baselines.read(hold['baseline'], self.root / 'baselines')['payload']
        self.assertTrue(payload['contaminated'])
        self.assertEqual(payload['cost']['funding_source'], 'okx')
        self.assertTrue(payload['cost']['funding_source_contaminated'])
        for alpha in (3.0, .75):
            state['holdout']['stress']['alpha_t'] = alpha
            registry._save_state(self.exp.name, state)
            with patch.object(registry, 'list_experiments', return_value=[self.exp.name]):
                self.assertEqual(registry.reassess(), {self.exp.name: 'FAIL'})
        self.assertEqual(registry.TRIALS.read_text(), '{"synthetic_existing_trial": true}\n')

    def test_matching_override_records_request_without_contaminating_comparable_evidence(self):
        state = self.evaluate(allow_funding_source_change='binance')
        hold = state['holdout']
        self.assertEqual(hold['funding_comparison']['override'], 'binance')
        self.assertEqual(hold['funding_comparison']['status'], 'comparable')
        self.assertFalse(hold.get('funding_source_contaminated', False))
        self.assertEqual(hold['looks'], 1)
        self.assertEqual(state['verdict'], 'PASS')
        payload = registry.baselines.read(hold['baseline'], self.root / 'baselines')['payload']
        self.assertFalse(payload['contaminated'])
        self.assertFalse(payload['cost']['funding_source_contaminated'])
        with patch.object(registry, 'list_experiments', return_value=[self.exp.name]):
            self.assertEqual(registry.reassess(), {self.exp.name: 'PASS'})

    def test_override_does_not_replace_force_or_reset_contamination_after_data_revision(self):
        self.sources = dict.fromkeys(self.exp.universe, 'okx')
        state = self.evaluate(allow_funding_source_change='okx')
        previous = copy.deepcopy(state['holdout'])
        for operation in (self.strategy, self.run, self.benchmark, self.summary, self.publish):
            operation.reset_mock()
        self.assert_refused(allow_funding_source_change='okx')
        # Even a new matching dev source and DATA_VERSION must retain the source-contaminated history.
        state['dev_stats']['funding_source'] = 'okx'
        registry._save_state(self.exp.name, state)
        with patch.object(registry.data, 'DATA_VERSION', 3):
            self.assert_refused()
            revised = self.evaluate(force=True)
        self.assertEqual(revised['holdout']['looks'], 2)
        self.assertEqual(revised['verdict'], 'FAIL')
        self.assertTrue(revised['holdout']['funding_source_contaminated'])
        self.assertEqual(revised['previous_holdouts'], [previous])

    def test_source_rejection_leaves_prior_data_version_evidence_untouched(self):
        previous = {'at': 'synthetic-old', 'looks': 1, 'config': {}, 'data_version': 1,
                    'stress': self.stats.copy()}
        self.seed(previous=previous)
        self.sources = dict.fromkeys(self.exp.universe, 'okx')
        self.assert_refused(force=True)

    def test_unaffected_data_revision_still_gets_one_clean_relook(self):
        previous = {'at': 'synthetic-old', 'looks': 1, 'config': {}, 'data_version': 1,
                    'stress': self.stats.copy()}
        self.seed(previous=previous)
        state = self.evaluate()
        self.assertEqual(state['holdout']['looks'], 1)
        self.assertEqual(state['verdict'], 'PASS')
        self.assertEqual(state['previous_holdouts'], [previous])

    def test_spot_does_not_lookup_funding_or_add_provenance(self):
        self.exp.instrument = 'spot'
        state = self.evaluate()
        self.get_funding.assert_not_called()
        self.assertNotIn('funding_comparison', state['holdout'])
        payload = registry.baselines.read(state['holdout']['baseline'], self.root / 'baselines')['payload']
        self.assertNotIn('funding_source', payload['cost'])
        self.assertEqual(payload['cost']['funding'], 'not_applicable')

    def test_funding_frame_preserves_normalization_and_series_bound_provenance(self):
        late = pd.Series([.001, .002], index=self.index[-2:])
        late.attrs['source'] = 'okx'
        early = self.rates('BTC/USD')
        with patch.object(registry.data, 'funding', side_effect=[early, late]):
            frame = self.exp.funding(self.index)
        self.assertEqual(frame.attrs, {'funding_source': 'BTC/USD=binance ETH/USD=okx',
                                       'funding_from': '2020-01-09',
                                       'base_rate_dates': tuple(str(d.date()) for d in self.index[:-2])})
        self.assertEqual(frame['ETH/USD'].iloc[0], 3 * registry.data.PERP_BASE_FUNDING)
        self.assertEqual(frame['ETH/USD'].iloc[-1], .002)

    def test_cli_forwards_explicit_source_separately_from_force(self):
        from lab import __main__ as cli
        fixture = {'holdout': {'stress': self.stats, 'benchmark': self.stats},
                   'verdict': 'FAIL', 'reasons': ['synthetic']}
        with patch.object(registry, 'holdout', return_value=fixture) as holdout, redirect_stdout(StringIO()):
            self.assertEqual(cli.main(['holdout', 'synthetic', '--force',
                                       '--allow-funding-source-change', 'okx']), 0)
        holdout.assert_called_once_with('synthetic', True, allow_funding_source_change='okx')


class FundingGapWindow(HoldoutFixture):
    """#473: a window with days on which a symbol has no print is priced at the base funding rate on those days. The
    holdout refuses it before any outcome unless forced, and records the flag; develop records it for the dev window."""

    def setUp(self):
        self.first_print = {}   # symbol -> first day with prints (default: the whole index)
        super().setUp()
        self.summary.side_effect = lambda r, daily=None, *rest: {
            **self.stats, **({k: daily.attrs[k] for k in ('funding_source', 'funding_from') if k in daily.attrs}
                             if daily is not None else {})}

    def rates(self, symbol):
        out = super().rates(symbol)
        first = self.first_print.get(symbol)
        return out if first is None else out.loc[first:]

    def test_holdout_starting_before_funding_from_is_refused_without_force(self):
        self.first_print['ETH/USD'] = '2020-01-07'   # holdout starts 2020-01-05: two days at the base rate
        self.assert_refused()

    def test_a_forced_look_records_the_gap_and_counts_one_look(self):
        self.first_print['ETH/USD'] = '2020-01-07'
        state = self.evaluate(force=True)
        hold = state['holdout']
        gap = {'window': ['2020-01-05', None], 'funding_from': '2020-01-07', 'base_rate_days': 2, 'window_days': 6}
        self.assertEqual(hold['funding_gap'], gap)
        self.assertEqual(hold['looks'], 1)
        self.assertEqual(hold['stress']['funding_from'], '2020-01-07')
        payload = registry.baselines.read(hold['baseline'], self.root / 'baselines')['payload']
        self.assertEqual(payload['cost']['funding_gap'], gap)

    def test_a_symbol_without_prints_is_a_gap_over_the_whole_window(self):
        self.first_print['ETH/USD'] = '2030-01-01'   # no print at all: funding_from is unknown
        self.assert_refused()
        hold = self.evaluate(force=True)['holdout']
        self.assertEqual(hold['funding_gap'], {'window': ['2020-01-05', None], 'funding_from': None,
                                               'base_rate_days': 6, 'window_days': 6})

    def test_a_window_inside_the_funding_history_is_not_flagged(self):
        self.first_print['ETH/USD'] = '2020-01-05'   # prints from the holdout's first day
        state = self.evaluate()
        self.assertNotIn('funding_gap', state['holdout'])
        payload = registry.baselines.read(state['holdout']['baseline'], self.root / 'baselines')['payload']
        self.assertNotIn('funding_gap', payload['cost'])

    def test_develop_flags_a_dev_window_before_funding_from(self):
        self.first_print['BTC/USD'] = '2020-01-03'   # dev is 2020-01-01..04: two days at the base rate
        state = registry.develop(self.exp.name)
        self.assertEqual(state['dev_stats']['funding_from'], '2020-01-03')
        self.assertEqual(state['dev_funding_gap'], {'window': ['2020-01-01', '2020-01-04'],
                                                    'funding_from': '2020-01-03',
                                                    'base_rate_days': 2, 'window_days': 4})
        self.first_print.clear()                      # a later run inside the history clears the flag
        self.assertNotIn('dev_funding_gap', registry.develop(self.exp.name))

    def test_spot_develop_records_no_funding_gap(self):
        self.exp.instrument = 'spot'
        self.assertNotIn('dev_funding_gap', registry.develop(self.exp.name))

    def test_window_bounds_and_counts(self):
        index = pd.date_range('2021-12-30', periods=20)

        def frame(index, base_rate, funding_from):
            out = pd.DataFrame({'BTC/USD': .0003}, index=index)
            out.attrs.update(base_rate_dates=tuple(str(d.date()) for d in index[:base_rate]), funding_from=funding_from)
            return out

        self.assertIsNone(registry._funding_gap(('2022-01-05', None), frame(index, 6, '2022-01-05')))
        self.assertIsNone(registry._funding_gap(('2021-01-01', None), frame(index, 0, '2021-12-30')))  # none filled
        self.assertEqual(registry._funding_gap(('2022-01-01', '2022-01-10'), frame(index, 20, None)),
                         {'window': ['2022-01-01', '2022-01-10'], 'funding_from': None,
                          'base_rate_days': 10, 'window_days': 10})
        utc = registry._funding_gap(('2022-01-01', None), frame(index.tz_localize('UTC'), 4, '2022-01-03'))
        self.assertEqual((utc['base_rate_days'], utc['window_days']), (2, 18))
        with self.assertRaises(ValueError):   # a frame that does not say which days were filled
            registry._funding_gap(('2022-01-01', None), pd.DataFrame({'BTC/USD': .0003}, index=index))


class FundingGapPrintIsland(HoldoutFixture):
    """#473, RISK BLOCK at 96e1a1f: OKX's archive holds September 2021 and then nothing until 2022-01-16, so
    ``funding_from`` is 2022-01-16. The September prints price their own days: those are not base-rate days, and a
    window inside them is not flagged. 96e1a1f counted every day before ``funding_from`` (30 here, 137 below)."""
    PANEL = ('2021-09-01', '2022-01-17')   # 139 days: 30 September prints, 107 without, 2 January prints

    def rates(self, symbol):
        out = super().rates(symbol)
        return out[(out.index <= '2021-09-30') | (out.index >= '2022-01-16')]

    def payload(self, hold):
        return registry.baselines.read(hold['baseline'], self.root / 'baselines')['payload']

    def test_a_september_2021_window_has_zero_base_rate_days(self):
        self.exp.holdout = ('2021-09-01', '2021-09-30')
        with patch.dict(registry.SHORT_HOLDOUT_ALLOWLIST, {self.exp.name: 'fixture: a 30-day window'}):
            hold = self.evaluate()['holdout']   # not refused: every day is priced from prints
        self.assertNotIn('funding_gap', hold)
        self.assertNotIn('funding_gap', self.payload(hold)['cost'])
        frame = self.run.call_args.args[-1]
        self.assertEqual(frame.attrs['funding_from'], '2022-01-16')
        self.assertEqual(frame.loc['2021-09-01':'2021-09-30'].to_numpy().tolist(), [[.0001, .0001]] * 30)

    def test_a_window_across_the_archive_gap_counts_only_the_107_filled_days(self):
        self.exp.holdout = ('2021-09-01', None)
        self.assert_refused()
        hold = self.evaluate(force=True)['holdout']
        gap = {'window': ['2021-09-01', None], 'funding_from': '2022-01-16', 'base_rate_days': 107, 'window_days': 139}
        self.assertEqual(hold['funding_gap'], gap)
        self.assertEqual(self.payload(hold)['cost']['funding_gap'], gap)

    def test_develop_counts_the_same_days(self):
        self.exp.holdout = ('2022-01-18', None)  # after both develop windows (#3537)
        self.exp.dev = ('2021-09-01', '2021-09-30')
        self.assertNotIn('dev_funding_gap', registry.develop(self.exp.name))
        self.exp.dev = ('2021-09-01', '2022-01-17')
        self.assertEqual(registry.develop(self.exp.name)['dev_funding_gap'],
                         {'window': ['2021-09-01', '2022-01-17'], 'funding_from': '2022-01-16',
                          'base_rate_days': 107, 'window_days': 139})


def setUpModule():  # synthetic tomls without `registered`: the spent-window rule is tested elsewhere (#2933)
    from tests import spent_rule
    spent_rule.off_for_module()


if __name__ == '__main__':
    unittest.main()

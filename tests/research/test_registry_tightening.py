"""#623 registry tightening: pinned-forward holdout guard, trial_family deflation, explicit-N deflation, tighten-only
[promotion] (#516) and no live discovery/family tomls. Every change only tightens; no existing verdict changes.

The synthetic cases write only to temp dirs. The Golden cases read the repo's own lab/experiments and lab/results and
write nothing.
"""
import hashlib
import json
import math
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.research import baselines, local_ideas, metrics, registry

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = json.loads((ROOT / 'tests' / 'fixtures' / 'registry_golden_623.json').read_text())
# Committed tomls that declare a trial_family (#623), each in its own pre-registration; every other toml has none.
# crypto-perp-trend-ls-funding-filter (#616 A5) counts crypto-trend-ls-perp's trials: the same rule on overlapping data.
DECLARED_FAMILIES = {'etf-sma-trend-volmanaged-presample-replication': [
                         'etf-sma-trend', 'etf-sma-trend-volmanaged', 'etf-sma-trend-presample-replication',
                         'etf-sma-trend-atr-stop', 'etf-sma-trend-ls', 'sma-trend-broad-replication'],
                     'crypto-trend-basket-forward-demo-costs': [
                         'crypto-trend', 'crypto-trend-basket', 'crypto-trend-atr-stop', 'crypto-trend-basket-atr-stop',
                         'crypto-trend-basket-voltarget', 'crypto-trend-presample-replication'],
                     'crypto-perp-trend-ls-funding-filter': ['crypto-trend-ls-perp'],
                     'crypto-trend-basket-voltarget': ['crypto-trend-basket', 'crypto-trend-basket-atr-stop'],
                     'curve-slope-sector-tilt': ['treasury-curve-duration'],
                     'sector-52w-high-rotation': ['sector-momentum', 'sector-rs-ls'],
                     'bond-equity-cross-momentum': ['etf-tsmom', 'etf-sma-trend'],
                     'country-value-reversal-ls': ['country-momentum-ls', 'stock-reversal-ls', 'low-52w-rebound-etf'],
                     'growth-trend-equity-timing': ['etf-sma-trend', 'sma-trend-broad-replication',
                                                    'credit-spread-equity-filter'],
                     'macro-momentum-duration': ['treasury-curve-duration'],
                     'month-end-rebalancing-flow': ['etf-tsmom', 'turn-of-month'],
                     'copper-gold-duration': ['treasury-curve-duration', 'macro-momentum-duration'],
                     'breakeven-tips-rotation': ['treasury-curve-duration', 'macro-momentum-duration',
                                                 'copper-gold-duration'],
                     'high-yield-credit-trend': ['credit-spread-equity-filter', 'treasury-curve-duration',
                                                 'macro-momentum-duration', 'copper-gold-duration',
                                                 'breakeven-tips-rotation'],
                     'inflation-momentum-commodities': ['commodity-trend-carry-ls', 'macro-momentum-duration'],
                     'treasury-auction-cycle': ['treasury-curve-duration', 'macro-momentum-duration',
                                                'copper-gold-duration', 'breakeven-tips-rotation'],
                     'fomc-cycle-even-weeks': ['pre-fomc', 'turn-of-month', 'halloween'],
                     'stock-bond-correlation-hedge': ['treasury-curve-duration', 'macro-momentum-duration',
                                                      'copper-gold-duration', 'breakeven-tips-rotation',
                                                      'treasury-auction-cycle'],
                     'credit-filter-post-holdout-era': ['credit-spread-equity-filter'],
                     'crypto-fear-greed-bitcoin-carry': ['crypto-trend', 'crypto-risk-regime', 'bitcoin-hash-ribbons',
                                                         'bitcoin-mvrv-valuation', 'stablecoin-supply-bitcoin',
                                                         'bitcoin-network-growth', 'us-m2-bitcoin',
                                                         'coinbase-premium-bitcoin', 'eth-btc-ratio-rotation'],
                     'bitcoin-leads-nasdaq': ['credit-spread-equity-filter', 'growth-trend-equity-timing',
                                              'oil-shock-equity-timing', 'fed-policy-stance-equity',
                                              'consumer-sentiment-contrarian', 'fed-net-liquidity-equity'],
                     'fed-net-liquidity-equity': ['credit-spread-equity-filter', 'growth-trend-equity-timing',
                                                  'oil-shock-equity-timing', 'fed-policy-stance-equity',
                                                  'consumer-sentiment-contrarian'],
                     'stablecoin-supply-bitcoin': ['crypto-trend', 'crypto-risk-regime', 'bitcoin-hash-ribbons',
                                                   'bitcoin-mvrv-valuation'],
                     'bitcoin-network-growth': ['crypto-trend', 'crypto-risk-regime', 'bitcoin-hash-ribbons',
                                                'bitcoin-mvrv-valuation', 'stablecoin-supply-bitcoin'],
                     'us-m2-bitcoin': ['crypto-trend', 'crypto-risk-regime', 'bitcoin-hash-ribbons',
                                       'bitcoin-mvrv-valuation', 'stablecoin-supply-bitcoin', 'bitcoin-network-growth'],
                     'coinbase-premium-bitcoin': ['crypto-trend', 'crypto-risk-regime', 'bitcoin-hash-ribbons',
                                                  'bitcoin-mvrv-valuation', 'stablecoin-supply-bitcoin',
                                                  'bitcoin-network-growth', 'us-m2-bitcoin'],
                     'eth-btc-ratio-rotation': ['crypto-trend', 'crypto-risk-regime', 'bitcoin-hash-ribbons',
                                                'bitcoin-mvrv-valuation', 'stablecoin-supply-bitcoin',
                                                'bitcoin-network-growth', 'us-m2-bitcoin', 'coinbase-premium-bitcoin'],
                     'bitcoin-mvrv-valuation': ['crypto-trend', 'crypto-risk-regime', 'bitcoin-hash-ribbons'],
                     'consumer-sentiment-contrarian': ['credit-spread-equity-filter', 'growth-trend-equity-timing',
                                                       'oil-shock-equity-timing', 'fed-policy-stance-equity'],
                     'bitcoin-hash-ribbons': ['crypto-trend', 'crypto-risk-regime'],
                     'cot-hedging-pressure-commodities': ['commodity-trend-carry-ls',
                                                          'inflation-momentum-commodities'],
                     'fed-policy-stance-equity': ['credit-spread-equity-filter', 'growth-trend-equity-timing',
                                                  'oil-shock-equity-timing'],
                     'factor-etf-momentum': ['sector-momentum', 'sector-rs-ls', 'sector-52w-high-rotation',
                                             'sector-residual-momentum'],
                     'sector-residual-momentum': ['sector-momentum', 'sector-rs-ls', 'sector-52w-high-rotation'],
                     'golden-cross-etf': ['etf-sma-trend'],
                     'llm-news-tone': ['news-drift-big-names'],
                     'macd-trend-etf': ['etf-sma-trend'],
                     'kama-trend-etf': ['etf-sma-trend'],
                     'high-52w-trend-etf': ['etf-sma-trend', 'sector-52w-high-rotation', 'stock-52w-high-ls'],
                     'low-52w-rebound-etf': ['ibs-reversion', 'rsi2-pullback', 'stock-reversal-ls', 'etf-sma-trend'],
                     'stock-ml-gbrt-rank': ['stock-momentum-ls', 'stock-reversal-ls', 'stock-52w-high-ls',
                                            'three-pillar-score'],
                     'etf-sma-trend-forecast-volmanaged': ['etf-sma-trend', 'etf-sma-trend-volmanaged',
                                                           'etf-sma-trend-presample-replication',
                                                           'etf-sma-trend-atr-stop', 'etf-sma-trend-ls',
                                                           'sma-trend-broad-replication'],
                     # the local idea loop's first developed ideas (#2305): invalid specs, kept as the record
                     'etf-sma-trend-replication': ['etf-sma-trend', 'etf-sma-trend-volmanaged',
                                                   'etf-sma-trend-presample-replication', 'etf-sma-trend-atr-stop',
                                                   'etf-sma-trend-ls', 'sma-trend-broad-replication',
                                                   'etf-sma-trend-volmanaged-presample-replication'],
                     'gold-real-rate-timing-replication-2': ['gold-real-rate-timing'],
                     # #2454: the options experiments that saw its 2018+ holdout or its VRP idea
                     'spy-vol-regime': ['spy-putwrite-vrp', 'options-strategy-indices', 'options-sentiment-timing',
                                        'vix-term-regime-ls', 'vol-carry', 'spy-vrp-timing']}
# Explicit [deflation] settings a committed toml declares (n_trials when its trial_family toml was not on develop yet).
DECLARED_DEFLATION = {'vol-managed-efa-replication': {'n_trials': 4}}
STRONG = {'sharpe': 2.0, 'sr_per_period': 0.2, 't_stat': 3.0, 'max_dd': -0.05, 'days': 500,
          'alpha_t': 3.0, 'beta': 0.2}


def reference_expected_max_sr(srs):
    """lab.research.metrics.expected_max_sr as it was before #623 (the default path must stay bit-identical)."""
    n = len(srs)
    if n < 2:
        return 0.0
    var = float(np.var(srs, ddof=1))
    return math.sqrt(var) * ((1 - metrics.EULER) * metrics.N.inv_cdf(1 - 1 / n)
                             + metrics.EULER * metrics.N.inv_cdf(1 - 1 / (n * math.e)))


def inputs_sha256(name):
    """The hash the golden snapshot recorded: the toml, the results file and a study's own results file."""
    h = hashlib.sha256()
    exp = registry.Experiment.load(name)
    paths = [registry.EXPERIMENTS / f'{name}.toml', registry.RESULTS / f'{name}.json']
    if exp.kind != 'backtest' and exp.study:
        paths.append(registry.RESULTS / f'{exp.study}.json')
    for p in paths:
        h.update(p.name.encode()); h.update(b'\0')
        h.update(p.read_bytes() if p.exists() else b'<absent>'); h.update(b'\0')
    return h.hexdigest()


def digest(root: Path) -> dict:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob('*')) if p.is_file()}


def experiment(name='synthetic', **kw):
    base = dict(name=name, hypothesis='offline fixture', strategy='guard_fixture', universe=['SPY'],
                benchmark='SPY', dev=('2020-01-01', '2020-06-30'), holdout=('2020-07-01', None),
                fixed={'window': 2}, promotion=dict(registry.DEFAULT_PROMOTION))
    promotion = kw.pop('promotion', {})
    base.update(kw)
    base['promotion'] = {**registry.DEFAULT_PROMOTION, **promotion}
    return registry.Experiment(**base)


class TempLab(unittest.TestCase):
    """Temp RESULTS, TRIALS and EXPERIMENTS; nothing touches the repo."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.results, self.experiments = root / 'results', root / 'experiments'
        self.results.mkdir()
        self.experiments.mkdir()
        for name, value in [('RESULTS', self.results), ('TRIALS', self.results / 'trials.jsonl'),
                            ('EXPERIMENTS', self.experiments)]:
            patcher = patch.object(registry, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def toml(self, name, extra='', holdout='["2020-07-01"]', kind=None, live=None, strategy='guard_fixture'):
        text = (f'hypothesis = "fixture"\nstrategy = "{strategy}"\nuniverse = ["SPY"]\nbenchmark = "SPY"\n'
                f'dev = ["2020-01-01", "2020-06-30"]\nholdout = {holdout}\n')
        if kind:
            text += f'kind = "{kind}"\n'
        if live is not None:
            text += f'live = {str(live).lower()}\n'
        (self.experiments / f'{name}.toml').write_text(text + extra)

    def rows(self, *rows):
        registry.TRIALS.write_text(''.join(json.dumps(r) + '\n' for r in rows))


def declared_family(name):
    """The family a committed toml must declare: its DECLARED_FAMILIES entry, else the local idea loop's rule for a
    toml the loop wrote (lab.research.local_ideas.loop_family, #2310), else none."""
    return DECLARED_FAMILIES.get(name) or local_ideas.loop_family(name) or []


# --------------------------------------------------------------------------- golden: nothing existing changes
class Golden(unittest.TestCase):
    """The repo's own 48 experiments: identical verdicts, reasons and DSRs, and nothing written."""

    def test_the_snapshot_covers_the_48_experiments(self):
        self.assertEqual(len(GOLDEN['experiments']), 48)
        self.assertEqual({n: r['verdict'] for n, r in GOLDEN['experiments'].items()
                          if r['verdict'] in ('PASS', 'INCUBATE')},
                         {'crypto-trend': 'INCUBATE', 'crypto-trend-atr-stop': 'PASS', 'crypto-trend-basket': 'INCUBATE',
                          'crypto-trend-basket-atr-stop': 'PASS', 'etf-sma-trend': 'PASS',
                          'etf-sma-trend-volmanaged': 'PASS', 'etf-tsmom-ls': 'PASS', 'perp-funding-carry': 'PASS',
                          'sma-trend-broad-replication': 'PASS'})

    def test_regenerated_leaderboard_has_identical_verdicts_and_dsrs(self):
        before = digest(registry.RESULTS)
        board = registry.leaderboard(write=False)
        self.assertEqual(digest(registry.RESULTS), before)  # regenerated in memory only
        rows = {r['experiment']: json.loads(json.dumps(r, default=str)) for r in board['experiments']}
        compared = 0
        for name, gold in GOLDEN['experiments'].items():
            if name not in rows or inputs_sha256(name) != gold['inputs_sha256']:
                continue  # re-run or edited since the snapshot: no longer the golden input
            with self.subTest(name):
                row = rows[name]
                self.assertEqual((row['verdict'], row.get('dev_dsr'), row.get('reasons')),
                                 (gold['verdict'], gold['dev_dsr'], gold['reasons']))
                compared += 1
        self.assertGreater(compared, 0)

    def test_every_committed_toml_passes_the_gate_and_keeps_its_live_flag(self):
        import tomllib
        for name in registry.list_experiments():
            with self.subTest(name):
                exp = registry.Experiment.load(name)
                self.assertEqual(registry.gate_problems(exp), [])
                raw = tomllib.loads((registry.EXPERIMENTS / f'{name}.toml').read_text())
                self.assertIs(exp.live, raw.get('live', True))
                self.assertEqual(exp.promotion, {**registry.DEFAULT_PROMOTION, **raw.get('promotion', {})})
                self.assertEqual((exp.trial_family, exp.deflation), (declared_family(name),
                                                                     DECLARED_DEFLATION.get(name, {})))

    def test_saved_holdout_verdicts_recompute_identically(self):
        checked = 0
        for name in registry.list_experiments():
            exp = registry.Experiment.load(name)
            state = registry.load_state(name) if exp.kind == 'backtest' else {}
            if state.get('holdout'):
                with self.subTest(name):
                    self.assertEqual(registry.verdict(exp, state), (state['verdict'], state['reasons']))
                checked += 1
        self.assertGreater(checked, 30)

    def test_dsr_inputs_are_unchanged(self):
        for name in registry.list_experiments():
            rows = registry.trial_rows(name)
            if not rows or registry.Experiment.load(name).kind != 'backtest':
                continue
            with self.subTest(name):
                srs = registry.trial_srs(name)
                own = [r['sr_per_period'] for r in rows]
                self.assertEqual(registry.trial_srs(name, family=[]), own)  # own rows, family or not
                family = declared_family(name)
                if not family:
                    self.assertEqual(srs, own)  # no family declared: own rows only
                else:  # a declared family (#623): exactly its members' rows plus the experiment's own
                    members = [r['sr_per_period'] for f in family for r in registry.trial_rows(f)]
                    self.assertTrue(members)
                    self.assertEqual(sorted(srs), sorted(own + members))
                self.assertEqual(metrics.expected_max_sr(srs), reference_expected_max_sr(srs))


# --------------------------------------------------------------------------- (c) explicit-N deflation in metrics
class ExplicitN(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(623)
        self.r = pd.Series(rng.normal(0.0006, 0.01, 1500), index=pd.bdate_range('2010-01-01', periods=1500))
        self.srs = list(rng.normal(0.01, 0.02, 12))

    def test_default_behaviour_is_bit_identical(self):
        rng = np.random.default_rng(1)
        for n in (0, 1, 2, 3, 17, 224):
            srs = list(rng.normal(0, 0.03, n))
            self.assertEqual(metrics.expected_max_sr(srs), reference_expected_max_sr(srs))
            self.assertEqual(metrics.dsr(self.r, srs), metrics.psr(self.r, reference_expected_max_sr(srs)))

    def test_dsr_is_non_increasing_in_n_trials(self):
        values = [metrics.dsr(self.r, self.srs, n_trials=n) for n in range(1, 2001)]
        self.assertTrue(all(b <= a for a, b in zip(values, values[1:])))
        self.assertLess(values[-1], values[0])
        floored = [metrics.dsr(self.r, [], n_trials=n, var_floor=4e-4) for n in range(1, 500)]
        self.assertTrue(all(b <= a for a, b in zip(floored, floored[1:])))

    def test_an_explicit_n_below_the_rows_never_loosens(self):
        default = metrics.expected_max_sr(self.srs)
        for n in (1, 2, 11, 12):
            self.assertEqual(metrics.expected_max_sr(self.srs, n_trials=n), default)
        self.assertGreater(metrics.expected_max_sr(self.srs, n_trials=200), default)

    def test_the_variance_floor_only_raises_the_benchmark(self):
        var = float(np.var(self.srs, ddof=1))
        default = metrics.expected_max_sr(self.srs)
        self.assertEqual(metrics.expected_max_sr(self.srs, var_floor=var / 2), default)
        self.assertGreater(metrics.expected_max_sr(self.srs, var_floor=var * 2), default)
        self.assertEqual(metrics.expected_max_sr([0.1], n_trials=50, var_floor=0.0), 0.0)
        self.assertGreater(metrics.expected_max_sr([0.1], n_trials=50, var_floor=1e-4), 0.0)

    def test_invalid_arguments_are_refused(self):
        for kw in ({'n_trials': 0}, {'n_trials': True}, {'n_trials': 2.5}, {'var_floor': -1e-9},
                   {'var_floor': float('nan')}, {'var_floor': float('inf')}, {'var_floor': '0.1'}):
            with self.subTest(kw), self.assertRaises(ValueError):
                metrics.expected_max_sr(self.srs, **kw)


# --------------------------------------------------------------------------- (b) trial_family
def trial(experiment, sr, config=None, **extra):
    return {'experiment': experiment, 'at': '2026-10-07T00:00:00+00:00', 'config': config or {'k': sr},
            'start': '2006-01-01', 'end': '2017-12-29', 'sr_per_period': sr, 'sharpe': sr * 15.87, **extra}


class TrialFamily(TempLab):
    def test_family_rows_are_the_deduplicated_union_in_file_order(self):
        fp = {'data_fingerprint': 'sha256:a', 'code_commit': 'abc'}
        self.rows(trial('a', 0.01), trial('b', 0.02), trial('c', 0.03), trial('b', 0.04, campaign='c1'),
                  trial('z', 0.05, campaign='c1'), trial('a', 0.06, **fp), trial('a', 0.06, **fp),
                  trial('other', 0.07))
        for n in ('a', 'b', 'z'):
            self.toml(n)
        own = registry.family_rows('a', [])
        self.assertEqual([r['sr_per_period'] for r in own], [0.01, 0.06])  # the identical fingerprinted re-run skipped
        union = registry.family_rows('a', ['b', 'a', 'b', 'campaign:c1'])
        self.assertEqual([r['sr_per_period'] for r in union], [0.01, 0.02, 0.04, 0.05, 0.06])  # each row once
        # The union equals the members' own distinct rows, so a family never double counts or drops a trial.
        members = registry.trial_rows('a') + registry.trial_rows('b') + [
            r for r in registry.distinct_trials(registry._trial_rows()) if r.get('campaign') == 'c1'
            and r.get('experiment') not in ('a', 'b')]
        self.assertEqual(sorted(json.dumps(r, sort_keys=True) for r in union),
                         sorted(json.dumps(r, sort_keys=True) for r in members))

    def test_trial_srs_reads_the_declared_family(self):
        self.rows(trial('a', 0.01), trial('b', 0.02), trial('c', 0.03))
        self.toml('b')
        self.toml('a', 'live = false\ntrial_family = ["b"]\n')
        self.assertEqual(registry.trial_srs('a'), [0.01, 0.02])
        self.assertEqual(registry.trial_srs('a', family=[]), [0.01])
        self.assertEqual(registry.trial_count('a'), 1)  # the experiment's own count is unchanged
        self.assertEqual(registry.trial_srs('no-toml'), [])  # names without a toml (study tests) still work

    def test_develop_deflates_by_the_family_and_never_loosens(self):
        rng = np.random.default_rng(7)
        family = [trial('fam', float(x)) for x in rng.normal(0.0, 0.004, 200)]  # many low-variance trials
        self.rows(*family)
        self.toml('fam', strategy='other_fixture')  # not solo's strategy family (#2244): the plain run stays plain
        index = pd.bdate_range('2020-01-01', periods=126)
        prices = {f: pd.DataFrame({'SPY': np.linspace(100, 120, len(index))}, index=index)
                  for f in ('open', 'high', 'low', 'close', 'volume')}
        net = pd.Series(np.random.default_rng(3).normal(0.0015, 0.01, len(index)), index=index)
        # develop calls summary once per configuration, then once for the benchmark (its value is not a trial).
        stats = iter([0.05, -0.04, 0.0, 0.09, 0.0, 0.0])

        def develop(exp):
            with patch.object(registry.Experiment, 'load', return_value=exp), \
                 patch.object(registry.Experiment, 'prices', return_value=prices), \
                 patch.dict(registry.EXECUTION, guard_fixture='close'), \
                 patch.object(registry, 'simulate', return_value=SimpleNamespace(net=net, daily=None)), \
                 patch.object(registry.metrics, 'summary',
                              side_effect=lambda *a, **k: {'sharpe': 1.0, 'sr_per_period': next(stats)}):
                return registry.develop(exp.name)

        plain = develop(experiment('solo', grid={'window': [1, 2]}))
        self.assertNotIn('deflation', plain)
        own = registry.trial_srs('solo', family=[])
        self.assertEqual(plain['dev_dsr'], round(metrics.dsr(net.loc['2020-01-01':'2020-06-30'], own), 4))

        fam = develop(experiment('solo', grid={'window': [1, 2]}, trial_family=['fam'], live=False))
        own = registry.trial_srs('solo', family=[])
        srs = registry.trial_srs('solo', family=['fam'])
        self.assertEqual((len(own), len(srs)), (4, 204))
        r = net.loc['2020-01-01':'2020-06-30']
        floor = float(np.var(own, ddof=1))
        self.assertEqual(fam['dev_dsr'], round(metrics.dsr(r, srs, var_floor=floor), 4))
        self.assertLessEqual(fam['dev_dsr'], round(metrics.dsr(r, own), 4))  # a family only tightens
        # The family's own variance is far below the experiment's: without the floor the family would loosen.
        self.assertGreater(metrics.dsr(r, srs), metrics.dsr(r, own))
        self.assertEqual(fam['trials'], 204)
        self.assertEqual(fam['deflation'], {'trial_family': ['fam'], 'experiment_trials': 4, 'family_trials': 204,
                                            'n_trials': 204, 'var_floor': floor})

    def test_explicit_deflation_settings_only_tighten(self):
        self.rows(trial('solo', 0.01), trial('solo', 0.03))
        exp = experiment('solo', deflation={'n_trials': 300, 'var_floor': 1e-3}, live=False)
        self.assertEqual(registry.gate_problems(exp), [])
        self.assertEqual(registry.deflation_args(exp, [0.01, 0.03]),
                         {'n_trials': 300, 'var_floor': 1e-3})
        self.assertEqual(registry.deflation_args(experiment('solo'), [0.01, 0.03]), {})
        for bad in ({'n_trials': 0}, {'n_trials': True}, {'var_floor': -1.0}, {'var_floor': float('nan')},
                    {'other': 1}):
            with self.subTest(bad):
                self.assertTrue(registry.gate_problems(experiment('solo', deflation=bad, live=False)))

    def test_family_entries_are_checked(self):
        self.toml('b')
        self.toml('study', kind='kalshi_study')
        ok = experiment('a', trial_family=['b', 'campaign:c1'], live=False)
        self.assertEqual(registry.gate_problems(ok), [])
        for family in (['missing'], ['campaign:'], [''], [3], 'b', ['study']):
            with self.subTest(family):
                self.assertTrue(registry.gate_problems(experiment('a', trial_family=family, live=False)))


class CommittedConsensusStates(unittest.TestCase):
    """Risk review of #2894: the consensus study's state check must reproduce the committed states, which develop
    saved before #2244 (no deflation block, own trials), not recompute them under the default family."""

    def test_recorded_deflation_matches_the_committed_trial_counts(self):
        for name in ('consensus-etf-vote', 'consensus-etf-vote-ls'):
            with self.subTest(name):
                state = registry.load_state(name)
                exp = registry.Experiment.load(name)
                self.assertNotIn('deflation', state)  # the committed shape this test is about
                self.assertTrue(registry.strategy_family(exp))  # a sibling exists, so the default would add trials
                got = registry.dev_deflation(exp, state, recorded=True)
                self.assertEqual((got['family'], got['trials'], len(got['srs'])), ([], state['trials'], state['trials']))


class DefaultFamily(TempLab):
    """#2244: with no trial_family, develop deflates by the strategy family until the holdout look."""

    def setUp(self):
        super().setUp()
        index = pd.bdate_range('2020-01-01', periods=126)
        self.prices = {f: pd.DataFrame({'SPY': np.linspace(100, 120, len(index))}, index=index)
                       for f in ('open', 'high', 'low', 'close', 'volume')}
        self.net = pd.Series(np.random.default_rng(5).normal(0.002, 0.01, len(index)), index=index)
        self.r = self.net.loc['2020-01-01':'2020-06-30']

    def develop(self, exp, state=None):
        if state is not None:
            (self.results / f'{exp.name}.json').write_text(json.dumps(state))
        with patch.object(registry.Experiment, 'load', return_value=exp), \
             patch.object(registry.Experiment, 'prices', return_value=self.prices), \
             patch.dict(registry.EXECUTION, guard_fixture='close'), \
             patch.object(registry, 'simulate', return_value=SimpleNamespace(net=self.net, daily=None)), \
             patch.object(registry.metrics, 'summary',
                          side_effect=lambda *a, **k: {'sharpe': 1.0, 'sr_per_period': 0.05}):
            return registry.develop(exp.name)

    def test_a_one_trial_experiment_is_deflated_below_its_psr(self):
        self.rows(trial('sib', 0.01), trial('sib', 0.12, config={'k': 2}), trial('far', 0.30))
        self.toml('solo')
        self.toml('sib')
        self.toml('far', strategy='other_fixture')  # another strategy: not in the family
        self.toml('study', kind='kalshi_study')  # same strategy text, but a study is not a backtest trial
        self.assertEqual(registry.strategy_family(experiment('solo')), ['sib'])
        state = self.develop(experiment('solo'))
        self.assertEqual(len(registry.trial_srs('solo', family=[])), 1)
        self.assertLess(state['dev_dsr'], round(metrics.psr(self.r), 4))  # equal before #2244: N 1 is a plain PSR
        self.assertEqual(state['dev_dsr'], round(metrics.dsr(self.r, registry.trial_srs('solo', family=['sib'])), 4))
        self.assertEqual(state['trials'], 3)
        self.assertEqual(state['deflation'], {'trial_family': ['sib'], 'experiment_trials': 1, 'family_trials': 3,
                                              'n_trials': 3, 'var_floor': None, 'default_family': 'strategy'})

    def test_recorded_reproduces_the_saved_dsr_without_later_family_rows(self):
        self.rows(trial('sib', 0.01), trial('sib', 0.12, config={'k': 2}))
        self.toml('solo')
        self.toml('sib')
        exp = experiment('solo')
        state = self.develop(exp)
        with registry.TRIALS.open('a') as f:  # a sibling trial appended after solo's develop
            f.write(json.dumps(trial('sib', 0.5, config={'k': 3})) + '\n')
        self.assertEqual(registry.dev_deflation(exp, {})['trials'], 4)
        then = registry.dev_deflation(exp, state, recorded=True)
        self.assertEqual(then['trials'], state['trials'])
        self.assertEqual(round(metrics.dsr(self.r, then['srs'], **then['args']), 4), state['dev_dsr'])
        # A state saved before #2244 has no deflation block: develop deflated by its own trials.
        legacy = {k: v for k, v in state.items() if k != 'deflation'}
        self.assertEqual(registry.dev_deflation(exp, legacy, recorded=True)['trials'], 1)

    def test_a_redevelop_after_a_look_never_raises_the_dsr(self):
        # Risk review of #2894: after a look the default family was dropped, so a re-run of develop deflated by
        # its own trials only and the DSR rose (0.3617 to 0.5708 on this fixture).
        self.rows(trial('sib', 0.01), trial('sib', 0.12, config={'k': 2}))
        self.toml('solo')
        self.toml('sib')
        exp = experiment('solo')
        first = self.develop(exp)
        looked = {**first, 'holdout': {'looks': 1, 'at': '2026-11-15T12:00:00+00:00'}}
        with registry.TRIALS.open('a') as f:  # a sibling trial written after the look: not in the family then
            f.write(json.dumps({**trial('sib', 0.5, config={'k': 3}), 'at': '2026-11-16T00:00:00+00:00'}) + '\n')
        again = self.develop(exp, state=looked)
        self.assertLessEqual(again['dev_dsr'], first['dev_dsr'])
        self.assertEqual(again['deflation']['trial_family'], ['sib'])
        self.assertEqual(again['deflation']['default_family'], 'strategy')
        own = registry.trial_srs('solo', family=[])
        self.assertEqual(again['trials'], len(own) + 2)  # both own runs and the two sibling rows of the look

    def test_a_look_with_no_time_keeps_the_whole_family(self):
        # #2897: a look with no 'at' cut at '' and dropped every family row, so the DSR rose (0.3617 to 0.5708).
        for look in ({'looks': 1}, {'looks': 1, 'at': None}, {'looks': 1, 'at': ''}):
            with self.subTest(look):
                self.results.joinpath('solo.json').unlink(missing_ok=True)
                self.rows(trial('sib', 0.01), trial('sib', 0.12, config={'k': 2}))
                self.toml('solo')
                self.toml('sib')
                exp = experiment('solo')
                first = self.develop(exp)
                with registry.TRIALS.open('a') as f:  # a later sibling row: with no look time it is not cut
                    f.write(json.dumps({**trial('sib', 0.5, config={'k': 3}), 'at': '2026-11-16T00:00:00+00:00'}) + '\n')
                again = self.develop(exp, state={**first, 'holdout': look})
                self.assertLessEqual(again['dev_dsr'], first['dev_dsr'])
                self.assertEqual(again['trials'], len(registry.trial_srs('solo', family=[])) + 3)

    def test_a_recorded_look_keeps_its_own_trials(self):
        self.rows(trial('sib', 0.01), trial('sib', 0.12, config={'k': 2}))
        self.toml('solo')
        self.toml('sib')
        state = self.develop(experiment('solo'), state={'holdout': {'looks': 1}})
        self.assertEqual(state['dev_dsr'], round(metrics.psr(self.r), 4))  # as before #2244
        self.assertEqual(state['trials'], 1)
        self.assertNotIn('deflation', state)

    def test_a_declared_family_wins_and_a_lone_strategy_is_unchanged(self):
        self.toml('sib')
        exp = experiment('solo', trial_family=['fam'], live=False)
        self.assertEqual(registry.dsr_family(exp, {}), ['fam'])
        self.assertEqual(registry.dsr_family(experiment('solo'), {}), ['sib'])
        self.assertEqual(registry.dsr_family(experiment('solo', strategy='lone'), {}), [])
        self.assertEqual(registry.deflation_args(experiment('solo'), [0.01, 0.03]), {})  # declared family only
        self.assertEqual(registry.deflation_args(experiment('solo'), [0.01, 0.03], ['sib']),
                         {'var_floor': float(np.var([0.01, 0.03], ddof=1))})


# --------------------------------------------------------------------------- (e) no live discovery/family tomls
class NoLiveDiscovery(TempLab):
    def test_discovery_and_family_tomls_refuse_live_true(self):
        self.toml('b')
        for name, extra, kind, live in (('d1', '', 'discovery', None), ('d2', '', 'discovery', True),
                                        ('f1', 'trial_family = ["b"]\n', None, None),
                                        ('f2', 'trial_family = ["b"]\n', None, True)):
            with self.subTest(name):
                self.toml(name, extra, kind=kind, live=live)
                exp = registry.Experiment.load(name)
                problems = registry.gate_problems(exp)
                self.assertTrue(any('live' in p for p in problems), problems)
                self.assertIs(exp.live, False)  # loaded fail-safe: live.passing never trades it
        for name, extra, kind in (('d3', '', 'discovery'), ('f3', 'trial_family = ["b"]\n', None)):
            self.toml(name, extra, kind=kind, live=False)
            self.assertEqual(registry.gate_problems(registry.Experiment.load(name)), [])
        self.assertEqual(registry.LIVE_APPROVALS, {})  # a separate, risk-reviewed PR flips live

    def test_develop_and_holdout_refuse_a_live_family_toml(self):
        self.toml('b')
        self.toml('f', 'trial_family = ["b"]\n')
        registry._save_state('f', {'selected': {}, 'dev_dsr': 0.99, 'trials': 1})
        before = digest(self.results)
        for run in (lambda: registry.develop('f'), lambda: registry.holdout('f'), lambda: registry.holdout('f', True)):
            with self.assertRaises(SystemExit) as caught:
                run()
            self.assertIn('live', str(caught.exception))
        self.assertEqual(digest(self.results), before)
        [row] = [r for r in registry.leaderboard(write=False)['experiments'] if r['experiment'] == 'f']
        self.assertEqual(row['verdict'], 'ERROR')


# --------------------------------------------------------------------------- (d) tighten-only [promotion]
class TightenOnly(TempLab):
    def test_every_loosening_is_refused_and_every_tightening_accepted(self):
        for key, default in registry.DEFAULT_PROMOTION.items():
            step = 10 if key == 'min_holdout_days' else 0.05
            with self.subTest(key):
                loose = experiment(promotion={key: default - step})
                problems = registry.gate_problems(loose)
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(key, problems[0])
                self.assertEqual(registry.gate_problems(experiment(promotion={key: default + step})), [])
                self.assertEqual(registry.gate_problems(experiment(promotion={key: math.inf})), [])

    def test_loosening_tomls_are_refused_at_develop_holdout_reassess_and_on_the_board(self):
        self.toml('loose', '[promotion]\nmin_dsr = 0.5\n', live=False)
        exp = registry.Experiment.load('loose')
        self.assertEqual(exp.promotion['min_dsr'], 0.5)  # loads (studies import their toml at import time)
        self.assertIs(exp.live, False)
        state = {'selected': {}, 'dev_dsr': 0.6, 'trials': 1, 'verdict': 'FAIL', 'reasons': [],
                 'holdout': {'looks': 1, 'stress': dict(STRONG)}}
        registry._save_state('loose', state)
        before = digest(self.results)
        for run in (lambda: registry.develop('loose'), lambda: registry.holdout('loose', True), registry.reassess):
            with self.assertRaises(SystemExit) as caught:
                run()
            self.assertIn('min_dsr', str(caught.exception))
        self.assertEqual(digest(self.results), before)  # refused before anything is written
        [row] = registry.leaderboard(write=False)['experiments']
        self.assertEqual(row['verdict'], 'ERROR')
        self.assertIn('min_dsr', row['reasons'][0])

    def test_a_live_toml_that_loosens_is_loaded_not_live(self):
        self.toml('loose', '[promotion]\nmax_holdout_dd = -0.5\n')  # live by default
        self.assertIs(registry.Experiment.load('loose').live, False)

    def test_the_allowlist_admits_exactly_the_audited_overrides(self):
        audited = {('crypto-risk-regime', 'max_holdout_dd'), ('crypto-trend', 'max_holdout_dd'),
                   ('crypto-trend-basket', 'max_holdout_dd'), ('crypto-trend-atr-stop', 'max_holdout_dd'),
                   ('crypto-trend-basket-atr-stop', 'max_holdout_dd'), ('crypto-trend-ls-etf', 'max_holdout_dd'),
                   ('crypto-trend-ls-perp', 'max_holdout_dd'), ('crypto-xsmom', 'max_holdout_dd'),
                   ('pre-fomc', 'min_holdout_days')}
        self.assertEqual(set(registry.PROMOTION_ALLOWLIST), audited)
        for (name, key), entry in registry.PROMOTION_ALLOWLIST.items():
            self.assertLess(entry['floor'], registry.DEFAULT_PROMOTION[key])
            self.assertTrue(entry['audit'])
        self.assertEqual(registry.gate_problems(experiment('crypto-trend', promotion={'max_holdout_dd': -0.45})), [])
        self.assertEqual(registry.gate_problems(experiment('crypto-trend', promotion={'max_holdout_dd': -0.40})), [])
        self.assertTrue(registry.gate_problems(experiment('crypto-trend', promotion={'max_holdout_dd': -0.46})))
        self.assertTrue(registry.gate_problems(experiment('crypto-trend', promotion={'min_holdout_days': 200})))
        self.assertTrue(registry.gate_problems(experiment('new-crypto', promotion={'max_holdout_dd': -0.45})))
        self.assertEqual(registry.gate_problems(experiment('pre-fomc', promotion={'min_holdout_days': 60})), [])

    def test_the_explore_promotion_route(self):
        pinned = ('2026-10-19', '2027-04-20')
        route = {'min_holdout_days': 126, 'min_holdout_alpha_t': math.inf, 'min_holdout_t': 3.15}
        self.assertEqual(registry.gate_problems(experiment('vix-fwd', holdout=pinned, promotion=route)), [])
        self.assertEqual(registry.gate_problems(experiment('vix-fwd', holdout=('2026-10-19', '2027-10-20'),
                                                           promotion={**route, 'min_holdout_days': 200})), [])
        self.assertTrue(registry.gate_problems(experiment('vix-fwd', holdout=pinned,  # 126 sessions can never pass
                                                          promotion={**route, 'min_holdout_days': 200})))
        for promotion, holdout in (({**route, 'min_holdout_alpha_t': 1e300}, pinned),  # PASS would be reachable
                                   ({**route, 'min_holdout_days': 125}, pinned),
                                   (route, ('2026-10-19', None)),                       # look date not fixed
                                   ({**route, 'min_holdout_t': 0.9}, pinned)):
            with self.subTest(promotion=promotion, holdout=holdout):
                self.assertTrue(registry.gate_problems(experiment('vix-fwd', holdout=holdout, promotion=promotion)))

    def test_unknown_keys_and_non_numbers_are_refused(self):
        for promotion in ({'min_alpha_t': 0.9}, {'allocation': 0.05}, {'min_dsr': '0.95'}, {'min_dsr': True},
                          {'min_dsr': float('nan')}):
            with self.subTest(promotion):
                self.assertTrue(registry.gate_problems(experiment(promotion=promotion)))


# --------------------------------------------------------------------------- (a) pinned forward holdout
class PinnedHoldout(TempLab):
    END = '2027-04-20'

    def setUp(self):
        super().setUp()
        self.exp = experiment(holdout=('2026-04-01', self.END))
        index = pd.date_range('2026-10-01', periods=40)
        frame = pd.DataFrame({'SPY': np.linspace(100, 110, len(index))}, index=index)
        self.prices = {f: frame.copy() for f in ('open', 'high', 'low', 'close', 'volume')}
        for patcher in [patch.object(registry.Experiment, 'load', side_effect=lambda name: self.exp),
                        patch.object(registry.Experiment, 'prices', return_value=self.prices)]:
            patcher.start()
            self.addCleanup(patcher.stop)
        registry._save_state('synthetic', {'selected': {'window': 2}, 'dev_dsr': 0.99, 'trials': 1})

    def look(self, today, force=False):
        result = SimpleNamespace(net=pd.Series(0.001, index=self.prices['close'].index), daily=None)
        with patch.object(registry, '_today', return_value=date.fromisoformat(today)), \
             patch.object(registry, 'simulate', return_value=result), \
             patch.object(registry.metrics, 'summary', return_value=dict(STRONG)):
            return registry.holdout('synthetic', force=force)

    def test_an_early_look_is_refused_without_force(self):
        before = digest(self.results)
        for today in ('2027-01-15', self.END):  # the end session itself is not complete yet
            with self.assertRaises(SystemExit) as caught:
                self.look(today)
            self.assertIn(self.END, str(caught.exception))
            self.assertIn('--force', str(caught.exception))
        self.assertEqual(digest(self.results), before)

    def test_a_forced_early_look_is_recorded_as_contamination(self):
        state = self.look('2027-01-15', force=True)
        hold = state['holdout']
        self.assertEqual(hold['early_look'], {'on': '2027-01-15', 'pinned_end': self.END})
        self.assertEqual(hold['looks'], 1)
        self.assertEqual(state['verdict'], 'FAIL')
        self.assertTrue(any('pinned end' in r for r in state['reasons']), state['reasons'])
        self.assertEqual(registry.load_state('synthetic')['holdout']['early_look']['on'], '2027-01-15')
        # The contamination is carried by every later look, even one after the end.
        later = self.look('2027-05-01', force=True)
        self.assertEqual(later['holdout']['early_look'], {'on': '2027-01-15', 'pinned_end': self.END})
        self.assertEqual(later['verdict'], 'FAIL')

    def test_a_data_fix_never_cleans_an_early_look(self):
        self.look('2027-01-15', force=True)
        with patch.object(registry.data, 'DATA_VERSION', registry.data.DATA_VERSION + 1), \
                self.assertRaises(SystemExit):
            self.look('2027-05-01')  # a data-version re-look is clean only for an uncontaminated single look

    def test_a_look_after_the_pinned_end_is_normal(self):
        state = self.look('2027-04-21')
        self.assertNotIn('early_look', state['holdout'])
        self.assertEqual(state['verdict'], 'PASS')

    def test_an_unpinned_holdout_is_unaffected(self):
        self.exp = experiment(holdout=('2026-10-19', None))
        state = self.look('2026-10-20')
        self.assertNotIn('early_look', state['holdout'])
        self.assertEqual(state['verdict'], 'PASS')

    def test_the_verdict_fails_any_early_look(self):
        state = {'dev_dsr': 0.99, 'trials': 1,
                 'holdout': {'looks': 1, 'stress': dict(STRONG),
                             'early_look': {'on': '2027-01-15', 'pinned_end': self.END}}}
        verdict, reasons = registry.verdict(self.exp, state)
        self.assertEqual(verdict, 'FAIL')
        self.assertEqual(len(reasons), 1)



class EarlyLookBaseline(PinnedHoldout):
    """RISK review of #653: the holdout -> immutable baseline boundary carries an early look's contamination."""
    # The payload keys a clean single look published before #653; it must stay exactly this.
    CLEAN_KEYS = {'schema_version', 'source', 'return_unit', 'experiment', 'config', 'config_sha256',
                  'experiment_spec_sha256', 'evaluation', 'contaminated', 'requested_bounds', 'sample', 'rows',
                  'cost', 'inputs', 'inputs_sha256', 'calendar', 'eligibility'}

    def setUp(self):
        super().setUp()
        (self.experiments / 'synthetic.toml').write_text('hypothesis = "fixture"\n')  # the spec bytes hashed

    def look(self, today, force=False):
        result = SimpleNamespace(net=pd.Series(0.001, index=self.prices['close'].index), daily=None)

        def simulate(exp, prices, config, bps, baseline_inputs=None, **_):
            if baseline_inputs is not None:  # what registry.simulate captures for publication
                baseline_inputs['hashes'] = {'prices/close': '0' * 64}
                baseline_inputs['cost'] = {'stress_bps_per_turnover': bps, 'execution': 'next_open'}
            return result
        with patch.object(registry, '_today', return_value=date.fromisoformat(today)), \
             patch.object(registry, 'simulate', side_effect=simulate), \
             patch.object(registry.metrics, 'summary', return_value=dict(STRONG)):
            return registry.holdout('synthetic', force=force)

    def published(self, state):
        reference = state['holdout']['baseline']
        self.assertEqual(reference['status'], 'available', reference)
        return baselines.read(reference, self.results / 'baselines')['payload']

    def test_a_first_forced_early_look_publishes_a_contaminated_baseline_with_its_reason(self):
        state = self.look('2027-01-15', force=True)
        self.assertEqual((state['verdict'], state['holdout']['looks']), ('FAIL', 1))
        payload = self.published(state)
        self.assertIs(payload['contaminated'], True)
        self.assertEqual(payload['contamination_reasons'], ['early_look'])
        self.assertEqual(payload['evaluation']['early_look'], {'on': '2027-01-15', 'pinned_end': self.END})
        readiness = baselines.assess_readiness(state['holdout']['baseline'], self.results / 'baselines')
        self.assertIn('evaluation_not_one_clean_look', [b['code'] for b in readiness['blockers']])

    def test_later_forced_and_data_version_looks_keep_the_early_contamination(self):
        self.look('2027-01-15', force=True)
        later = self.look('2027-05-01', force=True)
        payload = self.published(later)
        self.assertEqual(payload['contamination_reasons'], ['relook', 'early_look'])
        self.assertEqual(payload['evaluation']['early_look'], {'on': '2027-01-15', 'pinned_end': self.END})
        with patch.object(registry.data, 'DATA_VERSION', registry.data.DATA_VERSION + 1):
            relook = self.look('2027-05-02', force=True)
        payload = self.published(relook)
        self.assertIs(payload['contaminated'], True)
        self.assertIn('early_look', payload['contamination_reasons'])
        self.assertEqual(payload['evaluation']['early_look']['on'], '2027-01-15')

    def test_a_normal_single_look_after_the_end_publishes_exactly_as_before(self):
        state = self.look('2027-04-21')
        payload = self.published(state)
        self.assertIs(payload['contaminated'], False)
        self.assertEqual(set(payload), self.CLEAN_KEYS)
        self.assertEqual(set(payload['evaluation']),
                         {'at', 'looks', 'data_version', 'evaluated_at_commit', 'evaluation_provenance'})

    def test_a_baseline_claiming_an_early_look_is_clean_is_refused(self):
        payload = self.published(self.look('2027-01-15', force=True))
        payload['contaminated'] = False
        with self.assertRaises(baselines.BaselineError):
            baselines.validate(payload)



class EarlyLookAdmission(unittest.TestCase):
    """RISK review of #653 (addendum): explore admission treats an early first look as contaminated."""

    def test_an_early_first_look_fail_is_contaminated_and_an_ordinary_one_is_unchanged(self):
        from lab.explore import roster as explore
        from tests.explore import test_explore_roster as roster_tests  # the module, so its cases are not collected here
        experiments, results = roster_tests.copy_lab(self)
        before = explore.admission(experiments, results)['halloween']
        self.assertEqual((before['verdict'], before['reasons']), ('FAIL', []))  # a cohort member, looks=1
        state = json.loads((results / 'halloween.json').read_text())
        self.assertEqual(state['holdout']['looks'], 1)
        state['holdout']['early_look'] = {'on': '2027-01-15', 'pinned_end': '2027-04-20'}
        (results / 'halloween.json').write_text(json.dumps(state))
        after = explore.admission(experiments, results)
        self.assertIn('contaminated', after['halloween']['reasons'])
        others = {n: v['reasons'] for n, v in explore.admission(experiments, results).items() if n != 'halloween'}
        self.assertEqual(others, {n: v['reasons'] for n, v in explore.admission().items() if n != 'halloween'})


# --------------------------------------------------------------------------- (f) windows the gate can judge (#3537)
class Windows(TempLab):
    def test_a_holdout_that_starts_on_or_before_the_develop_end_is_refused(self):
        for start in ('2020-06-30', '2020-06-01'):  # both slices include their end dates: one shared day overlaps
            with self.subTest(start=start):
                problems = registry.gate_problems(experiment('solo', holdout=(start, None)))
                self.assertTrue(any('overlaps' in p for p in problems), problems)
        self.assertEqual(registry.gate_problems(experiment('solo', holdout=('2020-07-01', None))), [])
        study = experiment('study', kind='gate_study', dev=('2020-01-01', '2026-09-24'), holdout=('none', None))
        self.assertEqual(registry.window_problems(study), [])  # a window that is not a date is not compared

    def test_a_pinned_holdout_shorter_than_its_minimum_days_is_refused(self):
        short = experiment('solo', dev=('2020-01-01', '2026-11-06'), holdout=('2026-11-10', '2027-11-05'))
        self.assertEqual(registry.holdout_rows_bound(short), 249)  # NYSE sessions, 2026-27 holidays out
        self.assertTrue(any('can never pass' in p for p in registry.gate_problems(short)))
        year = experiment('solo', dev=('2020-01-01', '2026-11-06'), holdout=('2026-11-10', '2027-11-10'))
        self.assertEqual(registry.gate_problems(year), [])
        crypto = experiment('solo', universe=['BTC/USD'], benchmark='BTC/USD', dev=('2019-01-01', '2022-12-31'),
                            holdout=('2026-11-02', '2027-03-31'))
        self.assertEqual(registry.holdout_rows_bound(crypto), 150)  # every calendar day
        self.assertTrue(any('can never pass' in p for p in registry.gate_problems(crypto)))
        explore_route = experiment('solo', dev=('2020-01-01', '2026-11-06'), holdout=('2026-11-10', '2027-06-01'),
                                   promotion={'min_holdout_days': 126, 'min_holdout_alpha_t': math.inf})
        self.assertEqual(registry.gate_problems(explore_route), [])  # judged on its own (lower) bar
        open_end = experiment('solo', dev=('2020-01-01', '2026-11-06'), holdout=('2026-11-10', None))
        self.assertIsNone(registry.holdout_rows_bound(open_end))  # an open holdout grows until its look
        self.assertEqual(registry.gate_problems(open_end), [])


class CommittedWindows(unittest.TestCase):
    """Every committed toml against the window rules (#3537): none overlaps, and the only pinned holdouts too short to
    pass are the three the owner keeps (``SHORT_HOLDOUT_ALLOWLIST``), reported as warnings, never refused."""

    def test_no_committed_toml_breaks_a_window_rule_and_the_short_three_are_named(self):
        warned = {}
        for name in registry.list_experiments():
            exp = registry.Experiment.load(name)
            with self.subTest(name=name):
                self.assertEqual(registry.window_problems(exp), [])
            if registry.gate_warnings(exp):
                warned[name] = registry.gate_warnings(exp)
        self.assertEqual(set(warned), {'crypto-trend-basket-forward-demo-costs', 'vol-managed-spy',
                                       'vol-managed-efa-replication'})
        self.assertEqual(set(registry.SHORT_HOLDOUT_ALLOWLIST), set(warned))
        self.assertIn('150 rows', warned['crypto-trend-basket-forward-demo-costs'][0])
        self.assertIn('249 rows', warned['vol-managed-spy'][0])
        for name in warned:
            self.assertEqual(registry.gate_problems(registry.Experiment.load(name)), [])


def setUpModule():  # synthetic tomls without `registered`: the spent-window rule is tested elsewhere (#2933)
    from tests import spent_rule
    spent_rule.off_for_module()


if __name__ == '__main__':
    unittest.main()

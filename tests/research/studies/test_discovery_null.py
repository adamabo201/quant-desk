"""The discovery null calibration study (lab/research/studies/discovery_null.py, #615): a tiny seeded run into a temporary
directory, the zero-edge null against the dependence stress, the calibration/assessment split, the plant, the holdout
poison test, degenerate candidates counted in N, and the spec checks.

Offline: a random-walk source panel stands in for the ETF data, and the CPCV splits are the plain combinatorial ones
(skfolio is a research-only dependency; the skfolio-backed path is checked only where it is installed). Nothing is
written under lab/results."""
import hashlib
import importlib.util
import json
import math
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.research import backtest, registry
from lab.research.discovery import grammar, stats
from lab.research.studies import cpcv_gate
from lab.research.studies import discovery_null as dn

HAS_SKFOLIO = importlib.util.find_spec('skfolio') is not None
DEV_END = '2017-12-29'
PAIR = ['AAA', 'BBB']


def tiny_cfg() -> dict:
    cfg = dn.spec()
    cfg.update({'campaigns': 3, 'planted_campaigns': 3, 'n_candidates': [5, 10], 'planted_n': 10,
                'calibration_campaigns': 3, 'stress_campaigns': 2,
                'dev': ['2016-01-04', DEV_END], 'warmup_rows': 300, 'spa_reps': 40})
    return cfg


def source(end: str = '2018-06-29') -> dict:
    return dn.random_source(dn.spec()['universe'], '2014-01-01', end, seed=1)


def splits(rows: int):
    return dn.timing_splits(rows)


def comparable(res: dict) -> str:
    """Everything a run decides, without its clock, runtime or commit."""
    keep = {k: v for k, v in res.items() if k not in ('run_at', 'runtime', 'code_commit')}
    return json.dumps(keep, sort_keys=True, default=str)


def sha(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def quiet_run(cfg: dict, src: dict | None = None) -> dict:
    return dn.run(cfg, src if src is not None else source(), Path(tempfile.gettempdir()), Path('/nonexistent'),
                  splits, log=lambda *_: None, write=False)


# ---------------------------------------------------------------- offline sources for the generator checks

def prices_from(on: np.ndarray, intra: np.ndarray) -> dict:
    """A two-symbol OHLC panel whose overnight and intraday returns are exactly ``on`` and ``intra``."""
    close = 100.0 * np.cumprod((1 + on) * (1 + intra), axis=0)
    open_ = np.vstack([np.full((1, on.shape[1]), 100.0), close[:-1]]) * (1 + on)
    idx = pd.bdate_range('2000-01-03', periods=len(on))
    return {'open': pd.DataFrame(open_, index=idx, columns=PAIR), 'close': pd.DataFrame(close, index=idx, columns=PAIR)}


def serially_predictable_source(rows: int = 3000, phi: float = 0.6, seed: int = 11) -> dict:
    """Centered (after source_returns' demeaning) but serially predictable: intraday returns are AR(1) with phi."""
    rng = np.random.default_rng(seed)
    e = rng.normal(0, 0.008, (rows, 2))
    intra = np.zeros((rows, 2))
    for t in range(rows):
        intra[t] = (phi * intra[t - 1] if t else 0.0) + e[t]
    return dn.source_returns(prices_from(rng.normal(0, 0.002, (rows, 2)), intra), PAIR)


def same_row_correlated_source(rows: int = 3000, seed: int = 12) -> dict:
    """Centered legs whose overnight and intraday returns are strongly correlated on the same row (about 0.9)."""
    rng = np.random.default_rng(seed)
    on = rng.normal(0, 0.01, (rows, 2))
    return dn.source_returns(prices_from(on, 0.9 * on + rng.normal(0, 0.004, (rows, 2))), PAIR)


def legs(p: dict) -> tuple[np.ndarray, np.ndarray]:
    on = (p['open'] / p['close'].shift(1) - 1).to_numpy()[1:]
    intra = (p['close'] / p['open'] - 1).to_numpy()[1:]
    return on, intra


def tstat(x) -> float:
    x = np.asarray(x, dtype=float)
    return float(x.mean() / x.std(ddof=1) * math.sqrt(len(x)))


LONG = pd.bdate_range('2001-01-01', periods=20000)


class TinySeededRun(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.real = {p: sha(p) for p in (registry.TRIALS, registry.RESULTS / 'discovery_null.json',
                                        registry.RESULTS / 'discovery_null.md')}
        cls.cfg = tiny_cfg()
        cls.res = dn.run(cls.cfg, source(), cls.tmp, cls.tmp / 'trials.jsonl', splits, log=lambda *_: None)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def test_it_writes_results_and_one_trial_row_per_configuration_in_the_given_directory(self):
        self.assertTrue((self.tmp / 'discovery_null.json').exists())
        md = (self.tmp / 'discovery_null.md').read_text()
        self.assertIn('# Discovery null calibration', md)
        self.assertIn('## Dependence stress (diagnostic', md)
        # the assessment own variances do enter the rule through max(own, floor); they only never fit the floor
        self.assertNotIn('never used', md)
        self.assertIn("not used to fit the floor; each campaign's DSR uses max(own variance, frozen floor)", md)
        self.assertIn('conditional on the frozen floors and kappas', md)
        self.assertIn('realized mean minus nominal', md)
        rows = [json.loads(line) for line in (self.tmp / 'trials.jsonl').read_text().splitlines()]
        self.assertEqual([(r['config']['mode'], r['config']['n_candidates'], r['config']['role']) for r in rows],
                         [('null', 5, 'decision'), ('null', 10, 'decision'), ('planted', 10, 'decision'),
                          ('stress', 5, 'diagnostic'), ('stress', 10, 'diagnostic')])
        for r in rows:
            self.assertEqual((r['experiment'], r['kind'], r['sr_per_period']), (dn.EXPERIMENT, 'gate_study', None))
            self.assertEqual(r['frozen_sha256'], self.res['frozen']['sha256'])
            self.assertEqual(r['config']['null_generator'], dn.NULL_GENERATOR)
            self.assertFalse(r['spec_match'])  # the tiny run is not the pre-registered one
        self.assertEqual({p: sha(p) for p in self.real}, self.real)  # lab/results untouched

    def test_the_configurations_and_their_records(self):
        res = self.res
        self.assertEqual([c['config'] for c in res['configs']], ['null-5', 'null-10', 'planted-10'])
        self.assertEqual([c['config'] for c in res['dependence_stress']['configs']], ['stress-5', 'stress-10'])
        for c in res['configs']:
            self.assertEqual((c['campaigns'], c['cohort'], c['role']), (3, 'assessment', 'decision'))
            self.assertLessEqual(c['hits'], 3)
            self.assertEqual(len(res['campaigns'][c['config']]), 3)
        for c in res['dependence_stress']['configs']:
            self.assertEqual((c['campaigns'], c['cohort'], c['role']), (2, 'dependence_stress', 'diagnostic'))
            self.assertNotIn('spa_p_below_5pct', c['diagnostics'])  # the rule and its legs only
        planted = res['campaigns']['planted-10']
        self.assertEqual(sum(r['planted']['recovered'] for r in planted),
                         next(c for c in res['configs'] if c['mode'] == 'planted')['hits'])
        for small, big in zip(res['campaigns']['null-5'], res['campaigns']['null-10']):
            draw = grammar.draw(10, big['draw_seed'])
            self.assertEqual(small['draw_seed'], big['draw_seed'])
            self.assertIn(small['best']['expr'], draw[:5])  # N = 50 is the first candidates of the same draw
        for stress, null in zip(res['campaigns']['stress-10'], res['campaigns']['null-10']):
            self.assertEqual((stress['draw_seed'], stress['spawn_key']), (null['draw_seed'], null['spawn_key']))
        self.assertEqual(res['calendar']['dev_first'], '2016-01-04')
        self.assertLessEqual(res['calendar']['last'], DEV_END)
        self.assertIn(res['hypothesis_met'], (True, False))
        self.assertEqual(len(res['power_table']['frozen_floor']), len(dn.POWER_NS))
        self.assertEqual(res['plant']['nominal_sharpe'], 1.0)
        self.assertLess(res['plant']['calibration_estimate']['identity_sharpe_max_error'], 1e-5)
        self.assertEqual(set(res['plant']), {'nominal_sharpe', 'calibration_estimate', 'assessment_realized',
                                             'kappa_quantiles'})

    def test_the_realized_plant_is_reported_against_the_nominal_with_its_standard_error(self):
        # every kappa comes from the one calibration cohort, so its error shifts all planted Sharpes together: the
        # realized mean minus 1.0 and its SE are the check the recall interval cannot give (amendment 2)
        realized = np.array([r['planted']['sharpe'] for r in self.res['campaigns']['planted-10']])
        got = self.res['plant']['assessment_realized']
        self.assertIn('mean_minus_nominal', got)
        self.assertIn('mean_se', got)
        self.assertAlmostEqual(got['mean_minus_nominal'], realized.mean() - 1.0, delta=1e-4)
        self.assertAlmostEqual(got['mean_se'], realized.std(ddof=1) / math.sqrt(len(realized)), delta=1e-4)
        self.assertTrue(any('frozen floors and the frozen kappas' in c and 'shared' in c for c in self.res['caveats']))

    def test_a_stress_full_of_survivors_cannot_move_the_assessment_or_the_decision(self):
        original = dn.stress_panel

        def trending(src, index, cfg, seeds):
            """The stress panel with a +0.4% overnight drift on every row: trend candidates survive it."""
            p = original(src, index, cfg, seeds)
            drift = np.cumprod(np.full(p['close'].shape, 1.004), axis=0)
            out = {k: (v * drift if k != 'volume' else v) for k, v in p.items()}
            out['high'], out['low'] = np.maximum(out['open'], out['close']), np.minimum(out['open'], out['close'])
            return out

        with patch.object(dn, 'stress_panel', trending):
            hot = dn.run(self.cfg, source(), self.tmp, self.tmp / 'unused.jsonl', splits, log=lambda *_: None,
                         write=False)
        hits = lambda res: {c['config']: c['hits'] for c in res['dependence_stress']['configs']}
        self.assertGreater(sum(hits(hot).values()), sum(hits(self.res).values()))  # the stress did change
        self.assertGreater(min(hits(hot).values()), 0)
        keep = lambda res: json.dumps({k: res[k] for k in ('configs', 'summary', 'hypothesis_met', 'frozen', 'plant')},
                                      sort_keys=True, default=str)
        self.assertEqual(keep(hot), keep(self.res))
        for key in ('null-5', 'null-10', 'planted-10'):
            self.assertEqual(json.dumps(hot['campaigns'][key], sort_keys=True, default=str),
                             json.dumps(self.res['campaigns'][key], sort_keys=True, default=str))

    def test_the_run_is_deterministic(self):
        again = dn.run(self.cfg, source(), self.tmp, self.tmp / 'unused.jsonl', splits, log=lambda *_: None,
                       write=False)
        self.assertEqual(comparable(again), comparable(self.res))
        other = dn.run({**self.cfg, 'seed': self.cfg['seed'] + 1}, source(), self.tmp, self.tmp / 'unused.jsonl',
                       splits, log=lambda *_: None, write=False)
        self.assertNotEqual(comparable(other), comparable(self.res))


class ZeroEdgeNull(unittest.TestCase):
    """The null (signed-rows-v1) removes the predictability the demeaned block bootstrap leaves; the dependence
    stress (that bootstrap, ``signed=False``) is the counterexample."""

    def test_a_serially_predictable_centered_source_leaves_no_predictability_under_the_null(self):
        src = serially_predictable_source()
        self.assertTrue(np.allclose(src['intraday'].mean(axis=0), 0.0))  # centered: no drift to exploit

        def edge(p: dict) -> tuple[float, float]:
            """Lag-1 autocorrelation of intraday returns, and the t-stat of a trailing 21-day trend rule's gross
            return through the backtester (next_open, no costs)."""
            _, intra = legs(p)
            rho = float(np.corrcoef(intra[1:, 0], intra[:-1, 0])[0, 1])
            close = p['close']
            target = 0.5 * np.sign(close / close.shift(21) - 1).fillna(0.0)
            return rho, tstat(backtest.run(p, target, 'next_open', 0.0, 0.0).daily['gross'])

        rho, t = edge(dn.synthetic_panel(src, LONG, PAIR, np.random.default_rng(7), 5.0))
        self.assertLess(abs(rho), 4 / math.sqrt(len(LONG)))
        self.assertLess(abs(t), 3.0)
        rho, t = edge(dn.synthetic_panel(src, LONG, PAIR, np.random.default_rng(7), 5.0, signed=False))
        self.assertGreater(rho, 0.3)  # about 0.8 x 0.6: block continuations keep the source's lag covariance
        self.assertGreater(t, 8.0)  # a trailing trend signal still contains the recent returns

    def test_the_overnight_times_intraday_term_has_zero_mean_under_the_null(self):
        # E[(1 + on)(1 + id) - 1] = E[on] + E[id] + E[on x id]: separate demeaning zeroes the first two only.
        src = same_row_correlated_source()
        on, intra = legs(dn.synthetic_panel(src, LONG, PAIR, np.random.default_rng(8), 5.0))
        for a in range(2):
            self.assertLess(abs(tstat(on[:, a])), 4.0)
            self.assertLess(abs(tstat(intra[:, a])), 4.0)
            for b in range(2):
                self.assertLess(abs(tstat(on[:, a] * intra[:, b])), 4.0, (a, b))
        on, intra = legs(dn.synthetic_panel(src, LONG, PAIR, np.random.default_rng(8), 5.0, signed=False))
        for a in range(2):
            self.assertGreater(tstat(on[:, a] * intra[:, a]), 50.0)  # the stress keeps the same-row covariance

    def test_only_the_signs_differ_from_the_stress_on_the_same_row_path(self):
        src = same_row_correlated_source()
        seeds = dn.campaign_seeds(1, dn.ASSESSMENT, 0)
        cfg = {'universe': PAIR, 'mean_block': 5.0}
        null_on, null_id = legs(dn.null_panel(src, LONG[:500], cfg, seeds))
        st_on, st_id = legs(dn.stress_panel(src, LONG[:500], cfg, seeds))
        np.testing.assert_allclose(np.abs(null_on), np.abs(st_on), rtol=1e-9, atol=1e-12)
        np.testing.assert_allclose(np.abs(null_id), np.abs(st_id), rtol=1e-9, atol=1e-12)
        # one sign per leg and row: the within-leg cross-asset structure is kept exactly
        ratio = null_on / st_on
        np.testing.assert_allclose(ratio[:, 0], ratio[:, 1], rtol=1e-9)
        self.assertEqual(set(np.round(ratio[:, 0]).astype(int)), {-1, 1})

    def test_the_signs_are_fair_and_independent_between_legs(self):
        s = dn.leg_signs(200000, np.random.default_rng(3))
        self.assertEqual(set(np.unique(s)), {-1, 1})
        self.assertLess(abs(s.mean(axis=0)).max(), 0.01)
        self.assertLess(abs((s[:, 0] * s[:, 1]).mean()), 0.01)


class CalibrationCohort(unittest.TestCase):
    def test_the_floor_used_in_assessment_comes_only_from_calibration_campaigns(self):
        cfg = tiny_cfg()
        cfg.update({'stress_campaigns': 1})
        two, three = quiet_run({**cfg, 'campaigns': 2, 'planted_campaigns': 2}), quiet_run(cfg)
        # adding an assessment campaign changes nothing frozen: the floors come from the calibration cohort alone
        self.assertEqual(two['var_floor'], three['var_floor'])
        self.assertEqual(two['frozen']['var_floor'], three['frozen']['var_floor'])
        for res in (two, three):
            cal = res['calibration']['records']
            self.assertEqual(len(cal), cfg['calibration_campaigns'])
            self.assertEqual({tuple(r['spawn_key'][:1]) for r in cal}, {(dn.CALIBRATION,)})
            for n in cfg['n_candidates']:
                floor = res['var_floor'][str(n)]
                self.assertEqual(floor, float(np.median([r['own_var'][str(n)] for r in cal])))
                for key in (f'null-{n}', f'stress-{n}') + ((f'planted-{n}',) if n == cfg['planted_n'] else ()):
                    for r in res['campaigns'][key]:
                        self.assertEqual(r['spawn_key'][0], dn.ASSESSMENT)
                        self.assertEqual(r['var_used'], max(r['own_var'], floor))  # the frozen floor, unchanged
                        z = stats.expected_max_z(n)
                        self.assertAlmostEqual(r['expected_max_sharpe'],
                                               math.sqrt(r['var_used']) * z * math.sqrt(dn.PPY), delta=1e-4)
        # and the calibration cohort is what moves it
        more = quiet_run({**cfg, 'calibration_campaigns': 4})
        self.assertNotEqual(more['var_floor'], three['var_floor'])

    def test_the_cohorts_have_disjoint_seed_namespaces(self):
        cal = dn.campaign_seeds(20261007, dn.CALIBRATION, 3)
        ass = dn.campaign_seeds(20261007, dn.ASSESSMENT, 3)
        self.assertEqual(cal['path'].spawn_key, (dn.CALIBRATION, 3, 0))
        self.assertEqual(ass['path'].spawn_key, (dn.ASSESSMENT, 3, 0))
        self.assertNotEqual(cal['draw'], ass['draw'])
        self.assertEqual(ass['draw'], dn.campaign_seeds(20261007, dn.ASSESSMENT, 3)['draw'])
        self.assertNotEqual(ass['draw'], dn.campaign_seeds(20261007, dn.ASSESSMENT, 4)['draw'])

    def test_the_planted_pick_and_kappa_are_frozen_before_the_assessment_panels(self):
        cfg = tiny_cfg()
        cfg.update({'stress_campaigns': 0})
        a = quiet_run(cfg)
        frozen = {p['campaign']: p for p in a['frozen']['plant']}
        for r in a['campaigns'][f"planted-{cfg['planted_n']}"]:
            self.assertEqual(r['planted']['kappa'], frozen[r['campaign']]['kappa'])
            self.assertEqual(r['planted']['id'], frozen[r['campaign']]['id'])
        # replacing every assessment panel (here by its unsigned stress version) changes the assessment records but
        # no frozen value: the pick and kappa are fixed from the assessment seeds and the calibration panels alone
        original = dn.null_panel
        def flipped(src, index, c, seeds):
            calibration = seeds['spawn_key'][0] == dn.CALIBRATION
            return (original if calibration else dn.stress_panel)(src, index, c, seeds)
        with patch.object(dn, 'null_panel', flipped):
            b = quiet_run(cfg)
        self.assertEqual(a['frozen'], b['frozen'])
        self.assertNotEqual(comparable(a['campaigns']), comparable(b['campaigns']))


class CalibrationScoring(unittest.TestCase):
    """The calibration cohort is scored on the null (signed-rows-v1) panels, never the unsigned stress, and its N = 50
    own variance is the first 50 of each calibration draw: both checked against an independent recomputation."""

    @classmethod
    def setUpClass(cls):
        cls.cfg = {**tiny_cfg(), 'stress_campaigns': 1}
        cls.calls = {'null': [], 'stress': []}
        originals = {'null': dn.null_panel, 'stress': dn.stress_panel}

        def spy(kind):
            def wrapped(src, index, cfg, seeds):
                cls.calls[kind].append(tuple(seeds['spawn_key']))
                return originals[kind](src, index, cfg, seeds)
            return wrapped

        with patch.object(dn, 'null_panel', spy('null')), patch.object(dn, 'stress_panel', spy('stress')):
            cls.res = quiet_run(cls.cfg)

    def test_every_calibration_panel_is_a_null_panel_and_the_stress_never_calibrates(self):
        cfg = self.cfg
        calibration = {k for k in self.calls['null'] if k[0] == dn.CALIBRATION}
        self.assertEqual(calibration, {(dn.CALIBRATION, k) for k in range(cfg['calibration_campaigns'])})
        self.assertEqual([k for k in self.calls['null'] if k[0] == dn.ASSESSMENT],
                         [(dn.ASSESSMENT, c) for c in range(cfg['campaigns'])])
        self.assertEqual(self.calls['stress'], [(dn.ASSESSMENT, c) for c in range(cfg['stress_campaigns'])])

    def test_each_own_variance_is_the_first_n_of_its_calibration_draw_on_the_null_panel(self):
        cfg, big = self.cfg, self.cfg['planted_n']
        src = dn.source_returns(dn.cut(source(), cfg['dev'][1]), cfg['universe'])
        index = dn.synthetic_index(src['calendar'], cfg['dev'], cfg['warmup_rows'])
        dev_index = index[index >= pd.Timestamp(cfg['dev'][0])]
        records = self.res['calibration']['records']
        self.assertEqual([r['campaign'] for r in records], list(range(cfg['calibration_campaigns'])))
        for rec in records:
            seeds = dn.campaign_seeds(cfg['seed'], dn.CALIBRATION, rec['campaign'])
            self.assertEqual(rec['draw_seed'], seeds['draw'])
            ret = dn.candidate_returns(dn.null_panel(src, index, cfg, seeds), grammar.draw(big, seeds['draw']),
                                       dev_index, cfg['cost_bps'], cfg['borrow'])
            x = ret['net']
            sd = x.std(axis=0, ddof=1)
            srs = np.where(ret['degenerate'] | (sd == 0), 0.0, x.mean(axis=0) / np.where(sd > 0, sd, 1.0))
            for n in cfg['n_candidates']:
                with self.subTest(campaign=rec['campaign'], n=n):
                    self.assertAlmostEqual(rec['own_var'][str(n)] / np.var(srs[:n], ddof=1), 1.0, places=12)
            # non-vacuous: the first-N variance differs from the variance over the whole draw
            self.assertNotAlmostEqual(np.var(srs[:cfg['n_candidates'][0]], ddof=1) / np.var(srs, ddof=1), 1.0,
                                      places=6)


class HoldoutPoison(unittest.TestCase):
    def test_rows_after_the_dev_end_cannot_change_the_output(self):
        cfg = tiny_cfg()
        cfg.update({'campaigns': 2, 'planted_campaigns': 2, 'calibration_campaigns': 2, 'stress_campaigns': 1})
        clean = source()
        after = clean['close'].index > pd.Timestamp(DEV_END)
        self.assertGreater(after.sum(), 100)
        run = lambda src: comparable(quiet_run(cfg, src))
        base = run(clean)
        truncated = {k: v.loc[:DEV_END] for k, v in clean.items()}
        self.assertEqual(run(truncated), base)
        for poison in (np.nan, np.inf, -np.inf, 0.0):
            bad = {k: v.copy() for k, v in clean.items()}
            for frame in bad.values():
                frame.loc[after] = poison
            with self.subTest(poison=poison):
                self.assertEqual(run(bad), base)

    def test_the_loader_is_cut_at_the_dev_end(self):
        cfg = dn.spec()
        poisoned = source()
        for frame in poisoned.values():
            frame.loc[frame.index > pd.Timestamp(cfg['dev'][1])] = np.inf
        got = dn.load_source(cfg, loader=lambda symbols: poisoned)
        for frame in got.values():
            self.assertLessEqual(frame.index.max(), pd.Timestamp(cfg['dev'][1]))
            self.assertTrue(np.isfinite(frame.to_numpy()).all())
        with patch.object(dn.data, 'panel', lambda symbols: poisoned):
            self.assertLessEqual(dn.load_source(cfg)['close'].index.max(), pd.Timestamp(cfg['dev'][1]))


class Degenerate(unittest.TestCase):
    def test_degenerate_candidates_are_flagged_count_in_n_and_never_survive(self):
        # 250 rows: tsmom(252) needs 252 closes before its first vote, so it never trades on the dev rows.
        src = source()
        prices = {k: v.iloc[:250] for k, v in src.items()}
        dev_index = prices['close'].index[100:]
        exprs = ['rebalance(5,vol_target(none,direction(long_short,vote(tsmom(252)))))',
                 'rebalance(5,vol_target(none,direction(long_short,vote(tsmom(63)))))',
                 'rebalance(5,vol_target(none,direction(long_short,vote(sma(100)))))']
        ret = dn.candidate_returns(prices, exprs, dev_index, 8.0, 0.01)
        self.assertEqual(ret['degenerate'].tolist(), [True, False, False])

        rng = np.random.default_rng(2)
        rows, n = 600, 12
        x = rng.normal(0.0003, 0.01, (rows, n))
        x[:, [2, 5, 9]] = 0.0
        deg = np.zeros(n, dtype=bool)
        deg[[2, 5, 9]] = True
        R = pd.DataFrame(x, index=pd.bdate_range('2010-01-04', periods=rows))
        cfg = dn.spec()
        sc = dn.score(R, np.full((rows, n), 1e-5), deg, splits(rows), {**cfg, 'spa_reps': 30}, 0)
        self.assertEqual(sc['n'], n)
        self.assertEqual(sc['srs'][deg].tolist(), [0.0, 0.0, 0.0])
        rule = dn.apply_rule(R, sc, 0.0, cfg)
        self.assertEqual(rule['emax'], stats.expected_max_sr(sc['srs'], n_trials=n))
        dropped = stats.expected_max_sr(sc['srs'][~deg], n_trials=int((~deg).sum()))
        self.assertNotEqual(rule['emax'], dropped)  # dropping them would change the benchmark
        self.assertFalse(rule['survive'][deg].any())
        self.assertEqual(rule['dsr'][deg].tolist(), [0.0, 0.0, 0.0])

    def test_the_rule_needs_every_leg(self):
        rng = np.random.default_rng(3)
        rows, n = 1000, 6
        x = rng.normal(0.0, 0.01, (rows, n))
        x[:, 0] += 0.004  # a strong candidate
        R = pd.DataFrame(x, index=pd.bdate_range('2010-01-04', periods=rows))
        cfg = {**dn.spec(), 'spa_reps': 30}
        deg = np.zeros(n, dtype=bool)
        cost = np.zeros((rows, n))
        sc = dn.score(R, cost, deg, splits(rows), cfg, 0)
        self.assertTrue(dn.apply_rule(R, sc, 0.0, cfg)['survive'][0])
        heavy = cost.copy()
        heavy[:, 0] = 0.005  # 2x cost turns it negative
        self.assertFalse(dn.apply_rule(R, dn.score(R, heavy, deg, splits(rows), cfg, 0), 0.0, cfg)['survive'][0])
        half = x.copy()
        half[rows // 2:, 0] = -abs(half[rows // 2:, 0])  # the second dev half loses
        Rh = pd.DataFrame(half, index=R.index)
        self.assertFalse(dn.apply_rule(Rh, dn.score(Rh, cost, deg, splits(rows), cfg, 0), 0.0, cfg)['survive'][0])
        self.assertFalse(dn.apply_rule(R, sc, 1.0, cfg)['survive'][0])  # a floor no Sharpe can clear
        lean = dn.score(R, cost, deg, splits(rows), cfg, None, diagnostics=False)  # the stress scoring
        self.assertEqual(dn.apply_rule(R, lean, 0.0, cfg)['survive'].tolist(),
                         dn.apply_rule(R, sc, 0.0, cfg)['survive'].tolist())


class Plant(unittest.TestCase):
    def test_the_planted_sharpe_is_exact_with_constant_exposure_and_zero_gross_mean(self):
        rng = np.random.default_rng(4)
        gross = rng.normal(0, 0.006, 3000)
        gross -= gross.mean()
        drag = np.full(3000, 0.0001)
        exposure = np.full(3000, 0.8)
        planted, kappa = dn.plant(gross - drag, drag, exposure, 1.0)
        self.assertAlmostEqual(planted.mean() / planted.std(ddof=1) * math.sqrt(252), 1.0, places=9)
        self.assertGreater(kappa, 0)
        with self.assertRaises(ValueError):
            dn.plant(gross, drag, np.zeros(3000), 1.0)

    def test_the_post_plant_sharpe_is_exact_with_variable_exposure(self):
        # Known answer: exposure varies and the drag moves with it; the gross series meets the null's identities
        # exactly in sample (mean 0, covariance 0 with g), so net + kappa g must have Sharpe exactly 1.0, its
        # variance being Var(net) + 2 kappa Cov(net, g) + kappa^2 Var(g).
        rng = np.random.default_rng(5)
        rows = 4000
        g = np.clip(0.55 + 0.4 * np.sin(np.arange(rows) / 37) + rng.normal(0, 0.2, rows), 0.02, 1.0)
        gross = g * rng.normal(0, 0.001, rows)
        X = np.column_stack([np.ones(rows), g])
        gross -= X @ np.linalg.lstsq(X, gross, rcond=None)[0]
        drag = 0.0002 * g + 0.0004 * np.abs(np.diff(g, prepend=g[0]))
        net = gross - drag
        self.assertGreater(g.std(), 0.2)
        self.assertLess(np.cov(net, g)[0, 1], 0)  # the drag rises with exposure
        planted, kappa = dn.plant(net, drag, g, 1.0)
        self.assertAlmostEqual(planted.mean() / planted.std(ddof=1) * math.sqrt(252), 1.0, places=9)
        self.assertAlmostEqual(planted.var(ddof=1) / (net.var(ddof=1) + 2 * kappa * np.cov(net, g)[0, 1]
                                                      + kappa ** 2 * g.var(ddof=1)), 1.0, places=12)
        sd_only = (1.0 * net.std(ddof=1) / math.sqrt(252) + drag.mean()) / g.mean()  # the formula without them
        missed = net + sd_only * g
        self.assertGreater(abs(missed.mean() / missed.std(ddof=1) * math.sqrt(252) - 1.0), 1e-3)
        # pooling panels by their sums gives the kappa of the concatenated series
        halves = [dn.moment_sums(net[s], drag[s], g[s]) for s in (slice(0, 1700), slice(1700, None))]
        pooled = dn.solve_kappa(dn.plant_moments(dn.add_sums(dn.add_sums(None, halves[0]), halves[1])), 1.0)
        self.assertAlmostEqual(pooled / kappa, 1.0, places=10)

    def test_plant_moments_use_the_null_identities_not_the_sample_moments(self):
        # A gross series whose sample mean and covariance with g are far from 0: the plant must still take
        # E[net] = -E[drag] and Cov(net, g) = -Cov(drag, g) (the null's identities), keeping the sample values apart.
        rng = np.random.default_rng(8)
        rows = 3000
        g = np.clip(0.5 + 0.3 * np.sin(np.arange(rows) / 29) + rng.normal(0, 0.15, rows), 0.05, 1.0)
        drag = 0.0002 * g + 0.0003 * np.abs(np.diff(g, prepend=g[0]))
        gross = 0.0004 + 0.002 * (g - g.mean()) + g * rng.normal(0, 0.004, rows)
        net = gross - drag
        m = dn.plant_moments(dn.moment_sums(net, drag, g))
        self.assertAlmostEqual(m['mean_net'] / -drag.mean(), 1.0, places=12)
        self.assertAlmostEqual(m['cov_net_g'] / -np.cov(drag, g)[0, 1], 1.0, places=9)
        self.assertAlmostEqual(m['mean_net_sample'] / net.mean(), 1.0, places=12)
        self.assertAlmostEqual(m['cov_net_g_sample'] / np.cov(net, g)[0, 1], 1.0, places=9)
        self.assertAlmostEqual(m['var_net'] / net.var(ddof=1), 1.0, places=9)
        self.assertGreater(m['mean_net_sample'] - m['mean_net'], 2e-4)  # the gross sample mean, set to 0 by identity
        self.assertGreater(m['cov_net_g_sample'] - m['cov_net_g'], 1e-5)  # likewise Cov(gross, g)
        k = dn.solve_kappa(m, 1.0)
        k_sample = dn.solve_kappa({**m, 'mean_net': m['mean_net_sample'], 'cov_net_g': m['cov_net_g_sample']}, 1.0)
        self.assertIsNotNone(k)
        self.assertIsNotNone(k_sample)
        self.assertGreater(abs(k / k_sample - 1.0), 0.05)

    def test_solve_kappa_hits_the_target_and_refuses_what_cannot_carry_it(self):
        rng = np.random.default_rng(6)
        for _ in range(200):
            m = {'mean_net': -abs(rng.normal(2e-4, 1e-4)), 'mean_g': rng.uniform(0.1, 1.0),
                 'var_g': rng.uniform(0.0, 0.3), 'var_net': rng.uniform(1e-6, 4e-4)}
            m['cov_net_g'] = rng.uniform(-0.9, 0.9) * math.sqrt(m['var_net'] * m['var_g'])
            for sharpe in (0.5, 1.0, 2.0):
                k = dn.solve_kappa(m, sharpe)
                self.assertIsNotNone(k)
                self.assertAlmostEqual(dn.planted_sharpe(m, k) * math.sqrt(252), sharpe, places=8)
                self.assertGreater(m['mean_net'] + k * m['mean_g'], 0)
        base = {'mean_net': -1e-4, 'mean_g': 0.5, 'var_g': 0.1, 'var_net': 1e-4, 'cov_net_g': 0.0}
        self.assertIsNone(dn.solve_kappa({**base, 'mean_g': 0.0}, 1.0))  # no exposure
        self.assertIsNone(dn.solve_kappa({**base, 'var_net': 0.0}, 1.0))  # no variance
        self.assertIsNone(dn.solve_kappa({**base, 'var_g': 1.0}, 30.0))  # E[g]^2 <= s^2 Var(g)


class Decision(unittest.TestCase):
    @staticmethod
    def results(fpr50: int, fpr200: int, recall: int) -> dict:
        row = lambda mode, n, hits: {'mode': mode, 'n_candidates': n, 'campaigns': 100, 'hits': hits,
                                     'rate': hits / 100, 'ci95': [0.0, 1.0], 'var_floor': 2.5e-4}
        return {'null-50': row('null', 50, fpr50), 'null-200': row('null', 200, fpr200),
                'planted-200': row('planted', 200, recall)}

    def test_the_pre_registered_decision_rule(self):
        cfg = dn.spec()
        met, reason, decision = dn.decide(cfg, self.results(5, 5, 50))
        self.assertTrue(met)
        self.assertIn('N = 200', decision)
        self.assertIn('2.500e-04', decision)
        self.assertIn('not calibrated by this study', decision)
        for fpr50, fpr200, recall in ((6, 5, 50), (5, 6, 90), (0, 0, 49)):
            met, reason, decision = dn.decide(cfg, self.results(fpr50, fpr200, recall))
            self.assertFalse(met, (fpr50, fpr200, recall))
            self.assertIn('not met', reason)
            self.assertEqual(decision, 'tighten the survivor rule in a new study before any real campaign; '
                                       'never a looser bar')


class Spec(unittest.TestCase):
    def test_the_spec_matches_the_code(self):
        cfg = dn.spec()
        self.assertEqual((cfg['campaigns'], cfg['n_candidates'], cfg['planted_n'], cfg['planted_sharpe']),
                         (100, [50, 200], 200, 1.0))
        self.assertEqual((cfg['calibration_campaigns'], cfg['stress_campaigns'], cfg['null_generator']),
                         (50, 50, dn.NULL_GENERATOR))
        self.assertEqual((cfg['cost_bps'], cfg['check_cost_multiple'], cfg['borrow']), (8.0, 2.0, 0.01))
        self.assertEqual(cfg['dev'], ['2006-06-01', '2017-12-31'])
        dn.check_design(cfg)
        exp = registry.Experiment.load(dn.EXPERIMENT)
        for broken in ({'grammar_space': 7000}, {'primitives': cfg['primitives'][:-1]}, {'max_pbo': 0.6},
                       {'null_generator': 'demeaned-block-bootstrap'}):
            with self.subTest(broken=broken), self.assertRaises(SystemExit):
                dn.check_spec({**cfg, **broken}, exp.fixed, exp)
        for broken in ({'planted_n': 50}, {'calibration_campaigns': 0}, {'stress_campaigns': 101}):
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                dn.check_design({**cfg, **broken})

    def test_the_rates_are_stated_conditional_on_the_frozen_floors_and_kappas(self):
        # amendment 2: the kappas share one calibration cohort's error, so the intervals are conditional on them too
        f = registry.Experiment.load(dn.EXPERIMENT).fixed
        for field in ('cohorts', 'reporting'):
            self.assertIn('conditional on the frozen floors and the frozen kappas', f[field], field)
        self.assertIn('realized mean minus the nominal 1.0 with its standard error', f['reporting'])
        self.assertNotIn('reported next to it, never used', f['var_floor'])
        self.assertIn('never used to fit or re-estimate it', f['var_floor'])
        self.assertTrue(any(a.startswith('amendment 2,') for a in f['amendments']))
        caveat = next(c for c in dn.CAVEATS if 'calibration cohort' in c and 'kappas' in c)
        self.assertIn('conditional on the frozen floors and the frozen kappas', caveat)

    def test_the_seeds_are_pre_registered_children(self):
        a, b = dn.campaign_seeds(20261007, dn.ASSESSMENT, 3), dn.campaign_seeds(20261007, dn.ASSESSMENT, 3)
        self.assertEqual(a['draw'], b['draw'])
        self.assertEqual([a[k].spawn_key for k in ('path', 'signs', 'planted', 'spa')],
                         [(1, 3, 0), (1, 3, 1), (1, 3, 3), (1, 3, 4)])

    @unittest.skipUnless(HAS_SKFOLIO, 'skfolio is a research-only dependency (requirements-research.txt)')
    def test_the_study_uses_the_gates_cpcv_splits(self):
        cfg = dn.spec()
        got_splits, path_ids, n_paths = dn.default_splits(cfg)(2914)
        self.assertEqual((len(got_splits), n_paths), (45, 9))
        ref = cpcv_gate.make_splits(2914, 10, 2, 5, 21)
        self.assertTrue(np.array_equal(path_ids, ref[1]))


if __name__ == '__main__':
    unittest.main()

"""Factor-adjusted forward returns (lab/research/studies/forward_residual.py, #2984), on synthetic series only.

Known answers: the factors over a span (market is the close ratio less T-bills; trend is the market while the close is
above its 200-close average, with a day's lag, else zero excess), exposures recovered from a holdout built from them at
daily and at five-session spacing, the dropped trend factor, the no-fit cases, a frozen fit that is never recomputed,
a known MinTRL on the residual, a forward residual equal to a planted constant, and the look refused out of order.
Nothing under lab/results is read or written."""
import contextlib
import io
import json
import math
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from lab.research.studies import forward_residual as fr
from lab.research.studies import forward_scorecard as fs

RATE = 0.04 / 360
DAYS = pd.bdate_range('2019-01-01', periods=900)


def cash(a, b):
    return RATE * (b - a)


def closes(seed=0, days=DAYS):
    """A benchmark that trends up, falls far enough to cross under its 200-close average, and recovers."""
    rng = np.random.default_rng(seed)
    drift = np.concatenate([np.full(400, 0.001), np.full(250, -0.002), np.full(len(days) - 650, 0.0015)])
    return pd.Series(100 * np.cumprod(1 + drift + rng.normal(0, 0.004, len(days))), index=days)


def iso(d):
    return d.date().isoformat()


def spans_of(days, step=1):
    picked = [iso(d) for d in days[::step]]
    return list(zip(picked[:-1], picked[1:]))


def holdout(close, b_m, b_t, a=0.0, step=1, start=250, noise=0.0, seed=1):
    """A stored holdout series whose return over each span is rf + a + b_m Market + b_t Trend (+ noise)."""
    days = close.index[start::step]
    f = fr.factor_spans(close, cash, spans_of(days))
    rng = np.random.default_rng(seed)
    r = [0.0] + [rf + a + b_m * m + b_t * t + (rng.normal(0, noise) if noise else 0.0) for m, t, rf, _ in f]
    return pd.Series(r, index=days), 'baseline' if step == 1 else 'equity_curve', step


def fit(close, series, benchmark='SPY', pin=None):
    with mock.patch.object(fr.robustness, 'holdout_returns', return_value=series):
        return fr.fit_sleeve({'holdout': {'x': 1}}, Path('.'), benchmark, close, cash, pin)


class Factors(unittest.TestCase):
    def test_market_is_the_close_ratio_less_tbills_and_trend_follows_the_average_a_day_late(self):
        close = closes()
        s = spans_of(close.index[205:])
        f = fr.factor_spans(close, cash, s)
        above = close > close.rolling(fr.SMA).mean()
        for (d0, d1), (market, trend, rf, on) in zip(s, f):
            a, b = pd.Timestamp(d0), pd.Timestamp(d1)
            self.assertAlmostEqual(rf, RATE * (b - a).days)
            self.assertAlmostEqual(market, close[b] / close[a] - 1 - rf)
            self.assertEqual(on, float(above[a]))  # yesterday's signal, not today's
            self.assertAlmostEqual(trend, market if above[a] else 0.0)
        self.assertGreater(sum(v[3] for v in f), 100)
        self.assertGreater(sum(1 - v[3] for v in f), 100)

    def test_a_longer_span_compounds_the_daily_legs_and_reports_the_share_of_days_on(self):
        close = closes()
        days = close.index[380:440]  # the signal turns off inside this stretch
        daily = fr.factor_spans(close, cash, spans_of(days))
        whole = fr.factor_spans(close, cash, [(iso(days[0]), iso(days[-1]))])[0]
        grow = lambda legs: math.prod(1 + v for v in legs) - 1
        rf = RATE * (days[-1] - days[0]).days
        self.assertAlmostEqual(whole[0], grow(m + r for m, _, r, _ in daily) - rf)
        self.assertAlmostEqual(whole[1], grow(t + r for _, t, r, _ in daily) - rf)
        self.assertAlmostEqual(whole[3], sum(v[3] for v in daily) / len(daily))
        self.assertTrue(0 < whole[3] < 1)

    def test_before_200_closes_the_signal_is_off_and_an_uncovered_span_is_none(self):
        close = closes()
        early = fr.factor_spans(close, cash, spans_of(close.index[:150]))
        self.assertTrue(all(v[3] == 0.0 and abs(v[1]) < 1e-12 for v in early))
        after = iso(close.index[-1] + pd.Timedelta(days=3))
        self.assertEqual(fr.factor_spans(close, cash, [(iso(close.index[-2]), after)]), [None])
        self.assertEqual(fr.factor_spans(close, cash, [('2018-01-01', iso(close.index[5]))]), [None])
        self.assertEqual(fr.factor_spans(close, lambda a, b: None, spans_of(close.index[300:302])), [None])


class Fit(unittest.TestCase):
    def test_the_exposures_are_recovered_at_daily_and_at_five_session_spacing(self):
        close = closes()
        for step in (1, 5):
            with self.subTest(step=step):
                got = fit(close, holdout(close, 0.4, 0.3, a=0.0002, step=step), pin={'hash': 'h1', 'commit': 'c1', 'tier': 'x'})
                self.assertAlmostEqual(got['b_m'], 0.4, places=8)
                self.assertAlmostEqual(got['b_t'], 0.3, places=8)
                self.assertAlmostEqual(got['a'], 0.0002, places=10)
                self.assertEqual((got['sessions_per_return'], got['source']), (step, 'baseline' if step == 1 else 'equity_curve'))
                self.assertEqual(got['spans'], len(close.index[250::step]) - 1)
                self.assertEqual(got['window'], [iso(close.index[250]), iso(close.index[250::step][-1])])
                self.assertTrue(0 < got['signal_on_share'] < 1)
                self.assertEqual(got['e1_pin'], {'hash': 'h1', 'commit': 'c1'})
                self.assertAlmostEqual(got['variance_share_in_fit'], 1.0, places=6)
                self.assertEqual(len(got['inputs_sha256']), 64)

    def test_noise_gives_standard_errors_that_cover_the_truth(self):
        close = closes()
        got = fit(close, holdout(close, 0.4, 0.3, noise=0.002))
        self.assertLess(abs(got['b_m'] - 0.4), 3 * got['se_m'])
        self.assertLess(abs(got['b_t'] - 0.3), 3 * got['se_t'])
        self.assertGreater(got['se_m'], 0)

    def test_a_signal_that_never_changes_drops_the_trend_factor(self):
        up = pd.Series(100 * np.cumprod(1 + np.full(len(DAYS), 0.001) + np.random.default_rng(3).normal(0, 0.0005, len(DAYS))), index=DAYS)
        got = fit(up, holdout(up, 0.7, 0.0, noise=0.0001))
        self.assertEqual((got['b_t'], got['se_t'], got['trend']), (0.0, None, fr.TREND_DROPPED))
        self.assertEqual(got['signal_on_share'], 1.0)
        self.assertAlmostEqual(got['b_m'], 0.7, places=2)

    def test_no_fit_and_no_factors_say_why(self):
        close = closes()
        self.assertEqual(fit(None, holdout(close, 0.4, 0.3), benchmark=fs.TBILLS), {'reading': 'no factors', 'reason': fr.NO_FACTORS})
        # no stored backtest wins over a T-bill benchmark (ai-ideas, tokenized-gap)
        self.assertEqual(fr.fit_sleeve(None, Path('.'), fs.TBILLS, None, cash, None), {'reading': 'no fit', 'reason': 'no holdout'})
        self.assertEqual(fr.fit_sleeve(None, Path('.'), 'SPY', close, cash, None), {'reading': 'no fit', 'reason': 'no holdout'})
        short = holdout(close, 0.4, 0.3)[0].iloc[:fr.MIN_SPANS]  # 19 spans
        self.assertEqual(fit(close, (short, 'baseline', 1)),
                         {'reading': 'no fit', 'reason': f'{fr.MIN_SPANS - 1} usable fit spans, under {fr.MIN_SPANS}', 'source': 'baseline'})
        self.assertEqual(fit(None, holdout(close, 0.4, 0.3))['reason'], 'no benchmark series')

    def test_a_stored_fit_is_never_recomputed(self):
        e1 = {'rows': [{'sleeve': 'a'}, {'sleeve': 'b'}]}
        compute = mock.Mock(side_effect=lambda row: {'b_m': 9.0, 'for': row['sleeve']})
        out = fr.fits({'a': {'b_m': 0.5}}, e1, compute)
        self.assertEqual(out, {'a': {'b_m': 0.5}, 'b': {'b_m': 9.0, 'for': 'b'}})
        compute.assert_called_once_with({'sleeve': 'b'})


class Needed(unittest.TestCase):
    def test_the_residual_minimum_track_record_is_in_e1s_units(self):
        fit_ = {'b_m': 1.0, 'residual_ir_per_span': 0.2, 'sessions_per_return': 5}
        need = fr.residual_needed(fit_, {'periods_per_year': 252}, 40, 252)
        self.assertEqual(need['at_100pct'], math.ceil(fs.min_trl(0.2) * 5 - 40))
        self.assertEqual(need['at_50pct'], math.ceil(fs.min_trl(0.1) * 5 - 40))
        crypto = fr.residual_needed(fit_, {'periods_per_year': 365}, 73, 365)  # a daily book: 365-day spans and days
        self.assertEqual(crypto['at_100pct'], math.ceil(fs.min_trl(0.2) * 5 * 252 / 365 - 73 * 252 / 365))
        self.assertEqual(fr.residual_needed(fit_, {'periods_per_year': 252}, 10_000, 252)['at_100pct'], 0)
        raw = {'at_100pct': 700, 'at_50pct': 2900}
        self.assertIs(fr.residual_needed({'reading': 'no factors'}, {}, 0, 252, raw), raw)  # the residual is the raw excess
        for bad in ({'reading': 'no fit', 'reason': 'no holdout'}, {**fit_, 'residual_ir_per_span': -0.1}, {**fit_, 'residual_ir_per_span': None}):
            self.assertEqual(fr.residual_needed(bad, {'periods_per_year': 252}, 0, 252)['reading'], 'no prediction')


def e1_row(sleeve='etf-sma-trend', benchmark='SPY', figures=fs.WITHHELD, **over):
    return {'sleeve': sleeve, 'benchmark': benchmark, 'status': 'trusted', 'annualisation': 252,
            'counts': {'valued_sessions': 5}, 'prediction': {'periods_per_year': 252},
            'sessions_still_needed': {'at_100pct': 700, 'at_50pct': 2900}, 'figures': figures} | over


class Look(unittest.TestCase):
    def setUp(self):
        self.close = closes()
        self.days = self.close.index[700:800]
        self.fit = {'b_m': 0.4, 'b_t': 0.3, 'residual_ir_per_span': 0.1, 'sessions_per_return': 1}
        f = fr.factor_spans(self.close, cash, spans_of(self.days))
        self.returns = [rf + 0.0003 + 0.4 * m + 0.3 * t for m, t, rf, _ in f]
        self.obs = [(a, b, r) for (a, b), r in zip(spans_of(self.days), self.returns)]

    def test_the_residual_is_what_the_frozen_exposures_leave(self):
        got = fr.residual_statistics(self.obs, self.fit, self.close, cash, 252)
        self.assertAlmostEqual(got['mean_ann'], 0.0003 * 252, places=10)
        self.assertAlmostEqual(got['variance_share'], 1.0, places=10)
        self.assertEqual((got['observations'], got['annualisation']), (len(self.obs), 252))
        self.assertNotAlmostEqual(got['raw_excess_mean_ann'], got['mean_ann'], places=4)
        wrong = fr.residual_statistics(self.obs, {**self.fit, 'b_m': 3.0}, self.close, cash, 252)
        self.assertLess(wrong['variance_share'], 0)  # unclipped: wrong exposures add variance

    def test_a_tbill_benchmark_leaves_the_raw_excess(self):
        got = fr.residual_statistics(self.obs, {'reading': 'no factors'}, None, cash, 252)
        self.assertAlmostEqual(got['mean_ann'], got['raw_excess_mean_ann'])
        self.assertAlmostEqual(got['variance_share'], 0.0)

    def test_an_uncovered_window_is_unavailable_never_a_number(self):
        self.assertIn('DTB3', fr.residual_statistics(self.obs, self.fit, self.close, lambda a, b: None, 252)['reading'])
        self.assertIn('benchmark closes', fr.residual_statistics(self.obs, self.fit, self.close.iloc[:750], cash, 252)['reading'])
        res = {'rows': [{'sleeve': 'x', 'figures': {'reading': 'unavailable: DTB3 does not cover the window'}},
                        {'sleeve': 'y', 'figures': {'mean_ann': 0.1}}, {'sleeve': 'z', 'figures': 'no fit: no holdout'}]}
        self.assertEqual(fr.look_gaps(res), ['x'])

    def records(self):
        navs = np.concatenate([[1.0], np.cumprod(1 + np.asarray(self.returns))])
        return [{'id': f'run-{iso(d)}:etf-sma-trend', 'at': f'{iso(d)}T21:00:00+00:00', 'date': iso(d), 'session': 'close',
                 'sleeve': 'etf-sma-trend', 'config': {'strategy': 's', 'hash': 'h1'}, 'tier': 'incubation',
                 'status': 'reconciled', 'reason': None, 'fill_nav': float(n), 'fee_basis': None, 'killed': False}
                for d, n in zip(self.days, navs)]

    def test_the_look_runs_on_e1s_observations_and_only_where_e1_computed_figures(self):
        window = [iso(self.days[0]), iso(self.days[-1])]
        seen = {'observations': len(self.obs), 'fill_nav_return': fs._chain(self.returns)}
        row = e1_row(figures=seen, window=window)
        got = fr.look_row(row, self.fit, self.records(), {'hash': 'h1', 'tier': 'incubation'}, None, self.close, cash)
        self.assertAlmostEqual(got['mean_ann'], 0.0003 * 252, places=8)
        # another count, or the same count with a restated NAV, is not the record E1's look read
        for other in ({**seen, 'observations': len(self.obs) - 3}, {**seen, 'fill_nav_return': seen['fill_nav_return'] + 1e-6},
                      {'observations': len(self.obs)}):
            with self.assertRaises(SystemExit) as refused:
                fr.look_row(e1_row(figures=other, window=window), self.fit, self.records(),
                            {'hash': 'h1', 'tier': 'incubation'}, None, self.close, cash)
            self.assertIn("E1's look had", str(refused.exception))
        self.assertEqual(fr.look_row(e1_row(figures='not trusted: no number'), self.fit, [], None, None, None, cash),
                         'as E1: not trusted: no number')
        self.assertEqual(fr.look_row(row, {'reading': 'no fit', 'reason': 'no holdout'}, [], None, None, None, cash),
                         'no fit: no holdout')


class Run(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.close = closes()
        self.frozen = None  # what frozen_before says of the fit file: committed before E1's look
        self.series = holdout(self.close, 0.4, 0.3, a=0.0002, noise=0.001)
        for p in (mock.patch.object(fr, 'RESULTS', self.dir), mock.patch.object(fr.data, 'bars', side_effect=self.bars),
                  mock.patch.object(fr.robustness, 'holdout_returns', side_effect=lambda h, r: self.series if h else (None, 'no holdout', 1)),
                  mock.patch('lab.research.drift.tbill', return_value=[('2018-01-01', 0.04)]),
                  mock.patch('lab.research.drift.accrual', return_value=cash),
                  mock.patch.object(fr, 'frozen_before', side_effect=lambda path, day: self.frozen)):
            p.start()
            self.addCleanup(p.stop)
        (self.dir / 'etf-sma-trend.json').write_text(json.dumps({'holdout': {'x': 1}}))
        self.e1({'mode': 'interim'})

    def bars(self, symbol, refresh=False):
        return pd.DataFrame({'close': self.close})

    def e1(self, over):
        rows = [e1_row(), e1_row('ai-ideas', fs.TBILLS), e1_row('ai-ratings', 'SPY'), e1_row('tokenized-gap', fs.TBILLS)]
        doc = {'mode': 'interim', 'as_of': '2026-11-23', 'window': ['2026-11-16', fs.END], 'through': '2026-11-20',
               'pins': {'etf-sma-trend': {'hash': 'h1', 'commit': 'c1'}}, 'rows': rows} | over
        (self.dir / fs.FILE).write_text(json.dumps(doc))

    def run_main(self, *argv):
        with contextlib.redirect_stdout(io.StringIO()):
            fr.main(list(argv))
        return json.loads((self.dir / fr.FILE).read_text())

    def test_an_interim_read_freezes_the_fit_and_shows_no_forward_figure(self):
        res = self.run_main()
        rows = {r['sleeve']: r for r in res['rows']}
        self.assertEqual(res['mode'], 'interim')
        self.assertTrue(all(r['figures'] == fs.WITHHELD for r in res['rows']))
        self.assertAlmostEqual(rows['etf-sma-trend']['fit']['b_m'], 0.4, places=1)
        self.assertEqual(rows['etf-sma-trend']['sessions_still_needed']['raw_excess'], {'at_100pct': 700, 'at_50pct': 2900})
        self.assertIn('at_100pct', rows['etf-sma-trend']['sessions_still_needed']['residual'])
        self.assertEqual(rows['ai-ideas']['fit'], {'reading': 'no fit', 'reason': 'no holdout'})
        self.assertEqual(json.loads((self.dir / fr.FIT_FILE).read_text())['e1'],
                         {'mode': 'interim', 'as_of': '2026-11-23', 'through': '2026-11-20'})
        self.assertEqual(rows['ai-ratings']['fit'], {'reading': 'no fit', 'reason': 'no holdout'})  # an owned book: no stored backtest
        self.assertIn('own look', rows['tokenized-gap']['sessions_still_needed']['residual']['reading'])
        frozen = (self.dir / fr.FIT_FILE).read_text()
        self.assertEqual(json.loads(frozen)['sleeves']['etf-sma-trend']['e1_pin'], {'hash': 'h1', 'commit': 'c1'})
        # A later read with different backtest data keeps the stored exposures: no refit inside the window.
        self.series = holdout(self.close, 1.5, -0.5, noise=0.001)
        again = self.run_main()
        self.assertEqual((self.dir / fr.FIT_FILE).read_text(), frozen)
        self.assertEqual(again['rows'], res['rows'])
        md = (self.dir / f'{fr.STUDY}.md').read_text()
        self.assertIn('No residual, mean or t before the look.', md)
        self.assertIn('| etf-sma-trend | SPY | trusted |', md)
        self.assertIn('"this sleeve is the factor", not "no skill"', md)

    def test_the_look_is_refused_out_of_order(self):
        env = mock.patch.dict('os.environ', {'HOLDOUT_REVIEW': '#2984'})
        with env, self.assertRaises(SystemExit) as early:
            self.run_main('--look')
        self.assertIn("E1's look, which has not been taken", str(early.exception))
        self.e1({'mode': 'look'})
        for argv in (['--look'], []):  # once E1's look exists no exposure is fitted, by a look or an interim read
            with env, self.assertRaises(SystemExit) as unfrozen:
                self.run_main(*argv)
            self.assertIn("no exposure is fitted once E1's look exists", str(unfrozen.exception))
            self.assertFalse((self.dir / fr.FIT_FILE).exists())
        with self.assertRaises(SystemExit) as unreviewed, mock.patch.dict('os.environ', {'HOLDOUT_REVIEW': ''}):
            self.run_main('--look')
        self.assertIn('HOLDOUT_REVIEW', str(unreviewed.exception))
        (self.dir / fr.FILE).write_text(json.dumps({'mode': 'look'}))
        with self.assertRaises(SystemExit) as twice:
            self.run_main()
        self.assertIn('once already', str(twice.exception))

    def test_the_look_writes_figures_only_where_e1_did(self):
        self.run_main()  # freezes the fit
        days = self.close.index[700:760]
        f = fr.factor_spans(self.close, cash, spans_of(days))
        fitted = json.loads((self.dir / fr.FIT_FILE).read_text())['sleeves']['etf-sma-trend']
        returns = [rf + 0.0004 + fitted['b_m'] * m + fitted['b_t'] * t for m, t, rf, _ in f]
        navs = np.concatenate([[1.0], np.cumprod(1 + np.asarray(returns))])
        live_dir = self.dir / 'live'
        live_dir.mkdir()
        (live_dir / 'valuations.jsonl').write_text(''.join(json.dumps(
            {'id': f'run-{iso(d)}:etf-sma-trend', 'at': f'{iso(d)}T21:00:00+00:00', 'date': iso(d), 'session': 'close',
             'sleeve': 'etf-sma-trend', 'config': {'strategy': 's', 'hash': 'h1'}, 'tier': 'incubation', 'status': 'reconciled',
             'reason': None, 'fill_nav': float(n), 'fee_basis': None, 'killed': False}) + '\n' for d, n in zip(days, navs)))
        window = [iso(days[0]), iso(days[-1])]
        self.e1({'mode': 'look', 'rows': [e1_row(figures={'observations': len(returns), 'fill_nav_return': fs._chain(returns)}, window=window),
                                          e1_row('ai-ratings', 'SPY', figures='counts only here: its figures wait for its own look')],
                 'pins': {'etf-sma-trend': {'hash': 'h1', 'commit': 'c1', 'tier': 'incubation'}}})
        fits_now = json.loads((self.dir / fr.FIT_FILE).read_text())
        fits_now['sleeves'] = {k: v for k, v in fits_now['sleeves'].items() if k in ('etf-sma-trend', 'ai-ratings')}
        (self.dir / fr.FIT_FILE).write_text(json.dumps(fits_now))
        env = mock.patch.dict('os.environ', {'HOLDOUT_REVIEW': '#2984'})
        self.frozen = 'forward_residual_fit.json is not committed'
        with env, self.assertRaises(SystemExit) as uncommitted:  # written and read by one session: not frozen
            self.run_main('--look', '--live', str(live_dir))
        self.assertIn('is not committed', str(uncommitted.exception))
        self.frozen = None
        with env, mock.patch.object(fr.data, 'DATA_VERSION', 'another'), self.assertRaises(SystemExit) as moved:
            self.run_main('--look', '--live', str(live_dir))
        self.assertIn('another DATA_VERSION', str(moved.exception))
        self.assertFalse((self.dir / fr.FILE).exists() and json.loads((self.dir / fr.FILE).read_text())['mode'] == 'look')
        with env:
            res = self.run_main('--look', '--live', str(live_dir))
        rows = {r['sleeve']: r for r in res['rows']}
        self.assertEqual((res['mode'], res['review']), ('look', '#2984'))
        self.assertAlmostEqual(rows['etf-sma-trend']['figures']['mean_ann'], 0.0004 * 252, places=8)
        self.assertEqual(rows['ai-ratings']['figures'], 'as E1: counts only here: its figures wait for its own look')


class Frozen(unittest.TestCase):
    """frozen_before on a real repository: only a fit committed unchanged, last before E1's look, counts."""

    def git(self, *args, day='2026-12-01', stamp=None):
        stamp = stamp or f'{day}T12:00:00+00:00'
        env = os.environ | {'GIT_AUTHOR_DATE': stamp, 'GIT_COMMITTER_DATE': stamp, 'GIT_AUTHOR_NAME': 't', 'GIT_COMMITTER_NAME': 't',
                            'GIT_AUTHOR_EMAIL': 't@example.invalid', 'GIT_COMMITTER_EMAIL': 't@example.invalid'}
        subprocess.run(['git', '-c', 'commit.gpgsign=false', *args], cwd=self.repo, env=env, check=True, capture_output=True)

    def test_only_a_fit_committed_unchanged_before_the_look_is_frozen(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve()
        path = self.repo / 'fit.json'
        with mock.patch.object(fr, 'REPO', self.repo):
            self.assertIn('cannot be read', fr.frozen_before(path, '2027-04-02'))  # not a repository at all
            self.git('init', '-q')
            path.write_text('{}')
            self.assertEqual(fr.frozen_before(path, '2027-04-02'), 'fit.json is not committed')
            self.git('add', 'fit.json')
            self.assertEqual(fr.frozen_before(path, '2027-04-02'), 'fit.json differs from its committed copy')  # staged only
            self.git('commit', '-qm', 'fit')
            self.assertIsNone(fr.frozen_before(path, '2027-04-02'))
            self.assertIn("not before E1's look on 2026-12-01", fr.frozen_before(path, '2026-12-01'))  # the same day is not before
            self.assertIn("not before E1's look on 2026-11-30", fr.frozen_before(path, '2026-11-30'))
            path.write_text('{"b_m": 2}')
            self.assertEqual(fr.frozen_before(path, '2027-04-02'), 'fit.json differs from its committed copy')
            self.git('commit', '-qam', 'a sleeve added', day='2027-01-05')  # a committed change before the look is on the record
            self.assertIsNone(fr.frozen_before(path, '2027-04-02'))
            self.assertIn('last committed on 2027-01-05', fr.frozen_before(path, '2027-01-05'))
            # The commit's day is read in UTC, as E1's as_of is: 23:30 at UTC-5 on the 9th is already the 10th.
            path.write_text('{"b_m": 3}')
            self.git('commit', '-qam', 'late', stamp='2027-01-09T23:30:00-05:00')
            self.assertIn('last committed on 2027-01-10', fr.frozen_before(path, '2027-01-10'))
            self.assertIsNone(fr.frozen_before(path, '2027-01-11'))


if __name__ == '__main__':
    unittest.main()

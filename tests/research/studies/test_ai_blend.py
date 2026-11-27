"""The AI forecast blended with the market and recalibrated (#2983): lab/research/studies/ai_blend.py and
lab.predmarkets.calibration.versus_raw, on synthetic rows only.

Known answers: the blend and the recalibration at their end points, the fit set's rule (settled before E8's window,
one row per ticker, the earliest), a grid weight recovered from outcomes drawn from a known blend, an overconfident
forecaster recalibrated toward one half, the degenerate arms, a window that opens at the fit's commit, counts with no
figure before the look, and the bar's four verdicts. No file under lab/results is read or written."""
import contextlib
import importlib.util
import io
import json
import math
import os
import random
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lab.predmarkets import calibration as cal
from lab.research.studies import ai_blend as ab

SINCE = '2026-12-01T00:00:00Z'
HAS_SCIPY = importlib.util.find_spec('scipy') is not None
NEEDS_SCIPY = 'the fit uses scipy, a research-only dependency (requirements-research.txt)'


def forecast(market, pairs, outcome, settled='2027-01-10', first='2026-12-05T12:00:00Z'):
    """A settled forecast whose history holds ``pairs`` of (p, mid), the first at ``first``."""
    history = [{'at': first if i == 0 else f'2026-12-{10 + i:02d}T12:00:00Z', 'action': 'set' if i == 0 else 'move',
                'p': p, 'mid': m} for i, (p, m) in enumerate(pairs)]
    return {'market': market, 'outcome': outcome, 'settled_at': f'{settled}T19:00:00', 'model': 'm', 'prompt_version': 'v1',
            'history': history}


MAPS = {'blend': {'w': 0.5, 'tested': True}, 'recalibration': {'alpha': 0.0, 'beta': 0.5, 'tested': True}}


class Maps(unittest.TestCase):
    def test_the_blend_runs_from_the_mid_to_the_forecast_and_clips_only_inside_the_logit(self):
        self.assertAlmostEqual(cal.blended(0.8, 0.3, 0.0), 0.3)
        self.assertAlmostEqual(cal.blended(0.8, 0.3, 1.0), 0.8)
        half = cal.blended(0.8, 0.2, 0.5)
        self.assertAlmostEqual(half, 0.5)  # equal and opposite log-odds
        self.assertAlmostEqual(cal.blended(1.0, 0.5, 1.0), 0.99)
        self.assertAlmostEqual(cal.blended(0.0, 0.5, 1.0), 0.01)

    def test_the_recalibration_is_the_identity_at_zero_and_one_and_shrinks_below_it(self):
        self.assertAlmostEqual(cal.recalibrated(0.7, 0.0, 1.0), 0.7)
        self.assertAlmostEqual(cal.recalibrated(0.9, 0.0, 0.5), 0.75)  # log-odds 9 -> 3
        self.assertAlmostEqual(cal.recalibrated(0.5, math.log(3), 1.0), 0.75)
        self.assertEqual(cal.recalibrated(0.01, -10, 200), 0.0)   # far tails stay finite, never an OverflowError
        self.assertEqual(cal.recalibrated(0.99, 10, 200), 1.0)


def outcomes_db(folder, rows):
    path = Path(folder) / 'scanners.sqlite'
    con = sqlite3.connect(path)
    con.execute('CREATE TABLE forecast_outcomes(forecast_id TEXT PRIMARY KEY, market TEXT, resolved_at TEXT, outcome REAL, '
                'ai_p REAL, market_p REAL)')
    con.executemany('INSERT INTO forecast_outcomes VALUES (?, ?, ?, ?, ?, ?)', rows)
    con.commit()
    con.close()
    return path


class FitSet(unittest.TestCase):
    def test_only_outcomes_settled_before_e8s_window_one_per_ticker_the_earliest(self):
        with tempfile.TemporaryDirectory() as d:
            db = outcomes_db(d, [
                ('f2', 'KXA-1', '2026-11-12T10:00:00', 1, 0.7, 0.6),     # a later forecast of the same ticker
                ('f1', 'KXA-1', '2026-11-10T10:00:00', 1, 0.9, 0.5),     # the earliest: kept
                ('f3', 'KXB-1', '2026-11-19T23:59:00', 0, 0.2, 0.3),
                ('f4', 'KXC-1', '2026-11-20T00:00:00', 1, 0.6, 0.5),     # settled on the window's first day: E8's
                ('f5', 'KXD-1', '2026-11-11T10:00:00', 0.5, 0.6, 0.5),   # not a 0 or 1 outcome
                ('f6', 'KXE-1', '2026-11-11T10:00:00', 1, None, 0.5),    # no forecast probability
                ('f7', 'KXF-1', '2026-11-11T10:00:00', 0, 0.4, 1.4),     # a mid outside [0, 1]
                ('analyst-9', 'KXG-1', '2026-11-11T10:00:00', 1, 0.8, 0.5),  # another forecaster: never in E8's history
                ('f8', 'KXH-1', '2026-11-09T10:00:00', 1, 0.6, None),    # the ticker's earliest row is invalid ...
                ('f9', 'KXH-1', '2026-11-12T10:00:00', 1, 0.6, 0.4),     # ... so its earliest valid one is kept
            ])
            self.assertEqual(ab.fit_rows(db, '2026-11-20'),
                             [('KXA-1', 0.9, 0.5, 1), ('KXB-1', 0.2, 0.3, 0), ('KXH-1', 0.6, 0.4, 1)])


def drawn(n, truth, seed=7):
    """``n`` fit rows whose outcomes are drawn from ``truth(p, mid)``."""
    rng = random.Random(seed)
    rows = []
    for i in range(n):
        p, mid = rng.uniform(0.05, 0.95), rng.uniform(0.05, 0.95)
        rows.append((f'KX{i}-1', p, mid, int(rng.random() < truth(p, mid))))
    return rows


@unittest.skipUnless(HAS_SCIPY, NEEDS_SCIPY)
class Fit(unittest.TestCase):
    def test_a_known_blend_weight_is_recovered_on_the_grid(self):
        got = ab.fit(drawn(4000, lambda p, mid: cal.blended(p, mid, 0.3)))
        self.assertEqual((got['blend']['w'], got['blend']['tested']), (0.3, True))
        self.assertLess(got['blend']['fit_brier'], min(got['blend']['clipped_p_brier'], got['blend']['mid_brier']))
        self.assertEqual((got['n'], len(got['sha256'])), (4000, 64))

    def test_an_overconfident_forecaster_is_pulled_toward_one_half(self):
        got = ab.fit(drawn(4000, lambda p, mid: cal.recalibrated(p, 0.0, 0.4)))['recalibration']
        self.assertTrue(got['tested'] and got['converged'])
        self.assertAlmostEqual(got['beta'], 0.4, delta=0.08)
        self.assertAlmostEqual(got['alpha'], 0.0, delta=0.08)

    def test_the_penalty_holds_a_small_fit_set_near_no_change(self):
        rows = drawn(12, lambda p, mid: cal.recalibrated(p, 0.0, 0.4))
        small, large = ab.fit(rows)['recalibration'], ab.fit(drawn(4000, lambda p, mid: cal.recalibrated(p, 0.0, 0.4)))['recalibration']
        self.assertLess(abs(small['beta'] - 1), 0.75)
        self.assertLess(abs(large['beta'] - 0.4), abs(small['beta'] - 0.4) + 0.08)

    def test_a_degenerate_arm_is_recorded_and_not_tested(self):
        few = ab.fit(drawn(ab.MIN_FIT - 1, lambda p, mid: p))
        self.assertEqual((few['n'], few['blend']['tested'], few['recalibration']['tested']), (ab.MIN_FIT - 1, False, False))
        self.assertIn(f'under {ab.MIN_FIT}', few['blend']['reading'])
        market = ab.fit(drawn(4000, lambda p, mid: mid))['blend']  # the forecast adds nothing to the mid
        self.assertEqual((market['w'], market['tested']), (0.0, False))
        self.assertIn("E8's own question", market['reading'])
        perfect = ab.fit(drawn(4000, lambda p, mid: p))['blend']  # the mid adds nothing: w = 1 only tests the clip
        self.assertEqual((perfect['w'], perfect['tested']), (1.0, False))
        self.assertIn('clipped', perfect['reading'])
        tie = ab.fit([(f'KX{i}-1', 0.5, 0.5, i % 2) for i in range(20)])  # every weight scores the same
        self.assertEqual(tie['blend']['w'], 0.0)  # a tie goes to the smaller weight
        self.assertEqual((tie['recalibration']['tested'], tie['recalibration']['beta']), (False, 1.0))
        self.assertEqual(ab.fit(drawn(30, lambda p, mid: p))['sha256'], ab.fit(drawn(30, lambda p, mid: p))['sha256'])


class Window(unittest.TestCase):
    def test_a_ticker_with_a_pair_before_the_fit_is_counted_never_scored(self):
        rows = [forecast('KXA-1', [(0.9, 0.5)], 1), forecast('KXB-1', [(0.9, 0.5)], 1, first='2026-11-30T23:59:59Z'),
                forecast('KXC-1', [], 1), forecast('KXA-1', [(0.2, 0.5)], 1, first='2026-12-20T12:00:00Z'), 'x',
                forecast('KXD-1', [(0.4, 0.5)], None)]
        got = cal.versus_raw(rows, MAPS, SINCE)
        self.assertEqual({k: got[k] for k in ('n', 'clusters', 'duplicates', 'no_history', 'before_fit', 'look')},
                         {'n': 1, 'clusters': 1, 'duplicates': 1, 'no_history': 1, 'before_fit': 1, 'look': None})
        self.assertEqual(got['tested'], ['blend', 'recalibration'])

    def test_a_duplicate_writers_earlier_pair_takes_the_ticker_out(self):
        # The kept row (earliest history entry, a retire) has its first scoreable pair after the fit; another
        # writer's row of the same ticker has one before it. "Whichever writer's pair is later": out.
        kept = forecast('KXA-1', [(0.9, 0.5)], 1, first='2026-12-05T12:00:00Z')
        kept['history'].insert(0, {'at': '2026-11-25T12:00:00Z', 'action': 'retire'})
        other = forecast('KXA-1', [(0.6, 0.5)], 1, first='2026-11-28T12:00:00Z')
        other['history'][0]['action'] = 'seed'
        got = cal.versus_raw([kept, other], MAPS, SINCE)
        self.assertEqual((got['n'], got['before_fit'], got['duplicates']), (0, 1, 1))
        self.assertEqual(cal.versus_raw([kept], MAPS, SINCE)['n'], 1)

    def test_before_the_look_there_are_counts_and_no_figure(self):
        got = ab.read([forecast('KXA-1', [(0.9, 0.5)], 1)], {**MAPS, 'n': 30, 'sha256': 'x'}, SINCE, '2026-12-20')
        self.assertEqual((got['mode'], got['counts']['n'], got['counts']['look']), ('interim', 1, None))
        self.assertNotIn('mean', json.dumps(got))
        self.assertEqual(ab.read([], None, None, '2026-12-20')['reading'], 'not fitted yet')
        self.assertIn('not committed', ab.read([], MAPS, None, '2026-12-20')['reading'])


def sample(n, families, p, mid, outcome):
    return [forecast(f'KXF{i % families}-{i}', [(p, mid)], outcome) for i in range(n)]


class Look(unittest.TestCase):
    def test_the_statistic_is_the_mean_per_ticker_difference_from_the_raw_forecast(self):
        rows = [forecast('KXA-1', [(0.9, 0.5), (0.8, 0.6)], 0), forecast('KXB-1', [(0.3, 0.5)], 1)]
        look = cal.versus_raw(rows, MAPS, SINCE, look=True, draws=200)['look']
        q = lambda p, m: cal.blended(p, m, 0.5)  # noqa: E731
        a = ((q(0.9, 0.5) ** 2 - 0.9 ** 2) + (q(0.8, 0.6) ** 2 - 0.8 ** 2)) / 2      # the ticker's pairs weigh as one
        b = (q(0.3, 0.5) - 1) ** 2 - (0.3 - 1) ** 2
        self.assertAlmostEqual(look['methods']['blend']['mean'], (a + b) / 2)
        r = lambda p: cal.recalibrated(p, 0.0, 0.5)  # noqa: E731
        ra = ((r(0.9) ** 2 - 0.9 ** 2) + (r(0.8) ** 2 - 0.8 ** 2)) / 2
        self.assertAlmostEqual(look['methods']['recalibration']['mean'], (ra + (r(0.3) - 1) ** 2 - 0.49) / 2)
        raw = (((0.9 ** 2 - 0.5 ** 2) + (0.8 ** 2 - 0.6 ** 2)) / 2 + (0.49 - 0.25)) / 2
        self.assertAlmostEqual(look['raw_vs_mid'], raw)
        self.assertAlmostEqual(look['methods']['blend']['vs_mid'], look['methods']['blend']['mean'] + raw)
        self.assertEqual((look['interval'], look['methods']['blend']['verdict'], look['chosen']), (0.975, 'insufficient', None))

    def test_one_tested_method_takes_the_full_tail(self):
        one = {'blend': {'w': 0.5, 'tested': True}, 'recalibration': {'tested': False, 'reading': 'identity'}}
        look = cal.versus_raw(sample(60, 30, 0.9, 0.5, 0), one, SINCE, look=True, draws=200)['look']
        self.assertEqual((look['interval'], list(look['methods'])), (0.95, ['blend']))

    def test_the_bar(self):
        wrong = sample(60, 30, 0.9, 0.5, 0)  # a confident forecaster who is wrong: both maps help
        look = cal.versus_raw(wrong, MAPS, SINCE, look=True, draws=300)['look']
        self.assertEqual(look['methods']['blend']['verdict'], 'may replace the raw forecast')
        self.assertEqual(look['chosen'], 'blend')  # both pass: the blend, the simpler use of the price
        self.assertLess(look['methods']['recalibration']['ci'][1], 0)
        right = sample(60, 30, 0.9, 0.5, 1)  # the same forecaster, right: both maps hurt
        self.assertEqual(cal.versus_raw(right, MAPS, SINCE, look=True, draws=300)['look']['methods']['blend']['verdict'], 'worse than raw')
        mixed = wrong[:11] + right[11:]      # right about five times in six: the gains and the losses cancel
        got = cal.versus_raw(mixed, MAPS, SINCE, look=True, draws=300)['look']
        self.assertEqual((got['methods']['blend']['verdict'], got['chosen']), ('no gain', None))
        for short in (sample(49, 30, 0.9, 0.5, 0), sample(60, 19, 0.9, 0.5, 0)):  # E8's floors: tickers, families
            self.assertEqual(cal.versus_raw(short, MAPS, SINCE, look=True, draws=100)['look']['methods']['blend']['verdict'], 'insufficient')
        # an interval below zero is not enough when the method is further from the mid's score than the raw forecast
        self.assertEqual(cal.blend_verdict({'n': 60, 'clusters': 30}, {'ci': [-0.2, -0.1], 'vs_mid': 0.05}, 0.04), 'no gain')
        self.assertEqual(cal.blend_verdict({'n': 60, 'clusters': 30}, {'ci': [-0.2, -0.1], 'vs_mid': 0.04}, 0.04), 'may replace the raw forecast')


@unittest.skipUnless(HAS_SCIPY, NEEDS_SCIPY)
class Run(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.since, self.why = None, 'ai_blend_fit.json is not committed on origin/develop yet: no window'
        for p in (mock.patch.object(ab, 'RESULTS', self.dir), mock.patch.object(ab, 'fitted_since', side_effect=lambda path: self.since),
                  mock.patch.object(ab, 'frozen', side_effect=lambda path: self.why)):
            p.start()
            self.addCleanup(p.stop)
        self.forecasts = self.dir / 'forecasts.json'
        self.forecasts.write_text(json.dumps({'forecasts': sample(60, 30, 0.9, 0.5, 0)}))
        # 22 of 30 at 0.9 against a mid of 0.5 came true: the grid's best weight is 0.5 (a blend of 0.75)
        self.db = outcomes_db(self.dir, [(f'f{i}', f'KX{i}-1', '2026-11-10T10:00:00', int(i < 22), 0.9, 0.5) for i in range(30)])

    def main(self, *argv):
        with contextlib.redirect_stdout(io.StringIO()):
            ab.main(['--forecasts', str(self.forecasts), *argv])

    def test_the_fit_runs_once_and_nothing_is_counted_until_it_is_committed(self):
        self.main()
        self.assertEqual(json.loads((self.dir / ab.FILE).read_text())['reading'], 'not fitted yet')
        self.main('--db', str(self.db))
        fitted = json.loads((self.dir / ab.FIT_FILE).read_text())
        self.assertEqual((fitted['n'], fitted['e8_window_start']), (30, '2026-12-06'))  # the day after the first history entry
        self.assertEqual((fitted['blend']['w'], fitted['blend']['tested']), (0.5, True))
        with self.assertRaises(SystemExit) as again:
            self.main('--db', str(self.db))
        self.assertIn('never refitted', str(again.exception))
        self.main()
        self.assertIn('not committed', json.loads((self.dir / ab.FILE).read_text())['reading'])
        self.since, self.why = SINCE, 'ai_blend_fit.json differs from its copy on origin/develop'
        self.main()  # committed, then edited by hand: not the frozen fit, nothing counted
        self.assertIn('differs from its copy', json.loads((self.dir / ab.FILE).read_text())['reading'])
        self.why = None
        self.main()
        res = json.loads((self.dir / ab.FILE).read_text())
        self.assertEqual((res['mode'], res['counts']['n'], res['counts']['look'], res['fit']['n']), ('interim', 60, None, 30))
        text = ab.summary(res)
        self.assertIn('60 tickers settled in 30 families', text)
        self.assertIn('Arms: blend tested; recalibration tested.', text)
        self.assertNotIn('Look:', text)
        self.assertIn('Not fitted yet: nothing is counted or scored.', ab.summary(ab.read([], None, None, '2026-12-20')))

    def test_the_look_is_dated_reviewed_and_taken_once(self):
        self.main('--db', str(self.db))
        env = mock.patch.dict('os.environ', {'HOLDOUT_REVIEW': '#2983'})
        with env, self.assertRaises(SystemExit) as unfrozen, mock.patch.object(ab, 'datetime') as clock:
            clock.now.return_value.date.return_value.isoformat.return_value = '2027-03-02'
            self.main('--look')  # the fit is not the committed one: the look is refused, nothing written
        self.assertIn('not committed on origin/develop', str(unfrozen.exception))
        self.assertFalse((self.dir / ab.FILE).exists())
        self.since, self.why = SINCE, None
        with self.assertRaises(SystemExit) as unreviewed, mock.patch.dict('os.environ', {'HOLDOUT_REVIEW': ''}):
            self.main('--look')
        self.assertIn('HOLDOUT_REVIEW', str(unreviewed.exception))
        with env, self.assertRaises(SystemExit) as early, mock.patch.object(ab, 'datetime') as clock:
            clock.now.return_value.date.return_value.isoformat.return_value = '2027-02-28'
            self.main('--look')
        self.assertIn(f'on or after {cal.BLEND_LOOK}', str(early.exception))
        with env, mock.patch.object(ab, 'datetime') as clock:
            clock.now.return_value.date.return_value.isoformat.return_value = '2027-03-02'
            self.main('--look')
        res = json.loads((self.dir / ab.FILE).read_text())
        self.assertEqual((res['mode'], res['review'], res['counts']['n']), ('look', '#2983', 60))
        self.assertEqual(res['counts']['look']['methods']['blend']['verdict'], 'may replace the raw forecast')
        self.assertRegex(ab.summary(res), r'Look: blend Brier minus raw -0\.2475, 97\.5% \[[^\]]*\], against the mid \+0\.3125 \(raw \+0\.5600\): may replace')
        with self.assertRaises(SystemExit) as twice:
            self.main()
        self.assertIn('once already', str(twice.exception))


class Since(unittest.TestCase):
    def test_the_window_opens_at_the_fit_files_first_commit_in_utc(self):
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d).resolve()
            path = repo / 'ai_blend_fit.json'

            def git(*args, stamp):
                env = os.environ | {'GIT_AUTHOR_DATE': stamp, 'GIT_COMMITTER_DATE': stamp, 'GIT_AUTHOR_NAME': 't', 'GIT_COMMITTER_NAME': 't',
                                    'GIT_AUTHOR_EMAIL': 't@example.invalid', 'GIT_COMMITTER_EMAIL': 't@example.invalid'}
                subprocess.run(['git', '-c', 'commit.gpgsign=false', *args], cwd=repo, env=env, check=True, capture_output=True)
            with mock.patch.object(ab, 'REPO', repo), mock.patch.object(ab, 'REF', 'main'):
                self.assertIsNone(ab.fitted_since(path))
                self.assertIn('cannot be read', ab.frozen(path))
                git('init', '-q', '-b', 'main', stamp='2026-12-01T00:00:00+00:00')
                (repo / 'other').write_text('x')
                git('add', 'other', stamp='2026-12-01T00:00:00+00:00')
                git('commit', '-qm', 'start', stamp='2026-12-01T00:00:00+00:00')
                path.write_text('{}')
                self.assertIsNone(ab.fitted_since(path))  # written, not committed: no window
                self.assertIn('not committed on main yet', ab.frozen(path))
                git('add', '.', stamp='2026-12-01T00:00:00+00:00')
                git('commit', '-qm', 'fit', stamp='2026-12-01T20:30:00-05:00')
                self.assertEqual(ab.fitted_since(path), '2026-12-02T01:30:00Z')
                self.assertIsNone(ab.frozen(path))
                path.write_text('{"x": 1}')
                self.assertIn('differs from its copy on main', ab.frozen(path))  # edited by hand
                git('checkout', '-qb', 'work', stamp='2027-01-05T12:00:00+00:00')
                git('commit', '-qam', 'refit on a branch', stamp='2027-01-05T12:00:00+00:00')
                self.assertEqual(ab.fitted_since(path), '2026-12-02T01:30:00Z')  # the record is main, not this checkout
                self.assertIn('differs from its copy on main', ab.frozen(path))
                git('checkout', '-q', 'main', stamp='2027-01-05T12:00:00+00:00')
                git('merge', '-q', '--ff-only', 'work', stamp='2027-01-05T12:00:00+00:00')
                self.assertIn('changed after its fit (2 commits on main)', ab.frozen(path))  # a refit that reached main
                self.assertEqual(ab.fitted_since(path), '2026-12-02T01:30:00Z')


if __name__ == '__main__':
    unittest.main()

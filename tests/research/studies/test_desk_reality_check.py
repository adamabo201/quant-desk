"""The desk-level reality check (lab/research/studies/desk_reality_check.py, #2797), on synthetic trials only.

Known answers: zero skill recovers the expected-maximum hurdle and rarely rejects; one planted edge is the best look
and is detected; the effective N of independent, identical and blocked series; the look count (a same-config re-look
once, another config twice); families; the board field. Results files are written to a temporary directory; nothing
under lab/results is read or written."""
import json
import math
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from lab.research.discovery import stats
from lab.research.studies import desk_reality_check as rc

YIELD = 0.02
DATES = pd.bdate_range('2018-01-02', periods=2200)[::5]  # 440 points over about 8.7 years, as the 2018+ grid
YEARS = (DATES[-1] - DATES[0]).days / 365.25
TBILL = pd.Series(YIELD, index=pd.bdate_range('2001-01-01', '2027-01-01'))


def cfg(targets, reps=300) -> dict:
    return {'targets': sorted(targets), 'seed': 7, 'reps': reps, 'mean_block': 10.0, 'min_common_points': 100,
            'merge_start_days': 7, 'alpha': 0.05}


def equity(noise: np.ndarray, dates=DATES) -> list:
    """Equity points whose returns over cash (the study's own cash rule) are exactly ``noise`` (len(dates) - 1)."""
    days = np.asarray((dates[1:] - dates[:-1]).days, dtype=float)
    r = noise + YIELD * days / 365
    lv = np.concatenate([[1.0], np.cumprod(1 + r)])
    return [[str(d.date()), float(v)] for d, v in zip(dates, lv)]


def per_interval(annual_sharpe: float, n: int = len(DATES) - 1, years: float = YEARS) -> float:
    return annual_sharpe / math.sqrt(n / years)


def result(name, eq, window=('2018-01-01', None), strategy='sma_trend', config=None, previous=()) -> dict:
    config = config or {'w': 1}
    return {'experiment': name, 'strategy': strategy, 'holdout_window': list(window),
            'holdout': {'at': f'2026-09-25T00:00:{len(name) % 60:02d}+00:00', 'config': config, 'looks': 1,
                        'stress': {'start': eq[0][0], 'end': eq[-1][0], 'sharpe': 0.5}, 'equity': eq},
            **({'previous_holdouts': list(previous)} if previous else {})}


class Desk:
    """A temporary results dir, experiments dir and board."""

    def __init__(self, case: unittest.TestCase):
        self.tmp = tempfile.TemporaryDirectory()
        case.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.results, self.experiments = root / 'results', root / 'experiments'
        self.results.mkdir()
        self.experiments.mkdir()
        self.board = self.results / 'leaderboard.json'
        self.verdicts = {}

    def add(self, doc: dict, verdict='FAIL', toml: str | None = None):
        (self.results / f"{doc['experiment']}.json").write_text(json.dumps(doc))
        if toml is not None:
            (self.experiments / f"{doc['experiment']}.toml").write_text(toml)
        self.verdicts[doc['experiment']] = verdict
        self.board.write_text(json.dumps({'experiments': [{'experiment': k, 'verdict': v}
                                                          for k, v in self.verdicts.items()]}))

    def run(self, targets, reps=300):
        return rc.run(cfg(targets, reps), self.results, self.experiments, self.board, TBILL)


class ZeroSkill(unittest.TestCase):
    def test_mean_best_sharpe_of_iid_trials_is_the_hurdle(self):
        rng = np.random.default_rng(1)
        n_points = len(DATES) - 1
        for n in (10, 26, 47):
            x = rng.standard_normal((400, n_points, n))
            sr = x.mean(axis=1) / x.std(axis=1, ddof=1) * math.sqrt(n_points / YEARS)
            want = rc.hurdle(n, 1 / math.sqrt(YEARS))
            self.assertLess(abs(sr.max(axis=1).mean() / want - 1), 0.10, n)
            self.assertLess(abs(sr.std(ddof=1) * math.sqrt(YEARS) - 1), 0.05)  # theory sigma = 1 / sqrt(years)
        one = pd.Series(x[0, :, 0], index=DATES[1:])
        self.assertAlmostEqual(rc.sharpe_t(one, YEARS)[0], sr[0, 0], places=10)

    def test_hurdle_is_zero_for_one_trial_and_none_without_sigma(self):
        self.assertEqual(rc.hurdle(1, 0.3), 0.0)
        self.assertIsNone(rc.hurdle(5, None))
        self.assertAlmostEqual(rc.hurdle(47, 1.0), stats.expected_max_z(47))

    def test_reality_check_rarely_rejects_without_skill(self):
        rng = np.random.default_rng(2)
        ps = [rc.reality_check(rng.standard_normal((300, 10)), 300, 10.0, np.random.SeedSequence(i))
              for i in range(40)]
        self.assertLessEqual(np.mean([p['rc_p'] < 0.05 for p in ps]), 0.15)
        self.assertLessEqual(np.mean([p['spa_p'] < 0.05 for p in ps]), 0.15)

    def test_end_to_end_zero_skill_window(self):
        desk, rng = Desk(self), np.random.default_rng(3)
        for i in range(26):
            desk.add(result(f'null-{i:02d}', equity(rng.standard_normal(len(DATES) - 1) * 0.01),
                            strategy=f's{i}'), verdict='PASS' if i == 0 else 'FAIL')
        res = desk.run(['null-00'])
        w = res['windows'][0]
        self.assertEqual((w['looks'], len(w['families']), w['bootstrap']['used']), (26, 26, 26))
        self.assertAlmostEqual(w['sigma']['theory'], 1 / math.sqrt(YEARS), places=3)
        self.assertLess(abs(w['sigma']['empirical'] / w['sigma']['theory'] - 1), 0.35)
        self.assertGreater(w['bootstrap']['rc_p'], 0.05)
        self.assertGreater(w['bootstrap']['spa_p'], 0.05)
        self.assertGreater(w['effective_n'], 20)  # independent series: close to K = 26
        self.assertEqual(desk.run(['null-00']), res)  # fixed seed: the same answer twice


class PlantedEdge(unittest.TestCase):
    def setUp(self):
        self.desk, rng = Desk(self), np.random.default_rng(4)
        sd = 0.01
        for i in range(25):
            self.desk.add(result(f'null-{i:02d}', equity(rng.standard_normal(len(DATES) - 1) * sd), strategy=f's{i}'))
        planted = (rng.standard_normal(len(DATES) - 1) + per_interval(2.0)) * sd
        self.desk.add(result('planted', equity(planted), strategy='edge'), verdict='PASS')

    def test_planted_edge_is_the_best_look_and_detected(self):
        res = self.desk.run(['planted'], reps=1000)
        b = res['windows'][0]['bootstrap']
        self.assertEqual(b['best'], 'planted')
        self.assertLess(b['rc_p'], 0.01)
        self.assertLess(b['spa_p'], 0.01)
        t = res['targets']['planted']
        self.assertTrue(t['clears'])
        self.assertGreater(t['sharpe_excess'], t['hurdle'])
        self.assertLess(t['holm_p'], 0.01)

    def test_summary_and_markdown_name_the_targets_below_each_hurdle(self):
        res = self.desk.run(['planted'])
        got = rc.summary(res['targets'])
        self.assertEqual(got['below_window'], [])
        self.assertIn('1 PASS/INCUBATE looks checked', got['verdict_reason'])
        out = Path(self.desk.tmp.name) / 'out.md'
        rc.write_markdown({**res, 'summary': got, 'spec': cfg(['planted']), 'caveats': rc.CAVEATS}, out)
        text = out.read_text(encoding='utf-8')
        self.assertIn('| planted | PASS | 2018-01-01..open |', text)
        self.assertIn('Harvey & Liu (2015) is not implemented', text)


class EffectiveN(unittest.TestCase):
    def test_independent_identical_and_blocked(self):
        rng = np.random.default_rng(5)
        x = rng.standard_normal((5000, 8))
        self.assertLess(abs(rc.effective_n(x) - 8), 0.4)
        self.assertAlmostEqual(rc.effective_n(np.repeat(x[:, :1], 6, axis=1)), 1.0, places=6)
        blocks = np.repeat(x[:, :3], 4, axis=1)  # 3 independent groups of 4 identical series
        self.assertLess(abs(rc.effective_n(blocks) - 3), 0.15)
        self.assertEqual(rc.effective_n(x[:, :1]), 1.0)


class Looks(unittest.TestCase):
    def test_relook_with_the_same_config_counts_once_another_config_twice(self):
        desk, rng = Desk(self), np.random.default_rng(6)
        eq = lambda: equity(rng.standard_normal(len(DATES) - 1) * 0.01)
        desk.add(result('same', eq(), previous=[{'config': {'w': 1}, 'looks': 1}]))
        desk.add(result('other', eq(), strategy='x', previous=[{'config': {'w': 2}, 'looks': 1}]))
        desk.add({'experiment': 'kalshi-study', 'holdout': {'at': '2026-10-23', 'looks': 1, 'cash_bar': 0}})
        res = desk.run([])
        w = res['windows'][0]
        self.assertEqual((w['experiments'], w['looks'], w['relooks_counted_once']), (2, 3, 1))
        self.assertEqual(res['desk']['looks'], 3)
        self.assertEqual([x['experiment'] for x in res['listed_looks']], ['kalshi-study'])

    def test_families_follow_vol_managed_base_and_trial_family(self):
        desk = Desk(self)
        (desk.experiments / 'vm.toml').write_text('strategy = "vol_managed"\n[fixed]\nbase = "sma_trend"\n')
        (desk.experiments / 'rep.toml').write_text('strategy = "credit_filter"\ntrial_family = ["vm"]\n')
        self.assertEqual(rc.family('vm', 'vol_managed', desk.experiments), 'sma_trend')
        self.assertEqual(rc.family('rep', 'credit_filter', desk.experiments), 'sma_trend')
        self.assertEqual(rc.family('no-toml', 'saved', desk.experiments), 'saved')

    def test_windows_merge_only_when_starts_are_within_the_days(self):
        w = {'2018-01-01..open': [], '2018-01-02..2026-10-22': [], '2022-01-01..open': []}
        self.assertEqual(rc.merged_groups(w, 7), [['2018-01-01..open', '2018-01-02..2026-10-22']])

    def test_short_common_window_gets_no_bootstrap(self):
        desk, rng = Desk(self), np.random.default_rng(7)
        desk.add(result('a', equity(rng.standard_normal(len(DATES) - 1) * 0.01)))
        half = DATES[::2]
        desk.add(result('b', equity(rng.standard_normal(len(half) - 1) * 0.01, half)))
        odd = DATES[1::2]
        desk.add(result('c', equity(rng.standard_normal(len(odd) - 1) * 0.01, odd), strategy='c'))
        b = desk.run([])['windows'][0]['bootstrap']
        self.assertNotIn('rc_p', b)
        self.assertIn('fewer than 100', b['reason'])


class Cash(unittest.TestCase):
    def test_equity_growing_at_the_tbill_has_zero_excess(self):
        lv = rc.levels(equity(np.zeros(len(DATES) - 1)))
        self.assertLess(float(rc.excess(lv, TBILL).abs().max()), 1e-12)

    def test_no_tbill_before_the_window_is_an_error(self):
        lv = rc.levels(equity(np.zeros(len(DATES) - 1)))
        with self.assertRaises(ValueError):
            rc.excess(lv, TBILL.loc['2020-01-01':])


class Spec(unittest.TestCase):
    def test_committed_spec_loads(self):
        c = rc.spec()
        self.assertEqual((c['seed'], c['reps'], c['mean_block'], c['min_common_points']), (20261114, 5000, 10.0, 100))
        self.assertIn('etf-sma-trend', c['targets'])

    def test_targets_must_match_the_board(self):
        desk = Desk(self)
        desk.add(result('a', equity(np.zeros(len(DATES) - 1) + 1e-4)), verdict='PASS')
        with self.assertRaises(SystemExit):
            desk.run(['someone-else'])

    def test_qualified_without_equity_is_listed_not_covered(self):
        desk = Desk(self)
        desk.add(result('a', equity(np.random.default_rng(8).standard_normal(len(DATES) - 1) * 0.01)))
        desk.add({'experiment': 'carry', 'holdout': {'grid_diagnostic': {}}}, verdict='PASS')
        self.assertEqual(desk.run([])['not_covered'][0]['experiment'], 'carry')


class BoardField(unittest.TestCase):
    def test_only_qualified_rows_with_a_current_holdout_get_numbers(self):
        targets = {'a': {'holdout_at': 'T1', 'hurdle': 0.7, 'sharpe_excess': 0.6, 'clears': False}}
        self.assertIsNone(rc.board_field('a', 'FAIL', 'T1', targets))
        self.assertIn('not computed', rc.board_field('b', 'PASS', 'T1', {})['reason'])
        self.assertIn('stale', rc.board_field('a', 'PASS', 'T2', targets)['reason'])
        got = rc.board_field('a', 'INCUBATE', 'T1', targets)
        self.assertEqual((got['hurdle'], got['clears']), (0.7, False))
        self.assertEqual((got['desk_wide_hurdle'], got['clears_desk_wide']), (None, None))
        targets['a']['desk_wide'] = {'families': {'n': 32, 'theory': 0.5}, 'looks': {'n': 47, 'theory': 0.68}}
        got = rc.board_field('a', 'PASS', 'T1', targets)
        self.assertEqual((got['desk_wide_hurdle'], got['desk_wide_looks'], got['clears_desk_wide']), (0.68, 47, False))
        self.assertEqual(got['source'], 'lab/results/desk_reality_check.json')
        self.assertEqual(rc.board_targets(Path(tempfile.gettempdir()) / 'no-such-file.json'), {})


if __name__ == '__main__':
    unittest.main()

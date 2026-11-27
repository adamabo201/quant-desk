"""Spent holdout windows (lab/research/spent_windows.py, ADR 0040, #2918).

The look limit's arithmetic; looks counted as the desk reality check counts them and shared by overlap; a new toml on
a spent span with a past end is refused, a forward one accepted, a span not spent left alone; a back-dated
`registered` and a holdout changed after its first commit are refused; a look never refuses the experiment that took
it or turns an earlier verdict into an ERROR; the baseline pins each toml's holdout and a malformed line raises; forward windows are reported, not refused; the
rule is on from the acceptance date (2026-11-24, #2933) and None switches it off; every toml the baseline pinned loads
exactly as with the rule off, and no live sleeve leaves ``live.passing()``. Synthetic
results and git repositories go to temporary directories; the golden case reads lab/experiments and writes nothing.
"""
import json
import math
import os
import subprocess
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

from lab.research import registry, spent_windows as sw
from lab.research.discovery import stats

TODAY = date(2026, 12, 10)
RULE = '2026-11-20'
# Set to 1 where the checkout holds the full history (ci.yml's suites job): a missing history then fails the golden
# pin check instead of skipping it.
REQUIRE_HISTORY = 'SPENT_WINDOWS_REQUIRE_HISTORY'


def look(name: str, window=('2018-01-01', None), previous=(), at='2026-09-25T00:00:00+00:00',
         last='2026-09-25') -> dict:
    dates = pd.bdate_range(window[0], window[1] or last)[::5]
    eq = [[str(d.date()), 1.0 + 0.001 * i + 0.002 * (i % 3)] for i, d in enumerate(dates)]
    return {'experiment': name, 'strategy': f'strategy_{name}', 'holdout_window': list(window),
            'holdout': {'at': at, 'config': {'w': 1}, 'looks': 1,
                        'stress': {'start': eq[0][0], 'end': eq[-1][0], 'sharpe': 0.5}, 'equity': eq},
            **({'previous_holdouts': list(previous)} if previous else {})}


def exp(name='new-idea', holdout=('2019-01-01', '2026-06-30'), registered='2026-12-01', kind='backtest'):
    return SimpleNamespace(name=name, holdout=holdout, registered=registered, kind=kind)


class Dirs:
    def __init__(self, case: unittest.TestCase, looks: list[dict], tomls: dict[str, str] | None = None):
        tmp = tempfile.TemporaryDirectory()
        case.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.results, self.experiments = self.root / 'results', self.root / 'experiments'
        self.results.mkdir()
        self.experiments.mkdir()
        for lk in looks:
            (self.results / f"{lk['experiment']}.json").write_text(json.dumps(lk), encoding='utf-8')
        for name, text in (tomls or {}).items():
            (self.experiments / f'{name}.toml').write_text(text, encoding='utf-8')

    def kw(self, rule_from=None) -> dict:
        return {'today': TODAY, 'results_dir': self.results, 'experiments_dir': self.experiments,
                'rule_from': rule_from}


class LookLimit(unittest.TestCase):
    def test_the_limit_is_the_largest_n_whose_luck_stays_under_the_gate_bar(self):
        bar = registry.DEFAULT_PROMOTION['min_holdout_sharpe']
        self.assertEqual(sw.gate_bar(), bar)
        for years in (0.5, 1.0, 1.5, 3.7, 4.4, 4.7, 8.726, 11.0, 13.7, 25.0):
            n = sw.look_limit(years)
            with self.subTest(years=years, n=n):
                self.assertLess(stats.expected_max_z(n) / math.sqrt(years), bar)
                self.assertGreaterEqual(stats.expected_max_z(n + 1) / math.sqrt(years), bar)

    def test_the_numbers_the_adr_states(self):
        self.assertEqual([sw.look_limit(y) for y in (8.726, 4.7, 3.7, 4.4, 13.7, 1.0)], [4, 3, 2, 2, 8, 1])
        self.assertEqual((sw.look_limit(8.85), sw.look_limit(8.95)), (4, 5))  # the edge the ADR names
        self.assertEqual(sw.look_limit(8.726, bar=0.5), 8)  # a higher bar takes more luck, so more looks

    def test_a_window_needs_a_length(self):
        for bad in (0, -1.0, math.nan, None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                sw.look_limit(bad)


class Windows(unittest.TestCase):
    def test_looks_past_the_limit_spend_the_window(self):
        four = Dirs(self, [look(f'e{i}') for i in range(4)])
        (w,) = sw.windows(four.results, four.experiments)
        self.assertEqual((w['window'], w['looks'], w['limit'], w['spent']), ('2018-01-01..open', 4, 4, False))
        five = Dirs(self, [look(f'e{i}') for i in range(5)])
        self.assertTrue(sw.windows(five.results, five.experiments)[0]['spent'])

    def test_a_relook_with_another_config_counts_once_more(self):
        d = Dirs(self, [look('e0', previous=[{'config': {'w': 2}}])] + [look(f'e{i}') for i in range(1, 4)])
        self.assertEqual(sw.windows(d.results, d.experiments)[0]['looks'], 5)

    def test_starts_a_day_apart_share_one_count(self):
        d = Dirs(self, [look(f'{day}-{i}', window=(f'2018-01-0{day}', None)) for day in (1, 2, 3) for i in range(2)])
        self.assertEqual({(w['looks'], w['spent']) for w in sw.windows(d.results, d.experiments)}, {(6, True)})
        (msg,) = sw.check(exp(holdout=('2018-01-04', None)), **d.kw())
        self.assertIn('6 prior looks', msg)

    def test_a_look_covering_less_than_half_the_span_does_not_count(self):
        d = Dirs(self, [look(f'e{i}', window=('2023-01-01', None)) for i in range(5)])
        self.assertEqual(sw.check(exp(holdout=('2008-01-01', '2026-06-30')), **d.kw()), [])
        self.assertTrue(sw.check(exp(holdout=('2022-06-01', '2026-06-30')), **d.kw()))


class Check(unittest.TestCase):
    def setUp(self):
        old = look('old', window=('2007-01-03', '2017-12-29'))
        self.d = Dirs(self, [look(f'e{i}') for i in range(6)] + [old])

    def test_a_past_end_on_a_spent_window_is_refused(self):
        for holdout in (('2019-01-01', '2026-06-30'), ('2018-01-01', None), ('2017-06-01', '2026-03-01')):
            with self.subTest(holdout=holdout):
                (msg,) = sw.check(exp(holdout=holdout), **self.d.kw())
                self.assertIn('6 prior looks by other experiments, limit', msg)

    def test_discovery_tomls_are_inside_the_rule(self):
        self.assertTrue(sw.check(exp(kind='discovery'), **self.d.kw()))

    def test_a_forward_holdout_is_accepted(self):
        self.assertEqual(sw.check(exp(holdout=('2026-12-02', '2027-12-03')), **self.d.kw(RULE)), [])
        self.assertEqual(sw.check(exp(holdout=('2026-12-01', '2027-12-03')), **self.d.kw(RULE)), [])

    def test_a_pinned_future_end_with_a_past_start_is_not_forward(self):
        self.assertTrue(sw.check(exp(holdout=('2026-01-01', '2027-12-03')), **self.d.kw()))

    def test_a_window_that_is_not_spent_is_left_alone(self):
        self.assertEqual(sw.check(exp(holdout=('2008-01-01', '2016-12-31')), **self.d.kw()), [])

    def test_studies_and_no_holdout_are_outside_the_rule(self):
        self.assertEqual(sw.check(exp(kind='kalshi_study'), **self.d.kw()), [])
        self.assertEqual(sw.check(exp(holdout=('none', None)), **self.d.kw()), [])

    def test_a_new_toml_needs_a_registration_date_not_in_the_future(self):
        for registered in ('', 'soon', '2027-01-01'):
            with self.subTest(registered=registered):
                (msg,) = sw.check(exp(holdout=('2026-12-02', '2027-12-03'), registered=registered), **self.d.kw())
                self.assertIn('registered', msg)
        self.assertEqual(sw.check(exp(holdout=('2026-12-02', '2027-12-03'), registered=date(2026, 12, 1)),
                                  **self.d.kw()), [])  # an unquoted TOML date


class BackDated(unittest.TestCase):
    """Review finding 1 (#2938): a typed date must not make a past holdout forward."""

    def setUp(self):
        self.d = Dirs(self, [look(f'e{i}') for i in range(5)])

    def test_a_registered_before_the_rule_is_refused(self):
        (msg,) = sw.check(exp(holdout=('2018-01-02', '2026-06-30'), registered='2018-01-01'), **self.d.kw(RULE))
        self.assertIn('before the rule', msg)

    def test_a_forward_holdout_starts_on_or_after_the_rule_too(self):
        early = SimpleNamespace(name='x', holdout=('2026-11-25', '2027-11-26'), registered='2026-11-24',
                                kind='backtest')
        self.assertEqual(sw.check(early, **self.d.kw('2026-11-24')), [])
        self.assertTrue(sw.check(early, **self.d.kw('2026-11-26')))  # registered and start before the rule

    def _repo(self, author_date: str, holdout: str = '["2026-12-06", "2027-12-08"]', repo: Path | None = None) -> Path:
        """A repository whose commit on ``author_date`` adds (or, given ``repo``, changes) new-idea.toml."""
        new, repo = repo is None, repo or self.d.root / 'repo'
        env = {**os.environ, 'GIT_AUTHOR_DATE': f'{author_date}T12:00:00', 'GIT_COMMITTER_DATE': '2026-12-09T12:00:00'}
        git = ['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', '-c', 'commit.gpgsign=false']
        if new:
            (repo / 'lab/experiments').mkdir(parents=True)
            subprocess.run(git + ['init', '-q', str(repo)], check=True, env=env)
        (repo / 'lab/experiments/new-idea.toml').write_text(f'holdout = {holdout}\n', encoding='utf-8')
        subprocess.run(git + ['-C', str(repo), 'add', '.'], check=True, env=env)
        subprocess.run(git + ['-C', str(repo), 'commit', '-q', '-m', 'add' if new else 'change'], check=True, env=env)
        return repo

    def test_a_registered_before_the_first_commit_is_refused(self):
        repo = self._repo('2026-12-05')
        kw = {**self.d.kw(RULE), 'experiments_dir': repo / 'lab/experiments'}
        (msg,) = sw.check(exp(holdout=('2026-12-06', '2027-12-08'), registered='2026-12-01'), **kw)
        self.assertIn('first committed (2026-12-05)', msg)
        self.assertEqual(sw.check(exp(holdout=('2026-12-06', '2027-12-08'), registered='2026-12-05'), **kw), [])

    def test_a_holdout_changed_after_the_first_commit_is_refused(self):
        """#3594: a forward holdout moved after its first commit (here a later start, after seeing early forward days)
        is a new registration; the holdout as first committed still passes."""
        repo = self._repo('2026-12-05')
        self._repo('2026-12-08', holdout='["2026-12-09", "2027-12-08"]', repo=repo)
        kw = {**self.d.kw(RULE), 'experiments_dir': repo / 'lab/experiments'}
        (msg,) = sw.check(exp(holdout=('2026-12-09', '2027-12-08'), registered='2026-12-05'), **kw)
        self.assertIn('holdout 2026-12-09..2027-12-08 is not the one first committed (2026-12-06..2027-12-08)', msg)
        self.assertEqual(sw.check(exp(holdout=('2026-12-06', '2027-12-08'), registered='2026-12-05'), **kw), [])

    def test_a_toml_committed_after_a_first_check_in_the_same_process_gets_the_pin(self):
        """#3603: "not committed" is not cached, so a long-lived process sees the commit once it is made."""
        repo = self.d.root / 'repo'
        (repo / 'lab/experiments').mkdir(parents=True)
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
        path = repo / 'lab/experiments/new-idea.toml'
        path.write_text('holdout = ["2026-12-06", "2027-12-08"]\n', encoding='utf-8')
        kw = {**self.d.kw(RULE), 'experiments_dir': repo / 'lab/experiments'}
        moved = exp(holdout=('2026-12-09', '2027-12-08'), registered='2026-12-05')
        self.assertEqual(sw.check(moved, **kw), [])  # not committed yet: no pin to compare with
        self.assertIsNone(sw.first_holdout(path))
        self._repo('2026-12-05', repo=repo)  # the same holdout, now committed
        self.assertEqual(sw.first_commit(path), date(2026, 12, 5))
        self.assertEqual(sw.first_holdout(path), '2026-12-06..2027-12-08')
        (msg,) = sw.check(moved, **kw)
        self.assertIn('is not the one first committed (2026-12-06..2027-12-08)', msg)

    def test_without_git_history_only_the_rule_floor_holds(self):
        self.assertIsNone(sw.first_commit(self.d.experiments / 'new-idea.toml'))  # not a repository
        self.assertIsNone(sw.first_holdout(self.d.experiments / 'new-idea.toml'))
        shallow = self.d.root / 'shallow'
        repo = self._repo('2026-12-05')
        subprocess.run(['git', 'clone', '-q', '--depth', '1', f'file://{repo}', str(shallow)], check=True)
        self.assertIsNone(sw.first_commit(shallow / 'lab/experiments/new-idea.toml'))
        self.assertIsNone(sw.first_holdout(shallow / 'lab/experiments/new-idea.toml'))
        self.assertEqual(sw.first_commit(repo / 'lab/experiments/new-idea.toml'), date(2026, 12, 5))
        self.assertEqual(sw.first_holdout(repo / 'lab/experiments/new-idea.toml'), '2026-12-06..2027-12-08')


class OwnLook(unittest.TestCase):
    """Review finding 2 (#2938): spentness is judged from other experiments' looks, at registration."""

    TOML = 'registered = "{}"\n'

    def test_the_look_that_spends_a_window_does_not_refuse_its_owner(self):
        d = Dirs(self, [look(f'e{i}') for i in range(4)] + [look('new-idea')])
        self.assertTrue(sw.windows(d.results, d.experiments)[0]['spent'])
        self.assertEqual(sw.check(exp(), **d.kw()), [])

    def test_a_later_look_never_turns_a_recorded_look_into_an_error(self):
        later = look('e4', at='2026-12-05T00:00:00+00:00')
        d = Dirs(self, [look(f'e{i}') for i in range(4)] + [later, look('new-idea', at='2026-10-01T00:00:00+00:00')])
        self.assertEqual(sw.check(exp(), **d.kw()), [])

    def test_looks_by_experiments_registered_after_it_do_not_count(self):
        tomls = {f'e{i}': self.TOML.format('2026-12-05') for i in range(5)}
        d = Dirs(self, [look(f'e{i}') for i in range(5)], tomls)
        self.assertEqual(sw.check(exp(), **d.kw()), [])
        tomls = {f'e{i}': self.TOML.format('2026-12-01') for i in range(5)}  # the same day counts
        self.assertTrue(sw.check(exp(), **Dirs(self, [look(f'e{i}') for i in range(5)], tomls).kw()))


class Forward(unittest.TestCase):
    def test_forward_windows_are_reported_with_their_limit_and_not_refused(self):
        toml = 'kind = "backtest"\nholdout = ["2026-12-02", "2027-12-0{}"]\n'
        d = Dirs(self, [], {f'f{i}': toml.format(i + 1) for i in range(3)} | {'past': 'holdout = ["2018-01-01"]\n'})
        rows = sw.forward_windows(d.experiments, today=TODAY)
        self.assertEqual({(r['tomls'], r['limit'], r['over']) for r in rows}, {(3, 1, True)})
        self.assertEqual(len(rows), 3)
        self.assertEqual(sw.check(exp(holdout=('2026-12-02', '2027-12-01')), **d.kw(RULE)), [])


class Switch(unittest.TestCase):
    def setUp(self):
        self.d = Dirs(self, [look(f'e{i}') for i in range(5)])

    def test_the_rule_is_on_from_the_acceptance_date_and_none_switches_it_off(self):
        self.assertEqual(registry.SPENT_WINDOW_RULE_FROM, '2026-11-24')  # ADR 0040 accepted 2026-11-24 (#2933)
        with patch.object(registry, 'SPENT_WINDOW_RULE_FROM', None):
            self.assertEqual(sw.enforced(exp(), **self.d.kw()), [])

    def test_once_accepted_new_tomls_are_checked_and_the_baseline_is_not(self):
        kw = {k: v for k, v in self.d.kw().items() if k != 'rule_from'}
        self.assertTrue(sw.enforced(exp(), rule_from=RULE, base={}, **kw))
        self.assertEqual(sw.enforced(exp(), rule_from=RULE, base={'new-idea': '2019-01-01..2026-06-30'}, **kw), [])

    def test_a_baseline_toml_whose_holdout_changed_loses_the_exemption(self):
        kw = {k: v for k, v in self.d.kw().items() if k != 'rule_from'}
        found = sw.enforced(exp(registered='2026-11-25'), rule_from=RULE, base={'new-idea': '2019-01-01..open'}, **kw)
        self.assertIn('holdout changed since the baseline (2019-01-01..open)', found[0])

    def test_the_baseline_file_pins_name_and_holdout(self):
        path = self.d.root / 'baseline.txt'
        path.write_text('# header\na\t2018-01-01..open\nb\t2026-10-26..2027-10-29\n', encoding='utf-8')
        self.assertEqual(sw.baseline(path), {'a': '2018-01-01..open', 'b': '2026-10-26..2027-10-29'})

    def test_a_malformed_or_repeated_baseline_line_raises_rather_than_dropping_an_exemption(self):
        """#2933 risk finding 1: a tab turned into spaces, a stray space or a repeated name used to load as another
        window, so a live sleeve lost its exemption and was sold; it now stops the load (no orders, no sells)."""
        path = self.d.root / 'baseline.txt'
        for bad in ('a 2018-01-01..open', 'a\t2018-01-01..open ', 'a\t', 'a\tb\tc', 'a\t2018-01-01..open\na\t2019..open'):
            path.write_text(f'# header\n{bad}\n', encoding='utf-8')
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                sw.baseline(path)

    def test_the_registry_refuses_a_new_toml_once_switched_on(self):
        toml = ('hypothesis = "x"\nstrategy = "sma_trend"\nuniverse = ["SPY"]\nbenchmark = "SPY"\n'
                'dev = ["2006-06-01", "2017-12-31"]\nregistered = "{reg}"\nholdout = {holdout}\n')
        (self.d.experiments / 'past-end.toml').write_text(
            toml.format(reg='2026-11-13', holdout='["2019-01-01", "2026-06-30"]'), encoding='utf-8')
        (self.d.experiments / 'forward.toml').write_text(
            toml.format(reg='2026-11-13', holdout='["2026-11-16", "2027-11-19"]'), encoding='utf-8')
        with patch.object(registry, 'EXPERIMENTS', self.d.experiments), \
                patch.object(registry, 'RESULTS', self.d.results), \
                patch.object(registry, 'SPENT_WINDOW_RULE_FROM', '2026-11-13'):
            past, forward = registry.Experiment.load('past-end'), registry.Experiment.load('forward')
        self.assertFalse(past.live)
        self.assertIn('shares a spent span', ' '.join(past.refused))
        self.assertFalse(getattr(forward, 'refused', None))


class ScopedFailure(unittest.TestCase):
    """Risk review of #3591: a failure while judging one toml outside the baseline (here two results files holding one
    experiment's holdout, which ``desk_reality_check.load_looks`` raises on) refuses that toml only; every other load,
    and so ``live.passing()``, goes on."""

    TOML = ('hypothesis = "x"\nstrategy = "sma_trend"\nuniverse = ["SPY"]\nbenchmark = "SPY"\n'
            'dev = ["2006-06-01", "2017-12-31"]\nholdout = {holdout}\nlive = {live}\n{registered}')

    def test_a_check_that_raises_refuses_only_the_new_toml(self):
        dup = look('dup')
        d = Dirs(self, [], {
            'sleeve': self.TOML.format(holdout='["2018-01-01"]', live='true', registered=''),
            'new-past': self.TOML.format(holdout='["2019-01-01", "2026-06-30"]', live='false',
                                         registered='registered = "2026-11-24"\n')})
        for file in ('dup-a', 'dup-b'):  # one experiment's holdout in two results files
            (d.results / f'{file}.json').write_text(json.dumps(dup), encoding='utf-8')
        (d.results / 'sleeve.json').write_text(json.dumps({'experiment': 'sleeve', 'verdict': 'INCUBATE',
                                                            'selected': {}, 'holdout': {'stress': {}}}), encoding='utf-8')
        base = d.root / 'baseline.txt'
        base.write_text('# header\nsleeve\t2018-01-01..open\n', encoding='utf-8')
        from lab.trading import live
        with patch.object(registry, 'EXPERIMENTS', d.experiments), patch.object(registry, 'RESULTS', d.results), \
                patch.object(sw, 'BASELINE', base), patch.object(registry, 'SPENT_WINDOW_RULE_FROM', '2026-11-24'), \
                patch.object(registry, 'small_grid_problems', return_value=[]):  # ADR 0042 C is tested elsewhere
            new = registry.Experiment.load('new-past')
            sleeves = [e.name for e in live.passing()]
        self.assertEqual(sleeves, ['sleeve'])
        self.assertFalse(new.live)
        self.assertEqual(new.refused, ['spent-window rule could not be evaluated: ValueError: dup: two results files '
                                       'hold its holdout (ADR 0040)'])


class Golden(unittest.TestCase):
    def test_every_toml_committed_before_acceptance_loads_exactly_as_before(self):
        """#2933 acceptance criterion 1: the 177 tomls the baseline pinned on 2026-11-24 load as with the rule off."""
        base = sw.baseline()
        self.assertEqual(len(base), 177)
        names = [n for n in registry.list_experiments() if n in base]
        self.assertEqual(len(names), len(base))  # a pinned toml that is deleted or renamed fails here
        self.assertTrue(all(base[n] == sw.window_key(registry.Experiment.load(n).holdout) for n in names))
        on = {n: registry.gate_problems(registry.Experiment.load(n)) for n in names}
        with patch.object(registry, 'SPENT_WINDOW_RULE_FROM', None):
            off = {n: registry.gate_problems(registry.Experiment.load(n)) for n in names}
        self.assertEqual(on, off)

    def test_the_pin_runs_on_every_committed_toml_where_history_is_required(self):
        """#3602 review finding 1: ci.yml's suites job checks out the full history and sets REQUIRE_HISTORY, so a
        shallow checkout fails here instead of silently skipping the first-commit checks. Every committed toml resolves
        its first commit and holdout for a committed toml; every toml outside the baseline (the ones the rule judges)
        still has its first holdout; a holdout moved from it is refused. One git log walks the whole history (about a
        second), so the baseline tomls, which the rule never pins, are not walked one by one."""
        names, base = registry.list_experiments(), sw.baseline()
        path = registry.EXPERIMENTS / f'{names[0]}.toml'
        if os.environ.get(REQUIRE_HISTORY) != '1' and sw.first_commit(path) is None:
            self.skipTest('no git history here; CI requires it')
        self.assertIsNotNone(sw.first_holdout(path), names[0])
        for name in (n for n in names if n not in base):
            self.assertEqual(sw.first_holdout(registry.EXPERIMENTS / f'{name}.toml'),
                             sw.window_key(registry.Experiment.load(name).holdout), name)
        moved = exp(name=names[0], holdout=('2099-01-01', '2100-01-01'), registered=str(sw.first_commit(path)))
        (msg,) = sw.check(moved, today=date(2101, 1, 1))
        self.assertIn('is not the one first committed', msg)

    def test_ci_holds_the_history_the_pin_reads(self):
        text = (Path(__file__).resolve().parents[2] / '.github/workflows/ci.yml').read_text(encoding='utf-8')
        suites = text[text.index('\n  suites:\n'):text.index('\n  service:\n')]
        self.assertIn('fetch-depth: 0', suites)
        self.assertRegex(suites, rf'\n\s+{REQUIRE_HISTORY}: "1"\n\s+run: python -m tests.parallel\n')

    def test_every_live_sleeve_stays_in_passing_with_the_rule_on(self):
        """#2933 risk finding 1: no PASS or INCUBATE sleeve leaves ``live.passing()`` (and is sold) when the rule is
        switched on."""
        from lab.trading import live
        on = sorted(e.name for e in live.passing())
        with patch.object(registry, 'SPENT_WINDOW_RULE_FROM', None):
            off = sorted(e.name for e in live.passing())
        self.assertTrue(off)
        self.assertEqual(on, off)


if __name__ == '__main__':
    unittest.main()

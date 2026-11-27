"""The local idea loop (lab/research/local_ideas.py, ADR 0036): the model proposes, deterministic checks and the gate decide."""
import inspect
import json
import os
import subprocess
import tempfile
import time
import tomllib
import unittest
import urllib.error
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

import jsonschema
import pandas as pd

from lab.research import local_ideas, registry, spent_windows

NOW = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)  # the spent-window rule's first day (ADR 0040, #2933)
# midday: run stamps the local date (#3594), and it is the 24th in every timezone from UTC-12 to UTC+11 (#3603)
HYPOTHESIS = ('Time-series trend following earns a premium in emerging and small-cap equity and long bond ETFs '
              'after stressed costs, as in Moskowitz, Ooi and Pedersen (2012).')
TEMPLATE = '''hypothesis = "Faber (2007) trend timing on core ETFs beats buy and hold, as time-series momentum (Moskowitz, Ooi & Pedersen 2012) predicts."
strategy = "sma_trend"
universe = ["SPY", "EFA", "IEF"]
benchmark = "SPY"
dev = ["2006-06-01", "2017-12-31"]
holdout = ["2018-01-01"]
cost_bps = 3
stress_cost_bps = 8
live = true
allocation = 0.5

[fixed]
rebalance = 21

[grid]
window = [150, 200]
'''
OTHER = TEMPLATE.replace('"SPY", "EFA", "IEF"', '"QQQ", "IWM", "EEM", "TLT"').replace('live = true', 'live = false')
OTHER = OTHER.replace('window = [150, 200]', 'window = [100, 150]')  # its own grid: the default idea is no duplicate
GOLD = (TEMPLATE.replace('"sma_trend"', '"gold_real_rate"').replace('"SPY", "EFA", "IEF"', '"GLD", "BIL"')
        .replace('[grid]\nwindow = [150, 200]', '[grid]').replace('rebalance = 21', 'risky = "GLD"'))
CLOSED = TEMPLATE.replace('sma_trend', 'rsi2').replace('[grid]\nwindow = [150, 200]', '[grid]')
STUDY = 'hypothesis = "x"\nkind = "kalshi_study"\nstudy = "s"\nstrategy = "sma_trend"\nuniverse = ["SPY"]\n'
QUEUE = '''# Research queue

| # | name | hypothesis | venue | why now | status |
|---|---|---|---|---|---|
| 1 | first | an idea | Alpaca | because | open |
| 2 | second | another | Alpaca | because | FAIL |

Footer text.
'''
ROSTER = '''schema = 1
registered = "2026-10-01"

[[excluded]]
experiment = "a-study"
reasons = ["study"]
why = "x"
'''


CLOSED_STRATEGIES, CLOSED_WORDS = local_ideas.CLOSED_STRATEGIES, local_ideas.CLOSED_WORDS
FIXTURE_OPEN = {'sma_trend', 'gold_real_rate'}
TREND_WORDS = local_ideas.CLOSED_FAMILIES['trend variants'][1]


def idea(**kw):
    base = {'name': 'trend-em-smallcap-bonds', 'template': 'etf-trend', 'hypothesis': HYPOTHESIS,
            'universe': ['QQQ', 'IWM', 'EEM', 'TLT'], 'fixed': {'rebalance': 21}, 'grid': {'window': [150, 200]},
            'why': 'the core ETFs are covered; these markets are not'}
    return {**base, **kw}


def full_history(syms):  # every symbol has a close on every session: the history check passes, offline
    return pd.DataFrame(1.0, index=pd.bdate_range('1990-01-01', '2026-11-13'), columns=list(syms))


class Base(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.exp, self.res = tmp / 'experiments', tmp / 'results'
        self.exp.mkdir(), self.res.mkdir()
        for name, text in (('etf-trend', TEMPLATE), ('other-trend', OTHER), ('closed-rsi', CLOSED),
                           ('a-study', STUDY)):
            (self.exp / f'{name}.toml').write_text(text)
        (self.exp / 'QUEUE.md').write_text(QUEUE)
        (self.res / 'etf-trend.json').write_text(json.dumps({'dev_dsr': 0.41}))
        self.roster = tmp / 'roster.toml'
        self.roster.write_text(ROSTER)
        for patch in (mock.patch.object(registry, 'EXPERIMENTS', self.exp),
                      mock.patch.object(registry, 'RESULTS', self.res),
                      mock.patch.object(registry, '_tbill', side_effect=OSError('offline')),
                      mock.patch.object(local_ideas, 'roster_path', return_value=self.roster),
                      mock.patch.object(local_ideas, 'closes', side_effect=full_history),
                      # the fixture's templates trade sma_trend and gold_real_rate, which QUEUE.md and the owner's
                      # trend park close; the real closures are ClosedFamilies' tests
                      mock.patch.object(local_ideas, 'CLOSED_STRATEGIES', CLOSED_STRATEGIES - FIXTURE_OPEN),
                      mock.patch.object(local_ideas, 'CLOSED_WORDS',
                                        tuple(w for w in CLOSED_WORDS if w not in TREND_WORDS)),
                      # the fixture's families have no recorded trials; ADR 0042 C: test_registry_small_grid.py
                      mock.patch.object(registry, 'small_grid_problems', return_value=[])):
            patch.start()
            self.addCleanup(patch.stop)
        self.developed = []

    def develop(self, name, rf=None, dsr=0.95):
        self.developed.append(name)
        return {'trials': 2, 'selected': {'window': 200, 'rebalance': 21}, 'dev_dsr': dsr,
                'dev_stats': {'sharpe': 0.8}}

    def run_with(self, ideas, embed=None, develop=None, dry_run=False, now=NOW):
        chat = mock.Mock(return_value=json.dumps({'ideas': ideas}))
        rows = local_ideas.run(3, chat=chat, embed=embed or self.embed, develop=develop or self.develop,
                               dry_run=dry_run, model='fake', now=now)
        return rows, chat

    @staticmethod
    def embed(texts):  # the idea's hypothesis is orthogonal to every committed one
        return [[0.0, 1.0] if 'small-cap' in t else [1.0, 0.0] for t in texts]

    def memory(self):
        path = self.res / 'local_ideas.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


class Templates(Base):
    def test_only_open_spot_backtests_with_their_parameters(self):
        catalog = local_ideas.templates()
        self.assertEqual(set(catalog), {'etf-trend', 'other-trend'})  # rsi2 is a closed family, a study no template
        self.assertEqual(catalog['etf-trend']['params'], {'window': 200, 'rebalance': 1, 'band': 0.0})
        self.assertEqual(catalog['etf-trend']['result'], 'dev DSR 0.41')
        self.assertEqual(local_ideas.symbols(catalog, crypto=False), {'SPY', 'EFA', 'IEF', 'QQQ', 'IWM', 'EEM', 'TLT'})


class Problems(Base):
    def check(self, **kw):
        return local_ideas.problems(idea(**kw), local_ideas.templates(), {'etf-trend', 'other-trend'})

    def test_a_good_idea_has_none(self):
        self.assertEqual(self.check(), [])

    def test_each_rule_refuses(self):
        cases = {
            'template': ({'template': 'sma_trend'}, 'not one of the templates'),
            'param': ({'fixed': {'lookback': 5}}, 'no parameter lookback'),
            'configs': ({'grid': {'window': [100, 150, 200], 'band': [0.0, 0.01]}}, '6 configurations'),
            'variant': ({'universe': ['SPY', 'EFA', 'TLT']}, "symbols are the template's"),
            'data': ({'universe': ['QQQ', 'IWM', 'NVDA']}, 'outside'),
            'closed': ({'hypothesis': HYPOTHESIS.replace('Time-series trend following', 'Mean reversion')},
                       'closed family'),
            'paper': ({'hypothesis': HYPOTHESIS.replace(' (2012)', '')}, 'cites no paper'),
            'name': ({'name': 'Bad Name'}, 'lowercase'),
            'taken': ({'name': 'other-trend'}, 'already exists'),
            'bool': ({'fixed': {'rebalance': True}}, 'finite numbers'),
        }
        for label, (kw, reason) in cases.items():
            with self.subTest(label):
                self.assertTrue(any(reason in p for p in self.check(**kw)), self.check(**kw))


    def test_a_name_under_a_pass_or_incubate_experiment_is_refused(self):  # etf-sma-trend-replication, #2310
        self.assertEqual(self.check(name='etf-trend-replication'), [])  # no saved verdict yet
        for verdict in local_ideas.GATED:
            (self.res / 'etf-trend.json').write_text(json.dumps({'dev_dsr': 0.41, 'verdict': verdict}))
            with self.subTest(verdict):
                self.assertTrue(any('extends the name of etf-trend' in p
                                    for p in self.check(name='etf-trend-replication')))
                self.assertEqual(self.check(name='trend-replication-etf'), [])  # the stem, not a word in it
        (self.res / 'etf-trend.json').write_text(json.dumps({'verdict': 'FAIL'}))
        self.assertEqual(self.check(name='etf-trend-replication'), [])

    def test_a_template_that_trades_its_own_symbols_is_refused(self):  # gold-real-rate-timing-replication-2, #2310
        (self.exp / 'gold-timing.toml').write_text(GOLD)
        catalog = local_ideas.templates()
        self.assertEqual(local_ideas.pinned(catalog['gold-timing']), {'risky': 'GLD', 'safe': 'BIL'})
        self.assertEqual(local_ideas.pinned(catalog['etf-trend']), {})
        found = local_ideas.problems(idea(template='gold-timing', fixed={}, grid={}), catalog, set())
        self.assertIn("gold-timing's strategy gold_real_rate trades its own risky=GLD, safe=BIL whatever the "
                      'universe: a replication there re-runs the template', found)

    def test_a_pinned_or_symbol_less_template_is_left_out_of_the_prompt_and_the_schema(self):  # #2593
        (self.exp / 'gold-timing.toml').write_text(GOLD)
        catalog = local_ideas.templates()
        self.assertEqual(sorted(local_ideas.usable(catalog)), ['etf-trend', 'other-trend'])
        self.assertNotIn('- gold-timing |', local_ideas.prompt(catalog, [], 3))
        branches = local_ideas.schema(catalog, 3)['properties']['ideas']['items']['anyOf']
        self.assertEqual(sorted(b['properties']['template']['const'] for b in branches), ['etf-trend', 'other-trend'])

class Run(Base):
    def test_a_valid_idea_is_preregistered_never_live_and_developed(self):
        rows, chat = self.run_with([idea(), idea(name='bad-one', template='nope')])
        self.assertEqual(self.developed, ['trend-em-smallcap-bonds'])
        raw = tomllib.loads((self.exp / 'trend-em-smallcap-bonds.toml').read_text())
        self.assertIs(raw['live'], False)
        self.assertNotIn('allocation', raw)
        self.assertEqual(raw['trial_family'], ['etf-trend'])  # the DSR deflates by the template's trials too
        # no look recorded in this fixture, so the template's 2018+ holdout is not spent and is kept (ADR 0040)
        self.assertEqual((raw['dev'], raw['holdout'], raw['stress_cost_bps']), (['2006-06-01', '2017-12-31'],
                                                                                 ['2018-01-01'], 8))
        self.assertEqual(raw['registered'], '2026-11-24')
        self.assertIn('unverified', raw['notes'])
        self.assertFalse(getattr(registry.Experiment.load('trend-em-smallcap-bonds'), 'refused', None))
        self.assertEqual([r['status'] for r in rows], ['dev', 'refused'])
        self.assertEqual([r['name'] for r in self.memory()], ['trend-em-smallcap-bonds', 'bad-one'])
        queue = (self.exp / 'QUEUE.md').read_text()
        self.assertIn('| 3 | trend-em-smallcap-bonds |', queue)
        self.assertLess(queue.index('| 3 |'), queue.index('Footer'))

    def test_below_the_bar_gets_no_queue_row(self):
        self.run_with([idea()], develop=lambda name, rf=None: self.develop(name, rf, dsr=0.30))
        self.assertFalse(self.memory()[0]['bar_met'])
        self.assertNotIn('trend-em-smallcap-bonds', (self.exp / 'QUEUE.md').read_text())

    def test_the_record_is_in_the_next_prompt(self):
        self.run_with([idea(), idea(name='bad-one', template='nope')])
        _, chat = self.run_with([])
        user = chat.call_args[0][1]
        self.assertIn('YOUR RECORD (2 proposals so far', user)
        self.assertIn('trend-em-smallcap-bonds (from etf-trend, QQQ, IWM, EEM, TLT): dev DSR 0.95', user)
        self.assertIn("bad-one (from nope): refused, template 'nope' is not one of the templates", user)

    def test_a_near_duplicate_hypothesis_is_refused(self):
        same = lambda texts: [[1.0, 0.0] for _ in texts]  # noqa: E731
        rows, _ = self.run_with([idea()], embed=same)
        self.assertEqual(rows[0]['status'], 'refused')
        self.assertIn('cosine', rows[0]['reason'])
        self.assertEqual(self.developed, [])

    def test_no_embeddings_refuses_everything(self):
        def broken(texts):
            raise OSError('ollama down')
        rows, _ = self.run_with([idea()], embed=broken)
        self.assertEqual(rows[0]['status'], 'refused')
        self.assertFalse((self.exp / 'trend-em-smallcap-bonds.toml').exists())

    def test_dry_run_writes_nothing(self):
        rows, _ = self.run_with([idea()], dry_run=True)
        self.assertEqual(rows[0]['status'], 'valid (dry run)')
        self.assertEqual((self.memory(), self.developed), ([], []))
        self.assertFalse((self.exp / 'trend-em-smallcap-bonds.toml').exists())

    def test_invalid_json_writes_nothing(self):
        chat = mock.Mock(return_value='not json')
        self.assertEqual(local_ideas.run(chat=chat, embed=self.embed, develop=self.develop, now=NOW), [])
        self.assertEqual(self.memory(), [])

    def test_a_develop_error_keeps_the_toml_and_records_it(self):
        def boom(name, rf=None):
            raise ValueError('no data')
        rows, _ = self.run_with([idea()], develop=boom)
        self.assertEqual(rows[0]['status'], 'error')
        self.assertTrue((self.exp / 'trend-em-smallcap-bonds.toml').exists())  # trials may exist: never hidden

    def test_an_idea_with_a_registered_spec_is_refused_as_a_duplicate(self):
        """#3057: sector-momentum-replication-emerging-markets and emerging-markets-momentum-volmanaged-replication
        were one spec under two names; both ran and both counted toward the family deflation."""
        (self.exp / 'earlier-em-trend.toml').write_text(OTHER.replace('window = [100, 150]', 'window = [200, 150]'))
        rows, _ = self.run_with([idea()])
        self.assertEqual(rows[0]['status'], 'refused')
        self.assertIn('as earlier-em-trend: a duplicate, not a new test', rows[0]['reason'])
        self.assertEqual(self.developed, [])

    def test_two_ideas_of_one_run_with_one_spec_run_once(self):
        new = idea(universe=['QQQ', 'IWM', 'EEM'])
        rows, _ = self.run_with([new, {**new, 'name': 'trend-same-spec-renamed', 'universe': ['EEM', 'IWM', 'QQQ']}])
        self.assertEqual([r['status'] for r in rows], ['dev', 'refused'])
        self.assertIn('as trend-em-smallcap-bonds: a duplicate', rows[1]['reason'])
        self.assertEqual(self.developed, ['trend-em-smallcap-bonds'])

    def test_it_never_looks_at_a_holdout(self):
        source = inspect.getsource(local_ideas)
        self.assertNotIn('registry.holdout', source)
        self.assertNotIn('import holdout', source)


class SpentWindow(Base):
    """ADR 0040 (accepted 2026-11-24, #2933): the loop copies its template's windows, so an idea from a template whose
    holdout sits on a spent window gets a registration date and a forward holdout, and the gate does not refuse it."""

    def spend_2018(self, looks=6):
        dates = pd.bdate_range('2018-01-02', '2026-09-25')[::5]
        equity = [[str(d.date()), 1.0 + 0.001 * i] for i, d in enumerate(dates)]
        for i in range(looks):  # other experiments' looks on 2018-01-01..open, past its limit of about 4
            (self.res / f'seen-{i}.json').write_text(json.dumps({
                'experiment': f'seen-{i}', 'strategy': f'strategy_{i}', 'holdout_window': ['2018-01-01', None],
                'holdout': {'at': '2026-09-25T00:00:00+00:00', 'config': {'w': 1}, 'looks': 1,
                            'stress': {'start': equity[0][0], 'end': equity[-1][0], 'sharpe': 0.5},
                            'equity': equity}}))

    def test_an_idea_on_a_2018_template_is_registered_forward_and_passes_the_gate(self):
        self.spend_2018()
        rows, _ = self.run_with([idea()])
        self.assertEqual(rows[0]['status'], 'dev')
        raw = tomllib.loads((self.exp / 'trend-em-smallcap-bonds.toml').read_text())
        self.assertEqual(raw['registered'], '2026-11-24')
        start, end = raw['holdout']
        self.assertEqual(start, '2026-11-24')
        self.assertGreater(end, '2027-12-01')  # 250 sessions and the margin: about thirteen months
        self.assertEqual(raw['dev'], ['2006-06-01', '2017-12-31'])  # the template's dev window is kept
        exp = registry.Experiment.load('trend-em-smallcap-bonds')
        self.assertEqual(registry.gate_problems(exp), [])
        self.assertGreaterEqual(registry.holdout_rows_bound(exp), registry.DEFAULT_PROMOTION['min_holdout_days'])

    def test_the_template_holdout_would_have_been_refused(self):  # so the forward holdout is what lets it run
        self.spend_2018()
        copy = {**tomllib.loads(TEMPLATE), 'registered': '2026-11-24', 'live': False}
        (self.exp / 'copy-of-template.toml').write_text(local_ideas.dumps(copy))
        refused = registry.Experiment.load('copy-of-template').refused
        self.assertIn('shares a spent span', ' '.join(refused))

    def test_a_toml_written_after_local_midnight_carries_the_date_git_gives_its_commit(self):
        """#3594: at 01:00 local (+02:00) on the rule's first day it is still the day before in UTC; ``registered`` is
        the local date, which git gives the commit, so neither the rule floor nor ``first_commit`` refuses it."""
        name, late = 'trend-em-smallcap-bonds', datetime(2026, 11, 23, 23, 0, tzinfo=timezone.utc)
        self.addCleanup(time.tzset)  # runs once patch.dict has put TZ back
        with mock.patch.dict(os.environ, {'TZ': 'UTC-2'}):  # POSIX: two hours east of UTC
            time.tzset()
            rows, _ = self.run_with([idea()], now=late)
        self.assertEqual(rows[0]['status'], 'dev')
        self.assertEqual(tomllib.loads((self.exp / f'{name}.toml').read_text())['registered'], '2026-11-24')
        stamp = '2026-11-24T01:00:00+02:00'  # what git records for a commit made then
        env = {**os.environ, 'GIT_AUTHOR_DATE': stamp, 'GIT_COMMITTER_DATE': stamp}
        git = ['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', '-c', 'commit.gpgsign=false',
               '-C', str(self.exp)]
        for args in (['init', '-q'], ['add', '.'], ['commit', '-q', '-m', 'add']):
            subprocess.run(git + args, check=True, env=env)
        self.assertEqual(spent_windows.first_commit(self.exp / f'{name}.toml'), date(2026, 11, 24))
        self.assertEqual(spent_windows.check(registry.Experiment.load(name), today=date(2026, 11, 25),
                                             rule_from='2026-11-24'), [])

    def test_with_the_rule_off_the_template_holdout_is_kept(self):
        self.spend_2018()
        with mock.patch.object(registry, 'SPENT_WINDOW_RULE_FROM', None):
            self.assertEqual(local_ideas.holdout_for(tomllib.loads(TEMPLATE), 'x-idea', '2026-11-24'), ['2018-01-01'])


class Registration(Base):  # a surviving idea's PR stays green: the loop registers it (#2310)
    def excluded(self):
        return {e['experiment']: e for e in tomllib.loads(self.roster.read_text())['excluded']}

    def test_a_developed_idea_is_excluded_with_the_admission_rules_reasons(self):
        self.run_with([idea()])
        entry = self.excluded()['trend-em-smallcap-bonds']
        self.assertEqual(entry['reasons'], ['no-holdout'])
        self.assertIn('lab/local_ideas.py (#2310)', entry['why'])
        self.assertEqual(self.excluded()['a-study']['reasons'], ['study'])  # what was there stays as it was
        from lab.explore import roster as explore
        adm = explore.admission(self.exp, self.res)
        self.assertEqual(entry['reasons'], adm['trend-em-smallcap-bonds']['reasons'])

    def test_a_develop_error_is_excluded_too_and_nothing_twice(self):
        def boom(name, rf=None):
            raise ValueError('no data')
        self.run_with([idea()], develop=boom)
        self.assertIn('trend-em-smallcap-bonds', self.excluded())
        before = self.roster.read_text()
        self.assertFalse(local_ideas.register_exclusion('trend-em-smallcap-bonds', 'fake', '2026-11-10'))
        self.assertEqual(self.roster.read_text(), before)

    def test_refused_dry_run_or_no_roster_writes_nothing(self):
        self.run_with([idea(name='bad-one', template='nope')])
        self.run_with([idea()], dry_run=True)
        self.assertEqual(self.roster.read_text(), ROSTER)
        self.roster.unlink()
        self.run_with([idea()])
        self.assertFalse(self.roster.exists())

    def test_the_family_rule_matches_what_the_loop_wrote_and_nothing_else(self):
        self.run_with([idea()])
        path = self.exp / 'trend-em-smallcap-bonds.toml'
        self.assertEqual(local_ideas.loop_family('trend-em-smallcap-bonds'), tomllib.loads(path.read_text())[
            'trial_family'])
        self.assertIsNone(local_ideas.loop_family('etf-trend'))  # hand-made: its DECLARED_FAMILIES entry decides
        self.assertIsNone(local_ideas.loop_family('missing'))
        path.write_text(path.read_text().replace('trial_family = ["etf-trend"]', 'trial_family = []'))
        self.assertEqual(local_ideas.loop_family('trend-em-smallcap-bonds'), ['etf-trend'])  # an edit still fails


class Schema(Base):
    """2026-11-09/10 (#1990, #2114): 6 of 6 real proposals were refused for a parameter in both fixed and grid, the
    template's own symbols or an invented parameter; 2026-11-11 (#2266): 3 of 3 for three grids (8 configurations)
    or one symbol repeated. The answer's schema now makes each impossible, or leaves it to shape and problems."""

    def answer(self, *ideas):
        return {'ideas': [{'name': 'trend-em-smallcap-bonds', 'template': 'etf-trend', 'hypothesis': HYPOTHESIS,
                           'universe': ['QQQ', 'EEM'], 'fixed': {'rebalance': 21},
                           'grid': [{'parameter': 'window', 'values': [150, 200]}],
                           'citation': {'authors': 'Moskowitz, Ooi and Pedersen', 'year': 2012},
                           'why': 'new markets', **kw} for kw in ideas]}

    def valid(self, answer):
        jsonschema.validate(answer, local_ideas.schema(local_ideas.templates(), 3))

    def test_a_good_answer_is_valid(self):
        self.valid(self.answer({}))

    def test_it_forbids_the_templates_own_symbols(self):
        catalog = local_ideas.templates()
        self.assertEqual(local_ideas.eligible(catalog, catalog['etf-trend']), ['EEM', 'IWM', 'QQQ', 'TLT'])
        for symbol in ('SPY', 'EFA', 'IEF', 'NVDA', 'BTC-USD'):
            with self.subTest(symbol), self.assertRaises(jsonschema.ValidationError):
                self.valid(self.answer({'universe': ['QQQ', symbol]}))

    def test_it_forbids_unknown_parameters(self):
        for kw in ({'fixed': {'equity_weight': 0.5}}, {'fixed': {'window': 200, 'lookback': 5}},
                   {'grid': [{'parameter': 'lookback', 'values': [5, 10]}]}):
            with self.subTest(kw), self.assertRaises(jsonschema.ValidationError):
                self.valid(self.answer(kw))

    def test_it_forbids_unknown_templates_and_wide_grids(self):
        three = [{'parameter': k, 'values': [1, 2]} for k in ('window', 'rebalance', 'band')]
        for kw in ({'template': 'sma_trend'}, {'grid': [{'parameter': 'window', 'values': [100, 150, 200]}]},
                   {'grid': three}, {'fixed': {'window': 150.5}}, {'universe': ['QQQ']}, {'extra': 1},
                   {'universe': ['QQQ', 'QQQ']}, {'name': 'Bad Name'}, {'name': 'abc'},
                   {'fixed': {'window': -5}}, {'citation': {'authors': 'Faber', 'year': 3000}}):
            with self.subTest(kw), self.assertRaises(jsonschema.ValidationError):
                self.valid(self.answer(kw))
        with self.assertRaises(jsonschema.ValidationError):
            self.valid(self.answer({}, {}, {}, {}))  # more ideas than asked

    def test_the_model_gets_the_schema_and_the_parameters_become_fixed_and_grid(self):
        chat, expected = mock.Mock(return_value=json.dumps(self.answer({}))), local_ideas.schema(
            local_ideas.templates(), 3)
        rows = local_ideas.run(3, chat=chat, embed=self.embed, develop=self.develop, model='fake', now=NOW)
        self.assertEqual(chat.call_args[0][2], expected)
        self.assertEqual(expected['properties']['ideas']['items']['anyOf'][0]['properties']['name']['pattern'],
                         local_ideas.NAME.pattern)
        self.assertEqual((rows[0]['status'], rows[0]['fixed'], rows[0]['grid']),
                         ('dev', {'rebalance': 21}, {'window': [150, 200]}))
        raw = tomllib.loads((self.exp / 'trend-em-smallcap-bonds.toml').read_text())
        self.assertEqual((raw['fixed'], raw['grid']), ({'rebalance': 21}, {'window': [150, 200]}))

    def test_a_repair_is_in_the_record_and_a_template_symbol_still_refused(self):
        chat = mock.Mock(return_value=json.dumps(self.answer({'universe': ['QQQ', 'IWM', 'QQQ']},
                                                             {'name': 'trend-core', 'universe': ['SPY', 'EFA']})))
        rows = local_ideas.run(3, chat=chat, embed=self.embed, develop=self.develop, model='fake', now=NOW)
        self.assertEqual(self.memory()[0]['repaired'], ['a repeated symbol dropped'])
        self.assertEqual(rows[0]['universe'], ['QQQ', 'IWM'])
        self.assertEqual(rows[1]['status'], 'refused')  # the schema shapes the answer; the checks still judge it
        self.assertIn("2 of 2 symbols are the template's", rows[1]['reason'])

    def test_the_prompt_names_forbidden_and_eligible_symbols(self):
        user = local_ideas.prompt(local_ideas.templates(), [], 3)
        self.assertIn('- etf-trend | sma_trend(window=200, rebalance=1, band=0.0) | SPY EFA IEF | ETFs |', user)
        self.assertIn('FORBIDDEN', user)
        self.assertIn('ELIGIBLE SYMBOLS of a template that trades ETFs, minus its FORBIDDEN ones: EEM EFA IEF IWM', user)
        self.assertIn('PAPERS (the only citations the checks accept, each only for an idea trading a market it is '
                      'listed under; cite one by these surnames and year):\n- for ETFs: Faber 2007; '
                      'Moskowitz, Ooi & Pedersen 2012\n', user)


class Shape(unittest.TestCase):
    def test_the_grid_list_becomes_a_table_and_wins_over_a_fixed_value(self):
        shaped = local_ideas.shape({'fixed': {'window': 200, 'rebalance': 21},
                                    'grid': [{'parameter': 'window', 'values': [150, 200]},
                                             {'parameter': 'band', 'values': [0.0, 0.0]}]})
        self.assertEqual((shaped['fixed'], shaped['grid']), ({'rebalance': 21, 'band': 0.0}, {'window': [150, 200]}))
        self.assertEqual(shaped['repaired'], ['window both fixed and in the grid: the grid kept',
                                              'grid band had one distinct value: fixed'])

    def test_a_hypothesis_without_its_year_gets_the_structured_citation(self):
        # 2026-11-11 (#2266): 3 of 10 dry-run proposals named authors but no year ("Fung et al")
        bare = 'Bond-equity cross momentum predicts factor ETF returns through slow-moving macro news, as in Fung et al'
        shaped = local_ideas.shape({'hypothesis': bare, 'citation': {'authors': 'Fung and Hsieh', 'year': 2001}})
        self.assertEqual(shaped['hypothesis'], bare + ' (Fung and Hsieh, 2001).')
        self.assertEqual(shaped['repaired'], ['the citation appended to the hypothesis'])
        self.assertNotIn('citation', shaped)  # the hypothesis carries it to the checks
        cited = local_ideas.shape({'hypothesis': HYPOTHESIS, 'citation': {'authors': 'X', 'year': 1999}})
        self.assertEqual((cited['hypothesis'], 'repaired' in cited), (HYPOTHESIS, False))  # already cited: kept
        for citation in ({'authors': 'X', 'year': 3000}, {'authors': ' ', 'year': 2001}, 'Fung 2001',
                         {'authors': 'Author', 'year': 2019}):
            with self.subTest(citation):
                self.assertEqual(local_ideas.shape({'hypothesis': bare, 'citation': citation})['hypothesis'], bare)

    def test_a_placeholder_citation_is_refused(self):
        # 2026-11-11 (#2266): "(Author, Year)" in the prompt came back as "Credit spread equity filter (Author,
        # Year) should hold ... (Author, 2019)", which has a year
        catalog = {'etf-trend': {
            'params': {'window': 200}, 'universe': ['SPY'], 'crypto': False, 'strategy': 'sma_trend'}}
        hypothesis = HYPOTHESIS.replace('Moskowitz, Ooi and Pedersen (2012)', '(Author, 2019)')
        self.assertIn('the hypothesis cites a placeholder ("Author", "Year"), not a paper',
                      local_ideas.problems(idea(hypothesis=hypothesis), catalog, set()))
        self.assertNotIn('Author', local_ideas.SYSTEM)
        honest = HYPOTHESIS.replace('premium in', 'premium over a one-year lookback in')  # the word alone is fine
        self.assertFalse([w for w in local_ideas.problems(idea(hypothesis=honest), catalog, set()) if 'placeholder' in w])

    def test_a_negative_window_is_refused_when_its_default_is_not(self):
        catalog = {'etf-trend': {'params': {'window': 200, 'rebalance': 1, 'band': 0.0, 'shift': -1},
                                 'universe': ['SPY'], 'crypto': False, 'strategy': 'sma_trend'}}
        why = local_ideas.problems(idea(fixed={'rebalance': -5, 'shift': -3}, grid={'window': [-38, 200]}),
                                   catalog, set())
        self.assertIn('rebalance, window negative, its default is not', why)
        self.assertFalse([w for w in local_ideas.problems(idea(fixed={'band': 0.0, 'shift': -3}), catalog, set())
                          if 'negative' in w])

    def test_a_parameter_gridded_twice_is_refused_not_merged(self):
        shaped = local_ideas.shape(idea(fixed={}, grid=[{'parameter': 'window', 'values': [150, 200]},
                                                        {'parameter': 'window', 'values': [100, 250]}]))
        self.assertNotIn('repaired', shaped)
        catalog = {'etf-trend': {'params': {'window': 200, 'rebalance': 1, 'band': 0.0}, 'universe': ['SPY'],
                                 'crypto': False, 'strategy': 'sma_trend'}}
        self.assertTrue(any('no parameter (malformed grid)' in p
                            for p in local_ideas.problems(shaped, catalog, set())))

    def test_near_misses_are_repaired_and_recorded(self):
        shaped = local_ideas.shape({'universe': ['QQQ', 'IWM', 'QQQ'],
                                    'parameters': {'window': [200, 200], 'band': [0.0, 0.01]}})
        self.assertEqual((shaped['universe'], shaped['fixed'], shaped['grid']),
                         (['QQQ', 'IWM'], {'window': 200}, {'band': [0.0, 0.01]}))
        self.assertEqual(shaped['repaired'], ['grid window had one distinct value: fixed', 'a repeated symbol dropped'])

    def test_anything_else_is_left_for_the_checks(self):
        shaped = local_ideas.shape({'universe': ['SPY', 'EFA'], 'parameters': {'equity_weight': 0.5}})
        self.assertEqual((shaped['universe'], shaped['fixed'], shaped['grid']), (['SPY', 'EFA'],
                                                                                 {'equity_weight': 0.5}, {}))
        self.assertNotIn('repaired', shaped)
        self.assertEqual(local_ideas.shape(idea()), idea())  # an answer in fixed/grid passes through unchanged

    def test_a_taken_name_gets_the_first_free_suffix(self):
        shaped = local_ideas.shape(idea(name='etf-trend'), {'etf-trend', 'etf-trend-2'})
        self.assertEqual((shaped['name'], shaped['repaired']), ('etf-trend-3', ['name etf-trend taken: etf-trend-3']))
        self.assertEqual(local_ideas.shape(idea(name='Bad Name'), {'Bad Name'})['name'], 'Bad Name')  # refused later


class Prompt(Base):
    def test_it_states_the_rules_the_real_runs_broke(self):
        # 2026-11-09 (#1990), 2026-11-10 (#2114): a parameter in both fixed and grid, the template's own symbols
        self.assertIn('at most 2 entries, each a parameter not in "fixed"', local_ideas.SYSTEM)
        self.assertIn('2 to 12 DIFFERENT symbols, each listed once', local_ideas.SYSTEM)
        self.assertIn('never one of its FORBIDDEN own symbols', local_ideas.SYSTEM)
        # 2026-11-12 (#2286): SLB and PFE proposed as commodity ETFs, a citation the desk had never seen
        self.assertIn('SLB and PFE are single stocks, not\n  commodity ETFs', local_ideas.SYSTEM)
        self.assertIn('A paper not in PAPERS is refused', local_ideas.SYSTEM)
        # 2026-11-23 (#3464): a crypto paper cited for bond and sector ETF momentum
        self.assertIn('cited for a market it is not listed under', local_ideas.SYSTEM)


def template(hypothesis: str, universe: list[str], notes: str = '') -> str:
    return (TEMPLATE.replace('"SPY", "EFA", "IEF"', ', '.join(json.dumps(s) for s in universe))
            .replace(TEMPLATE.split('\n')[0], f'hypothesis = {json.dumps(hypothesis)}')
            .replace('live = true', f'live = false\nnotes = {json.dumps(notes)}'))


class SymbolsAndCitations(Base):
    """2026-11-12 (#2286): the loop proposed SLB (Schlumberger) and PFE (Pfizer) as "commodities ETFs" from an ETF
    template, citing "Liu and Teng, 2017", which no committed experiment cites; #2285's dry run proposed EMR (Emerson
    Electric) for "emerging markets". Both checks read only committed files: no network."""

    def setUp(self):
        super().setUp()
        for name, hypothesis, universe, notes in (
                ('etf-sma-trend-volmanaged-presample-replication', 'Volatility-managed sizing (Moreira & Muir 2017) '
                 'of the Faber trend rule keeps its excess Sharpe out of era.', ['SPY', 'EFA', 'IEF', 'DBC', 'VNQ', 'GLD'],
                 ''),
                ('gold-real-rate-timing', "Gold's price moves against the real interest rate (Erb & Harvey 2013 'The "
                 "Golden Dilemma').", ['GLD', 'BIL'], ''),
                ('commodity-trend', 'Commodity futures follow their own trend (Moskowitz, Ooi & Pedersen 2012; Erb & '
                 'Harvey 2006).', ['USO', 'SLV', 'CPER', 'DBA'], ''),
                ('stock-momentum-ls', 'Cross-sectional momentum (Jegadeesh & Titman 1993) in US large caps.',
                 ['AAPL', 'MSFT', 'XOM', 'JPM'], ''),
                ('stock-52w-high-ls', 'Anchoring on the 52-week high (George & Hwang 2004) in US large caps.',
                 ['PFE', 'SLB', 'EMR', 'KO'], ''),
                ('etf-sma-trend-replication', 'SMA-based trend following works across asset classes (Liu and Teng, '
                 '2017); this effect should hold in commodities ETFs after costs.', ['SLB', 'PFE'],
                 'Proposed by the local model qwen3:14b on 2026-11-12 from the template etf-sma-trend-volmanaged-'
                 'presample-replication (lab/local_ideas.py, ADR 0036); its citation is unverified.')):
            (self.exp / f'{name}.toml').write_text(template(hypothesis, universe, notes))
        (self.exp / 'broken.toml').write_text('hypothesis = "unterminated')
        offline = mock.patch('urllib.request.urlopen', side_effect=AssertionError('no network in these checks'))
        offline.start()
        self.addCleanup(offline.stop)
        self.catalog = local_ideas.templates()

    def problems(self, **kw):
        return local_ideas.problems(idea(**kw), self.catalog, set(self.catalog))

    def test_slb_and_pfe_are_not_commodity_etfs(self):  # etf-sma-trend-replication, 2026-11-12, verbatim
        found = self.problems(
            name='etf-sma-trend-commodities', template='etf-sma-trend-volmanaged-presample-replication',
            hypothesis='SMA-based trend following works across asset classes (Liu and Teng, 2017); this effect should '
                       'hold in commodities ETFs after costs.', universe=['SLB', 'PFE'], fixed={}, grid={},
            why='Commodities ETFs (SLB, PFE) provide a different asset class context than equities and bonds in the '
                'original template.')
        self.assertIn("PFE, SLB: single stocks, outside the template's asset class (ETFs)", found)
        self.assertIn('the hypothesis calls its symbols ETFs but PFE, SLB are single stocks', found)
        self.assertIn('the hypothesis names commodities but none of SLB, PFE holds it', found)
        self.assertIn('citation Liu and Teng (2017) does not resolve: no committed experiment cites that paper (cite '
                      'one of PAPERS)', found)

    def test_slb_and_pfe_are_not_gold_or_silver(self):  # gold-real-rate-timing-replication-2, 2026-11-12, verbatim
        found = self.problems(
            name='gold-real-rate-silver', template='gold-real-rate-timing', fixed={}, grid={}, universe=['SLB', 'PFE'],
            hypothesis='Gold outperforms during low real interest rate environments (Liu and Teng, 2017); this timing '
                       'effect should be replicable with other precious metals like silver after costs.')
        self.assertIn("PFE, SLB: single stocks, outside the template's asset class (ETFs)", found)
        self.assertIn('the hypothesis names gold, silver but none of SLB, PFE holds it', found)
        self.assertTrue(any(p.startswith('citation Liu and Teng (2017) does not resolve') for p in found))

    def test_emr_is_not_emerging_markets(self):  # #2285's dry run, 2026-11-11
        found = self.problems(name='momentum-emerging', template='stock-momentum-ls', fixed={}, grid={},
                              universe=['EMR', 'KO'], hypothesis='Cross-sectional momentum (Jegadeesh & Titman 1993) '
                              'should hold in emerging markets, where investors under-react to news even more.')
        self.assertEqual(found, ['the hypothesis names emerging but none of EMR, KO holds it'])

    def test_a_crypto_hypothesis_on_bills_and_commodities_is_refused(self):  # #3057, 2026-11-19
        found = self.problems(name='crypto-momentum-bills', template='gold-real-rate-timing', fixed={}, grid={},
                              universe=['BIL', 'DBC'], hypothesis='Time-series momentum (Moskowitz, Ooi & Pedersen '
                              '2012) should explain momentum effects in cryptocurrency markets after stressed costs.')
        self.assertIn('the hypothesis names cryptocurrency but none of BIL, DBC holds it', found)
        self.assertFalse(any('crypto' in p for p in self.problems(
            name='trend-coin-etfs', template='gold-real-rate-timing', fixed={}, grid={}, universe=['IBIT', 'GLD'],
            hypothesis='Time-series momentum (Moskowitz, Ooi & Pedersen 2012) should hold in crypto ETFs such as '
                       'IBIT, whose flows trend, after stressed costs.')))

    def test_the_right_symbols_and_a_cited_paper_pass(self):
        self.assertEqual(self.problems(
            name='trend-metals-energy', template='etf-sma-trend-volmanaged-presample-replication', fixed={}, grid={},
            universe=['USO', 'SLV', 'CPER'], hypothesis='Time-series momentum (Moskowitz, Ooi & Pedersen 2012) '
            'should hold in single-commodity ETFs, whose trends come from slow supply responses, after costs.'), [])
        self.assertEqual(self.problems(name='high-52w-big-caps', template='stock-52w-high-ls', fixed={}, grid={},
                                       universe=['AAPL', 'MSFT', 'XOM'], hypothesis='Anchoring on the 52-week high '
                                       '(George & Hwang 2004) should also hold in the largest US stocks after costs.'),
                         [])

    def test_a_template_trades_only_its_own_kind(self):
        ids = local_ideas.identities(self.catalog)
        self.assertEqual({s: ids[s] for s in ('SLB', 'PFE', 'EMR', 'GLD', 'DBC', 'CPER')},
                         {'SLB': 'stock', 'PFE': 'stock', 'EMR': 'stock', 'GLD': 'etf', 'DBC': 'etf', 'CPER': 'etf'})
        etfs = local_ideas.eligible(self.catalog, self.catalog['gold-real-rate-timing'])
        self.assertFalse({'SLB', 'PFE', 'EMR', 'AAPL'} & set(etfs))
        self.assertIn('SLV', etfs)
        self.assertNotIn('USO', local_ideas.eligible(self.catalog, self.catalog['stock-momentum-ls']))
        user = local_ideas.prompt(self.catalog, [], 3)
        self.assertNotIn('| SLB PFE |', user)  # the loop's own toml, etf-sma-trend-replication, is no template
        self.assertIn('ELIGIBLE SYMBOLS of a template that trades single stocks, minus its FORBIDDEN ones: AAPL EMR',
                      user)

    def test_a_citation_resolves_only_against_a_paper_a_committed_experiment_cites(self):
        papers = local_ideas.bibliography()
        self.assertIn(('Moskowitz, Ooi & Pedersen', 2012), papers)
        self.assertNotIn(('Liu and Teng', 2017), papers)  # the loop's own toml is no source
        check = local_ideas.unresolved
        self.assertEqual(check('Trend (Moskowitz et al., 2012) and carry (Erb and Harvey 2006).', papers), [])
        self.assertEqual(check('Trend (Moskowitz, Ooi and Smith, 2012).', papers), ['Moskowitz, Ooi and Smith (2012)'])
        self.assertEqual(check('Trend (Moskowitz, 2013).', papers), ['Moskowitz (2013)'])
        self.assertTrue(any('cites no paper by its authors and year' in p
                            for p in self.problems(hypothesis=HYPOTHESIS.replace('Moskowitz, Ooi and Pedersen (2012)',
                                                                                 'what was seen in 2012'))))


class DesignFailed(Base):
    """#3464: QUEUE row 93 (sector-momentum-volmanaged-replication) started from row 92's loop idea, whose design
    had failed its research-review. The QUEUE.md row is the signal: the results file stays as developed."""
    DONE = ('FAIL 2026-11-23 (design failure, holdout never looked at): the research-review found one blocker. '
            'Decision: closed, live = false, no holdout look')

    def setUp(self):
        super().setUp()
        (self.exp / 'QUEUE.md').write_text(QUEUE.replace('| 2 | second | another | Alpaca | because | FAIL |',
                                                         f'| 2 | other-trend | another | Alpaca | because | FAIL |\n'
                                                         f'| 3 | etf-trend | x | Alpaca | because | {self.DONE} |'))

    def test_a_design_failed_experiment_is_no_template(self):
        self.assertEqual(local_ideas.design_failed(), {'etf-trend'})  # a plain FAIL row is not a design failure
        self.assertEqual(set(local_ideas.templates()), {'other-trend'})
        found = local_ideas.problems(idea(), local_ideas.templates(), set())
        self.assertIn("template 'etf-trend' is not one of the templates", found)


class Rows82To93(unittest.TestCase):
    """#3464, against the committed repo: the loop's QUEUE rows 82, 84, 92 and 93 cited a real paper about another
    market (Liu & Tsyvinski 2021 and Makarov & Schoar 2020 are crypto papers, Jiang, Li & Wang 2021 is about single
    stocks) for bond and sector ETF ideas, and each closed on its research-review with the holdout never looked at.
    Each hypothesis as QUEUE.md writes it, with its universe and template, is refused as citation-off-market."""
    ROWS = {
        82: ('sector-momentum', ['TLT', 'IEF'], 'Bonds exhibit long-term momentum effects as shown by Liu & Tsyvinski '
             '(2021); this effect is expected to be present in the bond ETF universe after costs.'),
        84: ('sector-momentum-replication-commodities', ['LQD', 'HYG'], "Sector momentum persists in bonds, replicating "
             "Jiang, Li & Wang 2021's findings for equities; applying it to bond ETFs should yield similar performance "
             'after costs.'),
        92: ('etf-sma-trend-volmanaged', ['LQD', 'HYG'], 'Volatility-managed bond momentum strategies replicate '
             'published effects, as demonstrated by Makarov & Schoar (2020); bonds offer low volatility and high '
             'liquidity for such replication.'),
        93: ('bond-momentum-volmanaged-replication', ['XLY', 'XLK'], 'Momentum in sector ETFs should hold after '
             'volatility management, as documented by Liu & Tsyvinski (2021) for equities. Sectoral momentum may '
             'persist even when adjusted for risk.')}

    @classmethod
    def setUpClass(cls):
        cls.catalog = local_ideas.templates()

    def setUp(self):
        patch = mock.patch.object(local_ideas, 'closes', side_effect=full_history)
        patch.start()
        self.addCleanup(patch.stop)

    def problems(self, template, universe, hypothesis):
        return local_ideas.problems({'name': 'a-new-replication', 'template': template, 'hypothesis': hypothesis,
                                     'universe': universe, 'fixed': {}, 'grid': {}}, self.catalog, set())

    def test_rows_82_84_and_92_are_refused_as_citation_off_market(self):
        for row in (82, 84, 92):
            with self.subTest(row=row):
                _, universe, hypothesis = self.ROWS[row]
                found = self.problems('sector-momentum', universe, hypothesis)
                self.assertTrue(any(p.startswith('citation-off-market: ') and 'not ETFs' in p for p in found), found)
        self.assertIn('citation-off-market: Liu & Tsyvinski (2021) is cited only by experiments trading crypto, not '
                      'ETFs (cite a paper of PAPERS for this market)', self.problems(*self.ROWS[82]))

    def test_row_93_is_refused_on_its_template_and_on_its_citation(self):
        template, universe, hypothesis = self.ROWS[93]
        self.assertNotIn(template, self.catalog)
        self.assertIn(template, local_ideas.design_failed())
        self.assertIn(f'template {template!r} is not one of the templates', self.problems(*self.ROWS[93]))
        # the same idea on an open template is still refused for its citation
        found = self.problems('sector-momentum', universe, hypothesis)
        self.assertTrue(any(p.startswith('citation-off-market: Liu & Tsyvinski (2021)') for p in found), found)

    def test_a_coin_etf_experiment_does_not_make_a_crypto_paper_an_etf_paper(self):  # crypto-trend-ls-etf: IBIT, ETHA
        ids = local_ideas.identities(self.catalog)
        self.assertEqual(local_ideas.market(['IBIT', 'ETHA'], ids), {'crypto'})
        self.assertEqual(local_ideas.market(['BTC', 'ETH'], ids), {'crypto'})
        self.assertEqual(local_ideas.cited_markets(self.catalog)[('Liu & Tsyvinski', 2021)], {'crypto'})

    def test_a_hand_made_citation_in_its_own_market_still_resolves(self):
        papers = local_ideas.cited_markets(self.catalog)
        self.assertIn('etf', papers[('Moreira & Muir', 2017)])
        self.assertEqual(local_ideas.off_market('Volatility-managed portfolios (Moreira & Muir 2017).', papers,
                                                {'etf'}), [])
        self.assertEqual(self.problems('lowvol-sectors', ['EWJ', 'EWG', 'EWU', 'EWC'], 'The low-risk anomaly (Frazzini & '
                                       'Pedersen 2014) should hold across developed country ETFs after costs, as '
                                       'leverage-constrained investors bid up high-beta markets.'), [])

    def test_bond_momentum_volmanaged_replication_is_no_template(self):
        self.assertTrue((registry.EXPERIMENTS / 'bond-momentum-volmanaged-replication.toml').exists())
        self.assertNotIn('bond-momentum-volmanaged-replication', self.catalog)
        self.assertNotIn('bond-momentum-volmanaged-replication',
                         local_ideas.prompt(self.catalog, [], local_ideas.MAX_IDEAS))


class History(Base):
    """2026-11-15 (#2863): the loop pre-registered factor-etf-momentum-volmanaged-replication, MTUM and QUAL (listed
    2013-04) on its template's 1997-2001 development window; its two trials spanned one day at Sharpe 0. A symbol
    needs a close on at least ``HISTORY`` of the window's sessions, proxied symbols counting their proxy's."""
    FACTOR = ('Factor momentum persists after transaction costs, as shown by Moskowitz, Ooi & Pedersen 2012; '
              'applying volatility-managed trend following to factor ETFs should yield similar performance.')

    def setUp(self):
        super().setUp()
        (self.exp / 'factor-etfs.toml').write_text(TEMPLATE.replace('"SPY", "EFA", "IEF"', '"MTUM", "QUAL", "SPY"'))
        presample = (TEMPLATE
                     .replace('["2006-06-01", "2017-12-31"]', '["1997-01-02", "2001-12-31"]')
                     .replace('holdout = ["2018-01-01"]', 'holdout = ["2002-01-02", "2006-05-31"]\n'
                              'proxies = {EFA = "VGTSX", IEF = "VFITX"}'))
        (self.exp / 'presample-trend.toml').write_text(presample)
        self.listed = {'SPY': '1993-01-29', 'VGTSX': '1996-04-29', 'VFITX': '1991-10-28', 'MTUM': '2013-04-18',
                       'QUAL': '2013-07-18', 'EFA': '2001-08-17', 'IEF': '2002-07-26'}

    def closes(self, syms):
        days = pd.bdate_range('1990-01-01', '2026-11-13')
        return pd.DataFrame({s: pd.Series(1.0, days).where(days >= self.listed.get(s, '1990-01-01')) for s in syms})

    def check(self, universe, proxies=None):
        raw = {'universe': universe, 'benchmark': 'SPY', 'dev': ['1997-01-02', '2001-12-31'], 'proxies': proxies or {}}
        return local_ideas.history_problems(raw, closes=self.closes)

    def test_mtum_and_qual_have_no_bars_in_1997_2001(self):  # factor-etf-momentum-volmanaged-replication, verbatim
        self.assertEqual(self.check(['MTUM', 'QUAL']), [
            'MTUM, QUAL have closes on under 80% of the development window 1997-01-02 to 2001-12-31 (MTUM 0%, '
            'QUAL 0%): too little history to test them there'])

    def test_a_proxy_counts_and_a_late_listing_does_not(self):
        self.assertEqual(self.check(['SPY', 'EFA', 'IEF'], {'EFA': 'VGTSX', 'IEF': 'VFITX'}), [])
        self.assertEqual(self.check(['SPY', 'EFA']), [  # EFA lists 2001-08-17, 93% into the window
            'EFA has closes on under 80% of the development window 1997-01-02 to 2001-12-31 (EFA 7%): too little '
            'history to test them there'])
        self.listed['EFA'] = '1997-12-01'  # 18% into the window: 82% covered, enough
        self.assertEqual(self.check(['SPY', 'EFA']), [])
        self.listed['EFA'] = '1998-02-02'  # 22% in: 78%, not
        self.assertEqual(len(self.check(['SPY', 'EFA'])), 1)

    def test_no_price_data_refuses_rather_than_runs(self):
        def offline(syms):
            raise OSError('cache cold and offline')
        found = local_ideas.history_problems({'universe': ['SPY', 'EFA'], 'benchmark': 'SPY',
                                              'dev': ['1997-01-02', '2001-12-31']}, closes=offline)
        self.assertEqual(found, ['price history not checked (OSError: cache cold and offline): refusing'])

    def test_the_loop_refuses_it_before_any_toml_or_trial(self):
        chat = mock.Mock(return_value=json.dumps({'ideas': [idea(
            name='factor-etf-momentum-volmanaged-replication', template='presample-trend', hypothesis=self.FACTOR,
            universe=['MTUM', 'QUAL'], fixed={}, grid={'window': [150, 200]})]}))
        embed = lambda texts: [[0.0, 1.0] if 'Factor' in t else [1.0, 0.0] for t in texts]  # noqa: E731
        with mock.patch.object(local_ideas, 'closes', self.closes):
            rows = local_ideas.run(3, chat=chat, embed=embed, develop=self.develop, model='fake', now=NOW)
        self.assertEqual([r['status'] for r in rows], ['refused'])
        self.assertIn('MTUM, QUAL have closes on under 80% of the development window', rows[0]['reason'])
        self.assertEqual(self.developed, [])
        self.assertFalse((self.exp / 'factor-etf-momentum-volmanaged-replication.toml').exists())
        self.assertEqual([r['status'] for r in self.memory()], ['refused'])


class DegenerateGrid(Base):
    """#2672: bond-momentum-replication (TLT, IEF) and sector-momentum-replication-bonds (LQD, HYG) ran
    ``sector_momentum`` at its default top 3 on two symbols, so every configuration held both 50/50 and ranked
    nothing, and both met the develop bar on a plain bond hold. A selection parameter at or above the universe's size
    in every configuration is refused before any toml or trial."""
    BONDS = ('Sector momentum persists in bonds, replicating Moskowitz, Ooi & Pedersen (2012); applying it to bond '
             'ETFs should yield similar performance after costs.')

    def setUp(self):
        super().setUp()
        (self.exp / 'sector-momentum.toml').write_text(
            TEMPLATE.replace('"sma_trend"', '"sector_momentum"')
            .replace('"SPY", "EFA", "IEF"', '"XLB", "XLE", "XLF", "XLI", "XLK", "XLP", "XLU", "XLV", "XLY"')
            .replace('[grid]\nwindow = [150, 200]', '[grid]\nlookback = [126, 252]'))
        (self.exp / 'credit-trend.toml').write_text(OTHER.replace('"QQQ", "IWM", "EEM", "TLT"',
                                                                  '"LQD", "HYG", "TLT", "IEF", "DBC"'))

    @staticmethod
    def doc(universe, fixed=None, grid=None):
        return {'strategy': 'sector_momentum', 'universe': universe, 'fixed': fixed or {}, 'grid': grid or {}}

    def test_two_bond_etfs_at_the_default_top_3_are_refused(self):  # sector-momentum-replication-bonds, verbatim
        self.assertEqual(local_ideas.grid_problems(self.doc(['LQD', 'HYG'], {'skip': 21},
                                                            {'lookback': [63, 90], 'rebalance': [7, 14]})), [
            'degenerate-grid: top is 3 in every configuration, not below the 2-symbol universe (LQD, HYG), so each '
            'configuration holds every symbol and ranks none'])

    def test_a_top_grid_all_at_or_above_the_universe_is_refused(self):  # sector-momentum-replication-commodities
        found = local_ideas.grid_problems(self.doc(['DBC', 'TLT'], {'lookback': 252}, {'top': [2, 4]}))
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0].startswith('degenerate-grid: top is 2 or 4 in every configuration'))

    def test_one_configuration_that_ranks_is_enough(self):
        self.assertEqual(local_ideas.grid_problems(self.doc(['DBC', 'TLT'], grid={'top': [1, 3]})), [])
        self.assertEqual(local_ideas.grid_problems(self.doc(['DBC', 'TLT'], {'top': 1})), [])
        self.assertEqual(local_ideas.grid_problems(self.doc(['LQD', 'HYG', 'TLT', 'IEF'])), [])
        self.assertEqual(local_ideas.grid_problems({'strategy': 'sma_trend', 'universe': ['LQD', 'HYG'],
                                                    'fixed': {}, 'grid': {'window': [150, 200]}}), [])

    def test_the_loop_refuses_it_before_any_toml_or_trial_and_a_dry_run_reports_it(self):
        bad = idea(name='sector-momentum-replication-bonds', template='sector-momentum', hypothesis=self.BONDS,
                   universe=['LQD', 'HYG'], fixed={'skip': 21}, grid={'lookback': [63, 90], 'rebalance': [7, 14]})
        embed = lambda texts: [[0.0, 1.0] if 'bonds' in t else [1.0, 0.0] for t in texts]  # noqa: E731
        for dry_run in (True, False):
            rows, _ = self.run_with([bad], embed=embed, dry_run=dry_run)
            self.assertEqual([r['status'] for r in rows], ['refused'])
            self.assertTrue(rows[0]['reason'].startswith('degenerate-grid: top is 3 in every configuration'))
        self.assertEqual(self.developed, [])
        self.assertFalse((self.exp / 'sector-momentum-replication-bonds.toml').exists())
        self.assertEqual([r['status'] for r in self.memory()], ['refused'])

    def test_the_schema_asks_a_ranking_template_for_one_more_symbol_than_it_holds(self):  # #3514: GLD, DBC at top 3
        catalog = local_ideas.templates()
        self.assertEqual(local_ideas.min_universe(catalog['sector-momentum']), 4)
        self.assertEqual(local_ideas.min_universe(catalog['etf-trend']), 2)
        branches = local_ideas.schema(catalog, 3)['properties']['ideas']['items']['anyOf']
        by = {b['properties']['template']['const']: b for b in branches}
        self.assertEqual(by['sector-momentum']['properties']['universe']['minItems'], 4)
        two = {'name': 'gold-momentum-replication', 'template': 'sector-momentum', 'hypothesis': self.BONDS,
               'citation': {'authors': 'Moskowitz, Ooi and Pedersen', 'year': 2012}, 'universe': ['DBC', 'TLT'],
               'fixed': {}, 'grid': [], 'why': 'x'}
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(two, by['sector-momentum'])
        jsonschema.validate({**two, 'universe': ['DBC', 'TLT', 'IEF', 'LQD']}, by['sector-momentum'])


class ContextBudget(unittest.TestCase):
    """#2593: the real prompt at a full record plus ``MAX_IDEAS`` answers must fit qwen3:14b's ``NUM_CTX``, or
    Ollama shifts the context and drops the system prompt, the closed families and the papers. Raising ``NUM_CTX``
    spills the KV cache onto the CPU, the PC's hard-reset load. Ollama's prompt_eval_count, 2026-11-13: 31,290
    characters were 11,587 tokens (2.70 a token) before this cut and 23,180 were 8,241 (2.81) after it; 2.6 a token
    over-counts both."""
    CHARS_PER_TOKEN = 2.6
    TOKENS_PER_IDEA = 250    # kept raw answers average about 227
    MARGIN = 300

    def test_the_prompt_at_a_full_record_and_max_ideas_answers_fits_the_context(self):
        catalog, memory = local_ideas.templates(), local_ideas.read_memory()
        self.assertTrue(catalog and memory)
        full = (memory * (local_ideas.SHOWN // len(memory) + 1))[-local_ideas.SHOWN:]
        chars = len(local_ideas.SYSTEM) + len(local_ideas.prompt(catalog, full, local_ideas.MAX_IDEAS))
        need = chars / self.CHARS_PER_TOKEN + self.TOKENS_PER_IDEA * local_ideas.MAX_IDEAS + self.MARGIN
        self.assertLessEqual(need, local_ideas.NUM_CTX, f'{chars} prompt characters and {local_ideas.MAX_IDEAS} ideas')

class RawAnswers(Base):
    """2026-11-11 (#2266): only proposals were kept, so a refusal could not be traced to what the model wrote."""

    def raw(self):
        path = self.res / 'local_ideas_raw.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_each_answer_is_kept_bounded_and_pruned(self):
        with mock.patch.object(local_ideas, 'RAW_KEEP', 2), mock.patch.object(local_ideas, 'RAW_CHARS', 10):
            for i in range(3):
                local_ideas.run(3, chat=mock.Mock(return_value=f'{i} not json at all'), embed=self.embed,
                                develop=self.develop, model='fake', now=NOW)
        rows = self.raw()
        self.assertEqual([r['raw'] for r in rows], ['1 not json', '2 not json'])  # an invalid answer is kept too
        self.assertEqual((rows[0]['raw_chars'], rows[0]['model'], rows[0]['at']), (17, 'fake', NOW.isoformat()))

    def test_a_valid_answer_is_kept_next_to_its_proposals(self):
        self.run_with([idea()])
        self.assertEqual(json.loads(self.raw()[0]['raw']), {'ideas': [idea()]})
        self.assertEqual(len(self.memory()), 1)

    def test_a_dry_run_keeps_nothing(self):
        self.run_with([idea()], dry_run=True)
        self.assertEqual(self.raw(), [])


    def test_the_request_penalises_repeats(self):  # the grammar ignores uniqueItems (#2266)
        with mock.patch.object(local_ideas, '_post', return_value={'message': {'content': '{}'}}) as post:
            self.assertEqual(local_ideas.ollama_chat('s', 'u', {'type': 'object'}), '{}')
        options = post.call_args[0][1]['options']
        self.assertGreater(options['repeat_penalty'], 1.0)
        self.assertGreater(options['repeat_last_n'], 0)


class Dumps(unittest.TestCase):
    def test_round_trip(self):
        raw = tomllib.loads(TEMPLATE + '\n[promotion]\nmin_dsr = 0.95\nmin_holdout_alpha_t = inf\n')
        self.assertEqual(tomllib.loads(local_ideas.dumps(raw)), raw)


class Transport(unittest.TestCase):
    """_post: direct HTTP to LAB_OLLAMA_URL first; Windows curl.exe only when the direct request cannot connect."""

    def _resp(self, doc):
        resp = mock.MagicMock()
        resp.__enter__.return_value.read.return_value = json.dumps(doc).encode()
        return resp

    def test_direct_success_never_runs_curl(self):
        with mock.patch('urllib.request.urlopen', return_value=self._resp({'ok': 1})) as op, \
                mock.patch('subprocess.run') as run:
            self.assertEqual(local_ideas._post('/api/embed', {}), {'ok': 1})
        op.assert_called_once()
        run.assert_not_called()

    def test_connection_refused_falls_back_to_curl(self):
        refused = urllib.error.URLError(ConnectionRefusedError(111, 'refused'))
        order = []

        def direct(*_a, **_k):
            order.append('direct')
            raise refused

        with mock.patch('urllib.request.urlopen', side_effect=direct), \
                mock.patch.object(local_ideas, 'WINDOWS_CURL', mock.MagicMock(**{'exists.return_value': True,
                                                                                 '__str__.return_value': 'curl.exe'})), \
                mock.patch('subprocess.run', side_effect=lambda *a, **k: order.append('curl')
                           or mock.Mock(stdout=b'{"ok": 2}')) as run:
            self.assertEqual(local_ideas._post('/api/chat', {'x': 1}), {'ok': 2})
        self.assertEqual(order, ['direct', 'curl'])
        self.assertEqual(run.call_args.args[0][0], 'curl.exe')
        self.assertEqual(run.call_args.kwargs['input'], b'{"x": 1}')

    def test_http_error_is_raised_not_retried_through_curl(self):
        err = urllib.error.HTTPError(local_ideas.OLLAMA, 500, 'boom', {}, None)
        with mock.patch('urllib.request.urlopen', side_effect=err), \
                mock.patch.object(local_ideas, 'WINDOWS_CURL', mock.MagicMock(**{'exists.return_value': True})), \
                mock.patch('subprocess.run') as run:
            with self.assertRaises(urllib.error.HTTPError):
                local_ideas._post('/api/chat', {})
        run.assert_not_called()

    def test_timeout_after_connecting_is_raised_not_retried_through_curl(self):
        with mock.patch('urllib.request.urlopen', side_effect=TimeoutError('timed out')), \
                mock.patch.object(local_ideas, 'WINDOWS_CURL', mock.MagicMock(**{'exists.return_value': True})), \
                mock.patch('subprocess.run') as run:
            with self.assertRaises(TimeoutError):
                local_ideas._post('/api/chat', {})
        run.assert_not_called()

    def test_no_curl_exe_reraises_the_connection_error(self):
        with mock.patch('urllib.request.urlopen', side_effect=urllib.error.URLError('refused')), \
                mock.patch.object(local_ideas, 'WINDOWS_CURL', mock.MagicMock(**{'exists.return_value': False})), \
                mock.patch('subprocess.run') as run:
            with self.assertRaises(urllib.error.URLError):
                local_ideas._post('/api/chat', {})
        run.assert_not_called()


class ClosedFamilies(unittest.TestCase):
    """2026-11-24 (#3495): QUEUE.md closed four families and recorded the owner's trend park, but the loop refused only
    its own five strategies and eleven words, so its last run (#3514) proposed five ETF momentum and macro-timing
    variants. Against the committed repo: every family QUEUE.md's header names is in ``CLOSED_FAMILIES``, every
    member #3495 lists is closed by its strategy, and no closed or loop-made toml is a template."""
    MEMBERS = ('credit-spread-equity-filter credit-filter-post-holdout-era fed-net-liquidity-equity '
               'bitcoin-leads-nasdaq-presample bitcoin-leads-small-caps options-sentiment-timing spy-vol-regime '
               'spy-vrp-timing inflation-momentum-commodities growth-trend-equity-timing oil-shock-equity-timing '
               'dollar-cycle-em-equity bitcoin-leads-nasdaq copper-gold-duration macro-momentum-duration '
               'treasury-curve-duration gold-real-rate-timing bitcoin-mvrv-valuation bitcoin-network-growth '
               'coinbase-premium-bitcoin crypto-fear-greed-bitcoin-carry us-m2-bitcoin bitcoin-hash-ribbons '
               'stablecoin-supply-bitcoin stablecoin-supply-ether').split()

    @staticmethod
    def queue_families() -> list[str]:
        """The families QUEUE.md's header closes: the 'Closed families (do not add):' list and each bullet's label."""
        head = local_ideas.queue_path().read_text().split('\n| # |')[0]
        listed = head.split('Closed families (do not add):')[1].split('(`')[0]
        out = [f.strip() for f in listed.replace('\n', ' ').split(',')]
        for line in head.splitlines():
            if line.startswith('- '):
                label = line[2:].split(':')[0]
                out.append('trend variants' if label.startswith('Parked by the owner') else
                           label.split(' (')[0].strip())
        return out

    def test_every_family_queue_md_closes_is_closed_here(self):
        families = self.queue_families()
        self.assertGreaterEqual(len(families), 9, families)
        self.assertEqual([f for f in families if f not in local_ideas.CLOSED_FAMILIES], [])
        self.assertIn('no new trend variants', local_ideas.queue_path().read_text())

    def test_every_listed_member_is_closed_by_its_strategy(self):
        for name in self.MEMBERS:
            with self.subTest(name=name):
                raw = tomllib.loads((registry.EXPERIMENTS / f'{name}.toml').read_text())
                self.assertTrue(local_ideas.closed(raw['strategy'], raw.get('fixed') or {}), raw['strategy'])

    def test_no_closed_or_loop_made_toml_is_a_template(self):
        catalog = local_ideas.templates()
        for name in ('etf-sma-trend', 'etf-tsmom', 'crypto-trend', 'etf-sma-trend-volmanaged',  # trend park
                     'fed-policy-stance-equity', 'vix-term-regime-ls',  # one index or two against cash by a series
                     'stock-momentum-ls', 'overnight-drift', 'low-52w-rebound-etf',  # QUEUE.md's first four
                     'bond-momentum-replication', 'commodity-momentum-replication'):  # the loop's own tomls
            with self.subTest(name=name):
                self.assertTrue((registry.EXPERIMENTS / f'{name}.toml').exists())
                self.assertNotIn(name, catalog)
        self.assertIn('sector-momentum', catalog)
        self.assertFalse(any(t['strategy'] in local_ideas.CLOSED_STRATEGIES for t in catalog.values()))

    def test_a_template_trading_its_fixed_base_symbols_is_pinned(self):  # vol-managed-spy: risky = ["SPY"]
        catalog = local_ideas.templates()
        self.assertEqual(local_ideas.pinned(catalog['vol-managed-spy']),
                         {'risky': ['SPY'], 'safe': 'SPY', 'cash': 'SPY'})
        self.assertNotIn('vol-managed-spy', local_ideas.usable(catalog))
        self.assertEqual(local_ideas.pinned(catalog['sector-momentum']), {})

    def test_the_prompt_names_every_closed_family_and_a_closed_word_is_refused(self):
        catalog = local_ideas.templates()
        text = local_ideas.prompt(catalog, [], local_ideas.MAX_IDEAS)
        for family in local_ideas.CLOSED_FAMILIES:
            self.assertIn(family, text)
        found = local_ideas.problems({'name': 'country-trend-rotation', 'template': 'sector-momentum',
                                      'hypothesis': 'Time-series momentum (Moskowitz & Grinblatt 1999) should hold '
                                                    'across country ETFs after costs, as investors underreact.',
                                      'universe': ['EWJ', 'EWG', 'EWU', 'EWC'], 'fixed': {}, 'grid': {}}, catalog, set())
        self.assertIn('closed family (time-series momentum)', found)


if __name__ == '__main__':
    unittest.main()

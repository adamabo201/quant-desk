"""Unit tests for the explore tier trader (lab/explore/trader.py)."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

import numpy as np
import pandas as pd

from lab.trading import safety
from lab.explore import roster as explore, trader as explore_trader
from tests import explore_gate


class TestExploreTrader(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.state_file = self.tmp / 'explore_state.json'

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_active_roster_takes_its_dates_from_the_roster(self):
        # #2291: no built-in start or review date. The committed roster's start stands (empty until a release PR
        # sets it, PROTOCOL section 11); an explicit start (a dry-run preview) fills start and review together.
        self.assertFalse(hasattr(explore_trader, 'DEFAULT_START'))
        self.assertFalse(hasattr(explore_trader, 'DEFAULT_REVIEW'))
        roster = explore.load()
        r = explore_trader.active_roster()
        self.assertEqual((r['start'], r['review']), (roster['start'], roster['review']))

        custom = explore_trader.active_roster(start='2026-11-09')
        self.assertEqual(custom['start'], '2026-11-09')
        self.assertEqual(custom['review'], explore.review_date(date(2026, 11, 9)).isoformat())

    def test_load_and_save_state(self):
        state = explore_trader.load_state(self.state_file)
        self.assertEqual(state['killed'], [])
        self.assertEqual(state['venue_peak'], 1.0)
        self.assertFalse(state['paused'])

        state['killed'] = ['exp-1']
        state['peaks'] = {'exp-1': 1.25}
        explore_trader.save_state(state, self.state_file)

        loaded = explore_trader.load_state(self.state_file)
        self.assertEqual(loaded['killed'], ['exp-1'])
        self.assertEqual(loaded['peaks']['exp-1'], 1.25)

    def test_check_member_kills(self):
        state = {'killed': [], 'peaks': {'m1': 1.0, 'm2': 1.0}}
        # m1 drops 10% (safe)
        # m2 drops 25% (breaches -20% kill)
        navs = {'m1': 0.90, 'm2': 0.74}
        killed = explore_trader.check_member_kills(state, navs)
        self.assertEqual(killed, ['m2'])
        self.assertIn('m2', state['killed'])
        self.assertNotIn('m1', state['killed'])

        # Peak update on new high
        navs_high = {'m1': 1.20}
        explore_trader.check_member_kills(state, navs_high)
        self.assertEqual(state['peaks']['m1'], 1.20)

    def test_check_tier_pause(self):
        state = {'venue_peak': 1.0, 'paused': False}
        # 5% drawdown -> not paused
        self.assertFalse(explore_trader.check_tier_pause(state, 0.95))
        self.assertFalse(state['paused'])

        # 12% drawdown -> paused
        self.assertTrue(explore_trader.check_tier_pause(state, 0.88))
        self.assertTrue(state['paused'])

    def test_build_orders(self):
        curr = {'SPY': 100, 'GLD': 50, 'QQQ': 20}
        target = {'SPY': 150, 'GLD': 30, 'QQQ': 20, 'TLT': 40}
        prices = {'SPY': 580.0, 'GLD': 250.0, 'TLT': 90.0}

        orders = explore_trader.build_orders(curr, target, prices)
        by_sym = {o['symbol']: o for o in orders}

        self.assertEqual(len(orders), 3)  # QQQ diff is 0, omitted
        self.assertEqual(by_sym['SPY']['side'], 'buy')
        self.assertEqual(by_sym['SPY']['qty'], 50)
        self.assertTrue(by_sym['SPY']['client_order_id'].startswith('explore-spy-buy-'))
        self.assertEqual(by_sym['SPY']['estimated_notional'], 29000.0)

        self.assertEqual(by_sym['GLD']['side'], 'sell')
        self.assertEqual(by_sym['GLD']['qty'], 20)

        self.assertEqual(by_sym['TLT']['side'], 'buy')
        self.assertEqual(by_sym['TLT']['qty'], 40)

    def test_execute_session_dry_run(self):
        r = explore_trader.active_roster(start='2026-11-09')
        res = explore_trader.execute_session(r, dry_run=True)
        self.assertTrue(res['dry_run'])
        self.assertEqual(res['cohort'], '2026-10')
        self.assertEqual(res['tradeable_count'], 20)
        self.assertEqual(len(res['members']), 20)
        self.assertIn('commodity-trend-carry-ls', [m['experiment'] for m in res['members']])

    def test_a_dry_run_without_a_start_is_refused_by_the_roster_check(self):
        with self.assertRaises(explore.RosterError):
            explore_trader.execute_session(dry_run=True)


class TestSignalSymbols(unittest.TestCase):
    """#2907: a member's strategy gets the backtest's inputs, its universe plus its signal-only symbols
    (lab.research.registry Experiment.prices), and only universe symbols receive a target weight."""

    @staticmethod
    def _prices(symbols):
        rng = np.random.default_rng(2907)
        idx = pd.bdate_range('2024-01-01', periods=300)
        rets = rng.normal(0.001, 0.01, (len(idx), len(symbols)))
        close = pd.DataFrame(100 * np.exp(np.cumsum(rets, axis=0)), index=idx, columns=symbols)
        close['^VIX'], close['^VIX3M'] = 15.0, 20.0  # contango: the vol members hold their ETF
        return {'close': close, 'open': close.shift(1).fillna(close), 'volume': close * 0 + 1e6,
                'high': close * 1.005, 'low': close * 0.995}

    def _plan(self, members, prices):
        sizes = {m['experiment']: 0.1 for m in members}
        with mock.patch.object(explore, 'tradeable', return_value=members), \
                mock.patch.object(explore, 'cohort_sizes', return_value=sizes):
            return explore_trader.plan_cohort_targets({'member': members}, prices, {})

    def test_a_member_with_a_signal_symbol_plans_a_non_empty_book_of_its_universe(self):
        member = {'experiment': 'fixture-vol-carry', 'strategy': 'vol_carry', 'universe': ['SVXY'],
                  'signal_symbols': ['^VIX', '^VIX3M'], 'config': {'ratio_max': 0.9, 'weight': 0.4}}
        targets = self._plan([member], self._prices(['SVXY', 'SPY', '^VIX', '^VIX3M']))  # SPY: another member's
        book = targets['fixture-vol-carry']
        self.assertEqual(list(book), ['SVXY'])
        self.assertAlmostEqual(book['SVXY'], 0.04, places=12)  # weight 0.4 x size 0.1

    def test_the_committed_signal_symbol_members_plan_non_empty_books(self):
        names = ('crypto-trend-ls-etf', 'vix-term-regime-ls', 'vol-carry')
        members = [m for m in explore.load()['member'] if m['experiment'] in names]
        self.assertEqual(sorted(m['experiment'] for m in members), sorted(names))
        symbols = list(dict.fromkeys(s for m in members for s in m['universe'] + m['signal_symbols']))
        targets = self._plan(members, self._prices(symbols))
        for m in members:
            book = targets[m['experiment']]
            self.assertTrue(book, m['experiment'])
            self.assertLessEqual(set(book), set(m['universe']), m['experiment'])


class TestExploreEntryGate(unittest.TestCase):
    """#2291: the session that would trade (dry_run=False, as terminal/scheduler.py runs it) calls the explore entry
    gate (lab.trading.safety.require_explore_partitioned) before anything else, and while the gate is shut it returns a
    labelled refusal: no order, no roster or state read, no state written."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state_file = self.tmp / 'explore_state.json'
        patcher = mock.patch.object(explore_trader, 'STATE_FILE', self.state_file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_gate_is_shut_today(self):
        self.assertTrue(safety.explore_partitioned())

    def test_a_trading_session_is_refused_while_the_gate_is_shut(self):
        res = explore_trader.execute_session(dry_run=False)
        self.assertEqual((res['status'], res['refused'], res['orders']), ('refused', 'explore-partition', []))
        self.assertIn('not account-partitioned', res['reason'])
        self.assertFalse(self.state_file.exists())

    def test_the_gate_runs_before_the_roster_and_the_state(self):
        with mock.patch.object(explore_trader.safety, 'require_explore_partitioned',
                               side_effect=safety.ExploreNotPartitioned('x: refused')) as gate, \
                mock.patch.object(explore_trader.explore, 'problems') as problems, \
                mock.patch.object(explore_trader, 'load_state') as load:
            res = explore_trader.execute_session(dry_run=False)
        gate.assert_called_once()
        problems.assert_not_called()
        load.assert_not_called()
        self.assertEqual((res['status'], res['reason'], res['orders']), ('refused', 'x: refused', []))

    def test_an_open_gate_still_needs_the_roster_start(self):
        with explore_gate.opened():
            with self.assertRaises(explore.RosterError):
                explore_trader.execute_session(dry_run=False)
        self.assertFalse(self.state_file.exists())

    def test_a_dry_run_selects_no_account_and_skips_the_gate(self):
        with mock.patch.object(explore_trader.safety, 'require_explore_partitioned') as gate:
            explore_trader.execute_session(explore_trader.active_roster(start='2026-11-09'), dry_run=True)
        gate.assert_not_called()

    def test_apply_takes_its_start_from_the_roster_only(self):
        with self.assertRaises(SystemExit), mock.patch('sys.stderr'):
            explore_trader.main(['--apply', '--start', '2026-11-09'])



class TestBoxStatus(unittest.TestCase):
    """#2322: GET /api/desk's ``explore`` says whether the box runs and why not, and never shows the no-op passes'
    ``runs``/``updated_at`` (from before #2324's gate call) as a running box's counters."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state_file = self.tmp / 'explore_state.json'
        self.state_file.write_text(json.dumps({'killed': [], 'peaks': {}, 'venue_peak': 1.0, 'paused': False,
                                               'runs': 4, 'updated_at': '2026-11-10T14:31:00+00:00'}), encoding='utf-8')
        patcher = mock.patch.object(explore_trader, 'STATE_FILE', self.state_file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_committed_box_has_not_started_and_says_why(self):
        res = explore_trader.box_status()
        self.assertEqual((res['status'], res['started'], res['start'], res['review']), ('not started', False, None, None))
        self.assertFalse(res['gate']['open'])
        self.assertEqual(res['gate']['missing'], safety.explore_partitioned())
        self.assertIn('entry gate is shut', res['reason'])
        self.assertIn('no start date', res['reason'])
        self.assertNotIn('runs', res)
        self.assertNotIn('updated_at', res)
        self.assertEqual((res['prior_passes']['runs'], res['prior_passes']['updated_at']), (4, '2026-11-10T14:31:00+00:00'))
        self.assertEqual(json.loads(self.state_file.read_text(encoding='utf-8'))['runs'], 4)  # a read: nothing written

    def test_an_open_gate_without_a_start_is_still_not_started(self):
        with explore_gate.opened():
            res = explore_trader.box_status()
        self.assertEqual(res['status'], 'not started')
        self.assertTrue(res['gate']['open'])
        self.assertNotIn('entry gate', res['reason'])
        self.assertIn('no start date', res['reason'])

    def test_a_future_start_is_not_started(self):
        roster = explore_trader.active_roster(start='2026-11-30')
        with explore_gate.opened():
            res = explore_trader.box_status(roster, today=date(2026, 11, 27))
        self.assertEqual(res['status'], 'not started')
        self.assertIn('2026-11-30', res['reason'])

    def test_a_started_box_serves_the_state(self):
        roster = explore_trader.active_roster(start='2026-11-30')
        with explore_gate.opened():
            res = explore_trader.box_status(roster, today=date(2026, 12, 1))
        self.assertEqual((res['status'], res['started'], res['reason'], res['runs']), ('running', True, None, 4))
        self.assertNotIn('prior_passes', res)


if __name__ == '__main__':
    unittest.main()

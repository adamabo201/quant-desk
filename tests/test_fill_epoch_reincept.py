"""The one-off re-incept of the crypto fill books (#1561, #1918, #1919): ``epoch --to <venue> --reincept`` restarts the
books from the account's holdings at the model NAV, clears a ghost residue, and never touches the kill basis (LEDGER
2026-11-09 #468). Offline: fake brokers only."""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

from lab.trading import live, switch_crypto_venue as sw
from lab.accounting import fill_nav

NOW = datetime(2026, 11, 12, 1, 0, tzinfo=timezone.utc)
GHOST = 0.513216337  # the production residue: crypto-trend-basket's ADA fee coins (#1919)


def exp(name):
    return SimpleNamespace(name=name, universe=['BTC/USD', 'ADA/USD'], allocation=0.1, tier='promoted', strategy='x', fixed={})


def journal():
    """Production's shape on Bybit: crypto-trend holds BTC (gross of its 10 bp coin fee), crypto-trend-basket (paused)
    holds the ADA ghost, crypto-basket was killed. Both NAV series carry the #1561 divergence."""
    book = fill_nav._new_book
    j = {'crypto_venue': 'bybit', 'runs': [],
         'sleeves': {'crypto-trend': {'kind': 'crypto', 'notional': {'BTC/USD': 1000.0}, 'nav': 0.91, 'peak': 1.02},
                     'crypto-trend-basket': {'kind': 'crypto', 'notional': {}, 'nav': 0.88, 'peak': 1.0}},
         'killed': {'crypto-basket': {'at': '2026-10-20T00:10:00+00:00', 'drawdown': -0.26}},
         'fill_book': {'pending': {}, 'sleeves': {
             'crypto-trend': {**book('crypto', 9000.0, '2026-09-27T00:10:00+00:00', 'x'),
                              'qty': {'BTC/USD': 0.0101}, 'marks': {'BTC/USD': 99_000.0}, 'nav': 0.98, 'peak': 1.03},
             'crypto-trend-basket': {**book('crypto', 900.0, '2026-09-27T00:10:00+00:00', 'x'),
                                     'qty': {'ADA/USD': GHOST}, 'marks': {'ADA/USD': 0.5}, 'nav': 0.95, 'peak': 1.0},
             'crypto-basket': {**book('crypto', 900.0, '2026-09-27T00:10:00+00:00', 'x'), 'nav': 0.74, 'peak': 1.0}}}}
    return j


ACCOUNT = {'BTC/USD': 0.0100899}  # what the venue holds: 10 bp of 0.0101 BTC went to the fee


class Reincept(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch.object(live, 'STATE_DIR', Path(self.tmp.name)).start()
        patch.object(live, 'passing', return_value=[exp('crypto-trend'), exp('crypto-trend-basket')]).start()
        patch.object(live, 'is_crypto', return_value=True).start()
        patch.dict(live.SLEEVE_PAUSES, {'crypto-trend-basket': {'decided': '2026-10-24', 'by': 'user', 'reason': 't'}},
                   clear=True).start()
        self.addCleanup(patch.stopall)
        self.j = journal()

    def run_(self, execute=True, account=ACCOUNT, open_orders=(), venue='bybit'):
        return sw.reincept_fill_epoch(self.j, venue, dict(account), list(open_orders), NOW, execute=execute)

    def test_dry_run_is_the_default_and_writes_nothing(self):
        before = repr(self.j)
        out = sw.reincept_fill_epoch(self.j, 'bybit', dict(ACCOUNT), [], NOW)
        self.assertEqual((out['status'], out['executed']), ('ok', False))
        self.assertEqual(out['sleeves']['crypto-trend-basket']['after'], {})  # the plan names the ghost it clears
        self.assertAlmostEqual(out['dropped']['ADA/USD']['crypto-trend-basket'], GHOST)
        self.assertEqual(repr(self.j), before)

    def test_execute_restarts_books_from_the_account_and_clears_the_ghost(self):
        out = self.run_()
        self.assertEqual(out['status'], 'ok')
        books = self.j['fill_book']['sleeves']
        self.assertEqual(books['crypto-trend']['qty'], ACCOUNT)  # capped at the account: the gross residue goes too
        self.assertEqual(books['crypto-trend-basket']['qty'], {})  # paused, still restarted, and named
        self.assertTrue(out['sleeves']['crypto-trend-basket']['paused'])
        for name in ('crypto-trend', 'crypto-trend-basket'):
            self.assertEqual((books[name]['valued'], books[name]['epoch_start'], books[name]['venue']), (False, 'model', 'bybit'))
        self.assertEqual(fill_nav._overclaimed(self.j['fill_book'], 'crypto', {'ADA/USD': 0, 'BTC/USD': 0}, ACCOUNT), [])
        closed = {c['sleeve']: c for c in self.j['fill_book']['closed']}
        self.assertEqual((closed['crypto-trend-basket']['qty'], closed['crypto-trend-basket']['venue']), ({'ADA/USD': GHOST}, 'bybit'))
        self.assertEqual(closed['crypto-trend']['nav'], 0.98)  # the old record is archived, not lost
        self.assertEqual(self.j['crypto_venue_switches'][-1]['mode'], 'reincept')

    def test_the_kill_basis_and_latched_kills_are_untouched(self):
        sleeves, killed = repr(self.j['sleeves']), repr(self.j['killed'])
        self.run_()
        self.assertEqual((repr(self.j['sleeves']), repr(self.j['killed'])), (sleeves, killed))
        self.assertNotIn('crypto-basket', self.j['fill_book']['sleeves'])  # archived with no new book: the kill stays latched
        self.assertIn('crypto-basket', {c['sleeve'] for c in self.j['fill_book']['closed']})

    def test_fill_nav_restarts_at_model_nav_carrying_the_holding(self):
        self.run_()
        last = pd.Series({'BTC/USD': 101_000.0})
        out = fill_nav.value(self.j, exp('crypto-trend'), 'crypto', last, 9000.0, 'r1', NOW.isoformat(), 0.91, 1.02, {},
                             ACCOUNT, None, False, 'crypto', None, 'bybit')
        self.assertEqual((out['fill_status'], out['fill_nav']), ('inception', 0.91))
        self.assertIn('re-incept', out['fill_reason'])
        book = self.j['fill_book']['sleeves']['crypto-trend']
        self.assertEqual((book['qty'], book['marks']), (ACCOUNT, {'BTC/USD': 101_000.0}))
        self.assertEqual(self.j['sleeves']['crypto-trend'], journal()['sleeves']['crypto-trend'])  # model NAV and peak as they were

    def test_a_second_run_is_a_no_op(self):
        self.run_()
        after = repr(self.j)
        out = self.run_()
        self.assertEqual((out['status'], out['executed']), ('already', False))
        self.assertEqual(repr(self.j), after)

    def test_an_open_order_refuses_and_writes_nothing(self):
        before = repr(self.j)
        self.assertEqual(self.run_(open_orders=['lab-x-BTCUSD'])['status'], 'open_order')
        self.j['fill_book']['pending']['lab-y'] = {'symbol': 'BTC/USD', 'kind': 'crypto', 'side': 'buy', 'split': {'crypto-trend': 1.0}}
        before = repr(self.j)
        out = self.run_()
        self.assertEqual(out['status'], 'open_order')
        self.assertIn('lab-y', out['detail'])
        self.assertEqual(repr(self.j), before)

    def test_a_paused_sleeve_holding_coins_is_reincepted_named_and_archived_never_silently(self):
        self.j['fill_book']['sleeves']['crypto-trend-basket']['qty'] = {'ADA/USD': 40.0}
        out = self.run_(account={**ACCOUNT, 'ADA/USD': 40.0})
        self.assertEqual(out['paused_reincepted'], ['crypto-trend-basket'])
        self.assertTrue(out['sleeves']['crypto-trend-basket']['paused'])
        self.assertEqual(self.j['fill_book']['sleeves']['crypto-trend-basket']['qty'], {'ADA/USD': 40.0})
        self.assertEqual(self.j['crypto_venue_switches'][-1]['paused_reincepted'], ['crypto-trend-basket'])
        self.assertIn('crypto-trend-basket', {c['sleeve'] for c in self.j['fill_book']['closed']})

    def test_a_paused_sleeve_holding_coins_is_kept_and_named_by_a_plain_epoch(self):
        self.j['fill_book']['sleeves']['crypto-trend']['qty'] = {}
        self.j['fill_book']['sleeves']['crypto-trend-basket']['qty'] = {'ADA/USD': 40.0}
        out = sw.start_venue_epoch(self.j, 'alpaca', NOW)
        self.assertEqual(out['status'], 'ok')
        self.assertEqual(list(out['paused_kept']), ['crypto-trend-basket'])
        self.assertEqual(self.j['fill_book']['sleeves']['crypto-trend-basket']['qty'], {'ADA/USD': 40.0})
        self.assertNotIn('crypto-trend-basket', {c['sleeve'] for c in self.j['fill_book'].get('closed') or []})

    def test_refused_without_the_coin_fee_fix(self):
        before = repr(self.j)
        with patch.object(fill_nav, 'COIN_FEE_NET', False, create=True):
            self.assertEqual(self.run_()['status'], 'fee_fix_missing')
        self.assertEqual(repr(self.j), before)

    def test_another_venue_than_the_journals_is_refused(self):
        before = repr(self.j)
        self.assertEqual(self.run_(venue='alpaca')['status'], 'venue_mismatch')
        self.assertEqual(repr(self.j), before)

    def test_coins_go_first_to_the_sleeve_that_targets_them(self):
        self.j['fill_book']['sleeves']['crypto-trend']['qty']['ADA/USD'] = 10.0
        self.j['sleeves']['crypto-trend']['notional']['ADA/USD'] = 5.0
        self.run_(account={**ACCOUNT, 'ADA/USD': 10.0})
        books = self.j['fill_book']['sleeves']
        self.assertEqual((books['crypto-trend']['qty']['ADA/USD'], books['crypto-trend-basket']['qty']), (10.0, {}))


class Cli(unittest.TestCase):
    class Api:
        configured = True

        def __init__(self, fail=False):
            self.fail = fail

        def get(self, path):
            if self.fail:
                raise OSError('venue unreachable')
            if path == '/v2/positions':
                return [{'symbol': 'BTCUSD', 'asset_class': 'crypto', 'qty': repr(ACCOUNT['BTC/USD'])},
                        {'symbol': 'SPY', 'asset_class': 'us_equity', 'qty': '3'}]
            if path.startswith('/v2/orders?status=open'):
                return []
            raise AssertionError(path)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        patch.object(live, 'STATE_DIR', self.dir).start()
        patch.object(live, 'passing', return_value=[exp('crypto-trend')]).start()
        patch.object(live, 'is_crypto', return_value=True).start()
        patch.dict(live.SLEEVE_PAUSES, {}, clear=True).start()
        self.saved = []
        patch.object(sw, '_journal', side_effect=journal).start()
        patch.object(sw, '_save', side_effect=self.saved.append).start()
        patch.object(sw, 'journal_busy', return_value=None).start()
        self.addCleanup(patch.stopall)

    def main(self, *args, api=None):
        with patch.object(live, 'crypto_api', return_value=api or self.Api()):
            return sw.main(['epoch', '--to', 'bybit', '--reincept', *args])

    def log(self):
        return [json.loads(x) for x in (self.dir / sw.REINCEPT_LOG).read_text().splitlines()]

    def test_plan_only_by_default_and_logged(self):
        self.assertEqual(self.main(), 0)
        self.assertEqual(self.saved, [])
        self.assertEqual([(r['status'], r['executed'], r['account']) for r in self.log()], [('ok', False, ACCOUNT)])

    def test_execute_saves_once_and_logs(self):
        self.assertEqual(self.main('--execute'), 0)
        self.assertEqual(len(self.saved), 1)
        self.assertEqual(self.saved[0]['fill_book']['sleeves']['crypto-trend-basket']['qty'], {})
        self.assertEqual(self.log()[-1]['executed'], True)

    def test_an_unreadable_account_refuses_visibly(self):
        self.assertEqual(self.main('--execute', api=self.Api(fail=True)), 4)
        self.assertEqual(self.saved, [])
        self.assertEqual(self.log()[-1]['status'], 'account_unreadable')


if __name__ == '__main__':
    unittest.main()

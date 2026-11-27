"""The explore entry gate (``lab.trading.safety.EXPLORE_PARTITION``; deploy review 2026-10-05, "Next changes" 2; #541).

Nothing may sync, book, attribute or trade on the Alpaca explore account (``alpaca:explore``) until the consumers of
its fills (trips, notifications, fill lists, replay, execution quality, attribution) are account-partitioned (#534's
W5c activation prerequisites, #529). Proven here:

* the table: all six prerequisites are False today, and only a reviewed edit to it (no variable) opens the gate;
* the entry point: ``ledger.sync_alpaca(con, EXPLORE, api)`` raises ``ExploreNotPartitioned`` before any API read or
  database write (not even the v4 migration of a caller's v3 file), and the strategy account's sync never consults the
  gate;
* the wire: ``live.Alpaca`` holding ``ALPACA_EXPLORE_KEY`` sends no request (GET included), while the strategy client is
  untouched, even when the explore key is unset or equal to the strategy key;
* the gate is the only thing in the way: with all six patched True (``tests/explore_gate.opened``), the explore sync and
  the explore client proceed, and any five of six still refuse, naming the sixth.

Synthetic ledgers in a temp dir and fake clients only. No network, no production data, no credentials (test values).
"""
import io
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lab.trading import live, safety
from lab.accounting import ledger
from tests import explore_gate
from tests.accounting.test_ledger_accounts import NEW, NEW2, OLD, FakeAlpaca, act

SIX = ('trips', 'notifications', 'fill_lists', 'replay_list', 'execution_quality', 'attribution')
V3 = '''CREATE TABLE fills(id TEXT PRIMARY KEY, venue TEXT, symbol TEXT, side TEXT, qty REAL,
            price REAL, fee REAL, at TEXT, order_id TEXT, tag TEXT);
        CREATE INDEX fills_at ON fills(at);
        CREATE TABLE order_tags(order_id TEXT PRIMARY KEY, tag TEXT);
        CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
        INSERT INTO meta VALUES('version', '3');'''
KEYS = {'ALPACA_STRATEGY_KEY': 'PKTESTSTRATEGY', 'ALPACA_STRATEGY_SECRET': 'strategy-secret',  # test values
        'ALPACA_EXPLORE_KEY': 'PKTESTEXPLORE', 'ALPACA_EXPLORE_SECRET': 'explore-secret', 'STAGING': ''}


def strategy_api() -> FakeAlpaca:
    return FakeAlpaca([act('a1', 'SPY', 'buy', 2, 600, NEW, 'o1'), act('a2', 'SPY', 'sell', 1, 610, NEW2, 'o2')],
                      {'o1': {'client_order_id': 'lab-r1-SPY'}, 'o2': {'client_order_id': 'lab-r2-SPY'}})


def explore_api() -> FakeAlpaca:
    return FakeAlpaca([act('e1', 'SPY', 'buy', 3, 601, NEW, 'e-o1')], {'e-o1': {'client_order_id': 'explore-r1-SPY'}})


class Table(unittest.TestCase):
    def test_every_prerequisite_is_false_today_and_listed_as_missing(self):
        self.assertEqual(safety.EXPLORE_PARTITION, dict.fromkeys(SIX, False))
        self.assertEqual(safety.explore_partitioned(), list(SIX))

    def test_only_an_exact_true_counts_as_done(self):
        with patch.dict(safety.EXPLORE_PARTITION, {'trips': 1, 'notifications': 'yes', 'fill_lists': True}):
            self.assertEqual(safety.explore_partitioned(), ['trips', 'notifications', 'replay_list', 'execution_quality',
                                                            'attribution'])

    def test_the_refusal_names_what_is_missing_and_is_not_an_oserror(self):
        self.assertFalse(issubclass(safety.ExploreNotPartitioned, OSError))  # the clients retry or look up an OSError
        self.assertTrue(issubclass(safety.ExploreNotPartitioned, RuntimeError))
        self.assertFalse(issubclass(safety.ExploreNotPartitioned, safety.StagingBlocked))
        e = explore_gate.assert_refused(self, safety.require_explore_partitioned, 'w6c.book')
        self.assertTrue(str(e).startswith('w6c.book: refused: '), e)
        self.assertIn('lab.trading.safety.EXPLORE_PARTITION', str(e))
        with explore_gate.opened('trips', 'attribution'):
            e = explore_gate.assert_refused(self, safety.require_explore_partitioned, 'w6c.book')
            self.assertIn('missing: notifications, fill_lists, replay_list, execution_quality;', str(e))

    def test_no_environment_variable_opens_the_gate(self):
        env = {name: '1' for name in ('EXPLORE_PARTITION', 'EXPLORE_PARTITIONED', 'ALPACA_EXPLORE_TRADE', 'LAB_LIVE_EXECUTE',
                                      'DESK_ENV', 'STAGING')}
        with patch.dict(os.environ, env):
            explore_gate.assert_refused(self, safety.require_explore_partitioned, 'x')
        with patch.dict(os.environ, {'STAGING': '', 'DESK_ENV': 'dev'}):
            explore_gate.assert_refused(self, safety.require_explore_partitioned, 'x')

    def test_the_helper_opens_the_gate_only_inside_and_refuses_an_unknown_name(self):
        with explore_gate.opened():
            self.assertEqual(safety.explore_partitioned(), [])
            safety.require_explore_partitioned('x')
        self.assertEqual(safety.explore_partitioned(), list(SIX))
        with self.assertRaises(KeyError):
            explore_gate.opened('trip')
        self.assertEqual(safety.EXPLORE_PARTITION, dict.fromkeys(SIX, False))


class LedgerEntry(unittest.TestCase):
    """``ledger.sync_alpaca`` on the explore account refuses before it reads or writes anything."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / 'ledger.sqlite'
        self.observed = []
        for p in (patch.object(ledger, 'DB', self.db), patch.object(ledger, '_probe_orders', return_value=set()),
                  patch.object(ledger, 'observe', lambda *a, **kw: self.observed.append(kw['fill_id'])),
                  patch('lab.trading.live.Alpaca', side_effect=AssertionError('built a default client'))):
            p.start()
            self.addCleanup(p.stop)
        self.con = ledger._db()
        self.addCleanup(self.con.close)
        self.assertEqual(ledger.sync_alpaca(self.con, api=strategy_api()), 2)
        self.con.commit()

    def snapshot(self, con=None):
        con = con or self.con
        return list(con.iterdump()), con.total_changes, con.in_transaction

    def test_an_explore_sync_is_refused_before_any_api_read_or_database_write(self):
        before, size = self.snapshot(), self.db.read_bytes()
        api = explore_api()
        e = explore_gate.assert_refused(self, ledger.sync_alpaca, self.con, ledger.EXPLORE, api)
        self.assertIn('ledger.sync_alpaca(alpaca:explore)', str(e))
        self.assertEqual(api.paths, [])  # no FILL read, no order lookup
        self.assertEqual(self.snapshot(), before)  # no row, no migration, no open transaction
        self.assertEqual(self.observed, ['a1', 'a2'])  # the strategy's, from setUp; nothing explore reached the record
        self.con.close()
        self.assertEqual(self.db.read_bytes(), size)

    def test_without_a_client_the_gate_refuses_first_and_no_default_client_is_built(self):
        explore_gate.assert_refused(self, ledger.sync_alpaca, self.con, ledger.EXPLORE)

    def test_a_callers_v3_file_is_not_even_migrated(self):
        con = sqlite3.connect(':memory:')  # a caller-built v3 connection: v4's upgrade would be its first write
        con.row_factory = sqlite3.Row
        con.executescript(V3)
        con.execute(f"INSERT INTO fills VALUES('a0', 'alpaca', 'SPY', 'buy', 1, 600, 0, '{OLD}', 'o0', 'strategy')")
        con.commit()
        before, api = self.snapshot(con), explore_api()
        explore_gate.assert_refused(self, ledger.sync_alpaca, con, ledger.EXPLORE, api)
        self.assertEqual((api.paths, self.snapshot(con)), ([], before))
        self.assertFalse(ledger._has_account(con))
        self.assertEqual(ledger._version(con), 3)
        con.close()

    def test_the_strategy_sync_never_consults_the_gate(self):
        stop = AssertionError('the strategy path consulted the explore gate')
        api = strategy_api()
        api.activities.append(act('a3', 'QQQ', 'buy', 1, 500, '2026-09-30T14:00:00Z', 'o3'))
        api.orders['o3'] = {'client_order_id': 'lab-r3-QQQ'}
        with patch.object(safety, 'require_explore_partitioned', side_effect=stop), \
                patch.object(safety, 'explore_partitioned', side_effect=stop):
            self.assertEqual(ledger.sync_alpaca(self.con, ledger.STRATEGY, api), 1)
            self.assertEqual(ledger.sync_alpaca(self.con, api=api), 0)
        self.con.commit()
        self.assertEqual(dict(self.con.execute('SELECT id, account FROM fills').fetchall()),
                         dict.fromkeys(('a1', 'a2', 'a3'), ledger.STRATEGY))
        self.assertEqual(self.observed, ['a1', 'a2', 'a3'])
        self.assertEqual([(o['symbol'], o['qty']) for o in ledger.match(self.con)['open']], [('SPY', 1.0), ('QQQ', 1.0)])

    def test_the_gate_is_the_only_thing_in_the_way(self):
        for done in SIX:  # any five of six still refuse, naming the sixth
            others = [n for n in SIX if n != done]
            with self.subTest(missing=done), explore_gate.opened(*others):
                e = explore_gate.assert_refused(self, ledger.sync_alpaca, self.con, ledger.EXPLORE, explore_api())
                self.assertIn(f'(missing: {done};', str(e))
        api = explore_api()
        with explore_gate.opened():
            self.assertEqual(ledger.sync_alpaca(self.con, ledger.EXPLORE, api), 1)
        self.con.commit()
        self.assertEqual(api.fill_afters(), [ledger.START])
        self.assertEqual(self.con.execute("SELECT account FROM fills WHERE id='alpaca:explore/e1'").fetchone()[0],
                         ledger.EXPLORE)
        self.assertEqual(self.observed, ['a1', 'a2'])  # an explore fill is still never handed to the fill record
        self.assertEqual([(o['symbol'], o['qty']) for o in ledger.match(self.con)['open']], [('SPY', 1.0)])


class Response(io.BytesIO):
    status = 200


class Wire(unittest.TestCase):
    """``live.Alpaca._call``: a client holding the explore key sends nothing, reads included; the strategy client is
    untouched."""

    def setUp(self):
        self.sent = []
        for p in (patch.dict(os.environ, KEYS), patch('urllib.request.urlopen', side_effect=self.urlopen)):
            p.start()
            self.addCleanup(p.stop)

    def urlopen(self, req, timeout=None):
        self.sent.append((req.get_method(), req.full_url, req.get_header('Apca-api-key-id')))
        return Response(b'{}')

    def requests(self, api):
        return {'fills': lambda: api.get('/v2/account/activities/FILL?after=2026-09-25'),
                'account': lambda: api.get('/v2/account'), 'positions': lambda: api.get('/v2/positions'),
                'order': lambda: api.order({'symbol': 'SPY', 'qty': '1', 'side': 'buy', 'type': 'market',
                                            'time_in_force': 'day', 'client_order_id': 'explore-r1-SPY'}),
                'cancel': lambda: api.cancel('e-o1'), 'snapshots': lambda: api.snapshots(['SPY'])}

    def test_a_client_holding_the_explore_key_sends_nothing(self):
        for key in ('PKTESTEXPLORE', ' PKTESTEXPLORE '):
            api = live.Alpaca(key, 'explore-secret')
            for name, call in self.requests(api).items():
                with self.subTest(key=key, request=name):
                    e = explore_gate.assert_refused(self, call)
                    self.assertNotIn('PKTEST', str(e))  # the message names the path, never a key
        self.assertEqual(self.sent, [])

    def test_the_strategy_client_is_untouched(self):
        cases = {'explore key set': {}, 'explore key unset': {'ALPACA_EXPLORE_KEY': ''},
                 'explore key equal to the strategy key': {'ALPACA_EXPLORE_KEY': KEYS['ALPACA_STRATEGY_KEY']}}
        for case, env in cases.items():
            with self.subTest(case), patch.dict(os.environ, env):
                self.sent.clear()
                api = live.Alpaca()
                for call in self.requests(api).values():
                    self.assertEqual(call(), {})
                self.assertEqual([k for _, _, k in self.sent], ['PKTESTSTRATEGY'] * 6)

    def test_an_explore_key_never_matches_an_empty_key(self):
        with patch.dict(os.environ, {'ALPACA_EXPLORE_KEY': ''}):
            self.assertFalse(safety.explore_client(''))
            self.assertFalse(safety.explore_client(None))
        self.assertFalse(safety.explore_client(''))

    def test_opening_the_gate_lets_the_explore_client_send(self):
        with explore_gate.opened():
            self.assertEqual(live.Alpaca('PKTESTEXPLORE', 'explore-secret').get('/v2/account'), {})
        self.assertEqual(self.sent, [('GET', live.PAPER + '/v2/account', 'PKTESTEXPLORE')])

    def test_staging_still_refuses_an_explore_order_first(self):
        with patch.dict(os.environ, {'STAGING': '1'}), explore_gate.opened():
            with self.assertRaises(safety.StagingBlocked):
                live.Alpaca('PKTESTEXPLORE', 'explore-secret').order({'symbol': 'SPY'})
        self.assertEqual(self.sent, [])


if __name__ == '__main__':
    unittest.main()

import copy
import json
import os
import sqlite3
import sys
import tempfile
import unittest
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from lab.accounting import fill_nav, ledger


class RoundTrips(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = patch.object(ledger, 'DB', Path(self.tmp.name) / 'ledger.sqlite')
        self.p.start()
        self.con = ledger._db()

    def tearDown(self):
        self.con.close()
        self.p.stop()
        self.tmp.cleanup()

    def fill(self, id_, venue, symbol, side, qty, price, fee, at, tag):
        self.con.execute(ledger.INSERT_FILL, (id_, venue, symbol, side, qty, price, fee, at, 'o' + id_, tag, ledger.LEGACY[venue]))

    def test_kalshi_probe_round_trip_matches_reported_cash(self):
        # Real demo fills 2026-09-25: bought 1 YES @0.69 (fee 0.015), sold @0.68 (fee 0.0153); cash -0.0403.
        self.fill('1', 'kalshi', 'KXUFC', 'buy', 1, 0.69, 0.0150, '2026-09-25T07:54:49Z', 'probe')
        self.fill('2', 'kalshi', 'KXUFC', 'sell', 1, 0.68, 0.0153, '2026-09-25T07:54:51Z', 'probe')
        closed, open_lots = ledger.round_trips(self.con)
        self.assertEqual(len(closed), 1)
        self.assertAlmostEqual(closed[0]['pnl'], -0.0403, places=6)
        self.assertEqual(open_lots, [])

    def test_strategy_and_probe_lots_never_net(self):
        self.fill('1', 'alpaca', 'SPY', 'buy', 21, 767.0, 0, '2026-09-25T13:30:00Z', 'strategy')
        self.fill('2', 'alpaca', 'SPY', 'buy', 1, 768.0, 0, '2026-09-25T15:30:00Z', 'probe')
        self.fill('3', 'alpaca', 'SPY', 'sell', 1, 768.1, 0, '2026-09-25T15:30:03Z', 'probe')
        closed, open_lots = ledger.round_trips(self.con)
        self.assertEqual([(c['tag'], c['qty']) for c in closed], [('probe', 1)])
        self.assertEqual([(o['tag'], o['qty']) for o in open_lots], [('strategy', 21)])

    def test_crypto_fee_in_kind_leaves_no_phantom_lot(self):
        # Real probe: bought 0.001167226 BTC @83957.19, received 0.001164307, sold that @83952.8; cash -0.497.
        q = 0.001167226 * (1 - ledger.CRYPTO_FEE)
        self.fill('1', 'alpaca', 'BTC/USD', 'buy', q, 83957.19, 0.001167226 * 83957.19 * 0.0025, '2026-09-25T07:47:33Z', 'probe')
        self.fill('2', 'alpaca', 'BTC/USD', 'sell', 0.001164307, 83952.8, 0.001164307 * 83952.8 * 0.0025, '2026-09-25T07:47:36Z', 'probe')
        closed, open_lots = ledger.round_trips(self.con)
        self.assertEqual(open_lots, [])
        self.assertAlmostEqual(closed[0]['pnl'], -0.497, places=2)

    def test_partial_fifo_close(self):
        self.fill('1', 'alpaca', 'X', 'buy', 10, 100, 0, '2026-09-25T10:00:00Z', 'strategy')
        self.fill('2', 'alpaca', 'X', 'buy', 10, 110, 0, '2026-09-25T11:00:00Z', 'strategy')
        self.fill('3', 'alpaca', 'X', 'sell', 15, 120, 0, '2026-09-25T12:00:00Z', 'strategy')
        closed, open_lots = ledger.round_trips(self.con)
        self.assertEqual(sum(c['pnl'] for c in closed), 10 * 20 + 5 * 10)
        self.assertEqual(open_lots[0]['qty'], 5)
        self.assertEqual(open_lots[0]['price'], 110)


# ------------------------------------------------------------------ v3 (#321 W1a/W1c): attribution, Kalshi, settlements

NEW = '2026-09-28T19:59:00Z'   # after split records began (ledger.SPLITS_SINCE, release #378)
OLD = '2026-09-26T19:59:00Z'   # before: no split record can exist


class _Ledger(unittest.TestCase):
    """A temporary ``LAB_LIVE_DIR``: the ledger and its sibling records (fill_splits.jsonl, fill_quality.sqlite,
    scanners.sqlite) in one directory, as on the volume. No probe history unless a test sets one."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.patches = [patch.object(ledger, 'DB', self.dir / 'ledger.sqlite'),
                        patch.object(ledger, '_probe_orders', return_value=set()),
                        patch.object(ledger, 'observe', lambda *a, **kw: None)]
        for p in self.patches:
            p.start()
        self.con = ledger._db()

    def tearDown(self):
        self.con.close()
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def fill(self, id_, symbol, side, qty, price, at, order_id=None, tag='strategy', venue='alpaca', fee=0.0):
        self.con.execute(ledger.INSERT_FILL, (id_, venue, symbol, side, qty, price, fee, at, order_id or 'o' + id_, tag,
                                              ledger.LEGACY[venue]))

    def split(self, cid, oid, symbol, side, frac, error=None, path='equity_session', inputs_error=None, kind='shares'):
        """One split record written by the real writer (``fill_nav.record_split`` + ``flush_splits``)."""
        journal = {}
        order = {'client_order_id': cid, 'symbol': symbol, 'side': side, 'type': 'market', 'time_in_force': 'day', 'qty': '10'}
        capture = {'path': path, **({'inputs_error': inputs_error} if inputs_error else {})}
        fill_nav.record_split(journal, order, kind, '2026-09-28T19:58:59+00:00', frac,
                              result={'id': oid, 'status': 'accepted'} if oid else None, error=error, price=None,
                              capture=capture, sent_at='2026-09-28T19:58:59.1+00:00', returned_at='2026-09-28T19:58:59.4+00:00')
        fill_nav.flush_splits(journal, self.dir)

    def recorded(self, fill_id, alpha, at=OLD, recorded_at=None):
        """The mainnet fill record's row for one Alpaca fill (filled at ``at``), with the owner it named when it
        recorded it (``recorded_at``, default 5 s later)."""
        from lab.marketdata import fills as record
        recorded_at = recorded_at or at[:17] + '05Z'
        con = record.connect(self.dir / 'fill_quality.sqlite')
        con.execute("INSERT INTO fills(venue, env, symbol, side, price, qty, ts, fill_id, recorded_at, alpha) "
                    "VALUES('alpaca', 'paper', 'SPY', 'buy', 600, 1, ?, ?, ?, ?)", (at, fill_id, recorded_at, alpha))
        con.commit()
        con.close()

    def order(self, order_id, cid):
        """The order's client id, as the lookup (``_tag`` or ``attribute``) stores it."""
        self.con.execute('INSERT OR REPLACE INTO order_meta(order_id, client_order_id, submitted_at) VALUES(?,?,?)',
                         (order_id, cid, None))

    def meta(self, fill_id):
        return dict(self.con.execute('SELECT * FROM fill_meta WHERE fill_id=?', (fill_id,)).fetchone() or {})

    def alloc(self, fill_id):
        return {r['strategy']: (r['frac'], r['qty'], r['status'])
                for r in self.con.execute('SELECT * FROM fill_alloc WHERE fill_id=? ORDER BY strategy', (fill_id,))}


class MigrationV3(unittest.TestCase):
    """v3 is additive: a v2 ledger.sqlite opens, upgrades in place (now to v4) and keeps every row. v4 adds
    ``fills.account``, so v2/v3 code's positional inserts are refused, never half-written (test_ledger_accounts)."""

    V2 = '''CREATE TABLE fills(id TEXT PRIMARY KEY, venue TEXT, symbol TEXT, side TEXT, qty REAL,
                price REAL, fee REAL, at TEXT, order_id TEXT, tag TEXT);
            CREATE INDEX fills_at ON fills(at);
            CREATE TABLE order_tags(order_id TEXT PRIMARY KEY, tag TEXT);
            CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
            INSERT INTO meta VALUES('version', '2');'''
    ROWS = [('a1', 'alpaca', 'SPY', 'buy', 21.0, 767.0, 0.0, '2026-09-25T13:30:00Z', 'oa1', 'strategy'),
            ('a2', 'alpaca', 'BTC/USD', 'buy', 0.0099750, 84000.0, 2.1, '2026-09-26T00:10:05Z', 'oa2', 'probe'),
            ('k1', 'kalshi', 'KXFED-26OCT-H25', 'buy', 10.0, 0.53, 0.18, '2026-09-26T12:00:03Z', 'ko1', 'probe')]

    def test_a_v2_ledger_upgrades_in_place_without_losing_a_row(self):
        with tempfile.TemporaryDirectory() as d, patch.object(ledger, 'DB', Path(d) / 'ledger.sqlite'):
            con = sqlite3.connect(ledger.DB)
            con.executescript(self.V2)
            con.executemany('INSERT INTO fills VALUES(?,?,?,?,?,?,?,?,?,?)', self.ROWS)
            con.executemany('INSERT INTO order_tags VALUES(?,?)', [('oa1', 'strategy'), ('oa2', 'probe')])
            con.commit()
            con.close()
            for _ in range(2):  # the upgrade, then a plain reopen: idempotent
                con = ledger._db()
                self.assertEqual([tuple(r) for r in con.execute(f'SELECT {ledger.FILL_COLS} FROM fills f ORDER BY id')],
                                 [(*r[:7], ledger.utc_stamp(r[7]), *r[8:]) for r in self.ROWS])  # v7: only the time's form
                self.assertEqual([tuple(r) for r in con.execute('SELECT * FROM order_tags ORDER BY order_id')],
                                 [('oa1', 'strategy'), ('oa2', 'probe')])
                self.assertEqual(con.execute("SELECT value FROM meta WHERE key='version'").fetchone()[0], str(ledger.SCHEMA))
                self.assertEqual(dict(con.execute('SELECT id, account FROM fills').fetchall()),
                                 {'a1': 'alpaca:strategy', 'a2': 'alpaca:strategy', 'k1': 'kalshi:demo'})
                tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                self.assertTrue({'fill_meta', 'fill_alloc', 'order_meta', 'settlements'} <= tables, tables)
                con.close()
            # v2's order_tags writes still fit; its fills writes are refused (v4 added a column), never half-written
            con = sqlite3.connect(ledger.DB)
            with self.assertRaises(sqlite3.OperationalError):
                con.execute('INSERT INTO fills VALUES(?,?,?,?,?,?,?,?,?,?)', ('a3', 'alpaca', 'QQQ', 'buy', 1, 500, 0, NEW, 'oa3', 'other'))
            con.execute('INSERT OR REPLACE INTO order_tags VALUES(?,?)', ('oa3', 'other'))
            con.commit()
            con.close()
            con = ledger._db()
            self.assertEqual(con.execute('SELECT COUNT(*) FROM fills').fetchone()[0], 3)
            con.close()


class SchemaOnce(unittest.TestCase):
    """#1797 item 6: the schema work runs once per file and schema in a process, never on every open; a file replaced
    or recreated at the same path, or altered by another writer, is checked again."""

    def test_a_reopen_skips_the_schema_work_and_a_new_file_gets_it_again(self):
        with tempfile.TemporaryDirectory() as d, patch.object(ledger, 'DB', Path(d) / 'ledger.sqlite'):
            with patch.object(ledger, '_migrate', wraps=ledger._migrate) as migrate:
                ledger._db().close()
                ledger._db().close()
                self.assertEqual(migrate.call_count, 1)
                con = sqlite3.connect(ledger.DB)  # another writer's DDL bumps schema_version: checked again
                con.execute('CREATE TABLE other(x)')
                con.commit()
                con.close()
                ledger._db().close()
                self.assertEqual(migrate.call_count, 2)
            os.remove(ledger.DB)
            con = sqlite3.connect(ledger.DB)  # a v2 file at the same path upgrades, as on a first open
            con.executescript(MigrationV3.V2)
            con.executemany('INSERT INTO fills VALUES(?,?,?,?,?,?,?,?,?,?)', MigrationV3.ROWS)
            con.commit()
            con.close()
            con = ledger._db()
            self.assertEqual(con.execute("SELECT value FROM meta WHERE key='version'").fetchone()[0], str(ledger.SCHEMA))
            self.assertEqual(dict(con.execute('SELECT id, account FROM fills').fetchall()),
                             {'a1': 'alpaca:strategy', 'a2': 'alpaca:strategy', 'k1': 'kalshi:demo'})
            con.close()


class SplitAttribution(_Ledger):
    """Alpaca fills joined to the immutable split records ``lab.trading.live`` writes (``fill_splits.jsonl``, #375/#378)."""

    def test_a_fill_takes_its_orders_split_by_order_id(self):
        self.split('lab-r1-SPY', 'o-spy', 'SPY', 'buy', {'etf-sma-trend': 0.8, 'etf-tsmom-ls': 0.2})
        self.split('lab-r1-0000-BTCUSD', 'o-btc', 'BTC/USD', 'sell', {'crypto-trend': 0.9, 'crypto-trend-basket': -0.3},
                   path='crypto_session', kind='crypto')
        self.fill('f1', 'SPY', 'buy', 10, 600, NEW, 'o-spy')
        self.fill('f2', 'BTCUSD', 'sell', 0.5, 84000, NEW, 'o-btc')
        counts = ledger.attribute(self.con)
        self.assertEqual(counts['split'], 2)
        self.assertEqual(self.alloc('f1'), {'etf-sma-trend': (0.8, 8.0, 'split'), 'etf-tsmom-ls': (0.2, 2.0, 'split')})
        m = self.meta('f1')
        self.assertEqual((m['attribution_status'], m['split_cid'], m['split_order_id'], m['split_path']),
                         ('split', 'lab-r1-SPY', 'o-spy', 'equity_session'))
        self.assertAlmostEqual(m['unattributed_frac'], 0.0)
        self.assertIn('order id', m['attribution_basis'])
        # a sell: the qty is each sleeve's signed position change; the crossed sleeve bought; 40% belongs to no sleeve
        got = self.alloc('f2')
        self.assertAlmostEqual(got['crypto-trend'][1], -0.45)
        self.assertAlmostEqual(got['crypto-trend-basket'][1], 0.15)
        self.assertAlmostEqual(self.meta('f2')['unattributed_frac'], 0.4)
        self.assertEqual(self.meta('f2')['effect'], 'close')

    def test_a_timed_out_submission_joins_by_client_id_and_a_refused_duplicate_never_does(self):
        import urllib.error
        self.split('lab-r2-QQQ', None, 'QQQ', 'buy', {'etf-sma-trend': 1.0}, error=TimeoutError('timed out'))
        self.split('lab-r2-QQQ', None, 'QQQ', 'buy', {'etf-tsmom-ls': 1.0},
                   error=urllib.error.HTTPError('https://x', 422, 'Unprocessable Entity', {}, None))
        self.fill('f1', 'QQQ', 'buy', 3, 500, NEW, 'o-qqq')
        ledger.attribute(self.con)  # no client id known yet and no way to look it up
        self.assertEqual(self.meta('f1')['attribution_status'], 'unattributed')
        calls = []
        lookup = lambda oid: calls.append(oid) or {'client_order_id': 'lab-r2-QQQ', 'submitted_at': NEW}
        ledger.attribute(self.con, lookup=lookup)
        self.assertEqual(calls, ['o-qqq'])
        self.assertEqual(self.alloc('f1'), {'etf-sma-trend': (1.0, 3.0, 'split')})
        self.assertIn('client order id', self.meta('f1')['attribution_basis'])
        self.assertEqual(self.meta('f1')['client_order_id'], 'lab-r2-QQQ')
        ledger.attribute(self.con, lookup=lookup)
        self.assertEqual(calls, ['o-qqq'])  # final: never looked up again

    def test_an_empty_or_mismatched_split_record_attributes_nothing(self):
        self.split('lab-r3-SPY', 'o-empty', 'SPY', 'buy', {}, inputs_error='split: RuntimeError: boom')
        self.split('lab-r3-TLT', 'o-other', 'TLT', 'buy', {'etf-sma-trend': 1.0})
        self.fill('f1', 'SPY', 'buy', 1, 600, NEW, 'o-empty')
        self.fill('f2', 'IEF', 'buy', 1, 90, NEW, 'o-other')  # the record is for another symbol
        ledger.attribute(self.con)
        for fid, why in (('f1', 'empty'), ('f2', 'does not match')):
            m = self.meta(fid)
            self.assertEqual(m['attribution_status'], 'unattributed')
            self.assertIn(why, m['attribution_basis'])
            self.assertEqual(self.alloc(fid), {})
            self.assertAlmostEqual(m['unattributed_frac'], 1.0)

    def test_a_record_that_arrives_later_attributes_the_fill_and_then_the_split_is_final(self):
        self.fill('f1', 'SPY', 'buy', 10, 600, NEW, 'o-late')
        ledger.attribute(self.con)
        self.assertIn('no split record', self.meta('f1')['attribution_basis'])
        self.split('lab-r4-SPY', 'o-late', 'SPY', 'buy', {'etf-sma-trend': 1.0})  # the outbox flushed after the sync
        ledger.attribute(self.con)
        self.assertEqual(self.alloc('f1'), {'etf-sma-trend': (1.0, 10.0, 'split')})
        (self.dir / 'fill_splits.jsonl').unlink()
        ledger.attribute(self.con)
        self.assertEqual(self.alloc('f1'), {'etf-sma-trend': (1.0, 10.0, 'split')})


class InferredAttribution(_Ledger):
    """Fills from before split records existed take the owner the fill record named when it recorded the fill,
    labelled ``inferred``; nothing is ever attributed from today's ownership."""

    def test_a_pre_split_opening_fill_is_inferred_only_from_a_single_post_trade_holder(self):
        cases = [  # (fill id, symbol, side, fill-record owner, when it was recorded: default 5 s after the fill)
            ('f1', 'BTCUSD', 'buy', 'crypto-trend', None),                       # spot crypto only opens: the one holder bought
            ('f2', 'TLT', 'sell_short', 'etf-tsmom-ls', None),                   # a short sale only opens
            ('f3', 'BTCUSD', 'buy', 'crypto-trend+crypto-trend-basket', None),   # one of two holders may not have traded
            ('f4', 'SPY', 'buy', 'etf-sma-trend', None),                         # an equity buy may cover another's short
            ('f5', 'BTCUSD', 'buy', 'strategy', None),                           # names no sleeve
            ('f6', 'BTCUSD', 'buy', 'crypto-trend', '2026-09-26T21:59:00Z'),     # read two hours after the fill
        ]
        for fid, sym, side, alpha, recorded_at in cases:
            self.fill(fid, sym, side, 2, 100, OLD)
            self.order('o' + fid, f'lab-r-{fid}')
            self.recorded(fid, alpha, recorded_at=recorded_at)
        self.fill('f7', 'BTCUSD', 'buy', 2, 100, OLD)  # its order's client id is not known (no lookup yet)
        self.recorded('f7', 'crypto-trend')
        counts = ledger.attribute(self.con)
        self.assertEqual((counts['inferred'], counts['unattributed']), (2, 5))
        self.assertEqual(self.alloc('f1'), {'crypto-trend': (1.0, 2.0, 'inferred')})
        self.assertEqual(self.alloc('f2'), {'etf-tsmom-ls': (1.0, -2.0, 'inferred')})
        self.assertIn('fill record', self.meta('f1')['attribution_basis'])
        for fid, why in (('f3', 'several post-trade holders'), ('f4', 'may cover a short'), ('f5', 'names no sleeve'),
                         ('f6', 'too late'), ('f7', 'not known yet')):
            m = self.meta(fid)
            self.assertEqual((m['attribution_status'], self.alloc(fid)), ('unattributed', {}), fid)
            self.assertIn(why, m['attribution_basis'], fid)
        ledger.attribute(self.con, lookup=lambda oid: {'client_order_id': 'lab-r-f7', 'submitted_at': OLD})
        self.assertEqual(self.alloc('f7'), {'crypto-trend': (1.0, 2.0, 'inferred')})  # examined again once the id is known

    def test_an_exit_while_another_sleeve_holds_is_never_given_to_the_holder(self):
        """QA511-A1: etf-sma-trend sells SPY while etf-tsmom-ls keeps holding it; the fill record, read after the session
        saved its targets, names etf-tsmom-ls. The sale is not etf-tsmom-ls's."""
        self.fill('f1', 'SPY', 'sell', 10, 600, OLD)
        self.order('of1', 'lab-r-f1-SPY')
        self.recorded('f1', 'etf-tsmom-ls')
        self.fill('f2', 'BTCUSD', 'sell', 0.1, 84000, OLD)
        self.order('of2', 'lab-r-f2-BTCUSD')
        self.recorded('f2', 'crypto-trend-basket')
        counts = ledger.attribute(self.con)
        self.assertEqual((counts['inferred'], counts['unattributed']), (0, 2))
        for fid in ('f1', 'f2'):
            self.assertEqual(self.alloc(fid), {})
            self.assertIn('post-trade holders, not the seller', self.meta(fid)['attribution_basis'])

    def test_a_pre_split_stop_takes_its_sleeve_from_its_client_id_only_when_one_sleeve_fits(self):
        names = frozenset({'crypto-trend', 'crypto-trend-basket', 'etf-tsmom', 'etf-tsmom-ls', 'ai-ideas'})
        cases = [('f1', 'BTCUSD', 'lab-stop-202609261400-crypto-trend-BTCUSD', None),  # crypto-trend or -basket?
                 ('f2', 'TLT', 'lab-stop-202609261400-etf-tsmom-ls-TLT', 'etf-tsmom-ls'),
                 ('f3', 'NVDA', 'lab-stop-202609261400-ai-ideas-NVDA', 'ai-ideas'),
                 ('f4', 'SPY', 'lab-stop-202609261400-retired-SPY', None)]
        for fid, sym, cid, _ in cases:
            self.fill(fid, sym, 'sell', 1, 100, OLD)
            self.order('o' + fid, cid)
            self.recorded(fid, 'crypto-trend-basket')  # what the fill record's prefix match said: never used for a stop
        with patch.object(ledger, '_sleeve_names', return_value=names):
            ledger.attribute(self.con)
        for fid, _, cid, sleeve in cases:
            got = self.alloc(fid)
            self.assertEqual(got, {sleeve: (1.0, -1.0, 'inferred')} if sleeve else {}, fid)
        self.assertIn('may be any of 2 sleeves (crypto-trend, crypto-trend-basket)', self.meta('f1')['attribution_basis'])
        self.assertIn("names no known sleeve ('retired')", self.meta('f4')['attribution_basis'])
        self.assertTrue({'ai-ideas', 'etf-sma-trend', 'crypto-trend-basket'} <= ledger._sleeve_names())  # the real list

    def test_a_sleeve_born_after_a_stop_cannot_have_placed_it(self):
        """#655: a later experiment sharing a live sleeve's 12 characters must not make that sleeve's old stops
        ambiguous; two sleeves that both existed at the stop stay ambiguous (crypto-trend / -basket)."""
        utc = timezone.utc
        names = frozenset({'etf-tsmom-ls', 'etf-tsmom-ls-presample-replication', 'crypto-trend', 'crypto-trend-basket',
                           'ai-ideas'})
        births = {'etf-tsmom-ls': datetime(2026, 9, 25, 12, 52, tzinfo=utc),
                  'etf-tsmom-ls-presample-replication': datetime(2026, 10, 7, 17, 22, tzinfo=utc),
                  'crypto-trend': datetime(2026, 9, 25, 6, 58, tzinfo=utc),
                  'crypto-trend-basket': datetime(2026, 9, 25, 8, 38, tzinfo=utc)}
        cases = {'lab-stop-202609261400-etf-tsmom-ls-TLT': ('etf-tsmom-ls', ''),          # the replication is younger
                 'lab-stop-202610081400-etf-tsmom-ls-TLT': (None, 'may be any of 2 sleeves'),  # both exist by then
                 'lab-stop-202609261400-crypto-trend-BTCUSD': (None, 'may be any of 2 sleeves'),
                 'lab-stop-202609241400-crypto-trend-BTCUSD': (None, 'may be any of 2 sleeves'),  # none born yet: as before
                 'lab-stop-notastamp-etf-tsmom-ls-TLT': (None, 'may be any of 2 sleeves')}  # no time: no narrowing
        with patch.object(ledger, '_sleeve_names', return_value=names), \
                patch.object(ledger, '_sleeve_births', return_value=births):
            for cid, (sleeve, why) in cases.items():
                got = ledger._stop_sleeve(cid)
                self.assertEqual(got[0], sleeve, cid)
                self.assertTrue(got[1].startswith(why), (cid, got))
        with patch.object(ledger, '_sleeve_names', return_value=names), \
                patch.object(ledger, '_sleeve_births', return_value={}):        # no trial file: the old rule
            self.assertEqual(ledger._stop_sleeve('lab-stop-202609261400-etf-tsmom-ls-TLT')[0], None)
        real = ledger._sleeve_births()  # the committed ledger: every live sleeve was born before its first stop
        self.assertLess(real['etf-tsmom-ls'], datetime(2026, 9, 26, tzinfo=utc))

    def test_unreadable_birth_evidence_never_drops_a_sleeve(self):
        """#666 review: a sleeve whose earliest row has an unreadable time keeps an unknown birth (a later valid row
        must not stand in for it), and a row that names no experiment turns date narrowing off for the read."""
        import tempfile
        names = frozenset({'sleeve-alpha-one', 'sleeve-alpha-two'})   # same first 12 characters: 'sleeve-alpha'
        stop = 'lab-stop-202609261400-sleeve-alpha-SPY'

        def births_from(rows):
            with tempfile.TemporaryDirectory() as d:
                path = Path(d) / 'trials.jsonl'
                path.write_text(''.join(r + '\n' for r in rows))
                with patch.object(ledger, '_TRIALS', path), patch.object(ledger, '_BIRTHS', (None, None)), \
                        patch.object(ledger, '_sleeve_names', return_value=names):
                    return ledger._sleeve_births(), ledger._stop_sleeve(stop)

        early_a = json.dumps({'experiment': 'sleeve-alpha-one', 'at': '2026-09-25T00:00:00+00:00'})
        late_b = json.dumps({'experiment': 'sleeve-alpha-two', 'at': '2026-10-01T00:00:00+00:00'})
        bad_b = json.dumps({'experiment': 'sleeve-alpha-two', 'at': 'not a time'})
        births, got = births_from([early_a, late_b])                       # B's birth known and later: A only
        self.assertEqual(got[0], 'sleeve-alpha-one')
        births, got = births_from([early_a, bad_b, late_b])                # B's earliest row unreadable: unknown
        self.assertNotIn('sleeve-alpha-two', births)
        self.assertEqual(got[0], None)
        self.assertIn('may be any of 2 sleeves', got[1])
        for junk in ('{not json', json.dumps({'at': '2026-09-01T00:00:00+00:00'}), json.dumps({'experiment': 7})):
            births, got = births_from([early_a, junk, late_b])            # unassignable row: no narrowing at all
            self.assertIsNone(births, junk)
            self.assertEqual(got[0], None, junk)
        births, got = births_from([early_a, '', '   ', late_b])            # blank lines are not evidence
        self.assertEqual(got[0], 'sleeve-alpha-one')

    def test_a_fill_after_split_records_began_is_never_inferred(self):
        self.fill('f1', 'SPY', 'sell', 2, 600, NEW)
        self.recorded('f1', 'etf-sma-trend')  # an owner exists, but a sent order must have its own split record
        ledger.attribute(self.con)
        self.assertEqual((self.meta('f1')['attribution_status'], self.alloc('f1')), ('unattributed', {}))

    def test_probe_fills_are_direct_and_other_fills_stay_unattributed(self):
        self.fill('p1', 'SPY', 'buy', 1, 600, NEW, tag='probe')
        self.fill('x1', 'SPY', 'buy', 1, 600, NEW, tag='other')
        self.con.execute("INSERT INTO order_tags VALUES('ox1', 'other')")
        ledger.attribute(self.con)
        self.assertEqual(self.alloc('p1'), {'probe': (1.0, 1.0, 'direct')})
        self.assertEqual((self.meta('x1')['attribution_status'], self.alloc('x1')), ('unattributed', {}))

    def test_a_fill_whose_order_lookup_failed_at_sync_is_retagged(self):
        self.split('lab-r5-SPY', 'o-miss', 'SPY', 'buy', {'etf-sma-trend': 1.0})
        self.fill('f1', 'SPY', 'buy', 4, 600, NEW, 'o-miss', tag='other')  # _tag returned 'other' and cached nothing
        ledger.attribute(self.con, lookup=lambda oid: {'client_order_id': 'lab-r5-SPY', 'submitted_at': NEW})
        self.assertEqual(self.con.execute("SELECT tag FROM fills WHERE id='f1'").fetchone()[0], 'strategy')
        self.assertEqual(self.alloc('f1'), {'etf-sma-trend': (1.0, 4.0, 'split')})


class FakeAlpaca:
    """The Alpaca reads ``ledger.sync`` makes: FILL activities (each list served once), other activity types (none) and
    ``GET /v2/orders/{id}``, which times out while ``fail`` lasts."""
    configured = True

    def __init__(self, orders):
        self.orders, self.activities, self.fail = orders, [], 0

    def get(self, path):
        if path.startswith('/v2/account/activities'):
            out, self.activities = (self.activities, []) if 'FILL' in path else ([], self.activities)
            return out
        if path.startswith('/v2/orders/'):
            if self.fail > 0:
                self.fail -= 1
                raise TimeoutError('timed out')
            return self.orders[path.rsplit('/', 1)[1]]
        raise AssertionError(path)


class StaleOtherInSync(_Ledger):
    """#520 (from #511/#515 N3): ``_tag`` leaves a fill ``other`` and caches nothing when its order lookup fails. When a
    later fill of the same order is looked up and cached, the next ``attribute`` re-tags the first one from that row."""

    def sync(self, api):
        with patch('lab.trading.live.Alpaca', return_value=api), \
                patch('lab.predmarkets.kalshi_account.Kalshi', return_value=SimpleNamespace(configured=False)):
            return ledger.sync()

    def activity(self, id_, at):
        return {'id': id_, 'order_id': 'o-x', 'symbol': 'QQQ', 'side': 'buy', 'qty': '2', 'price': '500', 'transaction_time': at}

    def state(self):
        return {r['id']: (r['tag'], r['attribution_status']) for r in self.con.execute(
            'SELECT f.id, f.tag, m.attribution_status FROM fills f LEFT JOIN fill_meta m ON m.fill_id = f.id')}

    def test_fill_one_lookup_fails_fill_two_succeeds_and_both_end_attributed(self):
        self.split('lab-r9-QQQ', 'o-x', 'QQQ', 'buy', {'etf-sma-trend': 1.0})
        api = FakeAlpaca({'o-x': {'client_order_id': 'lab-r9-QQQ', 'submitted_at': NEW}})
        api.activities, api.fail = [self.activity('F1', NEW)], 2  # _tag's lookup and attribute's lookup both time out
        self.sync(api)
        self.assertEqual(self.state(), {'F1': ('other', 'unattributed')})  # provisional: nothing was cached
        api.activities = [self.activity('F2', '2026-09-28T19:59:05Z')]  # fill 2 of the same order: its lookup succeeds
        self.sync(api)
        self.assertEqual(self.state(), {'F1': ('strategy', 'split'), 'F2': ('strategy', 'split')})
        self.assertEqual(self.alloc('F1'), {'etf-sma-trend': (1.0, 2.0, 'split')})
        self.assertEqual([t['tag'] for t in ledger.match(self.con)['open']], ['strategy', 'strategy'])  # one book
        self.sync(api)  # final: a later pass changes nothing
        self.assertEqual(self.state(), {'F1': ('strategy', 'split'), 'F2': ('strategy', 'split')})

    def test_a_cached_other_never_retags_and_a_probe_row_is_honoured(self):
        self.fill('x1', 'SPY', 'buy', 1, 600, NEW, 'o-y', tag='other')
        self.con.execute("INSERT INTO order_tags VALUES('o-y', 'other')")  # looked up: not the bot's order
        self.fill('p1', 'SPY', 'buy', 1, 600, NEW, 'o-p', tag='other')
        self.con.execute("INSERT INTO order_tags VALUES('o-p', 'probe')")  # a later fill found it in probes.jsonl
        calls = []
        ledger.attribute(self.con, lookup=lambda oid: calls.append(oid))
        self.assertEqual(calls, [])  # a cached row needs no lookup
        self.assertEqual(self.state(), {'x1': ('other', 'unattributed'), 'p1': ('probe', 'direct')})


class FakeKalshi:
    """The demo API's two reads the ledger makes. ``settlements`` is one page; ``pages`` several, page i answering
    ``cursor=c<i>`` with ``cursor: c<i+1>`` (the last one ``''``). A request whose path or cursor is in ``fail`` raises."""
    configured = True

    def __init__(self, fills=(), settlements=(), pages=None, fail=()):
        pages = [list(settlements)] if pages is None else pages
        self.pages = {'/portfolio/fills': [{'fills': list(fills), 'cursor': ''}],
                      '/portfolio/settlements': [{'settlements': list(rows), 'cursor': f'c{i + 1}' if i + 1 < len(pages) else ''}
                                                 for i, rows in enumerate(pages)]}
        self.fail, self.paths = set(fail), []

    def get(self, path):
        self.paths.append(path)
        base, _, query = path.partition('?')
        cursor = urllib.parse.parse_qs(query).get('cursor', ['c0'])[0]
        if base in self.fail or cursor in self.fail:
            raise OSError('demo API unreachable')
        return copy.deepcopy(self.pages[base][int(cursor[1:])])

    def settlement_reads(self):
        return [urllib.parse.parse_qs(p.partition('?')[2]) for p in self.paths if p.startswith('/portfolio/settlements')]


def settled(ticker, result, at, yes=0, no=0):
    return {'ticker': ticker, 'market_result': result, 'yes_count': yes, 'no_count': no, 'fee_cost': '0.0000', 'settled_time': at}


def epoch(ts):
    return str(int(datetime.fromisoformat(ts.replace('Z', '+00:00')).timestamp()))


def kfill(fid, ticker, book_side, count, price, order_id, at='2026-09-26T12:00:03Z', fee='0.10'):
    return {'fill_id': fid, 'ticker': ticker, 'book_side': book_side, 'count_fp': str(count), 'yes_price_dollars': str(price),
            'fee_cost': fee, 'created_time': at, 'order_id': order_id}


class KalshiTags(_Ledger):
    """Kalshi demo fills are tagged by what sent the order (the scanner, the AI forecast), no longer all ``probe``."""

    def setUp(self):
        super().setUp()
        from lab.predmarkets import kalshi_trader
        con = sqlite3.connect(self.dir / 'scanners.sqlite')
        kalshi_trader.schema(con)
        con.execute('CREATE TABLE signals(id TEXT PRIMARY KEY, scanner TEXT, meta TEXT)')
        con.execute("INSERT INTO signals VALUES('sig-2', 'ai_forecast', ?)", (json.dumps({'forecast_id': 'analyst-7'}),))
        rows = [('entry', 'sig-1', 'cross_venue', 'KXFED', 'ko1'), ('entry', 'sig-2', 'ai_forecast', 'KXCPI', 'ko2'),
                ('entry', 'sig-3', 'asset_fair', 'KXWTI', 'ko3'), ('entry', 'sig-4', 'ai_forecast', 'KXWTI', 'ko4'),
                ('exit', None, 'asset_fair,ai_forecast', 'KXWTI', 'ko5')]
        con.executemany("INSERT INTO demo_orders(kind, signal_id, at, scanner, ticker, order_id, status, filled) "
                        "VALUES(?, ?, '2026-09-26T12:00:00+00:00', ?, ?, ?, 'filled', 1)", rows)
        con.commit()
        con.close()

    def test_sync_tags_each_fill_by_its_scanner_and_probes_stay_probes(self):
        k = FakeKalshi([kfill('k1', 'KXFED', 'bid', 10, 0.53, 'ko1'), kfill('k2', 'KXCPI', 'ask', 5, 0.40, 'ko2'),
                        kfill('k3', 'KXUFC', 'bid', 1, 0.69, 'kp1'), kfill('k4', 'KXUFC', 'bid', 1, 0.69, 'k-manual')])
        with patch.object(ledger, '_probe_orders', return_value={'kp1'}), patch('lab.predmarkets.kalshi_account.Kalshi', return_value=k):
            self.assertEqual(ledger.sync_kalshi(self.con), 4)
            tags = dict(self.con.execute("SELECT id, tag FROM fills WHERE venue='kalshi'").fetchall())
            self.assertEqual(tags, {'k1': 'cross_venue', 'k2': 'ai_forecast', 'k3': 'probe', 'k4': 'other'})
            ledger.attribute(self.con)
        self.assertEqual({f: self.meta(f)['attribution_status'] for f in tags},
                         {'k1': 'direct', 'k2': 'direct', 'k3': 'direct', 'k4': 'unattributed'})
        self.assertEqual(self.meta('k2')['source'], 'ai_forecast:analyst')  # who wrote the forecast
        self.assertEqual(self.alloc('k2'), {'ai_forecast': (1.0, -5.0, 'direct')})  # bought NO: short YES in YES units
        self.assertEqual((self.meta('k1')['effect'], self.meta('k2')['effect']), ('open', 'open'))
        self.assertTrue(all(p.startswith('/portfolio/fills') for p in k.paths), k.paths)  # read-only

    def test_a_demo_orders_decision_price_and_a_recorded_joint_split_reach_fill_meta_and_fill_alloc(self):
        """#529 item 5: the decision price the demo order recorded is the fill's ``split_ref_price``; a joint exit whose
        record carries its per-scanner split gets one ``inferred`` row per scanner (the stored owner ``a,b`` kept), and
        one whose record the owner cannot vouch for stays as before."""
        con = sqlite3.connect(self.dir / 'scanners.sqlite')
        con.execute("UPDATE demo_orders SET decision_price=0.52 WHERE order_id='ko1'")
        con.execute("UPDATE demo_orders SET decision_price=0.56, split=? WHERE order_id='ko5'",
                    (json.dumps({'asset_fair': 0.6, 'ai_forecast': 0.4}),))
        con.execute("INSERT INTO demo_orders(kind, signal_id, at, scanner, ticker, order_id, status, filled, split) VALUES"
                    "('exit', NULL, '2026-09-26T14:00:00+00:00', 'asset_fair,ai_forecast', 'KXWTI', 'ko6', 'filled', 1, ?)",
                    (json.dumps({'asset_fair': 0.6, 'other': 0.4}),))
        con.commit()
        con.close()
        k = FakeKalshi([kfill('k1', 'KXFED', 'bid', 10, 0.53, 'ko1'), kfill('k3', 'KXWTI', 'bid', 3, 0.40, 'ko3'),
                        kfill('k5', 'KXWTI', 'ask', 5, 0.55, 'ko5', '2026-09-26T13:00:00Z'),
                        kfill('k6', 'KXWTI', 'ask', 1, 0.57, 'ko6', '2026-09-26T14:00:00Z')])
        with patch.object(ledger, '_probe_orders', return_value=set()), patch('lab.predmarkets.kalshi_account.Kalshi', return_value=k):
            self.assertEqual(ledger.sync_kalshi(self.con), 4)
            ledger.attribute(self.con)
            before = ledger.match(self.con)
            ledger.attribute(self.con)  # final: a second pass changes nothing
        self.assertEqual([self.meta(f)['split_ref_price'] for f in ('k1', 'k3', 'k5', 'k6')], [0.52, None, 0.56, None])
        self.assertEqual(self.alloc('k5'), {'ai_forecast': (0.4, -2.0, 'inferred'), 'asset_fair': (0.6, -3.0, 'inferred')})
        m = self.meta('k5')
        self.assertEqual((m['attribution_status'], m['effect'], m['unattributed_frac'], m['source']),
                         ('inferred', 'close', 0.0, 'asset_fair,ai_forecast'))
        self.assertEqual(m['attribution_basis'], "demo_orders (exit) sold for asset_fair,ai_forecast; the per-scanner split is "
                         "the exit record's own convention (demo_orders split: pro rata by each scanner's open contracts at "
                         'send time), not a fill fact')
        self.assertEqual(self.alloc('k6'), {'asset_fair,ai_forecast': (1.0, -1.0, 'direct')})  # names an owner the order does not
        self.assertEqual(self.meta('k6')['attribution_basis'], 'demo_orders (exit)')
        self.assertEqual(dict(self.con.execute("SELECT id, tag FROM fills WHERE id IN ('k5', 'k6')").fetchall()),
                         {'k5': 'asset_fair,ai_forecast', 'k6': 'asset_fair,ai_forecast'})  # the stored form
        self.assertEqual(ledger.match(self.con), before)
        # match's own view (unchanged): the joint sale closes the named scanners' lots oldest first, the rest is unmatched
        self.assertEqual([(o['tag'], o['qty']) for o in before['unmatched']], [('asset_fair,ai_forecast', 2.0), ('asset_fair,ai_forecast', 1.0)])

    def test_fills_already_tagged_probe_are_retagged_in_place(self):
        self.fill('k1', 'KXFED', 'buy', 10, 0.53, '2026-09-26T12:00:03Z', 'ko1', tag='probe', venue='kalshi')
        self.fill('k2', 'KXUFC', 'buy', 1, 0.69, '2026-09-25T07:54:49Z', 'kp1', tag='probe', venue='kalshi')
        with patch.object(ledger, '_probe_orders', return_value={'kp1'}):
            ledger.attribute(self.con)
        self.assertEqual(dict(self.con.execute("SELECT id, tag FROM fills").fetchall()), {'k1': 'cross_venue', 'k2': 'probe'})
        self.assertEqual(self.con.execute('SELECT COUNT(*) FROM fills').fetchone()[0], 2)

    def test_a_redeploy_after_a_rollback_restores_the_scanner_tags(self):
        """MIG-1: the documented rollback runs ``UPDATE fills SET tag='probe' WHERE venue='kalshi'`` (v2's single Kalshi
        book); v3 again later must not leave those ``direct`` fills in the probe book."""
        self.fill('k1', 'KXFED', 'buy', 10, 0.53, '2026-09-26T12:00:03Z', 'ko1', tag='probe', venue='kalshi')
        ledger.attribute(self.con)
        self.con.execute("UPDATE fills SET tag='probe' WHERE venue='kalshi'")  # the rollback
        self.fill('k2', 'KXFED', 'buy', 5, 0.54, '2026-09-26T13:00:00Z', 'ko1', tag='probe', venue='kalshi')  # v2 synced it
        ledger.attribute(self.con)  # the redeploy's first pass
        self.assertEqual(dict(self.con.execute("SELECT id, tag FROM fills").fetchall()), {'k1': 'cross_venue', 'k2': 'cross_venue'})
        m = ledger.match(self.con)
        self.assertEqual(([(o['tag'], o['qty']) for o in m['open']], m['unmatched']), ([('cross_venue', 10), ('cross_venue', 5)], []))

    def test_an_exit_sold_for_two_scanners_closes_both_scanners_lots(self):
        self.fill('k1', 'KXWTI', 'buy', 3, 0.40, '2026-09-26T12:00:00Z', 'ko3', tag='probe', venue='kalshi', fee=0.03)
        self.fill('k2', 'KXWTI', 'buy', 2, 0.42, '2026-09-26T12:05:00Z', 'ko4', tag='probe', venue='kalshi', fee=0.02)
        self.fill('k3', 'KXWTI', 'sell', 5, 0.55, '2026-09-26T13:00:00Z', 'ko5', tag='probe', venue='kalshi', fee=0.05)
        ledger.attribute(self.con)
        m = ledger.match(self.con)
        self.assertEqual([(t['tag'], t['qty'], t['exit_fill']) for t in m['closed']], [('asset_fair', 3, 'k3'), ('ai_forecast', 2, 'k3')])
        self.assertEqual((m['open'], m['unmatched']), ([], []))
        self.assertAlmostEqual(sum(t['pnl'] for t in m['closed']), 3 * 0.15 + 2 * 0.13 - 0.10)


class EndlessKalshi:
    """A demo fills read that never ends: ``stuck``, the same full page and cursor every time (the cursor serves a fixed
    point); otherwise a new page of new fills and a new cursor every time. Past ``LIMIT`` reads it fails the test, so a
    read with no guard fails here instead of hanging the suite."""
    configured = True
    LIMIT = 50

    def __init__(self, stuck):
        self.stuck, self.paths = stuck, []

    def get(self, path):
        self.paths.append(path)
        n = len(self.paths)
        if n > self.LIMIT:
            raise AssertionError(f'the fills read did not stop after {self.LIMIT} pages')
        page = 0 if self.stuck else n
        return {'fills': [kfill(f'e{page}-{i}', 'KXFED', 'bid', 1, 0.5, f'o{page}-{i}') for i in range(200)],
                'cursor': f'c{page + 1}'}


class KalshiPaging(_Ledger):
    """#3497: ``sync_kalshi`` paged with ``while True`` and stopped only on an empty cursor or page, the hazard #3492
    fixed for Alpaca: a cursor serving the same page forever held the ledger job."""

    def test_a_cursor_serving_the_same_page_ends_the_read_and_sync_reports_kalshi_incomplete(self):
        k, logged = EndlessKalshi(stuck=True), []
        with patch.object(ledger, '_probe_orders', return_value=set()), patch.object(ledger, 'observe'), \
                patch('lab.predmarkets.kalshi_account.Kalshi', return_value=k), \
                patch('lab.core.activity.log', lambda kind, msg, **kw: logged.append((kind, kw))), \
                patch.dict(ledger._STALL_REPEATS, clear=True):
            with self.assertRaises(ledger.PagingIncomplete) as err:
                ledger.sync_kalshi(self.con)
            self.assertEqual((err.exception.what, err.exception.reason, err.exception.pages, len(k.paths)),
                             ('Kalshi demo fills', 'cursor_fixed_point', 2, 2))
            self.assertEqual(self.con.execute("SELECT COUNT(*) FROM fills WHERE venue='kalshi'").fetchone()[0], 200)
            self.con.commit()  # ledger.sync opens its own connection
            with patch('lab.trading.live.Alpaca', return_value=SimpleNamespace(configured=False)), \
                    patch.object(ledger, 'sync_alpaca_fees', return_value={}), patch.object(ledger, 'sync_bybit_spot', return_value=0):
                out = ledger.sync()
        self.assertTrue(out['kalshi'].startswith('error: PagingIncomplete: Kalshi demo fills: cursor_fixed_point after 2'), out['kalshi'])
        self.assertEqual([(kind, kw['reason']) for kind, kw in logged][:1], [('error', 'cursor_fixed_point')])

    def test_a_read_still_paging_at_the_page_bound_is_incomplete(self):
        k = EndlessKalshi(stuck=False)
        with patch.object(ledger, 'SYNC_MAX_PAGES', 3), patch.object(ledger, '_probe_orders', return_value=set()), \
                patch.object(ledger, 'observe'), patch('lab.predmarkets.kalshi_account.Kalshi', return_value=k), \
                patch('lab.core.activity.log'), patch.dict(ledger._STALL_REPEATS, clear=True), \
                self.assertRaises(ledger.PagingIncomplete) as err:
            ledger.sync_kalshi(self.con)
        self.assertEqual((err.exception.reason, err.exception.pages, len(k.paths)), ('page_bound_exhausted', 3, 3))


class KalshiSettlements(_Ledger):
    """Held Kalshi demo bets close at settlement (``/portfolio/settlements``, read-only, synthetic payloads)."""

    def bets(self):
        self.fill('k1', 'KXFED', 'buy', 10, 0.40, '2026-09-26T12:00:00Z', tag='cross_venue', venue='kalshi', fee=0.17)
        self.fill('k2', 'KXCPI', 'sell', 4, 0.70, '2026-09-26T12:01:00Z', tag='ai_forecast', venue='kalshi', fee=0.09)  # bought NO

    def test_settled_markets_close_the_held_bets_once(self):
        self.bets()
        k = FakeKalshi(settlements=[
            {'ticker': 'KXFED', 'market_result': 'yes', 'yes_count_fp': '10.00', 'no_count_fp': '0.00', 'revenue': 1000,
             'fee_cost': '0.0000', 'settled_time': '2026-09-27T18:00:00Z'},
            {'ticker': 'KXCPI', 'market_result': 'yes', 'yes_count': 0, 'no_count': 4, 'revenue': 0,
             'fee_cost': '0.0000', 'settled_time': '2026-09-27T18:05:00Z'}])
        self.assertEqual(ledger.sync_kalshi_settlements(self.con, k), {'read': 2, 'new': 2, 'skipped': 0, 'closed': 2, 'pages': 1, 'done': True})
        self.assertEqual(ledger.sync_kalshi_settlements(self.con, k),  # a settlement is stored and closes once
                         {'read': 2, 'new': 0, 'skipped': 0, 'closed': 0, 'pages': 1, 'done': True})
        self.assertTrue(all(p.startswith('/portfolio/settlements?') for p in k.paths), k.paths)
        # the first sweep starts at the ledger START; the next re-reads only the day before the newest one stored
        self.assertEqual([q['min_ts'] for q in k.settlement_reads()], [[epoch(ledger.START)], [epoch('2026-09-26T18:05:00Z')]])
        m = ledger.match(self.con)
        self.assertEqual(m['open'], [])
        by = {t['symbol']: t for t in m['closed']}
        self.assertEqual({t['exit'] for t in m['closed']}, {'settlement'})
        self.assertEqual((by['KXFED']['exit_price'], by['KXFED']['direction'], by['KXFED']['tag']), (1.0, 'long', 'cross_venue'))
        self.assertAlmostEqual(by['KXFED']['pnl'], 6.0 - 0.17)  # YES bought at 40c paid $1
        self.assertAlmostEqual(by['KXCPI']['pnl'], -1.2 - 0.09)  # NO bought at 30c lost
        self.assertEqual(by['KXCPI']['result'], 'yes')

    def test_the_settlement_fee_is_reported_never_charged_so_pnl_equals_the_cash(self):
        """QA511-A2: Kalshi charges no settlement fee; ``fee_cost`` ("Total fees paid") restates the fills' fees."""
        self.fill('k1', 'KXFED', 'buy', 10, 0.40, '2026-09-26T12:00:00Z', tag='cross_venue', venue='kalshi', fee=0.17)
        self.fill('k2', 'KXFED', 'sell', 4, 0.55, '2026-09-26T15:00:00Z', tag='cross_venue', venue='kalshi', fee=0.07)
        k = FakeKalshi(settlements=[{'ticker': 'KXFED', 'market_result': 'yes', 'yes_count': 6, 'no_count': 0,
                                     'revenue': 600, 'fee_cost': '0.2400', 'settled_time': '2026-09-27T18:00:00Z'}])
        ledger.sync_kalshi_settlements(self.con, k)
        m = ledger.match(self.con)
        cash = -10 * 0.40 - 0.17 + 4 * 0.55 - 0.07 + 6 * 1.00  # what the account paid and received
        self.assertAlmostEqual(sum(t['pnl'] for t in m['closed']), cash, places=12)
        self.assertAlmostEqual(sum(t['fees'] for t in m['closed']), 0.24, places=12)  # the fills' fees, once
        (settle,) = [t for t in m['closed'] if t['exit'] == 'settlement']
        self.assertAlmostEqual(settle['settlement_fee_reported'], 0.24)  # all 6 settled contracts: the whole report
        self.assertAlmostEqual(settle['fees'], 6 * 0.017)  # only its entry fill's share
        self.assertEqual(self.con.execute("SELECT fee_reported FROM settlements").fetchone()[0], 0.24)

    def test_a_settlement_beyond_the_ledgers_holding_is_an_unmatched_pre_ledger_close(self):
        self.bets()
        self.con.execute("INSERT INTO settlements(venue, ticker, settled_at, result, yes_value, yes_count, no_count, fee_reported) "
                         "VALUES('kalshi', 'KXFED', '2026-09-27T18:00:00Z', 'no', 0.0, 12, 0, 0)")
        m = ledger.match(self.con)
        self.assertAlmostEqual([t for t in m['closed'] if t['symbol'] == 'KXFED'][0]['pnl'], -4.0 - 0.17)
        (u,) = m['unmatched']
        self.assertEqual((u['symbol'], u['qty'], u['attribution'], u['exit']), ('KXFED', 2.0, 'pre_ledger', 'settlement'))

    def test_void_closes_at_cost_and_an_unknown_or_early_result_closes_nothing(self):
        self.bets()
        k = FakeKalshi(settlements=[
            {'ticker': 'KXFED', 'market_result': 'void', 'yes_count': 10, 'no_count': 0, 'fee_cost': '0', 'settled_time': '2026-09-27T18:00:00Z'},
            {'ticker': 'KXCPI', 'market_result': '', 'yes_count': 0, 'no_count': 4, 'settled_time': '2026-09-27T18:00:00Z'},
            {'ticker': 'KXOLD', 'market_result': 'yes', 'yes_count': 1, 'no_count': 0, 'settled_time': '2026-09-20T18:00:00Z'}])
        self.assertEqual({k: v for k, v in ledger.sync_kalshi_settlements(self.con, k).items() if k in ('new', 'skipped')},
                         {'new': 1, 'skipped': 2})
        m = ledger.match(self.con)
        (t,) = m['closed']
        self.assertEqual((t['symbol'], t['exit_price'], t['gross']), ('KXFED', 0.40, 0.0))
        self.assertEqual([(o['symbol'], o['qty']) for o in m['open']], [('KXCPI', -4)])


class SettlementsInSync(_Ledger):
    """``sync`` (the scheduled 5-minute ledger job) reads Kalshi demo settlements after the fills, in its own guard, and
    reports them under ``settlements`` as a dict: the ledger job and the fill alert add up top-level numbers as fills."""

    BET = [kfill('k1', 'KXFED', 'bid', 10, 0.40, 'ko1', at='2026-09-26T12:00:00Z')]
    FED = settled('KXFED', 'yes', '2026-09-27T18:00:00Z', yes=10)

    def setUp(self):
        super().setUp()
        p = patch('lab.trading.live.Alpaca', return_value=SimpleNamespace(configured=False))
        p.start()
        self.addCleanup(p.stop)

    def sync(self, k):
        with patch('lab.predmarkets.kalshi_account.Kalshi', return_value=k):
            return ledger.sync()

    def test_sync_reads_settlements_and_reports_them_under_their_own_key(self):
        k = FakeKalshi(self.BET, [self.FED])
        out = self.sync(k)
        self.assertEqual((out['alpaca'], out['kalshi']), (0, 1))
        self.assertEqual(out['settlements'], {'read': 1, 'new': 1, 'skipped': 0, 'closed': 1, 'pages': 1, 'done': True})
        self.assertIsInstance(out['attribution_totals'], dict)
        self.assertEqual(sum(v for v in out.values() if isinstance(v, int)), 1)  # the one fill, nothing else
        self.assertEqual([p.split('?')[0] for p in k.paths], ['/portfolio/fills', '/portfolio/settlements'])  # reads only
        m = ledger.match(self.con)
        self.assertEqual(([(t['symbol'], t['exit'], t['qty']) for t in m['closed']], m['open']), ([('KXFED', 'settlement', 10.0)], []))

    def test_a_second_pass_closes_nothing_twice_and_costs_one_request(self):
        k = FakeKalshi(self.BET, [self.FED])
        self.sync(k)
        k.paths.clear()
        out = self.sync(k)
        self.assertEqual(out['settlements'], {'read': 1, 'new': 0, 'skipped': 0, 'closed': 0, 'pages': 1, 'done': True})
        (q,) = k.settlement_reads()  # one request, from the day before the newest stored settlement
        self.assertEqual(q['min_ts'], [epoch('2026-09-26T18:00:00Z')])
        self.assertEqual(len(ledger.match(self.con)['closed']), 1)
        self.assertEqual(self.con.execute('SELECT COUNT(*) FROM settlements').fetchone()[0], 1)

    def test_a_backlog_is_read_in_bounded_pages_and_resumed_on_the_next_pass(self):
        pages = [[settled('KXA', 'no', '2026-09-26T10:00:00Z', yes=1)], [settled('KXB', 'no', '2026-09-27T10:00:00Z', yes=1)],
                 [settled('KXC', 'no', '2026-09-26T20:00:00Z', yes=1)]]
        k = FakeKalshi(pages=pages)
        with patch.object(ledger, 'SETTLEMENT_PAGES', 2):
            first = ledger.sync_kalshi_settlements(self.con, k)
            self.assertEqual(first, {'read': 2, 'new': 2, 'skipped': 0, 'closed': 0, 'pages': 2, 'done': False})
            self.assertIsNone(ledger._meta(self.con, ledger.SETTLE_SINCE))  # the stored cursor waits for the sweep's end
            second = ledger.sync_kalshi_settlements(self.con, k)
        self.assertEqual(second, {'read': 1, 'new': 1, 'skipped': 0, 'closed': 0, 'pages': 1, 'done': True})
        reads = k.settlement_reads()
        self.assertEqual([q.get('cursor') for q in reads], [None, ['c1'], ['c2']])  # resumed where it stopped
        self.assertEqual({q['min_ts'][0] for q in reads}, {epoch(ledger.START)})  # one sweep, one lower bound
        self.assertEqual(ledger._meta(self.con, ledger.SETTLE_SINCE), '2026-09-27T10:00:00.000000Z')  # stored form (v7)
        self.assertIsNone(ledger._meta(self.con, ledger.SETTLE_RESUME))

    def test_a_failed_settlement_read_never_blocks_the_fill_sync_and_stores_nothing(self):
        k = FakeKalshi(self.BET, pages=[[self.FED], [settled('KXCPI', 'no', '2026-09-27T19:00:00Z', no=4)]], fail={'c1'})
        out = self.sync(k)  # the second page fails, after the first page's row was inserted
        self.assertEqual(out['kalshi'], 1)
        self.assertEqual({k: out['settlements'][k] for k in ('error', 'failures')}, {'error': 'OSError: demo API unreachable', 'failures': 1})
        self.assertEqual(out['settlements']['failing_since'], out['settlements']['failed_at'])
        self.assertEqual(out['attribution_totals']['direct'] + out['attribution_totals']['unattributed'], 1)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM fills").fetchone()[0], 1)
        self.assertEqual(self.con.execute('SELECT COUNT(*) FROM settlements').fetchone()[0], 0)  # rolled back
        self.assertEqual((ledger._meta(self.con, ledger.SETTLE_SINCE), ledger._meta(self.con, ledger.SETTLE_RESUME)), (None, None))
        k.fail.clear()
        out = self.sync(k)  # the next pass reads the same sweep again from the start
        self.assertEqual(out['settlements'], {'read': 2, 'new': 2, 'skipped': 0, 'closed': 1, 'pages': 2, 'done': True})
        self.assertEqual(out['kalshi'], 0)

    def test_a_refused_resume_cursor_is_dropped_after_three_failed_passes_and_the_failure_is_served(self):
        self.con.execute('INSERT INTO meta VALUES(?, ?)', (ledger.SETTLE_RESUME, json.dumps(
            {'min_ts': int(epoch(ledger.START)), 'cursor': 'bad', 'newest': ledger.START})))
        self.con.commit()
        k = FakeKalshi(self.BET, [self.FED], fail={'bad'})  # the API refuses the saved cursor every time
        outs = [self.sync(k)['settlements'] for _ in range(3)]
        self.assertEqual([o['failures'] for o in outs], [1, 2, 3])
        self.assertEqual(len({o['failing_since'] for o in outs}), 1)  # one failure episode, counted
        self.assertTrue(outs[2].get('resume_dropped'))
        health = ledger.summary()['settlements_health']
        self.assertEqual((health['error'], health['failures'], health['ok_at']), ('OSError: demo API unreachable', 3, None))
        self.assertIsInstance(health['age_s'], int)
        out = self.sync(k)  # a fresh sweep from the stored cursor: read, and the failure is cleared
        self.assertEqual(out['settlements'], {'read': 1, 'new': 1, 'skipped': 0, 'closed': 1, 'pages': 1, 'done': True})
        health = ledger.summary()['settlements_health']
        self.assertEqual((health['error'], health['ok_at'] is not None), (None, True))

    def test_a_settlement_whose_time_is_not_iso_is_skipped_and_never_becomes_the_cursor(self):
        k = FakeKalshi(self.BET, [settled('KXCPI', 'no', 'pending', no=4), self.FED])
        out = self.sync(k)
        self.assertEqual((out['settlements']['new'], out['settlements']['skipped']), (1, 1))
        self.assertEqual(ledger._meta(self.con, ledger.SETTLE_SINCE), '2026-09-27T18:00:00.000000Z')
        self.con.execute('INSERT OR REPLACE INTO meta VALUES(?, ?)', (ledger.SETTLE_SINCE, 'pending'))  # an older file
        self.con.commit()
        k.paths.clear()
        out = self.sync(k)  # restarts from START instead of failing on every pass
        self.assertEqual((out['settlements']['new'], out['settlements']['skipped']), (0, 1))
        self.assertEqual(k.settlement_reads()[0]['min_ts'], [epoch(ledger.START)])

    def test_a_page_without_a_settlements_list_is_an_incomplete_read_and_moves_no_cursor(self):
        # the demo API returns empty reads (#3547): a keyless page mid-backlog was taken as the end, and the stored
        # cursor jumped past the pages not read yet
        for bad in ({'cursor': ''}, {'settlements': None, 'cursor': ''}, {'settlements': 'x'}, None):
            with self.subTest(page=bad):
                self.con.execute('DELETE FROM meta')
                self.con.commit()
                k = FakeKalshi(pages=[[self.FED], [settled('KXCPI', 'no', '2026-09-26T19:00:00Z', no=4)]])
                k.pages['/portfolio/settlements'][1] = bad
                with self.assertRaises(ledger.PagingIncomplete) as err:
                    ledger.sync_kalshi_settlements(self.con, k)
                self.con.rollback()  # as ``sync`` does on an error
                self.assertEqual((err.exception.what, err.exception.reason, err.exception.pages),
                                 ('Kalshi demo settlements', 'page_malformed', 2))
                self.assertIsNone(ledger._meta(self.con, ledger.SETTLE_SINCE))
                self.assertIsNone(ledger._meta(self.con, ledger.SETTLE_RESUME))
        k = FakeKalshi(self.BET, pages=[[self.FED], []])
        k.pages['/portfolio/settlements'][1] = {'cursor': ''}
        out = self.sync(k)  # in the scheduled pass: rolled back, recorded as the settlements error
        self.assertIn('page_malformed', out['settlements']['error'])
        self.assertEqual(self.con.execute('SELECT COUNT(*) FROM settlements').fetchone()[0], 0)
        self.assertIsNone(ledger._meta(self.con, ledger.SETTLE_SINCE))
        k = FakeKalshi(pages=[[]])  # a real empty answer is still the end
        self.assertTrue(ledger.sync_kalshi_settlements(self.con, k)['done'])

    def test_the_ledger_job_and_the_fill_alert_count_fills_only(self):
        """The two consumers of ``sync()``'s result: ``terminal/scheduler.py``'s ledger job (logs "Recorded N new fills"
        with the result as data) and ``ops/jobs/alerts.py``'s ``ledger_fill_events`` (adds up that data's numbers)."""
        from lab.core import activity
        from ops.jobs import alerts
        with patch.dict(os.environ, {'LAB_LIVE_DIR': os.environ.get('LAB_LIVE_DIR', str(self.dir)),
                                     'LAB_CACHE': os.environ.get('LAB_CACHE', str(self.dir))}):
            sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'terminal'))
            try:
                import scheduler
            finally:
                sys.path.remove(sys.path[0])
        k = FakeKalshi(self.BET, [self.FED])
        with patch.object(activity, 'log') as log, patch('lab.predmarkets.kalshi_account.Kalshi', return_value=k):
            job = scheduler.ledger_job()
            again = scheduler.ledger_job()  # settlements and attribution only: no new fill, nothing logged
        self.assertEqual(job['sync']['settlements']['closed'], 1)
        self.assertEqual(again['sync']['kalshi'], 0)
        (call,) = log.call_args_list
        self.assertEqual(call.args, ('ledger', 'Recorded 1 new fills'))
        event = {'at': '2026-09-28T18:00:00+00:00', 'kind': 'ledger', 'message': call.args[1], 'data': call.kwargs}
        self.assertEqual(alerts.ledger_fill_events([event], None), [(alerts.when(event['at']), 1)])


class PhantomLots(_Ledger):
    """A close with no open lot (a position from before the ledger START) is an unmatched close, never a new lot."""

    def test_a_sell_with_no_open_long_is_an_unmatched_close_not_a_short(self):
        self.fill('f1', 'SPY', 'sell', 5, 600, '2026-09-25T20:00:00Z')
        m = ledger.match(self.con)
        self.assertEqual((m['closed'], m['open']), ([], []))
        (u,) = m['unmatched']
        self.assertEqual((u['kind'], u['symbol'], u['qty'], u['direction'], u['attribution'], u['exit_fill']),
                         ('unmatched_close', 'SPY', 5, 'long', 'pre_ledger', 'f1'))
        self.assertEqual(ledger.round_trips(self.con), ([], []))

    def test_a_later_buy_opens_a_long_instead_of_covering_a_phantom_short(self):
        self.fill('f1', 'SPY', 'sell', 5, 600, '2026-09-25T20:00:00Z')
        self.fill('f2', 'SPY', 'buy', 5, 610, '2026-09-26T20:00:00Z')
        closed, open_lots = ledger.round_trips(self.con)
        self.assertEqual(closed, [])
        self.assertEqual([(o['qty'], o['price']) for o in open_lots], [(5, 610)])

    def test_a_sell_larger_than_the_open_long_closes_it_and_the_rest_is_unmatched(self):
        self.fill('f1', 'SPY', 'buy', 10, 590, '2026-09-25T14:00:00Z')
        self.fill('f2', 'SPY', 'sell', 15, 600, '2026-09-25T20:00:00Z')
        m = ledger.match(self.con)
        self.assertEqual([(t['qty'], t['pnl'], t['entry_fill'], t['exit_fill']) for t in m['closed']], [(10, 100, 'f1', 'f2')])
        self.assertEqual(([u['qty'] for u in m['unmatched']], m['open']), ([5], []))

    def test_a_short_sale_still_opens_a_short(self):
        self.fill('f1', 'TLT', 'sell_short', 3, 90, '2026-09-25T20:00:00Z')
        self.fill('f2', 'TLT', 'buy', 3, 88, '2026-09-26T20:00:00Z')
        m = ledger.match(self.con)
        self.assertEqual([(t['direction'], t['qty'], t['pnl']) for t in m['closed']], [('short', 3, 6)])
        self.assertEqual((m['open'], m['unmatched']), ([], []))

    def test_a_buy_that_covered_a_pre_ledger_short_is_found_at_the_next_short_sale(self):
        """QA511-A3: the account was short TLT before START; the buy covered it, then a new short was sold."""
        self.fill('f1', 'TLT', 'buy', 5, 100, '2026-09-25T14:00:00Z')
        self.fill('f2', 'TLT', 'sell_short', 3, 110, '2026-09-26T14:00:00Z')  # Alpaca: the account was not long
        self.fill('f3', 'TLT', 'buy', 3, 90, '2026-09-27T14:00:00Z')
        m = ledger.match(self.con)
        self.assertEqual([(t['direction'], t['qty'], t['pnl'], t['entry_fill']) for t in m['closed']], [('short', 3, 60, 'f2')])
        (u,) = m['unmatched']
        self.assertEqual((u['direction'], u['qty'], u['exit_fill'], u['exit_price'], u['attribution']), ('short', 5, 'f1', 100, 'pre_ledger'))
        self.assertIn('sell_short', u['reason'])
        self.assertEqual(m['open'], [])

    def test_a_probe_round_trip_while_the_strategy_is_short_still_matches(self):
        self.fill('f1', 'SPY', 'sell_short', 10, 600, '2026-09-25T14:00:00Z')
        self.fill('p1', 'SPY', 'buy', 1, 601, '2026-09-25T15:00:00Z', tag='probe')
        self.fill('p2', 'SPY', 'sell_short', 1, 601.5, '2026-09-25T15:00:02Z', tag='probe')  # the account is short: sell_short
        m = ledger.match(self.con)
        self.assertEqual([(t['tag'], t['qty'], t['pnl']) for t in m['closed']], [('probe', 1, 0.5)])
        self.assertEqual(([(o['tag'], o['qty']) for o in m['open']], m['unmatched']), ([('strategy', -10)], []))

    def test_summary_serves_unmatched_closes_and_attribution_counts(self):
        self.fill('f1', 'SPY', 'sell', 5, 600, '2026-09-25T20:00:00Z')
        ledger.attribute(self.con)
        self.con.commit()
        s = ledger.summary()
        self.assertEqual(([u['qty'] for u in s['unmatched_closes']], s['unmatched_total'], s['open']), ([5], 1, []))
        self.assertEqual(s['attribution'], {'split': 0, 'inferred': 0, 'direct': 0, 'unattributed': 1})



# ------------------------------------------------------------------ critique round 4: stop owners, fills since a NAV point

STOP_CID = 'lab-stop-202610081521-crypto-trend-ETHUSD'  # crypto-trend's ETH minute stop, 2026-10-08 15:21 UTC
STOP_AT = '2026-10-08T15:21:24.893992Z'


class StopOwners(_Ledger):
    """Rank 15: the ledger credited crypto-trend's ETH minute stop to crypto-trend-basket, the only sleeve holding ETH
    after it (``alpaca_alpha``'s prefix match against the post-trade holders). A stop's owner is its split record's,
    else the one sleeve its client id can name, else 'unattributed'; never the post-trade holder."""

    OWNERS = {'ETHUSD': ['crypto-trend-basket']}  # who holds ETH after the stop
    RECORD = {'path': 'intraday_stop', 'symbol': 'ETH/USD', 'side': 'sell', 'split': {'crypto-trend': 1.0}}

    def test_a_stop_takes_its_split_records_sleeve_and_never_the_post_trade_holder(self):
        self.assertEqual(ledger.alpaca_alpha(STOP_CID, 'ETH/USD', self.OWNERS, self.RECORD), 'crypto-trend')
        self.assertEqual(ledger.alpaca_alpha(STOP_CID, 'ETH/USD', self.OWNERS), 'unattributed')  # was 'crypto-trend-basket'
        alpha, why = ledger.stop_alpha(STOP_CID)
        self.assertEqual(alpha, 'unattributed')
        self.assertTrue(why.startswith('no split record, and the stop client id may be any of '), why)  # every experiment
        self.assertTrue({'crypto-trend', 'crypto-trend-basket'} <= set(why.partition('(')[2].rstrip(')').split(', ')), why)  # 'crypto-trend'
        # a record of another path, or naming no single sleeve, does not decide; the client id rule still can
        for rec in ({**self.RECORD, 'path': 'crypto_session'}, {**self.RECORD, 'split': {}},
                    {**self.RECORD, 'split': {'crypto-trend': 0.5, 'crypto-trend-basket': 0.5}}):
            self.assertEqual(ledger.alpaca_alpha(STOP_CID, 'ETH/USD', self.OWNERS, rec), 'unattributed', rec)
        # a client id only one sleeve fits names it (#655's births rule), whoever holds the symbol afterwards
        self.assertEqual(ledger.alpaca_alpha('lab-stop-202609261400-etf-tsmom-ls-TLT', 'TLT', {'TLT': ['etf-sma-trend']}), 'etf-tsmom-ls')
        self.assertEqual(ledger.stop_alpha('lab-stop-202609261400-etf-tsmom-ls-TLT', {})[1],
                         'its client id names the sleeve (lab-stop-202609261400-etf-tsmom-ls-TLT)')
        # the other client ids are as before
        self.assertEqual(ledger.alpaca_alpha('lab-2026-10-08-crypto-0010-ETHUSD', 'ETH/USD', {'ETHUSD': ['b', 'a']}), 'a+b')
        self.assertEqual(ledger.alpaca_alpha('lab-rec-1-ETHUSD', 'ETH/USD', self.OWNERS), 'reconcile')
        self.assertEqual(ledger.alpaca_alpha('probe-crypto-1-buy', 'ETH/USD', self.OWNERS), 'probe')
        self.assertIsNone(ledger.alpaca_alpha('manual', 'ETH/USD', self.OWNERS))
        self.assertIn('unattributed', ledger.NOT_SLEEVES)  # never read as a sleeve by the pre-split inference

    def test_the_fill_record_reads_the_stops_split_record(self):
        self.split(STOP_CID, 'o-stop', 'ETH/USD', 'sell', {'crypto-trend': 1.0}, path='intraday_stop', kind='crypto')
        api = FakeAlpaca({'o-stop': {'client_order_id': STOP_CID, 'submitted_at': STOP_AT}})
        with patch('lab.trading.live._journal', return_value={'sleeves': {'crypto-trend-basket': {'notional': {'ETH/USD': 640.77}}}}):
            self.assertEqual(ledger._alpaca_meta(api, 'o-stop', 'ETH/USD')(),
                             {'alpha': 'crypto-trend', 'alpha_basis': 'its split record (intraday_stop)', 'order_ts': STOP_AT})
            api.orders['o-late'] = {'client_order_id': STOP_CID.replace('1521', '1522'), 'submitted_at': STOP_AT}
            late = ledger._alpaca_meta(api, 'o-late', 'ETH/USD')()
            self.assertEqual(late['alpha'], 'unattributed')  # no record yet
            # review of #747, finding 3: the reason travels with the label
            self.assertTrue(late['alpha_basis'].startswith('no split record, and the stop client id may be any of '), late)
            api.orders['o-sess'] = {'client_order_id': 'lab-2026-10-08-crypto-0010-ETHUSD', 'submitted_at': STOP_AT}
            self.assertEqual(ledger._alpaca_meta(api, 'o-sess', 'ETH/USD')(), {'alpha': 'crypto-trend-basket', 'order_ts': STOP_AT})

    def recorded_alpha(self, fill_id, basis=False):
        from lab.marketdata import fills as record
        con = record.connect(self.dir / 'fill_quality.sqlite')
        try:
            row = con.execute("SELECT alpha, alpha_basis FROM fills WHERE fill_id=?", (fill_id,)).fetchone()
            return tuple(row) if basis else row[0]
        finally:
            con.close()

    def test_recorded_stop_fills_relabel_on_the_next_pass(self):
        self.split(STOP_CID, 'o-stop', 'ETH/USD', 'sell', {'crypto-trend': 1.0}, path='intraday_stop', kind='crypto')
        self.fill('s1', 'ETH/USD', 'sell', 1.887818844, 2486.07, STOP_AT, 'o-stop')
        self.order('o-stop', STOP_CID)
        self.recorded('s1', 'crypto-trend-basket', at=STOP_AT[:19] + 'Z')  # what the old prefix match stored
        self.fill('s2', 'BTCUSD', 'sell', 0.1, 84000, OLD, 'o-old')  # a pre-split stop no single sleeve fits
        self.order('o-old', 'lab-stop-202609261400-crypto-trend-BTCUSD')
        self.recorded('s2', 'crypto-trend')
        self.fill('n1', 'ETH/USD', 'buy', 0.07, 2570.5, NEW, 'o-sess')  # a session order: its owner is not a stop's
        self.order('o-sess', 'lab-2026-10-08-crypto-0010-ETHUSD')
        self.recorded('n1', 'crypto-trend-basket')
        self.con.commit()
        with patch('lab.trading.live.Alpaca', return_value=SimpleNamespace(configured=False)), \
                patch('lab.predmarkets.kalshi_account.Kalshi', return_value=SimpleNamespace(configured=False)):
            out = ledger.sync()
        self.assertEqual(out['stop_alphas'], {'stops': 2, 'relabelled': 2, 'unattributed': 1})
        self.assertEqual(sum(v for v in out.values() if isinstance(v, int)), 0)  # a dict: never counted as new fills
        self.assertEqual((self.recorded_alpha('s1'), self.recorded_alpha('s2'), self.recorded_alpha('n1')),
                         ('crypto-trend', 'unattributed', 'crypto-trend-basket'))
        # review of #747, finding 3: each stop's reason is kept next to its label, and served with the fill row
        self.assertEqual(self.recorded_alpha('s1', basis=True), ('crypto-trend', 'its split record (intraday_stop)'))
        alpha, why = self.recorded_alpha('s2', basis=True)
        self.assertEqual(alpha, 'unattributed')
        self.assertTrue(why.startswith('no split record, and the stop client id may be any of '), why)
        self.assertIsNone(self.recorded_alpha('n1', basis=True)[1])  # a session order's owner is not a stop's
        from lab.marketdata import execution
        served = {r['id']: r for r in execution.fill_fields([{'venue': 'alpaca', 'id': i} for i in ('s1', 's2', 'n1')],
                                                            db=self.dir / 'fill_quality.sqlite')}
        self.assertEqual((served['s2']['alpha'], served['s2']['alpha_basis']), ('unattributed', why))
        self.assertEqual(served['s1']['alpha_basis'], 'its split record (intraday_stop)')
        self.assertIsNone(served['n1']['alpha_basis'])
        self.assertEqual(self.alloc('s1'), {'crypto-trend': (1.0, -1.887818844, 'split')})  # the ledger's own attribution
        self.assertEqual(ledger.relabel_stops(self.con), {'stops': 2, 'relabelled': 0, 'unattributed': 1})  # settled
        (self.dir / 'fill_quality.sqlite').unlink()
        self.assertEqual(ledger.relabel_stops(self.con), {'stops': 2, 'relabelled': 0, 'unattributed': 1})
        self.assertFalse((self.dir / 'fill_quality.sqlite').exists())  # never created by the relabel


class SleeveFills(_Ledger):
    """The strategy account's fills since a sleeve's NAV point with their splits (``lab.desk.alphas``' realized part and
    executed stops, critique round 4)."""

    SINCE = '2026-10-08T00:10:24.387538+00:00'

    def test_fills_since_a_time_carry_their_split(self):
        self.split(STOP_CID, 'o-stop', 'ETH/USD', 'sell', {'crypto-trend': 1.0}, path='intraday_stop', kind='crypto')
        self.split('lab-2026-10-08-crypto-0010-BTCUSD', 'o-sess', 'BTC/USD', 'sell', {'crypto-trend': 0.9, 'crypto-trend-basket': -0.3},
                   path='crypto_session', kind='crypto')
        self.fill('f0', 'ETH/USD', 'sell', 1, 2600, '2026-10-08T00:10:24.1Z', 'o-early')  # before the NAV point, same second
        self.fill('f1', 'BTC/USD', 'sell', 0.5, 83000, '2026-10-08T00:11:07.565016Z', 'o-sess')
        self.fill('f2', 'ETH/USD', 'sell', 1.887818844, 2486.07, STOP_AT, 'o-stop', fee=11.733124)
        self.fill('p1', 'SPY', 'buy', 1, 774.67, '2026-10-08T15:31:05.916947Z', 'o-probe', tag='probe')
        self.fill('k1', 'KXFED', 'buy', 1, 0.5, '2026-10-08T16:00:00Z', 'k-o', venue='kalshi')  # another venue
        ledger.attribute(self.con)
        self.con.commit()
        rows = ledger.sleeve_fills(self.SINCE)
        self.assertEqual([r['id'] for r in rows], ['f1', 'f2', 'p1'])
        f1, f2, p1 = rows
        self.assertEqual((f1['status'], f1['path'], f1['sleeves']), ('split', 'crypto_session', {'crypto-trend': 0.9, 'crypto-trend-basket': -0.3}))
        self.assertEqual({k: f2[k] for k in ('symbol', 'side', 'qty', 'price', 'fee', 'at', 'order_id', 'status', 'path', 'sleeves',
                                             'client_order_id', 'bot')},
                         {'symbol': 'ETH/USD', 'side': 'sell', 'qty': 1.887818844, 'price': 2486.07, 'fee': 11.733124, 'at': STOP_AT,
                          'order_id': 'o-stop', 'status': 'split', 'path': 'intraday_stop', 'sleeves': {'crypto-trend': 1.0},
                          'client_order_id': STOP_CID, 'bot': True})
        self.assertEqual((p1['status'], p1['sleeves'], p1['bot']), ('direct', {}, False))  # a probe's: no sleeve
        self.assertEqual(set(f1), {'id', 'order_id', 'symbol', 'side', 'qty', 'price', 'fee', 'at', 'status', 'path', 'sleeves',
                                   'client_order_id', 'bot', 'split_empty'})
        self.assertEqual([r['split_empty'] for r in rows], [False, False, False])

    def test_a_split_record_with_an_empty_split_is_served_as_final(self):
        """#760 (review of #747): a fill whose split record was joined and gives no sleeve a part is no sleeve's for good
        (``lab.accounting.fill_nav`` books a ``{}`` split to none), unlike one whose record is missing or does not match it."""
        self.split('lab-2026-10-08-crypto-0010-XRPUSD', 'o-empty', 'XRP/USD', 'buy', {}, path='crypto_session', kind='crypto',
                   inputs_error='price: KeyError: XRP/USD')
        self.split('lab-2026-10-08-crypto-0010-SOLUSD', 'o-other', 'BTC/USD', 'buy', {'crypto-trend-basket': 1.0},
                   path='crypto_session', kind='crypto')
        self.fill('e1', 'XRP/USD', 'buy', 4, 2.5, '2026-10-08T00:11:00Z', 'o-empty')
        self.fill('m1', 'SOL/USD', 'buy', 1, 150, '2026-10-08T00:11:01Z', 'o-other')  # the record is for another symbol
        self.fill('n1', 'ETH/USD', 'buy', 1, 2500, '2026-10-08T00:11:02Z', 'o-none')  # no record for this order
        ledger.attribute(self.con)
        self.con.commit()
        rows = {r['id']: r for r in ledger.sleeve_fills(self.SINCE)}
        self.assertEqual({i: (r['status'], r['path'], r['sleeves'], r['split_empty']) for i, r in rows.items()},
                         {'e1': ('unattributed', 'crypto_session', {}, True), 'm1': ('unattributed', 'crypto_session', {}, False),
                          'n1': ('unattributed', None, {}, False)})
        self.assertIn(ledger.EMPTY_SPLIT, self.meta('e1')['attribution_basis'])

    def test_a_fill_not_attributed_yet_says_whose_order_it_may_be(self):
        """Review of #747, finding 1: before ``attribute`` reaches a fill (or while its split record is unread) its
        sleeves are ``{}``; its client id and ``bot`` let lab.desk.alphas tell 'not a sleeve's' from 'not known yet'."""
        self.fill('s1', 'ETH/USD', 'sell', 1.887818844, 2486.07, STOP_AT, 'o-stop')  # synced; attribute has not run
        self.order('o-stop', STOP_CID)  # the sync's order lookup stored its client id
        self.con.execute("INSERT INTO order_tags VALUES('o-stop', 'strategy')")
        self.fill('x1', 'ETH/USD', 'buy', 1, 2500, '2026-10-08T16:00:00Z', 'o-x', tag='other')  # its lookup failed: provisional
        self.fill('m1', 'ETH/USD', 'buy', 1, 2500, '2026-10-08T16:01:00Z', 'o-m', tag='other')  # looked up: not the bot's
        self.con.execute("INSERT INTO order_tags VALUES('o-m', 'other')")
        self.con.commit()
        rows = {r['id']: r for r in ledger.sleeve_fills(self.SINCE)}
        self.assertEqual({k: rows['s1'][k] for k in ('status', 'sleeves', 'client_order_id', 'bot')},
                         {'status': None, 'sleeves': {}, 'client_order_id': STOP_CID, 'bot': True})
        self.assertEqual((rows['x1']['bot'], rows['x1']['client_order_id']), (None, None))
        self.assertEqual(rows['m1']['bot'], False)
        ledger.attribute(self.con)  # no split record: unattributed, re-examined on every pass
        self.con.commit()
        s1 = {r['id']: r for r in ledger.sleeve_fills(self.SINCE)}['s1']
        self.assertEqual((s1['status'], s1['sleeves'], s1['client_order_id'], s1['bot']), ('unattributed', {}, STOP_CID, True))

    def test_an_unread_ledger_is_none_never_empty(self):
        self.assertEqual(ledger.sleeve_fills(self.SINCE), [])  # read, nothing since
        self.assertIsNone(ledger.sleeve_fills('not a time'))
        self.assertIsNone(ledger.sleeve_fills(self.SINCE, path=self.dir / 'missing.sqlite'))
        self.assertFalse((self.dir / 'missing.sqlite').exists())  # read-only: never created
        self.fill('f1', 'SPY', 'buy', 1, 600, '2026-10-08T12:00:00Z')
        self.con.commit()
        self.assertEqual([(r['id'], r['status'], r['sleeves']) for r in ledger.sleeve_fills(self.SINCE)], [('f1', None, {})])  # not attributed yet


if __name__ == '__main__':
    unittest.main()


# ------------------------------------------------------------------ critique round 4, rank 21: the stop id's full sleeve name

FULL_STOP_CID = 'lab-stop-20261008T1521Z-crypto-trend-ETHUSD'  # the same stop as STOP_CID, as lab.trading.live.stop_client_id sends it


class StopClientIdForms(_Ledger):
    """Rank 21: a minute stop's client id names the full sleeve (``lab-stop-{YYYYmmddTHHMMZ}-{sleeve}-{SYM}``), so it
    names crypto-trend's ETH stop without a split record; the 12-character form sent before is read with its own rules."""

    NAMES = frozenset({'etf-tsmom-ls', 'etf-tsmom-ls-presample-replication', 'crypto-trend', 'crypto-trend-basket', 'ai-ideas'})
    BIRTHS = {'etf-tsmom-ls': datetime(2026, 9, 25, 12, 52, tzinfo=timezone.utc),
              'etf-tsmom-ls-presample-replication': datetime(2026, 10, 7, 17, 22, tzinfo=timezone.utc),
              'crypto-trend': datetime(2026, 9, 25, 6, 58, tzinfo=timezone.utc),
              'crypto-trend-basket': datetime(2026, 9, 25, 8, 38, tzinfo=timezone.utc)}

    def test_the_full_name_names_its_sleeve_and_the_12_character_form_keeps_its_rules(self):
        with patch.object(ledger, '_sleeve_names', return_value=self.NAMES), \
                patch.object(ledger, '_sleeve_births', return_value=self.BIRTHS):
            for name in sorted(self.NAMES):
                for stamp in ('20260924T1400Z', '20261008T1400Z'):  # before any birth, and once every sleeve exists
                    self.assertEqual(ledger._stop_sleeve(f'lab-stop-{stamp}-{name}-ETHUSD'), (name, ''), (name, stamp))
            self.assertEqual(ledger._stop_sleeve('lab-stop-20261008T1400Z-retired-SPY'), (None, "names no known sleeve ('retired')"))
            self.assertEqual(ledger._stop_sleeve('lab-stop-20261008T1400Z-crypto-tren-ETHUSD'),
                             (None, "names no known sleeve ('crypto-tren')"))  # a full name is never read as a prefix
            # the 12-character form, as before: one fit names it, several stay ambiguous, births narrow by the stamp
            self.assertEqual(ledger._stop_sleeve('lab-stop-202609261400-etf-tsmom-ls-TLT'), ('etf-tsmom-ls', ''))
            self.assertEqual(ledger._stop_sleeve('lab-stop-202609261400-ai-ideas-NVDA'), ('ai-ideas', ''))
            for cid in (STOP_CID, 'lab-stop-202610081400-etf-tsmom-ls-TLT', 'lab-stop-notastamp-etf-tsmom-ls-TLT'):
                self.assertTrue(ledger._stop_sleeve(cid)[1].startswith('may be any of 2 sleeves'), cid)
            self.assertEqual(ledger._stop_sleeve('lab-stop-202609261400-retired-SPY'), (None, "names no known sleeve ('retired')"))
            # a stamp of neither form reads as the 12-character form (no birth narrowing), as an unreadable stamp did
            self.assertTrue(ledger._stop_sleeve('lab-stop-20261008T1400-crypto-trend-ETHUSD')[1].startswith('may be any of 2'))

    def test_a_full_name_stop_names_its_sleeve_without_a_split_record_never_the_holder(self):
        owners, record = StopOwners.OWNERS, StopOwners.RECORD
        self.assertEqual(ledger.stop_alpha(FULL_STOP_CID), ('crypto-trend', f'its client id names the sleeve ({FULL_STOP_CID})'))
        self.assertEqual(ledger.alpaca_alpha(FULL_STOP_CID, 'ETH/USD', owners), 'crypto-trend')  # the holder is the basket
        self.assertEqual(ledger.alpaca_alpha(STOP_CID, 'ETH/USD', owners), 'unattributed')  # the same stop's old id: as before
        self.assertEqual(ledger.alpaca_alpha('lab-stop-20261008T1521Z-crypto-trend-basket-ETHUSD', 'ETH/USD', owners),
                         'crypto-trend-basket')
        self.assertEqual(ledger.alpaca_alpha(FULL_STOP_CID, 'ETH/USD', owners, record), 'crypto-trend')
        # the split record still comes first
        self.assertEqual(ledger.stop_alpha(FULL_STOP_CID, {**record, 'split': {'crypto-trend-basket': 1.0}}),
                         ('crypto-trend-basket', 'its split record (intraday_stop)'))
        self.assertEqual(ledger._alpaca_tag(FULL_STOP_CID), 'strategy')
        api = FakeAlpaca({'o-stop': {'client_order_id': FULL_STOP_CID, 'submitted_at': STOP_AT}})
        with patch('lab.trading.live._journal', side_effect=AssertionError('a stop never reads the journal')):
            self.assertEqual(ledger._alpaca_meta(api, 'o-stop', 'ETH/USD')(),  # no split record flushed yet
                             {'alpha': 'crypto-trend', 'alpha_basis': f'its client id names the sleeve ({FULL_STOP_CID})',
                              'order_ts': STOP_AT})

    def test_recorded_stops_of_both_forms_relabel_and_attribute(self):
        self.fill('s1', 'ETH/USD', 'sell', 1.887818844, 2486.07, STOP_AT, 'o-new')  # the full name, its split record not read
        self.order('o-new', FULL_STOP_CID)
        self.recorded('s1', 'crypto-trend-basket', at=STOP_AT[:19] + 'Z')
        self.fill('s2', 'ETH/USD', 'sell', 1.0, 2486.07, STOP_AT, 'o-old')  # the same stop under the 12-character form
        self.order('o-old', STOP_CID)
        self.recorded('s2', 'crypto-trend-basket', at=STOP_AT[:19] + 'Z')
        self.fill('s3', 'BTCUSD', 'sell', 0.1, 84000, OLD, 'o-pre')  # before split records: the id alone decides
        self.order('o-pre', 'lab-stop-20260926T1400Z-crypto-trend-BTCUSD')
        self.con.commit()
        with patch('lab.trading.live.Alpaca', return_value=SimpleNamespace(configured=False)), \
                patch('lab.predmarkets.kalshi_account.Kalshi', return_value=SimpleNamespace(configured=False)):
            out = ledger.sync()
        self.assertEqual(out['stop_alphas'], {'stops': 3, 'relabelled': 2, 'unattributed': 1})
        from lab.marketdata import fills as record
        con = record.connect(self.dir / 'fill_quality.sqlite')
        try:
            rows = {r[0]: (r[1], r[2]) for r in con.execute("SELECT fill_id, alpha, alpha_basis FROM fills")}
        finally:
            con.close()
        self.assertEqual(rows['s1'], ('crypto-trend', f'its client id names the sleeve ({FULL_STOP_CID})'))
        self.assertEqual(rows['s2'][0], 'unattributed')
        self.assertTrue(rows['s2'][1].startswith('no split record, and the stop client id may be any of '), rows['s2'])
        self.assertEqual(self.alloc('s3'), {'crypto-trend': (1.0, -0.1, 'inferred')})  # #378's pre-split rule, full name
        self.assertEqual(self.alloc('s1'), {})  # after #378 a stop's ledger allocation still needs its split record


class LateFillAlpaca:
    """Alpaca's FILL feed as the sync sees it: ``after`` is honoured strictly (a fill at exactly ``after`` is not served)
    and a fill is served only once it has been ``report``ed, so a fill can post after a newer one was already read."""
    configured = True

    def __init__(self):
        self.reported, self.afters, self.lookups = [], [], 0

    def report(self, id_, at, order_id='o-late'):
        self.reported.append({'id': id_, 'order_id': order_id, 'symbol': 'SPY', 'side': 'buy', 'qty': '1',
                              'price': '600', 'transaction_time': at})

    def get(self, path):
        if path.startswith('/v2/account/activities/FILL'):
            q = dict(urllib.parse.parse_qsl(path.split('?', 1)[1]))
            self.afters.append(q['after'])
            after = datetime.fromisoformat(q['after'])
            rows = sorted((a for a in self.reported if datetime.fromisoformat(a['transaction_time']) > after),
                          key=lambda a: (a['transaction_time'], a['id']))
            if 'page_token' in q:
                rows = rows[[a['id'] for a in rows].index(q['page_token']) + 1:]
            return rows[:100]
        if path.startswith('/v2/orders/'):
            self.lookups += 1
            return {'client_order_id': 'manual-1', 'submitted_at': NEW}
        raise AssertionError(path)


class LateFillSync(_Ledger):
    """#372 / plan 2026-11-10-ledger-fill-overlap: the fill sync re-reads ``FILL_OVERLAP_S`` before the newest stored
    fill, so a fill Alpaca reports after a newer one was synced is still booked, and a fill read twice is booked once."""

    def ids(self):
        return sorted(r[0] for r in self.con.execute("SELECT id FROM fills WHERE venue='alpaca'"))

    def test_a_fill_reported_after_the_cursor_passed_its_time_is_still_booked(self):
        api = LateFillAlpaca()
        api.report('F1', '2026-10-22T14:00:00Z')
        api.report('F2', '2026-10-22T16:00:00Z')
        self.assertEqual(ledger.sync_alpaca(self.con, api=api), 2)
        api.report('F3', '2026-10-22T15:00:00Z')  # posted late: older than F2, which is already stored
        self.assertEqual(ledger.sync_alpaca(self.con, api=api), 1)
        self.assertEqual(self.ids(), ['F1', 'F2', 'F3'])

    def test_two_fills_in_the_same_second_one_reported_a_sync_later_are_both_booked_once(self):
        api = LateFillAlpaca()
        api.report('S1', '2026-10-22T15:30:00Z')
        ledger.sync_alpaca(self.con, api=api)
        api.report('S2', '2026-10-22T15:30:00Z')  # same timestamp as the stored newest fill: strict ``after`` skips it
        self.assertEqual(ledger.sync_alpaca(self.con, api=api), 1)
        self.assertEqual(ledger.sync_alpaca(self.con, api=api), 0)
        self.assertEqual(self.ids(), ['S1', 'S2'])

    def test_a_rerun_over_the_same_window_books_nothing_and_looks_nothing_up_again(self):
        api, seen = LateFillAlpaca(), []
        for i in range(150):  # more than one page inside the overlap window
            api.report(f'R{i:03d}', f'2026-10-22T{10 + i // 60:02d}:{i % 60:02d}:00Z', order_id=f'o{i}')
        with patch.object(ledger, 'observe', lambda *a, **kw: seen.append(kw['fill_id'])):
            self.assertEqual(ledger.sync_alpaca(self.con, api=api), 150)
            lookups = api.lookups
            self.assertEqual(ledger.sync_alpaca(self.con, api=api), 0)  # a restart re-reads the window
            self.con.commit()  # ``ledger.sync`` commits; a restart reopens the file
            self.con.close()
            self.con = ledger._db()
            self.assertEqual(ledger.sync_alpaca(self.con, api=api), 0)
        self.assertEqual(len(self.ids()), 150)
        self.assertEqual(sorted(seen), sorted(set(seen)))  # each fill handed to the fill record once
        self.assertEqual(api.lookups, lookups)  # a re-read fill costs no order lookup

    def test_a_cursor_that_stops_advancing_ends_the_read_and_reports_it_incomplete(self):
        """#3492: the sync paged with no cap and no check that the token advanced; a ``page_token`` that served the same
        full page forever never returned and held the ledger job."""
        api, logged = LateFillAlpaca(), []
        for i in range(100):
            api.report(f'P{i:03d}', f'2026-10-22T10:{i % 60:02d}:{i // 60:02d}Z', order_id=f'o{i}')
        served, real = [], api.get
        api.get = lambda path: (served.append(path), real(path.split('&page_token')[0]))[1]  # the token is ignored
        with patch('lab.core.activity.log', lambda kind, msg, **kw: logged.append((kind, kw))), \
                patch.dict(ledger._STALL_REPEATS, clear=True), self.assertRaises(ledger.PagingIncomplete) as err:
            ledger.sync_alpaca(self.con, api=api)
        self.assertEqual((err.exception.reason, err.exception.pages, sum(p.startswith('/v2/account/activities/FILL') for p in served)), ('cursor_fixed_point', 2, 2))
        self.assertEqual(len(self.ids()), 100)  # the first page's fills are booked; the next pass resumes after them
        self.assertEqual([(k, kw['reason']) for k, kw in logged], [('error', 'cursor_fixed_point')])

    def test_a_read_still_paging_at_the_page_bound_is_incomplete_and_sync_says_so(self):
        api = LateFillAlpaca()
        for i in range(301):
            api.report(f'B{i:03d}', f'2026-10-22T{10 + i // 60:02d}:{i % 60:02d}:00Z', order_id=f'o{i}')
        with patch.object(ledger, 'SYNC_MAX_PAGES', 3), patch('lab.core.activity.log'), \
                patch('lab.trading.live.Alpaca', return_value=api), \
                patch('lab.predmarkets.kalshi_account.Kalshi', return_value=SimpleNamespace(configured=False)), \
                patch.object(ledger, 'sync_alpaca_fees', return_value={}), \
                patch.object(ledger, 'sync_bybit_spot', return_value=0):
            out = ledger.sync()
        self.assertTrue(out['alpaca'].startswith('error: PagingIncomplete: FILL activities: page_bound_exhausted after 3'))
        self.assertEqual(len(self.ids()), 300)

    def test_the_window_never_reaches_before_the_ledger_start(self):
        api = LateFillAlpaca()
        api.report('E1', '2026-09-25T03:00:00Z')
        ledger.sync_alpaca(self.con, api=api)
        self.assertEqual(datetime.fromisoformat(api.afters[0]), datetime.fromisoformat(ledger.START))
        ledger.sync_alpaca(self.con, api=api)
        self.assertEqual(datetime.fromisoformat(api.afters[-1]), datetime.fromisoformat(ledger.START))

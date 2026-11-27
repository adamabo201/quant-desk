"""Ledger v4 (#529 item 1): every fill records the account it came from, as a label, so the strategy and explore Alpaca
accounts are never pooled.

Every ledger here is synthetic, in a temp dir, and written by the real writers: ``ledger.sync_alpaca`` and
``ledger.sync_kalshi`` against fake APIs, ``ledger.attribute``, ``ledger.sync_kalshi_settlements``, and split records
from ``fill_nav.record_split`` + ``flush_splits``. No network, no production data.

``tests/fixtures/ledger/default_outputs_v3.json`` holds what develop's v3 code (28aaf3a) returned for ``build_desk``'s
ledger: ``summary()``, ``match``, ``round_trips`` and the attribution rows. It was written by running ``golden`` below
against that code; the default (strategy account) outputs must stay byte for byte the same.

The explore entry gate (``lab.trading.safety.EXPLORE_PARTITION``, tests/trading/test_explore_gate.py) refuses every explore sync until
the consumers of its fills are account-partitioned. The tests here that sync the explore account prove the ledger's
side of that partition, so they run with the gate opened by ``tests.explore_gate.opened()``, as it will be then.
"""
import copy
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest.mock import patch

from lab.accounting import fill_nav, ledger
from tests import explore_gate

GOLDEN = Path(__file__).resolve().parents[1] / 'fixtures' / 'ledger' / 'default_outputs_v3.json'
OLD = '2026-09-26T19:59:00Z'    # before split records began (ledger.SPLITS_SINCE)
NEW = '2026-09-28T14:00:00Z'
NEW2 = '2026-09-29T14:00:00Z'
V3_COLS = ('id', 'venue', 'symbol', 'side', 'qty', 'price', 'fee', 'at', 'order_id', 'tag')
STAMPED_KEYS = frozenset({'at', 'opened_at', 'closed_at'})  # the served fill and settlement times (ledger v7, #3552)


def stamped(value):
    """A v3 output (parsed JSON) as v7 serves it: the fill and settlement times (``STAMPED_KEYS``) in ``ledger.STAMP``,
    every other value as it was, so ``GOLDEN`` still proves the rest byte for byte."""
    if isinstance(value, dict):
        return {k: ledger.utc_stamp(v) if k in STAMPED_KEYS else stamped(v) for k, v in value.items()}
    return [stamped(v) for v in value] if isinstance(value, list) else value


def golden_v7() -> str:
    return json.dumps(stamped(json.loads(GOLDEN.read_text())))


class FakeAlpaca:
    """One Alpaca paper account's two reads ``sync_alpaca`` makes: FILL activities after a time, and an order by id.
    ``paths`` records every request, so a test can say which account was asked what."""
    configured = True

    def __init__(self, activities=(), orders=None):
        self.activities, self.orders, self.paths = list(activities), dict(orders or {}), []

    def get(self, path):
        self.paths.append(path)
        base, _, query = path.partition('?')
        if base == '/v2/account/activities/FILL':
            after = urllib.parse.parse_qs(query)['after'][0]
            rows = sorted(self.activities, key=lambda a: (a['transaction_time'], a['id']))
            return [dict(a) for a in rows if a['transaction_time'] > after]
        if base.startswith('/v2/orders/'):
            return dict(self.orders.get(base.rsplit('/', 1)[1]) or {})
        raise AssertionError(path)

    def lookup(self, order_id):
        return self.get(f'/v2/orders/{order_id}')

    def fill_afters(self):
        return [urllib.parse.parse_qs(p.partition('?')[2])['after'][0] for p in self.paths
                if p.startswith('/v2/account/activities/FILL')]


class FakeKalshi:
    """The demo API's two reads: fills (one page) and settlements (one page)."""
    configured = True

    def __init__(self, fills=(), settlements=()):
        self.pages = {'/portfolio/fills': {'fills': list(fills), 'cursor': ''},
                      '/portfolio/settlements': {'settlements': list(settlements), 'cursor': ''}}

    def get(self, path):
        return copy.deepcopy(self.pages[path.partition('?')[0]])


def act(fid, symbol, side, qty, price, at, oid, **extra):
    return {'id': fid, 'symbol': symbol, 'side': side, 'qty': str(qty), 'price': str(price), 'transaction_time': at,
            'order_id': oid, **extra}


def kfill(fid, ticker, book_side, count, price, order_id, at, fee):
    return {'fill_id': fid, 'ticker': ticker, 'book_side': book_side, 'count_fp': str(count), 'yes_price_dollars': str(price),
            'fee_cost': str(fee), 'created_time': at, 'order_id': order_id}


def split(d: Path, cid, oid, symbol, side, frac, kind='shares', path='equity_session'):
    journal = {}
    order = {'client_order_id': cid, 'symbol': symbol, 'side': side, 'type': 'market', 'time_in_force': 'day', 'qty': '1'}
    fill_nav.record_split(journal, order, kind, NEW, frac, result={'id': oid, 'status': 'accepted'}, price=None,
                          capture={'path': path}, sent_at=NEW, returned_at=NEW)
    fill_nav.flush_splits(journal, d)


def strategy_account() -> FakeAlpaca:
    """The strategy account's fills: split, inferred, unattributed, probe and manual fills, a tie in time, a crypto
    round trip, a pre-ledger short found at the next short sale and a pre-ledger close."""
    acts = [act('a1', 'SPY', 'buy', 10, 600, NEW, 'o-spy1'), act('a2', 'SPY', 'buy', 4, 601, NEW, 'o-spy1'),
            act('a3', 'SPY', 'sell', 12, 610, NEW2, 'o-spy2'),
            act('a4', 'BTCUSD', 'buy', 0.5, 84000, OLD, 'o-btc1'), act('a5', 'BTCUSD', 'sell', 0.3, 85000, NEW, 'o-btc2'),
            act('a6', 'TLT', 'buy', 5, 100, OLD, 'o-tlt1'), act('a7', 'TLT', 'sell_short', 3, 110, NEW, 'o-tlt2'),
            act('a8', 'SPY', 'buy', 1, 600.5, NEW, 'p-o1'), act('a9', 'SPY', 'sell', 1, 600.7, NEW, 'p-o2'),
            act('a10', 'QQQ', 'buy', 2, 500, NEW, 'o-man'), act('a11', 'IWM', 'sell', 5, 200, OLD, 'o-rec')]
    orders = {'o-spy1': {'client_order_id': 'lab-r1-SPY', 'submitted_at': NEW},
              'o-spy2': {'client_order_id': 'lab-r2-SPY', 'submitted_at': NEW2},
              'o-btc1': {'client_order_id': 'lab-r0-0000-BTCUSD', 'submitted_at': OLD},
              'o-btc2': {'client_order_id': 'lab-r1-0000-BTCUSD', 'submitted_at': NEW},
              'o-tlt1': {'client_order_id': 'lab-r0-TLT', 'submitted_at': OLD},
              'o-tlt2': {'client_order_id': 'lab-r1-TLT', 'submitted_at': NEW},
              'p-o2': {'client_order_id': 'probe-x', 'submitted_at': NEW},
              'o-man': {'client_order_id': 'manual-1', 'submitted_at': NEW},
              'o-rec': {'client_order_id': 'lab-rec-202609261959-IWM', 'submitted_at': OLD}}
    return FakeAlpaca(acts, orders)


def build_desk(d: Path, alpaca: FakeAlpaca | None = None):
    """``d`` as a ``LAB_LIVE_DIR`` with a ledger written by the real writers; returns (the open connection, the patches
    it needs, the fakes). The caller stops the patches."""
    from lab.predmarkets import kalshi_trader
    from lab.marketdata import fills as record
    alpaca = alpaca or strategy_account()
    split(d, 'lab-r1-SPY', 'o-spy1', 'SPY', 'buy', {'etf-sma-trend': 0.8, 'etf-tsmom-ls': 0.2})
    split(d, 'lab-r2-SPY', 'o-spy2', 'SPY', 'sell', {'etf-sma-trend': 1.0})
    split(d, 'lab-r1-0000-BTCUSD', 'o-btc2', 'BTC/USD', 'sell', {'crypto-trend': 1.0}, kind='crypto', path='crypto_session')
    split(d, 'lab-r1-TLT', 'o-tlt2', 'TLT', 'sell', {'etf-tsmom-ls': 1.0})
    rc = record.connect(d / 'fill_quality.sqlite')
    rc.execute("INSERT INTO fills(venue, env, symbol, side, price, qty, ts, fill_id, recorded_at, alpha) "
               "VALUES('alpaca', 'paper', 'BTC/USD', 'buy', 84000, 0.5, ?, 'a4', ?, 'crypto-trend')", (OLD, OLD[:17] + '05Z'))
    rc.commit()
    rc.close()
    con = sqlite3.connect(d / 'scanners.sqlite')
    kalshi_trader.schema(con)
    con.execute('CREATE TABLE signals(id TEXT PRIMARY KEY, scanner TEXT, meta TEXT)')
    con.execute("INSERT INTO signals VALUES('sig-2', 'ai_forecast', ?)", (json.dumps({'forecast_id': 'analyst-7'}),))
    con.executemany("INSERT INTO demo_orders(kind, signal_id, at, scanner, ticker, order_id, status, filled) "
                    "VALUES(?, ?, '2026-09-26T12:00:00+00:00', ?, ?, ?, 'filled', 1)",
                    [('entry', 'sig-1', 'cross_venue', 'KXFED', 'ko1'), ('entry', 'sig-2', 'ai_forecast', 'KXCPI', 'ko2'),
                     ('entry', 'sig-3', 'asset_fair', 'KXWTI', 'ko3'), ('entry', 'sig-4', 'ai_forecast', 'KXWTI', 'ko4'),
                     ('exit', None, 'asset_fair,ai_forecast', 'KXWTI', 'ko5')])
    con.commit()
    con.close()
    k = FakeKalshi([kfill('k1', 'KXFED', 'bid', 10, 0.40, 'ko1', '2026-09-26T12:00:03Z', 0.17),
                    kfill('k2', 'KXCPI', 'ask', 4, 0.70, 'ko2', '2026-09-26T12:01:00Z', 0.09),
                    kfill('k3', 'KXWTI', 'bid', 3, 0.40, 'ko3', '2026-09-26T12:02:00Z', 0.03),
                    kfill('k4', 'KXWTI', 'bid', 2, 0.42, 'ko4', '2026-09-26T12:05:00Z', 0.02),
                    kfill('k5', 'KXWTI', 'ask', 5, 0.55, 'ko5', '2026-09-26T13:00:00Z', 0.05),
                    kfill('k6', 'KXUFC', 'bid', 1, 0.69, 'k-manual', '2026-09-26T13:30:00Z', 0.01)],
                   [{'ticker': 'KXFED', 'market_result': 'yes', 'yes_count': 10, 'no_count': 0, 'revenue': 1000,
                     'fee_cost': '0.1700', 'settled_time': '2026-09-27T18:00:00Z'},
                    {'ticker': 'KXCPI', 'market_result': 'yes', 'yes_count': 0, 'no_count': 4, 'revenue': 0,
                     'fee_cost': '0.0900', 'settled_time': '2026-09-27T18:05:00Z'}])
    patches = [patch.object(ledger, 'DB', d / 'ledger.sqlite'), patch.object(ledger, '_probe_orders', return_value={'p-o1'}),
               patch.object(ledger, 'observe', lambda *a, **kw: None), patch('lab.trading.live.Alpaca', return_value=alpaca),
               patch('lab.predmarkets.kalshi_account.Kalshi', return_value=k)]
    for p in patches:
        p.start()
    con = ledger._db()
    ledger.sync_alpaca(con)
    ledger.sync_kalshi(con)
    con.commit()
    ledger.attribute(con, lookup=alpaca.lookup)
    con.commit()
    ledger.sync_kalshi_settlements(con, k)
    con.commit()
    return con, patches, (alpaca, k)


def outputs(con) -> str:
    """The default readers' outputs and the attribution rows, as one JSON string (key order kept)."""
    meta = [{k: r[k] for k in r.keys() if k != 'updated_at'} for r in con.execute('SELECT * FROM fill_meta ORDER BY fill_id')]
    alloc = [dict(r) for r in con.execute('SELECT * FROM fill_alloc ORDER BY fill_id, strategy')]
    return json.dumps({'summary': ledger.summary(), 'match': ledger.match(con), 'round_trips': ledger.round_trips(con),
                       'attribution': ledger.attribute(con), 'fill_meta': meta, 'fill_alloc': alloc})


def golden(path: Path = GOLDEN) -> None:
    """Write the golden file from the ``lab.accounting.ledger`` this process imports (run once against develop's v3 code)."""
    with tempfile.TemporaryDirectory() as t:
        con, patches, _ = build_desk(Path(t))
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(outputs(con) + '\n')
        finally:
            con.close()
            for p in reversed(patches):
                p.stop()


class _Desk(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.con, self.patches, (self.strategy, self.kalshi) = build_desk(self.dir)

    def tearDown(self):
        self.con.close()
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def readers(self, **kw) -> str:
        return json.dumps({'summary': ledger.summary(**kw), 'match': ledger.match(self.con, **kw),
                           'round_trips': ledger.round_trips(self.con, **kw)})


class DefaultOutputs(_Desk):
    """The strategy account's outputs are v3's, byte for byte, with or without another account in the file."""

    def test_the_default_outputs_are_byte_for_byte_v3s(self):
        self.assertEqual(outputs(self.con), golden_v7())
        self.assertEqual(self.readers(account=None), self.readers())

    def test_an_explore_account_in_the_same_file_changes_no_default_output(self):
        v3 = stamped(json.loads(GOLDEN.read_text()))
        explore = FakeAlpaca([act('a1', 'SPY', 'sell', 12, 700, NEW, 'o-spy1'), act('e2', 'TLT', 'sell_short', 9, 120, NEW, 'e-o2'),
                              act('e3', 'BTCUSD', 'sell', 1, 90000, NEW2, 'e-o3')],
                             {'o-spy1': {'client_order_id': 'lab-r1-SPY', 'submitted_at': NEW}})
        with explore_gate.opened():
            self.assertEqual(ledger.sync_alpaca(self.con, ledger.EXPLORE, explore), 3)
        ledger.attribute(self.con, lookup=self.strategy.lookup)
        self.con.commit()
        self.assertEqual(self.readers(), json.dumps({k: v3[k] for k in ('summary', 'match', 'round_trips')}))


class MigrationV4(unittest.TestCase):
    """v4 on a populated v3 file: in place, every value and rowid kept, idempotent, atomic."""

    V3 = '''CREATE TABLE fills(id TEXT PRIMARY KEY, venue TEXT, symbol TEXT, side TEXT, qty REAL,
                price REAL, fee REAL, at TEXT, order_id TEXT, tag TEXT);
            CREATE INDEX fills_at ON fills(at);
            CREATE TABLE order_tags(order_id TEXT PRIMARY KEY, tag TEXT);
            CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);'''
    ROWS = [('a1', 'alpaca', 'SPY', 'buy', 21.0, 767.0, 0.0, '2026-09-25T13:30:00Z', 'oa1', 'strategy'),
            ('k1', 'kalshi', 'KXFED-26OCT-H25', 'buy', 10.0, 0.53, 0.18, '2026-09-26T12:00:03Z', 'ko1', 'cross_venue'),
            ('a2', 'alpaca', 'BTC/USD', 'buy', 0.0099750, 84000.0, 2.1, '2026-09-26T00:10:05Z', 'oa2', 'probe'),
            ('x1', 'okx', 'BTC-USDT-SWAP', 'sell', 1.0, 84000.0, 0.5, '2026-09-26T00:11:00Z', 'ox1', 'other')]
    OTHER = ('order_tags', 'order_meta', 'fill_meta', 'fill_alloc', 'settlements', 'meta')

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / 'ledger.sqlite'
        p = patch.object(ledger, 'DB', self.db)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)
        con = sqlite3.connect(self.db)  # a v3 file as v3 wrote it: its DDL and its positional inserts
        con.executescript(self.V3)
        ledger._v3_tables(con)
        con.executemany('INSERT INTO fills VALUES(?,?,?,?,?,?,?,?,?,?)', self.ROWS)
        con.executemany('INSERT INTO order_tags VALUES(?,?)', [('oa1', 'strategy'), ('oa2', 'probe')])
        con.execute("INSERT INTO order_meta VALUES('oa1', 'lab-r1-SPY', '2026-09-25T13:29:59Z')")
        con.execute("INSERT INTO fill_meta(fill_id, venue, attribution_status, attribution_basis, unattributed_frac, split_cid, "
                    "split_ref_price, updated_at) VALUES('a1', 'alpaca', 'split', 'fill_splits.jsonl, joined by order id', 0.25, "
                    "'lab-r1-SPY', 766.5, '2026-09-28T00:00:00+00:00')")
        con.execute("INSERT INTO fill_alloc VALUES('a1', 'etf-sma-trend', 0.75, 15.75, 'split')")
        con.execute("INSERT INTO settlements VALUES('kalshi', 'KXFED-26OCT-H25', '2026-09-27T18:00:00Z', 'yes', 1.0, 10, 0, "
                    "10.0, 0.18, '{\"ticker\": \"KXFED-26OCT-H25\"}')")
        con.executemany('INSERT INTO meta VALUES(?,?)', [('version', '3'), (ledger.SETTLE_SINCE, '2026-09-27T18:00:00Z')])
        con.commit()
        self.before = self.dump(con)
        con.close()

    @staticmethod
    def dump(con) -> dict:
        out = {t: sorted(tuple(r) for r in con.execute(f'SELECT * FROM {t}')) for t in MigrationV4.OTHER}
        out['fills'] = sorted(tuple(r) for r in con.execute(f"SELECT rowid, {', '.join(V3_COLS)} FROM fills"))
        return out

    @staticmethod
    def v7(dump: dict) -> dict:
        """A v3 ``dump`` as v7 stores it: the fill and settlement times in ``ledger.STAMP``, every other value kept."""
        return dump | {'fills': [(*r[:8], ledger.utc_stamp(r[8]), *r[9:]) for r in dump['fills']],
                       'settlements': [(*r[:2], ledger.utc_stamp(r[2]), *r[3:]) for r in dump['settlements']]}

    def test_a_v3_ledger_upgrades_in_place_twice_without_changing_a_value(self):
        for _ in range(2):  # the upgrade, then a plain reopen: idempotent
            con = ledger._db()
            after = self.dump(con)
            self.assertEqual({k: v for k, v in after.items() if k != 'meta'},
                             {k: v for k, v in self.v7(self.before).items() if k != 'meta'})  # only the times' form (v7)
            self.assertEqual(dict(after['meta']), {'version': str(ledger.SCHEMA), ledger.SETTLE_SINCE: '2026-09-27T18:00:00Z'})
            accounts = dict(con.execute('SELECT id, account FROM fills').fetchall())
            self.assertEqual(accounts, {'a1': 'alpaca:strategy', 'a2': 'alpaca:strategy', 'k1': 'kalshi:demo', 'x1': None})
            self.assertEqual(ledger.accounts(con), [
                {'venue': 'alpaca', 'account': 'alpaca:strategy', 'fills': 2}, {'venue': 'kalshi', 'account': 'kalshi:demo', 'fills': 1},
                {'venue': 'okx', 'account': None, 'fills': 1}])
            con.close()
        # the pre-v2 Alpaca resync (a DELETE) was not re-entered: both Alpaca rows are still there, same rowids

    def test_an_interrupted_upgrade_advertises_nothing_and_the_next_open_completes_it(self):
        def half(con):
            con.execute('ALTER TABLE fills ADD COLUMN account TEXT')
            con.execute("UPDATE fills SET account='alpaca:strategy' WHERE venue='alpaca'")
            raise OSError('killed mid-upgrade')
        with patch.object(ledger, '_v4_accounts', half), self.assertRaises(OSError):
            ledger._db()
        con = sqlite3.connect(self.db)
        self.assertEqual(self.dump(con), self.before)  # the version and the column were rolled back together
        self.assertFalse(ledger._has_account(con))
        con.close()
        con = ledger._db()
        self.assertEqual(ledger._version(con), ledger.SCHEMA)
        self.assertEqual(con.execute('SELECT COUNT(*) FROM fills WHERE account IS NOT NULL').fetchone()[0], 3)
        con.close()

    def test_a_pre_v4_positional_writer_is_refused_never_half_written(self):
        con = ledger._db()
        with self.assertRaises(sqlite3.OperationalError):
            con.execute('INSERT OR IGNORE INTO fills VALUES(?,?,?,?,?,?,?,?,?,?)',
                        ('a3', 'alpaca', 'QQQ', 'buy', 1, 500, 0, NEW, 'oa3', 'other'))
        self.assertEqual(con.execute('SELECT COUNT(*) FROM fills').fetchone()[0], 4)
        con.close()

    def test_a_connection_a_caller_built_gets_the_column_when_it_syncs(self):
        con = sqlite3.connect(':memory:')  # v3's tables, built by the caller (tests/test_venues.py builds v2's, empty)
        con.row_factory = sqlite3.Row
        con.executescript(self.V3 + " INSERT INTO meta VALUES('version', '3');")
        con.execute(f"INSERT INTO fills VALUES('a0', 'alpaca', 'SPY', 'buy', 1, 600, 0, '{OLD}', 'o0', 'strategy')")
        strategy = FakeAlpaca([act('a1', 'SPY', 'sell', 1, 610, NEW, 'o1')], {'o1': {'client_order_id': 'lab-r1-SPY'}})
        self.assertEqual(ledger.sync_alpaca(con, api=strategy), 1)
        self.assertEqual(dict(con.execute('SELECT id, account FROM fills').fetchall()), {'a0': 'alpaca:strategy', 'a1': 'alpaca:strategy'})
        self.assertEqual(strategy.fill_afters(), [ledger._fills_after(OLD)])  # its own newest fill, less the overlap
        con.close()

    def test_the_documented_rollback_and_a_second_upgrade_restore_every_account(self):
        con = ledger._db()
        explore = FakeAlpaca([act('a1', 'SPY', 'buy', 1, 600, NEW, 'oa1')], {'oa1': {'client_order_id': 'explore-1'}})
        with explore_gate.opened():
            ledger.sync_alpaca(con, ledger.EXPLORE, explore)
        con.commit()
        labelled = dict(con.execute('SELECT id, account FROM fills').fetchall())
        con.executescript("ALTER TABLE fills DROP COLUMN account; UPDATE meta SET value='3' WHERE key='version';")  # the rollback
        con.close()
        ro = sqlite3.connect(f'file:{self.db}?mode=ro', uri=True)  # read before the next upgrade: still one account a view
        ro.row_factory = sqlite3.Row
        self.assertEqual([(o['symbol'], o['qty']) for o in ledger.match(ro, ledger.EXPLORE)['open']], [('SPY', 1.0)])
        self.assertNotIn('alpaca:explore/a1', {o['fill'] for o in ledger.match(ro)['open']})
        ro.close()
        con = ledger._db()
        self.assertEqual(dict(con.execute('SELECT id, account FROM fills').fetchall()), labelled)
        self.assertEqual(labelled['alpaca:explore/a1'], 'alpaca:explore')
        con.close()


class Replay:
    """One Alpaca account whose FILL read returns the same historical activity whatever ``after`` says (a refetch), or
    raises the first ``fail`` times."""
    configured = True

    def __init__(self, activities, fail=0):
        self.activities, self.fail = activities, fail

    def get(self, path):
        if path.startswith('/v2/orders/'):
            return {'client_order_id': 'lab-r0-SPY', 'submitted_at': OLD}
        assert path.startswith('/v2/account/activities/FILL?'), path
        if self.fail:
            self.fail -= 1
            raise RuntimeError('synthetic upstream failure')
        return [dict(a) for a in self.activities]


class DirectPath(unittest.TestCase):
    """ASTRA-LEDGER172 (#534): ``sync_alpaca`` on a connection the caller built over a committed v3 file. The upgrade is
    one transaction there too: a failed sync and the caller's rollback never leave a column without its labels."""

    A0 = act('a0', 'SPY', 'buy', 1, 600, OLD, 'o0')
    V3_ROW = ('a0', 'alpaca', 'SPY', 'buy', 1.0, 600.0, 0.0, OLD, 'o0', 'strategy')

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / 'ledger.sqlite'
        for p in (patch.object(ledger, 'DB', self.db), patch.object(ledger, '_probe_orders', return_value=set()),
                  patch.object(ledger, 'observe', lambda *a, **kw: None)):
            p.start()
            self.addCleanup(p.stop)
        con = sqlite3.connect(self.db)
        con.executescript(MigrationV4.V3 + " INSERT INTO meta VALUES('version', '3');")
        ledger._v3_tables(con)
        con.execute('INSERT INTO fills VALUES(?,?,?,?,?,?,?,?,?,?)', self.V3_ROW)
        con.execute("INSERT INTO fills VALUES('k0', 'kalshi', 'KXFED', 'buy', 2, 0.4, 0.01, ?, 'ko0', 'other')", (OLD,))
        con.commit()
        self.rowids = dict(con.execute('SELECT id, rowid FROM fills').fetchall())
        con.close()
        self.con = self.connect()
        self.addCleanup(self.con.close)

    def tearDown_con(self):
        self.con.close()

    def connect(self, **kw):
        con = sqlite3.connect(self.db, **kw)
        con.row_factory = sqlite3.Row
        return con

    def state(self, con=None) -> dict:
        con = con or self.con
        return {'column': ledger._has_account(con), 'version': ledger._version(con),
                'rows': [tuple(r) for r in con.execute(f'SELECT rowid, {", ".join(V3_COLS)} FROM fills ORDER BY id')],
                'accounts': dict(con.execute('SELECT id, account FROM fills').fetchall()) if ledger._has_account(con) else None}

    def v3_rows(self):
        return [(self.rowids['a0'], *self.V3_ROW), (self.rowids['k0'], 'k0', 'kalshi', 'KXFED', 'buy', 2.0, 0.4, 0.01, OLD, 'ko0', 'other')]

    def v7_rows(self):
        """The v3 rows after the upgrade: the same rowids and values, the time in ``ledger.STAMP`` (v7)."""
        return [(*r[:8], ledger.utc_stamp(r[8]), *r[9:]) for r in self.v3_rows()]

    def assert_repaired(self, con=None):
        con = con or self.con
        self.assertEqual(self.state(con), {'column': True, 'version': ledger.SCHEMA, 'rows': self.v7_rows(),
                                           'accounts': {'a0': 'alpaca:strategy', 'k0': 'kalshi:demo'}})
        self.assertEqual([(o['symbol'], o['qty'], o['fill']) for o in ledger.match(con, ledger.STRATEGY)['open']], [('SPY', 1.0, 'a0')])

    def test_a_failed_sync_rolled_back_by_the_caller_keeps_the_upgrade_and_the_retry_sees_the_fill(self):
        """Astra's sequence: committed v3 file, idle connection, the first fill read fails, the caller rolls back, and a
        direct retry replays the same historical fill."""
        self.assertFalse(self.con.in_transaction)
        with patch.object(ledger, 'observe') as observe:
            with self.assertRaises(RuntimeError):
                ledger.sync_alpaca(self.con, api=Replay([self.A0], fail=1))
            self.con.rollback()
            self.assertEqual(self.state()['accounts'], {'a0': 'alpaca:strategy', 'k0': 'kalshi:demo'})  # its own commit
            self.assertEqual(ledger.sync_alpaca(self.con, api=Replay([self.A0])), 0)  # the same fill: stored once
            self.con.commit()
            observe.assert_not_called()
        self.assert_repaired()

    def test_inside_a_callers_transaction_the_upgrade_is_all_or_nothing_and_never_costs_its_work(self):
        self.con.execute("INSERT INTO order_tags VALUES('caller-pending', 'x')")  # the caller's own open transaction
        with self.assertRaises(RuntimeError):
            ledger.sync_alpaca(self.con, api=Replay([self.A0], fail=1))
        self.assertTrue(self.con.in_transaction)  # the caller still owns its transaction
        self.con.rollback()  # ...and its rollback undoes the whole upgrade with it, never only the labels
        self.assertEqual(self.state(), {'column': False, 'version': 3, 'rows': self.v3_rows(), 'accounts': None})
        # a failure inside the upgrade undoes only the upgrade: the caller's pending work stays
        self.con.execute("INSERT INTO order_tags VALUES('caller-pending', 'x')")

        def half(con):
            con.execute('ALTER TABLE fills ADD COLUMN account TEXT')
            raise OSError('killed between the column and its labels')
        with patch.object(ledger, '_v4_accounts', half), self.assertRaises(OSError):
            ledger.sync_alpaca(self.con, api=Replay([self.A0]))
        self.assertEqual((self.state()['column'], self.con.in_transaction), (False, True))
        self.con.commit()
        self.assertEqual(self.con.execute("SELECT tag FROM order_tags WHERE order_id='caller-pending'").fetchone()[0], 'x')
        self.assertEqual(ledger.sync_alpaca(self.con, api=Replay([self.A0])), 0)
        self.con.commit()
        self.assert_repaired()

    def test_a_process_killed_mid_upgrade_leaves_v3_and_the_next_sync_or_open_completes_it(self):
        for kill_after in ('the column', 'the labels'):
            with self.subTest(kill_after):
                code = f"""
import os, sqlite3, sys
sys.path.insert(0, {str(Path(__file__).resolve().parents[2])!r})
from lab.accounting import ledger
real = ledger._v4_accounts
def killed(con):
    if {kill_after!r} == 'the column':
        con.execute('ALTER TABLE fills ADD COLUMN account TEXT')
    else:
        real(con)
    os._exit(9)  # no rollback, no commit: the journal is left behind
ledger._v4_accounts = killed
ledger.sync_alpaca(sqlite3.connect({str(self.db)!r}), api=type('Api', (), {{'configured': True}})())
"""
                with patch.dict(os.environ, {'ALPACA_STRATEGY_KEY': ''}):
                    r = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=60)
                self.assertEqual(r.returncode, 9, r.stderr)
                fresh = self.connect()
                self.assertEqual(self.state(fresh), {'column': False, 'version': 3, 'rows': self.v3_rows(), 'accounts': None})
                fresh.close()
        self.assertEqual(ledger.sync_alpaca(self.con, api=Replay([self.A0])), 0)
        self.con.commit()
        self.assert_repaired()

    def partial(self, version, labelled=False):
        """The state the defect left: the column committed on its own, the rows unlabelled. ``labelled``: the state
        a299074's direct path left when the caller committed: column and labels, but the version never written."""
        self.con.execute('ALTER TABLE fills ADD COLUMN account TEXT')
        if labelled:
            self.con.execute("UPDATE fills SET account = CASE venue WHEN 'alpaca' THEN 'alpaca:strategy' ELSE 'kalshi:demo' END")
        self.con.execute("UPDATE meta SET value=? WHERE key='version'", (str(version),))
        self.con.commit()

    def test_a_labelled_column_without_its_version_is_completed(self):
        for repair in ('sync_alpaca', '_db'):
            with self.subTest(repair):
                self.setUp()
                self.partial(3, labelled=True)
                if repair == '_db':
                    con = ledger._db()
                    self.assert_repaired(con)
                    con.close()
                else:
                    self.assertEqual(ledger.sync_alpaca(self.con, api=Replay([])), 0)
                    self.con.commit()
                    self.assert_repaired()

    def test_a_partial_file_is_read_whole_and_repaired_by_the_direct_path_and_by_db(self):
        for version in (3, 4):
            for repair in ('sync_alpaca', 'sync_kalshi', '_db'):
                with self.subTest(version=version, repair=repair):
                    self.setUp()
                    self.partial(version)
                    ro = sqlite3.connect(f'file:{self.db}?mode=ro', uri=True)  # read before the repair: never zero lots
                    ro.row_factory = sqlite3.Row
                    self.assertEqual([o['fill'] for o in ledger.match(ro, ledger.STRATEGY)['open']], ['a0'])
                    self.assertEqual(ledger.accounts(ro), [{'venue': 'alpaca', 'account': 'alpaca:strategy', 'fills': 1},
                                                           {'venue': 'kalshi', 'account': 'kalshi:demo', 'fills': 1}])
                    ro.close()
                    if repair == '_db':
                        con = ledger._db()
                        self.assert_repaired(con)
                        con.close()
                        continue
                    if repair == 'sync_alpaca':
                        self.assertEqual(ledger.sync_alpaca(self.con, api=Replay([])), 0)
                    else:
                        k = FakeKalshi()
                        with patch('lab.predmarkets.kalshi_account.Kalshi', return_value=k):
                            self.assertEqual(ledger.sync_kalshi(self.con), 0)
                    self.con.commit()
                    self.assert_repaired()

    def test_attribution_on_a_partial_file_repairs_it_first(self):
        self.partial(3)
        ledger.attribute(self.con, lookup=lambda oid: {'client_order_id': 'lab-r0-SPY', 'submitted_at': OLD})
        self.con.commit()
        self.assert_repaired()
        basis = dict(self.con.execute('SELECT fill_id, attribution_basis FROM fill_meta').fetchall())
        self.assertNotIn('account yet', basis['a0'])  # the strategy's own sources were read, not "no source for it"
        self.assertNotIn('account yet', basis['k0'])

    def test_a_pre_v2_file_is_refused_on_the_direct_path_never_resynced_there(self):
        self.con.execute("UPDATE meta SET value='1' WHERE key='version'")
        self.con.commit()
        with self.assertRaises(RuntimeError):
            ledger.sync_alpaca(self.con, api=Replay([self.A0]))
        self.con.rollback()
        self.assertEqual(self.state()['rows'], self.v3_rows())

    def test_a_meta_less_v1_file_is_refused_on_the_direct_path_and_resynced_by_db(self):
        """QA F1: 9a28665's writer (v1) created no ``meta`` and stored a crypto buy at its gross quantity. The direct
        path must not stamp it v4 (``_db`` would then never run v2's resync); ``_db`` resyncs it to the net quantity."""
        self.tearDown_con()
        self.db.unlink()
        con = sqlite3.connect(self.db)
        con.executescript('''CREATE TABLE fills(id TEXT PRIMARY KEY, venue TEXT, symbol TEXT, side TEXT, qty REAL,
                                 price REAL, fee REAL, at TEXT, order_id TEXT, tag TEXT);
                             CREATE INDEX fills_at ON fills(at);
                             CREATE TABLE order_tags(order_id TEXT PRIMARY KEY, tag TEXT);''')
        con.execute("INSERT INTO fills VALUES('b1', 'alpaca', 'BTCUSD', 'buy', 1.0, 84000, 0, ?, 'ob1', 'strategy')", (OLD,))
        con.commit()
        v1 = self.state(con)
        buy = act('b1', 'BTCUSD', 'buy', 1.0, 84000, OLD, 'ob1')
        with self.assertRaises(RuntimeError):
            ledger.sync_alpaca(con, api=Replay([buy]))
        con.rollback()
        self.assertEqual(self.state(con), v1)
        self.assertEqual({r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}, {'fills', 'order_tags'})
        con.close()
        con = ledger._db()  # v2's resync, then v4
        self.assertEqual(con.execute('SELECT COUNT(*) FROM fills').fetchone()[0], 0)
        self.assertEqual(ledger.sync_alpaca(con, api=Replay([buy])), 1)
        con.commit()
        self.assertEqual(tuple(con.execute("SELECT qty, account FROM fills WHERE id='b1'").fetchone()), (1.0 * (1 - ledger.CRYPTO_FEE), 'alpaca:strategy'))
        self.assertEqual(ledger._version(con), ledger.SCHEMA)
        con.close()

    def test_an_interrupt_that_aborts_the_transaction_raises_the_original_error(self):
        """QA F2: SQLite rolls the whole transaction back on an interrupt; the rollback that follows must not replace
        the error. On the savepoint path the caller's pending work is gone too (the docstring says so)."""
        def interrupted(con):
            con.execute('ALTER TABLE fills ADD COLUMN account TEXT')
            con.set_progress_handler(lambda: 1, 1)
            try:
                con.execute("UPDATE fills SET account='alpaca:strategy'")
            finally:
                con.set_progress_handler(None, 1)
        for path in ('own', 'savepoint'):
            with self.subTest(path):
                if path == 'savepoint':
                    self.con.execute("INSERT INTO order_tags VALUES('caller-pending', 'x')")
                with patch.object(ledger, '_v4_accounts', interrupted), self.assertRaises(sqlite3.OperationalError) as e:
                    ledger.sync_alpaca(self.con, api=Replay([self.A0]))
                self.assertEqual(str(e.exception), 'interrupted')
                self.assertFalse(self.con.in_transaction)
                self.assertEqual(self.state(), {'column': False, 'version': 3, 'rows': self.v3_rows(), 'accounts': None})
                self.assertIsNone(self.con.execute("SELECT 1 FROM order_tags WHERE order_id='caller-pending'").fetchone())
        self.assertEqual(ledger.sync_alpaca(self.con, api=Replay([self.A0])), 0)
        self.con.commit()
        self.assert_repaired()

    def test_a_legacy_broker_id_that_reads_as_a_scoped_key_is_refused(self):
        for acts_ in ([act('alpaca:explore/x', 'SPY', 'buy', 1, 600, NEW, 'o9')], [act('a9', 'SPY', 'buy', 1, 600, NEW, 'alpaca:explore/o9')]):
            with self.subTest(acts_[0]['id']), self.assertRaises(ValueError):
                ledger.sync_alpaca(self.con, api=Replay(acts_))
            self.con.rollback()
        k = FakeKalshi([kfill('alpaca:explore/k9', 'KXFED', 'bid', 1, 0.5, 'ko9', NEW, 0.01)])
        with patch('lab.predmarkets.kalshi_account.Kalshi', return_value=k), patch.object(ledger, '_KalshiSources') as src, \
                self.assertRaises(ValueError):
            src.return_value.of.return_value = {'tag': 'other'}
            ledger.sync_kalshi(self.con)
        self.con.rollback()
        self.assertEqual(self.con.execute('SELECT COUNT(*) FROM fills').fetchone()[0], 2)


class EmptyConnection(unittest.TestCase):
    """A caller's connection with no ledger yet (``:memory:`` or a new file): every sync path creates the tables at v4
    and finds nothing (#534 round 3 re-check; develop raised "no such table: fills" in sync_alpaca and attribute)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for p in (patch.object(ledger, 'DB', Path(self.tmp.name) / 'ledger.sqlite'),
                  patch.object(ledger, '_probe_orders', return_value=set()), patch.object(ledger, 'observe', lambda *a, **kw: None)):
            p.start()
            self.addCleanup(p.stop)

    def run_all(self, connect):
        calls = {'sync_alpaca': lambda con: ledger.sync_alpaca(con, api=FakeAlpaca()),
                 'sync_kalshi': lambda con: ledger.sync_kalshi(con),
                 'attribute': lambda con: ledger.attribute(con)}
        for name, call in calls.items():
            with self.subTest(name), patch('lab.predmarkets.kalshi_account.Kalshi', return_value=FakeKalshi()):
                con = connect(name)
                try:
                    for _ in range(2):  # and again: nothing to do
                        out = call(con)
                        self.assertEqual(out, dict.fromkeys(ledger.STATUSES, 0) if name == 'attribute' else 0)
                    con.commit()
                    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    self.assertTrue({'fills', 'order_tags', 'meta', 'order_meta', 'fill_meta', 'fill_alloc', 'settlements', 'alpaca_fees'} <= tables, tables)
                    self.assertEqual((ledger._has_account(con), ledger._version(con), ledger._complete(con)), (True, ledger.SCHEMA, True))
                    self.assertEqual(ledger.match(con), {'closed': [], 'open': [], 'unmatched': []})
                finally:
                    con.close()

    def test_an_empty_memory_connection(self):
        self.run_all(lambda name: sqlite3.connect(':memory:'))

    def test_an_empty_new_file(self):
        self.run_all(lambda name: sqlite3.connect(Path(self.tmp.name) / f'{name}.sqlite'))

    def test_a_connection_with_meta_but_no_fills_is_not_refused(self):
        con = sqlite3.connect(':memory:')  # no ledger rows can need v2's resync: the guard applies only when fills exist
        con.executescript("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT); INSERT INTO meta VALUES('version', '1');")
        self.assertEqual(ledger.sync_alpaca(con, api=FakeAlpaca()), 0)
        self.assertEqual((ledger._has_account(con), ledger._version(con)), (True, ledger.SCHEMA))
        con.close()


@explore_gate.opened()  # every test method runs with the explore entry gate open (module doc)
class TwoAccounts(_Desk):
    """The strategy and explore Alpaca accounts in one ledger: separate rows, keys, checkpoints, attribution and books."""

    def explore(self, *acts_, orders=None):
        return FakeAlpaca(acts_, orders)

    def test_two_accounts_trading_the_same_symbols_are_never_pooled(self):
        seen = []
        explore = self.explore(
            act('a1', 'SPY', 'sell', 4, 605, NEW, 'o-spy1'),  # the same broker fill and order ids as the strategy's a1
            act('e2', 'SPY', 'buy', 5, 601, NEW2, 'e-o2'), act('e3', 'SPY', 'sell', 5, 610, '2026-09-29T15:00:00Z', 'e-o3'),
            act('e4', 'SPY', 'sell_short', 3, 611, '2026-09-29T16:00:00Z', 'e-o4'),  # the strategy is long SPY then
            orders={'o-spy1': {'client_order_id': 'explore-r1-SPY', 'submitted_at': NEW}, 'e-o2': {'client_order_id': 'explore-r2'},
                    'e-o3': {'client_order_id': 'explore-r3'}, 'e-o4': {'client_order_id': 'explore-r4'}})
        default = self.readers()
        with patch.object(ledger, 'observe', lambda *a, **kw: seen.append(kw['fill_id'])):
            self.assertEqual(ledger.sync_alpaca(self.con, ledger.EXPLORE, explore), 4)
        counts = ledger.attribute(self.con, lookup=self.strategy.lookup)
        self.con.commit()
        self.assertEqual(seen, [])  # the fill record has no account key: another account's fills are not handed to it
        # separate rows and keys: the strategy's a1 and order o-spy1 are untouched, the explore ones are scoped
        rows = {r['id']: dict(r) for r in self.con.execute("SELECT * FROM fills WHERE id IN ('a1', 'alpaca:explore/a1')")}
        self.assertEqual({k: (r['account'], r['side'], r['order_id'], r['tag']) for k, r in rows.items()},
                         {'a1': ('alpaca:strategy', 'buy', 'o-spy1', 'strategy'),
                          'alpaca:explore/a1': ('alpaca:explore', 'sell', 'alpaca:explore/o-spy1', 'other')})
        self.assertEqual(dict(self.con.execute("SELECT order_id, client_order_id FROM order_meta WHERE order_id LIKE '%o-spy1'")),
                         {'o-spy1': 'lab-r1-SPY', 'alpaca:explore/o-spy1': 'explore-r1-SPY'})
        self.assertEqual([p for p in explore.paths if p.startswith('/v2/orders/')],
                         ['/v2/orders/o-spy1', '/v2/orders/e-o2', '/v2/orders/e-o3', '/v2/orders/e-o4'])  # its own client
        # attribution: the strategy's split record for o-spy1 never reaches the explore fill with the same order id
        meta = {r['fill_id']: dict(r) for r in self.con.execute('SELECT * FROM fill_meta')}
        self.assertEqual(meta['a1']['attribution_status'], 'split')
        for fid in ('alpaca:explore/a1', 'alpaca:explore/e2', 'alpaca:explore/e3', 'alpaca:explore/e4'):
            self.assertEqual((meta[fid]['attribution_status'], meta[fid]['split_cid']), ('unattributed', None), fid)
            self.assertEqual(meta[fid]['attribution_basis'], 'no attribution source for the alpaca:explore account yet')
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM fill_alloc WHERE fill_id LIKE 'alpaca:explore/%'").fetchone()[0], 0)
        self.assertEqual(counts['unattributed'], 4 + 4)
        # books: the default view is what it was; the explore view holds only the explore account's fills
        self.assertEqual(self.readers(), default)
        m = ledger.match(self.con, ledger.EXPLORE)
        self.assertEqual([(t['symbol'], t['qty'], t['entry_price'], t['exit_price'], t['exit_fill']) for t in m['closed']],
                         [('SPY', 5.0, 601.0, 610.0, 'alpaca:explore/e3')])
        self.assertEqual([(u['symbol'], u['qty'], u['exit_fill']) for u in m['unmatched']], [('SPY', 4.0, 'alpaca:explore/a1')])
        self.assertEqual([(o['symbol'], o['qty']) for o in m['open']], [('SPY', -3.0)])  # its short sale took no phantom of the strategy's long
        s = ledger.summary(account=ledger.EXPLORE)
        self.assertEqual((s['fills'], s['fills_by_venue'], s['unmatched_total'], s['attribution']),
                         (4, {'alpaca': 4}, 1, {'split': 0, 'inferred': 0, 'direct': 0, 'unattributed': 4}))
        self.assertEqual({f['id'].partition('/')[0] for f in s['recent_fills']}, {'alpaca:explore'})
        self.assertEqual(list(s['recent_fills'][0]), list(V3_COLS))
        self.assertEqual(ledger.summary(account=ledger.STRATEGY)['fills'], 11)
        self.assertEqual(ledger.summary(account=ledger.KALSHI_DEMO)['fills'], 6)

    def test_each_account_keeps_its_own_checkpoint(self):
        # the strategy account's newest fill is at NEW2; the explore account has read up to NEW
        explore = self.explore(act('e1', 'SPY', 'buy', 1, 600, NEW, 'e-o1'))
        self.assertEqual(ledger.sync_alpaca(self.con, ledger.EXPLORE, explore), 1)
        late = '2026-09-28T20:00:00Z'  # after the explore checkpoint, before the strategy's newest fill
        explore.activities.append(act('e2', 'SPY', 'sell', 1, 601, late, 'e-o2'))
        self.strategy.activities.append(act('a12', 'QQQ', 'sell', 2, 501, '2026-09-30T14:00:00Z', 'o-man2'))
        self.assertEqual(ledger.sync_alpaca(self.con, ledger.EXPLORE, explore), 1)
        self.assertEqual(ledger.sync_alpaca(self.con), 1)
        self.assertEqual(explore.fill_afters(), [ledger.START, ledger._fills_after(NEW)])  # each from its own newest fill
        self.assertEqual(self.strategy.fill_afters(), [ledger.START, ledger._fills_after(NEW2)])
        self.assertEqual(self.con.execute("SELECT MAX(at) FROM fills WHERE account='alpaca:explore'").fetchone()[0],
                         ledger.utc_stamp(late))
        # a newer explore fill never moves the strategy account's checkpoint either
        explore.activities.append(act('e3', 'SPY', 'buy', 1, 602, '2026-10-01T14:00:00Z', 'e-o3'))
        ledger.sync_alpaca(self.con, ledger.EXPLORE, explore)
        ledger.sync_alpaca(self.con)
        self.assertEqual(self.strategy.fill_afters()[-1], ledger._fills_after('2026-09-30T14:00:00.000000Z'))

    def test_an_account_is_named_by_a_known_label_and_no_account_id_is_stored(self):
        secret = 'acct-4f0c-raw-id'
        explore = self.explore(act('e1', 'SPY', 'buy', 1, 600, NEW, 'e-o1', account_id=secret),
                               orders={'e-o1': {'client_order_id': 'explore-1', 'account_id': secret}})
        before = self.con.execute('SELECT COUNT(*) FROM fills').fetchone()[0]
        for bad in (secret, 'PA3ABCDEFGH', 'kalshi:demo', 'alpaca:', ''):
            with self.subTest(bad), self.assertRaises(ValueError):
                ledger.sync_alpaca(self.con, bad, explore)
        with self.assertRaises(ValueError):  # only the strategy account has a default client: never built from a label
            ledger.sync_alpaca(self.con, ledger.EXPLORE)
        for reader in (lambda: ledger.summary(account=secret), lambda: ledger.match(self.con, 'alpaca:other')):
            with self.assertRaises(ValueError):
                reader()
        self.assertEqual(self.con.execute('SELECT COUNT(*) FROM fills').fetchone()[0], before)
        ledger.sync_alpaca(self.con, ledger.EXPLORE, explore)
        ledger.attribute(self.con)
        self.con.commit()
        self.assertNotIn(secret.encode(), ledger.DB.read_bytes())
        self.assertEqual({r[0] for r in self.con.execute('SELECT DISTINCT account FROM fills')},
                         {'alpaca:strategy', 'alpaca:explore', 'kalshi:demo'})

    def test_the_legacy_labels_are_the_notification_account_keys(self):
        from lab.core import notifications
        for venue, label in ledger.LEGACY.items():
            self.assertEqual(notifications.ACCOUNTS[label][1], venue, label)  # (env, venue, label)


if __name__ == '__main__':
    unittest.main()

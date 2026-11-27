"""The mainnet fill record wired into every order path (issues #12, #60), and proof that it is observe-only.

The order paths (Alpaca and Kalshi fills confirmed by the ledger sync, OKX/Bybit demo perps fills in ``lab.trading.perps``)
hand each fill to ``lab.marketdata.fills.observe_fill``, which queues it for a background thread. These tests show that
a ``record_fill`` that raises, or one that hangs, changes nothing about what is ordered, when, or how much, and does not
delay the order path; and that a working recorder stores the mainnet mid, the alpha, the latency and the fee model.
No network: every mainnet read is stubbed."""
from __future__ import annotations

import copy
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from lab.trading import perps
from lab.accounting import ledger
from lab import marketdata as md
from lab.marketdata import fills
from tests.trading.test_perps import KEYS, NOW, REC, OkxHttp

T = 1_790_000_000_000  # epoch ms


def boom(*a, **kw):
    raise RuntimeError('record_fill exploded')


class _Recorder(unittest.TestCase):
    """A private fill record and the recorder switched on (tests/__init__ turns it off for every other test)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = self.dir / 'fill_quality.sqlite'
        self.base = [patch.object(fills, 'DB', self.db), patch.dict(os.environ, {'LAB_FILL_RECORD': '1'}),
                     patch.dict(fills.STATS, {k: (0 if isinstance(v, int) else None) for k, v in fills.STATS.items()})]
        for p in self.base:
            p.start()

    def tearDown(self):
        fills.drain(10)
        for p in reversed(self.base):
            p.stop()
        self.tmp.cleanup()

    def rows(self):
        if not self.db.exists():
            return []
        con = sqlite3.connect(self.db)
        con.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in con.execute('SELECT * FROM fills ORDER BY id')]
        finally:
            con.close()


class ObserveFill(_Recorder):
    def test_observe_returns_at_once_and_the_worker_records_with_meta_latency_and_fee_model(self):
        started = threading.Event()

        def slow_meta():
            started.set()
            time.sleep(0.3)
            return {'alpha': 'crypto-trend', 'order_ts': T - 1500}
        t0 = time.monotonic()
        self.assertTrue(fills.observe_fill('okx', 'demo', 'BTC/USDT:USDT', 'buy', 100.1, 0.01, T, fill_id='f1', mid=100.0,
                                           fee_model=0.0005, meta=slow_meta))
        self.assertLess(time.monotonic() - t0, 0.05)  # the caller never waits for the lookup or the mainnet read
        self.assertTrue(fills.drain(5))
        row = self.rows()[0]
        self.assertEqual((row['alpha'], row['latency_ms'], row['fee_model'], row['mid_source']), ('crypto-trend', 1500.0, 0.0005, 'given'))
        self.assertAlmostEqual(row['slippage_bp'], 10.0)
        self.assertEqual(fills.STATS['recorded'], 1)

    def test_a_failing_lookup_costs_the_extra_fields_not_the_fill(self):
        fills.observe_fill('kalshi', 'demo', 'KXX-1', 'buy', 0.52, 3, T, fill_id='k1', mid=0.5, meta=boom)
        self.assertTrue(fills.drain(5))
        row = self.rows()[0]
        self.assertEqual((row['fill_id'], row['alpha']), ('k1', None))
        self.assertAlmostEqual(row['slippage'], 0.02)
        self.assertEqual(fills.STATS['meta_errors'], 1)

    def test_a_raising_record_fill_is_counted_and_never_reaches_the_caller(self):
        with patch.object(fills, 'record_fill', side_effect=boom):
            self.assertTrue(fills.observe_fill('okx', 'demo', 'BTC/USDT:USDT', 'buy', 1.0, 1.0, T, fill_id='x'))
            self.assertTrue(fills.drain(5))
        self.assertEqual((fills.STATS['errors'], fills.STATS['recorded']), (1, 0))
        self.assertIn('exploded', fills.STATS['last_error'])

    def test_off_switch_full_queue_and_broken_internals_never_raise(self):
        with patch.dict(os.environ, {'LAB_FILL_RECORD': '0'}):
            self.assertFalse(fills.observe_fill('okx', 'demo', 'BTC/USDT:USDT', 'buy', 1.0, 1.0, T))
        with patch.object(fills, '_ensure_worker', side_effect=RuntimeError('cannot start a thread')):
            self.assertFalse(fills.observe_fill('okx', 'demo', 'BTC/USDT:USDT', 'buy', 1.0, 1.0, T))
        import queue
        with patch.object(fills, '_queue', queue.Queue(maxsize=1)) as q, patch.object(fills, '_ensure_worker'):
            self.assertTrue(fills.observe_fill('okx', 'demo', 'BTC/USDT:USDT', 'buy', 1.0, 1.0, T))
            self.assertFalse(fills.observe_fill('okx', 'demo', 'BTC/USDT:USDT', 'buy', 1.0, 1.0, T))  # full: dropped, not blocked
            q.get_nowait(); q.task_done()
        self.assertEqual(fills.STATS['dropped'], 2)
        self.assertEqual(self.rows(), [])

    def test_the_v2_columns_are_added_to_an_existing_record(self):
        con = sqlite3.connect(self.db)
        con.execute(fills.SCHEMA)  # the table as it was before this change
        con.execute("INSERT INTO fills(venue, env, symbol, side, price, qty, ts, recorded_at) VALUES('okx','demo','X','buy',1,1,'t','t')")
        con.commit()
        con.close()
        con = fills.connect(self.db)
        cols = {r[1] for r in con.execute('PRAGMA table_info(fills)')}
        con.close()
        self.assertLessEqual({'alpha', 'order_ts', 'latency_ms', 'fee_model'}, cols)
        self.assertEqual(len(self.rows()), 1)


class QueueAndWorkerBounds(_Recorder):
    """QA (#62): the real queue is bounded, overflow is dropped without blocking the caller, the recorder never runs
    more than one thread, the off switch starts nothing, and the v2 migration keeps an existing record intact."""

    @staticmethod
    def workers():
        return [t for t in threading.enumerate() if t.name == 'fill-record' and t.is_alive()]

    def test_the_real_queue_is_bounded_and_overflow_is_dropped_without_blocking(self):
        self.assertGreater(fills.QUEUE_MAX, 0)
        self.assertEqual(fills._queue.maxsize, fills.QUEUE_MAX)  # the module's own queue, not a test double
        self.assertTrue(fills.drain(10))
        gate = threading.Event()
        extra = 25
        got = []

        def order_path():
            got.extend(fills.observe_fill('okx', 'demo', 'BTC/USDT:USDT', 'buy', 1.0, 1.0, T, fill_id=f'q{i}')
                       for i in range(fills.QUEUE_MAX + extra))
        with patch.object(fills, 'record_fill', side_effect=lambda *a, **kw: gate.wait(30)):
            caller = threading.Thread(target=order_path, daemon=True)
            try:
                caller.start()
                caller.join(5)
                blocked = caller.is_alive()  # a stuck recorder must never make the order path wait for queue space
                waiting = fills._queue.qsize()
            finally:
                gate.set()
                caller.join(30)
                self.assertTrue(fills.drain(30))
        self.assertFalse(blocked)
        self.assertLessEqual(waiting, fills.QUEUE_MAX)
        self.assertGreaterEqual(got.count(False), extra - 1)  # the worker may hold one fill outside the queue
        self.assertEqual((fills.STATS['dropped'], fills.STATS['queued']), (got.count(False), got.count(True)))

    def test_one_worker_thread_however_many_fills_and_callers(self):
        before = len(self.workers())
        with patch.object(fills, 'record_fill'):
            def burst(k):
                for i in range(40):
                    fills.observe_fill('okx', 'demo', 'BTC/USDT:USDT', 'buy', 1.0, 1.0, T, fill_id=f'w{k}-{i}')
            callers = [threading.Thread(target=burst, args=(k,)) for k in range(8)]
            for t in callers:
                t.start()
            for t in callers:
                t.join()
            self.assertTrue(fills.drain(10))
        self.assertEqual(fills.STATS['queued'], 320)
        self.assertLessEqual(len(self.workers()), max(before, 1))  # no thread per fill, no leak across bursts
        self.assertTrue(fills._worker.is_alive())

    def test_the_off_switch_starts_no_thread_queues_nothing_and_creates_no_record(self):
        with patch.dict(os.environ, {'LAB_FILL_RECORD': '0'}), patch.object(fills, '_ensure_worker') as start, \
                patch.object(fills, 'record_fill') as rec:
            for v in ('alpaca', 'kalshi', 'okx', 'bybit'):
                self.assertFalse(fills.observe_fill(v, 'demo', 'X', 'buy', 1.0, 1.0, T, fill_id=v))
            self.assertTrue(fills.drain(5))
        start.assert_not_called()
        rec.assert_not_called()
        self.assertEqual((fills.STATS['queued'], fills.STATS['dropped']), (0, 0))
        self.assertFalse(self.db.exists())
        for off in ('0', 'false', ''):  # anything but 1 is off
            with self.subTest(off), patch.dict(os.environ, {'LAB_FILL_RECORD': off}):
                self.assertFalse(fills.recording())

    def test_the_v2_migration_keeps_every_existing_row_and_its_dedupe(self):
        con = sqlite3.connect(self.db)
        con.execute(fills.SCHEMA)  # the record as the previous release wrote it
        for i in range(30):
            con.execute('INSERT INTO fills(venue, env, symbol, side, price, qty, ts, fill_id, fee, mid, mid_source, slippage, '
                        "slippage_bp, recorded_at) VALUES('okx', 'demo', 'BTC/USDT:USDT', 'buy', ?, 0.01, ?, ?, 0.0005, 100.0, "
                        "'quote', ?, ?, 't')", (100 + i / 100, md.iso(T + i * 60_000), f'old-{i}', i / 100, i))
        con.commit()
        before = [tuple(r) for r in con.execute('SELECT * FROM fills ORDER BY id')]
        con.close()
        con = fills.connect(self.db)
        try:
            after = [tuple(r)[:len(before[0])] for r in con.execute('SELECT * FROM fills ORDER BY id')]
            self.assertEqual(after, before)  # old columns and values untouched
            again = fills.record_fill('okx', 'demo', 'BTC/USDT:USDT', 'sell', 1.0, 1.0, T, fill_id='old-0', mid=1.0, alpha='x', con=con)
            self.assertEqual((again['price'], again['alpha'], again['latency_ms']), (100.0, None, None))  # stored, not rewritten
            new = fills.record_fill('okx', 'demo', 'BTC/USDT:USDT', 'buy', 100.2, 0.01, T + DAY_MS, fill_id='new-1', mid=100.0,
                                    alpha='kalshi-hedge', order_ts=T + DAY_MS - 1000, fee_model=0.001, con=con)
            self.assertEqual((new['alpha'], new['latency_ms'], new['fee_model']), ('kalshi-hedge', 1000.0, 0.001))
        finally:
            con.close()
        con = fills.connect(self.db)  # a second open is a no-op
        cols = [r[1] for r in con.execute('PRAGMA table_info(fills)')]
        con.close()
        self.assertEqual([cols.count(c) for c, _ in fills.EXTRA_COLUMNS], [1] * len(fills.EXTRA_COLUMNS))
        self.assertEqual(len(self.rows()), 31)


DAY_MS = 86_400_000


# ------------------------------------------------------------------ Alpaca and Kalshi: the ledger sync


class MigrationRace(unittest.TestCase):
    """#62 QA finding 1: several connections opening a pre-v2 record at once must all succeed (before the fix one of
    them failed on 'duplicate column name: alpha', and the fill it carried was lost for good)."""

    def test_concurrent_opens_of_an_old_record_all_succeed_and_add_each_column_once(self):
        with tempfile.TemporaryDirectory() as d:
            for trial in range(40):
                db = Path(d) / f'old-{trial}.sqlite'
                con = sqlite3.connect(db)
                con.execute(fills.SCHEMA)  # the record as the previous release wrote it
                con.execute("INSERT INTO fills(venue, env, symbol, side, price, qty, ts, recorded_at, fill_id) "
                            "VALUES('okx','demo','X','buy',1,1,'t','t','old')")
                con.commit()
                con.close()
                barrier, errors = threading.Barrier(8), []

                def open_and_record(i):
                    try:
                        barrier.wait(5)
                        c = fills.connect(db)
                        fills.record_fill('okx', 'demo', 'BTC/USDT:USDT', 'buy', 100.0, 1, T + i, fill_id=f'f{i}', mid=100.0,
                                          alpha='a', con=c)
                        c.close()
                    except Exception as e:  # pragma: no cover - the failure being tested for
                        errors.append(f'{type(e).__name__}: {e}')
                threads = [threading.Thread(target=open_and_record, args=(i,)) for i in range(8)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(30)
                self.assertEqual(errors, [], f'trial {trial}')
                con = sqlite3.connect(db)
                cols = [r[1] for r in con.execute('PRAGMA table_info(fills)')]
                n = con.execute('SELECT COUNT(*) FROM fills').fetchone()[0]
                con.close()
                self.assertEqual([c for c in cols if c in ('alpha', 'order_ts', 'latency_ms', 'fee_model')],
                                 ['alpha', 'order_ts', 'latency_ms', 'fee_model'])
                self.assertEqual(n, 9)  # the old row and all 8 new fills

    def test_other_migration_errors_still_raise(self):
        class Con:
            def __init__(self, real):
                self.real = real

            def execute(self, sql, *a):
                if sql.startswith('ALTER TABLE'):
                    raise sqlite3.OperationalError('database is locked')
                return self.real.execute(sql, *a)
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / 'old.sqlite'
            con = sqlite3.connect(db)
            con.execute(fills.SCHEMA)
            con.close()
            real = sqlite3.connect
            with patch.object(fills.sqlite3, 'connect', side_effect=lambda *a, **k: Con(real(*a, **k))):
                with self.assertRaises(sqlite3.OperationalError):
                    fills.connect(db)


class FakeAlpaca:
    configured = True

    def __init__(self, activities, orders):
        self.activities, self.orders, self.calls = activities, orders, []

    def get(self, path):
        self.calls.append(path)
        if path.startswith('/v2/account/activities/FILL'):
            return self.activities
        if path.startswith('/v2/orders/'):
            return self.orders[path.rsplit('/', 1)[1]]
        raise AssertionError(path)


ACTIVITIES = [
    {'id': 'a1', 'symbol': 'BTCUSD', 'side': 'buy', 'qty': '0.01', 'price': '84000', 'transaction_time': '2026-09-26T00:10:05.5Z', 'order_id': 'o1'},
    {'id': 'a2', 'symbol': 'SPY', 'side': 'sell_short', 'qty': '3', 'price': '600', 'transaction_time': '2026-09-26T14:00:01Z', 'order_id': 'o2'},
    {'id': 'a3', 'symbol': 'QQQ', 'side': 'buy', 'qty': '2', 'price': '500', 'transaction_time': '2026-09-26T14:00:02Z', 'order_id': 'o3'},
]
ORDERS = {'o1': {'client_order_id': 'lab-2026-09-26-crypto-0010-BTCUSD', 'submitted_at': '2026-09-26T00:10:05Z'},
          'o2': {'client_order_id': 'lab-stop-202609261400-trend-sleeve-SPY', 'submitted_at': '2026-09-26T14:00:00.500Z'},
          'o3': {'client_order_id': 'manual-1', 'submitted_at': '2026-09-26T14:00:00Z'}}
JOURNAL = {'sleeves': {'crypto-trend-basket': {'notional': {'BTC/USD': 800.0}}, 'crypto-trend': {'notional': {'BTC/USD': 100.0}},
                       'trend-sleeve-x': {'shares': {'SPY': -3}}}}
KALSHI_FILLS = {'fills': [
    {'fill_id': 'k1', 'ticker': 'KXFED-26OCT-H25', 'book_side': 'bid', 'count_fp': '10', 'yes_price_dollars': '0.53', 'fee_cost': '0.18',
     'created_time': '2026-09-26T12:00:03Z', 'order_id': 'ko1'},
    {'fill_id': 'k2', 'ticker': 'KXFED-26OCT-H25', 'book_side': 'ask', 'count_fp': '4', 'yes_price_dollars': '0.60', 'fee_cost': '0.07',
     'created_time': '2026-09-26T12:30:00Z', 'order_id': 'ko-unknown'}], 'cursor': ''}


class FakeKalshi:
    configured = True

    def __init__(self, *a, **kw):
        pass

    def get(self, path):
        return copy.deepcopy(KALSHI_FILLS)


class LedgerSync(_Recorder):
    def setUp(self):
        super().setUp()
        from lab.trading import live
        from lab.scanners import engine as scanners
        self.scanners_db = self.dir / 'scanners.sqlite'
        con = sqlite3.connect(self.scanners_db)
        from lab.predmarkets import kalshi_trader
        kalshi_trader.schema(con)
        con.execute("INSERT INTO demo_orders(kind, at, scanner, ticker, order_id, status, filled) VALUES('entry', '2026-09-26T12:00:00+00:00', "
                    "'cross_venue', 'KXFED-26OCT-H25', 'ko1', 'filled 10/10', 10)")
        con.commit()
        con.close()
        self.more = [patch.object(ledger, 'DB', self.dir / 'ledger.sqlite'), patch.object(scanners, 'DB', self.scanners_db),
                     patch.object(ledger, '_probe_orders', return_value=set()), patch.object(live, '_journal', return_value=JOURNAL),
                     patch('lab.predmarkets.kalshi_account.Kalshi', FakeKalshi)]
        for p in self.more:
            p.start()

    def tearDown(self):
        fills.drain(10)
        for p in reversed(self.more):
            p.stop()
        super().tearDown()

    def sync(self, api):
        con = ledger._db()
        try:
            with patch('lab.trading.live.Alpaca', return_value=api):
                a = ledger.sync_alpaca(con)
            k = ledger.sync_kalshi(con)
            con.commit()
            return a, k, [dict(r) for r in con.execute('SELECT * FROM fills ORDER BY id')]
        finally:
            con.close()

    def test_every_new_fill_is_recorded_against_mainnet_with_alpha_latency_and_fees(self):
        bars = lambda venue, symbol, tf, n: [md.Bar('2026-09-26T00:10:00.000Z', 83990, 84010, 83980, 84010),
                                              md.Bar('2026-09-26T14:00:00.000Z', 601, 601, 599, 599),
                                              md.Bar('2026-09-26T12:00:00.000Z', 0.52, 0.52, 0.5, 0.5),
                                              md.Bar('2026-09-26T12:30:00.000Z', 0.62, 0.62, 0.6, 0.6)]
        with patch.object(fills, 'bars', side_effect=bars), patch.object(fills, 'now_ms', return_value=md.parse_ms('2026-09-26T15:00:00Z')):
            added = self.sync(FakeAlpaca(ACTIVITIES, ORDERS))
            self.assertTrue(fills.drain(10))
        self.assertEqual(added[:2], (3, 2))
        got = {r['fill_id']: r for r in self.rows()}
        self.assertEqual(set(got), {'a1', 'a2', 'a3', 'k1', 'k2'})
        btc, spy, qqq, k1, k2 = (got[k] for k in ('a1', 'a2', 'a3', 'k1', 'k2'))
        self.assertEqual((btc['venue'], btc['env'], btc['symbol'], btc['ref_venue']), ('alpaca', 'paper', 'BTC/USD', 'alpaca'))
        self.assertEqual((btc['mid'], btc['mid_source']), (84000.0, 'bar_1m'))
        self.assertEqual(btc['alpha'], 'crypto-trend+crypto-trend-basket')  # a session order nets the sleeves that hold it
        self.assertEqual(btc['latency_ms'], 500.0)
        self.assertAlmostEqual(btc['fee_model'], 0.01 * 84000 * ledger.CRYPTO_FEE)  # the 25 bp model; Alpaca reports no fee
        self.assertIsNone(btc['fee'])
        # critique round 4, rank 15: a stop is never credited to the post-trade holder ('trend-sleeve-x'); with no split
        # record and a client id ('trend-sleeve') that names no known sleeve, it is unattributed (lab.accounting.ledger.stop_alpha)
        self.assertEqual((spy['side'], spy['qty'], spy['alpha'], spy['latency_ms'], spy['fee_model']), ('sell', 3.0, 'unattributed', 500.0, 0.0))
        # review of #747, finding 3: the reason is stored with the label and served on the fill row; other fills have none
        why = "no split record, and the stop client id names no known sleeve ('trend-sleeve')"
        self.assertEqual((spy['alpha_basis'], btc['alpha_basis'], qqq['alpha_basis']), (why, None, None))
        from lab.marketdata import execution
        self.assertEqual([(r['alpha'], r['alpha_basis']) for r in execution.fill_fields([{'venue': 'alpaca', 'id': 'a2'}], db=self.db)],
                         [('unattributed', why)])
        self.assertAlmostEqual(spy['slippage'], 0.0)  # sold at 600 against a 600 mid
        self.assertIsNone(qqq['alpha'])  # not an order the bot placed
        self.assertEqual((k1['venue'], k1['env'], k1['side'], k1['alpha'], k1['fee']), ('kalshi', 'demo', 'buy', 'cross_venue', 0.18))
        self.assertAlmostEqual(k1['slippage'], 0.02)  # bought YES at 0.53 against a 0.51 production mid: 2c worse
        self.assertEqual(k1['latency_ms'], 3000.0)
        self.assertAlmostEqual(k1['fee_model'], 0.1744)  # ceil(0.07 x 10 x 0.53 x 0.47) to $0.0001
        self.assertEqual((k2['side'], k2['alpha']), ('sell', None))
        # a second sync finds nothing new and queues nothing
        queued = fills.STATS['queued']
        self.assertEqual(self.sync(FakeAlpaca(ACTIVITIES, ORDERS))[:2], (0, 0))
        self.assertEqual(fills.STATS['queued'], queued)

    def test_a_raising_record_fill_leaves_the_sync_and_its_fills_unchanged(self):
        """#12 isolation, ledger side: the same activities give the same ledger rows and counts with recording off,
        with record_fill raising, and with the order lookup raising."""
        with patch.dict(os.environ, {'LAB_FILL_RECORD': '0'}):
            baseline = self.sync(FakeAlpaca(ACTIVITIES, ORDERS))
        for name, ctx in (('record_fill raises', patch.object(fills, 'record_fill', side_effect=boom)),
                          ('observe_fill raises', patch.object(fills, 'observe_fill', side_effect=boom))):
            with self.subTest(name), ctx:
                os.remove(ledger.DB)
                got = self.sync(FakeAlpaca(ACTIVITIES, ORDERS))
                fills.drain(10)
                self.assertEqual(got, baseline)
        self.assertEqual(self.rows(), [])


# ------------------------------------------------------------------ OKX demo perps: the order path itself


class PerpsOrderPathIsolation(_Recorder):
    """#12 isolation, perps side: the real ``perps.cycle`` (real ccxt okx class, recorded replies) sends the same
    orders, with the same sizes and prices, and returns the same result whether recording is off, raises or hangs."""

    def harness(self):
        from lab.venues.ccxt_venue import CcxtVenue
        d = Path(tempfile.mkdtemp(dir=self.tmp.name))
        http = OkxHttp()
        venue = CcxtVenue('okx', env='demo', kind='perp', keys=KEYS, cache_dir=d / 'cache', baseline_dir=d / 'venues')
        venue.ex.enableRateLimit = False
        venue.ex.session.request = http.request
        return d, http, perps.OkxPerps(venue)

    def run_two_cycles(self):
        """Cycle 1 quotes BTC; its order then fills (fills-history); cycle 2 records that fill and quotes again."""
        d, http, okx = self.harness()
        env = {'OKX_PERPS_TRADE': '1', 'KALSHI_PERPS_TRADE': '0', 'PERPS_BUDGET_USD': '5000', 'PERPS_WHOLE_CONTRACTS': '',
               'PERPS_MIRROR': '1', 'PERPS_VENUE': 'okx'}
        with patch.object(perps, 'LIVE_DIR', d / 'live'), patch.dict(perps._CLIENTS, clear=True), patch.dict(perps._UNKNOWN, clear=True), \
                patch.dict(perps._LEVERAGE_SET, clear=True), patch.dict(os.environ, env), \
                patch.object(perps, 'new_client_id', side_effect=[f'lab{i:028x}' for i in range(1, 9)]):
            go = lambda: perps.cycle(execute=True, now=NOW, okx=okx, exposure_fn=lambda now: ({'BTC-USD': 0.05}, set(), None),
                                     journal={'runs': [], 'sleeves': {}})
            first = go()
            http.fills = json.loads(json.dumps(REC['synthetic']['fills_history']).replace('{clOrdId}', first['trades'][0]['client_id']))
            t0 = time.monotonic()
            second = go()
            elapsed = time.monotonic() - t0
            log = perps.fills_log('okx').read_text()
        strip = lambda out: {k: v for k, v in out.items() if k != 'account'}
        return [strip(first), strip(second)], list(http.sent), log, elapsed

    def test_record_fill_raising_or_hanging_changes_no_order_and_no_result(self):
        with patch.dict(os.environ, {'LAB_FILL_RECORD': '0'}):
            base_out, base_sent, base_log, _ = self.run_two_cycles()
        self.assertTrue(base_sent)
        self.assertEqual(len(base_out[1]['fills']), 1)  # the scenario really has a fill to record
        release = threading.Event()

        def hang(*a, **kw):
            release.wait(30)
            raise TimeoutError('mainnet read hung')
        for name, fake in (('raises', boom), ('hangs', hang)):
            with self.subTest(name), patch.object(fills, 'record_fill', side_effect=fake) as rec:
                out, sent, log, elapsed = self.run_two_cycles()
                self.assertEqual(sent, base_sent)  # same orders, sizes, prices, client ids, in the same order
                self.assertEqual(out, base_out)    # same result: trades, statuses, fills
                self.assertEqual(log, base_log)    # the venue's own fill log is untouched
                self.assertLess(elapsed, 2.0)      # a hung recorder does not hold the cycle
                release.set()
                self.assertTrue(fills.drain(10))
                self.assertGreaterEqual(rec.call_count, 1)  # the fill did reach the recorder
                release.clear()
        self.assertEqual(self.rows(), [])  # nothing half-written

    def test_observe_fill_raising_at_the_call_site_changes_nothing(self):
        with patch.dict(os.environ, {'LAB_FILL_RECORD': '0'}):
            base = self.run_two_cycles()[:3]
        with patch.object(fills, 'observe_fill', side_effect=boom):
            self.assertEqual(self.run_two_cycles()[:3], base)

    def test_the_perps_fill_is_recorded_against_the_okx_mainnet_mid(self):
        q = md.Ticker('okx', 'BTC/USDT:USDT', 83980.0, 83980.2, ts=T)
        with patch.object(fills, 'quote', return_value=q) as quote, patch.object(fills, 'now_ms', return_value=1790358030000 + 30_000):
            self.run_two_cycles()
            self.assertTrue(fills.drain(10))
        quote.assert_called_with('okx', 'BTC/USDT:USDT')
        row = self.rows()[0]
        self.assertEqual((row['venue'], row['env'], row['symbol'], row['side'], row['mid_source']), ('okx', 'demo', 'BTC/USDT:USDT', 'sell', 'quote'))
        self.assertAlmostEqual(row['qty'], 0.01)  # 1 contract x 0.01 BTC: coins, not contracts
        self.assertAlmostEqual(row['slippage_bp'], (83980.1 - 83977.3) / 83980.1 * 1e4)  # sold below mainnet: worse, positive
        self.assertEqual(row['alpha'], 'kalshi-hedge')
        self.assertAlmostEqual(row['fee_model'], 0.01 * 83977.3 * 2 / 1e4)  # a maker fill at OKX's 2 bp


if __name__ == '__main__':
    unittest.main()

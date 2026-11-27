"""lab/core/notifications.py (#490 step 1): order and system events normalized into the frozen contract ``notify-1``.

Synthetic fixtures only, written with the real writers where they exist (``lab.accounting.ledger._db``'s schema,
``lab.predmarkets.kalshi_trader.schema``, ``lab.predmarkets.paper_book.schema``, ``lab.accounting.fill_nav.record_split``/``flush_splits``,
``lab.trading.live.restore_fence`` for the marker), so the shapes match production. Proves: a submission is never a fill;
every partial fill is its own event with its own execution size and no invented cumulative; a timeout is uncertain and
only 4xx is a rejection; a cancel request is not a confirmation; incidents group repeats and resolve only on a fresh,
confirmed recovery; a missing file is ``unavailable``; ids are idempotent across a re-run, a restart and a lost state;
the cursor is stable while new events arrive; rotation bounds hold; no raw id or token survives in any field;
simulated and shadow rows never appear as broker activity; and the query makes no network call.
"""
from __future__ import annotations

import ast
import base64
import contextlib
import fnmatch
import importlib.util
import json
import os
import random
import re
import socket
import sqlite3
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from lab.predmarkets import kalshi_trader, paper_book
from lab.accounting import fill_nav, ledger
from lab.scanners import engine as scanners
from lab.core import notifications as n

T0 = datetime(2026, 9, 28, 14, 0, tzinfo=timezone.utc)
ISO = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00$')
OBSERVED = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}\+00:00$')  # the save time, in microseconds
DECIMAL = re.compile(r'^-?\d+(\.\d+)?$')


def iso(t: datetime) -> str:
    return t.isoformat(timespec='seconds')


def job(at=None, error=None, value=None, runs=1) -> dict:
    """One entry of terminal/scheduler.py's JOBS, as run_job leaves it."""
    return {'value': value, 'at': iso(at) if at else None, 'error': error, 'seconds': 0.1, 'runs': runs}


class Desk:
    """A live dir with the lab's files, written the way the lab writes them, and a notification store beside it."""

    def __init__(self, root: Path):
        self.live = root / 'live'
        self.live.mkdir()
        self.store = self.live / 'notifications'
        self._journal: dict = {}

    # -- sources

    def activity(self, at: datetime, kind: str, message: str, **data) -> None:
        event = {'at': iso(at), 'kind': kind, 'message': message, **({'data': data} if data else {})}
        with (self.live / 'activity.jsonl').open('a') as f:  # lab/core/activity.py's line
            f.write(json.dumps(event, default=str) + '\n')

    def ledger_fill(self, fill_id, venue, symbol, side, qty, price, at, order_id, tag='strategy') -> None:
        with patch.object(ledger, 'DB', self.live / 'ledger.sqlite'):
            con = ledger._db()  # the real schema (and its v2 marker)
        con.execute(ledger.INSERT_FILL, (fill_id, venue, symbol, side, qty, price, 0.0, iso(at), order_id, tag, ledger.LEGACY[venue]))
        con.commit()
        con.close()

    def split(self, cid, symbol, side, qty=None, notional=None, error=None, at=T0, path='equity_session',
              frac=None, status='accepted') -> None:
        """One order sent by lab.trading.live, recorded by the real split writer (fill_nav.record_split + flush_splits)."""
        journal: dict = {}
        order = {'client_order_id': cid, 'symbol': symbol, 'side': side, 'type': 'market', 'time_in_force': 'day',
                 **({'qty': qty} if qty is not None else {}), **({'notional': notional} if notional is not None else {})}
        result = None if error else {'id': f'broker-{cid}', 'status': status}
        fill_nav.record_split(journal, order, 'shares', iso(at), frac or {'etf-sma-trend': 1.0}, result, error, 100.0,
                              capture={'path': path})
        fill_nav.flush_splits(journal, self.live)

    def journal(self, **fields) -> None:
        self._journal.update(fields)
        (self.live / 'state.json').write_text(json.dumps(self._journal))

    def kalshi_db(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.live / 'scanners.sqlite')
        kalshi_trader.schema(con)  # the real demo_orders table
        return con

    def demo_order(self, **row) -> int:
        con = self.kalshi_db()
        row = {'kind': 'entry', 'signal_id': None, 'at': iso(T0), 'scanner': 'ai_forecast', 'ticker': 'KXBTCD-26SEP2817-T65000',
               'event': 'KXBTCD-26SEP2817', 'side': 'yes', 'contracts': 5, 'limit_price': 0.42, 'shard': 0, 'order_id': None,
               'status': 'error', 'filled': 0.0, 'avg_price': None, 'reason': '', 'closed_at': None, **row}
        cols = ', '.join(row)
        cur = con.execute(f'INSERT INTO demo_orders({cols}) VALUES({", ".join("?" * len(row))})', tuple(row.values()))
        con.commit()
        con.close()
        return cur.lastrowid

    def update_demo_order(self, rid: int, **fields) -> None:
        con = self.kalshi_db()
        con.execute(f"UPDATE demo_orders SET {', '.join(f'{k}=?' for k in fields)} WHERE id=?", (*fields.values(), rid))
        con.commit()
        con.close()

    def perps_fill(self, vid='okx', **row) -> None:
        row = {'at': iso(T0), 'venue': f'{vid}_demo', 'label': 'OKX demo: demo fills, not evidence of an edge',
               'fill_id': 'f1', 'order_id': 'o1', 'client_id': 'labp1', 'symbol': 'BTC/USDT:USDT', 'ticker': 'BTC-USDT-SWAP',
               'product': 'BTC-USD', 'side': 'buy', 'contracts': 3, 'coins': 0.03, 'price': 65000.5, 'fee': -0.1,
               'ts': int(T0.timestamp() * 1000), 'alpha': 'crypto-trend', **row}
        with (self.live / f'{vid}_perps_fills.jsonl').open('a') as f:  # lab/trading/perps.py record_fills' row
            f.write(json.dumps(row, default=str) + '\n')

    def fence_marker(self, at=T0) -> None:
        (self.live / 'restore-fence.json').write_text(json.dumps({
            'schema': 'restore-fence/v1', 'status': 'restored', 'fenced_at': iso(at), 'restored_at': iso(at),
            'backup': {'key': 'backups/2026-09-27.tar.gz', 'created_at': iso(at - timedelta(hours=8)), 'commit': 'abc1234',
                       'archive_sha256': 'f' * 64}}))

    def scanner_stop(self, series='KXWTI', events=20, mean=-0.076, at=T0) -> None:
        """A latched scanner early stop, written by lab.scanners.engine.latch_stops into scanners.sqlite ``stops``."""
        with patch.object(scanners, 'DB', self.live / 'scanners.sqlite'), patch.object(scanners.activity, 'log'):
            con = scanners._db()
            scanners.latch_stops(con, {'asset_fair': {'by_series': {series: {'events': events, 'mean_pnl': mean}}}}, at)
            con.commit()
            con.close()

    def fence_log(self, status, at, **row) -> None:
        with (self.live / 'restore-fence.jsonl').open('a') as f:  # lab/trading/live_fence.py _fence_log's record
            f.write(json.dumps({'status': status, 'at': iso(at), **row}) + '\n')

    # -- the library

    def refresh(self, jobs=None, now=T0, fence=None, reader=None):
        return n.refresh(jobs, live_dir=self.live, store_dir=self.store, now=now, service_env='production',
                         fence_reader=reader or (lambda _: fence))

    def query(self, **kw):
        return n.query(store_dir=self.store, now=kw.pop('now', T0 + timedelta(minutes=1)), **kw)

    def items(self, category='all', now=None) -> list[dict]:
        out, cursor = [], None
        while True:
            r = self.query(cursor=cursor, limit=200, category=category, now=now or T0 + timedelta(minutes=1))
            out += r['items']
            cursor = r['next_cursor']
            if not cursor:
                return out

    def types(self, **kw) -> list[str]:
        return sorted(e['type'] for e in self.items(**kw))

    def desk_cp(self, sid) -> dict:
        return json.loads((self.store / 'state.json').read_text())['checkpoints'][sid]

    def desk_state(self) -> dict:
        return json.loads((self.store / 'state.json').read_text())

    def source(self, sid, now=None) -> dict:
        return next(s for s in self.query(now=now or T0 + timedelta(minutes=1))['sources'] if s['id'] == sid)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.desk = Desk(Path(self.tmp.name))
        n._FILE_CACHE.clear()

    def assert_contract(self, resp: dict) -> None:
        """Every field of the response and of each event, typed as notify-1 freezes it."""
        self.assertEqual(set(resp), {'contract', 'generated_at', 'items', 'next_cursor', 'sources', 'coverage'})
        self.assertEqual(resp['contract'], 'notify-1')
        self.assertRegex(resp['generated_at'], ISO)
        self.assertEqual(set(resp['coverage']), {'since', 'truncated'})
        self.assertIsInstance(resp['coverage']['truncated'], bool)
        self.assertEqual([s['id'] for s in resp['sources']], list(n.SOURCES))
        for s in resp['sources']:
            self.assertEqual(set(s), {'id', 'status', 'as_of', 'error_code'})
            self.assertIn(s['status'], n.SOURCE_STATUSES)
            self.assertTrue(s['as_of'] is None or ISO.match(s['as_of']))
            self.assertTrue(s['error_code'] is None or s['error_code'] in n.ERROR_CODES)
        keys = [(e['observed_at'], e['id']) for e in resp['items']]
        self.assertEqual(keys, sorted(keys, reverse=True), 'newest first by observed_at then id')
        for e in resp['items']:
            self.assertEqual(tuple(e), n.EVENT_FIELDS)
            self.assertEqual(e['category'], 'orders' if e['type'] in n.ORDER_TYPES else 'system')
            self.assertIn(e['type'], n.ORDER_TYPES + n.SYSTEM_TYPES)
            self.assertIn(e['severity'], n.SEVERITIES)
            self.assertTrue(e['id'].startswith(e['source_id'] + ':'), e['id'])
            self.assertIn(e['source_id'], n.SOURCES)
            self.assertRegex(e['observed_at'], OBSERVED)
            self.assertTrue(e['occurred_at'] is None or ISO.match(e['occurred_at']))
            self.assertEqual(e['time_basis'], 'source' if e['occurred_at'] else 'observed')
            self.assertIn(e['service_env'], n.SERVICE_ENVS)
            self.assertTrue(e['execution_env'] is None or e['execution_env'] in ('paper', 'demo'), e)
            self.assertTrue(e['account_key'] is None or e['account_key'] in n.ACCOUNTS)
            self.assertTrue(e['side'] is None or e['side'] in ('buy', 'sell'))
            self.assertIsInstance(e['message'], str)
            self.assertTrue(0 < len(e['message']) <= 280)
            self.assertTrue(e['order_ref'] is None or re.fullmatch(r'~[0-9a-f]{12}', e['order_ref']))
            for q in ('qty', 'filled_qty'):
                self.assertTrue(e[q] is None or DECIMAL.match(e[q]), (q, e[q]))
            self.assertTrue(e['incident_state'] in (None, 'open', 'resolved'))
            self.assertEqual(e['incident_state'] is None, e['incident_id'] is None)
            if e['target'] is not None:
                self.assertEqual(set(e['target']), {'tab', 'anchor'})
                self.assertIn(e['target']['tab'], n.TABS)

    def refresh_and_check(self, **kw):
        out = self.desk.refresh(**kw)
        self.assert_contract(self.desk.query(now=kw.get('now', T0) + timedelta(minutes=1)))
        return out


class TestCoverage(Base):
    def test_a_missing_source_file_is_unavailable_not_an_empty_list(self):
        # Before any refresh: nothing is claimed, every source says why.
        r = self.desk.query()
        self.assert_contract(r)
        self.assertEqual(r['items'], [])
        self.assertEqual({s['status'] for s in r['sources']}, {'unavailable'})
        self.assertEqual({s['error_code'] for s in r['sources']}, {'not_refreshed'})
        self.assertEqual(r['coverage'], {'since': None, 'truncated': False})
        # An empty live dir: every file source is unavailable (missing), the jobs were not handed over, and the sources
        # with no structured record are declared as such.
        self.refresh_and_check()
        for sid in ('activity', 'ledger:alpaca-strategy', 'ledger:kalshi-demo', 'ledger:okx-demo', 'ledger:bybit-demo',
                    'orders:alpaca-strategy', 'settlements:alpaca-strategy', 'orders:kalshi-demo', 'protection', 'kill',
                    'reconciliation'):
            self.assertEqual(self.desk.source(sid), {'id': sid, 'status': 'unavailable', 'as_of': None, 'error_code': 'missing'})
        self.assertEqual(self.desk.source('jobs')['error_code'], 'not_provided')
        self.assertEqual(self.desk.source('venue:okx-demo')['error_code'], 'not_provided')
        self.assertEqual(self.desk.source('ledger:kalshi-demo-perps')['error_code'], 'no_structured_source')
        self.assertEqual(self.desk.source('orders:binance-testnet')['error_code'], 'no_order_path')
        # An existing, empty file is a source with no events: ok, not unavailable.
        (self.desk.live / 'activity.jsonl').write_text('')
        self.desk.refresh(now=T0 + timedelta(minutes=1))
        self.assertEqual(self.desk.source('activity', now=T0 + timedelta(minutes=2))['status'], 'ok')
        self.assertEqual(self.desk.items(), [])

    def test_an_unreadable_source_is_an_error_and_its_own_incident(self):
        (self.desk.live / 'ledger.sqlite').write_bytes(b'not a database' * 100)
        for i in range(2):
            self.desk.refresh(now=T0 + timedelta(minutes=i))
        self.assertEqual(self.desk.source('ledger:alpaca-strategy')['status'], 'error')
        failing = [e for e in self.desk.items() if e['type'] == 'source_failing']
        self.assertEqual(sorted(e['source_id'] for e in failing), ['ledger:alpaca-strategy', 'ledger:kalshi-demo'])
        self.assertTrue(all(e['severity'] == 'actionable' and e['incident_state'] == 'open' for e in failing))
        (self.desk.live / 'ledger.sqlite').unlink()
        self.desk.ledger_fill('F1', 'alpaca', 'SPY', 'buy', 1, 500.0, T0, 'O1')
        self.desk.refresh(now=T0 + timedelta(minutes=5))
        recovered = [e for e in self.desk.items() if e['type'] == 'source_recovered']
        self.assertEqual({e['incident_id'] for e in recovered}, {e['incident_id'] for e in failing})
        self.assertEqual({e['incident_state'] for e in self.desk.items() if e['type'] == 'source_failing'}, {'resolved'})

    def test_a_source_not_refreshed_for_a_while_is_stale(self):
        (self.desk.live / 'activity.jsonl').write_text('')
        self.desk.refresh()
        self.assertEqual(self.desk.source('activity', now=T0 + timedelta(minutes=5))['status'], 'ok')
        late = self.desk.source('activity', now=T0 + n.STALE_AFTER + timedelta(minutes=1))
        self.assertEqual((late['status'], late['error_code'], late['as_of']), ('stale', 'not_refreshed', iso(T0)))


class TestOrders(Base):
    def test_submission_is_never_a_fill(self):
        d = self.desk
        d.activity(T0, 'trade', 'open session: submitted 2 orders: buy 3 SPY, sell $120.5 BTC/USD (1 rejected)', run='r1',
                   venue='alpaca', symbols=['SPY', 'BTCUSD'])
        d.activity(T0, 'trade', 'Kalshi demo orders: buy 5 YES Bitcoin above 65k @ ≤0.42 (resting, filled 0/5)',
                   venue='kalshi_demo', symbols=['KXBTCD-26SEP2817-T65000'])
        d.activity(T0, 'trade', 'Stop-loss: crypto-trend sold 0.5 BTC/USD at ~60000 (stop 61000); re-entry waits for a fresh signal',
                   venue='alpaca', symbols=['BTCUSD'])
        # Fill reports without a fill id, an exit covered per order, a failed stop check: no event at all.
        d.activity(T0, 'trade', 'Kalshi demo fill: 5 YES Bitcoin above 65k @ 0.42', venue='kalshi_demo', symbols=['KXBTCD-26SEP2817-T65000'])
        d.activity(T0, 'trade', 'Kalshi demo exit: sell 5 YES Bitcoin above 65k at ≥0.60 (model value 0.55): filled 0',
                   venue='kalshi_demo', symbols=['KXBTCD-26SEP2817-T65000'])
        d.activity(T0, 'trade', 'Perps (OKX demo): filled buy 3 BTC-USDT-SWAP at 65000 (mid 65001, -0.2 bp)', venue='okx_demo',
                   symbols=['BTC-USDT-SWAP'])
        d.activity(T0, 'trade', 'Stop check failed: ReadTimeout', venue='alpaca', symbols=[])
        self.refresh_and_check()
        items = self.desk.items()
        # The stop line gives nothing: a stop's sell comes from its own split record (#515 F6).
        self.assertEqual([e['type'] for e in items], ['order_submitted'] * 2)
        session = next(e for e in items if 'session' in e['message'])
        self.assertEqual((session['account_key'], session['execution_env'], session['venue']), ('alpaca:strategy', 'paper', 'alpaca'))
        self.assertIn('buy 3 SPY, sell $120.5 BTC/USD', session['message'])
        self.assertIn('1 reported a submission error', session['message'])  # the aggregate's "rejected" may be a timeout
        self.assertNotIn('rejected', session['message'])
        self.assertIsNone(session['qty'])  # an aggregate has no one requested quantity
        self.assertFalse(any('stop-loss' in e['message'] for e in items))
        kalshi = next(e for e in items if e['account_key'] == 'kalshi:demo')
        self.assertEqual((kalshi['symbol'], kalshi['execution_env']), ('KXBTCD-26SEP2817-T65000', 'demo'))

    def test_a_line_without_a_venue_gets_no_account_and_no_environment(self):
        self.desk.activity(T0, 'trade', 'open session: submitted 1 order: buy 3 SPY')
        self.refresh_and_check()
        [e] = self.desk.items()
        self.assertEqual((e['account_key'], e['execution_env'], e['venue']), (None, None, None))
        self.assertEqual((e['symbol'], e['side'], e['qty']), ('SPY', 'buy', '3'))

    def test_timeout_is_uncertain_and_only_4xx_is_a_rejection(self):
        d = self.desk
        d.split('lab-open-1', 'SPY', 'buy', qty=3, error=TimeoutError('The read operation timed out'))
        d.split('lab-open-2', 'QQQ', 'buy', qty=2, error=urllib.error.HTTPError('u', 422, 'Unprocessable Entity', {}, None))
        d.split('lab-open-3', 'IWM', 'sell', qty=4, error=urllib.error.HTTPError('u', 503, 'Service Unavailable', {}, None))
        d.split('lab-stop-4', 'BTC/USD', 'sell', qty=0.5, error=ConnectionResetError('reset'), path='intraday_stop',
                frac={'crypto-trend': 1.0})
        d.split('lab-open-5', 'DIA', 'buy', qty=1)  # accepted: the activity aggregate reports the submission
        d.demo_order(signal_id='s1', reason='order: The read operation timed out')
        d.demo_order(signal_id='s2', reason='order: kalshi demo POST /portfolio/orders -> 400: {"error": "invalid price"}')
        d.demo_order(kind='exit', signal_id=None, status='exit not filled', closed_at=iso(T0),
                     reason='model value 0.55; error: kalshi demo POST /portfolio/events/orders -> 503: {"error": "busy"}')
        d.activity(T0, 'trade', 'Perps (OKX demo): buy 3 BTC-USDT-SWAP (crypto trend sleeves want +0.0300; state unknown: '
                   'ReadTimeout; coin held until found by client id)', venue='okx_demo', symbols=['BTC-USDT-SWAP'])
        d.activity(T0, 'trade', 'Perps (OKX demo): sell 2 ETH-USDT-SWAP (unwind; error: InsufficientFunds: okx '
                   '{"code":"51008","msg":"Order failed. Insufficient margin"})', venue='okx_demo', symbols=['ETH-USDT-SWAP'])
        d.activity(T0, 'trade', 'Perps (OKX demo): buy 1 SOL-USD-SWAP (crypto trend sleeves want +1.0000; error: leverage not '
                   'set (ExchangeError: okx 51000))', venue='okx_demo', symbols=['SOL-USD-SWAP'])
        d.activity(T0, 'trade', 'Perps (OKX demo): hold 0 SOL-USDT-SWAP (crypto trend sleeves want +1.0000; held: funding)',
                   venue='okx_demo', symbols=['SOL-USDT-SWAP'])
        self.refresh_and_check()
        by = {(e['source_id'], e['symbol']): e for e in self.desk.items()}
        self.assertEqual(by[('orders:alpaca-strategy', 'SPY')]['type'], 'order_uncertain')
        self.assertIn('TimeoutError', by[('orders:alpaca-strategy', 'SPY')]['message'])
        self.assertEqual((by[('orders:alpaca-strategy', 'QQQ')]['type'], by[('orders:alpaca-strategy', 'QQQ')]['status']),
                         ('order_rejected', 'rejected'))
        self.assertIn('HTTP 422', by[('orders:alpaca-strategy', 'QQQ')]['message'])
        self.assertEqual(by[('orders:alpaca-strategy', 'IWM')]['type'], 'order_uncertain')  # a 5xx may still have placed it
        stop = by[('orders:alpaca-strategy', 'BTC/USD')]
        self.assertEqual((stop['type'], stop['strategy'], stop['qty']), ('order_uncertain', 'crypto-trend', '0.5'))
        self.assertIn('stop-loss order', stop['message'])
        self.assertNotIn(('orders:alpaca-strategy', 'DIA'), by)
        kalshi = sorted((e['type'], e['side']) for e in self.desk.items() if e['source_id'] == 'orders:kalshi-demo')
        self.assertEqual(kalshi, [('order_rejected', 'buy'), ('order_uncertain', 'buy'), ('order_uncertain', 'sell')])
        self.assertEqual(by[('activity', 'BTC-USDT-SWAP')]['type'], 'order_uncertain')
        self.assertEqual((by[('activity', 'ETH-USDT-SWAP')]['type'], by[('activity', 'ETH-USDT-SWAP')]['status']),
                         ('order_rejected', 'rejected'))  # the venue's own refusal (#515 F3)
        self.assertIn('InsufficientFunds', by[('activity', 'ETH-USDT-SWAP')]['message'])
        self.assertEqual((by[('activity', 'SOL-USD-SWAP')]['type'], by[('activity', 'SOL-USD-SWAP')]['status']),
                         ('order_failed', 'failed'))  # no order was sent: the leverage call failed first
        self.assertNotIn(('activity', 'SOL-USDT-SWAP'), by)  # a held coin sent no order
        for e in self.desk.items():
            self.assertNotEqual(e['type'], 'fill')
            if e['type'] in ('order_uncertain', 'order_rejected', 'order_failed'):
                self.assertEqual(e['severity'], 'actionable')

    def test_a_cancel_request_is_not_a_cancel_confirmation(self):
        d = self.desk
        d.activity(T0, 'trader', 'Cancelled 2 orders unfilled after 15 min: BTC/USD, ETH/USD; the next session re-plans from '
                   'actual positions', venue='alpaca')
        rid = d.demo_order(signal_id='s1', order_id='ko-1', status='cancelled after 30 min, filled 0/5 so far (final count not read yet)')
        self.refresh_and_check()
        self.assertEqual(self.desk.types(), ['cancel_requested', 'cancel_requested'])
        kalshi = next(e for e in self.desk.items() if e['source_id'] == 'orders:kalshi-demo')
        self.assertIsNone(kalshi['filled_qty'])  # the final count was not read: nothing is claimed
        # The exchange's own terminal status confirms it: only then cancel_confirmed, with its confirmed count.
        d.update_demo_order(rid, status='canceled, nothing filled', closed_at=iso(T0 + timedelta(minutes=5)))
        self.refresh_and_check(now=T0 + timedelta(minutes=5))
        self.assertEqual(self.desk.types(), ['cancel_confirmed', 'cancel_requested', 'cancel_requested'])
        confirmed = next(e for e in self.desk.items() if e['type'] == 'cancel_confirmed')
        self.assertEqual((confirmed['filled_qty'], confirmed['qty'], confirmed['status']), ('0', '5', 'canceled'))
        # A failed cancel leaves the order's state unknown.
        d.demo_order(signal_id='s2', order_id='ko-2', status='cancel failed: HTTP 503')
        self.refresh_and_check(now=T0 + timedelta(minutes=6))
        self.assertIn('order_uncertain', self.desk.types())


class TestQuantities(Base):
    """Coordinator's clarification: a fill's ``qty`` is its own execution; ``filled_qty`` only from an order record."""

    def test_a_partial_fill_without_a_confirmed_cumulative_has_null_filled_qty(self):
        self.desk.ledger_fill('F1', 'alpaca', 'MSFT', 'buy', 3, 412.35, T0, 'O1')
        self.refresh_and_check()
        [e] = self.desk.items()
        self.assertEqual((e['type'], e['qty'], e['filled_qty'], e['status']), ('fill', '3', None, None))
        self.assertIn('bought 3 MSFT @ 412.35', e['message'])  # the price the broker recorded for this execution
        self.assertNotIn('complete', e['message'])
        self.assertEqual((e['account_key'], e['execution_env'], e['time_basis'], e['occurred_at']),
                         ('alpaca:strategy', 'paper', 'source', iso(T0)))

    def test_two_partials_each_carry_their_own_execution_qty(self):
        self.desk.ledger_fill('F1', 'alpaca', 'MSFT', 'buy', 0.4, 412.35, T0, 'O1')
        self.desk.ledger_fill('F2', 'alpaca', 'MSFT', 'buy', 0.6, 412.40, T0 + timedelta(seconds=5), 'O1')
        self.refresh_and_check()
        fills = sorted(self.desk.items(), key=lambda e: e['occurred_at'])
        self.assertEqual([(e['type'], e['qty'], e['filled_qty']) for e in fills], [('fill', '0.4', None), ('fill', '0.6', None)])
        self.assertEqual(len({e['id'] for e in fills}), 2)
        self.assertEqual(len({e['order_ref'] for e in fills}), 1)  # the same order, under one pseudonym
        self.assertIn('@ 412.4', fills[1]['message'])

    def test_a_confirmed_cumulative_comes_from_an_order_record(self):
        d = self.desk
        d.split('lab-open-9', 'SPY', 'buy', qty=5)
        d.journal(fill_book={'settled': []})
        d.refresh()  # the settlements' baseline (their entries have no times; #515 F8)
        d.journal(fill_book={'settled': [{'order': 'lab-open-9', 'symbol': 'SPY', 'status': 'canceled', 'filled': 2.0,
                                          'price': 500.0, 'fee': 0.0, 'fee_basis': 'commission-free'}]})
        d.demo_order(kind='exit', order_id='ko-3', status='sold 3/5', filled=3.0, contracts=5, closed_at=iso(T0))
        self.refresh_and_check()
        cancel = next(e for e in self.desk.items() if e['type'] == 'cancel_confirmed')
        self.assertEqual((cancel['qty'], cancel['filled_qty'], cancel['source_id']), ('5', '2', 'settlements:alpaca-strategy'))
        exit_ = next(e for e in self.desk.items() if e['source_id'] == 'orders:kalshi-demo')
        self.assertEqual((exit_['type'], exit_['qty'], exit_['filled_qty'], exit_['side']), ('order_submitted', '5', '3', 'sell'))

    def test_the_ledger_crypto_buy_is_restored_to_its_execution_size(self):
        self.desk.ledger_fill('F1', 'alpaca', 'BTCUSD', 'buy', 0.1 * (1 - ledger.CRYPTO_FEE), 65000.0, T0, 'O1')
        self.desk.ledger_fill('F2', 'alpaca', 'BTCUSD', 'sell', 0.05, 65100.0, T0, 'O2')
        self.refresh_and_check()
        self.assertEqual(sorted(e['qty'] for e in self.desk.items()), ['0.05', '0.1'])

    def test_fill_prices_only_when_the_source_records_them(self):
        d = self.desk
        d.ledger_fill('K1', 'kalshi', 'KXBTCD-26SEP2817-T65000', 'buy', 5, 0.42, T0, 'KO1', tag='probe')
        d.perps_fill(fill_id='P1', price=65000.5)
        d.perps_fill(fill_id='P2', price=None)
        self.refresh_and_check()
        msg = {e['source_id'] + (e['qty'] or ''): e['message'] for e in self.desk.items()}
        # No bot order behind it (a probe): the YES book it executed on and its YES price, and no side (#515 F2).
        self.assertIn('5 contracts KXBTCD-26SEP2817-T65000 filled on the YES bid (bought YES or sold NO) at a YES price '
                      'of $0.42', msg['ledger:kalshi-demo5'])
        perps = [e for e in self.desk.items() if e['source_id'] == 'ledger:okx-demo']
        self.assertEqual(sorted('@' in e['message'] for e in perps), [False, True])
        self.assertTrue(all(e['execution_env'] == 'demo' and e['account_key'] == 'okx:demo' for e in perps))
        self.assertTrue(all(e['qty'] == '3' and 'contracts' in e['message'] for e in perps))


class TestSystem(Base):
    def jobs(self, hedge: dict, **more) -> dict:
        return {'trader': job(T0, None), 'hedge': hedge, **more}

    def test_incidents_group_repeats_and_resolve_only_on_a_confirmed_recovery(self):
        d = self.desk
        t = [T0 + timedelta(minutes=i) for i in range(10)]
        d.refresh(self.jobs(job(t[0], 'TimeoutError: The read operation timed out')), now=t[0])
        self.assertEqual(d.types(), [], 'one failure is a pending incident, not yet an event')
        d.refresh(self.jobs(job(t[1], 'HTTPError: HTTP Error 503: Service Unavailable')), now=t[1])
        d.refresh(self.jobs(job(t[2], 'TimeoutError: timed out')), now=t[2])
        d.refresh(self.jobs(job(t[2], 'TimeoutError: timed out')), now=t[3])  # the same attempt seen again
        [failing] = d.items()
        self.assertEqual((failing['type'], failing['severity'], failing['incident_state'], failing['occurred_at']),
                         ('job_failing', 'actionable', 'open', iso(t[0])))
        self.assertEqual(failing['message'], 'Job hedge failing since 14:00 UTC (HTTPError HTTP 503; 2 failed observations)')
        self.assertNotIn('Service Unavailable', json.dumps(d.query()))  # the class, never the text
        # Not a confirmation: an older success, a job that has not run since a restart, jobs not handed over.
        d.refresh(self.jobs(job(t[1], None)), now=t[4])
        d.refresh({'hedge': job(None, None)}, now=t[5])
        d.refresh(None, now=t[5])
        self.assertEqual(d.types(), ['job_failing'])
        self.assertEqual(d.items()[0]['incident_state'], 'open')
        # A fresh success: recovered, the same incident, and the failing event now reads resolved.
        d.refresh(self.jobs(job(t[6], None)), now=t[6])
        items = {e['type']: e for e in d.items()}
        self.assertEqual(set(items), {'job_failing', 'job_recovered'})
        self.assertEqual(items['job_recovered']['incident_id'], items['job_failing']['incident_id'])
        self.assertEqual({e['incident_state'] for e in items.values()}, {'resolved'})
        self.assertEqual(items['job_recovered']['occurred_at'], iso(t[6]))
        # A blip (one failure, then a fresh success) leaves no event.
        d.refresh(self.jobs(job(t[7], 'TimeoutError: x')), now=t[7])
        d.refresh(self.jobs(job(t[8], None)), now=t[8])
        self.assertEqual(d.types(), ['job_failing', 'job_recovered'])

    def test_a_long_failure_is_notified_by_age_and_not_configured_is_not_a_failure(self):
        d = self.desk
        d.refresh({'backup': job(T0, 'RuntimeError: no backup within 26 h'), 'kalshi': job(T0, 'not_configured: no keys')}, now=T0)
        d.refresh({'backup': job(T0, 'RuntimeError: no backup within 26 h'), 'kalshi': job(T0, 'not_configured: no keys')},
                  now=T0 + n.PERSIST_AGE)
        self.assertEqual(d.types(), ['job_failing'])
        self.assertEqual(d.source('venue:kalshi-demo', now=T0 + n.PERSIST_AGE)['error_code'], 'not_configured')

    def test_venue_read_failures_are_venue_incidents_not_outages(self):
        d = self.desk
        va = lambda at, acct: job(at, None, {'at': iso(at), 'accounts': {'binance_testnet': acct, 'bybit_demo': {
            'env': 'demo', 'keys': False, 'error': 'no keys'}}})  # noqa: E731
        failed = lambda at: {'env': 'testnet', 'keys': True, 'error': 'RequestTimeout: binance GET /api/v3/account?signature=abc',  # noqa: E731
                             'failed_at': iso(at), 'last_ok_at': None}
        hedge_skipped = lambda at: job(at, None, {'status': 'skipped', 'venue': 'okx_demo',  # noqa: E731
                                                  'reason': 'ExchangeNotAvailable: okx GET /api/v5/account/balance 503'})
        account_failed = lambda at: job(at, 'Alpaca account read failed: TimeoutError', {'account': {  # noqa: E731
            'status': 'failed', 'error': 'TimeoutError: timed out', 'failed_at': iso(at)}})
        for i in range(2):
            at = T0 + timedelta(minutes=i)
            d.refresh({'venue_accounts': va(at, failed(at)), 'hedge': hedge_skipped(at), 'account': account_failed(at)}, now=at)
        failing = {e['source_id']: e for e in d.items() if e['type'] == 'venue_failing'}
        self.assertEqual(set(failing), {'venue:binance-testnet', 'venue:okx-demo', 'venue:alpaca-strategy'})
        self.assertNotIn('job_failing', d.types())  # the account job's failure is its venue read: one incident, not two
        self.assertIn("not a confirmed venue outage", failing['venue:okx-demo']['message'])
        self.assertNotIn('signature', json.dumps(d.query()))
        self.assertEqual(d.source('venue:bybit-demo')['error_code'], 'not_configured')
        at = T0 + timedelta(minutes=3)
        d.refresh({'venue_accounts': va(at, {'env': 'testnet', 'keys': True, 'at': iso(at), 'error': None}),
                   'hedge': job(at, None, {'status': 'ok', 'venue': 'okx_demo', 'account': {'venue': 'okx_demo', 'at': iso(at)}}),
                   'account': job(at, None, {'account': {'equity': 1000}})}, now=at)
        recovered = {e['source_id'] for e in d.items() if e['type'] == 'venue_recovered'}
        self.assertEqual(recovered, set(failing))

    def test_kill_fence_reconciliation_and_protection(self):
        d = self.desk
        d.journal(killed={'etf-sma-trend': {'at': iso(T0), 'nav': 0.79, 'peak': 1.0, 'drawdown': -0.21, 'kill_drawdown': -0.2,
                                            'rule': 'sleeve_kill', 'decided': '2026-09-26', 'by': 'user'}},
                  ai_ideas={'killed': iso(T0)},
                  exits={'crypto-trend': {'BTC/USD': {'entry_price': 64000, 'blocked': True, 'blocked_at': iso(T0),
                                                       'reason': 'last trade 60000 at or below stop 61000'},
                                          'ETH/USD': {'entry_price': 3000, 'running_high': 3100}}})
        d.fence_marker(T0)
        d.fence_log('fenced', T0 + timedelta(minutes=1), by='reconciliation', problem_count=2,
                    problems=['a bot order since the backup that the restored journal does not know: lab-open-7 (buy 3 SPY)'])
        from lab.trading.live import restore_fence
        d.refresh(now=T0 + timedelta(minutes=2), reader=restore_fence)  # the real marker reader
        self.assert_contract(d.query(now=T0 + timedelta(minutes=3)))
        by = {e['type']: e for e in d.items(now=T0 + timedelta(minutes=3))}
        self.assertEqual(sorted(t for t in by), ['fence_active', 'kill_latched', 'protection_stopped', 'reconciliation_blocked'])
        kills = [e for e in d.items(now=T0 + timedelta(minutes=3)) if e['type'] == 'kill_latched']
        self.assertEqual(sorted(e['strategy'] for e in kills), ['ai-ideas', 'etf-sma-trend'])
        self.assertTrue(all(e['severity'] == 'critical' for e in kills), 'only a person clears a latch')
        self.assertEqual(by['fence_active']['severity'], 'actionable', 'a readable fence clears on reconciliation')
        self.assertIn('-21.0% drawdown (rule -20%)', next(e for e in kills if e['strategy'] == 'etf-sma-trend')['message'])
        self.assertEqual((by['protection_stopped']['symbol'], by['protection_stopped']['strategy']), ('BTC/USD', 'crypto-trend'))
        self.assertIn('last trade 60000 at or below stop 61000', by['protection_stopped']['message'])
        self.assertIn('2 problems', by['reconciliation_blocked']['message'])
        self.assertNotIn('lab-open-7', json.dumps(d.query(now=T0 + timedelta(minutes=3))))
        # A second failed attempt groups under the same incident; then reconciliation passes and the marker goes.
        d.fence_log('fenced', T0 + timedelta(minutes=4), by='reconciliation', problem_count=1)
        d.fence_log('cleared', T0 + timedelta(minutes=6), by='reconciliation', problem_count=0)
        (d.live / 'restore-fence.json').unlink()
        d.journal(killed={}, ai_ideas={'killed': iso(T0)})  # the sleeve was revived by hand
        d.refresh(now=T0 + timedelta(minutes=7), reader=restore_fence)
        items = d.items(now=T0 + timedelta(minutes=8))
        blocked = [e for e in items if e['type'] == 'reconciliation_blocked']
        self.assertEqual(len(blocked), 2)
        self.assertEqual(len({e['incident_id'] for e in blocked}), 1)
        self.assertEqual({e['incident_state'] for e in blocked}, {'resolved'})
        cleared = next(e for e in items if e['type'] == 'fence_cleared')
        self.assertIn('by reconciliation', cleared['message'])
        self.assertEqual(cleared['occurred_at'], iso(T0 + timedelta(minutes=6)))
        self.assertEqual(next(e for e in items if e['type'] == 'fence_active')['incident_state'], 'resolved')
        states = {e['strategy']: e['incident_state'] for e in items if e['type'] == 'kill_latched'}
        self.assertEqual(states, {'etf-sma-trend': 'resolved', 'ai-ideas': 'open'})  # the AI latch still stands
        self.assertEqual(sorted(e['type'] for e in items).count('kill_latched'), 2, 'a cleared latch adds no event')

    def test_a_fence_is_a_heads_up_unless_its_marker_is_unreadable(self):
        """#2214: a fence with a readable marker clears itself on reconciliation (exits, stops and kills still run), so
        it is a heads-up; one whose marker is unreadable only the owner clears, so it is the critical one."""
        d = self.desk
        d.refresh(now=T0, reader=lambda _: {'fenced_at': iso(T0)})
        [active] = [e for e in d.items(now=T0 + timedelta(minutes=1)) if e['type'] == 'fence_active']
        self.assertEqual(active['severity'], 'actionable')
        self.assertNotIn('only the owner can clear it', active['message'])
        d.refresh(now=T0 + timedelta(minutes=2), reader=lambda _: None)  # reconciliation passed: the marker is gone
        d.refresh(now=T0 + timedelta(minutes=4), reader=lambda _: {'error': 'unreadable'})
        [_, unreadable] = sorted((e for e in d.items(now=T0 + timedelta(minutes=5)) if e['type'] == 'fence_active'),
                                 key=lambda e: e['occurred_at'])
        self.assertEqual(unreadable['severity'], 'critical')
        self.assertIn('only the owner can clear it', unreadable['message'])

    def test_service_started(self):
        self.desk.activity(T0, 'system', 'Bot started (source abc1234)')
        self.refresh_and_check()
        [e] = self.desk.items()
        self.assertEqual((e['type'], e['category'], e['message'], e['account_key']),
                         ('service_started', 'system', 'Service started (source abc1234)', None))


class TestStore(Base):
    def populate(self):
        d = self.desk
        for i in range(5):
            d.activity(T0 + timedelta(seconds=i), 'trade', f'open session: submitted 1 order: buy {i + 1} SPY', venue='alpaca',
                       symbols=['SPY'])
        d.ledger_fill('F1', 'alpaca', 'SPY', 'buy', 1, 500.0, T0, 'O1')
        d.ledger_fill('K1', 'kalshi', 'KXBTCD-26SEP2817-T65000', 'buy', 5, 0.42, T0, 'KO1', tag='probe')
        d.split('lab-open-1', 'SPY', 'buy', qty=3, error=TimeoutError('timed out'))
        d.journal(fill_book={'settled': [{'order': 'lab-open-1', 'symbol': 'SPY', 'status': 'not placed', 'filled': 0.0}]},
                  killed={'x-sleeve': {'at': iso(T0)}})
        d.demo_order(signal_id='s1', reason='order: timed out')
        d.perps_fill(fill_id='P1')
        d.fence_log('fenced', T0, problem_count=1)

    def test_ids_are_idempotent_across_a_rerun_a_restart_and_a_lost_state(self):
        self.populate()
        first = self.desk.refresh(now=T0)
        ids = sorted(e['id'] for e in self.desk.items())
        self.assertEqual(first['added'], len(ids))
        self.assertGreaterEqual(len(ids), 9)
        self.assertEqual(self.desk.refresh(now=T0 + timedelta(minutes=1))['added'], 0)  # a re-run
        n._FILE_CACHE.clear()  # a restart: nothing in memory
        self.assertEqual(self.desk.refresh(now=T0 + timedelta(minutes=2))['added'], 0)
        (self.desk.store / 'state.json').unlink()  # a lost state: every source is read again from its backfill point
        self.assertEqual(self.desk.refresh(now=T0 + timedelta(minutes=3))['added'], 0)
        splits = self.desk.live / 'fill_splits.jsonl'  # a replaced file (new inode, same records)
        content = splits.read_bytes()
        splits.unlink()
        splits.write_bytes(content)
        self.assertEqual(self.desk.refresh(now=T0 + timedelta(minutes=4))['added'], 0)
        self.assertEqual(sorted(e['id'] for e in self.desk.items()), ids)
        # Ids are the same when another store (another salt, another time) normalizes the same rows.
        other = Path(self.tmp.name) / 'other-store'
        n.refresh(None, live_dir=self.desk.live, store_dir=other, now=T0 + timedelta(hours=1), service_env='production',
                  fence_reader=lambda _: None)
        again = n.query(store_dir=other, limit=200, now=T0 + timedelta(hours=1))['items']
        self.assertEqual(sorted(e['id'] for e in again), ids)

    def test_the_cursor_is_stable_while_new_events_arrive(self):
        d = self.desk
        for i in range(25):
            d.activity(T0 + timedelta(seconds=i), 'trade', f'open session: submitted 1 order: buy {i + 1} SPY', venue='alpaca')
        d.refresh(now=T0)
        for i in range(10):  # a second run: later observed_at
            d.activity(T0 + timedelta(minutes=1, seconds=i), 'trade', f'crypto session: submitted 1 order: buy {i + 1} ETH/USD',
                       venue='alpaca')
        d.refresh(now=T0 + timedelta(minutes=1))
        everything = [e['id'] for e in d.items(now=T0 + timedelta(minutes=2))]
        self.assertEqual(len(everything), 35)
        page1 = d.query(limit=12, now=T0 + timedelta(minutes=2))
        self.assert_contract(page1)
        self.assertEqual(len(page1['items']), 12)
        # New events arrive between pages.
        for i in range(7):
            d.activity(T0 + timedelta(minutes=2, seconds=i), 'trade', f'close session: submitted 1 order: sell {i + 1} SPY',
                       venue='alpaca')
        d.refresh(now=T0 + timedelta(minutes=2))
        pages, cursor = [page1['items']], page1['next_cursor']
        while cursor:
            r = d.query(cursor=cursor, limit=12, now=T0 + timedelta(minutes=3))
            self.assert_contract(r)
            self.assertLessEqual(len(r['items']), 12)
            pages.append(r['items'])
            cursor = r['next_cursor']
        self.assertEqual([e['id'] for p in pages for e in p], everything, 'no gap, no repeat, same order')
        fresh = d.query(limit=7, now=T0 + timedelta(minutes=3))['items']
        self.assertTrue(all('close session' in e['message'] for e in fresh))
        # The category filter pages the same way.
        self.assertEqual({e['category'] for e in d.items(category='orders')}, {'orders'})
        self.assertEqual(d.items(category='system'), [])

    def test_query_parameters(self):
        self.desk.activity(T0, 'trade', 'open session: submitted 1 order: buy 3 SPY', venue='alpaca')
        self.desk.refresh()
        for limit, want in ((0, 1), (-5, 1), (1000, 200), ('7', 7), ('x', 50), (None, 50), (2.5, 50)):
            self.assertEqual(n.clamp_limit(limit), want, limit)
        for bad in ('garbage', 'n1.' + 'A' * 600, 'n1.bm90IGpzb24', 'n1.WzEsMl0'):
            with self.assertRaises(n.BadRequest) as e:
                self.desk.query(cursor=bad)
            self.assertEqual(e.exception.code, 'bad_cursor')
        with self.assertRaises(n.BadRequest) as e:
            self.desk.query(category='fills')
        self.assertEqual(e.exception.code, 'bad_category')
        self.assertEqual(len(self.desk.query(category=None)['items']), 1)

    def test_rotation_bounds_hold(self):
        d = self.desk
        with patch.object(n, 'MAX_BYTES', 6_000), patch.object(n, 'SEEN_MAX_BYTES', 1_000):
            for run in range(12):
                for i in range(6):
                    d.activity(T0 + timedelta(minutes=run, seconds=i), 'trade',
                               f'open session: submitted 1 order: buy {run * 10 + i + 1} SPY', venue='alpaca')
                d.refresh(now=T0 + timedelta(minutes=run))
                for name in ('events.jsonl', 'events.1.jsonl'):
                    p = d.store / name
                    self.assertLessEqual(p.stat().st_size if p.exists() else 0, 6_000, name)
                for name in ('seen.txt', 'seen.1.txt'):
                    p = d.store / name
                    self.assertLessEqual(p.stat().st_size if p.exists() else 0, 1_000, name)
            self.assertEqual(sorted(p.name for p in d.store.iterdir()),
                             ['events.1.jsonl', 'events.jsonl', 'salt', 'seen.1.txt', 'seen.txt', 'state.json'])
            r = d.query(now=T0 + timedelta(minutes=13))
            self.assert_contract(r)
            self.assertTrue(r['coverage']['truncated'])
            kept = d.items(now=T0 + timedelta(minutes=13))
            self.assertLess(len(kept), 72)
            self.assertEqual(r['coverage']['since'], min(e['observed_at'] for e in kept))
            self.assertEqual(len({e['id'] for e in kept}), len(kept))
            # Re-running does not resurrect what rotation dropped: the watermark and the seen ids hold.
            self.assertEqual(d.refresh(now=T0 + timedelta(minutes=20))['added'], 0)

    def test_the_first_read_backfills_a_bounded_history_and_says_so(self):
        d = self.desk
        with patch.object(n, 'BACKFILL_ROWS', 5):
            for i in range(8):
                d.activity(T0 + timedelta(seconds=i), 'trade', f'open session: submitted 1 order: buy {i + 1} SPY', venue='alpaca')
            d.refresh(now=T0 + timedelta(minutes=1))
        r = d.query(now=T0 + timedelta(minutes=2))
        self.assertEqual(len(r['items']), 5)
        self.assertEqual(r['coverage'], {'since': n.iso_us(T0 + timedelta(minutes=1)), 'truncated': True})


# Secret-like values in the #423/#424 style: ids of every kind, alone and joined to word characters on either side.
UUID = '8f14e45f-ceea-467a-9a31-3c1d6e0b5a77'
ENV_SECRET = 'ENVSECRETVALUE-123456'
# An opaque token (24+ letters, digits and _), assembled so the source holds no string shaped like a real provider key.
OPAQUE_TOKEN = 'zz_' + 'synthetic' + 'Token9Ab8Cd7Ef6Gh5Jk4'
# #515 S4: an account past PA+12, two accounts joined, an sk- key and an 18-character mixed-case key id.
SK_TOKEN = 'sk-' + 'qa-synthetic-' + 'abc123def456'
RAW = ['PA3XYZ12345', 'PA3XYZ1234567890', 'PA3XYZ12345PA4ABC67890', SK_TOKEN, 'Zq7Kp2Qr9Ls4Mn8Vb3',
       UUID, 'lab-2026-09-28-open-SPY-7f3a', 'probe-crypto-20260928', 'PKLEAKEDKEY12345678',
       'Bearer abcdefghijkl123', 'Token Zm9vYmFyYmF6cXV4', 'Basic dGVzdC12YWx1ZS00MjQ=', 'alice@example.com', ENV_SECRET,
       '123456789012345', 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U',
       'deadbeefdeadbeefdeadbeef', OPAQUE_TOKEN, 'api_key=hunter2hunter2', 'secret: s3cr3tvalue',
       '-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n-----END PRIVATE KEY-----']
LEFT, RIGHT = ['', ' ', 'order_', 'x', '7', 'acct_'], ['', ' ', '_fill', 'x', '9']


def needles(raw: str) -> list[str]:
    """What must not appear in the output for one raw value: its distinctive secret part (a token's value, not the
    word Bearer; a private key's body)."""
    if 'PRIVATE KEY' in raw:
        return ['MIIEvQIBADANBgkqhkiG9w0BAQEFAASC']
    if raw == UUID:
        return [UUID, UUID[:13]]  # nor its head: a symbol cut at 24 characters must not leave one behind
    if raw.startswith('eyJ'):
        return [raw, raw.split('.')[0]]
    core = raw.split(' ', 1)[1] if raw.startswith(('Bearer ', 'Token ', 'Basic ')) else raw
    core = core.split('=', 1)[1] if core.startswith('api_key=') else core.split(': ', 1)[1] if core.startswith('secret: ') else core
    return [core]


class TestSanitization(Base):
    def test_no_raw_id_or_token_survives_in_any_field(self):
        rng = random.Random(490)
        values = [rng.choice(LEFT) + raw + rng.choice(RIGHT) for raw in RAW for _ in range(3)]
        d = self.desk
        d.refresh()  # the settlements' baseline: every settled entry below is new (#515 F8)
        with patch.dict(os.environ, {'TEST_VENUE_API_SECRET': ENV_SECRET}):
            for i, v in enumerate(values):
                at = T0 + timedelta(seconds=i)
                d.activity(at, 'trade', f'open session: submitted 1 order: buy 3 {v} ({v})', venue='alpaca', symbols=[v], run=v)
                d.activity(at, 'trade', f'Perps (OKX demo): buy 3 {v} (why {v}; error: {v})', venue='okx_demo', symbols=[v])
                d.activity(at, 'trade', f'Perps (OKX demo): sell 1 {v} (unwind; state unknown: {v}; coin held)', venue='okx_demo')
                d.activity(at, 'trade', f'Kalshi demo orders: buy 5 YES {v} @ ≤0.42 ({v})', venue='kalshi_demo', symbols=[v])
                d.activity(at, 'trader', f'Cancelled 1 orders unfilled after 15 min: {v}; the next session', venue='alpaca')
                d.ledger_fill(f'fill-{v}', 'alpaca' if i % 2 else 'kalshi', v, 'buy', 1, 10.0, at, f'order-{v}', tag=v)
                d.split(f'lab-{i}-{v}', v, 'buy', qty=1, error=RuntimeError(f'HTTP Error 500: {v}'))
                d.split(f'{v}', 'SPY', 'sell', qty=2, error=urllib.error.HTTPError(v, 403, v, {}, None))
                d.demo_order(signal_id=f'{v}-{i}', order_id=None, reason=f'order: {v} -> 409: {v}', ticker=v, scanner=v)
                d.demo_order(signal_id=f'c{v}-{i}', order_id=f'kalshi-{v}', status=f'cancel failed: {v}', ticker='KXBTC-1')
                d.demo_order(kind='exit', order_id=v, status='sold 1/1', filled=1, reason=f'model value 0.5; error: {v}',
                             closed_at=iso(at))
                d.perps_fill(fill_id=f'pf-{v}', order_id=v, client_id=v, ticker=v, symbol=v, alpha=v)
                d.fence_log('fenced', at, problems=[v], problem_count=1, fence={'reason': v})
            d.journal(fill_book={'settled': [{'order': v, 'symbol': v, 'status': 'canceled', 'filled': 1.0} for v in values]},
                      killed={v: {'at': iso(T0), 'drawdown': -0.3} for v in values},
                      exits={v: {v: {'blocked': True, 'blocked_at': iso(T0), 'reason': v}} for v in values[:5]})
            jobs = {'hedge': job(T0, f'HTTPError: {values[0]} {values[5]}'), 'account': job(T0, values[1], {'account': {
                'error': values[2], 'failed_at': iso(T0)}}), 'venue_accounts': job(T0, None, {'accounts': {'okx_demo': {
                    'keys': True, 'error': values[3], 'failed_at': iso(T0)}}})}
            for m in range(2):
                d.refresh(jobs={k: {**j, 'at': iso(T0 + timedelta(minutes=m))} for k, j in jobs.items()},
                          now=T0 + timedelta(minutes=m))
            resp = d.query(limit=200, now=T0 + timedelta(minutes=3))
            self.assert_contract(resp)
            items = d.items(now=T0 + timedelta(minutes=3))
            self.assertGreater(len(items), 100)
            text = json.dumps(items) + json.dumps(resp) + ''.join(
                p.read_text(errors='replace') for p in d.store.iterdir() if p.name != 'salt')
            for raw in RAW:
                for needle in needles(raw):
                    self.assertNotIn(needle, text, f'{raw!r} survived')
            for e in items:
                self.assertTrue(e['symbol'] is None or n.SYMBOL.match(e['symbol']))
                self.assertTrue(e['strategy'] is None or n.STRATEGY.match(e['strategy']))

    def test_messages_are_bounded_and_ordinary_text_survives(self):
        long = 'SPY ' * 200
        self.assertLessEqual(len(n.clean_message(long)), 280)
        self.assertTrue(n.clean_message(long).endswith('…'))
        ordinary = 'Alpaca paper (strategy account): bought 3 MSFT @ 412.35 at 14:05 UTC, KXBTCD-26SEP2817-T65000, BTC/USD -21.0%'
        self.assertEqual(n.clean_message(ordinary, secrets=[]), ordinary)
        self.assertEqual(n.error_class('HTTPError: HTTP Error 503: Service Unavailable at https://x/y?token=abc'), 'HTTPError HTTP 503')
        self.assertEqual(n.error_class('kalshi demo POST /portfolio/orders -> 400: {"secret": 1}'), 'error HTTP 400')
        self.assertEqual(n.error_class('The read operation timed out'), 'timeout')
        self.assertEqual(n.error_class(None), 'error')

    def test_order_ref_is_a_stable_salted_pseudonym(self):
        d = self.desk
        d.ledger_fill('F1', 'alpaca', 'SPY', 'buy', 1, 500.0, T0, 'order-uuid-1')
        d.refresh()
        [e] = d.items()
        self.assertRegex(e['order_ref'], r'^~[0-9a-f]{12}$')
        salt = (d.store / 'salt').read_text()
        self.assertEqual(oct((d.store / 'salt').stat().st_mode & 0o777), '0o600')
        self.assertEqual(e['order_ref'], n.pseudonym(bytes.fromhex(salt), 'order-uuid-1'))
        self.assertNotEqual(e['order_ref'], n.pseudonym(b'another salt', 'order-uuid-1'))  # not a plain hash


class TestBoundaries(Base):
    def test_simulated_and_shadow_rows_never_appear_as_broker_activity(self):
        d = self.desk
        d.activity(T0, 'sim', 'Simulation: bought 10 YES KXBTCD-26SEP2817-T65000 @ 0.40 (fee $0.17)')
        d.activity(T0, 'sim', 'Simulation sold 10 YES KXBTCD-26SEP2817-T65000 @ 0.600 (model value 0.55)')
        d.activity(T0, 'scan', 'Marked 12 AI forecasts, priced 40 Kalshi crypto contracts')
        d.activity(T0, 'learning', 'crypto_fair moved from promising to failing')
        con = d.kalshi_db()
        paper_book.schema(con)  # the simulated book and the shadow signals live next to the demo orders
        con.execute("INSERT INTO paper_orders(id, signal_id, scanner, market, side, created_at, contracts, avg_price, status) "
                    "VALUES('p1', 's1', 'crypto_fair', 'KXBTCD-26SEP2817-T65000', 'yes', ?, 10, 0.40, 'filled')", (iso(T0),))
        con.execute('CREATE TABLE IF NOT EXISTS signals(id TEXT PRIMARY KEY, scanner TEXT, created_at TEXT, market TEXT, side TEXT, '
                    'price REAL)')
        con.execute("INSERT INTO signals VALUES('s1', 'crypto_fair', ?, 'KXBTCD-26SEP2817-T65000', 'yes', 0.40)", (iso(T0),))
        con.commit()
        con.close()
        self.refresh_and_check()
        self.assertEqual(d.items(), [])
        self.assertEqual(d.source('orders:kalshi-demo')['status'], 'ok')
        # And nothing this module writes can carry a simulated or shadow environment as broker activity.
        for account, (env, _, _) in n.ACCOUNTS.items():
            self.assertIn(env, ('paper', 'demo'), account)

    def test_the_query_and_the_refresh_make_no_network_call(self):
        d = self.desk
        d.activity(T0, 'trade', 'open session: submitted 1 order: buy 3 SPY', venue='alpaca')
        d.ledger_fill('F1', 'alpaca', 'SPY', 'buy', 3, 500.0, T0, 'O1')

        def refuse(*a, **k):
            raise AssertionError('network I/O attempted')
        with patch.object(socket.socket, 'connect', refuse), patch.object(socket.socket, 'connect_ex', refuse), \
                patch.object(socket, 'create_connection', refuse), patch.object(socket, 'getaddrinfo', refuse):
            d.refresh(jobs={'hedge': job(T0, None)})
            r = d.query()
        self.assertEqual(len(r['items']), 2)

    def test_the_module_is_not_a_money_path_and_imports_no_client(self):
        from ops import review_gates
        self.assertFalse(any(fnmatch.fnmatch('lab/core/notifications.py', p) for p in review_gates.MONEY_PATHS))
        tree = ast.parse(Path(n.__file__).read_text())
        imported = {a.name for node in ast.walk(tree) if isinstance(node, ast.Import) for a in node.names}
        imported |= {node.module or '' for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        for banned in ('urllib.request', 'http.client', 'socket', 'requests', 'ccxt', 'lab.predmarkets.kalshi_account', 'lab.venues'):
            self.assertNotIn(banned, imported)
        # lab.trading.live is imported only for its marker reader, on use, never at import time.
        top = {a.name for node in tree.body if isinstance(node, ast.Import) for a in node.names}
        top |= {node.module or '' for node in tree.body if isinstance(node, ast.ImportFrom)}
        self.assertFalse({'lab.trading.live', 'lab', 'terminal'} & top)


class TestObservedAt(Base):
    """#497 finding 8: the UI raises a notice for events whose ``observed_at`` is at or after its previous poll, so
    ``observed_at`` is the time the event is saved to the store (not when its source was read), monotonic in store
    order; ``occurred_at`` stays the source's own time."""

    def stored(self) -> list[dict]:
        return [json.loads(line) for line in (self.desk.store / 'events.jsonl').read_text().splitlines()]

    def test_observed_at_is_the_save_time_not_the_read_time(self):
        d = self.desk
        d.activity(T0, 'trade', 'open session: submitted 1 order: buy 3 SPY', venue='alpaca')
        d.ledger_fill('F1', 'alpaca', 'SPY', 'buy', 3, 500.0, T0, 'O1')
        handed = []

        def clock():  # every reading is one second after the one before
            handed.append(T0 + timedelta(hours=1, seconds=len(handed)))
            return handed[-1]
        with patch.object(n, 'utcnow', side_effect=clock):
            out = n.refresh(None, live_dir=d.live, store_dir=d.store, service_env='production', fence_reader=lambda _: None)
        self.assertGreaterEqual(len(handed), 2, 'the sources are read at one reading, the save takes a later one')
        rows = self.stored()
        self.assertEqual(len(rows), 2)
        self.assertEqual({e['observed_at'] for e in rows}, {n.iso_us(handed[-1])})  # the save's reading
        self.assertEqual(out['observed_at'], n.iso_us(handed[-1]))
        self.assertGreater(n.when(rows[0]['observed_at']), handed[0])  # later than the read
        self.assertEqual({e['occurred_at'] for e in rows}, {iso(T0)})  # the source's own time, unchanged

    def test_observed_at_falls_within_the_save_on_the_real_clock(self):
        d = self.desk
        d.activity(T0, 'trade', 'open session: submitted 1 order: buy 3 SPY', venue='alpaca')
        calls = []
        real = n.Store.append

        def timed(store, events, clock=None):
            start = datetime.now(timezone.utc)
            out = real(store, events, clock)
            calls.append((start, datetime.now(timezone.utc)))
            return out
        with patch.object(n.Store, 'append', timed):
            n.refresh(None, live_dir=d.live, store_dir=d.store, service_env='production', fence_reader=lambda _: None)
        [(start, end)] = calls
        [e] = self.stored()
        self.assertTrue(start <= n.when(e['observed_at']) <= end, (start, e['observed_at'], end))

    def test_observed_at_is_monotonic_in_store_order_even_if_the_clock_steps_back(self):
        d = self.desk
        stamps = []
        for i, at in enumerate((T0 + timedelta(minutes=10), T0 + timedelta(minutes=10), T0, T0 + timedelta(minutes=11))):
            for k in range(3):
                d.activity(T0 + timedelta(seconds=10 * i + k), 'trade', f'open session: submitted 1 order: buy {i}{k} SPY',
                           venue='alpaca')
            stamps.append(d.refresh(now=at)['observed_at'])
        rows = self.stored()
        observed = [e['observed_at'] for e in rows]
        self.assertEqual(len(rows), 12)
        self.assertEqual(observed, sorted(observed), 'non-decreasing in store order')
        self.assertEqual(len(set(observed)), 4, 'one stamp per save')
        self.assertTrue(all(a < b for a, b in zip(stamps, stamps[1:])), stamps)  # strictly later, save after save
        self.assertEqual(stamps[1], n.iso_us(T0 + timedelta(minutes=10, microseconds=1)))  # same clock reading
        self.assertEqual(stamps[2], n.iso_us(T0 + timedelta(minutes=10, microseconds=2)))  # the clock stepped back
        # A cursor taken before a save never sees the saved events sort below it.
        page = d.query(limit=5, now=T0 + timedelta(minutes=12))
        for k in range(3):
            d.activity(T0 + timedelta(seconds=50 + k), 'trade', f'close session: submitted 1 order: sell {k} SPY', venue='alpaca')
        d.refresh(now=T0)  # saved "earlier" by the clock, yet after every stored event
        rest, cursor = [], page['next_cursor']
        while cursor:
            r = d.query(cursor=cursor, limit=5, now=T0 + timedelta(minutes=13))
            rest += r['items']
            cursor = r['next_cursor']
        self.assertEqual(len(page['items']) + len(rest), 12)
        self.assertFalse(any('close session' in e['message'] for e in rest))


class TestIncidentsCore(unittest.TestCase):
    """The incident core on its own, as #454 will use it."""

    def test_unknown_changes_nothing_and_only_fresh_ok_resolves(self):
        inc = n.Incidents()
        t = [T0 + timedelta(minutes=i) for i in range(6)]
        self.assertIsNone(inc.observe('job:x', 'failing', t[0], t[0]))
        opened = inc.observe('job:x', 'failing', t[1], t[1])
        self.assertEqual(opened['action'], 'open')
        self.assertIsNone(inc.observe('job:x', 'unknown', None, t[2]))
        self.assertIsNone(inc.observe('job:x', 'ok', None, t[2]))  # undated
        self.assertIsNone(inc.observe('job:x', 'ok', t[1], t[2]))  # not newer than the last failure
        self.assertEqual(inc.open_keys(), ['job:x'])
        resolved = inc.observe('job:x', 'ok', t[3], t[3])
        self.assertEqual((resolved['action'], resolved['incident']['id']), ('resolve', opened['incident']['id']))
        self.assertEqual(inc.resolved, [opened['incident']['id']])
        self.assertEqual([x['action'] for x in inc.log], ['open', 'resolve'])
        # Round trip through the persisted state keeps it.
        again = n.Incidents(**{'records': inc.records, 'log': inc.log, 'resolved': inc.resolved})
        self.assertEqual(again.to_state(), inc.to_state())
        self.assertEqual(n.Incidents.incident_id('job:x', t[0]), opened['incident']['id'])


# ------------------------------------------------------------------ QA round on #515 (findings F1-F10, S1-S9)

def cursor_of(observed_at: str, eid: str = 'x') -> str:
    return 'n1.' + base64.urlsafe_b64encode(json.dumps([observed_at, eid]).encode()).decode().rstrip('=')


class TestGrades(unittest.TestCase):
    """#2214: ``critical`` ("Needs you") is only what the owner alone can clear; what the bot handles is a heads-up."""

    def test_critical_is_only_what_only_the_owner_clears(self):
        self.assertEqual(set(n.OWNER_ACTION), {'kill_latched', 'fence_active', 'stop_through'})
        self.assertLessEqual({t for t, s in n.SEVERITY.items() if s == 'critical'}, set(n.OWNER_ACTION))
        self.assertEqual((n.SEVERITY['fence_active'], n.SEVERITY['stop_through']), ('actionable', 'actionable'),
                         'critical only on their owner branches: an unreadable marker, a stop unfired for STOP_UNFIRED')
        self.assertEqual({s for _, s in n.KILL_LEVELS}, {'actionable'}, 'the latch itself is the critical event')
        self.assertEqual(n.STOP_UNFIRED, timedelta(minutes=15))

    def test_the_event_writer_refuses_a_critical_outside_the_owner_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = n._Run(Path(tmp), T0, 'production', b'k' * 32, {})
            self.assertEqual(run.event('positions', 'a', 'stop_through', 'x', severity='critical')['severity'], 'critical')
            for type_ in ('kill_near', 'stop_near', 'job_failing', 'order_failed'):
                with self.subTest(type_), self.assertRaises(AssertionError):
                    run.event('positions', type_, type_, 'x', severity='critical')


class TestQA515Orders(Base):
    def test_merged_email_rule_redacts_only_real_emails(self):
        # After #495, replay.EMAIL also matches plain runs of local-part characters: those are kept.
        self.assertEqual(n.clean_message('buy 3 SPY at 412.35 (Service started)', secrets=[]),
                         'buy 3 SPY at 412.35 (Service started)')
        self.assertEqual(n.clean_message('mail alice@example.com now', secrets=[]), 'mail [redacted] now')

    def test_kill_messages_say_what_the_source_proves(self):  # F1
        d = self.desk
        d.journal(ai_ideas={'ideas': {'idea-1': {'status': 'open', 'symbol': 'SPY'}}, 'killed': iso(T0)},
                  killed={'etf-sma-trend': {'at': iso(T0), 'drawdown': -0.21, 'kill_drawdown': -0.2}})
        self.refresh_and_check()
        kills = {e['strategy']: e['message'] for e in d.items() if e['type'] == 'kill_latched'}
        self.assertIn('no new ideas are opened; open ideas run to their own exits', kills['ai-ideas'])
        self.assertIn('targets set to zero, flatten pending', kills['etf-sma-trend'])
        for text in kills.values():
            self.assertNotIn('sold', text)
            self.assertIn('only a person clears it', text)

    def test_kalshi_no_fills_take_their_side_and_price_from_the_order(self):  # F2, F9 (Kalshi)
        d = self.desk
        d.demo_order(signal_id='sig-no-1', order_id='ko-1', side='no', contracts=5, limit_price=0.58,
                     status='filled 5/5', filled=5.0, closed_at=iso(T0))
        d.demo_order(kind='exit', order_id='ko-2', side='no', contracts=3, status='sold 3/3', filled=3.0, closed_at=iso(T0))
        d.activity(T0, 'trade', 'Kalshi demo orders: buy 5 NO Bitcoin above 65k @ ≤0.58 (filled 5/5)', venue='kalshi_demo',
                   symbols=['KXBTCD-26SEP2817-T65000'])
        d.ledger_fill('kx-fill-1', 'kalshi', 'KXBTCD-26SEP2817-T65000', 'sell', 5.0, 0.42, T0, 'ko-1')  # a YES ask
        d.ledger_fill('kx-fill-2', 'kalshi', 'KXBTCD-26SEP2817-T65000', 'buy', 3.0, 0.30, T0, 'ko-2')  # a YES bid
        self.refresh_and_check()
        fills = {e['qty']: e for e in d.items() if e['type'] == 'fill'}
        self.assertEqual(fills['5']['side'], 'buy')
        self.assertIn('bought 5 NO contracts KXBTCD-26SEP2817-T65000 @ $0.58 (NO price; YES price $0.42)',
                      fills['5']['message'])
        self.assertEqual(fills['3']['side'], 'sell')
        self.assertIn('sold 3 NO contracts', fills['3']['message'])
        self.assertIn('@ $0.7 (NO price; YES price $0.3)', fills['3']['message'])
        entry = next(e for e in d.items() if e['source_id'] == 'activity')
        self.assertEqual(entry['side'], fills['5']['side'])  # the order and its fill never contradict each other
        # Without the bot's order record the side is not claimed.
        d.ledger_fill('kx-fill-3', 'kalshi', 'KXBTCD-26SEP2817-T65000', 'sell', 2.0, 0.40, T0, 'manual-1')
        d.refresh(now=T0 + timedelta(minutes=1))
        manual = next(e for e in d.items() if e['type'] == 'fill' and e['qty'] == '2')
        self.assertIsNone(manual['side'])
        self.assertIn('filled on the YES ask (sold YES or bought NO) at a YES price of $0.4', manual['message'])
        # One order_ref per order: the exit's order event and its fill share it (F9).
        exit_order = next(e for e in d.items() if e['source_id'] == 'orders:kalshi-demo' and e['side'] == 'sell')
        self.assertEqual(exit_order['order_ref'], fills['3']['order_ref'])

    def test_a_kalshi_entry_and_its_fill_share_one_order_ref(self):  # F9 (Kalshi entry after a lost response)
        d = self.desk
        rid = d.demo_order(signal_id='sig-7', reason='order: The read operation timed out')
        self.refresh_and_check()
        uncertain = next(e for e in d.items() if e['type'] == 'order_uncertain')
        d.update_demo_order(rid, order_id='ko-7', status='recovered, filled 5/5', filled=5.0)
        d.ledger_fill('kx-fill-7', 'kalshi', 'KXBTCD-26SEP2817-T65000', 'buy', 5.0, 0.42, T0, 'ko-7')
        self.refresh_and_check(now=T0 + timedelta(minutes=1))
        fill = next(e for e in d.items() if e['type'] == 'fill')
        recovered = next(e for e in d.items() if e['type'] == 'order_submitted')
        self.assertEqual({uncertain['order_ref'], recovered['order_ref'], fill['order_ref']}, {uncertain['order_ref']})

    def test_perps_errors_are_classified_by_what_they_prove(self):  # F3
        d = self.desk
        lines = {
            'BTC': ('sell 2 BTC perp (unwind; error: The read operation timed out)', 'order_uncertain'),
            'ETH': ('sell 1 ETH perp (unwind; error: kalshi demo POST /margin/orders -> 503: {"error": "busy"})',
                    'order_uncertain'),
            'SOL': ('sell 1 SOL perp (unwind; error: kalshi demo POST /margin/orders -> 400: {"error": "bad count"})',
                    'order_rejected'),
            'XRP': ('sell 1 XRP perp (unwind; error: kalshi demo POST /margin/orders -> 409: {"error": "duplicate"})',
                    'order_uncertain'),
            'ADA': ('sell 1 ADA perp (unwind; error: RuntimeError: something odd)', 'order_uncertain'),
        }
        for coin, (rest, _) in lines.items():
            d.activity(T0, 'trade', f'Kalshi demo perps (retired, demo, not evidence): {rest}', venue='kalshi_demo_perps',
                       symbols=[f'{coin}-PERP'])
        d.activity(T0, 'trade', 'Perps (OKX demo): buy 1 DOGE-USDT-SWAP (crypto trend; error: leverage not set '
                   '(ExchangeError: okx 51000))', venue='okx_demo', symbols=['DOGE-USDT-SWAP'])
        self.refresh_and_check()
        by = {e['symbol']: e for e in d.items()}
        for coin, (_, want) in lines.items():
            self.assertEqual(by[f'{coin}-PERP']['type'], want, coin)
            self.assertNotIn('not placed', by[f'{coin}-PERP']['message'])
        self.assertEqual(by['DOGE-USDT-SWAP']['type'], 'order_failed')

    def test_a_duplicate_client_id_is_uncertain_never_rejected(self):  # F4
        d = self.desk
        d.demo_order(signal_id='s-dup', reason='order: kalshi demo POST /portfolio/events/orders -> 409: '
                     '{"error": {"code": "order_already_exists"}}')
        d.split('lab-open-dup', 'SPY', 'buy', qty=1, error=RuntimeError('HTTP Error 422: client_order_id must be unique'))
        self.refresh_and_check()
        self.assertEqual(d.types(), ['order_uncertain', 'order_uncertain'])
        self.assertTrue(all('already exists' in e['message'] for e in d.items()))

    def test_a_kalshi_exit_error_is_reported_by_what_it_can_prove(self):  # F5, N1
        d = self.desk
        # An HTTP error without the order POST's text is the orderbook or market read's: no order was sent.
        d.demo_order(kind='exit', status='exit not filled', reason='model value 0.55; error: HTTP Error 503: Service '
                     'Unavailable', closed_at=iso(T0))
        self.refresh_and_check()
        self.assertEqual(d.items(), [])
        # A timeout or a lost connection reads the same from the reads and from the order POST (Kalshi._call re-raises
        # the order's own OSError): the exit may have reached the exchange, so it is a hedged order_uncertain.
        for i, error in enumerate(('The read operation timed out', '<urlopen error timed out>',
                                   '[Errno 54] Connection reset by peer', 'Remote end closed connection without response')):
            d.demo_order(kind='exit', status='exit not filled', reason=f'model value 0.55; error: {error}',
                         closed_at=iso(T0 + timedelta(seconds=i)))
        self.refresh_and_check(now=T0 + timedelta(seconds=30))
        hedged = d.items()
        self.assertEqual([e['type'] for e in hedged], ['order_uncertain'] * 4)
        for e in hedged:
            self.assertIn('may or may not have reached the exchange', e['message'])
            self.assertEqual((e['side'], e['status']), ('sell', 'unknown'))
        d.demo_order(kind='exit', status='exit not filled', closed_at=iso(T0),
                     reason='model value 0.55; error: kalshi demo POST /portfolio/events/orders -> 400: {"error": "x"}')
        d.demo_order(kind='exit', status='exit not filled', closed_at=iso(T0),
                     reason='model value 0.55; error: kalshi demo POST /portfolio/events/orders -> 502: {"error": "x"}')
        self.refresh_and_check(now=T0 + timedelta(minutes=1))
        self.assertEqual(d.types(), ['order_rejected'] + ['order_uncertain'] * 5)

    def test_a_kalshi_exit_error_that_names_its_step_is_reported_exactly(self):  # #520 (narrows #515 N1's hedge)
        d = self.desk
        # A failed read sent no order, whatever its text: nothing, not even the timeout the hedge took for uncertain.
        for i, error in enumerate(('The read operation timed out', '[Errno 54] Connection reset by peer',
                                   'HTTP Error 503: Service Unavailable', "'market'")):
            d.demo_order(kind='exit', status='exit not filled', reason=f'model value 0.55; error: read: {error}',
                         closed_at=iso(T0 + timedelta(seconds=i)))
        self.refresh_and_check()
        self.assertEqual(d.items(), [])
        # A failed order call is reported like an entry's: a timeout is an unknown outcome, never the hedge's "before
        # or during"; only the exchange's 4xx is a refusal; a duplicate client id means an earlier attempt reached it.
        for i, error in enumerate(('The read operation timed out',
                                   'kalshi demo POST /portfolio/events/orders -> 400: {"error": "x"}',
                                   'kalshi demo POST /portfolio/events/orders -> 409: {"error": "duplicate"}')):
            d.demo_order(kind='exit', status='exit not filled', reason=f'model value 0.55; error: order: {error}',
                         closed_at=iso(T0 + timedelta(seconds=10 + i)))
        self.refresh_and_check(now=T0 + timedelta(seconds=30))
        got = sorted((e['type'], e['message']) for e in d.items())
        self.assertEqual([t for t, _ in got], ['order_rejected', 'order_uncertain', 'order_uncertain'])
        self.assertIn('refused by the exchange (HTTP 400)', got[0][1])
        self.assertTrue(any('submission outcome unknown (timeout)' in m for _, m in got), got)
        self.assertTrue(any('client id already exists' in m for _, m in got), got)
        self.assertFalse(any('may or may not' in m or 'order:' in m for _, m in got), got)
        self.assertTrue(all(e['side'] == 'sell' and e['symbol'] for e in d.items()))

    def test_a_stop_sell_is_reported_only_when_its_order_was_sent(self):  # F6
        d = self.desk
        d.activity(T0, 'trade', 'Stop-loss: crypto-trend sold 0 BTC/USD at ~61000 (stop 61500); re-entry waits for a fresh '
                   'signal', venue='alpaca', symbols=['BTCUSD'])
        d.activity(T0, 'trade', 'Stop-loss: crypto-trend sold 0.5 ETH/USD at ~3000 (stop 3050); re-entry waits for a fresh '
                   'signal', venue='alpaca', symbols=['ETHUSD'])  # execution off: logged, never sent
        d.journal(exits={'crypto-trend': {'BTC/USD': {'blocked': True, 'blocked_at': iso(T0),
                                                       'reason': 'last trade 61000 at or below stop 61500'}}})
        self.refresh_and_check()
        self.assertEqual(d.types(), ['protection_stopped'])
        stopped = d.items()[0]
        self.assertIn("its share leaves the sleeve's target", stopped['message'])
        self.assertNotIn('sold', stopped['message'])
        # The stop's own split record exists only when a sell was sent.
        d.split('lab-stop-9', 'SOL/USD', 'sell', qty=2.5, path='intraday_stop', frac={'crypto-trend': 1.0})
        self.refresh_and_check(now=T0 + timedelta(minutes=1))
        sent = next(e for e in d.items() if e['type'] == 'order_submitted')
        self.assertEqual((sent['strategy'], sent['symbol'], sent['side'], sent['qty'], sent['source_id']),
                         ('crypto-trend', 'SOL/USD', 'sell', '2.5', 'orders:alpaca-strategy'))
        self.assertIn('stop-loss sell submitted for crypto-trend: 2.5 SOL/USD', sent['message'])

    def test_ai_idea_stops_and_scanner_stops_are_normalized(self):  # F7
        d = self.desk
        d.journal(ai_ideas={'ideas': {'k1': {'key': 'k1', 'symbol': 'NVDA', 'side': 'long', 'status': 'exiting',
                                             'stop_pct': 5, 'exit_reason': 'stop', 'exit_signal_at': iso(T0),
                                             'exit_trigger_move_pct': -5.3},
                                      'k2': {'key': 'k2', 'symbol': 'AMD', 'side': 'long', 'status': 'exiting',
                                             'exit_reason': 'target', 'exit_signal_at': iso(T0)}},
                            'closed': [{'key': 'k0', 'symbol': 'TSLA', 'side': 'short', 'status': 'closed', 'stop_pct': 6,
                                        'exit_reason': 'stop', 'exit_signal_at': iso(T0 - timedelta(days=1)),
                                        'exit_trigger_move_pct': -6.1}]})
        d.scanner_stop('KXWTI', at=T0)
        self.refresh_and_check()
        stops = {e['symbol']: e for e in d.items() if e['type'] == 'protection_stopped'}
        self.assertEqual(set(stops), {'NVDA', 'TSLA'})
        self.assertEqual({e['strategy'] for e in stops.values()}, {'ai-ideas'})
        self.assertEqual((stops['NVDA']['side'], stops['TSLA']['side']), ('sell', 'buy'))  # a short's stop buys back
        self.assertIn('moved -5.30% against a 5% stop', stops['NVDA']['message'])
        self.assertIn('its sale is not confirmed yet', stops['NVDA']['message'])  # still exiting
        self.assertIn('the idea was closed by its stop', stops['TSLA']['message'])  # its record shows it closed (N6)
        self.assertNotIn('not confirmed', stops['TSLA']['message'])
        [latched] = [e for e in d.items() if e['type'] == 'kill_latched']
        self.assertEqual((latched['source_id'], latched['account_key'], latched['execution_env'], latched['strategy']),
                         ('kill:kalshi-demo', 'kalshi:demo', 'demo', 'asset_fair'))
        self.assertIn('series KXWTI (early stop: mean -0.0760 per contract after 20 settled events)', latched['message'])
        self.assertEqual(d.source('kill:kalshi-demo')['status'], 'ok')
        # Cleared by hand: the incident resolves, with no new event.
        con = sqlite3.connect(d.live / 'scanners.sqlite')
        con.execute("DELETE FROM stops WHERE gate='asset_fair:KXWTI'")
        con.commit()
        con.close()
        d.refresh(now=T0 + timedelta(minutes=1))
        [latched] = [e for e in d.items() if e['type'] == 'kill_latched']
        self.assertEqual(latched['incident_state'], 'resolved')

    def test_settlements_start_from_a_baseline(self):  # F8
        d = self.desk
        old = [{'order': f'lab-old-{i}', 'symbol': 'QQQ', 'status': 'expired' if i % 2 else 'canceled', 'filled': 0.0}
               for i in range(2)]
        d.journal(fill_book={'settled': old})
        self.refresh_and_check()
        self.assertEqual(d.items(), [], 'a settlement of unknown age is never shown as happening now')
        self.assertFalse(d.query()['coverage']['truncated'])
        d.journal(fill_book={'settled': old + [{'order': 'lab-new', 'symbol': 'SPY', 'status': 'canceled', 'filled': 1.0}]})
        self.refresh_and_check(now=T0 + timedelta(minutes=1))
        self.assertEqual(d.types(), ['cancel_confirmed'])
        # A first read of a full list: nothing reported, and older settlements may be gone.
        (Path(self.tmp.name) / 'other').mkdir()
        other = Desk(Path(self.tmp.name) / 'other')
        full = [{'order': f'lab-{i}', 'symbol': 'SPY', 'status': 'canceled', 'filled': 0.0} for i in range(200)]  # lab.accounting.fill_nav's cap
        other.journal(fill_book={'settled': full})
        other.refresh()
        self.assertEqual(other.items(), [])
        self.assertTrue(other.query()['coverage']['truncated'])

    def test_one_order_ref_per_alpaca_order(self):  # F9
        d = self.desk
        d.journal(fill_book={'settled': []})
        d.refresh()  # the settlements' baseline
        # Accepted: the split record maps the broker's order id to the client id.
        d.split('lab-eq-aaaa4', 'SPY', 'buy', qty=5)
        d.ledger_fill('F1', 'alpaca', 'SPY', 'buy', 2, 500.0, T0, 'broker-lab-eq-aaaa4')
        d.ledger_fill('F2', 'alpaca', 'SPY', 'buy', 1, 500.1, T0, 'broker-lab-eq-aaaa4')
        d.journal(fill_book={'settled': [{'order': 'lab-eq-aaaa4', 'symbol': 'SPY', 'status': 'canceled', 'filled': 3.0}]})
        # Timed out, then filled: the ledger's order record (v3) maps the broker's id to the client id.
        d.split('lab-eq-bbbb5', 'QQQ', 'buy', qty=2, error=TimeoutError('timed out'))
        d.ledger_fill('F3', 'alpaca', 'QQQ', 'buy', 2, 400.0, T0, 'broker-qqq')
        con = sqlite3.connect(d.live / 'ledger.sqlite')
        con.execute('INSERT INTO order_meta VALUES(?,?,?)', ('broker-qqq', 'lab-eq-bbbb5', iso(T0)))
        con.commit()
        con.close()
        self.refresh_and_check(now=T0 + timedelta(minutes=1))
        refs = {}
        for e in d.items():
            refs.setdefault(e['symbol'], set()).add(e['order_ref'])
        self.assertEqual(len(refs['SPY']), 1, refs)  # two fills and the cancel confirmation
        self.assertEqual(len(refs['QQQ']), 1, refs)  # the uncertain order and its fill
        self.assertEqual(sorted(e['type'] for e in d.items() if e['symbol'] == 'QQQ'), ['fill', 'order_uncertain'])


class TestQA515Robustness(Base):
    BOUNDS = ('0001-01-01T00:00:00+01:00', '9999-12-31T23:00:00-05:00')

    def test_boundary_times_are_no_time(self):  # S1 (query)
        for v in self.BOUNDS:
            self.assertIsNone(n.when(v))
            with self.assertRaises(n.BadRequest) as e:
                self.desk.query(cursor=cursor_of(v))
            self.assertEqual(e.exception.code, 'bad_cursor')

    def test_one_bad_row_never_stalls_a_refresh(self):  # S1 (refresh)
        bad = self.BOUNDS[0]
        d = self.desk
        d.activity(T0, 'trade', 'open session: submitted 1 order: buy 3 SPY', venue='alpaca')
        with (d.live / 'activity.jsonl').open('a') as f:
            f.write(json.dumps({'at': bad, 'kind': 'trade', 'message': 'open session: submitted 1 order: buy 1 DIA'}) + '\n')
        d.ledger_fill('F1', 'alpaca', 'MSFT', 'buy', 1, 400.0, T0, 'O1')
        con = sqlite3.connect(d.live / 'ledger.sqlite')
        con.execute("INSERT INTO fills VALUES('F2','alpaca','IWM','buy',1,200.0,0.0,?,'O2','strategy','alpaca:strategy')", (bad,))
        con.commit()
        con.close()
        d.perps_fill(fill_id='P1', ts=bad, at=bad)
        d.fence_log('fenced', T0, problem_count=1)
        with (d.live / 'restore-fence.jsonl').open('a') as f:
            f.write(json.dumps({'status': 'fenced', 'at': bad}) + '\n')
        d.journal(exits={'crypto-trend': {'BTC/USD': {'blocked': True, 'blocked_at': bad}}},
                  killed={'etf-sma-trend': {'at': bad}})
        for i in range(3):
            out = d.refresh(jobs={'trader': {'at': bad, 'error': 'x'}, 'hedge': job(T0 + timedelta(minutes=i), None)},
                            now=T0 + timedelta(minutes=i))
            self.assertNotIn('error', set(out['sources'].values()), out['sources'])
        types = d.types()
        for want in ('order_submitted', 'fill', 'reconciliation_blocked', 'kill_latched'):
            self.assertIn(want, types)
        self.assertEqual(sum(1 for e in d.items() if e['type'] == 'fill'), 3)  # the bad time is no time, not no fill
        self.assertTrue(d.query()['coverage']['truncated'])  # the activity line with no usable time was counted

    def test_a_normalizer_that_raises_fails_only_its_own_source(self):  # S1 (isolation)
        d = self.desk
        d.activity(T0, 'trade', 'open session: submitted 1 order: buy 3 SPY', venue='alpaca')
        d.ledger_fill('F1', 'alpaca', 'MSFT', 'buy', 1, 400.0, T0, 'O1')

        def boom(*a, **k):
            raise RuntimeError('a bug in one normalizer')
        with patch.object(n._Run, '_ledger_fill', boom):
            out = d.refresh()
        self.assertEqual((out['sources']['ledger:alpaca-strategy'], out['sources']['activity']), ('error', 'ok'))
        self.assertEqual(d.types(), ['order_submitted'])
        self.assertEqual(d.source('ledger:alpaca-strategy')['error_code'], 'unreadable')
        d.refresh(now=T0 + timedelta(minutes=1))  # fixed: its checkpoint did not move, so the fill is read now
        self.assertEqual(d.types(), ['fill', 'order_submitted'])

    def test_activity_survives_a_clock_step_back_and_a_future_line(self):  # S2
        d = self.desk
        d.activity(T0, 'trade', 'open session: submitted 1 order: buy 1 SPY', venue='alpaca')
        d.refresh(now=T0)
        for k in range(3):  # the host clock stepped back ten minutes
            d.activity(T0 - timedelta(minutes=10 - k), 'trade', f'close session: submitted 1 order: sell {k + 1} SPY',
                       venue='alpaca')
        d.activity(T0 + timedelta(minutes=5), 'trade', 'crypto session: submitted 1 order: buy 1 ETH/USD', venue='alpaca')
        d.refresh(now=T0 + timedelta(minutes=5))
        self.assertEqual(len(d.items()), 5)
        # A line dated a year ahead does not hide the lines that follow it.
        d.activity(T0 + timedelta(days=365), 'trade', 'open session: submitted 1 order: buy 9 QQQ', venue='alpaca')
        d.refresh(now=T0 + timedelta(minutes=6))
        self.assertEqual(d.desk_cp('activity')['at'], iso(T0 + timedelta(minutes=6)))  # clamped to now
        for i in range(4):
            at = T0 + timedelta(minutes=7 + i)
            d.activity(at, 'trade', f'open session: submitted 1 order: buy {i + 1} DIA', venue='alpaca')
            d.refresh(now=at)
        self.assertEqual(len(d.items()), 10)
        self.assertEqual(d.refresh(now=T0 + timedelta(minutes=12))['added'], 0)  # re-reads add nothing

    def test_activity_reads_at_most_a_cap_per_refresh(self):  # S8
        d = self.desk
        d.activity(T0, 'trade', 'open session: submitted 1 order: buy 1 SPY', venue='alpaca')
        d.refresh(now=T0)
        for i in range(25):
            d.activity(T0 + timedelta(seconds=1 + i // 5), 'trade', f'open session: submitted 1 order: buy {i + 2} SPY',
                       venue='alpaca')
        with patch.object(n, 'ACTIVITY_READ_MAX', 10, create=True):
            added = [d.refresh(now=T0 + timedelta(minutes=1 + k))['added'] for k in range(4)]
        self.assertEqual(added, [10, 10, 5, 0])
        self.assertEqual(len(d.items()), 26)

    def test_new_kalshi_rows_are_read_behind_a_full_lookback(self):  # S6
        d = self.desk
        con = d.kalshi_db()
        for i in range(60):
            con.execute("INSERT INTO demo_orders(kind, signal_id, at, status, reason) VALUES('entry', ?, ?, 'skipped', 'x')",
                        (f'skip-{i}', iso(T0)))
            con.execute("INSERT INTO demo_orders(kind, signal_id, at, ticker, side, contracts, order_id, status) "
                        "VALUES('entry', ?, ?, 'KXBTCD-26SEP2817-T65000', 'yes', 5, ?, 'resting, filled 0/5')",
                        (f'open-{i}', iso(T0), f'ko-open-{i}'))
        con.commit()
        con.close()
        with patch.object(n, 'READ_MAX_ROWS', 50):
            d.refresh(now=T0)
            d.demo_order(signal_id='late', reason='order: The read operation timed out', at=iso(T0 + timedelta(minutes=1)))
            for k in range(2):
                d.refresh(now=T0 + timedelta(minutes=1 + k))
        self.assertEqual(d.types(), ['order_uncertain'])

    def test_a_corrupt_stored_line_marks_the_history_truncated(self):  # S5
        d = self.desk
        for i in range(5):
            d.activity(T0 + timedelta(seconds=i), 'trade', f'open session: submitted 1 order: buy {i + 1} SPY', venue='alpaca')
        d.refresh()
        self.assertFalse(d.query()['coverage']['truncated'])
        path = d.store / 'events.jsonl'
        lines = path.read_bytes().split(b'\n')
        lines[2] = lines[2][:len(lines[2]) // 2]  # its id intact, the rest cut: it no longer parses
        path.write_bytes(b'\n'.join(lines))
        r = d.query()
        self.assertEqual((len(r['items']), r['coverage']['truncated']), (4, True))

    def test_a_torn_last_line_is_cut_and_saved_again(self):  # S5 (the crash case is not a loss)
        d = self.desk
        d.activity(T0, 'trade', 'open session: submitted 1 order: buy 1 SPY', venue='alpaca')
        d.refresh()
        path = d.store / 'events.jsonl'
        whole = path.read_bytes()
        d.activity(T0 + timedelta(seconds=1), 'trade', 'open session: submitted 1 order: buy 2 SPY', venue='alpaca')
        d.refresh(now=T0 + timedelta(minutes=1))
        second = path.read_bytes()[len(whole):]
        state = (d.store / 'state.json').read_bytes()
        seen = (d.store / 'seen.txt').read_bytes()
        # A crash in the middle of the second save: half its line written, its seen id and state not saved.
        path.write_bytes(whole + second[:30])
        (d.store / 'seen.txt').write_bytes(seen[:seen.rstrip(b'\n').rfind(b'\n') + 1])
        (d.store / 'state.json').write_text(json.dumps({**json.loads(state), 'checkpoints': {}}))
        n._FILE_CACHE.clear()
        self.assertFalse(d.query()['coverage']['truncated'])  # a torn tail is not (yet) a loss
        d.refresh(now=T0 + timedelta(minutes=2))
        self.assertEqual(len(d.items()), 2)
        self.assertFalse(any(b'#' in line for line in path.read_bytes().split(b'\n')))
        self.assertEqual(len([x for x in path.read_bytes().split(b'\n') if x]), 2)

    def test_wrong_typed_state_fields_degrade_and_never_crash(self):  # S9
        d = self.desk
        d.activity(T0, 'trade', 'open session: submitted 1 order: buy 1 SPY', venue='alpaca')
        d.refresh()
        good = json.loads((d.store / 'state.json').read_text())
        for patch_ in ({'resolved': 5}, {'checkpoints': []}, {'checkpoints': {'activity': None}}, {'sources': 'x'},
                       {'order_index': {'~abc': 'x'}}, {'created_at': 7}, {'incidents': []},
                       {'sources': {'jobs': 'x'}},  # N2: an entry that is not a record, for a source served not ok
                       {'incidents': {'source:activity': {'id': 'inc-1', 'notified': True}}}):  # N2: no key, no times
            (d.store / 'state.json').write_text(json.dumps({**good, **patch_}))
            self.assert_contract(d.query())
            d.refresh(now=T0 + timedelta(minutes=1))
            self.assertEqual(len(d.items()), 1, patch_)

    def test_error_class_takes_only_letter_class_names(self):  # S7
        self.assertEqual(n.error_class('Zq7Kp2Qr9Ls4Mn8Vb3Error: denied'), 'error')
        self.assertEqual(n.error_class('PA3XYZ1234567890Failed'), 'error')
        self.assertEqual(n.error_class('ConnectionResetError: reset'), 'ConnectionResetError')
        self.assertEqual(n.error_class('HTTPError: HTTP Error 503: x'), 'HTTPError HTTP 503')
        d = self.desk
        for i in range(2):
            d.refresh({'scan': job(T0 + timedelta(minutes=i), 'PA3XYZ1234567890Timeout: x')}, now=T0 + timedelta(minutes=i))
        self.assertNotIn('PA3XYZ', (d.store / 'state.json').read_text())
        self.assertIn('(timeout; 2 failed observations)', d.items()[0]['message'])

    def test_a_kalshi_job_code_error_is_the_jobs_not_the_venues(self):  # F10
        d = self.desk
        for i in range(2):
            at = T0 + timedelta(minutes=i)
            d.refresh({'kalshi': job(at, "KeyError: 'balance'")}, now=at)
        self.assertEqual(d.types(), ['job_failing'])
        self.assertIn('Job kalshi', d.items()[0]['message'])
        for i in range(2, 4):
            at = T0 + timedelta(minutes=i)
            d.refresh({'kalshi': job(at, 'KalshiError: kalshi demo GET /portfolio/balance -> 503: busy')}, now=at)
        self.assertEqual(d.types(), ['job_failing', 'venue_failing'])


class TestQA515Sanitization(Base):
    SHAPES = ['8f14e45f‐ceea‐467a‐9a31‐3c1d6e0b5a77', 'PA3XYZ\xad12345',
              'PA３XYZ１２３４５', 'alice%40example.com', 'Bearer%20pctencoded789x',
              'authorization: bearer authtok998877', 'password="hunter2 hunter3xyz"', '`bt123abc456def`', SK_TOKEN,
              'Zq7Kp2Qr9Ls4Mn8Vb3', 'PA3XYZ1234567890']
    NEEDLES = ['ceea‐467a', 'PA3XYZ\xad12345', 'XYZ１２', 'alice%40example', 'pctencoded789x',
               'authtok998877', 'hunter3xyz', 'bt123abc456def', SK_TOKEN, 'Zq7Kp2Qr9Ls4Mn8Vb3', 'PA3XYZ1234567890']

    def test_ledger_symbols_are_gated_like_every_other_symbol(self):  # S3
        d = self.desk
        for i, v in enumerate(self.SHAPES):
            d.ledger_fill(f'fa-{i}', 'alpaca', v, 'buy', 1, 10.0, T0, f'oa-{i}')
            d.ledger_fill(f'fk-{i}', 'kalshi', v, 'buy', 1, 0.5, T0, f'ok-{i}')
        self.refresh_and_check()
        items = d.items()
        self.assertEqual(len(items), 2 * len(self.SHAPES))
        text = json.dumps(items, ensure_ascii=False)
        for needle in self.NEEDLES:
            self.assertNotIn(needle, text)
        self.assertTrue(all('an unrecognised symbol' in e['message'] and e['symbol'] is None for e in items))

    def test_residual_account_and_key_shapes_are_swept(self):  # S4
        for v in ('PA3XYZ1234567890', 'PA3XYZ12345PA4ABC67890', SK_TOKEN, 'Zq7Kp2Qr9Ls4Mn8Vb3'):
            self.assertNotIn(v[:10], n.clean_message(f'buy 3 {v}', secrets=[]), v)
            self.assertIsNone(n.safe_symbol(v, secrets=[]), v)
            self.assertIsNone(n.safe_strategy(v.lower(), secrets=[]) if v == SK_TOKEN else None)
        self.assertEqual(n.clean_message('buy 3 PA3XYZ12345PA4ABC67890', secrets=[]), 'buy 3 [redacted]')
        # The desk's own names survive: tickers, sleeves (one of them contains "risk-"), classes.
        for ok in ('KXBTCD-26SEP2817-T65000', 'BTC-USDT-SWAP', 'crypto-risk-regime', 'etf-sma-trend-volmanaged',
                   'ConnectionResetError', 'PATH261016C00015000'):
            self.assertEqual(n.clean_message(ok, secrets=[]), ok)


# ------------------------------------------------------------------ QA round 3 on #515 (N1-N8)

class FakeAlpaca:
    """The two reads lab.accounting.ledger.sync makes of Alpaca: the fill activities (served once) and ``GET /v2/orders/{id}``,
    which fails while ``fail`` lasts (a timeout), as QA's both-fail and race runs did."""
    configured = True

    def __init__(self, activities, orders, fail=0):
        self.activities, self.orders, self.fail = list(activities), orders, fail

    def get(self, path):
        if path.startswith('/v2/account/activities/FILL'):
            out, self.activities = self.activities, []
            return out
        if path.startswith('/v2/orders/'):
            if self.fail > 0:
                self.fail -= 1
                raise TimeoutError('timed out')
            return self.orders[path.rsplit('/', 1)[1]]
        raise AssertionError(path)


def activity_fill(fill_id, order_id, symbol='QQQ', qty=5, price=400.0, at=T0):
    return {'id': fill_id, 'order_id': order_id, 'symbol': symbol, 'side': 'buy', 'qty': str(qty), 'price': str(price),
            'transaction_time': iso(at).replace('+00:00', 'Z')}


def ccxt_error(venue: str, body: dict) -> str:
    """The ``<Class>: <text>`` lab/trading/perps.py records for a venue's error answer, made by ccxt's own error handler (no
    network: ``handle_errors`` only reads the body it is given)."""
    import ccxt
    text = json.dumps(body, separators=(',', ':'))
    try:
        getattr(ccxt, venue)().handle_errors(200, 'OK', 'https://example.invalid/order', 'POST', {}, text, body, {}, '')
    except Exception as e:
        return f'{type(e).__name__}: {str(e)[:120]}'
    raise AssertionError(f'ccxt raised nothing for {text}')


class TestQA515Round3(Base):
    def ledger_sync(self, api, before_attribute=None):
        """One real ``lab.accounting.ledger.sync`` pass over the test's live dir, with ``api`` as the Alpaca account."""
        real = ledger.attribute

        def attribute(con, lookup=None):
            if before_attribute:
                before_attribute()  # a notification refresh between the fills' commit and their attribution
            return real(con, lookup=lookup)
        with patch.object(ledger, 'DB', self.desk.live / 'ledger.sqlite'), \
                patch.object(ledger, '_probe_orders', return_value=set()), \
                patch.object(ledger, 'observe', lambda *a, **k: None), \
                patch.object(ledger, 'attribute', attribute), \
                patch('lab.trading.live.Alpaca', return_value=api), \
                patch('lab.predmarkets.kalshi_account.Kalshi', return_value=SimpleNamespace(configured=False)):
            return ledger.sync()

    def test_an_unconfirmed_other_fill_waits_for_the_ledger_both_lookups_failed(self):  # N3
        d = self.desk
        d.journal(fill_book={'settled': []})
        d.split('lab-eq-bbbb5', 'QQQ', 'buy', qty=5, error=TimeoutError('timed out'))  # the bot sent it; no answer
        orders = {'broker-qqq': {'client_order_id': 'lab-eq-bbbb5', 'submitted_at': iso(T0)}}  # DIA's order: never found
        self.ledger_sync(FakeAlpaca([activity_fill('F1', 'broker-qqq'), activity_fill('F2', 'broker-zzz', 'DIA')], orders,
                                    fail=10))  # _tag and attribute's lookup both fail
        tags = {r[0]: r[1] for r in sqlite3.connect(d.live / 'ledger.sqlite').execute('SELECT id, tag FROM fills')}
        self.assertEqual(tags, {'F1': 'other', 'F2': 'other'})  # provisional, as lab.accounting.ledger._tag leaves it
        d.refresh(now=T0)
        self.assertEqual(d.types(), ['order_uncertain'], 'an unconfirmed fill is not stored as "not the bot\'s"')
        # The next pass looks the order up and corrects the tag and the client id: the fill is stored as the bot's,
        # under its order's order_ref.
        self.ledger_sync(FakeAlpaca([], orders))
        d.refresh(now=T0 + timedelta(minutes=5))
        items = {e['symbol']: e for e in d.items() if e['type'] == 'fill'}
        uncertain = next(e for e in d.items() if e['type'] == 'order_uncertain')
        self.assertEqual(items['QQQ']['order_ref'], uncertain['order_ref'])
        self.assertNotIn('did not place', items['QQQ']['message'])
        self.assertNotIn('DIA', items)  # its lookup still fails (unknown order): it keeps waiting
        # Past the hold it is stored as it stands, without an ownership claim.
        d.refresh(now=T0 + n.HOLD_UNCONFIRMED + timedelta(minutes=1))
        dia = next(e for e in d.items() if e['symbol'] == 'DIA')
        self.assertIn('ownership not yet confirmed', dia['message'])
        self.assertNotIn('did not place', dia['message'])

    def test_an_unconfirmed_other_fill_read_mid_sync_is_stored_as_the_bots(self):  # N3 (race)
        d = self.desk
        d.split('lab-eq-cccc6', 'QQQ', 'buy', qty=5, error=TimeoutError('timed out'))
        orders = {'broker-qqq': {'client_order_id': 'lab-eq-cccc6', 'submitted_at': iso(T0)}}
        # _tag's lookup fails; a notification refresh runs after the fills commit and before attribute's lookup.
        self.ledger_sync(FakeAlpaca([activity_fill('F1', 'broker-qqq')], orders, fail=1),
                         before_attribute=lambda: d.refresh(now=T0))
        self.assertEqual(d.types(), ['order_uncertain'])
        d.refresh(now=T0 + timedelta(minutes=1))
        fill = next(e for e in d.items() if e['type'] == 'fill')
        uncertain = next(e for e in d.items() if e['type'] == 'order_uncertain')
        self.assertEqual(fill['order_ref'], uncertain['order_ref'])
        self.assertEqual(fill['message'], 'Alpaca paper (strategy account): bought 5 QQQ @ 400 (one execution of its order)')

    def test_a_confirmed_tag_outranks_a_stale_other(self):  # N3 (the #511 residue: fill 1 stays 'other' in the ledger)
        d = self.desk
        orders = {'broker-x': {'client_order_id': 'lab-eq-dddd7', 'submitted_at': iso(T0)}}
        self.ledger_sync(FakeAlpaca([activity_fill('F1', 'broker-x')], orders, fail=2))  # F1's lookups fail
        self.ledger_sync(FakeAlpaca([activity_fill('F2', 'broker-x', at=T0 + timedelta(seconds=5))], orders))
        tags = {r[0]: r[1] for r in sqlite3.connect(d.live / 'ledger.sqlite').execute('SELECT id, tag FROM fills')}
        self.assertEqual(tags['F2'], 'strategy')
        d.refresh(now=T0 + timedelta(minutes=1))
        fills = [e for e in d.items() if e['type'] == 'fill']
        self.assertEqual(len(fills), 2)
        self.assertEqual(len({e['order_ref'] for e in fills}), 1)
        self.assertFalse(any('did not place' in e['message'] or 'ownership' in e['message'] for e in fills))

    def test_a_confirmed_tag_outranks_a_stale_other_without_order_meta(self):  # N3 (a v2 writer keeps no order_meta)
        d = self.desk
        orders = {'broker-x': {'client_order_id': 'lab-eq-eeee8', 'submitted_at': iso(T0)}}
        self.ledger_sync(FakeAlpaca([activity_fill('F1', 'broker-x')], orders, fail=2))
        self.ledger_sync(FakeAlpaca([activity_fill('F2', 'broker-x', at=T0 + timedelta(seconds=5))], orders))
        con = sqlite3.connect(d.live / 'ledger.sqlite')
        con.execute('DELETE FROM order_meta')
        con.execute('UPDATE fill_meta SET client_order_id = NULL')
        con.commit()
        con.close()
        d.refresh(now=T0 + timedelta(minutes=1))
        fills = [e for e in d.items() if e['type'] == 'fill']
        self.assertEqual(len(fills), 2)  # order_tags alone confirms F1: it is neither held nor called someone else's
        self.assertFalse(any('did not place' in e['message'] or 'ownership' in e['message'] for e in fills))

    def test_perps_named_error_classes_say_what_they_prove(self):  # N4, round 4
        d = self.desk
        lines = {  # coin: (venue, the error lab/trading/perps.py records, the type it proves)
            # ccxt's catch-all ExchangeError carries Bybit's own server failures: never a refusal.
            'BTC': ('bybit', ccxt_error('bybit', {'retCode': 5004, 'retMsg': 'Server Timeout'}), 'order_uncertain'),
            'ETH': ('bybit', ccxt_error('bybit', {'retCode': 10016, 'retMsg': 'System error'}), 'order_uncertain'),
            'SOL': ('bybit', ccxt_error('bybit', {'retCode': 170032, 'retMsg': 'Network error'}), 'order_uncertain'),
            # The specific refusal classes ccxt maps codes to are the venue's refusal.
            'ADA': ('bybit', ccxt_error('bybit', {'retCode': 110007, 'retMsg': 'ab not enough for new order'}),
                    'order_rejected'),
            'DOT': ('okx', ccxt_error('okx', {'code': '51000', 'msg': 'Parameter error', 'data': []}), 'order_rejected'),
            'LTC': ('okx', ccxt_error('okx', {'code': '1', 'msg': '', 'data': [
                {'sCode': '51008', 'sMsg': 'Order failed. Insufficient USDT margin in account'}]}), 'order_rejected'),
            # The lab's own refusal before sending, and an error that can follow an accepted order.
            'ETC': ('okx', "ValueError: okx rejects client id 'x' (allowed: ...)", 'order_failed'),
            'XLM': ('okx', "KeyError: 'ordId'", 'order_uncertain'),
        }
        self.assertTrue(lines['BTC'][1].startswith('ExchangeError: bybit {'), lines['BTC'][1])
        self.assertTrue(lines['DOT'][1].startswith('BadRequest: okx {'), lines['DOT'][1])
        for coin, (venue, error, _) in lines.items():
            label = {'okx': 'OKX demo', 'bybit': 'Bybit demo'}[venue]
            d.activity(T0, 'trade', f'Perps ({label}): buy 1 {coin}-USDT-SWAP (crypto trend; error: {error})',
                       venue=f'{venue}_demo', symbols=[f'{coin}-USDT-SWAP'])
        d.activity(T0, 'trade', 'Kalshi demo perps (retired, demo, not evidence): sell 1 XRP perp (unwind; error: '
                   'ExchangeError: x)', venue='kalshi_demo_perps', symbols=['XRP-PERP'])
        self.refresh_and_check()
        by = {e['symbol']: e for e in d.items()}
        for coin, (_, _, want) in lines.items():
            self.assertEqual(by[f'{coin}-USDT-SWAP']['type'], want, coin)
        self.assertNotIn('refused', by['BTC-USDT-SWAP']['message'])
        self.assertEqual(by['XRP-PERP']['type'], 'order_uncertain')  # the Kalshi unwind has no "state unknown" of its own

    def test_the_settlement_memory_never_shrinks(self):  # N5
        d = self.desk
        entry = {'order': 'lab-eq-1', 'symbol': 'SPY', 'status': 'canceled', 'filled': 0.0}
        d.journal(fill_book={'settled': [entry]})
        d.refresh()
        d.journal(fill_book={})  # read once without the list (a hand edit, an older journal)
        d.refresh(now=T0 + timedelta(minutes=1))
        d.journal(fill_book={'settled': [entry]})
        d.refresh(now=T0 + timedelta(minutes=2))
        self.assertEqual(d.items(), [], 'a known settlement is not replayed as happening now')

    def test_a_kalshi_fill_waits_while_its_order_cannot_be_read(self):  # N7
        d = self.desk
        (d.live / 'scanners.sqlite').write_bytes(b'not a database' * 100)
        d.ledger_fill('kx-1', 'kalshi', 'KXBTCD-26SEP2817-T65000', 'sell', 5.0, 0.42, T0, 'ko-1')
        d.refresh()
        self.assertEqual([e for e in d.items() if e['type'] == 'fill'], [])
        self.assertEqual(d.source('ledger:kalshi-demo')['status'], 'error')
        (d.live / 'scanners.sqlite').unlink()
        d.demo_order(signal_id='sig-1', order_id='ko-1', side='no', contracts=5, status='filled 5/5', filled=5.0)
        d.refresh(now=T0 + timedelta(minutes=1))
        [fill] = [e for e in d.items() if e['type'] == 'fill']
        self.assertEqual(fill['side'], 'buy')
        self.assertIn('bought 5 NO contracts', fill['message'])


# ------------------------------------------------------------------ position incidents (critic round 3, rank 3)

FIXTURE_1444 = Path(__file__).parents[1] / 'fixtures' / 'position_alerts_2026-10-08T1444Z.json'
T1444 = datetime(2026, 10, 8, 14, 44, 49, tzinfo=timezone.utc)
# The kills alphas[].risk.kill read for the five sleeves on 2026-10-08 (lab.trading.live.kill_rule: the incubation tier, the
# etf-tsmom-ls cap's incubation kill, etf-sma-trend's user kill; the AI-ideas sleeve's lab.trading.live.ai_limits kill).
KILLS = ({'crypto-trend': {'tier': 'incubation', 'kill': -0.25}, 'crypto-trend-basket': {'tier': 'incubation', 'kill': -0.25},
          'etf-sma-trend': {'tier': 'promoted', 'kill': -0.2}, 'etf-tsmom-ls': {'tier': 'promoted', 'kill': -0.25},
          'ai-ideas': {'tier': 'ai', 'kill': -0.15}}, -0.25)
BASKET_EXITS = {'ARB/USD', 'BCH/USD', 'DOGE/USD', 'ETH/USD', 'LTC/USD', 'SHIB/USD', 'SOL/USD', 'XRP/USD'}


def fixture_1444() -> dict:
    return json.loads(FIXTURE_1444.read_text())['jobs']


FIXTURE_2132 = Path(__file__).parents[1] / 'fixtures' / 'position_alerts_2026-10-08T2132Z.json'
T2132 = datetime(2026, 10, 8, 21, 32, 46, tzinfo=timezone.utc)


def fixture_2132() -> dict:
    """The 21:32 UTC jobs copy (``jobs``) and what /api/desk served as ``alphas[].risk`` then (``risk``).

    The copy is rebuilt from /api/desk, whose ``accounts.sleeves`` leaves out the journal's ``weights``; the account job
    (``lab.trading.live.status``) serves the journal's sleeves whole, and ``lab.trading.live`` writes ``weights`` with every crypto
    sleeve's ``notional``. With #747 the estimate reads them for a sleeve with a minute stop (``alphas.stopped_since``:
    the coins of ``weights`` a stop dropped from ``notional`` since the NAV point), and without them it is held, which is
    unknown (review of #745, round 3). These tests serve no fill since the NAV points (``TestPositionIncidents.setUp``),
    so the journal here says the same: each crypto sleeve's ``weights`` are its ``notional``'s coins (no stop since)."""
    doc = json.loads(FIXTURE_2132.read_text())
    for s in doc['jobs']['account']['value']['sleeves'].values():
        if s.get('kind') == 'crypto' and isinstance(s.get('notional'), dict) and 'weights' not in s:
            s['weights'] = {k: round(v / s['capital'], 6) for k, v in s['notional'].items()}
    return doc


def account(at, positions, sleeves, stops=None, error=None, **value) -> dict:
    """``JOBS['account']`` with a ``lab.trading.live.status`` value: positions, the journal's sleeves and the stops in force."""
    return job(at, error, {'configured': True, 'account': {'status': 'current'}, 'positions': positions,
                           'sleeves': sleeves, 'stops': {} if stops is None else stops, **value})


def coin(symbol, price, qty=1.0, **row) -> dict:
    return {'symbol': symbol.replace('/', ''), 'asset_class': 'crypto', 'side': 'long', 'qty': qty, 'current_price': price,
            **row}


MINUTE, CLOSE = '2×ATR stop, checked every minute', 'trailing 2×ATR stop, checked at the daily close'


class TestPositionIncidents(Base):
    def setUp(self):
        super().setUp()
        # The fill ledger the kill estimate's realized part reads once #747's ``alphas.live_risk`` is there (re-review of
        # #745, finding 1): no fill since the copies' NAV points, and never the machine's own ledger file.
        fills = patch.object(ledger, 'sleeve_fills', create=True, return_value=[])
        fills.start()
        self.addCleanup(fills.stop)

    def refresh(self, jobs, now, kills=lambda: KILLS):
        return n.refresh(jobs, live_dir=self.desk.live, store_dir=self.desk.store, now=now, service_env='production',
                         fence_reader=lambda _: None, kill_rules=kills)

    def positions(self, now) -> list[dict]:
        out = self.desk.items(category='positions', now=now)
        for e in out:  # the contract's fields and types, as every notify-1 event
            self.assertEqual(tuple(e), n.EVENT_FIELDS)
            self.assertEqual(e['category'], 'positions')
            self.assertIn(e['type'], n.POSITION_TYPES)
            self.assertIn(e['source_id'], (n.POSITIONS_SOURCE, n.PLAN_SOURCE))
            self.assertTrue(e['id'].startswith(e['source_id'] + ':'))
            self.assertIn(e['severity'], ('actionable', 'critical'))
            self.assertEqual((e['account_key'], e['execution_env'], e['venue']), ('alpaca:strategy', 'paper', 'alpaca'))
            self.assertTrue(e['incident_id'] and e['incident_state'] in ('open', 'resolved'))
            self.assertTrue(0 < len(e['message']) <= n.MESSAGE_MAX)
            self.assertIn(e['target']['tab'], n.TABS)
            self.assertEqual(e['time_basis'], 'source')
        return out

    def by_type(self, now) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {}
        for e in self.positions(now):
            out.setdefault(e['type'], []).append(e)
        return out

    def test_known_answers_on_the_2026_10_08_1444_jobs_copy(self):
        jobs = fixture_1444()
        out = self.refresh(jobs, T1444)
        self.assertEqual((out['sources'][n.POSITIONS_SOURCE], out['sources'][n.PLAN_SOURCE]), ('ok', 'ok'))
        got = self.by_type(T1444)
        # stop_through (critic round 4, rank 6): one incident for the basket's daily-close stops, not one per coin. The
        # four coins whose mark is through (ETH at 2,548.41, LTC, DOGE, BCH) and ARB, whose mark is 18 h stale and whose
        # close in the plan (0.1823) is through its 0.18293 stop; all five are exits in the next session's plan.
        [through] = got['stop_through']
        self.assertEqual((through['severity'], through['strategy'], through['side'], through['symbol']),
                         ('actionable', 'crypto-trend-basket', 'sell', None))
        self.assertEqual(through['message'],
                         "crypto-trend-basket: 5 of 22 coins through daily-close stops ($1,710): all in the Fri 00:10 UTC "
                         "plan; ARB on the preview's close (stale mark); the next session's check sells a coin's share "
                         "only if the day's close is through its stop")
        # No stop_near: ETH's minute stop (2,490.64) is 1.36% away, BTC's 3.8%; nothing is in the hour before the close.
        self.assertNotIn('stop_near', got)
        self.assertNotIn('kill_near', got, 'every sleeve is below half its kill (the basket used about 20%)')
        # plan_change_held: the VNQ momentum flip (+9 -> -9, Fri 10:00 ET), and the basket's provisional exits.
        [vnq] = [e for e in got['plan_change_held'] if e['symbol'] == 'VNQ']
        self.assertEqual((vnq['strategy'], vnq['side'], vnq['severity']), ('etf-tsmom-ls', 'sell', 'actionable'))
        self.assertIn('the plan flips VNQ from +9 shares to -9 shares at the Fri 10:00 ET session', vnq['message'])
        crypto = {e['symbol']: e for e in got['plan_change_held'] if e['symbol'] != 'VNQ'}
        self.assertEqual(set(crypto), BASKET_EXITS)
        self.assertTrue(all(e['strategy'] == 'crypto-trend-basket' and 'Fri 00:10 UTC' in e['message']
                            and 'provisional' in e['message'] for e in crypto.values()))
        self.assertIn('(stopped out)', crypto['ARB/USD']['message'])
        # stale_market_order: ARB's planned sell (no trade for 18 h), not SHIB's (36 min).
        [stale] = got['stale_market_order']
        self.assertEqual((stale['symbol'], stale['side']), ('ARB/USD', 'sell'))
        self.assertIn('no Alpaca trade for 18 h (last trade 2026-10-07 20:20 UTC)', stale['message'])
        # target_unfilled: the basket's LDO and WIF targets, which the broker does not hold and the plan does not buy.
        unfilled = {e['symbol']: e for e in got['target_unfilled']}
        self.assertEqual(set(unfilled), {'LDO/USD', 'WIF/USD'})
        self.assertIn('the target of crypto-trend-basket ($245.63) is not held by the broker', unfilled['LDO/USD']['message'])
        self.assertIn('sends no buy for it', unfilled['WIF/USD']['message'])
        self.assertEqual(n.position_alerts(store_dir=self.desk.store, now=T1444), [], 'none of them is critical')
        # notify-1 as frozen: 'all' never serves a position kind; 'any' serves every category.
        self.assertEqual(self.desk.items(category='all', now=T1444), [])
        self.assertEqual(len(self.desk.items(category='any', now=T1444)), out['added'])
        # A second refresh on the same inputs, now or later, adds nothing.
        self.assertEqual(self.refresh(jobs, T1444)['added'], 0)
        self.assertEqual(self.refresh(jobs, T1444 + timedelta(minutes=5))['added'], 0)

    def test_clearing_a_condition_resolves_its_incident(self):
        jobs = fixture_1444()
        self.refresh(jobs, T1444)
        later = copy_jobs = json.loads(json.dumps(jobs))
        later['account']['at'] = iso(T1444 + timedelta(minutes=1))
        rows = {r['symbol']: r for r in copy_jobs['account']['value']['positions']}
        rows['ETHUSD']['current_price'] = 2560.0  # back above the basket's close stop
        later['account']['value']['positions'].append(coin('LDO/USD', 0.45, qty=546.0))  # LDO bought
        self.assertEqual(self.refresh(later, T1444 + timedelta(minutes=1))['added'], 0)
        state = {(e['type'], e['symbol']): e['incident_state'] for e in self.positions(T1444 + timedelta(minutes=2))}
        self.assertEqual(state[('target_unfilled', 'LDO/USD')], 'resolved')
        self.assertEqual(state[('target_unfilled', 'WIF/USD')], 'open')
        # The basket's grouped close-stop incident holds (LTC, DOGE, BCH and ARB are still through): no new event, and its
        # summary now counts four coins, in place.
        self.assertEqual(state[('stop_through', None)], 'open')
        summary = self.desk.desk_state()['incidents']['pos:stop_through:daily:crypto-trend-basket']['summary']
        self.assertTrue(summary.startswith('crypto-trend-basket: 4 of 22 coins through daily-close stops'), summary)
        # Every coin back above its stop: the incident resolves.
        clear = json.loads(json.dumps(later))
        clear['account']['at'] = iso(T1444 + timedelta(minutes=2))
        stops = clear['account']['value']['stops']['crypto-trend-basket']
        for r in clear['account']['value']['positions']:
            r.pop('stale_quote', None)
            level = (stops.get(r['symbol'][:-3] + '/USD') or {}).get('stop')
            if level and r['current_price'] <= level:
                r['current_price'] = level * 1.01
        self.refresh(clear, T1444 + timedelta(minutes=2))
        state = {(e['type'], e['symbol']): e['incident_state'] for e in self.positions(T1444 + timedelta(minutes=2, seconds=30))}
        self.assertEqual(state[('stop_through', None)], 'resolved')
        # The plan for the next session no longer flips VNQ: resolved at the newer preview's read.
        later['preview']['at'] = iso(T1444 + timedelta(minutes=3))
        later['preview']['value']['sleeves']['etf-tsmom-ls']['shares']['VNQ'] = 9
        self.refresh(later, T1444 + timedelta(minutes=3))
        state = {(e['type'], e['symbol']): e['incident_state'] for e in self.positions(T1444 + timedelta(minutes=4))}
        self.assertEqual(state[('plan_change_held', 'VNQ')], 'resolved')
        self.assertEqual(state[('plan_change_held', 'DOGE/USD')], 'open')

    def test_unread_failed_or_restored_inputs_change_nothing(self):
        jobs = fixture_1444()
        self.refresh(jobs, T1444)
        opened = len(self.positions(T1444))
        failed = json.loads(json.dumps(jobs))
        failed['account'] = job(T1444 + timedelta(minutes=1), 'ReadFailed: Alpaca account read failed: TimeoutError',
                                {'account': {'status': 'failed', 'error': 'TimeoutError'}, 'sleeves': {}})
        failed['preview'] = {**failed['preview'], 'value': None, 'at': None,
                             'restored': {'ok_at': iso(T1444), 'source': 'abc1234', 'at': iso(T1444)}}
        self.assertEqual(self.refresh(failed, T1444 + timedelta(minutes=1))['added'], 0)
        self.assertEqual({e['incident_state'] for e in self.positions(T1444 + timedelta(minutes=2))}, {'open'})
        self.assertEqual(len(self.positions(T1444 + timedelta(minutes=2))), opened)
        positions = self.desk.source(n.POSITIONS_SOURCE, now=T1444 + timedelta(minutes=2))
        plan = self.desk.source(n.PLAN_SOURCE, now=T1444 + timedelta(minutes=2))
        self.assertEqual((positions['status'], positions['error_code'], positions['as_of']), ('stale', 'not_refreshed', iso(T1444)))
        self.assertEqual((plan['status'], plan['error_code']), ('stale', 'not_refreshed'))
        failed['account'] = jobs['account']
        self.refresh(failed, T1444 + timedelta(minutes=2))
        self.assertEqual(self.desk.source(n.PLAN_SOURCE, now=T1444 + timedelta(minutes=3))['error_code'], 'not_read_yet',
                         'a restored plan is not a plan of this process')
        # Not handed over at all: unavailable, as every JOBS source.
        self.refresh(None, T1444 + timedelta(minutes=3))
        self.assertEqual(self.desk.source(n.POSITIONS_SOURCE, now=T1444 + timedelta(minutes=4))['error_code'], 'not_provided')

    def test_a_minute_stop_through_is_a_heads_up_on_the_second_read_and_critical_when_unfired_for_15_minutes(self):
        """#2214: the minute check sells when the stop fires, so a mark through it is a heads-up; still through
        STOP_UNFIRED after its first sighting, the stop did not fire and only the owner can find out why."""
        sleeves = {'crypto-trend': {'tier': 'incubation', 'kind': 'crypto', 'notional': {'ETH/USD': 4859.51}}}
        stops = {'crypto-trend': {'ETH/USD': {'stop': 2490.64, 'blocked': False, 'rule': MINUTE}}}

        def read(minute, price, blocked=False):
            st = {'crypto-trend': {'ETH/USD': {**stops['crypto-trend']['ETH/USD'], 'blocked': blocked}}}
            at = T0 + timedelta(minutes=minute)
            return self.refresh({'account': account(at, [coin('ETH/USD', price, 2.0)], sleeves, st)}, at)
        read(0, 2480.0)
        self.assertEqual(self.positions(T0 + timedelta(minutes=1)), [], 'one read: the minute check may fire next')
        read(1, 2530.0)  # back above (1.6% away): a blip, never told
        read(2, 2470.0)
        self.assertEqual(self.positions(T0 + timedelta(minutes=3)), [])
        read(3, 2468.0)
        [e] = self.positions(T0 + timedelta(minutes=4))
        self.assertEqual((e['type'], e['severity'], e['symbol'], e['strategy'], e['side']),
                         ('stop_through', 'actionable', 'ETH/USD', 'crypto-trend', 'sell'))
        self.assertIn("mark 2,468.00 at or through crypto-trend's minute-checked stop 2,490.64 on 2 account reads",
                      e['message'])
        self.assertEqual(n.position_alerts(store_dir=self.desk.store, now=T0 + timedelta(minutes=4)), [],
                         'the bot is handling it: no alert issue')
        read(4, 2466.0)
        self.assertEqual(len(self.positions(T0 + timedelta(minutes=5))), 1, 'while it holds nothing is added')
        read(16, 2466.0)  # 14 min after its first sighting (minute 2): still the minute check's to fire
        self.assertEqual(len(self.positions(T0 + timedelta(minutes=17))), 1)
        read(17, 2466.0)  # 15 min: the stop did not fire
        [late] = [e for e in self.positions(T0 + timedelta(minutes=18)) if e['severity'] == 'critical']
        self.assertEqual((late['type'], late['symbol'], late['strategy'], late['side'], late['incident_state']),
                         ('stop_through', 'ETH/USD', 'crypto-trend', 'sell', 'open'))
        self.assertIn("mark 2,466.00 at or through crypto-trend's minute-checked stop 2,490.64 since 14:02 UTC, and the "
                      'stop has not fired in 15 min', late['message'])
        [alert] = n.position_alerts(store_dir=self.desk.store, now=T0 + timedelta(minutes=18))
        self.assertEqual((alert['type'], alert['symbol'], alert['strategy'], alert['since']),
                         ('stop_through', 'ETH/USD', 'crypto-trend', iso(T0 + timedelta(minutes=17))))
        self.assertIn('minute-checked stop 2,490.64', alert['text'])
        read(18, 2466.0, blocked=True)  # the stop fired: its sleeve's share is blocked until a fresh signal
        self.assertEqual({e['incident_state'] for e in self.positions(T0 + timedelta(minutes=19))}, {'resolved'})
        self.assertEqual(n.position_alerts(store_dir=self.desk.store, now=T0 + timedelta(minutes=19)), [])

    def test_stop_near_opens_within_one_percent_and_clears_past_one_and_a_half(self):
        sleeves = {'crypto-trend': {'tier': 'incubation', 'kind': 'crypto', 'notional': {'BTC/USD': 5000.0}}}
        stops = {'crypto-trend': {'BTC/USD': {'stop': 79379.45, 'blocked': False, 'rule': MINUTE}},
                 'retired-sleeve': {'BTC/USD': {'stop': 80500.0, 'blocked': False, 'rule': MINUTE}}}  # not live: ignored

        def read(minute, price):
            at = T0 + timedelta(minutes=minute)
            self.refresh({'account': account(at, [coin('BTC/USD', price, 0.06)], sleeves, stops)}, at)
            return {e['incident_state'] for e in self.positions(at + timedelta(seconds=30))}
        self.assertEqual(read(0, 80400.0), set(), '1.27% away')
        self.assertEqual(read(1, 80150.0), {'open'}, '0.96% away')
        [e] = self.positions(T0 + timedelta(minutes=2))
        self.assertEqual((e['type'], e['severity'], e['strategy']), ('stop_near', 'actionable', 'crypto-trend'))
        self.assertIn("is 0.96% above crypto-trend's minute-checked stop 79,379.45", e['message'])
        self.assertEqual(read(2, 80400.0), {'open'}, '1.27%: still near (it clears past 1.5%)')
        self.assertEqual(read(3, 80700.0), {'resolved'}, '1.64%: cleared')
        self.assertEqual(len(self.positions(T0 + timedelta(minutes=4))), 1)

    def test_a_sleeves_daily_close_stops_are_told_once_per_sleeve_per_utc_day(self):
        """Critic round 4, rank 6: a sleeve's coins through their daily-close stops are one stop_through per UTC day
        (and, in the hour before the close, one stop_near), not one per coin. While it holds, a coin crossing or
        clearing rewrites the incident's summary in place and adds no event; it resolves when none is through."""
        sleeves = {'crypto-trend-basket': {'tier': 'incubation', 'kind': 'crypto',
                                           'notional': {'LTC/USD': 357.56, 'SOL/USD': 438.49, 'XRP/USD': 381.98}}}
        stops = {'crypto-trend-basket': {'LTC/USD': {'stop': 65.1568, 'blocked': False, 'rule': CLOSE},
                                         'SOL/USD': {'stop': 111.803, 'blocked': False, 'rule': CLOSE},
                                         'XRP/USD': {'stop': 1.40662, 'blocked': False, 'rule': CLOSE}}}

        def read(at, ltc, sol=115.0, xrp=1.45):
            rows = [coin('LTC/USD', ltc, 4.9), coin('SOL/USD', sol, 3.9), coin('XRP/USD', xrp, 270.0)]
            self.refresh({'account': account(at, rows, sleeves, stops)}, at)
            return [(e['type'], e['incident_state']) for e in sorted(self.positions(at + timedelta(seconds=1)),
                                                                      key=lambda e: (e['occurred_at'], e['type']))]

        def summary(kind='stop_through'):
            return self.desk.desk_state()['incidents'][f'pos:{kind}:daily:crypto-trend-basket']['summary']
        day = datetime(2026, 10, 8, tzinfo=timezone.utc)
        self.assertEqual(read(day + timedelta(hours=10), 64.5, sol=110.0), [('stop_through', 'open')], 'two coins: one')
        [e] = self.positions(day + timedelta(hours=10, seconds=1))
        self.assertEqual((e['symbol'], e['strategy'], e['side'], e['severity'], e['status']),
                         (None, 'crypto-trend-basket', 'sell', 'actionable', None))
        told = ("crypto-trend-basket: 2 of 3 coins through daily-close stops ($796); the next session's plan could not "
                'be read')
        self.assertTrue(e['message'].startswith(told), e['message'])
        # XRP crosses too: the same incident, no event; its summary counts three coins, in place.
        self.assertEqual(read(day + timedelta(hours=10, minutes=30), 64.5, sol=110.0, xrp=1.40), [('stop_through', 'open')])
        self.assertTrue(summary().startswith('crypto-trend-basket: 3 of 3 coins through daily-close stops ($1,178)'))
        [e] = self.positions(day + timedelta(hours=10, minutes=31))
        self.assertTrue(e['message'].startswith(told), 'the event stays as it was told')
        # LTC and SOL lose their marks while XRP is back above: through or not is unknown, so the incident stays.
        self.assertEqual(read(day + timedelta(hours=10, minutes=45), None, sol=None), [('stop_through', 'open')])
        self.assertEqual(read(day + timedelta(hours=11), 66.0), [('stop_through', 'resolved')], 'none through')
        self.assertEqual(read(day + timedelta(hours=12), 64.0), [('stop_through', 'resolved')], 'once per sleeve per UTC day')
        # In the hour before the 00:00 UTC close the coins through are also near the close: one incident for the sleeve.
        late = read(day + timedelta(hours=23, minutes=30), 64.0, sol=110.0)
        self.assertEqual(late, [('stop_through', 'resolved'), ('stop_near', 'open')])
        [near] = [e for e in self.positions(day + timedelta(hours=23, minutes=31)) if e['type'] == 'stop_near']
        self.assertTrue(near['message'].startswith('crypto-trend-basket: 2 of 3 coins through daily-close stops ($796) '
                                                   'with the close at 00:00 UTC 30 min away'), near['message'])
        self.assertEqual((near['severity'], near['symbol'], near['strategy']), ('actionable', None, 'crypto-trend-basket'))
        # The next UTC day: the close passed, so the near incident clears, and the coins still through are told again.
        nxt = read(day + timedelta(days=1, hours=1), 64.0)
        self.assertEqual(sorted(nxt), [('stop_near', 'resolved'), ('stop_through', 'open'), ('stop_through', 'resolved')])
        # Through without a break across the next midnight: the same incident, no second event.
        self.assertEqual(len(read(day + timedelta(days=2, minutes=30), 64.0)), 3)

    def test_a_close_stop_on_a_stale_mark_is_judged_on_the_plans_close_or_says_so(self):
        """Critic round 4, rank 12: a row flagged stale (``stale_quote``) is judged on its rule price, the close the
        plan was priced on (``explain[coin].close``) when it is finite and above 0 and the plan is at most 2 h older
        than the account read; else on the stale mark, which the message names ('stale mark, last trade 4 h ago')."""
        at = datetime(2026, 10, 8, 21, 31, 43, tzinfo=timezone.utc)
        sleeves = {'crypto-trend-basket': {'tier': 'incubation', 'kind': 'crypto', 'notional': {'RENDER/USD': 326.04}}}
        stops = {'crypto-trend-basket': {'RENDER/USD': {'stop': 1.837, 'blocked': False, 'rule': CLOSE}}}
        stale = {'last_trade_at': '2026-10-08T17:21:05.1Z', 'reason': 'no Alpaca trade for 4 h'}

        def read(minute, close=1.85, computed=at - timedelta(minutes=20), preview_error=None):
            now = at + timedelta(minutes=minute)
            plan = {'status': 'preview', 'computed_at': iso(computed), 'session_at': '2026-10-09T10:00:00-04:00',
                    'sleeves': {}, 'orders': [],
                    'crypto': {'session_at': '2026-10-09T00:10:00+00:00', 'orders': [],
                               'sleeves': {'crypto-trend-basket': {'notional': {'RENDER/USD': 309.72},
                                                                   'explain': {'RENDER/USD': {'close': close}}}}}}
            self.refresh({'account': account(now, [coin('RENDER/USD', 1.782, 183.0, stale_quote=stale)], sleeves, stops),
                          'preview': job(now, preview_error, plan)}, now)
            return self.desk.desk_state()['incidents'].get('pos:stop_through:daily:crypto-trend-basket')
        self.assertIsNone(read(0), 'the mark 1.782 (4 h old) is through 1.837; the rule price 1.85 is not')
        stale_told = ('crypto-trend-basket: 1 of 1 coins through daily-close stops ($326): none in the Fri 00:10 UTC plan '
                      '(RENDER); RENDER (stale mark, last trade 4 h ago)')
        self.assertEqual(read(1, close=float('nan'))['summary'], stale_told, 'no finite close: the stale mark judges')
        [e] = self.positions(at + timedelta(minutes=1, seconds=30))
        self.assertTrue(e['message'].startswith(stale_told), e['message'])
        self.assertEqual(read(2, close=0.0)['summary'], stale_told, "the plan's close of a tiny price can round to 0")
        self.assertIsNone(read(3), 'back on the rule price: not through')
        self.assertEqual(self.positions(at + timedelta(minutes=3, seconds=30))[0]['incident_state'], 'resolved')
        # A plan computed more than 2 h before the read, or one that failed, gives no rule price.
        for name, kw in (('old', {'computed': at - timedelta(hours=3)}), ('failed', {'preview_error': 'ReadFailed: x'})):
            (Path(self.tmp.name) / name).mkdir()
            self.desk = Desk(Path(self.tmp.name) / name)
            got = read(0, **kw)['summary']
            self.assertTrue(got.endswith('RENDER (stale mark, last trade 4 h ago)'), (name, got))
        self.assertIn("; the next session's plan could not be read;", got)

    def test_kill_near_crosses_half_and_four_fifths_of_the_kill_the_alphas_read(self):
        def read(minute, nav, kills=lambda: KILLS):
            at = T0 + timedelta(minutes=minute)
            sleeves = {'crypto-trend-basket': {'tier': 'incubation', 'kind': 'crypto', 'nav': nav, 'peak': 1.0,
                                               'updated': iso(T0), 'notional': {}},
                       'etf-sma-trend': {'nav': 0.99, 'peak': 1.0, 'shares': {}, 'updated': iso(T0)}}
            self.refresh({'account': account(at, [], sleeves)}, at, kills=kills)
            return {(e['strategy'], e['severity'], e['incident_state']) for e in self.positions(at + timedelta(seconds=1))
                    if e['type'] == 'kill_near'}
        self.assertEqual(read(0, 0.90), set(), '40% of the -25% kill')
        self.assertEqual(read(1, 0.86), {('crypto-trend-basket', 'actionable', 'open')}, '56%')
        [half] = [e for e in self.positions(T0 + timedelta(minutes=2)) if e['type'] == 'kill_near']
        self.assertIn('crypto-trend-basket: model NAV drawdown -14.0% has used 56% of its -25% kill (past 50%)', half['message'])
        self.assertEqual(n.position_alerts(store_dir=self.desk.store, now=T0 + timedelta(minutes=2)), [], '50% is actionable')
        # #2214: past 80% is a second heads-up; the latch at 100% is the critical event (kill_latched), and the
        # kill-rule alert class (ops/jobs/alerts.py KILL_SHARE) opens its own issue at 80%.
        self.assertEqual(read(2, 0.79), {('crypto-trend-basket', 'actionable', 'open')})
        [late] = [e for e in self.positions(T0 + timedelta(minutes=3)) if e['incident_id'] != half['incident_id']]
        self.assertIn('-21.0% has used 84% of its -25% kill (past 80%)', late['message'])
        self.assertEqual(n.position_alerts(store_dir=self.desk.store, now=T0 + timedelta(minutes=3)), [])
        # An unreadable kill list changes nothing: the incidents stay open, never cleared for "no kill".
        self.assertEqual({s for _, _, s in read(3, 0.95, kills=lambda: None)}, {'open'})
        self.assertEqual({s for _, _, s in read(4, 0.95, kills=lambda: 1 / 0)}, {'open'})
        self.assertEqual({s for _, _, s in read(5, 0.95)}, {'resolved'})
        # The default reader is alphas[].risk.kill's source: lab.desk.alphas.sleeve_specs, and the incubation kill.
        from lab.desk import alphas
        with patch.object(alphas, 'sleeve_specs', return_value={'etf-sma-trend': {'tier': 'promoted', 'kill': -0.02}}):
            got = read(6, 0.95, kills=None)
        self.assertEqual(got, {('crypto-trend-basket', 'actionable', 'resolved'), ('etf-sma-trend', 'actionable', 'open')},
                         "etf-sma-trend's -1% is half of a -2% kill")
        with patch.object(alphas, 'sleeve_specs', return_value={}), patch.dict(alphas._CACHE, {('failed', 'specs'): True}):
            self.assertEqual(n._default_kill_rules(), None, 'a failed read is unknown, never "no kill rule"')

    def test_a_target_not_held_after_two_sessions_without_a_plan(self):
        def read(at, updated, held=()):
            sleeves = {'crypto-trend-basket': {'tier': 'incubation', 'kind': 'crypto', 'updated': iso(updated),
                                               'notional': {'LDO/USD': 245.63, 'AAVE/USD': 332.71}}}
            rows = [coin('AAVE/USD', 172.2, 1.95)] + [coin(s, 1.0, 10.0) for s in held]
            self.refresh({'account': account(at, rows, sleeves)}, at)
            return [e for e in self.positions(at + timedelta(seconds=1)) if e['type'] == 'target_unfilled']
        s1, s2 = datetime(2026, 10, 7, 0, 10, tzinfo=timezone.utc), datetime(2026, 10, 8, 0, 10, tzinfo=timezone.utc)
        self.assertEqual(read(s1 + timedelta(minutes=20), s1), [], 'its session may still be filling')
        self.assertEqual(read(s1 + timedelta(hours=2), s1), [], 'one session, and no plan to say the next one will not buy')
        [e] = read(s2 + timedelta(hours=2), s2)
        self.assertEqual((e['symbol'], e['side'], e['strategy'], e['incident_state']),
                         ('LDO/USD', 'buy', 'crypto-trend-basket', 'open'))
        self.assertIn('is not held by the broker after 2 of its sessions (since 2026-10-07 00:10 UTC)', e['message'])
        [e] = read(s2 + timedelta(hours=3), s2, held=('LDO/USD',))
        self.assertEqual(e['incident_state'], 'resolved')

    # -- critic review of #726: the grace window, a failed plan, unknown parts, the AI-ideas kill, a coin never traded

    def unfilled_log(self) -> list[tuple]:
        state = json.loads((self.desk.store / 'state.json').read_text())
        return [(x['key'], x['action']) for x in state['incident_log'] if x['key'].startswith('pos:unfilled:')]

    def test_an_unheld_target_stays_one_incident_through_the_next_sessions_grace_window(self):
        """Review F1: the every-minute job refreshes inside the 60-min grace window after the next crypto session. A
        target still unheld there is not judged (its incident neither resolves nor reopens, its memory is kept), and
        after the window it holds on the two-session rule: one incident and one event each for LDO and WIF."""
        jobs = fixture_1444()
        self.refresh(jobs, T1444)
        session = datetime(2026, 10, 9, 0, 10, 24, tzinfo=timezone.utc)  # the next crypto session: LDO and WIF still unheld
        nxt = json.loads(json.dumps(jobs))
        for name in ('crypto-trend', 'crypto-trend-basket'):
            nxt['account']['value']['sleeves'][name]['updated'] = iso(session)
        nxt['preview']['at'] = nxt['preview']['value']['computed_at'] = iso(session + timedelta(minutes=1))
        nxt['preview']['value']['crypto']['session_at'] = '2026-10-10T00:10:00+00:00'  # still targets both, no buy
        for minutes in range(1, 100, 4):
            at = session + timedelta(minutes=minutes)
            nxt['account']['at'] = iso(at)
            self.refresh(nxt, at)
        later = session + timedelta(minutes=101)
        unfilled = [e for e in self.positions(later) if e['type'] == 'target_unfilled']
        first = '2026-10-08T14:43:40+00:00'  # the 14:44 jobs copy's account read: each incident is still the first one
        self.assertEqual(sorted((e['symbol'], e['incident_state'], e['occurred_at']) for e in unfilled),
                         [('LDO/USD', 'open', first), ('WIF/USD', 'open', first)])
        self.assertEqual(sorted(self.unfilled_log()), [('pos:unfilled:LDOUSD', 'open'), ('pos:unfilled:WIFUSD', 'open')])
        self.assertEqual(self.desk.desk_cp(n.POSITIONS_SOURCE)['unheld']['LDOUSD'],
                         ['2026-10-08T00:10:24+00:00', '2026-10-09T00:10:24+00:00'])

    def test_the_two_session_rule_fires_through_refreshes_inside_each_grace_window(self):
        """Review F1: with refreshes inside both sessions' grace windows (no plan), an always-unheld target is told once,
        on the first read after the second session's window, and the third session's window changes nothing."""
        def read(at, updated):
            sleeves = {'crypto-trend-basket': {'tier': 'incubation', 'kind': 'crypto', 'updated': iso(updated),
                                               'notional': {'LDO/USD': 245.63, 'AAVE/USD': 332.71}}}
            self.refresh({'account': account(at, [coin('AAVE/USD', 172.2, 1.95)], sleeves)}, at)
            return [(e['symbol'], e['incident_state']) for e in self.positions(at + timedelta(seconds=1))
                    if e['type'] == 'target_unfilled']
        s1 = datetime(2026, 10, 7, 0, 10, tzinfo=timezone.utc)
        s2, s3 = s1 + timedelta(days=1), s1 + timedelta(days=2)
        for at, updated in [(s1 + timedelta(minutes=m), s1) for m in (1, 20, 59, 61, 120)] + \
                           [(s2 - timedelta(minutes=1), s1)] + [(s2 + timedelta(minutes=m), s2) for m in (1, 20, 59)]:
            self.assertEqual(read(at, updated), [], at)
        self.assertEqual(read(s2 + timedelta(minutes=61), s2), [('LDO/USD', 'open')])
        [e] = [e for e in self.positions(s2 + timedelta(minutes=62)) if e['type'] == 'target_unfilled']
        self.assertIn('is not held by the broker after 2 of its sessions (since 2026-10-07 00:10 UTC)', e['message'])
        for at in [s3 + timedelta(minutes=m) for m in (1, 30, 59, 61, 120)]:
            self.assertEqual(read(at, s3), [('LDO/USD', 'open')], at)
        self.assertEqual(self.unfilled_log(), [('pos:unfilled:LDOUSD', 'open')])

    def test_a_failed_or_restored_preview_keeps_the_plan_based_target_incidents(self):
        """Review F2: LDO and WIF are open on the plan's basis (one session, the next plan sends no buy). A failed or a
        restored preview cannot say that again or the opposite, so neither resolves nor reopens; the broker's read alone
        still resolves one that is bought."""
        jobs = fixture_1444()
        self.refresh(jobs, T1444)

        def unfilled(now):
            return sorted((e['symbol'], e['incident_state']) for e in self.positions(now) if e['type'] == 'target_unfilled')
        failed = json.loads(json.dumps(jobs))
        failed['account']['at'] = iso(T1444 + timedelta(minutes=1))
        failed['preview'] = {**failed['preview'], 'error': 'ReadFailed: preview failed: TimeoutError',
                             'at': iso(T1444 + timedelta(minutes=1))}
        self.refresh(failed, T1444 + timedelta(minutes=1))
        self.assertEqual(unfilled(T1444 + timedelta(minutes=1, seconds=5)), [('LDO/USD', 'open'), ('WIF/USD', 'open')])
        restored = json.loads(json.dumps(failed))
        restored['account']['at'] = iso(T1444 + timedelta(minutes=2))
        restored['preview'] = {**jobs['preview'], 'at': None, 'ok_at': None,
                               'restored': {'ok_at': jobs['preview']['at'], 'source': 'abc1234', 'at': iso(T1444)}}
        self.refresh(restored, T1444 + timedelta(minutes=2))
        self.assertEqual(unfilled(T1444 + timedelta(minutes=2, seconds=5)), [('LDO/USD', 'open'), ('WIF/USD', 'open')])
        restored['account']['at'] = iso(T1444 + timedelta(minutes=3))
        restored['account']['value']['positions'].append(coin('LDO/USD', 0.45, qty=546.0))  # LDO bought
        self.refresh(restored, T1444 + timedelta(minutes=3))
        self.assertEqual(unfilled(T1444 + timedelta(minutes=3, seconds=5)), [('LDO/USD', 'resolved'), ('WIF/USD', 'open')])
        good = json.loads(json.dumps(restored))
        good['account']['at'] = good['preview']['at'] = iso(T1444 + timedelta(minutes=4))
        good['preview']['restored'] = None
        self.refresh(good, T1444 + timedelta(minutes=4))
        self.assertEqual(unfilled(T1444 + timedelta(minutes=4, seconds=5)), [('LDO/USD', 'resolved'), ('WIF/USD', 'open')])
        self.assertEqual(sorted(self.unfilled_log()), [('pos:unfilled:LDOUSD', 'open'), ('pos:unfilled:LDOUSD', 'resolve'),
                                                       ('pos:unfilled:WIFUSD', 'open')])

    def test_a_part_that_could_not_be_judged_is_unknown_to_the_alert_class_never_clear(self):
        """Review F3, regraded by #2342: a sleeve past 80% of its kill while the kill list cannot be read raises
        nothing; since #2214 a kill crossing is a heads-up, never a position-class incident, so the unread list is
        recorded (``unjudged``) but the class is judged (``[]``): the kill-rule class reads the served kill itself. An
        open critical incident is served, and the crossing is told once the list reads again. Stops that cannot be read
        can hide an unfired stop: the class is unknown (None), never an all-clear."""
        basket = {'crypto-trend-basket': {'tier': 'incubation', 'kind': 'crypto', 'nav': 0.79, 'peak': 1.0,
                                          'updated': iso(T0), 'notional': {'ETH/USD': 4859.51}}}
        stop = {'crypto-trend-basket': {'ETH/USD': {'stop': 2490.64, 'blocked': False, 'rule': MINUTE}}}

        def read(minute, kills, price=2600.0, stops=stop):
            at = T0 + timedelta(minutes=minute)
            acct = account(at, [coin('ETH/USD', price, 2.0)], basket, stops)
            if stops is None:
                del acct['value']['stops']  # lab.trading.live.status served no stop state
            self.refresh({'account': acct}, at, kills=kills)
            return n.position_alerts(store_dir=self.desk.store, now=at + timedelta(seconds=5))
        self.assertEqual(read(0, lambda: None), [], 'an unread kill list cannot hide an unfired stop')
        self.assertEqual(self.desk.desk_cp(n.POSITIONS_SOURCE)['unjudged'], ['kill_rules'], 'recorded all the same')
        self.assertEqual(read(1, lambda: 1 / 0), [])
        self.assertEqual(self.positions(T0 + timedelta(minutes=2)), [])
        # A critical incident open in a part that was judged (a minute stop unfired for STOP_UNFIRED) is served, so it
        # still reaches the issue.
        read(2, lambda: None, price=2480.0)
        self.assertEqual(read(3, lambda: None, price=2470.0), [], 'through on 2 reads: a heads-up, not critical')
        [alert] = read(17, lambda: None, price=2470.0)
        self.assertEqual((alert['type'], alert['key']), ('stop_through', 'pos:stop_through:unfired:ETHUSD:crypto-trend-basket'))
        # The list reads again: the crossing is told (a heads-up, #2214), and the class is judged whole.
        self.assertEqual(read(18, lambda: KILLS, price=2600.0), [])
        [cross] = [e for e in self.positions(T0 + timedelta(minutes=19)) if e['type'] == 'kill_near' and 'past 80%' in e['message']]
        self.assertEqual(cross['severity'], 'actionable')
        self.assertIn('-21.0% has used 84% of its -25% kill', cross['message'])
        # The stops in force cannot be read: a held coin's minute stop is unknown, never "not through".
        wide = ({**KILLS[0], 'crypto-trend-basket': {'tier': 'incubation', 'kill': -0.5}}, -0.25)  # 42% used: not near
        self.assertEqual(read(19, lambda: wide), [])
        self.assertIsNone(read(20, lambda: wide, stops=None))
        self.assertEqual(self.desk.desk_cp(n.POSITIONS_SOURCE)['unjudged'], ['stops'])
        self.assertEqual(read(21, lambda: wide), [])

    def test_kill_near_reads_the_ai_ideas_kill_from_the_plan(self):
        """Review F4: the AI-ideas sleeve's kill reads (realized + unrealized) / budget from the plan's ``ai_ideas``
        against lab.trading.live.ai_limits' -15% (alphas[].risk for that sleeve). Its crossings are kill_near like any sleeve's;
        a failed plan judges nothing; a latched kill (the account's ``ai_ideas.killed``; kill_latched reports it) leaves
        nothing near it."""
        def read(minute, realized, unrealized, error=None, killed=False):
            at = T0 + timedelta(minutes=minute)
            sleeves = {'ai-ideas': {'shares': {}, 'tier': 'ai', 'capital': 5000.0, 'updated': iso(T0)}}
            plan = {'status': 'preview', 'computed_at': iso(at), 'session_at': '2026-09-29T10:00:00-04:00', 'sleeves': {},
                    'orders': [], 'ai_ideas': {'budget': 5000.0, 'realized': realized, 'unrealized': unrealized,
                                               'killed': bool(killed)}}
            self.refresh({'account': account(at, [], sleeves, ai_ideas={'killed': iso(at)} if killed else {}),
                          'preview': job(at, error, plan)}, at)
            return sorted((e['strategy'], e['severity'], e['incident_state'])
                          for e in self.positions(at + timedelta(seconds=1)) if e['type'] == 'kill_near')
        self.assertEqual(read(0, 10.0, -300.0), [], '-5.8%: 39% of the -15% kill')
        self.assertEqual(read(1, -200.0, -350.0), [('ai-ideas', 'actionable', 'open')], '-11.0%: 73%')
        [half] = [e for e in self.positions(T0 + timedelta(minutes=2)) if e['type'] == 'kill_near']
        self.assertIn('ai-ideas: net P&L of its closed and open ideas is -11.0% of its budget, 73% of its -15% kill '
                      '(past 50%)', half['message'])
        self.assertNotIn('5,000', half['message'], 'never a balance')
        both = [('ai-ideas', 'actionable', 'open')] * 2  # past 50% and past 80%: heads-ups (#2214)
        self.assertEqual(read(2, -300.0, -350.0), both)
        self.assertIn('pos:kill_near:ai-ideas:80', self.desk.desk_state()['incidents'])
        self.assertEqual(n.position_alerts(store_dir=self.desk.store, now=T0 + timedelta(minutes=3)), [])
        self.assertEqual(read(3, 0.0, 0.0, error='ReadFailed: preview failed'), both)
        self.assertEqual(read(4, -300.0, -500.0, killed=True), [('ai-ideas', 'actionable', 'resolved')] * 2)
        # The default reader serves that kill with the sleeves' own (lab.trading.live.ai_limits, as alphas[].risk.kill).
        from lab.trading import live
        from lab.desk import alphas
        with patch.object(alphas, 'sleeve_specs', return_value={'etf-sma-trend': {'tier': 'promoted', 'kill': -0.2}}):
            specs, _ = n._default_kill_rules()
        self.assertEqual(specs['ai-ideas']['kill'], live.ai_limits()['kill_drawdown'])

    def test_the_ai_ideas_kill_near_resolves_on_the_accounts_latch_not_the_previews_copy(self):
        """Re-review of #726: the hourly preview runs refresh_ai_sleeve on a copy of the journal, so its plan's
        ``ai_ideas.killed`` can read True outside the open/reconcile window while the real latch (the account value's
        ``ai_ideas.killed``, the journal's, which kill_latched reads) is unset. Only the real latch resolves the AI-ideas
        kill_near incidents; until then the measure is judged as for any sleeve, so past the kill both stay open, their
        summaries follow the measure, and a bounce does not tell it again as a new incident."""
        def read(minute, realized, unrealized, plan_killed=False, latched=None):
            at = T0 + timedelta(minutes=minute)
            sleeves = {'ai-ideas': {'shares': {}, 'tier': 'ai', 'capital': 5000.0, 'updated': iso(T0)}}
            plan = {'status': 'preview', 'computed_at': iso(at), 'session_at': '2026-09-29T10:00:00-04:00', 'sleeves': {},
                    'orders': [], 'ai_ideas': {'budget': 5000.0, 'realized': realized, 'unrealized': unrealized,
                                               'killed': plan_killed}}
            book = {'budget': 5000.0, 'killed': iso(latched)} if latched else {'budget': 5000.0}
            self.refresh({'account': account(at, [], sleeves, ai_ideas=book), 'preview': job(at, None, plan)}, at)
            return sorted((e['severity'], e['incident_state']) for e in self.positions(at + timedelta(seconds=1))
                          if e['type'] == 'kill_near')

        def log():
            state = json.loads((self.desk.store / 'state.json').read_text())
            return [(x['key'].rsplit(':', 1)[1], x['action']) for x in state['incident_log']
                    if x['key'].startswith('pos:kill_near:ai-ideas:')]

        both_open = [('actionable', 'open')] * 2  # past 50% and past 80%: heads-ups (#2214)
        self.assertEqual(read(0, -300.0, -350.0), both_open, '-13.0%: 87% of the -15% kill')
        # The preview's copy latches at -16%; the account's journal has not (no open session, no reconcile window).
        self.assertEqual(read(60, -300.0, -500.0, plan_killed=True), both_open, 'past the kill: still near it')
        held = self.desk.desk_state()['incidents']['pos:kill_near:ai-ideas:80']
        self.assertIn('-16.0% of its budget, 107% of its -15% kill', held['summary'], 'the held one follows its measure')
        self.assertEqual(read(120, -300.0, -420.0), both_open, '-14.4% bounce: the same two incidents')
        self.assertEqual(log(), [('50', 'open'), ('80', 'open')], 'opened once, never resolved and re-told')
        # The open session latches the journal: the account value carries it, kill_latched reports it, both resolve.
        self.assertEqual(read(180, -300.0, -500.0, plan_killed=True, latched=T0 + timedelta(minutes=175)),
                         [('actionable', 'resolved')] * 2)
        self.assertEqual(n.position_alerts(store_dir=self.desk.store, now=T0 + timedelta(minutes=181)), [])
        self.assertEqual(log(), [('50', 'open'), ('80', 'open'), ('50', 'resolve'), ('80', 'resolve')])
        # A latch with no readable plan is still a latch: nothing near it, judged, not unknown.
        at = T0 + timedelta(minutes=240)
        self.refresh({'account': account(at, [], {'ai-ideas': {'shares': {}, 'tier': 'ai', 'updated': iso(T0)}},
                                         ai_ideas={'killed': iso(T0 + timedelta(minutes=175))}),
                      'preview': job(at, 'ReadFailed: preview failed', None)}, at)
        self.assertEqual(n.position_alerts(store_dir=self.desk.store, now=at + timedelta(seconds=1)), [])

    def test_a_planned_market_order_on_a_coin_with_no_alpaca_trade_is_stale(self):
        """Review F5: lab.trading.live flags a held coin with no Alpaca trade at all as ``{last_trade_at: null, reason: 'no
        Alpaca trade'}``: the stalest book, so a planned market order on it is stale_market_order. A coin not held
        carries no flag and is not judged (documented in docs/product/ui-spec.md)."""
        at = T0
        sleeves = {'crypto-trend-basket': {'tier': 'incubation', 'kind': 'crypto', 'updated': iso(at - timedelta(hours=14)),
                                           'notional': {'ARB/USD': 143.5}}}
        rows = [coin('ARB/USD', 0.24, 594.4, stale_quote={'last_trade_at': None, 'reason': 'no Alpaca trade'})]
        plan = {'status': 'preview', 'computed_at': iso(at), 'session_at': '2026-09-29T10:00:00-04:00', 'sleeves': {},
                'orders': [], 'crypto': {'session_at': '2026-09-29T00:10:00+00:00', 'sleeves': {},
                                         'orders': [{'symbol': 'ARB/USD', 'side': 'sell', 'type': 'market', 'qty': '594.4'},
                                                    {'symbol': 'BONK/USD', 'side': 'buy', 'type': 'market',
                                                     'notional': '200'}]}}
        self.refresh({'account': account(at, rows, sleeves), 'preview': job(at, None, plan)}, at)
        [e] = [e for e in self.positions(at + timedelta(seconds=1)) if e['type'] == 'stale_market_order']
        self.assertEqual((e['symbol'], e['side']), ('ARB/USD', 'sell'))
        self.assertIn('goes into a book with no Alpaca trade on record', e['message'])

    def test_the_query_serves_position_kinds_only_when_asked(self):
        self.refresh(fixture_1444(), T1444)
        self.desk.activity(T1444, 'system', 'Bot started (source abc1234)')
        self.refresh(fixture_1444(), T1444 + timedelta(minutes=1))
        later = T1444 + timedelta(minutes=2)
        everything = self.desk.items(category='any', now=later)
        self.assertEqual({e['category'] for e in everything}, {'positions', 'system'})
        self.assertEqual([e['type'] for e in self.desk.items(category='all', now=later)], ['service_started'])
        self.assertEqual({e['category'] for e in self.desk.items(category='positions', now=later)}, {'positions'})
        self.assert_contract(self.desk.query(now=later))  # notify-1 as frozen, for the old client
        with self.assertRaises(n.BadRequest):
            self.desk.query(category='position')

    # -- critic round 4, rank 6: the 21:32 UTC jobs copy, the kill estimate, the grouped close stops, held summaries

    def basket_day_pl(self, jobs, used) -> dict:
        """``jobs`` with the basket's paper day P&L moved (on AAVE, which only the basket holds) so that the estimate
        ``alphas[].risk.live`` serves for it uses ``used`` of its kill: nav × (1 + pl / capital) / peak = 1 + used × kill."""
        jobs = json.loads(json.dumps(jobs))
        v = jobs['account']['value']
        s = v['sleeves']['crypto-trend-basket']
        now_pl = self.served_live(jobs, 'crypto-trend-basket', pl=True)
        want = s['capital'] * ((1 - used * 0.25) * s['peak'] / s['nav'] - 1)
        row = next(r for r in v['positions'] if r['symbol'] == 'AAVEUSD')
        row['unrealized_intraday_pl'] = round(row['unrealized_intraday_pl'] + want - now_pl, 2)
        return jobs

    @staticmethod
    def served_live(jobs, name, pl=False):
        """What /api/desk serves as ``alphas[].risk.live`` (or the day P&L it reads) for sleeve ``name`` on the account
        job's value, built as terminal/service.py builds it: ``alphas.sleeve_alpha`` over ``slim_sleeves`` and
        ``book.holdings`` (with #747, also the fill ledger, read as ``setUp`` serves it, and the account job's journal
        record). The notification job must tell the same estimate."""
        from lab.desk import alphas, book
        v = jobs['account']['value']
        slim = {n: {**{k: s[k] for k in ('tier', 'kind', 'capital', 'nav', 'peak', 'updated') if s.get(k) is not None},
                    'targets': (s.get('notional') if s.get('notional') or s.get('kind') == 'crypto' else s.get('shares'))
                    or {}} for n, s in v['sleeves'].items()}
        items = book.holdings(v['positions'], slim, None, None, None, None)
        if pl:
            return alphas.money(items, name)['today_pl']
        shared = {'fills': ledger.sleeve_fills(v['sleeves'][name].get('updated')), 'journal': v['sleeves'][name]} \
            if hasattr(alphas, 'live_risk') else {}
        row = alphas.sleeve_alpha(name, spec=KILLS[0][name], killed=None, sleeve=slim[name], history=None, row=None,
                                  items=items, plan=None, hedge_value=None, now=T2132, account=v['account'], **shared)
        return row['risk']['live']

    @staticmethod
    @contextlib.contextmanager
    def estimate_747():
        """#747's estimate (``alphas.live_risk``, the one entry point the desk and the bell share: the open legs' paper
        day P&L plus what the sleeve realized since its NAV point, from the fill ledger and its journal record). On a
        tree with #747, its own functions, unchanged. On one without, stand-ins with #747's contract for what these tests
        read (``alphas.realized_parts``): the realized part is null when the ledger was not read (``fills`` None), a bot
        fill of the sleeve's asset class between its NAV point and the Alpaca read is not attributed yet, or a fill
        attributed to it has no mark in the journal record; else each such fill's ``−q × (price − mark)`` less its fee
        share. ``risk_live`` takes it keyword-only and is null without it. Either PR may land first (re-review of #745,
        finding 1; round 3)."""
        from lab.desk import alphas
        if hasattr(alphas, 'live_risk'):
            yield
            return
        bare = alphas.risk_live

        def realized(name, sleeve, fills, journal, account):
            if not isinstance(fills, list):
                return None
            t0, t1 = datetime.fromisoformat(sleeve['updated']), datetime.fromisoformat(account['asOf'])
            crypto = sleeve.get('kind') == 'crypto' or isinstance(sleeve.get('notional'), dict)
            marks, total = (journal or {}).get('marks'), 0.0
            for f in fills:
                frac = (f.get('sleeves') or {}).get(name)
                if not t0 <= datetime.fromisoformat(f['at']) <= t1 or (not frac and ('/' in f['symbol']) != crypto):
                    continue
                if not frac:
                    if f.get('status') not in ('split', 'inferred', 'direct') and f.get('bot') is not False:
                        return None  # a bot fill whose sleeves are not known yet
                    continue
                mark = (marks or {}).get(f['symbol'])
                if mark is None:
                    return None
                q = (1 if f['side'] == 'buy' else -1) * f['qty'] * frac
                total += -q * (f['price'] - mark) - (f.get('fee') or 0.0) * abs(frac)
            return total

        def risk_live(nav, peak, kill, today_pl, capital, account, *, realized, basis=None):
            if realized is None:
                return None
            est = bare(nav, peak, kill, None if today_pl is None else today_pl + realized, capital, account)
            return est and {**est, 'realized_since_usd': round(realized, 2)}

        def live_risk(name, sleeve, kill, items, account, *, fills, journal):
            return risk_live(sleeve.get('nav'), sleeve.get('peak'), kill, alphas.money(items or [], name)['today_pl'],
                             sleeve.get('capital'), account, realized=realized(name, sleeve, fills, journal, account or {}))
        with patch.multiple(alphas, create=True, live_risk=live_risk, risk_live=risk_live):
            yield

    def test_known_answers_on_the_2026_10_08_2132_jobs_copy(self):
        """The production desk at 21:32 UTC on 2026-10-08: 14 basket coins were through their daily-close stops on
        their marks (up to 28 incidents a night before), RENDER and BONK on 4-hour-old prints, YFI's 18-hour-old mark
        above its stop while the plan's close is through it. The basket's drawdown estimate was 37.5% of its kill."""
        doc = fixture_2132()
        jobs = doc['jobs']
        self.refresh(jobs, T2132)
        got = self.by_type(T2132)
        [through] = got['stop_through']  # one incident for the basket, not 14
        self.assertEqual((through['strategy'], through['symbol'], through['side'], through['severity']),
                         ('crypto-trend-basket', None, 'sell', 'actionable'))
        self.assertEqual(through['message'],
                         'crypto-trend-basket: 13 of 22 coins through daily-close stops ($4,927): 11 in the Fri 00:10 UTC '
                         'plan, 2 not in it (ADA, BONK); BONK (stale mark, last trade 4 h ago), SHIB (stale mark, last '
                         "trade 3 h ago); ARB, DOGE, LTC, SUSHI, YFI on the preview's close (stale marks)")
        # RENDER (mark 1.782, 4 h old; the plan's close 1.85; stop 1.837) and CRV (0.3305; 0.337; 0.33589) are not
        # through on the rule price; YFI (2,377.03, 18 h old; 2,302.0; 2,364.10) is.
        self.assertNotIn('RENDER', through['message'])
        self.assertNotIn('CRV', through['message'])
        self.assertNotIn('stop_near', got, 'not in the hour before the close')
        # The rule reads 20.4% of the basket's -25% kill and the estimate 37.5% (as /api/desk served it): nothing near.
        self.assertEqual(doc['risk']['crypto-trend-basket']['live']['used_est'], 0.375)
        served, then = self.served_live(jobs, 'crypto-trend-basket'), doc['risk']['crypto-trend-basket']['live']
        # The fields served then (#747 adds realized_since_usd and pp_left and rewrites basis; with no fill since the
        # NAV point the estimate is the same)
        self.assertEqual({k: served[k] for k in ('drawdown_est', 'used_est', 'at')},
                         {k: then[k] for k in ('drawdown_est', 'used_est', 'at')})
        self.assertNotIn('kill_near', got)
        self.assertEqual(n.position_alerts(store_dir=self.desk.store, now=T2132), [])
        self.assertEqual(self.refresh(jobs, T2132 + timedelta(minutes=1))['added'], 0)

    def test_kill_near_on_the_estimate_between_sessions(self):
        """The basket's estimate at 52% and at 85% of its kill are heads-ups (#2214: the latch is the critical event;
        ops/jobs/alerts.py's kill-rule class opens its own issue at 80%), so neither reaches the position alert class. Each is
        labelled (event ``status: 'estimate'``, 'estimated', its time and basis), and is the value /api/desk serves as
        ``alphas[].risk.live`` on the same read."""
        jobs = fixture_2132()['jobs']
        half = self.basket_day_pl(jobs, 0.52)
        self.assertEqual(self.served_live(half, 'crypto-trend-basket')['used_est'], 0.52)
        self.refresh(half, T2132)
        [e] = self.by_type(T2132)['kill_near']
        self.assertEqual((e['severity'], e['strategy'], e['status'], e['symbol'], e['target']),
                         ('actionable', 'crypto-trend-basket', 'estimate', None, {'tab': 'desk', 'anchor': 'alphas'}))
        self.assertEqual(e['message'],
                         'crypto-trend-basket: estimated drawdown -13.0% has used 52% of its -25% kill (past 50%); '
                         "estimate at 21:31 UTC, from the model NAV of 00:10 UTC moved by the sleeve's paper day P&L; the "
                         'kill rule checks only at the session, on closes')
        self.assertEqual(n.position_alerts(store_dir=self.desk.store, now=T2132), [], '50% is actionable')
        later = self.basket_day_pl(jobs, 0.85)
        later['account']['at'] = iso(T2132 + timedelta(minutes=1))
        self.assertEqual(self.served_live(later, 'crypto-trend-basket')['used_est'], 0.85)
        self.refresh(later, T2132 + timedelta(minutes=1))
        [late] = [e for e in self.by_type(T2132 + timedelta(minutes=2))['kill_near'] if 'past 80%' in e['message']]
        self.assertEqual((late['severity'], late['status']), ('actionable', 'estimate'))
        self.assertIn('estimated drawdown -21.2% has used 85% of its -25% kill (past 80%); estimate at 21:31 UTC',
                      late['message'])
        self.assertIn('pos:kill_est:crypto-trend-basket:80:20261008T001024Z', self.desk.desk_state()['incidents'])
        self.assertEqual(n.position_alerts(store_dir=self.desk.store, now=T2132 + timedelta(minutes=2)), [])

    def test_a_kill_estimate_resolves_on_a_newer_session_nav_or_below_its_clear_level(self):
        """An estimate's kill_near resolves once a session NAV newer than it reads, or once the estimate is more than
        KILL_EST_CLEAR (5 points of the kill) under its level; an estimate that cannot be computed changes nothing; a
        level the rule's own reading passes is told by the rule's kill_near alone."""
        base = fixture_2132()['jobs']

        def read(minute, used, **sleeve):
            jobs = json.loads(json.dumps(base))
            jobs['account']['value']['sleeves']['crypto-trend-basket'].update(sleeve)
            if used is None:  # a basket position without its day P&L: no estimate
                next(r for r in jobs['account']['value']['positions'] if r['symbol'] == 'AAVEUSD')['unrealized_intraday_pl'] = None
            else:
                jobs = self.basket_day_pl(jobs, used)
            at = T2132 + timedelta(minutes=minute)
            jobs['account']['at'] = iso(at)
            self.refresh(jobs, at)
            return sorted((e['status'] or 'rule', e['severity'], e['incident_state'])
                          for e in self.positions(at + timedelta(seconds=1)) if e['type'] == 'kill_near')

        def summary():
            return self.desk.desk_state()['incidents']['pos:kill_est:crypto-trend-basket:50:20261008T001024Z']['summary']
        self.assertEqual(read(0, 0.52), [('estimate', 'actionable', 'open')])
        self.assertEqual(read(1, 0.47), [('estimate', 'actionable', 'open')], 'above the 45% clear level: held')
        self.assertIn('has used 47% of its -25% kill', summary(), 'its summary follows the estimate, in place')
        self.assertEqual(read(2, None), [('estimate', 'actionable', 'open')], 'no estimate: not judged')
        self.assertEqual(read(3, 0.44), [('estimate', 'actionable', 'resolved')], 'under 45%: resolved')
        self.assertEqual(read(4, 0.52), [('estimate', 'actionable', 'open'), ('estimate', 'actionable', 'resolved')])
        # The 00:10 UTC session: a newer NAV reads. The estimate on the old NAV resolves; on the new one (the day P&L
        # left as it was) it is still past half, so a new one opens, keyed by the new NAV.
        session = iso(datetime(2026, 10, 9, 0, 10, 24, tzinfo=timezone.utc))
        self.assertEqual(read(160, 0.52, updated=session),
                         [('estimate', 'actionable', 'open'), ('estimate', 'actionable', 'resolved'),
                          ('estimate', 'actionable', 'resolved')])
        # A NAV past half its kill: the rule's own kill_near tells the 50% level, the estimate does not tell it again.
        self.assertEqual(read(161, 0.6, updated=session, nav=0.88),
                         [('estimate', 'actionable', 'resolved'), ('estimate', 'actionable', 'resolved'),
                          ('estimate', 'actionable', 'resolved'), ('rule', 'actionable', 'open')])

    def test_a_held_critical_incident_follows_its_measure(self):
        """Review of #726 (#735): an open critical incident's summary, which the alert class serves, is rewritten on
        every read that still shows it, so a held critical never understates the condition; the event stays as it was
        told. Since #2214 the critical position incident is a minute stop unfired for STOP_UNFIRED."""
        sleeves = {'crypto-trend': {'tier': 'incubation', 'kind': 'crypto', 'notional': {'ETH/USD': 4859.51}}}
        stops = {'crypto-trend': {'ETH/USD': {'stop': 2490.64, 'blocked': False, 'rule': MINUTE}}}

        def read(minute, price):
            at = T0 + timedelta(minutes=minute)
            self.refresh({'account': account(at, [coin('ETH/USD', price, 2.0)], sleeves, stops)}, at)
            return n.position_alerts(store_dir=self.desk.store, now=at + timedelta(seconds=1))
        read(0, 2480.0)
        self.assertEqual(read(1, 2470.0), [])
        [alert] = read(15, 2466.0)
        self.assertIn('mark 2,466.00 at or through', alert['text'])
        [alert] = read(16, 2400.0)
        self.assertIn('mark 2,400.00 at or through', alert['text'])
        events = [e['message'] for e in self.positions(T0 + timedelta(minutes=17)) if e['severity'] == 'critical']
        self.assertEqual(len(events), 1)
        self.assertIn('mark 2,466.00', events[0], 'the event is immutable')

    # -- critic round 3 follow-ups (#735): the guards of #726 that survived mutation

    def test_a_held_coin_with_no_mark_under_a_minute_stop_is_unknown_to_the_alert_class(self):
        """``unjudged: ['marks']``: a held coin with no usable mark under a live, non-blocked minute stop may be through
        it: the alert class is served unknown (None), never an all-clear."""
        sleeves = {'crypto-trend': {'tier': 'incubation', 'kind': 'crypto', 'notional': {'ETH/USD': 4859.51}}}
        stops = {'crypto-trend': {'ETH/USD': {'stop': 2490.64, 'blocked': False, 'rule': MINUTE}}}
        self.refresh({'account': account(T0, [coin('ETH/USD', None, 2.0)], sleeves, stops)}, T0)
        self.assertEqual(self.desk.desk_cp(n.POSITIONS_SOURCE)['unjudged'], ['marks'])
        self.assertIsNone(n.position_alerts(store_dir=self.desk.store, now=T0 + timedelta(seconds=5)))
        at = T0 + timedelta(minutes=1)
        self.refresh({'account': account(at, [coin('ETH/USD', 2600.0, 2.0)], sleeves, stops)}, at)
        self.assertEqual(n.position_alerts(store_dir=self.desk.store, now=at + timedelta(seconds=5)), [])

    def test_an_ai_sleeve_kill_with_no_plan_measure_is_recorded_not_a_position_unknown(self):
        """``unjudged: ['ai_kill']``: a live AI-ideas sleeve whose kill measure cannot be read (a failed preview, or one
        with no upcoming session and so no ``ai_ideas``) is recorded as not judged. Since #2214 its kill crossing is a
        heads-up, so it cannot hide a position-class incident: the class reads judged (``[]``, #2342)."""
        sleeves = {'ai-ideas': {'shares': {}, 'tier': 'ai', 'capital': 5000.0, 'updated': iso(T0)}}
        idle = {'status': 'no_upcoming_session', 'computed_at': iso(T0)}
        for minute, preview in ((0, job(T0, 'ReadFailed: preview failed', None)), (1, job(T0 + timedelta(minutes=1), None, idle))):
            at = T0 + timedelta(minutes=minute)
            self.refresh({'account': account(at, [], sleeves), 'preview': preview}, at)
            self.assertEqual(self.desk.desk_cp(n.POSITIONS_SOURCE)['unjudged'], ['ai_kill'], minute)
            self.assertEqual(n.position_alerts(store_dir=self.desk.store, now=at + timedelta(seconds=5)), [], minute)

    def test_a_part_not_judged_while_a_critical_is_open_is_named_on_the_issue_items(self):
        """Review of #726 (#735): with a critical incident open the class is firing, not unknown, so a part the latest
        read could not judge (here the stops in force, while a minute stop is unfired) must not read as checked.
        ``position_alerts`` serves each open item with the checkpoint's ``unjudged`` STOP_PARTS, and ops/jobs/alerts.py names
        them on the ``position`` issue's items. A kill part is not named (#2342): it cannot hide an unfired stop. A read
        that judges every stop part serves ``unjudged: []`` and no note."""
        sleeves = {'crypto-trend': {'tier': 'incubation', 'kind': 'crypto', 'notional': {'ETH/USD': 4859.51}},
                   'crypto-trend-basket': {'tier': 'incubation', 'kind': 'crypto', 'nav': 0.79, 'peak': 1.0,
                                           'updated': iso(T0), 'notional': {}}}
        stops = {'crypto-trend': {'ETH/USD': {'stop': 2490.64, 'blocked': False, 'rule': MINUTE}}}
        spec = importlib.util.spec_from_file_location('desk_alerts_test', Path(__file__).parents[2] / 'ops' / 'jobs' / 'alerts.py')
        alerts = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(alerts)

        def read(minute, kills, stops_read=True):
            at = T0 + timedelta(minutes=minute)
            acct = account(at, [coin('ETH/USD', 2468.0, 2.0)], sleeves, stops)
            if not stops_read:
                del acct['value']['stops']  # lab.trading.live.status served no stop state
            self.refresh({'account': acct}, at, kills=kills)
            served = n.position_alerts(store_dir=self.desk.store, now=at + timedelta(seconds=5))
            return served, alerts.eval_position(served)
        read(0, lambda: None)
        read(1, lambda: None)  # through on 2 reads: a heads-up
        served, result = read(15, lambda: None)  # unfired for STOP_UNFIRED: critical; the kill list unread
        stop_key = 'pos:stop_through:unfired:ETHUSD:crypto-trend'
        self.assertEqual(self.desk.desk_cp(n.POSITIONS_SOURCE)['unjudged'], ['kill_rules'])
        self.assertEqual([(a['key'], a['unjudged']) for a in served], [(stop_key, [])], 'a kill part is not named')
        self.assertEqual(result.status, 'firing')
        self.assertFalse(any('could not judge' in i['text'] for i in result.items.values()), result.items)
        served, result = read(16, lambda: KILLS, stops_read=False)  # the stops unread: the open stop is not judged
        self.assertEqual([(a['key'], a['unjudged']) for a in served], [(stop_key, ['stops'])])
        self.assertEqual(result.status, 'firing')
        self.assertTrue(result.items[stop_key]['text'].endswith(
            '(the latest read could not judge the stops in force, so another unfired stop would not be listed)'),
            result.items[stop_key]['text'])
        served, result = read(17, lambda: KILLS)  # judged whole: no note
        self.assertEqual([(a['key'], a['unjudged']) for a in served], [(stop_key, [])])
        self.assertFalse(any('could not judge' in i['text'] for i in result.items.values()), result.items)

    def test_a_plan_computed_before_the_session_keeps_a_one_session_target_incident(self):
        """The one-session ``target_unfilled`` rule rests on the plan for the next session; a preview computed at or
        before the target's session does not speak for the next one (``computed <= session``): the incident it opened
        on a good plan neither resolves nor is told again."""
        s1 = datetime(2026, 10, 8, 0, 10, tzinfo=timezone.utc)
        sleeves = {'crypto-trend-basket': {'tier': 'incubation', 'kind': 'crypto', 'updated': iso(s1),
                                           'notional': {'LDO/USD': 245.63}}}

        def read(at, computed, buys):
            plan = {'status': 'preview', 'computed_at': iso(computed), 'session_at': '2026-10-08T10:00:00-04:00',
                    'sleeves': {}, 'orders': [],
                    'crypto': {'session_at': '2026-10-09T00:10:00+00:00',
                               'sleeves': {'crypto-trend-basket': {'notional': {'LDO/USD': 245.63}}},
                               'orders': [{'symbol': 'LDO/USD', 'side': 'buy', 'type': 'market', 'notional': '245.63'}]
                               if buys else []}}
            self.refresh({'account': account(at, [], sleeves), 'preview': job(at, None, plan)}, at)
            return [(e['symbol'], e['incident_state']) for e in self.positions(at + timedelta(seconds=1))
                    if e['type'] == 'target_unfilled']
        self.assertEqual(read(s1 + timedelta(hours=2), s1 + timedelta(hours=1, minutes=55), False), [('LDO/USD', 'open')])
        # The preview job's value is now one computed before the session, which plans a buy: it does not speak for the
        # next session, so the incident stays (never resolved and told again on the next good plan).
        self.assertEqual(read(s1 + timedelta(hours=3), s1 - timedelta(minutes=5), True), [('LDO/USD', 'open')])
        self.assertEqual(read(s1 + timedelta(hours=4), s1 + timedelta(hours=3, minutes=55), False), [('LDO/USD', 'open')])
        self.assertEqual(self.unfilled_log(), [('pos:unfilled:LDOUSD', 'open')])

    # -- review of #745 (critic re-verification of the overnight incidents)

    def test_an_estimate_that_raises_is_recorded_never_clear(self):
        """F2: an estimate that could not be computed because computing it raised (a code error, such as a changed
        ``alphas.risk_live`` signature, while /api/desk may still serve ``risk.live``) is not a null estimate. It is
        logged, the checkpoint's ``unjudged`` names ``kill_est``, and an open estimate incident stays open. Since #2214
        an estimate's crossing is a heads-up, so it cannot hide a position-class incident: that class stays judged
        (#2342). A legitimate null (a basket position without its day P&L: the desk serves no estimate either) is only
        not judged."""
        from lab.desk import alphas, book
        crit = self.basket_day_pl(fixture_2132()['jobs'], 0.85)

        def at_minute(minute, jobs=crit):
            jobs = json.loads(json.dumps(jobs))
            jobs['account']['at'] = iso(T2132 + timedelta(minutes=minute))
            return jobs, T2132 + timedelta(minutes=minute)

        def alerts(at):
            return n.position_alerts(store_dir=self.desk.store, now=at + timedelta(seconds=5))
        null, at = at_minute(0)
        next(r for r in null['account']['value']['positions'] if r['symbol'] == 'AAVEUSD')['unrealized_intraday_pl'] = None
        self.refresh(null, at)
        self.assertEqual(self.desk.desk_cp(n.POSITIONS_SOURCE)['unjudged'], [], 'a null estimate is no error')
        self.assertEqual(alerts(at), [])

        def boom(*_a, **_k):
            raise TypeError("risk_live() missing 1 required positional argument: 'realized'")
        for minute, target, fake in ((1, alphas, {'risk_live': boom}), (2, book, {'holdings': boom})):
            jobs, at = at_minute(minute)
            with patch.multiple(target, **fake), self.assertLogs('lab.core.notifications', 'WARNING') as logged:
                self.refresh(jobs, at)
            self.assertIn('the kill estimate could not be computed for', logged.output[0])
            self.assertIn('crypto-trend-basket (TypeError)', logged.output[0])
            self.assertEqual(self.desk.desk_cp(n.POSITIONS_SOURCE)['unjudged'], ['kill_est'], minute)
            self.assertEqual(alerts(at), [], f'{minute}: an estimate cannot hide an unfired stop (#2342)')
            self.assertNotIn('kill_near', self.by_type(at + timedelta(seconds=1)))
        # Computed again: the crossing is told (a heads-up, #2214) and the class is judged whole.
        jobs, at = at_minute(3)
        self.refresh(jobs, at)
        self.assertEqual(alerts(at), [])
        self.assertEqual(self.desk.desk_cp(n.POSITIONS_SOURCE)['unjudged'], [])
        self.assertIn('pos:kill_est:crypto-trend-basket:80:20261008T001024Z', self.desk.desk_state()['incidents'])
        # It raises again: the open incident is not judged, so it stays open; the position class stays judged.
        jobs, at = at_minute(4)
        with patch.object(alphas, 'risk_live', boom), self.assertLogs('lab.core.notifications', 'WARNING'):
            self.refresh(jobs, at)
        self.assertEqual(alerts(at), [])
        self.assertEqual({e['incident_state'] for e in self.by_type(at + timedelta(seconds=1))['kill_near']}, {'open'})

    def test_an_unread_fill_ledger_is_recorded_never_clear(self):
        """Re-review of #745, finding 1: with #747 the estimate is ``alphas.live_risk``, whose realized part reads the
        fill ledger and is null without it. The bell reads the ledger itself (``lab.accounting.ledger.sleeve_fills`` since the
        earliest NAV point it estimates), never through ``alphas.ledger_fills``, which turns an error into None: a read
        that raises, or one that returns None (no ledger file, an unreadable one), is an estimate that could not be
        computed, not a null one. At 85% of the basket's kill it is logged and recorded (``unjudged``), never a clear
        (the position class stays judged: an estimate cannot hide an unfired stop, #2342); with the ledger read the
        crossing is told (a heads-up, #2214); unread again, the open incident stays open."""
        crit = self.basket_day_pl(fixture_2132()['jobs'], 0.85)
        key = 'pos:kill_est:crypto-trend-basket:80:20261008T001024Z'

        def read(minute, **ledger_read):
            jobs = json.loads(json.dumps(crit))
            at = T2132 + timedelta(minutes=minute)
            jobs['account']['at'] = iso(at)
            with self.estimate_747(), patch.object(ledger, 'sleeve_fills', create=True, **ledger_read) as sleeve_fills:
                if ledger_read.get('return_value') == []:
                    self.refresh(jobs, at)
                    logged = None
                else:
                    with self.assertLogs('lab.core.notifications', 'WARNING') as logs:
                        self.refresh(jobs, at)
                    logged = logs.output[0]
            # once, from the earliest NAV point of the sleeves estimated (the crypto sleeves' 00:10 UTC session)
            sleeve_fills.assert_called_once_with(jobs['account']['value']['sleeves']['crypto-trend-basket']['updated'])
            return at, logged, n.position_alerts(store_dir=self.desk.store, now=at + timedelta(seconds=5))
        for minute, ledger_read, why in ((1, {'side_effect': OSError('disk I/O error')}, 'OSError'),
                                         (2, {'return_value': None}, 'the fill ledger not read')):
            at, logged, alerts = read(minute, **ledger_read)
            self.assertIn(f'crypto-trend-basket ({why})', logged)
            self.assertEqual(self.desk.desk_cp(n.POSITIONS_SOURCE)['unjudged'], ['kill_est'], why)
            self.assertEqual(alerts, [], f'{why}: an estimate cannot hide an unfired stop (#2342)')
            self.assertNotIn('kill_near', self.by_type(at + timedelta(seconds=1)))
        at, logged, alerts = read(3, return_value=[])
        self.assertEqual((alerts, self.desk.desk_cp(n.POSITIONS_SOURCE)['unjudged']), ([], []))
        self.assertIn(key, self.desk.desk_state()['incidents'])
        at, logged, alerts = read(4, side_effect=OSError('disk I/O error'))
        self.assertEqual(alerts, [], 'not judged: recorded, the position class stays judged')
        self.assertIn(key, self.desk.desk_state()['incidents'], 'not judged: the open incident stays')
        self.assertEqual({e['incident_state'] for e in self.by_type(at + timedelta(seconds=1))['kill_near']}, {'open'})

    def test_the_estimate_message_names_what_the_sleeve_realized_since_its_nav_point(self):
        """Re-review of #745, finding 1: #747's estimate adds what the sleeve realized since its NAV point
        (``risk.live.realized_since_usd``: a stop that sold a leg overnight left the open legs' day P&L). The message
        names it when it rounds to a dollar or more; with nothing realized, or before #747, it reads as before."""
        from lab.desk import alphas
        jobs = fixture_2132()['jobs']
        estimate = {'drawdown_est': -0.13, 'used_est': 0.52, 'pp_left': 0.12, 'at': '2026-10-08T21:31:41.832606+00:00',
                    'basis': 'estimate: …'}
        moved = {-412.37: ' and -$412 realized since', 35.5: ' and $36 realized since', -0.14: '', None: ''}
        for realized, said in moved.items():
            self.desk = Desk(Path(tempfile.mkdtemp(dir=self.tmp.name)))  # its own store: each case is told once
            est = dict(estimate, **({} if realized is None else {'realized_since_usd': realized}))
            with patch.object(alphas, 'live_risk', create=True, return_value=est):
                self.refresh(jobs, T2132)
            [e] = [e for e in self.positions(T2132 + timedelta(seconds=1))
                   if e['type'] == 'kill_near' and e['strategy'] == 'crypto-trend-basket']
            self.assertEqual(e['message'],
                             'crypto-trend-basket: estimated drawdown -13.0% has used 52% of its -25% kill (past 50%); '
                             "estimate at 21:31 UTC, from the model NAV of 00:10 UTC moved by the sleeve's paper day "
                             f'P&L{said}; the kill rule checks only at the session, on closes', realized)

    # -- review of #745, round 3: #747's estimate held on its realized part, and that part through the bell

    BASKET_KEY = 'pos:kill_est:crypto-trend-basket:80:20261008T001024Z'
    AAVE_SALE = {'id': 1, 'order_id': 'o-1', 'symbol': 'AAVE/USD', 'side': 'sell', 'qty': 2.0, 'price': 165.0,
                 'fee': 0.83, 'at': '2026-10-08T12:00:00+00:00', 'status': 'split', 'path': 'reconcile',
                 'sleeves': {'crypto-trend-basket': 1.0}, 'client_order_id': 'lab-reconcile-1', 'bot': True}
    # The same fill before ``lab.accounting.ledger.attribute`` reached it: a bot order whose sleeves are not known yet.
    AAVE_PENDING = {**AAVE_SALE, 'status': None, 'path': None, 'sleeves': {}}

    def test_a_fill_not_attributed_yet_holds_the_kill_estimate_never_clear(self):
        """With #747, ``alphas.live_risk`` is null while a bot fill of the sleeve's asset class since its NAV point is
        not attributed yet (``realized_parts``): about one 5-minute ledger sync after a session or stop fill, longer
        while Alpaca order lookups fail. At 85% of the basket's kill the bell took that null for a legitimate one, and
        the alert class read all-clear (``position_alerts == []``) exactly when the kill warning matters. The rule's
        inputs give an estimate with nothing realized, so the estimate is held: logged and ``unjudged`` names
        ``kill_est`` (since #2214 the crossing is a heads-up, so the position class stays judged, #2342). A null on the
        rule's inputs (a position without its day P&L, an Alpaca read that is not current) stays a legitimate null with
        the same fill pending. Attributed, the crossing is told (a heads-up, #2214); held again, the open incident
        stays open."""
        crit = self.basket_day_pl(fixture_2132()['jobs'], 0.85)
        crit['account']['value']['sleeves']['crypto-trend-basket']['marks'] = {'AAVE/USD': 175.0}

        def read(minute, fills, edit=lambda v: None):
            jobs = json.loads(json.dumps(crit))
            at = T2132 + timedelta(minutes=minute)
            jobs['account']['at'] = iso(at)
            edit(jobs['account']['value'])
            with self.estimate_747(), patch.object(ledger, 'sleeve_fills', create=True, return_value=fills), \
                    patch.object(n.log, 'warning') as warning:
                self.refresh(jobs, at)
            logged = ' '.join(m for m in (c.args[0] % c.args[1:] for c in warning.call_args_list) if 'kill estimate' in m)
            return (at, logged, self.desk.desk_cp(n.POSITIONS_SOURCE)['unjudged'],
                    n.position_alerts(store_dir=self.desk.store, now=at + timedelta(seconds=5)))

        def no_crypto_day_pl(v):
            for r in v['positions']:
                if r['asset_class'] == 'crypto':
                    r['unrealized_intraday_pl'] = None

        def not_current(v):
            v['account']['status'] = 'stale'
        for minute, edit in ((0, no_crypto_day_pl), (1, not_current)):  # legitimate nulls: only not judged
            at, logged, unjudged, alerts = read(minute, [self.AAVE_PENDING], edit)
            self.assertEqual((logged, unjudged, alerts), ('', [], []), minute)
        at, logged, unjudged, alerts = read(2, [self.AAVE_PENDING])
        self.assertIn('crypto-trend-basket (held: its realized part since the NAV point not told yet)', logged)
        self.assertEqual(unjudged, ['kill_est'])
        self.assertEqual(alerts, [], 'a held estimate cannot hide an unfired stop (#2342)')
        self.assertNotIn('kill_near', self.by_type(at + timedelta(seconds=1)))
        at, logged, unjudged, alerts = read(3, [self.AAVE_SALE])  # attributed: the crossing is told, judged whole
        self.assertEqual((alerts, unjudged, logged), ([], [], ''))
        self.assertIn(self.BASKET_KEY, self.desk.desk_state()['incidents'])
        later = {**self.AAVE_PENDING, 'id': 2, 'order_id': 'o-2', 'at': '2026-10-08T21:00:00+00:00'}
        at, logged, unjudged, alerts = read(4, [self.AAVE_SALE, later])  # held again: not judged, so it stays open
        self.assertEqual((alerts, unjudged), ([], ['kill_est']))
        self.assertIn(self.BASKET_KEY, self.desk.desk_state()['incidents'])
        self.assertEqual({e['incident_state'] for e in self.by_type(at + timedelta(seconds=1))['kill_near']}, {'open'})

    def test_a_realized_sale_since_the_nav_point_reaches_the_bell(self):
        """The bell gives #747's estimate the fill ledger and the journal record it prices against (``_estimate``:
        ``fills``, ``journal``). A sale the basket's split record gives it since its NAV point, priced against the
        journal's mark of the coin, moves the estimate by what it realized: 2 AAVE sold at 165.00 against the 175.00
        mark, less the 0.83 fee, is -$20.83, which takes the basket's 85% estimate to 86%, and the message names it. On
        a tree with #747 it is what /api/desk serves on the same read. Read with no fills it would say 85% and name
        nothing; without the journal record the sale has no mark, and the estimate would be held (unknown)."""
        from lab.desk import alphas
        jobs = self.basket_day_pl(fixture_2132()['jobs'], 0.85)
        jobs['account']['value']['sleeves']['crypto-trend-basket']['marks'] = {'AAVE/USD': 175.0}
        if hasattr(alphas, 'live_risk'):  # #747 on this tree: the desk's own estimate on the same read
            with patch.object(ledger, 'sleeve_fills', return_value=[self.AAVE_SALE]):
                served = self.served_live(jobs, 'crypto-trend-basket')
            self.assertEqual((served['drawdown_est'], served['used_est'], served['realized_since_usd']),
                             (-0.214496, 0.858, -20.83))
        with self.estimate_747(), patch.object(ledger, 'sleeve_fills', create=True, return_value=[self.AAVE_SALE]):
            self.refresh(jobs, T2132)
        self.assertEqual(self.desk.desk_cp(n.POSITIONS_SOURCE)['unjudged'], [])
        [late] = [e for e in self.by_type(T2132 + timedelta(seconds=1))['kill_near'] if 'past 80%' in e['message']]
        self.assertEqual(late['message'],
                         'crypto-trend-basket: estimated drawdown -21.4% has used 86% of its -25% kill (past 80%); '
                         "estimate at 21:31 UTC, from the model NAV of 00:10 UTC moved by the sleeve's paper day P&L "
                         'and -$21 realized since; the kill rule checks only at the session, on closes')
        self.assertIn(self.BASKET_KEY, self.desk.desk_state()['incidents'])

    def test_a_close_window_story_keeps_its_basis_labels_whole(self):
        """F3: in the hour before the close the grouped message's lead is longer. At 23:30 on the 21:32 copy the
        stop_near story with every coin named is over MESSAGE_MAX, and cutting it cut the stale-mark labels. Names give
        way to counts, so the story keeps the stale-mark and preview-close labels whole and never ends cut ('…'); the
        stop_through story, which fits, keeps every name. Review of #745 (#760): the coins the plan does not exit (ADA,
        BONK) are named longest: the preview-close names go first, then the stale marks' ages."""
        jobs = json.loads(json.dumps(fixture_2132()['jobs']))
        at = datetime(2026, 10, 8, 23, 30, tzinfo=timezone.utc)
        jobs['account']['at'] = iso(at)
        jobs['preview']['at'] = jobs['preview']['value']['computed_at'] = iso(at - timedelta(minutes=10))
        self.refresh(jobs, at)
        got = self.by_type(at + timedelta(minutes=1))
        [near], [through] = got['stop_near'], got['stop_through']
        near_story = ('crypto-trend-basket: 13 of 22 coins through daily-close stops ($4,927) with the close at 00:00 UTC '
                      '30 min away: 11 in the Fri 00:10 UTC plan, 2 not in it (ADA, BONK); BONK (stale mark, last trade '
                      "6 h ago) and 1 more on stale marks; 5 on the preview's close (stale marks)")
        self.assertEqual(near['message'], near_story)
        self.assertEqual(through['message'],
                         'crypto-trend-basket: 13 of 22 coins through daily-close stops ($4,927): 11 in the Fri 00:10 UTC '
                         'plan, 2 not in it (ADA, BONK); BONK (stale mark, last trade 6 h ago), SHIB (stale mark, last '
                         "trade 5 h ago); ARB, DOGE, LTC, SUSHI, YFI on the preview's close (stale marks)")
        incidents = self.desk.desk_state()['incidents']
        self.assertEqual(incidents['pos:stop_near:daily:crypto-trend-basket']['summary'], near_story)
        # However many coins and however long their names: every level of detail keeps its labels whole and fits.
        through = [{'key': f'COIN{i}USD', 'short': False, 'price': 1.0, 'name': f'LONGCOINNAME{i:02d}',
                    'basis': ('stale', 'preview', 'mark')[i % 3], 'stale': 'stale mark, last trade 11 h ago'}
                   for i in range(30)]
        lead = 'crypto-trend-basket: 30 of 30 coins through daily-close stops ($123,456) with the close at 00:00 UTC 59 min away'
        story = n._fit_close_story(lead, through, None, 'crypto-trend-basket')
        self.assertLessEqual(len(story), n.MESSAGE_MAX)
        self.assertEqual(n.clean_message(story), story, 'never cut')
        self.assertTrue(story.endswith("; 10 on the preview's close (stale marks)"), story)
        self.assertRegex(story, r'; (LONGCOINNAME00 \(stale mark, last trade 11 h ago\)[^;]* more on stale marks|10 on stale '
                                r'marks);')

    def test_a_close_story_at_its_last_levels_names_the_coins_not_exited_and_counts_the_stale_marks(self):
        """Review of #745 (#760): the not-in-plan list and the preview-close list have their own counts, and the stale
        marks' ages give way before the names of the coins the next session's plan does not exit. A lead long enough to
        drop every stale age still names those coins, and the stale marks keep their count label ('; 10 on stale
        marks'), whole and never cut."""
        through = [{'key': f'COIN{i}USD', 'short': False, 'price': 1.0, 'name': f'LONGCOINNAME{i:02d}',
                    'basis': ('stale', 'preview', 'mark')[i % 3], 'stale': 'stale mark, last trade 11 h ago'}
                   for i in range(30)]
        plan = {'crypto': {'session_at': '2026-10-09T00:10:00+00:00', 'sleeves': {'crypto-trend-basket': {
            'notional': {f'COIN{i}/USD': 10.0 if i < 2 else 0.0 for i in range(30)}}}}}
        lead = 'crypto-trend-basket: 30 of 30 coins through daily-close stops ($123,456) with the close at 00:00 UTC 59 min away'
        story = n._fit_close_story(lead, through, plan, 'crypto-trend-basket')
        self.assertEqual(story, lead + ': 28 in the Fri 00:10 UTC plan, 2 not in it (LONGCOINNAME00, LONGCOINNAME01); '
                                       "10 on stale marks; 10 on the preview's close (stale marks)")
        self.assertLessEqual(len(story), n.MESSAGE_MAX)
        self.assertEqual(n.clean_message(story), story, 'never cut')

    def test_a_coin_not_told_yet_that_crosses_after_the_sleeves_incident_resolved_is_told(self):
        """F4: each coin of a sleeve's grouped close-stop incident is told once per UTC day. After the morning's
        incident (LTC) resolves, a set with a coin not told yet (SOL beside LTC; later XRP alone) is a new condition:
        told, as one incident. Coins all told already that day crossing again are not told again; the next UTC day
        tells them afresh."""
        sleeves = {'crypto-trend-basket': {'tier': 'incubation', 'kind': 'crypto',
                                           'notional': {'LTC/USD': 357.56, 'SOL/USD': 438.49, 'XRP/USD': 381.98}}}
        stops = {'crypto-trend-basket': {'LTC/USD': {'stop': 65.1568, 'blocked': False, 'rule': CLOSE},
                                         'SOL/USD': {'stop': 111.803, 'blocked': False, 'rule': CLOSE},
                                         'XRP/USD': {'stop': 1.40662, 'blocked': False, 'rule': CLOSE}}}
        day = datetime(2026, 10, 8, tzinfo=timezone.utc)

        def read(hours, ltc=66.0, sol=115.0, xrp=1.45):
            at = day + timedelta(hours=hours)
            rows = [coin('LTC/USD', ltc, 4.9), coin('SOL/USD', sol, 3.9), coin('XRP/USD', xrp, 270.0)]
            self.refresh({'account': account(at, rows, sleeves, stops)}, at)
            return [(e['incident_state'], e['message'].split(' through')[0]) for e in
                    sorted(self.positions(at + timedelta(seconds=1)), key=lambda e: e['occurred_at'])]
        self.assertEqual(read(10, ltc=64.5), [('open', 'crypto-trend-basket: 1 of 3 coins')])
        self.assertEqual(read(11), [('resolved', 'crypto-trend-basket: 1 of 3 coins')])
        self.assertEqual(read(15, ltc=64.5, sol=110.0), [('resolved', 'crypto-trend-basket: 1 of 3 coins'),
                                                         ('open', 'crypto-trend-basket: 2 of 3 coins')], 'SOL is new')
        [_, afternoon] = sorted(self.positions(day + timedelta(hours=15, seconds=1)), key=lambda e: e['occurred_at'])
        self.assertTrue(afternoon['message'].startswith('crypto-trend-basket: 2 of 3 coins through daily-close stops ($796)'),
                        afternoon['message'])
        self.assertEqual({s for s, _ in read(16)}, {'resolved'})
        self.assertEqual(len(read(17, ltc=64.5, sol=110.0)), 2, 'LTC and SOL were both told today')
        self.assertEqual(read(18, xrp=1.40)[-1], ('open', 'crypto-trend-basket: 1 of 3 coins'), 'XRP was not')
        self.assertEqual(len(read(19)), 3)
        self.assertEqual(len(read(20, ltc=64.5, sol=110.0, xrp=1.40)), 3, 'all three told today')
        self.assertEqual(read(25, ltc=64.5)[-1], ('open', 'crypto-trend-basket: 1 of 3 coins'), 'a new UTC day')

    def test_a_stale_rows_rule_price_falls_back_to_another_sleeves_close(self):
        """F6: a stale row's rule price is the sleeve's own ``explain[coin].close`` first, then another sleeve's (crypto
        plan first, sleeves by name, then the US plan): every sleeve's explain close is the same daily close. Only
        another sleeve explains RENDER here, so its close 1.85 judges and the 4-hour-old mark 1.782 is not through
        1.837; the sleeve's own close wins when it has one."""
        at = datetime(2026, 10, 8, 21, 31, 43, tzinfo=timezone.utc)
        sleeves = {'crypto-trend-basket': {'tier': 'incubation', 'kind': 'crypto', 'notional': {'RENDER/USD': 326.04}}}
        stops = {'crypto-trend-basket': {'RENDER/USD': {'stop': 1.837, 'blocked': False, 'rule': CLOSE}}}
        stale = {'last_trade_at': '2026-10-08T17:21:05.1Z', 'reason': 'no Alpaca trade for 4 h'}

        def read(minute, crypto_sleeves, us_sleeves=None):
            now = at + timedelta(minutes=minute)
            plan = {'status': 'preview', 'computed_at': iso(at - timedelta(minutes=20)),
                    'session_at': '2026-10-09T10:00:00-04:00', 'sleeves': us_sleeves or {}, 'orders': [],
                    'crypto': {'session_at': '2026-10-09T00:10:00+00:00', 'orders': [], 'sleeves': crypto_sleeves}}
            self.refresh({'account': account(now, [coin('RENDER/USD', 1.782, 183.0, stale_quote=stale)], sleeves, stops),
                          'preview': job(now, None, plan)}, now)
            return (self.desk.desk_state()['incidents'].get('pos:stop_through:daily:crypto-trend-basket') or {}).get('summary')
        own = {'notional': {'RENDER/USD': 309.72}, 'explain': {}}
        self.assertIsNone(read(0, {'crypto-trend-basket': own,
                                   'crypto-trend': {'notional': {}, 'explain': {'RENDER/USD': {'close': 1.85}}}}),
                          "another crypto sleeve's close")
        self.assertIsNone(read(1, {'crypto-trend-basket': own},
                               {'etf-sma-trend': {'shares': {}, 'explain': {'RENDER/USD': {'close': 1.85}}}}),
                          "the US plan's sleeves'")
        self.assertTrue(read(2, {'crypto-trend-basket': own})
                        .endswith('RENDER (stale mark, last trade 4 h ago)'), 'no close anywhere: the stale mark')
        mine = {'notional': {'RENDER/USD': 309.72}, 'explain': {'RENDER/USD': {'close': 1.80}}}
        self.assertTrue(read(3, {'crypto-trend': {'notional': {}, 'explain': {'RENDER/USD': {'close': 1.85}}},
                                 'crypto-trend-basket': mine})
                        .endswith("RENDER on the preview's close (stale mark)"), "the sleeve's own close first")

    def test_the_ai_ideas_sleeve_is_given_no_kill_estimate(self):
        """F6: the AI-ideas sleeve's kill reads its own measure (``_ai_kill_conditions``) and /api/desk serves it no
        ``risk.live``, so a journal NAV and peak on it give no estimate incident, however deep."""
        sleeves = {'ai-ideas': {'shares': {}, 'tier': 'ai', 'capital': 5000.0, 'nav': 0.8, 'peak': 1.0,
                                'updated': iso(T0 - timedelta(hours=2))}}
        plan = {'status': 'preview', 'computed_at': iso(T0), 'session_at': '2026-09-29T10:00:00-04:00', 'sleeves': {},
                'orders': [], 'ai_ideas': {'budget': 5000.0, 'realized': 0.0, 'unrealized': -50.0, 'killed': False}}
        self.refresh({'account': account(T0, [], sleeves), 'preview': job(T0, None, plan)}, T0)
        self.assertEqual([e for e in self.positions(T0 + timedelta(seconds=1)) if e['type'] == 'kill_near'], [])
        self.assertEqual([k for k in self.desk.desk_state()['incidents'] if k.startswith('pos:kill_est:')], [])
        self.assertEqual(self.desk.desk_cp(n.POSITIONS_SOURCE)['unjudged'], [])


if __name__ == '__main__':
    unittest.main()

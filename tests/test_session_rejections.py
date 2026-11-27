"""#795: a crypto session's refused submission is served with the broker's reason, and a coin no sleeve holds any more
says so in the plan.

2026-10-09 00:10 UTC: the crypto session sent 15 orders and one, ``sell 61034510.946698166 PEPE/USD``, raised at
submission. The activity row said only "(1 rejected)" and the report kept ``error: HTTP Error 4xx: <reason phrase>``:
``str(urllib.error.HTTPError)`` is the status line, and Alpaca's own message is in the response body, which nothing
read. A refused order never reaches the broker's order list, so nothing served said why. The next preview planned the
same sell with a ``why`` taken from the basket's explain.

Covered here:

* ``live.broker_error`` keeps the broker's message (``HTTP 403: insufficient balance …``), and ``_send`` stores it as
  ``order['error']`` after the request; ``result``, the request body and the fill book's records are as before;
* a real ``_plan_crypto`` session against a broker that refuses a sell above the available balance: the bodies sent
  are byte-identical to those an accepting broker gets, and the refused order (the 2026-10-10 receipt, replayed with
  the orders built as before ``live.sell_qty``) carries the broker's message. With ``live.sell_qty`` the same full
  exits send the broker's own strings and are accepted (CLAUDE-PEPE344; more in tests/test_full_exit_qty.py);
* ``submission_errors`` / ``run_summary`` / ``last_submit_error`` read session reports, including those written before
  #795, and keep a broker refusal (``rejected``: no order exists) apart from an unknown outcome (``unknown``: a timeout,
  a 5xx, a duplicate client id; the order may exist), which is never called a rejection or a success;
* the scheduler's activity row counts the two apart ('1 rejected · 1 outcome unknown'), lists them with their messages
  and ``data.rejected`` / ``data.unknown``; lab.core.notifications still reads the row's total and orders;
* ``annotate_orders`` with ``prior``: a coin no sleeve held before the plan and none holds after it reads ``unowned
  remainder: no sleeve holds …; last exit rejected (…)`` (or ``…; last exit outcome unknown, the order may exist (…)``),
  never a sleeve's entry text; ``live.preview`` passes it;
* ``/api/desk`` ``accounts.last_run`` and ``accounts.recent_runs`` carry ``attempted``, ``accepted``, ``rejected`` and
  ``unknown`` (no fill count: fills, full or partial, stay in the broker's order list).

No network: netguard refuses it."""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

from lab.trading import live
from tests.trading.test_live import FakeAlpaca, crypto_panel, experiment, synthetic_panel
from tests.core.test_notifications import T0 as NT0, Base as NotificationsBase

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'terminal'))
import scheduler  # noqa: E402  terminal/scheduler.py
import service  # noqa: E402  terminal/service.py

T0 = datetime(2026, 10, 9, 0, 10, tzinfo=timezone.utc)
# The account's two large-unit coins. PEPE's balance is the one Alpaca named when it refused the exit again on
# 2026-10-10 00:11:04Z (session 2026-10-10-crypto, accounts.recent_runs[0].rejected[0]); it is one of the eight
# 9-decimal values whose nearest double is the one the account served (61034510.94669817). SHIB's is the one its 4e-9
# dust implies (73785930.578734875 sold, 4e-9 left).
PEPE_HELD, SHIB_HELD = '61034510.946698163', '73785930.578734879'
PEPE_SENT, SHIB_SENT = '61034510.946698166', '73785930.578734875'  # f'{float(held):.9f}': sent before live.sell_qty
REFUSAL = f'insufficient balance for PEPE (requested: {PEPE_SENT}, available: {PEPE_HELD})'  # the receipt's message


def develop_qty(qty: float, position) -> str:
    """A crypto sell's qty as built before ``live.sell_qty`` (the double's rendering), patched in to replay a refusal."""
    return f'{qty:.9f}'.rstrip('0').rstrip('.')


def http_error(code: int, body: bytes | None, reason: str = 'Forbidden') -> urllib.error.HTTPError:
    return urllib.error.HTTPError('https://paper-api.alpaca.markets/v2/orders', code, reason, {},
                                  io.BytesIO(body) if body is not None else None)


class Clock:
    def __init__(self):
        self.n = 0

    def __call__(self):
        self.n += 1
        return f'2026-10-09T00:10:{self.n:02d}+00:00'


class Broker:
    """The strategy account for one crypto session. ``refuse`` models Alpaca's balance check: a sell above the available
    quantity (``qty_available``, else ``qty``, compared exactly as decimal strings) is answered 403 with Alpaca's JSON
    body. ``positions``: other rows than POSITIONS. Every body is kept as the exact JSON it was sent as."""

    POSITIONS = [{'symbol': 'PEPEUSD', 'asset_class': 'crypto', 'qty': PEPE_HELD, 'qty_available': PEPE_HELD,
                  'market_value': '240.00'},
                 {'symbol': 'SHIBUSD', 'asset_class': 'crypto', 'qty': SHIB_HELD, 'qty_available': SHIB_HELD,
                  'market_value': '385.00'}]

    def __init__(self, refuse: bool, positions=None):
        self.refuse, self.sent = refuse, []
        self.positions = self.POSITIONS if positions is None else positions

    def get(self, path):
        if path == '/v2/account':
            return {'equity': '10000'}
        if path == '/v2/positions':
            return json.loads(json.dumps(self.positions))
        if path.startswith('/v2/orders?'):
            return []
        if path.startswith('/v2/account/activities'):
            return []
        raise AssertionError(path)

    def _call(self, url, method='GET', body=None):
        assert 'latest/trades' in url, url
        return {'trades': {}}

    def order(self, body):
        self.sent.append(json.dumps(body, sort_keys=True))  # the body as it went out, before the session adds a result
        row = {p['symbol'][:-3] + '/USD': p for p in self.positions}.get(body['symbol'], {})
        held = Decimal(row.get('qty_available') or row.get('qty') or '0')
        if self.refuse and body['side'] == 'sell' and Decimal(body['qty']) > held:
            coin = body['symbol'].split('/')[0]
            raise http_error(403, json.dumps({'code': 40310000, 'message': f"insufficient balance for {coin} "
                                              f"(requested: {body['qty']}, available: {held})"}).encode())
        return {'id': f'oid-{len(self.sent)}', 'status': 'accepted'}


def journal() -> dict:
    """The basket holding both coins, as the journal had them before the exit."""
    marks = {'PEPE/USD': 3.93e-06, 'SHIB/USD': 5.22e-06}
    return {'runs': [], 'sleeves': {'basket': {'kind': 'crypto', 'notional': {'PEPE/USD': 240.0, 'SHIB/USD': 385.0},
                                               'capital': 1000.0, 'nav': 1.0, 'peak': 1.0, 'marks': marks}},
            'fill_book': {'sleeves': {'basket': {'kind': 'crypto', 'qty': {'PEPE/USD': float(PEPE_HELD), 'SHIB/USD': float(SHIB_HELD)},
                                                 'marks': marks, 'trades': [], 'capital': 1000.0, 'nav': 1.0, 'peak': 1.0,
                                                 'inception': '2026-10-01T00:10:00+00:00', 'valued': True}},
                          'pending': {}, 'outbox': []}}


def exit_session(api, targets=None, render=None, execute=True) -> tuple[dict, dict]:
    """The real ``_plan_crypto``: the basket (10% of $10k) exits both coins (``targets``: other weights; ``render``: in
    place of ``live.sell_qty``, e.g. ``develop_qty``; ``execute=False``: the preview's plan, nothing sent)."""
    exp = SimpleNamespace(name='basket', universe=['PEPE/USD', 'SHIB/USD'], allocation=0.1, tier='promoted',
                          strategy='crypto_trend_basket', fixed={})
    panel = {'close': pd.DataFrame({'PEPE/USD': [3.93e-06], 'SHIB/USD': [5.22e-06]}, index=pd.to_datetime(['2026-10-08']))}
    j = journal()
    with patch.object(live, 'passing', return_value=[exp]), patch.object(live, 'is_crypto', return_value=True), \
            patch.object(live, '_killed', return_value=False), \
            patch.object(live, 'sleeve_targets', return_value=targets or {'PEPE/USD': 0.0, 'SHIB/USD': 0.0}), \
            patch.object(live, 'sell_qty', render or live.sell_qty), \
            patch.object(live, 'explain', return_value={}), patch.object(live.exits, 'rule_for', return_value=None), \
            patch.object(live, 'crypto_buy_holds', return_value={}), patch.object(live.data, 'panel', return_value=panel), \
            patch.object(live, 'coinbase_mid', side_effect=OSError('offline in tests')), \
            patch.object(live, '_capture_now', Clock()), patch.dict('os.environ', {'DESK_COMMIT_SHA': 'abc1234'}):
        return live._plan_crypto(api, j, T0, '2026-10-09-crypto', execute), j


class BrokerError(unittest.TestCase):
    def test_alpacas_json_message_is_kept_with_the_status(self):
        e = http_error(403, json.dumps({'code': 40310000, 'message': REFUSAL}).encode())
        self.assertEqual(str(e), 'HTTP Error 403: Forbidden')  # all the session kept before #795
        self.assertEqual(live.broker_error(e), f'HTTP 403: {REFUSAL}')

    def test_a_plain_text_body_is_the_message_and_an_html_page_or_no_body_falls_back_to_the_reason(self):
        self.assertEqual(live.broker_error(http_error(422, b'qty must be > 0\n', 'Unprocessable Entity')), 'HTTP 422: qty must be > 0')
        self.assertEqual(live.broker_error(http_error(502, b'<html><body>Bad gateway</body></html>', 'Bad Gateway')),
                         'HTTP 502: Bad Gateway')
        self.assertEqual(live.broker_error(http_error(403, None)), 'HTTP 403: Forbidden')
        self.assertEqual(live.broker_error(http_error(403, b'')), 'HTTP 403: Forbidden')

    def test_other_failures_keep_their_type_and_text_and_long_text_is_cut(self):
        self.assertEqual(live.broker_error(TimeoutError('The read operation timed out')), 'TimeoutError: The read operation timed out')
        long = http_error(422, json.dumps({'message': 'x ' * 400}).encode())
        self.assertEqual(len(live.broker_error(long)), live.ERROR_MAX)
        self.assertNotIn('  ', live.broker_error(long))

    def test_it_never_raises(self):
        class Broken(urllib.error.HTTPError):
            def read(self, *a):
                raise OSError('closed')
        self.assertEqual(live.broker_error(Broken('u', 403, 'Forbidden', {}, None)), 'HTTP 403: Forbidden')

        class Weird(Exception):
            def __str__(self):
                raise ValueError('no text')
        self.assertEqual(live.broker_error(Weird()), 'Weird: error text unavailable')


class CryptoSessionRefusal(unittest.TestCase):
    """The PEPE/SHIB exit, replayed through the real session against a broker that checks the balance exactly."""

    def test_the_bodies_sent_are_byte_identical_whether_the_broker_refuses_or_not(self):
        for render, (pepe, shib) in ((None, (PEPE_HELD, SHIB_HELD)), (develop_qty, (PEPE_SENT, SHIB_SENT))):
            with self.subTest(render=render):
                refusing, accepting = Broker(refuse=True), Broker(refuse=False)
                exit_session(refusing, render=render)
                exit_session(accepting, render=render)
                self.assertEqual(refusing.sent, accepting.sent)
                self.assertEqual([json.loads(b) for b in refusing.sent], [
                    {'symbol': 'PEPE/USD', 'side': 'sell', 'type': 'market', 'time_in_force': 'gtc',
                     'client_order_id': 'lab-2026-10-09-crypto-0010-PEPEUSD', 'qty': pepe},
                    {'symbol': 'SHIB/USD', 'side': 'sell', 'type': 'market', 'time_in_force': 'gtc',
                     'client_order_id': 'lab-2026-10-09-crypto-0010-SHIBUSD', 'qty': shib}])

    def test_the_session_qty_is_the_brokers_string_not_the_doubles_rendering(self):
        # Production receipt, 2026-10-10 00:11:04Z, session 2026-10-10-crypto (accounts.recent_runs[0].rejected[0]):
        # PEPE/USD sell qty "61034510.946698166", HTTP 403, "insufficient balance for PEPE (requested: 61034510.946698166,
        # available: 61034510.946698163)". A full exit rendered f'{float(qty):.9f}', and above 2**23 units a double
        # cannot hold 9 decimals (one ulp at 6.1e7 is 7.45e-9): PEPE asked for 3e-9 more than it held and was refused
        # every session, SHIB left 4e-9 behind. The mechanism, unchanged:
        self.assertEqual(REFUSAL, 'insufficient balance for PEPE (requested: 61034510.946698166, available: 61034510.946698163)')
        self.assertEqual(f'{float(PEPE_HELD):.9f}', PEPE_SENT)
        self.assertEqual(Decimal(PEPE_SENT) - Decimal(PEPE_HELD), Decimal('3E-9'))
        self.assertEqual(f'{float(SHIB_HELD):.9f}', SHIB_SENT)
        self.assertEqual(Decimal(SHIB_HELD) - Decimal(SHIB_SENT), Decimal('4E-9'))
        self.assertEqual(repr(float(PEPE_HELD)), '61034510.94669817')  # what the account serves for every …163-…170
        # A full exit now sends the broker's own string (live.sell_qty): PEPE is accepted and SHIB leaves no dust.
        report, j = exit_session(Broker(refuse=True))
        self.assertEqual([(o['symbol'], o['side'], o['qty'], o['result'], o.get('error')) for o in report['orders']],
                         [('PEPE/USD', 'sell', PEPE_HELD, 'accepted', None), ('SHIB/USD', 'sell', SHIB_HELD, 'accepted', None)])
        self.assertEqual(live.run_summary(report), {'attempted': 2, 'accepted': 2, 'unknown': [], 'rejected': []})
        split = {r['cid']: r['sent'] for r in j['fill_book']['split_outbox']}
        self.assertEqual(split, {'lab-2026-10-09-crypto-0010-PEPEUSD': {'type': 'market', 'time_in_force': 'gtc', 'qty': PEPE_HELD},
                                 'lab-2026-10-09-crypto-0010-SHIBUSD': {'type': 'market', 'time_in_force': 'gtc', 'qty': SHIB_HELD}})

    def test_the_refused_order_keeps_the_brokers_message_and_everything_else_is_as_before(self):
        # The receipt replayed with the orders built as before live.sell_qty: the broker's message is the receipt's.
        report, j = exit_session(Broker(refuse=True), render=develop_qty)
        pepe, shib = report['orders']
        self.assertEqual(pepe['result'], 'error: HTTP Error 403: Forbidden')  # unchanged
        self.assertEqual(pepe['error'], f'HTTP 403: {REFUSAL}')
        self.assertEqual(shib['result'], 'accepted')
        self.assertNotIn('error', shib)
        # The fill book settles the refusal at once with zero fill, and the split record keeps its own text, as before.
        self.assertNotIn(pepe['client_order_id'], j['fill_book']['pending'])
        self.assertIn(shib['client_order_id'], j['fill_book']['pending'])
        split = {r['cid']: r for r in j['fill_book']['split_outbox']}
        self.assertEqual(split[pepe['client_order_id']]['submit_error'], 'HTTPError: HTTP Error 403: Forbidden')
        self.assertEqual(split[pepe['client_order_id']]['sent'], {'type': 'market', 'time_in_force': 'gtc', 'qty': PEPE_SENT})
        self.assertEqual(live.run_summary(report), {'attempted': 2, 'accepted': 1, 'unknown': [], 'rejected': [
            {'symbol': 'PEPE/USD', 'side': 'sell', 'qty': PEPE_SENT, 'notional': None,
             'client_order_id': 'lab-2026-10-09-crypto-0010-PEPEUSD', 'http': 403, 'status': 'rejected',
             'error': f'HTTP 403: {REFUSAL}'}]})


def order(symbol, result, side='sell', qty='1', **extra):
    return {'symbol': symbol, 'side': side, 'qty': qty, 'type': 'market', 'client_order_id': f'lab-x-{symbol}',
            **({'result': result} if result is not None else {}), **extra}


# Submissions whose outcome is unknown: no refusal came back (a timeout, a 503) or the broker says the id exists.
UNCERTAIN = [order('A/USD', 'error: <urlopen error timed out>', error='URLError: <urlopen error timed out>'),
             order('B/USD', 'error: HTTP Error 503: Service Unavailable', error='HTTP 503: upstream unavailable'),
             order('C/USD', 'error: HTTP Error 422: Unprocessable Entity', error='HTTP 422: client_order_id must be unique')]


class ReadingReports(unittest.TestCase):
    def test_a_report_written_before_795_keeps_the_exception_text(self):
        rows = live.submission_errors([order('PEPE/USD', 'error: HTTP Error 403: Forbidden', qty=PEPE_SENT)])
        self.assertEqual(rows, [{'symbol': 'PEPE/USD', 'side': 'sell', 'qty': PEPE_SENT, 'notional': None,
                                 'client_order_id': 'lab-x-PEPE/USD', 'http': 403, 'status': 'rejected',
                                 'error': 'HTTP Error 403: Forbidden'}])
        throttled = live.submission_errors([order('X/USD', 'error: HTTP Error 429: Too Many Requests', error='HTTP 429: rate limit')])
        self.assertEqual((throttled[0]['http'], throttled[0]['status']), (429, 'rejected'))  # a 4xx answer: nothing was created

    def test_a_timeout_a_5xx_or_a_duplicate_id_is_an_unknown_outcome_never_a_rejection(self):
        rows = live.submission_errors(UNCERTAIN)
        self.assertEqual([(r['symbol'], r['http'], r['status']) for r in rows],
                         [('A/USD', None, 'unknown'), ('B/USD', 503, 'unknown'), ('C/USD', 422, 'unknown')])
        summary = live.run_summary({'orders': UNCERTAIN + [order('D/USD', 'accepted')]})
        self.assertEqual((summary['attempted'], summary['accepted'], summary['rejected'], len(summary['unknown'])), (4, 1, [], 3))

    def test_accepted_planned_withheld_and_malformed_orders_are_not_errors(self):
        orders = [order('A/USD', 'accepted'), order('B/USD', None), order('C/USD', 'withheld: restore fence'), 'junk', None,
                  {'result': 'error: HTTP Error 403: Forbidden'}]
        self.assertEqual([r['symbol'] for r in live.submission_errors(orders)], [None])
        self.assertEqual(live.run_summary({'orders': orders}), {'attempted': 2, 'accepted': 1,
                                                                'rejected': live.submission_errors(orders), 'unknown': []})
        nothing = {'attempted': 0, 'accepted': 0, 'rejected': [], 'unknown': []}
        self.assertEqual(live.run_summary({'orders': [order('A/USD', None)]}), nothing)
        self.assertEqual(live.run_summary(None), nothing)
        self.assertEqual(live.submission_errors('junk'), [])

    def test_the_summary_counts_submissions_and_never_fills(self):
        summary = live.run_summary({'orders': [order('A/USD', 'filled'), order('B/USD', 'partially_filled'),
                                               order('C/USD', 'accepted')]})
        self.assertEqual(summary, {'attempted': 3, 'accepted': 3, 'rejected': [], 'unknown': []})
        self.assertFalse({'filled', 'partially_filled'} & set(summary))  # a fill, full or partial, is the order list's

    def test_the_last_submit_error_is_the_newest_same_side_submission_only(self):
        runs = [{'id': 'd1-crypto', 'at': '2026-10-08T00:10:00+00:00', 'orders': [order('PEPE/USD', 'accepted', side='buy')]},
                {'id': 'd2-crypto', 'at': '2026-10-09T00:10:00+00:00', 'executed': True,
                 'orders': [order('PEPE/USD', 'error: HTTP Error 403: Forbidden', error=f'HTTP 403: {REFUSAL}')]},
                {'id': 'd2-open', 'at': '2026-10-09T14:00:00+00:00', 'orders': [order('SPY', 'accepted', side='buy')]}]
        last = live.last_submit_error(runs, 'PEPE/USD', 'sell')
        self.assertEqual((last['run'], last['at'], last['error'], last['status']),
                         ('d2-crypto', '2026-10-09T00:10:00+00:00', f'HTTP 403: {REFUSAL}', 'rejected'))
        self.assertIsNone(live.last_submit_error(runs, 'PEPE/USD', 'buy'))  # the newest buy was accepted
        later = runs + [{'id': 'd3-crypto', 'at': '2026-10-10T00:10:00+00:00', 'orders': [order('PEPE/USD', 'accepted')]}]
        self.assertIsNone(live.last_submit_error(later, 'PEPE/USD', 'sell'))  # a later sell went through
        timed_out = runs + [{'id': 'd3-crypto', 'orders': [order('PEPE/USD', 'error: <urlopen error timed out>')]}]
        self.assertEqual(live.last_submit_error(timed_out, 'PEPE/USD', 'sell')['status'], 'unknown')
        planned = runs + [{'id': 'preview', 'orders': [order('PEPE/USD', None)]}]
        self.assertEqual(live.last_submit_error(planned, 'PEPE/USD', 'sell')['run'], 'd2-crypto')  # a plan sent nothing
        self.assertIsNone(live.last_submit_error(None, 'PEPE/USD', 'sell'))
        self.assertIsNone(live.last_submit_error([None, {'orders': 'x'}], 'PEPE/USD', 'sell'))


class ActivityRow(unittest.TestCase):
    """The scheduler's trade row for a session (terminal/scheduler.py ``trader``)."""

    def setUp(self):
        from lab.core import activity
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for p in (patch.object(activity, 'LOG', Path(self.dir.name) / 'activity.jsonl'),
                  *(patch.dict(scheduler.JOBS[name]) for name in scheduler.JOBS)):
            p.start()
            self.addCleanup(p.stop)
        scheduler.JOBS['account']['value'] = {}

    def run_trader(self, orders):
        from lab.core import activity
        with patch.object(live, 'run', return_value={'status': None, 'id': '2026-10-09-crypto', 'session': 'crypto', 'orders': orders}):
            scheduler.trader()
        return [r for r in activity.recent(100) if r['kind'] == 'trade']

    def test_the_refused_order_and_the_brokers_message_are_in_the_row(self):
        orders = [order('PEPE/USD', 'error: HTTP Error 403: Forbidden', qty=PEPE_SENT, error=f'HTTP 403: {REFUSAL}'),
                  order('SHIB/USD', 'accepted', qty=SHIB_SENT), {**order('BTC/USD', 'accepted', side='buy'), 'qty': None, 'notional': '25.00'}]
        (row,) = self.run_trader(orders)
        self.assertEqual(row['message'], f'crypto session: submitted 3 orders: sell {PEPE_SENT} PEPE/USD, sell {SHIB_SENT} SHIB/USD, '
                                         f'buy $25.00 BTC/USD (1 rejected: PEPE/USD sell {PEPE_SENT}: rejected, HTTP 403: {REFUSAL})')
        self.assertEqual(row['data']['rejected'], [{'symbol': 'PEPE/USD', 'side': 'sell', 'qty': PEPE_SENT, 'notional': None,
                                                    'http': 403, 'status': 'rejected', 'error': f'HTTP 403: {REFUSAL}'}])
        self.assertNotIn('unknown', row['data'])
        self.assertEqual((row['data']['run'], row['data']['venue']), ('2026-10-09-crypto', 'alpaca'))

    def test_unknown_outcomes_are_counted_apart_and_never_called_rejected(self):
        orders = [UNCERTAIN[0], order('PEPE/USD', 'error: HTTP Error 403: Forbidden', qty=PEPE_SENT, error=f'HTTP 403: {REFUSAL}'),
                  order('SHIB/USD', 'accepted', qty=SHIB_SENT)]
        (row,) = self.run_trader(orders)
        self.assertTrue(row['message'].endswith(
            f'(1 rejected · 1 outcome unknown: PEPE/USD sell {PEPE_SENT}: rejected, HTTP 403: {REFUSAL}; '
            'A/USD sell 1: outcome unknown, may exist, URLError: <urlopen error timed out>)'), row['message'])
        self.assertEqual([r['symbol'] for r in row['data']['rejected']], ['PEPE/USD'])
        self.assertEqual([(r['symbol'], r['status']) for r in row['data']['unknown']], [('A/USD', 'unknown')])
        (only,) = self.run_trader(UNCERTAIN)[:1]
        self.assertTrue(only['message'].endswith(
            '(3 outcome unknown: A/USD sell 1: outcome unknown, may exist, URLError: <urlopen error timed out>; '
            'B/USD sell 1: outcome unknown, may exist, HTTP 503: upstream unavailable; '
            'C/USD sell 1: outcome unknown, may exist, HTTP 422: client_order_id must be unique)'), only['message'])
        self.assertNotIn('rejected', only['message'].split(' orders: ')[1])
        self.assertNotIn('rejected', only['data'])

    def test_a_session_without_errors_logs_the_row_as_before(self):
        (row,) = self.run_trader([order('SHIB/USD', 'accepted', qty=SHIB_SENT)])
        self.assertEqual(row['message'], f'crypto session: submitted 1 orders: sell {SHIB_SENT} SHIB/USD')
        self.assertEqual(row['data'], {'run': '2026-10-09-crypto', 'venue': 'alpaca', 'symbols': ['SHIBUSD']})

    def test_more_than_three_are_counted_and_a_buy_shows_its_notional(self):
        orders = [{**order(f'C{i}/USD', 'error: HTTP Error 403: Forbidden', side='buy', error='HTTP 403: insufficient buying power'),
                   'qty': None, 'notional': '10.00'} for i in range(5)]
        (row,) = self.run_trader(orders)
        self.assertTrue(row['message'].endswith('(5 rejected: C0/USD buy $10.00: rejected, HTTP 403: insufficient buying power; '
                                                'C1/USD buy $10.00: rejected, HTTP 403: insufficient buying power; '
                                                'C2/USD buy $10.00: rejected, HTTP 403: insufficient buying power; +2 more)'), row['message'])
        self.assertEqual(len(row['data']['rejected']), 5)


class NotificationsReadTheRow(unittest.TestCase):
    def test_the_counts_and_the_orders_are_read_from_old_and_new_rows(self):
        from lab.core import notifications as n
        head = f'crypto session: submitted 3 orders: sell {PEPE_SENT} PEPE/USD, sell {SHIB_SENT} SHIB/USD, buy $10.00 A/USD'
        items = [('sell', PEPE_SENT, 'PEPE/USD'), ('sell', SHIB_SENT, 'SHIB/USD'), ('buy', '$10.00', 'A/USD')]
        rows = {f' (1 rejected: PEPE/USD sell {PEPE_SENT}: rejected, HTTP 403: {REFUSAL})': 1,
                f' (1 rejected · 1 outcome unknown: PEPE/USD sell {PEPE_SENT}: rejected, HTTP 403: {REFUSAL}; '
                'A/USD buy $10.00: outcome unknown, may exist, TimeoutError: sell 5 BTC/USD (x))': 2,
                ' (2 outcome unknown: A/USD buy $10.00: outcome unknown, may exist, HTTP 503: x; B: y)': 2}
        for tail, errors in rows.items():
            m = n.SESSION_LINE.match(head + tail)
            self.assertEqual((m['session'], m['n'], n.session_errors(m)), ('crypto', '3', errors), tail)
            self.assertEqual(n.ORDER_ITEM.findall(m['orders']), items, tail)  # the messages are never order items
        old = n.SESSION_LINE.match('open session: submitted 2 orders: buy 3 SPY, sell $120.5 BTC/USD (1 rejected)')
        self.assertEqual((old['n'], n.session_errors(old), old['orders']), ('2', 1, 'buy 3 SPY, sell $120.5 BTC/USD'))
        plain = n.SESSION_LINE.match('open session: submitted 1 orders: buy 3 SPY')
        self.assertEqual((n.session_errors(plain), plain['orders']), (0, 'buy 3 SPY'))


class NotificationsOfAnUnknownOutcome(NotificationsBase):
    def test_the_session_event_reports_submission_errors_and_never_a_rejection_or_a_fill(self):
        self.desk.activity(NT0, 'trade', 'crypto session: submitted 2 orders: sell 1 A/USD, sell 2 B/USD '
                                         '(1 outcome unknown: A/USD sell 1: outcome unknown, may exist, TimeoutError: timed out)',
                           run='r1', venue='alpaca', symbols=['AUSD', 'BUSD'])
        self.refresh_and_check()
        (event,) = [e for e in self.desk.items() if 'session' in e['message']]
        self.assertEqual(event['type'], 'order_submitted')
        self.assertIn('sell 1 A/USD, sell 2 B/USD; 1 reported a submission error', event['message'])
        self.assertNotIn('rejected', event['message'])
        self.assertNotIn('fill', event['message'])


def plans_with_entry_text():
    """The basket's plan: PEPE in its explain (a crossed entry band waiting for the rebalance), target 0."""
    return {'basket': {'weights': {}, 'explain': {'PEPE/USD': {'distance_pct': 0.031, 'sma_window': 50, 'pending': 'entry',
                                                                'rebalance': 7, 'next_rebalance': '2026-10-12'}}}}


def rejected_run():
    return {'id': '2026-10-09-crypto', 'at': '2026-10-09T00:10:00+00:00', 'session': 'crypto', 'executed': True,
            'orders': [order('PEPE/USD', 'error: HTTP Error 403: Forbidden', qty=PEPE_SENT, error=f'HTTP 403: {REFUSAL}')]}


class UnownedRemainder(unittest.TestCase):
    def test_a_coin_no_sleeve_held_before_or_after_the_plan_says_so_with_the_refused_exit(self):
        plan_journal = {'runs': [rejected_run()], 'sleeves': {'basket': {'notional': {'PEPE/USD': 0.0}}}}
        orders = [order('PEPE/USD', None, qty=PEPE_SENT)]
        live.annotate_orders(orders, plan_journal, plans_with_entry_text(), 'usd', prior={'basket': {'notional': {'PEPE/USD': 0.0}}})
        (pepe,) = orders
        self.assertEqual(pepe['sleeves'], [])
        self.assertEqual(pepe['why'], 'unowned remainder: no sleeve holds PEPE/USD; last exit rejected (HTTP 403: insufficient balance for…')
        self.assertEqual(len(pepe['why']), live.WHY_MAX)
        self.assertEqual(pepe['last_submit_error'], {**live.submission_errors(rejected_run()['orders'])[0],
                                                     'run': '2026-10-09-crypto', 'at': '2026-10-09T00:10:00+00:00'})
        self.assertEqual((pepe['last_submit_error']['status'], pepe['last_submit_error']['error']),
                         ('rejected', f'HTTP 403: {REFUSAL}'))  # whole, unlike the why

    def test_an_exit_whose_outcome_is_unknown_is_never_called_rejected(self):
        for uncertain in UNCERTAIN:
            run = {'id': '2026-10-09-crypto', 'at': '2026-10-09T00:10:00+00:00', 'orders': [{**uncertain, 'symbol': 'PEPE/USD'}]}
            orders = [order('PEPE/USD', None, qty=PEPE_SENT)]
            live.annotate_orders(orders, {'runs': [run], 'sleeves': {}}, plans_with_entry_text(), 'usd', prior={})
            why = orders[0]['why']
            self.assertTrue(why.startswith('unowned remainder: no sleeve holds PEPE/USD; last exit outcome unknown, '
                                           f"may exist ({uncertain['error'][:10]}"), why)
            self.assertNotIn('rejected', why)
            self.assertEqual(orders[0]['last_submit_error']['status'], 'unknown')

    def test_without_prior_the_why_is_as_before_and_the_error_is_still_served(self):
        plan_journal = {'runs': [rejected_run()], 'sleeves': {}}
        orders = [order('PEPE/USD', None, qty=PEPE_SENT)]
        live.annotate_orders(orders, plan_journal, plans_with_entry_text(), 'usd')
        self.assertEqual(orders[0]['why'], 'basket: +3.1% above 50d SMA, above entry band, enters at weekly rebalance ~2026-10-12')
        self.assertEqual(orders[0]['last_submit_error']['run'], '2026-10-09-crypto')

    def test_a_sleeves_own_exit_keeps_its_reason(self):
        plans = {'basket': {'weights': {}, 'explain': {'PEPE/USD': {'distance_pct': -0.017, 'sma_window': 50}}}}
        orders = [order('PEPE/USD', None, qty=PEPE_SENT)]
        live.annotate_orders(orders, {'runs': [], 'sleeves': {'basket': {'notional': {'PEPE/USD': 0.0}}}}, plans, 'usd',
                             prior={'basket': {'notional': {'PEPE/USD': 240.0}}})  # held before this plan: an exit
        self.assertEqual(orders[0]['why'], 'basket: out (-1.7% below 50d SMA)')
        self.assertNotIn('last_submit_error', orders[0])

    def test_an_owned_order_and_an_orphan_without_an_error(self):
        orders = [order('SHIB/USD', None, side='buy'), order('DOGE/USD', None)]
        plan_journal = {'runs': [], 'sleeves': {'basket': {'notional': {'SHIB/USD': 100.0}, 'weights': {'SHIB/USD': 0.1}}}}
        live.annotate_orders(orders, plan_journal, {}, 'usd', prior={'basket': {'notional': {}}, 'junk': None})
        self.assertEqual(orders[0]['sleeves'][0]['name'], 'basket')
        self.assertEqual(orders[1]['why'], 'unowned remainder: no sleeve holds DOGE/USD')
        self.assertNotIn('last_submit_error', orders[1])


class PreviewWiring(unittest.TestCase):
    """``live.preview`` gives the crypto plan the targets as saved; the US plan is unchanged."""

    def test_the_crypto_preview_names_the_unowned_remainder(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = {'runs': [rejected_run()], 'sleeves': {'crypto-trend': {'kind': 'crypto', 'notional': {'BTC/USD': 500.0}}}}
            (Path(tmp) / 'state.json').write_text(json.dumps(state))
            api = FakeAlpaca(positions={'PEPEUSD': 2.4, 'XYZ': 5})
            exps = [experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50, 'band': 0.02}, 0.8),
                    experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28, 'rebalance': 1}, 0.1, 'incubation')]
            panel = lambda symbols, refresh=False: (crypto_panel if all('/' in s for s in symbols) else synthetic_panel)(symbols)
            with patch.object(live, 'STATE_DIR', Path(tmp)), patch.object(live, 'Alpaca', return_value=api), \
                    patch.object(live, 'passing', return_value=exps), patch.object(live.data, 'panel', panel), \
                    patch.object(live, 'crypto_buy_holds', return_value={}):
                view = live.preview(now=datetime(2026, 9, 24, 7, 0, tzinfo=timezone.utc))
        crypto = {o['symbol']: o for o in view['crypto']['orders']}
        self.assertEqual(crypto['PEPE/USD']['sleeves'], [])
        self.assertTrue(crypto['PEPE/USD']['why'].startswith('unowned remainder: no sleeve holds PEPE/USD; last exit rejected (HTTP 403'))
        self.assertEqual(crypto['PEPE/USD']['last_submit_error']['run'], '2026-10-09-crypto')
        self.assertEqual(crypto['BTC/USD']['sleeves'][0]['name'], 'crypto-trend')
        self.assertTrue(crypto['BTC/USD']['why'].startswith('crypto-trend: '))
        us = {o['symbol']: o for o in view['orders']}
        self.assertTrue(us['XYZ']['why'].startswith('no sleeve wants it'))  # the US plan's orphan text is unchanged
        self.assertEqual(api.orders, [])


class DeskRuns(unittest.TestCase):
    def test_last_run_and_recent_runs_carry_what_the_submissions_came_to(self):
        runs = [{'id': f'2026-10-0{d}-crypto', 'at': f'2026-10-0{d}T00:10:00+00:00', 'session': 'crypto', 'executed': True,
                 'orders': [order('SHIB/USD', 'accepted')], 'ai_ideas': {'big': 1}} for d in range(1, 9)]
        runs.append({'id': 'preview', 'executed': False, 'orders': [order('BTC/USD', None)]})  # nothing sent: left out
        runs.append(rejected_run() | {'orders': rejected_run()['orders'] + [UNCERTAIN[0], order('SHIB/USD', 'accepted')]})
        last = service.slim_run(runs[-1])
        self.assertEqual(last, {'id': '2026-10-09-crypto', 'at': '2026-10-09T00:10:00+00:00', 'session': 'crypto', 'executed': True,
                                'orders': 3, 'ai_ideas': None, 'attempted': 3, 'accepted': 1,
                                'rejected': live.submission_errors(rejected_run()['orders']),
                                'unknown': live.submission_errors([UNCERTAIN[0]])})
        recent = service.recent_runs(runs)
        self.assertEqual(len(recent), service.RECENT_RUNS)
        self.assertEqual([r['id'] for r in recent[:3]], ['2026-10-09-crypto', '2026-10-08-crypto', '2026-10-07-crypto'])
        self.assertEqual(recent[0], {k: v for k, v in last.items() if k != 'ai_ideas'})
        self.assertTrue(all('ai_ideas' not in r for r in recent))
        self.assertEqual(service.recent_runs(None), [])
        self.assertEqual(service.slim_run(None), None)


if __name__ == '__main__':
    unittest.main()

"""QA regression tests for OKX demo perps (``lab.trading.perps``): the paths the first suite left open.

Same harness as ``tests/trading/test_perps.py``: the real ccxt ``okx`` class (pinned in requirements.txt) against a fake HTTP
session that replays the recorded OKX demo replies, plus hooks for the failures under test (leverage rejected,
funding history down, post-only rejected, a cancel that fails, a lost response whose order turns up part-filled).
The kill-switch tests check that no order and no leverage change reaches OKX while ``OKX_PERPS_TRADE`` is anything
but ``1``, whatever state the account is in; with the global execute flag on the cycle still cancels our own resting
quotes (cancel-only, #3536), and with it off nothing at all is sent."""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import ccxt

from lab.trading import perps
from lab.predmarkets import kalshi_perps
from lab.venues import FundingRate
from tests.trading.test_perps import BOOKS, INSTRUMENTS, KEYS, NOW, REC, OkxHttp, _Resp

SYN = REC['synthetic']


def copy(obj):
    return json.loads(json.dumps(obj))


def positions(**coins):
    """An OKX /account/positions reply: BTC=-1 -> a net short of 1 BTC-USDT-SWAP contract."""
    rows = []
    for coin, qty in coins.items():
        row = copy(SYN['positions_held']['data'][0])
        row.update(instId=f'{coin}-USDT-SWAP', pos=str(qty), posId=coin)
        rows.append(row)
    return {'code': '0', 'msg': '', 'data': rows}


class QaHttp(OkxHttp):
    """``OkxHttp`` plus failure hooks."""

    def __init__(self):
        super().__init__()
        self.leverage_error = False
        self.cancel_error = False
        self.funding_error = set()        # coins whose funding history the API refuses
        self.order_reply = None           # a scripted reply to /trade/order (e.g. post-only rejected)
        self.lost_then_found = None       # (state, accFillSz): the order times out but exists on OKX like this
        self.pending_error = False

    def request(self, method, url, data=None, headers=None, **kw):
        from urllib.parse import parse_qs, urlsplit
        parts = urlsplit(url)
        path, query = parts.path, {k: v[0] for k, v in parse_qs(parts.query).items()}
        body = json.loads(data.decode()) if data else {}
        coin = (query.get('instId') or '').split('-')[0]
        if method == 'GET' and path == '/api/v5/public/funding-rate-history' and coin in self.funding_error:
            self.calls.append((method, path, query, body))
            return _Resp({'code': '50026', 'msg': 'System error, please try again later.', 'data': []})
        if method == 'GET' and path == '/api/v5/trade/orders-pending' and self.pending_error:
            self.calls.append((method, path, query, body))
            return _Resp({'code': '50026', 'msg': 'System error, please try again later.', 'data': []})
        if method == 'POST':
            order = body[0] if path == '/api/v5/trade/batch-orders' and isinstance(body, list) and body else body
            if path == '/api/v5/account/set-leverage' and self.leverage_error:
                self.calls.append((method, path, query, body))
                self.sent.append((path, body))
                return _Resp({'code': '59000', 'msg': 'Setting failed. Cancel any open orders, close positions, and stop trading bots first.',
                              'data': []})
            if path == '/api/v5/trade/cancel-order' and self.cancel_error:
                self.calls.append((method, path, query, body))
                self.sent.append((path, body))
                return _Resp({'code': '1', 'msg': 'All operations failed',
                              'data': [{'clOrdId': '', 'ordId': body.get('ordId', ''), 'sCode': '51400', 'sMsg': 'Cancellation failed'}]})
            if path in ('/api/v5/trade/batch-orders', '/api/v5/trade/order') and self.order_reply is not None:
                self.calls.append((method, path, query, body))
                self.sent.append(('/api/v5/trade/order', order))
                return _Resp(json.loads(json.dumps(self.order_reply).replace('{clOrdId}', order.get('clOrdId', ''))))
            if path in ('/api/v5/trade/batch-orders', '/api/v5/trade/order') and self.lost_then_found:
                state, filled = self.lost_then_found
                live = copy(SYN['orders_pending_ours']['data'][0])
                live.update(clOrdId=order['clOrdId'], ordId='2941500020002', side=order['side'], sz=order['sz'], px=order['px'],
                            state=state, accFillSz=filled, avgPx=order['px'] if float(filled) else '')
                self.pending = {'code': '0', 'msg': '', 'data': [live]}
                self.timeout_orders = True
        return super().request(method, url, data=data, headers=headers, **kw)

    def posts(self):
        return [(p, b) for m, p, q, b in self.calls if m == 'POST']


class _Okx(unittest.TestCase):
    def setUp(self):
        from lab.venues.ccxt_venue import CcxtVenue
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.http = QaHttp()
        self.venue = CcxtVenue('okx', env='demo', kind='perp', keys=KEYS, cache_dir=d / 'cache', baseline_dir=d / 'venues')
        self.venue.ex.enableRateLimit = False
        self.venue.ex.session.request = self.http.request
        self.okx = perps.OkxPerps(self.venue)
        # (venue-engineer, PERPS_VENUE change: the logs are per venue under LIVE_DIR, clients are cached per venue)
        self.patches = [patch.object(perps, 'LIVE_DIR', d / 'live'), patch.dict(perps._CLIENTS, clear=True),
                        patch.dict(perps._UNKNOWN, clear=True), patch.dict(perps._LEVERAGE_SET, clear=True),
                        patch.dict(os.environ, {'OKX_PERPS_TRADE': '1', 'KALSHI_PERPS_TRADE': '0', 'PERPS_BUDGET_USD': '5000',
                                                'PERPS_WHOLE_CONTRACTS': '1', 'PERPS_MIRROR': '1', 'PERPS_VENUE': 'okx'})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def run_cycle(self, exposure=None, journal=None, execute=True, hold=()):
        return perps.cycle(execute=execute, now=NOW, okx=self.okx, exposure_fn=lambda now: (exposure or {}, set(hold), None),
                           journal=journal or {'runs': [], 'sleeves': {}})

    def orders(self):
        return [b for p, b in self.http.sent if p == '/api/v5/trade/order']


# ------------------------------------------------------------------ the kill switch: no write of any kind


class KillSwitch(_Okx):
    """With the switch off nothing may be ordered or re-levered, in any account state; only our own resting quotes are
    cancelled, and only while the global execute flag is on."""

    def arm_every_write_path(self):
        """An account state in which a trading cycle would send all three kinds of write."""
        self.http.pending = copy(SYN['orders_pending_ours'])            # a stale quote of ours -> cancel
        self.http.positions = positions(ETH=3)                          # nothing wants ETH -> flatten order
        perps._UNKNOWN[('okx', 'labdeadbeef')] = {'symbol': 'BTC/USDT:USDT', 'product': 'BTC-USD', 'at': time.time()}
        found = copy(SYN['orders_pending_ours'])
        found['data'][0]['clOrdId'] = 'labdeadbeef'                     # the unknown order is found resting -> cancel
        self.http.pending['data'].append(found['data'][0])
        # and no leverage has been set in this process -> set-leverage before the first order

    def spy_venue(self, cancel_ok=False):
        boom = lambda *a, **k: (_ for _ in ()).throw(AssertionError('a write reached the venue with the kill switch off'))
        return [patch.object(self.venue, 'place', side_effect=boom), patch.object(self.venue, 'set_leverage', side_effect=boom)] + \
            ([] if cancel_ok else [patch.object(self.venue, 'cancel', side_effect=boom)])

    def assert_no_write(self, env_unset=(), env=None, execute=True, **kw):
        self.http.calls.clear()
        self.http.sent.clear()
        with patch.dict(os.environ, env or {}), contextlib.ExitStack() as stack:
            for k in env_unset:
                os.environ.pop(k, None)
            for p in self.spy_venue(cancel_ok=execute):
                stack.enter_context(p)
            out = self.run_cycle({'BTC-USD': 0.05}, execute=execute, **kw)
        self.assertEqual(out['mode'], 'dry-run')
        # execute on: cancel-only, our own quotes (2941500000001), never the manual order; off: nothing at all
        self.assertEqual({(p, b.get('ordId')) for p, b in self.http.posts()} - {('/api/v5/trade/cancel-order', '2941500000001')},
                         set())
        if not execute:
            self.assertEqual(self.http.posts(), [])
        self.assertFalse(perps.orders_log('okx').exists())
        return out

    def test_control_the_same_state_with_the_switch_on_sends_every_kind_of_write(self):
        # the harness sees writes: leverage, the stale and the found-unknown cancels, and the orders
        self.arm_every_write_path()
        self.run_cycle({'BTC-USD': 0.05})
        paths = {p for p, _ in self.http.posts()}
        self.assertTrue({'/api/v5/account/set-leverage', '/api/v5/trade/cancel-order'} <= paths, paths)
        self.assertEqual(sorted(o['instId'] for o in self.orders()), ['BTC-USDT-SWAP', 'ETH-USDT-SWAP'])

    def test_switch_unset_is_off_even_with_live_execute(self):
        with patch.dict(os.environ):
            os.environ.pop('OKX_PERPS_TRADE')
            os.environ.pop('KALSHI_PERPS_TRADE')
            self.assertFalse(perps.trading_enabled())
            self.assertFalse(kalshi_perps.trading_enabled())  # the Kalshi rollback is off by default too
        self.arm_every_write_path()
        out = self.assert_no_write(env_unset=('OKX_PERPS_TRADE',))
        self.assertEqual(out['switches']['OKX_PERPS_TRADE'], False)
        planned = {t['product']: (t['side'], t['count']) for t in out['trades'] if t.get('status') == 'planned'}
        self.assertEqual(planned, {'BTC-USD': ('sell', 5.0), 'ETH-USD': ('sell', 3.0)})  # planned, never sent
        self.assertEqual(out['cancels'], {'sent': 1, 'failed': {}})  # one order id: the found unknown order is the stale quote here (#3536)

    def test_only_exactly_1_turns_it_on(self):
        self.arm_every_write_path()
        for value in ('0', '', 'true', 'yes', 'on', ' 1', '1 ', 'TRUE'):
            with self.subTest(OKX_PERPS_TRADE=value):
                self.assert_no_write(env={'OKX_PERPS_TRADE': value})

    def test_rollback_and_dry_run_also_send_nothing(self):
        self.arm_every_write_path()
        self.assert_no_write(env={'KALSHI_PERPS_TRADE': '1'})     # the Kalshi hedge trades instead: OKX only plans
        self.assert_no_write(execute=False)                       # LAB_LIVE_EXECUTE off

    def test_a_missing_balance_with_the_switch_off_withdraws_our_quotes_and_nothing_else(self):
        self.arm_every_write_path()
        self.http.balance = {'code': '0', 'msg': '', 'data': [{'totalEq': '103000', 'details': []}]}
        with patch.dict(os.environ, {'OKX_PERPS_TRADE': '0'}):
            out = self.run_cycle({'BTC-USD': 0.05})
        self.assertEqual(out['status'], 'skipped')
        posts = {(p, b.get('ordId')) for p, b in self.http.posts()}
        self.assertEqual(posts, {('/api/v5/trade/cancel-order', '2941500000001')})  # before #3536: nothing, the quote kept resting

    def test_the_dry_run_cli_never_writes_even_with_every_switch_on(self):
        self.arm_every_write_path()
        journal = Path(self.tmp.name) / 'journal.json'
        journal.write_text(json.dumps({'runs': [], 'sleeves': {}}))
        out = io.StringIO()
        with patch.dict(perps._CLIENTS, {'okx': self.okx}), patch.object(perps, 'kalshi_exposure', lambda now: ({'BTC-USD': 0.05}, set(), None)), \
                patch.dict(os.environ, {'OKX_PERPS_TRADE': '1', 'LAB_LIVE_EXECUTE': '1'}), contextlib.ExitStack() as stack, \
                contextlib.redirect_stdout(out):
            for p in self.spy_venue():
                stack.enter_context(p)
            code = perps.main(['--journal', str(journal)])
        self.assertEqual(code, 0)
        text = out.getvalue()
        self.assertIn('mode dry-run', text)
        self.assertIn('planned orders: 2', text)
        self.assertEqual(self.http.posts(), [])
        with patch.dict(perps._CLIENTS, {'okx': self.okx}), patch.object(perps, 'kalshi_exposure', lambda now: ({}, set(), None)), \
                contextlib.redirect_stdout(io.StringIO()) as js:
            self.assertEqual(perps.main(['--json']), 0)
        self.assertEqual(json.loads(js.getvalue())['mode'], 'dry-run')
        self.assertEqual(self.http.posts(), [])


# ------------------------------------------------------------------ fills, failures and edge sizes


class Failures(_Okx):
    def test_leverage_rejected_sends_no_order_and_is_retried_next_cycle(self):
        self.http.leverage_error = True
        out = self.run_cycle({'BTC-USD': 0.05})
        row = out['trades'][0]
        self.assertTrue(row['status'].startswith('error: leverage not set'), row['status'])
        self.assertEqual([p for p, _ in self.http.sent], ['/api/v5/account/set-leverage'])  # no order after a failed leverage
        self.assertNotIn('client_id', row)
        self.assertFalse(perps.orders_log('okx').exists())
        self.assertEqual(perps._LEVERAGE_SET, {})
        self.http.leverage_error = False
        again = self.run_cycle({'BTC-USD': 0.05})
        self.assertEqual([p for p, _ in self.http.sent][1:], ['/api/v5/account/set-leverage', '/api/v5/trade/order'])
        self.assertEqual(again['trades'][0]['status'], 'quoted (maker, resting)')

    def test_post_only_rejection_is_an_error_not_an_unknown_state(self):
        self.http.order_reply = SYN['post_only_rejected']
        out = self.run_cycle({'BTC-USD': 0.05})
        row = out['trades'][0]
        self.assertTrue(row['status'].startswith('error: '), row['status'])
        self.assertEqual(len(self.orders()), 1)  # not re-sent
        self.assertEqual(perps._UNKNOWN, {})    # a clean rejection does not block the coin
        self.http.order_reply = None
        self.assertEqual(self.run_cycle({'BTC-USD': 0.05})['trades'][0]['status'], 'quoted (maker, resting)')

    def test_a_stale_quote_that_cannot_be_cancelled_blocks_only_its_coin(self):
        self.http.pending = copy(SYN['orders_pending_ours'])  # our BTC quote (and a manual ETH one)
        self.http.cancel_error = True
        out = self.run_cycle({'BTC-USD': 0.05, 'ETH-USD': -1.0})
        rows = {t['product']: t for t in out['trades']}
        self.assertEqual(rows['BTC-USD']['side'], 'hold')
        self.assertIn('not cancelled', rows['BTC-USD']['status'])
        self.assertEqual([o['instId'] for o in self.orders()], ['ETH-USDT-SWAP'])  # ETH still trades
        self.assertEqual(rows['ETH-USD']['side'], 'buy')

    def test_funding_history_error_does_not_break_the_cycle(self):
        self.http.funding_error = {'BTC'}
        with self.assertRaises(perps.FundingUnavailable):
            self.okx.funding_8h('BTC/USDT:USDT')
        journal = {'runs': [{'equity': 100000}], 'sleeves': {'crypto-trend': {'kind': 'crypto', 'notional': {'BTC/USD': 20000.0}}}}
        out = self.run_cycle({}, journal)
        self.assertEqual(out['status'], 'ok')
        # Fail-closed (risk review of venue/perps-okx): an unreadable funding rate drops the coin from the MIRROR for
        # this cycle only; the failure is not cached, so the next cycle asks again and the coin comes back.
        self.assertNotIn('BTC-USD', out['mirror'])
        self.assertIn('funding history unavailable', out['mirror_skipped']['BTC-USD'])
        asked = sum(1 for m, p, q, _ in self.http.calls if p == '/api/v5/public/funding-rate-history' and q.get('instId') == 'BTC-USDT-SWAP')
        self.http.funding_error = set()
        again = self.run_cycle({}, journal)
        self.assertIn('BTC-USD', again['mirror'])
        self.assertGreater(sum(1 for m, p, q, _ in self.http.calls
                               if p == '/api/v5/public/funding-rate-history' and q.get('instId') == 'BTC-USDT-SWAP'), asked)
        # the hedge leg is not funding-guarded: the bets' exposure is hedged while funding is unreadable
        self.http.funding_error = {'BTC'}
        self.okx._funding.clear()  # the good read above is cached for an hour; start that hour over
        hedged = self.run_cycle({'BTC-USD': 0.05}, journal)
        btc = next(t for t in hedged['trades'] if t['product'] == 'BTC-USD')
        self.assertEqual((btc['side'], btc['status']), ('sell', 'quoted (maker, resting)'))
        self.assertIn('BTC-USD', hedged['mirror_skipped'])  # while the mirror leg of the same coin sits out

    def test_open_orders_unreadable_sends_nothing(self):
        # Fail-closed: without the list of our resting quotes the cycle raises before quoting (the job records the
        # error and the next minute tries again), so a stale quote is never doubled.
        self.http.pending_error = True
        with self.assertRaises(ccxt.ExchangeNotAvailable):
            self.run_cycle({'BTC-USD': 0.05})
        self.assertEqual(self.http.posts(), [])


class PartialFills(_Okx):
    def test_a_lost_response_whose_order_is_found_part_filled_is_adopted(self):
        self.http.lost_then_found = ('partially_filled', '2')
        out = self.run_cycle({'BTC-USD': 0.05})
        row = out['trades'][0]
        self.assertEqual(len(self.orders()), 1)
        self.assertEqual(row['status'], 'filled 2/5')
        self.assertEqual(row['order_id'], '2941500020002')
        self.assertEqual(perps._UNKNOWN, {})  # found by its client id: nothing blocks the coin

    def test_the_rest_of_a_part_filled_quote_is_cancelled_and_resized_from_the_position(self):
        self.run_cycle({'BTC-USD': 0.05})
        cid = self.orders()[0]['clOrdId']
        part = copy(SYN['orders_pending_ours'])
        part['data'] = [part['data'][0]]
        part['data'][0].update(clOrdId=cid, ordId='2941500010001', sz='5', accFillSz='2', state='partially_filled', avgPx='83977.3')
        self.http.pending = part
        self.http.positions = positions(BTC=-2)
        out = self.run_cycle({'BTC-USD': 0.05})
        self.assertIn('2941500010001', [b['ordId'] for p, b in self.http.sent if p == '/api/v5/trade/cancel-order'])
        paths = [p for p, _ in self.http.sent]
        self.assertLess(paths.index('/api/v5/trade/cancel-order'), len(paths) - 1)
        last = self.orders()[-1]
        self.assertEqual((last['side'], last['sz']), ('sell', '3'))  # target -5, held -2: the remaining 3, not 5 again
        self.assertEqual(out['trades'][0]['held'], -2.0)

    def test_an_unknown_order_found_part_filled_is_cancelled(self):
        cid = 'labfeedface'
        perps._UNKNOWN[('okx', cid)] = {'symbol': 'BTC/USDT:USDT', 'product': 'BTC-USD', 'at': time.time()}
        part = copy(SYN['orders_pending_ours'])
        part['data'] = [part['data'][0]]
        part['data'][0].update(clOrdId=cid, ordId='2941500030003', accFillSz='1', sz='3', state='partially_filled')
        self.http.pending = part
        self.run_cycle({})
        self.assertIn('2941500030003', [b['ordId'] for p, b in self.http.sent if p == '/api/v5/trade/cancel-order'])
        self.assertNotIn(('okx', cid), perps._UNKNOWN)


class UnknownTtl(_Okx):
    def test_an_unknown_order_never_found_stops_blocking_after_the_ttl(self):
        perps._UNKNOWN[('okx', 'labgone')] = {'symbol': 'BTC/USDT:USDT', 'product': 'BTC-USD', 'at': time.time() - perps.UNKNOWN_TTL - 1}
        out = self.run_cycle({'BTC-USD': 0.05})
        self.assertNotIn(('okx', 'labgone'), perps._UNKNOWN)
        self.assertEqual(out['trades'][0]['status'], 'quoted (maker, resting)')

    def test_a_failed_lookup_keeps_the_coin_blocked_within_the_ttl(self):
        perps._UNKNOWN[('okx', 'labmaybe')] = {'symbol': 'BTC/USDT:USDT', 'product': 'BTC-USD', 'at': time.time()}
        with patch.object(self.okx, 'lookup', side_effect=RuntimeError('okx down')):
            out = self.run_cycle({'BTC-USD': 0.05})
        self.assertEqual(out['trades'][0]['status'], 'held: order labmaybe state unknown (lookup failed)')
        self.assertEqual(self.orders(), [])
        self.assertIn(('okx', 'labmaybe'), perps._UNKNOWN)


class Sizes(_Okx):
    def test_a_coin_not_listed_on_okx_demo_is_reported_not_traded(self):
        journal = {'runs': [{'equity': 100000}], 'sleeves': {'crypto-trend': {'kind': 'crypto', 'notional': {'ADA/USD': 5000.0}}}}
        out = self.run_cycle({'DOT-USD': 10.0}, journal)
        self.assertEqual([(t['product'], t['status']) for t in out['trades']], [('DOT-USD', 'not listed on OKX demo')])
        self.assertEqual(out['mirror_skipped'], {'ADA-USD': 'not listed on OKX demo'})
        self.assertEqual(self.http.sent, [])

    def test_exposure_under_one_contract_rounds_to_no_order(self):
        out = self.run_cycle({'BTC-USD': 0.004})  # 0.4 of a 0.01 BTC contract
        self.assertEqual((out['status'], out['trades'], self.http.sent), ('ok', [], []))
        with patch.dict(os.environ, {'PERPS_WHOLE_CONTRACTS': '0'}):
            lots = self.run_cycle({'BTC-USD': 0.004})  # the instrument's own lot (0.01 contract): tradeable
        self.assertEqual((lots['trades'][0]['side'], lots['trades'][0]['count']), ('sell', 0.4))

    def test_a_budget_below_one_contract_opens_nothing(self):
        with patch.dict(os.environ, {'PERPS_BUDGET_USD': '100'}):  # BTC $840, ETH $269 a contract
            out = self.run_cycle({'BTC-USD': 0.05, 'ETH-USD': -1.0})
        self.assertEqual((out['equity_budget'], out['trades'], self.http.sent), (100.0, [], []))

    def test_a_budget_below_one_contract_flattens_what_is_held(self):
        # The cap is never exceeded: positions the budget can no longer carry are closed, not kept.
        self.http.positions = positions(BTC=-2, ETH=3)
        with patch.dict(os.environ, {'PERPS_BUDGET_USD': '100'}):
            out = self.run_cycle({'BTC-USD': 0.05, 'ETH-USD': -1.0})
        got = {t['product']: (t['side'], t['count'], t['target']) for t in out['trades']}
        self.assertEqual(got, {'BTC-USD': ('buy', 2.0, 0.0), 'ETH-USD': ('sell', 3.0, 0.0)})

    def test_usdt_equity_below_the_setting_is_the_budget(self):
        bal = copy(REC['recorded']['balance'])
        usdt = next(d for d in bal['data'][0]['details'] if d['ccy'] == 'USDT')
        usdt.update(eq='900', cashBal='900', availEq='900', availBal='900')
        self.http.balance = bal
        out = self.run_cycle({'BTC-USD': 0.05})
        self.assertEqual(out['equity_budget'], 900.0)
        self.assertEqual(out['account']['budget_setting'], 5000.0)
        o = self.orders()[0]
        self.assertEqual((o['side'], o['sz']), ('sell', '1'))  # $900 carries one $840 contract, not five
        self.assertLessEqual(out['trades'][0]['notional'], 900.0)


# ------------------------------------------------------------------ pure helpers


class FundingScale(unittest.TestCase):
    def okx(self, rows=None, error=None):
        calls = []

        def history(symbol, limit=9):
            calls.append(symbol)
            if error:
                raise error
            return rows

        venue = SimpleNamespace(id='okx', env='demo', kind='perp', funding_history=history)
        return perps.OkxPerps(venue), calls

    def test_four_hour_funding_is_scaled_to_eight_hours(self):
        t0 = datetime(2026, 9, 25, tzinfo=timezone.utc)
        rows = [FundingRate('SOL/USDT:USDT', 0.0001, (t0 + timedelta(hours=4 * i)).isoformat()) for i in range(9)]
        okx, calls = self.okx(rows)
        self.assertAlmostEqual(okx.funding_8h('SOL/USDT:USDT'), 0.0002)
        okx.funding_8h('SOL/USDT:USDT')
        self.assertEqual(len(calls), 1)  # cached for FUNDING_TTL

    def test_a_single_or_undated_row_is_taken_as_eight_hourly_and_errors_are_unavailable(self):
        self.assertAlmostEqual(self.okx([FundingRate('X', 0.0003, None)])[0].funding_8h('X'), 0.0003)
        empty, asked = self.okx([])
        for _ in range(2):  # #11: an empty history is unavailable (was None: traded unguarded), and not cached for an hour
            with self.assertRaisesRegex(perps.FundingUnavailable, 'no funding history'):
                empty.funding_8h('X')
        self.assertEqual((len(asked), empty._funding), (2, {}))
        okx, calls = self.okx(error=RuntimeError('50026'))
        with self.assertRaises(perps.FundingUnavailable):  # fail closed for the mirror (risk review)
            okx.funding_8h('X')
        with self.assertRaises(perps.FundingUnavailable):
            okx.funding_8h('X')
        self.assertEqual(len(calls), 2)  # a failure is not cached: asked again next time

    def test_a_held_position_on_an_unlisted_instrument_is_reported_not_flattened(self):
        rows = perps.plan({}, {}, {'DOT-USD': -2.0}, INSTRUMENTS, BOOKS, 5000, whole=True)
        self.assertEqual(rows, [{'venue': 'okx_demo', 'product': 'DOT-USD', 'ticker': 'DOT-USD', 'status': 'not listed on OKX demo'}])

    def test_client_ids_fit_okx_and_carry_the_prefix(self):
        ids = {perps.new_client_id() for _ in range(50)}
        self.assertEqual(len(ids), 50)
        for cid in ids:
            self.assertRegex(cid, r'^lab[0-9a-f]{28}$')


if __name__ == '__main__':
    unittest.main()

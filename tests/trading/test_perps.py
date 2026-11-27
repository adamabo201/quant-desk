"""OKX demo perps (``lab.trading.perps``) and the Kalshi demo perps unwind, with no network.

The OKX tests drive the real ccxt ``okx`` class (the version pinned in requirements.txt) through a fake HTTP session
that replays recorded OKX demo replies (``tests/fixtures/venues/okx_demo_perps.json``: instruments with ctVal,
balance, positions, funding, books) and scripted ones in the OKX v5 shapes (order ack, cancel, leverage, fills, a lost
response). So ccxt's own parsing (contract size from ctVal, clOrdId, post_only, tdMode) is what is tested, and every
request is checked for the demo-trading header."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import MappingProxyType
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from lab.trading import perps
from lab.predmarkets import kalshi_perps
from lab.venues import Book, Instrument, LiveTradingRefused, OrderRequest

ROOT = Path(__file__).resolve().parents[2]
REC = json.loads((ROOT / 'tests' / 'fixtures' / 'venues' / 'okx_demo_perps.json').read_text())
NOW = datetime(2026, 9, 25, 20, 0, tzinfo=timezone.utc)
KEYS = {'apiKey': 'demo-key', 'secret': 'demo-secret', 'password': 'demo-pass'}
import requests


def inst(coin, size, lot=0.01):
    return Instrument('okx', f'{coin}/USDT:USDT', 'perp', base=coin, quote='USDT', lot_size=lot, min_qty=lot, contract_size=size,
                      settle='USDT', venue_symbol=f'{coin}-USDT-SWAP')


def book(bid, ask, coin='BTC'):
    return Book(f'{coin}/USDT:USDT', ((bid, 5.0),), ((ask, 5.0),))


INSTRUMENTS = {'BTC-USD': inst('BTC', 0.01), 'ETH-USD': inst('ETH', 0.1), 'SOL-USD': inst('SOL', 1.0), 'SUI-USD': inst('SUI', 1.0, 1.0)}
BOOKS = {'BTC-USD': book(83977.2, 83977.3), 'ETH-USD': book(2693.0, 2693.01, 'ETH'), 'SOL-USD': book(121.89, 121.9, 'SOL'),
         'SUI-USD': book(3.0, 3.001, 'SUI')}


# ------------------------------------------------------------------ the plan (pure)


class Plan(unittest.TestCase):
    def test_bets_and_mirror_net_into_one_order_per_coin(self):
        # the bets are long 0.05 BTC, the trend sleeves want +0.02 BTC: one sell of 3 contracts (0.03 BTC), not two orders
        rows = perps.plan({'BTC-USD': 0.05}, {'BTC-USD': 0.02}, {}, INSTRUMENTS, BOOKS, budget=5000, whole=True)
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r['ticker'], r['side'], r['count'], r['target'], r['status']), ('BTC-USDT-SWAP', 'sell', 3.0, -3.0, 'planned'))
        self.assertEqual(r['limit'], 83977.3)  # a maker sell joins the best ask, it never takes the bid
        self.assertAlmostEqual(r['coins'], 0.03)
        self.assertEqual((r['exposure_coins'], r['mirror_coins']), (0.05, 0.02))

    def test_contracts_come_from_ctval_and_round_toward_zero(self):
        # 0.0349 BTC = 3.49 contracts of 0.01 BTC -> 3 whole ones (never above the target); 0.25 ETH = 2.5 of 0.1 -> 2
        rows = {r['product']: r for r in perps.plan({}, {'BTC-USD': 0.0349, 'ETH-USD': -0.25}, {}, INSTRUMENTS, BOOKS, 5000, whole=True)}
        self.assertEqual((rows['BTC-USD']['side'], rows['BTC-USD']['count']), ('buy', 3.0))
        self.assertEqual((rows['ETH-USD']['side'], rows['ETH-USD']['count']), ('sell', 2.0))
        self.assertEqual(rows['BTC-USD']['limit'], 83977.2)  # a maker buy joins the best bid
        lots = {r['product']: r for r in perps.plan({}, {'BTC-USD': 0.0349, 'ETH-USD': -0.25}, {}, INSTRUMENTS, BOOKS, 5000, whole=False)}
        self.assertEqual((lots['BTC-USD']['count'], lots['ETH-USD']['count']), (3.49, 2.5))  # PERPS_WHOLE_CONTRACTS=0: the lot (0.01)
        sui = perps.plan({}, {'SUI-USD': 150.7}, {}, INSTRUMENTS, BOOKS, 5000, whole=False)[0]
        self.assertEqual(sui['count'], 150.0)  # SUI's own lot is 1 contract

    def test_gross_notional_is_capped_at_the_budget(self):
        # 0.05 BTC short hedge = $4,199 against a $1,000 budget: 1,000/4,199 x 5 contracts = 1.19 -> 1 contract
        r = perps.plan({'BTC-USD': 0.05}, {}, {}, INSTRUMENTS, BOOKS, budget=1000, whole=True)[0]
        self.assertEqual((r['side'], r['count'], r['target_uncapped']), ('sell', 1.0, -5.0))
        self.assertLessEqual(r['notional'], 1000)
        # two coins share the cap pro rata; the gross of the targets never exceeds it
        rows = perps.plan({'BTC-USD': 0.05}, {'ETH-USD': 2.0}, {}, INSTRUMENTS, BOOKS, budget=3000, whole=False)
        gross = sum(abs(r['target']) * r['contract_size'] * r['mid'] for r in rows)
        self.assertLessEqual(gross, 3000.0)
        self.assertGreater(gross, 2990.0)

    def test_coins_that_round_to_nothing_leave_the_budget_to_the_rest(self):
        # a $60 BTC mirror rounds to 0 whole contracts ($840 each), so the ETH hedge gets the whole cap
        rows = perps.plan({'ETH-USD': -1.0}, {'BTC-USD': 0.0007}, {}, INSTRUMENTS, BOOKS, budget=1000, whole=True)
        self.assertEqual([(r['product'], r['count']) for r in rows], [('ETH-USD', 3.0)])  # 1000 / 269.3 = 3.7 -> 3

    def test_a_held_coin_without_a_book_still_reserves_its_notional(self):
        # risk minor: ETH -3 contracts is held but its book failed this cycle; at its mark (2,700) it holds $810 of the
        # $1,000 cap. Since deploy review a8f2eff item 2 that reserve squeezes the MIRROR only: a 3 SOL mirror gets the
        # $190 left (1.55 SOL with the lot, 1 whole), while the BTC hedge keeps its unreserved size (1.19 contracts).
        books = {k: v for k, v in BOOKS.items() if k != 'ETH-USD'}
        planned = lambda rows: {r['product']: (r['side'], r['count']) for r in rows if r.get('status') == 'planned'}
        mirror = perps.plan({}, {'SOL-USD': 3.0}, {'ETH-USD': -3.0}, INSTRUMENTS, books, 1000, whole=False, marks={'ETH-USD': 2700.0})
        self.assertEqual(planned(mirror), {'SOL-USD': ('buy', 1.55)})  # 190 / 121.895 = 1.559 -> 1.55
        self.assertEqual(next(r for r in mirror if r['product'] == 'ETH-USD')['status'], 'no OKX demo quote')
        whole = perps.plan({}, {'SOL-USD': 3.0}, {'ETH-USD': -3.0}, INSTRUMENTS, books, 1000, whole=True, marks={'ETH-USD': 2700.0})
        self.assertEqual(planned(whole), {'SOL-USD': ('buy', 1.0)})
        unpriced = perps.plan({}, {'SOL-USD': 3.0}, {'ETH-USD': -3.0}, INSTRUMENTS, books, 1000, whole=False)
        self.assertEqual(planned(unpriced), {})  # no price at all: the whole cap is reserved, no mirror opens
        hedge = perps.plan({'BTC-USD': 0.05}, {}, {'ETH-USD': -3.0}, INSTRUMENTS, books, 1000, whole=False, marks={'ETH-USD': 2700.0})
        self.assertEqual(planned(hedge), planned(perps.plan({'BTC-USD': 0.05}, {}, {}, INSTRUMENTS, BOOKS, 1000, whole=False)))
        self.assertEqual(planned(hedge), {'BTC-USD': ('sell', 1.19)})  # a known reserve does not squeeze the hedge
        unknown = perps.plan({'BTC-USD': 0.05}, {}, {'ETH-USD': -3.0}, INSTRUMENTS, books, 1000, whole=False)
        self.assertEqual(planned(unknown), {})  # an unvalued holding blocks new hedge exposure too
        self.assertIn('ETH-USD has no usable price', next(r for r in unknown if r['product'] == 'BTC-USD')['status'])

    def test_budget_is_the_smaller_of_equity_and_the_setting(self):
        self.assertEqual(perps.budget_setting(), 1000.0)
        with patch.dict(os.environ, {'PERPS_BUDGET_USD': '250'}):
            self.assertEqual(perps.budget_setting(), 250.0)
        for bad in ('-5', 'abc', 'nan', '0'):
            with patch.dict(os.environ, {'PERPS_BUDGET_USD': bad}):
                self.assertEqual(perps.budget_setting(), 1000.0)
        with patch.dict(os.environ, {'PERPS_LEVERAGE': '10'}):
            self.assertEqual(perps.leverage_setting(), 2)  # 1-2x only
        with patch.dict(os.environ, {'PERPS_LEVERAGE': '0'}):
            self.assertEqual(perps.leverage_setting(), 1)

    def test_band_minimum_hold_and_flatten(self):
        held = {'BTC-USD': -3.0}
        self.assertEqual(perps.plan({'BTC-USD': 0.034}, {}, held, INSTRUMENTS, BOOKS, 5000, whole=True), [])  # at target
        self.assertEqual(perps.plan({'BTC-USD': 0.04}, {}, held, INSTRUMENTS, BOOKS, 5000, whole=True), [])  # 1 of 4: under the 30% band
        flat = perps.plan({}, {}, {'BTC-USD': -3.37}, INSTRUMENTS, BOOKS, 5000, whole=True)[0]
        self.assertEqual((flat['side'], flat['count'], flat['target']), ('buy', 3.37, 0.0))  # a flatten closes the remainder too
        held_back = perps.plan({'BTC-USD': 0.5}, {}, held, INSTRUMENTS, BOOKS, 5000, hold={'BTC-USD'}, whole=True)[0]
        self.assertEqual((held_back['side'], held_back['status']), ('hold', 'held: bet exposure unknown this cycle'))
        blocked = perps.plan({'BTC-USD': 0.5}, {}, {}, INSTRUMENTS, BOOKS, 5000, blocked={'BTC-USD': 'order x state unknown'}, whole=True)[0]
        self.assertEqual(blocked['status'], 'held: order x state unknown')
        missing = perps.plan({}, {'DOT-USD': 5.0}, {}, INSTRUMENTS, BOOKS, 5000)
        self.assertEqual(missing[0]['status'], 'not listed on OKX demo')

    def test_funding_guard_has_hysteresis(self):
        weights = {'BTC-USD': 0.1, 'ETH-USD': 0.1, 'SOL-USD': -0.1}
        mids = {'BTC-USD': 84000.0, 'ETH-USD': 2700.0, 'SOL-USD': 122.0}
        rate = {'BTC-USD': 0.0012, 'ETH-USD': 0.0007, 'SOL-USD': 0.0012}.get
        coins, skipped = perps.mirror_coins(weights, 1000, mids, INSTRUMENTS, rate, held={})
        self.assertIn('BTC-USD', skipped)  # longs pay 0.12%/8h: out
        self.assertIn('ETH-USD', skipped)  # 0.07%: above the 0.05% re-entry line while not held
        self.assertAlmostEqual(coins['SOL-USD'], -100 / 122.0)  # a short is paid by positive funding: kept
        held = perps.mirror_coins(weights, 1000, mids, INSTRUMENTS, rate, held={'ETH-USD': 2.0})[0]
        self.assertIn('ETH-USD', held)  # held: kept until funding passes the 0.1% exit line
        self.assertEqual(perps.mirror_coins({'DOT-USD': 0.1}, 1000, mids, INSTRUMENTS, rate, {})[1], {'DOT-USD': 'not listed on OKX demo'})


# ------------------------------------------------------------------ OKX through real ccxt, recorded replies


class _Resp:
    def __init__(self, body, status=200):
        self.text, self.status_code, self.reason, self.headers, self.encoding = json.dumps(body), status, 'OK', {}, None

    def raise_for_status(self):
        pass


class OkxHttp:
    """The OKX demo REST API as ccxt's requests session sees it: recorded replies, scripted order endpoints."""

    def __init__(self):
        rec = REC['recorded']
        self.calls, self.sent, self.timeout_orders = [], [], False
        self.balance, self.config = rec['balance'], rec['config']
        self.positions, self.pending, self.fills = rec['positions'], rec['orders_pending'], {'code': '0', 'msg': '', 'data': []}
        self.history = {'code': '0', 'msg': '', 'data': []}
        # A cancel OKX has taken effect for leaves orders-pending (the recorded dicts are copied, never mutated);
        # ``cancel_lag`` models OKX's asynchronous ack: the cancel is acknowledged but the order is still listed.
        self.cancel_lag = False

    def request(self, method, url, data=None, headers=None, **kw):
        parts = urlsplit(url)
        path, query = parts.path, {k: v[0] for k, v in parse_qs(parts.query).items()}
        body = json.loads(data.decode()) if data else {}
        self.calls.append((method, path, query, body))
        if (headers or {}).get('x-simulated-trading') != '1':
            raise AssertionError(f'{method} {path} sent without the demo-trading header')
        rec, syn = REC['recorded'], REC['synthetic']
        coin = (query.get('instId') or '').split('-')[0]
        if method == 'GET':
            reply = {'/api/v5/public/instruments': rec['instruments'], '/api/v5/asset/currencies': {'code': '0', 'msg': '', 'data': []},
                     '/api/v5/account/balance': self.balance, '/api/v5/account/positions': self.positions,
                     '/api/v5/account/config': self.config, '/api/v5/trade/orders-pending': self.pending,
                     '/api/v5/trade/orders-history': self.history, '/api/v5/trade/orders-history-archive': self.history,
                     '/api/v5/trade/fills-history': self.fills,
                     '/api/v5/market/books': rec['books'].get(coin), '/api/v5/public/funding-rate-history': rec['funding'].get(coin)}.get(path)
            if reply is None:
                raise AssertionError(f'unexpected GET {path} {query}')
            return _Resp(reply)
        if path == '/api/v5/trade/batch-orders':  # ccxt 4.5.84 places a single OKX order through batch-orders
            assert isinstance(body, list) and len(body) == 1, body
            path, body = '/api/v5/trade/order', body[0]
        self.sent.append((path, body))
        if path == '/api/v5/trade/order':
            if self.timeout_orders:
                raise requests.exceptions.ReadTimeout('read timed out')  # the lost response: the order may or may not exist
            ack = json.loads(json.dumps(syn['order_ack']).replace('{clOrdId}', body.get('clOrdId', '')))
            return _Resp(ack)
        if path == '/api/v5/trade/cancel-order':
            if not self.cancel_lag and self.pending:
                self.pending = {**self.pending, 'data': [o for o in self.pending.get('data') or [] if o.get('ordId') != body.get('ordId')]}
            return _Resp(json.loads(json.dumps(syn['cancel_ack']).replace('{clOrdId}', '').replace('{ordId}', body.get('ordId', ''))))
        if path == '/api/v5/account/set-leverage':
            return _Resp(json.loads(json.dumps(syn['set_leverage_ack']).replace('{instId}', body['instId']).replace('{lever}', str(body['lever']))))
        raise AssertionError(f'unexpected POST {path}')


class OkxCycle(unittest.TestCase):
    def setUp(self):
        from lab.venues.ccxt_venue import CcxtVenue
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.http = OkxHttp()
        self.venue = CcxtVenue('okx', env='demo', kind='perp', keys=KEYS, cache_dir=d / 'cache', baseline_dir=d / 'venues')
        self.venue.ex.enableRateLimit = False
        self.venue.ex.session.request = self.http.request
        self.okx = perps.OkxPerps(self.venue)
        self.patches = [patch.object(perps, 'LIVE_DIR', d / 'live'), patch.dict(perps._CLIENTS, clear=True),
                        patch.dict(perps._UNKNOWN, clear=True), patch.dict(perps._LEVERAGE_SET, clear=True),
                        patch.dict(os.environ, {'OKX_PERPS_TRADE': '1', 'KALSHI_PERPS_TRADE': '0', 'PERPS_BUDGET_USD': '5000',
                                                'PERPS_WHOLE_CONTRACTS': '', 'PERPS_MIRROR': '1', 'PERPS_VENUE': 'okx'})]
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

    def test_recorded_instruments_give_contract_values_and_the_account_its_usdt_equity(self):
        got = self.okx.instruments()
        self.assertEqual({p: (i.contract_size, i.lot_size, i.venue_symbol) for p, i in got.items()},
                         {'BTC-USD': (0.01, 0.01, 'BTC-USDT-SWAP'), 'ETH-USD': (0.1, 0.01, 'ETH-USDT-SWAP'), 'SOL-USD': (1.0, 0.01, 'SOL-USDT-SWAP'),
                          'XRP-USD': (100.0, 0.01, 'XRP-USDT-SWAP'), 'DOGE-USD': (1000.0, 0.01, 'DOGE-USDT-SWAP')})
        acct = self.okx.account()
        self.assertEqual((acct['equity'], acct['total_equity']), (5000.0, 103777.62))  # USDT margins the swaps, not the whole account
        self.assertEqual(self.okx.config()['position_mode'], 'net_mode')
        self.assertAlmostEqual(self.okx.funding_8h('SOL/USDT:USDT'), 0.0001)  # recorded: 9 intervals of 0.01% every 8 h

    def test_one_post_only_cross_order_per_coin_with_leverage_set_first(self):
        journal = {'runs': [{'equity': 100000}], 'sleeves': {'crypto-trend': {'kind': 'crypto', 'notional': {'BTC/USD': 1680.0}}}}
        out = self.run_cycle({'BTC-USD': 0.05}, journal)
        self.assertEqual((out['status'], out['mode'], out['venue']), ('ok', 'trading', 'okx_demo'))
        self.assertEqual(out['equity_budget'], 5000.0)  # min(USDT equity 5,000, PERPS_BUDGET_USD 5,000)
        # mirror: 1.68% of 5,000 = $84 of BTC = 0.001 BTC; bets +0.05 BTC -> -0.049 BTC -> 4 contracts sold
        paths = [p for p, _ in self.http.sent]
        self.assertEqual(paths, ['/api/v5/account/set-leverage', '/api/v5/trade/order'])  # leverage set explicitly, before the order
        lev = self.http.sent[0][1]
        self.assertEqual((lev['instId'], str(lev['lever']), lev['mgnMode']), ('BTC-USDT-SWAP', '2', 'cross'))
        o = self.orders()[0]
        self.assertEqual((o['instId'], o['side'], o['sz'], o['px'], o['ordType'], o['tdMode']),
                         ('BTC-USDT-SWAP', 'sell', '4', '83977.3', 'post_only', 'cross'))
        self.assertRegex(o['clOrdId'], r'^lab[0-9a-f]{28}$')
        self.assertNotIn('posSide', o)  # net mode
        row = out['trades'][0]
        self.assertEqual((row['status'], row['order_id'], row['client_id']), ('quoted (maker, resting)', '2941500010001', o['clOrdId']))
        quote = json.loads(perps.orders_log('okx').read_text().splitlines()[-1])
        self.assertEqual((quote['client_id'], quote['mid'], quote['bid'], quote['ask']), (o['clOrdId'], 83977.25, 83977.2, 83977.3))
        self.run_cycle({'BTC-USD': 0.05}, journal)
        self.assertEqual([p for p, _ in self.http.sent].count('/api/v5/account/set-leverage'), 1)  # once per instrument per process

    def test_each_quote_records_why_it_went_out_and_its_fill_carries_it(self):
        self.http.positions = REC['synthetic']['positions_held']  # BTC -2, ETH +3
        journal = {'runs': [{'equity': 100000}], 'sleeves': {'crypto-trend': {'kind': 'crypto', 'notional': {'BTC/USD': 1680.0}}}}
        out = self.run_cycle({'BTC-USD': 0.05}, journal)  # BTC: hedge and mirror net; ETH: nothing wants it
        quotes = {q['ticker']: q for q in map(json.loads, perps.orders_log('okx').read_text().splitlines())}
        self.assertEqual((quotes['BTC-USDT-SWAP']['reason'], quotes['ETH-USDT-SWAP']['reason']), ('hedge_mirror', 'unwind'))
        sent = sorted((o['instId'], o['side'], o['sz']) for o in self.orders())
        self.assertEqual(sent, [('BTC-USDT-SWAP', 'sell', '2'), ('ETH-USDT-SWAP', 'sell', '3')])  # the orders are as before
        cid = next(t['client_id'] for t in out['trades'] if t.get('ticker') == 'BTC-USDT-SWAP')
        self.http.fills = json.loads(json.dumps(REC['synthetic']['fills_history']).replace('{clOrdId}', cid))
        self.run_cycle({'BTC-USD': 0.05}, journal)
        [fill] = [json.loads(line) for line in perps.fills_log('okx').read_text().splitlines()]
        self.assertEqual(fill['reason'], 'hedge_mirror')

    def test_the_order_reason_names_each_branch_and_never_raises(self):
        r = perps.order_reason
        self.assertEqual(r({'why': 'held gross over the cap', 'exposure_coins': 1.0}, {}), 'gross_cut')
        self.assertEqual(r({'exposure_coins': -0.05, 'mirror_coins': 0.0}, {}), 'hedge')
        self.assertEqual(r({'exposure_coins': 0.0, 'mirror_coins': 0.02, 'reduce_only': True}, {}), 'mirror')
        flat = {'coin': 'BTC', 'product': 'BTC-USD', 'exposure_coins': 0.0, 'mirror_coins': 0.0, 'reduce_only': True}
        self.assertEqual(r(flat, {}), 'unwind')
        killed = {'killed': {'crypto-trend': {'at': 'x'}},
                  'fill_book': {'sleeves': {'crypto-trend': {'kind': 'crypto', 'qty': {'BTC/USD': 0.4}}}}}
        self.assertEqual(r(flat, killed), 'kill')
        self.assertEqual(r({**flat, 'coin': 'ETH', 'product': 'ETH-USD'}, killed), 'unwind')  # the kill held no ETH
        self.assertEqual(r(flat, {'killed': 'junk', 'fill_book': 5}), 'unwind')
        self.assertIsNone(r({'exposure_coins': 0.0, 'mirror_coins': 0.0}, {}))  # an opening order with no part: not read
        self.assertIsNone(r(None, {}))  # never raises

    def test_kill_switch_off_only_cancels_ours_and_a_dry_run_sends_nothing(self):
        for env, execute in (({'OKX_PERPS_TRADE': '0'}, True), ({'OKX_PERPS_TRADE': '1'}, False), ({'KALSHI_PERPS_TRADE': '1'}, True)):
            self.http.sent.clear()
            self.http.pending = REC['synthetic']['orders_pending_ours']
            with patch.dict(os.environ, env):
                out = self.run_cycle({'BTC-USD': 0.05}, execute=execute)
            self.assertEqual(out['mode'], 'dry-run', env)
            # no order or leverage change; with LAB_LIVE_EXECUTE on, our own resting quote is withdrawn (#3536)
            want = [('/api/v5/trade/cancel-order', '2941500000001')] if execute else []
            self.assertEqual([(p, b.get('ordId')) for p, b in self.http.sent], want, env)
            self.assertEqual([(t['side'], t['count'], t['status']) for t in out['trades']], [('sell', 5.0, 'planned')], env)
        self.assertFalse(perps.orders_log('okx').exists())

    def test_stale_quotes_are_ours_only_and_cancelled_before_quoting(self):
        self.http.pending = REC['synthetic']['orders_pending_ours']  # one of ours (lab...), one placed by hand
        self.run_cycle({'BTC-USD': 0.05})
        cancels = [b for p, b in self.http.sent if p == '/api/v5/trade/cancel-order']
        self.assertEqual([c['ordId'] for c in cancels], ['2941500000001'])  # the manual ETH order is left alone
        self.assertLess([p for p, _ in self.http.sent].index('/api/v5/trade/cancel-order'),
                        [p for p, _ in self.http.sent].index('/api/v5/trade/order'))

    def test_a_lost_response_is_not_resent_and_holds_the_coin_until_found(self):
        self.http.timeout_orders = True
        out = self.run_cycle({'BTC-USD': 0.05})
        self.assertEqual(len(self.orders()), 1)  # sent once, never blindly again
        self.assertTrue(out['trades'][0]['status'].startswith('state unknown'))
        lookups = [q for m, p, q, _ in self.http.calls if p in ('/api/v5/trade/orders-pending', '/api/v5/trade/orders-history')]
        self.assertTrue(lookups)  # looked up by client id before giving up
        cid = out['trades'][0]['client_id']
        self.assertIn(('okx', cid), perps._UNKNOWN)
        self.http.timeout_orders = False
        again = self.run_cycle({'BTC-USD': 0.05})
        self.assertEqual(len(self.orders()), 1)  # the coin is held while the first order's state is unknown
        self.assertEqual(again['trades'][0]['status'], f'held: order {cid} state unknown')
        # the order turns up resting: it is adopted and cancelled, and the coin trades again
        found = json.loads(json.dumps(REC['synthetic']['orders_pending_ours']))
        found['data'][0]['clOrdId'] = cid
        self.http.pending = found
        third = self.run_cycle({'BTC-USD': 0.05})
        self.assertNotIn(('okx', cid), perps._UNKNOWN)
        self.assertIn('2941500000001', [b['ordId'] for p, b in self.http.sent if p == '/api/v5/trade/cancel-order'])
        self.assertEqual(len(self.orders()), 2)
        self.assertEqual(third['trades'][0]['status'], 'quoted (maker, resting)')

    def test_positions_are_read_signed_and_shown_labelled(self):
        self.http.positions = REC['synthetic']['positions_held']
        out = self.run_cycle({'BTC-USD': 0.02})  # the bets want -2 BTC contracts: already there, nothing to do for BTC
        self.assertEqual([t for t in out['trades'] if t['product'] == 'BTC-USD'], [])
        eth = next(t for t in out['trades'] if t['product'] == 'ETH-USD')
        self.assertEqual((eth['side'], eth['count'], eth['target']), ('sell', 3.0, 0.0))  # nothing wants the 3 ETH contracts: flatten
        acct = out['account']
        self.assertEqual((acct['venue'], acct['env'], acct['equity_budget'], acct['equity']), ('okx_demo', 'demo', 5000.0, 5000.0))
        btc = next(p for p in acct['positions'] if p['coin'] == 'BTC')
        self.assertEqual((btc['ticker'], btc['side'], btc['contracts'], btc['coins'], btc['pnl']), ('BTC-USDT-SWAP', 'SHORT', 2.0, -0.02, 0.6655))
        self.assertIn('not evidence', btc['label'])

    def test_every_fill_of_ours_is_logged_once_with_the_okx_mid(self):
        out = self.run_cycle({'BTC-USD': 0.05})
        cid = out['trades'][0]['client_id']
        self.http.fills = json.loads(json.dumps(REC['synthetic']['fills_history']).replace('{clOrdId}', cid))
        logged = []
        perps.cycle(execute=True, now=NOW, okx=self.okx, exposure_fn=lambda now: ({'BTC-USD': 0.05}, set(), None),
                    journal={'runs': [], 'sleeves': {}}, log=lambda kind, text, **kw: logged.append((kind, text, kw)))
        rows = [json.loads(l) for l in perps.fills_log('okx').read_text().splitlines()]
        self.assertEqual(len(rows), 1)  # the manual ETH fill is not ours
        f = rows[0]
        self.assertEqual((f['venue'], f['client_id'], f['side'], f['contracts'], f['price']), ('okx_demo', cid, 'sell', 1.0, 83977.3))
        self.assertEqual((f['mid_at_quote'], f['mark_at_fill'], f['maker']), (83977.25, 83977.1, True))
        self.assertAlmostEqual(f['slippage_bps'], -(83977.3 - 83977.25) / 83977.25 * 1e4, places=3)  # a sell above the mid: negative = in our favour
        self.assertAlmostEqual(f['coins'], 0.01)
        self.assertEqual(logged[0][2]['venue'], 'okx_demo')
        perps.cycle(execute=True, now=NOW, okx=self.okx, exposure_fn=lambda now: ({'BTC-USD': 0.05}, set(), None), journal={'runs': [], 'sleeves': {}})
        self.assertEqual(len(perps.fills_log('okx').read_text().splitlines()), 1)  # not logged twice

    def _fill_on_cancel(self, filled_positions):
        """A resting quote of ours that fills just before our cancel reaches OKX: positions change at the cancel."""
        state = {'filled': False}
        real_cancel, real_positions = self.okx.cancel, self.okx.positions

        def cancel(o):
            state['filled'] = True
            return real_cancel(o)

        def positions():
            if state['filled']:
                self.http.positions = filled_positions
            return real_positions()
        self.okx.cancel, self.okx.positions = cancel, positions
        return state

    def test_a_quote_that_fills_before_its_cancel_is_not_sent_again(self):
        # Risk repro (race_probe.py): last minute's resting sell of 5 BTC contracts fills between the old position-read
        # point and the cancel. Positions are now read after the cancels, so the plan sees -5 and sends nothing.
        self.http.pending = REC['synthetic']['orders_pending_ours']
        filled = {'code': '0', 'msg': '', 'data': [{**REC['synthetic']['positions_held']['data'][0], 'pos': '-5'}]}
        state = self._fill_on_cancel(filled)
        out = self.run_cycle({'BTC-USD': 0.05})
        self.assertTrue(state['filled'])
        self.assertEqual(self.orders(), [])  # before the fix: a second sell of 5 (double notional, $4.2k -> $8.4k)
        self.assertEqual([t for t in out['trades'] if t.get('status') == 'planned' or t.get('client_id')], [])
        calls = [(m, p) for m, p, _, _ in self.http.calls]
        self.assertLess(calls.index(('POST', '/api/v5/trade/cancel-order')), calls.index(('GET', '/api/v5/account/positions')))

    def test_a_flatten_quote_that_fills_before_its_cancel_does_not_flip_the_position(self):
        self.http.positions = {'code': '0', 'msg': '', 'data': [REC['synthetic']['positions_held']['data'][1]]}  # +3 ETH, unwanted
        self.http.pending = REC['synthetic']['orders_pending_ours']
        self._fill_on_cancel({'code': '0', 'msg': '', 'data': []})  # the resting flatten sold the 3 ETH contracts
        out = self.run_cycle({})
        self.assertEqual(self.orders(), [])  # before the fix: another sell of 3 -> short 3
        self.assertEqual(out['account']['positions'], [])

    def test_reducing_orders_are_reduce_only_and_count_at_most_the_position(self):
        self.http.positions = REC['synthetic']['positions_held']  # BTC -2, ETH +3
        self.run_cycle({'BTC-USD': 0.05})  # BTC: -2 -> -5 (adds); ETH: nothing wants it (flatten 3)
        by = {o['instId']: o for o in self.orders()}
        self.assertEqual((by['ETH-USDT-SWAP']['side'], by['ETH-USDT-SWAP']['sz'], by['ETH-USDT-SWAP'].get('reduceOnly')), ('sell', '3', True))
        self.assertNotIn('reduceOnly', by['BTC-USDT-SWAP'])  # an order that adds to the position is not reduce-only
        self.assertEqual(by['ETH-USDT-SWAP']['ordType'], 'post_only')

    def test_with_no_kalshi_bets_left_the_hedge_only_reduces_then_does_nothing(self):
        # crypto_fair is shadow-only since 2026-09-26: no new bets, so the bet exposure shrinks to the open bets and then
        # to nothing. An empty exposure with no mirror sends nothing; leftover hedge perps are only closed (reduce-only).
        self.http.positions = {'code': '0', 'msg': '', 'data': []}
        self.http.pending = {'code': '0', 'msg': '', 'data': []}
        out = self.run_cycle({})
        self.assertEqual((self.orders(), out['status']), ([], 'ok'))
        self.http.positions = REC['synthetic']['positions_held']  # BTC -2, ETH +3 left from hedging earlier bets
        self.run_cycle({})
        got = sorted((o['instId'], o['side'], o['sz'], o.get('reduceOnly')) for o in self.orders())
        self.assertEqual(got, [('BTC-USDT-SWAP', 'buy', '2', True), ('ETH-USDT-SWAP', 'sell', '3', True)])

    def test_refusals(self):
        from lab.venues.ccxt_venue import CcxtVenue
        live = CcxtVenue('okx', env='live', kind='perp', cache_dir=Path(self.tmp.name) / 'c2')
        with self.assertRaises(LiveTradingRefused):
            perps.OkxPerps(live)
        spot = CcxtVenue('okx', env='demo', kind='spot', keys=KEYS, cache_dir=Path(self.tmp.name) / 'c3')
        with self.assertRaises(LiveTradingRefused):
            perps.OkxPerps(spot)
        self.venue.ex.headers = {}  # a client that lost the demo-trading header would hit production
        out = self.run_cycle({'BTC-USD': 0.05})
        self.assertEqual((out['status'], self.http.sent), ('refused', []))
        self.assertIn('x-simulated-trading', out['reason'])
        self.venue.ex.headers = {'x-simulated-trading': '1'}
        self.okx._config = None
        self.http.config = {'code': '0', 'msg': '', 'data': [{'acctLv': '1', 'posMode': 'net_mode'}]}
        out = self.run_cycle({'BTC-USD': 0.05})
        self.assertEqual((out['status'], self.http.sent), ('refused', []))
        self.okx._config = None
        self.http.config = {'code': '0', 'msg': '', 'data': [{'acctLv': '2', 'posMode': 'long_short_mode'}]}
        self.assertEqual(self.run_cycle({'BTC-USD': 0.05})['status'], 'refused')

    def test_a_missing_balance_trades_nothing_and_withdraws_our_quotes(self):
        self.http.pending = REC['synthetic']['orders_pending_ours']
        self.http.balance = {'code': '0', 'msg': '', 'data': [{'totalEq': '103000', 'details': []}]}
        out = self.run_cycle({'BTC-USD': 0.05})
        self.assertEqual(out['status'], 'skipped')
        self.assertEqual([p for p, _ in self.http.sent], ['/api/v5/trade/cancel-order'])


# ------------------------------------------------------------------ the venue is configurable (PERPS_VENUE)


class _BybitEx:
    """What the Bybit demo returned on 2026-09-25 (read-only probe): unified account, cross margin, one-way mode."""
    urls = {'api': {'public': 'https://api-demo.bybit.com', 'private': 'https://api-demo.bybit.com'}}
    headers: dict = {}

    def __init__(self, leverage_error=None):
        self.leverage_calls, self.leverage_error, self.markets = [], leverage_error, {}

    def load_markets(self):
        return self.markets

    def set_markets(self, markets):
        self.markets = {m['symbol']: m for m in markets}

    def private_get_v5_account_info(self):
        return {'retCode': 0, 'retMsg': 'OK', 'result': {'marginMode': 'REGULAR_MARGIN', 'unifiedMarginStatus': 3}}

    def fetch_leverage(self, symbol):
        return {'info': {'info': {'symbol': 'BTCUSDT', 'leverage': '10', 'positionIdx': 0}}}

    def fetch_balance(self):
        return {'total': {'USDT': 50000.0}, 'free': {'USDT': 50000.0}, 'used': {'USDT': 0.0},
                'info': {'result': {'list': [{'totalEquity': '50000'}]}}}

    def set_leverage(self, leverage, symbol, params=None):
        self.leverage_calls.append((leverage, symbol, params))
        if self.leverage_error:
            raise self.leverage_error
        return {'retCode': 0}


class _BybitVenue:
    """A ccxt Bybit venue as ``DemoPerps`` sees it (the adapter's methods), with Bybit's own instrument shapes."""
    id, env, kind, configured = 'bybit', 'demo', 'perp', True

    def __init__(self, cache_dir):
        from lab.venues.ccxt_venue import CcxtVenue
        self.ex = _BybitEx()
        self.adapter = CcxtVenue('bybit', env='demo', kind='perp', keys={'apiKey': 'k', 'secret': 's'}, exchange=self.ex, cache_dir=cache_dir)
        self.placed, self.cancelled = [], []

    def account_info(self):
        return self.adapter.account_info()

    def instruments(self, kind=None):
        return [Instrument('bybit', 'BTC/USDT:USDT', 'perp', base='BTC', quote='USDT', lot_size=0.001, min_qty=0.001, min_notional=5.0,
                           contract_size=1.0, settle='USDT', venue_symbol='BTCUSDT')]

    def positions(self):
        return []

    def book(self, symbol, depth=5):
        return book(83953.5, 83953.6)

    def funding_history(self, symbol, limit=9):
        return []

    def open_orders(self):
        return []

    def fills(self, symbol=None, limit=50):
        return []

    def set_leverage(self, symbol, leverage, margin_mode='cross'):
        return self.adapter.set_leverage(symbol, leverage, margin_mode)

    def place(self, req):
        self.placed.append(req)
        from lab.venues import Order
        return Order('b1', req.client_id, req.symbol, req.side, 'open', qty=req.qty)


class VenueConfig(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = [patch.object(perps, 'LIVE_DIR', Path(self.tmp.name)), patch.dict(perps._UNKNOWN, clear=True),
                  patch.dict(perps._LEVERAGE_SET, clear=True), patch.dict(perps._CLIENTS, clear=True)]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in reversed(self.p):
            p.stop()
        self.tmp.cleanup()

    def test_okx_is_the_default_and_each_venue_has_its_own_switch_and_rounding(self):
        with patch.dict(os.environ, {'PERPS_VENUE': '', 'OKX_PERPS_TRADE': '1', 'BYBIT_PERPS_TRADE': '0', 'PERPS_WHOLE_CONTRACTS': ''}):
            self.assertEqual((perps.venue_id(), perps.label(), perps.trading_enabled(), perps.whole_contracts()), ('okx', 'okx_demo', True, True))
            self.assertFalse(perps.trading_enabled('bybit'))  # OKX's switch never arms Bybit
            self.assertFalse(perps.whole_contracts('bybit'))  # a Bybit contract is 1 coin: round to its lot instead
        with patch.dict(os.environ, {'PERPS_VENUE': 'Bybit', 'BYBIT_PERPS_TRADE': '1', 'OKX_PERPS_TRADE': '0', 'PERPS_WHOLE_CONTRACTS': '1'}):
            self.assertEqual((perps.venue_id(), perps.label(), perps.trading_enabled(), perps.whole_contracts()), ('bybit', 'bybit_demo', True, True))
            self.assertEqual(perps.orders_log().name, 'bybit_perps_orders.jsonl')

    def test_an_unknown_venue_is_refused(self):
        with patch.dict(os.environ, {'PERPS_VENUE': 'binance'}):
            out = perps.cycle(execute=True, now=NOW, exposure_fn=lambda now: ({}, set(), None), journal={'runs': [], 'sleeves': {}})
        self.assertEqual((out['status'], out['trades']), ('refused', []))
        self.assertIn('PERPS_VENUE', out['reason'])
        with self.assertRaises(LiveTradingRefused):
            perps.DemoPerps(vid='binanceusdm')

    def test_bybit_plans_and_quotes_through_the_same_cycle(self):
        v = _BybitVenue(Path(self.tmp.name) / 'cache')
        with patch.dict(os.environ, {'PERPS_VENUE': 'bybit', 'BYBIT_PERPS_TRADE': '1', 'OKX_PERPS_TRADE': '0', 'KALSHI_PERPS_TRADE': '0',
                                     'PERPS_BUDGET_USD': '1000', 'PERPS_WHOLE_CONTRACTS': '', 'PERPS_LEVERAGE': '2'}):
            out = perps.cycle(execute=True, now=NOW, okx=perps.DemoPerps(v), exposure_fn=lambda now: ({'BTC-USD': 0.0053}, set(), None),
                              journal={'runs': [], 'sleeves': {}})
        self.assertEqual((out['status'], out['venue'], out['mode'], out['equity_budget']), ('ok', 'bybit_demo', 'trading', 1000.0))
        self.assertEqual(out['switches']['BYBIT_PERPS_TRADE'], True)
        row = out['trades'][0]
        self.assertEqual((row['venue'], row['ticker'], row['side'], row['count'], row['limit']), ('bybit_demo', 'BTCUSDT', 'sell', 0.005, 83953.6))
        req = v.placed[0]
        self.assertEqual((req.post_only, req.type, dict(req.params)), (True, 'limit', {}))  # cross is Bybit's account setting
        self.assertEqual(v.ex.leverage_calls, [(2, 'BTC/USDT:USDT', None)])  # no OKX marginMode sent to Bybit
        self.assertEqual((out['account']['venue'], out['account']['total_equity']), ('bybit_demo', 50000.0))
        self.assertTrue(perps.orders_log('bybit').exists())
        self.assertFalse(perps.orders_log('okx').exists())

    def test_bybit_account_info_and_unchanged_leverage(self):
        from lab.venues.ccxt_venue import CcxtVenue
        ex = _BybitEx(leverage_error=Exception('bybit {"retCode":110043,"retMsg":"leverage not modified"}'))
        v = CcxtVenue('bybit', env='demo', kind='perp', keys={'apiKey': 'k', 'secret': 's'}, exchange=ex, cache_dir=Path(self.tmp.name) / 'c')
        self.assertEqual(v.account_info(), {'account_mode': 'unified (status 3)', 'margin_mode': 'cross', 'position_mode': 'net_mode',
                                            'perps_enabled': True})
        self.assertEqual(v.set_leverage('BTC/USDT:USDT', 2), {'leverage': 2, 'unchanged': True})
        ex.leverage_error = Exception('bybit 10001 params error')
        with self.assertRaisesRegex(Exception, '10001 params error'):
            v.set_leverage('BTC/USDT:USDT', 2)

    def test_the_real_bybit_client_is_accepted_only_on_its_demo_host(self):
        from lab.venues.ccxt_venue import CcxtVenue
        d = Path(self.tmp.name)
        demo = perps.DemoPerps(CcxtVenue('bybit', env='demo', kind='perp', keys={'apiKey': 'k', 'secret': 's'}, cache_dir=d))
        self.assertEqual((demo.id, demo.label, demo.on_test_host()), ('bybit', 'bybit_demo', True))
        with self.assertRaises(LiveTradingRefused):
            perps.DemoPerps(CcxtVenue('bybit', env='live', kind='perp', cache_dir=d))


# ------------------------------------------------------------------ the adapter prerequisites (risk review)


class OrderParams(unittest.TestCase):
    def test_params_are_read_only_and_rechecked_in_place(self):
        req = OrderRequest('BTC/USDT:USDT', 'buy', 'labx1', qty=1, params={'marginMode': 'cross'})
        self.assertIsInstance(req.params, MappingProxyType)
        with self.assertRaises(TypeError):
            req.params['clOrdId'] = 'other'  # cannot smuggle a second client id in after the check
        with self.assertRaises(ValueError):
            OrderRequest('BTC/USDT:USDT', 'buy', 'labx1', qty=1, params={'ClOrdId': 'x'})
        sneaky = OrderRequest('BTC/USDT:USDT', 'buy', 'labx1', qty=1)
        object.__setattr__(sneaky, 'params', {'clientOrderId': 'other'})  # even a forced swap is caught in place
        from lab.venues.ccxt_venue import CcxtVenue

        class Ex:
            headers = {'x-simulated-trading': '1'}
            urls = {'api': {'rest': 'https://www.okx.com'}}

        v = CcxtVenue('okx', env='demo', kind='perp', keys=KEYS, exchange=Ex())
        with self.assertRaisesRegex(ValueError, 'client id'):
            v.place(sneaky)


# ------------------------------------------------------------------ the Kalshi demo perps unwind


class FakeKalshiPerps:
    configured = True

    def __init__(self, held, resting=None):
        self.held, self.resting, self.orders, self.cancelled = dict(held), list(resting or []), [], []

    def positions(self):
        return self.held

    def resting_hedges(self):
        return [o for o in self.resting if o['order_id'] not in self.cancelled]

    def cancel(self, oid):
        self.cancelled.append(oid)

    def book(self, ticker):
        return {'bids': [['8.4990', '500']], 'asks': [['8.5010', '500']]}

    def order(self, ticker, side, price, count, reduce_only=False, maker=True):
        self.orders.append((ticker, side, price, count))
        return {'order_id': f'o{len(self.orders)}', 'fill_count': '0'}

    def market(self, ticker):
        return {'contract_size': 0.0001 if 'BTC' in ticker else 0.001}


class KalshiUnwind(unittest.TestCase):
    def setUp(self):
        self.p = [patch.object(kalshi_perps, '_RETIRED', False), patch.object(kalshi_perps, '_FLAT_READS', 0),
                  patch.dict(kalshi_perps._SIZES, clear=True),
                  patch.dict(os.environ, {'KALSHI_PERPS_TRADE': '0'})]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in reversed(self.p):
            p.stop()

    def test_leftover_perps_are_flattened_with_maker_orders_then_the_venue_retires(self):
        k = FakeKalshiPerps({'KXBTCPERP1': -120.0, 'KXETHPERP1': 19.0, 'KXSOLPERP1': 0.4}, resting=[{'order_id': 'stale1'}])
        out = kalshi_perps.unwind_cycle(execute=True, perps=k)
        self.assertEqual(out['status'], 'unwinding')
        self.assertEqual(out['label'], 'demo, not evidence')
        self.assertIn('stale1', k.cancelled)  # last cycle's quotes cancelled first
        self.assertEqual(sorted(k.orders), [('KXBTCPERP1', 'bid', 8.499, 120.0), ('KXETHPERP1', 'ask', 8.501, 19.0)])  # maker at the touch
        self.assertTrue(all(t['venue'] == 'kalshi_demo_perps' for t in out['trades']))
        self.assertFalse(kalshi_perps.retired())
        dry = FakeKalshiPerps({'KXBTCPERP1': -120.0})
        kalshi_perps.unwind_cycle(execute=False, perps=dry)
        self.assertEqual((dry.orders, dry.cancelled), ([], []))  # LAB_LIVE_EXECUTE off: planned only
        done = FakeKalshiPerps({'KXSOLPERP1': 0.4}, resting=[{'order_id': 'q9'}])  # under one contract counts as flat
        seen = [kalshi_perps.unwind_cycle(execute=True, perps=done)['status'] for _ in range(kalshi_perps.RETIRE_AFTER)]
        self.assertEqual(seen, ['flat'] * (kalshi_perps.RETIRE_AFTER - 1) + ['retired'])  # flat on consecutive reads, then retired
        self.assertEqual(done.cancelled, ['q9'])
        self.assertTrue(kalshi_perps.retired())
        self.assertEqual(kalshi_perps.unwind_cycle(execute=True, perps=None)['status'], 'retired')  # no more reads

    def test_one_empty_positions_read_does_not_retire_the_venue_with_a_position_left(self):
        # Issue (desk analyst, 2026-09-25): LONG 19 KXETHPERP1 left over. A single empty (stale) positions read used to
        # retire the venue for the life of the process: the terminal stopped reading it and the flatten stopped for good.
        stale = FakeKalshiPerps({})
        self.assertEqual(kalshi_perps.unwind_cycle(execute=True, perps=stale)['status'], 'flat')
        self.assertFalse(kalshi_perps.retired())
        k = FakeKalshiPerps({'KXETHPERP1': 19.0})
        out = kalshi_perps.unwind_cycle(execute=True, perps=k)
        self.assertEqual(out['status'], 'unwinding')
        self.assertEqual(k.orders, [('KXETHPERP1', 'ask', 8.501, 19.0)])  # sell 19 at the touch: flattens the long
        self.assertEqual(kalshi_perps._FLAT_READS, 0)  # a position seen again restarts the count

    def test_the_flatten_does_not_depend_on_the_market_read(self):
        class NoSize(FakeKalshiPerps):
            def market(self, ticker):  # the margin market read fails (or has no contract_size)
                raise RuntimeError('503')
        k = NoSize({'KXETHPERP1': 19.0})
        self.assertEqual(kalshi_perps.unwind_cycle(execute=True, perps=k)['status'], 'unwinding')
        self.assertEqual(k.orders, [('KXETHPERP1', 'ask', 8.501, 19.0)])

    def test_its_own_switch_stops_the_flatten(self):
        k = FakeKalshiPerps({'KXETHPERP1': 19.0})
        with patch.dict(os.environ, {'KALSHI_PERPS_UNWIND': '0'}):
            self.assertEqual(kalshi_perps.unwind_cycle(execute=True, perps=k)['status'], 'off')
        self.assertEqual(k.orders, [])

    def test_rollback_switch_keeps_the_old_hedge_instead(self):
        with patch.dict(os.environ, {'KALSHI_PERPS_TRADE': '1'}):
            self.assertEqual(kalshi_perps.unwind_cycle(execute=True, perps=FakeKalshiPerps({'KXBTCPERP1': -5.0}))['status'], 'off')
            self.assertFalse(kalshi_perps.retired())

    def test_account_view_labels_the_demo_pnl(self):
        class P:
            def balance(self):
                return {'subaccount_balances': [{'subaccount': 0, 'account_equity': '1016.9'}]}

            def raw_positions(self):
                return [{'market_ticker': 'KXBTCPERP1', 'position': '-120', 'unrealized_pnl': '0.3', 'subaccount': 0}]
        v = kalshi_perps.account_view(P())
        self.assertEqual((v['venue'], v['label'], v['status']), ('kalshi_demo_perps', 'demo, not evidence', 'unwinding'))
        self.assertEqual(v['positions'][0]['label'], 'demo, not evidence')


if __name__ == '__main__':
    unittest.main()

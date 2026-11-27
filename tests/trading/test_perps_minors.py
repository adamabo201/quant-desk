"""OKX/Bybit demo perps minors (#11) and the perps fill labels (#67 item 4), on the QA harness of
``tests/trading/test_perps_qa.py`` (the real ccxt ``okx`` class against recorded OKX demo replies).

* an empty funding history fails closed (no unguarded mirror order) and is not cached;
* a held coin whose funding cannot be read keeps its MIRROR part at the last target for up to FUNDING_TTL (no flatten
  and re-buy), then drops it; its Kalshi-bet hedge keeps trading, the settle-window unwind included (risk review of
  #83, finding 1); every other coin's sizing, the cancel-before-read order and the reduce-only flags are unchanged;
* positions this job cannot trade (delisted or inactive instruments, non-USDT swaps) reserve their notional in the cap
  against the mirror only, which can send reduce-only mirror orders; the Kalshi-bet hedges keep trading (finding 2,
  changed by deploy review a8f2eff item 2); one without a notional
  allows only reducing orders and alerts once;
* a cancel OKX acknowledged but has not applied yet blocks its coin for the cycle (no extra order in that window);
* per-process caches are keyed by venue;
* perps orders and fills carry ``alphas[]`` ids from ``lab.desk.book.perp_owners``, never 'crypto-mirror'."""
from __future__ import annotations

import json
import os
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from lab.trading import perps
from lab.venues import Position
from tests.trading.test_perps import BOOKS, INSTRUMENTS, NOW, REC, _Resp
from tests.trading.test_perps_qa import SYN, QaHttp, _Okx, copy, positions

# crypto-trend holds $80,000 of BTC on a $100,000 Alpaca account: 80% of the $5,000 perps budget = $4,000 of BTC
# = 0.0476 BTC = 4.76 contracts of 0.01 BTC -> 4 whole contracts
MIRROR = {'runs': [{'equity': 100000}], 'sleeves': {'crypto-trend': {'kind': 'crypto', 'notional': {'BTC/USD': 80000.0}}}}
FUNDING = '/api/v5/public/funding-rate-history'


class MinorsHttp(QaHttp):
    """``QaHttp`` plus coins whose funding history is empty (a listed swap with no settlements yet)."""

    def __init__(self):
        super().__init__()
        self.funding_empty = set()

    def request(self, method, url, data=None, headers=None, **kw):
        parts = urlsplit(url)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        if method == 'GET' and parts.path == FUNDING and (query.get('instId') or '').split('-')[0] in self.funding_empty:
            self.calls.append((method, parts.path, query, {}))
            return _Resp({'code': '0', 'msg': '', 'data': []})
        return super().request(method, url, data=data, headers=headers, **kw)


def held(**coins):
    """``positions`` with each row's notionalUsd set: coin=(contracts, notionalUsd)."""
    rows = positions(**{c: q for c, (q, _) in coins.items()})
    for row, (_, usd) in zip(rows['data'], coins.values()):
        row['notionalUsd'] = usd
    return rows


class _Minors(_Okx):
    def setUp(self):
        super().setUp()
        self.http = MinorsHttp()
        self.venue.ex.session.request = self.http.request

    def funding_calls(self, coin):
        return sum(1 for m, p, q, _ in self.http.calls if p == FUNDING and q.get('instId') == f'{coin}-USDT-SWAP')

    def trades(self, out):
        return {t['product']: t for t in out['trades']}


# ------------------------------------------------------------------ empty funding history


class EmptyFundingHistory(_Minors):
    def test_an_empty_history_opens_nothing_and_is_asked_again_next_cycle(self):
        self.http.funding_empty = {'BTC'}
        for _ in range(2):
            out = self.run_cycle({}, MIRROR)
            self.assertEqual(out['mirror'], {})
            self.assertEqual(out['mirror_skipped'], {'BTC-USD': 'funding history unavailable this cycle (FundingUnavailable)'})
            self.assertEqual(self.orders(), [])  # was: a 4-contract BTC buy with no funding guard at all
        self.assertEqual(self.funding_calls('BTC'), 2)  # not cached for FUNDING_TTL: asked every cycle
        self.assertEqual(self.okx._funding, {})
        self.http.funding_empty = set()  # history arrives: the guard reads it and the mirror opens
        out = self.run_cycle({}, MIRROR)
        self.assertEqual([(o['instId'], o['side'], o['sz']) for o in self.orders()], [('BTC-USDT-SWAP', 'buy', '4')])
        self.assertIn('BTC-USD', out['mirror'])

    def test_a_none_rate_is_unguarded_no_more_in_the_pure_mirror(self):
        mids = {'BTC-USD': 84000.0}
        unknown = set()
        coins, skipped = perps.mirror_coins({'BTC-USD': 0.1}, 1000, mids, INSTRUMENTS, lambda p: None, {}, funding_unknown=unknown)
        self.assertEqual((coins, skipped, unknown), ({}, {'BTC-USD': 'funding history unavailable this cycle (no funding history)'}, {'BTC-USD'}))

    def test_a_held_coin_with_an_empty_history_keeps_its_last_mirror_target_then_drops_it(self):
        self.http.positions = positions(BTC=4)
        self.run_cycle({}, MIRROR)  # funding readable: the 4 contracts are the target; the target is remembered
        self.assertEqual(self.orders(), [])
        self.http.funding_empty = {'BTC'}
        self.okx._funding.clear()  # the good read is cached for FUNDING_TTL; the next read finds the history empty
        out = self.run_cycle({}, MIRROR)
        self.assertNotIn('BTC-USD', self.trades(out))  # kept at its last target: no flatten
        self.assertIn('mirror kept at its last target', out['mirror_skipped']['BTC-USD'])
        self.assertEqual(self.orders(), [])
        at, coins = self.okx._mirror_last['BTC-USD']
        self.okx._mirror_last['BTC-USD'] = (at - perps.FUNDING_TTL - 1, coins)  # older than the funding cache
        out = self.run_cycle({}, MIRROR)
        self.assertEqual([(o['instId'], o['side'], o['sz'], o.get('reduceOnly')) for o in self.orders()],
                         [('BTC-USDT-SWAP', 'sell', '4', True)])  # the mirror part is dropped, as on develop
        self.assertIn('mirror part dropped', out['mirror_skipped']['BTC-USD'])


# ------------------------------------------------------------------ funding read fails on a held coin


class FundingReadKeepsTheMirrorPart(_Minors):
    """Develop dropped a held coin's mirror part when its funding read failed, so it was flattened and bought back a
    minute later (churn). The first fix held the whole coin, which froze the Kalshi-bet hedge too and skipped its
    unwind 15 minutes before settlement, with no time limit (risk BLOCK on #83, finding 1). Now only the mirror part is
    kept, at its last target, for up to FUNDING_TTL; the hedge part trades as usual."""

    # crypto-trend at $42,000 of a $100,000 account: 42% of $5,000 = 0.025 BTC = mirror +2.5 contracts
    SETTLE = {'runs': [{'equity': 100000}], 'sleeves': {'crypto-trend': {'kind': 'crypto', 'notional': {'BTC/USD': 42000.0}}}}

    def arm(self):
        self.http.sent.clear()
        self.http.calls.clear()
        self.http.positions = positions(BTC=4, ETH=3)          # BTC: the mirror's 4 contracts; ETH: nothing wants it
        self.http.pending = copy(SYN['orders_pending_ours'])   # a stale BTC quote of ours (and a manual ETH order)
        self.okx._funding.clear()

    def cycle(self):
        return self.run_cycle({'SOL-USD': 3.0}, MIRROR)  # the bets are long 3 SOL: hedge -3 SOL contracts

    def calls(self):
        return [(m, p) for m, p, q, b in self.http.calls]

    def test_the_hedge_unwinds_in_the_settle_window_while_funding_is_unreadable(self):
        # risk's repro: BTC held -2 = mirror +2.5 (whole: +2) and hedge -5 (the bets are long 0.05 BTC)
        self.http.positions = positions(BTC=-2)
        self.run_cycle({'BTC-USD': 0.05}, self.SETTLE)
        self.assertEqual(self.orders(), [])  # at target: -2.4993 -> -2 whole contracts
        # the bet enters the last 15 minutes: exposure 0, the hedge must be unwound; BTC's funding read now fails
        self.http.funding_error = {'BTC'}
        self.okx._funding.clear()  # past the cached good read
        out = self.run_cycle({}, self.SETTLE)
        btc = self.trades(out)['BTC-USD']
        self.assertEqual((btc['side'], btc['count'], btc['target'], btc['status']), ('buy', 4.0, 2.0, 'quoted (maker, resting)'))
        self.assertIn('mirror kept at its last target', out['mirror_skipped']['BTC-USD'])
        # the same cycle with funding readable sends the same order (target: the mirror alone, +2)
        self.http.funding_error = set()
        self.okx._funding.clear()
        readable = self.run_cycle({}, self.SETTLE)
        self.assertEqual({k: self.trades(readable)['BTC-USD'][k] for k in ('side', 'count', 'target')},
                         {'side': 'buy', 'count': 4.0, 'target': 2.0})
        # past FUNDING_TTL with the read still failing: the mirror part is dropped (develop), the hedge unwind stays
        self.http.funding_error = {'BTC'}
        self.okx._funding.clear()
        at, coins = self.okx._mirror_last['BTC-USD']
        self.okx._mirror_last['BTC-USD'] = (at - perps.FUNDING_TTL - 1, coins)
        late = self.trades(self.run_cycle({}, self.SETTLE))['BTC-USD']
        self.assertEqual((late['side'], late['count'], late['target']), ('buy', 2.0, 0.0))  # flat: never a naked short

    def test_no_flatten_and_rebuy_churn_within_the_ttl(self):
        self.http.positions = positions(BTC=4)
        self.run_cycle({}, MIRROR)
        self.http.funding_error = {'BTC'}
        for _ in range(3):
            self.okx._funding.clear()
            out = self.run_cycle({}, MIRROR)
            self.assertNotIn('BTC-USD', self.trades(out))
        self.http.funding_error = set()
        self.okx._funding.clear()
        self.run_cycle({}, MIRROR)
        self.assertEqual(self.orders(), [])  # no sell and no buy back across the outage

    def test_a_fresh_process_without_a_last_target_drops_the_mirror_part(self):
        self.http.positions = positions(BTC=4)
        self.http.funding_error = {'BTC'}
        out = self.run_cycle({}, MIRROR)
        self.assertEqual([(o['side'], o['sz']) for o in self.orders()], [('sell', '4')])  # develop's behaviour, bounded
        self.assertIn('mirror part dropped', out['mirror_skipped']['BTC-USD'])

    def test_sizing_cancel_before_read_and_reduce_only_are_unchanged(self):
        self.arm()
        base = self.cycle()
        base_orders, base_calls = self.orders(), self.calls()
        self.arm()
        self.http.funding_error = {'BTC'}
        fail = self.cycle()
        fail_orders, fail_calls = self.orders(), self.calls()

        # the intended change: BTC's mirror part is kept, so nothing is sent for BTC (develop's plan sells all 4)
        self.assertNotIn('BTC-USD', self.trades(fail))
        self.assertNotIn('BTC-USD', self.trades(base))  # readable: at its 4-contract target, nothing to do
        self.assertIn('mirror kept at its last target', fail['mirror_skipped']['BTC-USD'])
        books = {p: self.okx.book(i.symbol) for p, i in self.okx.instruments().items() if p in ('BTC-USD', 'ETH-USD', 'SOL-USD')}
        before = perps.plan({'SOL-USD': 3.0}, {}, {'BTC-USD': 4.0, 'ETH-USD': 3.0, 'SOL-USD': 0.0}, self.okx.instruments(), books, 5000.0)
        self.assertEqual({r['product']: (r['side'], r['count']) for r in before}['BTC-USD'], ('sell', 4.0))  # the old churn

        # unchanged: every other order (side, size, price, reduce-only), in the same order
        strip = lambda orders: [(o['instId'], o['side'], o['sz'], o['px'], o.get('reduceOnly')) for o in orders]
        self.assertEqual(strip(fail_orders), strip(base_orders))
        self.assertEqual(strip(base_orders), [('ETH-USDT-SWAP', 'sell', '3', '2693.01', True), ('SOL-USDT-SWAP', 'sell', '3', '121.9', None)])
        for row in (self.trades(base)['ETH-USD'], self.trades(fail)['ETH-USD']):
            self.assertEqual((row['reduce_only'], row['count'], row['target']), (True, 3.0, 0.0))
        self.assertEqual(self.trades(fail)['SOL-USD']['reduce_only'], False)
        # unchanged: our stale quote is cancelled, the cancel confirmed, and only then positions are read and orders sent
        for calls in (base_calls, fail_calls):
            cancel = calls.index(('POST', '/api/v5/trade/cancel-order'))
            read = calls.index(('GET', '/api/v5/account/positions'))
            first_order = min(i for i, c in enumerate(calls) if c[1] in ('/api/v5/trade/order', '/api/v5/trade/batch-orders'))
            self.assertLess(cancel, read)
            self.assertLess(read, first_order)
            self.assertIn(('GET', '/api/v5/trade/orders-pending'), calls[cancel:read])  # the cancel confirmed first

    def test_a_coin_that_is_not_held_is_still_only_left_out_of_the_mirror(self):
        self.http.funding_error = {'BTC'}
        out = self.run_cycle({'BTC-USD': 0.05}, MIRROR)  # not held: the hedge still trades, the mirror leg sits out
        btc = self.trades(out)['BTC-USD']
        self.assertEqual((btc['side'], btc['count'], btc['status']), ('sell', 5.0, 'quoted (maker, resting)'))
        self.assertIn('BTC-USD', out['mirror_skipped'])


# ------------------------------------------------------------------ positions this job cannot trade


class OutsideNotional(_Minors):
    def test_the_pure_sum_and_the_unknown(self):
        pos = [Position('DOGE/USDT:USDT', -2, 'perp', market_value=450.0),    # a USDT swap no longer listed as active
               Position('BTC-USD-SWAP', 1, 'perp', market_value=-300.0),      # not a USDT swap (inverse): absolute notional
               Position('BTC/USDT:USDT', 3, 'perp', market_value=2500.0)]     # tradeable here: in the plan already
        self.assertEqual(perps.outside_notional(pos, INSTRUMENTS), (750.0, []))
        self.assertEqual(perps.outside_notional([Position('ADA/USDT:USDT', 5, 'perp')], INSTRUMENTS), (0.0, ['ADA/USDT:USDT']))
        self.assertEqual(perps.outside_notional([Position('ADA/USDT:USDT', 5, 'perp', market_value=float('nan'))], INSTRUMENTS),
                         (0.0, ['ADA/USDT:USDT']))
        for zero in (0.0, '0', -0.0):  # QA M1: a non-zero position reporting a notional of 0 is not "worth $0"
            self.assertEqual(perps.outside_notional([Position('BTC-USD-SWAP', -10, 'perp', market_value=zero)], INSTRUMENTS),
                             (0.0, ['BTC-USD-SWAP']), zero)
        self.assertEqual(perps.outside_notional([Position('BTC-USD-SWAP', 0, 'perp', market_value=0.0)], INSTRUMENTS), (0.0, []))
        rows = perps.plan({}, {'BTC-USD': 0.05}, {}, INSTRUMENTS, BOOKS, 1000, whole=False, outside=810.0)
        self.assertEqual((rows[0]['side'], rows[0]['count']), ('buy', 0.22))  # the mirror gets the $190 of the $1,000 cap left
        rows = perps.plan({'BTC-USD': 0.05}, {}, {}, INSTRUMENTS, BOOKS, 1000, whole=False, outside=810.0)
        self.assertEqual((rows[0]['side'], rows[0]['count']), ('sell', 1.19))  # a hedge is not squeezed (a8f2eff item 2)

    def test_a_reserve_sends_reduce_only_orders_to_the_mirror_and_never_flattens_the_hedge(self):
        # risk finding 2, changed by deploy review a8f2eff item 2: $5,000 budget, held BTC -5 (the Kalshi-bet hedge) and
        # ETH +3 (the mirror). A reserve squeezes only the mirror: ETH is sold toward flat, the BTC hedge keeps its
        # unreserved target (-4 whole contracts: 0.05 BTC scaled into the 1x cap next to ETH's 0.3).
        held_now = {'BTC-USD': -5.0, 'ETH-USD': 3.0}
        got = lambda outside: {r['product']: (r['side'], r['count'], r['reduce_only'], r['target'])
                               for r in perps.plan({'BTC-USD': 0.05}, {'ETH-USD': 0.3}, held_now, INSTRUMENTS, BOOKS, 5000,
                                                   whole=True, outside=outside)}
        self.assertEqual(got(0.0), {'ETH-USD': ('sell', 1.0, True, 2.0)})  # no reserve: BTC -5 sits in the band of its -4
        # $2,000 left holds none of the mirror next to the hedge; the held-gross check (item 3) then takes BTC to its -4
        self.assertEqual(got(3000.0), {'BTC-USD': ('buy', 1.0, True, -4.0), 'ETH-USD': ('sell', 3.0, True, 0.0)})
        self.assertEqual(got(5000.0), {'BTC-USD': ('buy', 1.0, True, -4.0), 'ETH-USD': ('sell', 3.0, True, 0.0)})  # whole cap
        # venue exposure never grows: every order is reduce-only; the hedge is never cut below its unreserved target

    def test_no_increase_sends_only_reducing_orders(self):
        why = 'X reports no notional: only reducing orders until it does'
        opening = perps.plan({'BTC-USD': 0.05}, {}, {}, INSTRUMENTS, BOOKS, 5000, whole=True, no_increase=why)
        self.assertEqual([(r['side'], r['status']) for r in opening], [('hold', f'held: {why}')])
        growing = perps.plan({'BTC-USD': 0.05}, {}, {'BTC-USD': -2.0}, INSTRUMENTS, BOOKS, 5000, whole=True, no_increase=why)
        self.assertEqual([(r['side'], r['target']) for r in growing], [('hold', -5.0)])
        # a flip is clipped at zero, never held (risk re-review of 93b28b9): the close goes out, the far side does not
        sides = lambda rows: [(r['side'], r.get('count'), r.get('reduce_only'), r['status']) for r in rows]
        flip = perps.plan({}, {'BTC-USD': 0.02}, {'BTC-USD': -1.0}, INSTRUMENTS, BOOKS, 5000, whole=True, no_increase=why)
        self.assertEqual(sides(flip), [('buy', 1.0, True, 'planned')])  # buy 3 from -1 would open a long: close the 1
        # risk's repro: BTC -3 (mirror +2, hedge -5), the bet enters the settle window, the mirror still wants +0.02
        normal = perps.plan({}, {'BTC-USD': 0.02}, {'BTC-USD': -3.0}, INSTRUMENTS, BOOKS, 5000, whole=True)
        self.assertEqual(sides(normal), [('buy', 5.0, False, 'planned')])
        settle = perps.plan({}, {'BTC-USD': 0.02}, {'BTC-USD': -3.0}, INSTRUMENTS, BOOKS, 5000, whole=True, no_increase=why)
        self.assertEqual(sides(settle), [('buy', 3.0, True, 'planned')])  # the stale hedge is closed, the long not opened
        # held +2 (the mirror), a new bet wants a -5 hedge: target -3, reduce to flat only
        hedge = perps.plan({'BTC-USD': 0.05}, {'BTC-USD': 0.02}, {'BTC-USD': 2.0}, INSTRUMENTS, BOOKS, 5000, whole=True, no_increase=why)
        self.assertEqual(sides(hedge), [('sell', 2.0, True, 'planned')])
        frac = perps.plan({}, {'BTC-USD': 0.02}, {'BTC-USD': -0.37}, INSTRUMENTS, BOOKS, 5000, whole=True, no_increase=why)
        self.assertEqual(sides(frac), [('buy', 0.37, True, 'planned')])  # the close includes a fractional remainder
        unwind = perps.plan({}, {}, {'BTC-USD': -5.0}, INSTRUMENTS, BOOKS, 5000, whole=True, no_increase=why)
        self.assertEqual([(r['side'], r['count'], r['reduce_only'], r['status']) for r in unwind], [('buy', 5.0, True, 'planned')])

    def test_a_foreign_position_reserves_its_notional(self):
        self.assertEqual(self.orders(), [])
        control = self.run_cycle({}, MIRROR)
        self.assertEqual(self.trades(control)['BTC-USD']['count'], 4.0)
        self.http.sent.clear()
        foreign = held(BTC=(0, '0'))
        foreign['data'][0].update(instId='BTC-USD-SWAP', pos='-10', notionalUsd='4500')  # inverse swap placed by hand
        self.http.positions = foreign
        out = self.run_cycle({}, MIRROR)
        self.assertEqual((out['foreign_positions'], out['outside_notional']), (['BTC-USD-SWAP'], 4500.0))
        self.assertEqual(self.orders(), [])  # $500 left of $5,000 buys 0.59 of an $840 contract: no mirror (was buy 4)
        self.http.sent.clear()
        hedge = self.run_cycle({'BTC-USD': 0.05})  # the Kalshi-bet hedge is not squeezed by the reserve (a8f2eff item 2)
        self.assertEqual(self.trades(hedge)['BTC-USD']['count'], 5.0)

    def test_a_delisted_usdt_swap_reserves_its_notional(self):
        listed = self.okx.instruments()
        without_doge = {p: i for p, i in listed.items() if p != 'DOGE-USD'}
        with patch.object(self.okx, 'instruments', return_value=without_doge):
            self.http.positions = held(DOGE=(-2, '4500'))
            out = self.run_cycle({}, MIRROR)
            self.assertEqual(self.trades(out)['DOGE-USD']['status'], 'not listed on OKX demo')
            self.assertEqual(out['outside_notional'], 4500.0)
            self.assertEqual(self.orders(), [])  # $500 left: no mirror contract
            self.http.positions = held(DOGE=(-2, '1000'))  # $4,000 left: the mirror's 4 contracts ($3,359) fit
            self.assertEqual(self.trades(self.run_cycle({}, MIRROR))['BTC-USD']['count'], 4.0)
            self.http.positions = held(DOGE=(-2, '5000'))  # the whole cap: the BTC hedge still trades in full (a8f2eff item 2)
            self.assertEqual(self.trades(self.run_cycle({'BTC-USD': 0.05}))['BTC-USD']['count'], 5.0)

    def test_a_settle_unwind_that_crosses_zero_closes_the_hedge_with_an_unknown_notional(self):
        """QA R2-1 / risk re-review of 93b28b9, in a full cycle: BTC -3 held (the mirror's +2 and the -5 hedge of long
        bets), a hand-placed inverse swap, and the bet enters its settle window (exposure 0; the mirror still wants +2)."""
        def cycle(inverse_notional):
            self.http.sent.clear()
            rows = held(BTC=(-3, '2519'))
            inverse = copy(rows['data'][0])
            inverse.update(instId='BTC-USD-SWAP', pos='-10', notionalUsd=inverse_notional, posId='inv')
            rows['data'].append(inverse)
            self.http.positions = rows
            out = self.run_cycle({}, FundingReadKeepsTheMirrorPart.SETTLE)
            return out, [(o['instId'], o['side'], o['sz'], o.get('reduceOnly')) for o in self.orders()]
        known, sent = cycle('100')
        self.assertEqual(sent, [('BTC-USDT-SWAP', 'buy', '5', None)])  # known notional: the hedge unwound, target +2
        unknown, sent = cycle('')
        self.assertEqual(unknown['outside_unknown'], ['BTC-USD-SWAP'])
        self.assertEqual(sent, [('BTC-USDT-SWAP', 'buy', '3', True)])  # closed at zero, the long not opened (was: hold)
        btc = self.trades(unknown)['BTC-USD']
        self.assertEqual((btc['count'], btc['reduce_only'], btc['target'], btc['status']), (3.0, True, 2.0, 'quoted (maker, resting)'))

    def test_an_unknown_notional_allows_only_reducing_orders_and_alerts_once(self):
        listed = self.okx.instruments()
        without_doge = {p: i for p, i in listed.items() if p != 'DOGE-USD'}
        logged = []
        go = lambda exposure: perps.cycle(execute=True, now=NOW, okx=self.okx, exposure_fn=lambda now: (exposure, set(), None),
                                          journal={'runs': [], 'sleeves': {}}, log=lambda kind, text, **kw: logged.append((kind, text)))
        with patch.object(self.okx, 'instruments', return_value=without_doge):
            rows = held(DOGE=(-2, ''), BTC=(-5, '4198.86'))  # DOGE reports no notional; BTC -5 hedges 0.05 BTC of bets
            self.http.positions = rows
            out = go({'BTC-USD': 0.05, 'ETH-USD': -0.1})   # a new 1-contract ETH hedge would open: held
            self.assertEqual(out['outside_unknown'], ['DOGE/USDT:USDT'])
            eth = self.trades(out)['ETH-USD']
            self.assertEqual((eth['side'], eth['status']), ('hold', 'held: DOGE/USDT:USDT reports no notional: only reducing orders until it does'))
            self.assertNotIn('BTC-USD', self.trades(out))  # the BTC hedge stays in place (not flattened)
            self.assertEqual(self.orders(), [])
            out = go({})                                    # the bets settle: the hedge unwind still goes out
            self.assertEqual([(o['instId'], o['side'], o['sz'], o.get('reduceOnly')) for o in self.orders()],
                             [('BTC-USDT-SWAP', 'buy', '5', True)])
        alerts = [t for k, t in logged if k == 'alert']
        self.assertEqual(len(alerts), 1)  # once per episode, not every minute
        self.assertIn('DOGE/USDT:USDT reports no notional', alerts[0])


# ------------------------------------------------------------------ OKX's asynchronous cancel ack


class AsyncCancelAck(_Minors):
    def test_a_cancel_not_applied_yet_blocks_its_coin_for_the_cycle(self):
        self.http.pending = copy(SYN['orders_pending_ours'])  # our resting BTC sell of 1 contract
        self.http.cancel_lag = True                           # acknowledged, still resting (and able to fill)
        out = self.run_cycle({'BTC-USD': 0.05, 'ETH-USD': -1.0})
        btc = self.trades(out)['BTC-USD']
        self.assertEqual(btc['side'], 'hold')
        self.assertEqual(btc['status'], 'held: cancel of lab0123456789abcdef0123456789ab not confirmed yet (asynchronous ack)')
        self.assertEqual([o['instId'] for o in self.orders()], ['ETH-USDT-SWAP'])  # was: a BTC sell of 5 as well
        self.http.cancel_lag = False                          # applied by the next minute: cancelled again, then quoted
        again = self.run_cycle({'BTC-USD': 0.05, 'ETH-USD': -1.0})
        self.assertEqual(self.trades(again)['BTC-USD']['status'], 'quoted (maker, resting)')

    def test_an_unreadable_confirmation_blocks_every_coin_with_a_cancel(self):
        self.http.pending = copy(SYN['orders_pending_ours'])
        first = self.okx.resting_ours()
        with patch.object(self.okx, 'resting_ours', side_effect=[first, RuntimeError('50026')]):
            out = self.run_cycle({'BTC-USD': 0.05, 'ETH-USD': -1.0})
        self.assertEqual(self.trades(out)['BTC-USD']['status'],
                         'held: cancel of lab0123456789abcdef0123456789ab not confirmed (open orders unreadable: RuntimeError)')
        self.assertEqual([o['instId'] for o in self.orders()], ['ETH-USDT-SWAP'])

    def test_a_found_unknown_order_cancelled_is_confirmed_too(self):
        cid = 'labfeedface'
        perps._UNKNOWN[('okx', cid)] = {'symbol': 'BTC/USDT:USDT', 'product': 'BTC-USD', 'at': time.time()}
        found = copy(SYN['orders_pending_ours'])
        found['data'] = [found['data'][0]]
        found['data'][0].update(clOrdId=cid, ordId='2941500030003')
        self.http.pending = found
        self.http.cancel_lag = True
        out = self.run_cycle({'BTC-USD': 0.05})
        self.assertEqual(self.trades(out)['BTC-USD']['status'], f'held: cancel of {cid} not confirmed yet (asynchronous ack)')
        self.assertEqual(self.orders(), [])

    def test_no_cancel_no_extra_read(self):
        self.run_cycle({'BTC-USD': 0.05})
        self.assertEqual(sum(1 for m, p, q, b in self.http.calls if p == '/api/v5/trade/orders-pending'), 1)


# ------------------------------------------------------------------ per-process caches keyed by venue


class VenueKeyedCaches(_Minors):
    def test_leverage_set_on_another_venue_does_not_skip_okx(self):
        perps._LEVERAGE_SET[('bybit', 'BTC/USDT:USDT')] = perps.leverage_setting()
        self.run_cycle({'BTC-USD': 0.05})
        self.assertEqual([p for p, _ in self.http.sent], ['/api/v5/account/set-leverage', '/api/v5/trade/order'])
        self.assertEqual(perps._LEVERAGE_SET[('okx', 'BTC/USDT:USDT')], perps.leverage_setting())

    def test_another_venues_unknown_order_neither_blocks_nor_is_looked_up_here(self):
        perps._UNKNOWN[('bybit', 'labbybit')] = {'symbol': 'BTC/USDT:USDT', 'product': 'BTC-USD', 'at': time.time()}
        out = self.run_cycle({'BTC-USD': 0.05})
        self.assertEqual(self.trades(out)['BTC-USD']['status'], 'quoted (maker, resting)')
        self.assertNotIn('labbybit', json.dumps([q for m, p, q, b in self.http.calls]))
        self.assertIn(('bybit', 'labbybit'), perps._UNKNOWN)  # left for the Bybit client to resolve


# ------------------------------------------------------------------ fills carry alphas[] ids (#67 item 4)


class FillOwners(_Minors):
    SLEEVES = {'runs': [{'equity': 100000}], 'sleeves': {
        'crypto-trend': {'kind': 'crypto', 'notional': {'BTC/USD': 6000.0, 'ETH/USD': 2000.0}},
        'crypto-trend-basket': {'kind': 'crypto', 'notional': {'ETH/USD': 1000.0}},
        'etf-sma-trend': {'kind': 'equity', 'shares': {'SPY': 10}}}}

    def test_owners_come_from_the_book_split(self):
        own = lambda product, bets, mirror: perps.order_owners(product, bets, mirror, self.SLEEVES)
        self.assertEqual(own('BTC-USD', 0.05, 0.0), ['kalshi-hedge'])
        self.assertEqual(own('BTC-USD', 0.0, 0.004), ['crypto-trend'])
        self.assertEqual(own('ETH-USD', 0.0, 0.1), ['crypto-trend', 'crypto-trend-basket'])
        self.assertEqual(own('BTC-USD', 0.05, 0.004), ['crypto-trend', 'kalshi-hedge'])
        self.assertEqual(own('SOL-USD', 0.0, 1.0), [])  # a mirror leg no sleeve targets: unknown, never a guess
        self.assertEqual(perps.fill_alpha({'owners': ['crypto-trend']}), 'crypto-trend')
        self.assertIsNone(perps.fill_alpha({'owners': ['crypto-trend', 'kalshi-hedge']}))  # shared: listed in owners
        self.assertIsNone(perps.fill_alpha({'owners': []}))
        # quotes logged before owners were recorded
        self.assertEqual(perps.fill_alpha({'exposure_coins': 0.05, 'mirror_coins': 0.0}), 'kalshi-hedge')
        self.assertIsNone(perps.fill_alpha({'exposure_coins': 0.05, 'mirror_coins': 0.01}))
        self.assertIsNone(perps.fill_alpha({'exposure_coins': 0.0, 'mirror_coins': 0.01}))  # was 'crypto-mirror'

    def test_a_mirror_fill_is_logged_and_recorded_under_its_sleeve(self):
        from lab.marketdata import fills
        out = self.run_cycle({}, MIRROR)
        cid = out['trades'][0]['client_id']
        quote = json.loads(perps.orders_log('okx').read_text().splitlines()[-1])
        self.assertEqual(quote['owners'], ['crypto-trend'])
        self.http.fills = json.loads(json.dumps(REC['synthetic']['fills_history']).replace('{clOrdId}', cid))
        with patch.object(fills, 'observe_fill') as observe:
            self.run_cycle({}, MIRROR)
        row = json.loads(perps.fills_log('okx').read_text().splitlines()[-1])
        self.assertEqual((row['alpha'], row['owners']), ('crypto-trend', ['crypto-trend']))
        self.assertEqual(observe.call_args.kwargs['alpha'], 'crypto-trend')  # the fill record joins alphas[] now

    def test_a_hedge_and_a_mirror_fill_read_back_under_their_book_by_the_one_rule(self):
        """#3007 step 3: a perps fill on the Trades, Journal and strategy lists names its book, ``direct``."""
        from lab.accounting import ledger
        from lab.marketdata import execution, fills
        hedge_only = {'runs': [{'equity': 100000}], 'sleeves': {}}
        got = []
        for exposure, journal in (({'BTC-USD': 0.05}, hedge_only), ({}, MIRROR)):
            self.http = MinorsHttp()
            self.venue.ex.session.request = self.http.request
            cid = self.run_cycle(exposure, journal)['trades'][0]['client_id']
            self.http.fills = json.loads(json.dumps(REC['synthetic']['fills_history']).replace('{clOrdId}', cid))
            with patch.object(fills, 'observe_fill'):
                self.run_cycle(exposure, journal)
            [row] = [r for r in ledger.sleeve_fields(execution.fill_fields(execution.perps_fill_rows(10)))
                     if r['id'] == perps._read(perps.fills_log('okx'))[-1]['fill_id']]
            got.append((row['sleeve'], row['attribution'], row['share']))
            perps.fills_log('okx').unlink()  # the synthetic fill id repeats: one fill per leg
        self.assertEqual(got, [('kalshi-hedge', 'direct', 1.0), ('crypto-trend', 'direct', 1.0)])

    def test_a_shared_order_has_no_single_alpha_but_lists_its_owners(self):
        with patch.dict(os.environ, {'PERPS_WHOLE_CONTRACTS': '0'}):
            self.run_cycle({'BTC-USD': 0.05}, MIRROR)
        quote = json.loads(perps.orders_log('okx').read_text().splitlines()[-1])
        self.assertEqual(sorted(quote['owners']), ['crypto-trend', 'kalshi-hedge'])
        self.assertIsNone(perps.fill_alpha(quote))


if __name__ == '__main__':
    unittest.main()

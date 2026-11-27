"""A crypto sell never asks for more than the broker's own balance string (CLAUDE-PEPE344, after #795).

Production receipt, 2026-10-10 00:11:04Z, session 2026-10-10-crypto (``accounts.recent_runs[0].rejected[0]``): PEPE/USD
sell qty "61034510.946698166", HTTP 403, "insufficient balance for PEPE (requested: 61034510.946698166, available:
61034510.946698163)". Every crypto sell rendered ``f'{qty:.9f}'`` of a float parsed from Alpaca's string, and above
2**23 units a double cannot hold 9 decimals (one ulp at 6.1e7 is 7.45e-9): a full exit asked for a few 1e-9 more than
the account held (PEPE, refused every session) or left a few behind (SHIB's 4e-9 dust).

``live.sell_qty`` sends the broker's string (the smaller of ``qty_available`` and ``qty``) when the sale takes the whole
position or its rendering is above that balance; any other body is what develop sends. Covered here: the helper alone
(and as a property over 9-decimal balances), then the crypto session, its preview, the restore-fence exit leg and the
intraday stop through the real code, each beside develop's rendering (``develop_qty`` patched in), and the equity
sessions, which never reach the helper. No network: netguard refuses it."""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from hypothesis import given, settings, strategies as st

from lab.trading import live
import tests.trading.test_live_fence_inline as FI
from tests.trading.test_live import FakeAlpaca
from tests.test_session_rejections import PEPE_HELD, PEPE_SENT, SHIB_HELD, SHIB_SENT, Broker, develop_qty, exit_session

BOUNDED = settings(derandomize=True, max_examples=300, database=None, deadline=None)
LOCKED = '30000000.5'  # PEPE free while the rest is held for an open order


def held(qty, available=None):
    return {'symbol': 'PEPEUSD', 'asset_class': 'crypto', 'qty': qty, 'qty_available': available or qty, 'market_value': '240.00'}


class StringAlpaca(FakeAlpaca):
    """FakeAlpaca whose crypto rows carry Alpaca's own strings: ``rows`` = {symbol: (qty, market_value)}."""

    def __init__(self, rows, **kw):
        super().__init__(**kw)
        self.rows = rows

    def get(self, path):
        if path == '/v2/positions':
            return [{'symbol': s, 'asset_class': 'crypto', 'qty': q, 'qty_available': q, 'market_value': v, 'side': 'long'}
                    for s, (q, v) in self.rows.items()]
        return super().get(path)


class SellQty(unittest.TestCase):
    def test_a_full_exit_sends_the_brokers_string(self):
        self.assertEqual(develop_qty(float(PEPE_HELD), None), PEPE_SENT)  # 3e-9 above the balance: refused
        self.assertEqual(live.sell_qty(float(PEPE_HELD), held(PEPE_HELD)), PEPE_HELD)
        self.assertEqual(develop_qty(float(SHIB_HELD), None), SHIB_SENT)  # 4e-9 below it: dust
        self.assertEqual(live.sell_qty(float(SHIB_HELD), held(SHIB_HELD)), SHIB_HELD)
        self.assertEqual(live.sell_qty(float(SHIB_HELD), {'qty': SHIB_HELD}), SHIB_HELD)  # no qty_available: qty

    def test_a_sale_below_the_balance_is_the_rendering(self):
        for q in (float(PEPE_HELD) * 0.5, float(PEPE_HELD) * 0.999, 1234.5, 1e-09, 0.0):
            with self.subTest(q=q):
                self.assertEqual(live.sell_qty(q, held(PEPE_HELD)), develop_qty(q, None))
        small = held('0.344912803')  # below 2**23 units the double's rendering is the string itself
        self.assertEqual(live.sell_qty(0.344912803, small), '0.344912803')
        self.assertEqual(live.sell_qty(0.1, small), '0.1')

    def test_a_sale_never_exceeds_qty_available(self):
        locked = held(PEPE_HELD, LOCKED)
        self.assertEqual(live.sell_qty(float(PEPE_HELD), locked), LOCKED)  # the whole position: what is free
        self.assertEqual(live.sell_qty(45000000.25, locked), LOCKED)  # a trim above the free balance
        self.assertEqual(live.sell_qty(1000.25, locked), '1000.25')  # below it: the rendering
        self.assertEqual(live.sell_qty(2.0, {'qty': '2', 'qty_available': '3'}), '2')  # the smaller of the two

    def test_without_a_positive_balance_string_the_rendering_is_sent(self):
        q = float(PEPE_HELD)
        for position in (None, {}, {'qty': None}, {'qty': q}, {'qty': 'n/a'}, {'qty': 'NaN'}, {'qty': 'Infinity'},
                         {'qty': '0'}, {'qty': '-5'}, {'qty': PEPE_HELD, 'qty_available': '0'}):
            with self.subTest(position=position):
                self.assertEqual(live.sell_qty(q, position), PEPE_SENT)
        self.assertEqual(live.sell_qty(float('nan'), held('1')), 'nan')

    def test_the_string_is_trimmed_as_the_rendering_and_never_goes_through_a_float(self):
        cases = {'2.0': '2', '10': '10', '1E+1': '10', '0.30000000000000004': '0.3', '0.000000001': '0.000000001',
                 '0.0000000019': '0.000000001', '123456789012345.123456789': '123456789012345.123456789'}
        for text, sent in cases.items():
            with self.subTest(text):
                self.assertEqual(live.sell_qty(float(text), {'qty': text}), sent)
        self.assertNotEqual(develop_qty(123456789012345.123456789, None), '123456789012345.123456789')

    @BOUNDED
    @given(st.integers(0, 10**12), st.integers(0, 10**9 - 1), st.floats(0, 1), st.integers(0, 10**21))
    def test_no_sale_asks_for_more_than_the_balance_and_a_full_exit_is_the_balance(self, units, nanos, fraction, locked):
        qty = f'{units}.{nanos:09d}'
        free = f'{max(Decimal(qty) - Decimal(locked).scaleb(-9), Decimal(0)):f}'
        for position in ({'qty': qty, 'qty_available': qty}, {'qty': qty, 'qty_available': free}):
            cap, whole = min(Decimal(qty), Decimal(position['qty_available'])), float(qty)
            for q in (whole, whole * fraction):
                out, before = live.sell_qty(q, position), develop_qty(q, None)
                if cap <= 0:
                    self.assertEqual(out, before)  # nothing to send: refused either way
                    continue
                self.assertLessEqual(Decimal(out), cap)
                if q >= whole:
                    self.assertEqual(Decimal(out), cap)
                elif Decimal(before) <= cap:
                    self.assertEqual(out, before)


def bodies(api):
    return [json.loads(b) for b in api.sent]


class Session(unittest.TestCase):
    """The real ``_plan_crypto`` (tests.test_session_rejections.exit_session): only a sale at the balance changes."""

    def test_the_preview_shows_the_brokers_string_and_sends_nothing(self):
        api = Broker(refuse=True)
        plan, _ = exit_session(api, execute=False)
        self.assertEqual(api.sent, [])
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in plan['orders']],
                         [('PEPE/USD', 'sell', PEPE_HELD), ('SHIB/USD', 'sell', SHIB_HELD)])

    def test_a_trim_below_the_balance_and_a_buy_are_the_bodies_develop_sends(self):
        targets = {'PEPE/USD': 0.12, 'SHIB/USD': 0.5}  # PEPE sells half of its $240; SHIB buys $115 on its $385
        now, before = Broker(refuse=True), Broker(refuse=True)
        exit_session(now, targets=targets)
        exit_session(before, targets=targets, render=develop_qty)
        self.assertEqual(now.sent, before.sent)  # byte for byte
        pepe, shib = bodies(now)
        self.assertEqual((pepe['side'], pepe['qty']), ('sell', develop_qty(float(PEPE_HELD) * 0.5, None)))
        self.assertLess(Decimal(pepe['qty']), Decimal(PEPE_HELD))
        self.assertEqual(shib, {'symbol': 'SHIB/USD', 'side': 'buy', 'type': 'market', 'time_in_force': 'gtc',
                                'client_order_id': 'lab-2026-10-09-crypto-0010-SHIBUSD', 'notional': '115.00'})

    def test_a_sale_never_exceeds_what_is_available(self):
        rows = [held(PEPE_HELD, LOCKED), Broker.POSITIONS[1]]  # SHIB stays at its $385: no SHIB order
        for pepe_w, pepe in ((0.0, LOCKED), (0.06, LOCKED), (0.2, None)):  # all of it, 3/4 of it, 1/6 of it (10.2m)
            with self.subTest(pepe_w=pepe_w):
                targets = {'PEPE/USD': pepe_w, 'SHIB/USD': 0.385}
                now, before = Broker(refuse=True, positions=rows), Broker(refuse=True, positions=rows)
                report, _ = exit_session(now, targets=targets)
                old, _ = exit_session(before, targets=targets, render=develop_qty)
                self.assertEqual([(o['symbol'], o['side'], o['result']) for o in report['orders']], [('PEPE/USD', 'sell', 'accepted')])
                if pepe is None:  # the sale fits in what is free: develop's body, byte for byte
                    self.assertEqual(now.sent, before.sent)
                    self.assertLess(Decimal(bodies(now)[0]['qty']), Decimal(LOCKED))
                    continue
                self.assertEqual(bodies(now)[0]['qty'], pepe)
                self.assertEqual(old['orders'][0]['error'], 'HTTP 403: insufficient balance for PEPE (requested: '
                                                            f"{bodies(before)[0]['qty']}, available: {LOCKED})")
                self.assertEqual([{k: v for k, v in b.items() if k != 'qty'} for b in bodies(now)],
                                 [{k: v for k, v in b.items() if k != 'qty'} for b in bodies(before)])


class FenceLeg(unittest.TestCase):
    """The restore-fence exit leg: a latched kill's whole large-unit holding is sold at the broker's string."""

    def play(self, render):
        journal = FI.crypto_journal(None, float(PEPE_HELD))  # crypto-x was killed holding all of it
        broker = lambda positions, open_orders: StringAlpaca({'BTCUSD': (PEPE_HELD, '20.00')}, open_orders=open_orders)
        with patch.object(live, 'sell_qty', render or live.sell_qty):
            return FI.play(journal, [FI.CRYPTO_X, FI.CRYPTO_B], {'crypto-b': {'BTC/USD': 30.0}}, {}, FI.CRYPTO, True,
                           panel=FI.flat_crypto, targets=FI.pinned_usd, broker=broker)

    def test_the_exit_leg_sends_the_brokers_string(self):
        (orders, (report,), _), (old, (old_report,), _) = self.play(None), self.play(develop_qty)
        self.assertEqual(report['sleeves']['crypto-x']['skipped'], 'killed')
        self.assertEqual(FI.brief(old), [('BTC/USD', 'sell', PEPE_SENT)])  # develop: 3e-9 above the balance
        self.assertEqual(FI.brief(orders), [('BTC/USD', 'sell', PEPE_HELD)])
        self.assertEqual([{k: v for k, v in o.items() if k != 'qty'} for o in orders],
                         [{k: v for k, v in o.items() if k != 'qty'} for o in old])
        (row,), (old_row,) = FI.rows(report), FI.rows(old_report)
        self.assertEqual(row[6], {**old_row[6], 'qty': PEPE_HELD})
        self.assertEqual(row[:6], old_row[:6])


class Stop(unittest.TestCase):
    """The intraday stop sells the stopped sleeve's share; when that is the whole coin, at the broker's string."""

    def fire(self, notional, render):
        api = StringAlpaca({'PEPEUSD': (PEPE_HELD, '240.00')})
        api.trades = {'PEPE/USD': 3.0e-06}  # under the stop: 3.93e-06 - 2 x 1e-07
        journal = {'runs': [], 'sleeves': {'crypto-trend': {'notional': {'PEPE/USD': notional}, 'marks': {'PEPE/USD': 3.93e-06}}},
                   'exits': {'crypto-trend': {'PEPE/USD': {'entry_price': 3.93e-06, 'entry_date': '2026-10-01', 'entry_atr': 1e-07,
                                                           'running_high': 4.0e-06, 'atr': 1e-07, 'blocked': False}}}}
        with tempfile.TemporaryDirectory() as tmp, patch.object(live, 'STATE_DIR', Path(tmp)), \
                patch.object(live, 'sell_qty', render or live.sell_qty):
            fired = live.check_intraday_stops(api, journal, datetime(2026, 10, 10, 3, 0, tzinfo=timezone.utc), execute=True)
        return api.orders, fired

    def test_a_stop_on_the_whole_coin_sends_the_brokers_string_and_a_share_is_unchanged(self):
        (orders, fired), (old, _) = self.fire(240.0, None), self.fire(240.0, develop_qty)  # the sleeve's model > held
        self.assertEqual([o['qty'] for o in old], [PEPE_SENT])
        self.assertEqual([o['qty'] for o in orders], [PEPE_HELD])
        self.assertEqual([{k: v for k, v in o.items() if k != 'qty'} for o in orders],
                         [{k: v for k, v in o.items() if k != 'qty'} for o in old])
        self.assertEqual(fired[0]['qty'], float(PEPE_HELD))
        (orders, _), (old, _) = self.fire(120.0, None), self.fire(120.0, develop_qty)  # about half: the sleeve's share
        self.assertEqual(orders, old)
        self.assertLess(Decimal(orders[0]['qty']), Decimal(PEPE_HELD))


class Equities(unittest.TestCase):
    def test_equity_sessions_never_reach_sell_qty_and_send_what_develop_sends(self):
        names = [n for n in FI.UNFENCED if not n.startswith('crypto')]
        self.assertGreater(len(names), 20)
        with patch.object(live, 'sell_qty', side_effect=AssertionError('an equity order went through sell_qty')):
            for name in names:
                with self.subTest(name):
                    orders, _, _ = FI.run(name, fenced=False)
                    self.assertEqual(orders, FI.UNFENCED[name])
                    FI.run(name, fenced=True)  # the fenced equity paths never reach it either


if __name__ == '__main__':
    unittest.main()

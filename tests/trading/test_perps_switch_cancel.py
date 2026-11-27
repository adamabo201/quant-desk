"""The venue kill switch withdraws our resting quotes, held-back coins reserve their resting orders, and a reduce-only
rejection is withheld and logged as an error event the activity-errors alert pages on, never re-sent without it
(#3536, #3546); a full page of open orders still cancels the orders of ours it lists, then places nothing (#3546).

Same harness as ``tests/trading/test_perps_qa.py``: the real ccxt ``okx`` class against a fake HTTP session that replays
the recorded OKX demo replies; nothing reaches a venue."""
from __future__ import annotations

import inspect
import os
import unittest
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from lab.trading import perps
from tests.trading.test_perps import BOOKS, INSTRUMENTS, NOW
from tests.trading.test_perps_qa import SYN, _Okx, copy, positions

OURS = '2941500000001'  # the recorded resting sell of ours (1 BTC contract at 83,990); 2941500000002 is manual1's
REFUSED = 'okx {"code":"1","data":[{"sCode":"51205","sMsg":"Reduce-Only is not available"}]}'


class _Pending(_Okx):
    def setUp(self):
        super().setUp()
        self.http.pending = copy(SYN['orders_pending_ours'])

    def cancels(self):
        return [b.get('ordId') for p, b in self.http.posts() if p == '/api/v5/trade/cancel-order']

    def assert_cancel_only(self):
        self.assertEqual(self.cancels(), [OURS])  # ours only: the manual order is never touched
        self.assertEqual({p for p, _ in self.http.posts()}, {'/api/v5/trade/cancel-order'})  # no order, no leverage
        self.assertFalse(perps.orders_log('okx').exists())


class SwitchOffWithdrawsOurQuotes(_Pending):
    def test_switch_off_with_live_execute_cancels_our_resting_quote_and_sends_nothing_else(self):
        for env in ({'OKX_PERPS_TRADE': '0'}, {'KALSHI_PERPS_TRADE': '1'}):
            with self.subTest(**env):
                self.http.calls.clear()
                self.http.sent.clear()
                self.http.pending = copy(SYN['orders_pending_ours'])
                with patch.dict(os.environ, env):
                    out = self.run_cycle({'BTC-USD': 0.05})
                self.assertEqual((out['status'], out['mode']), ('ok', 'dry-run'))
                self.assert_cancel_only()
                self.assertEqual(out['cancels'], {'sent': 1, 'failed': {}})

    def test_a_failed_cancel_with_the_switch_off_is_reported(self):
        self.http.cancel_error = True
        with patch.dict(os.environ, {'OKX_PERPS_TRADE': '0'}):
            out = self.run_cycle({'BTC-USD': 0.05})
        self.assertIn('not cancelled', out['cancels']['failed']['BTC-USD'])
        self.assertEqual(self.http.posts()[0][0], '/api/v5/trade/cancel-order')
        self.assertFalse(perps.orders_log('okx').exists())

    def test_a_refused_account_config_still_withdraws_our_quotes(self):
        self.okx._config = None
        self.http.config = {'code': '0', 'msg': '', 'data': [{'acctLv': '2', 'posMode': 'long_short_mode'}]}
        out = self.run_cycle({'BTC-USD': 0.05})
        self.assertEqual(out['status'], 'refused')
        self.assert_cancel_only()

    def test_an_exposure_read_that_raises_comes_after_the_cancel(self):
        def boom(now):
            raise RuntimeError('Kalshi demo down')
        with self.assertRaises(RuntimeError):
            perps.cycle(execute=True, now=NOW, okx=self.okx, exposure_fn=boom, journal={'runs': [], 'sleeves': {}})
        self.assert_cancel_only()

    def test_execute_off_or_staging_sends_no_cancel(self):
        out = self.run_cycle({'BTC-USD': 0.05}, execute=False)
        self.assertEqual((out['mode'], self.http.posts()), ('dry-run', []))
        self.assertNotIn('cancels', out)
        with patch.dict(os.environ, {'STAGING': '1'}):
            out = self.run_cycle({'BTC-USD': 0.05})
        self.assertEqual((out['mode'], self.http.posts()), ('staging', []))

    def test_the_cycle_defaults_to_a_dry_run(self):
        self.assertIs(inspect.signature(perps.cycle).parameters['execute'].default, False)


class HeldBackCoinsReserveTheirRestingOrders(unittest.TestCase):
    BLOCKED = {'BTC-USD': 'stale order labx not cancelled (ExchangeError)'}
    MIRROR = {'ETH-USD': 5000 / 2693.005}  # the mirror wants the whole $5,000 budget in ETH

    def eth(self, **kw):
        rows = perps.plan({}, self.MIRROR, kw.pop('held', {}), INSTRUMENTS, BOOKS, 5000, blocked=self.BLOCKED, whole=False, **kw)
        return next(r for r in rows if r['product'] == 'ETH-USD')

    def test_a_flat_coin_with_a_resting_bid_reserves_it_before_any_increase(self):
        bid = 1.2 * 0.01 * 83977.2  # 1.2 contracts of 0.01 BTC: $1,008 that fills on top of whatever the plan sends
        free = self.eth()
        self.assertGreater(free['notional'] + bid, 5000)  # before the fix: ETH took the whole cap
        held_back = self.eth(resting={'BTC-USD': [('buy', 1.2, 83977.2)]})
        self.assertLessEqual(held_back['notional'] + bid, 5000 + 1e-6)
        self.assertGreater(held_back['notional'], 5000 - bid - 30)  # no more than one ETH lot below what fits

    def test_the_reserve_binds_the_hedge_too_like_the_held_position(self):
        rows = perps.plan({'ETH-USD': -5000 / 2693.005}, {}, {}, INSTRUMENTS, BOOKS, 5000, blocked=self.BLOCKED, whole=False,
                          resting={'BTC-USD': [('buy', 1.2, 83977.2)]})
        eth = next(r for r in rows if r['product'] == 'ETH-USD')
        self.assertLessEqual(eth['notional'] + 1.2 * 0.01 * 83977.2, 5000 + 1e-6)

    def test_a_resting_reduction_reserves_nothing_more(self):
        held = {'BTC-USD': -2.0}  # short 2 contracts with a buy of 2 resting: filled, it only closes the short
        self.assertEqual(self.eth(held=held, resting={'BTC-USD': [('buy', 2.0, 83977.2)]})['count'], self.eth(held=held)['count'])

    def test_a_resting_order_of_unknown_size_permits_only_reductions(self):
        row = self.eth(resting={'BTC-USD': [('buy', None, None)]})
        self.assertEqual(row['side'], 'hold')
        self.assertIn('resting order of unknown size', row['status'])


class CycleReservesWhatMayStillRest(_Pending):
    def resting_seen(self, **http):
        for k, v in http.items():
            setattr(self.http, k, v)
        with patch.object(perps, 'plan', wraps=perps.plan) as plan:
            self.run_cycle({'BTC-USD': 0.05})
        return plan.call_args.kwargs['resting']

    def test_a_failed_cancel_reserves_its_order(self):
        self.assertEqual(self.resting_seen(cancel_error=True), {'BTC-USD': [('sell', 1.0, 83990.0)]})

    def test_an_unconfirmed_cancel_reserves_the_order_still_listed(self):
        self.assertEqual(self.resting_seen(cancel_lag=True), {'BTC-USD': [('sell', 1.0, 83990.0)]})

    def test_an_unreadable_confirmation_reserves_every_order_a_cancel_was_sent_for(self):
        real = self.okx.resting_ours
        reads = iter([real, lambda: (_ for _ in ()).throw(RuntimeError('orders-pending down'))])
        with patch.object(self.okx, 'resting_ours', side_effect=lambda: next(reads)()):
            self.assertEqual(self.resting_seen(), {'BTC-USD': [('sell', 1.0, 83990.0)]})

    def test_an_order_whose_placement_is_unknown_reserves_its_size(self):
        self.http.pending = {'code': '0', 'msg': '', 'data': []}
        self.http.timeout_orders = True
        out = self.run_cycle({'BTC-USD': 0.05})
        self.assertTrue(out['trades'][0]['status'].startswith('state unknown'))
        self.assertEqual(self.resting_seen(), {'BTC-USD': [('sell', 5.0, 83977.3)]})


class ReduceOnlyRefused(_Okx):
    def refusing(self, sent):
        self.http.positions = positions(ETH=3)  # nothing wants ETH: a reduce-only sell of 3
        self.okx.place = lambda symbol, side, contracts, price, client_id, reduce_only=False: (
            sent.append(reduce_only), (_ for _ in ()).throw(Exception(REFUSED)))[1]

    def cycle_at(self, now, log):
        return perps.cycle(execute=True, now=now, okx=self.okx, exposure_fn=lambda now: ({}, set(), None),
                           journal={'runs': [], 'sleeves': {}}, log=log)

    def test_a_refused_reduce_only_order_is_withheld_and_logged_never_sent_without_it(self):
        sent, errors = [], []
        self.refusing(sent)
        log = lambda kind, text, **kw: errors.append(text) if kind == 'error' else None
        for _ in range(2):
            row = self.cycle_at(NOW, log)['trades'][0]
            self.assertTrue(row['reduce_only'])
            self.assertIn('reduce-only refused', row['status'])
            self.assertTrue(row['status'].startswith('error:'))
        self.assertEqual(sent, [True, True])  # before #3542: [True, False], the second one a plain (flip-capable) order
        self.assertEqual(len(errors), 1)      # one error event per REFUSED_RELOG, not one a minute
        self.assertIn('reduce-only', errors[0])

    def test_a_lasting_refusal_opens_the_activity_errors_alert(self):
        from ops.jobs import alerts
        sent, events = [], []
        self.refusing(sent)
        log = lambda kind, text, **kw: events.append({'id': str(len(events)), 'kind': kind, 'message': text,
                                                      'at': at.isoformat()})
        for minutes in range(0, 61):  # an hour of one-minute cycles, the venue refusing throughout
            at = NOW + timedelta(minutes=minutes)
            self.cycle_at(at, log)
        found = alerts.eval_activity(events, NOW + timedelta(minutes=61))
        # before the fix: one kind-"alert" event per episode, which no alert class reads, so no issue opened
        self.assertEqual(len(found.events), 3)
        self.assertTrue(all('reduce-only refused' in e['message'] for e in events if e['kind'] == 'error'))

    def test_an_accepted_reduce_only_order_ends_the_episode(self):
        sent, errors = [], []
        self.refusing(sent)
        log = lambda kind, text, **kw: errors.append(text) if kind == 'error' else None
        self.cycle_at(NOW, log)
        self.okx.place = lambda *a, **kw: SimpleNamespace(id='x1', filled_qty=0)
        self.cycle_at(NOW + timedelta(minutes=1), log)
        self.refusing(sent)
        self.cycle_at(NOW + timedelta(minutes=2), log)
        self.assertEqual(len(errors), 2)  # a new episode logs at once


class OpenOrdersFullPage(_Okx):
    def full_page(self):
        """100 open orders: ours (the recorded BTC sell) among 99 placed by hand."""
        page = copy(SYN['orders_pending_ours'])
        manual = next(o for o in page['data'] if not o['clOrdId'].startswith(perps.CLIENT_PREFIX))
        for i in range(100 - len(page['data'])):
            page['data'].append({**copy(manual), 'ordId': f'29415009{i:05d}', 'clOrdId': f'manual{i}x'})
        self.http.pending = page

    def cancels(self):
        return [b.get('ordId') for p, b in self.http.posts() if p == '/api/v5/trade/cancel-order']

    def test_a_full_page_of_open_orders_raises(self):
        self.venue.markets()
        with patch.object(self.venue.ex, 'fetch_open_orders', return_value=[{}] * 100):
            with self.assertRaises(ValueError):
                self.venue.open_orders()

    def test_a_full_page_cancels_the_orders_of_ours_it_lists_then_places_nothing(self):
        for env in ({'OKX_PERPS_TRADE': '0'}, {'OKX_PERPS_TRADE': '1'}):
            with self.subTest(**env):
                self.http.calls.clear()
                self.http.sent.clear()
                self.full_page()
                with patch.dict(os.environ, env), self.assertRaises(ValueError) as raised:  # lab.venues.PageFull
                    self.run_cycle({'BTC-USD': 0.05})
                # before the fix: the ValueError ended the cycle before any cancel, so the switch-off withdrew nothing
                self.assertEqual(self.cancels(), [OURS])
                self.assertEqual({p for p, _ in self.http.posts()}, {'/api/v5/trade/cancel-order'})  # no order, no leverage
                self.assertFalse(perps.orders_log('okx').exists())
                self.assertIn('1 of ours cancelled', str(raised.exception))


if __name__ == '__main__':
    unittest.main()

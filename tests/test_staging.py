"""STAGING=1 (lab/trading/safety.py) refuses every order and transfer path, with every trade switch on and credentials set.

Two layers are proven: each entry point returns a labelled ``skipped: staging`` result without touching its client,
and each client that writes to an account raises ``StagingBlocked`` before a request is built.
"""
import json
import os
import sqlite3
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from lab import venues
from lab.trading import live, perps, probe, safety
from lab.predmarkets import kalshi_perps, kalshi_trader
from lab.predmarkets.kalshi_account import Kalshi
from lab.venues import OrderRequest

NOW = datetime(2026, 9, 28, 14, 0, tzinfo=timezone.utc)  # a Monday, inside US hours

# Every switch that would let a path trade, on; plus fake credentials, so no path stops at "not configured".
ALL_ON = {'STAGING': '1', 'LAB_LIVE_EXECUTE': '1', 'KALSHI_DEMO_TRADING': '1', 'OKX_PERPS_TRADE': '1',
          'BYBIT_PERPS_TRADE': '1', 'KALSHI_PERPS_TRADE': '1', 'LAB_PROBES': '1', 'LAB_BACKUP': '1',
          'KALSHI_HEDGE': '1', 'PERPS_MIRROR': '1', 'ALPACA_STRATEGY_KEY': 'PKTESTSTAGING', 'ALPACA_STRATEGY_SECRET': 'x',
          'KALSHI_DEMO_CREDENTIALS_JSON': json.dumps({'apiKeyId': 'test', 'privateKeyPem': ''})}


def refuse_network(*a, **k):
    raise AssertionError('a request left the process under STAGING=1')


def kalshi_client(env='demo'):
    """A Kalshi client without keys (the staging guard sits before signing, so none are needed)."""
    k = Kalshi.__new__(Kalshi)
    k.env, k.base, k.key_id, k._key = env, 'https://demo-api.kalshi.co', 'test', None
    k.retries = k.recovered = 0
    k.slept = 0.0
    return k


class StagingOn(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, ALL_ON)
        self.env.start()
        self.net = patch('urllib.request.urlopen', side_effect=refuse_network)
        self.net.start()

    def tearDown(self):
        self.net.stop()
        self.env.stop()

    def assertSkipped(self, result, path):
        self.assertEqual(result['skipped'], 'staging', result)
        self.assertEqual(result['status'], 'skipped')
        self.assertEqual(result['reason'], 'skipped: staging')
        self.assertEqual(result['path'], path)

    def assertSkippedList(self, rows, path):
        self.assertEqual(list(rows), [])
        self.assertEqual(rows.skipped, 'staging')
        self.assertEqual(rows.path, path)

    def test_the_switch_reads_truthy_values_and_names_the_env(self):
        self.assertTrue(safety.staging())
        self.assertEqual(safety.env(), 'staging')
        for value in ('true', 'YES', ' on '):
            with patch.dict(os.environ, {'STAGING': value}):
                self.assertTrue(safety.staging(), value)
        for value in ('', '0', 'false'):
            with patch.dict(os.environ, {'STAGING': value, 'DESK_ENV': ''}):
                self.assertFalse(safety.staging(), value)
                self.assertEqual(safety.env(), 'production')

    # ---------------------------------------------------------------- entry points
    def test_strategy_trader_run_is_skipped(self):
        with patch.object(live, 'Alpaca', side_effect=AssertionError('the trader built a client')):
            self.assertSkipped(live.run(), 'live.run')
            self.assertSkipped(live.run(execute=True, session='open', now=NOW), 'live.run')
            self.assertSkipped(live.run(execute=True, session='crypto', now=NOW), 'live.run')

    def test_ai_ideas_sleeve_books_nothing(self):
        api, journal = MagicMock(), {'sleeves': {}}
        self.assertSkipped(live.refresh_ai_sleeve(api, journal, 100_000, NOW), 'live.refresh_ai_sleeve')
        self.assertEqual(api.mock_calls, [])
        self.assertEqual(journal, {'sleeves': {}})  # no idea booked into a target

    def test_kalshi_demo_orders_cancels_exits_and_transfers_are_skipped(self):
        con, k, public = sqlite3.connect(':memory:'), MagicMock(), MagicMock()
        signal = {'id': 1, 'scanner': 'ai_forecast', 'ticker': 'KXTEST-1', 'created_at': NOW.isoformat()}
        self.assertSkippedList(kalshi_trader.place(con, k, [signal], {}, public, NOW), 'kalshi_trader.place')
        self.assertSkippedList(kalshi_trader.withdraw(con, k, {}, NOW), 'kalshi_trader.withdraw')
        self.assertSkippedList(kalshi_trader.manage(con, k, NOW), 'kalshi_trader.manage')
        self.assertSkippedList(kalshi_trader.exits(con, k, public, NOW), 'kalshi_trader.exits')
        shards = kalshi_trader.rebalance_shards(con, k, {0: 500.0, 2: 0.0}, 500.0, [2], NOW)
        self.assertSkipped(shards, 'kalshi_trader.rebalance_shards')
        self.assertEqual(shards['transfers'], [])
        self.assertEqual(k.mock_calls, [])
        self.assertEqual(public.mock_calls, [])

    def test_the_scan_cycle_gets_no_demo_client(self):
        from lab.scanners import engine as scanners
        with patch('lab.predmarkets.kalshi_account.Kalshi', side_effect=AssertionError('built a demo client')):
            self.assertIsNone(scanners._demo_client())

    def test_perps_cycle_is_skipped_for_every_venue(self):
        client = MagicMock(id='okx')
        self.assertSkipped(perps.cycle(execute=True, now=NOW, okx=client), 'perps.cycle')
        self.assertEqual(client.mock_calls, [])
        with patch.object(perps, 'client', side_effect=AssertionError('built a perps client')):
            for venue in ('okx', 'bybit'):
                out = perps.cycle(execute=True, now=NOW, venue=venue)
                self.assertSkipped(out, 'perps.cycle')
                self.assertEqual((out['venue'], out['trades']), (venue, []))

    def test_kalshi_demo_perps_hedge_and_unwind_are_skipped(self):
        with patch.object(kalshi_perps, 'Perps', side_effect=AssertionError('built a perps client')), \
                patch.object(kalshi_perps, 'Kalshi', side_effect=AssertionError('built a Kalshi client')):
            self.assertSkipped(kalshi_perps.hedge_cycle(execute=True, now=NOW), 'kalshi_perps.hedge_cycle')
            self.assertSkipped(kalshi_perps.unwind_cycle(execute=True), 'kalshi_perps.unwind_cycle')
        p = MagicMock()
        self.assertEqual(kalshi_perps.unwind_cycle(execute=True, perps=p)['trades'], [])
        self.assertEqual(p.mock_calls, [])

    def test_probes_are_skipped(self):
        with patch.object(probe, 'Alpaca', side_effect=AssertionError('built a client')), \
                patch.object(probe, 'record', side_effect=AssertionError('recorded a probe')):
            self.assertSkippedList(probe.run_due(NOW), 'probe.run_due')
            self.assertSkipped(probe.round_trip('equity', 'SPY', qty=1), 'probe.round_trip')
            self.assertSkipped(probe.round_trip('crypto', 'BTC/USD', notional=100), 'probe.round_trip')
            self.assertSkipped(probe.kalshi_round_trip(), 'probe.kalshi_round_trip')

    def test_the_backup_is_off(self):
        from lab.core import backup
        self.assertFalse(backup.enabled())

    # ---------------------------------------------------------------- the wire
    def test_alpaca_writes_raise_before_a_request(self):
        api = live.Alpaca('PKTESTSTAGING', 'x')
        with self.assertRaises(safety.StagingBlocked) as e:
            api.order({'symbol': 'SPY', 'side': 'buy', 'type': 'market', 'qty': '1', 'time_in_force': 'day'})
        self.assertIn('skipped: staging', str(e.exception))
        with self.assertRaises(safety.StagingBlocked):
            api.cancel('some-order')
        self.assertNotIsInstance(e.exception, OSError)  # never mistaken for a lost response (lookup, retry)

    def test_alpaca_reads_still_work(self):
        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, *a):
                return b'{"equity": "1"}'

        with patch('urllib.request.urlopen', return_value=Response()):
            self.assertEqual(live.Alpaca('PKTESTSTAGING', 'x').get('/v2/account'), {'equity': '1'})

    def test_kalshi_orders_cancels_and_transfers_raise_before_signing(self):
        k = kalshi_client()
        for call in (lambda: k.order('KXTEST-1', 'bid', 0.4, 1, 0, client_order_id='lab-x'),
                     lambda: k.cancel('order-1', 0, 'KXTEST-1'),
                     lambda: k.transfer(20, 0, 2),
                     lambda: k._send('POST', '/portfolio/events/orders', {})):
            with self.assertRaises(safety.StagingBlocked):
                call()

    def test_kalshi_demo_perps_orders_raise(self):
        p = kalshi_perps.Perps.__new__(kalshi_perps.Perps)
        p.k = kalshi_client()
        with self.assertRaises(safety.StagingBlocked):
            p.order('KXBTCPERP1', 'bid', 60000.0, 1)
        with self.assertRaises(safety.StagingBlocked):
            p.cancel('order-1')

    def test_every_venue_adapter_order_method_raises(self):
        from lab.venues.alpaca import AlpacaVenue
        from lab.venues.ccxt_venue import CcxtVenue
        from lab.venues.kalshi import KalshiPerpsVenue, KalshiVenue
        with self.assertRaises(safety.StagingBlocked):
            venues.refuse_live('demo', 'place')  # the guard every adapter's place/cancel/set_leverage calls first
        req = OrderRequest('SPY', 'buy', 'lab-staging-test', qty=1, type='limit', limit_price=1.0)
        alpaca, kalshi = AlpacaVenue('paper', api=MagicMock()), KalshiVenue('demo', client=MagicMock(), public=MagicMock())
        kperps = KalshiPerpsVenue('demo', perps=MagicMock())
        for adapter in (alpaca, kalshi, kperps):
            with self.assertRaises(safety.StagingBlocked):
                adapter.place(req)
            with self.assertRaises(safety.StagingBlocked):
                adapter.cancel('order-1', 'SPY')
        for adapter, client in ((alpaca, alpaca.api), (kalshi, kalshi.k), (kperps, kperps.perps)):
            self.assertEqual([c for c in client.mock_calls if c[0] != '__bool__'], [], adapter.id)  # `api or ...` asks bool()
        # OKX/Bybit (ccxt): place, cancel and set_leverage all pass _trading_client first.
        fake = SimpleNamespace(env='demo', id='okx', private=True, ex=MagicMock())
        with self.assertRaises(safety.StagingBlocked):
            CcxtVenue._trading_client(fake, 'place')
        self.assertEqual(fake.ex.mock_calls, [])


class StagingOff(unittest.TestCase):
    """Without STAGING the switch changes nothing: production keeps its paths (the suites cover their behaviour)."""

    def test_off_by_default(self):
        with patch.dict(os.environ, {'STAGING': '', 'DESK_ENV': ''}):
            self.assertFalse(safety.staging())
            self.assertEqual(safety.env(), 'production')
            safety.guard('anything')  # does not raise
            venues.refuse_live('demo', 'place')  # a test env still may trade
        with patch.dict(os.environ, {'STAGING': '', 'DESK_ENV': 'dev'}):
            self.assertEqual(safety.env(), 'dev')


if __name__ == '__main__':
    unittest.main()

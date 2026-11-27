import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from lab.trading import probe
from lab.predmarkets.kalshi_account import fee


class Fees(unittest.TestCase):
    def test_matches_kalshi_reported_fills(self):
        # Real demo fills on 2026-09-25 / 2026-09-20.
        self.assertEqual(fee(0.46, 40), 0.6956)
        self.assertEqual(fee(0.41, 1, 0.5), 0.0085)
        self.assertEqual(fee(0.69, 1), 0.0150)
        self.assertEqual(fee(0.68, 1), 0.0153)


class LastError(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = patch.object(probe, 'STATE_DIR', Path(self.tmp.name))
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def put(self, *rows):
        (Path(self.tmp.name) / 'probes.jsonl').write_text('\n'.join(json.dumps(r) for r in rows) + '\n')

    @staticmethod
    def ago(days):
        return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

    def test_a_recent_error_shows_with_its_time(self):
        at = self.ago(1)
        self.put({'kind': 'bybit_spot', 'status': 'error', 'error': 'boom', 'at': at})
        e = probe.summary()['last_error']
        self.assertEqual((e['error'], e['at']), ('boom', at))

    def test_an_error_older_than_seven_days_is_hidden(self):
        self.put({'kind': 'bybit_spot', 'status': 'error', 'error': "'bool' object is not callable", 'at': self.ago(8)})
        self.assertIsNone(probe.summary()['last_error'])

    def test_a_newer_ok_row_of_the_same_kind_clears_the_error(self):
        ok = {'kind': 'bybit_spot', 'status': 'ok', 'at': self.ago(1), 'actual_cost_bps_round_trip': 1.0,
              'entry': {'slippage_vs_mid_bps': 1, 'latency_ms': 5}, 'exit': {'slippage_vs_mid_bps': 1, 'latency_ms': 5}}
        self.put({'kind': 'bybit_spot', 'status': 'error', 'error': 'old', 'at': self.ago(3)}, ok)
        self.assertIsNone(probe.summary()['last_error'])

    def test_an_ok_row_of_another_kind_does_not_clear_it(self):
        ok = {'kind': 'equity', 'status': 'ok', 'at': self.ago(1), 'actual_cost_bps_round_trip': 1.0,
              'entry': {'slippage_vs_mid_bps': 1, 'latency_ms': 5}, 'exit': {'slippage_vs_mid_bps': 1, 'latency_ms': 5}}
        self.put({'kind': 'bybit_spot', 'status': 'error', 'error': 'still', 'at': self.ago(3)}, ok)
        self.assertEqual(probe.summary()['last_error']['error'], 'still')


class Schedule(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = patch.object(probe, 'STATE_DIR', Path(self.tmp.name))
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def ny(self, day, hh, mm):  # September: New York is UTC-4
        return datetime(2026, 9, day, hh + 4, mm, tzinfo=timezone.utc)

    def test_each_probe_runs_once_per_day_after_its_time(self):
        calls = []
        with patch.object(probe, 'round_trip', side_effect=lambda kind, *a, **k: calls.append(kind) or {'kind': kind, 'status': 'ok'}), \
                patch.object(probe, 'venue_round_trip', side_effect=lambda kind, **k: calls.append(kind) or {'kind': kind, 'status': 'ok'}), \
                patch.object(probe, 'kalshi_round_trip', side_effect=lambda: calls.append('kalshi') or {'status': 'ok'}):
            probe.run_due(self.ny(25, 7, 59))
            self.assertEqual(calls, [])
            probe.run_due(self.ny(25, 12, 0))
            probe.run_due(self.ny(25, 12, 1))
        self.assertEqual(sorted(calls), ['bybit_spot', 'crypto', 'equity', 'kalshi'])

    def test_errors_are_recorded_not_retried_and_weekends_skip_equity(self):
        with patch.object(probe, 'round_trip', side_effect=RuntimeError('boom')), \
                patch.object(probe, 'venue_round_trip', side_effect=RuntimeError('boom')), \
                patch.object(probe, 'kalshi_round_trip', side_effect=RuntimeError('boom')):
            first = probe.run_due(self.ny(26, 12, 0))   # Saturday
            again = probe.run_due(self.ny(26, 12, 5))
        self.assertEqual(sorted(r['kind'] for r in first), ['bybit_spot', 'crypto', 'kalshi'])
        self.assertTrue(all(r['status'] == 'error' for r in first))
        self.assertEqual(again, [])
        self.assertEqual(probe.summary(self.ny(26, 13, 0))['last_error']['error'], 'RuntimeError: boom')

    def test_disabled_by_env(self):
        with patch.dict(os.environ, {'LAB_PROBES': '0'}):
            self.assertEqual(probe.run_due(self.ny(25, 12, 0)), [])

    def test_a_restore_fence_stops_the_alpaca_probes_before_any_broker_call(self):
        # #373: a probe's buy is a new entry on the strategy account, so it waits like the trader's; the Kalshi demo
        # probe is on another account and runs. The skip is recorded, so the day's probe does not retry every minute.
        class NoBroker:
            configured = True

            def __getattr__(self, name):
                raise AssertionError(f'the broker was called: {name}')

        fence = Path(self.tmp.name) / 'restore-fence.json'
        fence.write_text(json.dumps({'schema': 'restore-fence/v1', 'status': 'restored', 'fenced_at': '2026-09-24T12:00:00+00:00',
                                     'backup': {'key': 'volume/2026-09-23.tar.gz', 'created_at': '2026-09-23T06:30:00+00:00'}}))
        with patch.object(probe, 'Alpaca', return_value=NoBroker()) as alpaca, \
                patch.object(probe, 'venue_round_trip', return_value={'status': 'ok'}), \
                patch.object(probe, 'kalshi_round_trip', return_value={'status': 'ok'}):
            first = probe.run_due(self.ny(25, 12, 0))
            again = probe.run_due(self.ny(25, 12, 5))
            fence.write_text('{not json')  # an unreadable marker fences too (the manual command, same check)
            manual = probe.round_trip('equity', 'SPY', qty=1)
        self.assertEqual({r['kind']: r['status'] for r in first},  # the demo spot probe is not on the strategy account
                         {'crypto': 'skipped_restore_fence', 'equity': 'skipped_restore_fence', 'kalshi': 'ok', 'bybit_spot': 'ok'})
        self.assertIn('restored from volume/2026-09-23.tar.gz', next(r for r in first if r['kind'] == 'crypto')['reason'])
        self.assertEqual(again, [])
        self.assertEqual((manual['status'], manual['reason']), ('skipped_restore_fence', 'restore fence marker is not JSON (JSONDecodeError)'))
        alpaca.assert_not_called()
        fence.unlink()  # no fence: the probes run again the next day
        with patch.object(probe, 'round_trip', return_value={'status': 'ok'}) as trip, \
                patch.object(probe, 'venue_round_trip', return_value={'status': 'ok'}), \
                patch.object(probe, 'kalshi_round_trip', return_value={'status': 'ok'}):
            probe.run_due(self.ny(28, 12, 0))
        self.assertEqual(sorted(c.args[0] for c in trip.call_args_list), ['crypto', 'equity'])


class FakeSpotVenue:
    """A Bybit-demo-shaped spot venue: market orders fill at the touch, a buy's fee (10 bp) comes out of the coins, a
    sell's out of USDT; ``place`` records every request."""
    def __init__(self, bid=99_990.0, ask=100_010.0, configured=True, fill=True, free=None):
        self.bid, self.ask, self._configured, self.fill, self.orders, self._fills = bid, ask, configured, fill, [], []
        self.free, self.cancelled = free, []  # free: the coin balance the venue reports as sellable (None: not reported)

    def free_balance(self, coin):
        return self.free

    def cancel(self, order_id, symbol=None):
        self.cancelled.append((order_id, symbol))

    @property
    def configured(self):  # a property, as on lab.venues.ccxt_venue (calling it is the 2026-10-24 production crash)
        return self._configured

    def client_id(self, seed=None):
        return seed

    def quote(self, symbol):
        from lab.venues import Quote
        return Quote(symbol, bid=self.bid, ask=self.ask, last=self.ask, ts='2026-10-24T12:00:00Z')

    def place(self, req):
        from lab.venues import Fill, Order
        self.orders.append(req)
        price = self.ask if req.side == 'buy' else self.bid
        if not self.fill:
            return Order(f'o{len(self.orders)}', req.client_id, req.symbol, req.side, 'canceled', qty=req.qty, ts='t')
        fee = (req.qty * 0.001, 'BTC') if req.side == 'buy' else (req.qty * price * 0.001, 'USDT')
        self._fills.append(Fill(f'f{len(self.orders)}', f'o{len(self.orders)}', req.symbol, req.side, req.qty, price,
                                fee=fee[0], fee_currency=fee[1], ts='t', taker=True, client_id=req.client_id))
        return Order(f'o{len(self.orders)}', req.client_id, req.symbol, req.side, 'filled', qty=req.qty, filled_qty=req.qty,
                     avg_price=price, ts='t')

    def order_by_client_id(self, client_id, symbol=None):
        raise AssertionError('a filled order is never looked up again')

    def fills(self, symbol=None, limit=50):
        return list(self._fills)

    def fee_model(self, symbol=None):
        from datetime import date
        from lab.venues import FeeModel
        return FeeModel('bybit', date(2026, 9, 25), 10.0, 10.0)


class VenueRoundTrip(unittest.TestCase):
    """ADR 0010: the Bybit demo spot probe, the same arithmetic as the Alpaca crypto probe on the venue's own fills."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch.object(probe, 'STATE_DIR', Path(self.tmp.name)).start()
        patch.object(probe.time, 'sleep', lambda s: None).start()
        patch.dict(os.environ, {'BYBIT_SPOT_TRADE': '1'}).start()  # the venue's spot switch on: the probe may trade
        self.addCleanup(patch.stopall)

    def trip(self, venue):
        from lab import venues
        with patch.object(venues, 'get', return_value=venue) as get:
            out = probe.venue_round_trip('bybit_spot', notional=100.0)
        get.assert_called_once_with('bybit', kind='spot')
        return out

    def test_costs_come_from_the_venues_fills_and_compare_with_the_model(self):
        v = FakeSpotVenue()
        out = self.trip(v)
        buy, sell = v.orders
        self.assertEqual((buy.symbol, buy.side, buy.type, buy.client_id.endswith('-buy')), ('BTC/USDT', 'buy', 'market', True))
        self.assertAlmostEqual(buy.qty, 100.0 / 100_010.0)
        self.assertAlmostEqual(sell.qty, buy.qty * 0.999)  # what the buy left after its fee in coins
        self.assertEqual((out['kind'], out['venue'], out['symbol'], out['status']), ('bybit_spot', 'bybit', 'BTC/USDT', 'ok'))
        self.assertAlmostEqual(out['notional'], 100.0)
        self.assertAlmostEqual(out['fee_bps_buy'], 10.0)
        self.assertAlmostEqual(out['fee_bps_sell'], 10.0)
        self.assertAlmostEqual(out['fee_in_kind_qty'], buy.qty * 0.001)
        received = sell.qty * 99_990.0 * 0.999
        self.assertAlmostEqual(out['cash_pnl'], received - 100.0)
        self.assertAlmostEqual(out['actual_cost_bps_round_trip'], (100.0 - received) / 100.0 * 1e4)
        self.assertEqual((out['model_cost_bps_round_trip'], out['venue_fee_bps_round_trip']), (60.0, 20.0))
        self.assertAlmostEqual(out['entry']['slippage_vs_mid_bps'], 1.0, places=6)  # the ask is 1 bp over the mid
        self.assertAlmostEqual(out['exit']['slippage_vs_mid_bps'], 1.0, places=6)
        self.assertEqual((out['entry']['fee_currency'], out['exit']['fee_currency'], out['entry']['fills']), ('BTC', 'USDT', 1))
        probe.record(out)
        s = probe.summary()['bybit_spot']
        self.assertEqual((s['probes'], s['model_cost_bps'], s['last']['venue']), (1, 60.0, 'bybit'))
        self.assertAlmostEqual(s['avg_actual_cost_bps'], out['actual_cost_bps_round_trip'])
        self.assertEqual(probe.summary()['schedule_ny']['bybit_spot'], '08:15')

    def test_the_size_is_capped_and_the_sell_never_exceeds_the_free_balance(self):
        from lab import venues
        v = FakeSpotVenue(free=0.0005)  # the buy's fee record is late: the venue releases fewer coins than the buy left
        with patch.object(venues, 'get', return_value=v):
            out = probe.venue_round_trip('bybit_spot', notional=5_000.0)  # the CLI asked for more: the cap holds
        buy, sell = v.orders
        self.assertAlmostEqual(buy.qty, 100.0 / 100_010.0)
        self.assertAlmostEqual(out['notional'], 100.0)
        self.assertEqual(sell.qty, 0.0005)
        self.assertEqual(out['sell_qty'], 0.0005)
        self.assertAlmostEqual(out['position_left_qty'], buy.qty * 0.999 - 0.0005)

    def test_a_leg_that_times_out_is_cancelled(self):
        from lab.venues import Order

        class Slow(FakeSpotVenue):
            def place(self, req):
                self.orders.append(req)
                return Order('o-slow', req.client_id, req.symbol, req.side, 'open', qty=req.qty, ts='t')

            def order_by_client_id(self, client_id, symbol=None):
                status = 'canceled' if self.cancelled else 'open'
                return Order('o-slow', client_id, symbol, 'buy', status, qty=0.001, ts='t')

        v = Slow()
        leg = probe._venue_leg(v, 'BTC/USDT', 'buy', 0.001, 'probe-x-buy', timeout=0)
        self.assertEqual((v.cancelled, leg['status'], leg['cancelled'], leg['filled_qty']), ([('o-slow', 'BTC/USDT')], 'canceled', True, 0.0))

    def test_an_unfilled_entry_sells_nothing(self):
        v = FakeSpotVenue(fill=False)
        out = self.trip(v)
        self.assertEqual((out['status'], len(v.orders)), ('entry_not_filled', 1))

    def test_missing_keys_and_staging_send_nothing(self):
        v = FakeSpotVenue(configured=False)
        out = self.trip(v)
        self.assertEqual((out['status'], v.orders), ('skipped_not_configured', []))
        self.assertIn('BYBIT_DEMO_KEY', out['reason'])
        with patch.dict(os.environ, {'STAGING': '1'}):
            self.assertEqual(probe.venue_round_trip('bybit_spot')['status'], 'skipped')


class VenueTradeSwitch(unittest.TestCase):
    """Owner pause of Bybit (2026-11-18): the bybit_spot probe trades only while BYBIT_SPOT_TRADE=1, the switch the
    crypto session's VenueBroker obeys; off, the scheduled probe records one skip a day and the CLI refuses."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch.object(probe, 'STATE_DIR', Path(self.tmp.name)).start()
        patch.object(probe.time, 'sleep', lambda s: None).start()
        self.addCleanup(patch.stopall)
        self.venue = FakeSpotVenue()
        from lab import venues
        self.get = patch.object(venues, 'get', return_value=self.venue).start()

    def run_bybit_due(self, env):
        # 2026-11-18 08:20 New York (UTC-5); every other probe already ran today, so only bybit_spot is due
        now = datetime(2026, 11, 18, 13, 20, tzinfo=timezone.utc)
        probe.record({'kind': 'crypto', 'day': '2026-11-18', 'status': 'skipped_restore_fence', 'at': now.isoformat()})
        with patch.dict(os.environ, {'LAB_PROBES': '1', **env}):
            if 'BYBIT_SPOT_TRADE' not in env:
                os.environ.pop('BYBIT_SPOT_TRADE', None)
            return probe.run_due(now), probe.run_due(now + timedelta(minutes=1))

    def test_switch_unset_or_off_sends_no_order_and_records_one_skip_a_day(self):
        for env in ({}, {'BYBIT_SPOT_TRADE': '0'}):
            with self.subTest(env=env):
                (Path(self.tmp.name) / 'probes.jsonl').unlink(missing_ok=True)
                with patch.object(self.venue, 'place', side_effect=AssertionError('a Bybit order was sent')) as place:
                    first, again = self.run_bybit_due(env)
                place.assert_not_called()
                self.get.assert_not_called()  # the venue is not even built
                self.assertEqual([(r['kind'], r['status']) for r in first], [('bybit_spot', 'skipped_trade_switch_off')])
                self.assertIn('BYBIT_SPOT_TRADE is not 1', first[0]['reason'])
                self.assertEqual(again, [])  # recorded for the day: not retried every minute
                s = probe.summary()
                self.assertEqual((s['bybit_spot'], s['last_error']), ({'probes': 0}, None))

    def test_the_manual_cli_refuses_the_same_way(self):
        with patch.dict(os.environ, {'BYBIT_SPOT_TRADE': '0'}), patch('builtins.print') as out:
            probe.main(['bybit'])
        printed = json.loads(out.call_args.args[0])
        self.assertEqual((printed['status'], self.venue.orders), ('skipped_trade_switch_off', []))
        self.get.assert_not_called()

    def test_switch_on_runs_as_before(self):
        first, again = self.run_bybit_due({'BYBIT_SPOT_TRADE': '1'})
        self.assertEqual([(r['kind'], r['status']) for r in first], [('bybit_spot', 'ok')])
        self.assertEqual([o.side for o in self.venue.orders], ['buy', 'sell'])
        self.assertEqual(again, [])


if __name__ == '__main__':
    unittest.main()

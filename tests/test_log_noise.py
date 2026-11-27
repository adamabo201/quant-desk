"""#1648 B3/B4: a transient ccxt read error is retried with backoff (#2220: the implicit API's raw GETs too, never a
POST); an identical withheld order is one activity line with a count."""
import unittest
from unittest.mock import patch

from lab.trading import live
from lab.core import activity
from lab.venues import ccxt_venue
from lab.venues.ccxt_venue import retry_reads


class RateLimitExceeded(Exception):
    pass


class BadSymbol(Exception):
    pass


class FakeEx:
    def __init__(self, errors):
        self.errors, self.calls = list(errors), 0

    def fetch_balance(self):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return {'total': {'USDT': 1}}

    def create_order(self):
        self.calls += 1
        raise RateLimitExceeded('403')


class VenueReadCounts(unittest.TestCase):
    """#2261: each read attempt is timed into lab.venues.stats under the exchange id (``basis: request``); a recorder
    that raises never changes a read's result, its retries or its error."""

    def setUp(self):
        from lab.venues import stats as venue_stats
        self.vs = venue_stats
        for target in (venue_stats.SAMPLES, venue_stats.BASIS):
            p = patch.dict(target, clear=True)
            p.start()
            self.addCleanup(p.stop)

    def fake(self, errors):
        ex = FakeEx(errors)
        ex.id = 'bybit'
        return retry_reads(ex)

    def test_every_attempt_is_counted_with_its_error_class(self):
        ex = self.fake([RateLimitExceeded('bybit 403'), TimeoutError('timed out')])
        with patch.object(ccxt_venue.time, 'sleep'):
            ex.fetch_balance()
        row = self.vs.snapshot()['bybit']
        self.assertEqual((row['requests_1h'], row['errors_1h'], row['timeouts_1h'], row['basis']), (3, 2, 1, 'request'))
        self.assertEqual(row['last_error_class'], 'TimeoutError')

    def test_a_raising_recorder_never_changes_the_read(self):
        with patch.object(self.vs, 'note', side_effect=RuntimeError('recorder broke')),                 patch.object(ccxt_venue.time, 'sleep') as sleep:
            ex = self.fake([RateLimitExceeded('x')])
            self.assertEqual(ex.fetch_balance(), {'total': {'USDT': 1}})
            self.assertEqual((ex.calls, sleep.call_count), (2, 1))
            ex = self.fake([BadSymbol('x')])
            with self.assertRaises(BadSymbol):
                ex.fetch_balance()
            self.assertEqual(ex.calls, 1)

    def test_job_run_samples_stop_once_the_wire_records_requests(self):
        self.vs.note('bybit', 1.0, basis='job')
        with patch.object(ccxt_venue.time, 'sleep'):
            self.fake([]).fetch_balance()
        self.vs.note('bybit', 9.0, 'TimeoutError', basis='job')  # the venue job's run: its requests are already counted
        row = self.vs.snapshot()['bybit']
        self.assertEqual((row['requests_1h'], row['timeouts_1h'], row['basis']), (2, 0, 'request'))


class TransientReads(unittest.TestCase):
    def test_rate_limit_is_retried_with_backoff_then_succeeds(self):
        ex = retry_reads(FakeEx([RateLimitExceeded('bybit 403'), RateLimitExceeded('bybit 403')]))
        with patch.object(ccxt_venue.time, 'sleep') as sleep:
            self.assertEqual(ex.fetch_balance(), {'total': {'USDT': 1}})
        self.assertEqual((ex.calls, [c.args[0] for c in sleep.call_args_list]), (3, [1.0, 2.0]))

    def test_gives_up_after_the_attempts_and_raises_the_error(self):
        ex = retry_reads(FakeEx([RateLimitExceeded('x')] * 5))
        with patch.object(ccxt_venue.time, 'sleep'), self.assertRaises(RateLimitExceeded):
            ex.fetch_balance()
        self.assertEqual(ex.calls, 3)

    def test_a_refusal_is_not_retried_and_orders_are_never_wrapped(self):
        ex = retry_reads(FakeEx([BadSymbol('x')]))
        with patch.object(ccxt_venue.time, 'sleep') as sleep, self.assertRaises(BadSymbol):
            ex.fetch_balance()
        self.assertEqual((ex.calls, sleep.call_count), (1, 0))
        with patch.object(ccxt_venue.time, 'sleep') as sleep, self.assertRaises(RateLimitExceeded):
            ex.create_order()
        self.assertEqual((ex.calls, sleep.call_count), (2, 0))


class FakeOkx:
    """The OKX account reads go through ccxt's implicit API (raw GETs), not ``fetch_*`` (lab.trading.perps, lab.venues)."""

    def __init__(self, errors):
        self.errors, self.calls = list(errors), 0

    def _answer(self, data):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return {'code': '0', 'data': data}

    def private_get_account_config(self, params=None):
        return self._answer([{'acctLv': '2'}])

    def public_get_market_ticker(self, params=None):
        return self._answer([{'last': '1'}])

    def private_post_trade_order(self, params=None):
        return self._answer([{'ordId': '1'}])


class RawReads(unittest.TestCase):
    """#2220: one OKX 503 (ccxt ``ExchangeNotAvailable``) or 50001 (``OnMaintenance``) on /account/config failed the whole
    hedge cycle (2026-11-08 13:40, alert #1900), because only ``fetch_*`` was retried."""

    def test_a_503_or_maintenance_on_a_raw_get_is_retried_then_succeeds(self):
        import ccxt
        ex = retry_reads(FakeOkx([ccxt.ExchangeNotAvailable('okx 503 Service Unavailable'), ccxt.OnMaintenance('okx 50001')]))
        with patch.object(ccxt_venue.time, 'sleep') as sleep:
            self.assertEqual(ex.private_get_account_config()['data'], [{'acctLv': '2'}])
        self.assertEqual((ex.calls, [c.args[0] for c in sleep.call_args_list]), (3, [1.0, 2.0]))
        ex = retry_reads(FakeOkx([ccxt.RequestTimeout('okx timed out')]))
        with patch.object(ccxt_venue.time, 'sleep'):
            self.assertEqual(ex.public_get_market_ticker()['data'], [{'last': '1'}])
        self.assertEqual(ex.calls, 2)

    def test_a_raw_post_is_never_wrapped(self):
        import ccxt
        ex = retry_reads(FakeOkx([ccxt.ExchangeNotAvailable('okx 503')]))
        with patch.object(ccxt_venue.time, 'sleep') as sleep, self.assertRaises(ccxt.ExchangeNotAvailable):
            ex.private_post_trade_order({'clOrdId': 'lab1'})
        self.assertEqual((ex.calls, sleep.call_count), (1, 0))


class CeilingRepeats(unittest.TestCase):
    def test_identical_withheld_orders_collapse_and_show_requested_vs_ceiling(self):
        live._CEILING_REPEATS.clear()
        rows = []
        order = {'side': 'sell', 'symbol': 'BTC/USDT', 'notional': 50000, 'client_order_id': 'c'}
        with patch.object(live, 'order_ceiling', return_value=1000.0), \
                patch.object(activity, 'log', side_effect=lambda kind, msg, **d: rows.append((msg, d))):
            for _ in range(5):
                send, _ = live._ceiling_check(dict(order), None, None)
                self.assertFalse(send)
        self.assertEqual([d['count'] for _, d in rows], [1, 2, 4])  # 5 attempts, 3 lines
        self.assertEqual((rows[0][1]['requested_usd'], rows[0][1]['ceiling_usd']), (50000.0, 1000.0))
        self.assertIn('x4 so far', rows[2][0])
        live._CEILING_REPEATS.clear()

"""Perps funding PAYMENTS (#2233 T9, close-reasons plan PR 4): the read-only adapter read, its log and status, and the
funding in each perps round trip's net on the Journal.

The OKX reply is a recording (``tests/fixtures/venues/perps_funding_recorded.json``, 2026-11-22, #2711); the Bybit rows
are still documented shapes (``perps_funding_documented.json``): the Bybit demo account holds no linear position, so
its recorded replies are empty. Both run through ccxt's own parsers. Offline: fake HTTP and temp dirs, no network (tests/netguard.py). The rate
plumbing ``tests/trading/test_perps_funding_plumbing.py`` pins is not touched here."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from lab.desk import journal_positions as jp
from lab.desk import pnl_calendar as pc
from lab.trading import perps
from tests.trading.test_perps import KEYS, NOW, OkxHttp, _Resp

ROOT = Path(__file__).resolve().parents[2]
DOC = json.loads((ROOT / 'tests' / 'fixtures' / 'venues' / 'perps_funding_documented.json').read_text())
REC = json.loads((ROOT / 'tests' / 'fixtures' / 'venues' / 'perps_funding_recorded.json').read_text())  # #2711


class BillsHttp(OkxHttp):
    """The OKX demo as in ``test_perps``, plus the bills archive (type 8: funding) or a failure there."""

    def __init__(self, bills=None, fail=False):
        super().__init__()
        self.bills, self.fail = bills if bills is not None else DOC['okx_bills_archive'], fail

    def request(self, method, url, data=None, headers=None, **kw):
        if method == 'GET' and urlsplit(url).path == '/api/v5/account/bills-archive':
            self.calls.append((method, '/api/v5/account/bills-archive', url, {}))
            if self.fail:
                return _Resp({'code': '50113', 'msg': 'Invalid Sign', 'data': []}, status=200)
            return _Resp(self.bills)
        return super().request(method, url, data, headers, **kw)


class BybitFundingEx:
    """A ccxt-like Bybit whose funding history is ccxt's own ``bybit.parse_incomes`` of the documented execution list."""
    id = 'bybit'

    def fetch_funding_history(self, symbol, since, limit):
        import ccxt
        return ccxt.bybit().parse_incomes(DOC['bybit_execution_list']['result']['list'], None, since, limit)


def okx_venue(http, d):
    from lab.venues.ccxt_venue import CcxtVenue
    v = CcxtVenue('okx', env='demo', kind='perp', keys=KEYS, cache_dir=d / 'cache', baseline_dir=d / 'venues')
    v.ex.enableRateLimit = False
    v.ex.session.request = http.request
    return v


class AdapterRead(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)

    def test_okx_bills_parse_to_received_positive_payments_oldest_first(self):
        http = BillsHttp()
        got = okx_venue(http, self.d).funding_payments(1790200000000)
        self.assertEqual([(r['id'], r['ticker'], r['amount'], r['currency']) for r in got],
                         [('900000000000000001', 'ETH-USDT-SWAP', -0.21, 'USDT'), ('900000000000000002', 'BTC-USDT-SWAP', 0.4125, 'USDT')])
        self.assertEqual(got[1]['ts'], '2026-09-25T00:00:00.000Z')
        [(_, _, url, _)] = [c for c in http.calls if c[1] == '/api/v5/account/bills-archive']
        self.assertIn('type=8', url)
        self.assertIn('begin=1790200000000', url)
        self.assertFalse([p for p, _ in http.sent])  # read-only: nothing posted

    def test_the_recorded_okx_bills_parse_with_expense_negative_and_income_positive(self):  # #2711: a real reply
        got = okx_venue(BillsHttp(REC['okx_bills_archive']), self.d).funding_payments(1793900000000)
        self.assertEqual([(r['ticker'], round(r['amount'], 6), r['currency']) for r in got],
                         [('ETH-USDT-SWAP', 0.006198, 'USDT'), ('ETH-USDT-SWAP', 0.202726, 'USDT'),
                          ('ETH-USDT-SWAP', -1.45982, 'USDT'), ('ETH-USDT-SWAP', -1.01719, 'USDT')])  # 174 income, 173 expense
        self.assertEqual(REC['bybit_execution_list']['result']['list'], [])  # Bybit demo holds no linear position

    def test_a_bybit_read_walks_seven_day_windows_and_covers_from_where_it_answered(self):  # #2711
        from lab.venues.ccxt_venue import CcxtVenue
        day = 86400 * 1000

        class Windowed:
            id = 'bybit'

            def __init__(self, full=None):
                self.asked, self.full = [], full

            def fetch_funding_history(self, symbol, since, limit, params=None):
                end = (params or {}).get('endTime')
                self.asked.append((since, end))
                if end is None or end - since > 7 * day:  # the venue's own rule: 7 days from startTime at most
                    raise AssertionError('a request wider than 7 days')
                if self.full == len(self.asked):  # this window comes back full: older rows in it may be hidden
                    return [{'id': f'f{i}', 'amount': 0.01, 'timestamp': end - i * 1000, 'datetime': None, 'code': 'USDT',
                             'info': {'symbol': 'BTCUSDT'}} for i in range(limit)]
                return [{'id': f'w{len(self.asked)}', 'amount': 0.1, 'timestamp': since + day, 'datetime': None,
                         'code': 'USDT', 'info': {'symbol': 'BTCUSDT'}}]
        now = 1795300000000
        with patch('lab.venues.ccxt_venue.time.time', return_value=now / 1000):
            ex = Windowed()
            v = CcxtVenue('bybit', env='demo', kind='perp', keys={'apiKey': 'k', 'secret': 's'}, exchange=ex,
                          cache_dir=self.d / 'c', baseline_dir=self.d / 'b')
            since = now - 35 * day
            got = v.funding_payments(since, 100)
            self.assertEqual(len(ex.asked), 5)  # 35 days in five 7-day windows, each with its endTime
            self.assertEqual((ex.asked[0], ex.asked[-1][1]), ((since, since + 7 * day), now))
            self.assertEqual((len(got), v.funding_cover), (5, since))  # every window answered whole
            ex = Windowed(full=3)
            v = CcxtVenue('bybit', env='demo', kind='perp', keys={'apiKey': 'k', 'secret': 's'}, exchange=ex,
                          cache_dir=self.d / 'c', baseline_dir=self.d / 'b')
            v.funding_payments(since, 100)
            self.assertEqual(v.funding_cover, since + 21 * day - 99 * 1000)  # restarts at the full window's oldest row

    def test_bybit_executions_parse_with_the_fee_sign_turned(self):
        from lab.venues.ccxt_venue import CcxtVenue
        v = CcxtVenue('bybit', env='demo', kind='perp', keys={'apiKey': 'k', 'secret': 's'}, exchange=BybitFundingEx(),
                      cache_dir=self.d / 'c', baseline_dir=self.d / 'b')
        got = v.funding_payments(None)
        self.assertEqual([(r['id'], r['ticker'], r['amount']) for r in got],
                         [('b-funding-1', 'ETHUSDT', 0.12), ('b-funding-2', 'BTCUSDT', -0.042)])  # execFee + is paid

    def test_a_spot_venue_reads_no_funding(self):
        from lab.venues.ccxt_venue import CcxtVenue
        v = CcxtVenue('bybit', env='demo', kind='spot', keys={'apiKey': 'k', 'secret': 's'}, exchange=BybitFundingEx(),
                      cache_dir=self.d / 'c', baseline_dir=self.d / 'b')
        self.assertEqual(v.funding_payments(None), [])


class FakeFunding:
    id, label = 'okx', 'okx_demo'
    funding_cover = None

    def __init__(self, rows=None, error=None):
        self.rows, self.error, self.asked = rows or [], error, []

    def funding_payments(self, since):
        self.asked.append(since)
        if self.error:
            raise self.error
        return list(self.rows)


def pay(i, ts, amount=0.5, ticker='BTC-USDT-SWAP'):
    return {'id': f'p{i}', 'symbol': 'BTC/USDT:USDT', 'ticker': ticker, 'amount': amount, 'currency': 'USDT', 'ts': ts}


class RecordFunding(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for p in (patch.object(perps, 'LIVE_DIR', Path(self.tmp.name)), patch.dict(perps._FUNDING_READ_AT, clear=True),
                  patch.dict(os.environ, {'PERPS_FUNDING_READ': '1'})):
            p.start()
            self.addCleanup(p.stop)

    def logged(self):
        return [json.loads(line) for line in perps.funding_log('okx').read_text().splitlines()]

    def test_off_by_default_reads_and_writes_nothing(self):
        v = FakeFunding([pay(1, '2026-10-01T00:00:00Z')])
        with patch.dict(os.environ, {'PERPS_FUNDING_READ': ''}):
            self.assertIsNone(perps.record_funding(v, NOW))
        self.assertEqual(v.asked, [])
        self.assertFalse(perps.funding_log('okx').exists())
        self.assertIsNone(perps.funding_status('okx'))

    def test_payments_are_logged_once_by_id_and_the_next_read_starts_at_the_newest(self):
        v = FakeFunding([pay(1, '2026-09-20T00:00:00Z'), pay(2, '2026-09-20T08:00:00Z')])
        s = perps.record_funding(v, NOW)
        self.assertEqual(v.asked, [int((NOW - timedelta(seconds=perps.FUNDING_LOOKBACK)).timestamp() * 1000)])
        self.assertEqual((s['ok'], s['new'], s['covered_from']), (True, 2, '2026-08-21T20:00:00+00:00'))
        self.assertIsNone(perps.record_funding(v, NOW))  # within FUNDING_READ_EVERY: no second GET
        v.rows.append(pay(3, '2026-09-20T16:00:00Z'))
        s = perps.record_funding(v, NOW, force=True)
        self.assertEqual(v.asked[-1], int(datetime(2026, 9, 20, 8, tzinfo=timezone.utc).timestamp() * 1000))
        self.assertEqual([r['id'] for r in self.logged()], ['p1', 'p2', 'p3'])  # p1, p2 not logged twice
        self.assertEqual((s['new'], s['covered_from']), (1, '2026-08-21T20:00:00+00:00'))

    def test_a_windowed_read_covers_from_where_the_venue_answered_never_earlier(self):  # #2711
        v = FakeFunding([pay(1, '2026-10-20T00:00:00Z')])
        start = int((NOW - timedelta(seconds=perps.FUNDING_LOOKBACK)).timestamp() * 1000)
        v.funding_cover = start  # every window answered: coverage is the read's start, as before
        self.assertEqual(perps.record_funding(v, NOW)['covered_from'], '2026-08-21T20:00:00+00:00')
        v.rows.append(pay(2, '2026-10-26T00:00:00Z'))
        v.funding_cover = int(datetime(2026, 10, 25, tzinfo=timezone.utc).timestamp() * 1000)  # a window came back full
        s = perps.record_funding(v, NOW, force=True)  # this read starts at the newest logged payment, 10-20
        self.assertEqual(s['covered_from'], '2026-10-25T00:00:00+00:00')  # a hole after the start moves coverage later

    def test_a_full_page_moves_coverage_to_its_oldest_row(self):
        rows = [pay(i, f'2026-09-2{i % 5}T00:00:00Z') for i in range(perps.FUNDING_PAGE)]
        s = perps.record_funding(FakeFunding(rows), NOW)
        self.assertEqual(s['covered_from'], '2026-09-20T00:00:00Z')

    def test_a_failed_read_is_a_named_status_never_zero(self):
        perps.record_funding(FakeFunding([pay(1, '2026-09-20T00:00:00Z')]), NOW)
        s = perps.record_funding(FakeFunding(error=TimeoutError('read timed out')), NOW + timedelta(hours=2), force=True)
        self.assertEqual((s['ok'], s['error'], s['last_ok']), (False, 'TimeoutError', NOW.isoformat(timespec='seconds')))
        self.assertEqual(perps.funding_status('okx')['error'], 'TimeoutError')
        self.assertEqual(len(self.logged()), 1)


class CycleReadsFunding(unittest.TestCase):
    """The cycle reads funding after its orders, with the switch on only; the orders are what they were."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        self.patches = [patch.object(perps, 'LIVE_DIR', d / 'live'), patch.dict(perps._CLIENTS, clear=True),
                        patch.dict(perps._UNKNOWN, clear=True), patch.dict(perps._LEVERAGE_SET, clear=True),
                        patch.dict(perps._FUNDING_READ_AT, clear=True),
                        patch.dict(os.environ, {'OKX_PERPS_TRADE': '1', 'KALSHI_PERPS_TRADE': '0', 'PERPS_BUDGET_USD': '5000',
                                                'PERPS_WHOLE_CONTRACTS': '', 'PERPS_MIRROR': '1', 'PERPS_VENUE': 'okx'})]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        self.d = d

    def cycle(self, read: str, fail=False):
        http = BillsHttp(fail=fail)
        okx = perps.OkxPerps(okx_venue(http, self.d))
        with patch.dict(os.environ, {'PERPS_FUNDING_READ': read}):
            out = perps.cycle(execute=True, now=NOW, okx=okx, exposure_fn=lambda now: ({'BTC-USD': 0.05}, set(), None),
                              journal={'runs': [], 'sleeves': {}})
        return out, http

    def test_on_it_logs_the_payments_and_sends_the_same_orders(self):
        off, http_off = self.cycle('0')
        self.assertNotIn('funding', off)
        self.assertFalse([c for c in http_off.calls if c[1] == '/api/v5/account/bills-archive'])
        perps._UNKNOWN.clear()
        on, http_on = self.cycle('1')
        self.assertEqual([b for p, b in http_on.sent if p == '/api/v5/trade/order'][0]['sz'],
                         [b for p, b in http_off.sent if p == '/api/v5/trade/order'][0]['sz'])
        self.assertEqual((on['funding']['ok'], on['funding']['new']), (True, 2))
        self.assertEqual(len(perps.funding_log('okx').read_text().splitlines()), 2)

    def test_a_failed_read_leaves_the_cycle_ok_and_says_so(self):
        out, http = self.cycle('1', fail=True)
        self.assertEqual(out['status'], 'ok')
        self.assertEqual((out['funding']['ok'], out['funding']['error']), (False, 'AuthenticationError'))
        self.assertTrue([p for p, _ in http.sent if p == '/api/v5/trade/order'])  # the order went out regardless


def trip(opened, closed, qty=1.0, pnl=10.0, symbol='BTC-USDT-SWAP'):
    return {'venue': 'okx', 'symbol': symbol, 'qty': qty, 'opened_at': opened, 'closed_at': closed, 'pnl': pnl, 'gross': pnl}


class FundingInTheNet(unittest.TestCase):
    def test_payments_inside_the_holding_join_the_net_split_by_size(self):
        a, b = trip('2026-10-01T00:00:00Z', '2026-10-02T00:00:00Z', 1.0), trip('2026-10-01T04:00:00Z', '2026-10-03T00:00:00Z', 3.0)
        other = trip('2026-10-01T00:00:00Z', '2026-10-02T00:00:00Z', symbol='ETH-USDT-SWAP')
        pays = [pay(1, '2026-10-01T08:00:00Z', 0.4), pay(2, '2026-10-02T08:00:00Z', -0.3), pay(3, '2026-09-30T08:00:00Z', 9.0)]
        pc.add_funding([a, b, other], pays, '2026-09-01T00:00:00Z', None)
        self.assertAlmostEqual(a['funding'], 0.1)
        self.assertAlmostEqual(b['funding'], 0.3 - 0.3)
        self.assertAlmostEqual(a['pnl'], 10.1)
        self.assertEqual((other['funding'], other['funding_basis']), (0.0, 'read'))  # read, none fell in its window

    def test_a_trip_opened_before_coverage_or_without_a_read_is_not_measured(self):
        early = trip('2026-08-01T00:00:00Z', '2026-10-02T00:00:00Z')
        pc.add_funding([early], [pay(1, '2026-10-01T08:00:00Z', 0.4)], '2026-09-01T00:00:00Z', None)
        self.assertEqual((early['funding'], early['pnl']), (None, 10.0))
        self.assertIn('2026-09-01', early['funding_basis'])
        off = trip('2026-10-01T00:00:00Z', '2026-10-02T00:00:00Z')
        pc.add_funding([off], [], None, 'funding not read (PERPS_FUNDING_READ is off)')
        self.assertEqual((off['funding'], off['funding_basis']), (None, 'funding not read (PERPS_FUNDING_READ is off)'))

    def test_the_source_row_names_off_failed_and_read(self):
        with tempfile.TemporaryDirectory() as d, patch.object(perps, 'LIVE_DIR', Path(d)), \
                patch.dict(os.environ, {'PERPS_FUNDING_READ': '0'}):
            _, _, why, src = pc._funding_source(perps, 'okx', 'OKX demo')
            self.assertEqual((src['name'], src['status'], why), ('OKX demo funding', 'unavailable',
                                                                 'funding not read (PERPS_FUNDING_READ is off)'))
            perps.funding_status_path('okx').write_text(json.dumps({'at': 'T2', 'ok': False, 'error': 'TimeoutError', 'last_ok': 'T1'}))
            _, covered, why, src = pc._funding_source(perps, 'okx', 'OKX demo')
            self.assertEqual((src['status'], covered, why), ('failed', None, 'funding not read since T1: TimeoutError'))
            perps.funding_status_path('okx').write_text(json.dumps({'at': 'T3', 'ok': True, 'covered_from': '2026-09-01T00:00:00Z'}))
            _, covered, why, src = pc._funding_source(perps, 'okx', 'OKX demo')
            self.assertEqual((src['status'], covered, why), ('ok', '2026-09-01T00:00:00Z', None))

    def test_not_measured_names_only_positions_without_funding(self):
        base = {'venue': 'okx', 'symbol': 'BTC-USDT-SWAP', 'notional': 100.0, 'fees': 0.1, 'slippage': None, 'cost': 0.1,
                'model_cost': None, 'basis': 'fee_only', 'sleeve': None, 'tag': None, 'account_label': 'OKX demo'}
        read = {**base, 'funding': 0.2, 'funding_basis': 'read'}
        self.assertEqual(jp.summary([read])['not_measured'], [])
        unread = {**base, 'funding': None, 'funding_basis': 'funding not read since T1: TimeoutError'}
        [line] = jp.summary([read, unread])['not_measured']
        self.assertEqual(line, 'Perps funding for 1 position: funding not read since T1: TimeoutError. '
                               'Their net is price less trading fees only.')

    def test_a_perps_position_carries_its_funding_and_others_do_not(self):
        t = {**trip('2026-10-01T00:00:00Z', '2026-10-02T00:00:00Z'), 'funding': 0.12345, 'funding_basis': 'read', 'legs': []}
        p = jp.position(t, {}, {}, root=ROOT / 'missing')
        self.assertEqual((p['funding'], p['funding_basis']), (0.1235, 'read'))
        self.assertNotIn('funding', jp.position({**trip('2026-10-01T00:00:00Z', '2026-10-02T00:00:00Z'), 'venue': 'alpaca',
                                                  'legs': []}, {}, {}, root=ROOT / 'missing'))


if __name__ == '__main__':
    unittest.main()

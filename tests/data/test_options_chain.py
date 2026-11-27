"""lab/data/options_chain.py: parsing recorded Alpaca responses, the session timing, the failure paths and the
scheduler switch. No test calls Alpaca (tests/netguard.py): every request goes to a fake getter over recorded fixtures."""
import json
import os
import tempfile
import unittest
import urllib.error
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

from lab.core import desk_db
from lab.data import options_chain as oc

FIX = Path(__file__).resolve().parents[1] / 'fixtures' / 'alpaca'
HEADERS = {'APCA-API-KEY-ID': 'k', 'APCA-API-SECRET-KEY': 's'}
CLOSE_SNAPSHOT = datetime(2026, 11, 12, 20, 56, tzinfo=timezone.utc)  # 15:56 New York, a Thursday session


def fixture(name):
    return json.loads((FIX / name).read_text(encoding='utf-8'))


class FakeAlpaca:
    """Routes each URL to a recorded response; ``fail`` names underlyings whose chain request raises."""

    def __init__(self, fail=(), empty=(), pages=None):
        self.fail, self.empty, self.pages, self.urls = set(fail), set(empty), pages, []

    def __call__(self, url, headers):
        self.urls.append(url)
        assert headers == HEADERS
        if '/v2/stocks/snapshots' in url:
            spy = fixture('stock_snapshots_SPY_2026-11-12.json')['SPY']
            return {u: spy for u in ('SPY', 'QQQ', 'IWM')}
        for u in self.fail:
            if f'/snapshots/{u}' in url:
                raise urllib.error.HTTPError(url, 503, 'Service Unavailable', {}, None)
        if '/v1beta1/options/snapshots/' in url:
            u = url.split('/snapshots/')[1].split('?')[0]
            if u in self.empty:
                return {'snapshots': {}, 'next_page_token': None}
            if self.pages is not None:
                return self.pages(url)
            body = fixture('option_snapshots_SPY_2026-11-12.json')
            return {'snapshots': {k.replace('SPY', u, 1): v for k, v in body['snapshots'].items()},
                    'next_page_token': None}
        if '/v2/options/contracts' in url:
            return fixture('option_contracts_SPY_2026-11-12.json')
        raise AssertionError(f'unexpected url {url}')


class Db(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.con = desk_db.connect(Path(self.tmp.name) / 'desk.sqlite')

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def rows(self, sql='SELECT * FROM option_quotes ORDER BY symbol'):
        return [dict(r) for r in self.con.execute(sql)]


class Parsing(unittest.TestCase):
    def test_occ_symbols(self):
        self.assertEqual(oc.parse_occ('SPY261218P00675000'), ('SPY', '2026-12-18', 'put', 675.0))
        self.assertEqual(oc.parse_occ('IWM270115C00212500'), ('IWM', '2027-01-15', 'call', 212.5))
        with self.assertRaises(ValueError):
            oc.parse_occ('SPY')

    def test_kept_expiries(self):
        day = date(2026, 11, 12)
        self.assertTrue(oc.kept_expiry(date(2026, 11, 20), day))      # Friday, 8 days
        self.assertFalse(oc.kept_expiry(date(2026, 11, 13), day))     # Friday, 1 day: too near
        self.assertFalse(oc.kept_expiry(date(2026, 11, 19), day))     # a Thursday daily
        self.assertTrue(oc.kept_expiry(date(2027, 1, 15), day))       # third Friday, 64 days
        self.assertFalse(oc.kept_expiry(date(2027, 1, 8), day))       # a weekly past 45 days
        self.assertFalse(oc.kept_expiry(date(2027, 3, 19), day))      # a monthly past 120 days


class Recording(Db):
    def test_a_due_session_records_the_kept_contracts_with_open_interest(self):
        get = FakeAlpaca()
        out = oc.record(self.con, CLOSE_SNAPSHOT, HEADERS, get, underlyings=('SPY',))
        self.assertEqual(out, {'day': '2026-11-12', 'rows': {'SPY': 2}})
        call, put = self.rows()
        self.assertEqual((call['symbol'], call['kind'], call['strike'], call['expiry']),
                         ('SPY261218C00675000', 'call', 675.0, '2026-12-18'))
        self.assertEqual((put['bid'], put['ask'], put['open_interest'], put['oi_date']), (2.02, 2.05, 13389, '2026-11-11'))
        self.assertEqual((put['vendor_iv'], put['vendor_delta'], put['volume']), (0.2715, -0.0698, 72))
        self.assertEqual((put['spot'], put['feed'], put['quote_at']), (757.37, 'indicative', '2026-11-12T21:14:59.526940515Z'))
        self.assertTrue(any('feed=indicative' in u for u in get.urls))
        self.assertEqual(oc.record(self.con, CLOSE_SNAPSHOT, HEADERS, get, underlyings=('SPY',)), {'idle': 'not due'})

    def test_not_due_before_the_snapshot_time_on_a_holiday_or_a_weekend(self):
        get = FakeAlpaca()
        for now in (datetime(2026, 11, 12, 20, 54, tzinfo=timezone.utc),   # 15:54 New York
                    datetime(2026, 11, 26, 21, 0, tzinfo=timezone.utc),    # Thanksgiving
                    datetime(2026, 11, 14, 21, 0, tzinfo=timezone.utc)):   # Saturday
            self.assertEqual(oc.record(self.con, now, HEADERS, get), {'idle': 'not due'}, now)
        self.assertEqual(get.urls, [])

    def test_an_early_close_snapshots_before_13_00(self):
        self.assertIsNotNone(oc.due(datetime(2026, 11, 27, 17, 56, tzinfo=timezone.utc), self.con))  # 12:56 New York

    def test_no_keys_is_off_not_a_crash(self):
        self.assertEqual(oc.record(self.con, CLOSE_SNAPSHOT, {}, FakeAlpaca()), {'off': 'no Alpaca market-data keys'})
        with patch('lab.trading.safety.market_data_headers', return_value=None):
            self.assertEqual(oc.record(self.con, CLOSE_SNAPSHOT, None, FakeAlpaca()), {'off': 'no Alpaca market-data keys'})

    def test_a_failed_underlying_raises_keeps_the_others_and_is_retried(self):
        with self.assertRaises(oc.ChainError) as e:
            oc.record(self.con, CLOSE_SNAPSHOT, HEADERS, FakeAlpaca(fail={'QQQ'}))
        self.assertIn('QQQ', str(e.exception))
        self.assertEqual({r['underlying'] for r in self.rows()}, {'SPY', 'IWM'})
        self.assertEqual(oc.due(CLOSE_SNAPSHOT, self.con), (date(2026, 11, 12), ['QQQ']))
        out = oc.record(self.con, CLOSE_SNAPSHOT, HEADERS, FakeAlpaca())
        self.assertEqual(out['rows'], {'QQQ': 2})

    def test_an_empty_chain_is_an_error_not_an_empty_success(self):
        with self.assertRaises(oc.ChainError):
            oc.record(self.con, CLOSE_SNAPSHOT, HEADERS, FakeAlpaca(empty={'SPY'}), underlyings=('SPY',))
        self.assertEqual(self.rows(), [])

    def test_pages_are_followed(self):
        body = fixture('option_snapshots_SPY_2026-11-12.json')['snapshots']
        items = list(body.items())

        def pages(url):
            if 'page_token=p2' in url:
                return {'snapshots': dict(items[1:]), 'next_page_token': None}
            return {'snapshots': dict(items[:1]), 'next_page_token': 'p2'}
        out = oc.record(self.con, CLOSE_SNAPSHOT, HEADERS, FakeAlpaca(pages=pages), underlyings=('SPY',))
        self.assertEqual(out['rows'], {'SPY': 2})

    def test_storing_twice_keeps_the_first_recording(self):
        sp = (757.37, '2026-11-12T21:06:09Z')
        rows = oc.fetch('SPY', date(2026, 11, 12), sp, HEADERS, FakeAlpaca(), '2026-11-12T20:56:00+00:00')
        self.assertEqual(oc.store(self.con, rows), 2)
        self.assertEqual(oc.store(self.con, [{**r, 'bid': 99.0} for r in rows]), 0)
        self.assertNotIn(99.0, [r['bid'] for r in self.rows()])


class SchedulerSwitch(unittest.TestCase):
    def test_off_by_switch_and_on_staging(self):
        from terminal import scheduler
        for env in ({'VOL_RECORDER': '0'}, {'STAGING': '1'}):
            with patch.dict(os.environ, env):
                self.assertEqual(scheduler.vol_job(), {'off': 'VOL_RECORDER=0 or staging'})

    def test_the_job_records_the_chains_only(self):
        """#3648: vol_metrics and option_shadow are built on demand (python -m lab.quant.shadow), not in the trader."""
        from lab.quant import shadow, surface
        from terminal import scheduler
        real = oc.record
        with tempfile.TemporaryDirectory() as d, \
                patch.dict(os.environ, {'VOL_RECORDER': '1', 'STAGING': '0'}), \
                patch.object(desk_db, 'DB', Path(d) / 'desk.sqlite'), \
                patch.object(scheduler, '_VOL', scheduler.Background('vol', scheduler._VOL.still_running)), \
                patch.object(scheduler, 'VOL_WAIT', 30), \
                patch.object(oc, 'record', lambda con, now: real(con, CLOSE_SNAPSHOT, HEADERS, FakeAlpaca())), \
                patch.object(surface, 'refresh', side_effect=AssertionError('surface.refresh ran')), \
                patch.object(shadow, 'refresh', side_effect=AssertionError('shadow.refresh ran')):
            shown = scheduler.vol_job()
            con = desk_db.connect()
            try:
                quotes, metrics, book = (con.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]
                                         for t in ('option_quotes', 'vol_metrics', 'option_shadow'))
            finally:
                con.close()
        self.assertTrue(shown.ok, scheduler.JOBS['vol'])
        self.assertEqual(shown.value['rows'], {'SPY': 2, 'QQQ': 2, 'IWM': 2})
        self.assertFalse({'metrics', 'shadow'} & set(shown.value))
        self.assertEqual(quotes, 6)
        self.assertEqual((metrics, book), (0, 0))


if __name__ == '__main__':
    unittest.main()

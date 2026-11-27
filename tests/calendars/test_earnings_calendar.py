"""lab/calendars/earnings.py on a recorded row shape (no network) and the /api/earnings endpoint."""
import io
import json
import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / 'tests' / 'fixtures' / 'earnings'
sys.path.insert(0, str(ROOT / 'terminal'))

from lab.calendars import earnings as ec
import marketdata  # noqa: E402  terminal/marketdata.py
import service  # noqa: E402  terminal/service.py

ROWS = [{'symbol': 'AMD', 'name': 'Advanced Micro Devices, Inc.', 'time': 'time-after-hours', 'marketCap': '$762,104,640,000', 'epsForecast': '$1.68'},
        {'symbol': 'TINY', 'name': 'Tiny Inc.', 'time': 'time-pre-market', 'marketCap': '$900,000,000', 'epsForecast': '$0.10'},
        {'symbol': 'PLTR', 'name': 'Palantir', 'time': 'time-not-supplied', 'marketCap': 'N/A', 'epsForecast': ''}]


class Calendar(unittest.TestCase):
    def setUp(self):
        ec._CACHE.clear()
        ec._FALLBACK.clear()
        self.addCleanup(ec._CACHE.clear)
        self.addCleanup(ec._FALLBACK.clear)

    def test_keeps_big_names_and_large_caps_only_largest_first(self):
        out = ec.parse(ROWS, '2026-11-03', {'PLTR'})
        self.assertEqual([r['symbol'] for r in out], ['AMD', 'PLTR'])
        self.assertEqual((out[0]['when'], out[0]['eps_forecast'], out[1]['market_cap']), ('after the close', 1.68, None))

    def test_a_failed_date_is_named_and_the_others_stay(self):
        def fetch(day):
            if day == '2026-11-04':
                raise OSError('down')
            return ROWS
        out = ec.window(datetime(2026, 11, 3, 15, tzinfo=timezone.utc), back=0, ahead=1, fetch=fetch)
        self.assertEqual(out['failed'], ['2026-11-04'])
        self.assertEqual({r['date'] for r in out['rows']}, {'2026-11-03'})

    def test_weekends_are_skipped_and_a_date_is_read_once(self):
        calls = []
        fetch = lambda day: calls.append(day) or []
        now = datetime(2026, 11, 6, 15, tzinfo=timezone.utc)   # a Friday, 10:00 ET
        ec.window(now, back=0, ahead=3, fetch=fetch)
        ec.window(now, back=0, ahead=3, fetch=fetch)
        self.assertEqual(calls, ['2026-11-06', '2026-11-09'])

    def test_earnings_lookup_keeps_each_symbols_next_report_and_notes_fmp_cancellation(self):
        now = datetime(2026, 11, 3, 15, tzinfo=timezone.utc)
        out = ec.earnings('AMD, tiny', now=now, fetch=lambda d: ROWS)
        self.assertEqual(out['status'], 'ok')
        self.assertEqual(sorted(out['reports'].keys()), ['AMD', 'TINY'])
        amd = out['reports']['AMD']
        self.assertEqual(amd['date'], '2026-11-03')
        self.assertEqual(amd['timing'], 'after the close')
        self.assertTrue(amd['confirmed'])
        self.assertEqual(amd['eps_forecast'], 1.68)
        self.assertEqual(amd['eps_estimate'], 1.68)
        self.assertEqual(amd['market_cap'], 762104640000.0)
        self.assertEqual(amd['name'], 'Advanced Micro Devices, Inc.')
        self.assertEqual(out['none_within_days'], [])
        self.assertIn('FMP', out['note'])
        self.assertIn('cancelled', out['note'])
        self.assertEqual(out['fmp_status'], 'cancelled_or_unneeded')

    def test_earnings_lists_missing_symbols_in_none_within_days(self):
        now = datetime(2026, 11, 3, 15, tzinfo=timezone.utc)
        out = ec.earnings('AMD, NVDA', now=now, fetch=lambda d: ROWS)
        self.assertEqual(list(out['reports'].keys()), ['AMD'])
        self.assertEqual(out['none_within_days'], ['NVDA'])

    def test_earnings_empty_symbols_returns_ok_and_window_rows(self):
        now = datetime(2026, 11, 3, 15, tzinfo=timezone.utc)
        out = ec.earnings('', now=now, fetch=lambda d: ROWS)
        self.assertEqual(out['status'], 'ok')
        self.assertEqual(out['reports'], {})
        self.assertEqual(out['none_within_days'], [])
        self.assertIn('rows', out)
        self.assertTrue(any(r['symbol'] == 'AMD' for r in out['rows']))

    def test_earnings_graceful_fallback_to_stale_cache_on_upstream_failure(self):
        now = datetime(2026, 11, 3, 15, tzinfo=timezone.utc)
        # Populate cache
        ec.earnings('AMD', now=now, fetch=lambda d: ROWS)
        # Upstream fails on next read
        def failing_fetch(day):
            raise OSError('upstream 503')
        out = ec.earnings('AMD', now=now, fetch=failing_fetch)
        self.assertEqual(out['status'], 'ok')
        self.assertEqual(out['reports']['AMD']['symbol'], 'AMD')

    def test_earnings_handles_all_failed_dates_gracefully(self):
        now = datetime(2026, 11, 3, 15, tzinfo=timezone.utc)
        def failing_fetch(day):
            raise OSError('upstream connection timeout')
        out = ec.earnings('AMD', now=now, days=1, fetch=failing_fetch)
        self.assertEqual(out['status'], 'error')
        self.assertEqual(out['reports'], {})
        self.assertIn('2026-11-03', out.get('failed_dates', []))

    def test_a_window_whose_every_date_failed_is_an_error_not_an_empty_ok(self):
        # #3064 item 4: production served status 'ok', rows [] and 16 failed_dates (2026-11-19 18:02) for the no-symbol
        # call, so a calendar that could not be read looked like a week without earnings. Some dates failing is partial.
        now = datetime(2026, 11, 19, 18, tzinfo=timezone.utc)

        def failing(day):
            raise OSError('upstream 503')
        out = ec.earnings('', now=now, fetch=failing)
        self.assertEqual((out['status'], out['rows'], len(out['failed_dates'])), ('error', [], 16))
        self.assertEqual(out['error'], 'Earnings calendar (Nasdaq, then Yahoo) unreadable for 16 of 16 dates')
        ec._CACHE.clear()

        def one_down(day):
            if day == '2026-11-20':
                raise OSError('upstream 503')
            return ROWS
        out = ec.earnings('AMD,NVDA', now=now, fetch=one_down)
        self.assertEqual((out['status'], out['failed_dates'], out['none_within_days']), ('partial', ['2026-11-20'], ['NVDA']))
        self.assertNotIn('error', out)

    def _served(self, name):
        """``_fetch`` on a recorded Nasdaq response body (``urlopen`` patched: no network)."""
        body = (FIXTURES / name).read_bytes()
        return patch('urllib.request.urlopen', side_effect=lambda *a, **k: io.BytesIO(body))

    def test_a_200_with_null_data_is_a_failed_date_not_an_empty_day(self):
        # Recorded 2026-11-09: Nasdaq's 200 with ``"data": null`` beside a status message (#2065).
        self.assertIsNone(json.loads((FIXTURES / 'nasdaq_data_null.json').read_text())['data'])
        with self._served('nasdaq_data_null.json'), self.assertRaises(ValueError):
            ec._nasdaq('2026-11-17')
        with self._served('nasdaq_data_null.json'):
            out = ec.window(datetime(2026, 11, 17, 15, tzinfo=timezone.utc), back=0, ahead=0)
        self.assertEqual((out['failed'], out['rows']), (['2026-11-17'], []))

    def test_a_null_data_lookup_is_never_none_within_days_without_its_failed_date(self):
        with self._served('nasdaq_data_null.json'):
            out = ec.earnings('NVDA', days=0, now=datetime(2026, 11, 17, 15, tzinfo=timezone.utc))
        self.assertEqual((out['status'], out['reports']), ('error', {}))
        self.assertIn('2026-11-17', out['failed_dates'])

    def test_missing_data_key_is_a_failed_date(self):
        with self.assertRaises(ValueError):
            ec.rows_of({'message': None, 'status': {'rCode': 200}})

    def test_a_real_empty_day_still_reads_as_no_reports(self):
        # Recorded 2026-11-09: Thanksgiving 2026-11-26 answers with ``data.rows`` null, a real day without reports.
        with self._served('nasdaq_2026-11-26_holiday.json'):
            self.assertEqual(ec._nasdaq('2026-11-26'), [])

    def test_a_recorded_trading_day_parses(self):
        with self._served('nasdaq_2026-11-17.json'):
            rows = ec._nasdaq('2026-11-17')
        self.assertIn('NVDA', {r['symbol'] for r in rows})

    def _routed(self, nasdaq, yahoo):
        """``urlopen`` answering Nasdaq's host with ``nasdaq`` (bytes or an exception) and Yahoo's with a fixture."""
        def answer(req, *a, **k):
            if 'api.nasdaq.com' in req.full_url:
                if isinstance(nasdaq, Exception):
                    raise nasdaq
                return io.BytesIO(nasdaq)
            return io.BytesIO((FIXTURES / yahoo).read_bytes())
        return patch('urllib.request.urlopen', side_effect=answer)

    @staticmethod
    def _forbidden():
        import email.message
        import urllib.error
        headers = email.message.Message()
        headers['Server'] = 'AkamaiGHost'
        return urllib.error.HTTPError(ec.URL.format('2026-11-24'), 403, 'Forbidden', headers, io.BytesIO(b''))

    def test_a_nasdaq_403_is_read_from_yahoo_and_says_so(self):
        # #3074: production's VM gets 403 from api.nasdaq.com on every date. Recorded Yahoo day 2026-11-24 (trimmed).
        now = datetime(2026, 11, 24, 14, tzinfo=timezone.utc)
        with self._routed(self._forbidden(), 'yahoo_2026-11-24.json'):
            out = ec.earnings('DELL,ADI', days=0, now=now)
        self.assertEqual((out['status'], sorted(out['reports']), out['none_within_days']), ('ok', ['ADI', 'DELL'], []))
        dell = out['reports']['DELL']
        self.assertEqual((dell['when'], dell['eps_forecast'], dell['market_cap'], dell['source']),
                         ('after the close', 6.55, None, ec.YAHOO_SOURCE))
        self.assertEqual(out['reports']['ADI']['when'], 'before the open')
        self.assertEqual(out['fallback'], {'source': ec.YAHOO_SOURCE, 'url': ec.YAHOO_SOURCE_URL, 'tier': 2,
                                           'dates': ['2026-11-24'], 'nasdaq_error': 'HTTP 403 from AkamaiGHost'})

    def test_yahoo_rows_keep_us_listings_and_map_timing(self):
        body = json.loads((FIXTURES / 'yahoo_2026-11-24.json').read_text())
        rows = {r['symbol']: r for r in ec.yahoo_rows(body, '2026-11-24')}
        self.assertNotIn('DKS.MX', rows)
        self.assertEqual(rows['BWLP']['time'], 'time-not-supplied')
        self.assertIsNone(rows['DELL']['surprise'])   # Yahoo's 0.0 before the report is no surprise yet
        with self.assertRaises(ValueError):   # no bucket for the day is unknown; an empty bucket is a day without reports
            ec.yahoo_rows(body, '2026-11-25')
        empty = {'finance': {'result': {'earnings': [{'timestampString': '2026-11-28', 'totalCount': 0, 'records': []}]}}}
        self.assertEqual(ec.yahoo_rows(empty, '2026-11-28'), [])
        # a Yahoo date keeps the big names only: its rows carry no market cap
        self.assertEqual([r['symbol'] for r in ec.parse(list(rows.values()), '2026-11-24', {'DELL'})], ['DELL'])

    def test_a_yahoo_day_cut_short_is_a_failed_date_not_fewer_reports(self):
        body = json.loads((FIXTURES / 'yahoo_truncated.json').read_text())
        with self.assertRaises(ValueError):
            ec.yahoo_rows(body, '2026-11-24')
        with self.assertRaises(ValueError):
            ec.yahoo_rows({'finance': {'result': None, 'error': {'code': 'Unauthorized'}}}, '2026-11-24')

    def test_both_sources_failing_is_a_failed_date_naming_both(self):
        now = datetime(2026, 11, 24, 14, tzinfo=timezone.utc)
        with self._routed(self._forbidden(), 'yahoo_truncated.json'):
            with self.assertRaisesRegex(OSError, 'Nasdaq HTTP 403 from AkamaiGHost; Yahoo ValueError'):
                ec._fetch('2026-11-24')
            out = ec.earnings('DELL', days=0, now=now)
        self.assertEqual((out['status'], out['failed_dates']), ('error', ['2026-11-24', '2026-11-25']))
        self.assertNotIn('fallback', out)

    def test_the_switch_turns_the_yahoo_fallback_off(self):
        with patch.dict(os.environ, {'EARNINGS_YAHOO': '0'}), self._routed(self._forbidden(), 'yahoo_2026-11-24.json'), \
                self.assertRaisesRegex(OSError, 'fallback off'):
            ec._fetch('2026-11-24')

    def test_nasdaq_answering_again_clears_the_fallback(self):
        with self._routed(self._forbidden(), 'yahoo_2026-11-24.json'):
            ec._fetch('2026-11-24')
        self.assertIn('2026-11-24', ec._FALLBACK)
        with self._routed((FIXTURES / 'nasdaq_2026-11-17.json').read_bytes(), 'yahoo_2026-11-24.json'):
            rows = ec._fetch('2026-11-24')
        self.assertEqual({r['source'] for r in rows}, {ec.SOURCE})
        self.assertNotIn('2026-11-24', ec._FALLBACK)

    def test_a_report_already_out_is_marked_reported_not_coming(self):
        # #2483: on 2026-11-13 07:30 UTC the window still lists AMAT's 11-12 after-close report, with no actual EPS yet;
        # the brief read it as "reports Nov 12". It must say reported; today's after-close report is still upcoming.
        amat = [{'symbol': 'AMAT', 'name': 'Applied Materials', 'time': 'time-after-hours', 'marketCap': '$200,000,000,000',
                 'epsForecast': '$2.30', 'eps': ''}]
        fetch = lambda day: amat if day in ('2026-11-12', '2026-11-13') else []
        out = ec.window(datetime(2026, 11, 13, 7, 30, tzinfo=timezone.utc), back=1, ahead=0, fetch=fetch)
        self.assertEqual([(r['date'], r['status']) for r in out['rows']], [('2026-11-12', 'reported'), ('2026-11-13', 'upcoming')])

    def test_report_status_by_timing_and_actual_eps(self):
        at = lambda h, m: datetime(2026, 11, 13, h, m, tzinfo=timezone.utc)   # 13:00 UTC is 08:00 ET (EST)
        self.assertEqual(ec.report_status('2026-11-13', 'before the open', at(14, 29)), 'upcoming')
        self.assertEqual(ec.report_status('2026-11-13', 'before the open', at(14, 30)), 'reported')
        self.assertEqual(ec.report_status('2026-11-13', 'after the close', at(20, 59)), 'upcoming')
        self.assertEqual(ec.report_status('2026-11-13', 'after the close', at(21, 0)), 'reported')
        self.assertEqual(ec.report_status('2026-11-13', None, at(15, 0)), 'due today')
        self.assertEqual(ec.report_status('2026-11-14', None, at(15, 0)), 'upcoming')
        self.assertEqual(ec.report_status('2026-11-14', None, at(15, 0), eps=1.2), 'reported')

    def test_an_evening_run_after_midnight_utc_reads_todays_eastern_date(self):
        # #2043: 2026-11-17T01:30Z is 20:30 ET on 11-16; a name reporting after the close on 11-16 must be found.
        calls = []
        fetch = lambda day: calls.append(day) or (ROWS if day == '2026-11-16' else [])
        now = datetime(2026, 11, 17, 1, 30, tzinfo=timezone.utc)
        out = ec.window(now, back=0, ahead=0, fetch=fetch)
        self.assertEqual(calls, ['2026-11-16'])
        self.assertIn('AMD', {r['symbol'] for r in out['rows']})
        ec._CACHE.clear()
        lookup = ec.earnings('AMD', days=0, now=now, fetch=fetch)
        self.assertEqual(lookup['reports']['AMD']['date'], '2026-11-16')
        self.assertEqual(lookup['none_within_days'], [])

    def test_et_today_treats_naive_as_utc_and_follows_daylight_saving(self):
        self.assertEqual(str(ec.et_today(datetime(2026, 11, 17, 1, 30))), '2026-11-16')
        self.assertEqual(str(ec.et_today(datetime(2026, 7, 1, 3, 59, tzinfo=timezone.utc))), '2026-06-30')
        self.assertEqual(str(ec.et_today(datetime(2026, 7, 1, 4, 0, tzinfo=timezone.utc))), '2026-07-01')


class ApiEarningsEndpoint(unittest.TestCase):
    def setUp(self):
        ec._CACHE.clear()
        self.addCleanup(ec._CACHE.clear)

    def test_marketdata_handle_serves_earnings_without_requiring_fmp_key(self):
        with patch.dict(os.environ, {'FMP_API_KEY': ''}), \
                patch.object(ec, '_fetch', return_value=ROWS):
            status, body = marketdata.handle('/api/earnings', 'symbols=AMD,PLTR')
        self.assertEqual(status, 200)
        self.assertEqual(body['status'], 'ok')
        self.assertEqual(sorted(body['reports'].keys()), ['AMD', 'PLTR'])
        self.assertIn('cancelled', body['note'])

    def test_service_market_response_serves_earnings(self):
        with patch.dict(os.environ, {'FMP_API_KEY': ''}), \
                patch.object(ec, '_fetch', return_value=ROWS):
            status, body = service.market_response('/api/earnings', 'symbols=AMD')
        self.assertEqual(status, 200)
        self.assertEqual(body['reports']['AMD']['symbol'], 'AMD')

    def test_chart_inputs_reads_earnings_calendar(self):
        with patch.dict(os.environ, {'FMP_API_KEY': ''}), \
                patch.object(ec, '_fetch', return_value=ROWS), \
                patch('lab.accounting.ledger.summary', return_value={}):
            inputs = marketdata._chart_inputs('AMD')
        earnings = inputs.get('earnings')
        self.assertIsNotNone(earnings)
        self.assertEqual(earnings.get('status'), 'ok')
        self.assertIn('AMD', earnings.get('reports', {}))


if __name__ == '__main__':
    unittest.main()

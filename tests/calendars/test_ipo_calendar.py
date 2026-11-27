"""lab/calendars/ipos.py on a recorded Nasdaq IPO calendar response (no network) and its rows in lab.desk.intel.calendar
(#3054). The fixture is ``api.nasdaq.com/api/ipo/calendar?date=2026-11`` as served on 2026-11-19: it lists Anthropic,
PBC (ANT) as upcoming on 11/19 at $83.00 for $81.34bn, beside a $115M SPAC and four smaller priced deals."""
import json
import os
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from lab.calendars import ipos
from lab.desk import intel

FIXTURE_DIR = Path(__file__).resolve().parents[1] / 'fixtures' / 'ipos'
FIXTURE = json.loads((FIXTURE_DIR / 'nasdaq_ipo_calendar_2026-11.json').read_text())
EVE = datetime(2026, 11, 18, 22, 0, tzinfo=timezone.utc)  # the evening ANT priced, before its first trade


class IpoCalendar(unittest.TestCase):
    def setUp(self):
        ipos._CACHE.clear()
        self.addCleanup(ipos._CACHE.clear)
        self.calls = []

    def fetch(self, month):
        self.calls.append(month)
        return FIXTURE

    def test_the_recorded_month_parses_every_dated_deal(self):
        deals = {d['symbol']: d for d in ipos.deals(FIXTURE)}
        self.assertEqual(deals['ANT'], {'symbol': 'ANT', 'company': 'Anthropic, PBC', 'exchange': 'NASDAQ Global Select',
                                        'offer_price': 83.0, 'shares': 980e6, 'deal_usd': 81.34e9,
                                        'listing_date': '2026-11-19', 'status': 'expected', 'deal_id': '1407642-119728'})
        self.assertEqual((deals['VVVV']['status'], deals['VVVV']['listing_date']), ('priced', '2026-11-13'))
        self.assertIn('FBLLU', deals)

    def test_only_deals_of_a_billion_or_more_from_today_on_with_source_and_retrieved_time(self):
        out = ipos.read(EVE, fetch=self.fetch, on=True)
        self.assertEqual((out['status'], out['error'], out['tier']), ('ok', None, 2))
        self.assertEqual([r['symbol'] for r in out['rows']], ['ANT'])  # FBLLU ($115M) and the past small deals are left out
        ant = out['rows'][0]
        self.assertEqual((ant['source'], ant['source_url'], ant['retrieved']),
                         (ipos.SOURCE, ipos.SOURCE_URL, '2026-11-18T22:00:00Z'))
        self.assertEqual(self.calls, ['2026-11'])
        ipos.read(EVE, fetch=self.fetch, on=True)
        self.assertEqual(self.calls, ['2026-11'])  # cached for TTL

    def test_from_the_twentieth_the_next_month_is_read_too(self):
        ipos.read(datetime(2026, 11, 20, 15, tzinfo=timezone.utc), fetch=self.fetch, on=True)
        self.assertEqual(self.calls, ['2026-11', '2026-12'])

    def test_a_failed_read_is_unavailable_never_an_empty_calendar(self):
        out = ipos.read(EVE, fetch=lambda m: (_ for _ in ()).throw(OSError('timed out')), on=True)
        self.assertEqual((out['status'], out['rows']), ('unavailable', []))
        self.assertIn('OSError: timed out', out['error'])

    def test_a_null_data_object_is_a_failed_read(self):
        out = ipos.read(EVE, fetch=lambda m: {'data': None, 'status': {'rCode': 400}}, on=True)
        self.assertEqual(out['status'], 'unavailable')
        self.assertIn('no data object', out['error'])

    def test_a_failed_refresh_serves_the_last_read_as_stale_then_unavailable(self):
        ipos.read(EVE, fetch=self.fetch, on=True)
        fail = lambda m: (_ for _ in ()).throw(OSError('down'))
        later = datetime.fromtimestamp(EVE.timestamp() + ipos.TTL + 60, timezone.utc)
        out = ipos.read(later, fetch=fail, on=True)
        self.assertEqual((out['status'], [r['symbol'] for r in out['rows']], out['retrieved']), ('stale', ['ANT'], '2026-11-18T22:00:00Z'))
        gone = datetime.fromtimestamp(EVE.timestamp() + ipos.MAX_STALE + 60, timezone.utc)
        self.assertEqual(ipos.read(gone, fetch=fail, on=True)['status'], 'unavailable')

    def test_off_outside_the_served_process_and_with_the_switch(self):
        with patch.dict(os.environ, {'DESK_COMMIT_SHA': '', 'DESK_SENTIMENT_LOAD': ''}):  # not the served process
            self.assertEqual(ipos.read(EVE, fetch=self.fetch)['status'], 'off')
        with patch.dict(os.environ, {'IPO_CALENDAR': '0', 'DESK_SENTIMENT_LOAD': '1'}):
            self.assertFalse(ipos.enabled())
        self.assertEqual(self.calls, [])

    # #3069: the risk review's hardening items
    def test_a_ticker_that_is_not_a_ticker_never_leaves_the_parser(self):
        hostile = json.loads(json.dumps(FIXTURE))
        rows = hostile['data']['upcoming']['upcomingTable']['rows']
        rows[1]['proposedTickerSymbol'] = 'ANT&feed=sip ' + 'X' * 5000
        rows[0]['proposedTickerSymbol'] = 'ant'  # lower case from the wire is upper-cased, then checked
        self.assertNotIn('ANT&FEED=SIP', ' '.join(d['symbol'] for d in ipos.deals(hostile)))
        self.assertTrue(all(ipos.SYMBOL.match(d['symbol']) and len(d['company']) <= 80 for d in ipos.deals(hostile)))
        self.assertEqual([d['symbol'] for d in ipos.deals(hostile) if d['status'] == 'expected'], ['ANT'])

    def test_a_missing_renamed_or_wrong_type_table_is_a_failed_read_but_an_empty_month_is_not(self):
        empty_month = json.loads((FIXTURE_DIR / 'nasdaq_ipo_calendar_2026-12_empty.json').read_text())  # recorded, rows null
        self.assertEqual(ipos.deals(empty_month), [])
        for broken in ({'upcoming': [], 'priced': FIXTURE['data']['priced']},
                       {'upcoming': {'upcomingTableV2': {'rows': []}}, 'priced': FIXTURE['data']['priced']},
                       {'upcoming': FIXTURE['data']['upcoming'], 'priced': {'rows': 'none'}},
                       {'priced': FIXTURE['data']['priced']}):
            ipos._CACHE.clear()
            out = ipos.read(EVE, fetch=lambda m, b=broken: {'data': b}, on=True)
            self.assertEqual((out['status'], out['rows']), ('unavailable', []), broken)

    def test_an_oversize_body_is_a_failed_read(self):
        class Body:
            def __init__(self, n):
                self.n = n
            def read(self, k):
                return b'{' + b' ' * min(k, self.n)
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
        with patch('urllib.request.urlopen', return_value=Body(ipos.MAX_BYTES + 10)):
            with self.assertRaisesRegex(ValueError, 'over 1000000 bytes'):
                ipos._fetch('2026-11')

    def test_a_day_of_failures_costs_at_most_sixteen_requests(self):
        fail = lambda m: (self.calls.append(m), (_ for _ in ()).throw(OSError('403')))[1]
        start = datetime(2026, 11, 21, 0, 0, tzinfo=timezone.utc)  # from the 20th: two months a read
        for k in range(24 * 12):  # the intel cycle, every five minutes
            ipos.read(datetime.fromtimestamp(start.timestamp() + k * 300, timezone.utc), fetch=fail, on=True)
        self.assertEqual(len(self.calls), 16)

    def test_a_failing_ipo_step_never_costs_the_macro_rows(self):
        with patch.object(ipos, 'read', side_effect=RuntimeError('boom')), patch.object(intel, '_kalshi_macro', return_value=[]):
            rows = intel.calendar(EVE)
        self.assertTrue(rows)
        self.assertTrue(all(r['kind'] == 'macro' for r in rows))

    def test_the_catalyst_calendar_carries_the_ipo_ahead_of_its_first_trade(self):
        with patch.object(ipos, 'enabled', return_value=True), patch.object(ipos, '_fetch', self.fetch), \
                patch.object(intel, '_kalshi_macro', return_value=[]):
            rows = intel.calendar(EVE)
        ant = [r for r in rows if r['kind'] == 'ipo']
        self.assertEqual(len(ant), 1)
        ant = ant[0]
        self.assertEqual(tuple(ant), intel.CALENDAR_FIELDS)
        self.assertIn(ant['time_basis'], intel.TIME_BASES)
        self.assertEqual((ant['at'], ant['label'], ant['importance'], ant['source'], ant['retrieved']),
                         ('2026-11-19T14:30:00Z', 'IPO: Anthropic, PBC (ANT)', 3, ipos.SOURCE, '2026-11-18T22:00:00Z'))
        self.assertEqual(ant['reference'], '$81.3bn expected at $83.00 a share on NASDAQ Global Select')
        self.assertEqual(ant['ipo']['offer_price'], 83.0)
        self.assertTrue(all(r['kind'] == 'macro' and r['ipo'] is None for r in rows if r is not ant))
        self.assertEqual(rows, sorted(rows, key=lambda e: (e['at'], -e['importance'], e['label'])))


if __name__ == '__main__':
    unittest.main()

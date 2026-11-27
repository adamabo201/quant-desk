"""Positioning data keyed by publication date (lab.data.positioning, #2467): the four parsers, the release rules
against the sources' own published schedules, the look-ahead guard, and the refresh paths (ok, absent, failed,
truncated, budget, stale, receipts). Fixtures are slices of real files fetched 2026-11-13: FINRA's Consolidated NMS
short volume for 2026-11-12, five records of FINRA's consolidated short interest for settlement 2026-10-15, SEC's
cnsfails202610a and CFTC's legacy futures-only deacot2026 (two markets on three report dates). The trailer record
counts of the FINRA and SEC slices were rewritten to match the slice. The network is never touched."""
import io
import json
import os
import tempfile
import unittest
import urllib.error
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from lab.data import filings, loaders, receipts
from lab.data import positioning as pos

FIX = Path(__file__).resolve().parents[1] / 'fixtures' / 'positioning'
SV = (FIX / 'CNMSshvol20261112.txt').read_bytes()
SI = json.loads((FIX / 'consolidatedShortInterest_20261015.json').read_text())
NOW = datetime(2026, 11, 13, 20, 0, tzinfo=timezone.utc)
_write_atomic = pos._write_atomic


def _zip(name: str, text: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr(name, text)
    return buf.getvalue()


FTD = _zip('cnsfails202610a.txt', (FIX / 'cnsfails202610a.txt').read_bytes())
COT = _zip('annual.txt', (FIX / 'deacot2026_annual.txt').read_bytes())
FTD_URL = pos.FTD_URLS[0] + 'cnsfails202610a.zip'
COT_URL = pos.COT_BASE + 'deacot2026.zip'
SV_URL = pos.SV_URL.format(day=date(2026, 11, 12))
FTD_MODIFIED = 'Mon, 09 Nov 2026 16:41:55 GMT'


class _NoWait:
    def wait(self):
        pass


def _ny(ts) -> str:
    return ts.tz_convert(pos.NY).strftime('%Y-%m-%d %H:%M')


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)
        self.calls, self.now, self.si_total = [], NOW, {'2026-10-01': len(SI)}
        self.bodies = {SV_URL: (SV, {}), FTD_URL: (FTD, {'last-modified': FTD_MODIFIED}), COT_URL: (COT, {})}
        for p in (patch.object(pos, '_get', side_effect=self.get), patch.object(pos, '_now', lambda: self.now),
                  patch.object(pos, '_write_atomic', self.write_at_now),
                  patch.dict(pos._LIMITS, {k: _NoWait() for k in pos._LIMITS}),
                  patch.object(loaders, 'CACHE', self.cache), patch.dict(os.environ, {'LAB_DATA_RECEIPTS': '1'})):
            p.start()
            self.addCleanup(p.stop)

    def write_at_now(self, path, blob):
        """A cache file's age is its mtime against ``_now``; stamp it with the mocked clock, not the wall clock."""
        _write_atomic(path, blob)
        os.utime(path, (self.now.timestamp(), self.now.timestamp()))

    def get(self, url, headers, body=None):
        self.calls.append((url, headers, body))
        if url == pos.SI_URL:   # the month's count (a range filter), then one sorted EQUAL query per settlement date
            q = json.loads(body)
            if 'dateRangeFilters' in q:
                return b'[]', {'record-total': str(self.si_total.get(q['dateRangeFilters'][0]['startDate'], 0))}
            self.assertEqual(q['sortFields'], ['symbolCode'])
            day = q['compareFilters'][0]['fieldValue']
            page = SI if day == '2026-10-15' and q['offset'] == 0 else []
            return json.dumps(page).encode(), {'record-total': str(len(page))}
        found = self.bodies.get(url)
        if isinstance(found, Exception):
            raise found
        if found is None:
            raise urllib.error.HTTPError(url, 404, 'Not Found', {}, None)
        return found

    def receipts(self):
        return receipts.read(self.cache / 'receipts', kind=pos.RECEIPT_KIND)


class Parsing(unittest.TestCase):
    def test_short_volume_rows_are_fractional_off_exchange_volumes(self):
        df = pos.parse_short_volume(SV)
        self.assertEqual(list(df.columns), list(pos.SV_COLUMNS))
        self.assertEqual(list(df['symbol']), ['A', 'AAPL', 'GME', 'SPY', 'TSLA'])
        tsla = df.set_index('symbol').loc['TSLA']
        self.assertEqual((tsla['short_volume'], tsla['short_exempt_volume'], tsla['total_volume'], tsla['markets']),
                         (8578104.861474, 41536.5, 13839439.347604, 'B,Q,N'))
        self.assertTrue((df['as_of'] == '2026-11-12').all())

    def test_a_truncated_file_or_a_foreign_body_is_refused(self):
        lines = SV.decode().splitlines()
        with self.assertRaises(ValueError):
            pos.parse_short_volume('\n'.join(lines[:3] + [lines[-1]]).encode())   # trailer says 5, three rows
        with self.assertRaises(ValueError):
            pos.parse_short_volume(b'<html>Access denied</html>')

    def test_short_interest_records(self):
        df = pos.parse_short_interest(SI)
        self.assertEqual(len(df), 5)
        a = df.set_index('symbol').loc['A']
        self.assertEqual((a['short_interest'], a['previous_short_interest'], a['days_to_cover'], a['market']),
                         (5025670.0, 5240309.0, 2.42, 'NYSE'))
        self.assertTrue((df['as_of'] == '2026-10-15').all())

    def test_fails_to_deliver_rows_and_trailer(self):
        df = pos.parse_fails(FTD)
        self.assertEqual(list(df.columns), list(pos.FTD_COLUMNS))
        self.assertEqual(len(df), 8)
        spy = df[(df['symbol'] == 'SPY') & (df['as_of'] == '2026-10-01')].iloc[0]
        self.assertEqual((spy['cusip'], spy['fails'], spy['price']), ('78462F103', 60319.0, 762.63))
        with self.assertRaises(ValueError):   # the trailer counts 8 records
            pos.parse_fails(_zip('x.txt', b'\n'.join((FIX / 'cnsfails202610a.txt').read_bytes().splitlines()[:4]
                                                     + [b'Trailer record count 8'])))

    def test_cot_columns_are_named_and_numeric(self):
        df = pos.parse_cot(COT)
        self.assertEqual(len(df), 6)
        self.assertEqual(sorted(df['code'].unique()), ['001602', '13874A'])
        wheat = df[(df['code'] == '001602') & (df['as_of'] == '2026-11-03')].iloc[0]
        self.assertEqual(wheat['market'], 'WHEAT-SRW - CHICAGO BOARD OF TRADE')
        self.assertEqual((wheat['open_interest_all'], wheat['noncommercial_positions_long_all'],
                          wheat['noncommercial_positions_short_all']), (534858.0, 121355.0, 183893.0))
        self.assertEqual(df['open_interest_all'].dtype, 'float64')
        with self.assertRaises(ValueError):
            pos.parse_cot(_zip('readme.txt', b'nothing here'))


class ReleaseRules(unittest.TestCase):
    # CFTC's 2026 release schedule (ReleaseSchedule/index.htm, fetched 2026-11-13); * dates are holiday-delayed
    COT_2026 = {1: [5, 9, 16, 23, 30], 2: [6, 13, 20, 27], 3: [6, 13, 20, 27], 4: [3, 10, 17, 24],
                5: [1, 8, 15, 22, 29], 6: [5, 12, 22, 26], 7: [6, 10, 17, 24, 31], 8: [7, 14, 21, 28],
                9: [4, 11, 18, 25], 10: [2, 9, 16, 23, 30], 11: [6, 16, 20, 30], 12: [4, 11, 18, 28]}
    # FINRA's short interest reporting dates (settlement -> publication), filing-reporting/.../short-interest
    SI_TABLE = {'2025-11-14': '2025-11-25', '2025-11-28': '2025-12-09', '2025-12-15': '2025-12-24',
                '2025-12-31': '2026-01-12', '2026-01-15': '2026-01-27', '2026-01-30': '2026-02-10',
                '2026-02-13': '2026-02-25', '2026-02-27': '2026-03-10', '2026-03-13': '2026-03-24',
                '2026-03-31': '2026-04-10', '2026-04-15': '2026-04-24', '2026-04-30': '2026-05-11',
                '2026-05-15': '2026-05-27', '2026-05-29': '2026-06-09', '2026-06-15': '2026-06-25',
                '2026-06-30': '2026-07-10', '2026-07-15': '2026-07-24', '2026-07-31': '2026-08-11',
                '2026-08-14': '2026-08-25', '2026-08-31': '2026-09-10', '2026-09-15': '2026-09-24',
                '2026-09-30': '2026-10-09', '2026-10-15': '2026-10-26', '2026-10-30': '2026-11-10',
                '2026-11-13': '2026-11-24', '2026-11-30': '2026-12-09', '2026-12-15': '2026-12-24',
                '2026-12-31': '2027-01-12'}

    def test_cot_rule_reproduces_cftcs_2026_schedule(self):
        for month, days in self.COT_2026.items():
            for d in days:
                release = date(2026, month, d)
                self.assertIn(release.weekday(), (0, 4))      # Friday, or the Monday after a holiday week
                as_of = release - timedelta(days=3 if release.weekday() == 4 else 6)   # that week's Tuesday
                with self.subTest(release=release):
                    self.assertEqual(_ny(pos.cot_available(as_of)), f'{release} 15:30')

    def test_cot_special_announcements(self):
        cases = {'2025-09-30': '2025-11-19 15:30', '2025-12-23': '2025-12-29 15:30',   # shutdown catch-up
                 '2023-01-31': '2023-02-24 15:30', '2014-12-23': '2014-12-30 15:30',   # ION, Dec 2014 closures
                 '2013-10-15': '2013-11-08 15:30', '2019-01-08': '2019-03-08 15:30',   # rolling backlogs, cleared
                 '2025-01-07': '2025-01-13 15:30', '2026-11-03': '2026-11-06 15:30',   # day of mourning; a plain week
                 '1995-03-07': '1995-03-28 23:59'}                                      # no surviving dates
        for as_of, want in cases.items():
            with self.subTest(as_of=as_of):
                self.assertEqual(_ny(pos.cot_available(date.fromisoformat(as_of))), want)

    def test_short_interest_rule_never_precedes_finras_table(self):
        exact = 0
        for settle, published in self.SI_TABLE.items():
            got = pos.short_interest_available(date.fromisoformat(settle)).tz_convert(pos.NY)
            with self.subTest(settle=settle):
                self.assertGreaterEqual(str(got.date()), published)
                self.assertEqual(got.strftime('%H:%M'), '23:59')
            exact += str(got.date()) == published
        self.assertEqual(exact, len(self.SI_TABLE))

    def test_short_volume_is_available_at_six_pm(self):
        self.assertEqual(_ny(pos.short_volume_available(date(2026, 11, 12))), '2026-11-12 18:00')

    def test_fails_use_a_credible_last_modified_else_the_rule(self):
        self.assertEqual(_ny(pos.fails_available('202610a', FTD_MODIFIED)), '2026-11-09 11:41')
        # SEC's 2020-12-19 re-upload and an epoch stamp are not posting times: the rule applies
        self.assertEqual(_ny(pos.fails_available('201906a', 'Sat, 19 Dec 2020 09:30:12 GMT')), '2019-07-08 23:59')
        self.assertEqual(_ny(pos.fails_available('200912b', 'Thu, 01 Jan 1970 00:00:00 GMT')), '2010-01-22 23:59')
        self.assertEqual(_ny(pos.fails_available('202609b', None)), '2026-10-22 23:59')
        self.assertEqual(_ny(pos.fails_available('2004q1', None)), '2004-07-01 23:59')
        self.assertEqual(_ny(pos.fails_available('201812b', None)), '2019-02-25 23:59')   # past the shutdown


class LookAhead(Base):
    """The regression the module exists for: no row is visible before its publication."""

    def refreshed(self):
        self.assertEqual(pos.refresh_short_volume('2026-11-12', '2026-11-12')['outcome'], 'ok')
        self.assertEqual(pos.refresh_short_interest('2026-10-01', '2026-10-31')['outcome'], 'ok')
        self.assertEqual(pos.refresh_fails('2026-10-01', '2026-10-15')['outcome'], 'ok')
        self.assertEqual(pos.refresh_cot('legacy', 2026, 2026)['outcome'], 'ok')

    def test_each_dataset_is_indexed_by_publication_not_as_of(self):
        self.refreshed()
        for df, as_of, published in ((pos.short_volume(), '2026-11-12', '2026-11-12'),
                                     (pos.short_interest(), '2026-10-15', '2026-10-26'),
                                     (pos.fails_to_deliver(), '2026-10-01', '2026-11-09'),
                                     (pos.cot(codes='001602'), '2026-06-16', '2026-06-22')):
            row = df[df['as_of'] == as_of]
            with self.subTest(dataset=df.attrs['dataset']):
                self.assertEqual(df.index.name, 'published')
                self.assertEqual(set(row.index.strftime('%Y-%m-%d')), {published})

    def test_a_row_is_invisible_before_its_publication(self):
        self.refreshed()
        cases = (  # frame, as-of date, last session it must be hidden at, first session it shows at
            (pos.short_volume('TSLA'), '2026-11-12', '2026-11-12', '2026-11-13'),
            (pos.short_interest('A'), '2026-10-15', '2026-10-26', '2026-10-27'),
            (pos.fails_to_deliver('SPY'), '2026-10-01', '2026-11-06', '2026-11-09'),
            (pos.cot(codes='001602'), '2026-11-03', '2026-11-05', '2026-11-06'),
            (pos.cot(codes='001602'), '2026-06-30', '2026-07-02', '2026-07-06'))
        for df, as_of, hidden, shown in cases:
            with self.subTest(dataset=df.attrs['dataset'], as_of=as_of):
                self.assertFalse((pos.known(df, as_of)['as_of'] == as_of).any())       # not on its own date
                self.assertFalse((pos.known(df, hidden)['as_of'] == as_of).any())
                self.assertTrue((pos.known(df, shown)['as_of'] == as_of).any())

    def test_daily_shows_a_value_from_its_first_close_after_publication(self):
        self.refreshed()
        sessions = pd.bdate_range('2026-10-14', '2026-10-28')
        wide = pos.daily(pos.short_interest(), sessions, 'short_interest')
        self.assertTrue(wide.loc[:'2026-10-26', 'A'].isna().all())
        self.assertEqual(wide.loc['2026-10-27', 'A'], 5025670.0)
        self.assertEqual(wide.loc['2026-10-28', 'A'], 5025670.0)
        wk = pos.daily(pos.cot(codes='001602'), pd.bdate_range('2026-06-16', '2026-07-07'), 'open_interest_all',
                       by='code')
        self.assertTrue(wk.loc[:'2026-06-19', '001602'].isna().all())        # the Juneteenth week: out on Monday
        self.assertEqual(wk.loc['2026-06-22', '001602'], 444641.0)
        self.assertEqual(wk.loc['2026-07-02', '001602'], 444641.0)        # 06-30's report not out yet
        self.assertEqual(wk.loc['2026-07-06', '001602'], 406723.0)

    def test_a_time_or_an_aware_instant_is_honoured(self):
        self.refreshed()
        df = pos.short_volume()
        self.assertTrue(pos.known(df, '2026-11-12 17:59').empty)
        self.assertEqual(len(pos.known(df, '2026-11-12 18:00')), 5)
        self.assertEqual(len(pos.known(df, pd.Timestamp('2026-11-12 23:00', tz='UTC'))), 5)


class Refresh(Base):
    def test_ok_writes_the_cache_and_one_receipt_and_sends_the_right_user_agents(self):
        res = pos.refresh_fails('2026-10-01', '2026-10-15')
        self.assertEqual((res['outcome'], res['ok']), ('ok', 1))
        f = res['files']['202610a']
        self.assertEqual((f['rows'], f['last_modified'], f['published_min']), (8, FTD_MODIFIED, '2026-11-09'))
        (r,) = self.receipts()
        self.assertEqual((r['kind'], r['symbol'], r['outcome'], r['source']['tier']), ('positioning', 'fails', 'ok', 1))
        self.assertEqual(r['files']['202610a']['raw_sha256'], f['raw_sha256'])
        sec_headers = self.calls[0][1]
        self.assertEqual(sec_headers['User-Agent'], filings.UA['User-Agent'])
        pos.refresh_cot('legacy', 2026, 2026)
        self.assertEqual(self.calls[-1][1]['User-Agent'], loaders.UA['User-Agent'])

    def test_a_cached_past_file_is_not_fetched_again(self):
        pos.refresh_short_volume('2026-11-12', '2026-11-12')
        n = len(self.calls)
        res = pos.refresh_short_volume('2026-11-12', '2026-11-12')
        self.assertEqual((res['fresh'], len(self.calls)), (1, n))

    def test_a_failed_fetch_keeps_the_good_cache_and_is_reported(self):
        pos.refresh_cot('legacy', 2026, 2026)
        good = pos.cot()
        self.now = NOW + pd.Timedelta(hours=25)                           # the current year is due again
        self.bodies[COT_URL] = urllib.error.HTTPError(COT_URL, 503, 'Unavailable', {}, None)
        res = pos.refresh_cot('legacy', 2026, 2026)
        self.assertEqual((res['outcome'], res['failed']), ('failed', 1))
        self.assertIn('503', res['files']['2026']['error'])
        after = pos.cot()
        pd.testing.assert_frame_equal(after, good)
        self.assertEqual(after.attrs['last_outcome'], 'failed')
        self.assertEqual([r['outcome'] for r in self.receipts()], ['ok', 'failed'])

    def test_a_truncated_body_is_a_failure_not_a_short_file(self):
        lines = SV.decode().splitlines()
        self.bodies[SV_URL] = ('\n'.join(lines[:3] + [lines[-1]]).encode(), {})
        res = pos.refresh_short_volume('2026-11-12', '2026-11-12')
        self.assertEqual(res['outcome'], 'failed')
        with self.assertRaises(LookupError):                              # nothing was cached
            pos.short_volume()

    def test_a_missing_day_is_absent_not_failed_and_is_not_asked_twice_a_day(self):
        holiday = pos.SV_URL.format(day=date(2026, 11, 11))
        self.bodies[holiday] = urllib.error.HTTPError(holiday, 403, 'Forbidden', {}, None)   # FINRA's "no file"
        res = pos.refresh_short_volume('2026-11-11', '2026-11-12')
        self.assertEqual((res['outcome'], res['absent'], res['ok']), ('ok', 1, 1))
        n = len(self.calls)
        again = pos.refresh_short_volume('2026-11-11', '2026-11-11')
        self.assertEqual((again['absent'], len(self.calls)), (1, n))

    def test_sec_refusing_the_user_agent_is_a_failure_not_absent(self):
        self.bodies[FTD_URL] = urllib.error.HTTPError(FTD_URL, 403, 'Forbidden', {}, None)
        self.assertEqual(pos.refresh_fails('2026-10-01', '2026-10-15')['outcome'], 'failed')

    def test_fails_fall_back_to_the_foia_folder(self):
        old = pos.FTD_URLS[1] + 'cnsfails200907a.zip'
        self.bodies[old] = (FTD, {'last-modified': 'Sat, 19 Dec 2020 09:30:12 GMT'})
        res = pos.refresh_fails('2009-07-01', '2009-07-15')
        self.assertEqual(res['files']['200907a']['outcome'], 'ok')
        self.assertEqual(res['files']['200907a']['published_min'], '2009-08-07')   # the rule, not the re-upload

    def test_short_interest_dates_must_add_up_to_the_month(self):
        self.si_total['2026-10-01'] = 6           # a record on a date the settlement rule did not ask for
        res = pos.refresh_short_interest('2026-10-01', '2026-10-31')
        self.assertEqual(res['outcome'], 'failed')
        self.assertIn('Record-Total', res['files']['202610']['error'])

    def test_settlement_dates_follow_finras_rule(self):
        self.assertEqual(pos.settlement_dates(pd.Period('2026-10', 'M')), [date(2026, 10, 15), date(2026, 10, 30)])
        self.assertEqual(pos.settlement_dates(pd.Period('2026-02', 'M')), [date(2026, 2, 13), date(2026, 2, 27)])
        self.assertEqual(pos.settlement_dates(pd.Period('2021-12', 'M')), [date(2021, 12, 15), date(2021, 12, 31)])
        self.assertEqual(pos.settlement_dates(pd.Period('2018-03', 'M'))[1], date(2018, 3, 29))   # Good Friday

    def test_a_month_with_nothing_published_is_absent(self):
        res = pos.refresh_short_interest('2026-11-01', '2026-11-30')
        self.assertEqual((res['outcome'], res['files']['202611']['outcome']), ('ok', 'absent'))

    def test_the_budget_caps_requests(self):
        res = pos.refresh_short_volume('2026-11-09', '2026-11-12', budget=2)
        self.assertEqual((res['skipped'], len(self.calls)), (2, 2))
        si = pos.refresh_short_interest('2026-09-01', '2026-10-31', budget=pos.SI_MONTH_REQUESTS)
        self.assertEqual(si['files']['202610'], {'outcome': 'skipped', 'error': 'budget'})


class Reading(Base):
    def test_no_cache_is_an_error_never_an_empty_frame(self):
        for read in (pos.short_volume, pos.short_interest, pos.fails_to_deliver, pos.cot):
            with self.subTest(read=read.__name__), self.assertRaises(LookupError):
                read()

    def test_stale_without_a_clean_refresh_within_the_bound(self):
        pos.refresh_short_volume('2026-11-12', '2026-11-12')
        self.assertFalse(pos.short_volume().attrs['stale'])
        self.now = NOW + pd.Timedelta(hours=pos.STALE_HOURS['short_volume'] + 1)
        self.assertTrue(pos.short_volume().attrs['stale'])

    def test_reads_never_touch_the_network(self):
        pos.refresh_short_volume('2026-11-12', '2026-11-12')
        n = len(self.calls)
        pos.known(pos.short_volume(['tsla']), '2026-11-13')
        self.assertEqual(len(self.calls), n)

    def test_symbol_filter(self):
        pos.refresh_short_volume('2026-11-12', '2026-11-12')
        self.assertEqual(list(pos.short_volume('aapl')['symbol']), ['AAPL'])


if __name__ == '__main__':
    unittest.main()

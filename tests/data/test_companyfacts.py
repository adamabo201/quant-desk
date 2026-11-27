"""SEC XBRL company facts (lab.data.companyfacts, #2466): point in time by ``filed``, the refresh routes, receipts and the
failed and stale paths. The fixtures are Apple's real companyfacts response, trimmed to four concepts, and SEC's
company_tickers.json trimmed to three companies (both fetched 2026-11-13). The network is never touched."""
import io
import json
import os
import tempfile
import time
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest.mock import patch


from lab.data import companyfacts as cf
from lab.data import loaders, receipts

FIX = Path(__file__).resolve().parents[1] / 'fixtures' / 'sec'
FACTS = (FIX / 'companyfacts_CIK0000320193.json').read_bytes()
TICKERS = (FIX / 'company_tickers.json').read_bytes()
APPLE = 320193


class _NoWait:
    def wait(self):
        pass


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)
        self.root = self.cache / 'sec' / 'companyfacts'
        self.calls = []
        self.bodies = {cf.TICKERS: TICKERS, cf.COMPANYFACTS.format(cik=APPLE): FACTS}
        for p in (patch.object(cf, '_get', side_effect=self.get), patch.object(cf, '_LIMIT', _NoWait()),
                  patch.object(loaders, 'CACHE', self.cache), patch.dict(os.environ, {'LAB_DATA_RECEIPTS': '1'})):
            p.start()
            self.addCleanup(p.stop)

    def get(self, url):
        self.calls.append(url)
        body = self.bodies.get(url)
        if isinstance(body, Exception):
            raise body
        if body is None:
            raise urllib.error.HTTPError(url, 404, 'Not Found', {}, None)
        return body

    def receipts(self):
        return receipts.read(self.cache / 'receipts', kind=cf.RECEIPT_KIND)


class Parsing(Base):
    def test_every_fact_is_a_row_with_its_filing_date(self):
        df = cf.parse(json.loads(FACTS))
        self.assertEqual(list(df.columns), list(cf.COLUMNS))
        self.assertEqual(len(df), 22)
        self.assertEqual(set(df['concept']), {'AccountsPayableCurrent', 'EarningsPerShareDiluted',
                                              'RevenueFromContractWithCustomerExcludingAssessedTax',
                                              'EntityCommonStockSharesOutstanding'})
        ap = df[(df['concept'] == 'AccountsPayableCurrent') & (df['end'] == '2017-09-30')]
        self.assertEqual(list(ap['filed'].dt.strftime('%Y-%m-%d')),
                         ['2017-11-03', '2018-02-02', '2018-05-02', '2018-08-01', '2018-11-05'])
        self.assertTrue(ap['start'].isna().all())               # an instant
        self.assertEqual(cf.parse({}).shape, (0, len(cf.COLUMNS)))

    def test_ticker_or_cik_resolves_to_the_cik(self):
        for company in ('AAPL', 'aapl', APPLE, '320193', 'CIK0000320193'):
            self.assertEqual(cf.cik(company, self.root), APPLE)
        self.assertEqual(cf.cik('BRK.B', self.root), 1067983)
        with self.assertRaises(LookupError):
            cf.cik('NOPE', self.root)
        self.assertEqual(self.calls.count(cf.TICKERS), 1)        # the map is cached


class PointInTime(Base):
    def setUp(self):
        super().setUp()
        self.assertEqual(cf.refresh(['AAPL'], self.root)['AAPL']['outcome'], 'ok')

    def test_a_restated_figure_is_invisible_before_its_filing_date(self):
        # Apple's accounts payable at 2017-09-30: 49,049M in four filings, restated to 44,242M in the 10-K of 2018-11-05
        def ap(day):
            k = cf.known('AAPL', 'AccountsPayableCurrent', day, root=self.root)
            return k.loc[k['end'] == '2017-09-30', 'val'].item()
        self.assertEqual(ap('2018-11-04'), 49_049_000_000)
        self.assertEqual(ap('2018-11-05'), 44_242_000_000)
        self.assertEqual(ap('2026-01-01'), 44_242_000_000)
        before = cf.as_of('AAPL', 'AccountsPayableCurrent', '2018-11-04', root=self.root)
        self.assertEqual((before['value'], before['end'], before['filed'], before['form']),
                         (49_049_000_000, '2017-09-30', '2018-08-01', '10-Q'))
        after = cf.as_of(APPLE, 'AccountsPayableCurrent', '2018-11-05', root=self.root)
        self.assertEqual((after['value'], after['end'], after['filed'], after['tier']),
                         (55_888_000_000, '2018-09-29', '2018-11-05', 1))  # the new period is now the latest
        self.assertIsNone(cf.as_of('AAPL', 'AccountsPayableCurrent', '2017-11-02', root=self.root))

    def test_a_split_restated_per_share_value_keeps_its_original_until_the_restatement(self):
        eps = lambda day: cf.as_of('AAPL', 'EarningsPerShareDiluted', day, period='year', root=self.root)['value']  # noqa: E731
        self.assertEqual(eps('2020-10-29'), 11.91)
        self.assertEqual(eps('2020-10-30'), 2.98)                # the 2020 10-K, after the 4:1 split

    def test_two_periods_ending_on_one_day_must_be_named(self):
        with self.assertRaises(ValueError):
            cf.as_of('AAPL', 'EarningsPerShareDiluted', '2018-12-01', root=self.root)
        q = cf.as_of('AAPL', 'EarningsPerShareDiluted', '2018-12-01', period='quarter', root=self.root)
        self.assertEqual((q['value'], q['start'], q['end'], q['unit']), (2.91, '2018-07-01', '2018-09-29', 'USD/shares'))
        with self.assertRaises(ValueError):
            cf.as_of('AAPL', 'EarningsPerShareDiluted', '2018-12-01', period='month', root=self.root)

    def test_a_concept_not_yet_tagged_is_none_not_another_concept(self):
        # Apple first tagged revenue under the ASC 606 concept in its 2019 filings
        self.assertIsNone(cf.as_of('AAPL', 'RevenueFromContractWithCustomerExcludingAssessedTax', '2019-07-30',
                                   period='year', root=self.root))
        with self.assertRaises(LookupError):
            cf.as_of('AAPL', 'Revenues', '2019-07-30', root=self.root)

    def test_reads_never_touch_the_network(self):
        self.calls.clear()
        cf.as_of('AAPL', 'AccountsPayableCurrent', '2019-01-01', root=self.root)
        self.assertEqual(self.calls, [])
        (self.root / 'company_tickers.json').unlink()
        with self.assertRaises(LookupError):
            cf.facts('AAPL', self.root)
        self.assertEqual(self.calls, [])


class Refresh(Base):
    def test_refresh_writes_the_cache_with_its_provenance_and_a_receipt(self):
        out = cf.refresh(['AAPL'], self.root)['AAPL']
        self.assertEqual((out['outcome'], out['rows'], out['filed_max'], out['revision']),
                         ('ok', 22, '2020-10-30', None))
        df = cf.facts('AAPL', self.root)
        self.assertEqual(df.attrs['source_url'], cf.COMPANYFACTS.format(cik=APPLE))
        self.assertEqual(len(df.attrs['raw_sha256']), 64)
        self.assertFalse(df.attrs['stale'])
        r = self.receipts()[-1]
        self.assertEqual((r['outcome'], r['symbol'], r['route'], r['rows'], r['source']['tier']),
                         ('ok', 'CIK0000320193', 'api', 22, 1))
        self.assertEqual(r['raw_sha256'], df.attrs['raw_sha256'])

    def test_a_fresh_cache_is_not_refetched_and_a_refetch_reports_its_revision(self):
        cf.refresh(['AAPL'], self.root)
        self.calls.clear()
        self.assertEqual(cf.refresh(['AAPL'], self.root)['AAPL']['outcome'], 'fresh')
        self.assertEqual(self.calls, [])
        body = json.loads(FACTS)
        body['facts']['us-gaap']['AccountsPayableCurrent']['units']['USD'].append(
            {'end': '2019-09-28', 'val': 46236000000, 'accn': '0000320193-19-000119', 'fy': 2019, 'fp': 'FY',
             'form': '10-K', 'filed': '2019-10-31'})
        self.bodies[cf.COMPANYFACTS.format(cik=APPLE)] = json.dumps(body).encode()
        out = cf.refresh(['AAPL'], self.root, max_age_hours=0)['AAPL']
        self.assertEqual(out['revision'], {'rows_added': 1, 'rows_dropped': 0})

    def test_a_failed_fetch_is_reported_and_keeps_the_old_cache(self):
        cf.refresh(['AAPL'], self.root)
        before = (self.root / 'CIK0000320193.parquet').read_bytes()
        self.bodies[cf.COMPANYFACTS.format(cik=APPLE)] = urllib.error.URLError('timed out')
        out = cf.refresh(['AAPL'], self.root, max_age_hours=0)['AAPL']
        self.assertEqual(out['outcome'], 'failed')
        self.assertIn('timed out', out['error'])
        self.assertEqual((self.root / 'CIK0000320193.parquet').read_bytes(), before)
        self.assertEqual(self.receipts()[-1]['outcome'], 'failed')

    def test_an_empty_body_is_a_failure_never_an_empty_cache(self):
        self.bodies[cf.COMPANYFACTS.format(cik=APPLE)] = json.dumps({'cik': APPLE, 'facts': {}}).encode()
        out = cf.refresh(['AAPL'], self.root)['AAPL']
        self.assertEqual(out['outcome'], 'failed')
        self.assertFalse((self.root / 'CIK0000320193.parquet').exists())
        with self.assertRaises(LookupError):
            cf.facts('AAPL', self.root)                         # no cache: an error, never an empty frame

    def test_an_unknown_ticker_and_the_request_budget_are_per_company(self):
        out = cf.refresh(['NOPE', 'AAPL', 'MSFT'], self.root, budget=1)
        self.assertEqual([out[k]['outcome'] for k in ('NOPE', 'AAPL', 'MSFT')], ['failed', 'ok', 'skipped'])
        self.assertEqual(out['MSFT']['error'], 'budget')

    def test_an_old_cache_is_served_as_stale(self):
        cf.refresh(['AAPL'], self.root)
        old = time.time() - (cf.FACTS_TTL_HOURS + 1) * 3600
        os.utime(self.root / 'CIK0000320193.parquet', (old, old))
        self.assertTrue(cf.facts('AAPL', self.root).attrs['stale'])

    def test_a_failed_ticker_map_refresh_keeps_the_cached_map(self):
        cf.tickers(self.root)
        old = time.time() - (cf.TICKERS_TTL_HOURS + 1) * 3600
        os.utime(self.root / 'company_tickers.json', (old, old))
        self.bodies[cf.TICKERS] = urllib.error.URLError('refused')
        self.assertEqual(cf.tickers(self.root)['AAPL'], APPLE)
        (self.root / 'company_tickers.json').unlink()
        with self.assertRaises(urllib.error.URLError):
            cf.tickers(self.root)


class Bulk(Base):
    def zip(self) -> Path:
        path = self.cache / 'companyfacts.zip'
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as z:
            z.writestr('CIK0000320193.json', FACTS)
            z.writestr('CIK0000789019.json', json.dumps({'cik': 789019, 'facts': {}}))  # a filer with no facts
            z.writestr('CIK0001067983.json', b'{not json')
            z.writestr('README.txt', 'not a company')
        path.write_bytes(buf.getvalue())
        return path

    def test_the_bulk_zip_fills_the_cache_and_reports_bad_members(self):
        out = cf.refresh_bulk(self.zip(), root=self.root)
        self.assertEqual((out['outcome'], out['written'], out['empty'], out['failed']), ('partial', 1, 1, 1))
        self.assertIn('CIK0001067983.json', out['failed_members'])
        self.assertEqual(cf.facts(APPLE, self.root).attrs['source_url'], cf.BULK + '#CIK0000320193.json')
        k = cf.known(APPLE, 'AccountsPayableCurrent', '2018-11-04', root=self.root)
        self.assertEqual(k.loc[k['end'] == '2017-09-30', 'val'].item(), 49_049_000_000)
        r = self.receipts()[-1]
        self.assertEqual((r['route'], r['written'], len(r['raw_sha256'])), ('bulk', 1, 64))
        self.assertEqual(self.calls, [])                          # a given zip is not downloaded

    def test_a_cik_filter_keeps_only_those_companies(self):
        out = cf.refresh_bulk(self.zip(), ciks=[789019], root=self.root)
        self.assertEqual((out['written'], out['empty'], out['failed']), (0, 1, 0))
        self.assertFalse((self.root / 'CIK0000320193.parquet').exists())


if __name__ == '__main__':
    unittest.main()

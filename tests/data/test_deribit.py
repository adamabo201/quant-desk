"""Deribit DVOL and option snapshots (lab.data.deribit, #2468): parsing, the open-candle rule, paging, incremental
refresh and revisions, the failed, error, budget and stale paths, the public-only guard and the receipts. Fixtures
are real responses fetched 2026-11-13 14:20 UTC: DVOL daily candles for the last week (BTC, ETH; the last row is
2026-11-13's open candle) and BTC's five oldest (2021-03-24 on), and option book summaries sliced to eight BTC and
four ETH options. The paging test adds a ``continuation`` to the recent page. The network is never touched."""
import copy
import io
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.parse
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from lab.data import deribit, loaders, receipts

FIX = Path(__file__).resolve().parents[1] / 'fixtures' / 'deribit'


def _load(name: str) -> dict:
    return json.loads((FIX / name).read_text())


RECENT = {'BTC': _load('dvol_BTC_recent.json'), 'ETH': _load('dvol_ETH_recent.json')}
OLDEST = _load('dvol_BTC_oldest.json')
BOOK = {'BTC': _load('book_BTC_option.json'), 'ETH': _load('book_ETH_option.json')}
NOW = datetime(2026, 11, 13, 14, 20, 29, tzinfo=timezone.utc)
OLDEST_END = OLDEST['result']['data'][-1][0]


class _NoWait:
    def wait(self):
        pass


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)
        self.calls, self.now, self.error = [], NOW, None
        self.recent = copy.deepcopy(RECENT)
        for p in (patch.object(deribit, '_get', side_effect=self.get), patch.object(deribit, '_now', lambda: self.now),
                  patch.object(deribit, '_LIMIT', _NoWait()), patch.object(loaders, 'CACHE', self.cache),
                  patch.dict(os.environ, {'LAB_DATA_RECEIPTS': '1'})):
            p.start()
            self.addCleanup(p.stop)

    def get(self, url):
        self.calls.append(url)
        if self.error:
            raise self.error
        parsed = urllib.parse.urlparse(url)
        method, q = parsed.path.rsplit('/', 1)[1], dict(urllib.parse.parse_qsl(parsed.query))
        if method == 'get_book_summary_by_currency':
            body = BOOK[q['currency']]
        elif int(q['start_timestamp']) > 0 or 'error' in self.recent[q['currency']]:   # incremental: the last week
            body = self.recent[q['currency']]
        elif int(q['end_timestamp']) <= OLDEST_END:       # the backfill's second, oldest page
            body = OLDEST
        else:                                             # the backfill's first page, pointing back
            body = copy.deepcopy(self.recent[q['currency']])
            body['result']['continuation'] = OLDEST_END
        return json.dumps(body).encode()

    def receipts(self):
        return receipts.read(self.cache / 'receipts', kind=deribit.RECEIPT_KIND)

    def path(self, coin='BTC'):
        return deribit._dvol_path(self.cache / 'deribit', coin)


class Parsing(unittest.TestCase):
    def test_dvol_rows_are_daily_percent_candles_final_a_day_after_their_start(self):
        df = deribit.parse_dvol(RECENT['BTC']['result']['data'])
        self.assertEqual(list(df.columns), [*deribit.DVOL_COLUMNS, 'available_at'])
        self.assertEqual(len(df), 7)
        self.assertEqual(str(df.index[-1].date()), '2026-11-13')
        self.assertEqual(df['close'].iloc[-1], 39.82)
        self.assertTrue((df['available_at'] == (df.index + pd.Timedelta(days=1)).tz_localize('UTC')).all())

    def test_a_malformed_or_intraday_row_raises(self):
        with self.assertRaises(ValueError):
            deribit.parse_dvol([[1794528000000, 1.0, 2.0, 0.5]])
        with self.assertRaises(ValueError):
            deribit.parse_dvol([[1794528000000 + 3_600_000, 1.0, 2.0, 0.5, 1.5]])
        with self.assertRaises(ValueError):
            deribit.parse_dvol([])

    def test_book_rows_carry_expiry_strike_type_and_their_own_time(self):
        df = deribit.parse_book(BOOK['BTC']['result'])
        self.assertEqual(list(df.columns), list(deribit.OPTION_COLUMNS))
        self.assertEqual(len(df), 8)
        row = df.set_index('instrument_name').loc['BTC-20NOV26-66000-C']
        self.assertEqual(row['expiry'], pd.Timestamp('2026-11-20 08:00', tz='UTC'))
        self.assertEqual((row['strike'], row['option_type'], row['mark_iv']), (66000.0, 'call', 42.25))
        self.assertEqual(row['as_of'], pd.Timestamp(1794579629824, unit='ms', tz='UTC'))
        self.assertEqual(int(df['bid_price'].isna().sum()), 1)   # a one-sided book is kept, its bid missing
        self.assertTrue(df['expiry'].is_monotonic_increasing)

    def test_an_unparsed_instrument_raises(self):
        bad = [dict(BOOK['BTC']['result'][0], instrument_name='BTC-PERPETUAL')]
        with self.assertRaises(ValueError):
            deribit.parse_book(bad)


class OpenCandle(Base):
    def test_todays_unfinished_candle_is_never_stored_or_returned_as_final(self):
        res = deribit.refresh_dvol(('BTC',))
        self.assertEqual(res['outcome'], 'ok')
        btc = res['coins']['BTC']
        self.assertEqual(btc['last'], '2026-11-12')
        self.assertEqual(btc['open_candle'], {'day': '2026-11-13', 'close': 39.82,
                                              'final_at': '2026-11-14T00:00:00+00:00'})
        self.assertNotIn(pd.Timestamp('2026-11-13'), pd.read_parquet(self.path()).index)
        df = deribit.dvol('BTC')
        self.assertEqual(str(df.index.max().date()), '2026-11-12')
        self.assertEqual((df.attrs['lag_days'], df.attrs['stale']), (0, False))

    def test_a_cached_open_candle_is_not_read_before_its_day_closes(self):
        deribit._store(self.path(), deribit.parse_dvol(RECENT['BTC']['result']['data']))
        self.assertEqual(str(deribit.dvol('BTC').index.max().date()), '2026-11-12')
        self.now = datetime(2026, 11, 14, 0, 0, 1, tzinfo=timezone.utc)
        self.assertEqual(str(deribit.dvol('BTC').index.max().date()), '2026-11-13')

    def test_the_candle_is_stored_once_its_day_has_closed(self):
        self.now = datetime(2026, 11, 14, 0, 5, tzinfo=timezone.utc)
        res = deribit.refresh_dvol(('BTC',))
        self.assertEqual(res['coins']['BTC']['last'], '2026-11-13')
        self.assertNotIn('open_candle', res['coins']['BTC'])


class Refresh(Base):
    def test_backfill_follows_continuation_and_reports_the_gap_between_the_slices(self):
        res = deribit.refresh_dvol(('BTC',))
        btc = res['coins']['BTC']
        self.assertEqual((btc['requests'], btc['rows'], btc['first']), (2, 11, '2021-03-24'))
        span = (pd.Timestamp('2026-11-12') - pd.Timestamp('2021-03-24')).days + 1
        self.assertEqual(btc['gaps'], span - 11)
        q = [dict(urllib.parse.parse_qsl(urllib.parse.urlparse(u).query)) for u in self.calls]
        self.assertEqual([x['resolution'] for x in q], ['1D', '1D'])
        self.assertEqual(int(q[1]['end_timestamp']), OLDEST_END)

    def test_incremental_refresh_refetches_the_overlap_and_counts_revisions(self):
        deribit.refresh_dvol(('BTC',))
        self.now += timedelta(hours=1)
        self.recent['BTC']['result']['data'][2][4] += 0.5            # Deribit changed a final candle's close
        res = deribit.refresh_dvol(('BTC',))['coins']['BTC']
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.calls[-1]).query))
        self.assertEqual(int(q['start_timestamp']), deribit._ms(pd.Timestamp('2026-11-05', tz='UTC')))
        self.assertEqual((res['requests'], res['added'], res['revised'], res['rows']), (1, 0, 1, 11))
        self.assertEqual(deribit.dvol('BTC').loc['2026-11-09', 'close'], 39.87 + 0.5)

    def test_both_coins_by_default(self):
        res = deribit.refresh_dvol()
        self.assertEqual(sorted(res['coins']), ['BTC', 'ETH'])
        self.assertEqual(deribit.dvol('ETH').loc['2026-11-12', 'close'], RECENT['ETH']['result']['data'][-2][4])


class Failures(Base):
    def test_a_failed_fetch_keeps_the_good_cache_and_turns_stale(self):
        deribit.refresh_dvol(('BTC',))
        before = self.path().read_bytes()
        self.now += timedelta(days=2)
        self.error = urllib.error.URLError('timed out')
        res = deribit.refresh_dvol(('BTC',))
        self.assertEqual(res['outcome'], 'failed')
        self.assertEqual(res['coins']['BTC']['cache_rows'], 11)
        self.assertEqual(self.path().read_bytes(), before)
        df = deribit.dvol('BTC')
        self.assertEqual(len(df), 11)
        self.assertTrue(df.attrs['stale'])
        self.assertEqual((df.attrs['lag_days'], df.attrs['last_outcome']), (2, 'failed'))

    def test_an_error_body_is_a_failure_and_never_an_empty_frame(self):
        self.error = None
        with patch.object(deribit, '_get', return_value=json.dumps(
                {'jsonrpc': '2.0', 'error': {'code': 10028, 'message': 'too_many_requests'}}).encode()):
            res = deribit.refresh_dvol(('BTC',))
        self.assertIn('10028', res['coins']['BTC']['error'])
        self.assertFalse(self.path().exists())
        with self.assertRaises(LookupError):
            deribit.dvol('BTC')

    def test_a_testnet_answer_is_refused(self):
        body = dict(RECENT['BTC'], testnet=True)
        with patch.object(deribit, '_get', return_value=json.dumps(body).encode()):
            self.assertEqual(deribit.refresh_dvol(('BTC',))['outcome'], 'failed')

    def test_a_spent_budget_writes_nothing(self):
        res = deribit.refresh_dvol(('BTC',), budget=1)
        self.assertEqual(res['outcome'], 'failed')
        self.assertIn('budget', res['coins']['BTC']['error'])
        self.assertFalse(self.path().exists())

    def test_one_coin_failing_is_partial(self):
        deribit.refresh_dvol(('BTC',))
        self.recent['ETH'] = {'jsonrpc': '2.0', 'error': {'code': 11050, 'message': 'bad_request'}}
        res = deribit.refresh_dvol()
        self.assertEqual((res['outcome'], res['coins']['ETH']['outcome']), ('partial', 'failed'))


class PublicOnly(Base):
    def test_only_the_two_public_reads_can_be_called(self):
        for method in ('buy', 'private/get_positions', 'get_order_book'):
            with self.assertRaises(ValueError):
                deribit._call(method)
        self.assertEqual(self.calls, [])
        deribit.refresh_dvol(('BTC',))
        deribit.refresh_options(('BTC',))
        for url in self.calls:
            method = urllib.parse.urlparse(url).path.rsplit('/', 1)[1]
            self.assertTrue(url.startswith(deribit.BASE))
            self.assertIn(method, deribit.METHODS)
        self.assertNotIn('Authorization', loaders.UA)


class Options(Base):
    def test_snapshot_is_stored_by_its_own_time_and_read_back(self):
        res = deribit.refresh_options()
        self.assertEqual(res['outcome'], 'ok')
        self.assertEqual((res['coins']['BTC']['rows'], res['coins']['ETH']['rows']), (8, 4))
        df = deribit.options('BTC')
        self.assertEqual(df.attrs['as_of'], '2026-11-13T14:20:29.824000+00:00')
        self.assertFalse(df.attrs['stale'])
        self.now += timedelta(hours=2)
        self.assertTrue(deribit.options('BTC').attrs['stale'])
        with self.assertRaises(LookupError):
            deribit.options('BTC', at='2026-11-13 14:00')

    def test_a_failed_snapshot_writes_nothing(self):
        self.error = urllib.error.HTTPError(deribit.BASE, 429, 'Too Many Requests', {}, None)
        res = deribit.refresh_options(('BTC',))
        self.assertEqual(res['outcome'], 'failed')
        with self.assertRaises(LookupError):
            deribit.options('BTC')


class Receipts(Base):
    def test_each_refresh_appends_one_receipt(self):
        deribit.refresh_dvol(('BTC',))
        self.error = urllib.error.URLError('down')
        deribit.refresh_options(('BTC',))
        got = self.receipts()
        self.assertEqual([(r['symbol'], r['outcome']) for r in got], [('dvol', 'ok'), ('options', 'failed')])
        self.assertEqual(got[0]['source']['tier'], 1)
        self.assertEqual(got[0]['coins']['BTC']['open_candle']['day'], '2026-11-13')
        state = json.loads((self.cache / 'deribit' / 'state.json').read_text())
        self.assertEqual(state['options']['last_outcome'], 'failed')
        self.assertNotIn('last_clean_refresh', state['options'])

    def test_receipts_off_writes_none(self):
        with patch.dict(os.environ, {'LAB_DATA_RECEIPTS': '0'}):
            deribit.refresh_dvol(('BTC',))
        self.assertEqual(self.receipts(), [])


class Cli(Base):
    def test_refresh_then_show(self):
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(deribit.main(['refresh', 'dvol', '--currency', 'BTC']), 0)
            self.assertEqual(deribit.main(['show', 'dvol', '--currency', 'BTC']), 0)
        self.assertIn('"last_day": "2026-11-12"', out.getvalue())


if __name__ == '__main__':
    unittest.main()

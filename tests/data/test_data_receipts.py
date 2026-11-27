"""Source receipts for lab.data.loaders (#371): the frames stay exactly develop's, and each receipt records its case.

Every parity scenario runs the same synthetic responses through develop's lab/data.py (frozen verbatim at 25625da in
tests/fixtures/data_receipts, checked against its git blob id) and through this branch's, each on its own temporary
cache, and asserts the returned frames are identical (values, dtypes, index, column order, duplicates) before it reads
the receipts. No network: urllib.request.urlopen is scripted; the clock and the retry sleeps are pinned."""
import contextlib
import contextvars
import errno
import fcntl
import hashlib
import io
import json
import logging
import os
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import types
import unittest
import urllib.error
import urllib.parse
import warnings
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.trading import safety
from lab.data import loaders as data, receipts as rx

REPO = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).parents[1] / 'fixtures' / 'data_receipts'
DEVELOP_SOURCE = FIXTURES / 'lab_data_develop_25625da.py.txt'
DEVELOP_BLOB = '3b407d2723640c5f45a10688cde4ac10cff10b78'   # git rev-parse 25625da:lab/data.py
NOW = 1790000000.0   # 2026-09-21T14:13:20Z, the pinned clock
HOUR = 3600.0
TEST_KEYS = ('PKTESTRECEIPTS', 'test-receipts-secret')   # never real: the Alpaca fallback only needs a pair


def _develop_module():
    src = DEVELOP_SOURCE.read_bytes()
    blob = hashlib.sha1(b'blob %d\0' % len(src) + src).hexdigest()
    if blob != DEVELOP_BLOB:
        raise AssertionError(f'the develop reference changed: blob {blob}')
    mod = types.ModuleType('lab._data_develop_25625da')
    # The frozen copy's one relative import (``from . import safety`` in ``_alpaca``) finds lab/trading/safety.py, its
    # home since reorganization phase C13; the copy's bytes stay as recorded.
    mod.__package__, mod.__file__ = 'lab.trading', str(DEVELOP_SOURCE)
    exec(compile(src, str(DEVELOP_SOURCE), 'exec'), mod.__dict__)
    return mod


DEVELOP = _develop_module()


# ------------------------------------------------------------------ synthetic providers

def http_error(code, url='https://example.invalid/'):
    return urllib.error.HTTPError(url, code, 'scripted', {}, io.BytesIO(b''))


def down(*_):
    return http_error(500)


def ny(stamp):
    """A New York wall time ('YYYY-MM-DD' at 09:30, or 'YYYY-MM-DD HH:MM') as Yahoo's epoch seconds."""
    return int(pd.Timestamp(stamp if ' ' in stamp else f'{stamp} 09:30', tz='America/New_York').timestamp())


def yahoo_body(symbol, stamps, close, adjclose=None, dividends=(), currency='USD'):
    def around(d):
        return [None if c is None else c + d for c in close]
    return {'chart': {'result': [{
        'meta': {'currency': currency, 'symbol': symbol, 'exchangeName': 'PCX', 'instrumentType': 'ETF',
                 'exchangeTimezoneName': 'America/New_York', 'dataGranularity': '1d'},
        'timestamp': [ny(s) for s in stamps],
        'events': {'dividends': {str(ny(d)): {'amount': a, 'date': ny(d)} for d, a in dividends}},
        'indicators': {'quote': [{'open': around(-0.5), 'high': around(1.0), 'low': around(-1.0), 'close': list(close),
                                  'volume': [1000 + i for i in range(len(close))]}],
                       'adjclose': [{'adjclose': list(close if adjclose is None else adjclose)}]}}], 'error': None}}


def kline(day, close):
    t = int(pd.Timestamp(day, tz='UTC').timestamp() * 1000)
    return [t, f'{close - 1}', f'{close + 2}', f'{close - 2}', f'{close}', '10.5', t + 86399999, '1000.0', 42, '5.0',
            '500.0', '0']


def utc_days(first, n):
    return [d.strftime('%Y-%m-%d') for d in pd.date_range(first, periods=n, freq='D')]


def alpaca_bar(stamp, close):
    return {'t': stamp, 'o': close - 1, 'h': close + 2, 'l': close - 2, 'c': close, 'v': 12.5, 'n': 7, 'vw': close}


class Script:
    """A scripted urlopen: each provider is a function of (symbol, query) returning a body or an exception. It keeps
    the exact bytes it served, and ``mode`` lets a scenario change the providers' answers between loads."""

    def __init__(self, yahoo=down, binance=down, iex=down, crypto=down, mirror=None):
        self.yahoo, self.binance, self.iex, self.crypto = yahoo, binance, iex, crypto
        self.mirror = mirror or binance   # data-api.binance.vision answers as api.binance.com unless scripted apart
        self.mode, self.served = 0, []

    def __call__(self, req, timeout=None):
        url = getattr(req, 'full_url', req)
        parts = urllib.parse.urlsplit(url)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(parts.query).items()}
        if parts.netloc == 'query1.finance.yahoo.com':
            out = self.yahoo(self, parts.path.rsplit('/', 1)[1], q)
        elif parts.netloc == 'api.binance.com':
            out = self.binance(self, q['symbol'], q)
        elif parts.netloc == 'data-api.binance.vision':
            out = self.mirror(self, q['symbol'], q)
        elif parts.path == '/v2/stocks/bars':
            out = self.iex(self, q['symbols'], q)
        elif parts.path == '/v1beta3/crypto/us/bars':
            out = self.crypto(self, q['symbols'], q)
        else:
            raise AssertionError(f'unscripted {url}')
        if isinstance(out, BaseException):
            raise out
        body = json.dumps(out).encode()
        self.served.append((url, body))
        return io.BytesIO(body)


# ------------------------------------------------------------------ the parity harness

class ReceiptsTest(unittest.TestCase):
    """Each test here turns a DeprecationWarning issued in lab.data.receipts into an error (#390 review: numpy 2.5
    deprecated ``datetime64 + 1``, and a run of this module printed it hundreds of times without failing). The hook's
    guard catches that error, so the receipt is lost: the tests that read it fail, and so does the healthy faults run,
    which allows no warning."""

    def setUp(self):
        super().setUp()
        self.enterContext(warnings.catch_warnings())
        warnings.filterwarnings('error', category=DeprecationWarning, module=r'lab\.data\.receipts\Z')


class Parity(ReceiptsTest):
    def both(self, script, scenario, receipts='1', extra=()):
        """Run ``scenario(mod, cache, script)`` on develop's module and on this branch's, each with a fresh script
        and cache; assert every result is identical; return the branch's results (its cache stays for the test)."""
        results = {}
        for name, mod in (('develop', DEVELOP), ('branch', data)):
            cache = Path(self.enterContext(tempfile.TemporaryDirectory()))
            net = script()
            with contextlib.ExitStack() as stack:
                for p in [patch.object(mod, 'CACHE', cache), patch.object(mod, '_BLOCKED', set()), patch.object(mod, '_YAHOO_DOWN', [0.0], create=True), patch.object(mod, 'YAHOO_BACKOFF_HOURS', 0, create=True),
                          patch('urllib.request.urlopen', net), patch('time.sleep'),
                          patch('time.time', return_value=NOW),
                          patch.object(safety, 'market_data_keys', return_value=TEST_KEYS),
                          patch.dict(os.environ, {'LAB_DATA_RECEIPTS': receipts}),
                          *(extra if mod is data else ())]:
                    stack.enter_context(p)
                results[name] = scenario(mod, cache, net)
            if name == 'branch':
                self.cache, self.net = cache, net
        self.assertEqual(len(results['develop']), len(results['branch']))
        for a, b in zip(results['develop'], results['branch']):
            self.assertSame(a, b)
        return results['branch']

    def assertSame(self, a, b):
        if isinstance(a, BaseException) or isinstance(b, BaseException):
            self.assertIs(type(a), type(b))
            self.assertEqual(str(a), str(b))
        elif isinstance(a, dict):
            self.assertEqual(list(a), list(b))
            for k in a:
                self.assertSame(a[k], b[k])
        else:
            self.assertIsInstance(b, type(a))
            pd.testing.assert_frame_equal(b, a, check_exact=True)   # dtypes, index, columns, order, values
            self.assertEqual((str(b.index.dtype), b.index.name, list(b.columns)),
                             (str(a.index.dtype), a.index.name, list(a.columns)))
            self.assertEqual(rx.frame_sha256(b), rx.frame_sha256(a))

    @property
    def root(self):
        return self.cache / 'receipts'

    def receipts(self, **kw):
        return rx.read(self.root, **kw)


def call(mod, symbol, refresh=True):
    try:
        return mod.bars(symbol, refresh)
    except Exception as e:  # noqa: BLE001 - compared by type and message
        return e


def age(cache, symbol, hours):
    path = cache / (symbol.replace('/', '-') + '.parquet')
    os.utime(path, (NOW - hours * HOUR, NOW - hours * HOUR))


SPY_STAMPS = ['2026-03-02', '2026-03-03', '2026-03-04', '2026-03-05', '2026-03-06', '2026-03-09',
              '2026-03-09 16:00']   # the last date twice: Yahoo's live-day row


def spy_primary(net, symbol, q):
    close = [100.0, 101.0, None, 103.0, 104.0, 105.0, 105.5]
    adj = [98.0, 98.98, None, 103.0, 104.0, 105.0, 105.5]   # dividend on 03-05: factor 0.98 before it
    return yahoo_body(symbol, SPY_STAMPS, close, adj, dividends=[('2026-03-05', 2.0)])


class YahooAndAlpacaEquities(Parity):
    def test_yahoo_rows_dropped_and_adjustment_inputs_are_kept(self):
        [df] = self.both(lambda: Script(yahoo=spy_primary), lambda mod, cache, net: [call(mod, 'SPY')])
        [r] = self.receipts(kind='bars')
        self.assertEqual((r['schema'], r['outcome'], r['symbol']), (rx.SCHEMA, 'fetched', 'SPY'))
        self.assertEqual((r['source']['key'], r['source']['fallback_used'], r['source']['quote_currency']),
                         ('yahoo', False, 'USD'))
        self.assertEqual(r['source']['entitlement']['data_rights'], 'unknown')
        self.assertEqual(r['currency']['mismatch'], False)
        [page] = r['attempts'][0]['pages']
        url, body = self.net.served[0]
        self.assertEqual((page['url'], page['sha256'], page['bytes'], page['rows']),
                         (url, hashlib.sha256(body).hexdigest(), len(body), 7))
        self.assertIn('period1=0', page['url'])   # the request parameters as sent
        steps = {t['step']: t for t in r['transformations']}
        self.assertEqual((steps['dedupe']['rows_dropped'], steps['dedupe']['dates']), (1, ['2026-03-09']))
        self.assertEqual((steps['drop_null']['rows_dropped'], steps['drop_null']['dates']), (1, ['2026-03-04']))
        self.assertEqual(steps['imputation'], rx.NO_IMPUTATION)
        adj = r['adjustment']
        self.assertEqual((adj['inferred_steps'], adj['inferred_steps_listed'][0][0], adj['factor_first'],
                          adj['factor_last']), (1, '2026-03-05', 0.98, 1.0))
        self.assertEqual(adj['events']['dividends_listed'], [['2026-03-05', 2.0]])
        inputs = rx.adjustment_inputs(self.root, r)   # the per-row inputs, from the retained raw page
        self.assertTrue(np.array_equal((inputs['close'] * inputs['factor']).to_numpy(), df['close'].to_numpy()))
        self.assertEqual(inputs['close'].iloc[0], 100.0)
        self.assertEqual(rx.raw_page(self.root, page['sha256']), body)
        self.assertEqual((r['output']['sha256'], r['output']['rows']), (rx.frame_sha256(df), 5))
        self.assertEqual((r['coverage']['first'], r['coverage']['last'], r['coverage']['duplicate_dates']),
                         ('2026-03-02', '2026-03-09', 0))
        nyse = r['coverage']['nyse_sessions']
        self.assertEqual((nyse['missing'], nyse['missing_listed']), (1, ['2026-03-04']))   # the dropped null row
        self.assertEqual(rx.provenance(self.root, self.cache / 'SPY.parquet')['receipt'], r['id'])

    def test_yahoo_down_falls_back_to_alpaca_sip_ending_15_minutes_back_and_says_so(self):
        def alpaca(net, symbol, q):
            return {'bars': {symbol: [alpaca_bar('2026-03-02T05:00:00Z', 100.0),
                                      alpaca_bar('2026-03-03T05:00:00Z', 101.0)]}, 'next_page_token': None}
        [df] = self.both(lambda: Script(iex=alpaca), lambda mod, cache, net: [call(mod, 'SPY')])
        [r] = self.receipts()
        failed, used = r['attempts']
        self.assertEqual((failed['source'], failed['ok'], failed['pages']), ('yahoo', False, []))
        self.assertIn('HTTPError', failed['error'])
        self.assertEqual((used['source'], used['ok'], len(used['pages'])), ('alpaca-sip', True, 1))
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(used['pages'][0]['url']).query))
        # The free plan serves SIP history only to a request ending 15 minutes or more back (#2465): NOW less 900 s.
        self.assertEqual((q['feed'], q['adjustment'], q['end']), ('sip', 'all', '2026-09-21T13:58:20Z'))
        self.assertEqual(data.sip_end(NOW), '2026-09-21T13:58:20Z')
        self.assertEqual(r['request']['configured_route'], ['yahoo', 'alpaca-sip', 'alpaca-iex'])
        self.assertEqual((r['source']['key'], r['source']['provider'], r['source']['fallback_used'],
                          r['source']['venue'], r['source']['quote_currency']),
                         ('alpaca-sip', 'alpaca', True, 'consolidated tape (SIP)', 'USD'))
        self.assertIn('unverified', r['source']['entitlement']['account_access'])
        self.assertEqual(r['adjustment'], rx.ADJUSTMENT['alpaca-sip'])
        self.assertIn('provider_adjustment', [t['step'] for t in r['transformations']])
        self.assertNotIn(TEST_KEYS[1], json.dumps(r))   # keys travel in headers; receipts keep URLs only
        self.assertNotIn(TEST_KEYS[0], json.dumps(r))

    def test_sip_refused_falls_back_to_iex_with_no_end_and_says_so(self):
        def alpaca(net, symbol, q):
            if q['feed'] == 'sip':
                return http_error(403)
            return {'bars': {symbol: [alpaca_bar('2026-03-02T05:00:00Z', 100.0)]}, 'next_page_token': None}
        [df] = self.both(lambda: Script(iex=alpaca), lambda mod, cache, net: [call(mod, 'SPY')])
        [r] = self.receipts()
        self.assertEqual([(a['source'], a['ok']) for a in r['attempts']],
                         [('yahoo', False), ('alpaca-sip', False), ('alpaca-iex', True)])
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(r['attempts'][2]['pages'][0]['url']).query))
        self.assertEqual(q['feed'], 'iex')
        self.assertNotIn('end', q)
        self.assertEqual((r['source']['key'], r['source']['venue']),
                         ('alpaca-iex', 'IEX (one exchange, not the consolidated tape)'))

    def test_an_alpaca_outage_is_not_retried_on_iex(self):
        [err] = self.both(lambda: Script(), lambda mod, cache, net: [call(mod, 'SPY')])
        self.assertIsInstance(err, urllib.error.HTTPError)
        [r] = self.receipts()
        self.assertEqual([(a['source'], a['ok']) for a in r['attempts']], [('yahoo', False), ('alpaca-sip', False)])

    def test_an_index_has_no_fallback_and_a_failed_load_still_leaves_a_receipt(self):
        [err] = self.both(lambda: Script(), lambda mod, cache, net: [call(mod, '^VIX')])
        self.assertIsInstance(err, urllib.error.HTTPError)
        [r] = self.receipts()
        self.assertEqual((r['outcome'], [a['source'] for a in r['attempts']]), ('raised', ['yahoo']))
        self.assertIn('HTTPError', r['error'])
        self.assertTrue(any('no fallback route' in n for n in r['notes']))
        self.assertEqual(r['request']['configured_route'], ['yahoo'])


class BinanceAndAlpacaCrypto(Parity):
    def test_binance_usdt_is_an_explicit_currency_mismatch(self):
        def binance(net, pair, q):
            return [kline(d, 100.0 + i) for i, d in enumerate(utc_days('2026-01-01', 5))]
        [df] = self.both(lambda: Script(binance=binance), lambda mod, cache, net: [call(mod, 'BTC/USD')])
        [r] = self.receipts()
        self.assertEqual((r['source']['key'], r['source']['instrument'], r['source']['quote_currency']),
                         ('binance', 'BTCUSDT', 'USDT'))
        cur = r['currency']
        self.assertEqual((cur['canonical_symbol'], cur['canonical_quote'], cur['source_quote'], cur['mismatch']),
                         ('BTC/USD', 'USD', 'USDT', True))
        self.assertIn('USDT prices are used as USD unchanged', cur['conversion'])
        self.assertEqual((r['coverage']['calendar'], r['coverage']['missing_days']), (rx.UTC_DAYS, 0))

    def test_binance_451_falls_back_to_alpaca_usd_without_a_mismatch(self):
        def crypto(net, symbol, q):
            return {'bars': {symbol: [alpaca_bar(f'{d}T00:00:00Z', 50.0) for d in utc_days('2026-01-01', 3)]},
                    'next_page_token': None}
        [df] = self.both(lambda: Script(binance=lambda *a: http_error(451), crypto=crypto),
                         lambda mod, cache, net: [call(mod, 'ETH/USD')])
        [r] = self.receipts()
        self.assertIn('451', r['attempts'][0]['error'])
        self.assertEqual((r['source']['key'], r['source']['fallback_used'], r['currency']['source_quote'],
                          r['currency']['mismatch']), ('alpaca-crypto', True, 'USD', False))

    def test_missing_and_duplicate_observations_across_pages(self):
        days = utc_days('2021-01-01', 1015)
        first = [kline(d, 100.0 + i) for i, d in enumerate(days[:1000])]
        # the second page repeats 990..999 (duplicates) and skips 1005..1009 (missing days)
        second = [kline(d, 100.0 + 990 + i) for i, d in enumerate(days[990:1005])] + \
            [kline(d, 2000.0 + i) for i, d in enumerate(days[1010:1015])]

        def binance(net, pair, q):
            return first if int(q['startTime']) == 0 else second
        [df] = self.both(lambda: Script(binance=binance), lambda mod, cache, net: [call(mod, 'SOL/USD')])
        self.assertTrue(df.index.has_duplicates)   # develop keeps them; so does this branch
        [r] = self.receipts()
        self.assertEqual([p['rows'] for p in r['attempts'][0]['pages']], [1000, 20])
        self.assertIn('startTime=0', r['attempts'][0]['pages'][0]['url'])
        cov = r['coverage']
        self.assertEqual((cov['duplicate_dates'], cov['duplicate_dates_listed'][0]), (10, days[990]))
        self.assertEqual((cov['missing_days'], cov['missing_days_listed']), (5, days[1005:1010]))

    def test_an_empty_page_mid_pagination_is_recorded(self):
        def crypto(net, symbol, q):
            token = q.get('page_token')
            if token is None:
                return {'bars': {symbol: [alpaca_bar(f'{d}T00:00:00Z', 10.0) for d in utc_days('2026-02-01', 3)]},
                        'next_page_token': 'a'}
            if token == 'a':
                return {'bars': {}, 'next_page_token': 'b'}   # the page for these days is missing
            return {'bars': {symbol: [alpaca_bar(f'{d}T00:00:00Z', 11.0) for d in utc_days('2026-02-07', 2)]},
                    'next_page_token': None}
        [df] = self.both(lambda: Script(binance=lambda *a: http_error(451), crypto=crypto),
                         lambda mod, cache, net: [call(mod, 'LINK/USD')])
        [r] = self.receipts()
        pages = r['attempts'][-1]['pages']
        self.assertEqual([(p['rows'], p['next_page_token']) for p in pages], [(3, True), (0, True), (2, False)])
        self.assertEqual((r['coverage']['missing_days'], r['coverage']['missing_days_listed']),
                         (3, ['2026-02-04', '2026-02-05', '2026-02-06']))


class CacheServed(Parity):
    def test_a_stale_legacy_cache_is_served_with_unknown_provenance(self):
        legacy = pd.DataFrame({f: [1.0, 2.0] for f in ('open', 'high', 'low', 'close', 'volume')},
                              index=pd.DatetimeIndex(['2026-03-02', '2026-03-03'], name='date'))

        def scenario(mod, cache, net):
            legacy.to_parquet(cache / 'QQQ.parquet')   # written before receipts existed
            age(cache, 'QQQ', 13)
            return [call(mod, 'QQQ', refresh=False)]
        [df] = self.both(lambda: Script(), scenario)
        [r] = self.receipts()
        self.assertEqual((r['outcome'], r['cache']['reason'], r['cache']['stale'], r['cache']['age_seconds']),
                         ('cache', 'all providers failed', True, 13 * HOUR))
        self.assertEqual(r['cache']['provenance']['status'], 'unknown')
        self.assertEqual((r['source']['key'], r['currency']['source_quote'], r['currency']['mismatch']),
                         ('unknown', 'unknown', None))
        self.assertEqual([(a['source'], a['ok']) for a in r['attempts']], [('yahoo', False), ('alpaca-sip', False)])
        self.assertIsNone(r['adjustment'])
        self.assertEqual(rx.provenance(self.root, self.cache / 'QQQ.parquet')['status'], 'unknown')

    def test_a_cache_written_under_a_receipt_links_it_when_served_stale_or_fresh(self):
        def binance(net, pair, q):
            if net.mode:
                return http_error(451)
            return [kline(d, 30.0 + i) for i, d in enumerate(utc_days('2026-01-01', 4))]

        def scenario(mod, cache, net):
            first = call(mod, 'ADA/USD')
            net.mode = 1                  # Binance now refuses and Alpaca crypto is down
            age(cache, 'ADA/USD', 20)
            stale = call(mod, 'ADA/USD', refresh=False)
            age(cache, 'ADA/USD', 1)
            fresh = call(mod, 'ADA/USD', refresh=False)
            return [first, stale, fresh]
        self.both(lambda: Script(binance=binance), scenario)
        fetched, stale, fresh = self.receipts()
        self.assertEqual((stale['cache']['reason'], stale['cache']['stale'], stale['cache']['age_seconds']),
                         ('all providers failed', True, 20 * HOUR))
        self.assertEqual((stale['cache']['provenance']['status'], stale['cache']['provenance']['receipt']),
                         ('receipt', fetched['id']))
        self.assertEqual((stale['source']['key'], stale['source']['via'], stale['currency']['mismatch']),
                         ('binance', 'cache', True))
        self.assertEqual((fresh['cache']['reason'], fresh['cache']['stale'], fresh['attempts']), ('fresh', False, []))
        self.assertEqual(fresh['cache']['provenance']['receipt'], fetched['id'])
        self.assertEqual(fresh['output']['sha256'], fetched['output']['sha256'])


class Revisions(Parity):
    def test_a_revised_page_between_two_loads_is_recorded_against_the_previous_receipt(self):
        def binance(net, pair, q):
            rows = [kline(d, 100.0 + i) for i, d in enumerate(utc_days('2026-01-01', 6))]
            if net.mode:
                rows[2] = kline('2026-01-03', 150.0)   # a revised observation
                rows.append(kline('2026-01-07', 200.0))
            return rows

        def scenario(mod, cache, net):
            first = call(mod, 'DOT/USD')
            net.mode = 1
            return [first, call(mod, 'DOT/USD')]
        self.both(lambda: Script(binance=binance), scenario)
        one, two = self.receipts()
        rev = two['revision']
        self.assertEqual((rev['revised'], rev['revised_listed'], rev['added'], rev['added_listed'], rev['removed']),
                         (1, ['2026-01-03'], 1, ['2026-01-07'], 0))
        self.assertAlmostEqual(rev['max_rel_close_revision'], 150.0 / 102.0 - 1)
        self.assertEqual((rev['previous_provenance']['status'], rev['previous_provenance']['receipt']),
                         ('receipt', one['id']))
        self.assertEqual((rev['pages']['previous_receipt'], rev['pages']['changed']), (one['id'], [0]))
        self.assertNotEqual(one['attempts'][0]['pages'][0]['sha256'], two['attempts'][0]['pages'][0]['sha256'])
        self.assertIsNone(one['revision'])   # no earlier cache
        self.assertEqual(len(self.receipts(symbol='DOT/USD')), 2)   # the first receipt is still there, unchanged

    def test_an_adjustment_change_between_two_loads_is_recorded(self):
        stamps = ['2026-03-02', '2026-03-03', '2026-03-04', '2026-03-05', '2026-03-06']
        close = [100.0, 101.0, 102.0, 103.0, 104.0]

        def yahoo(net, symbol, q):
            if not net.mode:
                return yahoo_body(symbol, stamps[:4], close[:4])
            adj = [c * 0.99 for c in close[:3]] + close[3:]   # a dividend on 03-05 re-adjusts the history
            return yahoo_body(symbol, stamps, close, adj, dividends=[('2026-03-05', 1.0)])

        def scenario(mod, cache, net):
            first = call(mod, 'IWM')
            net.mode = 1
            return [first, call(mod, 'IWM')]
        self.both(lambda: Script(yahoo=yahoo), scenario)
        one, two = self.receipts()
        self.assertEqual((one['adjustment']['inferred_steps'], one['adjustment']['events']['dividends']), (0, 0))
        change = two['adjustment']['changed_vs_previous']
        self.assertEqual((change['previous_receipt'], change['factor_changed'], change['events_added'],
                          change['events_removed']), (one['id'], True, ['2026-03-05'], []))
        self.assertEqual(two['adjustment']['inferred_steps_listed'][0][0], '2026-03-05')
        self.assertEqual((two['revision']['revised'], two['revision']['revised_listed'], two['revision']['added']),
                         (3, ['2026-03-02', '2026-03-03', '2026-03-04'], 1))
        self.assertEqual(two['adjustment']['events']['dividends_listed'], [['2026-03-05', 1.0]])


def weekdays(first, n):
    return [d.strftime('%Y-%m-%d') for d in pd.bdate_range(first, periods=n)]


class Panels(Parity):
    def test_panel_imputation_and_index_only_rows_are_listed(self):
        week = ['2026-01-20', '2026-01-21', '2026-01-22', '2026-01-23', '2026-01-26']   # 01-19: MLK day

        def yahoo(net, symbol, q):
            if symbol == '^VIX':
                return yahoo_body(symbol, ['2026-01-19', *week], [15.0, 16.0, 17.0, 18.0, 19.0, 20.0])
            if symbol == 'QQQ':
                return yahoo_body(symbol, [d for d in week if d != '2026-01-22'], [50.0, 51.0, 53.0, 54.0])
            return yahoo_body(symbol, week, [100.0, 101.0, 102.0, 103.0, 104.0])

        def scenario(mod, cache, net):
            return [mod.panel(['SPY', 'QQQ', '^VIX'], refresh=True),
                    mod.panel(['SPY', 'QQQ', '^VIX'], start='2026-01-21', refresh=True)]
        full, windowed = self.both(lambda: Script(yahoo=yahoo), scenario)
        bars = {r['symbol']: r for r in self.receipts(kind='bars')[:3]}
        p1, p2 = self.receipts(kind='panel')
        self.assertEqual({s: b['receipt'] for s, b in p1['bars'].items()}, {s: r['id'] for s, r in bars.items()})
        imp = p1['imputation']
        self.assertEqual((imp['rows_dropped'], imp['rows_dropped_listed']), (1, ['2026-01-19']))
        self.assertEqual(imp['symbols']['QQQ']['close_dates'], ['2026-01-22'])
        self.assertEqual((imp['symbols']['QQQ']['close'], imp['symbols']['QQQ']['volume_zeroed']), (1, 1))
        self.assertEqual(set(imp['symbols']), {'QQQ'})
        self.assertEqual(full['close'].loc['2026-01-22', 'QQQ'], 51.0)   # the filled cell the receipt names
        self.assertEqual(p1['output']['sha256']['close'], rx.frame_sha256(full['close']))
        self.assertEqual((p2['request']['start'], p2['output']['first'], p2['imputation']['rows_dropped']),
                         ('2026-01-21', '2026-01-21', 0))
        self.assertEqual(p2['output']['sha256']['close'], rx.frame_sha256(windowed['close']))

    def test_mixed_calendar_rows_dropped_by_alignment_are_listed(self):
        def yahoo(net, symbol, q):
            return yahoo_body(symbol, weekdays('2026-02-02', 6), [10.0, 11.0, 12.0, 13.0, 14.0, 15.0])

        def binance(net, pair, q):
            return [kline(d, 100.0 + i) for i, d in enumerate(utc_days('2026-02-02', 8))]
        [p] = self.both(lambda: Script(yahoo=yahoo, binance=binance),
                        lambda mod, cache, net: [mod.panel(['IBIT', 'BTC/USD'], refresh=True)])
        [r] = self.receipts(kind='panel')
        cal = r['calendar']
        self.assertEqual((cal['union_rows'], cal['rows_after_alignment'], cal['dropped_listed']),
                         (8, 6, ['2026-02-07', '2026-02-08']))
        self.assertEqual(r['bars']['BTC/USD']['receipt'], self.receipts(symbol='BTC/USD', kind='bars')[0]['id'])


class Store(Parity):
    def test_receipts_off_write_nothing_and_change_nothing(self):
        self.both(lambda: Script(yahoo=spy_primary), lambda mod, cache, net: [call(mod, 'SPY'),
                                                                               mod.panel(['SPY'], refresh=True)],
                  receipts='0')
        self.assertFalse(self.root.exists())

    def test_a_failing_receipt_never_changes_or_stops_the_load(self):
        broken = [patch.object(rx, 'append', side_effect=OSError('disk full')),
                  patch.object(rx, '_keep_raw', side_effect=OSError('disk full')),
                  patch.object(rx, '_revision', side_effect=ValueError('bug')),
                  patch.object(rx, '_nyse', side_effect=ValueError('bug'))]

        def scenario(mod, cache, net):
            return [call(mod, 'SPY'), call(mod, 'SPY'), mod.panel(['SPY'], refresh=True)]
        with self.assertLogs('lab.data.receipts', 'WARNING'):
            self.both(lambda: Script(yahoo=spy_primary), scenario, extra=broken)

    def test_cboe_histories_get_no_receipt(self):
        frame = data.parse_cboe_index('DATE,PUT\n' + '\n'.join(
            f'{d:%m/%d/%Y},{100 + i}' for i, d in enumerate(pd.bdate_range('2010-01-01', periods=25))))
        with tempfile.TemporaryDirectory() as tmp, patch.object(data, 'CACHE', Path(tmp)), \
                patch.object(data, '_cboe', return_value=frame), patch.dict(os.environ, {'LAB_DATA_RECEIPTS': '1'}):
            data.bars('cboe:PUT', refresh=True)
            self.assertFalse((Path(tmp) / 'receipts').exists())

    def test_the_log_is_append_only_and_rotates_within_its_bound(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        segments, current = {}, b''
        with patch.object(rx, 'LOG_SEGMENT_BYTES', 2000), patch.object(rx, 'LOG_SEGMENTS_KEPT', 2):
            for i in range(60):
                rx.append(root, {'kind': 'bars', 'symbol': 'X', 'n': i, 'pad': 'x' * 200})
                new = {}
                for p in root.glob('receipts-*.jsonl'):
                    body = p.read_bytes()
                    if p.name not in segments:
                        segments[p.name] = new[p.name] = body
                    self.assertEqual(segments[p.name], body)   # a renamed segment never changes
                log = (root / rx.LOG).read_bytes()
                if not log.startswith(current):   # rotated: the old log is now a segment, byte for byte
                    self.assertIn(current, new.values())
                current = log
                files = list(root.glob('*.jsonl'))
                self.assertLessEqual(len(files), 3)
                self.assertLessEqual(sum(p.stat().st_size for p in files), 3 * 2000)
        kept = [r['n'] for r in rx.read(root)]
        self.assertEqual(kept, list(range(kept[0], 60)))   # the newest, in order, none edited or lost in between
        self.assertGreater(kept[0], 0)                      # the oldest segments were deleted

    def test_a_torn_last_line_is_sealed_and_read_back_as_unreadable(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        rx.append(root, {'kind': 'bars', 'symbol': 'A'})
        with open(root / rx.LOG, 'ab') as f:
            f.write(b'{"kind":"bars","sym')   # a crash mid-append
        rx.append(root, {'kind': 'bars', 'symbol': 'B'})
        out = rx.read(root)
        self.assertEqual([r.get('symbol') for r in out], ['A', None, 'B'])
        self.assertEqual((out[1]['kind'], out[1]['line']), ('unreadable', 2))
        self.assertEqual(rx.read(root, symbol='B')[-1]['symbol'], 'B')
        self.assertIn(b'{"kind":"bars","sym\n', (root / rx.LOG).read_bytes())   # kept as it was

    def test_raw_bodies_stay_within_their_bound_and_hashes_outlive_them(self):
        def binance(net, pair, q):
            return [kline(d, 100.0 + net.mode) for d in utc_days('2026-01-01', 30)]

        def scenario(mod, cache, net):
            out = []
            for n in range(6):
                net.mode = n
                out.append(call(mod, 'XRP/USD'))
            return out
        with patch.object(rx, 'RAW_MAX_BYTES', 1500):
            self.both(lambda: Script(binance=binance), scenario)
        shas = [r['attempts'][0]['pages'][0]['sha256'] for r in self.receipts()]
        self.assertEqual(len(set(shas)), 6)
        kept = [s for s in shas if rx.raw_page(self.root, s) is not None]
        self.assertIn(shas[-1], kept)   # the newest load's page is never pruned
        self.assertLess(len(kept), 6)
        self.assertLessEqual(sum(p.stat().st_size for p in (self.root / 'raw').glob('*.gz')),
                             1500 + (self.root / 'raw' / f'{shas[-1]}.json.gz').stat().st_size)

    def test_an_oversized_receipt_keeps_its_counts_and_drops_its_lists(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with patch.object(rx, 'MAX_RECEIPT_BYTES', 600):
            rx.append(root, {'kind': 'bars', 'symbol': 'Y', 'coverage': {'missing_days': 500,
                                                                         'missing_days_listed': ['2026-01-01'] * 60}})
        [r] = rx.read(root)
        self.assertEqual((r['coverage']['missing_days'], r['coverage']['missing_days_listed']), (500, None))
        self.assertIn('truncated', r)

    def test_the_harness_fails_when_an_observer_edits_the_frame(self):
        real = rx._Load.observe_yahoo

        def edits(rec, res, raw, kept, factor):   # a broken hook: writes into the frame it was shown
            real(rec, res, raw, kept, factor)
            kept['close'] = kept['close'] * 1.0000001
        with self.assertRaises(AssertionError):
            self.both(lambda: Script(yahoo=spy_primary), lambda mod, cache, net: [call(mod, 'SPY')],
                      extra=[patch.object(rx._Load, 'observe_yahoo', edits)])

    def test_the_develop_reference_is_develops_file(self):
        src = DEVELOP_SOURCE.read_bytes()
        self.assertEqual(hashlib.sha1(b'blob %d\0' % len(src) + src).hexdigest(), DEVELOP_BLOB)

    def test_the_frame_hash_does_not_depend_on_the_index_unit(self):
        # A Yahoo frame is indexed in seconds, the same frame read back from parquet in milliseconds; the hash is
        # defined on nanoseconds (FRAME_HASH), whatever shortcut computes them.
        days = pd.DatetimeIndex(['1993-01-29', '2001-09-17', '2026-03-02'], name='date')
        ns = pd.DataFrame({'close': [1.0, np.nan, 3.5]}, index=days.as_unit('ns'))
        h = hashlib.sha256(json.dumps({'encoding': rx.FRAME_HASH, 'columns': ['close'], 'index_name': 'date',
                                       'rows': 3}, sort_keys=True).encode())
        h.update(days.as_unit('ns').asi8.astype('<i8').tobytes())
        h.update(np.array([1.0, np.nan, 3.5], dtype='<f8').tobytes())
        for unit in ('s', 'ms', 'us', 'ns'):
            df = pd.DataFrame({'close': [1.0, np.nan, 3.5]}, index=days.as_unit(unit))
            self.assertEqual(rx.frame_sha256(df), h.hexdigest(), unit)
        self.assertEqual(rx.frame_sha256(ns), h.hexdigest())

    def test_provenance_says_when_the_receipt_behind_a_cache_left_the_log(self):
        cache = Path(self.enterContext(tempfile.TemporaryDirectory()))
        root = cache / 'receipts'
        with patch.object(data, 'CACHE', cache), patch.object(data, '_BLOCKED', set()), patch.object(data, '_YAHOO_DOWN', [0.0]), patch.object(data, 'YAHOO_BACKOFF_HOURS', 0), \
                patch('urllib.request.urlopen', Script(binance=lambda net, pair, q: [
                    kline(d, 30.0 + i) for i, d in enumerate(utc_days('2026-01-01', 4))])), \
                patch.dict(os.environ, {'LAB_DATA_RECEIPTS': '1'}), \
                patch.object(rx, 'LOG_SEGMENT_BYTES', 8000), patch.object(rx, 'LOG_SEGMENTS_KEPT', 1):
            data.bars('ADA/USD', refresh=True)
            [r] = data.receipts(symbol='ADA/USD')
            self.assertEqual((data.provenance('ADA/USD')['status'], data.provenance('ADA/USD')['receipt']),
                             ('receipt', r['id']))
            for i in range(12):   # newer receipts of other loads push it out of the bounded log
                rx.append(root, {'kind': 'bars', 'symbol': 'OTHER', 'n': i, 'pad': 'x' * 1500})
            self.assertEqual(data.receipts(symbol='ADA/USD'), [])
            prov = data.provenance('ADA/USD')
            self.assertEqual((prov['status'], prov['receipt'], prov['cache_sha256']),
                             ('receipt_rotated', r['id'], r['output']['sha256']))
            self.assertIn('no longer in the log', prov['reason'])
            self.assertFalse(rx.in_log(root, r['id']))

    def test_a_receipt_that_could_not_be_appended_leaves_no_index_entry(self):
        cache = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with patch.object(data, 'CACHE', cache), patch('urllib.request.urlopen', Script(yahoo=spy_primary)), \
                patch.dict(os.environ, {'LAB_DATA_RECEIPTS': '1'}), \
                patch.object(rx, 'append', side_effect=OSError('disk full')), \
                self.assertLogs('lab.data.receipts', 'WARNING'):
            data.bars('SPY', refresh=True)
        self.assertFalse((cache / 'receipts' / 'current' / 'SPY.parquet.json').exists())
        with patch.object(data, 'CACHE', cache):
            self.assertEqual(data.provenance('SPY')['status'], 'unknown')   # never certified by a missing receipt

    def test_the_panel_receipt_links_each_frame_without_hashing_it_again(self):
        cache = Path(self.enterContext(tempfile.TemporaryDirectory()))
        real, calls = rx.frame_sha256, []

        def counted(df):
            calls.append(df.shape)
            return real(df)
        with patch.object(data, 'CACHE', cache), patch('urllib.request.urlopen', Script(yahoo=spy_primary)), \
                patch.dict(os.environ, {'LAB_DATA_RECEIPTS': '1'}):
            data.bars('SPY', refresh=True), data.bars('QQQ', refresh=True)
            with patch.object(rx, 'frame_sha256', counted):
                data.panel(['SPY', 'QQQ'])
        [p] = data_receipts_of(cache, 'panel')
        self.assertEqual(len(calls), 2 + 5)   # each cache hit hashed once by its bars receipt, then the 5 outputs
        bars = data_receipts_of(cache, 'bars')[-2:]
        self.assertEqual({s: b['receipt'] for s, b in p['bars'].items()}, {r['symbol']: r['id'] for r in bars})
        self.assertEqual({s: b['output_sha256'] for s, b in p['bars'].items()},
                         {r['symbol']: r['output']['sha256'] for r in bars})

    def test_the_log_bound_keeps_a_month_of_production_receipts(self):
        # One production pass (the hourly preview's 51 refetches and 4 panel receipts: tests of #390, synthetic pages
        # of production's shape) appends ~300 KB; a day has ~25 passes (24 previews, the open and crypto sessions).
        per_day = 25 * 300_000
        self.assertGreaterEqual(rx.LOG_SEGMENTS_KEPT * rx.LOG_SEGMENT_BYTES / per_day, 30)   # right after a rotation
        self.assertEqual((rx.LOG_SEGMENTS_KEPT + 1) * rx.LOG_SEGMENT_BYTES, 256 * 2 ** 20)    # the declared bound
        self.assertEqual(rx.RAW_MAX_BYTES, 96 * 2 ** 20)

    def test_receipts_returns_the_newest_1000_unless_asked_for_all(self):
        # A full log (256 MiB) parses to over 1 GB, the service's memory limit (#390 review): a reader that passes
        # nothing gets the newest READ_LIMIT matches; limit=None is the explicit whole-log read for tooling.
        cache = Path(self.enterContext(tempfile.TemporaryDirectory()))
        root = cache / 'receipts'
        root.mkdir()
        (root / rx.LOG).write_bytes(b''.join(json.dumps({'kind': 'bars', 'symbol': 'A' if i % 2 else 'B', 'n': i})
                                             .encode() + b'\n' for i in range(2005)))
        with patch.object(data, 'CACHE', cache):
            self.assertEqual([r['n'] for r in data.receipts()], list(range(1005, 2005)))
            self.assertEqual([r['n'] for r in data.receipts(symbol='A')], list(range(1, 2005, 2))[-1000:])
            self.assertEqual([r['n'] for r in data.receipts(limit=3)], [2002, 2003, 2004])
            self.assertEqual(data.receipts(limit=0), [])
            self.assertEqual([r['n'] for r in data.receipts(limit=None)], list(range(2005)))
        self.assertEqual((rx.READ_LIMIT, len(rx.read(root))), (1000, 1000))


class Deprecations(ReceiptsTest):
    def test_an_equity_load_warns_nothing_from_this_module(self):
        # The NYSE session check added a bare 1 to a datetime64, which numpy 2.5 (CI's) deprecates and will reject.
        cache = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with warnings.catch_warnings(record=True) as seen, patch.object(data, 'CACHE', cache), \
                patch('urllib.request.urlopen', Script(yahoo=spy_primary)), \
                patch.dict(os.environ, {'LAB_DATA_RECEIPTS': '1'}):
            warnings.simplefilter('always')
            data.bars('SPY', refresh=True)
        self.assertEqual([f'{w.category.__name__}: {w.message}' for w in seen
                          if Path(w.filename).name == 'receipts.py'], [])
        [r] = rx.read(cache / 'receipts')
        self.assertEqual(r['coverage']['nyse_sessions']['missing_listed'], ['2026-03-04'])

    def test_a_deprecation_in_lab_data_receipts_is_an_error_in_these_tests(self):
        with self.assertRaises(DeprecationWarning):
            warnings.warn_explicit('probe', DeprecationWarning, rx.__file__, 1, module='lab.data.receipts')


def data_receipts_of(cache, kind):
    return rx.read(cache / 'receipts', kind=kind)


# ------------------------------------------------------------------ fault injection

class Boom:
    """Stands in for one name inside lab.data.receipts: any use of it raises."""

    def __init__(self, name):
        self.__dict__['_name'] = name

    def _boom(self, *args, **kwargs):
        raise RuntimeError(f"injected failure: {self.__dict__['_name']}")

    def __getattr__(self, attr):
        self._boom()

    __call__ = __getitem__ = __setitem__ = __delitem__ = __iter__ = __len__ = __contains__ = _boom
    __enter__ = __exit__ = __bool__ = __str__ = __format__ = __fspath__ = __index__ = __int__ = __float__ = _boom
    __add__ = __radd__ = __sub__ = __rsub__ = __mul__ = __rmul__ = __truediv__ = __rtruediv__ = _boom
    __floordiv__ = __lt__ = __le__ = __gt__ = __ge__ = _boom


def raiser(name):
    def boom(*args, **kwargs):
        raise RuntimeError(f'injected failure: {name}')
    return boom


FAULT_STAMPS = weekdays('2025-12-22', 30)


def fault_script():
    def yahoo(net, symbol, q):
        if net.mode or symbol in ('^VIX', 'IEF'):
            return http_error(503)
        close = [100.0 + i for i in range(len(FAULT_STAMPS))]
        return yahoo_body(symbol, FAULT_STAMPS, close, [c * (0.98 if i < 10 else 1.0) for i, c in enumerate(close)],
                          dividends=[(FAULT_STAMPS[10], 2.0)])

    def iex(net, symbol, q):
        return http_error(503) if net.mode else {
            'bars': {symbol: [alpaca_bar(f'{d}T05:00:00Z', 50.0 + i) for i, d in enumerate(FAULT_STAMPS)]},
            'next_page_token': None}

    def binance(net, pair, q):
        if net.mode or pair == 'ETHUSDT':
            return http_error(451)
        return [kline(d, 100.0 + i) for i, d in enumerate(utc_days('2025-12-01', 45))]

    def crypto(net, symbol, q):
        days = utc_days('2025-12-01', 45)
        return http_error(503) if net.mode else {
            'bars': {symbol: [alpaca_bar(f'{d}T00:00:00Z', 20.0 + i) for i, d in enumerate(days)]},
            'next_page_token': None}
    return Script(yahoo=yahoo, binance=binance, iex=iex, crypto=crypto)


def fault_scenario(mod, cache, net):
    """Every hook path: Yahoo fetch and refetch, the Alpaca IEF fallback, Binance, the 451 fallback to Alpaca crypto, an
    index with no fallback, fresh cache hits in a panel (mixed calendars, a start date), then every provider down: the
    stale-cache fallback, a load with no cache, and a refresh panel served from stale caches."""
    out = [call(mod, 'SPY'), call(mod, 'SPY'), call(mod, 'IEF'), call(mod, 'BTC/USD'), call(mod, 'ETH/USD'),
           call(mod, '^VIX'), mod.panel(['SPY', 'IEF', 'BTC/USD'], start='2026-01-05')]
    net.mode = 1
    age(cache, 'SPY', 20)
    age(cache, 'BTC/USD', 20)
    return out + [call(mod, 'SPY', refresh=False), call(mod, 'BTC/USD', refresh=False), call(mod, 'QQQ'),
                  mod.panel(['SPY', 'BTC/USD'], refresh=True)]


# What lab.data.loaders calls directly: thin wrappers around rx._guard (pinned below), so replacing one of them bypasses the
# guard by construction. _guard, _Null and _NULL are the pass-through itself. Everything else is injected.
HOOKS = ('recording', 'attempt', 'page', 'observe_yahoo', 'record_panel')
LOAD_HOOKS = ('__enter__', '__exit__', 'failed', 'served', 'fetched', 'written')
TRUSTED = ('_guard', '_Null', '_NULL')


class _Warnings(logging.Handler):
    def __init__(self):
        super().__init__(logging.WARNING)
        self.records = []

    def emit(self, record):
        self.records.append(record)


class Faults(Parity):
    def run_branch(self, overrides=(), setup=None):
        """The fault scenario on this branch's lab.data.loaders with small bounds (so rotation, truncation and raw pruning
        run too), in a fresh context and cache; returns (results, warning records)."""
        cache = Path(self.enterContext(tempfile.TemporaryDirectory()))
        net, seen = fault_script(), _Warnings()
        bounds = {'LOG_SEGMENT_BYTES': 3000, 'LOG_SEGMENTS_KEPT': 2, 'RAW_MAX_BYTES': 4000, 'MAX_RECEIPT_BYTES': 3000}
        overrides = dict(overrides)
        logger = logging.getLogger('lab.data.receipts')
        logger.addHandler(seen)
        try:
            with contextlib.ExitStack() as stack:
                for p in [patch.object(data, 'CACHE', cache), patch.object(data, '_BLOCKED', set()), patch.object(data, '_YAHOO_DOWN', [0.0]), patch.object(data, 'YAHOO_BACKOFF_HOURS', 0),
                          patch('urllib.request.urlopen', net), patch('time.sleep'),
                          patch('time.time', return_value=NOW),
                          patch.object(safety, 'market_data_keys', return_value=TEST_KEYS),
                          patch.dict(os.environ, {'LAB_DATA_RECEIPTS': '1'}),
                          *[patch.object(rx, k, v) for k, v in bounds.items() if (rx, k) not in overrides]]:
                    stack.enter_context(p)
                for (target, name), value in overrides.items():
                    stack.enter_context(patch.object(target, name, value))
                if setup:
                    setup(cache)
                return contextvars.copy_context().run(fault_scenario, data, cache, net), seen.records
        finally:
            logger.removeHandler(seen)

    def develop(self):
        cache = Path(self.enterContext(tempfile.TemporaryDirectory()))
        net = fault_script()
        with patch.object(DEVELOP, 'CACHE', cache), patch.object(DEVELOP, '_BLOCKED', set()), \
                patch('urllib.request.urlopen', net), patch('time.sleep'), patch('time.time', return_value=NOW), \
                patch.object(safety, 'market_data_keys', return_value=TEST_KEYS):
            return fault_scenario(DEVELOP, cache, net)

    def assertAllSame(self, expected, got):
        self.assertEqual(len(expected), len(got))
        for a, b in zip(expected, got):
            self.assertSame(a, b)

    def test_the_hooks_are_thin_guarded_wrappers(self):
        allowed = {'_guard', '_NULL', '_recording', '_to_current', '_record_panel'}
        for name in HOOKS:
            self.assertLessEqual(set(getattr(rx, name).__code__.co_names), allowed, name)
        for name in LOAD_HOOKS:
            names = set(vars(rx._Load)[name].__code__.co_names)
            self.assertLessEqual(names, {'_guard', '_enter', '_exit', '_failed', '_served', '_fetched', '_written'},
                                 name)
        self.assertLessEqual(set(rx._guard.__code__.co_names), {'_warn', 'Exception'})

    def test_every_receipt_internal_raising_leaves_bars_and_panel_as_on_develop(self):
        expected = self.develop()
        healthy, warned = self.run_branch()
        self.assertAllSame(expected, healthy)
        self.assertEqual([r.getMessage() for r in warned], [])   # the healthy branch run warns about nothing
        injections = {}
        for name, value in vars(rx).items():
            if name.startswith('__') or name == 'annotations' or name in HOOKS + TRUSTED:
                continue
            injections[f'rx.{name}'] = {(rx, name): raiser(name) if callable(value) and not isinstance(value, type)
                                        and getattr(value, '__module__', None) == rx.__name__ else Boom(name)}
        for name, value in vars(rx._Load).items():
            if callable(value) and name not in LOAD_HOOKS:
                injections[f'_Load.{name}'] = {(rx._Load, name): raiser(f'_Load.{name}')}
        # the task's named failure points must be among them, and each must actually be hit
        must_warn = ('rx.enabled', 'rx._now_iso', 'rx.datetime', 'rx.time', 'rx.json', 'rx._encode', 'rx.os',
                     'rx.append', 'rx._write_atomic', 'rx._write_json', 'rx._keep_raw', 'rx.gzip', 'rx.hashlib',
                     'rx.frame_sha256', 'rx._frame_facts', 'rx._revision', 'rx._nyse', 'rx._CURRENT', 'rx._LOCK',
                     'rx._FRAMES', 'rx.pd', 'rx.np', 'rx._Load', 'rx._record_panel', 'rx._to_current',
                     '_Load._close', '_Load._enter', '_Load._exit', '_Load._served', '_Load._fetched',
                     '_Load._revise', '_Load._index', '_Load._failed', '_Load.page', '_Load.attempt',
                     '_Load.observe_yahoo', '_Load.__init__')
        for label, overrides in injections.items():
            with self.subTest(label):
                got, warned = self.run_branch(overrides)
                self.assertAllSame(expected, got)
                if label in must_warn:
                    self.assertTrue(warned, f'{label} was never hit')
        self.assertLessEqual(set(must_warn), set(injections))
        self.assertGreater(len(injections), 100)

    def test_real_write_failures_leave_bars_and_panel_as_on_develop(self):
        expected = self.develop()

        def not_a_directory(cache):
            (cache / 'receipts').write_text('a file where the receipts directory should be')

        def read_only(cache):
            (cache / 'receipts').mkdir()
            os.chmod(cache / 'receipts', 0o500)
            self.addCleanup(os.chmod, cache / 'receipts', 0o700)
            # Root (the cloud deploy-review run) ignores directory permissions, so the write this case injects never
            # fails there. Probe it, and skip only this case when the directory is still writable.
            probe = cache / 'receipts' / '.write-probe'
            try:
                probe.write_text('x')
            except OSError:
                return
            probe.unlink()
            raise unittest.SkipTest('directory permissions are not enforced for this user (root): no write failure to inject')
        for setup in (not_a_directory, read_only):
            with self.subTest(setup.__name__):
                got, warned = self.run_branch(setup=setup)
                self.assertAllSame(expected, got)
                self.assertTrue(warned)


# ------------------------------------------------------------------ threads

class Threads(ReceiptsTest):
    """In production the trader and the veto-scoring thread can load the same symbol at once (#390 review)."""

    def test_concurrent_writers_of_one_index_file_each_land(self):
        # Hold both threads between writing their temporary file and renaming it: with one shared temporary name the
        # second rename finds nothing (FileNotFoundError) and that load's index and raw pages are lost.
        cache = Path(self.enterContext(tempfile.TemporaryDirectory()))
        barrier, real_replace = threading.Barrier(2, timeout=10), os.replace

        def replace(src, dst, **kwargs):
            if str(dst).endswith(os.path.join('current', 'SPY.parquet.json')):
                barrier.wait()
            return real_replace(src, dst, **kwargs)
        seen, errors = _Warnings(), []
        logger = logging.getLogger('lab.data.receipts')
        logger.addHandler(seen)
        self.addCleanup(logger.removeHandler, seen)

        def load():
            try:
                data.bars('SPY', refresh=True)
            except Exception as e:  # noqa: BLE001
                errors.append(e)
        with patch.object(data, 'CACHE', cache), patch('urllib.request.urlopen', Script(yahoo=spy_primary)), \
                patch.dict(os.environ, {'LAB_DATA_RECEIPTS': '1'}), patch.object(rx.os, 'replace', replace):
            threads = [threading.Thread(target=load) for _ in range(2)]
            [t.start() for t in threads]
            [t.join(30) for t in threads]
        self.assertEqual((errors, [r.getMessage() for r in seen.records]), ([], []))
        root = cache / 'receipts'
        ids = [r['id'] for r in rx.read(root, kind='bars')]
        self.assertEqual(len(ids), 2)
        self.assertIn(json.loads((root / 'current' / 'SPY.parquet.json').read_text())['receipt'], ids)
        self.assertEqual(list((root / 'current').iterdir()), [root / 'current' / 'SPY.parquet.json'])  # no tmp left

    def test_six_threads_refetching_match_develop_and_lose_nothing(self):
        # The reviewer's probe: 6 threads x 10 concurrent refetches of two symbols.
        stamps = weekdays('2025-06-02', 300)
        real_sleep = time.sleep

        def yahoo(net, symbol, q):
            real_sleep(0.001)
            base = 100.0 if symbol == 'SPY' else 300.0
            return yahoo_body(symbol, stamps, [base + i * 0.01 for i in range(len(stamps))])
        ref = {}
        for sym in ('SPY', 'QQQ'):
            with tempfile.TemporaryDirectory() as tmp, patch.object(DEVELOP, 'CACHE', Path(tmp)), \
                    patch('urllib.request.urlopen', Script(yahoo=yahoo)):
                ref[sym] = DEVELOP.bars(sym, refresh=True)
        cache = Path(self.enterContext(tempfile.TemporaryDirectory()))
        seen, errors, loads = _Warnings(), [], []
        logger = logging.getLogger('lab.data.receipts')
        logger.addHandler(seen)
        self.addCleanup(logger.removeHandler, seen)

        def work(sym):
            try:
                for _ in range(10):
                    df = data.bars(sym, refresh=True)
                    pd.testing.assert_frame_equal(df, ref[sym], check_exact=True)
                    loads.append(sym)
            except Exception as e:  # noqa: BLE001
                errors.append(repr(e))
        with patch.object(data, 'CACHE', cache), patch('urllib.request.urlopen', Script(yahoo=yahoo)), \
                patch.dict(os.environ, {'LAB_DATA_RECEIPTS': '1'}):
            threads = [threading.Thread(target=work, args=('SPY' if i % 2 else 'QQQ',)) for i in range(6)]
            [t.start() for t in threads]
            [t.join(60) for t in threads]
            prov = {s: data.provenance(s)['status'] for s in ('SPY', 'QQQ')}
        self.assertEqual((errors, len(loads), [r.getMessage() for r in seen.records]), ([], 60, []))
        recs = rx.read(cache / 'receipts')
        self.assertEqual(len([r for r in recs if r.get('kind') == 'bars']), 60)
        self.assertEqual([r for r in recs if r.get('kind') == 'unreadable'], [])
        for r in recs:   # every page on the receipt of the load that fetched it
            [page] = r['attempts'][0]['pages']
            self.assertEqual(urllib.parse.urlsplit(page['url']).path.rsplit('/', 1)[1], r['symbol'])
            self.assertIsNotNone(rx.raw_page(cache / 'receipts', page['sha256']))
        self.assertEqual(prov, {'SPY': 'receipt', 'QQQ': 'receipt'})
        self.assertEqual([p.name for p in (cache / 'receipts').rglob('*.tmp')], [])


# ------------------------------------------------------------------ processes

CHILD = textwrap.dedent('''
    import json, sys, time
    from pathlib import Path
    from lab.data import receipts as rx
    rx.LOG_SEGMENT_BYTES, rx.LOG_SEGMENTS_KEPT = 1500, 100_000
    root, flags, me, n = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], int(sys.argv[4])
    (flags / f'ready-{me}').touch()
    while not (flags / 'go').exists():
        time.sleep(0.001)
    errors = []
    for i in range(n):
        try:
            rx.append(root, {'kind': 'bars', 'symbol': me, 'n': i, 'pad': 'x' * 100})
        except Exception as e:
            errors.append(repr(e))
    print(json.dumps(errors))
''')


class Processes(Parity):
    """The service and a local run can share one cache. Two processes rotating the full log at once lost a receipt (the
    second unlink found nothing) and left one file under two segment names (#390 review, a 4-process probe)."""

    def append(self, root, n):
        rx.append(root, {'kind': 'bars', 'symbol': 'X', 'n': n, 'pad': 'x' * 150})   # ~180 bytes a line

    def hold_lock(self, root):
        """The log lock, taken through another open file (flock treats it as another process's)."""
        os.makedirs(root, exist_ok=True)
        fd = os.open(root / 'receipts.lock', os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX)
        return fd

    def test_an_append_waits_while_another_process_holds_the_log_lock(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.append(root, 0)
        held, done = self.hold_lock(root), threading.Event()
        worker = threading.Thread(target=lambda: (self.append(root, 1), done.set()))
        worker.start()
        try:
            self.assertFalse(done.wait(0.3))
            self.assertEqual([r['n'] for r in rx.read(root)], [0])
        finally:
            os.close(held)
        self.assertTrue(done.wait(5))
        worker.join(5)
        self.assertEqual([r['n'] for r in rx.read(root)], [0, 1])

    def test_a_lock_held_too_long_costs_the_receipt_not_the_load(self):
        def scenario(mod, cache, net):
            held = self.hold_lock(cache / 'receipts')
            try:
                return [call(mod, 'SPY')]
            finally:
                os.close(held)
        with self.assertLogs('lab.data.receipts', 'WARNING') as logs:
            self.both(lambda: Script(yahoo=spy_primary), scenario,
                      extra=[patch.object(rx, 'LOCK_WAIT_SECONDS', 0.05)])
        self.assertEqual([r.exc_info[0] for r in logs.records], [TimeoutError])
        self.assertEqual((rx.read(self.root), (self.root / 'current').exists()), ([], False))

    def test_a_filesystem_without_flock_still_gets_its_receipts(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        unsupported = (errno.ENOLCK, errno.EOPNOTSUPP, errno.ENOTSUP)
        for code in unsupported:
            with patch.object(rx.fcntl, 'flock', side_effect=OSError(code, os.strerror(code))):
                self.append(root, code)   # under the process lock alone
        self.assertEqual([r['n'] for r in rx.read(root)], list(unsupported))
        with patch.object(rx.fcntl, 'flock', side_effect=OSError(errno.EBADF, 'bad descriptor')), \
                self.assertRaises(OSError):
            self.append(root, -1)   # any other lock error still fails the append (and the hook's guard logs it)
        self.assertEqual(len(rx.read(root)), len(unsupported))

    def test_a_rotation_that_finds_the_log_already_renamed_loses_no_receipt(self):
        # The probe's interleaving, for a writer outside the lock: between this process's link and unlink, it links
        # the full log under its own segment name and unlinks it.
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        theirs, real_link = root / 'receipts-20260101T000000000000Z-1-00.jsonl', os.link

        def link(src, dst, **kwargs):
            real_link(src, dst, **kwargs)
            if not theirs.exists():
                real_link(src, theirs)
                os.unlink(src)
        with patch.object(rx, 'LOG_SEGMENT_BYTES', 600):
            for n in range(3):
                self.append(root, n)
            with patch.object(rx.os, 'link', link):
                self.append(root, 3)   # rotates, and loses the race
        self.assertEqual(sorted(p.name for p in root.glob('*.jsonl')), [theirs.name, rx.LOG])   # ours dropped
        self.assertEqual([r['n'] for r in rx.read(root, limit=None)], [0, 1, 2, 3])

    def test_read_returns_a_file_with_two_names_once(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with patch.object(rx, 'LOG_SEGMENT_BYTES', 600):
            for n in range(5):
                self.append(root, n)
        [segment] = rx._segments(root)
        os.link(segment, root / 'receipts-29991231T000000000000Z-1-00.jsonl')   # as a racing rotation left them
        os.link(root / rx.LOG, root / 'receipts-29991231T000000000000Z-1-01.jsonl')
        self.assertEqual([r['n'] for r in rx.read(root, limit=None)], [0, 1, 2, 3, 4])

    def test_four_processes_rotating_one_log_lose_and_duplicate_nothing(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        root, flags, n = tmp / 'receipts', tmp / 'flags', 400
        flags.mkdir()
        procs = [subprocess.Popen([sys.executable, '-c', CHILD, str(root), str(flags), f'P{k}', str(n)], cwd=REPO,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for k in range(4)]
        try:
            deadline = time.monotonic() + 120
            while len(list(flags.glob('ready-*'))) < 4 and time.monotonic() < deadline and \
                    all(p.poll() is None for p in procs):
                time.sleep(0.01)
            (flags / 'go').touch()   # all four start appending at once
            outs = [p.communicate(timeout=120) for p in procs]
        finally:
            for p in procs:
                if p.poll() is None:
                    p.kill()
                    p.communicate()
        self.assertEqual([(p.returncode, json.loads(out or 'null')) for p, (out, err) in zip(procs, outs)],
                         [(0, [])] * 4, [err for _, err in outs])
        recs = rx.read(root, limit=None)
        self.assertEqual([r for r in recs if r.get('kind') == 'unreadable'], [])
        for k in range(4):   # every receipt once, in each process's order
            self.assertEqual([r['n'] for r in recs if r['symbol'] == f'P{k}'], list(range(n)))
        files = list(root.glob('*.jsonl'))
        self.assertEqual(len({(p.stat().st_dev, p.stat().st_ino) for p in files}), len(files))   # one name each
        self.assertGreater(len(files), 50)   # it rotated many times
        self.assertLessEqual(max(p.stat().st_size for p in files), 1500)


if __name__ == '__main__':
    unittest.main()

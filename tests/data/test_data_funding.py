"""lab.data.loaders.funding's OKX fallback for hosts Binance refuses (#359), and the funding source in the trial record.

No network: urllib.request.urlopen is scripted (Binance's fundingRate, OKX's funding-rate-history, its archive
listing and the archive's zip files), the clock and the sleeps are pinned. Where Binance answers, every result is
compared with develop's lab/data.py (the frozen copy tests/data/test_data_receipts.py checks against its git blob), so the
primary path is shown unchanged, not assumed."""
import contextlib
import io
import json
import math
import os
import re
import tempfile
import unittest
import urllib.error
import urllib.parse
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.research import backtest, metrics, registry
from lab.data import loaders as data
from tests.data.test_data_receipts import DEVELOP   # develop's lab/data.py (funding() unchanged since 25625da)

REPO = Path(__file__).resolve().parents[2]
NOW = 1790000000.0                                # 2026-09-21T14:13:20Z
NOW_MS = int(NOW * 1000)
HOUR_MS = 3600 * 1000
FIRST = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
RECENT_DAYS = 90                                  # what OKX's funding-rate-history serves
ARCHIVED_BEFORE = int(datetime(2026, 9, 1, tzinfo=timezone.utc).timestamp() * 1000)   # this month is not yet a file


def prints(first=FIRST, jitter=0):
    """Every 8-hourly print from ``first`` to NOW: (epoch ms, rate text as the venues send it)."""
    out, t, i = [], first, 0
    while t < NOW_MS:
        rate = 1e-4 * math.sin(i / 5.0) + 3e-5 * math.cos(i / 17.0)   # both signs, per 8 h
        out.append((t + (jitter * (i % 7)), f'{rate:.16f}'))
        t, i = t + 8 * HOUR_MS, i + 1
    return out


def http_error(code):
    return urllib.error.HTTPError('https://example.invalid/', code, 'scripted', {}, io.BytesIO(b''))


def month_of(ms):
    d = datetime.fromtimestamp(ms / 1000, timezone.utc)
    return d.year * 12 + d.month - 1


def month_start(m):
    return int(datetime(m // 12, m % 12 + 1, 1, tzinfo=timezone.utc).timestamp() * 1000)


class Net:
    """A scripted urlopen for the funding sources. ``binance``/``okx`` are None (answer) or a factory of the exception
    to raise; ``okx_rows`` rewrites the API's rows (field mapping); ``listing``/``archive_url`` alter the archive."""

    def __init__(self, series=None, binance=None, okx=None, binance_series=None, okx_rows=None, listing=None,
                 archive_url=None, zip_fail=None, ignore_after=False, okx_coins=('BTC', 'ETH')):
        self.series = prints() if series is None else series
        self.okx_coins = okx_coins
        self.binance_series = self.series if binance_series is None else binance_series
        self.binance, self.okx, self.okx_rows, self.listing = binance, okx, okx_rows, listing
        self.archive_url, self.zip_fail, self.ignore_after = archive_url, zip_fail, ignore_after
        self.calls = []

    def __call__(self, req, timeout=None):
        url = getattr(req, 'full_url', req)
        parts = urllib.parse.urlsplit(url)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(parts.query).items()}
        self.calls.append((parts.netloc, parts.path, q))
        if parts.netloc == 'fapi.binance.com' and parts.path == '/fapi/v1/fundingRate':
            if self.binance:
                raise self.binance()
            rows = [{'symbol': q['symbol'], 'fundingTime': t, 'fundingRate': r, 'markPrice': '100.0'}
                    for t, r in self.binance_series if t >= int(q['startTime'])][:int(q['limit'])]
            return io.BytesIO(json.dumps(rows).encode())
        if parts.netloc == 'www.okx.com' and self.okx:
            raise self.okx()
        if parts.netloc == 'www.okx.com' and parts.path == '/api/v5/public/funding-rate-history':
            return io.BytesIO(json.dumps(self._recent(q)).encode())
        if parts.netloc == 'www.okx.com' and parts.path == '/api/v5/public/market-data-history':
            return io.BytesIO(json.dumps(self.listing(q) if self.listing else self._listing(q)).encode())
        if parts.netloc == 'static.okx.com':
            if self.zip_fail:
                raise self.zip_fail()
            return io.BytesIO(self._zip(parts.path))
        raise AssertionError(f'unscripted {url}')

    def of(self, host, path=None):
        return [q for h, p, q in self.calls if h == host and (path is None or p == path)]

    def _recent(self, q):
        if q['instId'] not in {f'{c}-USDT-SWAP' for c in self.okx_coins}:
            return {'code': '51001', 'data': [], 'msg': "Instrument ID doesn't exist."}
        rows = sorted((p for p in self.series if p[0] >= NOW_MS - RECENT_DAYS * 86400000), reverse=True)
        if 'after' in q and not self.ignore_after:
            rows = [p for p in rows if p[0] < int(q['after'])]
        out = [{'instType': 'SWAP', 'instId': q['instId'], 'fundingTime': str(t), 'fundingRate': r,
                'realizedRate': r, 'method': 'current_period', 'formulaType': 'withRate'}
               for t, r in rows[:int(q['limit'])]]
        return {'code': '0', 'msg': '', 'data': [self.okx_rows(r) for r in out] if self.okx_rows else out}

    def _listing(self, q):
        begin, end = month_of(int(q['begin'])), month_of(int(q['end']))
        if end - begin >= 10:
            return {'code': '50077', 'data': [], 'msg': 'The time interval ... cannot exceed 10 months.'}
        have = {month_of(t) for t, _ in self.series if t < ARCHIVED_BEFORE}
        files = []
        for m in range(end, begin - 1, -1):   # newest first, as OKX lists them
            if m in have:
                tag = f'{m // 12}-{m % 12 + 1:02d}'
                url = (self.archive_url or 'https://static.okx.com/cdn/okex/traderecords/swaprates/monthly/'
                       f'{tag.replace("-", "")}/{q["instFamilyList"]}-SWAP-fundingrates-{tag}.zip?v=999')
                files.append({'dateTs': str(month_start(m)), 'filename': url.rsplit('/', 1)[1], 'sizeMB': '0',
                              'url': url})
        return {'code': '0', 'msg': '', 'data': [{'dateAggrType': 'monthly', 'details': [
            {'instFamily': q['instFamilyList'], 'instType': 'SWAP', 'groupDetails': files}] if files else []}]}

    def _zip(self, path):
        tag = re.search(r'fundingrates-(\d{4})-(\d{2})\.zip', path)
        m = int(tag[1]) * 12 + int(tag[2]) - 1
        inst = path.rsplit('/', 1)[1].split('-fundingrates-')[0]
        lines = ['instrument_name,funding_rate,funding_time']
        for t, r in self.series:
            if month_of(t) == m:
                lines += [f'{inst},{r},{t}', f'BTC-USD-SWAP,0.0009,{t}']   # another instrument in the file
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as z:
            z.writestr(f'{inst}-fundingrates-{tag[1]}-{tag[2]}.csv', '\r\n'.join(lines) + '\r\n')
        return buf.getvalue()


class FundingTest(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.served = {}
        for p in (patch.object(data, '_FUNDING_SERVED', self.served), patch('time.sleep'),
                  patch('time.time', return_value=NOW)):
            self.enterContext(p)

    def cache(self):
        return Path(self.enterContext(tempfile.TemporaryDirectory()))

    @contextlib.contextmanager
    def on(self, mod, cache, net, blocked=None):
        with patch.object(mod, 'CACHE', cache), patch.object(mod, '_BLOCKED', set() if blocked is None else blocked), \
                patch('urllib.request.urlopen', net):
            yield

    def load(self, mod, cache, net, symbol='BTC/USD', refresh=False, blocked=None):
        with self.on(mod, cache, net, blocked):
            try:
                return mod.funding(symbol, refresh)
            except Exception as e:  # noqa: BLE001 - compared by type and message
                return e

    def age(self, path, hours):
        os.utime(path, (NOW - hours * 3600, NOW - hours * 3600))

    def assertSameSeries(self, a, b):
        pd.testing.assert_series_equal(b, a, check_exact=True)
        self.assertEqual((str(b.index.dtype), b.index.name, b.name), (str(a.index.dtype), a.index.name, a.name))

    def assertSameError(self, a, b):
        self.assertIsInstance(a, BaseException)
        self.assertIs(type(b), type(a))
        self.assertEqual(str(b), str(a))

    def expected(self):
        """The daily sums of the synthetic prints, through develop's own Binance path."""
        return self.load(DEVELOP, self.cache(), Net())


class BinanceStaysPrimary(FundingTest):
    """Where Binance answers, nothing changes: develop's series, develop's file name, no OKX request."""

    def test_the_binance_path_returns_develops_series(self):
        def stale(mod, c, n):
            first = self.load(mod, c, n)
            self.age(c / 'funding-BTC-USD.parquet', 13)
            return [first, self.load(mod, c, Net(binance=lambda: http_error(451)))]
        cases = {
            'cold cache': lambda mod, c, n: [self.load(mod, c, n)],
            'fresh cache, no request': lambda mod, c, n: [self.load(mod, c, n),
                                                          self.load(mod, c, Net(binance=lambda: http_error(500)))],
            'refresh refetches': lambda mod, c, n: [self.load(mod, c, n), self.load(mod, c, n, refresh=True)],
            'stale cache, Binance blocked': stale,
        }
        for name, scenario in cases.items():
            with self.subTest(name):
                runs = {}
                for label, mod in (('develop', DEVELOP), ('branch', data)):
                    cache, net = self.cache(), Net()
                    runs[label] = (scenario(mod, cache, net), cache, net)
                (dev, _, _), (ours, cache, net) = runs['develop'], runs['branch']
                for a, b in zip(dev, ours):
                    self.assertSameSeries(a, b)
                    self.assertEqual(b.attrs, {'source': 'binance'})
                self.assertEqual(sorted(p.name for p in cache.iterdir()), ['funding-BTC-USD.parquet'])
                self.assertEqual(pd.read_parquet(cache / 'funding-BTC-USD.parquet').attrs, {'source': 'binance'})
                self.assertEqual(net.of('www.okx.com') + net.of('static.okx.com'), [])
                self.assertEqual(data.funding_label(['BTC/USD']), {'funding_source': 'binance', 'funding_from': '2026-01-01'})

    def test_a_cache_from_before_359_is_still_binances(self):
        cache = self.cache()
        first = self.load(DEVELOP, cache, Net())                 # develop writes no source label
        self.assertEqual(pd.read_parquet(cache / 'funding-BTC-USD.parquet').attrs, {})
        net = Net(binance=lambda: http_error(451))
        self.assertSameSeries(first, self.load(data, cache, net))
        self.assertEqual(net.calls, [])                          # fresh: served without a request
        self.age(cache / 'funding-BTC-USD.parquet', 13)
        stale = self.load(data, cache, net)                      # stale + blocked: the old Binance copy, not OKX
        self.assertSameSeries(first, stale)
        self.assertEqual(stale.attrs, {'source': 'binance'})
        self.assertEqual(net.of('www.okx.com'), [])


class OkxFallback(FundingTest):
    def test_451_falls_back_to_okx_and_labels_it(self):
        cache, net = self.cache(), Net(binance=lambda: http_error(451))
        got = self.load(data, cache, net)
        self.assertSameSeries(self.expected(), got)   # the synthetic venues agree, so the day sums must too
        self.assertEqual(got.attrs, {'source': 'okx', 'fallback_for': 'binance HTTP 451'})
        self.assertEqual(sorted(p.name for p in cache.iterdir()), ['funding-BTC-USD.okx.parquet'])
        self.assertEqual(pd.read_parquet(cache / 'funding-BTC-USD.okx.parquet').attrs, {'source': 'okx'})
        self.assertEqual(len(net.of('fapi.binance.com')), 1)     # 451 is never retried
        self.assertEqual(data.funding_label(['BTC/USD']), {'funding_source': 'okx', 'funding_from': '2026-01-01'})
        # the next load in this process: Binance is known blocked, the OKX file is fresh, nothing is asked
        net.calls.clear()
        again = self.load(data, cache, net, blocked={'fapi.binance.com'})
        self.assertSameSeries(got, again)
        self.assertEqual(again.attrs, {'source': 'okx', 'fallback_for': 'binance HTTP 451 (host blocked)'})
        self.assertEqual(net.calls, [])
        # refresh asks OKX again (Binance first, as always)
        refreshed = self.load(data, cache, net, refresh=True, blocked={'fapi.binance.com'})
        self.assertSameSeries(got, refreshed)
        self.assertTrue(net.of('www.okx.com'))

    def test_403_falls_back(self):
        got = self.load(data, self.cache(), Net(binance=lambda: http_error(403)))
        self.assertEqual(got.attrs, {'source': 'okx', 'fallback_for': 'binance HTTP 403'})
        self.assertSameSeries(self.expected(), got)

    def test_outages_and_network_errors_never_switch_venue(self):
        """#473: a 5xx or a network error is not a geo-block. Binance is retried, then its error is raised exactly as
        before #359 (develop's frozen copy); OKX is never asked and no OKX file is written."""
        for name, fail in {'500': lambda: http_error(500), '503': lambda: http_error(503),
                           'URLError': lambda: urllib.error.URLError('no route to host'),
                           'timeout': lambda: TimeoutError('timed out'),
                           'reset': lambda: ConnectionResetError('reset by peer')}.items():
            with self.subTest(name):
                self.served.clear()
                dev = self.load(DEVELOP, self.cache(), Net(binance=fail))
                cache, net = self.cache(), Net(binance=fail)
                got = self.load(data, cache, net)
                self.assertSameError(dev, got)
                self.assertEqual(len(net.of('fapi.binance.com')), 4)   # _get_json's retries, then the error
                self.assertEqual(net.of('www.okx.com') + net.of('static.okx.com'), [])
                self.assertEqual(list(cache.iterdir()), [])
                self.assertNotIn('BTC/USD', self.served)

    def test_a_transient_5xx_is_retried_on_binance(self):
        for code in (500, 502, 503):
            with self.subTest(code):
                net = Net()

                def once(net=net, code=code):   # one bad answer, then Binance serves again
                    net.binance = None
                    return http_error(code)
                net.binance = once
                cache = self.cache()
                got = self.load(data, cache, net)
                self.assertSameSeries(self.expected(), got)
                self.assertEqual(got.attrs, {'source': 'binance'})
                self.assertEqual(net.of('www.okx.com') + net.of('static.okx.com'), [])
                self.assertEqual(sorted(p.name for p in cache.iterdir()), ['funding-BTC-USD.parquet'])
                self.assertEqual(data.funding_label(['BTC/USD'])['funding_source'], 'binance')

    def test_an_outage_serves_the_stale_binance_copy_not_okx(self):
        cache = self.cache()
        first = self.load(data, cache, Net())
        self.age(cache / 'funding-BTC-USD.parquet', 13)
        net = Net(binance=lambda: http_error(503))
        stale = self.load(data, cache, net)
        self.assertSameSeries(first, stale)
        self.assertEqual(stale.attrs, {'source': 'binance'})
        self.assertEqual(net.of('www.okx.com'), [])

    def test_other_binance_failures_never_reach_okx(self):
        cases = {'400 bad symbol': (Net(binance=lambda: http_error(400)), 'BTC/USD'),
                 '429 rate limit': (Net(binance=lambda: http_error(429)), 'BTC/USD'),
                 'empty history': (Net(binance_series=[]), 'BTC/USD'),   # answered: nothing to fall back from
                 'not crypto': (Net(), 'SPY')}
        for name, (net, symbol) in cases.items():
            with self.subTest(name):
                dev = self.load(DEVELOP, self.cache(), net, symbol)
                ours_net = Net(binance=net.binance, binance_series=net.binance_series)
                ours = self.load(data, self.cache(), ours_net, symbol)
                if isinstance(dev, BaseException):
                    self.assertSameError(dev, ours)
                else:
                    self.assertSameSeries(dev, ours)
                self.assertEqual(ours_net.of('www.okx.com'), [])

    def test_when_okx_fails_too_the_binance_error_is_raised_as_before(self):
        okx_down = {
            'OKX 500': dict(okx=lambda: http_error(500)),
            'instrument unknown (code 51001)': dict(okx_coins=('ETH',)),
            'listing refused (code 50077)': dict(listing=lambda q: {'code': '50077', 'data': [], 'msg': 'range'}),
            'archive file 404': dict(zip_fail=lambda: http_error(404)),
            'archive URL off OKX': dict(archive_url='https://evil.example/a-fundingrates-2026-01.zip'),
            'rate in percent': dict(okx_rows=lambda r: {**r, 'realizedRate': '1.5', 'fundingRate': '1.5'}),
        }
        dev_error = self.load(DEVELOP, self.cache(), Net(binance=lambda: http_error(451)))
        for name, kw in okx_down.items():
            with self.subTest(name):
                cache, net = self.cache(), Net(binance=lambda: http_error(451), **kw)
                got = self.load(data, cache, net)
                self.assertSameError(dev_error, got)
                self.assertEqual(got.code, 451)
                self.assertTrue(any('OKX fallback failed too' in n for n in getattr(got, '__notes__', [])))
                self.assertTrue(net.of('www.okx.com'))
                self.assertEqual(list(cache.iterdir()), [])
                self.assertNotIn('BTC/USD', self.served)

    def test_a_stale_okx_copy_beats_an_error(self):
        cache = self.cache()
        first = self.load(data, cache, Net(binance=lambda: http_error(451)))
        self.age(cache / 'funding-BTC-USD.okx.parquet', 13)
        net = Net(binance=lambda: http_error(451), okx=lambda: http_error(500))
        stale = self.load(data, cache, net)
        self.assertSameSeries(first, stale)
        self.assertEqual(stale.attrs['source'], 'okx')
        self.assertTrue(net.of('www.okx.com'))   # it asked before serving the stale copy


class OkxMatchesBinancesFrame(FundingTest):
    """OKX's pages and fields become exactly Binance's frame on the same prints."""

    def fetch_both(self, **okx_kw):
        a, b = self.cache(), self.cache()
        self.load(data, a, Net())
        net = Net(binance=lambda: http_error(451), **okx_kw)
        got = self.load(data, b, net)
        return (pd.read_parquet(a / 'funding-BTC-USD.parquet'), pd.read_parquet(b / 'funding-BTC-USD.okx.parquet'),
                got, net)

    def assertSameFrame(self, a, b):
        pd.testing.assert_frame_equal(b, a, check_exact=True, check_flags=True)
        self.assertEqual((str(b.index.dtype), b.index.name, list(b.columns)), (str(a.index.dtype), a.index.name, ['rate']))

    def test_pagination_and_field_mapping(self):
        with patch.object(data, 'OKX_PAGE', 40):
            binance, okx, got, net = self.fetch_both()
        self.assertSameFrame(binance, okx)
        self.assertTrue(okx.index.is_monotonic_increasing and okx.index.is_unique)   # archive and API overlap: once
        # API pages: newest first, each `after` the previous page's oldest print, until a short page
        pages = net.of('www.okx.com', '/api/v5/public/funding-rate-history')
        recent = sorted(t for t, _ in net.series if t >= NOW_MS - RECENT_DAYS * 86400000)
        self.assertEqual(len(pages), math.ceil((len(recent) + 1) / 40))
        self.assertNotIn('after', pages[0])
        afters = [int(q['after']) for q in pages[1:]]
        self.assertEqual(afters, sorted(afters, reverse=True))
        self.assertEqual(afters, [sorted(recent, reverse=True)[40 * k - 1] for k in range(1, len(pages))])
        # archive listing: from Binance's start month to this one, under OKX's 10-month limit, no gap, no overlap
        spans = [(month_of(int(q['begin'])), month_of(int(q['end'])))
                 for q in net.of('www.okx.com', '/api/v5/public/market-data-history')]
        self.assertEqual(spans[0][0], month_of(data.FUNDING_START_MS))
        self.assertEqual(spans[-1][1], month_of(NOW_MS))
        self.assertTrue(all(e - b < 10 for b, e in spans))
        self.assertTrue(all(nb == e + 1 for (_, e), (nb, _) in zip(spans, spans[1:])))
        self.assertEqual(len(net.of('static.okx.com')), 8)   # one file per archived month, 2026-01 to 2026-08

    def test_realized_rate_is_the_rate_and_funding_rate_the_fallback(self):
        """``realizedRate`` is OKX's settled rate (Binance's ``fundingRate``); ``fundingRate`` on OKX is the
        predicted one, used only when ``realizedRate`` is empty."""
        def rows(r):
            t = int(r['fundingTime'])
            if t % (3 * 8 * HOUR_MS) == 0:
                return {**r, 'realizedRate': ''}   # settled rate missing: fundingRate carries it
            return {**r, 'fundingRate': f"{float(r['fundingRate']) + 7e-6:.16f}"}   # a different predicted rate
        binance, okx, _, _ = self.fetch_both(okx_rows=rows)
        self.assertSameFrame(binance, okx)

    def test_utc_days_and_sign_match_binances_millisecond_stamps(self):
        """Binance stamps prints a few ms past the hour, OKX on it: the frames differ, the UTC day sums do not."""
        series = prints()
        jittered = [(t + (i % 7), r) for i, (t, r) in enumerate(series)]
        dev = self.load(DEVELOP, self.cache(), Net(series=series, binance_series=jittered))
        ours = self.load(data, self.cache(), Net(series=series, binance=lambda: http_error(451)))
        self.assertSameSeries(dev, ours)
        self.assertTrue((ours < 0).any() and (ours > 0).any())   # both signs survive: positive = longs pay

    def test_a_page_that_never_moves_back_ends_the_pagination(self):
        with patch.object(data, 'OKX_PAGE', 40):
            _, okx, _, net = self.fetch_both(ignore_after=True)
        self.assertEqual(len(net.of('www.okx.com', '/api/v5/public/funding-rate-history')), 2)
        self.assertTrue(okx.index.is_unique)


class CacheKeepsSourcesApart(FundingTest):
    def test_okx_and_binance_files_never_mix(self):
        cache = self.cache()
        okx = self.load(data, cache, Net(binance=lambda: http_error(451)))
        okx_bytes = (cache / 'funding-BTC-USD.okx.parquet').read_bytes()
        # Binance answers again (a new process: nothing blocked): its own file, its own label; OKX's file untouched
        binance = self.load(data, cache, Net())
        self.assertEqual(binance.attrs, {'source': 'binance'})
        self.assertEqual(sorted(p.name for p in cache.iterdir()),
                         ['funding-BTC-USD.okx.parquet', 'funding-BTC-USD.parquet'])
        self.assertEqual((cache / 'funding-BTC-USD.okx.parquet').read_bytes(), okx_bytes)
        self.assertEqual(pd.read_parquet(cache / 'funding-BTC-USD.parquet').attrs, {'source': 'binance'})
        self.assertSameSeries(okx, binance)

    def test_a_file_under_the_other_sources_name_is_never_served(self):
        cache = self.cache()
        self.load(data, cache, Net(binance=lambda: http_error(451)))
        okx_file, binance_file = cache / 'funding-BTC-USD.okx.parquet', cache / 'funding-BTC-USD.parquet'
        binance_file.write_bytes(okx_file.read_bytes())          # OKX prints under Binance's name, fresh
        okx_file.unlink()
        both_down = lambda: Net(binance=lambda: http_error(451), okx=lambda: http_error(500))   # noqa: E731
        got = self.load(data, cache, both_down())
        self.assertIsInstance(got, urllib.error.HTTPError)       # never served as Binance's
        self.assertEqual(got.code, 451)
        net = Net()
        got = self.load(data, cache, net)                        # Binance answers: it refetches over the file
        self.assertEqual(len(net.of('fapi.binance.com')), 1)
        self.assertEqual((got.attrs, pd.read_parquet(binance_file).attrs), ({'source': 'binance'}, {'source': 'binance'}))
        # an unlabelled file under OKX's name is not OKX's either
        frame = pd.read_parquet(binance_file)
        frame.attrs = {}
        frame.to_parquet(okx_file)
        binance_file.unlink()
        got = self.load(data, cache, both_down())
        self.assertIsInstance(got, urllib.error.HTTPError)
        self.assertEqual(got.code, 451)


def synthetic_panel(symbols, start='2026-01-01', end='2026-09-20'):
    days = pd.date_range(start, end, freq='D')
    rng = np.random.default_rng(359)
    close = pd.DataFrame({s: 100 * np.exp(np.cumsum(rng.normal(0, 0.03, len(days)))) for s in symbols}, index=days)
    opens = close.shift(1).fillna(close.iloc[0])
    return {'open': opens, 'high': np.maximum(opens, close) * 1.01, 'low': np.minimum(opens, close) * 0.99,
            'close': close, 'volume': close * 0 + 1e6}


EXPERIMENT = """hypothesis = "Synthetic: the trial record names the funding source (#359)."
strategy = "crypto_weekend_reversal"
universe = ["BTC/USD", "ETH/USD"]
instrument = "perp"
benchmark = "BTC/USD"
dev = ["2026-01-01", "2026-09-20"]
holdout = ["2026-09-21"]
live = false
[fixed]
vol_window = 30
min_history = 60
hold = 5
[grid]
z = [0.0, 1.0]
"""


class TrialsRecordTheFundingSource(FundingTest):
    """registry.develop appends the source that priced each trial's funding to trials.jsonl and the results file."""

    def develop(self, net):
        root, cache = self.cache(), self.cache()
        (root / 'experiments').mkdir()
        (root / 'experiments' / 'perp-synthetic.toml').write_text(EXPERIMENT)
        both = lambda symbols, **kw: synthetic_panel(symbols)   # noqa: E731
        with self.on(data, cache, net), patch.object(data, 'panel', both), \
                patch.object(registry, 'EXPERIMENTS', root / 'experiments'), \
                patch.object(registry, 'RESULTS', root / 'results'), \
                patch.object(registry, 'TRIALS', root / 'results' / 'trials.jsonl'):
            registry.develop('perp-synthetic')
        rows = [json.loads(line) for line in (root / 'results' / 'trials.jsonl').read_text().splitlines()]
        return rows, json.loads((root / 'results' / 'perp-synthetic.json').read_text())

    def test_okx_priced_trials_say_so(self):
        rows, state = self.develop(Net(binance=lambda: http_error(451)))
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertEqual((row['funding_source'], row['funding_from']), ('okx', '2026-01-01'))
            self.assertNotEqual(row['funding_drag_per_year'], 0.0)
        self.assertEqual(state['dev_stats']['funding_source'], 'okx')   # the saved results file says it too

    def test_binance_priced_trials_say_so(self):
        rows, state = self.develop(Net())
        self.assertEqual({(r['funding_source'], r['funding_from']) for r in rows}, {('binance', '2026-01-01')})
        self.assertEqual(state['dev_stats']['funding_from'], '2026-01-01')

    def test_the_label_is_a_recorded_input_not_a_statistic(self):
        rows, _ = self.develop(Net(binance=lambda: http_error(451)))
        self.assertNotIn('funding_source', registry._statistics(rows[0]))
        self.assertIn('"funding_source": "okx"', registry._inputs(rows[0]))


class BacktestLabel(FundingTest):
    def run_with(self, funding):
        p = synthetic_panel(['BTC/USD', 'ETH/USD'], end='2026-03-31')
        w = pd.DataFrame(0.5, index=p['close'].index, columns=['BTC/USD', 'ETH/USD'])
        w['ETH/USD'] = -0.5
        res = backtest.run(p, w, 'close', 0, funding=funding)
        return metrics.summary(res.net, res.daily)

    def test_synthetic_or_spot_runs_record_nothing_new(self):
        idx = synthetic_panel(['BTC/USD'], end='2026-03-31')['close'].index
        for name, funding in {'spot': None, 'synthetic frame': pd.DataFrame(1e-4, index=idx, columns=['BTC/USD', 'ETH/USD'])}.items():
            with self.subTest(name):
                s = self.run_with(funding)
                self.assertNotIn('funding_source', s)
                self.assertNotIn('funding_from', s)

    def test_the_frames_own_label_wins_and_mixed_sources_are_spelled_out(self):
        idx = synthetic_panel(['BTC/USD'], end='2026-03-31')['close'].index
        frame = pd.DataFrame(1e-4, index=idx, columns=['BTC/USD', 'ETH/USD'])
        self.served.update({'BTC/USD': {'source': 'okx', 'from': '2026-01-16'},
                            'ETH/USD': {'source': 'binance', 'from': '2026-01-01'}})
        self.assertEqual({k: self.run_with(frame)[k] for k in ('funding_source', 'funding_from')},
                         {'funding_source': 'BTC/USD=okx ETH/USD=binance', 'funding_from': '2026-01-16'})
        frame.attrs['funding_source'] = 'okx'
        self.assertEqual(self.run_with(frame)['funding_source'], 'okx')
        self.served.pop('ETH/USD')
        del frame.attrs['funding_source']
        self.assertEqual(data.funding_label(['BTC/USD', 'ETH/USD']), {'funding_source': 'BTC/USD=okx ETH/USD=unknown'})

    def test_unbroken_from_skips_an_isolated_early_month(self):
        days = pd.DatetimeIndex(list(pd.date_range('2021-08-31', '2021-09-30')) + list(pd.date_range('2022-01-16', '2022-02-01')))
        self.assertEqual(data._unbroken_from(days), '2022-01-16')
        self.assertEqual(data._unbroken_from(pd.date_range('2019-09-10', '2019-10-01')), '2019-09-10')
        self.assertIsNone(data._unbroken_from(pd.DatetimeIndex([])))


class LiveNeverReadsResearchFunding(unittest.TestCase):
    """The fallback is research data: no order, sizing or kill path reads lab.data.loaders.funding (lab/trading/perps.py guards
    its coins with the OKX venue's own funding history). If one ever does, this fails and its values need a Binance
    overlap check first (#359)."""

    MODULES = ['lab/trading/live.py', 'lab/trading/perps.py', 'lab/predmarkets/kalshi_perps.py', 'lab/predmarkets/kalshi_trader.py', 'lab/predmarkets/paper_book.py',
               'lab/analyst/documents.py', 'lab/trading/exits.py', 'lab/core/sessions.py', 'terminal/scheduler.py', 'terminal/service.py',
               *sorted(str(p.relative_to(REPO)) for p in (REPO / 'lab' / 'venues').glob('*.py'))]

    def test_no_money_path_reads_it(self):
        pattern = re.compile(r'\b(data|loaders)\.(funding|funding_label)\b'
                             r'|from\s+(lab\.data\.loaders|(lab|\.)?\.?data)\s+import\s+[^\n]*\bfunding')
        for rel in self.MODULES:
            with self.subTest(rel):
                self.assertIsNone(pattern.search((REPO / rel).read_text()), rel)


def setUpModule():  # synthetic tomls without `registered`: the spent-window rule is tested elsewhere (#2933)
    from tests import spent_rule
    spent_rule.off_for_module()


if __name__ == '__main__':
    unittest.main()

"""The market-data plane (lab/marketdata): each venue's parser on recorded public mainnet responses
(tests/fixtures/marketdata/recorded.json), the cross-venue snapshot, time bounds, backoff and caches, the ccxt
transport on a fake client, the fill-quality record and the readiness report. No network."""
import json
import os
import statistics
import tempfile
import threading
import time
import unittest
import urllib.error
from concurrent.futures import wait
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from lab import marketdata as md
from lab.marketdata import ccxt_source, clients, cross, fills, rest
from lab.venues import Unsupported, ccxt_venue
from lab.venues import alpaca as alpaca_venue
from lab.venues import kalshi as kalshi_venue

FIX = json.loads((Path(__file__).parent / 'fixtures' / 'marketdata' / 'recorded.json').read_text())
T = 1790367700000  # 2026-09-25T20:21:40Z, just after the recording

# url fragment -> recorded response (first match wins, so the longer fragment comes first)
ROUTES = [
    ('okx.com/api/v5/market/ticker?instId=BTC-USDT-SWAP', 'okx_ticker_swap'),
    ('okx.com/api/v5/market/ticker?instId=BTC-USDT', 'okx_ticker_spot'),
    ('okx.com/api/v5/market/books?instId=BTC-USDT-SWAP', 'okx_books_swap'),
    ('okx.com/api/v5/public/funding-rate?instId=BTC-USDT-SWAP', 'okx_funding'),
    ('okx.com/api/v5/public/funding-rate-history?instId=BTC-USDT-SWAP', 'okx_funding_hist'),
    ('okx.com/api/v5/market/candles?instId=BTC-USDT&bar=1Dutc', 'okx_candles'),
    ('okx.com/api/v5/public/instruments?instType=SWAP&instId=BTC-USDT-SWAP', 'okx_instruments'),
    ('api.binance.com/api/v3/ticker/bookTicker?symbol=BTCUSDT', 'bn_book_spot'),
    ('api.binance.com/api/v3/depth?symbol=BTCUSDT', 'bn_depth_spot'),
    ('api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=1d', 'bn_klines_spot'),
    ('fapi.binance.com/fapi/v1/ticker/bookTicker?symbol=BTCUSDT', 'bnf_book'),
    ('fapi.binance.com/fapi/v1/premiumIndex?symbol=BTCUSDT', 'bnf_premium'),
    ('fapi.binance.com/fapi/v1/fundingRate?symbol=BTCUSDT', 'bnf_funding_hist'),
    ('fapi.binance.com/fapi/v1/fundingInfo', 'bnf_funding_info'),
    ('fapi.binance.com/fapi/v1/depth?symbol=BTCUSDT', 'bnf_depth'),
    ('fapi.binance.com/fapi/v1/klines?symbol=BTCUSDT&interval=1d', 'bnf_klines'),
    ('bybit.com/v5/market/tickers?category=linear&symbol=BTCUSDT', 'by_tick_lin'),
    ('bybit.com/v5/market/tickers?category=spot&symbol=BTCUSDT', 'by_tick_spot'),
    ('bybit.com/v5/market/orderbook?category=linear&symbol=BTCUSDT', 'by_book'),
    ('bybit.com/v5/market/funding/history?category=linear&symbol=BTCUSDT', 'by_funding_hist'),
    ('bybit.com/v5/market/kline?category=linear&symbol=BTCUSDT&interval=D', 'by_kline'),
    ('coinbase.com/products/BTC-USD/book?level=1', 'cb_book1'),
    ('coinbase.com/products/USDT-USD/book?level=1', 'cb_usdt'),
    ('coinbase.com/products/BTC-USD/candles?granularity=86400', 'cb_candles'),
    ('api.kraken.com/0/public/Depth?pair=XBTUSD', 'kr_depth'),
    ('api.kraken.com/0/public/Depth?pair=USDTUSD', 'kr_usdt_depth'),
    ('api.kraken.com/0/public/OHLC?pair=XBTUSD&interval=1440', 'kr_ohlc'),
    ('futures.kraken.com/derivatives/api/v3/tickers/PF_XBTUSD', 'krf_ticker'),
    ('futures.kraken.com/derivatives/api/v3/orderbook?symbol=PF_XBTUSD', 'krf_book'),
    ('futures.kraken.com/derivatives/api/v4/historicalfundingrates?symbol=PF_XBTUSD', 'krf_funding_hist'),
    ('futures.kraken.com/api/charts/v1/trade/PF_XBTUSD/1d', 'krf_chart'),
]
HL = {'l2Book': 'hl_l2', 'metaAndAssetCtxs': 'hl_ctx', 'fundingHistory': 'hl_funding_hist', 'candleSnapshot': 'hl_candles'}
# The Alpaca crypto snapshot's shape as served on 2026-09-25 (hand-written numbers, timed like the recording)
ALPACA_SNAP = {'snapshots': {'BTC/USD': {'latestQuote': {'ap': 83999.1, 'as': 0.0010015, 'bp': 83980.5, 'bs': 0.0009981,
                                                         't': '2026-09-25T20:21:30.673700207Z'},
                                         'latestTrade': {'p': 83990.0, 's': 0.000064, 't': '2026-09-25T20:21:15.449527943Z'}}}}


class Recorded:
    """fetch(url, body) serving the recorded responses; records calls; ``fail`` maps a fragment to an exception."""

    def __init__(self):
        self.calls = []
        self.fail = {}
        self.delay = {}

    def __call__(self, url, body=None):
        self.calls.append((url, body))
        for frag, exc in self.fail.items():
            if frag in url:
                raise exc
        for frag, secs in self.delay.items():
            if frag in url:
                time.sleep(secs)
        if 'hyperliquid' in url:
            if body['type'] == 'l2Book' and body['coin'] != 'BTC':
                raise md.SourceError('not recorded')
            return json.loads(json.dumps(FIX[HL[body['type']]]))
        for frag, name in ROUTES:
            if frag in url:
                return json.loads(json.dumps(FIX[name]))
        raise md.SourceError(f'not recorded: {url}')


class FakeAlpacaApi:
    configured = False

    def __init__(self, body=ALPACA_SNAP):
        self.body = body

    def _call(self, url):
        if 'crypto/us/snapshots' in url:
            return self.body
        raise AssertionError(url)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        md.clear_cache()
        md.reset_backoff()
        cross.reset()
        self.fetch = Recorded()
        self.patches = [patch.object(md, 'CACHE_DIR', Path(self.tmp.name) / 'cache'),
                        patch.object(rest, 'now_ms', return_value=T), patch.object(clients, 'now_ms', return_value=T)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        md.clear_cache()
        md.reset_backoff()
        cross.reset()
        self.tmp.cleanup()

    def src(self, venue):
        return rest.REST[venue](fetch=self.fetch)

    def sources(self):
        out = {v: self.src(v) for v in rest.REST}
        out['alpaca'] = clients.AlpacaData(api=FakeAlpacaApi())
        return out


class RestVenueTests(Base):
    def test_okx_sizes_are_contracts_times_ctval_and_funding_interval_from_settlement_times(self):
        okx = self.src('okx')
        t = okx.ticker('BTC/USDT:USDT')
        self.assertEqual((t.bid, t.ask, t.last), (83950.0, 83950.1, 83950.0))
        self.assertAlmostEqual(t.bid_size, 197.98 * 0.01)  # contracts × ctVal (0.01 BTC)
        self.assertEqual(t.ts, 1790367682070)
        spot = okx.ticker('BTC/USDT')
        self.assertAlmostEqual(spot.bid_size, 0.17397919)  # spot sizes are already coins
        self.assertTrue((Path(self.tmp.name) / 'cache' / 'okx-BTC-USDT-SWAP.json').exists())  # metadata on disk
        b = okx.book('BTC/USDT:USDT', 3)
        self.assertEqual(b.bids[0], (83950.0, 238.31 * 0.01))
        self.assertEqual(len(b.asks), 3)
        f = okx.funding('BTC/USDT:USDT')
        self.assertAlmostEqual(f.rate, 0.0000105209786174)
        self.assertEqual(f.interval_h, 8.0)  # nextFundingTime - fundingTime
        self.assertEqual(f.next_ts, 1790380800000)
        self.assertAlmostEqual(f.rate_8h, f.rate)
        self.assertAlmostEqual(f.apr, f.rate * 1095)
        h = okx.funding_history('BTC/USDT:USDT', 3)
        self.assertEqual([r.ts for r in h], sorted(r.ts for r in h))  # oldest first
        self.assertAlmostEqual(h[-1].rate, 0.0000341625964238)
        bars = okx.bars('BTC/USDT', '1d', 3)
        self.assertEqual([b.close for b in bars], [84399.5, 84409.8, 83995.4])
        self.assertEqual(bars[0].ts, '2026-09-23T00:00:00.000Z')

    def test_binance_spot_and_usdm_perp_with_the_funding_interval_from_funding_info(self):
        bn = self.src('binance')
        s, p = bn.ticker('BTC/USDT'), bn.ticker('BTC/USDT:USDT')
        self.assertEqual((s.bid, s.ask, s.bid_size), (83997.76, 83997.77, 0.14831))
        self.assertIsNone(s.ts)  # the spot book ticker has no time: the read time stands in
        self.assertEqual(s.time, T)
        self.assertEqual((p.bid, p.ask, p.ts), (83954.9, 83955.0, 1790367685287))
        f = bn.funding('BTC/USDT:USDT')
        self.assertEqual((f.rate, f.interval_h, f.next_ts), (0.00005127, 8.0, 1790380800000))
        self.assertEqual((f.mark, f.index), (83959.30698551, 83997.66456522))
        self.assertEqual(bn.intervals()['LPTUSDT'], 4)  # the exceptions Binance lists
        self.assertEqual(len(bn.funding_history('BTC/USDT:USDT', 2)), 2)
        self.assertEqual(bn.book('BTC/USDT:USDT', 2).asks, ((83955.0, 12.394), (83955.1, 0.111)))
        self.assertIn('limit=5', self.fetch.calls[-1][0])  # the smallest depth Binance accepts
        self.assertEqual(bn.bars('BTC/USDT', '1d', 3)[-1].close, 83997.76)
        with self.assertRaises(Unsupported):
            bn.funding('BTC/USDT')

    def test_bybit_quote_and_funding_share_one_ticker_call(self):
        by = self.src('bybit')
        t = by.ticker('BTC/USDT:USDT')
        f = by.funding('BTC/USDT:USDT')
        self.assertEqual(sum('tickers' in u for u, _ in self.fetch.calls), 1)
        self.assertEqual((t.bid, t.ask, t.mark, t.index, t.ts), (83953.3, 83953.4, 83957.63, 83996.58, 1790367688033))
        self.assertEqual((f.rate, f.interval_h, f.next_ts), (0.00001451, 8.0, 1790380800000))
        h = by.funding_history('BTC/USDT:USDT', 3)
        self.assertEqual([r.rate for r in h], [0.00002517, -0.00000134, -0.00000533])  # oldest first
        self.assertEqual([b.close for b in by.bars('BTC/USDT:USDT', '1d', 3)], [84355.2, 84367.0, 83953.3])
        self.assertEqual(by.book('BTC/USDT:USDT', 2).bids, ((83953.3, 3.161), (83953.2, 0.012)))

    def test_coinbase_is_spot_top_of_book_with_candles_reordered(self):
        cb = self.src('coinbase')
        t = cb.ticker('BTC/USD')
        self.assertEqual((t.bid, t.ask, t.bid_size), (83982.11, 83982.12, 0.02420761))
        self.assertEqual(t.ts, md.parse_ms('2026-09-25T20:21:27.379023546Z'))
        bars = cb.bars('BTC/USD', '1d', 3)
        # the venue sends [time, low, high, open, close, volume], newest first
        self.assertEqual((bars[-1].open, bars[-1].high, bars[-1].low, bars[-1].close), (84385.47, 85250.0, 83091.19, 83982.11))
        self.assertLess(bars[0].ts, bars[-1].ts)
        for bad in (lambda: cb.ticker('BTC/USD:USD'), lambda: cb.bars('BTC/USD', '4h'), lambda: cb.funding('BTC/USD')):
            with self.assertRaises(Unsupported):
                bad()

    def test_kraken_spot_from_depth_and_perp_funding_relative_to_mark_hourly(self):
        kr = self.src('kraken')
        s = kr.ticker('BTC/USD')
        self.assertEqual((s.bid, s.ask, s.bid_size, s.ask_size), (83983.4, 83983.5, 0.001, 1.962))
        self.assertIn('pair=XBTUSD', self.fetch.calls[-1][0])  # BTC is XBT on Kraken
        p = kr.ticker('BTC/USD:USD')
        self.assertEqual((p.bid, p.ask, p.mark), (83974.0, 83975.0, 83974.97008517721))
        f = kr.funding('BTC/USD:USD')
        self.assertAlmostEqual(f.rate, 0.064560600913944666 / 83974.97008517721)
        self.assertEqual(f.interval_h, 1.0)
        self.assertAlmostEqual(f.rate_8h, f.rate * 8)
        self.assertEqual(f.next_ts, 1790370000000)  # the next top of the hour
        hist = kr.funding_history('BTC/USD:USD', 2)
        self.assertAlmostEqual(hist[-1].rate, 7.68591666667e-07)  # relativeFundingRate, same scale as f.rate
        self.assertAlmostEqual(hist[-1].rate / f.rate, 1.0, places=2)
        b = kr.book('BTC/USD:USD', 3)
        self.assertEqual(b.bids[0], (83974.0, 0.7236))  # the venue sends bids ascending
        self.assertEqual(b.asks[0], (83975.0, 0.0841))
        self.assertEqual(kr.bars('BTC/USD', '1d', 3)[-1].close, 83983.5)
        self.assertEqual(kr.bars('BTC/USD:USD', '1d', 3)[-1].close, 83978.0)
        with self.assertRaises(Unsupported):
            kr.ticker('BTC/USDT:USDT')

    def test_hyperliquid_book_contexts_and_hourly_funding(self):
        hl = self.src('hyperliquid')
        t = hl.ticker('BTC/USDC:USDC')
        self.assertEqual((t.bid, t.ask, t.bid_size), (83971.0, 83972.0, 0.33908))
        self.assertEqual((t.mark, t.index, t.ts), (83971.0, 83998.0, 1790367692643))
        f = hl.funding('BTC/USDC:USDC')
        self.assertEqual((f.rate, f.interval_h), (0.0000125, 1.0))
        self.assertAlmostEqual(f.rate_8h * 1e4, 1.0)
        hl.funding('BTC/USDC:USDC')
        self.assertEqual(sum(b and b['type'] == 'metaAndAssetCtxs' for _, b in self.fetch.calls), 1)  # cached
        self.assertEqual(len(hl.funding_history('BTC/USDC:USDC', 3)), 3)
        self.assertEqual(hl.bars('BTC/USDC:USDC', '1d', 2)[-1].close, 83972.0)
        with self.assertRaises(Unsupported):
            hl.ticker('BTC/USDT:USDT')


class ClientSourceTests(Base):
    def test_kalshi_production_quote_book_and_candles(self):
        def public(path):
            self.fetch.calls.append((path, None))
            if path.endswith('/orderbook'):
                return FIX['kalshi_book']
            if '/candlesticks' in path:
                return FIX['kalshi_candles']
            return FIX['kalshi_market']
        k = clients.KalshiData(public=public)
        t = k.ticker('KXBTCD-26SEP2617-T83999.99')
        m = FIX['kalshi_market']['market']
        self.assertEqual(t.bid, float(m['yes_bid_dollars']))
        self.assertEqual(t.ask, float(m['yes_ask_dollars']))
        b = k.book('KXBTCD-26SEP2617-T83999.99', 3)
        self.assertTrue(b.bids and b.asks)
        self.assertLess(b.bids[0][0], b.asks[0][0])
        bars = k.bars('KXBTCD-26SEP2617-T83999.99', '1m', 5)
        self.assertEqual(len(bars), 5)
        self.assertEqual(bars[-1].close, 0.52)
        self.assertTrue(any('/series/KXBTCD/markets/KXBTCD-26SEP2617-T83999.99/candlesticks' in u for u, _ in self.fetch.calls))
        with self.assertRaises(Unsupported):
            k.funding('KXBTCD-26SEP2617-T83999.99')

    def test_alpaca_crypto_quote_through_the_existing_client(self):
        a = clients.AlpacaData(api=FakeAlpacaApi())
        t = a.ticker('BTC/USD')
        self.assertEqual((t.bid, t.ask, t.last, t.bid_size), (83980.5, 83999.1, 83990.0, 0.0009981))
        self.assertEqual(t.ts, md.parse_ms('2026-09-25T20:21:30.6737Z'))


class CrossTests(Base):
    def usdt(self):
        b, a = FIX['cb_usdt']['bids'][0][0], FIX['cb_usdt']['asks'][0][0]
        return (float(b) + float(a)) / 2

    def test_snapshot_converts_usdt_takes_the_median_spot_index_and_computes_basis_and_funding(self):
        srcs = self.sources()
        snap = cross.snapshot('BTC', get=srcs.__getitem__, now=T)
        rows = {(r['venue'], r['kind']): r for r in snap['rows']}
        self.assertEqual(len(rows), 11)
        usdt = self.usdt()
        self.assertAlmostEqual(snap['usdt_usd'], usdt)
        spot_usd = [(83982.11 + 83982.12) / 2, (83983.4 + 83983.5) / 2, (83980.5 + 83999.1) / 2,
                    (83997.76 + 83997.77) / 2 * usdt, (83995.3 + 83995.4) / 2 * usdt, (83992.2 + 83992.3) / 2 * usdt]
        self.assertAlmostEqual(snap['index'], statistics.median(spot_usd), places=6)
        self.assertEqual(snap['index_n'], 6)
        okx = rows[('okx', 'perp')]
        self.assertAlmostEqual(okx['mid_usd'], (83950 + 83950.1) / 2 * usdt, places=6)
        self.assertAlmostEqual(okx['basis_bp'], round((okx['mid_usd'] / snap['index'] - 1) * 1e4, 2))
        self.assertAlmostEqual(okx['funding_8h_bp'], round(0.0000105209786174 * 1e4, 3))
        hl = rows[('hyperliquid', 'perp')]
        self.assertAlmostEqual(hl['funding_8h_bp'], 1.0)  # hourly 0.00125% = 1 bp per 8 h
        self.assertEqual(hl['mid_usd'], hl['mid'])  # USDC counts as 1 USD
        self.assertEqual((snap['funding_high'], snap['funding_low']), ('hyperliquid', 'kraken'))
        self.assertFalse(any(r['stale'] for r in snap['rows']), [r for r in snap['rows'] if r['stale']])
        self.assertIsNone(rows[('coinbase', 'spot')]['funding_8h_bp'])

    def test_failed_leg_serves_its_last_good_values_marked_stale_and_one_without_history_only_the_error(self):
        srcs = self.sources()
        cross.snapshot('BTC', get=srcs.__getitem__, now=T)
        md.clear_cache()
        self.fetch.fail = {'okx.com': md.SourceError('okx: HTTP 503'), 'bybit.com': md.SourceError('bybit: HTTP 403')}
        cross._last.pop(('bybit', 'BTC/USDT:USDT'))
        snap = cross.snapshot('BTC', get=srcs.__getitem__, now=T + 5000)
        rows = {(r['venue'], r['kind']): r for r in snap['rows']}
        okx = rows[('okx', 'perp')]
        self.assertTrue(okx['stale'])
        self.assertIn('HTTP 503', okx['error'])
        self.assertEqual(okx['bid'], 83950.0)  # last good values, flagged
        by = rows[('bybit', 'perp')]
        self.assertTrue(by['stale'])
        self.assertIsNone(by['mid'])
        self.assertNotIn('okx', snap['index_venues'])  # stale legs never make the index
        self.assertEqual(snap['index_n'], 4)

    def test_a_slow_venue_cannot_hold_the_snapshot_past_its_deadline(self):
        srcs = self.sources()
        self.fetch.delay = {'kraken.com': 2.0}
        started = time.monotonic()
        snap = cross.snapshot('BTC', deadline=0.5, get=srcs.__getitem__, now=T)
        self.assertLess(time.monotonic() - started, 1.5)
        rows = {(r['venue'], r['kind']): r for r in snap['rows']}
        self.assertEqual(rows[('kraken', 'spot')]['error'], 'timeout')
        self.assertTrue(rows[('kraken', 'perp')]['stale'])
        self.assertFalse(rows[('coinbase', 'spot')]['stale'])

    def test_legs_still_queued_at_the_deadline_show_timeout_rows_instead_of_failing_the_snapshot(self):
        """QA: when slow venues fill every worker, the legs cancelled in the queue (and a cancelled USDT/USD read)
        must come back as ``timeout`` rows, not raise CancelledError out of the whole snapshot."""
        srcs = self.sources()
        self.fetch.delay = {'http': 1.0}  # every REST venue answers after the deadline
        started = time.monotonic()
        try:
            snaps = cross.snapshot_many(cross.COINS, deadline=0.3, get=srcs.__getitem__, now=T)
        finally:
            time.sleep(1.2)  # let the running workers finish before the next test reuses the pool
        self.assertLess(time.monotonic() - started, 3.0)
        self.assertGreater(len(cross.COINS) * len(cross.legs('BTC')) + 1, cross.WORKERS)  # the queue really overflowed
        for coin, snap in snaps.items():
            rows = {(r['venue'], r['kind']): r for r in snap['rows'] if r['venue'] != 'alpaca'}
            self.assertTrue(all(r['stale'] and r['error'] == 'timeout' for r in rows.values()), coin)
            self.assertIsNone(snap['index'] if coin != 'BTC' else None)

    def test_a_usdt_read_cancelled_in_a_saturated_pool_falls_back_to_the_last_rate(self):
        """QA: when the shared pool is already full (another snapshot still running), the USDT/USD read is queued
        and cancelled at the deadline too: the snapshot must fall back to the last known rate, not raise."""
        srcs = self.sources()
        cross._last[('fx', 'USDT')] = 0.9991
        gate = threading.Event()
        pool = cross._executor()
        busy = [pool.submit(gate.wait, 5) for _ in range(cross.WORKERS)]
        try:
            snap = cross.snapshot('BTC', deadline=0.2, get=srcs.__getitem__, now=T)
        finally:
            gate.set()
            wait(busy, timeout=5)
        self.assertEqual(snap['usdt_usd'], 0.9991)
        self.assertTrue(snap['rows'])
        self.assertTrue(all(r['error'] == 'timeout' and r['stale'] for r in snap['rows']))
        self.assertIsNone(snap['index'])
        self.assertEqual(self.fetch.calls, [])  # nothing queued behind the busy pool ever reached a venue

    def test_old_quotes_are_stale_when_served_later_and_the_compact_block_keeps_simple_fields(self):
        srcs = self.sources()
        snaps = cross.snapshot_many(('BTC',), get=srcs.__getitem__, now=T)
        block = cross.compact(snaps, now=T + 30_000)
        coin = block['coins']['BTC']
        self.assertEqual(set(coin), set(cross.COMPACT_COIN) | {'rows'})
        self.assertEqual(set(coin['rows'][0]), set(cross.COMPACT_ROW))
        self.assertFalse(coin['stale'])
        later = cross.compact(snaps, now=T + (cross.STALE_S + 60) * 1000)['coins']['BTC']
        self.assertTrue(later['stale'])
        self.assertTrue(all(r['stale'] for r in later['rows']))
        self.assertGreater(later['rows'][0]['age_s'], cross.STALE_S)
        self.assertIsNone(cross.compact(None))

    def test_funding_failure_keeps_the_quote_fresh_and_says_so(self):
        srcs = self.sources()
        self.fetch.fail = {'premiumIndex': md.SourceError('binance: HTTP 500')}
        snap = cross.snapshot('BTC', get=srcs.__getitem__, now=T)
        bn = next(r for r in snap['rows'] if r['venue'] == 'binance' and r['kind'] == 'perp')
        self.assertFalse(bn['stale'])
        self.assertIsNone(bn['funding_8h_bp'])
        self.assertTrue(bn['error'].startswith('funding '))

    def test_usdt_rate_falls_back_to_kraken(self):
        srcs = self.sources()
        self.fetch.fail = {'USDT-USD': md.SourceError('coinbase: HTTP 502')}
        snap = cross.snapshot('BTC', get=srcs.__getitem__, now=T)
        self.assertAlmostEqual(snap['usdt_usd'], (0.9998 + 0.99981) / 2)


class HttpAndCacheTests(unittest.TestCase):
    def setUp(self):
        md.reset_backoff()
        md.clear_cache()

    tearDown = setUp

    def test_region_block_backs_the_host_off_without_further_requests(self):
        calls = []

        def urlopen(req, timeout=None):
            calls.append(req.full_url)
            raise urllib.error.HTTPError(req.full_url, 451, 'unavailable', {}, None)
        with patch('urllib.request.urlopen', urlopen):
            with self.assertRaises(md.SourceError):
                md.http_json('https://api.binance.com/api/v3/ticker/bookTicker?symbol=BTCUSDT')
            with self.assertRaises(md.SourceError) as e:
                md.http_json('https://api.binance.com/api/v3/depth?symbol=BTCUSDT')
        self.assertEqual(len(calls), 1)
        self.assertIn('backoff', str(e.exception))
        self.assertIn('451', md.blocked('api.binance.com'))
        self.assertIsNone(md.blocked('fapi.binance.com'))

    def test_timeouts_are_bounded_and_reported_as_source_errors(self):
        seen = {}

        def urlopen(req, timeout=None):
            seen['timeout'] = timeout
            raise TimeoutError('slow')
        with patch('urllib.request.urlopen', urlopen):
            with self.assertRaises(md.SourceError):
                md.http_json('https://api.kraken.com/0/public/Depth?pair=XBTUSD')
        self.assertEqual(seen['timeout'], md.TIMEOUT)
        self.assertIsNone(md.blocked('api.kraken.com'))  # a timeout is not a refusal

    def test_cache_loads_once_for_concurrent_callers_and_stays_bounded(self):
        n = []

        def load():
            n.append(1)
            time.sleep(0.05)
            return 42
        threads = [threading.Thread(target=lambda: md.cached('k', 10, load)) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(n), 1)
        with patch.object(md, 'MAX_ENTRIES', 5):
            for i in range(20):
                md.cached(('x', i), 10, lambda: i)
            self.assertLessEqual(len(md._cache), 5)

    def test_disk_metadata_is_reused_and_an_old_file_survives_a_failed_refresh(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(md.meta('m', lambda: {'a': 1}, cache_dir=d), {'a': 1})
            self.assertEqual(md.meta('m', lambda: 1 / 0, cache_dir=d), {'a': 1})  # fresh: fn not called
            self.assertEqual(md.meta('m', lambda: 1 / 0, ttl=0, cache_dir=d), {'a': 1})  # stale, refresh failed: old file
            self.assertEqual(md.meta('m', lambda: {'a': 2}, ttl=0, cache_dir=d), {'a': 2})

    def test_symbols_and_times(self):
        self.assertEqual(md.split_symbol('BTC/USDT:USDT'), ('BTC', 'USDT', 'USDT'))
        self.assertEqual(md.kind_of('BTC/USD'), 'spot')
        self.assertEqual(md.parse_ms('2026-09-25T20:21:27.808953089Z'), 1790367687808)
        self.assertEqual(md.parse_ms('1790367687'), 1790367687000)
        self.assertEqual(md.iso(1790367687808), '2026-09-25T20:21:27.808Z')
        with self.assertRaises(ValueError):
            md.bars('okx', 'BTC/USDT', '2h')
        with self.assertRaises(Unsupported):
            md.funding('okx', 'BTC/USDT')


class FakeCcxt:
    def __init__(self, loads):
        self.loads = loads
        self.markets = None
        self.options = {}

    def load_markets(self):
        self.loads.append(1)
        self.markets = {'BTC/USDT:USDT': {'symbol': 'BTC/USDT:USDT', 'id': 'BTC-USDT-SWAP', 'contract': True, 'linear': True,
                                          'contractSize': 0.01}}
        return self.markets

    def set_markets(self, markets):
        self.markets = {m['symbol']: m for m in markets}

    def fetch_ticker(self, symbol):
        return {'bid': 100.0, 'ask': 101.0, 'last': 100.5, 'bidVolume': 200.0, 'askVolume': 50.0, 'timestamp': T}

    def fetch_order_book(self, symbol, limit):
        return {'bids': [[100.0, 10.0]], 'asks': [[101.0, 20.0]], 'timestamp': T}

    def fetch_funding_rate(self, symbol):
        return {'fundingRate': 0.0001, 'interval': '1h', 'fundingTimestamp': T + 1000, 'timestamp': T}

    def fetch_funding_rate_history(self, symbol, since, limit):
        return [{'fundingRate': 0.0001, 'timestamp': T}]

    def fetch_ohlcv(self, symbol, tf, since, limit):
        return [[T, 1, 2, 0.5, 1.5, 10]]


class CcxtTransportTests(unittest.TestCase):
    def test_keyless_clients_load_markets_once_to_disk_and_convert_contract_sizes(self):
        loads, built = [], []

        def factory(exchange_id, types, kind):
            built.append((exchange_id, types, kind))
            return FakeCcxt(loads)
        with tempfile.TemporaryDirectory() as d:
            a = ccxt_source.CcxtData('okx', factory=factory, cache_dir=d)
            t = a.ticker('BTC/USDT:USDT')
            self.assertEqual((t.bid_size, t.ask_size), (2.0, 0.5))  # 200 contracts × 0.01 BTC
            self.assertEqual(a.book('BTC/USDT:USDT').bids, ((100.0, 0.1),))
            f = a.funding('BTC/USDT:USDT')
            self.assertEqual((f.interval_h, f.rate_8h), (1.0, 0.0008))
            b = ccxt_source.CcxtData('okx', factory=factory, cache_dir=d)  # another process: markets from disk
            b.ticker('BTC/USDT:USDT')
            self.assertEqual(len(loads), 1)
            self.assertEqual(built[0], ('okx', ['swap'], 'perp'))
            self.assertTrue(Path(d, 'ccxt-okx-perp.json').exists())
        with self.assertRaises(Unsupported):
            ccxt_source.CcxtData('coinbase', factory=factory).client('BTC/USD:USD')

    def test_the_rest_path_never_imports_ccxt(self):
        """ccxt costs ~68 MB of RSS to import: the default transport, the snapshot, fills and readiness must not load it."""
        import subprocess
        import sys
        code = ('import sys, lab.marketdata as md, lab.marketdata.rest, lab.marketdata.cross, lab.marketdata.fills, '
                'lab.marketdata.ccxt_source; md.source("okx"); md.source("hyperliquid"); '
                'from lab.marketdata import fills; fills._fees("okx"); print("ccxt" in sys.modules)')
        out = subprocess.run([sys.executable, '-c', code], cwd=Path(__file__).resolve().parents[1], capture_output=True,
                             text=True, timeout=60)
        self.assertEqual(out.stdout.strip(), 'False', out.stderr)

    def test_real_ccxt_client_is_keyless_and_restricted_to_one_market_type(self):
        ex = ccxt_source.build('binanceusdm', ['linear'], 'perp')
        self.assertFalse(ex.apiKey)
        self.assertEqual(ex.options['fetchMarkets']['types'], ['linear'])
        self.assertEqual(ex.options['defaultType'], 'swap')


class FillQualityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / 'fq.sqlite'

    def tearDown(self):
        self.tmp.cleanup()

    def test_slippage_is_positive_when_worse_than_mainnet_in_bp_and_price(self):
        buy = fills.record_fill('okx', 'demo', 'BTC/USDT:USDT', 'buy', 100.10, 1, T, mid=100.0, db=self.db)
        sell = fills.record_fill('okx', 'demo', 'BTC/USDT:USDT', 'sell', 100.10, 1, T, mid=100.0, db=self.db)
        self.assertAlmostEqual(buy['slippage_bp'], 10.0)
        self.assertAlmostEqual(sell['slippage_bp'], -10.0)
        self.assertAlmostEqual(buy['slippage'], 0.1)
        self.assertEqual(buy['mid_source'], 'given')
        self.assertEqual((buy['ref_venue'], buy['ref_symbol']), ('okx', 'BTC/USDT:USDT'))

    def test_a_fresh_fill_reads_the_live_mainnet_quote_and_an_older_one_the_1m_bar(self):
        q = md.Ticker('bybit', 'BTC/USDT:USDT', 99.0, 101.0, ts=T)
        with patch.object(fills, 'quote', return_value=q) as quote:
            row = fills.record_fill('bybit', 'demo', 'BTC/USDT:USDT', 'buy', 100.5, 2, T - 10_000, db=self.db, now=T)
        quote.assert_called_once_with('bybit', 'BTC/USDT:USDT')
        self.assertEqual((row['mid'], row['bid'], row['ask'], row['mid_source']), (100.0, 99.0, 101.0, 'quote'))
        self.assertAlmostEqual(row['slippage_bp'], 50.0)
        start = (T - 600_000) // 60_000 * 60_000
        bars = [md.Bar(md.iso(start - 60_000), 1, 1, 1, 1), md.Bar(md.iso(start), 200.0, 203.0, 199.0, 202.0)]
        with patch.object(fills, 'bars', return_value=bars) as b:
            row = fills.record_fill('bybit', 'demo', 'BTC/USDT:USDT', 'sell', 200.0, 2, T - 600_000 + 30_000 - (T % 60_000), db=self.db, now=T)
        self.assertEqual(b.call_args[0][:3], ('bybit', 'BTC/USDT:USDT', '1m'))
        self.assertEqual((row['mid'], row['mid_source']), (201.0, 'bar_1m'))
        self.assertAlmostEqual(row['slippage_bp'], 1 / 201 * 1e4)

    def test_unreadable_mid_still_records_the_fill_and_units_mismatch_gets_no_slippage(self):
        with patch.object(fills, 'quote', side_effect=md.SourceError('down')):
            row = fills.record_fill('okx', 'demo', 'BTC/USDT:USDT', 'buy', 100.0, 1, T, db=self.db, now=T)
        self.assertEqual(row['mid_source'], 'unavailable')
        self.assertIsNone(row['slippage_bp'])
        self.assertIn('down', row['error'])
        # Kalshi demo perps are measured on Coinbase spot; a price in other units is caught, not booked as slippage
        q = md.Ticker('coinbase', 'BTC/USD', 84000.0, 84001.0, ts=T)
        with patch.object(fills, 'quote', return_value=q):
            row = fills.record_fill('kalshi-perps', 'demo', 'KXBTCPERP1', 'buy', 8.4, 3, T, db=self.db, now=T)
        self.assertEqual((row['ref_venue'], row['ref_symbol'], row['mid_source']), ('coinbase', 'BTC/USD', 'unit_mismatch'))
        self.assertIsNone(row['slippage'])
        self.assertEqual(len(fills.recent('kalshi-perps', db=self.db)), 1)

    def test_a_fill_id_is_recorded_once_and_live_is_refused(self):
        a = fills.record_fill('kalshi', 'demo', 'KXBTCD-X', 'buy', 0.52, 10, '2026-09-25T20:21:00Z', fill_id='f1', mid=0.5, db=self.db)
        b = fills.record_fill('kalshi', 'demo', 'KXBTCD-X', 'buy', 0.99, 10, '2026-09-25T20:21:00Z', fill_id='f1', mid=0.1, db=self.db)
        self.assertEqual(b['price'], 0.52)
        self.assertAlmostEqual(a['slippage'], 0.02)
        self.assertEqual(len(fills.recent('kalshi', db=self.db)), 1)
        with self.assertRaises(ValueError):
            fills.record_fill('okx', 'live', 'BTC/USDT:USDT', 'buy', 1, 1, T, mid=1, db=self.db)
        with self.assertRaises(ValueError):
            fills.record_fill('okx', 'demo', 'BTC/USDT:USDT', 'long', 1, 1, T, mid=1, db=self.db)

    def _fills(self, venue, n, price, mid, symbol='BTC/USDT:USDT'):
        con = fills.connect(self.db)
        try:
            for i in range(n):
                fills.record_fill(venue, 'demo', symbol, 'buy', price, 1, T + i, fill_id=f'{venue}-{i}', mid=mid, con=con)
        finally:
            con.close()

    def test_readiness_needs_measured_fills_parity_fees_kill_switch_limits_and_keys(self):
        today = date(2026, 9, 26)
        rep = fills.readiness('okx', db=self.db, today=today)
        checks = {c['name']: c for c in rep['checks']}
        self.assertFalse(rep['ready'])
        self.assertEqual(list(checks), ['mainnet_data', 'fill_record', 'data_parity', 'fees_known', 'kill_switch', 'limits', 'demo_keys'])
        self.assertTrue(checks['mainnet_data']['ok'])
        self.assertFalse(checks['fill_record']['ok'])
        self.assertEqual(checks['data_parity']['detail'], 'not measured yet')
        self.assertTrue(checks['fees_known']['ok'])
        self.assertIn('perp 2/5 bp', checks['fees_known']['detail'])
        # issue #12: the perps job's own switch and limits (lab.trading.perps) count for OKX and Bybit; Binance has no order path
        self.assertTrue(checks['kill_switch']['ok'])
        self.assertIn('OKX_PERPS_TRADE', checks['kill_switch']['detail'])
        self.assertIn('orders off', checks['kill_switch']['detail'])  # default 0
        self.assertTrue(checks['limits']['ok'])
        self.assertIn('budget_usd', checks['limits']['detail'])
        self.assertIn('equity_cap', checks['limits']['detail'])
        binance = {c['name']: c for c in fills.readiness('binance', db=self.db, today=today)['checks']}
        self.assertFalse(binance['kill_switch']['ok'])
        self.assertFalse(binance['limits']['ok'])
        self._fills('okx', 20, 100.05, 100.0)
        with patch.dict(os.environ, {'OKX_DEMO_KEY': 'k', 'OKX_DEMO_SECRET': 's', 'OKX_DEMO_PASSPHRASE': 'p'}):
            rep = fills.readiness('okx', db=self.db, today=today)
        checks = {c['name']: c for c in rep['checks']}
        self.assertTrue(checks['fill_record']['ok'])
        self.assertTrue(checks['data_parity']['ok'], checks['data_parity'])
        self.assertIn('+5.00 bp', checks['data_parity']['detail'])
        self.assertTrue(checks['demo_keys']['ok'])
        self.assertAlmostEqual(rep['gap']['median_bp'], 5.0)
        self.assertIn("user's decision", rep['go_live'])
        self._fills('bybit', 20, 100.2, 100.0)  # 20 bp worse than mainnet: not at parity
        checks = {c['name']: c for c in fills.readiness('bybit', db=self.db, today=today)['checks']}
        self.assertFalse(checks['data_parity']['ok'])
        stale = {c['name']: c for c in fills.readiness('okx', db=self.db, today=date(2027, 7, 1))['checks']}
        self.assertFalse(stale['fees_known']['ok'])  # a fee schedule older than 120 days must be re-read

    def test_the_ccxt_fee_schedule_is_refreshed_before_it_goes_stale(self):
        """#2378: ``fees_known`` fails FEES_MAX_AGE_DAYS after ``ccxt_venue.FEES_AS_OF``, for every ccxt venue at once.
        The detail names the day it goes stale and the refresh step, and this test fails FEES_WARN_DAYS before that day,
        so the schedule is re-read (ccxt_venue.py names the pages) instead of lapsing on the venues page."""
        as_of, last = ccxt_venue.FEES_AS_OF, ccxt_venue.FEES_AS_OF + timedelta(days=fills.FEES_MAX_AGE_DAYS)
        for v in ('okx', 'bybit', 'binance'):
            ok = {c['name']: c for c in fills.readiness(v, db=self.db, today=last)['checks']}['fees_known']
            gone = {c['name']: c for c in fills.readiness(v, db=self.db, today=last + timedelta(days=1))['checks']}['fees_known']
            self.assertTrue(ok['ok'], v)
            self.assertFalse(gone['ok'], v)
            self.assertIn(f'as of {as_of}', gone['detail'])
            self.assertIn(f"stale from {last + timedelta(days=1)}: re-read the venue's published fee page", gone['detail'])
        # the schedule dated 2026-09-25 failed from 2027-01-23 (#2378)
        self.assertTrue({c['name']: c for c in fills.readiness('okx', db=self.db, today=date(2027, 1, 23))['checks']}
                        ['fees_known']['ok'])
        FEES_WARN_DAYS = 14
        left = (last - date.today()).days
        self.assertGreaterEqual(left, FEES_WARN_DAYS,
                                f'the ccxt fee schedule (as of {as_of}) goes stale in {left} days: re-read the pages named in '
                                'lab/venues/ccxt_venue.py, update the fees that changed and move FEES_AS_OF')

    def test_the_alpaca_and_kalshi_fee_schedules_are_refreshed_before_they_go_stale(self):
        """#2434: the same lead as the ccxt test above for the adapters with their own date: alpaca and kalshi
        (``FEES_AS_OF``) and kalshi-perps (``PERPS_FEES_AS_OF``, read from the demo account 2026-11-22: #2440). Each goes stale the day after
        FEES_MAX_AGE_DAYS and this test fails FEES_WARN_DAYS before that, naming the module whose pages to re-read."""
        FEES_WARN_DAYS = 14
        for v, as_of, where in (('alpaca', alpaca_venue.FEES_AS_OF, 'lab/venues/alpaca.py FEES_AS_OF'),
                                ('kalshi', kalshi_venue.FEES_AS_OF, 'lab/venues/kalshi.py FEES_AS_OF'),
                                ('kalshi-perps', kalshi_venue.PERPS_FEES_AS_OF, 'lab/venues/kalshi.py PERPS_FEES_AS_OF (#2440)')):
            last = as_of + timedelta(days=fills.FEES_MAX_AGE_DAYS)
            ok = {c['name']: c for c in fills.readiness(v, db=self.db, today=last)['checks']}['fees_known']
            gone = {c['name']: c for c in fills.readiness(v, db=self.db, today=last + timedelta(days=1))['checks']}['fees_known']
            self.assertTrue(ok['ok'], v)
            self.assertFalse(gone['ok'], v)
            self.assertIn(f'as of {as_of}', gone['detail'])
            left = (last - date.today()).days
            self.assertGreaterEqual(left, FEES_WARN_DAYS, f'the {v} fee schedule (as of {as_of}) goes stale in {left} days: '
                                    f're-read the pages named next to {where}, update the fees that changed and move the date')
        # the alpaca and kalshi schedules dated 2026-09-25 went stale on 2027-01-24, their 121st day (#2434)
        for v in ('alpaca', 'kalshi'):
            self.assertTrue({c['name']: c for c in fills.readiness(v, db=self.db, today=date(2027, 1, 24))['checks']}
                            ['fees_known']['ok'], v)

    def test_readiness_of_the_venues_that_trade_today(self):
        with patch.dict(os.environ, {'LAB_LIVE_EXECUTE': '1', 'KALSHI_DEMO_TRADING': '0'}):
            reps = {v: fills.readiness(v, db=self.db, today=date(2026, 9, 26)) for v in fills.READINESS_VENUES}
        checks = {v: {c['name']: c for c in r['checks']} for v, r in reps.items()}
        self.assertEqual(set(reps), {'okx', 'bybit', 'binance', 'alpaca', 'kalshi', 'kalshi-perps'})
        for v in ('alpaca', 'kalshi', 'kalshi-perps'):
            self.assertTrue(checks[v]['kill_switch']['ok'], v)
            self.assertTrue(checks[v]['limits']['ok'], v)
            self.assertTrue(checks[v]['fees_known']['ok'], v)
        self.assertIn('orders on', checks['alpaca']['kill_switch']['detail'])
        self.assertIn('orders off', checks['kalshi']['kill_switch']['detail'])
        self.assertIn('per_order 0.02', checks['kalshi']['limits']['detail'])
        self.assertIn('equity_cap', checks['kalshi-perps']['limits']['detail'])
        self.assertEqual(reps['binance']['env'], 'testnet')
        # QA (eabc27f): the kalshi-perps switch is the flatten's KALSHI_PERPS_UNWIND; KALSHI_HEDGE=0 no longer stops it,
        # except under the KALSHI_PERPS_TRADE=1 rollback, where KALSHI_HEDGE stops the old hedge again
        name, _, on = fills.KILL_SWITCH['kalshi-perps']
        self.assertEqual(name, 'KALSHI_PERPS_UNWIND')
        for env, unwind, want in (({'LAB_LIVE_EXECUTE': '1', 'KALSHI_HEDGE': '0'}, None, True),
                                  ({'LAB_LIVE_EXECUTE': '1'}, '0', False),
                                  ({'LAB_LIVE_EXECUTE': '0'}, '1', False),
                                  ({'LAB_LIVE_EXECUTE': '1', 'KALSHI_PERPS_TRADE': '1', 'KALSHI_HEDGE': '0'}, '1', False),
                                  ({'LAB_LIVE_EXECUTE': '1', 'KALSHI_PERPS_TRADE': '1'}, '0', True)):
            with patch.dict(os.environ, env, clear=True):
                self.assertIs(on(unwind), want, (env, unwind))
        # Kalshi parity is judged in price (cents), not basis points
        self._fills('kalshi', 20, 0.53, 0.52, symbol='KXBTCD-X')
        k = {c['name']: c for c in fills.readiness('kalshi', db=self.db, today=date(2026, 9, 26))['checks']}
        self.assertTrue(k['data_parity']['ok'], k['data_parity'])
        self.assertIn('+0.0100 per contract', k['data_parity']['detail'])


if __name__ == '__main__':
    unittest.main()

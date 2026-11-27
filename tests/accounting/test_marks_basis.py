"""#778: every new fill_nav valuation record carries ``marks_basis``, the price basis of the run's marks
(lab/accounting/marks_basis.py), so a forward benchmark can later check the basis of every mark over a span (#775 BENCH310/311).

Offline. lab.data.loaders loads from scripted providers (``tests.data.test_data_receipts.Script``) into a temporary cache with source
receipts on, so every receipt read here is the real recorder's and index's output. Display only: whole sessions send
the same orders and write the same journal, decision trace, split records and NAVs with and without the receipt, and
a receipt that cannot be read is recorded as such without changing the session. A mark is receipted only against the
load the trader's own panel used, never a later vintage that merely has the same price (#784 QA)."""
import contextlib
import copy
import gc
import json
import os
import tempfile
import unittest
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from lab.trading import live, safety
from lab.accounting import fill_nav, forward_benchmark, marks_basis
from lab.data import loaders as data, receipts as rx
from tests.data.test_data_receipts import TEST_KEYS, Script, alpaca_bar, down, kline, yahoo_body
from tests.trading.test_live import FakeAlpaca, FillingAlpaca, experiment, synthetic_panel
from tests.test_preview_stop_eval import snapshot, without_wall_clock

D0, D1, D2, D3 = (pd.Timestamp(d) for d in ('2026-10-05', '2026-10-06', '2026-10-07', '2026-10-08'))
HISTORY = pd.bdate_range('2026-04-01', D3)
DIVIDEND = 5.0  # SPY goes ex-dividend on D2: in a vintage that has the D2 row, every earlier row is scaled by F


def closes(symbol):
    base, step = {'SPY': (500.0, 0.25), 'EFA': (80.0, 0.05)}[symbol]
    return pd.Series([base + step * i for i in range(len(HISTORY))], HISTORY)


F = 1 - DIVIDEND / float(closes('SPY')[D1])  # Yahoo's factor on the rows before the ex-date


def vintage(symbol, through):
    """Yahoo's chart response for ``symbol`` as it reads on the morning of ``through`` (that day's row included): SPY's
    adjclose carries the D2 dividend from the D2 vintage on."""
    c = closes(symbol).loc[:through]
    adj = c.copy()
    if symbol == 'SPY' and through >= D2:
        adj[adj.index < D2] = c[c.index < D2] * F
    days = [d.strftime('%Y-%m-%d') for d in c.index]
    divs = [(D2.strftime('%Y-%m-%d'), DIVIDEND)] if symbol == 'SPY' and through >= D2 else []
    return yahoo_body(symbol, days, c.tolist(), adj.tolist(), dividends=divs)


def alias(symbol, through):
    """``vintage`` as a refetch could serve it after the trader's load (#784 QA): every adjusted close the same float
    (raw = adjclose = the adjusted close), so every mark is equal, but the factor is 1.0 and the dividend is gone."""
    res = vintage(symbol, through)['chart']['result'][0]
    raw, adj = res['indicators']['quote'][0]['close'], res['indicators']['adjclose'][0]['adjclose']
    adjusted = [c * (a / c) for c, a in zip(raw, adj)]   # data._yahoo's arithmetic
    return yahoo_body(symbol, [d.strftime('%Y-%m-%d') for d in closes(symbol).loc[:through].index], adjusted, adjusted)


@contextlib.contextmanager
def provider(script, receipts='1'):
    """lab.data.loaders on a temporary cache with source receipts on, served by ``script``: yields the cache dir."""
    with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
        for p in (patch.object(data, 'CACHE', Path(tmp)), patch.object(data, '_BLOCKED', set()), patch.object(data, '_YAHOO_DOWN', [0.0]), patch.object(data, 'YAHOO_BACKOFF_HOURS', 0),
                  patch('urllib.request.urlopen', script), patch('time.sleep'),
                  patch.object(safety, 'market_data_keys', return_value=TEST_KEYS),
                  patch.dict(os.environ, {'LAB_DATA_RECEIPTS': receipts})):
            stack.enter_context(p)
        yield Path(tmp)


def yahoo_through(holder):
    return Script(yahoo=lambda net, symbol, q: (alias if holder.get('alias') else vintage)(symbol, holder['through']))


def open_marks(symbols, day):
    """The open session's panel and marks on ``day``, as live._plan reads them, and the close frame data.panel
    returned (``loaded``: what names the loads behind the marks)."""
    prices = data.panel(symbols, refresh=True)
    close = prices['close'].loc[:day - pd.Timedelta(days=1)]
    return close, close.ffill().iloc[-1], prices['close']


class Capture(unittest.TestCase):
    def test_an_open_mark_on_an_ex_date_carries_its_factor(self):
        holder = {'through': D2}
        with provider(yahoo_through(holder)) as cache:
            close, last, loaded = open_marks(['SPY', 'EFA'], D2)
            mb = marks_basis.capture({'sleeves': {}}, 'trend', ['SPY', 'EFA'], 'open', close, last, loaded=loaded)
            pointer = rx._pointer(cache / 'receipts', 'SPY.parquet')
            load = rx.loaded(loaded)['bars']['SPY']
        self.assertEqual((mb['schema'], mb['status'], mb['reason'], mb['session']), (1, 'receipted', None, 'open'))
        self.assertEqual((mb['source'], mb['adjustment']), ('yahoo', 'split and dividend'))
        spy = mb['symbols']['SPY']
        self.assertEqual((spy['row'], spy['status'], spy['receipt'], spy['vintage_at']),
                         ('2026-10-06', 'receipted', load['receipt'], load['retrieved_at']))
        self.assertEqual((load['receipt'], load['retrieved_at']), (pointer['receipt'], pointer['retrieved_at']))
        # The factor of the marked row in that vintage, and it reproduces the mark exactly (data._yahoo's arithmetic).
        raw = float(closes('SPY')[D1])
        self.assertEqual(mb['factor_at_mark']['SPY'], (raw * F) / raw)
        self.assertLess(mb['factor_at_mark']['SPY'], 1.0)
        self.assertEqual(raw * mb['factor_at_mark']['SPY'], float(last['SPY']))
        self.assertEqual(mb['factor_at_mark']['EFA'], 1.0)  # observed: EFA's adjclose equals its close
        self.assertEqual(mb['vintage_at'], max(mb['symbols'][s]['vintage_at'] for s in ('SPY', 'EFA')))
        self.assertEqual(json.loads(json.dumps(mb, allow_nan=False)), mb)  # plain JSON, no NaN

    def test_the_day_before_the_ex_date_has_no_factor_yet(self):
        with provider(yahoo_through({'through': D1})):
            close, last, loaded = open_marks(['SPY'], D1)
            mb = marks_basis.capture({'sleeves': {}}, 'trend', ['SPY'], 'open', close, last, loaded=loaded)
        self.assertEqual((mb['status'], mb['symbols']['SPY']['row'], mb['factor_at_mark']['SPY']), ('receipted', '2026-10-05', 1.0))

    def test_a_pruned_raw_page_leaves_the_factor_null_never_one(self):
        with provider(yahoo_through({'through': D2})) as cache:
            close, last, loaded = open_marks(['SPY', 'EFA'], D2)
            for page in (cache / 'receipts' / 'raw').glob('*.json.gz'):
                page.unlink()
            mb = marks_basis.capture({'sleeves': {}}, 'trend', ['SPY', 'EFA'], 'open', close, last, loaded=loaded)
        self.assertEqual(mb['factor_at_mark'], {'EFA': None, 'SPY': None})
        self.assertEqual({s: (e['status'], e['reason']) for s, e in mb['symbols'].items()},
                         {s: ('unverified', "the receipt's raw page is no longer retained") for s in ('EFA', 'SPY')})
        self.assertEqual((mb['status'], mb['reason'], mb['source']), ('partial', 'no mark has a receipted basis', 'yahoo'))

    def test_a_mark_the_receipt_does_not_reproduce_is_unverified(self):
        with provider(yahoo_through({'through': D2})) as cache:
            close, last, loaded = open_marks(['SPY'], D2)
            moved = close.copy()
            moved.iloc[-1] = moved.iloc[-1] + 0.01
            mb = marks_basis.capture({'sleeves': {}}, 'trend', ['SPY'], 'open', moved, moved.ffill().iloc[-1],
                                     loaded=loaded)
            # the loaded receipt's own raw page, read back with a different close on the marked row
            inputs = rx.adjustment_inputs(cache / 'receipts', {'attempts': [{'ok': True, 'source': 'yahoo', 'pages': [
                {'sha256': p} for p in rx.loaded(loaded)['bars']['SPY']['pages']]}]})
            inputs.loc[D1, 'close'] += 0.01
            with patch.object(rx, 'adjustment_inputs', return_value=inputs):
                other = marks_basis.capture({'sleeves': {}}, 'trend', ['SPY'], 'open', close, last, loaded=loaded)
        self.assertEqual((mb['symbols']['SPY']['status'], mb['symbols']['SPY']['reason'], mb['factor_at_mark']['SPY']),
                         ('unverified', 'the marked row is not in the loaded panel', None))
        self.assertEqual((other['symbols']['SPY']['status'], other['symbols']['SPY']['reason'],
                          other['factor_at_mark']['SPY']), ('unverified', "the mark is not this receipt's adjusted close", None))

    def test_the_alpaca_fallback_has_no_factor(self):
        def iex(net, symbol, q):
            c = closes('SPY').loc[:D2]
            return {'bars': {symbol: [alpaca_bar(f'{d:%Y-%m-%d}T04:00:00Z', v) for d, v in c.items()]},
                    'next_page_token': None}
        with provider(Script(iex=iex)):
            close, last, loaded = open_marks(['SPY'], D2)
            mb = marks_basis.capture({'sleeves': {}}, 'trend', ['SPY'], 'open', close, last, loaded=loaded)
        spy = mb['symbols']['SPY']
        self.assertEqual((spy['source'], spy['adjustment'], spy['status'], spy['reason'], mb['factor_at_mark']['SPY']),
                         ('alpaca-sip', 'split and dividend (provider-side)', 'unverified',
                          'provider-side adjustment: its factors are not returned', None))
        self.assertEqual(mb['status'], 'partial')

    def test_crypto_is_unadjusted_and_says_so(self):
        days = pd.date_range('2026-07-01', D3)
        prices = {'BTCUSDT': 60000.0, 'ETHUSDT': 3000.0}
        script = Script(binance=lambda net, pair, q: [kline(f'{d:%Y-%m-%d}', prices[pair] + i) for i, d in enumerate(days)])
        with provider(script) as cache:
            panel = data.panel(['BTC/USD', 'ETH/USD'], refresh=True)
            close = panel['close'].loc[:D2]
            mb = marks_basis.capture({'sleeves': {}}, 'crypto-trend', ['BTC/USD', 'ETH/USD'], 'crypto', close,
                                     close.iloc[-1], loaded=panel['close'])
            pointer = rx._pointer(cache / 'receipts', 'BTC-USD.parquet')
            # The cache file rewritten outside a receipt: no longer the receipt's output, so no longer receipted.
            frame = pd.read_parquet(cache / 'ETH-USD.parquet')
            frame.loc[frame.index[0], 'volume'] += 1
            frame.to_parquet(cache / 'ETH-USD.parquet')
            rewritten = marks_basis.capture({'sleeves': {}}, 'crypto-trend', ['BTC/USD', 'ETH/USD'], 'crypto', close,
                                            close.iloc[-1], loaded=panel['close'])
        btc = mb['symbols']['BTC/USD']
        self.assertEqual((mb['status'], mb['source'], mb['adjustment'], mb['factor_at_mark']),
                         ('receipted', 'binance', 'none', {'BTC/USD': None, 'ETH/USD': None}))
        self.assertEqual((btc['row'], btc['status'], btc['reason'], btc['receipt'], btc['vintage_at']),
                         ('2026-10-07', 'receipted', 'unadjusted source: no adjustment factor', pointer['receipt'],
                          pointer['retrieved_at']))
        self.assertEqual((rewritten['symbols']['ETH/USD']['status'], rewritten['symbols']['ETH/USD']['reason']),
                         ('unverified', 'the cache file is no longer the loaded frame'))
        self.assertEqual((rewritten['status'], rewritten['reason']), ('partial', '1 of 2 marks without a receipted basis'))

    def test_the_close_session_snapshot_is_raw_and_receipted_by_its_trade(self):
        prices = synthetic_panel(['SPY', 'QQQ'])
        snaps = {s: {'dailyBar': {'o': 100, 'h': 101, 'l': 90, 'v': 1},
                     'latestTrade': {'p': 90.5, 't': '2026-09-24T19:39:58.123456Z'}} for s in ('SPY', 'QQQ')}
        today = live._with_today(prices, snaps, pd.Timestamp('2026-09-24'))
        last = today['close'].ffill().iloc[-1]
        with provider(Script()):
            mb = marks_basis.capture({'sleeves': {}}, 'ibs', ['SPY', 'QQQ'], 'close', today['close'], last, snaps)
            missing = marks_basis.capture({'sleeves': {}}, 'ibs', ['SPY', 'QQQ'], 'close', today['close'], last, None)
        self.assertEqual((mb['status'], mb['source'], mb['adjustment'], mb['factor_at_mark']),
                         ('receipted', 'snapshot', 'none', {'QQQ': None, 'SPY': None}))
        self.assertEqual((mb['symbols']['SPY']['row'], mb['symbols']['SPY']['vintage_at'], mb['symbols']['SPY']['reason']),
                         ('2026-09-24', '2026-09-24T19:39:58.123456Z',
                          'snapshot overlay: a raw latest trade, no adjustment factor'))
        self.assertEqual(mb['vintage_at'], '2026-09-24T19:39:58.123456Z')
        self.assertEqual((missing['status'], missing['symbols']['SPY']['reason']),
                         ('partial', 'the snapshot overlay was not kept'))

    def test_a_snapshot_trade_without_a_valid_time_is_never_receipted(self):
        prices = synthetic_panel(['SPY'])
        cases = {'absent': {'p': 90.5}, 'malformed': {'p': 90.5, 't': 'not-a-time'}, 'empty': {'p': 90.5, 't': ''},
                 'no zone': {'p': 90.5, 't': '2026-09-24T19:39:58'}, 'a number': {'p': 90.5, 't': 1758742798},
                 'null': {'p': 90.5, 't': None}}
        for label, trade in cases.items():
            with self.subTest(label):
                snaps = {'SPY': {'dailyBar': {'o': 100, 'h': 101, 'l': 90, 'v': 1}, 'latestTrade': trade}}
                today = live._with_today(prices, snaps, pd.Timestamp('2026-09-24'))
                with provider(Script()):
                    mb = marks_basis.capture({'sleeves': {}}, 'ibs', ['SPY'], 'close', today['close'],
                                             today['close'].ffill().iloc[-1], snaps)
                spy = mb['symbols']['SPY']
                self.assertEqual((spy['source'], spy['row'], spy['status'], spy['reason'], spy['vintage_at']),
                                 ('snapshot', '2026-09-24', 'unverified', 'snapshot trade has no valid time', None))
                self.assertEqual((mb['status'], mb['vintage_at'], mb['factor_at_mark']), ('partial', None, {'SPY': None}))
        valid = {'SPY': {'dailyBar': {'o': 100, 'h': 101, 'l': 90, 'v': 1},
                         'latestTrade': {'p': 90.5, 't': '2026-09-24T19:39:58.123456789Z'}}}
        today = live._with_today(prices, valid, pd.Timestamp('2026-09-24'))
        with provider(Script()):
            mb = marks_basis.capture({'sleeves': {}}, 'ibs', ['SPY'], 'close', today['close'],
                                     today['close'].ffill().iloc[-1], valid)
        self.assertEqual((mb['status'], mb['symbols']['SPY']['vintage_at'], mb['factor_at_mark']),
                         ('receipted', '2026-09-24T19:39:58.123456789Z', {'SPY': None}))

    def test_every_symbol_held_or_exited_is_covered_and_nothing_is_changed(self):
        journal = {'sleeves': {'trend': {'shares': {'SPY': 10, 'OLD': 5, 'GONE': 0}, 'marks': {'SPY': 1.0, 'OLD': 2.0}}},
                   'fill_book': {'sleeves': {'trend': {'qty': {'SPY': 10.0}, 'trades': [{'symbol': 'XLE', 'qty': -3.0}]}}}}
        with provider(yahoo_through({'through': D2})):
            close, last, loaded = open_marks(['SPY', 'EFA'], D2)
            before = (copy.deepcopy(journal), close.copy(), last.copy(), loaded.copy())
            mb = marks_basis.capture(journal, 'trend', ['SPY', 'EFA'], 'open', close, last, loaded=loaded)
        self.assertEqual(mb['held'], {'model': ['OLD', 'SPY'], 'fill': ['SPY', 'XLE']})
        self.assertEqual(sorted(mb['symbols']), ['EFA', 'OLD', 'SPY', 'XLE'])
        self.assertEqual({s: mb['symbols'][s]['status'] for s in ('OLD', 'XLE')}, {'OLD': 'no_mark', 'XLE': 'no_mark'})
        self.assertEqual((mb['status'], mb['reason']), ('partial', '2 of 4 marks without a receipted basis'))
        self.assertEqual(journal, before[0])
        pd.testing.assert_frame_equal(close, before[1], check_exact=True)
        pd.testing.assert_series_equal(last, before[2], check_exact=True)
        pd.testing.assert_frame_equal(loaded, before[3], check_exact=True)

    def test_receipts_off_and_no_index_are_said_so(self):
        with provider(yahoo_through({'through': D2}), receipts='0') as cache:
            close, last, loaded = open_marks(['SPY'], D2)
            off = marks_basis.capture({'sleeves': {}}, 'trend', ['SPY'], 'open', close, last, loaded=loaded)
            with patch.dict(os.environ, {'LAB_DATA_RECEIPTS': '1'}):
                unindexed = marks_basis.capture({'sleeves': {}}, 'trend', ['SPY'], 'open', close, last, loaded=loaded)
        self.assertEqual((off['status'], off['reason'], off['factor_at_mark']),
                         ('unavailable', 'source receipts are off (LAB_DATA_RECEIPTS=0)', {}))
        self.assertEqual(unindexed['symbols']['SPY']['reason'], 'the receipt of the loaded panel is not known')
        self.assertFalse((cache / 'receipts').exists())  # nothing was written by the capture


STAMPS = [d.strftime('%Y-%m-%d') for d in pd.bdate_range('2026-09-21', D2)]


def flat(raw, adj):
    """A Yahoo vintage whose every row has the unadjusted close ``raw`` and the adjclose ``adj`` (factor adj / raw)."""
    return lambda net, symbol, q: yahoo_body(symbol, STAMPS, [raw] * len(STAMPS), [adj] * len(STAMPS))


def switch(holder):
    """Scripted providers the test switches between loads: ``holder`` maps a route to its answer (default: down)."""
    def route(name):
        return lambda net, symbol, q: holder.get(name, down)(net, symbol, q)
    return Script(**{name: route(name) for name in ('yahoo', 'binance', 'iex', 'crypto')})


class LoadedVintage(unittest.TestCase):
    """QA on #784 (P2): after the trader's load another refetch can replace ``current/<cache>.json`` with a vintage whose
    mark is equal by coincidence (loaded raw 100 x factor 0.9 = 90; indexed raw 90 x factor 1.0 = 90), or from another
    source. A mark is receipted only against the load the trader's panel used, or it is unverified."""

    def capture(self, close, last, loaded, universe=('SPY',)):
        return marks_basis.capture({'sleeves': {}}, 'trend', list(universe), 'open', close, last, loaded=loaded)

    def test_the_same_price_with_another_factor_and_vintage_stays_bound_to_the_loaded_receipt(self):
        holder = {'yahoo': flat(100.0, 90.0)}                     # V1: raw 100 x 0.9 = 90, the trader's load
        with provider(switch(holder)) as cache:
            close, last, loaded = open_marks(['SPY'], D2)
            v1 = rx._pointer(cache / 'receipts', 'SPY.parquet')
            holder['yahoo'] = flat(90.0, 90.0)                    # V2: raw 90 x 1.0 = 90, refetched after the load
            data.panel(['SPY'], refresh=True)
            v2 = rx._pointer(cache / 'receipts', 'SPY.parquet')
            mb = self.capture(close, last, loaded)
            unbound = self.capture(close, last, None)              # no loaded panel: nothing to bind to
            copied = self.capture(close, last, loaded.copy())      # equal values, not the frame data.panel returned
            for page in v1['pages']:                               # V1's raw page pruned; V2's is still retained
                (cache / 'receipts' / 'raw' / f'{page}.json.gz').unlink()
            pruned = self.capture(close, last, loaded)
            logged = {r['id']: r for r in rx.read(cache / 'receipts', kind='bars')}
        self.assertEqual(float(last['SPY']), 90.0)
        self.assertNotEqual(v1['receipt'], v2['receipt'])          # the index names V2 when the receipt is built ...
        spy = mb['symbols']['SPY']
        self.assertEqual((mb['status'], spy['status'], spy['source'], spy['row'], spy['receipt'], spy['vintage_at']),
                         ('receipted', 'receipted', 'yahoo', '2026-10-06', v1['receipt'],
                          logged[v1['receipt']]['retrieved_at']))
        self.assertEqual(mb['factor_at_mark']['SPY'], 90.0 / 100.0)  # ... and the mark keeps V1's factor, not V2's 1.0
        for label, other, reason in (('unbound', unbound, 'the receipt of the loaded panel is not known'),
                                     ('copied', copied, 'the receipt of the loaded panel is not known'),
                                     ('pruned', pruned, "the receipt's raw page is no longer retained")):
            with self.subTest(label):
                entry = other['symbols']['SPY']
                self.assertEqual((entry['status'], entry['reason'], other['factor_at_mark']['SPY']),
                                 ('unverified', reason, None))
                self.assertIn((entry['receipt'], entry['vintage_at']),
                              ((None, None), (v1['receipt'], logged[v1['receipt']]['retrieved_at'])))

    def test_the_same_price_from_another_source_is_never_certified_against_the_later_receipt(self):
        holder = {'iex': lambda net, symbol, q: {'bars': {symbol: [alpaca_bar(f'{d}T04:00:00Z', 90.0) for d in STAMPS]},
                                                 'next_page_token': None}}  # V1: Yahoo down, the Alpaca SIP fallback: 90
        with provider(switch(holder)) as cache:
            close, last, loaded = open_marks(['SPY'], D2)
            v1 = rx._pointer(cache / 'receipts', 'SPY.parquet')
            holder.update(yahoo=flat(90.0, 90.0), iex=down)        # V2: Yahoo, raw 90 x 1.0 = 90
            data.panel(['SPY'], refresh=True)
            v2 = rx._pointer(cache / 'receipts', 'SPY.parquet')
            mb = self.capture(close, last, loaded)
        self.assertEqual((v1['source']['key'], v2['source']['key'], float(last['SPY'])), ('alpaca-sip', 'yahoo', 90.0))
        spy = mb['symbols']['SPY']
        self.assertEqual((spy['source'], spy['status'], spy['reason'], spy['receipt'], mb['factor_at_mark']['SPY']),
                         ('alpaca-sip', 'unverified', 'provider-side adjustment: its factors are not returned',
                          v1['receipt'], None))

    def test_a_crypto_mark_from_another_source_is_never_certified_against_the_later_receipt(self):
        days = [d.strftime('%Y-%m-%d') for d in pd.date_range('2026-09-01', D3)]
        holder = {'binance': lambda net, pair, q: [kline(d, 60000.0) for d in days]}   # V1: Binance
        with provider(switch(holder)) as cache:
            panel = data.panel(['BTC/USD'], refresh=True)
            close = panel['close'].loc[:D2]
            v1 = rx._pointer(cache / 'receipts', 'BTC-USD.parquet')
            holder.update(binance=down, crypto=lambda net, symbol, q: {   # V2: the Alpaca fallback, the same closes
                'bars': {symbol: [alpaca_bar(f'{d}T00:00:00Z', 60000.0) for d in days]}, 'next_page_token': None})
            data.panel(['BTC/USD'], refresh=True)
            v2 = rx._pointer(cache / 'receipts', 'BTC-USD.parquet')
            mb = marks_basis.capture({'sleeves': {}}, 'crypto-trend', ['BTC/USD'], 'crypto', close, close.iloc[-1],
                                     loaded=panel['close'])
        self.assertEqual((v1['source']['key'], v2['source']['key']), ('binance', 'alpaca-crypto'))
        btc = mb['symbols']['BTC/USD']
        self.assertEqual((btc['source'], btc['status'], btc['reason'], btc['receipt']),
                         ('binance', 'unverified', 'the cache file is no longer the loaded frame', v1['receipt']))

    CACHED = 'cached load: the receipt cannot be bound to the writer atomically'

    def assertCachedUnverified(self, mb, symbol, receipt):
        entry = mb['symbols'][symbol]
        self.assertEqual((entry['status'], entry['reason'], entry['source'], entry['adjustment'], entry['vintage_at'],
                          entry['receipt'], mb['factor_at_mark'][symbol]),
                         ('unverified', self.CACHED, None, None, None, receipt, None))
        self.assertEqual((mb['status'], mb['source'], mb['vintage_at']), ('partial', None, None))

    def test_a_cached_load_is_never_receipted_even_when_a_writer_of_the_same_frame_races_its_read(self):
        """QA round 2 on #784: ``data.bars`` reads the parquet, then ``_served`` matches the index's writer by the
        served frame's full hash. W2 (raw 90 x 1.0) normalizes to the very frame W1 (raw 100 x 0.9) wrote, so a W2
        refetch indexed between the read and ``_served`` is named as the writer of W1's bytes. A cached load is
        therefore never receipted: not in the plain stale-cache fallback, and never with W2's factor 1.0."""
        def equal(raw, adj):  # open/high/low at ``raw`` too: W1 and W2 normalize to identical OHLCV frames
            def body(net, symbol, q):
                out = yahoo_body(symbol, STAMPS, [raw] * len(STAMPS), [adj] * len(STAMPS))
                quote = out['chart']['result'][0]['indicators']['quote'][0]
                for field in ('open', 'high', 'low'):
                    quote[field] = [raw] * len(STAMPS)
                return out
            return body
        holder = {'yahoo': equal(100.0, 90.0)}
        with provider(switch(holder)) as cache:
            data.panel(['SPY'], refresh=True)                      # W1 writes the cache: factor 0.9
            w1 = rx._pointer(cache / 'receipts', 'SPY.parquet')
            holder['yahoo'] = down                                 # every provider fails: the trader reads the cache
            close, last, loaded = open_marks(['SPY'], D2)
            plain_facts = rx.loaded(loaded)['bars']['SPY']
            plain = self.capture(close, last, loaded)
            served, seen = rx._Load._served, {}

            def raced(rec, df, why):  # the scheduling point between the parquet read and its provenance
                if not seen:
                    seen['read'] = rx.frame_sha256(df)
                    holder['yahoo'] = equal(90.0, 90.0)            # W2: factor 1.0, the same normalized frame
                    data.bars('SPY', refresh=True)
                    holder['yahoo'] = down
                    seen['w2'] = rx._pointer(cache / 'receipts', 'SPY.parquet')
                return served(rec, df, why)
            with patch.object(rx._Load, '_served', raced):
                close2, last2, loaded2 = open_marks(['SPY'], D2)
            raced_facts = rx.loaded(loaded2)['bars']['SPY']
            racy = self.capture(close2, last2, loaded2)
        self.assertEqual((float(last['SPY']), float(last2['SPY'])), (90.0, 90.0))
        # the witness holds: one full frame hash, two writers, and the read's facts name the later one
        self.assertEqual(seen['read'], w1['output_sha256'])
        self.assertEqual(seen['w2']['output_sha256'], w1['output_sha256'])
        self.assertNotEqual(seen['w2']['receipt'], w1['receipt'])
        self.assertEqual((plain_facts['outcome'], plain_facts['written_by']), ('cache', w1['receipt']))
        self.assertEqual((raced_facts['outcome'], raced_facts['written_by']), ('cache', seen['w2']['receipt']))
        # neither is receipted, and no factor is claimed
        self.assertCachedUnverified(plain, 'SPY', plain_facts['receipt'])
        self.assertCachedUnverified(racy, 'SPY', raced_facts['receipt'])

    def test_a_cached_crypto_load_is_never_receipted_either(self):
        days = [d.strftime('%Y-%m-%d') for d in pd.date_range('2026-09-01', D3)]
        holder = {'binance': lambda net, pair, q: [kline(d, 60000.0) for d in days]}
        with provider(switch(holder)):
            data.panel(['BTC/USD'], refresh=True)                  # Binance writes the cache
            holder['binance'] = down                               # Binance and the Alpaca fallback fail: cache read
            panel = data.panel(['BTC/USD'], refresh=True)
            close = panel['close'].loc[:D2]
            facts = rx.loaded(panel['close'])['bars']['BTC/USD']
            mb = marks_basis.capture({'sleeves': {}}, 'crypto-trend', ['BTC/USD'], 'crypto', close, close.iloc[-1],
                                     loaded=panel['close'])
        self.assertEqual(facts['outcome'], 'cache')
        self.assertCachedUnverified(mb, 'BTC/USD', facts['receipt'])

    def test_the_identity_is_the_panel_receipts_own_and_dies_with_the_frame(self):
        with provider(yahoo_through({'through': D2})) as cache:
            prices = data.panel(['SPY', 'EFA'], refresh=True)
            identity = rx.loaded(prices['close'])
            [panel] = rx.read(cache / 'receipts', kind='panel')
            identity['bars']['SPY']['pages'].append('changed by the caller')
            again = rx.loaded(prices['close'])
            cut = rx.loaded(prices['close'].loc[:D1])
            key = id(prices['close'])
            del prices
            gc.collect()
        self.assertEqual(identity['panel'], panel['id'])
        self.assertEqual({s: (f['receipt'], f['output_sha256']) for s, f in again['bars'].items()},
                         {s: (b['receipt'], b['output_sha256']) for s, b in panel['bars'].items()})
        self.assertNotIn('changed by the caller', again['bars']['SPY']['pages'])   # a new dict each time
        self.assertIsNone(cut)
        self.assertNotIn(key, rx._PANELS)


class LedgerRecords(unittest.TestCase):
    def setUp(self):
        self.exp = experiment('trend', 'sma_trend', ['SPY'], {'window': 50}, 0.5)

    def record(self, **kw):
        journal = {'sleeves': {}}
        fill_nav.value(journal, self.exp, 'shares', pd.Series({'SPY': 100.0}), 50000.0, 'r1', '2026-10-06T14:05:00+00:00',
                       1.0, 1.0, {}, {}, '2026-10-05', False, 'open', **kw)
        return journal['fill_book']['outbox'][-1], journal

    def test_the_field_is_written_as_given_after_every_other_field(self):
        mb = {'schema': 1, 'status': 'receipted'}
        bare, bare_journal = self.record()
        with_mb, mb_journal = self.record(marks_basis=mb)
        self.assertNotIn('marks_basis', bare)  # without one: develop's record
        self.assertEqual(list(with_mb)[-1], 'marks_basis')
        self.assertEqual({k: v for k, v in with_mb.items() if k != 'marks_basis'}, bare)
        self.assertIs(with_mb['marks_basis'], mb)
        mb_journal['fill_book']['outbox'][-1].pop('marks_basis')
        self.assertEqual(json.dumps(mb_journal, sort_keys=True), json.dumps(bare_journal, sort_keys=True))

    def test_old_records_without_the_field_stay_readable(self):
        old, _ = self.record()
        new, _ = self.record(marks_basis={'schema': 1, 'status': 'receipted'})
        new = dict(new, id='r2:trend', at='2026-10-07T14:05:00+00:00', date='2026-10-06', status='reconciled')
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, fill_nav.LEDGER).write_text(json.dumps(old) + '\n' + json.dumps(new) + '\n')
            rows = fill_nav.read(Path(tmp))
        self.assertEqual([r.get('marks_basis') for r in rows], [None, {'schema': 1, 'status': 'receipted'}])
        stripped = [{k: v for k, v in r.items() if k != 'marks_basis'} for r in rows]
        self.assertEqual(fill_nav.history(rows), fill_nav.history(stripped))
        points = forward_benchmark.dated_points(rows)['trend']['points']
        self.assertEqual([(p['date'], p['receipted']) for p in points], [('2026-10-05', False), ('2026-10-06', True)])


# ------------------------------------------------------------------ whole sessions, with and without the receipt

class Desk(FillingAlpaca):
    """FillingAlpaca on the weekday calendar the query asks for."""

    def get(self, path):
        if path.startswith('/v2/calendar'):
            q = dict(urllib.parse.parse_qsl(path.split('?', 1)[1]))
            return [{'date': f'{d:%Y-%m-%d}', 'open': '09:30', 'close': '16:00'} for d in pd.bdate_range(q['start'], q['end'])]
        return super().get(path)


def rotation(exp, prices):
    """SPY first; from the run that marks SPY at its ex-date factor (D2), EFA: a rotation out at that mark."""
    return {'SPY': 0.5} if prices['close'].index[-1] < D1 else {'EFA': 0.5}


def equity_sessions(mode='receipt', seen=None):
    """Three executed open sessions (D1, D2, D3) of one ETF sleeve on lab.data.loaders's real loaders, scripted Yahoo vintages
    and receipts on. ``mode``: ``receipt`` (the code as it is), ``none`` (no capture: develop's records), ``raises``
    (the capture raises), ``symbol_raises`` (every symbol's read raises), ``raced`` (between the trader's load and its
    receipt a refetch indexes ``alias``, the same marks without the factor; ``seen`` gets SPY's loaded and indexed
    receipt ids at each capture)."""
    holder = {'through': None}
    exp = experiment('trend', 'sma_trend', ['SPY', 'EFA'], {'window': 50}, 0.5)
    api, reports = Desk(), []
    real_capture = marks_basis.capture

    def raced(journal, name, universe, session, close, last, snaps=None, cache=None, loaded=None):
        holder['alias'] = True
        try:
            data.panel(list(universe), refresh=True)
        finally:
            holder['alias'] = False
        seen.append({'loaded': rx.loaded(loaded)['bars']['SPY']['receipt'],
                     'indexed': rx._pointer(data.CACHE / 'receipts', 'SPY.parquet')['receipt']})
        return real_capture(journal, name, universe, session, close, last, snaps, cache, loaded=loaded)
    patches = {'none': [patch.object(live, '_marks_basis', lambda *a, **k: None)],
               'raises': [patch.object(marks_basis, 'capture', side_effect=RuntimeError('boom'))],
               'symbol_raises': [patch.object(marks_basis, '_symbol', side_effect=OSError('disk'))],
               'raced': [patch.object(marks_basis, 'capture', raced)]}.get(mode, [])
    with provider(yahoo_through(holder)) as cache, tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
        (Path(tmp) / 'state.json').write_text(json.dumps({'runs': [], 'sleeves': {}}))
        for p in (patch.object(live, 'STATE_DIR', Path(tmp)), patch.object(live, 'Alpaca', return_value=api),
                  patch.object(live, 'passing', return_value=[exp]), patch.object(live, 'sleeve_targets', rotation),
                  patch.object(live, 'restore_fence', return_value=None), *patches):
            stack.enter_context(p)
        for day in (D1, D2, D3):
            holder['through'] = day
            now = datetime(day.year, day.month, day.day, 14, 5, tzinfo=timezone.utc)  # 10:05 New York
            api.clock = now
            reports.append(live.run(execute=True, session='open', now=now))
        files = snapshot(Path(tmp))
        receipts = rx.read(cache / 'receipts', kind='bars')
    return reports, api.orders, files, receipts


def valuations(files, drop=True):
    rows = [json.loads(line) for line in files['valuations.jsonl'].decode().splitlines()]
    return [{k: v for k, v in r.items() if k != 'marks_basis'} if drop else r for r in rows]


class DisplayOnly(unittest.TestCase):
    """The same sessions with the receipt, without it, and with it failing: byte-identical orders, journal, decision
    trace, split records and NAVs; only the valuation records' new field differs."""

    @classmethod
    def setUpClass(cls):
        cls.seen = []
        cls.runs = {mode: equity_sessions(mode, cls.seen) for mode in ('receipt', 'none', 'raises', 'symbol_raises',
                                                                        'raced')}

    def test_orders_journal_trace_and_navs_are_byte_identical(self):
        base_reports, base_orders, base_files, _ = self.runs['none']
        self.assertEqual(set(base_files), {'state.json', 'decision_trace.jsonl', 'valuations.jsonl', 'fill_splits.jsonl',
                                           'vetoes.jsonl'})
        self.assertTrue(base_orders)
        self.assertNotIn('marks_basis', base_files['valuations.jsonl'].decode())  # develop's records
        for mode in ('receipt', 'raises', 'symbol_raises', 'raced'):
            with self.subTest(mode):
                reports, orders, files, _ = self.runs[mode]
                self.assertEqual(json.dumps(orders, sort_keys=True), json.dumps(base_orders, sort_keys=True))
                self.assertEqual(set(files), set(base_files))
                for name in ('state.json', 'decision_trace.jsonl', 'vetoes.jsonl'):
                    self.assertEqual(files[name], base_files[name], name)
                self.assertEqual(without_wall_clock(files)['fill_splits.jsonl'],
                                 without_wall_clock(base_files)['fill_splits.jsonl'])
                self.assertEqual(json.dumps(reports, sort_keys=True, default=str),
                                 json.dumps(base_reports, sort_keys=True, default=str))
                # each valuation line, once its marks_basis is taken out, is develop's line byte for byte
                rows = valuations(files, drop=False)
                self.assertTrue(rows and all('marks_basis' in r for r in rows))
                self.assertEqual('\n'.join(json.dumps(r, default=str) for r in valuations(files)) + '\n',
                                 base_files['valuations.jsonl'].decode())
                self.assertEqual([(r['model_nav'], r['fill_nav']) for r in rows],
                                 [(r['model_nav'], r['fill_nav']) for r in valuations(base_files)])

    def test_the_rotation_out_at_an_ex_date_mark_is_visible_in_the_records(self):
        _, _, files, receipts = self.runs['receipt']
        rows = {r['date']: r['marks_basis'] for r in valuations(files, drop=False)}
        self.assertEqual(sorted(rows), ['2026-10-05', '2026-10-06', '2026-10-07'])
        self.assertTrue(all(mb['status'] == 'receipted' and mb['source'] == 'yahoo' for mb in rows.values()))
        d1, d2, d3 = rows['2026-10-05'], rows['2026-10-06'], rows['2026-10-07']
        self.assertEqual((d1['held'], d1['factor_at_mark']), ({'model': [], 'fill': []}, {'EFA': 1.0, 'SPY': 1.0}))
        # D2's open run marks SPY on the D1 row of a vintage that has the D2 ex-date: factor F, while SPY is held ...
        raw = float(closes('SPY')[D1])
        self.assertEqual(d2['held'], {'model': ['SPY'], 'fill': ['SPY']})
        self.assertEqual(d2['factor_at_mark']['SPY'], (raw * F) / raw)
        self.assertLess(d2['factor_at_mark']['SPY'], 1.0)
        # ... and leaves the model at that mark: D3 carries EFA only, and its own SPY row (D2) has no factor below 1.
        self.assertEqual(d3['held'], {'model': ['EFA'], 'fill': ['EFA', 'SPY']})
        self.assertEqual(d3['factor_at_mark'], {'EFA': 1.0, 'SPY': 1.0})
        # The receipt named is the real recorder's, and its vintage time is the receipt's.
        spy = {r['id']: r for r in receipts if r['symbol'] == 'SPY'}
        self.assertEqual(spy[d2['symbols']['SPY']['receipt']]['retrieved_at'], d2['symbols']['SPY']['vintage_at'])

    def test_a_refetch_between_the_load_and_the_receipt_cannot_rebind_a_mark(self):
        rows = [r['marks_basis'] for r in valuations(self.runs['raced'][2], drop=False)]
        clean = [r['marks_basis'] for r in valuations(self.runs['receipt'][2], drop=False)]
        self.assertEqual(len(self.seen), 3)
        for mb, seen in zip(rows, self.seen):
            self.assertNotEqual(seen['indexed'], seen['loaded'])    # the index named the refetch when it was built
            self.assertEqual(mb['symbols']['SPY']['receipt'], seen['loaded'])
        # statuses, sources and factors are those of the run without the refetch: D2 keeps SPY's ex-date factor
        self.assertEqual([(mb['status'], mb['source'], mb['factor_at_mark']) for mb in rows],
                         [(mb['status'], mb['source'], mb['factor_at_mark']) for mb in clean])
        self.assertLess(rows[1]['factor_at_mark']['SPY'], 1.0)

    def test_a_failing_receipt_is_recorded_unavailable_and_the_session_goes_on(self):
        rows = valuations(self.runs['raises'][2], drop=False)
        self.assertEqual({json.dumps(r['marks_basis'], sort_keys=True) for r in rows},
                         {json.dumps({'schema': 1, 'status': 'unavailable',
                                      'reason': 'receipt read failed (RuntimeError: boom)'}, sort_keys=True)})
        for mb in (r['marks_basis'] for r in valuations(self.runs['symbol_raises'][2], drop=False)):
            self.assertEqual((mb['status'], mb['reason']), ('partial', 'no mark has a receipted basis'))
            self.assertEqual({e['reason'] for e in mb['symbols'].values()}, {'receipt read failed (OSError)'})
            self.assertEqual(set(mb['factor_at_mark'].values()), {None})


def crypto_session(mode='receipt'):
    days = pd.date_range('2026-06-01', D3)
    base = {'BTCUSDT': 60000.0, 'ETHUSDT': 3000.0}
    script = Script(binance=lambda net, pair, q: [kline(f'{d:%Y-%m-%d}', base[pair] * (1 + 0.002 * i)) for i, d in enumerate(days)])
    exp = experiment('crypto-receipt', 'crypto_trend', ['BTC/USD', 'ETH/USD'], {'lookback': 28, 'rebalance': 1, 'target_vol': 0.4}, 0.1)
    api = FakeAlpaca()
    api.trades = {'BTC/USD': 70000.0, 'ETH/USD': 3500.0}
    with provider(script), tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
        (Path(tmp) / 'state.json').write_text(json.dumps({'runs': [], 'sleeves': {}}))
        for p in (patch.object(live, 'STATE_DIR', Path(tmp)), patch.object(live, 'Alpaca', return_value=api),
                  patch.object(live, 'passing', return_value=[exp]), patch.object(live, 'crypto_buy_holds', return_value={}),
                  patch.object(live, 'restore_fence', return_value=None),
                  *([patch.object(live, '_marks_basis', lambda *a, **k: None)] if mode == 'none' else [])):
            stack.enter_context(p)
        report = live.run(execute=True, session='crypto', now=datetime(2026, 10, 8, 0, 10, tzinfo=timezone.utc))
        files = snapshot(Path(tmp))
    return report, api.orders, files


TRADE_AT = '2026-09-24T19:39:58.123456789Z'


class TimedAlpaca(FakeAlpaca):
    """FakeAlpaca whose snapshot trades carry their time, as Alpaca's do (``latestTrade.t``)."""

    def snapshots(self, symbols):
        out = super().snapshots(symbols)
        for snap in out.values():
            snap['latestTrade']['t'] = TRADE_AT
        return out


def close_session(mode='receipt', api_class=FakeAlpaca):
    api = api_class(positions={'XYZ': 5})
    exp = experiment('ibs', 'ibs_reversion', ['SPY', 'QQQ'], {'entry': 0.2, 'exit': 0.8})
    with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
        (Path(tmp) / 'state.json').write_text(json.dumps({'runs': [], 'sleeves': {}}))
        for p in (patch.object(live, 'STATE_DIR', Path(tmp)), patch.object(live, 'Alpaca', return_value=api),
                  patch.object(live, 'passing', return_value=[exp]), patch.object(live.data, 'panel', synthetic_panel),
                  patch.object(live, 'restore_fence', return_value=None), patch.dict(os.environ, {'LAB_DATA_RECEIPTS': '1'}),
                  *([patch.object(live, '_marks_basis', lambda *a, **k: None)] if mode == 'none' else [])):
            stack.enter_context(p)
        report = live.run(execute=True, now=datetime(2026, 9, 24, 19, 40, tzinfo=timezone.utc))  # 15:40 New York
        files = snapshot(Path(tmp))
    return report, api.orders, files


class OtherSessions(unittest.TestCase):
    def assertDisplayOnly(self, run):
        (report, orders, files), (base_report, base_orders, base_files) = run('receipt'), run('none')
        self.assertTrue(orders)
        self.assertEqual(json.dumps(orders, sort_keys=True), json.dumps(base_orders, sort_keys=True))
        self.assertEqual(set(files), set(base_files))
        for name in set(files) - {'valuations.jsonl', 'fill_splits.jsonl'}:
            self.assertEqual(files[name], base_files[name], name)
        self.assertEqual(without_wall_clock(files).get('fill_splits.jsonl'), without_wall_clock(base_files).get('fill_splits.jsonl'))
        self.assertEqual(json.dumps(report, sort_keys=True, default=str), json.dumps(base_report, sort_keys=True, default=str))
        self.assertEqual('\n'.join(json.dumps(r, default=str) for r in valuations(files)) + '\n',
                         base_files['valuations.jsonl'].decode())
        return valuations(files, drop=False)

    def test_the_crypto_session_is_byte_identical_and_receipts_binance(self):
        [row] = self.assertDisplayOnly(crypto_session)
        mb = row['marks_basis']
        self.assertEqual((mb['status'], mb['source'], mb['adjustment'], mb['session']), ('receipted', 'binance', 'none', 'crypto'))
        self.assertEqual(mb['factor_at_mark'], {'BTC/USD': None, 'ETH/USD': None})
        self.assertEqual({e['row'] for e in mb['symbols'].values()}, {'2026-10-07'})

    def test_the_close_session_is_byte_identical_and_receipts_its_snapshot(self):
        [row] = self.assertDisplayOnly(lambda mode: close_session(mode, TimedAlpaca))
        mb = row['marks_basis']
        self.assertEqual((mb['status'], mb['source'], mb['session'], mb['factor_at_mark'], mb['vintage_at']),
                         ('receipted', 'snapshot', 'close', {'QQQ': None, 'SPY': None}, TRADE_AT))
        self.assertEqual({(e['row'], e['vintage_at']) for e in mb['symbols'].values()}, {('2026-09-24', TRADE_AT)})

    def test_a_close_session_snapshot_without_a_trade_time_is_unverified_and_changes_nothing(self):
        [row] = self.assertDisplayOnly(close_session)   # FakeAlpaca's latestTrade has a price and no time
        mb = row['marks_basis']
        self.assertEqual((mb['status'], mb['reason'], mb['source'], mb['vintage_at'], mb['factor_at_mark']),
                         ('partial', 'no mark has a receipted basis', 'snapshot', None, {'QQQ': None, 'SPY': None}))
        self.assertEqual({(e['row'], e['status'], e['reason'], e['vintage_at']) for e in mb['symbols'].values()},
                         {('2026-09-24', 'unverified', 'snapshot trade has no valid time', None)})


class ForwardBenchmarkCoverage(unittest.TestCase):
    """The forward benchmark reports how much of a leg's span is receipted; it never unlocks the comparison (#778)."""

    def test_coverage_is_counted_and_basis_check_stays_unverified(self):
        def row(day, nav, mb):
            r = {'id': f'{day}-open:trend', 'at': f'{day}T14:05:00+00:00', 'date': day, 'session': 'open', 'sleeve': 'trend',
                 'config': {'hash': 'abc'}, 'inception': '2026-10-01T14:05:00+00:00', 'model_nav': nav, 'fill_nav': nav,
                 'status': 'inception' if day == '2026-10-01' else 'reconciled',
                 'reason': 'new sleeve, starts flat' if day == '2026-10-01' else None, 'capital_flow': 0.0}
            return {**r, **({'marks_basis': mb} if mb is not None else {})}
        receipted = {'schema': 1, 'status': 'receipted'}
        records = [row('2026-10-01', 1.0, None), row('2026-10-02', 1.01, {'schema': 1, 'status': 'partial'}),
                   row('2026-10-05', 1.02, receipted), row('2026-10-06', 1.03, receipted)]
        prices = {d: 100.0 + i for i, d in enumerate(('2026-10-01', '2026-10-02', '2026-10-05', '2026-10-06'))}
        now = datetime(2026, 10, 7, 12, tzinfo=timezone.utc)
        result = forward_benchmark.build(records, {'trend': {'symbol': 'SPY', 'error': None}},
                                         {'SPY': {'prices': prices, 'source_last': '2026-10-06'}}, now,
                                         {'stocks': '2026-10-06', 'crypto': '2026-10-06'})
        summary = result['sleeves']['trend']
        for leg in ('fill', 'model'):
            self.assertEqual(summary[leg]['receipts'], {'receipted': 2, 'records': 4})
            self.assertIsNone(summary[leg]['difference_pp'])
        self.assertEqual(summary['basis_check'], 'unverified')
        whole = forward_benchmark.build([row(r['date'], r['model_nav'], receipted) for r in records],
                                        {'trend': {'symbol': 'SPY', 'error': None}},
                                        {'SPY': {'prices': prices, 'source_last': '2026-10-06'}}, now,
                                        {'stocks': '2026-10-06', 'crypto': '2026-10-06'})['sleeves']['trend']
        self.assertEqual(whole['fill']['receipts'], {'receipted': 4, 'records': 4})
        self.assertEqual((whole['basis_check'], whole['fill']['difference_pp']), ('unverified', None))  # not unlocked here
        self.assertEqual(forward_benchmark._empty_leg('x', None)['receipts'], {'receipted': 0, 'records': 0})


if __name__ == '__main__':
    unittest.main()

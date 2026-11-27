"""lab/marketdata/kalshi_books.py (#3498): the keyless Kalshi order-book recorder of kalshi-maker-queue-forward.
Parsing recorded fixtures of real public responses, the universe listing and its cap, change detection, restart-safe
append, day files, coverage, the request backoff, the disk floor, bounded memory, the loader and the scheduler job
``kbook_record``. No network: a fake ``Http`` and a fake opener."""
from __future__ import annotations

import gzip
import json
import os
import random
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from lab.marketdata import kalshi_books as kb
from lab.marketdata import liquidations as liq

FIXTURE = Path(__file__).parent / 'fixtures' / 'kalshi_books' / 'live_2026-11-24.json'
H = liq.HOUR_MS
T0 = int(datetime(2026, 12, 14, tzinfo=timezone.utc).timestamp() * 1000)  # an hour boundary, the window's first day


def fixture() -> dict:
    return json.loads(FIXTURE.read_text())


class FakeHttp:
    """``get`` answers from ``routes`` (path -> a dict, a list of dicts paged by cursor, or a callable of params);
    an Exception value is raised. Counts requests as ``Http`` does."""

    def __init__(self, routes):
        self.routes, self.calls = routes, []
        self.requests = self.bytes = self.throttled = 0

    def get(self, path, params=None, gap=0):
        self.calls.append((path, dict(params or {})))
        self.requests += 1
        value = self.routes[path]
        if callable(value):
            value = value(params or {})
        if isinstance(value, Exception):
            raise value
        return value


def book(ticker, yes=(('0.0100', '5.00'),), no=(('0.9800', '7.00'),)):
    return {'ticker': ticker, 'orderbook_fp': {'yes_dollars': [list(lv) for lv in yes], 'no_dollars': [list(lv) for lv in no]}}


class Books:
    """A fake ``/markets/orderbooks``: each ticker's book from ``state`` (default: a fixed one)."""

    def __init__(self):
        self.state = {}

    def __call__(self, params):
        return {'orderbooks': [self.state.get(k) or book(k) for k in params['tickers']]}


def recorder(root, tickers, routes=None, clock=None, free=lambda root: 10 ** 6):
    books = Books()
    rec = kb.Recorder(root, http=FakeHttp({'/markets/orderbooks': books, **(routes or {})}),
                      clock=clock or (lambda: T0 / 1000 + 30), free=free)
    rec.universe = sorted(tickers)
    rec.session = T0
    return rec, books


class Parsing(unittest.TestCase):
    def test_the_recorded_batch_parses_to_ten_levels_best_last_as_strings(self):
        books = fixture()['orderbooks']['orderbooks']
        self.assertTrue(books)
        deep = 0
        for ob in books:
            k, yes, no = kb.parse_book(ob)
            self.assertEqual(k, ob['ticker'])
            for side, key in ((yes, 'yes_dollars'), (no, 'no_dollars')):
                full = ob['orderbook_fp'].get(key) or []
                self.assertEqual(side, full[-kb.DEPTH:])  # the best levels: Kalshi sends best price last
                self.assertLessEqual(len(side), kb.DEPTH)
                prices = [float(p) for p, _ in side]
                self.assertEqual(prices, sorted(prices))
                self.assertTrue(all(isinstance(p, str) and isinstance(s, str) for p, s in side))
                deep += len(full) > kb.DEPTH
        self.assertGreater(deep, 0, 'the fixture holds a book deeper than DEPTH')

    def test_an_empty_side_is_an_empty_ladder(self):
        self.assertEqual(kb.parse_book({'ticker': 'X', 'orderbook_fp': {}}), ('X', [], []))
        self.assertEqual(kb.parse_book({'ticker': 'X', 'orderbook_fp': {'yes_dollars': None}}), ('X', [], []))

    def test_a_malformed_book_is_refused_never_guessed(self):
        for bad in ({}, {'ticker': 1}, {'ticker': 'X', 'orderbook_fp': []},
                    {'ticker': 'X', 'orderbook_fp': {'yes_dollars': [[0.01, 5]]}},
                    {'ticker': 'X', 'orderbook_fp': {'no_dollars': [['0.01']]}}):
            with self.assertRaises(ValueError):
                kb.parse_book(bad)

    def test_the_host_is_the_desks_kalshi_market_data_host(self):
        from lab.predmarkets import kalshi
        self.assertEqual(kb.BASE, kalshi.BASE)


class Listing(unittest.TestCase):
    def setUp(self):
        self.fx = fixture()
        self.http = FakeHttp({
            '/series': lambda p: self.fx['series'][p['category']],
            '/markets': self.markets,
            '/events': lambda p: self.fx['events'],
        })

    def markets(self, p):
        if 'series_ticker' in p:
            return self.fx['markets_pinned']
        if 'event_ticker' in p:
            return self.fx['markets_event']
        return self.fx['markets_window']

    def test_series_keep_only_their_own_category_and_never_kxmve(self):
        cats = kb.series_categories(self.http)
        self.assertEqual(set(cats.values()), set(kb.CATEGORIES))
        # Kalshi answers ?category=X with every series that lists X among its categories; only its own one counts.
        foreign = [(cat, s['ticker']) for cat, c in self.fx['series'].items() for s in c['series']
                   if s['category'] != cat]
        self.assertTrue(foreign, 'the fixture holds a series listed under another category')
        for cat, t in foreign:
            self.assertNotEqual(cats.get(t), cat)
        own = {s['ticker']: s['category'] for c in self.fx['series'].values() for s in c['series']}
        for t, c in cats.items():
            self.assertEqual(own[t], c)
            self.assertFalse(t.startswith('KXMVE'))
        self.assertEqual(cats['KXFEDDECISION'], 'Economics')

    def test_no_series_at_all_is_a_failure_not_an_empty_universe(self):
        http = FakeHttp({'/series': {'series': []}})
        with self.assertRaises(RuntimeError):
            kb.series_categories(http)

    def test_the_window_listing_keeps_economics_and_financials_markets(self):
        cats = kb.series_categories(self.http)
        out = kb.window_candidates(self.http, cats, T0 // 1000)
        listed = self.fx['markets_window']['markets']
        self.assertTrue(out)
        self.assertLess(len(out), len(listed), 'the fixture page holds markets outside the categories')
        self.assertTrue(all(c.category in kb.WINDOW_CATEGORIES for c in out))
        path, params = [c for c in self.http.calls if c[0] == '/markets'][0]
        self.assertEqual((params['status'], params['mve_filter']), ('open', 'exclude'))
        self.assertEqual(params['max_close_ts'] - params['min_close_ts'], kb.HORIZON_S)

    def test_pinned_and_mentions_listings(self):
        cats = kb.series_categories(self.http)
        fed = kb.pinned_candidates(self.http, cats)
        self.assertTrue(fed)
        self.assertEqual({c.series for c in fed}, {'KXFEDDECISION'})
        mentions = kb.mentions_candidates(self.http, cats)
        self.assertTrue(mentions)
        self.assertEqual({c.category for c in mentions}, {'Mentions'})
        asked = [p['event_ticker'] for path, p in self.http.calls if path == '/markets' and 'event_ticker' in p]
        wanted = [e['event_ticker'] for e in self.fx['events']['events'] if cats.get(e['series_ticker']) == 'Mentions']
        self.assertEqual(asked, wanted)

    def test_series_of_reads_the_event_head_and_the_legacy_kx_name(self):
        cats = {'KXFEDDECISION': 'Economics', 'KXCHINAUSGDP': 'Economics'}
        self.assertEqual(kb.series_of('KXFEDDECISION-26DEC', cats), 'KXFEDDECISION')
        self.assertEqual(kb.series_of('CHINAUSGDP', cats), 'KXCHINAUSGDP')
        self.assertIsNone(kb.series_of('KXNFLGAME-26DEC01', cats))

    def test_a_paged_listing_follows_the_cursor_and_refuses_a_runaway(self):
        pages = {None: {'markets': [{'ticker': 'A'}], 'cursor': 'c1'}, 'c1': {'markets': [{'ticker': 'B'}], 'cursor': ''}}
        http = FakeHttp({'/markets': lambda p: pages[p.get('cursor')]})
        self.assertEqual([m['ticker'] for m in kb._paged(http, '/markets', {}, 'markets')], ['A', 'B'])
        endless = FakeHttp({'/markets': {'markets': [], 'cursor': 'again'}})
        with patch.object(kb, 'MAX_PAGES', 3), self.assertRaises(RuntimeError):
            list(kb._paged(endless, '/markets', {}, 'markets'))


def cand(t, cat='Financials', vol=0.0, close='2026-12-15T00:00:00Z', series=None):
    return kb.Candidate(t, series or t.split('-')[0], cat, close, vol)


def patched_listing(window=(), pinned=(), mentions=()):
    """The three listings patched, and /series answered by the series map ``SERIES``."""
    return (patch.object(kb, 'window_candidates', return_value=list(window)),
            patch.object(kb, 'pinned_candidates', return_value=list(pinned)),
            patch.object(kb, 'mentions_candidates', return_value=list(mentions)))


SERIES = {'KXINX': ['Financials', 'quadratic', 1], 'KXFEDDECISION': ['Economics', 'quadratic_with_maker_fees', 1],
          'KXMENTION': ['Mentions', 'quadratic', 0.5], 'KXNFL': ['Sports', 'quadratic', 1]}


def series_routes():
    return {'/series': lambda p: {'series': [{'ticker': t, 'category': v[0], 'fee_type': v[1], 'fee_multiplier': v[2]}
                                             for t, v in SERIES.items() if v[0] == p['category'] or t == 'KXNFL']}}


def relist(rec, **listings):
    a, b, c = patched_listing(**listings)
    with a, b, c:
        return rec.relist()


class Rule(unittest.TestCase):
    """The frozen universe rule (kalshi-maker-queue-forward fixed.recorder): volume_24h >= MIN_VOLUME_24H or pinned,
    cut by rank only above CAP."""

    def pool(self):
        out = [cand(f'KXFEDDECISION-27JAN-H{i}', 'Economics', vol=i, series='KXFEDDECISION') for i in range(5)]
        out += [cand(f'KXINX-F{i:03}', 'Financials', vol=1000 - i) for i in range(200)]
        out += [cand(f'KXCPI-E{i:03}', 'Economics', vol=50 + i) for i in range(100)]  # 50..149: half pass
        out += [cand(f'KXMENTION-M{i:03}', 'Mentions', vol=i * 10, close='2027-03-01T00:00:00Z') for i in range(30)]
        return out

    def test_every_candidate_at_the_threshold_and_every_pinned_one_is_kept_below_the_cap(self):
        kept, status = kb.select(self.pool(), cap=kb.CAP)
        names = {c.ticker for c in kept}
        want = {c.ticker for c in self.pool() if c.volume_24h >= kb.MIN_VOLUME_24H or c.series == 'KXFEDDECISION'}
        self.assertEqual(names, want)
        self.assertTrue({f'KXFEDDECISION-27JAN-H{i}' for i in range(5)} <= names)  # volume 0..4, pinned
        self.assertIn('KXCPI-E050', names)   # exactly 100
        self.assertNotIn('KXCPI-E049', names)
        self.assertEqual(status['KXCPI-E049'], (99, 'low'))
        self.assertEqual(status['KXCPI-E050'], (100, 'kept'))
        self.assertEqual(set(status), {c.ticker for c in self.pool()})
        self.assertNotIn('cap', {v[1] for v in status.values()})
        self.assertEqual([c.ticker for c in kept], sorted(names))

    def test_no_quota_per_category(self):
        kept, _ = kb.select(self.pool(), cap=kb.CAP)
        self.assertEqual(sum(c.category == 'Financials' for c in kept), 200)
        self.assertEqual(sum(c.category == 'Mentions' for c in kept), 20)  # volume 100..290

    def test_over_the_cap_the_pinned_first_then_volume(self):
        kept, status = kb.select(self.pool(), cap=60)
        names = {c.ticker for c in kept}
        self.assertEqual(len(kept), 60)
        self.assertTrue({f'KXFEDDECISION-27JAN-H{i}' for i in range(5)} <= names)
        self.assertEqual(names - {f'KXFEDDECISION-27JAN-H{i}' for i in range(5)}, {f'KXINX-F{i:03}' for i in range(55)})
        self.assertEqual(status['KXINX-F055'], (945, 'cap'))
        self.assertEqual(status['KXCPI-E000'], (50, 'low'))

    def test_ties_break_by_the_soonest_close_then_the_ticker(self):
        pool = [cand('KXB-2', vol=200, close='2026-12-16'), cand('KXA-1', vol=200, close='2026-12-16'),
                cand('KXC-0', vol=200, close='2026-12-15')]
        kept, status = kb.select(pool, cap=2)
        self.assertEqual([c.ticker for c in kept], ['KXA-1', 'KXC-0'])
        self.assertEqual(status['KXB-2'], (200, 'cap'))

    def test_the_same_candidates_in_any_order_give_the_same_universe(self):
        pool = self.pool() + self.pool()[:10]  # a market listed twice counts once
        first = kb.select(pool, cap=80)
        for seed in range(5):
            random.Random(seed).shuffle(pool)
            self.assertEqual(kb.select(pool, cap=80), first)

    def test_the_frozen_constants(self):
        # kalshi-maker-queue-forward.toml fixed.recorder: >= min_volume_24h / 5, cap 1,500, 60 s, 10 levels, 95%.
        self.assertEqual((kb.MIN_VOLUME_24H, kb.CAP, kb.SWEEP_S, kb.DEPTH, kb.OK_SHARE, kb.HORIZON_S, kb.BATCH),
                         (100, 1500, 60, 10, 0.95, 7 * 86400, 100))
        self.assertEqual(kb.CATEGORIES, ('Mentions', 'Economics', 'Financials'))
        self.assertEqual(kb.PINNED_SERIES, ('KXFEDDECISION',))


class Relist(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.day = kb.day_of(T0)

    def rec(self, universe=()):
        rec, _ = recorder(self.root, list(universe), routes=series_routes())
        return rec

    def test_the_relist_line_logs_every_candidate_kept_or_dropped_and_swaps_the_universe(self):
        rec = self.rec()
        rec.cap = 3
        rec.last = {'GONE': 1}
        relist(rec, window=[cand(f'KXINX-{i}', vol=60 * i) for i in range(5)],
               pinned=[cand('KXFEDDECISION-X', 'Economics', series='KXFEDDECISION')])
        lines = [r for r in kb.read_universe(self.root, self.day, self.day) if r['event'] == 'relist']
        self.assertEqual(rec.universe, ['KXFEDDECISION-X', 'KXINX-3', 'KXINX-4'])
        self.assertEqual(rec.last, {})  # a hash of a market no longer listed is dropped
        self.assertEqual(lines[-1]['kept'], rec.universe)
        self.assertEqual(lines[-1]['candidates'], [['KXFEDDECISION-X', 0.0, 'kept'], ['KXINX-0', 0.0, 'low'],
                                                   ['KXINX-1', 60.0, 'low'], ['KXINX-2', 120.0, 'cap'],
                                                   ['KXINX-3', 180.0, 'kept'], ['KXINX-4', 240.0, 'kept']])
        self.assertEqual(lines[-1]['rule'], {'min_volume_24h': 100, 'cap': 3, 'horizon_s': 7 * 86400,
                                             'pinned': ['KXFEDDECISION'], 'categories': list(kb.CATEGORIES)})
        self.assertEqual((lines[-1]['candidates_count'], lines[-1]['kept_count'], lines[-1]['capped']), (6, 3, 1))

    def test_the_series_map_is_written_each_time_it_is_read(self):
        rec = self.rec()
        relist(rec, window=[cand('KXINX-1', vol=500)])
        relist(rec, window=[cand('KXINX-1', vol=500)])  # within SERIES_S: not read again
        maps = [r for r in kb.read_universe(self.root, self.day, self.day) if r['event'] == 'series']
        self.assertEqual(len(maps), 1)
        self.assertEqual(maps[0]['series'], SERIES)  # the foreign Sports series too, with its own category
        self.assertEqual(sum(1 for path, _ in rec.http.calls if path == '/series'), 3)

    def test_a_first_seen_line_once_per_new_ticker_with_its_metadata(self):
        rec = self.rec()
        fed = kb.Candidate('KXFEDDECISION-27JAN-H0', 'KXFEDDECISION', 'Economics', '2027-01-27T18:59:00Z', 5.0,
                           'KXFEDDECISION-27JAN', '2026-01-01T00:00:00Z', '2027-01-27T19:05:00Z', 'linear_cent')
        relist(rec, window=[cand('KXINX-1', vol=500)], pinned=[fed])
        relist(rec, window=[cand('KXINX-1', vol=500), cand('KXINX-2', vol=500)], pinned=[fed])
        seen = kb.read_first_seen(self.root, self.day, self.day)
        self.assertEqual(sorted(seen), ['KXFEDDECISION-27JAN-H0', 'KXINX-1', 'KXINX-2'])
        lines = list(kb._records(self.root / 'first_seen', [self.day]))
        self.assertEqual(len(lines), 3)  # never twice
        f = seen['KXFEDDECISION-27JAN-H0']
        self.assertEqual({k: f[k] for k in ('event_ticker', 'series', 'category', 'open_time', 'close_time',
                                            'expected_expiration_time', 'price_level_structure', 'fee_type',
                                            'fee_multiplier')},
                         {'event_ticker': 'KXFEDDECISION-27JAN', 'series': 'KXFEDDECISION', 'category': 'Economics',
                          'open_time': '2026-01-01T00:00:00Z', 'close_time': '2027-01-27T18:59:00Z',
                          'expected_expiration_time': '2027-01-27T19:05:00Z', 'price_level_structure': 'linear_cent',
                          'fee_type': 'quadratic_with_maker_fees', 'fee_multiplier': 1})
        again = self.rec()  # a restart knows what it has seen
        relist(again, window=[cand('KXINX-1', vol=500), cand('KXINX-3', vol=500)], pinned=[fed])
        self.assertEqual(len(list(kb._records(self.root / 'first_seen', [self.day]))), 4)

    def test_the_fixture_market_carries_the_first_seen_fields(self):
        m = fixture()['markets_pinned']['markets'][0]
        c = kb.candidate(m, {'KXFEDDECISION': 'Economics'}, 'KXFEDDECISION')
        self.assertEqual((c.event_ticker, c.open_time, c.expected_expiration_time, c.price_level_structure),
                         (m['event_ticker'], m['open_time'], m['expected_expiration_time'], m['price_level_structure']))
        self.assertTrue(c.open_time and c.expected_expiration_time and c.price_level_structure)

    def test_a_failed_relist_keeps_the_old_universe_says_why_and_backs_off(self):
        rec = self.rec(['KXOLD-1'])
        rec.http.routes['/series'] = RuntimeError('Kalshi /series: HTTP 503')
        waits = []

        def wait(s):
            waits.append(s)
            if len(waits) >= 4:
                rec.stop.set()
        rec.stop.wait = wait
        rec.relist_loop()
        lines = kb.read_universe(self.root, self.day, self.day)
        self.assertEqual(rec.universe, ['KXOLD-1'])
        self.assertEqual([r['event'] for r in lines], ['relist_failed'] * 4)
        self.assertIn('HTTP 503', lines[0]['reason'])
        self.assertEqual(waits, [120, 240, 480, 960])  # doubling to RELIST_S, never a fixed 2-minute loop
        self.assertIn('HTTP 503', rec.relist_error)

    def test_a_truncated_listing_is_not_downloaded_again_within_the_hour(self):
        # #3511: a listing over MAX_PAGES used to be re-downloaded every 120 s, forever.
        rec = self.rec(['KXOLD-1'])
        rec.http.routes['/markets'] = {'markets': [], 'cursor': 'again'}
        rec.series, rec.series_at = SERIES, T0
        waits = []

        def wait(s):
            waits.append(s)
            rec.stop.set()
        rec.stop.wait = wait
        with patch.object(kb, 'MAX_PAGES', 3):
            rec.relist_loop()
        self.assertEqual(waits, [kb.RELIST_S])
        self.assertEqual(sum(1 for path, _ in rec.http.calls if path == '/markets'), 3)
        self.assertIn('truncated', rec.relist_error)


class Resume(unittest.TestCase):
    def test_a_restart_sweeps_at_once_from_the_saved_universe(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first, _ = recorder(root, [], routes=series_routes())
            relist(first, window=[cand('KXINX-1', vol=500), cand('KXINX-2', vol=500)])
            saved_t = first.relisted_at
            rec, _ = recorder(root, [], routes=series_routes(), clock=lambda: T0 / 1000 + 300)
            rec.universe, rec.session = [], None
            started = threading.Event()

            def slow_relist():
                started.set()
                rec.stop.wait(5)  # a re-list still running in the background
                raise RuntimeError('stopped')
            with patch.object(rec, 'relist', side_effect=slow_relist), patch.object(kb, 'SWEEP_S', 0.05):
                threading.Timer(0.4, rec.stop.set).start()
                rec.run()
            sweeps = [r for r in kb.read_sweeps(root, kb.day_of(T0), kb.day_of(T0)) if r['event'] == 'beat']
        self.assertTrue(started.is_set())
        self.assertTrue(sweeps)
        self.assertEqual({r['relist_t'] for r in sweeps}, {saved_t})
        self.assertEqual(sweeps[0]['universe'], 2)

    def test_no_saved_universe_waits_for_the_first_relist(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec, _ = recorder(Path(tmp), [])
            self.assertFalse(rec.resume())


class Sweeps(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.day = kb.day_of(T0)

    def rows(self):
        return list(kb.read_books(self.root, self.day, self.day))

    def test_a_row_only_when_the_book_changed_and_every_sweep_is_a_line(self):
        rec, books = recorder(self.root, ['KXA-1', 'KXB-1', 'KXC-1'])
        first = rec.sweep()
        rec.sweep()
        books.state['KXB-1'] = book('KXB-1', yes=(('0.0100', '6.00'),))
        third = rec.sweep()
        rows = self.rows()
        self.assertEqual([r['k'] for r in rows], ['KXA-1', 'KXB-1', 'KXC-1', 'KXB-1'])
        self.assertEqual(rows[-1]['yes'], [['0.0100', '6.00']])
        self.assertTrue(all(r['t'] <= r['r'] for r in rows))  # request sent, response received
        self.assertEqual((first['changed'], third['changed'], third['polled'], third['event']), (3, 1, 3, 'beat'))
        sweeps = kb.read_sweeps(self.root, self.day, self.day)
        self.assertEqual([s['polled'] for s in sweeps], [3, 3, 3])  # the unchanged sweep is on record too

    def test_a_restart_writes_every_book_again(self):
        recorder(self.root, ['KXA-1', 'KXB-1'])[0].sweep()
        recorder(self.root, ['KXA-1', 'KXB-1'])[0].sweep()
        self.assertEqual(len(self.rows()), 4)

    def test_a_failed_request_names_its_markets_and_misses_the_sweep(self):
        tickers = [f'KXA-{i:03}' for i in range(150)]
        calls = {'n': 0}

        def flaky(params):
            calls['n'] += 1
            if calls['n'] == 2:
                raise RuntimeError('Kalshi /markets/orderbooks: HTTP 503')
            return {'orderbooks': [book(k) for k in params['tickers']]}

        rec, _ = recorder(self.root, tickers)
        rec.http.routes['/markets/orderbooks'] = flaky
        line = rec.sweep()
        self.assertEqual((line['event'], line['polled'], line['failed']), ('miss', 100, 50))
        self.assertEqual(line['failed_tickers'], tickers[100:100 + kb.FAILED_NAMED])  # a bounded sample
        # every failed ticker is in fails/, keyed by the sweep line's time, for the study
        self.assertEqual(kb.read_fails(self.root, self.day, self.day), {line['t']: tickers[100:]})
        self.assertIn('HTTP 503', line['reason'])
        self.assertEqual([len(p['tickers']) for path, p in rec.http.calls], [100, 50])
        self.assertEqual([b[2:] for b in line['batches']], [[1, 0, 100], [0, 100, 150]])
        self.assertTrue(all(b[0] <= b[1] for b in line['batches']))

    def test_a_book_missing_from_the_answer_is_failed_not_unchanged(self):
        rec, _ = recorder(self.root, ['KXA-1', 'KXB-1'])
        rec.http.routes['/markets/orderbooks'] = lambda p: {'orderbooks': [book('KXA-1')]}
        line = rec.sweep()
        self.assertEqual((line['polled'], line['failed'], line['failed_tickers']), (1, 1, ['KXB-1']))
        self.assertEqual(line['event'], 'miss')

    def test_under_the_disk_floor_nothing_is_written_and_it_says_so(self):
        free = {'mb': 10}
        rec, _ = recorder(self.root, ['KXA-1'], free=lambda root: free['mb'])
        line = rec.sweep()
        self.assertEqual((line['event'], line['changed']), ('miss', 0))
        self.assertIn('disk floor', line['reason'])
        self.assertEqual(self.rows(), [])
        free['mb'] = 10 ** 6
        self.assertEqual(rec.sweep()['changed'], 1)  # the book was not marked written: it is written now
        self.assertEqual(len(self.rows()), 1)

    def test_a_torn_last_line_is_closed_before_the_next_append(self):
        rec, _ = recorder(self.root, ['KXA-1'])
        rec.sweep()
        path = self.root / 'books' / f'{self.day}.ndjson'
        with path.open('ab') as f:
            f.write(b'{"t":1,"k":"KXTORN","yes":[["0.0')  # a kill mid-write
        recorder(self.root, ['KXA-1'])[0].sweep()  # a restart appends
        lines = path.read_bytes().split(b'\n')
        self.assertEqual(lines[1], b'{"t":1,"k":"KXTORN","yes":[["0.0')
        self.assertEqual([r['k'] for r in self.rows()], ['KXA-1', 'KXA-1'])

    def test_a_past_day_is_gzipped_at_the_turn_and_read_back(self):
        clock = {'s': T0 / 1000 - 60}
        rec, books = recorder(self.root, ['KXA-1'], clock=lambda: clock['s'])
        rec.sweep()
        clock['s'] = T0 / 1000 + 60
        books.state['KXA-1'] = book('KXA-1', no=(('0.5000', '1.00'),))
        rec.sweep()
        before = kb.day_of(T0 - 60_000)
        self.assertTrue((self.root / 'books' / f'{before}.ndjson.gz').exists())
        self.assertFalse((self.root / 'books' / f'{before}.ndjson').exists())
        rows = list(kb.read_books(self.root, before, self.day))
        self.assertEqual([r['no'] for r in rows], [[['0.9800', '7.00']], [['0.5000', '1.00']]])
        self.assertEqual(list(kb.read_books(self.root, before, self.day, tickers=['KXB-1'])), [])

    def test_memory_is_bounded_by_the_universe(self):
        tickers = [f'KXM-{i:03}' for i in range(kb.CAP)]
        rec, books = recorder(self.root, tickers)
        rng = random.Random(1)
        tracemalloc.start()
        try:
            for n in range(60):
                for k in rng.sample(tickers, 30):
                    books.state[k] = book(k, yes=(('0.0100', f'{n}.00'),))
                rec.sweep()
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertEqual(len(rec.last), kb.CAP)
        self.assertLess(peak, 8 << 20)  # one sweep's books, not the day's
        rec.series, rec.series_at = {'KXM': ['Financials', 'quadratic', 1]}, T0
        relist(rec, window=[cand(t, vol=500) for t in tickers[:10]])
        self.assertEqual(len(rec.last), 10)


class Backoff(unittest.TestCase):
    def http(self, answers):
        answers = list(answers)
        slept, clock = [], {'t': 0.0}

        def opener(url):
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return a

        def sleep(s):
            slept.append(round(s, 3))
            clock['t'] += s

        return kb.Http(opener=opener, clock=lambda: clock['t'], sleep=sleep), slept

    def test_a_429_pauses_every_request_doubling_then_resets(self):
        http, slept = self.http([(429, b''), (429, b''), (200, b'{"a":1}'), (200, b'{"b":2}')])
        self.assertEqual(http.get('/x', gap=0), {'a': 1})
        self.assertEqual(slept, [2.0, 4.0])
        self.assertEqual(http.throttled, 2)
        self.assertEqual(http.get('/y', gap=0), {'b': 2})
        self.assertEqual(http.backoff, kb.BACKOFF_FIRST)

    def test_a_5xx_or_network_error_is_retried_then_fails_by_name(self):
        http, slept = self.http([(503, b''), OSError('reset'), (502, b'')])
        with self.assertRaisesRegex(RuntimeError, 'HTTP 502'):
            http.get('/x', gap=0)
        self.assertEqual(slept, [2.0, 4.0])
        self.assertEqual((http.requests, http.errors), (3, 1))

    def test_a_refusal_is_not_retried(self):
        http, slept = self.http([(400, b'{"msg":"bad"}')])
        with self.assertRaisesRegex(RuntimeError, 'HTTP 400'):
            http.get('/x', gap=0)
        self.assertEqual(http.requests, 1)

    def test_requests_are_spaced(self):
        http, slept = self.http([(200, b'{}')] * 3)
        for _ in range(3):
            http.get('/x', gap=0.5)
        self.assertEqual(slept, [0.5, 0.5])

    def test_no_request_once_stopping(self):
        http, _ = self.http([(200, b'{}')])
        http.stop.set()
        with self.assertRaisesRegex(RuntimeError, 'stopping'):
            http.get('/x')
        self.assertEqual(http.requests, 0)

    def test_batch_tickers_go_as_repeated_parameters(self):
        seen = []
        http = kb.Http(opener=lambda url: (seen.append(url), (200, b'{}'))[1], sleep=lambda s: None)
        http.get('/markets/orderbooks', {'tickers': ['A-1', 'B-2']})
        self.assertTrue(seen[0].endswith('/markets/orderbooks?tickers=A-1&tickers=B-2'), seen[0])


def beats(session, start, end, every_s=60, miss=()):
    out = [{'t': start, 'event': 'up', 'session': session}]
    t = start + every_s * 1000
    while t <= end:
        out.append({'t': t, 'event': 'miss' if t in miss else 'beat', 'session': session})
        t += every_s * 1000
    return out


def play(root, lines):
    """Write ``lines`` as the recorder's beat files and fold them, in time order, into its status file (``note``), as
    the recorder does line by line."""
    folder = Path(root) / 'beats'
    folder.mkdir(parents=True, exist_ok=True)
    for day in sorted({kb.day_of(r['t']) for r in lines}):
        (folder / f'{day}.ndjson').write_text(''.join(json.dumps(r) + '\n' for r in lines if kb.day_of(r['t']) == day))
    rec = kb.Recorder(Path(root))
    for r in sorted(lines, key=lambda r: r['t']):
        rec.note(r)


class Coverage(unittest.TestCase):
    def write(self, root, lines):
        play(root, lines)

    def test_full_sweeps_cover_their_hours_and_one_miss_loses_its_hour(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.write(tmp, beats(T0 - 60_000, T0 - 60_000, T0 + 3 * H + 60_000, miss={T0 + H + 1_740_000}))
            out = kb.coverage(Path(tmp), T0, T0 + 3 * H)
        self.assertEqual((out['hours'], out['covered'], out['uncovered']), (3, 2, [kb.iso(T0 + H)]))

    def test_the_status_file_counts_the_same_hours_as_the_day_files(self):
        lines = beats(T0 - 60_000, T0 - 60_000, T0 + 30 * H, miss={T0 + H + 1_740_000})
        lines = [r for r in lines if not T0 + 5 * H + 600_000 < r['t'] < T0 + 5 * H + 900_000]  # a silence
        lines += beats(T0 + 9 * H + 1_000, T0 + 9 * H + 1_000, T0 + 9 * H + 1_000)  # a restart mid-hour
        lines = sorted(lines, key=lambda r: r['t'])
        with tempfile.TemporaryDirectory() as tmp:
            self.write(tmp, lines)
            now = T0 + 30 * H + 30_000
            files = kb.coverage(Path(tmp), now // H * H - 24 * H, now // H * H)
            fast = kb.status(Path(tmp), now, free=lambda r: 10 ** 6)
        self.assertEqual(fast['hours_covered_24h'], files['covered'])
        self.assertLess(files['covered'], 24)

    def test_a_silence_longer_than_the_gap_loses_its_hour(self):
        lines = [r for r in beats(1, T0 - 60_000, T0 + 2 * H + 60_000)
                 if not T0 + 600_000 < r['t'] < T0 + 600_000 + (kb.BEAT_GAP_S + 60) * 1000]
        with tempfile.TemporaryDirectory() as tmp:
            self.write(tmp, lines)
            out = kb.coverage(Path(tmp), T0, T0 + 2 * H)
        self.assertEqual(out['covered'], 1)

    def test_status_reads_connected_down_and_the_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = T0 + 25 * H + 90_000  # the 24th complete hour ended 90 s ago; the last sweep was 30 s ago
            lines = beats(now - 26 * H, now - 26 * H, now - 30_000)
            lines[-1].update(universe=300, polled=300, failed=0, rows_today=42)
            self.write(tmp, lines)
            up = kb.status(Path(tmp), now, free=lambda r: 10 ** 6)
            self.assertEqual((up['state'], up['hours_covered_24h'], up['universe'], up['rows_today']),
                             ('connected', 24, 300, 42))
            self.assertEqual(up['disk']['warn'], [])
            late = kb.status(Path(tmp), now + 10 * 60_000, free=lambda r: 10)
            self.assertEqual(late['state'], 'down')
            self.assertIn('no heartbeat for', late['reason'])
            self.assertIn('books are not written', late['disk']['warn'][0])
            with patch.object(kb, 'WARN_MB', 0):
                self.assertIn('over 0 MB', kb.status(Path(tmp), now, free=lambda r: 10 ** 6)['disk']['warn'][0])
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(kb.status(Path(tmp), now)['reason'], 'no heartbeat yet')

    def test_a_miss_is_down_with_its_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            lines = beats(T0, T0, T0 + 600_000)
            lines.append({'t': T0 + 630_000, 'event': 'miss', 'session': T0, 'reason': 'disk floor: 9 MB free'})
            self.write(tmp, lines)
            out = kb.status(Path(tmp), T0 + 640_000, free=lambda r: 10 ** 6)
        self.assertEqual((out['state'], out['reason']), ('down', 'disk floor: 9 MB free'))


class TraderSideMemory(unittest.TestCase):
    """#3504 risk review (head 6dea0e0e): ``status()`` runs in the trader process every minute (``kbook_record``). Two
    days of sweeps that each failed 1,500 tickers made it parse ~85 MB of beat lines a day, 199 MiB peak for 1.06 days,
    toward the desk container's 1350 MiB cap. It must stay small whatever the day files hold."""

    def test_two_days_of_all_failed_1500_ticker_sweeps_keep_status_under_32_mib(self):
        names = [f'KXINX-26DEC{i:04}-B{i:05}' for i in range(kb.CAP)]
        now = T0 + 20 * H  # yesterday whole, and 20 hours of today
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / 'beats'
            folder.mkdir()
            line = json.dumps({'event': 'miss', 'session': 1, 'universe': kb.CAP, 'polled': 0, 'failed': kb.CAP,
                               'failed_tickers': names, 'reason': '0 of 1500 books read'})[1:]
            for day_start in (T0 - 24 * H, T0):
                with (folder / f'{kb.day_of(day_start)}.ndjson').open('w') as f:
                    for t in range(day_start, min(day_start + 24 * H, now), 60_000):
                        f.write(f'{{"t":{t},' + line + '\n')
            kb.Recorder(root).note({'t': now - 30_000, 'event': 'miss', 'session': 1, 'universe': kb.CAP,
                                    'polled': 0, 'failed': kb.CAP, 'reason': '0 of 1500 books read'})
            self.assertGreater(sum(p.stat().st_size for p in folder.iterdir()), 90 << 20)  # ~99 MB of beat lines
            tracemalloc.start()
            try:
                out = kb.status(root, now, free=lambda r: 10 ** 6)
                peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
        self.assertEqual((out['state'], out['failed']), ('down', kb.CAP))
        self.assertLess(peak, 32 << 20)

    def test_an_oversized_or_torn_status_file_is_refused_unread(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / kb.STATUS_NAME).write_bytes(b'{"t":1,' + b' ' * (kb.STATUS_MAX_BYTES + 10) + b'}')
            self.assertIsNone(kb.read_status(root))
            self.assertEqual(kb.status(root, T0)['reason'], 'status file unreadable')
            (root / kb.STATUS_NAME).write_bytes(b'{"t":1,"ev')
            self.assertIsNone(kb.read_status(root))

    def test_the_status_file_stays_small_over_days_of_sweeps(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec, _ = recorder(Path(tmp), [f'KXA-{i:04}' for i in range(150)])
            for t in range(T0, T0 + 3 * 24 * H, 60_000):
                rec.note({'t': t, 'event': 'beat', 'session': T0, 'universe': 150, 'polled': 150, 'failed': 0})
            size = (Path(tmp) / kb.STATUS_NAME).stat().st_size
            self.assertLess(size, 4096)
            self.assertEqual(len(kb.read_status(Path(tmp))['covered_hours']), kb.HOURS_KEPT)

    def test_the_status_path_never_opens_a_day_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            play(Path(tmp), beats(T0, T0, T0 + 600_000))
            opened = []
            real = Path.open

            def spy(self, *a, **k):
                opened.append(self.name)
                return real(self, *a, **k)
            with patch.object(Path, 'open', spy), patch.object(gzip, 'open', side_effect=AssertionError), \
                    patch('builtins.open', side_effect=AssertionError):
                kb.status(Path(tmp), T0 + 610_000, free=lambda r: 10 ** 6)
        self.assertEqual(opened, [kb.STATUS_NAME])

    def test_the_study_recovers_every_failed_ticker_of_every_sweep(self):
        tickers = [f'KXA-{i:03}' for i in range(250)]
        with tempfile.TemporaryDirectory() as tmp:
            clock = {'s': T0 / 1000}
            rec, _ = recorder(Path(tmp), tickers, clock=lambda: clock['s'])
            outcomes = iter([{'fail': {1}}, {'fail': set()}, {'fail': {0, 1, 2}}])
            plan = {}

            def books(params):
                plan['n'] = plan.get('n', -1) + 1
                if plan['n'] // 3 in plan['fail_at'] and plan['n'] % 3 in plan['fail_at'][plan['n'] // 3]:
                    raise RuntimeError('Kalshi /markets/orderbooks: HTTP 503')
                return {'orderbooks': [book(k) for k in params['tickers']]}
            plan['fail_at'] = {i: o['fail'] for i, o in enumerate(outcomes)}
            rec.http.routes['/markets/orderbooks'] = books
            lines = []
            for _ in range(3):
                lines.append(rec.sweep())
                clock['s'] += 60
            fails = kb.read_fails(Path(tmp), kb.day_of(T0), kb.day_of(T0))
        self.assertEqual(fails, {lines[0]['t']: tickers[100:200], lines[2]['t']: tickers})
        self.assertEqual([len(fails.get(x['t'], [])) for x in lines], [x['failed'] for x in lines])
        self.assertTrue(all(len(x['failed_tickers']) <= kb.FAILED_NAMED for x in lines))


class SchedulerJob(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('DESK_ENV', 'dev')
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'terminal'))
        import scheduler
        cls.scheduler = scheduler

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = patch.object(self.scheduler, 'DATA', Path(self.tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    def beats_now(self, miss=False):
        now = int(time.time() * 1000)
        lines = beats(now - 600_000, now - 600_000, now - 1000)
        if miss:
            lines.append({'t': now - 500, 'event': 'miss', 'session': now - 600_000, 'reason': '0 of 300 books read'})
        play(Path(self.tmp.name) / 'kalshi_books', lines)

    def test_off_unless_status_and_never_on_staging(self):
        for env in ({'KALSHI_BOOKS': '', 'STAGING': ''}, {'KALSHI_BOOKS': '0', 'STAGING': ''},
                    {'KALSHI_BOOKS': '1', 'STAGING': ''}, {'KALSHI_BOOKS': 'status', 'STAGING': '1'}):
            with patch.dict(os.environ, env), patch.object(kb, 'status', side_effect=AssertionError):
                self.assertIn('off', self.scheduler.kbook_record_job())

    def test_status_mode_serves_the_heartbeat(self):
        self.beats_now()
        with patch.dict(os.environ, {'KALSHI_BOOKS': 'status'}), patch.object(kb, 'WARN_MB', 10 ** 6), \
                patch.object(kb, 'FREE_FLOOR_MB', 0):
            out = self.scheduler.kbook_record_job()
        self.assertEqual(out['state'], 'connected')

    def test_a_miss_fails_the_job_with_its_reason_and_serves_the_status(self):
        self.beats_now(miss=True)
        with patch.dict(os.environ, {'KALSHI_BOOKS': 'status'}), patch.object(kb, 'FREE_FLOOR_MB', 0):
            with self.assertRaises(self.scheduler.RecorderDown) as caught:
                self.scheduler.kbook_record_job()
        self.assertIn('0 of 300 books read', str(caught.exception))
        self.assertEqual(caught.exception.value['state'], 'down')

    def test_a_universe_older_than_the_bound_fails_the_job(self):
        # #3511: re-lists failing while the sweeps stay healthy used to be invisible.
        now = int(time.time() * 1000)
        lines = beats(now - 600_000, now - 600_000, now - 1000)
        for r in lines:
            r.update(relist_t=now - (kb.STALE_UNIVERSE_S + 60) * 1000, relist_error='RuntimeError: truncated')
        play(Path(self.tmp.name) / 'kalshi_books', lines)
        with patch.dict(os.environ, {'KALSHI_BOOKS': 'status'}), patch.object(kb, 'FREE_FLOOR_MB', 0):
            with self.assertRaises(self.scheduler.RecorderDown) as caught:
                self.scheduler.kbook_record_job()
        self.assertIn('universe', str(caught.exception))
        self.assertIn('truncated', str(caught.exception))
        self.assertEqual((caught.exception.value['state'], caught.exception.value['stale']), ('connected', True))

    def test_wired_as_a_one_minute_job(self):
        self.assertEqual(self.scheduler.CADENCE['kbook_record'], 60)
        self.assertIs(self.scheduler.JOB_FNS['kbook_record'], self.scheduler.kbook_record_job)


class Runner(unittest.TestCase):
    def test_the_runner_waits_for_the_lock_and_records_nothing_meanwhile(self):
        with tempfile.TemporaryDirectory() as tmp:
            held = liq.claim(Path(tmp))
            self.addCleanup(held.close)
            stop = threading.Event()
            threading.Timer(0.2, stop.set).start()
            with patch.object(kb, 'Recorder', side_effect=AssertionError):
                self.assertEqual(kb.run_forever(Path(tmp), stop, wait_s=0.05), 0)

    def test_run_sweeps_once_listed_and_ends_with_a_down_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec, _ = recorder(Path(tmp), [])
            rec.session = None

            def relist():
                rec.universe = ['KXA-1']
            with patch.object(rec, 'relist', side_effect=relist), patch.object(kb, 'SWEEP_S', 0.05):
                threading.Timer(0.5, rec.stop.set).start()
                rec.run()
            events = [r['event'] for r in kb.read_sweeps(Path(tmp), kb.day_of(T0), kb.day_of(T0))]
        self.assertEqual(events[0], 'up')
        self.assertIn('beat', events)
        self.assertEqual(events[-1], 'down')

    def test_the_recorder_loads_no_order_account_or_key_code(self):
        code = ('import sys, lab.marketdata.kalshi_books; '
                'print(" ".join(sorted(m for m in sys.modules if m.startswith(("lab", "terminal", "ccxt")))))')
        done = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=60,
                              cwd=Path(__file__).resolve().parents[1])
        self.assertEqual(done.returncode, 0, done.stderr)
        loaded = set(done.stdout.split())
        self.assertIn('lab.marketdata.kalshi_books', loaded)
        orders = {m for m in loaded if m.startswith(('lab.venues.', 'lab.predmarkets', 'lab.explore', 'terminal', 'ccxt'))
                  or m in ('lab.trading.live', 'lab.trading.live_ai', 'lab.trading.perps', 'lab.trading.alpaca')}
        self.assertEqual(orders, set())


if __name__ == '__main__':
    unittest.main()

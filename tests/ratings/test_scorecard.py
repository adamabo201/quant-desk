"""The ratings record (lab.ratings.scorecard, #2478) on synthetic price paths with known answers: a call enters at the
first close after it is published (not the publish bar), is marked at 1, 3, 6 and 12 months against SPY (BTC for a
coin) after stressed costs, the desk and the Street go through the same scorer, and a young or unpriced call is
pending, never a zero."""
import json
import os
import tempfile
import time
import tracemalloc
import unittest
import urllib.error
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.analyst import vetoes
from lab.core import desk_db
from lab.data import loaders
from lab.ratings import scorecard, store

NOW = datetime(2025, 5, 1, 21, 0, tzinfo=timezone.utc)
AFTER_CLOSE = '2025-01-06T22:00:00Z'  # Monday 17:00 ET: the publish bar (Jan 6) has closed; entry is Jan 7's close
BORROW_31D = 3.0 * 31 / 365  # stressed stock borrow, percent, for the 31 days Jan 7 -> Feb 7


def sessions(start=date(2025, 1, 2), end=date(2025, 5, 1)):
    d, out = start, []
    while d <= end:
        if vetoes._nyse_open(d):
            out.append(d)
        d += timedelta(days=1)
    return out


def path(steps, days=None):
    """Daily bars: ``steps`` [(first day, close)], each close held until the next step."""
    days = days or sessions()
    closes = []
    for d in days:
        closes.append(next(v for start, v in reversed(steps) if d >= start))
    return pd.DataFrame({'close': closes}, index=pd.to_datetime(days))


PRICES = {
    'SPY': path([(date(2025, 1, 2), 500.0)]),
    'AAPL': path([(date(2025, 1, 2), 100.0), (date(2025, 1, 7), 110.0), (date(2025, 2, 7), 121.0)]),
    'MSFT': path([(date(2025, 1, 2), 200.0), (date(2025, 1, 8), 180.0)]),
    'KO': path([(date(2025, 1, 2), 60.0)]),
}


def bars(prices):
    def read(symbol):
        if symbol not in prices:
            raise ConnectionError(symbol)
        return prices[symbol]
    return read


def doc(symbol, rating, at=AFTER_CLOSE, newest=None):
    return {'symbol': symbol, 'asset': 'crypto' if symbol.endswith('/USD') else 'stock', 'rating': rating, 'at': at,
            'street': {'counts': {'Buy': 0, 'Hold': 0, 'Sell': 0}, 'newest': newest}}


class Scorecard(unittest.TestCase):
    def test_entry_is_the_first_close_after_publishing_and_each_rating_is_marked(self):
        rec = scorecard.record([doc('AAPL', 'OW'), doc('MSFT', 'UW'), doc('KO', 'N')], bars(PRICES), NOW)
        one = rec['ours']['1m']['by_rating']
        # AAPL: entry Jan 7 at 110 (the publish bar's 100 would give +21%), exit Feb 7 at 121: +10% less 2 x 10 bp
        self.assertEqual(one['OW'], {'n': 1, 'pending': 0, 'hits': 1, 'hit_rate': 1.0,
                                     'hit_rate_ci95': vetoes.wilson(1, 1), 'mean_excess_pct': 9.8})
        # MSFT: short from 200 (Jan 7) to 180: +10% less costs and 31 days of stressed borrow
        self.assertAlmostEqual(one['UW']['mean_excess_pct'], round(10 - 0.2 - BORROW_31D, 3))
        self.assertEqual((one['N']['hits'], one['N']['mean_excess_pct']), (1, 0.0))  # flat KO stays inside the band
        self.assertAlmostEqual(rec['ours']['1m']['ow_minus_uw_pct'], round(9.8 + one['UW']['mean_excess_pct'], 3))
        self.assertEqual(rec['ours']['3m']['by_rating']['OW']['mean_excess_pct'], 9.8)  # Apr 7 still 121
        for h in ('6m', '12m'):  # too young on May 1: pending, no hit rate, no spread
            self.assertEqual(rec['ours'][h]['by_rating']['OW'], {'n': 0, 'pending': 1, 'hits': 0, 'hit_rate': None,
                                                                'hit_rate_ci95': None, 'mean_excess_pct': None})
            self.assertIsNone(rec['ours'][h]['ow_minus_uw_pct'])
        self.assertEqual((rec['prices_as_of'], rec['bars_failed']), ('2025-05-01', []))

    def test_window_never_enters_on_the_publish_bar(self):
        win = scorecard.window('AAPL', AFTER_CLOSE, 1, list(zip(PRICES['AAPL'].index, PRICES['AAPL']['close'])),
                               list(zip(PRICES['SPY'].index, PRICES['SPY']['close'])), NOW)
        self.assertEqual((win['entry']['price'], win['exit']), (110.0, {'price': 121.0, 'date': '2025-02-07'}))
        intraday = scorecard.window('AAPL', '2025-01-07T15:00:00Z', 1,
                                    list(zip(PRICES['AAPL'].index, PRICES['AAPL']['close'])),
                                    list(zip(PRICES['SPY'].index, PRICES['SPY']['close'])), NOW)
        self.assertEqual(intraday['entry']['as_of'][:10], '2025-01-07')  # 10:00 ET: that day's close is still ahead

    def test_young_or_unpriced_calls_are_pending_not_zero(self):
        young = doc('AAPL', 'OW', at='2025-04-30T22:00:00Z')  # no close completed after it by NOW's 17:00 ET
        rec = scorecard.record([young, doc('ZZZZ', 'OW')], bars(PRICES), datetime(2025, 5, 1, 19, tzinfo=timezone.utc))
        ow = rec['ours']['1m']['by_rating']['OW']
        self.assertEqual((ow['n'], ow['pending'], ow['hit_rate'], ow['mean_excess_pct']), (0, 2, None, None))
        self.assertEqual(rec['bars_failed'], ['ZZZZ: prices failed: ConnectionError'])
        win = scorecard.window('AAPL', young['at'], 1, list(zip(PRICES['AAPL'].index, PRICES['AAPL']['close'])), [],
                               datetime(2025, 5, 1, 19, tzinfo=timezone.utc))
        self.assertEqual(win, {'status': 'pending', 'reason': 'no entry close yet'})

    def test_a_reaffirmed_rating_is_not_a_new_call(self):
        docs = [doc('AAPL', 'OW'), doc('AAPL', 'OW', at='2025-01-13T22:00:00Z'), doc('AAPL', 'N', at='2025-01-20T22:00:00Z')]
        ours, _, _ = scorecard.calls(docs)
        self.assertEqual([(c['rating'], c['at'][:10]) for c in ours], [('OW', '2025-01-06'), ('N', '2025-01-20')])

    def test_the_street_goes_through_the_same_scorer_and_meets_the_desk_on_the_same_window(self):
        sell = {'firm': 'Citigroup', 'to': 'Sell', 'at': '2025-01-07T13:00:00Z'}  # 08:00 ET: enters at Jan 7's 110
        docs = [doc('AAPL', 'OW', at='2025-01-03T22:00:00Z'),  # the desk's view in force when Citi published
                doc('AAPL', 'OW', newest=sell), doc('MSFT', 'UW', newest=sell | {'to': 'Underweight'}),
                doc('KO', 'N', newest={'firm': 'Wells', 'to': 'Top Pick', 'at': '2025-01-02T13:00:00Z'})]
        rec = scorecard.record(docs, bars(PRICES), NOW)
        street = rec['street']
        self.assertEqual((street['calls'], street['unmapped']), (2, 1))  # Citi on AAPL and MSFT; "Top Pick" is no bucket
        # the bank's UW on AAPL, Jan 7 110 -> Feb 7 121: -10% less costs and borrow, a miss
        self.assertAlmostEqual(street['1m']['by_rating']['UW']['mean_excess_pct'], round((-10 - 0.2 - BORROW_31D
                                                                                           + 10 - 0.2 - BORROW_31D) / 2, 3))
        versus = rec['vs_street']['1m']
        self.assertEqual((versus['pairs'], versus['agree']), (2, 1))  # AAPL: our OW against Sell; MSFT: UW both
        self.assertEqual((versus['ours']['hits'], versus['street']['hits']), (2, 1))
        late = scorecard.record([doc('AAPL', 'OW', at='2024-12-20T22:00:00Z'), doc('AAPL', 'OW', newest=sell)],
                                bars(PRICES), NOW)['vs_street']['1m']
        self.assertEqual(late['pairs'], 1)  # the re-affirmed Jan 6 rating, not the Dec 20 one, is in force
        stale = scorecard.record([doc('AAPL', 'OW', at='2024-12-20T22:00:00Z'),
                                  doc('AAPL', 'N', at='2025-01-09T22:00:00Z', newest=sell)], bars(PRICES), NOW)
        self.assertEqual(stale['vs_street']['1m']['pairs'], 0)  # Dec 20 is 18 days old on Jan 7: past STALE_DAYS
        self.assertEqual(stale['street']['calls'], 1)  # the bank's call is still scored on its own

    def test_a_coin_is_marked_against_btc_on_utc_days_with_crypto_costs(self):
        days = [date(2025, 1, 1) + timedelta(days=i) for i in range(200)]
        prices = {'BTC/USD': path([(days[0], 90000.0), (date(2025, 1, 10), 99000.0)], days),
                  'ETH/USD': path([(days[0], 3000.0), (date(2025, 1, 10), 3600.0)], days)}
        rec = scorecard.record([doc('ETH/USD', 'OW', at='2025-01-05T12:00:00Z')], bars(prices), NOW)
        # entry Jan 5's UTC close 3000, exit Feb 5 3600: +20% less 2 x 50 bp, BTC +10% on the same days
        self.assertEqual(rec['ours']['1m']['by_rating']['OW']['mean_excess_pct'], round(20 - 1.0 - 10, 3))

    def test_refresh_writes_the_record_the_route_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(scorecard.read(tmp)['status'], 'pending')
            con = desk_db.connect(Path(tmp) / 'desk.sqlite')
            rating = {'symbol': 'AAPL', 'asset': 'stock', 'asof': '2025-01-06', 'at': AFTER_CLOSE, 'model': 'qwen3:14b',
                      'prompt_version': 'a1b2c3d4e5', 'sheet_sha': 'ab' * 32,
                      'street': {'counts': {'Buy': 0, 'Hold': 0, 'Sell': 0}, 'newest': None}, 'rating': 'OW',
                      'conviction': 0.6, 'target_pct': 15, 'thesis': 'Ahead.', 'bear_case': 'Slows.', 'catalysts': [],
                      'street_stance': 'no-coverage', 'street_reason': '', 'refs': ['px.rel_spy_12m']}
            self.assertEqual(store.ingest(con, {'ratings': [rating]}, NOW)[0], 200)
            con.close()
            self.assertEqual(scorecard.refresh(tmp, bars(PRICES), NOW), {'ours': 1, 'street': 0, 'bars_failed': 0})
            got = scorecard.read(tmp)
            self.assertEqual((got['status'], got['ours']['1m']['by_rating']['OW']['hits']), ('ok', 1))
            (Path(tmp) / scorecard.FILE).write_text('{', encoding='utf-8')
            self.assertEqual(scorecard.read(tmp)['status'], 'error')
            json.dumps(got)  # served as is


class Memory(unittest.TestCase):
    """#3449: the hourly veto job raised the trader's RSS by 200-400 MB a run. The record held every name's whole daily
    history (decades of rows, ~725 names) as Python tuples; it now keeps the bars from a week before a name's first
    call, with the same record."""

    NAMES = [f'N{i:02d}' for i in range(30)]

    @classmethod
    def setUpClass(cls):
        days = pd.bdate_range('1995-01-03', '2025-05-01')  # ~7,900 bars a name, like a Yahoo full history
        cls.long = {s: pd.DataFrame({'close': np.linspace(50.0 + i, 150.0 + 2 * i, len(days))}, index=days)
                    for i, s in enumerate(['SPY'] + cls.NAMES)}
        sell = {'firm': 'Citigroup', 'to': 'Sell', 'at': '2025-01-07T13:00:00Z'}
        cls.docs = [d for s in cls.NAMES for d in (doc(s, 'OW', at='2025-01-03T22:00:00Z'), doc(s, 'UW', newest=sell))]

    def test_the_record_is_the_same_without_the_years_before_the_first_call(self):
        short = {s: df[df.index >= '2024-12-01'] for s, df in self.long.items()}
        got = scorecard.record(self.docs, bars(self.long), NOW)
        self.assertEqual(got, scorecard.record(self.docs, bars(short), NOW))
        self.assertEqual((got['ours']['calls'], got['vs_street']['1m']['pairs'], got['prices_as_of']), (60, 30, '2025-05-01'))
        old = scorecard.record([doc('N00', 'OW', at='2026-01-05T22:00:00Z')], bars(self.long), NOW)
        self.assertEqual(old['prices_as_of'], '2025-05-01')  # a call after the last bar still dates the prices

    def test_a_run_holds_the_window_it_scores_not_every_name_s_whole_history(self):
        tracemalloc.start()
        try:
            scorecard.record(self.docs, bars(self.long), NOW)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 8e6)  # held whole: ~50 MB for these 31 names


class Prices(unittest.TestCase):
    """The record's price reads never cost the trader (risk review of #2605): cache first, at most MAX_DOWNLOADS a
    run, one Yahoo attempt outside the shared backoff, never Alpaca, and a wall-clock limit per run."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.shared = Path(self.tmp.name) / 'shared'
        self.shared.mkdir()
        patcher = patch.object(loaders, 'CACHE', self.shared)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)
        self.fetched = []

    def fetch(self, symbol):
        self.fetched.append(symbol)
        return PRICES['KO']

    def prices(self, **kw):
        return scorecard.Prices(fetch=self.fetch, cache_dir=Path(self.tmp.name) / 'own', **kw)

    def test_downloads_are_capped_and_cached_copies_are_used_first(self):
        PRICES['SPY'].to_parquet(loaders.cache_path('SPY'))  # the trader's fresh copy: read, never downloaded
        PRICES['MSFT'].to_parquet(loaders.cache_path('MSFT'))
        old = time.time() - 3 * 86400
        os.utime(loaders.cache_path('MSFT'), (old, old))  # stale: wanted, but the cap is reached first
        prices = self.prices(max_downloads=2)
        got = {s: prices(s) for s in ('SPY', 'AAPL', 'KO', 'NVDA', 'MSFT')}
        self.assertEqual(self.fetched, ['AAPL', 'KO'])
        self.assertEqual(got['NVDA'], f'download cap: {scorecard.MAX_DOWNLOADS} a run reached; next run')
        self.assertEqual(float(got['MSFT']['close'].iloc[-1]), 180.0)  # the stale copy, not a gap
        self.assertEqual(prices.counts, {'downloaded': 2, 'failed': 0, 'stale_served': 1, 'capped': 1, 'timed_out': 0})
        self.assertTrue((Path(self.tmp.name) / 'own' / 'AAPL.parquet').exists())
        self.assertFalse(loaders.cache_path('AAPL').exists())  # the trader's cache is never written
        again = self.prices(max_downloads=2)
        again('AAPL')
        self.assertEqual(self.fetched, ['AAPL', 'KO'])  # its own copy is fresh: no second download

    def test_a_yahoo_refusal_neither_trips_nor_waits_for_the_shared_backoff_and_never_reaches_alpaca(self):
        calls = []

        def refuse(url, retries=4):
            calls.append(retries)
            raise urllib.error.HTTPError(url, 429, 'Too Many Requests', {}, None)

        for down in (0.0, time.time() + 3600):  # the trader's backoff off, then on
            with patch.object(loaders, '_get_json', refuse), patch.object(loaders, '_YAHOO_DOWN', [down]) as flag, \
                    patch.object(loaders, '_alpaca', side_effect=AssertionError('alpaca')) as alpaca:
                answer = scorecard.Prices(cache_dir=Path(self.tmp.name) / 'own')('AAPL')
                self.assertEqual((answer, flag[0], alpaca.called), ('prices failed: HTTPError', down, False))
        self.assertEqual(calls, [1, 1])  # one attempt each, made even while the trader's backoff runs

    def test_a_run_stops_reading_prices_at_its_time_limit_and_the_rest_are_pending(self):
        clock = [0.0]

        def slow(symbol):
            clock[0] += 70  # each download takes 70 s on the fake clock
            return PRICES[symbol]

        prices = scorecard.Prices(fetch=slow, cache_dir=Path(self.tmp.name) / 'own', seconds=120, clock=lambda: clock[0])
        rec = scorecard.record([doc('AAPL', 'OW'), doc('MSFT', 'UW'), doc('KO', 'N')], prices, NOW)
        by = rec['ours']['1m']['by_rating']
        self.assertEqual((by['OW']['n'], by['UW']['pending'], by['N']['pending']), (1, 1, 1))  # AAPL and SPY, then stop
        self.assertEqual(rec['prices']['timed_out'], 2)
        self.assertIn('MSFT: time limit: the run stopped reading prices; next run', rec['bars_failed'])


if __name__ == '__main__':
    unittest.main()

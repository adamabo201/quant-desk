import json
import math
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from lab.scanners import engine as scanners

# Scan cycles run on a pinned clock, so a cycle takes the same path at any time of day.
MIDDAY = datetime(2026, 9, 28, 12, 0, tzinfo=timezone.utc)  # Monday 08:00 New York
STOPPED = ('crypto_fair', 'asset_fair', 'weather_fair', 'news_drift')  # stopped scanning on 2026-11-22 (simplify step 13)


class FairValue(unittest.TestCase):
    def test_above_below_and_range_are_consistent(self):
        m = lambda **k: {'strike_type': k.pop('kind'), **k}
        spot, sig, mins = 84000.0, 0.0006, 60
        above = scanners._prob(m(kind='greater', floor_strike=84500), spot, sig, mins)
        below = scanners._prob(m(kind='less', cap_strike=84500), spot, sig, mins)
        self.assertAlmostEqual(above + below, 1.0)
        between = scanners._prob(m(kind='between', floor_strike=83500, cap_strike=84500), spot, sig, mins)
        self.assertAlmostEqual(between, scanners._prob(m(kind='greater', floor_strike=83500), spot, sig, mins) - above)
        self.assertAlmostEqual(scanners._prob(m(kind='greater', floor_strike=84000), spot, sig, mins), 0.5)
        self.assertIsNone(scanners._prob(m(kind='greater', floor_strike=84000), spot, 0, mins))

    def test_garch_tracks_volatility_regime(self):
        import random
        rng = random.Random(1)
        calm = [rng.gauss(0, 0.001) for _ in range(500)]
        stormy = calm[:-100] + [rng.gauss(0, 0.004) for _ in range(100)]  # vol just jumped 4x
        low, high = scanners._garch_sigma_per_minute(calm), scanners._garch_sigma_per_minute(stormy)
        self.assertIsNotNone(low)
        self.assertGreater(high, 2 * low)  # reacts to the regime change
        self.assertIsNone(scanners._garch_sigma_per_minute(calm[:50]))  # too little history

    def test_sentiment_lexicon(self):
        self.assertGreater(scanners.sentiment('Nvidia beats estimates, shares surge to record'), 0.25)
        self.assertLess(scanners.sentiment('Exchange hacked; regulators probe, token plunges'), -0.25)
        self.assertEqual(scanners.sentiment('Fed meeting scheduled for Wednesday'), 0.0)


class External(unittest.TestCase):
    def test_polymarket_buckets_sum_to_the_kalshi_question(self):
        book = {'a': {'bestBid': '0.40', 'bestAsk': '0.42'}, 'b': {'bestBid': '0.15', 'bestAsk': '0.17'},
                'c': {'bestBid': None, 'bestAsk': None, 'outcomePrices': '["0.03", "0.97"]'}}
        fake = lambda url, headers=None: [dict(book[url.rsplit('=', 1)[1]], closed=False)]
        with patch.object(scanners, '_get', side_effect=fake):
            p = scanners.external_probability({'external': [{'source': 'polymarket', 'markets': ['a', 'b', 'c']}]})
        self.assertAlmostEqual(p, 0.41 + 0.16 + 0.03)
        self.assertIsNone(scanners.external_probability({}))

    def test_closed_external_market_gives_no_benchmark(self):
        with patch.object(scanners, '_get', return_value=[{'closed': True}]):
            self.assertIsNone(scanners.external_probability({'external': [{'source': 'polymarket', 'markets': ['x']}]}))

    def test_scan_probability_parity_detects_kalshi_yes_poly_no_arbitrage(self):
        import sqlite3
        con = sqlite3.connect(':memory:')
        con.row_factory = sqlite3.Row
        scanners._init_schema(con)

        fake_forecasts = [{
            'id': 'fed-rate-parity-test',
            'market': 'KXFED-PARITY-TEST',
            'external': [{'source': 'polymarket', 'markets': ['fed-rate-poly-test']}],
        }]
        kalshi_m = {
            'market': {
                'ticker': 'KXFED-PARITY-TEST',
                'status': 'active',
                'yes_bid_dollars': '0.44',
                'yes_ask_dollars': '0.46',
                'close_time': '2026-12-31T20:00:00Z',
            }
        }
        poly_m = [{
            'closed': False,
            'bestBid': '0.56',   # Poly NO ask = 1 - 0.56 = 0.44
            'bestAsk': '0.58',
            'outcomes': '["Yes", "No"]',
            'clobTokenIds': '["111", "222"]',
            'endDate': '2026-12-31T20:00:00Z',
        }]

        def fake_get(url, headers=None):
            if url == 'https://clob.polymarket.com/book?token_id=222':  # the NO token's book: 30 shares at 0.44
                return {'asks': [{'price': '0.45', 'size': '70'}, {'price': '0.44', 'size': '30'}]}
            if 'kalshi.com' in url:
                return kalshi_m
            if 'polymarket.com' in url:
                return poly_m
            raise ValueError(f"unexpected url: {url}")

        with patch.object(scanners, 'load_forecasts', return_value=fake_forecasts), \
             patch.object(scanners, '_get', side_effect=fake_get):
            res = scanners.scan_probability_parity(con)

        self.assertEqual(res['signals'], 1)
        self.assertEqual(res['scanned_pairs'], 1)
        rows = con.execute("SELECT * FROM signals WHERE scanner = 'probability_parity'").fetchall()
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(r['market'], 'KXFED-PARITY-TEST')
        self.assertEqual(r['side'], 'yes')
        self.assertAlmostEqual(r['price'], 0.46)
        meta = json.loads(r['meta'])
        self.assertEqual(meta['direction'], 'kalshi_yes_poly_no')
        self.assertGreater(meta['net_edge'], 0.025)
        # the Polymarket leg is recorded in the shadow book (no order is sent): NO at its ask, with the book's depth there
        leg = con.execute('SELECT * FROM poly_shadow_orders').fetchone()
        self.assertEqual((leg['signal_id'], leg['side'], leg['poly_token_id'], leg['limit_price'], leg['depth_at_limit']),
                         (r['id'], 'no', '222', 0.44, 30.0))

    def test_scan_probability_parity_detects_poly_yes_kalshi_no_arbitrage(self):
        import sqlite3
        con = sqlite3.connect(':memory:')
        con.row_factory = sqlite3.Row
        scanners._init_schema(con)

        fake_forecasts = [{
            'id': 'cpi-parity-test',
            'market': 'KXCPI-PARITY-TEST',
            'external': [{'source': 'polymarket', 'markets': ['cpi-poly-test']}],
        }]
        kalshi_m = {
            'market': {
                'ticker': 'KXCPI-PARITY-TEST',
                'status': 'active',
                'yes_bid_dollars': '0.58',   # Kalshi NO ask = 1 - 0.58 = 0.42
                'yes_ask_dollars': '0.60',
                'close_time': '2026-12-31T20:00:00Z',
            }
        }
        poly_m = [{
            'closed': False,
            'bestBid': '0.42',
            'bestAsk': '0.44',   # Poly YES ask = 0.44
        }]

        def fake_get(url, headers=None):
            if 'kalshi.com' in url:
                return kalshi_m
            if 'polymarket.com' in url:
                return poly_m
            raise ValueError(f"unexpected url: {url}")

        with patch.object(scanners, 'load_forecasts', return_value=fake_forecasts), \
             patch.object(scanners, '_get', side_effect=fake_get):
            res = scanners.scan_probability_parity(con)

        self.assertEqual(res['signals'], 1)
        rows = con.execute("SELECT * FROM signals WHERE scanner = 'probability_parity'").fetchall()
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(r['side'], 'no')
        meta = json.loads(r['meta'])
        self.assertEqual(meta['direction'], 'poly_yes_kalshi_no')
        self.assertGreater(meta['net_edge'], 0.025)
        # no clobTokenIds served: the leg is still recorded, its missing book said on the row
        leg = con.execute('SELECT * FROM poly_shadow_orders').fetchone()
        self.assertEqual((leg['side'], leg['limit_price'], leg['depth_at_limit'], leg['book_error']),
                         ('yes', 0.44, None, 'no clobTokenIds on the gamma market'))


class PolyGames(unittest.TestCase):
    def test_gamma_events_are_read_in_pages_gamma_serves_uncompressed(self):
        # #2948: gamma answers /events with limit above 50 by HTTP 406 gzip_required, so every league read failed
        import io
        import urllib.error
        from urllib.parse import parse_qs, urlparse
        market = {'slug': 'nba-bos-lal-2026-11-20', 'sportsMarketType': 'moneyline', 'outcomes': '["Celtics", "Lakers"]',
                  'clobTokenIds': '["1", "2"]'}
        urls = []

        def get(url, headers=None):
            urls.append(url)
            if '/sports' in url:
                return [{'sport': 'nba', 'series': '10345'}]
            if '/teams' in url:
                return []
            q = {k: int(v[0]) for k, v in parse_qs(urlparse(url).query).items() if k in ('limit', 'offset')}
            if q['limit'] > 50:
                raise urllib.error.HTTPError(url, 406, 'Not Acceptable', {}, io.BytesIO(b'{"error":"gzip_required"}'))
            return [{'markets': [market]}] * min(q['limit'], max(0, 60 - q['offset']))

        with patch.object(scanners, '_get', side_effect=get), patch.dict(scanners._POLY_LISTS, clear=True), \
                patch.dict(scanners._POLY_STATIC, clear=True):
            games = scanners._poly_games('nba')
        self.assertEqual(len(games), 60)
        self.assertEqual([u.split('&', 2)[2] for u in urls if '/events' in u], ['limit=50&offset=0', 'limit=50&offset=50'])


class Scoring(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = patch.object(scanners, 'DB', Path(self.tmp.name) / 's.sqlite')
        self.p.start()
        self.con = scanners._db()

    def tearDown(self):
        self.con.close()
        self.p.stop()
        self.tmp.cleanup()

    def add(self, scanner, pnl, i, market=None):
        self.con.execute("INSERT INTO signals(id,scanner,created_at,market,close_at,side,price,fee,model_p,market_p,edge,meta,resolved_at,outcome,pnl) "
                         "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (f'{scanner}{i}', scanner, f'2026-09-25T{i % 24:02d}:00:00Z', market or f'EV{i}-T{i}', '2026-09-25T01:00:00Z',
                                                               'yes', 0.5, 0.02, 0.6, 0.5, 0.08, '{}', '2026-09-25T01:05:00Z', 1, pnl))

    def test_status_thresholds(self):
        for i in range(10):
            self.add('crypto_fair', 0.1, i)
        self.assertEqual(scanners.scorecards(self.con)['crypto_fair']['status'], 'incubating')
        self.assertIs(scanners.scorecards(self.con), scanners.scorecards(self.con))  # cached while nothing changed
        for i in range(10, 60):
            self.add('crypto_fair', 0.1 if i % 3 else -0.05, i)
        card = scanners.scorecards(self.con)['crypto_fair']
        self.assertEqual(card['status'], 'promising')
        self.assertGreater(card['t_stat'], 2)
        for i in range(60):
            self.add('news_drift', -0.01 if i % 4 else 0.002, i)
        self.assertEqual(scanners.scorecards(self.con)['news_drift']['status'], 'failing')

    def test_scorecards_cache_hits_across_fresh_connections_and_rebuilds_on_new_signal(self):
        self.add('crypto_fair', 0.1, 0)
        self.con.commit()
        with patch.object(scanners, '_build_scorecards', wraps=scanners._build_scorecards) as build:
            first = scanners.scorecards()
            second = scanners.scorecards()
            self.assertIs(first, second)
            self.assertEqual(build.call_count, 1)
            self.add('crypto_fair', 0.1, 1)
            self.con.commit()
            third = scanners.scorecards()
            self.assertIsNot(first, third)
            self.assertEqual(build.call_count, 2)
            self.assertEqual(third['crypto_fair']['resolved'], 2)

    def test_correlated_strikes_count_as_one_event(self):
        for i in range(80):  # 80 winning strikes, but only 2 events: still incubating, t undefined
            self.add('crypto_fair', 0.05, i, market=f'KXBTCD-26SEP25{i % 2:02d}-T{i}')
        card = scanners.scorecards(self.con)['crypto_fair']
        self.assertEqual((card['resolved'], card['events'], card['status']), (80, 2, 'incubating'))
        self.assertIsNone(card['t_stat'])

    def test_volatility_window_chosen_by_past_calibration(self):
        for i in range(40):
            y = float(i % 2)
            for window, p in (('1h', 0.5), ('6h', 0.5), ('24h', 0.9 if y else 0.1)):
                self.con.execute('INSERT INTO calibration VALUES(?,?,?,?,?,?,?,?)', (f'EV{i % 4}-T{i}', window, 'a', 'b', p, 0.5, y, 0.02))
        self.assertEqual(scanners.best_window(self.con), '24h')
        cal = {w['window']: w for w in scanners.scorecards(self.con)['calibration']['windows']}
        self.assertEqual((cal['24h']['n'], cal['24h']['events']), (40, 4))  # 40 strikes, only 4 independent events

    def test_calibration_ignores_wide_spread_tail_quotes(self):
        # A 1c/10c tail quote has a 5.5c "mid" on something that never happens: excluded from the comparison.
        self.con.execute('INSERT INTO calibration VALUES(?,?,?,?,?,?,?,?)', ('EV-T1', '6h', 'a', 'b', 0.001, 0.055, 0.0, 0.09))
        self.assertEqual(scanners.scorecards(self.con)['calibration']['windows'], [])

    @contextmanager
    def offline(self, at):
        """A scan cycle with every network source stubbed and the scanners' clock pinned to ``at``."""
        from lab.core import activity
        with patch.object(scanners, '_now', return_value=at), \
                patch.object(scanners, '_get', side_effect=OSError('offline')), \
                patch.object(activity, 'LOG', Path(self.tmp.name) / 'activity.jsonl'):
            yield

    def test_full_cycle_runs_offline_and_logs(self):
        # Every scanner and the resolver run in one cycle; network failures are contained per scanner.
        from lab.core import activity
        with self.offline(MIDDAY), patch.object(scanners, 'load_forecasts', return_value=[]):
            result = scanners.run_all()
            self.assertEqual(activity.recent(1)[0]['kind'], 'scan')
            self.assertEqual(result['ai_forecast'], {'forecasts': 0, 'signals': 0})
            self.assertIn('range_arb', result)

    def test_the_stopped_scanners_do_not_run_and_there_is_no_fast_cycle(self):
        # 2026-11-22, owner (simplify step 13): crypto_fair, asset_fair, weather_fair and news_drift stopped scanning, and
        # the one-minute fast cycle that served crypto_fair and asset_fair went with them.
        import inspect
        self.assertEqual(list(inspect.signature(scanners.run_all).parameters), [])
        for name in ('scan_crypto', 'scan_assets', 'scan_weather', 'scan_news'):
            self.assertFalse(hasattr(scanners, name), name)
        with self.offline(MIDDAY), patch.object(scanners, 'load_forecasts', return_value=[]):
            result = scanners.run_all()
        self.assertEqual([n for n in STOPPED if n in result], [])

    def test_forecasts_refresh_once_per_full_cycle_before_any_scanner(self):
        # #44: a new forecast copy applies only at a cycle boundary, never between two reads inside one cycle.
        from lab.predmarkets import forecast_feed
        order = []
        with self.offline(MIDDAY), \
                patch.object(forecast_feed, 'refresh', side_effect=lambda now: order.append(('refresh', now)) or {'held': 'x'}), \
                patch.object(scanners, 'scan_forecasts', side_effect=lambda con: order.append('scan') or {}):
            result = scanners.run_all()
            self.assertEqual((order, result['forecast_feed']), ([('refresh', MIDDAY), 'scan'], {'held': 'x'}))
        with self.offline(MIDDAY), patch.object(forecast_feed, 'refresh', side_effect=RuntimeError('boom')), \
                patch.object(scanners, 'load_forecasts', return_value=[]):
            result = scanners.run_all()  # a failing feed never stops the cycle; the serving copy stays
        self.assertEqual(result['forecast_feed'], {'error': 'RuntimeError: boom'})
        self.assertEqual(result['ai_forecast'], {'forecasts': 0, 'signals': 0})

    def test_the_feed_token_never_reaches_the_scan_event(self):
        # #44 review (blocking): a FORECAST_FEED_TOKEN with a line break made http.client raise ValueError("Invalid
        # header value b'Bearer <token>'"); refresh stored and returned it, and run_all logged it in the scan event
        # (activity.jsonl, backed up nightly and served to the analyst routine).
        from lab.predmarkets import forecast_feed
        halves, valid = ('ghp_FIRSTHALF0123456789', 'ghp_SECONDHALF'), 'ghp_VALIDTOKEN0123456789abcdef'

        def echo(token, *args, **kwargs):  # what http.client's header check raises
            raise ValueError(f"Invalid header value {('Bearer ' + token).encode('latin-1')!r}")
        cases = [('\n'.join(halves), halves), ('\r'.join(halves), halves), (' '.join(halves), halves),
                 ('\u00e9'.join(halves), halves), (f'{valid}\n', (valid,))]
        state = Path(self.tmp.name) / 'feed'
        results = []
        with patch.object(forecast_feed, 'STATE', state), patch.object(forecast_feed, 'fetch_github', side_effect=echo), \
                patch.object(scanners, 'load_forecasts', return_value=[]):
            for token, _ in cases:
                with self.subTest(token=token), self.offline(MIDDAY), \
                        patch.dict('os.environ', {forecast_feed.TOKEN_ENV: token}):
                    results.append(scanners.run_all()['forecast_feed'])
            with self.offline(MIDDAY), patch.dict('os.environ', {forecast_feed.TOKEN_ENV: valid}), \
                    patch.object(forecast_feed, 'refresh', side_effect=RuntimeError(f'boom {valid}')):
                results.append(scanners.run_all()['forecast_feed'])  # a refresh that raises: run_all's own record
        self.assertEqual(results[:4], [{'off': 'FORECAST_FEED_TOKEN is malformed'}] * 4)
        self.assertEqual(results[4:], [{'error': "ValueError: Invalid header value b'Bearer [token redacted]'"},
                                       {'error': 'RuntimeError: boom [token redacted]'}])
        log = (Path(self.tmp.name) / 'activity.jsonl').read_text()
        self.assertEqual(log.count('"kind": "scan"'), 6)
        kept = '\n'.join([log, json.dumps(results), (state / 'feed.json').read_text()])
        for _, parts in cases:
            for part in parts:
                self.assertNotIn(part, kept)

    def test_old_unbooked_signals_are_offered_to_the_book_once(self):
        self.con.execute("INSERT INTO signals(id,scanner,created_at,market,close_at,side,price,fee,model_p,market_p,edge,meta) "
                         "VALUES('old','cross_venue',?, 'KXPAYROLLS-26SEP-T100000', '2099-01-01T00:00:00Z','yes',0.39,0.02,0.5,0.385,0.09,'{}')",
                         (scanners._iso(MIDDAY),))
        self.con.commit()
        with self.offline(MIDDAY):
            scanners.run_all()
            scanners.run_all()
        rows = self.con.execute("SELECT reason FROM paper_orders WHERE signal_id='old'").fetchall()
        self.assertEqual(len(rows), 1)  # one attempt; the offline orderbook means no fill
        self.assertIn('orderbook unavailable', rows[0][0])

    def test_cycle_on_a_fresh_volume_creates_the_schema_and_finishes(self):
        # #2123: run_all held a plain Lock and _db() took it again to create the schema when scanners.sqlite had no
        # tables yet, so the first cycle on a fresh volume deadlocked until the 600 s watchdog exited the process. The
        # cycle runs on a thread with a join timeout and a fresh lock of the module's kind, so a regression fails here
        # without hanging the suite or leaving the module's lock held.
        import sqlite3
        import threading
        fresh = Path(self.tmp.name) / 'fresh' / 'scanners.sqlite'
        lock = threading.RLock() if isinstance(scanners._lock, type(threading.RLock())) else threading.Lock()
        out = {}
        with self.offline(MIDDAY), patch.object(scanners, 'DB', fresh), patch.object(scanners, '_lock', lock):
            t = threading.Thread(target=lambda: out.setdefault('result', scanners.run_all()), daemon=True)
            t.start()
            t.join(10)
            self.assertFalse(t.is_alive(), 'run_all deadlocked on a fresh volume')
        self.assertIn('resolved', out['result'])
        con = sqlite3.connect(fresh)
        try:
            self.assertTrue(con.execute("SELECT 1 FROM sqlite_master WHERE name='signals'").fetchone())
        finally:
            con.close()

    def test_one_signal_per_market(self):
        self.assertTrue(scanners._once(self.con, 'crypto_fair:X'))
        self.assertFalse(scanners._once(self.con, 'crypto_fair:X'))


class Retention(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = patch.object(scanners, 'DB', Path(self.tmp.name) / 's.sqlite')
        self.p.start()
        self.con = scanners._db()

    def tearDown(self):
        self.con.close()
        self.p.stop()
        self.tmp.cleanup()

    def test_old_unsettled_rows_go_after_three_days_settled_rows_after_seven(self):
        now = datetime(2026, 10, 14, 18, tzinfo=timezone.utc)
        rows = [('OLD-NULL', '1h', '2026-09-01T00:00:00Z', None), ('OLD-SET', '1h', '2026-09-01T00:00:00Z', 1.0),
                ('EDGE', '1h', '2026-10-11T18:00:01Z', None),  # closed 2 days 23 h 59 min ago: kept
                ('SET-6D', '1h', '2026-10-08T00:00:00Z', 0.0),  # settled 6 days 18 h ago: kept
                ('SET-8D', '1h', '2026-10-06T12:00:00Z', 1.0),  # settled 8 days ago: dropped
                ('NEW-NULL', '1h', '2026-10-14T17:00:00Z', None), ('OLD-NULL', '6h', '2026-09-01T00:00:00Z', None)]
        for ticker, window, close_at, outcome in rows:
            self.con.execute('INSERT INTO calibration(ticker,window,created_at,close_at,model_p,market_p,outcome) VALUES(?,?,?,?,?,?,?)',
                             (ticker, window, close_at, close_at, 0.5, 0.5, outcome))
        self.con.execute('INSERT INTO asset_calibration(ticker,window,underlying,created_at,close_at,model_p,market_p,outcome) '
                         'VALUES(?,?,?,?,?,?,?,?)', ('A-OLD', '1h', 'SPY', '2026-09-01T00:00:00Z', '2026-09-01T00:00:00Z', 0.5, 0.5, None))
        self.con.commit()
        folder = Path(self.tmp.name) / 'archive'
        out = scanners.retain(self.con, now, archive=folder)
        self.assertEqual(out, {'calibration': 4, 'asset_calibration': 1, 'vacuumed': False,
                               'archived': {'calibration': {'rows': 2, 'file': 'calibration-2026-10-14T180000Z.jsonl.gz'},
                                            'asset_calibration': {'rows': 0}}})
        left = sorted((r[0], r[1]) for r in self.con.execute('SELECT ticker, window FROM calibration'))
        self.assertEqual(left, [('EDGE', '1h'), ('NEW-NULL', '1h'), ('SET-6D', '1h')])
        self.assertEqual(self.con.execute('SELECT COUNT(*) FROM asset_calibration').fetchone()[0], 0)
        # The archive holds the two settled rows that left the database, every column, one JSON object a line.
        import gzip
        with gzip.open(folder / 'calibration-2026-10-14T180000Z.jsonl.gz', 'rt', encoding='utf-8') as fh:
            archived = [json.loads(line) for line in fh]
        self.assertEqual([(a['ticker'], a['outcome']) for a in archived], [('OLD-SET', 1.0), ('SET-8D', 1.0)])
        self.assertEqual(set(archived[0]), {'ticker', 'window', 'created_at', 'close_at', 'model_p', 'market_p', 'outcome', 'spread'})
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ['calibration-2026-10-14T180000Z.jsonl.gz'])  # no .part left
        again = scanners.retain(self.con, now, archive=folder)
        self.assertEqual((again['calibration'], again['asset_calibration'], again['archived']['calibration']), (0, 0, {'rows': 0}))

    def test_settled_rows_stay_when_the_archive_cannot_be_written(self):
        now = datetime(2026, 10, 14, 18, tzinfo=timezone.utc)
        self.con.execute('INSERT INTO calibration(ticker,window,created_at,close_at,model_p,market_p,outcome) VALUES(?,?,?,?,?,?,?)',
                         ('SET-8D', '1h', '2026-10-06T12:00:00Z', '2026-10-06T12:00:00Z', 0.5, 0.5, 1.0))
        self.con.commit()
        blocked = Path(self.tmp.name) / 'not-a-dir'
        blocked.write_text('a file where the archive folder should be')
        out = scanners.retain(self.con, now, archive=blocked)
        self.assertEqual(out['calibration'], 0)
        self.assertIn('error', out['archived']['calibration'])
        self.assertEqual(self.con.execute('SELECT COUNT(*) FROM calibration').fetchone()[0], 1)

    def test_the_resolver_takes_the_oldest_tickers_first_and_drops_dead_ones(self):
        rows = [('NEW', '2026-10-14T17:00:00Z'), ('OLD', '2026-10-13T00:00:00Z'), ('VOID', '2026-10-12T00:00:00Z'),
                ('GONE', '2026-10-12T01:00:00Z')]
        for ticker, close_at in rows:
            for window in ('1h', '6h'):
                self.con.execute('INSERT INTO calibration(ticker,window,created_at,close_at,model_p,market_p) VALUES(?,?,?,?,?,?)',
                                 (ticker, window, close_at, close_at, 0.5, 0.5))
        self.con.commit()
        asked = []
        results = {'VOID': scanners.DEAD, 'GONE': scanners.DEAD, 'OLD': 1.0, 'NEW': None}

        def result(ticker):
            asked.append(ticker)
            return results[ticker]
        with patch.object(scanners, '_market_result', side_effect=result), \
                patch.object(scanners, '_now', return_value=datetime(2026, 10, 14, 18, tzinfo=timezone.utc)), \
                patch.object(scanners, 'load_forecasts', return_value=[]):
            scanners.resolve(self.con)
        self.assertEqual(asked, ['VOID', 'GONE', 'OLD', 'NEW'])  # oldest close first
        left = sorted((r[0], r[1]) for r in self.con.execute('SELECT ticker, outcome FROM calibration'))
        self.assertEqual(left, [('NEW', None), ('NEW', None), ('OLD', 1.0), ('OLD', 1.0)])

    def test_a_signal_on_a_dead_market_is_voided_oldest_close_first(self):
        # Production 2026-10-21: 147 signals closed since 2026-10-10 stayed pending because a dead market's signal
        # was skipped every cycle (a Kalshi call each), and 99 paper orders on them never settled.
        for sid, market, close_at in (('new', 'OPEN-T1', '2026-10-14T17:00:00Z'), ('won', 'WON-T1', '2026-10-13T00:00:00Z'),
                                      ('void', 'VOID-T1', '2026-10-12T00:00:00Z'), ('gone', 'GONE-T1', '2026-10-12T01:00:00Z')):
            self.con.execute('INSERT INTO signals(id,scanner,created_at,market,close_at,side,price,fee,model_p,market_p,edge,meta) '
                             "VALUES(?,?,?,?,?,'yes',0.6,0.01,0.9,0.6,0.3,'{}')", (sid, 'crypto_fair', close_at, market, close_at))
        self.con.commit()
        asked = []
        results = {'VOID-T1': scanners.DEAD, 'GONE-T1': scanners.DEAD, 'WON-T1': 1.0, 'OPEN-T1': None}

        def result(ticker):
            asked.append(ticker)
            return results[ticker]
        with patch.object(scanners, '_market_result', side_effect=result), \
                patch.object(scanners, '_now', return_value=datetime(2026, 10, 14, 18, tzinfo=timezone.utc)), \
                patch.object(scanners, 'load_forecasts', return_value=[]):
            self.assertEqual(scanners.resolve(self.con), 3)
        self.assertEqual(asked, ['VOID-T1', 'GONE-T1', 'WON-T1', 'OPEN-T1'])  # oldest close first
        rows = {r[0]: (r[1] is not None, r[2], r[3]) for r in self.con.execute('SELECT id, resolved_at, outcome, pnl FROM signals')}
        self.assertEqual(rows, {'new': (False, None, None), 'won': (True, 1.0, 1 - 0.6 - 0.01),
                                'void': (True, None, None), 'gone': (True, None, None)})
        # voided signals are neither resolved evidence nor pending on the scorecard
        card = scanners._build_scorecards(self.con)['crypto_fair']
        self.assertEqual((card['resolved'], card['pending']), (1, 1))
        with patch.object(scanners, '_market_result', side_effect=result), \
                patch.object(scanners, '_now', return_value=datetime(2026, 10, 14, 18, tzinfo=timezone.utc)), \
                patch.object(scanners, 'load_forecasts', return_value=[]):
            scanners.resolve(self.con)
        self.assertEqual(asked[4:], ['OPEN-T1'])  # the voided ones are not asked again

    def test_a_cycle_where_every_market_is_dead_voids_nothing(self):
        # Risk review of #1141: a Kalshi-wide 404 (an API path change) would answer DEAD for every market, open ones
        # included; voiding on that refunds paper orders and loses evidence for markets that will settle.
        for i in range(scanners.DEAD_CYCLE_GUARD + 1):
            self.con.execute('INSERT INTO signals(id,scanner,created_at,market,close_at,side,price,fee,model_p,market_p,edge,meta) '
                             "VALUES(?,'crypto_fair','2026-10-12T00:00:00Z',?,'2026-10-12T00:00:00Z','yes',0.6,0.01,0.9,0.6,0.3,'{}')",
                             (f'd{i}', f'DEAD-T{i}'))
        self.con.commit()
        now = patch.object(scanners, '_now', return_value=datetime(2026, 10, 14, 18, tzinfo=timezone.utc))
        with patch.object(scanners, '_market_result', return_value=scanners.DEAD), now, \
                patch.object(scanners, 'load_forecasts', return_value=[]):
            self.assertEqual(scanners.resolve(self.con), 0)
        self.assertEqual(self.con.execute('SELECT COUNT(*) FROM signals WHERE resolved_at IS NULL').fetchone()[0],
                         scanners.DEAD_CYCLE_GUARD + 1)                                  # all still pending
        # one live answer in the cycle (an open market) means Kalshi is fine: the dead ones are voided
        self.con.execute('INSERT INTO signals(id,scanner,created_at,market,close_at,side,price,fee,model_p,market_p,edge,meta) '
                         "VALUES('o','crypto_fair','2026-10-13T00:00:00Z','OPEN-T1','2026-10-13T00:00:00Z','yes',0.6,0.01,0.9,0.6,0.3,'{}')")
        with patch.object(scanners, '_market_result', side_effect=lambda t: None if t == 'OPEN-T1' else scanners.DEAD), now, \
                patch.object(scanners, 'load_forecasts', return_value=[]):
            self.assertEqual(scanners.resolve(self.con), scanners.DEAD_CYCLE_GUARD + 1)
        self.assertEqual([r[0] for r in self.con.execute('SELECT id FROM signals WHERE resolved_at IS NULL')], ['o'])

    def test_more_than_a_slice_of_dead_signals_is_voided_once_a_newer_market_answers(self):
        # Risk review of #1143: with over 200 dead signals at the head of the queue, no live answer could reach the
        # 200-row slice and nothing would ever be voided; the newest pending markets are asked instead.
        for i in range(206):
            self.con.execute('INSERT INTO signals(id,scanner,created_at,market,close_at,side,price,fee,model_p,market_p,edge,meta) '
                             "VALUES(?,'crypto_fair','2026-10-12T00:00:00Z',?,?,'yes',0.6,0.01,0.9,0.6,0.3,'{}')",
                             (f'd{i:03d}', f'DEAD-T{i}', f'2026-10-12T{i // 60:02d}:{i % 60:02d}:00Z'))
        self.con.execute('INSERT INTO signals(id,scanner,created_at,market,close_at,side,price,fee,model_p,market_p,edge,meta) '
                         "VALUES('o','crypto_fair','2026-10-13T00:00:00Z','OPEN-T1','2026-10-13T00:00:00Z','yes',0.6,0.01,0.9,0.6,0.3,'{}')")
        self.con.commit()
        asked = []

        def result(ticker):
            asked.append(ticker)
            return None if ticker == 'OPEN-T1' else scanners.DEAD
        with patch.object(scanners, '_market_result', side_effect=result), \
                patch.object(scanners, '_now', return_value=datetime(2026, 10, 14, 18, tzinfo=timezone.utc)), \
                patch.object(scanners, 'load_forecasts', return_value=[]):
            self.assertEqual(scanners.resolve(self.con), 200)       # the slice, voided; the other six next cycle
        self.assertEqual(asked.count('OPEN-T1'), 1)                 # the one liveness answer, beyond the slice
        self.assertEqual(self.con.execute('SELECT COUNT(*) FROM signals WHERE resolved_at IS NULL').fetchone()[0], 7)

    def test_a_dead_forecast_market_is_asked_once_per_process(self):
        self.con.execute('INSERT INTO forecast_marks(forecast_id,version,market,at,ai_p,low,high,bid,ask,last) '
                         "VALUES('analyst-dead2','v0','KXDEAD-2','2026-09-20T00:00:00Z',0.7,0.6,0.8,0.55,0.65,0.6)")
        self.con.commit()
        asked = []

        def result(ticker):
            asked.append(ticker)
            return scanners.DEAD
        with patch.object(scanners, 'load_forecasts', return_value=[]), patch.object(scanners, '_DEAD_FORECASTS', set()), \
                patch.object(scanners, '_market_result', side_effect=result):
            scanners.resolve(self.con)
            scanners.resolve(self.con)
        self.assertEqual(asked.count('KXDEAD-2'), 1)
        self.assertIsNone(self.con.execute("SELECT 1 FROM forecast_outcomes WHERE forecast_id='analyst-dead2'").fetchone())

    def test_a_forecast_on_a_dead_market_never_scores(self):
        # Risk review of #1141: ``if y is not None`` let DEAD through and wrote the string as the outcome, logging the
        # forecast as settled YES; a row like that already in the file leaves when the database opens.
        self.con.execute('INSERT INTO forecast_marks(forecast_id,version,market,at,ai_p,low,high,bid,ask,last) '
                         "VALUES('analyst-dead1','v0','KXDEAD-1','2026-09-20T00:00:00Z',0.7,0.6,0.8,0.55,0.65,0.6)")
        self.con.execute("INSERT INTO forecast_outcomes(forecast_id,market,resolved_at,outcome,ai_p,market_p) "
                         "VALUES('analyst-old','KXOLD-1','2026-09-21T00:00:00Z','dead',0.7,0.6)")
        self.con.commit()
        with patch.object(scanners, 'load_forecasts', return_value=[]), \
                patch.object(scanners, '_market_result', return_value=scanners.DEAD):
            scanners.resolve(self.con)
        self.assertIsNone(self.con.execute("SELECT 1 FROM forecast_outcomes WHERE forecast_id='analyst-dead1'").fetchone())
        con2 = scanners._db()
        try:
            self.assertEqual(con2.execute('SELECT COUNT(*) FROM forecast_outcomes').fetchone()[0], 0)  # 'dead' row gone at open
        finally:
            con2.close()

    def test_a_voided_or_missing_market_is_dead_a_pending_one_is_none(self):
        import urllib.error
        with patch.object(scanners, '_get', return_value={'market': {'status': 'finalized', 'result': ''}}):
            self.assertEqual(scanners._market_result('T'), scanners.DEAD)
        with patch.object(scanners, '_get', return_value={'market': {'status': 'active', 'result': ''}}):
            self.assertIsNone(scanners._market_result('T'))
        with patch.object(scanners, '_get', return_value={'market': {'status': 'settled', 'result': 'no'}}):
            self.assertEqual(scanners._market_result('T'), 0.0)
        gone = urllib.error.HTTPError('u', 404, 'gone', {}, None)
        with patch.object(scanners, '_get', side_effect=gone):
            self.assertEqual(scanners._market_result('T'), scanners.DEAD)
        with patch.object(scanners, '_get', side_effect=urllib.error.HTTPError('u', 500, 'err', {}, None)):
            with self.assertRaises(urllib.error.HTTPError):
                scanners._market_result('T')

    def test_the_file_is_compacted_once_its_free_pages_pass_the_bar(self):
        self.con.executemany('INSERT INTO calibration(ticker,window,created_at,close_at,model_p,market_p) VALUES(?,?,?,?,?,?)',
                             [(f'T{i}', 'w' * 200, '2026-09-01T00:00:00Z', '2026-09-01T00:00:00Z', 0.5, 0.5) for i in range(2000)])
        self.con.commit()
        with patch.object(scanners, 'VACUUM_FREE_MB', 0.1):
            out = scanners.retain(self.con, datetime(2026, 10, 14, tzinfo=timezone.utc))
        self.assertEqual((out['calibration'], out['vacuumed']), (2000, True))
        self.assertEqual(self.con.execute('PRAGMA freelist_count').fetchone()[0], 0)


class ForecastProvenance(unittest.TestCase):
    """SYNC-20260926-C21 (#122): every new forecast_marks row freezes version/method/benchmark; scorecards
    then score by exact version with event-grouped N, and marks from before this shipped stay unversioned."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = Path(self.tmp.name) / 'activity.jsonl'  # resolve() logs each settlement: here, never data/live (#55)
        self.p = patch.object(scanners, 'DB', Path(self.tmp.name) / 's.sqlite')
        self.p.start()
        self.log_patch = patch.object(scanners.activity, 'LOG', self.log)
        self.log_patch.start()
        self.con = scanners._db()

    def tearDown(self):
        self.con.close()
        self.log_patch.stop()
        self.p.stop()
        self.tmp.cleanup()

    def test_new_marks_freeze_version_method_and_benchmark(self):
        from lab.predmarkets import paper_book
        paper_book.schema(self.con)
        forecast = {'id': 'curated-1', 'market': 'KXTEST-1', 'probability': 0.6, 'low': 0.5, 'high': 0.7,
                   'question': 'q', 'updated_at': '2026-09-25T00:00:00Z'}
        market = {'yes_bid_dollars': '0.55', 'yes_ask_dollars': '0.60', 'last_price_dollars': '0.58',
                 'status': 'active', 'close_time': '2099-01-01T00:00:00Z', 'ticker': 'KXTEST-1'}
        with patch.object(scanners, 'load_forecasts', return_value=[forecast]), \
                patch.object(scanners, '_get', return_value={'market': market}):
            result = scanners.scan_forecasts(self.con)
        self.assertEqual(result['forecasts'], 1)
        row = self.con.execute('SELECT * FROM forecast_marks WHERE forecast_id=?', ('curated-1',)).fetchone()
        self.assertEqual(row['method'], 'research routine (lab/forecasts/forecasts.json)')
        self.assertIsNotNone(row['version'])
        self.assertAlmostEqual(row['benchmark_p'], 0.575)
        self.assertIsNotNone(row['benchmark_as_of'])
        self.assertEqual(row['benchmark_as_of'], row['at'])  # the scan's own observation time
        self.assertIsNone(row['market_metadata_updated_at'])  # the payload carries no updated_time
        # An analyst-authored forecast is tagged with its own method.
        with patch.object(scanners, 'load_forecasts', return_value=[{**forecast, 'id': 'analyst-1'}]), \
                patch.object(scanners, '_get', return_value={'market': market}):
            scanners.scan_forecasts(self.con)
        analyst_row = self.con.execute('SELECT method FROM forecast_marks WHERE forecast_id=?', ('analyst-1',)).fetchone()
        self.assertEqual(analyst_row['method'], 'desk analyst (lab/analyst.py)')

    def _mark_and_settle(self, market: dict, fid: str = 'curated-1') -> tuple:
        from lab.predmarkets import paper_book
        paper_book.schema(self.con)
        forecast = {'id': fid, 'market': 'KXTEST-1', 'probability': 0.6, 'low': 0.5, 'high': 0.7, 'question': 'q'}
        market = {'status': 'active', 'close_time': '2099-01-01T00:00:00Z', 'ticker': 'KXTEST-1', **market}
        with patch.object(scanners, 'load_forecasts', return_value=[forecast]), \
                patch.object(scanners, '_get', return_value={'market': market}), \
                patch.object(scanners, 'external_probability', return_value=None):
            scanners.scan_forecasts(self.con)
            with patch.object(scanners, '_market_result', return_value=1.0):
                scanners.resolve(self.con)
        self.assertIn(f'Forecast {fid} settled YES', self.log.read_text())
        mark = self.con.execute('SELECT * FROM forecast_marks WHERE forecast_id=?', (fid,)).fetchone()
        outcome = self.con.execute('SELECT * FROM forecast_outcomes WHERE forecast_id=?', (fid,)).fetchone()
        return mark, outcome

    def _assert_unscored(self, mark, outcome):
        self.assertIsNone(mark['benchmark_p'])
        self.assertIsNone(mark['benchmark_as_of'])
        self.assertIsNone(scanners._mark_view(mark)['benchmark'])
        self.assertIsNotNone(outcome)  # still settles, so the forecast's own record is kept
        self.assertIsNone(outcome['market_p'])  # but it is not scored against a market price
        cards = scanners.scorecards(self.con)['ai_vs_market']
        self.assertEqual(cards['n'], 0)
        self.assertEqual(cards['by_author'], {})
        self.assertEqual(cards['by_version'], {})

    def test_one_sided_book_has_no_benchmark(self):
        # Only an ask (no bid) plus an old last trade: no mid, so no benchmark, not the last trade.
        self._assert_unscored(*self._mark_and_settle({'yes_bid_dollars': '0', 'yes_ask_dollars': '0.60',
                                                      'last_price_dollars': '0.58'}))

    def test_last_trade_only_book_has_no_benchmark(self):
        self._assert_unscored(*self._mark_and_settle({'yes_bid_dollars': '0', 'yes_ask_dollars': '0',
                                                      'last_price_dollars': '0.40'}))

    def test_benchmark_as_of_is_the_scan_time_not_market_updated_time(self):
        # Kalshi's updated_time tracks metadata/non-trading changes, so it is kept apart and never used as quote time.
        mark, outcome = self._mark_and_settle({'yes_bid_dollars': '0.55', 'yes_ask_dollars': '0.60',
                                               'updated_time': '2026-09-20T18:00:00.123Z'})
        self.assertEqual(mark['benchmark_as_of'], mark['at'])
        self.assertEqual(mark['market_metadata_updated_at'], '2026-09-20T18:00:00.123Z')
        view = scanners._mark_view(mark)
        self.assertEqual(view['benchmark'], {'p': 0.575, 'as_of': mark['at'], 'as_of_basis': 'scan'})
        self.assertEqual(view['market_metadata_updated_at'], '2026-09-20T18:00:00.123Z')
        self.assertAlmostEqual(outcome['market_p'], 0.575)

    def test_pre_fix_last_trade_benchmark_is_not_scored_or_rewritten(self):
        # A mark written between #198 and this fix: one-sided book, benchmark_p holds the last trade.
        self.con.execute('INSERT INTO forecast_marks(forecast_id,version,market,at,ai_p,low,high,bid,ask,last,method,'
                         'benchmark_p,benchmark_as_of) VALUES(\'analyst-198\',\'v1\',\'KXOLD-1\',\'2026-09-26T20:00:00Z\','
                         "0.7,0.6,0.8,0,0.6,0.4,'desk analyst (lab/analyst.py)',0.4,'2026-09-26T20:00:00Z')")
        self.con.commit()
        with patch.object(scanners, 'load_forecasts', return_value=[]), \
                patch.object(scanners, '_market_result', return_value=1.0):
            scanners.resolve(self.con)
        outcome = self.con.execute('SELECT market_p FROM forecast_outcomes WHERE forecast_id=?', ('analyst-198',)).fetchone()
        self.assertIsNone(outcome['market_p'])
        mark = self.con.execute('SELECT * FROM forecast_marks WHERE forecast_id=?', ('analyst-198',)).fetchone()
        self.assertAlmostEqual(mark['benchmark_p'], 0.4)  # the stored row is untouched
        self.assertIsNone(mark['market_metadata_updated_at'])
        self.assertIsNone(scanners._mark_view(mark)['benchmark'])

    def _marks(self, fid: str, rows: list[tuple]) -> None:
        self.con.executemany('INSERT INTO forecast_marks(forecast_id,version,market,at,ai_p,low,high,bid,ask,last,method,'
                             'benchmark_p,benchmark_as_of) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                             [(fid, v, 'KXREL-1', at, p, p - 0.1, p + 0.1, bid, ask, None, 'research routine', bench, at)
                              for v, at, p, bid, ask, bench in rows])
        self.con.commit()

    def test_settled_release_is_scored_from_its_last_two_sided_mark(self):
        # Kalshi closes a release market a minute before the print and shows a 0/1 book until it settles: the last
        # mark has no mid, so the forecast is scored from the last mark that had one, AI and market at one instant.
        self._marks('curated-rel', [('v1', '2026-10-14T10:00:00Z', 0.58, 0.58, 0.62, 0.60),
                                    ('v2', '2026-10-14T12:25:00Z', 0.62, 0.63, 0.66, 0.645),
                                    ('v2', '2026-10-14T12:35:00Z', 0.62, 0.0, 1.0, None)])
        with patch.object(scanners, 'load_forecasts', return_value=[{'id': 'curated-rel', 'market': 'KXREL-1'}]), \
                patch.object(scanners, '_market_result', return_value=1.0):
            scanners.resolve(self.con)
        row = self.con.execute('SELECT * FROM forecast_outcomes WHERE forecast_id=?', ('curated-rel',)).fetchone()
        self.assertAlmostEqual(row['market_p'], 0.645)
        self.assertAlmostEqual(row['ai_p'], 0.62)
        self.assertEqual(row['version'], 'v2')
        self.assertEqual(scanners.scorecards(self.con)['ai_vs_market']['n'], 1)

    def test_unbenchmarked_outcome_is_rescored_from_its_last_two_sided_mark(self):
        self._marks('curated-old', [('v1', '2026-10-02T12:00:00Z', 0.72, 0.68, 0.72, 0.70),
                                    ('v1', '2026-10-02T13:00:00Z', 0.72, 0.0, 1.0, None)])
        self._marks('curated-none', [('v1', '2026-10-02T13:00:00Z', 0.5, 0.0, 1.0, None)])
        self.con.executemany('INSERT INTO forecast_outcomes(forecast_id,market,resolved_at,outcome,ai_p,market_p,version,method) '
                             "VALUES(?,'KXREL-1','2026-10-04T06:08:51Z',1.0,?,NULL,'v1','research routine')",
                             [('curated-old', 0.72), ('curated-none', 0.5)])
        self.con.commit()
        with patch.object(scanners, 'load_forecasts', return_value=[]):
            scanners.resolve(self.con)
        rows = {r['forecast_id']: r for r in self.con.execute('SELECT * FROM forecast_outcomes')}
        self.assertAlmostEqual(rows['curated-old']['market_p'], 0.70)
        self.assertIsNone(rows['curated-none']['market_p'])  # never had a two-sided book: still unscored
        self.assertEqual(rows['curated-old']['resolved_at'], '2026-10-04T06:08:51Z')  # the settlement itself is kept

    def test_legacy_marks_settle_without_provenance_and_are_never_backfilled(self):
        # A mark written before SYNC-20260926-C21 shipped: no method/benchmark columns populated.
        self.con.execute('INSERT INTO forecast_marks(forecast_id,version,market,at,ai_p,low,high,bid,ask,last) '
                         "VALUES('analyst-legacy1','v0','KXLEGACY-1','2026-09-20T00:00:00Z',0.7,0.6,0.8,0.55,0.65,0.6)")
        self.con.commit()
        with patch.object(scanners, 'load_forecasts', return_value=[]), \
                patch.object(scanners, '_market_result', return_value=1.0):
            scanners.resolve(self.con)
        outcome = self.con.execute('SELECT * FROM forecast_outcomes WHERE forecast_id=?', ('analyst-legacy1',)).fetchone()
        self.assertIsNotNone(outcome)
        self.assertIsNone(outcome['method'])  # no frozen method: this is what makes it legacy, not the old 'v0' tag
        self.assertEqual(outcome['version'], 'v0')  # carried over as-is; grouping still keys off method, not this
        self.assertAlmostEqual(outcome['market_p'], 0.6)  # falls back to the bid/ask mid, as it always did
        card = scanners.version_scorecard(self.con)['legacy/unversioned']
        self.assertEqual((card['version'], card['method'], card['n_marks'], card['n_events']),
                         ('legacy/unversioned', 'legacy/unversioned', 1, 1))
        self.assertAlmostEqual(card['ai_brier'], (0.7 - 1.0) ** 2)
        self.assertAlmostEqual(card['market_brier'], (0.6 - 1.0) ** 2)
        self.assertAlmostEqual(card['brier_delta'], (0.6 - 1.0) ** 2 - (0.7 - 1.0) ** 2)

    def test_version_scorecard_groups_by_event_not_by_mark(self):
        method = 'research routine (lab/forecasts/forecasts.json)'
        rows = [  # v1: two strikes of one CPI release (one event) + one unrelated GDP forecast (a second event)
            ('cpi-a', 'KXCPI-26JUN-B0.6', 1.0, 0.7, 0.5, 'v1'), ('cpi-b', 'KXCPI-26JUN-B0.7', 0.0, 0.2, 0.3, 'v1'),
            ('gdp-a', 'KXGDP-26Q3-T2', 1.0, 0.9, 0.5, 'v1'),
            ('fed-a', 'KXFED-26OCT-T4', 1.0, 0.5, 0.5, 'v2'),
        ]
        for fid, market, outcome, ai_p, market_p, version in rows:
            self.con.execute('INSERT INTO forecast_outcomes(forecast_id,market,resolved_at,outcome,ai_p,market_p,version,method) '
                             'VALUES(?,?,?,?,?,?,?,?)', (fid, market, '2026-09-26T00:00:00Z', outcome, ai_p, market_p, version, method))
        self.con.commit()
        by_version = scanners.version_scorecard(self.con)
        v1 = by_version[f'v1::{method}']
        self.assertEqual((v1['version'], v1['method'], v1['n_marks'], v1['n_events']), ('v1', method, 3, 2))  # not 3 events
        ai_brier = ((0.7 - 1.0) ** 2 + (0.2 - 0.0) ** 2 + (0.9 - 1.0) ** 2) / 3
        market_brier = ((0.5 - 1.0) ** 2 + (0.3 - 0.0) ** 2 + (0.5 - 1.0) ** 2) / 3
        self.assertAlmostEqual(v1['ai_brier'], ai_brier)
        self.assertAlmostEqual(v1['market_brier'], market_brier)
        self.assertAlmostEqual(v1['brier_delta'], market_brier - ai_brier)
        v2 = by_version[f'v2::{method}']
        self.assertEqual((v2['version'], v2['n_marks'], v2['n_events']), ('v2', 1, 1))

    def test_version_scorecard_keeps_equal_version_different_method_separate(self):
        # #200: curated and analyst forecasts can independently stamp the same version tag ('v1' is
        # forecast-local, not a cohort id) -- they must score as two groups, not be combined under one.
        curated, analyst = 'research routine (lab/forecasts/forecasts.json)', 'desk analyst (lab/analyst.py)'
        rows = [('curated-1', 'KXFOO-1', 1.0, 0.9, 0.5, 'v1', curated), ('analyst-1', 'KXBAR-1', 0.0, 0.1, 0.5, 'v1', analyst)]
        for fid, market, outcome, ai_p, market_p, version, method in rows:
            self.con.execute('INSERT INTO forecast_outcomes(forecast_id,market,resolved_at,outcome,ai_p,market_p,version,method) '
                             'VALUES(?,?,?,?,?,?,?,?)', (fid, market, '2026-09-26T00:00:00Z', outcome, ai_p, market_p, version, method))
        self.con.commit()
        by_version = scanners.version_scorecard(self.con)
        self.assertEqual(len(by_version), 2)  # two groups, not one merged 'v1'
        curated_card, analyst_card = by_version[f'v1::{curated}'], by_version[f'v1::{analyst}']
        self.assertEqual((curated_card['version'], curated_card['method'], curated_card['n_marks']), ('v1', curated, 1))
        self.assertEqual((analyst_card['version'], analyst_card['method'], analyst_card['n_marks']), ('v1', analyst, 1))
        self.assertAlmostEqual(curated_card['ai_brier'], (0.9 - 1.0) ** 2)
        self.assertAlmostEqual(analyst_card['ai_brier'], (0.1 - 0.0) ** 2)

    def test_scorecards_expose_version_scorecard(self):
        self.con.execute('INSERT INTO forecast_outcomes(forecast_id,market,resolved_at,outcome,ai_p,market_p,version,method) '
                         "VALUES('a','KXFOO-1','2026-09-26T00:00:00Z',1.0,0.7,0.5,'v1','m')")
        self.con.commit()
        self.assertIn('v1::m', scanners.scorecards(self.con)['ai_vs_market']['by_version'])

    def test_ai_vs_market_brier_is_row_weighted_and_reports_n_events(self):
        # Two strikes of one CPI release (one Kalshi event) plus one unrelated forecast (a second event):
        # n (rows) must stay 3 while n_events (independent sample size) is 2, and the wording says row-weighted.
        method = 'research routine (lab/forecasts/forecasts.json)'
        rows = [('cpi-a', 'KXCPI-26JUN-B0.6', 1.0, 0.7, 0.5), ('cpi-b', 'KXCPI-26JUN-B0.7', 0.0, 0.2, 0.3),
                ('gdp-a', 'KXGDP-26Q3-T2', 1.0, 0.9, 0.5)]
        for fid, market, outcome, ai_p, market_p in rows:
            self.con.execute('INSERT INTO forecast_outcomes(forecast_id,market,resolved_at,outcome,ai_p,market_p,version,method) '
                             'VALUES(?,?,?,?,?,?,?,?)', (fid, market, '2026-09-26T00:00:00Z', outcome, ai_p, market_p, 'v1', method))
        self.con.commit()
        card = scanners.scorecards(self.con)['ai_vs_market']
        self.assertEqual((card['n'], card['n_events']), (3, 2))
        self.assertIn('row-weighted', card['weighting'])
        by_author = scanners.scorecards(self.con)['ai_vs_market']['by_author']['curated']
        self.assertEqual((by_author['n'], by_author['n_events']), (3, 2))


class ForecastMarkStatus(unittest.TestCase):
    """#200: served forecast marks carry an honest ``meta.status`` (ok/stale/missing/legacy), never certifying
    unknown provenance as ``ok``, and ``observed_at`` is explicitly the scanner's observation time (never
    labelled as forecast authorship time, which forecast_marks does not carry)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = patch.object(scanners, 'DB', Path(self.tmp.name) / 's.sqlite')
        self.p.start()
        self.con = scanners._db()
        self.forecasts_file = Path(self.tmp.name) / 'forecasts.json'
        self.fp = patch.object(scanners, 'FORECASTS', self.forecasts_file)
        self.fp.start()

    def tearDown(self):
        self.con.close()
        self.fp.stop()
        self.p.stop()
        self.tmp.cleanup()

    def _insert(self, forecast_id, at, method=None, benchmark_p=None, bid=0.55, ask=0.65):
        self.con.execute(
            'INSERT INTO forecast_marks(forecast_id,version,market,at,ai_p,low,high,bid,ask,last,method,benchmark_p,benchmark_as_of) '
            'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (forecast_id, 'v1', 'KXTEST-1', at, 0.6, 0.5, 0.7, bid, ask, 0.6, method, benchmark_p, at if benchmark_p is not None else None))
        self.con.commit()
        # forecast_view serves the copy the scanner uses (lab/predmarkets/forecast_feed.py, #44): a pair that passes the build's check.
        self.forecasts_file.write_text(json.dumps([{'id': forecast_id, 'market': 'KXTEST-1', 'probability': 0.6,
                                                     'low': 0.5, 'high': 0.7, 'question': 'q', 'thesis': 't',
                                                     'sources': [{'url': 'https://example.org'}], 'author': 'routine',
                                                     'updated_at': '2026-09-25T00:00:00Z', 'review_by': '2026-10-01',
                                                     'status': 'active'}]))
        (self.forecasts_file.parent / 'last_review.json').write_text(json.dumps(
            {'at': '2026-09-25T00:00:00Z', 'trigger': 'scheduled', 'summary': 's', 'changes': [], 'notes': []}))

    def _status(self, forecast_id):
        [view] = [v for v in scanners.forecast_view() if v['id'] == forecast_id]
        [mark] = view['marks']
        return mark

    def test_explicit_rows_do_not_reselect_and_an_empty_copy_does_not_fall_back(self):
        from lab.predmarkets import forecast_feed
        selected = [{'id': 'f-selected', 'market': 'KXTEST-1', 'probability': 0.4}]
        with patch.object(forecast_feed, 'rows', side_effect=AssertionError('must use selected copy')):
            self.assertEqual(scanners.forecast_view(rows=selected),
                             [selected[0] | {'marks': [], 'outcome': None, 'news': []}])
            self.assertEqual(scanners.forecast_view(rows=[]), [])
        self.assertEqual(selected, [{'id': 'f-selected', 'market': 'KXTEST-1', 'probability': 0.4}])

    def test_fresh_versioned_mark_is_ok(self):
        self._insert('f-ok', scanners._iso(scanners._now()), method='research routine (lab/forecasts/forecasts.json)', benchmark_p=0.6)
        mark = self._status('f-ok')
        self.assertEqual(mark['meta']['status'], 'ok')
        self.assertIsNone(mark['meta']['status_reason'])
        self.assertEqual(mark['observed_at'], mark['at'])  # observation time, not authorship time

    def test_old_versioned_mark_is_stale(self):
        self._insert('f-stale', '2020-01-01T00:00:00Z', method='research routine (lab/forecasts/forecasts.json)', benchmark_p=0.6)
        self.assertEqual(self._status('f-stale')['meta']['status'], 'stale')

    def test_versioned_mark_with_no_benchmark_is_missing(self):
        self._insert('f-missing', scanners._iso(scanners._now()), method='research routine (lab/forecasts/forecasts.json)', benchmark_p=None)
        self.assertEqual(self._status('f-missing')['meta']['status'], 'missing')

    def test_one_sided_mark_is_missing_with_reason(self):
        # A mark written after the fix on a one-sided book: no mid, so no benchmark and never 'ok'.
        self._insert('f-one-sided', scanners._iso(scanners._now()), method='research routine (lab/forecasts/forecasts.json)',
                     benchmark_p=None, bid=0.0, ask=0.65)
        mark = self._status('f-one-sided')
        self.assertEqual(mark['meta']['status'], 'missing')
        self.assertIn('no two-sided quote', mark['meta']['status_reason'])
        self.assertIsNone(mark['benchmark'])

    def test_pre_fix_last_trade_benchmark_is_missing_not_ok(self):
        # A #198-era mark: one-sided book, benchmark_p stored from the last trade. Fresh and versioned, but its
        # benchmark is not a mid, so it is served as 'missing' with the fallback named, never 'ok'.
        self._insert('f-198', scanners._iso(scanners._now()), method='desk analyst (lab/analyst.py)',
                     benchmark_p=0.6, bid=0.0, ask=0.0)
        mark = self._status('f-198')
        self.assertEqual(mark['meta']['status'], 'missing')
        self.assertIn('last-trade fallback', mark['meta']['status_reason'])
        self.assertIsNone(mark['benchmark'])

    def test_unversioned_mark_is_legacy_never_ok(self):
        # A mark from before SYNC-20260926-C21 has no method: unknown provenance must never be served as 'ok',
        # however fresh it is.
        self._insert('f-legacy', scanners._iso(scanners._now()), method=None, benchmark_p=None)
        mark = self._status('f-legacy')
        self.assertEqual(mark['meta']['status'], 'legacy')
        self.assertEqual(mark['method'], 'legacy/unversioned')



class ClearStop(unittest.TestCase):
    """#34: the owner's audited CLI clear of one latched scanner stop. Exact gate, non-empty reason, never on staging;
    a refusal changes nothing and writes no audit row."""

    REASON = 'owner reviewed KXWTI: rule no longer fires'

    def setUp(self):
        import os
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        env = {k: v for k, v in os.environ.items() if k != 'STAGING'}
        self.patches = [patch.object(scanners, 'DB', self.dir / 'scanners.sqlite'),
                        patch.object(scanners.activity, 'LOG', self.dir / 'activity.jsonl'),
                        patch.dict('os.environ', env, clear=True)]
        for p in self.patches:
            p.start()
        con = scanners._db()
        con.executemany('INSERT INTO stops VALUES(?,?,?)', [
            ('asset_fair:KXWTI', '2026-09-26T14:00:00+00:00', 'early stop: mean -0.0760 per contract after 20 settled events'),
            ('asset_fair:KXGOLDW', '2026-09-27T15:00:00+00:00', 'early stop: mean -0.0100 per contract after 21 settled events')])
        con.commit()
        con.close()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def run_cli(self, *argv):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = scanners.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def audit(self):
        log = scanners.activity.LOG
        return [json.loads(ln) for ln in log.read_text().splitlines()] if log.exists() else []

    def db_audit(self):
        """The authoritative audit rows (``stop_clears`` in scanners.sqlite); none before the first clear."""
        import sqlite3
        con = sqlite3.connect(scanners.DB)
        try:
            return [dict(zip(('id', 'gate', 'reason', 'who', 'latched_at'), r)) for r in
                    con.execute('SELECT id, gate, reason, who, latched_at FROM stop_clears ORDER BY id')]
        except sqlite3.OperationalError as e:
            self.assertIn('no such table', str(e))
            return []
        finally:
            con.close()

    def stops(self):
        import sqlite3
        con = sqlite3.connect(scanners.DB)
        try:
            return {g: (at, r) for g, at, r in con.execute('SELECT gate, at, reason FROM stops')}
        finally:
            con.close()

    def assert_unchanged(self):
        self.assertEqual(scanners.latched_stops(), {'asset_fair:KXWTI', 'asset_fair:KXGOLDW'})
        self.assertEqual(self.audit(), [])
        self.assertEqual(self.db_audit(), [])

    def test_clears_exactly_one_gate_with_an_audit_row(self):
        code, out, err = self.run_cli('clear-stop', 'asset_fair:KXWTI', '--reason', self.REASON)
        self.assertEqual(code, 0, err)
        self.assertEqual(scanners.latched_stops(), {'asset_fair:KXGOLDW'})  # the other latch stays
        shown = json.loads(out)  # before/after state printed
        self.assertEqual([r['gate'] for r in shown['before']], ['asset_fair:KXGOLDW', 'asset_fair:KXWTI'])
        self.assertEqual([r['gate'] for r in shown['after']], ['asset_fair:KXGOLDW'])
        self.assertEqual(shown['cleared']['at'], '2026-09-26T14:00:00+00:00')
        self.assertIn('latches it again', err)
        [audit] = self.db_audit()  # the authoritative row, committed with the delete
        self.assertEqual(audit, {'id': 1, 'gate': 'asset_fair:KXWTI', 'reason': self.REASON, 'who': 'owner-cli',
                                 'latched_at': '2026-09-26T14:00:00+00:00'})
        self.assertEqual(shown['audit']['id'], 1)
        [row] = self.audit()  # its activity-log mirror
        self.assertEqual(row['kind'], 'stop_cleared')
        self.assertEqual({k: row['data'][k] for k in ('audit_id', 'gate', 'reason', 'who', 'latched_at')},
                         {'audit_id': 1, 'gate': 'asset_fair:KXWTI', 'reason': self.REASON, 'who': 'owner-cli',
                          'latched_at': '2026-09-26T14:00:00+00:00'})
        self.assertIn('after 20 settled events', row['data']['latched_reason'])

    def test_unknown_or_inexact_gate_is_refused_with_no_change(self):
        for gate in ('asset_fair:KXBTC', 'asset_fair:kxwti', 'asset_fair:KXWT', 'asset_fair', ' asset_fair:KXWTI', '%'):
            code, out, err = self.run_cli('clear-stop', gate, '--reason', self.REASON)
            self.assertEqual((code, out), (2, ''), gate)
            self.assertIn('unknown gate', err)
        self.assert_unchanged()

    def test_missing_or_blank_reason_is_refused(self):
        for extra in ((), ('--reason', ''), ('--reason', '   ')):
            code, out, err = self.run_cli('clear-stop', 'asset_fair:KXWTI', *extra)
            self.assertEqual((code, out), (2, ''), extra)
            self.assertIn('--reason is required', err)
        self.assert_unchanged()

    def test_staging_is_refused(self):
        with patch.dict('os.environ', {'STAGING': '1'}):
            code, out, err = self.run_cli('clear-stop', 'asset_fair:KXWTI', '--reason', self.REASON)
        self.assertEqual((code, out), (2, ''))
        self.assertIn('STAGING=1', err)
        self.assert_unchanged()

    def test_a_missing_database_is_refused_not_created(self):
        missing = self.dir / 'elsewhere' / 'scanners.sqlite'
        with patch.object(scanners, 'DB', missing):
            code, out, err = self.run_cli('clear-stop', 'asset_fair:KXWTI', '--reason', self.REASON)
        self.assertEqual((code, out), (2, ''))
        self.assertIn('LAB_LIVE_DIR', err)
        self.assertFalse(missing.exists())
        self.assert_unchanged()

    def test_a_failed_database_audit_leaves_the_stop_latched(self):
        """The audit row and the delete are one transaction: an audit insert that fails rolls the delete back."""
        import sqlite3
        con = sqlite3.connect(scanners.DB)
        con.execute(scanners.STOP_CLEARS_DDL)
        con.execute("CREATE TRIGGER no_audit BEFORE INSERT ON stop_clears BEGIN SELECT RAISE(ABORT, 'audit refused'); END")
        con.commit()
        con.close()
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'audit refused'):
            scanners.clear_stop('asset_fair:KXWTI', self.REASON)
        self.assert_unchanged()

    def test_a_failed_commit_leaves_the_stop_latched_and_claims_nothing(self):
        """RISK BLOCK at 02dd160: the activity event was appended before the commit, so a failed commit left the stop
        latched while the activity log said it was cleared."""
        import sqlite3
        real = sqlite3.connect

        class CommitFails(sqlite3.Connection):
            def commit(self):
                raise sqlite3.OperationalError('disk I/O error')

        with patch.object(scanners.sqlite3, 'connect', lambda *a, **k: real(*a, factory=CommitFails, **k)):
            with self.assertRaisesRegex(sqlite3.OperationalError, 'disk I/O error'):
                scanners.clear_stop('asset_fair:KXWTI', self.REASON)
        self.assertEqual([e['kind'] for e in self.audit()], [], 'a stop_cleared event for a clear that did not commit')
        self.assert_unchanged()

    def test_a_latch_replaced_after_the_read_is_never_deleted_as_the_old_one(self):
        """RISK BLOCK at 02dd160: another process clears and re-latches the gate right after the snapshot. The clear must
        not delete that newer latch while auditing the old one; it holds the write lock from before its read, so the
        replacement waits and the clear deletes and audits exactly the latch it read."""
        import sqlite3
        newer = ('2026-10-06T09:00:00+00:00', 'early stop: mean -0.0800 per contract after 22 settled events')
        real_rows, replaced = scanners._stop_rows, []

        def snapshot_then_replace(con):
            rows = real_rows(con)
            if not replaced:  # once, between the snapshot and the delete
                other = sqlite3.connect(scanners.DB, timeout=0)
                try:
                    other.execute('DELETE FROM stops WHERE gate=?', ('asset_fair:KXWTI',))
                    other.execute('INSERT INTO stops VALUES(?,?,?)', ('asset_fair:KXWTI', *newer))
                    other.commit()
                    replaced.append('committed')
                except sqlite3.OperationalError as e:
                    replaced.append(str(e))
                finally:
                    other.close()
            return rows

        with patch.object(scanners, '_stop_rows', snapshot_then_replace):
            out = scanners.clear_stop('asset_fair:KXWTI', self.REASON)
        if replaced == ['committed']:
            self.assertIn('asset_fair:KXWTI', self.stops(), 'the newer latch was deleted while the old one was audited')
        self.assertEqual(replaced, ['database is locked'])  # the replacement could not slip in
        self.assertNotIn('asset_fair:KXWTI', self.stops())
        self.assertEqual(out['cleared']['at'], '2026-09-26T14:00:00+00:00')
        self.assertEqual([a['latched_at'] for a in self.db_audit()], ['2026-09-26T14:00:00+00:00'])
        self.assertEqual([e['data']['latched_at'] for e in self.audit()], ['2026-09-26T14:00:00+00:00'])

    def test_a_snapshot_that_no_longer_matches_the_row_is_refused(self):
        """The delete names the exact latch read (gate, latched time, reason): a mismatch changes nothing."""
        real_rows = scanners._stop_rows

        def stale(con):
            return [{**r, 'at': '2026-09-20T00:00:00+00:00'} if r['gate'] == 'asset_fair:KXWTI' else r
                    for r in real_rows(con)]

        with patch.object(scanners, '_stop_rows', stale):
            with self.assertRaisesRegex(ValueError, 'not the latch that was read'):
                scanners.clear_stop('asset_fair:KXWTI', self.REASON)
        self.assert_unchanged()

    def test_a_failed_activity_mirror_after_commit_is_reported_not_hidden(self):
        """The clear committed with its audit row; the activity append failed afterwards. The CLI says exactly that and
        exits 1: the stop is cleared, audited in the database, and absent from the activity feed."""
        with patch.object(scanners.activity, 'log', side_effect=OSError('disk full')):
            code, out, err = self.run_cli('clear-stop', 'asset_fair:KXWTI', '--reason', self.REASON)
        self.assertEqual(code, 1, err)
        self.assertEqual(scanners.latched_stops(), {'asset_fair:KXGOLDW'})
        self.assertEqual([a['gate'] for a in self.db_audit()], ['asset_fair:KXWTI'])
        self.assertEqual(self.audit(), [])
        shown = json.loads(out)
        self.assertEqual((shown['activity'], shown['activity_error']), (None, 'OSError: disk full'))
        self.assertIn('audited in', err)
        self.assertIn('activity-log mirror failed (OSError: disk full)', err)

    def test_the_module_entry_point_clears_on_the_live_directory(self):
        import os
        import subprocess
        import sys
        root = Path(scanners.__file__).resolve().parents[2]
        env = {**os.environ, 'LAB_LIVE_DIR': str(self.dir)}
        r = subprocess.run([sys.executable, '-m', 'lab.scanners.engine', 'clear-stop', 'asset_fair:KXGOLDW', '--reason', 'owner'],
                           cwd=root, env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        self.assertEqual(scanners.latched_stops(), {'asset_fair:KXWTI'})
        self.assertEqual([(e['kind'], e['data']['gate']) for e in self.audit()], [('stop_cleared', 'asset_fair:KXGOLDW')])

    def test_nothing_in_the_service_calls_it(self):
        """No route, no scheduler job, no other module: only the owner's CLI clears a stop."""
        root = Path(scanners.__file__).resolve().parents[2]
        callers = [str(f.relative_to(root)) for d in ('lab', 'terminal', 'ops') for f in (root / d).rglob('*.py')
                   if f != root / 'lab' / 'scanners' / 'engine.py' and ('clear_stop' in f.read_text(errors='replace')
                                                   or 'clear-stop' in f.read_text(errors='replace'))]
        self.assertEqual(callers, [])
        src = Path(scanners.__file__).read_text()
        self.assertEqual(src.count('clear_stop('), 2)  # its definition and main()


class ResolveMemoizationTest(unittest.TestCase):
    def test_resolve_memoizes_market_result_across_signals_and_calibration(self):
        import sqlite3
        con = sqlite3.connect(':memory:')
        con.row_factory = sqlite3.Row
        scanners._init_schema(con)
        past = '2026-01-01T00:00:00+00:00'
        con.execute("INSERT INTO signals(id,scanner,created_at,market,close_at,side,price,fee,model_p,market_p,edge) "
                    "VALUES ('s1','crypto_fair',?,'KXBTC-26JAN',?,'yes',0.4,0.01,0.5,0.4,0.09)", (past, past))
        con.execute("INSERT INTO signals(id,scanner,created_at,market,close_at,side,price,fee,model_p,market_p,edge) "
                    "VALUES ('s2','ai_forecast',?,'KXBTC-26JAN',?,'no',0.6,0.01,0.3,0.4,0.09)", (past, past))
        con.execute("INSERT INTO calibration(ticker,window,created_at,close_at,model_p,market_p) "
                    "VALUES ('KXBTC-26JAN','1h',?,?,0.5,0.4)", (past, past))
        calls = []
        def fake_result(ticker):
            calls.append(ticker)
            return 1.0
        with patch.object(scanners, '_market_result', side_effect=fake_result), \
             patch.object(scanners, 'load_forecasts', return_value=[]):
            done = scanners.resolve(con)
        self.assertEqual(done, 2)
        self.assertEqual(calls, ['KXBTC-26JAN'])


if __name__ == '__main__':
    unittest.main()

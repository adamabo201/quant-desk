"""v2 trader room payloads (lab.desk.book, lab.desk.alphas): per-venue accounts, the equity history behind /api/equity?venue=,
book.exposure, alphas[] and the leaderboard's venues/family/stage. No network: venue reads are fakes."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from lab.desk import alphas, book
from lab.venues import Instrument, Position

NOW = datetime(2026, 9, 26, 12, 0, tzinfo=timezone.utc)
MIDNIGHT = datetime(2026, 9, 26, 0, 0, tzinfo=timezone.utc)
HEDGE_ENV = {'KALSHI_HEDGE': '1', 'KALSHI_PERPS_TRADE': '0', 'PERPS_VENUE': 'okx'}


def ts(t: datetime) -> int:
    return int(t.timestamp())


class HistoryCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.patch = patch.object(book, 'HISTORY_DIR', Path(self.dir.name) / 'venue_equity')
        self.patch.start()
        self.env = patch.dict(os.environ, HEDGE_ENV)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.patch.stop()
        self.dir.cleanup()


class EquityHistoryTests(HistoryCase):
    def test_a_point_is_recorded_at_most_every_step_and_a_reoffered_value_never_twice(self):
        self.assertTrue(book.record_history('okx', MIDNIGHT, 5000.0, NOW))
        self.assertFalse(book.record_history('okx', MIDNIGHT + timedelta(seconds=60), 5001.0, NOW))  # inside the step
        self.assertFalse(book.record_history('okx', MIDNIGHT, 5000.0, NOW))  # the hedge job's kept value after a failed run
        self.assertFalse(book.record_history('okx', MIDNIGHT + timedelta(hours=1), None, NOW))  # no value, no point
        self.assertTrue(book.record_history('okx', MIDNIGHT + timedelta(seconds=book.HISTORY_STEP), 5002.0, NOW))
        self.assertEqual(book.history('okx'), [[ts(MIDNIGHT), 5000.0], [ts(MIDNIGHT) + book.HISTORY_STEP, 5002.0]])

    def test_old_points_are_trimmed(self):
        old = NOW - timedelta(days=book.HISTORY_DAYS + 2)
        book.record_history('kalshi', old, 900.0, NOW)
        book.record_history('kalshi', NOW, 910.0, NOW)
        self.assertEqual(book.history('kalshi'), [[ts(NOW), 910.0]])

    def test_the_day_base_is_the_last_point_before_midnight_unless_too_old(self):
        points = [[ts(MIDNIGHT) - 7200, 4990.0], [ts(MIDNIGHT) - 120, 5000.0], [ts(MIDNIGHT) + 300, 5003.0]]
        self.assertEqual(book.day_base(points, NOW), {'at': '2026-09-25T23:58:00+00:00', 'value': 5000.0})
        self.assertIsNone(book.day_base(points[:1], NOW))  # two hours before midnight: too old to measure today from
        self.assertIsNone(book.day_base(points[2:], NOW))  # nothing before midnight

    def test_equity_view_has_the_alpaca_shape_and_measures_today_from_the_base(self):
        for t, v in ((MIDNIGHT - timedelta(minutes=2), 5000.0), (MIDNIGHT + timedelta(hours=6), 5010.0), (NOW, 5012.5)):
            book.record_history('okx', t, v, NOW)
        body = book.equity_view('okx', '1D', NOW)
        self.assertEqual((body['venue'], body['series'], body['period'], body['timeframe']), ('okx', 'equity', '1D', '5Min'))
        self.assertEqual(body['base_value'], 5000.0)
        self.assertEqual(body['points'][0], [ts(MIDNIGHT) - 120, 5000.0])  # the chart starts at the base
        self.assertEqual(body['day_change'], 12.5)
        week = book.equity_view('okx', '1W', NOW)
        self.assertEqual((week['base_value'], len(week['points'])), (5000.0, 3))
        empty = book.equity_view('bybit', '1D', NOW)
        self.assertEqual((empty['points'], empty['base_value'], empty['day_change']), ([], None, None))
        self.assertEqual(book.equity_view('binance', '1D', NOW)['series'], 'baseline_pl')
        self.assertEqual(book.equity_view('kalshi', '1D', NOW)['series'], 'equity')  # cash + positions (was 'balance', cash)
        with self.assertRaises(ValueError):
            book.equity_view('ftx', '1D', NOW)
        with self.assertRaises(ValueError):
            book.equity_view('okx', '5Y', NOW)


class FakePerps:
    """A DemoPerps stand-in: USDT account, instruments with contract sizes, positions in contracts."""

    def __init__(self, positions=(), equity=5012.37, fail=None):
        self._positions, self._equity, self.fail = list(positions), equity, fail

    def account(self):
        if self.fail:
            raise self.fail
        return {'equity': self._equity, 'total_equity': 103_000.0}

    def instruments(self):
        return {'BTC-USD': Instrument('okx', 'BTC/USDT:USDT', 'perp', contract_size=0.01, settle='USDT'),
                'ETH-USD': Instrument('okx', 'ETH/USDT:USDT', 'perp', contract_size=0.1, settle='USDT')}

    def positions(self):
        return self._positions


class FakeBinance:
    def equity_vs_baseline(self):
        return 8.24

    def positions(self):
        return [Position('ETH/USDT', 0.05, 'spot', market_value=134.5, raw={'currency': 'ETH', 'qty': 0.05, 'last': 2690.0})]


class VenueReadTests(HistoryCase):
    def test_a_perps_read_gives_usdt_equity_and_positions_in_coins(self):
        short = Position('BTC/USDT:USDT', -0.5, 'perp', avg_price=84712.0, market_value=423.0, unrealized_pnl=0.27,
                         raw={'instId': 'BTC-USDT-SWAP', 'markPx': '84600'})
        snap = book.read_perps('okx', FakePerps([short]))
        self.assertEqual((snap['equity'], snap['open_pl'], snap['baseline_pl']), (5012.37, 0.27, None))
        row = snap['positions'][0]
        self.assertEqual((row['symbol'], row['coin'], row['side'], row['qty'], row['avg'], row['mark']),
                         ('BTC-USDT-SWAP', 'BTC', 'short', 0.005, 84712.0, 84600.0))
        self.assertAlmostEqual(row['value'], -423.0)  # signed: a short is negative exposure

    def test_binance_testnet_has_no_equity_only_pl_since_the_baseline(self):
        snap = book.read_binance(FakeBinance())
        self.assertEqual((snap['equity'], snap['baseline_pl'], snap['open_pl']), (None, 8.24, None))
        self.assertEqual(snap['positions'][0] | {}, {'symbol': 'ETH/USDT', 'coin': 'ETH', 'kind': 'spot', 'side': 'long', 'qty': 0.05,
                                                    'avg': None, 'mark': 2690.0, 'value': 134.5, 'pnl': None})

    def test_missing_binance_baseline_propagates_as_error_without_history_or_figures(self):
        from lab.venues.ccxt_venue import CcxtVenue
        state_dir = Path(self.dir.name) / 'baselines'
        ex = SimpleNamespace(fetch_balance=lambda: self.fail('missing baseline fetched account balances'))
        venue = CcxtVenue('binance', exchange=ex, cache_dir=Path(self.dir.name) / 'cache', baseline_dir=state_dir)
        last_ok = '2026-09-26T11:59:00+00:00'
        prev = {'accounts': {'binance_testnet': {'env': 'testnet', 'at': last_ok, 'keys': True,
                                                'error': None, 'baseline_pl': 8.0, 'positions': []}}}
        readers = {'binance_testnet': lambda: book.read_binance(venue)}
        failed = book.job(prev, None, None, NOW, readers)
        again = book.job(failed, None, None, NOW + timedelta(minutes=1), readers)
        for result in (failed, again):
            snapshots = book.snapshots({'value': result}, None)
            view = book.account_views(snapshots, result['bases'], None, {})['binance_testnet']
            self.assertEqual(set(view), {'env', 'keys', 'error', 'failed_at', 'last_ok_at'})
            self.assertIn('BaselineError: baseline missing', view['error'])
            self.assertIn('--register-baseline', view['error'])
            self.assertEqual(view['last_ok_at'], last_ok)
            # reference-only (book.REFERENCE_ONLY): no Binance leg is ever netted, so its failure is on the account
            # view above and never in book.missing
            self.assertNotIn('binance', book.book_view([], None, None, None, snapshots, None)['missing'])
        self.assertEqual(book.history('binance'), [])
        self.assertFalse(state_dir.exists())

    def test_without_keys_nothing_is_read(self):
        with patch.dict(os.environ, {'BYBIT_DEMO_KEY': '', 'BYBIT_DEMO_SECRET': '', 'BINANCE_TESTNET_KEY': ''}), \
                patch.object(book, '_perps_client', side_effect=AssertionError('no client without keys')), \
                patch.object(book, '_binance_client', side_effect=AssertionError('no client without keys')):
            self.assertIs(book.read_perps('bybit'), book.NO_KEYS)
            self.assertIs(book.read_binance(), book.NO_KEYS)

    def test_errors_never_carry_a_query_string(self):
        err = RuntimeError('binance GET https://testnet.binance.vision/api/v3/account?timestamp=1&signature=abc123 -> 401\nbad')
        text = book.clean_error(err)
        self.assertNotIn('signature', text)
        self.assertNotIn('\n', text)
        self.assertTrue(text.startswith('RuntimeError: binance GET https://testnet.binance.vision/api/v3/account?…'))

    def test_the_job_skips_the_hedge_venue_and_records_every_account(self):
        calls = []
        readers = {'okx_demo': lambda: calls.append('okx') or {},
                   'bybit_demo': lambda: book.NO_KEYS,
                   'binance_testnet': lambda: book.read_binance(FakeBinance())}
        hedge = {'value': {'status': 'ok', 'venue': 'okx_demo', 'account': {'venue': 'okx_demo', 'at': NOW.isoformat(), 'equity': 5000.0}}}
        kalshi = {'value': {'at': NOW.isoformat(), 'balance': {'total_usd': 861.93, 'equity_usd': 880.61, 'confirmed': True}}, 'error': None}
        out = book.job(None, hedge, kalshi, NOW, readers)
        self.assertEqual(calls, [])  # OKX is the hedge job's venue: read there, not twice
        self.assertNotIn('okx_demo', out['accounts'])
        self.assertEqual(out['accounts']['bybit_demo'], book.no_keys_view('demo'))
        b = out['accounts']['binance_testnet']
        self.assertEqual((b['equity'], b['baseline_pl'], b['keys'], b['error'], b['at']), (None, 8.24, True, None, NOW.isoformat()))
        self.assertEqual(book.history('okx'), [[ts(NOW), 5000.0]])
        self.assertEqual(book.history('kalshi'), [[ts(NOW), 880.61]])  # the account's value, cash + positions
        self.assertEqual(book.history('binance'), [[ts(NOW), 8.24]])
        self.assertEqual(book.history('bybit'), [])

    def test_a_failed_or_slow_read_has_no_figures_and_keeps_the_last_good_time(self):
        prev = {'accounts': {'binance_testnet': {'env': 'testnet', 'at': '2026-09-26T11:59:00+00:00', 'keys': True, 'error': None,
                                                 'baseline_pl': 8.0, 'positions': []}}}

        def boom():
            raise TimeoutError('read timed out')
        out = book.job(prev, None, None, NOW, {'binance_testnet': boom, 'bybit_demo': lambda: time.sleep(1)}, deadline=0.2)
        b = out['accounts']['binance_testnet']
        self.assertEqual(b, {'env': 'testnet', 'keys': True, 'error': 'TimeoutError: read timed out', 'failed_at': NOW.isoformat(),
                             'last_ok_at': '2026-09-26T11:59:00+00:00'})
        self.assertEqual(out['accounts']['bybit_demo']['error'], 'no answer within 0.2s')
        again = book.job(out, None, None, NOW + timedelta(minutes=1), {'binance_testnet': boom})
        self.assertEqual(again['accounts']['binance_testnet']['last_ok_at'], '2026-09-26T11:59:00+00:00')  # still the last good one
        self.assertEqual(book.history('binance'), [])  # nothing recorded from a failed read

    def test_without_the_hedge_job_every_venue_is_read_here(self):
        with patch.dict(os.environ, {'KALSHI_HEDGE': '0'}):
            self.assertIsNone(book.hedge_key())
            out = book.job(None, None, None, NOW, {'okx_demo': lambda: book.read_perps('okx', FakePerps())})
        self.assertEqual(out['accounts']['okx_demo']['equity'], 5012.37)
        with patch.dict(os.environ, {'PERPS_VENUE': 'bybit'}):
            self.assertEqual(book.hedge_key(), 'bybit_demo')


HEDGE_ACCT = {'venue': 'okx_demo', 'env': 'demo', 'at': '2026-09-26T11:59:00+00:00', 'equity': 5000.14, 'total_equity': 103861.8,
              'positions': [{'venue': 'okx_demo', 'symbol': 'BTC/USDT:USDT', 'ticker': 'BTC-USDT-SWAP', 'coin': 'BTC', 'side': 'LONG',
                             'contracts': 0.35, 'contract_size': 0.01, 'coins': 0.0035, 'entry_price': 83919.9, 'mark': 84000.0,
                             'notional': 294.0, 'pnl': 0.16},
                            {'venue': 'okx_demo', 'symbol': 'ETH/USDT:USDT', 'ticker': 'ETH-USDT-SWAP', 'coin': 'ETH', 'side': 'SHORT',
                             'contracts': 0.5, 'contract_size': 0.1, 'coins': -0.05, 'entry_price': 2700.0, 'mark': 2690.0,
                             'notional': 134.5, 'pnl': 0.5}]}
SLEEVES = {'crypto-trend': {'tier': 'incubation', 'kind': 'crypto', 'capital': 10000.0, 'nav': 0.97, 'peak': 1.0,
                            'targets': {'BTC/USD': 5000.0, 'ETH/USD': 4000.0}, 'unit': 'usd'},
           'crypto-trend-basket': {'tier': 'incubation', 'kind': 'crypto', 'capital': 10000.0, 'nav': 1.0, 'peak': 1.0,
                                   'targets': {'BTC/USD': 1000.0, 'SOL/USD': 400.0}, 'unit': 'usd'},
           'etf-sma-trend': {'capital': 80000.0, 'nav': 1.0, 'peak': 1.0, 'targets': {'SPY': 17}, 'unit': 'shares'},
           'ai-ideas': {'tier': 'ai', 'capital': 5000.0, 'targets': {'MSFT': 3}, 'unit': 'shares'}}
# the mirror holds BTC for both crypto sleeves; ETH is short against a Kalshi bet only
HEDGE_RAW = {'status': 'ok', 'venue': 'okx_demo', 'exposure': {'ETH-USD': 0.05}, 'mirror': {'BTC-USD': 0.0035},
             'spots': {'BTC-USD': 84000.0, 'ETH-USD': 2690.0}, 'account': HEDGE_ACCT, 'trades': []}


class AccountViewTests(HistoryCase):
    def hedge_job(self, **kw):
        return {'value': HEDGE_RAW, 'at': '2026-09-26T11:59:00+00:00', 'error': None, **kw}

    def test_the_hedge_venue_comes_from_the_hedge_job_with_day_pl_and_owners(self):
        snaps = book.snapshots({'value': None}, self.hedge_job())
        views = book.account_views(snaps, {'okx': {'at': '2026-09-25T23:58:00+00:00', 'value': 4990.0}}, HEDGE_RAW, SLEEVES, now=NOW)
        okx = views['okx_demo']
        self.assertEqual((okx['env'], okx['at'], okx['equity'], okx['day_pl'], okx['open_pl'], okx['baseline_pl'], okx['error'], okx['keys']),
                         ('demo', HEDGE_ACCT['at'], 5000.14, 10.14, 0.66, None, None, True))
        btc, eth = okx['positions']
        self.assertEqual(set(btc), {'symbol', 'side', 'qty', 'avg', 'mark', 'value', 'pnl', 'alpha', 'owners'})
        self.assertEqual((btc['symbol'], btc['side'], btc['qty'], btc['value'], btc['alpha']), ('BTC-USDT-SWAP', 'long', 0.0035, 294.0, None))
        self.assertEqual(btc['owners'], ['crypto-trend', 'crypto-trend-basket'])  # the mirror perp is shared: owners, no single alpha
        self.assertEqual((eth['side'], eth['qty'], eth['value'], eth['alpha'], eth['owners']), ('short', 0.05, -134.5, 'kalshi-hedge', ['kalshi-hedge']))
        self.assertIsNone(views['binance_testnet'])  # before the venue job's first run
        self.assertIsNone(views['bybit_demo'])

    def test_no_base_no_day_pl(self):
        views = book.account_views(book.snapshots(None, self.hedge_job()), {}, HEDGE_RAW, SLEEVES)
        self.assertIsNone(views['okx_demo']['day_pl'])

    def test_a_failed_hedge_run_shows_the_error_and_no_figures(self):
        failed = self.hedge_job(error='RequestTimeout: okx GET /api/v5/account/balance?x=1', at='2026-09-26T12:00:00+00:00')
        okx = book.account_views(book.snapshots(None, failed), {}, HEDGE_RAW, SLEEVES)['okx_demo']
        self.assertEqual(okx, {'env': 'demo', 'keys': True, 'error': 'RequestTimeout: okx GET /api/v5/account/balance?…',
                               'failed_at': '2026-09-26T12:00:00+00:00', 'last_ok_at': HEDGE_ACCT['at']})
        skipped = {'value': {'status': 'skipped', 'venue': 'okx_demo', 'account': {'venue': 'okx_demo', 'error': 'USDT equity unavailable', 'positions': []}},
                   'at': '2026-09-26T12:00:00+00:00', 'error': None}
        book.record_history('okx', '2026-09-26T11:55:00+00:00', 5000.0, NOW)
        okx = book.account_views(book.snapshots(None, skipped), {}, HEDGE_RAW, SLEEVES)['okx_demo']
        self.assertEqual((okx['error'], okx['last_ok_at']), ('USDT equity unavailable', '2026-09-26T11:55:00+00:00'))
        self.assertNotIn('equity', okx)
        self.assertNotIn('positions', okx)

    def test_hedge_venue_without_keys_and_before_its_first_run(self):
        off = {'value': {'status': 'not_configured', 'venue': 'okx_demo', 'reason': 'OKX_DEMO_KEY not set'}, 'at': NOW.isoformat(), 'error': None}
        self.assertEqual(book.account_views(book.snapshots(None, off), {}, None, {})['okx_demo'], book.no_keys_view('demo'))
        self.assertIsNone(book.account_views(book.snapshots(None, {'value': None}), {}, None, {})['okx_demo'])

    def test_a_failed_venue_job_turns_its_reads_into_failures(self):
        job = {'value': {'accounts': {'binance_testnet': {'env': 'testnet', 'at': '2026-09-26T11:58:00+00:00', 'equity': None, 'baseline_pl': 8.0,
                                                          'open_pl': None, 'error': None, 'keys': True, 'positions': []},
                                      'bybit_demo': book.no_keys_view('demo')}},
               'error': 'OSError: disk full', 'at': NOW.isoformat()}
        views = book.account_views(book.snapshots(job, None), {}, None, {})
        self.assertEqual(views['binance_testnet'], {'env': 'testnet', 'keys': True, 'error': 'OSError: disk full', 'failed_at': NOW.isoformat(),
                                                    'last_ok_at': '2026-09-26T11:58:00+00:00'})
        self.assertEqual(views['bybit_demo'], book.no_keys_view('demo'))  # no keys stays no keys

    def test_binance_is_reference_only_its_baseline_change_is_seed_drift_not_a_day_pl(self):
        job = {'value': {'accounts': {'binance_testnet': {'env': 'testnet', 'at': NOW.isoformat(), 'equity': None, 'baseline_pl': 8.24,
                                                          'open_pl': None, 'error': None, 'keys': True, 'positions': []}}}}
        v = book.account_views(book.snapshots(job, None), {'binance': {'at': '2026-09-25T23:59:00+00:00', 'value': 6.92}}, None, {},
                               now=NOW)['binance_testnet']
        self.assertEqual((v['status'], v['equity'], v['baseline_pl'], v['day_pl']), ('reference_only', None, None, None))
        self.assertEqual(v['seed_drift'], {'usd': 8.24, 'coins': 0, 'note': book.SEED_DRIFT_NOTE})
        self.assertEqual(v['positions'], [])

    def test_day_pl_is_measured_only_from_todays_base(self):
        # QA repro (#61): the venue job kept a base from 4 days ago (it kept failing); day_pl was 1000.0 against it
        hv = {'status': 'ok', 'venue': 'okx_demo', 'account': {'venue': 'okx_demo', 'at': '2026-09-29T11:59:00+00:00', 'equity': 5000.0, 'positions': []}}
        snaps = book.snapshots(None, {'value': hv, 'at': '2026-09-29T11:59:00+00:00', 'error': None})
        views = book.account_views(snaps, {'okx': {'at': '2026-09-25T23:58:00+00:00', 'value': 4000.0}}, hv, {})
        self.assertIsNone(views['okx_demo']['day_pl'])
        self.assertEqual(views['okx_demo']['equity'], 5000.0)  # the account itself is still shown
        # just after midnight, before the venue job has run: its base is yesterday's, and the read is from before midnight
        yesterday = {'okx': {'at': '2026-09-25T23:58:00+00:00', 'value': 4990.0}}
        after = datetime(2026, 9, 27, 0, 0, 40, tzinfo=timezone.utc)
        self.assertIsNone(book.account_views(book.snapshots(None, self.hedge_job()), yesterday, HEDGE_RAW, SLEEVES, now=after)['okx_demo']['day_pl'])
        hv2 = {**HEDGE_RAW, 'account': {**HEDGE_ACCT, 'at': '2026-09-27T00:00:30+00:00'}}
        fresh = book.snapshots(None, {'value': hv2, 'at': '2026-09-27T00:00:30+00:00', 'error': None})
        self.assertIsNone(book.account_views(fresh, yesterday, hv2, SLEEVES, now=after)['okx_demo']['day_pl'])  # a new read, still yesterday's base
        today = {'okx': {'at': '2026-09-26T23:58:00+00:00', 'value': 4990.0}}
        self.assertEqual(book.account_views(fresh, today, hv2, SLEEVES, now=after)['okx_demo']['day_pl'], 10.14)
        self.assertIsNone(book.todays_base({'at': '2026-09-26T22:00:00+00:00', 'value': 1.0}, after.isoformat(), after))  # older than BASE_MAX_AGE
        self.assertIsNone(book.todays_base(None, after.isoformat(), after))

    def test_todays_base_under_clock_skew_and_bad_stamps(self):
        """QA (#61 re-review): day_pl's base is today's or nothing, whatever the read's stamp says."""
        after = datetime(2026, 9, 27, 1, 0, tzinfo=timezone.utc)
        today = {'at': '2026-09-26T23:58:00+00:00', 'value': 4990.0}
        tb = book.todays_base
        self.assertEqual(tb(today, '2026-09-27T00:30:00+00:00', after), 4990.0)
        # the read's clock ahead of now across midnight: the reference day is the read's, so yesterday's base is refused
        self.assertIsNone(tb({'at': '2026-09-25T23:58:00+00:00', 'value': 1.0}, '2026-09-27T00:00:10+00:00', datetime(2026, 9, 26, 23, 59, 55, tzinfo=timezone.utc)))
        self.assertIsNone(tb(today, '2026-09-29T00:00:10+00:00', after))  # a read stamped days ahead
        self.assertIsNone(tb(today, '2026-09-26T23:59:00+00:00', after))  # a kept read from before midnight
        for stamp in (None, '', 'not a time'):
            self.assertIsNone(tb(today, stamp, after), stamp)  # a read without a usable time
            self.assertIsNone(tb({'at': stamp, 'value': 1.0}, '2026-09-27T00:30:00+00:00', after), stamp)
        self.assertIsNone(tb({'at': '2026-09-27T00:10:00+00:00', 'value': 1.0}, '2026-09-27T00:30:00+00:00', after))  # recorded after midnight
        self.assertEqual(tb({'at': '2026-09-27T01:58:00+02:00', 'value': 7.0}, '2026-09-27T00:30:00+00:00', after), 7.0)  # 23:58 UTC
        for v in (None, float('nan'), True, 'x'):
            self.assertIsNone(tb({'at': today['at'], 'value': v}, '2026-09-27T00:30:00+00:00', after), v)
        midnight = datetime(2026, 9, 27, tzinfo=timezone.utc)
        rng = __import__('random').Random(61)
        for _ in range(20000):  # whatever it accepts is a base from the hour before the read's own UTC midnight
            base_at = midnight + timedelta(seconds=rng.randint(-3 * 86400, 3 * 86400))
            read = midnight + timedelta(seconds=rng.randint(-3 * 86400, 3 * 86400))
            if tb({'at': base_at.isoformat(), 'value': 1.0}, read.isoformat(), read + timedelta(seconds=rng.randint(-7200, 7200))) is not None:
                start = book.day_start(read)
                self.assertTrue(start - timedelta(seconds=book.BASE_MAX_AGE) <= base_at <= start <= read, (base_at, read))


class ExposureTests(HistoryCase):
    ALPACA = [{'symbol': 'BTCUSD', 'asset_class': 'crypto', 'market_value': 6000.0, 'unrealized_pl': 60.0, 'unrealized_intraday_pl': -12.0,
               'current_price': 84000.0, 'owners': ['crypto-trend', 'crypto-trend-basket']},
              {'symbol': 'SOLUSD', 'asset_class': 'crypto', 'market_value': 400.0, 'unrealized_pl': 4.0, 'unrealized_intraday_pl': 1.0,
               'current_price': 150.0, 'owners': ['crypto-trend-basket']},
              {'symbol': 'SPY', 'asset_class': 'us_equity', 'market_value': 13000.0, 'unrealized_pl': 10.0, 'unrealized_intraday_pl': 5.0,
               'current_price': 770.0, 'owners': ['etf-sma-trend']},
              {'symbol': 'MSFT', 'asset_class': 'us_equity', 'market_value': 1500.0, 'unrealized_pl': -1.0, 'unrealized_intraday_pl': 0.0,
               'current_price': 500.0, 'owners': ['ai-ideas']},
              {'symbol': 'XYZ', 'asset_class': 'us_equity', 'market_value': 100.0, 'unrealized_pl': 0.0, 'unrealized_intraday_pl': 0.0,
               'owners': ['unassigned']}]
    KALSHI = {'at': NOW.isoformat(), 'positions': [
        {'ticker': 'KXETHD-26SEP2617-T2699.99', 'side': 'NO', 'contracts': 10, 'value': 6.0, 'pnl': -0.4},
        {'ticker': 'KXPAYROLLS-26SEP-T100000', 'side': 'YES', 'contracts': 45, 'value': 2.7, 'pnl': -14.85}]}
    SOURCES = {'KXETHD-26SEP2617-T2699.99': 'crypto_fair', 'KXPAYROLLS-26SEP-T100000': 'cross_venue'}
    HEDGE = {'coins': [{'coin': 'BTC', 'bets': [], 'bet_coins': None, 'strategy_coins': 0.0035, 'perp_coins': 0.0035},
                       {'coin': 'ETH', 'bets': ['KXETHD-26SEP2617-T2699.99'], 'bet_coins': 0.05, 'strategy_coins': 0.0, 'perp_coins': -0.05}]}

    def items(self, kalshi=None):
        snaps = book.snapshots(None, {'value': HEDGE_RAW, 'at': NOW.isoformat(), 'error': None})
        return book.holdings(self.ALPACA, SLEEVES, self.KALSHI if kalshi is None else kalshi, self.SOURCES, snaps, HEDGE_RAW), snaps

    def test_a_shared_position_splits_by_targets_and_the_hedge_nets_out(self):
        items, snaps = self.items()
        view = book.book_view(items, self.HEDGE, HEDGE_RAW, self.ALPACA, snaps, self.KALSHI)
        rows = {e['underlying']: e for e in view['exposure']}
        self.assertEqual(view['missing'], [])
        btc = rows['BTC']
        # each leg names its instrument (critique round 3, rank 10): the position's symbol, the perp, the one bet
        self.assertEqual(btc['legs'], [{'venue': 'alpaca', 'alpha': 'crypto-trend', 'instrument': 'spot', 'usd': 5000.0, 'symbol': 'BTCUSD'},
                                       {'venue': 'alpaca', 'alpha': 'crypto-trend-basket', 'instrument': 'spot', 'usd': 1000.0, 'symbol': 'BTCUSD'},
                                       {'venue': 'okx', 'alpha': 'crypto-trend', 'instrument': 'perp', 'usd': 245.0, 'symbol': 'BTC-USDT-SWAP'},
                                       {'venue': 'okx', 'alpha': 'crypto-trend-basket', 'instrument': 'perp', 'usd': 49.0, 'symbol': 'BTC-USDT-SWAP'}])
        self.assertEqual(btc['net_usd'], 6294.0)
        eth = rows['ETH']  # Kalshi bets: +0.05 ETH of model delta; OKX: -0.05 ETH short. Nets to zero.
        self.assertEqual(eth['legs'], [{'venue': 'okx', 'alpha': 'kalshi-hedge', 'instrument': 'perp', 'usd': -134.5, 'symbol': 'ETH-USDT-SWAP'},
                                       {'venue': 'kalshi', 'alpha': 'crypto_fair', 'instrument': 'bets', 'usd': 134.5,
                                        'symbol': 'KXETHD-26SEP2617-T2699.99'}])
        self.assertEqual(eth['net_usd'], 0.0)
        self.assertEqual(rows['US equity']['legs'], [{'venue': 'alpaca', 'alpha': 'etf-sma-trend', 'instrument': 'shares', 'usd': 13000.0, 'symbol': 'SPY'},
                                                     {'venue': 'alpaca', 'alpha': 'ai-ideas', 'instrument': 'shares', 'usd': 1500.0, 'symbol': 'MSFT'},
                                                     {'venue': 'alpaca', 'alpha': None, 'instrument': 'shares', 'usd': 100.0, 'symbol': 'XYZ'}])
        self.assertEqual(rows['Events']['legs'], [{'venue': 'kalshi', 'alpha': 'cross_venue', 'instrument': 'bets', 'usd': 2.7,
                                                   'symbol': 'KXPAYROLLS-26SEP-T100000'}])
        self.assertEqual([e['underlying'] for e in view['exposure']][-2:], ['US equity', 'Events'])
        alpaca = sum(l['usd'] for e in view['exposure'] for l in e['legs'] if l['venue'] == 'alpaca')
        self.assertAlmostEqual(alpaca, sum(p['market_value'] for p in self.ALPACA))  # the split never loses a dollar

    def test_an_unknown_leg_makes_the_net_unknown(self):
        hedge = {'coins': [{'coin': 'ETH', 'bets': ['KXETHD-26SEP2617-T2699.99'], 'bet_coins': None, 'perp_coins': -0.05}]}  # exposure unknown
        items, snaps = self.items()
        eth = {e['underlying']: e for e in book.book_view(items, hedge, HEDGE_RAW, self.ALPACA, snaps, self.KALSHI)['exposure']}['ETH']
        self.assertIn({'venue': 'kalshi', 'alpha': 'crypto_fair', 'instrument': 'bets', 'usd': None, 'symbol': 'KXETHD-26SEP2617-T2699.99'},
                      eth['legs'])
        self.assertIsNone(eth['net_usd'])
        # before the hedge view has a row for the coin, the bets are not dropped: an unknown leg
        eth = {e['underlying']: e for e in book.book_view(items, {'coins': []}, HEDGE_RAW, self.ALPACA, snaps, self.KALSHI)['exposure']}['ETH']
        self.assertIsNone(eth['net_usd'])

    def test_an_unknown_hedge_row_never_lends_its_stale_delta(self):
        # #31: a row whose hedge state is unknown (a failed hedge or Kalshi read) counts the bets as an unknown leg
        hedge = {'state': 'unknown', 'coins': [{'coin': 'ETH', 'bets': ['KXETHD-26SEP2617-T2699.99'], 'bet_coins': 0.05, 'perp_coins': -0.05,
                                                'state': 'unknown'}]}
        items, snaps = self.items()
        eth = {e['underlying']: e for e in book.book_view(items, hedge, HEDGE_RAW, self.ALPACA, snaps, self.KALSHI)['exposure']}['ETH']
        self.assertIn({'venue': 'kalshi', 'alpha': 'crypto_fair', 'instrument': 'bets', 'usd': None, 'symbol': 'KXETHD-26SEP2617-T2699.99'},
                      eth['legs'])
        self.assertIsNone(eth['net_usd'])

    def test_a_failed_kalshi_read_is_reported_missing(self):
        items, snaps = self.items({'error': 'kalshi 500', 'at': NOW.isoformat()})
        view = book.book_view(items, {'coins': []}, HEDGE_RAW, self.ALPACA, snaps, {'error': 'kalshi 500'})
        self.assertEqual(view['missing'], ['kalshi'])
        self.assertNotIn('Events', {e['underlying'] for e in view['exposure']})

    def test_leftover_kalshi_perps_count_until_flat(self):
        hedge = {'coins': [{'coin': 'ETH', 'bets': [], 'bet_coins': None, 'perp_coins': -0.05 - 0.1, 'kalshi_perp_contracts': -100.0}]}
        items, snaps = self.items({'positions': []})
        eth = {e['underlying']: e for e in book.book_view(items, hedge, HEDGE_RAW, self.ALPACA, snaps, {})['exposure']}['ETH']
        self.assertIn({'venue': 'kalshi', 'alpha': 'kalshi-hedge', 'instrument': 'perp', 'usd': -269.0, 'symbol': None}, eth['legs'])

    def test_split_rules(self):
        self.assertEqual(book.split(10.0, ['a'], {}), [('a', 10.0)])
        self.assertEqual(book.split(10.0, ['a', 'b'], {'a': 3, 'b': 1}), [('a', 7.5), ('b', 2.5)])
        self.assertEqual(book.split(10.0, ['a', 'b'], {'a': 3}), [(None, 10.0)])  # an unknown target: unattributed, not halved
        self.assertEqual(book.split(10.0, ['a', 'b'], {'a': 2, 'b': -2}), [(None, 10.0)])  # nets to zero: cannot split
        self.assertEqual(book.split(10.0, ['unassigned'], {}), [(None, 10.0)])
        self.assertEqual(book.position_owners({'kind': 'spot', 'coin': 'ETH'}, 'binance', HEDGE_RAW, SLEEVES), [])  # not ours: no owner
        # mirror +2 SOL (the basket's) and a hedge of -1 SOL of bet delta: target 3 SOL, split 2:1 (#66: was unattributed)
        self.assertEqual(book.perp_owners('SOL', {'mirror': {'SOL-USD': 2.0}, 'exposure': {'SOL-USD': -1.0}}, SLEEVES),
                         [('crypto-trend-basket', 2 / 3), ('kalshi-hedge', 1 / 3)])
        self.assertEqual(book.perp_owners('SOL', {'mirror': {'SOL-USD': 2.0}}, {}), [(None, 1.0)])  # no sleeve to name
        self.assertEqual(book.perp_owners('DOGE', HEDGE_RAW, SLEEVES), [(None, 1.0)])  # neither holds it


# ETH is both mirrored (crypto-trend's +0.15 ETH) and hedged (-0.05 ETH against a Kalshi bet): OKX holds +0.10 ETH
HEDGE_BOTH_ACCT = {**HEDGE_ACCT, 'positions': [HEDGE_ACCT['positions'][0],
                                               {'venue': 'okx_demo', 'symbol': 'ETH/USDT:USDT', 'ticker': 'ETH-USDT-SWAP', 'coin': 'ETH', 'side': 'LONG',
                                                'contracts': 1.0, 'contract_size': 0.1, 'coins': 0.1, 'entry_price': 2680.0, 'mark': 2690.0,
                                                'notional': 269.0, 'pnl': 1.0}]}
HEDGE_BOTH = {**HEDGE_RAW, 'mirror': {'BTC-USD': 0.0035, 'ETH-USD': 0.15}, 'account': HEDGE_BOTH_ACCT}


class HedgeAndMirrorOwnerTests(HistoryCase):
    """#66: a perp that both hedges Kalshi bets and mirrors the sleeves belongs to all of them, never to no one."""

    def snaps(self, hv=HEDGE_BOTH):
        return book.snapshots(None, {'value': hv, 'at': NOW.isoformat(), 'error': None})

    def test_the_position_lists_the_mirror_sleeves_and_the_hedge(self):
        okx = book.account_views(self.snaps(), {}, HEDGE_BOTH, SLEEVES, now=NOW)['okx_demo']
        btc, eth = okx['positions']
        self.assertEqual((eth['alpha'], eth['owners']), (None, ['crypto-trend', 'kalshi-hedge']))  # was owners [] (ORPHAN)
        self.assertEqual(btc['owners'], ['crypto-trend', 'crypto-trend-basket'])  # a mirror-only perp is unchanged

    def test_exposure_legs_split_the_perp_and_the_hedge_nets_the_bets(self):
        snaps = self.snaps()
        items = book.holdings([], SLEEVES, ExposureTests.KALSHI, ExposureTests.SOURCES, snaps, HEDGE_BOTH)
        view = book.book_view(items, ExposureTests.HEDGE, HEDGE_BOTH, [], snaps, ExposureTests.KALSHI)
        eth = {e['underlying']: e for e in view['exposure']}['ETH']
        self.assertEqual(eth['legs'], [{'venue': 'okx', 'alpha': 'crypto-trend', 'instrument': 'perp', 'usd': 403.5, 'symbol': 'ETH-USDT-SWAP'},
                                       {'venue': 'okx', 'alpha': 'kalshi-hedge', 'instrument': 'perp', 'usd': -134.5, 'symbol': 'ETH-USDT-SWAP'},
                                       {'venue': 'kalshi', 'alpha': 'crypto_fair', 'instrument': 'bets', 'usd': 134.5,
                                        'symbol': 'KXETHD-26SEP2617-T2699.99'}])
        okx_eth = [i for i in items if i['venue'] == 'okx' and i['underlying'] == 'ETH']
        self.assertAlmostEqual(sum(i['usd'] for i in okx_eth), 269.0)  # the parts add up to the position
        self.assertAlmostEqual(sum(i['pnl'] for i in okx_eth), 1.0)
        self.assertEqual(eth['net_usd'], 403.5)  # the hedge cancels the bets; what is left is the mirror
        # every owner the account view lists has its own leg, and no leg belongs to an alpha the view does not list
        owners = book.account_views(snaps, {}, HEDGE_BOTH, SLEEVES, now=NOW)['okx_demo']['positions'][1]['owners']
        self.assertEqual(sorted(l['alpha'] for l in eth['legs'] if l['venue'] == 'okx'), sorted(owners))

    def test_the_alphas_carry_their_parts(self):
        snaps = self.snaps()
        items = book.holdings([], SLEEVES, ExposureTests.KALSHI, ExposureTests.SOURCES, snaps, HEDGE_BOTH)
        full = AlphaTests().full() | {'hedge_job': HEDGE_BOTH}
        out = {a['id']: a for a in alphas.build(full, items, {'coins': ExposureTests.HEDGE['coins']}, specs={}, rows=[], now=NOW)}
        # critic round 3, rank 10: perps are demo money, never in the paper exposure
        self.assertEqual((out['kalshi-hedge']['exposure_usd'], out['kalshi-hedge']['demo_usd'], out['kalshi-hedge']['positions_n']), (0.0, -134.5, 1))
        self.assertEqual((out['crypto-trend']['exposure_usd'], out['crypto-trend']['demo_usd']),
                         (0.0, round(245.0 + 403.5, 2)))  # its BTC mirror part plus its ETH part, both on the OKX demo

    def test_owners_whose_targets_nearly_offset_are_listed_with_no_split(self):
        hv = {**HEDGE_BOTH, 'mirror': {'BTC-USD': 0.0035, 'ETH-USD': 0.055}}  # +0.055 mirror against -0.05 hedge: net 0.005
        self.assertEqual(book.perp_owners('ETH', hv, SLEEVES), [('crypto-trend', None), ('kalshi-hedge', None)])
        snaps = self.snaps(hv)
        self.assertEqual(book.account_views(snaps, {}, hv, SLEEVES, now=NOW)['okx_demo']['positions'][1]['owners'], ['crypto-trend', 'kalshi-hedge'])
        items = book.holdings([], SLEEVES, {'positions': []}, {}, snaps, hv)
        eth = [i for i in items if i['venue'] == 'okx' and i['underlying'] == 'ETH']
        self.assertEqual([(i['alpha'], i['usd'], i['pnl']) for i in eth], [('crypto-trend', None, None), ('kalshi-hedge', None, None)])  # unknown, never a guess


class InstrumentTests(HistoryCase):
    """#66: every book.exposure leg names its instrument, so the UI can group legs by venue and instrument."""

    def test_every_leg_names_an_instrument(self):
        e = ExposureTests()
        items, snaps = e.items()
        hedge = {'coins': ExposureTests.HEDGE['coins'] + [{'coin': 'SOL', 'bets': [], 'bet_coins': None, 'perp_coins': -1.0,
                                                           'kalshi_perp_contracts': -10.0}]}
        view = book.book_view(items, hedge, HEDGE_RAW, ExposureTests.ALPACA, snaps, ExposureTests.KALSHI)
        legs = [l for row in view['exposure'] for l in row['legs']]
        self.assertTrue(legs)
        for leg in legs:
            self.assertIn(leg['instrument'], book.INSTRUMENTS, leg)
        self.assertEqual({(l['venue'], l['instrument']) for l in legs},
                         {('alpaca', 'spot'), ('alpaca', 'shares'), ('okx', 'perp'), ('kalshi', 'bets'), ('kalshi', 'perp')})

    def test_an_account_row_without_a_kind_takes_its_venues_instrument(self):
        snaps = {'okx_demo': {'env': 'demo', 'at': NOW.isoformat(), 'error': None, 'keys': True,
                              'positions': [{'symbol': 'BTC-USDT-SWAP', 'coin': 'BTC', 'value': 294.0, 'pnl': 0.16}]},
                 'binance_testnet': {'env': 'testnet', 'at': NOW.isoformat(), 'error': None, 'keys': True,
                                     'positions': [{'symbol': 'ETH', 'coin': 'ETH', 'value': 134.5, 'pnl': None}]}}
        items = book.holdings([], SLEEVES, None, {}, snaps, HEDGE_RAW)
        self.assertEqual([(i['venue'], i['alpha'], i['instrument']) for i in items],
                         [('okx', 'crypto-trend', 'perp'), ('okx', 'crypto-trend-basket', 'perp')])  # Binance: reference-only
        self.assertEqual(book.instrument(snaps['binance_testnet']['positions'][0], 'binance'), 'spot')
        legs = [l for row in book.exposure(items, [], HEDGE_RAW) for l in row['legs']]
        self.assertEqual({l['instrument'] for l in legs}, {'perp'})
        views = book.account_views(snaps, {}, HEDGE_RAW, SLEEVES, now=NOW)
        self.assertEqual(views['okx_demo']['positions'][0]['owners'], ['crypto-trend', 'crypto-trend-basket'])


BOARD = [
    {'experiment': 'crypto-trend', 'strategy': 'crypto_trend', 'verdict': 'INCUBATE', 'hypothesis': 'BTC/ETH momentum.', 'universe': ['BTC/USD', 'ETH/USD'],
     'holdout_sharpe': 0.9, 'holdout_t': 1.8, 'dev_dsr': 0.95, 'holdout_cagr': 0.2, 'live': True},
    {'experiment': 'etf-sma-trend', 'strategy': 'sma_trend', 'verdict': 'PASS', 'hypothesis': 'Faber.', 'universe': ['SPY'], 'holdout_sharpe': 0.7,
     'holdout_t': 2.1, 'dev_dsr': 0.97, 'holdout_cagr': 0.08, 'live': True},
    {'experiment': 'kalshi-crypto-vol-fair', 'strategy': 'crypto_fair', 'verdict': 'FAIL', 'hypothesis': 'Binary vol pricing.', 'holdout_t': -6.25},
    {'experiment': 'ibs-reversion', 'strategy': 'ibs_reversion', 'verdict': 'PASS', 'hypothesis': 'IBS.', 'universe': ['SPY', 'QQQ'], 'live': False},
    {'experiment': 'halloween', 'strategy': 'halloween', 'verdict': 'FAIL'},
    {'experiment': 'new-idea', 'verdict': 'NOT_RUN'},
    {'experiment': 'study-in-progress', 'strategy': 'mystery', 'verdict': 'NOT_RUN', 'trials': 4},
    {'experiment': 'developed', 'strategy': 'tsmom', 'verdict': 'DEVELOPED', 'trials': 12},
    {'experiment': 'broken', 'verdict': 'ERROR'},
]


class LeaderboardTests(unittest.TestCase):
    def test_stage_family_and_venues(self):
        out = alphas.annotate_leaderboard({'experiments': BOARD, 'total_trials': 3}, trading={'crypto-trend', 'etf-sma-trend'})
        by = {e['experiment']: e for e in out['experiments']}
        self.assertEqual({k: v['stage'] for k, v in by.items()},
                         {'crypto-trend': 'live', 'etf-sma-trend': 'live', 'kalshi-crypto-vol-fair': 'fail', 'ibs-reversion': 'pass', 'halloween': 'fail',
                          'new-idea': 'idea', 'study-in-progress': 'develop', 'developed': 'holdout', 'broken': None})
        self.assertEqual((by['crypto-trend']['family'], by['kalshi-crypto-vol-fair']['family'], by['halloween']['family']), ('trend', 'event', 'calendar'))
        self.assertIsNone(by['study-in-progress']['family'])  # an unknown strategy is null, never a guess
        self.assertEqual((by['crypto-trend']['venues'], by['kalshi-crypto-vol-fair']['venues'], by['new-idea']['venues']), (['alpaca'], ['kalshi'], None))
        self.assertEqual(out['total_trials'], 3)
        odd = alphas.annotate_leaderboard({'experiments': [{'experiment': 'x', 'verdict': 'NOT_RUN', 'trials': '3'}]}, trading=set())
        self.assertEqual(odd['experiments'][0]['stage'], 'develop')  # a string trial count does not break the page
        incubating = alphas.annotate_leaderboard({'experiments': BOARD[:1]}, trading=set())['experiments'][0]
        self.assertEqual(incubating['stage'], 'incubate')

    def test_leaderboard_rows_drop_the_curves_and_follow_the_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'leaderboard.json'
            path.write_text(json.dumps({'experiments': [{'experiment': 'a', 'equity': [['2024-01-02', 1.0]], 'benchmark_equity': [[1, 1.0]], 'verdict': 'PASS'}]}))
            self.assertEqual(alphas.leaderboard_rows(path), [{'experiment': 'a', 'verdict': 'PASS', 'holdout_curve': ((738887, 1.0),)}])
            path.write_text(json.dumps({'experiments': [{'experiment': 'b'}]}))
            os.utime(path, (time.time() + 5, time.time() + 5))
            self.assertEqual(alphas.leaderboard_rows(path), [{'experiment': 'b'}])
            self.assertEqual(alphas.leaderboard_rows(Path(d) / 'missing.json'), [])

    def test_venues_come_from_the_experiment_file(self):
        self.assertEqual(alphas.experiment_meta('perp-funding-carry')['venues'], ['binance', 'okx', 'bybit', 'hyperliquid'])
        self.assertEqual(alphas.experiment_meta('cross-venue-funding-spread')['venues'], ['binance', 'okx', 'bybit', 'hyperliquid'])
        self.assertIsNone(alphas.experiment_meta('crypto-trend-ls-perp')['venues'])  # perps research names no venue


PLAN = {'value': {'session': 'open', 'session_at': '2026-09-28T10:00:00-04:00',
                  'orders': [{'symbol': 'SPY', 'sleeves': [{'name': 'etf-sma-trend'}]}],
                  'sleeves': {'etf-sma-trend': {'weights': {'SPY': 0.2, 'TLT': 0.0},
                                                'explain': {'SPY': {'close': 770.0, 'distance_pct': 0.08}, 'TLT': {'close': 79.0, 'distance_pct': -0.03}}}},
                  'ai_ideas': {'budget': 5000.0, 'realized': -100.0, 'unrealized': -50.0, 'killed': False},
                  'crypto': {'session_at': '2026-09-27T00:10:00+00:00', 'orders': [],
                             'sleeves': {'crypto-trend': {'weights': {'BTC/USD': 0.5, 'ETH/USD': 0.0},
                                                          'explain': {'BTC/USD': {'close': 84000.0, 'momentum': 0.12}, 'ETH/USD': {'close': 2690.0, 'momentum': -0.02}}}}}}}
CARDS = {'crypto_fair': {'resolved': 570, 'events': 81, 'pending': 8, 'total_pnl': -6.02, 't_stat': -0.65, 'status': 'inconclusive', 'unit': 'USD per contract'},
         'ai_forecast': {'resolved': 0, 'events': 0, 'pending': 4, 'total_pnl': 0.0, 't_stat': None, 'status': 'incubating', 'unit': 'USD per contract'},
         'ai_forecast_curated': {'resolved': 0, 'events': 0, 'pending': 4, 'total_pnl': 0.0, 'status': 'incubating', 'gate': 'ai_forecast'},
         'cross_venue': {'resolved': 60, 'events': 55, 'pending': 1, 'total_pnl': -3.0, 't_stat': -1.4, 'status': 'failing', 'unit': 'USD per contract'},
         'event_consensus': {'resolved': 60, 'events': 52, 'pending': 0, 'total_pnl': 4.0, 't_stat': 2.3, 'status': 'promising', 'unit': 'USD per contract'},
         'asset_fair': {'resolved': 40, 'events': 10, 'pending': 2, 'total_pnl': -1.0, 't_stat': None, 'status': 'incubating', 'unit': 'USD per contract',
                        'by_series': {'KXWTI': {'events': 25, 'mean_pnl': -0.02, 'status': 'incubating'},
                                      'KXGOLDW': {'events': 25, 'mean_pnl': 0.01, 'status': 'incubating'}}},
         'news_drift': {'resolved': 31, 'events': 23, 'pending': 0, 'total_pnl': -0.08, 't_stat': -3.41, 'status': 'incubating', 'unit': 'return per $1 notional'},
         'calibration': {'chosen_window': '6h'}}


class AlphaTests(unittest.TestCase):
    def full(self):
        return {'accounts': {'sleeves': SLEEVES, 'ai_ideas': {'ideas': {'msft': {}}, 'realized_before': 0.0, 'closed': [
                    {'status': 'closed', 'pnl': 10.0, 'exited_at': '2026-09-20T15:00:00+00:00'},
                    {'status': 'not filled', 'pnl': 0.0}, {'status': 'closed', 'pnl': -4.0, 'exited_at': '2026-09-22T15:00:00+00:00'},
                    {'status': 'closed', 'pnl': 2.0, 'exited_at': '2026-09-21T15:00:00+00:00'}]}},
                'sleeve_history': {'crypto-trend': {'first': '2026-06-26T00:10:00+00:00', 'nav': [['2026-06-26T00:10:00+00:00', 1.0],
                                                                                                 ['2026-06-27T00:10:00+00:00', 1.01],
                                                                                                 ['2026-06-28T00:10:00+00:00', 0.99],
                                                                                                 ['2026-06-29T00:10:00+00:00', 0.97]], 'tier': 'incubation'},
                                   'etf-sma-trend': {'first': '2026-09-25T13:00:00+00:00', 'nav': [['2026-09-25T13:00:00+00:00', 1.0]], 'tier': 'promoted'},
                                   'old-sleeve': {'nav': [], 'killed': {'at': '2026-09-01T00:10:00+00:00', 'drawdown': -0.26}}},
                'plan': PLAN, 'scorecards': CARDS, 'scorecard_curves': {'crypto_fair': [['2026-09-20T10:00:00+00:00', 0.1], ['2026-09-26T05:00:00+00:00', -6.02]]},
                'hedge_job': HEDGE_RAW}

    def build(self, items=(), latched=()):
        specs = {'crypto-trend': {'tier': 'incubation', 'allocation': 0.1}, 'etf-sma-trend': {'tier': 'promoted', 'allocation': 0.56},
                 'etf-tsmom-ls': {'tier': 'promoted', 'allocation': 0.24}}
        hedge = {'coins': ExposureTests.HEDGE['coins']}
        return {a['id']: a for a in alphas.build(self.full(), list(items), hedge, specs=specs, rows=BOARD, latched=latched, now=NOW)}

    def test_every_alpha_has_the_contract_fields(self):
        fields = {'id', 'name', 'family', 'edge', 'hypothesis', 'venues', 'structure', 'state', 'allocation', 'cap', 'exposure_usd', 'positions_n', 'today_pl',
                  'open_pl', 'risk', 'forward', 'forward_fill', 'divergence', 'backtest', 'gate', 'next', 'experiment', 'leanings',
                  'gross_usd', 'demo_usd', 'demo_open_pl',  # critic round 3, rank 10: paper and demo money apart
                  'forward_benchmark',  # #775: recorded sleeve returns with same-date reference context (null when not served)
                  'drift',  # lab/research/drift.py: the daily check against the backtest's range (null when not served)
                  'short', 'vs_tbills',  # #2030: the one name table's short label; the drift record's T-bill excess
                  'vs_benchmark',  # #3612: the fill return beside the declared benchmark (null without a job summary)
                  'paused',  # #2360: the owner's pause (live.SLEEVE_PAUSES), null unless paused
                  'sleeve_state'}  # #3011: where the trader stands on it, from lab/desk/sleeves.py (unavailable without the list)
        out = self.build()
        for a in out.values():
            self.assertEqual(set(a), fields, a['id'])
            extra = ({'mean', 'events', 'signals', 'fills'} if a['id'] in alphas.SCANNERS else  # round 2, rank 13; round 3, rank 9
                     {'n_closed', 'n_open', 'open_pl', 'net', 'noun', 'usd', 'return_basis'} if a['id'] == alphas.AI_SLEEVE else set())  # the AI ideas' open mark and dollars
            self.assertEqual(set(a['forward']), {'n', 'pnl', 't', 'since', 'unit', 'series', 'basis', 'meta'} | extra, a['id'])
            self.assertEqual(set(a['backtest']), {'holdout_sharpe', 't', 'dsr', 'expected', 'range'})
            self.assertEqual(set(a['risk']), {'drawdown', 'kill', 'kill_level', 'kill_basis', 'used', 'as_of', 'live'})
            self.assertIn(a['risk']['kill_basis'], ('rule', 'none', 'unavailable'), a['id'])
            self.assertEqual(a['risk']['kill_basis'] == 'rule', isinstance(a['risk']['kill'], float), a['id'])  # #538 B2
            self.assertIn(a['state'], ('PASS', 'INCUBATE', 'AI', 'DEMO', 'SHADOW', 'OVERLAY', 'RESEARCH', 'FAILING'))
            self.assertLessEqual(len(a['edge'] or ''), 60)
        self.assertEqual(list(out)[:4], ['crypto-trend', 'etf-sma-trend', 'etf-tsmom-ls', 'crypto-trend-basket'])

    def test_sleeves(self):
        out = self.build()
        ct = out['crypto-trend']
        self.assertEqual((ct['state'], ct['family'], ct['allocation'], ct['experiment']), ('INCUBATE', 'trend', 0.1, 'crypto-trend'))
        self.assertEqual(ct['venues'], [{'id': 'alpaca', 'role': 'execute'}, {'id': 'okx', 'role': 'execute'}])  # the perps mirror carries it
        self.assertEqual(ct['risk'], {'drawdown': -0.03, 'kill': -0.25, 'kill_level': 0.75, 'kill_basis': 'rule', 'used': 0.12, 'as_of': None,  # no 'updated' served
                                      'live': None})  # no current Alpaca read: no estimate
        self.assertEqual(ct['gate'], [{'label': 'forward months', 'value': 3.0, 'need': 6, 'ok': False},
                                      {'label': 'drawdown vs kill', 'value': -0.03, 'need': -0.25, 'ok': True}])
        f = ct['forward']
        self.assertEqual((f['n'], f['pnl'], f['unit'], f['since'], f['series'][-1]), (4, -0.03, 'return', '2026-06-26T00:10:00+00:00', ['2026-06-29T00:10:00+00:00', -0.03]))
        self.assertIsNotNone(f['t'])
        self.assertEqual(ct['backtest']['expected'][0], ['2026-06-26T00:10:00+00:00', 0.0])
        self.assertGreater(ct['backtest']['expected'][-1][1], 0)  # holdout CAGR 20% compounded over the forward dates
        self.assertEqual(ct['next'], {'at': '2026-09-27T00:10:00+00:00', 'text': 'crypto session: 0 orders planned'})
        unknown = {'signal': None, 'planned_side': None, 'planned_qty': None, 'pending': None, 'pending_at': None,  # the plan serves no book
                   'held_side': 'long', 'held_unit': 'usd', 'held_basis': 'journal_unverified',  # the journal's target; no Alpaca read
                   'stopped': None,  # crypto-trend has an exit rule and no stop state is passed: unknown, never a false no
                   'stop_status': None, 'stop_fill': None,  # nor a stop fill: the ledger is not read here
                   'rebalance': None, 'next_rebalance': None, 'next_rebalance_note': "the plan's explain serves no rebalance date", 'band': 0.0}
        self.assertEqual(ct['leanings'], [{'asset': 'BTC/USD', 'momentum': 0.12, 'distance_pct': None, 'side': None, 'in': True, 'held_qty': 5000.0, **unknown},
                                          {'asset': 'ETH/USD', 'momentum': -0.02, 'distance_pct': None, 'side': None, 'in': False, 'held_qty': 4000.0,
                                           **unknown}])
        etf = out['etf-sma-trend']
        self.assertEqual((etf['state'], etf['risk'], etf['gate'], etf['forward']['t']),
                         ('PASS', {'drawdown': 0.0, 'kill': None, 'kill_level': None, 'kill_basis': 'unavailable', 'used': None, 'as_of': None, 'live': None}, [], None))  # a spec without its basis
        self.assertEqual(etf['next'], {'at': '2026-09-28T10:00:00-04:00', 'text': 'open session: 1 order planned'})
        self.assertEqual(out['etf-tsmom-ls']['forward']['n'], 0)  # passing, not traded yet: no forward record
        self.assertIsNone(out['etf-tsmom-ls']['experiment'])  # not in this leaderboard
        killed = out['old-sleeve']
        self.assertEqual((killed['state'], killed['allocation'], killed['risk']['drawdown']), ('FAILING', 0.0, -0.26))
        self.assertEqual(killed['next']['text'], 'killed 2026-09-01: stopped until revived by hand')

    def test_money_comes_from_the_positions_and_is_null_when_a_leg_has_no_day_pl(self):
        e = ExposureTests()
        items, _ = e.items()
        out = self.build(items)
        ct, basket, etf = out['crypto-trend'], out['crypto-trend-basket'], out['etf-sma-trend']
        # critic round 3, rank 10: the paper figures are Alpaca's alone; the OKX mirror leg is demo money, apart
        self.assertEqual((ct['exposure_usd'], ct['gross_usd'], ct['positions_n'], ct['open_pl'], ct['today_pl']), (5000.0, 5000.0, 2, 50.0, -10.0))
        self.assertEqual((ct['demo_usd'], ct['demo_open_pl']), (245.0, 0.13))
        self.assertEqual((etf['exposure_usd'], etf['positions_n'], etf['today_pl'], etf['open_pl']), (13000.0, 1, 5.0, 10.0))
        self.assertEqual((etf['demo_usd'], etf['demo_open_pl']), (0.0, 0.0))
        self.assertEqual(basket['positions_n'], 3)
        hedge = out['kalshi-hedge']
        self.assertEqual((hedge['state'], hedge['family'], hedge['structure'], hedge['exposure_usd'], hedge['demo_usd'], hedge['positions_n']),
                         ('OVERLAY', 'overlay', 'hedge', 0.0, -134.5, 1))
        self.assertEqual(hedge['venues'], [{'id': 'kalshi', 'role': 'reference'}, {'id': 'okx', 'role': 'execute'}])
        cf = out['crypto_fair']  # its Kalshi demo bet: demo money, no paper position
        self.assertEqual((cf['exposure_usd'], cf['positions_n'], cf['today_pl'], cf['open_pl'], cf['demo_usd'], cf['demo_open_pl']),
                         (0.0, 1, 0.0, 0.0, 6.0, -0.4))

    def test_the_hedge_overlay_is_unknown_after_a_failed_run_or_kalshi_read(self):
        # #31 follow-up: the last good run's trades never read as "N hedge orders this minute" after a failed run
        full = self.full() | {'hedge_job': {**HEDGE_RAW, 'trades': [{'ticker': 'ETH-USDT-SWAP', 'exposure_coins': 0.05, 'status': 'filled'}]}}
        specs = {'crypto-trend': {'tier': 'incubation', 'allocation': 0.1}}
        build = lambda hedge: {a['id']: a for a in alphas.build(full, [], hedge, specs=specs, rows=BOARD, now=NOW)}['kalshi-hedge']
        self.assertEqual(build({'coins': ExposureTests.HEDGE['coins']})['next']['text'], '1 coin with Kalshi bets; 1 hedge order this minute')
        failed = build({'status': 'error', 'venue': 'okx_demo', 'state': 'unknown', 'failed_source': 'hedge', 'failed_at': NOW.isoformat(), 'coins': []})
        self.assertEqual((failed['state'], failed['hedge_state'], failed['failed_at'], failed['next']),
                         ('OVERLAY', 'unknown', NOW.isoformat(), {'at': None, 'text': 'hedge state unknown: the hedge job failed'}))
        self.assertEqual(failed['venues'], [{'id': 'kalshi', 'role': 'reference'}, {'id': 'okx', 'role': 'execute'}])
        kalshi = build({'status': 'ok', 'venue': 'okx_demo', 'state': 'unknown', 'failed_source': 'kalshi', 'failed_at': NOW.isoformat(), 'coins': []})
        self.assertEqual((kalshi['hedge_state'], kalshi['next']['text']), ('unknown', 'hedge state unknown: the Kalshi read failed'))
        self.assertNotIn('hedge_state', build({'coins': []}))  # a good run has no unknown state

    def test_failed_mirror_does_not_claim_old_venue_or_erase_independent_holdings(self):
        items, _ = ExposureTests().items()
        failed = {'state': 'unknown', 'failed_source': 'hedge', 'failed_at': NOW.isoformat(), 'venue': 'okx_demo', 'coins': []}
        def build(hedge):
            return {a['id']: a for a in alphas.build(self.full(), items, hedge, specs={}, rows=BOARD, now=NOW)}
        good = build({'coins': []})
        bad = build(failed)
        ct = bad['crypto-trend']
        self.assertEqual(ct['venues'], [{'id': 'alpaca', 'role': 'execute'}])
        self.assertEqual((ct['mirror_state'], ct['mirror_failed_at']), ('unknown', NOW.isoformat()))
        self.assertIn('perps mirror unknown', ct['next']['text'])
        for key in ('state', 'positions_n', 'exposure_usd', 'open_pl', 'forward'):
            self.assertEqual(ct[key], good['crypto-trend'][key], key)
        self.assertNotIn('mirror_state', bad['etf-sma-trend'])
        kalshi = build({**failed, 'failed_source': 'kalshi'})['crypto-trend']
        self.assertEqual(kalshi['venues'], good['crypto-trend']['venues'])
        self.assertNotIn('mirror_state', kalshi)

    def test_ai_sleeve(self):
        ai = self.build()['ai-ideas']
        self.assertEqual((ai['state'], ai['family'], ai['allocation']), ('AI', 'ai', 0.05))
        self.assertEqual(ai['risk'], {'drawdown': -0.03, 'kill': -0.15, 'kill_level': None, 'kill_basis': 'rule', 'used': 0.2, 'as_of': None,  # (realised + unrealised) / budget,
                                      'live': None})  # the kill rule's own measure, from the plan: no model NAV to estimate from
        self.assertEqual(ai['gate'], [{'label': 'drawdown vs kill', 'value': -0.03, 'need': -0.15, 'ok': True}])
        f = ai['forward']
        self.assertEqual((f['n'], f['unit'], f['noun']), (3, 'return', 'closed ideas'))  # closed, fill-priced ideas only, counted as ideas
        self.assertEqual([v for _, v in f['series']], [0.002, 0.0024, 0.0016])  # the cumulative closed P&L over the 5,000 budget, in exit order
        self.assertEqual(f['usd'], {'gross': 8.0, 'costs': 0.0, 'realized': 8.0, 'open': 0.0, 'net': 8.0, 'budget': 5000.0})
        self.assertEqual(f['pnl'], 0.0016)  # net over budget

    def test_the_ai_ideas_drawdown_is_never_positive_and_the_dollars_add_up(self):
        """#3008: a profit is no drawdown (it read +0.0507 beside the other sleeves' negative ones); the return is net P&L over the
        budget and its dollars are one identity: gross - costs = realized, realized + open = net."""
        full = self.full()
        full['plan'] = {**PLAN, 'value': {**PLAN['value'], 'ai_ideas': {'budget': 4000.0, 'realized': 300.0, 'unrealized': 20.0, 'killed': False}}}
        full['accounts']['ai_ideas']['closed'] = [{'status': 'closed', 'pnl': 90.0, 'costs': 10.0, 'exited_at': '2026-09-20T15:00:00+00:00'},
                                                  {'status': 'closed', 'pnl': 30.0, 'costs': 2.5, 'exited_at': '2026-09-21T15:00:00+00:00'}]
        item = {'alpha': 'ai-ideas', 'venue': 'alpaca', 'symbol': 'MSFT', 'usd': 500.0, 'pnl': -20.0, 'day_pnl': 1.0}
        full['accounts']['ai_ideas']['ideas'] = {'msft': {'status': 'open', 'symbol': 'MSFT'}}
        ai = {a['id']: a for a in alphas.build(full, [item], {}, specs={}, rows=[], now=NOW)}['ai-ideas']
        self.assertEqual((ai['risk']['drawdown'], ai['risk']['used']), (0.0, 0.0))
        u = ai['forward']['usd']
        self.assertEqual((u['gross'], u['costs'], u['realized'], u['open'], u['net'], u['budget']), (132.5, 12.5, 120.0, -20.0, 100.0, 4000.0))
        self.assertAlmostEqual(u['gross'] - u['costs'], u['realized'])
        self.assertAlmostEqual(u['realized'] + u['open'], u['net'])
        self.assertEqual((ai['forward']['pnl'], ai['forward']['unit']), (0.025, 'return'))  # net / budget
        self.assertEqual(ai['forward']['series'][-1][1], 0.03)  # the closed ideas' cumulative P&L / budget
        self.assertEqual((ai['forward']['n'], ai['forward']['noun']), (2, 'closed ideas'))  # ideas, not sessions
        # An open idea with no position row: the open mark is unknown, so net and return are null; the realized dollars stay.
        lost = {a['id']: a for a in alphas.build(full, [], {}, specs={}, rows=[], now=NOW)}['ai-ideas']
        self.assertEqual((lost['forward']['usd']['open'], lost['forward']['usd']['net'], lost['forward']['pnl']), (None, None, None))
        self.assertEqual(lost['forward']['usd']['realized'], 120.0)

    def test_the_ai_ideas_row_has_a_sleeves_keys_and_a_kill(self):
        out = self.build()
        self.assertEqual(set(out['ai-ideas']), set(out['etf-sma-trend']))
        self.assertEqual(set(out['ai-ideas']['risk']), set(out['etf-sma-trend']['risk']))
        self.assertEqual(out['ai-ideas']['forward']['unit'], out['etf-sma-trend']['forward']['unit'])
        self.assertNotEqual(out['ai_forecast']['state'], 'AI')  # the Kalshi scanner is not an AI sleeve

    RATINGS = {'book': {'status': 'ok', 'reason': None, 'nav': 0.97, 'peak': 1.02, 'drawdown': -0.049, 'capital': 5000.0, 'realized_usd': 12.0,
                        'unrealized_usd': -30.0, 'inception': '2026-11-17T14:30:00+00:00', 'as_of': '2026-11-18T15:00:00+00:00'},
               'budget': 5000.0, 'killed': None,
               'holdings': [{'symbol': 'NVDA', 'qty': 10, 'entry_price': 180.0, 'mark': 177.0, 'unrealized_usd': -30.0, 'rating': 'OW',
                             'conviction': 0.8, 'rated_at': '2026-11-16T00:00:00+00:00'}]}
    VALUATION = {'status': 'reconciled', 'inception': '2026-11-17T14:30:00+00:00', 'reason': None,
                 'fill': [['2026-11-17T14:30:00+00:00', 1.0], ['2026-11-18T15:00:00+00:00', 0.97]], 'model': []}

    def ratings_row(self, **over):
        full = self.full() | {'ai_ratings': self.RATINGS, 'sleeve_valuations': {'ai-ratings': self.VALUATION}} | over
        return {a['id']: a for a in alphas.build(full, [], {}, specs={}, rows=[], now=NOW)}

    def test_the_ai_ratings_sleeve_is_a_trading_ai_row_with_a_sleeves_fields(self):
        """#3008: it read 'RESEARCH' (not trading), with no kill, allocation or name; now it is a row like any sleeve's."""
        from lab.trading import live
        out = self.ratings_row()
        a = out['ai-ratings']
        self.assertEqual(set(a) - set(out['etf-sma-trend']), {'ai'})  # the strategy detail's holdings and book
        self.assertEqual(set(out['etf-sma-trend']) - set(a), set())
        self.assertEqual((a['state'], a['family'], a['name'], a['allocation'], a['cap']), ('AI', 'ai', 'AI ratings', live.RATINGS_ALLOCATION, None))
        self.assertEqual((a['risk']['kill'], a['risk']['kill_basis']), (-0.15, 'rule'))
        self.assertEqual(a['risk']['drawdown'], round(0.97 / 1.02 - 1, 6))  # the fill NAV against its peak: negative is down
        self.assertLess(a['risk']['drawdown'], 0)
        self.assertEqual((a['forward']['unit'], a['forward']['basis'], a['forward']['noun']), ('return', 'fills', 'sessions'))
        self.assertEqual(a['forward']['pnl'], -0.03)  # the fill NAV's cumulative return, as any sleeve's record
        self.assertEqual(a['forward_fill']['pnl'], -0.03)
        self.assertEqual([h['symbol'] for h in a['ai']['holdings']], ['NVDA'])
        self.assertEqual(a['ai']['book']['nav'], 0.97)

    def test_the_ai_ratings_row_follows_its_kill_and_absence(self):
        self.assertNotIn('ai-ratings', self.build())  # nothing served: no row, never an empty "RESEARCH" one
        killed = self.ratings_row(sleeve_history={'ai-ratings': {'nav': [], 'killed': {'at': '2026-11-19T14:30:00+00:00', 'drawdown': -0.16}}})
        self.assertEqual((killed['ai-ratings']['state'], killed['ai-ratings']['allocation']), ('FAILING', 0.0))
        never = self.ratings_row(ai_ratings={'book': {'status': 'no_book', 'as_of': None}, 'holdings': [], 'budget': None, 'killed': None},
                                 sleeve_valuations={})['ai-ratings']
        self.assertEqual((never['forward']['pnl'], never['risk']['drawdown'], never['state']), (None, None, 'AI'))

    def test_scanner_states_follow_the_trading_gate(self):
        out = self.build()
        self.assertEqual({k: out[k]['state'] for k in ('crypto_fair', 'ai_forecast', 'cross_venue', 'event_consensus', 'asset_fair', 'news_drift')},
                         {'crypto_fair': 'SHADOW',  # earn-first and not promising
                          'ai_forecast': 'DEMO', 'cross_venue': 'FAILING', 'event_consensus': 'DEMO',  # earn-first, promising
                          'asset_fair': 'SHADOW',  # stopped on 2026-11-22 (owner, simplify step 13)
                          'news_drift': 'SHADOW'})
        self.assertNotIn('ai_forecast_curated', out)  # author split cards are not alphas
        # The stopped scanners stay SHADOW (their record still shows) even with a promising card, a series' one included.
        for name in ('asset_fair', 'crypto_fair', 'weather_fair'):
            self.assertEqual(alphas.scanner_state(name, {name: 'promising', f'{name}:KXGOLDW': 'promising'}), 'SHADOW', name)
        self.assertEqual(alphas.scanner_state('event_consensus', {'event_consensus': 'promising'}), 'DEMO')
        cf = out['crypto_fair']
        self.assertEqual(cf['venues'], [{'id': 'kalshi', 'role': 'reference'}, {'id': 'coinbase', 'role': 'reference'}])
        self.assertEqual(cf['forward'], {'n': 570, 'pnl': -6.02, 't': -0.65, 'since': '2026-09-20T10:00:00+00:00', 'unit': 'USD per contract',
                                         'series': [['2026-09-20T10:00:00+00:00', 0.1], ['2026-09-26T05:00:00+00:00', -6.02]], 'mean': None,  # no mean_pnl served
                                         'events': 81, 'signals': {'n': 570, 'events': 81, 'mean': None, 't': -0.65},
                                         'fills': None, 'basis': 'scorecard', 'meta': None})  # no ledger served: no demo fills
        self.assertEqual(cf['gate'], [{'label': 'settled events', 'value': 81, 'need': 50, 'ok': True},
                                      {'label': 'net > 0', 'value': -6.02, 'need': 0, 'ok': False},
                                      {'label': 't ≥ 2', 'value': -0.65, 'need': 2.0, 'ok': False}])
        self.assertEqual((cf['experiment'], cf['backtest']['t'], cf['backtest']['expected']), ('kalshi-crypto-vol-fair', -6.25, None))
        self.assertEqual(cf['hypothesis'], 'Binary vol pricing.')
        self.assertEqual(out['event_consensus']['venues'][0], {'id': 'kalshi', 'role': 'execute'})
        self.assertEqual(out['event_consensus']['structure'], 'pair')
        self.assertEqual(out['news_drift']['venues'], [{'id': 'alpaca', 'role': 'reference'}])
        self.assertEqual(out['ai_forecast']['next']['text'], '4 signals awaiting settlement')

    def test_proven_but_untraded_experiments_are_research(self):
        out = self.build()
        ibs = out['ibs-reversion']
        self.assertEqual((ibs['state'], ibs['family'], ibs['experiment'], ibs['today_pl']), ('RESEARCH', 'reversion', 'ibs-reversion', None))
        self.assertEqual(ibs['next']['text'], 'not traded: validation-only experiment (live = false)')
        self.assertNotIn('halloween', out)  # failed experiments are not alphas

    def test_structure_follows_the_executing_venues(self):
        out = self.build()
        self.assertEqual({k: out[k]['structure'] for k in ('crypto-trend', 'crypto-trend-basket', 'etf-sma-trend', 'ai-ideas', 'kalshi-hedge',
                                                            'event_consensus', 'cross_venue', 'crypto_fair', 'ibs-reversion')},
                         {'crypto-trend': 'pair', 'crypto-trend-basket': 'pair',  # Alpaca and its OKX perps mirror (#66: was single)
                          'etf-sma-trend': 'single', 'ai-ideas': 'single', 'kalshi-hedge': 'hedge',
                          'event_consensus': 'pair', 'cross_venue': 'pair', 'crypto_fair': 'single', 'ibs-reversion': 'single'})
        for a in out.values():
            self.assertIn(a['structure'], ('single', 'pair', 'arb', 'hedge'), a['id'])
        unmirrored = {a['id']: a for a in alphas.build(self.full() | {'hedge_job': None}, [], {'coins': []}, specs={}, rows=[], now=NOW)}
        self.assertEqual(unmirrored['crypto-trend']['structure'], 'single')  # no perps mirror: Alpaca only
        self.assertEqual(alphas.structure([{'id': 'binance', 'role': 'execute'}, {'id': 'okx', 'role': 'execute'}]), 'pair')
        self.assertEqual(alphas.structure([{'id': 'kalshi', 'role': 'execute'}, {'id': 'polymarket', 'role': 'reference'}]), 'single')
        self.assertEqual(alphas.structure([]), 'single')
        self.assertEqual(alphas.structure([{'id': 'kalshi', 'role': 'execute'}], 'arb'), 'arb')

    def test_without_a_hedge_venue_there_is_no_overlay(self):
        full = self.full() | {'hedge_job': None}
        out = alphas.build(full, [], {'coins': []}, specs={}, rows=[], now=NOW)
        self.assertNotIn('kalshi-hedge', [a['id'] for a in out])

    def test_pace_range_ranks_the_fill_record_among_same_length_holdout_windows(self):
        # A holdout that gains 1% a week with a -3% week every fifth: four in five 4-week windows hold the bad week
        # (-0.15%), the fifth returns +4.1%.
        curve, v = [], 1.0
        for i in range(60):
            curve.append((738000 + 7 * i, v))
            v *= 0.97 if i % 5 == 4 else 1.01
        mid = alphas.pace_range(curve, 0.03, 28)
        self.assertEqual((mid['days'], mid['windows']), (28, 56))
        self.assertEqual(mid['verdict'], 'in_range')
        self.assertEqual(alphas.pace_range(curve, -0.01, 28)['percentile'], 0)
        self.assertEqual(alphas.pace_range(curve, -0.01, 28)['verdict'], 'below')
        self.assertEqual(alphas.pace_range(curve, 0.0, 28)['percentile'], 79)  # 44 of 56
        self.assertEqual(alphas.pace_range(curve, 0.5, 28)['percentile'], 100)
        self.assertEqual(alphas.pace_range(curve, 0.0, 3)['verdict'], 'too_early')
        self.assertEqual(alphas.pace_range(curve[:20], 0.0, 28)['verdict'], 'too_early')
        self.assertIsNone(alphas.pace_range(None, 0.0, 28))
        self.assertIsNone(alphas.pace_range(curve, None, 28))

    def test_backtest_range_reads_only_a_reconciled_fill_record(self):
        row = {'holdout_curve': alphas.holdout_curve([[f'2024-01-{d:02d}', 1 + d / 1000] for d in range(1, 31)])}
        fill = {'status': 'reconciled', 'pnl': 0.01, 'since': '2024-01-01T00:00:00+00:00',
                'pnl_at': '2024-01-03T00:00:00+00:00', 'series': []}
        r = alphas.backtest(row, [], fill)['range']
        self.assertEqual((r['days'], r['windows']), (2, 0))
        self.assertEqual(r['verdict'], 'too_early')
        self.assertIsNone(alphas.backtest(row, [], {**fill, 'status': 'unavailable'})['range'])
        self.assertIsNone(alphas.backtest(None)['range'])
        self.assertIsNone(alphas.holdout_curve([['2024-01-01', 0]]))
        self.assertIsNone(alphas.holdout_curve([]))

    def test_helpers(self):
        self.assertIsNone(alphas._t_stat([0.1, 0.2]))
        self.assertIsNone(alphas.expected_curve(None, [['2026-09-01T00:00:00+00:00', 0]]))
        self.assertIsNone(alphas.leanings({'value': {}}, 'x'))
        self.assertEqual(alphas._universe_text(['A', 'B', 'C', 'D', 'E', 'F']), 'A, B, C, D +2')


class KillBasisTests(unittest.TestCase):
    """#538 B2: ``risk.kill_basis`` says what ``risk.kill`` rests on. ``'rule'``: a finite kill is known; ``'none'``: the
    sleeve list and the live kill rules were read and no rule applies; ``'unavailable'``: a read failed or an input is
    missing. A missing kill is never read as 'none', and ``risk.kill`` itself is unchanged."""

    def setUp(self):
        cache = patch.dict(alphas._CACHE, clear=True)
        cache.start()
        self.addCleanup(cache.stop)

    def passing(self, verdicts):
        """``live.passing()`` over fake experiments with the real allocation caps; ``alphas.sleeve_specs`` then applies the
        real ``live.kill_rule`` (``SLEEVE_KILLS``, the caps' kills, the incubation kill)."""
        from lab.trading import live
        from tests.trading.test_live import sleeves_with
        return sleeves_with(dict.fromkeys(verdicts, 1.0), verdicts, caps=live.ALLOCATION_CAPS)

    def rows(self, sleeves=None, history=None, specs=None, accounts=None):
        """``alphas.build``, reading the sleeve list itself unless ``specs`` is given."""
        full = {'accounts': {'sleeves': sleeves or {}, **(accounts or {})}, 'sleeve_history': history or {}}
        return {a['id']: a for a in alphas.build(full, [], {}, specs=specs, rows=[], now=NOW)}

    def read(self, verdicts, **kw):
        from lab.trading import live
        with patch.object(live, 'passing', return_value=self.passing(verdicts)):
            return self.rows(**kw)

    def risk(self, a):
        return a['state'], a['risk']['kill'], a['risk']['kill_basis']

    def test_every_pass_sleeve_in_sleeve_kills_is_rule(self):
        from lab.trading import live
        self.assertTrue(live.SLEEVE_KILLS)
        out = self.read(dict.fromkeys(live.SLEEVE_KILLS, 'PASS'))
        for name, entry in live.SLEEVE_KILLS.items():
            self.assertEqual(self.risk(out[name]), ('PASS', entry['kill'], 'rule'), name)

    def test_the_capped_credit_sleeve_with_its_incubation_kill_is_rule(self):
        from lab.trading import live
        from lab.research import registry
        self.assertEqual(live.ALLOCATION_CAPS['credit-spread-equity-filter']['kill'], registry.INCUBATION['kill_drawdown'])
        capped = self.read({'credit-spread-equity-filter': 'PASS', 'etf-sma-trend': 'PASS', 'etf-plain': 'PASS'})['credit-spread-equity-filter']
        self.assertEqual(self.risk(capped), ('PASS', registry.INCUBATION['kill_drawdown'], 'rule'))
        self.assertEqual(capped['cap']['max'], live.ALLOCATION_CAPS['credit-spread-equity-filter']['max'])  # the cap binds, and its kill with it

    def test_a_pass_sleeve_with_no_rule_and_a_readable_spec_is_none(self):
        out = self.read({'etf-plain': 'PASS', 'etf-sma-trend': 'PASS'})
        self.assertEqual(self.risk(out['etf-plain']), ('PASS', None, 'none'))  # risk.kill stays null, as before
        self.assertEqual(self.risk(out['etf-sma-trend']), ('PASS', -0.20, 'rule'))

    def test_an_unreadable_or_corrupt_spec_is_unavailable(self):
        import tomllib
        from lab.research import registry
        journal = {n: {'tier': 'promoted', 'nav': 1.0, 'peak': 1.0} for n in ('etf-plain', 'etf-sma-trend')}
        states = {n: {'verdict': 'PASS', 'selected': {}, 'holdout': {'stress': {'sharpe': 1.0}}} for n in journal}
        def corrupt_state(name):
            return json.loads('{"verdict": "PASS",')
        def corrupt_toml(name):
            return tomllib.loads('[fixed\nlookback = ')
        def unreadable():
            raise PermissionError(13, 'Permission denied', 'lab/experiments')
        for label, patches in (('corrupt state file', [patch.object(registry, 'load_state', side_effect=corrupt_state)]),
                               ('corrupt experiment file', [patch.object(registry, 'load_state', side_effect=states.get),
                                                            patch.object(registry.Experiment, 'load', side_effect=corrupt_toml)]),
                               ('unreadable experiments', [patch.object(registry, 'list_experiments', side_effect=unreadable)])):
            with self.subTest(label), patch.dict(alphas._CACHE, clear=True), \
                    patch.object(registry, 'list_experiments', return_value=list(states)):
                for p in patches:
                    p.start()
                try:
                    out = self.rows(sleeves=journal)
                finally:
                    for p in reversed(patches):
                        p.stop()
                for name in journal:  # etf-sma-trend has a -20% kill that could not be read: never 'none'
                    self.assertEqual(self.risk(out[name]), ('PASS', None, 'unavailable'), name)

    def test_a_failed_re_read_never_keeps_none(self):
        from lab.trading import live
        verdicts = {'etf-plain': 'PASS', 'etf-sma-trend': 'PASS'}
        self.assertEqual({n: a['risk']['kill_basis'] for n, a in self.read(verdicts).items()}, {'etf-plain': 'none', 'etf-sma-trend': 'rule'})
        at, value = alphas._CACHE['specs']
        alphas._CACHE['specs'] = (at - alphas.SPECS_TTL - 1, value)  # the list is due for a re-read, and that read fails
        with patch.object(live, 'passing', side_effect=ValueError('corrupt state file')):
            out = self.rows()
        self.assertEqual({n: self.risk(a) for n, a in out.items()},
                         {'etf-plain': ('PASS', None, 'unavailable'), 'etf-sma-trend': ('PASS', -0.20, 'rule')})  # the last good list keeps its rule
        self.assertEqual(self.read(verdicts)['etf-plain']['risk']['kill_basis'], 'none')  # a good read proves it again

    def test_missing_inputs_are_unavailable_never_none(self):
        out = self.read({'etf-plain': 'PASS'}, sleeves={'etf-gone': {'tier': 'promoted', 'nav': 1.0, 'peak': 1.0}},
                        history={'old-sleeve': {'nav': [], 'killed': {'at': '2026-09-01T00:10:00+00:00', 'drawdown': -0.26}}})
        self.assertEqual(self.risk(out['etf-plain']), ('PASS', None, 'none'))
        self.assertEqual(self.risk(out['etf-gone']), ('PASS', None, 'unavailable'))  # in the journal, not in the list read
        self.assertEqual(self.risk(out['old-sleeve']), ('FAILING', None, 'unavailable'))
        bare = self.rows(specs={'etf-plain': {'tier': 'promoted', 'allocation': 0.5}})['etf-plain']
        self.assertEqual(self.risk(bare), ('PASS', None, 'unavailable'))  # a list entry without its basis proves nothing

    def test_the_incubation_tier_is_rule(self):
        from lab.research import registry
        out = self.read({'c1': 'INCUBATE', 'etf-plain': 'PASS'})
        self.assertEqual(self.risk(out['c1']), ('INCUBATE', registry.INCUBATION['kill_drawdown'], 'rule'))
        journal = self.rows(specs={}, sleeves={'c2': {'tier': 'incubation', 'nav': 1.0, 'peak': 1.0}})['c2']
        self.assertEqual(self.risk(journal), ('INCUBATE', registry.INCUBATION['kill_drawdown'], 'rule'))  # the journal's tier, as before

    def test_the_ai_ideas_sleeve(self):
        from lab.trading import live
        book_doc = {'ai_ideas': {'ideas': {}, 'closed': []}}
        ai = self.read({'etf-plain': 'PASS'}, accounts=book_doc)['ai-ideas']
        self.assertEqual(self.risk(ai), ('AI', live.AI_KILL_DRAWDOWN, 'rule'))
        with patch.object(live, 'ai_limits', return_value={'allocation': 0.05}):  # limits served without the kill
            bare = self.rows(specs={}, accounts=book_doc)['ai-ideas']
        self.assertEqual(self.risk(bare), ('AI', None, 'unavailable'))  # the AI sleeve's kill is mandatory: never 'none'

    def test_scanner_overlay_and_research_rows_read_no_kill(self):
        out = AlphaTests().build()
        for name in ('crypto_fair', 'ai_forecast', 'event_consensus', 'asset_fair', 'kalshi-hedge', 'ibs-reversion'):
            self.assertEqual(out[name]['risk'], {'drawdown': None, 'kill': None, 'kill_level': None, 'kill_basis': 'unavailable', 'used': None, 'as_of': None, 'live': None},
                             name)

    def test_only_a_finite_number_is_a_rule(self):
        for kill, read, want in ((-0.2, None, 'rule'), (-0.25, 'none', 'rule'), (None, 'none', 'none'), (None, None, 'unavailable'),
                                 (None, 'rule', 'unavailable'), (None, 'unavailable', 'unavailable'), (float('nan'), 'none', 'unavailable'),
                                 (float('-inf'), None, 'unavailable'), (True, 'none', 'unavailable'), ('-0.2', 'none', 'unavailable')):
            self.assertEqual(alphas.kill_basis(kill, read), want, (kill, read))


class QARegressionTests(HistoryCase):
    """QA (#61): bounds the v2 book adds to the service (history size, scheduler time) and the no-figures rules."""

    def test_the_history_file_stays_bounded_over_many_days(self):
        start = NOW - timedelta(days=30)
        for h in range(30 * 24):  # a point an hour for 30 days
            t = start + timedelta(hours=h)
            book.record_history('okx', t, 5000.0 + h, t)
        points = book.history('okx')
        lines = book._history_file('okx').read_text().splitlines()
        self.assertEqual(len(lines), len(points))  # nothing unreadable left behind by the rewrite
        last = start + timedelta(hours=30 * 24 - 1)
        self.assertGreaterEqual(points[0][0], ts(last - timedelta(days=book.HISTORY_DAYS + 1)))  # at most a day past the window
        self.assertLessEqual(len(points), (book.HISTORY_DAYS + 1) * 24 + 1)
        self.assertEqual(points[-1], [ts(last), 5000.0 + 30 * 24 - 1])

    def test_the_job_is_bounded_by_its_deadline_and_a_late_answer_is_never_recorded(self):
        def late():
            time.sleep(0.6)
            return {'equity': 1.0, 'open_pl': None, 'baseline_pl': 99.0, 'positions': []}
        with patch.dict(os.environ, {'KALSHI_HEDGE': '0'}):  # every venue read here, none skipped
            started = time.monotonic()
            out = book.job(None, None, None, NOW, {k: late for k in book.ACCOUNTS}, deadline=0.2)
            took = time.monotonic() - started
            self.assertLess(took, 0.5)  # the scheduler thread waits for the deadline, not for the venues
            time.sleep(0.6)  # the readers finish in the background
        for key in book.ACCOUNTS:
            self.assertEqual(set(out['accounts'][key]), {'env', 'keys', 'error', 'failed_at', 'last_ok_at'}, key)
        for venue in ('okx', 'bybit', 'binance'):
            self.assertEqual(book.history(venue), [], venue)

    def test_binance_testnet_never_carries_an_equity_on_any_path(self):
        ok = book.job(None, None, None, NOW, {'binance_testnet': lambda: book.read_binance(FakeBinance())})
        views = book.account_views(book.snapshots({'value': ok}, None), ok['bases'], None, {})
        self.assertIsNone(views['binance_testnet']['equity'])
        self.assertIsNone(views['binance_testnet']['baseline_pl'])  # reference-only: the change is seed_drift, not P&L
        self.assertEqual(views['binance_testnet']['seed_drift']['usd'], 8.24)
        self.assertEqual(book.equity_view('binance', '1D', NOW)['series'], 'baseline_pl')

        def boom():
            raise RuntimeError('GET https://testnet.binance.vision/api/v3/account?signature=secret -> 500')
        failed = book.job(ok, None, None, NOW + timedelta(minutes=1), {'binance_testnet': boom})
        view = book.account_views(book.snapshots({'value': failed}, None), failed['bases'], None, {})['binance_testnet']
        self.assertEqual(set(view), {'env', 'keys', 'error', 'failed_at', 'last_ok_at'})
        self.assertNotIn('secret', view['error'])
        self.assertEqual(view['last_ok_at'], NOW.isoformat())
        none = book.job(None, None, None, NOW, {'binance_testnet': lambda: book.NO_KEYS})
        self.assertIsNone(book.account_views(book.snapshots({'value': none}, None), {}, None, {})['binance_testnet']['equity'])

    def test_a_failed_hedge_run_drops_its_venue_from_the_netting_and_says_so(self):
        failed = {'value': HEDGE_RAW, 'at': NOW.isoformat(), 'error': 'RequestTimeout: okx'}
        snaps = book.snapshots(None, failed)
        items = book.holdings(ExposureTests.ALPACA, SLEEVES, ExposureTests.KALSHI, ExposureTests.SOURCES, snaps, HEDGE_RAW)
        self.assertFalse([i for i in items if i['venue'] == 'okx'])  # the kept (stale) positions are not netted
        view = book.book_view(items, {'coins': ExposureTests.HEDGE['coins']}, HEDGE_RAW, ExposureTests.ALPACA, snaps, ExposureTests.KALSHI)
        self.assertEqual(view['missing'], ['okx'])
        self.assertFalse([l for e in view['exposure'] for l in e['legs'] if l['venue'] == 'okx'])



class QAPerpSplitTests(HistoryCase):
    """QA (#68): the hedge + mirror split of a perp tried at its edges (signs, one owner, cancelling targets, no
    targets, rounding), and the 25% rule never letting a number through."""

    @staticmethod
    def okx(*positions):
        return {'okx_demo': {'env': 'demo', 'at': NOW.isoformat(), 'error': None, 'keys': True, 'positions': list(positions)}}

    @staticmethod
    def perp(coin, value, pnl=0.0):
        return {'symbol': f'{coin}-USDT-SWAP', 'coin': coin, 'kind': 'perp', 'value': value, 'pnl': pnl}

    def test_one_owner_perps_and_sign_conventions(self):
        po = book.perp_owners
        self.assertEqual(po('ETH', {'exposure': {'ETH-USD': 0.05}}, SLEEVES), [('kalshi-hedge', 1.0)])  # hedge only (short)
        self.assertEqual(po('ETH', {'exposure': {'ETH-USD': -0.05}}, SLEEVES), [('kalshi-hedge', 1.0)])  # hedge only (long)
        self.assertEqual(po('ETH', {'mirror': {'ETH-USD': 0.15}}, SLEEVES), [('crypto-trend', 1.0)])  # mirror, one sleeve
        (a, x), (b, y) = po('BTC', {'mirror': {'BTC-USD': 0.0035}}, SLEEVES)  # mirror, two sleeves: 5000:1000
        self.assertEqual((a, b), ('crypto-trend', 'crypto-trend-basket'))
        self.assertAlmostEqual(x, 5 / 6)
        self.assertAlmostEqual(y, 1 / 6)
        # the hedge outweighs the mirror: target 0.0035 - 0.01 = -0.0065 BTC, a short. At target, each owner's part is its
        # own target in USD: the sleeves keep their longs (positive), the hedge its short (negative).
        hv = {'venue': 'okx_demo', 'mirror': {'BTC-USD': 0.0035}, 'exposure': {'BTC-USD': 0.01}}
        items = book.holdings([], SLEEVES, None, {}, self.okx(self.perp('BTC', -0.0065 * 84000.0, -1.3)), hv)
        parts = {i['alpha']: i['usd'] for i in items}
        self.assertAlmostEqual(parts['crypto-trend'], 0.0035 * 84000.0 * 5 / 6)
        self.assertAlmostEqual(parts['crypto-trend-basket'], 0.0035 * 84000.0 / 6)
        self.assertAlmostEqual(parts['kalshi-hedge'], -0.01 * 84000.0)
        self.assertAlmostEqual(sum(parts.values()), -0.0065 * 84000.0)
        self.assertAlmostEqual(sum(i['pnl'] for i in items), -1.3)

    def test_the_offset_floor_boundary(self):
        po = book.perp_owners
        self.assertEqual(po('ETH', {'mirror': {'ETH-USD': 0.05}, 'exposure': {'ETH-USD': 0.05}}, SLEEVES),
                         [('crypto-trend', None), ('kalshi-hedge', None)])  # exactly cancelling: net 0
        at = po('ETH', {'mirror': {'ETH-USD': 0.1}, 'exposure': {'ETH-USD': 0.06}}, SLEEVES)  # net 0.04 of gross 0.16: 25%
        self.assertEqual([a for a, _ in at], ['crypto-trend', 'kalshi-hedge'])
        self.assertAlmostEqual(at[0][1], 2.5)
        self.assertAlmostEqual(at[1][1], -1.5)
        self.assertEqual(po('ETH', {'mirror': {'ETH-USD': 0.1}, 'exposure': {'ETH-USD': 0.0601}}, SLEEVES),
                         [('crypto-trend', None), ('kalshi-hedge', None)])  # just below 25%
        mixed = {'a': {'unit': 'usd', 'targets': {'BTC/USD': 100.0}}, 'b': {'unit': 'usd', 'targets': {'BTC/USD': -90.0}}}
        self.assertEqual(po('BTC', {'mirror': {'BTC-USD': 0.01}}, mixed), [('a', None), ('b', None)])  # sleeves nearly offset too

    def test_no_targets_leave_the_perp_unattributed(self):
        po = book.perp_owners
        self.assertEqual(po('ETH', {}, SLEEVES), [(None, 1.0)])
        self.assertEqual(po('ETH', None, None), [(None, 1.0)])
        self.assertEqual(po('ETH', {'mirror': {'ETH-USD': 0.0}, 'exposure': {'ETH-USD': 0.0}}, SLEEVES), [(None, 1.0)])
        # the mirror holds the coin but no sleeve (in USD units) targets it: the mirror part cannot be named, so the whole
        # position stays unattributed rather than all of it going to the hedge
        self.assertEqual(po('ETH', {'mirror': {'ETH-USD': 0.15}, 'exposure': {'ETH-USD': 0.05}}, {}), [(None, 1.0)])
        self.assertEqual(po('SPY', {'mirror': {'SPY-USD': 1.0}}, SLEEVES), [(None, 1.0)])  # etf-sma-trend is in shares, not usd
        views = book.account_views(self.okx(self.perp('ETH', 269.0)), {}, {'venue': 'okx_demo', 'mirror': {'ETH-USD': 0.15}}, {}, now=NOW)
        pos = views['okx_demo']['positions'][0]
        self.assertEqual((pos['alpha'], pos['owners']), (None, []))  # an orphan, as the spec flags it

    def test_the_null_split_never_shows_a_number(self):
        hv = {**HEDGE_BOTH, 'mirror': {'BTC-USD': 0.0035, 'ETH-USD': 0.05}}  # ETH: +0.05 mirror against -0.05 hedge
        snaps = book.snapshots(None, {'value': hv, 'at': NOW.isoformat(), 'error': None})
        items = book.holdings([], SLEEVES, ExposureTests.KALSHI, ExposureTests.SOURCES, snaps, hv)
        okx_eth = [i for i in items if i['venue'] == 'okx' and i['underlying'] == 'ETH']
        self.assertEqual([(i['alpha'], i['usd'], i['pnl']) for i in okx_eth], [('crypto-trend', None, None), ('kalshi-hedge', None, None)])
        eth = {e['underlying']: e for e in book.book_view(items, ExposureTests.HEDGE, hv, [], snaps, ExposureTests.KALSHI)['exposure']}['ETH']
        self.assertEqual([l['usd'] for l in eth['legs'] if l['venue'] == 'okx'], [None, None])
        self.assertIsNone(eth['net_usd'])  # never the known legs alone
        out = {a['id']: a for a in alphas.build(AlphaTests().full() | {'hedge_job': hv}, items, {'coins': ExposureTests.HEDGE['coins']},
                                                specs={}, rows=[], now=NOW)}
        for a in ('crypto-trend', 'kalshi-hedge'):
            self.assertIsNone(out[a]['demo_usd'], a)  # not the BTC part alone (critic round 3, rank 10: perps are demo money)
            self.assertIsNone(out[a]['demo_open_pl'], a)
            self.assertEqual((out[a]['exposure_usd'], out[a]['open_pl']), (0.0, 0.0), a)  # no paper position
            self.assertEqual(out[a]['positions_n'], 2 if a == 'crypto-trend' else 1)  # the position still counts
        pos = book.account_views(snaps, {}, hv, SLEEVES, now=NOW)['okx_demo']['positions'][1]
        self.assertEqual((pos['alpha'], pos['owners']), (None, ['crypto-trend', 'kalshi-hedge']))
        self.assertEqual(pos['value'], 269.0)  # the position's own value is known; only its parts are not

    def test_owners_and_legs_agree_and_parts_add_up(self):
        import random
        rng = random.Random(68)
        sleeves = {n: {'unit': 'usd', 'targets': {}} for n in ('s1', 's2', 's3')}
        for _ in range(500):
            for s in sleeves.values():
                s['targets'] = {'BTC/USD': rng.choice([0.0, rng.uniform(1, 5000)])}
            hv = {'venue': 'okx_demo', 'mirror': {'BTC-USD': rng.choice([0.0, rng.uniform(0, 0.05)])},
                  'exposure': {'BTC-USD': rng.choice([0.0, rng.uniform(-0.05, 0.05)])}}
            value = round(rng.uniform(-3000, 3000), 2)
            snaps = self.okx(self.perp('BTC', value, 1.0))
            items = book.holdings([], sleeves, None, {}, snaps, hv)
            owners = book.account_views(snaps, {}, hv, sleeves, now=NOW)['okx_demo']['positions'][0]['owners']
            self.assertEqual([i['alpha'] for i in items if i['alpha']], owners, hv)  # one function for both
            usd = [i['usd'] for i in items]
            if None in usd:
                self.assertEqual(usd, [None] * len(usd), hv)  # all parts unknown, never some
                self.assertGreater(len(usd), 1)
                continue
            self.assertAlmostEqual(sum(usd), value, places=6, msg=hv)
            self.assertAlmostEqual(sum(i['pnl'] for i in items), 1.0, places=9, msg=hv)
            self.assertLessEqual(max(abs(u) for u in usd), abs(value) / book.OFFSET_FLOOR + 1e-6, hv)  # at most 4x the position
            legs = book.exposure(items, [], hv)[0]['legs']
            self.assertLessEqual(abs(sum(l['usd'] for l in legs) - value), 0.005 * len(legs) + 1e-9, hv)  # rounding: half a cent a leg

    def test_only_the_hedge_venue_splits(self):
        hv = {'venue': 'bybit_demo', 'mirror': {'BTC-USD': 0.0035}, 'exposure': {'BTC-USD': -0.001}}
        snaps = {**self.okx(self.perp('BTC', 294.0)),
                 'bybit_demo': {'env': 'demo', 'at': NOW.isoformat(), 'error': None, 'keys': True, 'positions': [self.perp('BTC', 378.0)]}}
        items = book.holdings([], SLEEVES, None, {}, snaps, hv)
        self.assertEqual([(i['venue'], i['alpha'], i['instrument']) for i in items],
                         [('okx', None, 'perp'), ('bybit', 'crypto-trend', 'perp'), ('bybit', 'crypto-trend-basket', 'perp'), ('bybit', 'kalshi-hedge', 'perp')])
        views = book.account_views(snaps, {}, hv, SLEEVES, now=NOW)
        self.assertEqual(views['okx_demo']['positions'][0]['owners'], [])
        self.assertEqual(views['bybit_demo']['positions'][0]['owners'], ['crypto-trend', 'crypto-trend-basket', 'kalshi-hedge'])

    def test_structure_edges(self):
        ex = lambda *ids: [{'id': i, 'role': 'execute'} for i in ids]
        self.assertEqual(alphas.structure(ex('alpaca', 'alpaca')), 'single')  # one venue listed twice
        self.assertEqual(alphas.structure([{'id': 'kalshi', 'role': 'reference'}, {'id': 'polymarket', 'role': 'reference'}]), 'single')
        self.assertEqual(alphas.structure(None), 'single')
        self.assertEqual(alphas.structure(ex('alpaca', 'okx', 'bybit')), 'pair')
        self.assertEqual(alphas.structure(ex('okx', 'bybit'), 'hedge'), 'hedge')  # the overlay stays a hedge on any venues
        self.assertEqual(alphas.structure(ex('kalshi', 'polymarket'), 'arb'), 'arb')  # a scanner keeps its own

if __name__ == '__main__':
    unittest.main()

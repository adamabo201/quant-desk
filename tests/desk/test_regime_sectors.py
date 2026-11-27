"""Tests for sectors calculation and live intraday freshness (lab.desk.regime.sectors)."""
from datetime import datetime, timezone
import unittest
from unittest.mock import patch

from lab.desk import regime

MON, TUE = '2026-11-09', '2026-11-10'
SYMS = [s for s, _ in regime.SECTORS] + ['SPY']


def session_bars(last=MON, n=30):
    """``n`` real NYSE sessions of bars through ``last``: sector closes 100 + i, SPY 500 + 2i."""
    days = list(reversed(regime.previous_sessions(last, n - 1))) + [last]
    return {s: [{'d': d, 'o': 1.0, 'h': 1.0, 'l': 1.0, 'c': (500.0 + 2 * i) if s == 'SPY' else 100.0 + i}
                for i, d in enumerate(days)] for s in SYMS}


def snap(price, at, bar_c=None, seen_at=None):
    """A ``_snap`` entry: the latest trade, and Tuesday's regular-session bar seen at ``seen_at``."""
    out = {'price': price, 'at': at, 'prev_close': None, 'seen_at': seen_at or at, 'fetched_at': seen_at or at}
    if bar_c is not None:
        out['daily_bar'] = {'t': '2026-11-10T05:00:00Z', 'c': bar_c}
    return out


def make_bars():
    # 25 days of bars ending on 2026-11-05
    dates = [f"2026-10-{i:02d}" for i in range(10, 32)] + ["2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05"]
    out = {}
    for sym, _ in regime.SECTORS:
        out[sym] = [{'d': d, 'o': 100.0, 'h': 102.0, 'l': 99.0, 'c': 100.0 + i * 0.1} for i, d in enumerate(dates)]
    out['SPY'] = [{'d': d, 'o': 500.0, 'h': 505.0, 'l': 498.0, 'c': 500.0 + i * 0.5} for i, d in enumerate(dates)]
    return out


class TestRegimeSectors(unittest.TestCase):
    def test_sectors_without_live_uses_completed_bars(self):
        bars = make_bars()
        now = datetime(2026, 11, 6, 15, 0, tzinfo=timezone.utc)
        rows = regime.sectors(bars, now)
        self.assertEqual(len(rows), len(regime.SECTORS))
        xlk = next(r for r in rows if r['symbol'] == 'XLK')
        # Without live snapshot, session is the last completed bar (2026-11-05)
        self.assertEqual(xlk['session'], '2026-11-05')
        self.assertIsNotNone(xlk['ret_1d'])

    def test_sectors_with_live_snapshot_uses_intraday_return(self):
        bars = make_bars()
        now = datetime(2026, 11, 6, 15, 0, tzinfo=timezone.utc)
        # Live snapshot for 2026-11-06 with a +2% jump (prev_close 102.5, current price 104.55)
        live = {
            'XLK': {
                'price': 104.55,
                'prev_close': 102.5,
                'at': '2026-11-06T15:00:00Z',
            },
            'SPY': {
                'price': 515.0,
                'prev_close': 512.5,
                'at': '2026-11-06T15:00:00Z',
            }
        }
        rows = regime.sectors(bars, now, live=live)
        xlk = next(r for r in rows if r['symbol'] == 'XLK')
        # With live snapshot for 2026-11-06, session is updated to 2026-11-06 (no 1-day lag)
        self.assertEqual(xlk['session'], '2026-11-06')
        # 104.55 / 102.5 - 1 = +0.02 (2.0%)
        self.assertAlmostEqual(xlk['ret_1d'], 0.02, places=4)


class OneSession(unittest.TestCase):
    """#2219 (DA-BAR-LAG): every column ends at the session the row is labelled with."""

    def test_after_the_close_every_column_ends_at_the_quote_session(self):
        bars = session_bars()  # the bar fetch still ends Monday
        now = datetime(2026, 11, 10, 21, 30, tzinfo=timezone.utc)  # Tuesday 16:30 ET
        live = {s: snap(150.0 if s != 'SPY' else 600.0, '2026-11-10T20:59:59Z', bar_c=130.0 if s != 'SPY' else 600.0,
                        seen_at='2026-11-10T21:05:00Z') for s in SYMS}
        rows = regime.sectors(bars, now, live=live)
        self.assertEqual({r['session'] for r in rows}, {TUE})
        xlk = next(r for r in rows if r['symbol'] == 'XLK')
        closes = {r['d']: r['c'] for r in bars['XLK']} | {TUE: 130.0}
        five = regime.previous_sessions(TUE, 5)[-1]
        spy = {r['d']: r['c'] for r in bars['SPY']} | {TUE: 600.0}
        twenty_one = regime.previous_sessions(TUE, 21)[-1]
        self.assertAlmostEqual(xlk['ret_1d'], 130.0 / closes[MON] - 1, places=5)  # the regular close, not the later trade
        self.assertAlmostEqual(xlk['ret_5d'], 130.0 / closes[five] - 1, places=5)
        self.assertAlmostEqual(xlk['vs_spy_21d'], (130.0 / closes[twenty_one] - 1) - (600.0 / spy[twenty_one] - 1), places=5)
        self.assertEqual(xlk['streak'], 30)
        self.assertFalse(xlk['intraday'])
        self.assertEqual({k: m['status'] for k, m in xlk['metrics'].items() if k != 'trend'}, dict.fromkeys(
            ('ret_1d', 'ret_5d', 'ret_21d', 'vs_spy_21d', 'streak'), 'ok'))  # trend: 31 of its 200 sessions
        self.assertEqual({m['observed_newest'] for m in xlk['metrics'].values()}, {'2026-11-10T21:05:00+00:00'})
        meta = regime.sectors_meta(rows, now, spy_session=TUE)
        self.assertEqual(meta['behind'], [])

    def test_during_the_session_a_provisional_close_is_marked_intraday(self):
        bars = session_bars()
        now = datetime(2026, 11, 10, 16, 0, tzinfo=timezone.utc)  # Tuesday 11:00 ET
        live = {s: snap(140.0 if s != 'SPY' else 590.0, '2026-11-10T15:59:00Z', bar_c=139.0 if s != 'SPY' else 589.0,
                        seen_at='2026-11-10T16:00:00Z') for s in SYMS}
        xlk = next(r for r in regime.sectors(bars, now, live=live) if r['symbol'] == 'XLK')
        five = regime.previous_sessions(TUE, 5)[-1]
        start = {r['d']: r['c'] for r in bars['XLK']}[five]
        self.assertEqual((xlk['session'], xlk['intraday']), (TUE, True))
        self.assertAlmostEqual(xlk['ret_5d'], 140.0 / start - 1, places=5)  # the latest trade, never the partial bar
        self.assertTrue(all(m.get('intraday') is True for m in xlk['metrics'].values()))

    def test_a_snapshot_taken_before_the_close_is_never_that_sessions_close(self):
        bars = session_bars()
        now = datetime(2026, 11, 10, 21, 30, tzinfo=timezone.utc)  # after the close, a cached 15:00 ET snapshot
        live = {s: snap(140.0, '2026-11-10T19:59:00Z', bar_c=139.0, seen_at='2026-11-10T20:00:00Z') for s in SYMS}
        rows = regime.sectors(bars, now, live=live)
        self.assertEqual({r['session'] for r in rows}, {MON})
        xlk = next(r for r in rows if r['symbol'] == 'XLK')
        closes = {r['d']: r['c'] for r in bars['XLK']}
        self.assertAlmostEqual(xlk['ret_1d'], closes[MON] / closes[regime.previous_sessions(MON, 1)[0]] - 1, places=5)
        self.assertFalse(xlk['intraday'])

    def test_meta_names_the_rows_behind_spy(self):
        rows = regime.sectors(session_bars(), datetime(2026, 11, 10, 21, 30, tzinfo=timezone.utc))
        meta = regime.sectors_meta(rows, datetime(2026, 11, 10, 21, 30, tzinfo=timezone.utc), spy_session=TUE)
        self.assertEqual(meta['behind'], [s for s, _ in regime.SECTORS])
        self.assertEqual(meta['observed_session'], MON)


class BarRetry(unittest.TestCase):
    """#2219: one sector ETF short of its session keeps the stock bars on the short retry TTL."""

    def setUp(self):
        regime._CACHE.clear()

    tearDown = setUp

    def read(self, served, now):
        calls = []

        def fake(url, symbols, through, cal, headers, params):
            calls.append(url)
            return {s: [{'d': d, 'o': 1.0, 'h': 1.0, 'l': 1.0, 'c': 1.0} for d in served.get(s, [MON, TUE])] for s in symbols}                 if '/stocks/' in url else {'BTC/USD': [{'d': '2026-11-09', 'o': 1.0, 'h': 1.0, 'l': 1.0, 'c': 1.0}]}
        with patch.object(regime, '_bars', side_effect=fake), patch.object(regime, '_alpaca_headers', return_value={'k': 'v'}),                 patch.dict(regime._STATUS):
            regime.daily_bars(now)
        return [u for u in calls if '/stocks/' in u]

    def age(self):
        for k, (t, v) in list(regime._CACHE.items()):
            regime._CACHE[k] = (t - regime.TTL['bars_retry'] - 1, v)

    def test_a_lagging_sector_is_retried_after_the_short_ttl(self):
        now = datetime(2026, 11, 10, 21, 30, tzinfo=timezone.utc)
        self.assertEqual(len(self.read({'XLE': [MON]}, now)), 1)  # SPY reached Tuesday, XLE did not
        self.age()
        self.assertEqual(len(self.read({}, now)), 1)  # retried after TTL['bars_retry'], not six hours
        self.age()
        self.assertEqual(len(self.read({}, now)), 0)  # complete: kept for TTL['bars']


if __name__ == '__main__':
    unittest.main()

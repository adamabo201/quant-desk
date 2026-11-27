"""#500's QA503D items on the market read (lab.desk.regime): a month start with an empty month, the crypto component in a
UTC day's first minutes, and a VIX row written during the session. Display only; no network."""
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch
from zoneinfo import ZoneInfo

from lab.desk import regime
from tests.desk.test_regime import TSY, alpaca_ts

NY = ZoneInfo('America/New_York')


class EmptyMonth(unittest.TestCase):
    def setUp(self):
        regime._CACHE.clear()
        regime._STATUS.clear()

    def test_an_empty_month_serves_last_month_and_its_failure(self):
        header = TSY.splitlines()[0] + '\n'  # November answers with no records yet

        def fake(url, headers=None, timeout=None):
            if 'month=202611' in url:
                return header.encode()
            raise OSError('503 Service Unavailable')  # October fails, nothing cached
        with patch.object(regime, '_fetch', side_effect=fake):
            got = regime.treasury_curve(datetime(2026, 11, 2, 15, tzinfo=timezone.utc))
        self.assertEqual(got['records'], [])
        self.assertIn('503', got['retrieval_error'])  # was None: 'missing' with the cause hidden
        self.assertIn('202610', got['url'])


class CryptoSettle(unittest.TestCase):
    def test_the_crypto_bars_read_current_in_a_utc_day_s_first_minutes(self):
        now = datetime(2026, 10, 24, 0, 5, tzinfo=timezone.utc)  # inside BAR_SETTLE['utc']
        through = regime.bars_through(now, 'utc')
        self.assertEqual(through, '2026-10-22')
        start = date(2026, 6, 1)
        bars = {'BTC/USD': [{'d': (start + timedelta(days=i)).isoformat(), 'o': 1, 'h': 1, 'l': 1, 'c': 60000.0 + i}
                            for i in range((date(2026, 10, 22) - start).days + 1)]}
        live = {'BTC/USD': {'price': 61000.0, 'prev_close': 60100.0, 'at': alpaca_ts(now - timedelta(minutes=1))}}
        cs = regime.component_series(bars, live, 'BTC/USD', None, now)
        self.assertTrue(cs['live'])
        bar = cs['inputs'][0]
        self.assertEqual(bar['due'], '2026-10-22')  # was 2026-10-23, a bar the request could not yet hold
        self.assertEqual(regime.datum_status(bar, now), 'ok')
        later = now + timedelta(minutes=20)  # past the settle the bars are due through yesterday again
        self.assertEqual(regime.component_series(bars, live, 'BTC/USD', None, later)['inputs'][0]['due'], '2026-10-23')


class VixRow(unittest.TestCase):
    def test_a_row_written_during_the_session_is_not_called_the_close(self):
        rows = [((date(2026, 9, 1) + timedelta(days=i)).isoformat(), 15.0 + i / 10) for i in range(24)]  # to Sep 24
        evening = datetime(2026, 9, 24, 20, tzinfo=NY)
        mid = {'VIX': rows, 'VIX3M': rows, 'fetched_at': {'VIX': datetime(2026, 9, 24, 11, tzinfo=NY).isoformat()}}
        self.assertEqual(regime.vix_gauge(mid, {}, evening)['as_of'], '2026-09-24 intraday (not the close)')
        closed = {**mid, 'fetched_at': {'VIX': datetime(2026, 9, 24, 16, 30, tzinfo=NY).isoformat()}}
        self.assertEqual(regime.vix_gauge(closed, {}, evening)['as_of'], '2026-09-24 close')

    def test_a_row_written_during_the_session_is_judged_as_a_quote(self):
        rows = [((date(2026, 9, 1) + timedelta(days=i)).isoformat(), 15.0 + i / 10) for i in range(24)]  # to Sep 24
        evening = datetime(2026, 9, 24, 20, tzinfo=NY)
        mid = {'VIX': rows, 'VIX3M': rows, 'fetched_at': {'VIX': datetime(2026, 9, 24, 11, tzinfo=NY).isoformat()}}
        level = regime.vix_gauge(mid, {}, evening)['inputs']['level'][0]
        self.assertEqual(regime.datum_status(level, evening), 'stale')  # a morning level read in the evening is not counted
        self.assertEqual(regime.datum_status(level, datetime(2026, 9, 24, 11, 5, tzinfo=NY)), 'ok')  # in session it is the level
        closed = {**mid, 'fetched_at': {'VIX': datetime(2026, 9, 24, 16, 30, tzinfo=NY).isoformat()}}
        self.assertEqual(regime.datum_status(regime.vix_gauge(closed, {}, evening)['inputs']['level'][0], evening), 'ok')


if __name__ == '__main__':
    unittest.main()

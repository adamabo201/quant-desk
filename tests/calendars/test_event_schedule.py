"""The event schedule (``lab.calendars.schedule``) and the forecaster's DST-aware run hours (``lab.predmarkets.forecast_feed``) on the
committed release table and invented clocks; and the Kalshi maker forward study's diagnostics on a synthetic tape."""
from __future__ import annotations

import unittest
from datetime import date, datetime, timezone

import pandas as pd

from lab.predmarkets import forecast_feed
from lab.calendars import schedule as E
from lab.research.studies import kalshi_maker_forward as kmf

NOW = datetime(2026, 10, 29, 22, 0, tzinfo=timezone.utc)


class RunHours(unittest.TestCase):
    def test_follows_new_york_dst_not_fixed_dates(self):
        cases = {date(2026, 10, 30): (6, 12, 18), date(2026, 11, 1): (7, 13, 19), date(2026, 11, 2): (7, 13, 19),
                 date(2027, 3, 8): (7, 13, 19), date(2027, 3, 12): (7, 13, 19),  # still EST: DST starts Mar 14, 2027
                 date(2027, 3, 15): (6, 12, 18), date(2027, 11, 3): (6, 12, 18),  # still EDT: DST ends Nov 7, 2027
                 date(2027, 11, 8): (7, 13, 19), date(2027, 1, 15): (7, 13, 19), date(2027, 7, 1): (6, 12, 18)}
        for day, hours in cases.items():
            self.assertEqual(forecast_feed.run_hours(day), hours, day)

    def test_next_run_crosses_the_switch(self):
        # Friday 2026-10-30 18:45 UTC is the last daylight slot; Monday's first is 07:45
        self.assertEqual(forecast_feed.next_run(datetime(2026, 10, 30, 19, 0, tzinfo=timezone.utc)),
                         datetime(2026, 11, 2, 7, 45, tzinfo=timezone.utc))


class Schedule(unittest.TestCase):
    def test_next_sixty_days(self):
        s = E.upcoming(NOW)
        keys = [(e['key'], e['at_utc']) for e in s['events']]
        self.assertIn(('cpi', '2026-11-10T13:30:00Z'), keys)       # 08:30 EST
        self.assertIn(('empsit', '2026-11-06T13:30:00Z'), keys)
        self.assertIn(('fomc_decision', '2026-12-09T19:00:00Z'), keys)  # 14:00 EST
        self.assertIn(('gas', '2026-11-01T03:59:00Z'), keys)       # Oct 31 end of day EDT
        self.assertEqual(keys, sorted(keys, key=lambda k: (k[1], k[0])))
        self.assertTrue(all(e['rule'] and e['first_run'] >= e['at_utc'] for e in s['events']))
        cpi = next(e for e in s['events'] if e['key'] == 'cpi')
        self.assertEqual((cpi['first_run'], cpi['kalshi_series']), ('2026-11-10T13:45:00Z', ['KXCPI']))
        self.assertIsNone(s['uncovered'])

    def test_past_and_beyond_the_table(self):
        s = E.upcoming(datetime(2026, 11, 10, 14, 0, tzinfo=timezone.utc), days=60)
        self.assertNotIn('2026-11-10T13:30:00Z', [e['at_utc'] for e in s['events'] if e['key'] == 'cpi'])
        self.assertEqual(s['uncovered'], ['2027-01-01', '2027-01-09'])
        self.assertIn('2026-12-31T23:59 end of day ET'.split('T')[0], [e['at_et'][:10] for e in s['events'] if e['key'] == 'gas'])

    def test_uncovered_events(self):
        s = E.upcoming(NOW)
        forecasts = [{'market': 'KXCPI-26OCT-T0.3', 'status': 'active'}, {'market': 'KXU3-26OCT-T4.1', 'status': 'settled'}]
        out = E.uncovered_events(s, forecasts, within_days=14, now=NOW)
        keys = {e['key'] for e in out}
        self.assertNotIn('cpi', keys)
        self.assertIn('empsit', keys)  # the U-3 forecast is settled, payrolls has none
        self.assertNotIn('fomc_minutes', keys)  # no Kalshi series


class MakerDiagnostics(unittest.TestCase):
    def tape(self):
        # one market: three rule fills (taker paid <= 0.20) and one outside the rule; the maker side is picked off on
        # the first fill (the price moves toward the taker) and wins at settlement (result no, takers bought yes)
        rows = [dict(ticker='KXA-1', event_ticker='KXA', category='Economics', ts=0, yes=0.15, taker='yes', count=10),
                dict(ticker='KXA-1', event_ticker='KXA', category='Economics', ts=60, yes=0.18, taker='yes', count=10),
                dict(ticker='KXA-1', event_ticker='KXA', category='Economics', ts=4000, yes=0.12, taker='yes', count=200),
                dict(ticker='KXA-1', event_ticker='KXA', category='Economics', ts=5000, yes=0.50, taker='yes', count=5)]
        df = pd.DataFrame(rows).assign(result='no', close=10_000, expiry=10_000)
        df['taker_price'] = df['yes']
        df['maker_price'] = 1 - df['taker_price']
        df['maker_wins'] = (df['result'] != df['taker']).astype(float)
        df['w'] = df['count'].clip(upper=100)
        df['hold_days'] = (df['close'] - df['ts']).clip(lower=3600) / 86400
        return df

    def test_fill_rate_adverse_selection_inventory(self):
        m = kmf.microstructure(self.tape(), {'max_taker_price': 0.20})
        self.assertEqual(m['fill_rate']['fills'], 0.75)
        self.assertEqual(m['fill_rate']['markets_hit'], 1.0)
        a = m['adverse_selection']
        # maker NO marks: fill 1 -> next yes 0.18: (0.82 - 0.85) = -0.03 (w 10); fill 2 -> 0.12: +0.06 (w 10);
        # fill 3 -> 0.50: -0.38 (w 100)
        self.assertAlmostEqual(a['next'], (-0.03 * 10 + 0.06 * 10 - 0.38 * 100) / 120, places=4)
        self.assertAlmostEqual(a['settle'], (0.15 * 10 + 0.18 * 10 + 0.12 * 100) / 120, places=4)
        inv = m['inventory']
        self.assertAlmostEqual(inv['peak_capital'], 0.85 * 10 + 0.82 * 10 + 0.88 * 100, places=2)
        self.assertEqual((inv['events'], inv['peak_event_share']), (1, 1.0))
        self.assertGreater(inv['worst_event_pnl'], 0)

    def test_empty_partial_and_broken_tapes_never_raise(self):
        self.assertEqual(kmf.microstructure(pd.DataFrame(), {'max_taker_price': 0.2})['inventory'], None)
        part = kmf.microstructure(self.tape().drop(columns=['ticker']), {'max_taker_price': 0.2})
        self.assertIn('ticker', part['unavailable'])
        self.assertIn('error', kmf._micro(self.tape(), {}))  # a bad config is reported, not raised


if __name__ == '__main__':
    unittest.main()

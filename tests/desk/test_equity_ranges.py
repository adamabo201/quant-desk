"""The equity chart's ranges and its total (#2982): daily bars kept for good, from the first recorded day, never filled in;
steps (a reset, a deposit) marked and left out of the change; the total adds the accounts that have bars and names the
ones that do not. No network, no credentials."""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from lab.desk import book

D0 = datetime(2026, 11, 1, tzinfo=timezone.utc)  # a midnight
NOW = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)


def day(n: int, hours: float = 0) -> datetime:
    return D0 + timedelta(days=n, hours=hours)


class DailyCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        patcher = patch.object(book, 'HISTORY_DIR', Path(self.dir.name) / 'venue_equity')
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.dir.cleanup)
        self.addCleanup(book.clear_history_cache)
        book.clear_history_cache()

    def record(self, venue, values):
        """A read 5 minutes before each midnight (its bar) and one 10 minutes after, as the venue_accounts job records."""
        with patch.object(book, 'HISTORY_STEP', 0):
            for n, v in values.items():
                book.record_history(venue, day(n) - timedelta(minutes=5), v, NOW)
                book.record_history(venue, day(n) + timedelta(minutes=10), v, NOW)


class DailyBarTests(DailyCase):
    def test_a_venue_with_no_history_serves_no_points_and_no_first_day(self):
        v = book.equity_view('bybit', 'ALL', NOW)
        self.assertEqual((v['points'], v['first_at'], v['markers'], v['change'], v['base_value']), ([], None, [], None, None))

    def test_all_starts_on_the_first_recorded_day_and_ends_with_the_latest_read(self):
        self.record('okx', {3: 5000.0, 4: 5010.0, 5: 5020.0})
        v = book.equity_view('okx', 'ALL', NOW)
        self.assertEqual([p[0] for p in v['points']], [int(day(n).timestamp()) for n in (3, 4, 5)] + [int((day(5) + timedelta(minutes=10)).timestamp())])
        self.assertEqual(v['points'][0], [int(day(3).timestamp()), 5000.0])
        self.assertEqual(v['first_at'], '2026-11-04T00:00:00+00:00')  # the day of its first bar, nothing before it
        self.assertEqual(v['points'][-1][1], 5020.0)  # the latest read ends the line
        self.assertEqual(v['change'], 20.0)

    def test_a_day_without_a_read_is_a_gap_never_filled(self):
        self.record('okx', {1: 100.0, 2: 101.0, 5: 105.0})  # days 3 and 4 were not read
        stamps = [p[0] for p in book.equity_view('okx', 'ALL', NOW)['points']]
        self.assertNotIn(int(day(3).timestamp()), stamps)
        self.assertNotIn(int(day(4).timestamp()), stamps)
        self.assertEqual(len(book.daily('okx')), 3)

    def test_bars_outlive_the_five_minute_history(self):
        self.record('okx', {1: 100.0, 2: 101.0})
        book.HISTORY_DIR.joinpath('okx.jsonl').write_text('')  # the 8-day history rolled off
        book.clear_history_cache()
        self.assertEqual([p[1] for p in book.daily('okx')], [100.0, 101.0])

    def test_ranges_cut_the_window_but_not_the_first_day(self):
        self.record('okx', {n: 100.0 + n for n in range(1, 10)})
        week = book.equity_view('okx', '1M', datetime(2026, 12, 20, tzinfo=timezone.utc))
        self.assertEqual(week['points'], [])  # nothing recorded in the last 30 days of that clock
        self.assertEqual(week['first_at'], '2026-11-02T00:00:00+00:00')

    def test_a_step_is_marked_and_left_out_of_the_change(self):
        self.record('bybit', {1: 50000.0, 2: 50100.0, 3: 100000.0, 4: 100200.0})  # a reset to 100k on day 3
        v = book.equity_view('bybit', 'ALL', NOW)
        self.assertEqual([(m['at'], m['kind'], m['amount']) for m in v['markers']], [(int(day(3).timestamp()), 'step', 49900.0)])
        self.assertEqual(v['change'], 300.0)  # 100200 - 50000 - 49900, what the account earned
        self.assertEqual(book.equity_view('bybit', '1W', NOW).get('markers'), None)

    def test_period_is_validated(self):
        with self.assertRaises(ValueError):
            book.equity_view('okx', '5Y', NOW)


class TotalTests(DailyCase):
    def view(self, bars, **kw):
        return {'points': [[int(day(n).timestamp()), v] for n, v in bars.items()], 'markers': kw.get('markers', [])}

    def test_the_total_adds_the_accounts_on_the_days_all_have_a_bar_and_names_them(self):
        parts = {'alpaca': self.view({2: 100.0, 3: 101.0, 4: 102.0}), 'okx': self.view({3: 10.0, 4: 11.0, 5: 12.0}),
                 'bybit': {'points': []}, 'kalshi': {'points': []}}
        t = book.total_view(parts, 'ALL', NOW)
        self.assertEqual([p[1] for p in t['points']], [111.0, 113.0])  # days 3 and 4, where both Alpaca and OKX have a bar
        self.assertEqual(t['first_at'], '2026-11-04T00:00:00+00:00')
        self.assertEqual([a['venue'] for a in t['accounts']], ['alpaca', 'okx'])
        self.assertEqual(t['excluded'], [{'venue': 'bybit', 'reason': 'no recorded equity yet'}, {'venue': 'kalshi', 'reason': 'no recorded equity yet'}])
        self.assertIn('Alpaca paper, OKX demo', t['label'])
        self.assertIn('not real', t['label'])
        self.assertNotIn('paper_book', str(t))

    def test_bars_align_by_utc_day_when_alpaca_stamps_a_bar_an_hour_after_midnight(self):
        # after the US clocks go back Alpaca's daily bar is stamped 01:00 UTC, the venue bars 00:00 UTC
        alpaca = {'points': [[int(day(n, 1).timestamp()), 100.0 + n] for n in (3, 4)]}
        self.record('okx', {3: 10.0, 4: 11.0, 5: 12.0})
        t = book.total_view({'alpaca': alpaca, 'okx': book.bars_view('okx')}, 'ALL', NOW)
        self.assertEqual(t['points'], [[int(day(3).timestamp()), 113.0], [int(day(4).timestamp()), 115.0]])

    def test_bars_view_is_the_bars_only_never_the_latest_read(self):
        self.record('okx', {3: 10.0, 4: 11.0})
        stamps = [p[0] for p in book.bars_view('okx')['points']]
        self.assertEqual(stamps, [int(day(3).timestamp()), int(day(4).timestamp())])
        self.assertEqual(book.equity_view('okx', 'ALL', NOW)['points'][-1][0], int((day(4) + timedelta(minutes=10)).timestamp()))

    def test_a_failed_read_serves_no_total_rather_than_a_smaller_one(self):
        t = book.total_view({'alpaca': None, 'okx': self.view({2: 10.0, 3: 11.0})}, 'ALL', NOW)
        self.assertEqual((t['points'], t['label'], t['unavailable']), ([], None, 'Alpaca paper: read failed, no total'))
        self.assertIn({'venue': 'alpaca', 'reason': 'the read failed'}, t['excluded'])

    def test_the_total_with_no_account_history_is_empty_not_zero(self):
        t = book.total_view({'alpaca': None, 'okx': {'points': []}}, 'ALL', NOW)
        self.assertEqual((t['points'], t['first_at'], t['change'], t['label']), ([], None, None, None))

    def test_the_total_carries_each_accounts_markers_and_leaves_them_out_of_its_change(self):
        step = {'at': int(day(4).timestamp()), 'kind': 'step', 'amount': 1000.0}
        parts = {'alpaca': self.view({2: 100.0, 3: 101.0, 4: 102.0}), 'okx': self.view({2: 10.0, 3: 10.0, 4: 1010.0}, markers=[step])}
        t = book.total_view(parts, 'ALL', NOW)
        self.assertEqual([(m['venue'], m['amount']) for m in t['markers']], [('okx', 1000.0)])
        self.assertEqual(t['change'], 2.0)  # 1112 - 110 - 1000

    def test_the_total_is_daily_only(self):
        with self.assertRaises(ValueError):
            book.total_view({}, '1D', NOW)


if __name__ == '__main__':
    unittest.main()

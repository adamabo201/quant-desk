"""lab.predmarkets.universe: the open Kalshi market paged, screened and shortlisted, from a recorded page (no network)."""
from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from lab.predmarkets import universe as U

FIXTURE = Path(__file__).resolve().parents[1] / 'fixtures' / 'predmarkets' / 'kalshi_events_open_2026-11-14.json'
NOW = datetime(2026, 11, 14, 13, 50, tzinfo=timezone.utc)


def page():
    return json.loads(FIXTURE.read_text(encoding='utf-8'))


def pager(pages: int = 2):
    """A fake ``kalshi.get`` serving the fixture's events over ``pages`` cursor-linked pages."""
    events = page()['events']
    size = -(-len(events) // pages)
    calls = []

    def get(path, q):
        calls.append((path, dict(q)))
        i = int(q.get('cursor') or 0)
        nxt = i + size
        return {'events': events[i:nxt], 'cursor': str(nxt) if nxt < len(events) else ''}
    return get, calls


class Fetch(unittest.TestCase):
    def test_pages_to_the_end_with_nested_markets(self):
        get, calls = pager(3)
        raw = U.fetch(get)
        self.assertEqual((raw['pages'], raw['complete'], len(raw['events'])), (3, True, len(page()['events'])))
        self.assertEqual(calls[0], ('/events', {'status': 'open', 'with_nested_markets': 'true', 'limit': 200}))
        self.assertEqual([bool(q.get('cursor')) for _, q in calls], [False, True, True])   # follows the cursor

    def test_a_scan_cut_at_the_page_cap_says_so(self):
        get, _ = pager(3)
        raw = U.fetch(get, max_pages=1)
        self.assertEqual((raw['pages'], raw['complete']), (1, False))
        self.assertIn('cut at 1 pages', U.summary_line(U.scan(NOW, get, max_pages=1)))

    def test_a_failed_page_raises_never_an_empty_market(self):
        def boom(path, q):
            raise RuntimeError('Kalshi 503 for /events')
        with self.assertRaises(RuntimeError):
            U.scan(NOW, boom)


class Screen(unittest.TestCase):
    def events(self):
        return {e['event']: e for e in (U._slim(e) for e in page()['events'])}

    def test_each_reject_has_its_reason(self):
        ev = self.events()
        self.assertIsNone(U.candidate(ev['KXELONMARS-99'], NOW))              # closes in 2099
        self.assertIsNone(U.candidate(ev['KXJUDGMENT-METANM32'], NOW))        # wide or one-sided book
        self.assertIsNone(U.candidate(ev['KXJPMCEONEW'], NOW))                # under 500 contracts in 24 h
        prop = ev['KXNFLRECYDS-26NOV15PITCIN']
        self.assertIsNone(U.candidate(prop, NOW))                             # "Name: 70+" lines are player props
        with mock.patch.object(U, 'PROP', mock.Mock(search=lambda s: None)):
            self.assertIsNotNone(U.candidate(prop, NOW))                      # ... and only the prop rule refuses it

    def test_the_most_traded_passing_market_represents_the_event(self):
        row = U.candidate(self.events()['KXFEDDECISION-26DEC'], NOW)
        self.assertEqual((row['category'], row['series'], row['event']), ('Economics', 'KXFEDDECISION', 'KXFEDDECISION-26DEC'))
        self.assertTrue(row['market'].startswith('KXFEDDECISION-26DEC-'))
        self.assertLessEqual(row['spread'], U.MAX_SPREAD)
        self.assertGreaterEqual(row['volume_24h'], U.MIN_VOLUME_24H)


class Shortlist(unittest.TestCase):
    def test_diversified_capped_per_series_and_skips_held_events(self):
        get, _ = pager()
        u = U.scan(NOW, get, exclude_events={'KXGTEMP-26'})
        picked = u['shortlist']
        series = [r['series'] for r in picked]
        self.assertEqual(series.count('KXNCAAFGAME'), U.PER_SERIES)          # three games pass, two are offered
        self.assertNotIn('KXGTEMP-26', [r['event'] for r in picked])         # already forecast
        first = [r['category'] for r in picked[:5]]
        self.assertEqual(len(set(first)), 5)                                  # round-robin: one per category first
        self.assertEqual(u['passed'], 10)
        self.assertEqual(u['shortlisted'], len(picked))
        self.assertEqual(u['categories']['Sports'], {'events': 4, 'passed': 3, 'shortlisted': 2})
        self.assertEqual(u['as_of'], '2026-11-14T13:50:00Z')

    def test_per_category_cap(self):
        rows = [{'market': f'KXA-{i}', 'event': f'KXA-{i}', 'series': f'S{i}', 'category': 'Sports', 'volume_24h': 1000 - i}
                for i in range(10)]
        self.assertEqual(len(U.shortlist(rows)), U.PER_CATEGORY)

    def test_summary_line_states_counts_and_failures(self):
        get, _ = pager()
        line = U.summary_line(U.scan(NOW, get))
        self.assertIn('14 open Kalshi events in 8 categories; 10 passed the screen; 9 shortlisted over 6 categories', line)
        self.assertEqual(U.summary_line({'error': 'Kalshi 503'}), 'Universe: no scan this run (Kalshi 503).')


if __name__ == '__main__':
    unittest.main()

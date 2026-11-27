"""SEC EDGAR filings (lab.data.filings) as the cause of a mover with no headline, and the brief's sentiment word. The network
is never touched."""
import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from lab.data import filings
from lab.desk import brief, intel

TICKERS = {'0': {'cik_str': 1783879, 'ticker': 'HOOD', 'title': 'Robinhood Markets, Inc.'},
           '1': {'cik_str': 1973239, 'ticker': 'ARM', 'title': 'Arm Holdings plc'}}
SUBMISSIONS = {'filings': {'recent': {
    'form': ['4', '8-K', '8-K', '424B5', 'SC 13G'],
    'filingDate': ['2026-10-14', '2026-10-13', '2026-10-01', '2026-09-20', '2026-09-01'],
    'acceptanceDateTime': ['2026-10-14T18:00:00.000Z', '2026-10-13T16:05:00.000Z', '2026-10-01T08:00:00.000Z',
                           '2026-09-20T07:00:00.000Z', '2026-09-01T09:00:00.000Z'],
    'accessionNumber': ['0001-26-000005', '0001783879-26-000042', '0001-26-000003', '0001-26-000002', '0001-26-000001'],
    'primaryDocument': ['f4.xml', 'hood-8k.htm', 'x.htm', 'p.htm', 'g.htm'],
    'items': ['', '2.02,9.01', '9.01', '', '']}}}


def fake_get(url):
    if url == filings.TICKERS:
        return TICKERS
    if url == filings.SUBMISSIONS.format(cik=1783879):
        return SUBMISSIONS
    raise AssertionError(url)


class Filings(unittest.TestCase):
    def setUp(self):
        filings._CACHE.clear()

    def test_only_price_moving_filings_are_kept_in_words(self):
        rows = filings.parse(SUBMISSIONS, 1783879)
        json.dumps(rows)
        self.assertEqual([r['form'] for r in rows], ['8-K', '424B5'])  # a Form 4, an exhibits-only 8-K and a 13G drop
        self.assertEqual(rows[0]['what'], '8-K: results of operations')
        self.assertEqual(rows[0]['accepted'], '2026-10-13T20:05+00:00')  # EDGAR's Eastern time read as such
        self.assertEqual(rows[0]['url'], 'https://www.sec.gov/Archives/edgar/data/1783879/000178387926000042/hood-8k.htm')
        self.assertEqual(rows[1]['what'], '424B5: offering prospectus')
        self.assertEqual(filings.parse({}, 1), [])
        self.assertEqual(filings.describe('SC 13D/A', ''), 'SC 13D/A: an activist stake over 5%')

    def test_a_filing_inside_the_move_window_is_its_cause(self):
        with patch.object(filings, '_get', side_effect=fake_get):
            hit = filings.for_move('HOOD', datetime(2026, 10, 13, 20, 0, tzinfo=timezone.utc),
                                   datetime(2026, 10, 14, 15, 0, tzinfo=timezone.utc))
            self.assertEqual((hit['what'], hit['tier']), ('8-K: results of operations', 1))
            self.assertIsNone(filings.for_move('HOOD', datetime(2026, 10, 14, 0, 0, tzinfo=timezone.utc),
                                               datetime(2026, 10, 14, 15, 0, tzinfo=timezone.utc)))
            self.assertIsNone(filings.for_move('SPY', datetime(2026, 10, 1, tzinfo=timezone.utc),
                                               datetime(2026, 10, 14, tzinfo=timezone.utc)))  # an ETF is not listed

    def test_the_route_lists_recent_filings_and_reports_a_failure_without_raising(self):
        with patch.object(filings, '_get', side_effect=fake_get), \
                patch.object(filings, 'datetime', wraps=datetime) as dt:
            dt.now.return_value = datetime(2026, 10, 14, 16, 0, tzinfo=timezone.utc)
            out = filings.recent('hood, spy', 7)
        self.assertEqual(out['status'], 'ok')
        self.assertEqual([f['form'] for f in out['filings']['HOOD']], ['8-K'])
        self.assertEqual(out['not_listed'], ['SPY'])
        filings._CACHE.clear()
        with patch.object(filings, '_get', side_effect=OSError('down')):
            self.assertEqual(filings.recent('HOOD')['status'], 'error')


class Movers(unittest.TestCase):
    ROW = {'symbol': 'HOOD', 'change_pct': 7.5, 'story_status': intel.STORY_NONE, 'headline': None,
           'ref_session': '2026-10-13', 'price_at': '2026-10-14T15:00:00Z'}

    def test_a_mover_with_no_headline_gets_the_filing_and_the_brief_names_it(self):
        rows = [dict(self.ROW), {**self.ROW, 'symbol': 'META', 'story_status': intel.STORY_FOUND, 'headline': 'Meta beats'}]
        seen = []
        intel._attach_filings(rows, lookup=lambda s, a, b: seen.append(s) or {'what': '8-K: results of operations',
                                                                              'accepted': '2026-10-13T20:05+00:00', 'url': 'https://u'})
        self.assertEqual(seen, ['HOOD'])  # a row with a headline is not looked up
        self.assertNotIn('filing', rows[1])
        self.assertEqual(rows[0]['filing_status'], 'found')
        self.assertNotIn('filing_status', rows[1])
        f = brief.facts({'standouts': rows}, {}, {}, [], [])
        self.assertEqual(f['standouts'][0]['filing']['what'], '8-K: results of operations')
        why = brief.compose(f)['standouts'][0]['why']
        self.assertIn('filed 8-K: results of operations (no headline)', why)

    def test_a_checked_mover_with_no_filing_says_so(self):
        rows = [dict(self.ROW)]
        intel._attach_filings(rows, lookup=lambda *a: None)
        self.assertEqual(rows[0]['filing_status'], 'none in the move window')
        f = brief.facts({'standouts': rows}, {}, {}, [], [])
        why = brief.compose(f)['standouts'][0]['why']
        self.assertIn('(no causal headline found; SEC filings: none in the move window)', why)

    def test_one_failed_lookup_ends_the_cycle_and_tests_never_look_up(self):
        rows = [dict(self.ROW), dict(self.ROW)]
        calls = []

        def boom(*a):
            calls.append(a)
            raise OSError('down')
        intel._attach_filings(rows, lookup=boom)
        self.assertEqual(len(calls), 1)
        self.assertEqual([r['filing_status'] for r in rows], ['unavailable (OSError)'] * 2)
        with patch.dict('os.environ', {'DESK_COMMIT_SHA': '', 'DESK_SENTIMENT_LOAD': ''}), \
                patch.object(filings, 'for_move', side_effect=AssertionError('looked up')):
            intel._attach_filings([dict(self.ROW)])


class SentimentWord(unittest.TestCase):
    def test_the_analyst_keeps_its_mood_word_and_the_data_brief_uses_the_stocks_mood(self):
        from lab.analyst import documents as analyst
        out = analyst._brief({'headline': 'h', 'sentiment': 'Cautious', 'points': []})
        self.assertEqual(out['sentiment'], 'Cautious')
        self.assertEqual(analyst._brief({'headline': 'h', 'sentiment': 'Unknown', 'points': []})['sentiment'], 'Unknown')
        f = brief.facts({'sentiment': 'Risk-on'}, {}, {}, [], [])
        self.assertEqual(brief.compose(f)['sentiment'], 'Risk-on')
        f['market_read'] = {'regime': {}, 'sentiment': {'stocks': {'mood': 'Fearful'}}}
        self.assertEqual(brief.compose(f)['sentiment'], 'Fearful')
        f['market_read']['sentiment']['stocks']['mood'] = 'Unknown'
        self.assertEqual(brief.compose(f)['sentiment'], 'Risk-on')


if __name__ == '__main__':
    unittest.main()

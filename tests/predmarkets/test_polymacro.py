"""Polymarket's odds for the same macro releases Kalshi prices (lab.predmarkets.polymacro). No network."""
import json
import unittest
from datetime import datetime, timezone

from lab.predmarkets import polymacro
from lab.desk import intel
from lab.macro import fed

NOW = datetime(2026, 10, 23, 11, 0, tzinfo=timezone.utc)


def market(label, bid, ask, last=None, closed=False):
    return {'groupItemTitle': label, 'bestBid': bid, 'bestAsk': ask, 'closed': closed,
            'outcomePrices': json.dumps([str(last if last is not None else 0), '1'])}


CPI = {'slug': 'october-inflation-us-monthly', 'title': 'October Inflation US - Monthly', 'endDate': '2026-11-11T04:59:00Z',
       'markets': [market('≤0.1%', 0.09, 0.10), market('0.2%', 0.23, 0.29), market('0.3%', 0.36, 0.38),
                   market('0.4%', 0.14, 0.16), market('≥0.5%', 0.06, 0.08)]}
JOBS = {'slug': 'how-many-jobs-added-in-october-2026', 'title': 'How many jobs added in October?',
        'endDate': '2026-11-07T04:59:00Z',
        'markets': [market('<-25k', None, None, last=0.05), market('-25k to 0', 0.04, 0.06), market('0 to 25k', 0.2, 0.22),
                    market('25k to 50k', 0.12, 0.13), market('50k to 75k', 0.16, 0.17), market('75k to 100k', 0.13, 0.15),
                    market('100k+', 0.31, 0.33)]}
FED = [{'slug': 'fed-decision-in-october', 'title': 'Fed Decision in October?', 'endDate': '2026-10-29T03:59:00Z',
        'markets': [market('50+ bps decrease', None, 0.001), market('25 bps decrease', 0.002, 0.003),
                    market('No change', 0.93, 0.94), market('25 bps increase', 0.06, 0.07),
                    market('50+ bps increase', 0.003, 0.004), market('Retired', 0.5, 0.6, closed=True)]},
       {'slug': 'fed-decision-in-december', 'title': 'Fed Decision in December?', 'endDate': '2026-12-10T04:59:00Z',
        'markets': [market('No change', 0.22, 0.23), market('25 bps increase', 0.73, 0.74), market('25 bps decrease', 0.01, 0.02)]}]
BY_SLUG = {'us-monthly-inflation': [CPI], 'jobs-added': [JOBS], 'fomc': FED, 'gdp-quarterly': [], 'unemployment': []}


def gamma(url):
    return BY_SLUG[url.split('series_slug=')[1].split('&')[0]]


class Buckets(unittest.TestCase):
    def test_bucket_labels(self):
        self.assertEqual(polymacro.bounds('≤3.8%'), ('at_most', None, 3.8))
        self.assertEqual(polymacro.bounds('<-25k'), ('below', None, -25.0))
        self.assertEqual(polymacro.bounds('-25k to 0'), ('range', -25.0, 0.0))
        self.assertEqual(polymacro.bounds('0.5–1.0%'), ('range', 0.5, 1.0))
        self.assertEqual(polymacro.bounds('100k+'), ('at_least', 100.0, None))
        self.assertEqual(polymacro.bounds('≥3.0%'), ('at_least', 3.0, None))
        self.assertEqual(polymacro.bounds('0.3%'), ('point', 0.3, 0.3))
        self.assertIsNone(polymacro.bounds('No change'))

    def test_the_median_inside_the_bucket_that_crosses_one_half(self):
        # point buckets cover half a step either side: 0.1 + 0.2 = 0.3 below 0.25, then 0.4 over [0.25, 0.35]
        self.assertEqual(polymacro.median([('≤0.1%', 0.1), ('0.2%', 0.2), ('0.3%', 0.4), ('0.4%', 0.2), ('≥0.5%', 0.1)]), 0.3)
        self.assertEqual(polymacro.median([('<0.5%', 0.1), ('0.5–1.0%', 0.2), ('≥1.0%', 0.7)]), 1.0)  # an open top bucket
        self.assertEqual(polymacro.median([('0 to 25k', 0.5), ('25k to 50k', 0.5)]), 25.0)
        self.assertIsNone(polymacro.median([('No change', 1.0)]))

    def test_a_release_reads_as_buckets_its_top_outcome_and_central_in_kalshi_units(self):
        o = polymacro.odds(JOBS, 1000, '2026-10-23T11:00:00Z')
        self.assertEqual((o['outcome'], o['p']), ('100k+', 0.302))  # 0.32 over the mids' sum, 1.06
        self.assertAlmostEqual(sum(b['p'] for b in o['buckets']), 1.0, places=2)
        self.assertEqual(o['buckets'][0], {'outcome': '<-25k', 'p': 0.047})  # no book: its last price, 0.05, scaled
        self.assertTrue(60000 < o['central'] < 75000)  # in persons, like Kalshi's payrolls ladder
        self.assertEqual((o['url'], o['source'], o['as_of']),
                         ('https://polymarket.com/event/how-many-jobs-added-in-october-2026', polymacro.SOURCE,
                          '2026-10-23T11:00:00Z'))
        f = polymacro.odds(FED[0], 1, 'now', fed=True)
        self.assertEqual((f['hold'], f['cut'], f['hike']), (0.929, 0.003, 0.068))  # the closed market is left out
        self.assertIsNone(f['central'])


class Joins(unittest.TestCase):
    def test_a_calendar_row_gets_the_matching_polymarket_event(self):
        rows = [{'label': 'CPI', 'estimates': [{'series': 'KXCPI', 'close_at': '2026-11-10T13:25:00Z'}]},
                {'label': 'GDP', 'estimates': [{'series': 'KXGDP', 'close_at': '2026-10-29T12:25:00Z'}]},  # nothing listed
                {'label': 'Claims', 'estimates': [{'series': 'KXJOBLESSCLAIMS', 'close_at': '2026-10-29T12:25:00Z'}]},
                {'label': 'Minutes', 'estimates': []}]
        polymacro.attach(rows, NOW, gamma)
        self.assertEqual(rows[0]['polymarket']['event'], 'october-inflation-us-monthly')
        self.assertIs(rows[0]['polymarket'], rows[0]['estimates'][0]['polymarket'])
        self.assertEqual(rows[0]['polymarket']['central'], 0.282)
        self.assertEqual([r['polymarket'] for r in rows[1:]], [None, None, None])
        far = [{'estimates': [{'series': 'KXCPI', 'close_at': '2026-12-10T13:25:00Z'}]}]  # next month's release
        self.assertIsNone(polymacro.attach(far, NOW, gamma)[0]['polymarket'])

    def test_a_failed_read_is_no_odds(self):
        def down(url):
            raise OSError('down')
        self.assertEqual(polymacro.events('KXCPI', NOW, down), [])
        self.assertEqual(polymacro.events('KXJOBLESSCLAIMS', NOW, gamma), [])  # not on Polymarket

    def test_the_merged_calendar_carries_the_field(self):
        rows = intel.merge_calendar([], [{'series': 'KXCPI', 'label': 'CPI', 'event': 'KXCPI-26OCT',
                                          'close_at': '2026-11-10T13:25:00Z', 'odds': []}], NOW)
        self.assertEqual(tuple(rows[0]), intel.CALENDAR_FIELDS)
        self.assertIsNone(rows[0]['polymarket'])

    def test_each_fed_meeting_carries_polymarket_beside_kalshi(self):
        def kalshi(url):
            if '/events?' in url:
                return {'events': [{'event_ticker': 'KXFEDDECISION-26OCT', 'title': 'Fed decision in Oct 2026?'},
                                   {'event_ticker': 'KXFEDDECISION-26JUN', 'title': 'Fed decision in Jun 2027?'}]}
            close = '2026-10-28T17:59:00Z' if '26OCT' in url else '2027-06-16T17:59:00Z'
            event = url.split('event_ticker=')[1].split('&')[0]
            return {'markets': [{'ticker': f'{event}-H0', 'yes_bid_dollars': '0.9', 'yes_ask_dollars': '0.92', 'close_time': close}]}
        r = fed.read(lambda url: '{"events": []}', now=NOW, kalshi=kalshi, polymarket=gamma)
        oct_, jun = r['implied_path']
        self.assertEqual((oct_['polymarket']['event'], oct_['polymarket']['hold']), ('fed-decision-in-october', 0.929))
        self.assertIsNone(jun['polymarket'])  # no Polymarket event that far out
        self.assertIn('meeting: hold 100%, cut 0%, hike 0%; Polymarket hold 93%, cut <1%, hike 7% (as of', fed.brief_text(r)[1])
        alone = fed.read(lambda url: '{"events": []}', now=NOW, kalshi=kalshi)
        self.assertIsNone(alone['implied']['polymarket'])


if __name__ == '__main__':
    unittest.main()

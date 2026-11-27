"""The past week's releases (lab.macro.releases): actual against Kalshi's central, and the surprise. No network."""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from lab.macro import releases

NOW = datetime(2026, 10, 16, 12, 0, tzinfo=timezone.utc)
CPI = {'key': 'cpi', 'label': 'CPI', 'reference': 'September 2026', 'agency': 'BLS', 'kalshi_series': ['KXCPI'],
       'at': '2026-10-14T12:30:00Z', 'source_url': 'https://www.bls.gov/schedule/news_release/cpi.htm'}
CLAIMS = {'key': 'claims', 'label': 'Jobless claims', 'reference': None, 'agency': 'DOL', 'kalshi_series': ['KXJOBLESSCLAIMS'],
          'at': '2026-10-15T12:30:00Z', 'source_url': 'https://fred.stlouisfed.org/releases/calendar?rid=180&y=2026'}
MINUTES = {'key': 'fomc_minutes', 'label': 'FOMC minutes', 'reference': None, 'agency': 'Federal Reserve', 'kalshi_series': [],
           'at': '2026-10-09T18:00:00Z', 'source_url': 'https://www.federalreserve.gov/'}
OLD = {**CPI, 'at': '2026-09-11T12:30:00Z'}


def market(event, strike, last, close, settled, kind='greater', bid=0.0, ask=1.0):
    return {'event_ticker': event, 'floor_strike': strike, 'strike_type': kind, 'last_price_dollars': f'{last:.4f}',
            'close_time': close, 'expiration_value': settled, 'yes_bid_dollars': f'{bid:.4f}', 'yes_ask_dollars': f'{ask:.4f}'}


MARKETS = {
    'KXCPI-26SEP': [market('KXCPI-26SEP', s, p, '2026-10-14T12:29:00Z', '0.6')
                    for s, p in ((0.2, 0.95), (0.3, 0.70), (0.4, 0.30), (0.5, 0.40), (0.6, 0.05))],
    'KXCPI-26AUG': [market('KXCPI-26AUG', 0.3, 0.5, '2026-09-11T12:29:00Z', '0.4')],
    'KXJOBLESSCLAIMS-26OCT15': [market('KXJOBLESSCLAIMS-26OCT15', s, p, '2026-10-15T12:25:00Z', '199,000', 'greater_or_equal')
                                for s, p in ((190000, 0.59), (195000, 0.41), (200000, 0.22))],
}


def get(url):
    if '/events?' in url:
        series = url.split('series_ticker=')[1].split('&')[0]
        return {'events': [{'event_ticker': e} for e in MARKETS if e.startswith(series + '-')]}
    return {'markets': MARKETS[url.split('event_ticker=')[1].split('&')[0]]}


class Releases(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def recent(self, **kw):
        return releases.recent(NOW, get=kw.pop('get', get), releases=[CPI, CLAIMS, MINUTES, OLD], live_dir=self.dir, **kw)

    def test_the_week_newest_first_with_the_surprise_from_last_trades(self):
        rows = self.recent()
        json.dumps(rows)
        self.assertEqual([r['label'] for r in rows], ['Jobless claims', 'CPI', 'FOMC minutes'])  # September's CPI is out of the week
        self.assertTrue(all(tuple(r) == releases.FIELDS for r in rows))
        claims, cpi, minutes = rows
        # the 0.4 strike's stale trade (0.30 below 0.5's 0.40) is pooled: the curve crosses one half at 0.357
        self.assertEqual((cpi['actual'], cpi['actual_text'], cpi['consensus'], cpi['surprise'], cpi['surprise_unit']),
                         (0.6, '0.6', 0.357, 0.243, 'pp'))
        self.assertEqual((cpi['consensus_source'], cpi['event'], cpi['as_of'], cpi['period'], cpi['source']),
                         ('Kalshi last trades at close', 'KXCPI-26SEP', '2026-10-14T12:29:00Z', 'September 2026', 'BLS'))
        self.assertEqual((claims['actual'], claims['consensus'], claims['surprise'], claims['surprise_unit'], claims['consensus_text']),
                         (199.0, 192.5, 6.5, 'k', '192.5k'))  # thousands, from greater_or_equal strikes
        self.assertEqual((minutes['actual'], minutes['consensus'], minutes['event'], minutes['surprise']), (None, None, None, None))

    def test_the_central_read_before_the_release_is_the_consensus(self):
        live = [{'estimates': [{'event': 'KXCPI-26SEP', 'series': 'KXCPI', 'central_value': 0.32, 'central': 'Above 0.3%'}]},
                {'estimates': [{'event': 'KXGDP-X', 'central_value': None}]}]
        releases.remember(live, datetime(2026, 10, 14, 12, 0, tzinfo=timezone.utc), live_dir=self.dir)
        cpi = self.recent()[1]
        self.assertEqual((cpi['consensus'], cpi['consensus_text'], cpi['consensus_source'], cpi['as_of'], cpi['surprise']),
                         (0.32, 'Above 0.3%', 'Kalshi central before the release', '2026-10-14T12:00:00Z', 0.28))
        releases.remember([], datetime(2027, 1, 1, tzinfo=timezone.utc), live_dir=self.dir)  # 60 days on: dropped
        self.assertEqual(json.loads(releases.store_path(self.dir).read_text()), {})

    def test_a_kalshi_failure_leaves_null_numbers(self):
        def down(url):
            raise TimeoutError('429')
        rows = self.recent(get=down)
        self.assertEqual([(r['label'], r['actual'], r['consensus']) for r in rows],
                         [('Jobless claims', None, None), ('CPI', None, None), ('FOMC minutes', None, None)])

    def test_the_median_pools_a_ladder_that_rises_and_needs_a_crossing(self):
        self.assertEqual(releases.median([(4.0, 0.73), (4.1, 0.36), (4.2, 0.08)]), 4.062)
        self.assertIsNone(releases.median([(0, 0.9), (1, 0.8)]))
        self.assertEqual(releases.number('29,000'), 29000.0)
        self.assertEqual(releases.number('4.2%'), 4.2)
        self.assertIsNone(releases.number(None))

    def test_the_route_serves_it(self):
        from terminal import marketdata
        with patch.object(releases, 'recent', return_value=[]):
            status, body = marketdata.handle('/api/releases', '')
        self.assertEqual((status, body['releases']), (200, []))


if __name__ == '__main__':
    unittest.main()

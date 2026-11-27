"""Treasury auctions (lab.macro.auctions): coupon supply ahead and results against their history. No network."""
import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from lab.macro import auctions

NOW = datetime(2026, 10, 14, 20, 0, tzinfo=timezone.utc)


def result(day, term='10-Year', cover=2.5, indirect=70.0, dealers=10.0, **kw):
    return {'auction_date': day, 'security_type': 'Note', 'security_term': term, 'original_security_term': term,
            'bid_to_cover_ratio': str(cover), 'comp_accepted': '100', 'indirect_bidder_accepted': str(indirect),
            'primary_dealer_accepted': str(dealers), 'high_yield': '5.3000', 'offering_amt': '39000000000',
            'reopening': 'No', **kw}


HISTORY = [result(f'2026-0{m}-10') for m in range(3, 9)] + [
    result('2026-07-23', cover=2.0, dealers=30.0, inflation_index_security='Yes'),  # a 10-year TIPS: its own family
    result('2026-10-07', cover=2.8, dealers=3.0, reopening='Yes'),
    result('2026-10-06', term='3-Year', cover=2.3, dealers=20.0),
    result('2026-09-01', term='3-Year'),
]
UPCOMING = [{'auction_date': '2026-10-21', 'security_type': 'Bond', 'security_term': '19-Year 10-Month', 'reopening': 'Yes',
             'offering_amt': 'null'},
            {'auction_date': '2026-10-22', 'security_type': 'Note', 'security_term': '5-Year', 'reopening': 'No',
             'offering_amt': '70000000000'},
            {'auction_date': '2026-10-15', 'security_type': 'Bill', 'security_term': '4-Week'},
            {'auction_date': '2026-11-30', 'security_type': 'Note', 'security_term': '2-Year'}]  # beyond the window


def fetch(url):
    return UPCOMING if 'upcoming_auctions' in url else HISTORY


class Auctions(unittest.TestCase):
    def test_results_against_their_own_history(self):
        r = auctions.read(fetch, now=NOW)
        json.dumps(r)
        self.assertEqual(r['status'], 'ok')
        ten, three = r['recent']
        self.assertEqual((ten['security'], ten['peers'], ten['avg_bid_to_cover'], ten['avg_dealer_pct']),
                         ('10-Year Note (reopening)', 6, 2.5, 10.0))  # the TIPS is not a peer
        self.assertEqual((ten['verdict'], ten['dealer_pct'], ten['indirect_pct']), ('strong', 3.0, 70.0))
        self.assertEqual((three['verdict'], three['peers']), ('weak', 1))
        self.assertIn('bid-to-cover 2.80 (last 6 avg 2.5), dealers 3.0% (avg 10.0%); strong', auctions.text(ten))

    def test_a_result_not_yet_posted_is_skipped_and_never_breaks_the_brief(self):
        pending = result('2026-10-13', cover='null', dealers='null', high_yield='null')
        r = auctions.read(lambda url: UPCOMING if 'upcoming_auctions' in url else HISTORY + [pending], now=NOW)
        self.assertEqual([x['date'] for x in r['recent']], ['2026-10-07', '2026-10-06'])
        row = dict(r['recent'][0], bid_to_cover=None, high_yield=None)
        self.assertIn('high yield n/a, bid-to-cover n/a (last 6', auctions.text(row))
        self.assertTrue(auctions.brief_text(r))

    def test_supply_ahead_lists_coupons_and_counts_bills(self):
        up = auctions.read(fetch, now=NOW)['upcoming']
        self.assertEqual([c['security'] for c in up['coupons']], ['19-Year 10-Month Bond (reopening)', '5-Year Note'])
        self.assertEqual((up['coupons'][0]['size'], up['coupons'][1]['size'], up['bills']), (None, '$70bn', 1))

    def test_a_failure_reads_error_and_the_brief_never_reads_auctions(self):
        def down(url):
            raise OSError('down')
        self.assertEqual(auctions.read(down, now=NOW)['status'], 'error')
        self.assertEqual(auctions.brief_text(auctions.read(down, now=NOW)), [])
        lines = auctions.brief_text(auctions.read(fetch, now=NOW))
        self.assertEqual(lines[-1], 'Coupon auctions ahead: 2026-10-21 19-Year 10-Month Bond (reopening); 2026-10-22 5-Year Note $70bn')
        from lab.desk import brief  # the analyst cited auctions once in 139 posts: the brief leaves them out (2026-10-24)
        with patch.dict('os.environ', {'DESK_COMMIT_SHA': '1'}), patch.object(auctions, 'read', side_effect=AssertionError('read')), \
                patch('lab.macro.board._drivers', return_value=[]), patch.object(brief, '_new_prints', return_value=[]):
            self.assertNotIn('auctions', brief.facts({}, {}, {}, [], [], fed_read={}, prints_read={}, rates_read={}, dollar_read={}))

    def test_the_route_serves_it(self):
        from terminal import marketdata
        with patch.object(auctions, 'read', return_value={'status': 'ok'}):
            self.assertEqual(marketdata.handle('/api/auctions', ''), (200, {'status': 'ok'}))


if __name__ == '__main__':
    unittest.main()

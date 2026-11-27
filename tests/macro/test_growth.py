"""Real-time growth (lab.macro.growth): the weekly economic index, the CFNAI, the recession probability and freight."""
import json
import unittest
from datetime import date, timedelta
from unittest.mock import patch

from lab.macro import growth, flags as macro_flags
from tests.macro.test_credit import fetcher, monthly


def weekly(sid, values, last=date(2026, 10, 17)):
    days = [last - timedelta(weeks=i) for i in range(len(values))][::-1]
    return f'observation_date,{sid}\n' + ''.join(f'{d.isoformat()},{v}\n' for d, v in zip(days, values))


def data(wei=2.0, cfnai=-0.04, ma3=0.01, prob=0.6, ship=102.0):
    return {'WEI': weekly('WEI', [1.5] * 52 + [1.8, 1.9, 2.0, 2.0, wei]),
            'CFNAI': monthly('CFNAI', [0.1, cfnai], last=(2026, 8)),
            'CFNAIMA3': monthly('CFNAIMA3', [0.0, ma3], last=(2026, 8)),
            'RECPROUSM156N': monthly('RECPROUSM156N', [0.9] + [0.5] * 11 + [prob], last=(2026, 8)),
            'FRGSHPUSM649NCIS': monthly('FRGSHPUSM649NCIS', [100.0] * 12 + [ship]),
            'TRUCKD11': monthly('TRUCKD11', [100.0] * 12 + [99.0], last=(2026, 7))}


class Growth(unittest.TestCase):
    def test_an_ordinary_month(self):
        r = growth.read(fetcher(data()))
        json.dumps(r)
        wei, activity, prob, freight = r['read']
        self.assertEqual(wei, 'Weekly economic index 2.00 (week ending 2026-10-17, scaled to GDP growth on a year): near '
                              'trend; +0.20 over 4 weeks')
        self.assertEqual(activity, 'Chicago Fed activity (Aug 2026): CFNAI -0.04, 3-month average +0.01 (zero is trend; '
                                   '-0.70 or lower has marked recessions): at trend')
        self.assertEqual(prob, 'Recession probability (Aug 2026, Chauvet-Piger): 0.6% (0.9% a year ago)')
        self.assertEqual(freight, 'Freight: Cass shipments +2.0% on a year ago (Sep 2026); truck tonnage -1.0% on a year '
                                  'ago (Jul 2026)')
        self.assertEqual(macro_flags._growth(r), [])
        self.assertEqual((len(r['series']['wei']['history']), r['series']['wei']['history'][-1]), (26, ['2026-10-17', 2.0]))
        self.assertIn('above trend', growth.read(fetcher(data(wei=3.3)))['read'][0])

    def test_polymarket_recession_odds_beside_the_model(self):
        def gamma(url):
            self.assertIn('series_slug=us-recession-by', url)
            return [{'slug': 'us-recession-by-end-of-2027', 'title': 'US recession by end of 2027?', 'endDate': '2027-12-31T23:59:00Z',
                     'markets': [{'bestBid': 0.34, 'bestAsk': 0.36, 'volume': '11813.5'}]},
                    {'slug': 'us-recession-by-end-of-2026', 'title': 'US recession by end of 2026?', 'endDate': '2026-12-31T00:00:00Z',
                     'markets': [{'bestBid': 0.07, 'bestAsk': 0.08, 'volume': '2340472.45'}]}]
        r = growth.read(fetcher(data()), polymarket=gamma)
        json.dumps(r)
        near, far = r['recession_markets']
        self.assertEqual((near['question'], near['p'], near['volume'], near['url']),
                         ('US recession by end of 2026?', 0.075, 2340472, 'https://polymarket.com/event/us-recession-by-end-of-2026'))
        self.assertEqual(far['p'], 0.35)
        self.assertTrue(r['read'][-1].startswith('Polymarket prices a US recession by end of 2026 at 8%, by end of 2027 at 35% (as of '))
        self.assertEqual(growth.read(fetcher(data()))['recession_markets'], [])  # tests and CI never read Polymarket

        def down(url):
            raise OSError('down')
        self.assertEqual(len(growth.read(fetcher(data()), polymarket=down)['read']), 4)  # no market line, nothing raised

    def test_a_recession_and_its_flags(self):
        r = growth.read(fetcher(data(wei=-1.2, cfnai=-1.5, ma3=-0.9, prob=45.0, ship=85.0)))
        self.assertIn('pointing to contraction', r['read'][0])
        self.assertIn('recession signal', r['read'][1])
        self.assertIn('45.0% (0.9% a year ago): a warning', r['read'][2])
        self.assertTrue(r['read'][3].endswith(': a freight recession'))
        self.assertEqual([f['what'] for f in macro_flags._growth(r)],
                         ['Weekly economic index -1.20 (week ending 2026-10-17)',
                          'Chicago Fed activity 3-month average -0.90 (Aug 2026)', 'Recession probability 45.0% (Aug 2026)',
                          'Freight shipments -15.0% on a year ago'])
        self.assertEqual(macro_flags.flags(growth_read=r)[0]['source'], 'growth')

    def test_a_failed_series_reads_as_its_own_error(self):
        d = data()
        del d['CFNAI'], d['TRUCKD11']
        r = growth.read(fetcher(d))
        self.assertEqual((r['series']['cfnai']['status'], r['series']['cfnai']['error']), ('error', 'OSError'))
        self.assertIn('(Aug 2026): 3-month average +0.01', r['read'][1])
        self.assertEqual(r['read'][3], 'Freight: Cass shipments +2.0% on a year ago (Sep 2026)')

    def test_the_brief_leaves_it_out(self):
        # The desk analyst never cited this board in 139 posts (2026-10-14..23): the brief does not read it (2026-10-24).
        from lab.desk import brief
        with patch.dict('os.environ', {'DESK_COMMIT_SHA': '', 'DESK_SENTIMENT_LOAD': ''}), \
                patch.object(growth, 'read', side_effect=AssertionError('read')):
            self.assertNotIn('growth', brief.facts({}, {}, {}, [], []))

    def test_the_route_serves_it(self):
        from terminal import marketdata
        with patch.object(growth, 'read', return_value={'read': []}):
            self.assertEqual(marketdata.handle('/api/growth', ''), (200, {'read': []}))


if __name__ == '__main__':
    unittest.main()

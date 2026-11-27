"""Factories and business investment (lab.macro.industry): production, utilization, core orders, regional surveys."""
import json
import unittest
from unittest.mock import patch

from lab.macro import industry, flags as macro_flags


def monthly(sid, values, last=(2026, 9)):
    y, m = last
    months = []
    for _ in values:
        months.append(f'{y:04d}-{m:02d}-01')
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return f'observation_date,{sid}\n' + ''.join(f'{d},{v}\n' for d, v in zip(months[::-1], values))


def data(prod_now=101.0, util=(78.0, 77.0), orders_now=74_000, philly=5.0, empire=-3.0):
    return {'INDPRO': monthly('INDPRO', [100.0] * 12 + [prod_now]),
            'TCU': monthly('TCU', [util[0]] * 12 + [util[1]]),
            'NEWORDER': monthly('NEWORDER', [72_000] * 12 + [orders_now] * 3),
            'GACDFSA066MSFRBPHI': monthly('GACDFSA066MSFRBPHI', [0.0, philly]),
            'GACDISA066MSFRBNY': monthly('GACDISA066MSFRBNY', [0.0, empire])}


def fetcher(d):
    def fetch(sid):
        if sid in d:
            return d[sid]
        raise OSError(sid)
    return fetch


class Industry(unittest.TestCase):
    def test_an_ordinary_month(self):
        r = industry.read(fetcher(data()))
        json.dumps(r)
        prod, orders, surveys = r['read']
        self.assertEqual(prod, 'Industrial production (Sep 2026): +1.0% on a year ago; capacity utilization 77.0% '
                               '(78.0% a year ago, long-run average 79.5%): slack')
        self.assertEqual(orders, 'Core capital goods orders (Sep 2026): 3-month average +2.8% on a year ago; business '
                                 'investment growing')
        self.assertEqual(surveys, 'Regional factory surveys (Sep 2026): Philadelphia Fed +5.0, Empire State -3.0 (above '
                                  'zero: more firms growing); mixed')
        self.assertEqual(macro_flags._industry(r), [])

    def test_a_downturn_and_its_flags(self):
        r = industry.read(fetcher(data(prod_now=97.0, util=(78.0, 80.0), orders_now=66_000, philly=-15.0, empire=-12.0)))
        self.assertIn('-3.0% on a year ago', r['read'][0])
        self.assertNotIn('slack', r['read'][0])
        self.assertIn('-8.3% on a year ago; business investment falling', r['read'][1])
        self.assertIn('contracting', r['read'][2])
        self.assertEqual([f['what'] for f in macro_flags._industry(r)],
                         ['Industrial production -3.0% on a year ago', 'Core capital goods orders -8.3% on a year ago',
                          'Regional factory surveys -15.0 (Philadelphia) and -12.0 (Empire)'])
        self.assertIn('expanding', industry.read(fetcher(data(empire=4.0)))['read'][2])

    def test_a_failed_series_reads_as_its_own_error(self):
        d = data()
        del d['TCU'], d['GACDISA066MSFRBNY']
        r = industry.read(fetcher(d))
        self.assertEqual((r['series']['utilization']['status'], r['series']['utilization']['error']), ('error', 'OSError'))
        self.assertEqual(r['read'][0], 'Industrial production (Sep 2026): +1.0% on a year ago')
        self.assertIn('Philadelphia Fed +5.0 (above zero', r['read'][2])

    def test_the_brief_leaves_it_out(self):
        # The desk analyst never cited this board in 139 posts (2026-10-14..23): the brief does not read it (2026-10-24).
        from lab.desk import brief
        with patch.dict('os.environ', {'DESK_COMMIT_SHA': '', 'DESK_SENTIMENT_LOAD': ''}), \
                patch.object(industry, 'read', side_effect=AssertionError('read')):
            self.assertNotIn('industry', brief.facts({}, {}, {}, [], []))

    def test_the_route_serves_it(self):
        from terminal import marketdata
        with patch.object(industry, 'read', return_value={'read': []}):
            self.assertEqual(marketdata.handle('/api/industry', ''), (200, {'read': []}))


if __name__ == '__main__':
    unittest.main()

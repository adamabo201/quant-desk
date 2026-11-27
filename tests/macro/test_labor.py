"""The labor market beneath payrolls (lab.macro.labor): the Sahm rule, claims against a year ago and JOLTS. No network."""
import json
import unittest
from datetime import date, timedelta
from unittest.mock import patch

from lab.macro import labor


def weekly(sid, values, end=date(2026, 10, 3)):
    days = [end - timedelta(weeks=i) for i in range(len(values))][::-1]
    return f'observation_date,{sid}\n' + ''.join(f'{d.isoformat()},{v}\n' for d, v in zip(days, values))


def monthly(sid, values, last=(2026, 8)):
    y, m = last
    months = []
    for _ in values:
        months.append(f'{y:04d}-{m:02d}-01')
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return f'observation_date,{sid}\n' + ''.join(f'{d},{v}\n' for d, v in zip(months[::-1], values))


def data(sahm=0.0, initial_now=200_000, continuing_now=1_700_000):
    return {'SAHMREALTIME': monthly('SAHMREALTIME', [0.1, sahm], last=(2026, 9)),
            'ICSA': weekly('ICSA', [200_000] * 56 + [initial_now] * 4),
            'CCSA': weekly('CCSA', [1_700_000] * 56 + [continuing_now] * 4),
            'JTSJOL': monthly('JTSJOL', [7500] + [7200] * 11 + [7000]),
            'UNEMPLOY': monthly('UNEMPLOY', [7500] + [7000] * 11 + [7000]),
            'JTSQUR': monthly('JTSQUR', [2.1] + [2.0] * 11 + [1.9])}


def fetcher(d):
    def fetch(sid):
        if sid in d:
            return d[sid]
        raise OSError(sid)
    return fetch


class Labor(unittest.TestCase):
    def test_a_steady_market(self):
        r = labor.read(fetcher(data()))
        json.dumps(r)
        sahm, claims, jolts = r['read']
        self.assertEqual(sahm, 'Sahm rule 0.00 (Sep 2026): no recession signal (triggers at 0.50)')
        self.assertEqual(claims, 'Claims (4-week averages, week ending 2026-10-03): initial 200k (+0.0% on a year ago), '
                                 'continuing 1.70m (+0.0%); steady')
        self.assertEqual(jolts, 'Openings per unemployed 1.00 (Aug 2026, 1.00 a year earlier): balanced; quits rate 1.9% '
                                '(from 2.1%)')

    def test_slow_hiring_layoffs_and_the_sahm_trigger(self):
        r = labor.read(fetcher(data(sahm=0.53, continuing_now=1_900_000)))
        self.assertIn('triggered', r['read'][0])
        self.assertIn('low firing but slow hiring', r['read'][1])
        r = labor.read(fetcher(data(sahm=0.35, initial_now=240_000)))
        self.assertIn('rising toward its 0.50 trigger', r['read'][0])
        self.assertIn('+20.0% on a year ago', r['read'][1])
        self.assertIn('layoffs rising', r['read'][1])
        r = labor.read(fetcher(data(initial_now=170_000, continuing_now=1_500_000)))
        self.assertIn('improving', r['read'][1])

    def test_a_failed_series_reads_as_its_own_error(self):
        d = data()
        del d['JTSJOL']
        r = labor.read(fetcher(d))
        self.assertEqual((r['series']['openings']['status'], r['series']['openings']['error']), ('error', 'OSError'))
        self.assertIsNone(r['jolts'])
        self.assertEqual(len(r['read']), 2)

    def test_the_brief_leaves_it_out(self):
        # The desk analyst never cited this board in 139 posts (2026-10-14..23): the brief does not read it (2026-10-24).
        from lab.desk import brief
        with patch.dict('os.environ', {'DESK_COMMIT_SHA': '', 'DESK_SENTIMENT_LOAD': ''}), \
                patch.object(labor, 'read', side_effect=AssertionError('read')):
            self.assertNotIn('labor', brief.facts({}, {}, {}, [], []))

    def test_the_route_serves_it(self):
        from terminal import marketdata
        with patch.object(labor, 'read', return_value={'read': []}):
            self.assertEqual(marketdata.handle('/api/labor', ''), (200, {'read': []}))


if __name__ == '__main__':
    unittest.main()

"""Financial conditions and stress (lab.macro.conditions): the NFCI, adjusted NFCI and St. Louis stress. No network."""
import json
import unittest
from datetime import date, timedelta
from unittest.mock import patch

from lab.macro import conditions, flags as macro_flags


def weekly(sid, values, end=date(2026, 10, 9)):
    days = [end - timedelta(weeks=i) for i in range(len(values))][::-1]
    return f'observation_date,{sid}\n' + ''.join(f'{d.isoformat()},{v}\n' for d, v in zip(days, values))


def data(nfci_path=(-0.5,) * 5, anfci=-0.4, stress=-0.6):
    return {'NFCI': weekly('NFCI', [-0.4 - 0.002 * i for i in range(48)] + list(nfci_path)),
            'ANFCI': weekly('ANFCI', [anfci] * 53), 'STLFSI4': weekly('STLFSI4', [-0.5] * 52 + [stress])}


def fetcher(d):
    def fetch(sid):
        if sid in d:
            return d[sid]
        raise OSError(sid)
    return fetch


class Conditions(unittest.TestCase):
    def test_loose_conditions(self):
        r = conditions.read(fetcher(data()))
        json.dumps(r)
        nfci, stress = r['read']
        self.assertEqual(nfci, 'Financial conditions (NFCI -0.50, week ending 2026-10-09): loose; +0.00 over 4 weeks; '
                               'tighter than 4% of the past year; adjusted for the economy -0.40 (looser than the cycle '
                               'implies)')
        self.assertEqual(stress, 'Financial stress (St. Louis Fed -0.60, week ending 2026-10-09): below normal; '
                                 '-0.10 over 4 weeks')
        self.assertEqual(macro_flags._conditions(r), [])

    def test_tightening_and_stress_flagged(self):
        r = conditions.read(fetcher(data(nfci_path=(-0.3, -0.25, -0.2, -0.15, -0.1), anfci=0.2, stress=1.4)))
        self.assertIn('looser than average; +0.20 over 4 weeks: tightening fast; tighter than 100% of the past year', r['read'][0])
        self.assertIn('tighter than the cycle implies', r['read'][0])
        self.assertIn('elevated', r['read'][1])
        self.assertEqual([f['what'] for f in macro_flags._conditions(r)],
                         ['Financial conditions (NFCI) +0.20 over 4 weeks', 'St. Louis Fed financial stress +1.40'])
        r = conditions.read(fetcher(data(nfci_path=(0.1,) * 5)))
        self.assertIn('tighter than average', r['read'][0])
        self.assertEqual(macro_flags._conditions(r)[0]['why'], 'tighter than the historical average')

    def test_a_failed_series_reads_as_its_own_error(self):
        d = data()
        del d['ANFCI']
        r = conditions.read(fetcher(d))
        self.assertEqual((r['series']['anfci']['status'], r['series']['anfci']['error']), ('error', 'OSError'))
        self.assertNotIn('adjusted', r['read'][0])

    def test_the_brief_leaves_it_out(self):
        # The desk analyst never cited this board in 139 posts (2026-10-14..23): the brief does not read it (2026-10-24).
        from lab.desk import brief
        with patch.dict('os.environ', {'DESK_COMMIT_SHA': '', 'DESK_SENTIMENT_LOAD': ''}), \
                patch.object(conditions, 'read', side_effect=AssertionError('read')):
            self.assertNotIn('conditions', brief.facts({}, {}, {}, [], []))

    def test_the_route_serves_it(self):
        from terminal import marketdata
        with patch.object(conditions, 'read', return_value={'read': []}):
            self.assertEqual(marketdata.handle('/api/conditions', ''), (200, {'read': []}))


if __name__ == '__main__':
    unittest.main()

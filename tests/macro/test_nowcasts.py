"""Public macro nowcasts (lab.macro.nowcasts): the Cleveland Fed's inflation nowcast and GDPNow, each read on its own. No
network."""
import json
import unittest
from unittest.mock import patch

from lab.macro import nowcasts


def series(name, points):
    return {'seriesname': name, 'data': [{'value': '' if v is None else str(v),
                                          'tooltext': f"{name}{{br}}{md}{{br}}{'' if v is None else v}{{br}}"}
                                         for md, v in points]}


def chart(month, rows):
    return {'chart': {'subcaption': month}, 'dataset': [series(n, p) for n, p in rows]}


MONTH = [
    chart('2025-10', [('CPI Inflation', [('10/01', 0.2), ('01/21', 0.18)])]),  # never released (the shutdown)
    chart('2026-9', [('CPI Inflation', [('09/01', 0.26), ('10/13', 0.53), ('10/14', None)]),
                     ('Core CPI Inflation', [('09/01', 0.19), ('10/13', 0.2)]),
                     ('Actual CPI Inflation', [('09/01', None), ('10/14', 0.649)]),
                     ('Actual Core CPI Inflation', [('10/14', 0.335)])]),
    chart('2026-10', [('CPI Inflation', [('10/01', 0.25), ('10/14', 0.278)]),
                      ('PCE Inflation', [('10/01', 0.27), ('10/14', 0.281)]),
                      ('Actual CPI Inflation', [('10/14', None)])]),
]
MONTH[1]['dataset'] += [series('PCE Inflation', [('09/01', 0.3), ('10/14', 0.467)]),
                        series('Core PCE Inflation', [('10/14', 0.276)])]
MONTH[0]['dataset'] += [series('Actual PCE Inflation', [('12/05', 0.2)])]
_ = [
]
YEAR = [chart('2026-10', [('CPI Inflation', [('10/14', 3.78)])])]
GDP = 'observation_date,GDPNOW\n2026-04-01,1.54\n2026-07-01,3.5862\n'


def fetch(url):
    if url == nowcasts.GDPNOW:
        return GDP
    return json.dumps(MONTH if 'nowcast_month' in url else YEAR)


class Nowcasts(unittest.TestCase):
    def test_pending_months_and_the_last_miss(self):
        out = nowcasts.read(fetch)
        json.dumps(out)
        inf = out['inflation']
        self.assertEqual(inf['status'], 'ok')
        self.assertEqual(inf['pending'], [{'month': '2026-10', 'cpi': {'mom': 0.278, 'yoy': 3.78}, 'as_of': '2026-10-14',
                                           'pce': {'mom': 0.281}}])
        last = inf['last_release']
        self.assertEqual((last['month'], last['released']), ('2026-09', '2026-10-14'))
        self.assertEqual(last['cpi']['mom'], {'actual': 0.649, 'nowcast': 0.53, 'miss': 0.119})
        self.assertEqual(last['core_cpi']['mom']['nowcast'], 0.2)

    def test_gdpnow_names_the_quarter(self):
        g = nowcasts.read(fetch)['gdp']
        self.assertEqual((g['quarter'], g['saar_pct'], g['previous_quarter']), ('2026-Q3', 3.59, '2026-Q2'))
        self.assertIsNone(nowcasts.gdp(''))

    def test_a_failed_part_does_not_sink_the_other(self):
        def half(url):
            if url == nowcasts.GDPNOW:
                raise OSError('down')
            return fetch(url)
        out = nowcasts.read(half)
        self.assertEqual((out['inflation']['status'], out['gdp']['status']), ('ok', 'error'))

    def test_pce_waits_for_its_own_release(self):
        nxt = nowcasts.read(fetch)['inflation']['pce_next']
        self.assertEqual((nxt['month'], nxt['pce'], nxt['core_pce']['mom']), ('2026-09', {'mom': 0.467}, 0.276))

    def test_a_release_gets_its_nowcast_in_words(self):
        nc = nowcasts.read(fetch)
        self.assertEqual(nowcasts.for_release('CPI (Oct)', nc),
                         'Cleveland Fed nowcast for 2026-10: CPI +0.28% m/m (3.8% y/y) (as of 2026-10-14)')
        self.assertIn('PCE +0.47% m/m, core PCE +0.28% m/m', nowcasts.for_release('Personal Income and Outlays', nc))
        self.assertEqual(nowcasts.for_release('GDP (advance)', nc), 'GDPNow 2026-Q3: 3.6% SAAR (Atlanta Fed)')
        self.assertIsNone(nowcasts.for_release('PPI', nc))
        self.assertIsNone(nowcasts.for_release('CPI', {'inflation': {'status': 'error'}}))

    def test_the_brief_puts_the_nowcast_beside_the_release(self):
        from lab.desk import brief
        intel = {'calendar': [{'label': 'CPI', 'at': '2026-11-13T13:30:00Z', 'central': '0.3%'},
                              {'label': 'Jobless claims', 'at': '2026-11-13T13:30:00Z'}]}
        f = brief.facts(intel, {}, {}, [], [], nowcast=nowcasts.read(fetch))
        self.assertIn('Cleveland Fed nowcast for 2026-10', f['calendar'][0]['nowcast'])
        self.assertNotIn('nowcast', f['calendar'][1])
        why = brief.compose(f)['watch'][0]['why']
        self.assertTrue(why.startswith('Cleveland Fed nowcast') and why.endswith("Kalshi's central estimate: 0.3%"), why)
        with patch.dict('os.environ', {'DESK_COMMIT_SHA': '', 'DESK_SENTIMENT_LOAD': ''}), \
                patch.object(nowcasts, 'read', side_effect=AssertionError('read')):
            self.assertNotIn('nowcast', brief.facts(intel, {}, {}, [], [])['calendar'][0])

    def test_a_failed_read_is_kept_briefly(self):
        nowcasts._CACHE.clear()
        with patch.object(nowcasts, '_get', side_effect=OSError('down')) as get:
            nowcasts.read()
            nowcasts.read()
        self.assertEqual(get.call_count, 2)  # the first Cleveland file and GDPNow, once each: no retry
        hit = nowcasts._CACHE['nowcasts'][0]
        self.assertLess(hit, __import__('time').time() - nowcasts.TTL + nowcasts.FAIL_TTL + 1)
        nowcasts._CACHE.clear()

    def test_the_route_serves_it(self):
        from terminal import marketdata
        with patch.object(nowcasts, 'read', return_value={'gdp': {}}):
            self.assertEqual(marketdata.handle('/api/nowcasts', ''), (200, {'gdp': {}}))


if __name__ == '__main__':
    unittest.main()

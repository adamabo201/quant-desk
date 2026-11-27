"""The dollar and commodities (lab.macro.dollar): FX, oil, gas, copper and the ECB, with flags. No network."""
import json
import unittest
from datetime import date, timedelta
from unittest.mock import patch

from lab.macro import dollar, flags as macro_flags


def daily(sid, values, end=date(2026, 10, 16)):
    days = [end - timedelta(days=i) for i in range(len(values))][::-1]
    return f'observation_date,{sid}\n' + ''.join(f'{d.isoformat()},{v}\n' for d, v in zip(days, values))


def monthly(sid, values, last=(2026, 7)):
    y, m = last
    months = []
    for _ in values:
        months.append(f'{y:04d}-{m:02d}-01')
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return f'observation_date,{sid}\n' + ''.join(f'{d},{v}\n' for d, v in zip(months[::-1], values))


def path(start, end, n=260):
    """``n`` sessions rising (or falling) evenly from ``start`` to ``end``, then flat for the last month."""
    return [round(start + (end - start) * min(i, n - 22) / (n - 22), 4) for i in range(n)]


def data(dollar_last=120.0, wti_week=(80.0, 80.0), ecb=(2.25, 2.5)):
    return {'DTWEXBGS': daily('DTWEXBGS', [120.0] * 259 + [dollar_last]),
            'DEXUSEU': daily('DEXUSEU', [1.10] * 260), 'DEXJPUS': daily('DEXJPUS', [150.0] * 260),
            'DCOILWTICO': daily('DCOILWTICO', [80.0] * 254 + [wti_week[0]] + [80.0] * 4 + [wti_week[1]]),
            'DCOILBRENTEU': daily('DCOILBRENTEU', path(70.0, 85.0)),
            'DHHNGSP': daily('DHHNGSP', [3.0] * 260),
            'PCOPPUSDM': monthly('PCOPPUSDM', [9000] + [9500] * 11 + [9900]),
            'ECBDFR': daily('ECBDFR', [ecb[0]] * 150 + [ecb[1]] * 10)}


def fetcher(d):
    def fetch(sid):
        if sid in d:
            return d[sid]
        raise OSError(sid)
    return fetch


class Dollar(unittest.TestCase):
    def test_an_ordinary_day(self):
        r = dollar.read(fetcher(data()))
        json.dumps(r)
        fx, oil, gas, copper, ecb = r['read']
        self.assertEqual(fx, 'Dollar: broad index 120.00 on 2026-10-16 (+0.0% on the week, +0.0% on the month), flat; '
                             'EUR/USD 1.1 (+0.0% on the month), USD/JPY 150 (+0.0% on the month)')
        self.assertEqual(oil, 'Oil (2026-10-16): WTI $80.00 (+0.0% on the week, +0.0% on the month); Brent $85.00 '
                              '(+0.0% on the week, +0.0% on the month), at the top of its year; Brent over WTI $5.00')
        self.assertEqual(gas, 'Natural gas (Henry Hub) $3.00 (+0.0% on the week, +0.0% on the month)')
        self.assertEqual(copper, 'Copper $9,900/t (Jul 2026, +10.0% on a year ago): global industrial demand firm')
        self.assertEqual(ecb, 'ECB deposit rate 2.50% (+25bp over three months: hiking)')
        self.assertEqual([f['what'] for f in macro_flags._dollar(r)], ['Highs of the past year: Brent 85.00'])

    def test_a_dollar_surge_and_an_oil_spike_are_flagged(self):
        r = dollar.read(fetcher(data(dollar_last=126.0, wti_week=(80.0, 92.0), ecb=(2.5, 2.5))))
        self.assertIn('strengthening fast, at the top of its year', r['read'][0])
        self.assertIn('WTI $92.00 (+15.0% on the week', r['read'][1])
        self.assertIn(': a spike this week', r['read'][1])
        self.assertEqual(r['read'][4], 'ECB deposit rate 2.50% (+0bp over three months)')
        what = [f['what'] for f in macro_flags._dollar(r)]
        self.assertEqual(what[:2], ['Broad dollar +5.0% on the month', 'WTI crude +15.0% this week (2026-10-16)'])
        self.assertIn('Highs of the past year: broad dollar 126.00, WTI 92.00, Brent 85.00', what)

    def test_a_failed_series_reads_as_its_own_error(self):
        d = data()
        del d['DCOILWTICO'], d['PCOPPUSDM']
        r = dollar.read(fetcher(d))
        self.assertEqual((r['series']['wti']['status'], r['series']['wti']['error']), ('error', 'OSError'))
        self.assertNotIn('Brent over WTI', r['read'][1])
        self.assertEqual(len(r['read']), 4)

    def test_the_brief_and_the_board_read_it_and_tests_never_fetch(self):
        r = dollar.read(fetcher(data()))
        from lab.desk import brief
        from lab.macro import board as macro
        self.assertEqual(brief.facts({}, {}, {}, [], [], dollar_read=r)['dollar'], r['read'])
        with patch.dict('os.environ', {'DESK_COMMIT_SHA': '', 'DESK_SENTIMENT_LOAD': ''}), \
                patch.object(dollar, 'read', side_effect=AssertionError('read')):
            self.assertEqual(brief.facts({}, {}, {}, [], [])['dollar'], [])
        board = macro.read({'dollar': r})
        self.assertEqual({s['key']: s['lines'] for s in board['sections']}['dollar'], r['read'])
        self.assertIn("Highs of the past year: Brent 85.00: above 95% of their past year's readings (dollar)", board['flags'])

    def test_the_route_serves_it(self):
        from terminal import marketdata
        with patch.object(dollar, 'read', return_value={'read': []}):
            self.assertEqual(marketdata.handle('/api/dollar', ''), (200, {'read': []}))


if __name__ == '__main__':
    unittest.main()

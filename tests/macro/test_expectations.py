"""Inflation expectations (lab.macro.expectations): market, model and survey, with the read by rule. No network."""
import json
import unittest
from datetime import date, timedelta
from unittest.mock import patch

from lab.macro import expectations


def daily(sid, values, end=date(2026, 10, 14)):
    days = [end - timedelta(days=i) for i in range(len(values))][::-1]
    return f'observation_date,{sid}\n' + ''.join(f'{d.isoformat()},{v}\n' for d, v in zip(days, values))


def monthly(sid, values, last=(2026, 10)):
    y, m = last
    months = []
    for _ in values:
        months.append(f'{y:04d}-{m:02d}-01')
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return f'observation_date,{sid}\n' + ''.join(f'{d},{v}\n' for d, v in zip(months[::-1], values))


def data(fwd_last=2.34, one=(2.66, 2.98), mich=(4.2, 4.0)):
    return {'T5YIE': daily('T5YIE', [2.4] * 30 + [2.36]),
            'T5YIFR': daily('T5YIFR', [2.34] * 30 + [fwd_last]),
            'EXPINF1YR': monthly('EXPINF1YR', list(one)), 'EXPINF10YR': monthly('EXPINF10YR', [2.58, 2.73]),
            'MICH': monthly('MICH', list(mich), last=(2026, 8))}


def fetcher(d):
    def fetch(sid):
        if sid in d:
            return d[sid]
        raise OSError(sid)
    return fetch


class Expectations(unittest.TestCase):
    def test_anchored_alike_and_consumers_above_markets(self):
        r = expectations.read(fetcher(data()))
        json.dumps(r)
        anchor, term, consumers = r['read']
        self.assertEqual(anchor, "Long-run: 5y5y forward 2.34%, anchored near the Fed's target")
        self.assertEqual(term, 'Term: Cleveland Fed 1-year 2.98% (from 2.66%) vs 10-year 2.73% (Oct 2026), '
                               'near-term and long run alike')
        self.assertIn('Michigan year-ahead 4.0% (Aug 2026, from 4.2%), 1.6 points above the 5-year breakeven', consumers)
        s = r['series']
        self.assertEqual((s['breakeven_5y']['change_1m_bp'], s['michigan_1y']['period']), (-4, 'Aug 2026'))

    def test_drift_above_the_band_and_a_near_term_scare(self):
        r = expectations.read(fetcher(data(fwd_last=2.7, one=(2.6, 3.2), mich=(2.9, 3.0))))
        anchor, term, consumers = r['read']
        self.assertIn('above the band', anchor)
        self.assertIn('but drifting up (+36bp on the month)', anchor)
        self.assertIn('a scare markets see as temporary', term)
        self.assertNotIn('breakeven', consumers)

    def test_a_failed_series_reads_as_its_own_error(self):
        d = data()
        del d['EXPINF10YR']
        r = expectations.read(fetcher(d))
        self.assertEqual((r['series']['cleveland_10y']['status'], r['series']['cleveland_10y']['error']), ('error', 'OSError'))
        self.assertEqual(len(r['read']), 2)

    def test_the_brief_leaves_it_out(self):
        # The desk analyst never cited this board in 139 posts (2026-10-14..23): the brief does not read it (2026-10-24).
        from lab.desk import brief
        with patch.dict('os.environ', {'DESK_COMMIT_SHA': '', 'DESK_SENTIMENT_LOAD': ''}), \
                patch.object(expectations, 'read', side_effect=AssertionError('read')):
            self.assertNotIn('expectations', brief.facts({}, {}, {}, [], []))

    def test_the_route_serves_it(self):
        from terminal import marketdata
        with patch.object(expectations, 'read', return_value={'read': []}):
            self.assertEqual(marketdata.handle('/api/expectations', ''), (200, {'read': []}))


if __name__ == '__main__':
    unittest.main()

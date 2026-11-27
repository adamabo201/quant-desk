"""Housing and the household (lab.macro.consumer): permits, real spending, the cushion and sentiment. No network."""
import json
import unittest
from datetime import date, timedelta
from unittest.mock import patch

from lab.macro import consumer, flags as macro_flags


def weekly(sid, values, end=date(2026, 10, 8)):
    days = [end - timedelta(weeks=i) for i in range(len(values))][::-1]
    return f'observation_date,{sid}\n' + ''.join(f'{d.isoformat()},{v}\n' for d, v in zip(days, values))


def periodic(sid, values, last=(2026, 8), step=1):
    y, m = last
    months = []
    for _ in values:
        months.append(f'{y:04d}-{m:02d}-01')
        m -= step
        if m < 1:
            y, m = y - 1, m + 12
    return f'observation_date,{sid}\n' + ''.join(f'{d},{v}\n' for d, v in zip(months[::-1], values))


def data(permits_now=1400, retail_now=230_000, saving=4.6, delinq=(3.0, 3.1), mich=(70.0, 58.0)):
    return {'PERMIT': periodic('PERMIT', [1400] * 12 + [permits_now] * 3),
            'HOUST': periodic('HOUST', [1300] * 12 + [1300] * 3),
            'MORTGAGE30US': weekly('MORTGAGE30US', [6.9] + [6.5] * 51 + [6.3]),
            'RRSFS': periodic('RRSFS', [230_000] * 12 + [retail_now] * 3),
            'PSAVERT': periodic('PSAVERT', [5.0] + [4.8] * 11 + [saving]),
            'DRCCLACBS': periodic('DRCCLACBS', [delinq[0], 3.0, 3.0, 3.0, delinq[1]], last=(2026, 4), step=3),
            'UMCSENT': periodic('UMCSENT', [mich[0]] + [65.0] * 11 + [mich[1]], last=(2026, 9))}


def fetcher(d):
    def fetch(sid):
        if sid in d:
            return d[sid]
        raise OSError(sid)
    return fetch


class Consumer(unittest.TestCase):
    def test_an_ordinary_consumer(self):
        r = consumer.read(fetcher(data()))
        json.dumps(r)
        housing, spending, cushion, mich = r['read']
        self.assertEqual(housing, 'Housing (Aug 2026): permits 1,400k at an annual rate (3-month average, +0.0% on a year ago), '
                                  'starts 1,300k (+0.0%); flat; 30-year mortgage 6.30%, 6.90% a year ago')
        self.assertEqual(spending, 'Real retail sales (Aug 2026): 3-month average +0.0% on a year ago; real spending soft')
        self.assertEqual(cushion, 'Household cushion: saving rate 4.6% (Aug 2026, 5.0% a year ago); card delinquencies '
                                  '3.10% (Q2 2026, 3.00% a year ago)')
        self.assertEqual(mich, 'Michigan sentiment 58.0 (Sep 2026, 70.0 a year ago): gloomy')
        self.assertEqual(macro_flags._consumer(r), [])

    def test_a_stretched_consumer_and_its_flags(self):
        r = consumer.read(fetcher(data(permits_now=1120, retail_now=225_000, saving=3.5, delinq=(3.0, 3.7),
                                       mich=(60.0, 90.0))))
        self.assertIn('-20.0% on a year ago', r['read'][0])
        self.assertIn('contracting (permits lead starts)', r['read'][0])
        self.assertIn('-2.2% on a year ago; real spending shrinking', r['read'][1])
        self.assertIn('3.5% (Aug 2026, 5.0% a year ago): a thin cushion', r['read'][2])
        self.assertIn('3.70% (Q2 2026, 3.00% a year ago): rising', r['read'][2])
        self.assertIn('upbeat', r['read'][3])
        what = [f['what'] for f in macro_flags._consumer(r)]
        self.assertEqual(what, ['Real retail sales -2.2% on a year ago', 'Building permits -20.0% on a year ago',
                                'Card delinquencies 3.70% (Q2 2026), +70bp on a year'])
        r = consumer.read(fetcher(data(retail_now=235_000)))
        self.assertIn('real spending growing', r['read'][1])

    def test_a_failed_series_reads_as_its_own_error(self):
        d = data()
        del d['PERMIT']
        r = consumer.read(fetcher(d))
        self.assertEqual((r['series']['permits']['status'], r['series']['permits']['error']), ('error', 'OSError'))
        self.assertIsNone(r['housing']['permits'])
        self.assertEqual(len(r['read']), 3)

    def test_the_brief_leaves_it_out(self):
        # The desk analyst never cited this board in 139 posts (2026-10-14..23): the brief does not read it (2026-10-24).
        from lab.desk import brief
        with patch.dict('os.environ', {'DESK_COMMIT_SHA': '', 'DESK_SENTIMENT_LOAD': ''}), \
                patch.object(consumer, 'read', side_effect=AssertionError('read')):
            self.assertNotIn('consumer', brief.facts({}, {}, {}, [], []))

    def test_the_route_serves_it(self):
        from terminal import marketdata
        with patch.object(consumer, 'read', return_value={'read': []}):
            self.assertEqual(marketdata.handle('/api/consumer', ''), (200, {'read': []}))


if __name__ == '__main__':
    unittest.main()

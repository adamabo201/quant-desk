"""Money and bank credit (lab.macro.credit): M2, H.8 bank lending and the loan officer survey."""
import json
import unittest
from datetime import date, timedelta
from unittest.mock import patch

from lab.macro import credit, flags as macro_flags


def monthly(sid, values, last=(2026, 9), step=1):
    y, m = last
    months = []
    for _ in values:
        months.append(f'{y:04d}-{m:02d}-01')
        m -= step
        y, m = (y - 1, m + 12) if m < 1 else (y, m)
    return f'observation_date,{sid}\n' + ''.join(f'{d},{v}\n' for d, v in zip(months[::-1], values))


def weekly(sid, values, last=date(2026, 10, 7)):
    days = [last - timedelta(weeks=i) for i in range(len(values))][::-1]
    return f'observation_date,{sid}\n' + ''.join(f'{d.isoformat()},{v}\n' for d, v in zip(days, values))


def data(m2=105.0, ci=110.0, tight=5.0, cards=2.0, demand=-10.0):
    return {'M2SL': monthly('M2SL', [100.0] * 12 + [m2]),
            'TOTBKCR': weekly('TOTBKCR', [100.0] * 52 + [104.0]),
            'TOTCI': weekly('TOTCI', [100.0] * 52 + [ci]),
            'CONSUMER': monthly('CONSUMER', [100.0] * 12 + [103.0]),
            'DRTSCILM': monthly('DRTSCILM', [10.0, 0.0, 0.0, 0.0, tight], last=(2026, 7), step=3),
            'DRTSCLCC': monthly('DRTSCLCC', [0.0, cards], last=(2026, 7), step=3),
            'DRSDCILM': monthly('DRSDCILM', [0.0, demand], last=(2026, 7), step=3)}


def fetcher(d):
    def fetch(sid):
        if sid in d:
            return d[sid]
        raise OSError(sid)
    return fetch


class Credit(unittest.TestCase):
    def test_an_ordinary_quarter(self):
        r = credit.read(fetcher(data()))
        json.dumps(r)
        money, standards = r['read']
        self.assertEqual(money, 'Money and credit: M2 +5.0% on a year ago (Sep 2026); bank lending (to 2026-10-07): bank '
                                'credit +4.0%, business loans +10.0%, consumer loans +3.0% on a year ago')
        self.assertEqual(standards, 'Bank lending standards (the Jul 2026 survey): net +5.0% of banks tightening business '
                                    'loans: tightening (+10.0% a year earlier); credit cards net +2.0%; business loan '
                                    'demand net -10.0% weaker')
        self.assertEqual(macro_flags._credit(r), [])
        self.assertIn('net 0.0% of banks tightening business loans: unchanged', credit.read(fetcher(data(tight=0.0)))['read'][1])

    def test_a_credit_crunch_and_its_flags(self):
        r = credit.read(fetcher(data(m2=98.0, ci=95.0, tight=35.0)))
        self.assertIn('M2 -2.0% on a year ago (Sep 2026): shrinking', r['read'][0])
        self.assertIn('tightening sharply (credit-crunch territory)', r['read'][1])
        self.assertEqual([f['what'] for f in macro_flags._credit(r)],
                         ['Net 35.0% of banks tightening business loan standards (the Jul 2026 survey)',
                          'Business loans -5.0% on a year ago', 'M2 -2.0% on a year ago'])
        self.assertEqual(macro_flags.flags(credit_read=r)[0]['source'], 'credit')
        self.assertIn('easing', credit.read(fetcher(data(tight=-4.0)))['read'][1])

    def test_a_failed_series_reads_as_its_own_error(self):
        d = data()
        del d['M2SL'], d['DRTSCLCC']
        r = credit.read(fetcher(d))
        self.assertEqual((r['series']['m2']['status'], r['series']['m2']['error']), ('error', 'OSError'))
        self.assertTrue(r['read'][0].startswith('Money and credit: bank lending (to 2026-10-07): bank credit +4.0%'))
        self.assertNotIn('credit cards', r['read'][1])

    def test_the_brief_leaves_it_out(self):
        # The desk analyst never cited this board in 139 posts (2026-10-14..23): the brief does not read it (2026-10-24).
        from lab.desk import brief
        with patch.dict('os.environ', {'DESK_COMMIT_SHA': '', 'DESK_SENTIMENT_LOAD': ''}), \
                patch.object(credit, 'read', side_effect=AssertionError('read')):
            self.assertNotIn('credit', brief.facts({}, {}, {}, [], []))

    def test_the_route_serves_it(self):
        from terminal import marketdata
        with patch.object(credit, 'read', return_value={'read': []}):
            self.assertEqual(marketdata.handle('/api/credit', ''), (200, {'read': []}))


if __name__ == '__main__':
    unittest.main()

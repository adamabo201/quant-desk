"""Rates and credit (lab.macro.rates): FRED's CSV, levels in their year and the move in words, by rule. No network."""
import json
import unittest
from datetime import date, timedelta
from unittest.mock import patch

from lab.macro import rates


def csv(sid, values, end=date(2026, 10, 13)):
    days = [end - timedelta(days=i) for i in range(len(values))][::-1]
    return f'observation_date,{sid}\n' + ''.join(f'{d.isoformat()},{v}\n' for d, v in zip(days, values))


def path(start, week_move, n=30):
    """``n`` sessions flat at ``start``, then the last ``WEEK`` moving by ``week_move`` (%) in total."""
    flat = [start] * (n - rates.WEEK)
    return flat + [round(start + week_move * (i + 1) / rates.WEEK, 4) for i in range(rates.WEEK)]


def data(two, ten, real, be, hy):
    return {'DGS2': csv('DGS2', two), 'DGS10': csv('DGS10', ten), 'DFII10': csv('DFII10', real),
            'T10YIE': csv('T10YIE', be), 'BAMLH0A0HYM2': csv('BAMLH0A0HYM2', hy)}


def fetcher(d):
    def fetch(sid):
        if sid in d:
            return d[sid]
        raise OSError(sid)
    return fetch


class Rates(unittest.TestCase):
    def test_levels_moves_and_place_in_the_year(self):
        s = rates.summary([('2026-01-%02d' % (i + 1), 4.0 + i / 100) for i in range(25)])
        self.assertEqual((s['value'], s['change_1w_bp'], s['change_1m_bp'], s['rank_1y']), (4.24, 5, 21, 100))
        self.assertEqual(s['text'], '4.24% (+5bp on the week, +21bp on the month), above 100% of its past year')

    def test_a_bear_steepener_led_by_real_yields_and_wide_credit_widening_fast(self):
        d = data(path(4.0, 0.05), path(4.5, 0.20), path(2.0, 0.15), path(2.5, 0.05),
                 [3.0 + i / 100 for i in range(25)] + [3.5])
        r = rates.read(fetcher(d))
        json.dumps(r)
        curve, ten, credit = r['read']
        self.assertIn('2s10s +65bp, positively sloped; a bear steepener this week (+15bp: 2-year +5bp, 10-year +20bp)', curve)
        self.assertIn('long end sold off most', curve)
        self.assertIn('10-year +20bp', ten)
        self.assertIn('real yields +15bp, breakevens +5bp; led by real yields', ten)
        self.assertIn('above 100% of its past year, at the wide end of its year', credit)
        self.assertIn('widening fast (+30bp this week)', credit)
        self.assertEqual((r['series']['ig_oas']['status'], r['series']['ig_oas']['error']), ('error', 'OSError'))

    def test_a_bull_flattener_led_by_breakevens(self):
        r = rates.read(fetcher(data(path(4.0, -0.05), path(4.1, -0.20), path(2.0, -0.05), path(2.1, -0.15), [3.0] * 30)))
        curve, ten, credit = r['read']
        self.assertIn('2s10s -5bp, inverted; a bull flattener this week (-15bp', curve)
        self.assertIn('led by breakevens', ten)
        self.assertIn('high-yield spread 300bp, above 50% of its past year, in the middle of its year', credit)

    def test_small_moves_name_no_shape_and_no_driver(self):
        r = rates.read(fetcher(data(path(4.0, 0.01), path(4.5, 0.02), path(2.0, 0.01), path(2.5, 0.01), [3.0] * 30)))
        self.assertEqual(len(r['read']), 2)
        self.assertIn('little change in shape this week', r['read'][0])

    def test_the_brief_reads_the_rates_and_tests_never_fetch(self):
        r = rates.read(fetcher(data(path(4.0, 0.05), path(4.5, 0.20), path(2.0, 0.15), path(2.5, 0.05), [3.0] * 30)))
        lines = rates.brief_text(r)
        self.assertEqual(lines[:3], r['read'])
        self.assertTrue(any(x.startswith('10-year Treasury 4.70%') for x in lines))
        from lab.desk import brief
        self.assertEqual(brief.facts({}, {}, {}, [], [], rates_read=r)['rates'], lines)
        with patch.dict('os.environ', {'DESK_COMMIT_SHA': '', 'DESK_SENTIMENT_LOAD': ''}), \
                patch.object(rates, 'read', side_effect=AssertionError('read')):
            self.assertEqual(brief.facts({}, {}, {}, [], [])['rates'], [])

    def test_the_route_serves_it(self):
        from terminal import marketdata
        with patch.object(rates, 'read', return_value={'series': {}}):
            self.assertEqual(marketdata.handle('/api/rates', ''), (200, {'series': {}}))


if __name__ == '__main__':
    unittest.main()

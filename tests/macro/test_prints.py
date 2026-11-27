"""The latest official macro prints (lab.macro.prints): FRED's CSV, each series in its own terms. No network."""
import json
import unittest
from unittest.mock import patch

from lab.macro import prints


def csv(sid, values, start=(2025, 1)):
    y, m = start
    lines = [f'observation_date,{sid}']
    for v in values:
        lines.append(f'{y:04d}-{m:02d}-01,{v}')
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return '\n'.join(lines) + '\n'


INDEX = [100 + i for i in range(14)]  # Jan 2025 .. Feb 2026
DATA = {'CPIAUCSL': csv('CPIAUCSL', INDEX), 'CPIAUCNS': csv('CPIAUCNS', [100 + 2 * i for i in range(14)]),
        'PAYEMS': csv('PAYEMS', [159000, 159100, 159129]), 'UNRATE': csv('UNRATE', [4.1, 4.2]),
        'ICSA': 'observation_date,ICSA\n2026-09-12,200000\n2026-09-19,210000\n2026-09-26,199000\n2026-10-03,197000\n'}


def fetch(sid):
    if sid in DATA:
        return DATA[sid]
    raise OSError(sid)


class Prints(unittest.TestCase):
    def test_each_series_in_its_own_terms(self):
        r = prints.read(fetch)
        json.dumps(r)
        s = r['series']
        self.assertEqual((s['cpi']['period'], s['cpi']['mom_pct'], s['cpi']['previous_mom_pct']), ('Feb 2026', 0.89, 0.9))
        self.assertEqual(s['cpi']['yoy_pct'], 23.53)  # 126 / 102 on the unadjusted index, not 113 / 101 on the adjusted
        self.assertEqual((s['payrolls']['change_k'], s['payrolls']['previous_change_k'], s['payrolls']['text']), (29, 100, '+29k'))
        self.assertEqual(s['unemployment']['text'], '4.2% (from 4.1%)')
        self.assertEqual((s['claims']['period'], s['claims']['avg4_k'], s['claims']['text']),
                         ('week ending 2026-10-03', 201.5, '197k (4-week average 202k)'))
        self.assertEqual((s['core_cpi']['status'], s['core_cpi']['error']), ('error', 'OSError'))  # one failure stays its own

    def test_each_print_carries_a_history_of_what_it_shows(self):
        s = prints.read(fetch)['series']
        self.assertEqual(s['cpi']['history'][-2:], [['2026-01-01', 0.9], ['2026-02-01', 0.89]])  # m/m %, oldest first
        self.assertEqual(len(s['cpi']['history']), 13)
        self.assertEqual(s['payrolls']['history'], [['2025-02-01', 100], ['2025-03-01', 29]])  # change in thousands
        self.assertEqual(s['unemployment']['history'], [['2025-01-01', 4.1], ['2025-02-01', 4.2]])
        self.assertEqual(s['claims']['history'][-1], ['2026-10-03', 197.0])  # thousands, like value_k
        self.assertNotIn('history', s['core_cpi'])

    def test_the_brief_reads_the_prints_and_tests_never_fetch(self):
        r = prints.read(fetch)
        lines = prints.brief_text(r)
        self.assertIn('Nonfarm payrolls Mar 2025: +29k', lines)
        from lab.desk import brief
        self.assertEqual(brief.facts({}, {}, {}, [], [], prints_read=r)['prints'], lines)
        with patch.dict('os.environ', {'DESK_COMMIT_SHA': '', 'DESK_SENTIMENT_LOAD': ''}), \
                patch.object(prints, 'read', side_effect=AssertionError('read')):
            self.assertEqual(brief.facts({}, {}, {}, [], [])['prints'], [])

    def test_the_route_serves_it(self):
        from terminal import marketdata
        with patch.object(prints, 'read', return_value={'series': {}}):
            self.assertEqual(marketdata.handle('/api/prints', ''), (200, {'series': {}}))


    def test_a_print_beyond_months_of_its_history_is_named(self):
        def rows(moms):
            out, v = [('2025-01-01', 100.0)], 100.0
            for i, m in enumerate(moms, 1):
                v *= 1 + m / 100
                out.append((f'{2025 + i // 12}-{i % 12 + 1:02d}-01', v))
            return out
        hot = prints.extreme(rows([0.2, 0.5] + [0.2] * 8 + [0.6]))
        self.assertEqual((hot['side'], hot['months'], hot['since'], hot['record_from']), ('highest', 10, None, 'Feb 2025'))
        hot = prints.extreme(rows([0.2, 0.7] + [0.2] * 8 + [0.6]))
        self.assertEqual((hot['side'], hot['months'], hot['since']), ('highest', 8, 'Mar 2025'))
        self.assertEqual(prints.extreme(rows([0.3] * 10 + [-0.4]))['side'], 'lowest')
        self.assertIsNone(prints.extreme(rows([0.2, 0.3, 0.1, 0.25] * 3)))
        self.assertIsNone(prints.extreme(rows([0.2] * 4)))

if __name__ == '__main__':
    unittest.main()

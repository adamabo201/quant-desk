"""What printed since yesterday on the macro board (lab.macro.board.seen_prints): the first read is a baseline, a later print
date is new for 24 hours from when it was first seen. No network."""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from lab.desk import brief
from lab.macro import board as macro

T0 = datetime(2026, 10, 22, 12, 0, tzinfo=timezone.utc)


def reads(cpi='2026-08-01', claims='2026-10-10', claims_status='ok'):
    def series(sid, name, when, status='ok', field='date'):
        return {'name': name, 'series': sid, 'source': 'BLS via FRED', 'tier': 1,
                'url': f'https://fred.stlouisfed.org/series/{sid}', 'status': status, field: when, 'value': 1.0,
                'period': when[:7], 'text': '1.0'}
    return {'prints': {'at': T0.isoformat(), 'series': {'cpi': series('CPIAUCSL', 'Consumer prices', cpi)}},
            'labor': {'at': T0.isoformat(), 'series': {'claims': series('ICSA', 'Initial claims', claims, claims_status),
                                                       'cpi_again': series('CPIAUCSL', 'Consumer prices', cpi)}},
            'conditions': {'at': T0.isoformat(), 'series': {'nfci': series('NFCI', 'Financial conditions', '2026-10-09',
                                                                            field='week_ending')}}}


class NewPrints(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def test_a_baseline_then_a_new_print_for_a_day(self):
        self.assertEqual(macro.seen_prints(reads(), T0, self.dir), [])  # the first read is a baseline
        later = T0.replace(hour=13, minute=31)
        rows = macro.seen_prints(reads(cpi='2026-09-01'), later, self.dir)
        self.assertEqual([(r['series'], r['date'], r['previous'], r['seen_at'], r['section']) for r in rows],
                         [('CPIAUCSL', '2026-09-01', '2026-08-01', '2026-10-22T13:31:00Z', 'Latest official prints')])
        self.assertEqual(macro.new_text(rows), ['Consumer prices (CPIAUCSL): 2026-09-01 print, first seen 13:31 UTC '
                                                '(BLS via FRED)'])
        # still new the next morning, read again: its time stays the first sighting
        again = macro.seen_prints(reads(cpi='2026-09-01'), T0.replace(day=23, hour=9), self.dir)
        self.assertEqual([r['seen_at'] for r in again], ['2026-10-22T13:31:00Z'])
        # a day after it was first seen it is no longer new
        self.assertEqual(macro.seen_prints(reads(cpi='2026-09-01'), T0.replace(day=23, hour=14), self.dir), [])
        store = json.loads((Path(self.dir) / macro.SEEN_FILE).read_text())
        self.assertEqual(store['CPIAUCSL'], {'date': '2026-09-01', 'seen': '2026-10-22T13:31:00Z', 'previous': '2026-08-01'})

    def test_weekly_series_failed_reads_and_older_dates(self):
        macro.seen_prints(reads(), T0, self.dir)
        rows = macro.seen_prints(reads(claims='2026-10-17'), T0.replace(day=23), self.dir)
        self.assertEqual([r['series'] for r in rows], ['ICSA'])
        # a failed read is not a print, and a date going backwards (a stale mirror) is not one either
        self.assertEqual(macro.seen_prints(reads(claims='2026-10-24', claims_status='error'), T0.replace(day=24), self.dir), [])
        self.assertEqual(macro.seen_prints(reads(cpi='2026-07-01'), T0.replace(day=24), self.dir), [])
        # a daily market series moves every day: not a release
        daily = reads()
        daily['labor']['series']['claims'] = {**daily['labor']['series']['claims'], 'series': 'DGS10', 'date': '2026-10-22'}
        macro.seen_prints(daily, T0.replace(day=24), self.dir)
        daily['labor']['series']['claims']['date'] = '2026-10-23'
        self.assertEqual(macro.seen_prints(daily, T0.replace(day=24, hour=20), self.dir), [])
        # a weekly series dated by week_ending (financial conditions)
        changed = reads()
        changed['conditions']['series']['nfci']['week_ending'] = '2026-10-16'
        self.assertEqual([r['series'] for r in macro.seen_prints(changed, T0.replace(day=25), self.dir)], ['NFCI'])

    def test_the_board_and_the_brief(self):
        full = {key: {} for key, _, _ in macro.SECTIONS} | reads()
        macro.read(full, now=T0, live_dir=self.dir)
        board = macro.read(full | reads(cpi='2026-09-01'), now=T0.replace(hour=15), live_dir=self.dir)
        self.assertEqual([r['series'] for r in board['new_prints']], ['CPIAUCSL'])
        self.assertIn('New prints in the last 24 hours:\n- Consumer prices (CPIAUCSL): 2026-09-01 print', macro.text(board))
        self.assertIn('New prints in the last 24 hours:\n- none', macro.text(macro.read(full)))  # tests track nothing
        self.assertEqual(macro.read(full)['new_prints'], [])
        self.assertEqual(brief.facts({}, {}, {}, [], [])['new_prints'], [])  # outside the served process


if __name__ == '__main__':
    unittest.main()

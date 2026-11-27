"""Every figure on the macro board says where it came from and when (the Economy page's contract: a source and an
as_of on every figure). One synthetic FRED CSV serves every series; no network."""
import unittest
from datetime import date, datetime, timedelta

from lab.macro import board as macro

CSV = '\n'.join(['observation_date,X'] + [f'{(date(2024, 1, 1) + timedelta(days=7 * i)).isoformat()},{100 + i / 10:.2f}'
                                          for i in range(120)])


def fetch(*args, **kwargs):
    return CSV


class Provenance(unittest.TestCase):
    def test_every_series_of_every_section_names_its_source_page_and_print_date(self):
        for key, _, mod in macro.SECTIONS:
            r = mod.read(fetch)
            datetime.fromisoformat(r['at'])  # when the read was taken
            self.assertTrue(r.get('series'), key)
            for sid, s in r['series'].items():
                where = f'{key}.{sid}'
                for field in ('name', 'series', 'source', 'url', 'status'):
                    self.assertTrue(s.get(field), f'{where} has no {field}')
                self.assertIsInstance(s.get('tier'), int, where)
                self.assertTrue(s['url'].startswith('https://'), where)
                if s['status'] == 'ok':
                    self.assertTrue(s.get('date') or s.get('week_ending'), f'{where} has no print date')

    def test_the_board_carries_each_section_read_time_and_each_source_agency(self):
        reads = {key: mod.read(fetch) for key, _, mod in macro.SECTIONS}
        reads['dollar'] = {**reads['dollar'], 'at': '2026-10-23T09:00:00+00:00'}  # an older cached read
        board = macro.read(reads)
        by_key = {s['key']: s for s in board['sections']}
        self.assertEqual(by_key['dollar']['as_of'], '2026-10-23T09:00:00+00:00')  # not the board's own time
        for s in board['sections']:
            self.assertTrue(s['as_of'], s['key'])
            for src in s['sources']:
                self.assertTrue(src.get('source') and src.get('date') and src.get('url'), (s['key'], src))
        self.assertIn('The dollar and commodities (read 2026-10-23 09:00 UTC)', macro.text(board))
        failed = macro.read({**reads, 'growth': {'error': 'OSError'}})
        self.assertIsNone(next(s for s in failed['sections'] if s['key'] == 'growth')['as_of'])  # no read, no time


if __name__ == '__main__':
    unittest.main()

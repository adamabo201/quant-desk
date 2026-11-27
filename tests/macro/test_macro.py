"""The macro board (lab.macro.board): every macro read in one place, unusual readings first. No network."""
import json
import unittest
from unittest.mock import patch

from lab.macro import board as macro
from tests.macro.test_macro_flags import LAB, LIQ, RATES


def reads():
    return {'rates': {**RATES, 'read': ['Bear steepener']}, 'liquidity': LIQ, 'labor': {**LAB, 'read': ['Sahm rule 0.40'],
            'series': {'sahm': {'name': 'Real-time Sahm rule', 'url': 'https://fred.stlouisfed.org/series/SAHMREALTIME',
                                'status': 'ok', 'date': '2026-09-01'}}},
            'prints': {'series': {'cpi': {'status': 'ok', 'name': 'CPI', 'period': 'Sep 2026', 'text': '+0.3% m/m'}}},
            'industry': {'error': 'OSError'}}


class Macro(unittest.TestCase):
    def test_the_board_leads_with_the_flags_then_each_section(self):
        b = macro.read(reads())
        json.dumps(b)
        self.assertEqual(b['flags'][0], 'SOFR +8bp over IORB: overnight funding under pressure (liquidity)')
        self.assertEqual([s['key'] for s in b['sections']], [k for k, _, _ in macro.SECTIONS])
        by = {s['key']: s for s in b['sections']}
        self.assertEqual(by['prints']['lines'], ['CPI Sep 2026: +0.3% m/m'])
        self.assertEqual(by['labor']['sources'], [{'name': 'Real-time Sahm rule', 'status': 'ok', 'date': '2026-09-01',
                                                   'url': 'https://fred.stlouisfed.org/series/SAHMREALTIME'}])
        self.assertEqual((by['industry']['lines'], by['industry']['error']), ([], 'OSError'))
        self.assertEqual(by['consumer']['lines'], [])
        t = macro.text(b)
        self.assertIn('Unusual today:\n- SOFR +8bp over IORB', t)
        self.assertIn('Factories and business investment (failed: OSError)\n- no reading', t)
        self.assertIn('Labor market\n- Sahm rule 0.40', t)

    def test_an_ordinary_day_and_a_failing_module(self):
        b = macro.read({})
        self.assertEqual(b['flags'], [])
        self.assertIn('- nothing: an ordinary macro day', macro.text(b))
        stub = {m: patch.object(mod, 'read', return_value={'read': [f'{m} ok']}) for m, _, mod in macro.SECTIONS}
        for p in stub.values():
            p.start()
        self.addCleanup(patch.stopall)
        patch.object(macro.rates, 'read', side_effect=RuntimeError('down')).start()
        by = {s['key']: s for s in macro.read()['sections']}
        self.assertEqual(by['rates']['error'], 'RuntimeError')
        self.assertEqual(by['labor']['lines'], ['labor ok'])

    def test_health_names_each_failing_missing_or_stale_source(self):
        from datetime import date
        src = lambda name, status='ok', d='2026-10-01': {'name': name, 'series': name.upper(), 'status': status,
                                                         'url': 'u', **({'date': d} if d else {})}
        sections = [{'title': 'Rates and credit', 'sources': [src('ten'), src('gone', d='2025-01-01')]},
                    {'title': 'Labor market', 'sources': [src('sahm', 'error', None)]},
                    {'title': 'Factories', 'sources': [], 'error': 'OSError'}]
        h = macro.health(sections, today=date(2026, 10, 21))
        self.assertEqual((h['sources'], h['ok']), (3, 1))
        self.assertEqual(h['problems'], [
            {'section': 'Rates and credit', 'name': 'gone', 'series': 'GONE', 'problem': 'no print for 658 days'},
            {'section': 'Labor market', 'name': 'sahm', 'series': 'SAHM', 'problem': 'error'},
            {'section': 'Factories', 'problem': 'section failed (OSError)'}])
        t = macro.text({'at': 'now', 'flags': [], 'sections': [], 'health': h})
        self.assertIn('Sources: 1 of 3 ok\n- Rates and credit: gone (GONE): no print for 658 days', t)
        week = macro._sources({'series': {'nfci': {'name': 'NFCI', 'status': 'ok', 'week_ending': '2026-10-09'}}})
        self.assertEqual(week, [{'name': 'NFCI', 'status': 'ok', 'date': '2026-10-09'}])

    def test_the_route_serves_it(self):
        from terminal import marketdata
        with patch.object(macro, 'read', return_value={'flags': []}):
            self.assertEqual(marketdata.handle('/api/macro', ''), (200, {'flags': []}))


if __name__ == '__main__':
    unittest.main()

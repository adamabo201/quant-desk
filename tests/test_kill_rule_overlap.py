"""Pure overlapping-rule checks: no broker calls, journal writes or research runs."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from lab.trading import live
from lab.research import registry


class OverlappingKillRules(unittest.TestCase):
    def assert_winner(self, tier, cap, sleeve, expected_threshold, expected_source):
        name = 'synthetic-overlap'

        def entry(threshold, source):
            return {'kill': threshold, 'decided': '2026-09-26', 'by': 'user',
                    'reason': f'{source} fixture'}

        cap_entry = entry(cap, 'cap')
        sleeve_entry = entry(sleeve, 'sleeve')
        with patch.object(live, 'ALLOCATION_CAPS', {name: cap_entry} if cap is not None else {}), \
             patch.object(live, 'SLEEVE_KILLS', {name: sleeve_entry} if sleeve is not None else {}), \
             patch.dict(registry.INCUBATION, kill_drawdown=-0.25):
            rule = live.kill_rule(SimpleNamespace(name=name, tier=tier))
        expected = {'kill_drawdown': expected_threshold, 'rule': expected_source}
        if expected_source != 'incubation':
            source = cap_entry if expected_source == 'allocation_cap' else sleeve_entry
            expected.update({key: source[key] for key in ('decided', 'by', 'reason')})
        self.assertEqual(rule, expected)

    def test_two_eligible_rules_choose_tightest_not_source_order(self):
        cases = [
            ('incubation', None, -0.20, -0.20, 'sleeve_kill'),
            ('incubation', -0.20, None, -0.20, 'allocation_cap'),
            ('incubation', -0.30, None, -0.25, 'incubation'),
            ('incubation', None, -0.30, -0.25, 'incubation'),
            ('promoted', -0.25, -0.20, -0.20, 'sleeve_kill'),
            ('promoted', -0.20, -0.25, -0.20, 'allocation_cap'),
        ]
        for tier, cap, sleeve, threshold, source in cases:
            with self.subTest(tier=tier, cap=cap, sleeve=sleeve):
                self.assert_winner(tier, cap, sleeve, threshold, source)

    def test_three_eligible_rules_choose_tightest_and_keep_its_metadata(self):
        cases = [
            (-0.25, -0.20, -0.20, 'sleeve_kill'),  # incubation + cap cannot weaken the user kill
            (-0.20, -0.30, -0.20, 'allocation_cap'),
            (-0.30, -0.35, -0.25, 'incubation'),
            (-0.25, -0.15, -0.15, 'sleeve_kill'),  # stricter 15% user-rule fixture
        ]
        for cap, sleeve, threshold, source in cases:
            with self.subTest(cap=cap, sleeve=sleeve):
                self.assert_winner('incubation', cap, sleeve, threshold, source)



if __name__ == '__main__':
    unittest.main()

"""A saved PASS or INCUBATE trades only with a holdout result behind it (#3635).

``registry.holdout_refusal`` refuses a look at any results file that holds a verdict and no holdout (#3608), so such a
PASS or INCUBATE (only a hand edit makes one) could never be looked at, yet ``live.passing()`` read only the saved
verdict and would have traded it. ``live.passing()`` now requires ``registry.has_holdout_result``, so such a row stays
out of the trader and the what-trades register, as a retired or holdout-stale one does. ``Committed`` pins that no
committed results file moves.
"""
import json
import unittest
from unittest.mock import patch

from lab.research import registry
from lab.trading import live
from tests.trading.test_live import experiment

HOLDOUT = {'stress': {'sharpe': 0.8}}


def sleeves(states: dict) -> dict:
    """``live.passing()`` over fake spot experiments with the given results files: name -> (tier, allocation)."""
    with patch.object(registry, 'list_experiments', return_value=list(states)), \
            patch.object(registry, 'load_state', side_effect=states.get), \
            patch.object(registry.Experiment, 'load', side_effect=lambda n: experiment(n, 'sma_trend', ['SPY'], {})), \
            patch.object(live, 'ALLOCATION_CAPS', {}):
        return {e.name: (e.tier, round(e.allocation, 3)) for e in live.passing()}


class NoHoldoutDoesNotTrade(unittest.TestCase):
    def test_a_pass_with_no_holdout_does_not_trade(self):
        self.assertEqual(sleeves({'hand': {'verdict': 'PASS', 'selected': {}},
                                  'real': {'verdict': 'PASS', 'selected': {}, 'holdout': HOLDOUT}}),
                         {'real': ('promoted', 1.0)})

    def test_an_incubate_with_no_holdout_does_not_trade(self):
        self.assertEqual(sleeves({'hand': {'verdict': 'INCUBATE', 'selected': {}},
                                  'real': {'verdict': 'INCUBATE', 'selected': {}, 'holdout': HOLDOUT}}),
                         {'real': ('incubation', registry.INCUBATION['allocation'])})

    def test_a_holdout_without_its_stressed_run_is_no_holdout_result(self):
        for holdout in (None, {}, [], 'PASS', {'base': {'sharpe': 1.0}}, {'stress': None}, {'stress': 0.8}):
            with self.subTest(holdout=holdout):
                st = {'verdict': 'PASS', 'selected': {}, 'holdout': holdout}
                self.assertFalse(registry.has_holdout_result(st))
                self.assertEqual(sleeves({'hand': st}), {})
        self.assertTrue(registry.has_holdout_result({'holdout': HOLDOUT}))


class Committed(unittest.TestCase):
    """Nothing the trader trades moves: every committed PASS or INCUBATE has its holdout result, and ``live.passing()``
    over the committed results files is what it was without the #3635 requirement."""

    def test_every_committed_pass_or_incubate_has_a_holdout_result(self):
        saved = {}
        for path in sorted(registry.RESULTS.glob('*.json')):
            st = json.loads(path.read_text())
            if isinstance(st, dict) and st.get('verdict') in ('PASS', 'INCUBATE'):
                saved[path.stem] = registry.has_holdout_result(st)
        self.assertTrue(saved)
        self.assertEqual([name for name, ok in saved.items() if not ok], [])

    def test_passing_over_the_committed_results_is_unchanged(self):
        def book():
            return [(e.name, e.tier, e.allocation, e.allocation_rule, e.fixed) for e in live.passing()]

        now = book()
        with patch.object(registry, 'has_holdout_result', return_value=True):
            before = book()
        self.assertTrue(now)
        self.assertEqual(now, before)


if __name__ == '__main__':
    unittest.main()

"""Switch ADR 0040's spent-window rule off for a test module whose synthetic tomls test something else.

The rule (lab/research/spent_windows.py, on since 2026-11-24, #2933) refuses a toml outside its baseline that has no
``registered`` date, as the synthetic fixtures of these modules have none; tests/research/test_spent_windows.py and
tests/research/test_local_ideas.py test the rule itself with it on.
"""
import unittest
from unittest import mock

from lab.research import registry


def off_for_module() -> None:
    """Call from a test module's ``setUpModule``: the rule stays off until the module's tests end."""
    patcher = mock.patch.object(registry, 'SPENT_WINDOW_RULE_FROM', None)
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)

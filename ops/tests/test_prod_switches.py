"""Production's parked order switches stay off until a risk-reviewed PR turns them back on (#3231, owner #3200).

``AI_RATINGS_TRADE`` (the ai-ratings paper sleeve, ``lab/trading/live_sleeves.ratings_trade_on``) and ``PERPS_MIRROR``
(the OKX demo copy of the crypto sleeves, ``lab/trading/perps.mirror_enabled``) are plain values in
``terraform/production.tfvars`` ``prod_env``. ``PERPS_MIRROR`` defaults to on in code, so deleting its line would turn
the mirror back on without anyone deciding it: this test makes that a visible change.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

TFVARS = Path(__file__).resolve().parents[2] / 'terraform' / 'production.tfvars'
OFF = {'AI_RATINGS_TRADE': '0', 'PERPS_MIRROR': '0'}


def prod_env(text: str) -> dict[str, str]:
    """The ``prod_env = { NAME = "value" ... }`` map of a tfvars text (comments ignored)."""
    block = re.search(r'^prod_env\s*=\s*\{(.*?)^\}', text, re.S | re.M)
    if not block:
        return {}
    return dict(re.findall(r'^\s*([A-Z][A-Z0-9_]*)\s*=\s*"([^"]*)"', block.group(1), re.M))


class ProdSwitches(unittest.TestCase):
    def test_the_parked_switches_are_off_in_production(self):
        env = prod_env(TFVARS.read_text(encoding='utf-8'))
        self.assertEqual({k: env.get(k) for k in OFF}, OFF)

    def test_a_missing_or_on_line_is_seen(self):
        self.assertEqual(prod_env('prod_env = {\n  AI_RATINGS_TRADE = "1" # on\n}\n'), {'AI_RATINGS_TRADE': '1'})
        self.assertEqual(prod_env('prod_env = {\n  # PERPS_MIRROR = "0"\n}\n'), {})
        self.assertEqual(prod_env('project_id = "p"\n'), {})


if __name__ == '__main__':
    unittest.main()

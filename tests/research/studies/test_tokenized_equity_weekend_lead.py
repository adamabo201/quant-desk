import json
import unittest
from unittest.mock import patch
from pathlib import Path

from lab.research.studies import tokenized_equity_weekend_lead as tewl


class TokenizedEquityWeekendLeadTests(unittest.TestCase):
    def test_spec_loads_preregistered_config(self):
        cfg = tewl.spec()
        self.assertEqual(cfg["dev"], ["2021-01-01", "2025-12-31"])
        self.assertEqual(cfg["holdout"], ["2026-01-01", "2026-10-27"])
        self.assertIn("SPY", cfg["grid"]["assets"][0])
        self.assertEqual(cfg["cost_bps_roundtrip"], 20.0)

    def test_study_results_exist_and_recorded_develop_bar_verdict(self):
        res_path = tewl.RESULTS / f"{tewl.STUDY}.json"
        self.assertTrue(res_path.exists())
        data = json.loads(res_path.read_text(encoding="utf-8"))
        self.assertEqual(data["experiment"], "tokenized-equity-weekend-lead")
        self.assertEqual(data["study"], "tokenized_equity_weekend_lead")
        self.assertEqual(data["verdict"], "develop bar")
        self.assertFalse(data["rules"]["cleared_develop_bar"])
        self.assertIsNone(data["holdout"])

    def test_holdout_is_refused_below_develop_bar(self):
        cfg = tewl.spec()
        dummy_res = {
            "rules": {"cleared_develop_bar": False, "selected": {"assets": ["SPY"], "threshold": 1.0}}
        }
        with self.assertRaises(SystemExit) as ctx:
            tewl.holdout(dummy_res, cfg, force=False)
        self.assertIn("below the develop bar", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()

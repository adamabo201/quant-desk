import unittest

import pandas as pd

from lab.research.studies import overnight_perp_session as ops


def _marks(points: dict[str, float]) -> pd.Series:
    return pd.Series(points.values(), index=pd.to_datetime(list(points), utc=True))


class OvernightPerpSessionTests(unittest.TestCase):
    def setUp(self):
        # Session Tue 2026-03-03: +1% after hours, then +0.5% through the night. Wed: +0.2% after hours, no 12:00 mark.
        self.marks = _marks({"2026-03-03 20:00": 100.0, "2026-03-04 00:00": 101.0, "2026-03-04 12:00": 101.505,
                             "2026-03-04 20:00": 100.0, "2026-03-05 00:00": 100.2})
        self.days = [pd.Timestamp("2026-03-03"), pd.Timestamp("2026-03-04")]

    def test_spec_matches_preregistration(self):
        cfg = ops.spec()
        self.assertEqual(cfg["dev"], ["2025-10-14", "2026-07-31"])
        self.assertEqual(cfg["holdout"], ["2026-08-01", "2026-11-12"])
        self.assertAlmostEqual(cfg["cost_per_trade"], 0.0022)   # 2 x 10 bp stressed + 2 bp funding
        self.assertEqual(len(cfg["universe"]), 16)

    def test_signal_is_after_hours_and_return_is_the_night(self):
        f = ops.name_nights(self.marks, self.days)
        self.assertEqual(list(f.index), [pd.Timestamp("2026-03-03")])     # Wed has no 12:00 mark on Thu
        self.assertAlmostEqual(f.loc["2026-03-03", "signal"], 0.01)
        self.assertAlmostEqual(f.loc["2026-03-03", "ret"], 0.005)

    def test_book_follows_or_fades_net_of_costs(self):
        nights = {"X": ops.name_nights(self.marks, self.days)}
        self.assertAlmostEqual(ops.book(nights, "follow", 50, 0.0022).iloc[0], 0.005 - 0.0022)
        self.assertAlmostEqual(ops.book(nights, "fade", 50, 0.0022).iloc[0], -0.005 - 0.0022)
        self.assertEqual(ops.book(nights, "follow", 150, 0.0022).iloc[0], 0.0)   # 100 bp is under 150 bp

    def test_holdout_refused_below_develop_bar(self):
        with self.assertRaises(SystemExit):
            ops.holdout({"rules": {"cleared_develop_bar": False, "selected": {"direction": "follow"}}}, ops.spec(), False)


if __name__ == "__main__":
    unittest.main()

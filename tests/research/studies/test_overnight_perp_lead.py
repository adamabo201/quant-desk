import unittest

import pandas as pd

from lab.research.studies import overnight_perp_lead as opl


def _marks(points: dict[str, float]) -> pd.Series:
    return pd.Series(points.values(), index=pd.to_datetime(list(points), utc=True))


def _bars(rows: dict[str, tuple[float, float]]) -> pd.DataFrame:
    return pd.DataFrame([{"open": o, "close": c} for o, c in rows.values()], index=pd.to_datetime(list(rows)))


class OvernightPerpLeadTests(unittest.TestCase):
    def setUp(self):
        # Mon 2026-03-02 .. Wed 2026-03-04; the perp rises 1% from Mon 20:00 UTC to Tue 12:00 UTC, falls 0.2% into Wed.
        self.marks = _marks({"2026-03-02 20:00": 100.0, "2026-03-03 12:00": 101.0,
                             "2026-03-03 20:00": 102.0, "2026-03-04 12:00": 101.796})
        self.bars = _bars({"2026-03-02": (99.0, 100.0), "2026-03-03": (100.5, 102.0), "2026-03-04": (101.0, 100.0)})

    def test_spec_matches_preregistration(self):
        cfg = opl.spec()
        self.assertEqual(cfg["dev"], ["2025-10-14", "2026-07-31"])
        self.assertEqual(cfg["holdout"], ["2026-08-01", "2026-11-12"])
        self.assertAlmostEqual(cfg["cost_per_side"], 0.001)
        self.assertEqual(len(list(opl._grid(cfg))), 8)

    def test_perp_names(self):
        self.assertEqual(opl.perp_name("QQQ"), "xyz:XYZ100")
        self.assertEqual(opl.perp_name("SPY"), "xyz:SP500")
        self.assertEqual(opl.perp_name("NVDA"), "xyz:NVDA")

    def test_parse_candles_uses_each_candle_open_at_its_start(self):
        s = opl.parse_candles([{"t": 1772452800000, "o": "100.5", "c": "101"}])
        self.assertEqual(s.index[0], pd.Timestamp("2026-03-02 12:00", tz="UTC"))
        self.assertEqual(s.iloc[0], 100.5)

    def test_signal_runs_from_prior_session_20utc_to_12utc(self):
        f = opl.name_sessions(self.marks, self.bars)
        self.assertEqual(list(f.index), [pd.Timestamp("2026-03-03"), pd.Timestamp("2026-03-04")])
        tue = f.loc["2026-03-03"]
        self.assertAlmostEqual(tue["signal"], 0.01)
        self.assertAlmostEqual(tue["gap"], 0.005)            # 100.5 open vs 100 close
        self.assertAlmostEqual(tue["day"], 102.0 / 100.5 - 1)
        self.assertAlmostEqual(tue["next_open"], 101.0 / 100.5 - 1)
        self.assertTrue(pd.isna(f.loc["2026-03-04"]["next_open"]))

    def test_book_follows_or_fades_above_threshold_net_of_both_sides(self):
        sessions = {"X": opl.name_sessions(self.marks, self.bars)}
        follow = opl.book(sessions, "follow", 50, "day", 0.001)
        self.assertAlmostEqual(follow.loc["2026-03-03"], (102.0 / 100.5 - 1) - 0.002)
        self.assertEqual(follow.loc["2026-03-04"], 0.0)       # a 20 bp signal is under the 50 bp threshold
        fade = opl.book(sessions, "fade", 50, "day", 0.001)
        self.assertAlmostEqual(fade.loc["2026-03-03"], -(102.0 / 100.5 - 1) - 0.002)

    def test_gap_accuracy_counts_sign_hits_by_tier(self):
        acc = opl.gap_accuracy({"X": opl.name_sessions(self.marks, self.bars)})
        self.assertEqual(acc["samples"], 2)
        self.assertEqual(acc["tiers"]["over_40bp"], {"samples": 1, "hit_rate_pct": 100.0})
        self.assertEqual(acc["tiers"]["15_to_40bp"], {"samples": 1, "hit_rate_pct": 100.0})  # -20 bp, then a -98 bp gap
        self.assertEqual(acc["tiers"]["under_15bp"], {"samples": 0, "hit_rate_pct": None})

    def test_holdout_refused_below_develop_bar(self):
        with self.assertRaises(SystemExit):
            opl.holdout({"rules": {"cleared_develop_bar": False, "selected": {"direction": "follow"}}}, opl.spec(), False)


if __name__ == "__main__":
    unittest.main()

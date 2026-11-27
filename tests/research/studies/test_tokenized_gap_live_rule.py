import unittest
from datetime import date
from unittest import mock

import pandas as pd

from lab.research.studies import tokenized_gap_live_rule as tg

DAYS = ["2026-03-02", "2026-03-03", "2026-03-04", "2026-03-05"]
CAL = ["2026-02-27", *DAYS]
W, C = 1 / 3, 0.001


def _minutes(day: str, pre: float | None, vwap: float, after=(), before=()) -> list:
    """One session: a pre-market trade at 09:00, regular closes from 09:30, the 10:00-10:09 window at ``vwap`` and
    closes from 10:10 on."""
    rows = [(f"{day} 09:00", pre)] if pre is not None else []
    rows += [(f"{day} 09:{30 + i:02d}", p) for i, p in enumerate(before)]
    rows += [(f"{day} 10:{i:02d}", vwap) for i in range(10)]
    rows += [(f"{day} 10:{10 + i:02d}", p) for i, p in enumerate(after)]
    return rows


def _frame(rows: list) -> pd.DataFrame:
    idx = pd.DatetimeIndex([pd.Timestamp(t, tz=tg.NY) for t, _ in rows])
    return pd.DataFrame({"c": [p for _, p in rows], "v": 100.0, "vw": [p for _, p in rows]}, index=idx)


def _cfg(universe):
    cfg = tg.spec()
    cfg["universe"] = universe
    return cfg


def _ds(per_name: dict, closes: dict) -> dict:
    idx = pd.to_datetime(CAL)
    return {"minutes": {s: _frame(r) for s, r in per_name.items()},
            "closes": {tg.CALENDAR: pd.Series(1.0, index=idx), **{s: pd.Series(c, index=idx) for s, c in closes.items()}}}


class TokenizedGapLiveRuleTests(unittest.TestCase):
    def test_spec_matches_preregistration(self):
        cfg = tg.spec()
        self.assertEqual((cfg["threshold"], cfg["max_names"], cfg["stop"]), (0.004, 3, 0.03))
        self.assertAlmostEqual(cfg["cost_per_side"], C)
        self.assertEqual(cfg["look_after"], date(2027, 4, 1))
        self.assertEqual(cfg["holdout"], ["2026-11-16", "2027-03-31"])
        self.assertEqual(len(cfg["deflation_family"]), 4)

    def test_minutes_are_new_york_bar_starts_inside_04_to_16(self):
        f = tg.parse_minutes([{"t": "2026-03-03T14:00:00Z", "c": 1, "v": 1, "vw": 1},
                              {"t": "2026-03-03T08:00:00Z", "c": 2, "v": 1, "vw": 2},
                              {"t": "2026-03-03T21:30:00Z", "c": 3, "v": 1, "vw": 3}])
        self.assertEqual(list(f["c"]), [1.0])
        self.assertEqual(f.index[0].strftime("%H:%M"), "09:00")

    def test_download_never_reaches_past_the_window(self):
        lo, hi = tg._bounds("2026-11-16", "2027-03-31")
        self.assertEqual(hi, "2027-03-31T20:00:00Z")
        self.assertEqual(lo, "2026-11-06T05:00:00Z")

    def test_follows_the_gap_at_the_window_vwap_net_of_both_sides(self):
        # Prior close 100, pre-market 101 (+100 bp): long at the 10:00 VWAP 101, valued at the next VWAP 102.01.
        ds = _ds({"A": _minutes(DAYS[0], 101, 101) + _minutes(DAYS[1], None, 102.01)}, {"A": [100] * 5})
        r = tg.simulate(ds, DAYS[0], DAYS[1], _cfg(["A"]))
        self.assertAlmostEqual(r["daily"].iloc[0], W * 0.01 - C * W)
        self.assertAlmostEqual(r["daily"].iloc[1], -C * W)  # closed on the window's last session, no new entry

    def test_below_the_floor_nothing_trades(self):
        ds = _ds({"A": _minutes(DAYS[0], 100.3, 101) + _minutes(DAYS[1], None, 102)}, {"A": [100] * 5})
        self.assertEqual(float(tg.simulate(ds, DAYS[0], DAYS[1], _cfg(["A"]))["daily"].abs().sum()), 0.0)

    def test_largest_three_gaps_only(self):
        names = {"A": 101, "B": 102, "C": 103, "D": 101}
        ds = _ds({s: _minutes(DAYS[0], p, p) + _minutes(DAYS[1], None, p) for s, p in names.items()},
                 {s: [100] * 5 for s in names})
        r = tg.simulate(ds, DAYS[0], DAYS[1], _cfg(list(names)))
        self.assertEqual(r["diagnostics"]["legs"], 3)
        self.assertAlmostEqual(r["daily"].iloc[0], -C)  # three names at 1/3 each, flat legs, entry costs

    def test_stop_exits_at_the_minute_close_three_percent_adverse(self):
        ds = _ds({"A": _minutes(DAYS[0], 101, 100, after=[99, 96.9, 95]) + _minutes(DAYS[1], None, 90)},
                 {"A": [100] * 5})
        r = tg.simulate(ds, DAYS[0], DAYS[1], _cfg(["A"]))
        self.assertEqual(r["diagnostics"]["stops"], 1)
        self.assertAlmostEqual(r["daily"].iloc[0], W * (96.9 / 100 - 1) - 2 * C * W)
        self.assertEqual(r["daily"].iloc[1], 0.0)

    def test_stop_checks_the_next_morning_before_its_window(self):
        ds = _ds({"A": _minutes(DAYS[0], 101, 100) + _minutes(DAYS[1], None, 99, before=[96.5])}, {"A": [100] * 5})
        r = tg.simulate(ds, DAYS[0], DAYS[1], _cfg(["A"]))
        self.assertAlmostEqual(r["daily"].iloc[0], W * (96.5 / 100 - 1) - 2 * C * W)

    def test_held_same_side_is_kept_without_cost_and_its_stop_stays_on_the_first_entry(self):
        # Long at 100 on day 0; day 1 gaps up again, so it is held (VWAP 98, no trade); 96.9 on day 1 is 3% under the
        # first entry 100 (not under 98), so it stops.
        rows = (_minutes(DAYS[0], 101, 100) + _minutes(DAYS[1], 99, 98, after=[97.5, 96.9])
                + _minutes(DAYS[2], None, 95))
        ds = _ds({"A": rows}, {"A": [100, 98.5, 98.5, 98.5, 98.5]})
        r = tg.simulate(ds, DAYS[0], DAYS[2], _cfg(["A"]))
        self.assertAlmostEqual(r["daily"].iloc[0], W * (98 / 100 - 1) - C * W)
        self.assertAlmostEqual(r["daily"].iloc[1], W * (96.9 / 98 - 1) - C * W)

    def test_flip_day_skips_the_opposite_side_and_closes_the_holding(self):
        # Long A on day 0; day 1 A gaps down: skipped as flip_day, so A is closed, and B (a smaller gap) is opened.
        a = _minutes(DAYS[0], 101, 100) + _minutes(DAYS[1], 98, 100) + _minutes(DAYS[2], None, 100)
        b = _minutes(DAYS[0], 100, 100) + _minutes(DAYS[1], 100.5, 100) + _minutes(DAYS[2], None, 100)
        ds = _ds({"A": a, "B": b}, {"A": [100] * 5, "B": [100] * 5})
        r = tg.simulate(ds, DAYS[0], DAYS[2], _cfg(["A", "B"]))
        self.assertEqual(r["diagnostics"]["flip_day"], 1)
        self.assertAlmostEqual(r["daily"].iloc[1], -2 * C * W)

    def test_family_sharpes_use_each_studys_annualisation(self):
        rows = [{"experiment": "overnight-perp-lead", "sharpe": 2.52},
                {"experiment": "tokenized-equity-weekend-lead", "sharpe": 0.52},
                {"experiment": tg.EXPERIMENT, "sharpe": 9.0, "sr_per_period": 0.1}]
        with mock.patch.object(tg.registry, "family_rows", return_value=rows):
            srs = tg.family_srs(tg.spec())
        self.assertAlmostEqual(srs[0], 2.52 / 252 ** 0.5)
        self.assertAlmostEqual(srs[1], 0.52 / 52 ** 0.5)
        self.assertEqual(srs[2], 0.1)

    def test_holdout_refused_below_develop_bar_and_before_the_look_date(self):
        cfg = tg.spec()
        with self.assertRaises(SystemExit):
            tg.holdout({"rules": {"cleared_develop_bar": False}}, cfg, False)
        with self.assertRaises(SystemExit):
            tg.holdout({"rules": {"cleared_develop_bar": True}}, cfg, False, today=date(2027, 3, 31))


if __name__ == "__main__":
    unittest.main()

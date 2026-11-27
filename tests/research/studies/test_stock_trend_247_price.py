import json
import subprocess
import tempfile
import unittest
from datetime import date, time
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from lab.research.studies import stock_trend_247_price as st
from lab.scanners import tokenized

CAL = pd.to_datetime(["2026-03-02", "2026-03-03", "2026-03-04", "2026-03-05", "2026-03-06"])
C = 0.001


def _ds(closes: dict, opens: dict) -> dict:
    """Daily closes on CAL and per-session {mark, vwap} by name (SPY is the calendar)."""
    return {"closes": {st.CALENDAR: pd.Series(1.0, index=CAL),
                       **{s: pd.Series(c, index=CAL[-len(c):]) for s, c in closes.items()}},
            "opens": {s: {d: {"mark": m, "vwap": v} for d, (m, v) in per.items()} for s, per in opens.items()}}


def _panel(closes, opens, start="2026-03-04", end="2026-03-06"):
    return st.panels(_ds(closes, opens), start, end, list(closes), 5)


class Spec(unittest.TestCase):
    def test_spec_matches_preregistration(self):
        cfg = st.spec()
        self.assertEqual((cfg["windows"], cfg["arms"], cfg["candidate"]), ([50, 100, 200], ["close", "pre_open"],
                                                                         "pre_open"))
        self.assertAlmostEqual(cfg["cost_per_side"], C)
        self.assertAlmostEqual(cfg["cost_base"], 0.0005)
        self.assertEqual((cfg["dev"], cfg["holdout"]), (["2017-01-03", "2025-12-31"], ["2026-12-01", "2027-12-02"]))
        self.assertEqual(cfg["look_after"], date(2027, 12, 6))
        self.assertEqual((cfg["pair_t_develop"], cfg["pair_t_holdout"], cfg["pair_alpha"]), (3.0, 1.0, 0.05))
        self.assertEqual((cfg["max_mark_move"], cfg["dev_sessions"], cfg["required_dev_sharpe"]), (0.5, 2262, 1.13))
        self.assertEqual(cfg["hindsight_names"], ["PLTR", "MSTR", "COIN", "HOOD", "NVDA"])
        self.assertEqual(cfg["entry_window"], (time(10, 0), time(10, 9)))
        self.assertEqual((cfg["close_lead_days"], cfg["max_close_gap"]), (400, 5))

    def test_universe_is_the_tokenized_scanner_list(self):
        self.assertEqual(st.spec()["universe"], list(tokenized.DEFAULT_SYMBOLS))

    def test_dev_never_touches_a_window_the_overnight_family_reserved_as_holdout(self):
        cfg = st.spec()
        for name in ("tokenized-equity-weekend-lead", "overnight-perp-lead", "overnight-perp-session",
                     "perp-premarket-lead", "tokenized-gap-live-rule"):
            held = st.registry.Experiment.load(name).holdout
            with self.subTest(name):
                self.assertLess(pd.Timestamp(cfg["dev"][1]), pd.Timestamp(held[0]))

    def test_the_holdout_starts_after_this_toml_was_committed(self):
        path = st.registry.EXPERIMENTS / f"{st.EXPERIMENT}.toml"
        try:
            out = subprocess.run(["git", "log", "--diff-filter=A", "--format=%cI", "--", path.name],
                                 cwd=path.parent, capture_output=True, text=True, timeout=30).stdout.split()
        except (OSError, subprocess.SubprocessError):
            out = []
        if not out:
            self.skipTest("no git history for the toml")
        committed = date.fromisoformat(out[-1][:10])
        self.assertLess(committed, date.fromisoformat(st.spec()["holdout"][0]))

    def test_the_forward_holdout_is_long_enough_for_the_gate(self):
        cfg = st.spec()
        holidays = pd.to_datetime(["2026-12-25", "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
                                   "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25"])
        days = pd.bdate_range(*cfg["holdout"])
        self.assertEqual(len(days[~days.isin(holidays)]), 253)
        self.assertGreaterEqual(253, st.registry.DEFAULT_PROMOTION["min_holdout_days"])
        self.assertGreater(cfg["look_after"], date.fromisoformat(cfg["holdout"][1]))


class Data(unittest.TestCase):
    def test_downloads_never_reach_past_the_window(self):
        lo, hi = st.close_bounds("2026-12-01", "2027-12-02", 400)
        self.assertEqual(hi, "2027-12-02T21:00:00Z")
        self.assertEqual(lo, "2025-10-27T05:00:00Z")
        a, b = st.minute_bounds(pd.Timestamp("2026-07-01"), (time(4, 0), time(10, 10)))
        self.assertEqual((a, b), ("2026-07-01T08:00:00Z", "2026-07-01T14:10:00Z"))

    def test_summary_is_the_last_premarket_trade_and_the_entry_window_vwap(self):
        rows = [{"t": "2026-03-04T13:00:00Z", "c": 101.0, "v": 5, "vw": 101.0},   # 08:00 ET
                {"t": "2026-03-04T14:29:00Z", "c": 102.0, "v": 5, "vw": 102.0},   # 09:29 ET
                {"t": "2026-03-04T14:45:00Z", "c": 150.0, "v": 5, "vw": 150.0},   # 09:45 ET: neither
                {"t": "2026-03-04T15:00:00Z", "c": 103.0, "v": 1, "vw": 103.0},   # 10:00 ET
                {"t": "2026-03-04T15:09:00Z", "c": 104.0, "v": 3, "vw": 104.0}]   # 10:09 ET
        self.assertEqual(st.summarise(rows, (time(10, 0), time(10, 9))),
                         {"2026-03-04": {"mark": 102.0, "vwap": 103.75, "mark_age": 1}})

    def test_cache_parts_fetched_on_different_days_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a.json", Path(tmp) / "b.json"
            a.write_text(json.dumps({"fetched": "2026-11-20", "data": [1]}))
            b.write_text(json.dumps({"fetched": "2026-11-21", "data": [2]}))
            fetched = set()
            self.assertEqual((st._cached(a, None, fetched), st._cached(b, None, fetched)), ([1], [2]))
            with self.assertRaises(SystemExit):
                st.one_basis(fetched)
            st.one_basis({"2026-11-20"})  # one fetch day is fine
            with mock.patch.object(st, "date") as d:
                d.today.return_value = date(2026, 11, 22)
                st._cached(Path(tmp) / "c.json", lambda: [3], fetched := set())
            self.assertEqual(json.loads((Path(tmp) / "c.json").read_text()), {"fetched": "2026-11-22", "data": [3]})

    def test_a_session_with_no_bars_stops_before_its_month_is_cached(self):
        cfg = st.spec()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(st, "fetch", return_value={"SPY": [], "A": []}):
            path = Path(tmp) / "m.json"
            with self.assertRaises(SystemExit):
                st._cached(path, lambda: st.session_part(["SPY", "A"], [pd.Timestamp("2026-03-04")], cfg), set())
            self.assertFalse(path.exists())

    def test_fetch_merges_pages_and_symbols(self):
        pages = [{"bars": {"A": [{"t": 1}], "B": [{"t": 2}]}, "next_page_token": "x"},
                 {"bars": {"A": [{"t": 3}]}, "next_page_token": None}]
        with mock.patch.object(st, "_get", side_effect=pages) as get:
            out = st.fetch(["A", "B"], "1Min", "s", "e")
        self.assertEqual(out, {"A": [{"t": 1}, {"t": 3}], "B": [{"t": 2}]})
        self.assertEqual(get.call_args_list[1].args[0]["page_token"], "x")
        self.assertEqual(get.call_args_list[0].args[0]["adjustment"], "all")


class Rule(unittest.TestCase):
    # On 03-04 the two-close average through d-1 is 100 and the prior close 100 is not above it; the mark 101 is.
    def test_the_arms_differ_only_in_the_decision_price(self):
        opens = {"A": {"2026-03-04": (101.0, 100.0), "2026-03-05": (None, 102.0), "2026-03-06": (None, 102.0)}}
        p = _panel({"A": [100, 100, 99.5, 101, 101]}, opens)
        close, pre = st.targets(p, 2, "close"), st.targets(p, 2, "pre_open")
        d = pd.Timestamp("2026-03-04")
        self.assertEqual((close.loc[d, "A"], pre.loc[d, "A"]), (0.0, 1.0))
        r_close = st.simulate(p, 2, "close", C)["daily"]
        r_pre = st.simulate(p, 2, "pre_open", C)["daily"]
        self.assertAlmostEqual(r_pre.loc[d], 102 / 100 - 1 - C)  # bought at the 10:00 VWAP, valued at the next
        self.assertEqual(r_close.loc[d], 0.0)

    def test_no_premarket_trade_falls_back_to_the_prior_close(self):
        opens = {"A": {"2026-03-04": (None, 100.0), "2026-03-05": (None, 100.0), "2026-03-06": (None, 100.0)}}
        p = _panel({"A": [100, 100, 101, 101, 101]}, opens)
        pd.testing.assert_frame_equal(st.targets(p, 2, "close"), st.targets(p, 2, "pre_open"))

    def test_equal_slots_over_listed_names_and_a_young_name_is_cash(self):
        flat = {d: (None, 100.0) for d in ("2026-03-04", "2026-03-05", "2026-03-06")}
        p = _panel({"A": [100, 100, 101, 101, 101], "B": [101, 101, 101]}, {"A": flat, "B": flat})
        t = st.targets(p, 3, "close").loc[pd.Timestamp("2026-03-05")]
        self.assertEqual((t["A"], t["B"]), (0.5, 0.0))  # B is listed but has no three closes through d-1

    def test_a_long_close_gap_unlists_the_name_and_restarts_its_average(self):
        cal = pd.bdate_range("2026-01-05", periods=12)
        ds = {"closes": {st.CALENDAR: pd.Series(1.0, index=cal),
                         "A": pd.Series(100.0, index=cal[[0, 1, 9, 10, 11]])},  # an old owner, then a new listing
              "opens": {"A": {d: {"mark": 101.0, "vwap": 100.0} for d in cal}}}
        p = st.panels(ds, str(cal[2].date()), str(cal[-1].date()), ["A"], 2)
        self.assertEqual(int(p["closes"]["A"].notna().sum()), 7)  # 2 closes, 2 carried, 3 new
        t = st.targets(p, 2, "pre_open")["A"]
        self.assertEqual(list(t), [1.0, 1.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0])  # two new closes again

    def test_data_checks_refuse_a_missing_spy_vwap_and_an_unadjusted_mark(self):
        ok = {d: (100.0, 100.0) for d in ("2026-03-04", "2026-03-05", "2026-03-06")}
        st.check_data(_panel({"SPY": [100] * 5}, {"SPY": ok}), 0.5)
        gap = {**ok, "2026-03-05": (100.0, None)}
        with self.assertRaises(SystemExit):
            st.check_data(_panel({"SPY": [100] * 5}, {"SPY": gap}), 0.5)
        split = {**ok, "2026-03-05": (10.0, 100.0)}  # a 10:1 split left in the minutes only
        with self.assertRaises(SystemExit):
            st.check_data(_panel({"SPY": [100] * 5, "A": [100] * 5}, {"SPY": ok, "A": split}), 0.5)

    def test_missing_marks_are_reported_by_year_for_every_window(self):
        opens = {"A": {"2026-03-04": (101.0, 100.0), "2026-03-05": (None, None), "2026-03-06": (None, 100.0)}}
        p = _panel({"A": [100] * 5}, opens)
        p["mark_age"].loc[pd.Timestamp("2026-03-04"), "A"] = 7.0
        out = st.missing_report(p, [2, 3])
        self.assertEqual(set(out["by_window"]), {2, 3})
        self.assertEqual(out["by_window"][2][2026], {"eligible_name_days": 3, "no_mark_share": 0.6667,
                                                    "disagree_share": 0.3333})
        self.assertEqual(out["mark_age_median_by_year"], {2026: 7.0})
        self.assertEqual(out["no_vwap_share"], 0.3333)

    def test_equal_weight_hold_is_one_over_m_of_the_listed_names(self):
        opens = {"A": {"2026-03-04": (None, 100.0), "2026-03-05": (None, 110.0), "2026-03-06": (None, 110.0)},
                 "B": {"2026-03-04": (None, 100.0), "2026-03-05": (None, 100.0), "2026-03-06": (None, 100.0)}}
        ew = st.equal_weight_hold(_panel({"A": [100] * 5, "B": [100] * 5}, opens))
        self.assertEqual([round(x, 6) for x in ew], [0.05, 0.0, 0.0])

    def test_costs_on_traded_weight_and_the_last_session_closes_everything(self):
        opens = {"A": {"2026-03-04": (101.0, 100.0), "2026-03-05": (101.0, 100.0), "2026-03-06": (101.0, 100.0)}}
        p = _panel({"A": [100, 100, 100, 100, 100]}, opens)
        r = st.simulate(p, 2, "pre_open", C)
        self.assertEqual([round(x, 6) for x in r["daily"]], [-C, 0.0, -C])
        self.assertEqual(r["mean_names_held"], 1.0)

    def test_no_entry_window_trade_keeps_the_weight(self):
        opens = {"A": {"2026-03-04": (101.0, 100.0), "2026-03-05": (99.0, None), "2026-03-06": (99.0, 110.0)}}
        p = _panel({"A": [100, 100, 100, 100, 100]}, opens)
        r = st.simulate(p, 2, "pre_open", C)["daily"]
        self.assertAlmostEqual(r.iloc[0], -C)                   # bought at 100; no VWAP on 03-05: leg 100 -> 100
        self.assertAlmostEqual(r.iloc[1], 110 / 100 - 1)        # still held (the mark said sell, nothing traded)

    def test_selection_is_arm_neutral_with_ties_to_the_longer_window(self):
        self.assertEqual(st.select({50: {"close": 0.2, "pre_open": 0.9}, 100: {"close": 0.6, "pre_open": 0.6},
                                    200: {"close": 0.1, "pre_open": 0.2}}), 100)
        self.assertEqual(st.select({50: {"close": 0.5, "pre_open": 0.5}, 200: {"close": 0.4, "pre_open": 0.6}}), 200)

    def test_pair_test_is_the_hac_t_of_the_daily_difference(self):
        idx = pd.bdate_range("2026-01-01", periods=60)
        a = pd.Series([0.001, -0.001] * 30, index=idx)
        b = a + pd.Series([0.0002, 0.0001, 0.0003] * 20, index=idx)
        out = st.pair_test(a, b)
        self.assertAlmostEqual(out["mean_bp"], 2.0)
        self.assertEqual(out["hac_t"], round(st.metrics.newey_west_t(b - a), 3))
        self.assertGreater(out["hac_t"], 2.0)


class Gate(unittest.TestCase):
    def test_book_sharpes_are_all_on_one_daily_basis(self):
        rows = [{"experiment": "etf-sma-trend", "sharpe": 9.0, "sr_per_period": 0.05},
                {"experiment": "kama-trend-etf", "sharpe": 0.504}]
        with mock.patch.object(st.registry, "family_rows", return_value=rows) as fr:
            self.assertEqual(st.book_srs(st.spec()), [0.05, 0.504 / 252 ** 0.5])
        self.assertEqual(fr.call_args.args, (st.EXPERIMENT, st.spec()["book_family"]))
        with self.assertRaises(SystemExit):
            st.daily_srs([{"experiment": "x"}])

    def test_the_families_are_committed_tomls_and_split_by_what_they_tested(self):
        cfg = st.spec()
        for name in cfg["book_family"] + cfg["pair_family"]:
            with self.subTest(name):
                self.assertTrue((st.registry.EXPERIMENTS / f"{name}.toml").exists())
        self.assertTrue({"etf-sma-trend-forecast-volmanaged", "growth-trend-equity-timing", "kama-trend-etf",
                         "macd-trend-etf", "high-52w-trend-etf"} <= set(cfg["book_family"]))
        self.assertIn("overnight-drift", cfg["pair_family"])
        self.assertFalse(set(cfg["book_family"]) & set(cfg["pair_family"]))

    def test_required_sharpe_solves_the_dsr_bar(self):
        srs = [0.01, 0.03, 0.05, 0.02]
        sr = st.required_sharpe(srs, 6, 2262, 0.9) / 252 ** 0.5
        star = st.metrics.expected_max_sr(srs, n_trials=10)
        z = (sr - star) * 2261 ** 0.5 / (1 + sr ** 2 / 2) ** 0.5
        self.assertAlmostEqual(z, st.NORMAL.inv_cdf(0.9), places=4)

    def test_the_toml_states_the_sharpe_the_develop_bar_requires_from_committed_trials(self):
        cfg = st.spec()
        # "Before any data": the family's rows without this experiment's own six, which count as not yet run. Once
        # its develop is committed (2026-11-23) its own Sharpes are in the file and are not part of that number.
        rows = [r for r in st.registry.family_rows(st.EXPERIMENT, cfg["book_family"])
                if r.get("experiment") != st.EXPERIMENT]
        need = st.required_sharpe(st.daily_srs(rows), 6, cfg["dev_sessions"], st.registry.DEFAULT_PROMOTION["min_dsr"])
        self.assertAlmostEqual(need, cfg["required_dev_sharpe"], delta=0.05)
        self.assertLess(need, 2.0)  # reachable: the mixed-unit family had made it about 4

    def test_pair_bar_is_bonferroni_over_the_overnight_looks_and_only_tightens(self):
        cfg = st.spec()
        self.assertEqual(st.pair_t_bar(cfg), 3.0)  # 30 committed overnight trials + 3: t 2.96, so the 3.0 floor
        with mock.patch.object(st.registry, "family_rows", return_value=[{}] * 30):
            self.assertAlmostEqual(st.pair_t_bar(cfg), 3.0)
        with mock.patch.object(st.registry, "family_rows", return_value=[{}] * 500):
            self.assertAlmostEqual(st.pair_t_bar(cfg), st.NORMAL.inv_cdf(1 - 0.05 / 503))

    def test_gate_alpha_is_the_lower_of_raw_and_over_tbill(self):
        # A book half in cash (beta 0.5) on a 5% bill: raw alpha is credited rf x (1 - beta), the excess one is not.
        rng = np.random.default_rng(3)
        idx = pd.bdate_range("2024-01-01", periods=500)
        bench = pd.Series(rng.normal(0.0004, 0.01, len(idx)), index=idx)
        book = 0.5 * bench + pd.Series(rng.normal(0.0, 0.002, len(idx)), index=idx)
        rf = pd.Series(0.05, index=idx)
        out = st.gate_alpha_t(book, bench, rf)
        self.assertLess(out["excess_alpha_t"], out["raw_alpha_t"])
        self.assertEqual(out["alpha_t"], out["excess_alpha_t"])

    def test_a_stale_tbill_refuses_the_look_before_any_data_loads(self):
        cfg = st.spec()
        stale = pd.Series(0.04, index=pd.bdate_range("2026-01-01", "2027-06-30"))
        res = {"rules": {"cleared_develop_bar": True, "selected": {"window": 50}}}
        with mock.patch.dict("os.environ", {"HOLDOUT_REVIEW": "#1"}), \
                mock.patch.object(st.cash_hurdle, "tbill", return_value=stale), \
                mock.patch.object(st, "load_dataset", side_effect=AssertionError("data loaded")):
            with self.assertRaises(SystemExit):
                st.holdout(res, cfg, False, today=date(2027, 12, 6))
        self.assertIsNone(res.get("holdout"))

    def test_holdout_refused_below_develop_bar_after_a_look_and_before_the_look_date(self):
        cfg = st.spec()
        with self.assertRaises(SystemExit):
            st.holdout({"rules": {"cleared_develop_bar": False}}, cfg, False)
        with self.assertRaises(SystemExit):
            st.holdout({"rules": {"cleared_develop_bar": True}, "holdout": {"at": "x"}}, cfg, False,
                       today=date(2027, 12, 7))
        with self.assertRaises(SystemExit):
            st.holdout({"rules": {"cleared_develop_bar": True}}, cfg, False, today=date(2027, 12, 5))

    def test_develop_records_six_trials_and_a_holdout_needs_the_review(self):
        # Synthetic prices only (a seeded random walk), never market data: it checks the plumbing, not the rule.
        rng = np.random.default_rng(7)
        cal = pd.bdate_range("2024-01-01", periods=420)
        names = ["A", "B", "C"]
        closes = {s: pd.Series(100 * np.exp(np.cumsum(rng.normal(0, 0.01, len(cal)))), index=cal)
                  for s in [st.CALENDAR, *names]}
        opens = {s: {str(d.date()): {"mark": float(c * (1 + rng.normal(0, 0.003))),
                                     "vwap": float(c * (1 + rng.normal(0, 0.002)))} for d, c in closes[s].items()}
                 for s in [st.CALENDAR, *names]}
        ds = {"closes": closes, "opens": opens}
        cfg = {**st.spec(), "universe": names, "dev": [str(cal[230].date()), str(cal[-1].date())]}
        tbill = pd.Series(0.04, index=cal)
        with mock.patch.object(st.registry, "append_trials") as append, \
                mock.patch.object(st.registry, "family_rows", return_value=[]), \
                mock.patch.object(st.cash_hurdle, "tbill", return_value=tbill):
            res = st.develop(cfg, ds)
        rows = append.call_args.args[0]
        self.assertEqual(sorted((r["config"]["window"], r["config"]["decision_price"]) for r in rows),
                         sorted((n, a) for n in (50, 100, 200) for a in ("close", "pre_open")))
        self.assertTrue(all(r["sr_per_period"] is not None for r in rows))
        self.assertIn(res["rules"]["selected"]["window"], (50, 100, 200))
        self.assertEqual(set(res["rules"]["checks"]), {"dsr", "excess", "pair", "pair_every_window"})
        self.assertEqual(res["rules"]["selected"]["pair_t_bar"], 3.0)
        self.assertEqual(set(res["sample"]["dev"]["pair_without_hindsight_names"]), {50, 100, 200})
        self.assertIn("equal_weight_hold_cagr", res["sample"]["dev"])
        self.assertEqual(res["verdict"], "in-progress" if res["rules"]["cleared_develop_bar"] else "no edge")
        res["rules"]["cleared_develop_bar"] = True
        with mock.patch.dict("os.environ", {"HOLDOUT_REVIEW": ""}), self.assertRaises(SystemExit):
            st.holdout(res, cfg, False, ds=ds, today=date(2027, 12, 6))
        cfg["holdout"] = cfg["dev"]
        with mock.patch.dict("os.environ", {"HOLDOUT_REVIEW": "#1"}), \
                mock.patch.object(st.cash_hurdle, "tbill", return_value=tbill):
            out = st.holdout(res, cfg, False, ds=ds, today=date(2027, 12, 6))
        h = out["holdout"]
        self.assertEqual(set(h["checks"]), {"sharpe", "t", "alpha_t", "max_dd", "sessions", "excess", "pair"})
        self.assertEqual((h["review"], h["early_look"], h["contaminated"], h["looks"]), ("#1", False, False, 1))
        self.assertEqual(out["verdict"], "edge" if all(h["checks"].values()) else "no edge")


if __name__ == "__main__":
    unittest.main()

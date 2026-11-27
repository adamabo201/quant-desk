"""The earnings-night-reaction study (QUEUE row 87, #3446) on synthetic 1-minute bars only: the event-time join,
the signal, entry and exit bars, the book, the control nights (#3441) and the coverage and holdout refusals."""
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from lab.research.studies import earnings_night_reaction as en

CFG = en.spec()
COST = 0.0035
DAY = pd.Timestamp("2026-03-04")
NEXT = pd.Timestamp("2026-03-05")
SESSIONS = pd.DatetimeIndex(pd.bdate_range("2026-03-02", "2026-03-06"))


def bars(rows: dict) -> pd.DataFrame:
    """{'YYYY-MM-DD HH:MM' New York: (open, close, volume, vwap)} -> the module's minute frame."""
    idx = pd.DatetimeIndex([pd.Timestamp(k) for k in rows])
    f = pd.DataFrame([list(v) for v in rows.values()], columns=["o", "c", "v", "vw"], index=idx, dtype=float)
    return f.sort_index()


def sub(*accepted: str, form: str = "8-K", items: str = "2.02,9.01") -> pd.DataFrame:
    """EDGAR submissions rows; acceptance times in UTC as EDGAR gives them."""
    return pd.DataFrame({"form": [form] * len(accepted), "filed": pd.to_datetime([a[:10] for a in accepted]),
                         "accepted": list(accepted), "items": [items] * len(accepted)})


def spy_flat() -> pd.DataFrame:
    return bars({f"2026-03-04 {h}": (100, 100, 1000, 100) for h in
                 ["15:59", *[f"16:{m:02d}" for m in range(0, 60)], *[f"17:{m:02d}" for m in range(0, 60)]]})


class Spec(unittest.TestCase):
    def test_spec_matches_preregistration(self):
        self.assertEqual((CFG["dev"], CFG["holdout"]), (["2016-02-01", "2026-11-13"], ["2026-11-16", "2027-11-12"]))
        self.assertAlmostEqual(CFG["entry_cost"] + CFG["exit_cost"], COST)
        self.assertAlmostEqual(CFG["borrow_night"], 0.03 / 252)
        self.assertEqual(len(CFG["grid"]), 4)
        self.assertEqual((CFG["signal_minutes"], CFG["entry_minutes"], CFG["control_lookback"]), (30, 5, 120))
        self.assertEqual(CFG["look_after"], date(2027, 11, 15))
        self.assertEqual((CFG["min_coverage"], CFG["min_dev_events"], CFG["min_controlled_events"]), (0.8, 500, 100))

    def test_spec_refuses_an_unknown_family_member(self):
        exp = en.registry.Experiment.load(en.EXPERIMENT)
        exp.fixed = {**exp.fixed, "deflation_family": [*exp.fixed["deflation_family"], "no-such-experiment"]}
        with mock.patch.object(en.registry.Experiment, "load", return_value=exp), self.assertRaises(SystemExit):
            en.spec()


class EventTimeJoin(unittest.TestCase):
    member = staticmethod(lambda d: True)

    def ev(self, *accepted, member=None, sessions=SESSIONS, window=("2026-03-02", "2026-03-06")):
        return en.events(sub(*accepted), member or self.member, sessions, list(window), CFG)

    def test_acceptance_minute_signal_bar_and_entry_window(self):
        e = self.ev("2026-03-04T21:07:30.000Z")  # 16:07:30 ET (EST)
        self.assertEqual(len(e), 1)
        a = e["a"].iloc[0]
        self.assertEqual(a, pd.Timestamp("2026-03-04 16:07"))
        self.assertEqual(e["next_session"].iloc[0], NEXT)
        # the late bar is a + 29 = 16:36; the entry window 16:37-16:41
        name = bars({"2026-03-04 15:59": (50, 50, 1, 50), "2026-03-04 16:36": (55, 55, 1, 55),
                     "2026-03-04 16:37": (60, 60, 1, 60), "2026-03-04 16:41": (62, 62, 1, 62),
                     "2026-03-04 16:42": (99, 99, 100, 99)})
        self.assertAlmostEqual(en.reaction(name, spy_flat(), a), 0.10)
        self.assertAlmostEqual(en.entry_vwap(name, a), 61.0)

    def test_outside_the_window_off_session_or_not_a_member_is_no_event(self):
        self.assertTrue(self.ev("2026-03-04T20:59:59.000Z").empty)          # 15:59:59 ET
        self.assertTrue(self.ev("2026-03-04T23:31:00.000Z").empty)          # 18:31 ET
        self.assertEqual(len(self.ev("2026-03-04T23:30:59.000Z")), 1)       # 18:30 ET is inside
        self.assertTrue(self.ev("2026-03-07T21:30:00.000Z", window=("2026-03-02", "2026-03-10")).empty)  # Saturday
        self.assertTrue(self.ev("2026-03-04T21:30:00.000Z", member=lambda d: d != DAY).empty)

    def test_an_event_on_the_windows_last_session_is_dropped(self):
        self.assertTrue(self.ev("2026-03-06T21:30:00.000Z").empty)
        self.assertTrue(self.ev("2026-03-05T21:30:00.000Z", window=("2026-03-02", "2026-03-05")).empty)

    def test_the_dedupe_count_is_the_after_hours_releases_it_drops(self):
        s = sub("2026-03-02T21:30:00.000Z", "2026-03-04T21:30:00.000Z")
        kept = self.ev("2026-03-02T21:30:00.000Z", "2026-03-04T21:30:00.000Z")
        got = en.suppressed_days(s, self.member, SESSIONS, ["2026-03-02", "2026-03-06"], CFG, kept)
        self.assertEqual(got, [DAY])
        morning = sub("2026-03-02T13:00:00.000Z", "2026-03-04T21:30:00.000Z")   # 08:00 ET, then after hours
        kept = en.events(morning, self.member, SESSIONS, ["2026-03-02", "2026-03-06"], CFG)
        self.assertTrue(kept.empty)
        self.assertEqual(en.suppressed_days(morning, self.member, SESSIONS, ["2026-03-02", "2026-03-06"], CFG, kept),
                         [DAY])

    def test_early_close_days_give_no_event(self):
        for d in ("2025-07-03", "2018-12-24", "2025-11-28", "2024-11-29"):
            self.assertTrue(en.early_close(pd.Timestamp(d)), d)
        for d in ("2025-07-02", "2025-11-27", "2026-03-04"):
            self.assertFalse(en.early_close(pd.Timestamp(d)), d)
        s = pd.DatetimeIndex(pd.bdate_range("2025-07-01", "2025-07-08")).drop(pd.Timestamp("2025-07-04"))
        self.assertTrue(en.events(sub("2025-07-03T20:30:00.000Z"), self.member, s, ["2025-07-01", "2025-07-08"],
                                  CFG).empty)

    def test_one_event_per_twenty_days_and_not_an_amendment(self):
        e = self.ev("2026-03-02T21:30:00.000Z", "2026-03-04T21:30:00.000Z")
        self.assertEqual(list(e["day"]), [pd.Timestamp("2026-03-02")])
        self.assertTrue(en.events(sub("2026-03-04T21:30:00.000Z", form="8-K/A"), self.member, SESSIONS,
                                  ["2026-03-02", "2026-03-06"], CFG).empty)
        self.assertTrue(en.events(sub("2026-03-04T21:30:00.000Z", items="8.01"), self.member, SESSIONS,
                                  ["2026-03-02", "2026-03-06"], CFG).empty)


class Signal(unittest.TestCase):
    a = pd.Timestamp("2026-03-04 16:10")

    def test_reaction_is_the_name_minus_spy_over_the_same_two_bars(self):
        name = bars({"2026-03-04 15:59": (100, 100, 1, 100), "2026-03-04 16:39": (106, 106, 1, 106)})
        spy = bars({"2026-03-04 15:59": (400, 400, 1, 400), "2026-03-04 16:39": (404, 404, 1, 404),
                    "2026-03-04 16:40": (440, 440, 1, 440)})
        self.assertAlmostEqual(en.reaction(name, spy, self.a), 0.06 - 0.01)

    def test_the_last_bar_in_a_plus_25_to_29_and_none_without_one(self):
        name = bars({"2026-03-04 15:59": (100, 100, 1, 100), "2026-03-04 16:35": (103, 103, 1, 103),
                     "2026-03-04 16:40": (150, 150, 1, 150)})
        self.assertAlmostEqual(en.reaction(name, spy_flat(), self.a), 0.03)       # 16:35 = a + 25
        late = bars({"2026-03-04 15:59": (100, 100, 1, 100), "2026-03-04 16:34": (103, 103, 1, 103),
                     "2026-03-04 16:40": (150, 150, 1, 150)})
        self.assertIsNone(en.reaction(late, spy_flat(), self.a))                 # 16:34 = a + 24, 16:40 = a + 30
        no_close = bars({"2026-03-04 15:58": (100, 100, 1, 100), "2026-03-04 16:39": (103, 103, 1, 103)})
        self.assertIsNone(en.reaction(no_close, spy_flat(), self.a))
        spy_gap = spy_flat().drop(pd.Timestamp("2026-03-04 15:59"))
        self.assertIsNone(en.reaction(name, spy_gap, self.a))

    def test_follow_and_fade_take_opposite_sides_and_a_small_move_no_trade(self):
        n = {"reaction": 0.05, "entry": 100.0, "exit": 102.0}
        follow, fade = en.trade(n, "follow", 0.02, CFG), en.trade(n, "fade", 0.02, CFG)
        self.assertEqual((follow["side"], fade["side"]), (1, -1))
        self.assertAlmostEqual(follow["net"], 0.02 - COST)
        self.assertAlmostEqual(fade["net"], -0.02 - COST - 0.03 / 252)
        self.assertIsNone(en.trade(n, "follow", 0.06, CFG))
        self.assertIsNone(en.trade({**n, "entry": None}, "follow", 0.02, CFG))
        self.assertIsNone(en.trade({**n, "exit": float("nan")}, "follow", 0.02, CFG))

    def test_entry_vwap_over_exactly_five_bars(self):
        name = bars({"2026-03-04 16:39": (1, 1, 1000, 1), "2026-03-04 16:40": (10, 10, 1, 10),
                     "2026-03-04 16:42": (20, 20, 3, 20), "2026-03-04 16:44": (30, 30, 1, 30),
                     "2026-03-04 16:45": (999, 999, 1000, 999)})
        self.assertAlmostEqual(en.entry_vwap(name, self.a), (10 + 60 + 30) / 5)
        self.assertIsNone(en.entry_vwap(bars({"2026-03-04 16:39": (1, 1, 1, 1)}), self.a))

    def test_exit_is_the_next_sessions_0930_open(self):
        name = bars({"2026-03-05 09:29": (7, 7, 1, 7), "2026-03-05 09:30": (8, 9, 1, 8.5),
                     "2026-03-05 09:31": (10, 10, 1, 10)})
        self.assertEqual(en.exit_open(name, NEXT), 8.0)
        self.assertIsNone(en.exit_open(name.drop(pd.Timestamp("2026-03-05 09:30")), NEXT))

    def test_dollar_volume_is_a_to_a_plus_29(self):
        name = bars({"2026-03-04 16:09": (1, 1, 999, 1), "2026-03-04 16:10": (10, 10, 2, 10),
                     "2026-03-04 16:39": (20, 20, 1, 20), "2026-03-04 16:40": (99, 99, 999, 99)})
        self.assertEqual(en.dollar_volume(name, self.a), 40.0)


class Book(unittest.TestCase):
    def test_caps_pro_rata_borrow_and_costs(self):
        days = pd.DatetimeIndex(["2026-03-04", "2026-03-05", "2026-03-06"])
        big = 1e9
        trades = [{"day": "2026-03-04", "net": 0.01, "dollar_volume": big},          # 10% cap: $5,000
                  {"day": "2026-03-04", "net": 0.02, "dollar_volume": 100_000.0}]    # 2% of volume: $2,000
        out = en.book(trades, days, CFG)
        self.assertAlmostEqual(out["2026-03-04"], (5000 * 0.01 + 2000 * 0.02) / 50_000)
        self.assertEqual((out["2026-03-05"], out["2026-03-06"]), (0.0, 0.0))
        crowded = [{"day": "2026-03-05", "net": 0.01, "dollar_volume": big} for _ in range(12)]
        self.assertAlmostEqual(en.book(crowded, days, CFG)["2026-03-05"], 0.01)   # 12 x $5,000 scaled to $50,000
        short = en.trade({"reaction": -0.05, "entry": 100.0, "exit": 100.0}, "follow", 0.02, CFG)
        self.assertAlmostEqual(short["net"], -COST - 0.03 / 252)


class Controls(unittest.TestCase):
    sessions = pd.DatetimeIndex(pd.bdate_range("2025-06-02", periods=200))

    def test_no_filing_nights_inside_the_lookback_only(self):
        k = 150
        night_with_8k = self.sessions[148]
        times = np.array([np.datetime64(night_with_8k + pd.Timedelta(hours=17))])
        got = en.control_nights(k, self.sessions, times, 120)
        self.assertNotIn(148, got)
        self.assertIn(149, got)
        self.assertEqual(min(got), 30)                 # k - 120; session 29 is older than 120 sessions
        self.assertNotIn(k, got)
        before_open = np.array([np.datetime64(self.sessions[100] + pd.Timedelta(hours=9, minutes=30))])
        self.assertNotIn(99, en.control_nights(k, self.sessions, before_open, 120))   # 09:30 next day counts
        after_open = np.array([np.datetime64(self.sessions[100] + pd.Timedelta(hours=9, minutes=31))])
        self.assertIn(99, en.control_nights(k, self.sessions, after_open, 120))

    def test_the_control_takes_its_side_from_its_own_move_never_the_events(self):
        # The event jumps +5% (follow: long); the control night falls 3% from 15:59 to 16:29, so follow is short there,
        # and the 16:30-16:34 VWAP is its entry: a later fall earns the control money only as a short (#3441).
        c_day, c_next = pd.Timestamp("2026-03-03"), pd.Timestamp("2026-03-04")
        name = bars({"2026-03-03 15:59": (100, 100, 1, 100), "2026-03-03 16:29": (97, 97, 1, 97),
                     "2026-03-03 16:30": (97, 97, 1, 96), "2026-03-04 09:30": (90, 90, 1, 90)})
        spy = bars({"2026-03-03 15:59": (400, 400, 1, 400), "2026-03-03 16:29": (400, 400, 1, 400)})
        cn = en.night(name, spy, en._at(c_day, en.CONTROL_A), c_next, CFG)
        self.assertAlmostEqual(cn["reaction"], -0.03)
        self.assertEqual(cn["entry"], 96.0)
        ctl = en.trade(cn, "follow", 0.02, CFG)
        self.assertEqual(ctl["side"], -1)
        self.assertAlmostEqual(ctl["net"], -(90 / 96 - 1) - COST - 0.03 / 252)
        ds = {"sessions": pd.Series(SESSIONS),
              "events": pd.DataFrame([{"event_id": 0, "ticker": "X", "day": DAY, "reaction": 0.05, "entry": 100.0,
                                       "exit": 101.0, "dollar_volume": 1e9}]),
              "controls": pd.DataFrame([{"event_id": 0, "night": c_day, **{k: cn[k] for k in
                                                                            ("reaction", "entry", "exit")}}])}
        r = en.run_config(ds, ["2026-03-02", "2026-03-06"], "follow", 0.02, CFG)
        self.assertAlmostEqual(r["control"]["mean_bp"], ((0.01 - COST) - ctl["net"]) * 1e4, places=3)

    def test_a_control_under_the_threshold_leaves_the_event_out_of_the_comparison_only(self):
        ds = {"sessions": pd.Series(SESSIONS),
              "events": pd.DataFrame([{"event_id": 0, "ticker": "X", "day": DAY, "reaction": 0.05, "entry": 100.0,
                                       "exit": 101.0, "dollar_volume": 1e9}]),
              "controls": pd.DataFrame([{"event_id": 0, "night": SESSIONS[0], "reaction": 0.01, "entry": 1.0,
                                         "exit": 1.0}])}
        r = en.run_config(ds, ["2026-03-02", "2026-03-06"], "follow", 0.02, CFG)
        self.assertEqual((r["net"]["n"], r["control"]["n"]), (1, 0))


class Clustered(unittest.TestCase):
    def test_t_is_over_date_means(self):
        d = pd.DatetimeIndex(["2026-03-02", "2026-03-02", "2026-03-03", "2026-03-04"])
        out = en.clustered(pd.Series([0.01, 0.03, 0.01, 0.03], index=d))
        per = np.array([0.02, 0.01, 0.03])
        self.assertEqual((out["n"], out["dates"]), (4, 3))
        self.assertAlmostEqual(out["t"], round(per.mean() / (per.std(ddof=1) / np.sqrt(3)), 3))
        self.assertAlmostEqual(out["mean_bp"], 200.0)


class Fetch(unittest.TestCase):
    def test_requests_stop_at_the_exit_bar_and_a_silent_chunk_stores_nothing(self):
        need = {"event": {"X": pd.Timestamp("2026-03-04 16:10")}, "control": {"A", "B"}}
        calls = []

        def fake(symbols, start, end, asof=None):
            calls.append((tuple(symbols), start, end, asof))
            return {s: [] for s in symbols}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(en, "CACHE", Path(tmp)), \
                mock.patch.object(en, "fetch", side_effect=fake):
            with self.assertRaises(SystemExit):
                en.fetch_night(DAY, NEXT, need, CFG)
            self.assertFalse(any(Path(tmp).rglob("*.json")))
        self.assertEqual(calls[0], (("X",), pd.Timestamp("2026-03-04 15:55"), pd.Timestamp("2026-03-05 09:30:59"),
                                    "2026-03-04"))
        self.assertEqual(calls[1][2], pd.Timestamp("2026-03-04 16:34:59"))

    def test_missing_session_is_judged_over_the_whole_control_set_not_a_chunk(self):
        # 201 control names: the last chunk (one name) has no bar, the first has; the night is stored, not refused.
        names = [f"S{i:03d}" for i in range(201)]
        need = {"event": {}, "control": set(names)}

        def fake(symbols, start, end, asof=None):
            t = "2026-03-04T20:59:00Z" if end.hour == 16 else "2026-03-05T14:30:00Z"
            return {s: ([{"t": t, "o": 1, "c": 1, "v": 1, "vw": 1}] if s != names[-1] else []) for s in symbols}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(en, "CACHE", Path(tmp)), \
                mock.patch.object(en, "fetch", side_effect=fake) as f:
            en.fetch_night(DAY, NEXT, need, CFG)
            self.assertEqual([len(c.args[0]) for c in f.call_args_list[:2]], [200, 1])
            meta = json.loads((Path(tmp) / "nights" / "2026-03-04.json").read_text())
        self.assertEqual(len(meta["control"]), 201)

    def test_a_cached_night_is_never_refetched(self):
        need = {"event": {"X": pd.Timestamp("2026-03-04 16:10")}, "control": {"A"}}
        row = {"t": "2026-03-04T20:59:00Z", "o": 1, "c": 1, "v": 1, "vw": 1}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(en, "CACHE", Path(tmp)), \
                mock.patch.object(en, "fetch", side_effect=lambda s, *_: {x: [row] for x in s}) as f:
            en.fetch_night(DAY, NEXT, need, CFG)
            n = f.call_count
            en.fetch_night(DAY, NEXT, need, CFG)
            self.assertEqual(f.call_count, n)
            meta = json.loads((Path(tmp) / "nights" / "2026-03-04.json").read_text())
        self.assertEqual((meta["event"], meta["control"]), (["X"], ["A"]))


def _ds(n_days: int = 300, seed: int = 3) -> dict:
    """A synthetic dataset (random reactions and moves, never market data): plumbing only."""
    rng = np.random.default_rng(seed)
    sessions = pd.DatetimeIndex(pd.bdate_range("2017-01-02", periods=n_days))
    ev = []
    for i in range(n_days - 1):
        r = rng.normal(0, 0.05)
        ev.append({"event_id": i, "ticker": f"N{i % 7}", "day": sessions[i], "reaction": r, "entry": 100.0,
                   "exit": 100 * (1 + rng.normal(0, 0.02)), "dollar_volume": 1e9, "left_index": False,
                   "has_signal_bar": True, "has_close_bar": True, "has_exit_bar": True})
    ctl = [{"event_id": i, "night": sessions[max(0, i - 1)], "reaction": rng.normal(0, 0.05), "entry": 100.0,
            "exit": 100 * (1 + rng.normal(0, 0.02))} for i in range(n_days - 1)]
    return {"sessions": pd.Series(sessions), "events": pd.DataFrame(ev), "controls": pd.DataFrame(ctl),
            "unresolved": [], "members_sha256": "x"}


class Gate(unittest.TestCase):
    def setUp(self):
        self.ds = _ds()
        self.cfg = {**CFG, "dev": ["2017-01-02", str(pd.Timestamp(self.ds["sessions"].iloc[-1]).date())]}
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cov = Path(self.tmp.name) / "cov.json"
        patcher = mock.patch.object(en, "COVERAGE", self.cov)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tbill = pd.Series(0.02, index=pd.bdate_range("2016-01-01", "2027-12-31"))

    def test_coverage_under_the_bar_in_any_year_fails(self):
        ev = self.ds["events"].copy()
        ev.loc[ev.index[:10], "has_exit_bar"] = False                      # 2017: 10 of 260 uncovered
        self.assertTrue(en.coverage(ev, self.cfg["dev"], 0.8)["passed"])
        ev.loc[ev.index[:60], "has_signal_bar"] = False                    # 2017: 60 of 260 uncovered
        out = en.coverage(ev, self.cfg["dev"], 0.8)
        self.assertFalse(out["passed"])
        self.assertLess(out["by_year"]["2017"]["share"], 0.8)
        self.assertEqual(out["by_year"]["2017"]["uncovered_tickers"], [f"N{i}" for i in range(7)])
        self.assertIsNone(en.coverage(ev, ["2016-02-01", "2017-12-31"], 0.8)["by_year"]["2016"]["share"])
        self.assertFalse(en.coverage(self.ds["events"], ["2016-02-01", "2017-12-31"], 0.8)["passed"])  # no 2016 event

    def test_the_coverage_step_exits_1_with_no_trial(self):
        ds = {**self.ds, "events": self.ds["events"].assign(has_exit_bar=False)}
        with mock.patch.object(en, "load_dataset", return_value=ds), \
                mock.patch.object(en.registry, "append_trials") as append:
            self.assertEqual(en.main(["--coverage"]), 1)
        append.assert_not_called()
        self.assertFalse(json.loads(self.cov.read_text())["passed"])

    def test_develop_refuses_without_a_passing_coverage_file_for_the_same_data(self):
        with mock.patch.object(en.registry, "append_trials") as append, \
                mock.patch.object(en.registry, "family_rows", return_value=[]), \
                mock.patch.object(en.cash_hurdle, "tbill", return_value=self.tbill):
            with self.assertRaises(SystemExit):
                en.develop(self.cfg, self.ds)
            self.cov.write_text(json.dumps({"passed": True, "fingerprint": "sha256:other"}))
            with self.assertRaises(SystemExit):
                en.develop(self.cfg, self.ds)
        append.assert_not_called()

    def test_a_family_row_without_a_sharpe_stops_develop_before_any_trial(self):
        self.cov.write_text(json.dumps({"passed": True, "fingerprint": en.fingerprint(self.ds, self.cfg["dev"][1])}))
        with mock.patch.object(en.registry, "append_trials") as append, \
                mock.patch.object(en.registry, "family_rows", return_value=[{"experiment": "news-drift-big-names"}]), \
                mock.patch.object(en.cash_hurdle, "tbill", return_value=self.tbill), \
                self.assertRaisesRegex(SystemExit, "per-period Sharpe"):
            en.develop(self.cfg, self.ds)
        append.assert_not_called()

    def test_develop_records_four_trials_and_a_holdout_needs_the_review(self):
        self.cov.write_text(json.dumps({"passed": True, "fingerprint": en.fingerprint(self.ds, self.cfg["dev"][1])}))
        with mock.patch.object(en.registry, "append_trials") as append, \
                mock.patch.object(en.registry, "family_rows", return_value=[]), \
                mock.patch.object(en.cash_hurdle, "tbill", return_value=self.tbill):
            res = en.develop(self.cfg, self.ds)
        rows = append.call_args.args[0]
        self.assertEqual(sorted((r["config"]["direction"], r["config"]["threshold"]) for r in rows),
                         sorted((d, t) for d in ("follow", "fade") for t in (0.02, 0.04)))
        self.assertTrue(all(r["sr_per_period"] is not None for r in rows))
        best = max(res["trials"], key=lambda t: t["net"]["t"])
        self.assertEqual(res["rules"]["selected"]["direction"], best["direction"])
        self.assertEqual(set(res["rules"]["checks"]), {"net", "control", "events", "excess", "dsr"})
        self.assertEqual(res["verdict"], "in-progress" if res["rules"]["cleared_develop_bar"] else "no edge")
        res["rules"]["cleared_develop_bar"] = True
        with mock.patch.dict("os.environ", {"HOLDOUT_REVIEW": ""}), self.assertRaises(SystemExit):
            en.holdout(res, self.cfg, False, ds=self.ds, today=date(2027, 11, 15))
        with mock.patch.dict("os.environ", {"HOLDOUT_REVIEW": "#1"}), self.assertRaises(SystemExit):
            en.holdout(res, self.cfg, False, ds=self.ds, today=date(2027, 11, 14))   # before look_after
        cfg = {**self.cfg, "holdout": self.cfg["dev"]}
        with mock.patch.dict("os.environ", {"HOLDOUT_REVIEW": "#1"}), \
                mock.patch.object(en.cash_hurdle, "tbill", return_value=self.tbill):
            out = en.holdout(res, cfg, False, ds=self.ds, today=date(2027, 11, 15))
        h = out["holdout"]
        self.assertEqual(set(h["checks"]), {"net", "control", "events", "excess", "max_dd"})
        self.assertEqual((h["review"], h["early_look"], h["contaminated"], h["looks"]), ("#1", False, False, 1))

    def test_holdout_refused_below_the_develop_bar_and_without_review_before_data(self):
        with self.assertRaises(SystemExit):
            en.holdout({"rules": {"cleared_develop_bar": False}}, CFG, False)
        with mock.patch.dict("os.environ", {"HOLDOUT_REVIEW": ""}), \
                mock.patch.object(en, "spec", side_effect=AssertionError("loaded")), \
                self.assertRaisesRegex(SystemExit, "HOLDOUT_REVIEW"):
            en.main(["--holdout"])


if __name__ == "__main__":
    unittest.main()

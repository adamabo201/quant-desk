"""credit-spread-equity-filter (queue row 11): the publication lag, the median-or-falling rule, staleness and no
lookahead.

Offline: the spread is synthetic or the committed snapshot; no prices are read and FRED is never fetched."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.trading import live
from lab.research import registry
from lab.data import loaders as data
from lab.strategies.library import STRATEGIES
from lab.strategies.ls import credit_state

SESSIONS = pd.bdate_range('2010-01-04', periods=400)


def panel(index=SESSIONS) -> dict:
    close = pd.DataFrame({'SPY': 100.0, 'BIL': 50.0}, index=index)
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def run(spread: pd.Series, p=None, **kw) -> pd.DataFrame:
    params = {'window': 5, 'fall': 3, 'rebalance': 1, **kw}
    return STRATEGIES['credit_filter'](p or panel(), spread_loader=lambda _s: spread, **params)


class CreditState(unittest.TestCase):
    def test_an_observation_is_used_from_the_second_session_after_its_date(self):
        spread = pd.Series(5.0, index=SESSIONS[:50])
        spread.iloc[49] = 1.0  # below its median: risk-on
        state = credit_state(spread, SESSIONS, window=5, fall=3, lag=2, max_stale=10)
        self.assertEqual(state.iloc[50], 0.0)   # first session after: not yet
        self.assertEqual(state.iloc[51], 1.0)   # second session after: used

    def test_below_the_median_or_falling_is_risk_on_and_neither_is_not(self):
        def last(values):  # the state of the last observation, window 5, fall 3, used from the next session
            spread = pd.Series(values, index=SESSIONS[:len(values)], dtype=float)
            return credit_state(spread, SESSIONS, window=5, fall=3, lag=1, max_stale=100).iloc[len(values)]
        self.assertEqual(last([2.0] * 20), 0.0)                        # equal to both: neither
        self.assertEqual(last(range(20)), 0.0)                         # rising: above both
        self.assertEqual(last([10, 10, 10, 10, 10, 1, 10, 10, 1]), 1.0)  # below the median 10, equal to 3 earlier
        self.assertEqual(last([1, 1, 1, 1, 30, 50, 40, 40, 45]), 1.0)    # above the median 40, below 50 3 earlier
        self.assertEqual(last([1, 1, 1, 1, 30, 30, 30, 31, 30.5]), 0.0)  # above the median 30 and 30 3 earlier
        self.assertEqual(last([1, 1, 1, 1, 30, 30, 40, 40, 35]), 0.0)    # equal to the median 35, above 30

    def test_both_tests_need_to_be_warm(self):
        spread = pd.Series(np.arange(10.0, 0.0, -1.0), index=SESSIONS[:10])  # falling throughout
        state = credit_state(spread, SESSIONS, window=5, fall=7, lag=1, max_stale=100)
        self.assertTrue(state.iloc[:8].isna().all())  # observation 7 is the first with 7 earlier ones
        self.assertEqual(state.iloc[8], 1.0)

    def test_a_stale_observation_gives_no_signal(self):
        spread = pd.Series(np.arange(30.0, 0.0, -1.0), index=SESSIONS[:30])
        state = credit_state(spread, SESSIONS, window=5, fall=3, lag=2, max_stale=10)
        self.assertEqual(state.iloc[31], 1.0)
        self.assertEqual(state.iloc[29 + 10], 1.0)
        self.assertTrue(np.isnan(state.iloc[29 + 11]))

    def test_holiday_rows_are_dropped(self):
        spread = pd.Series([5.0, np.nan, 5.0, 5.0, 5.0, 1.0], index=SESSIONS[:6])
        state = credit_state(spread, SESSIONS, window=5, fall=3, lag=1, max_stale=10)
        self.assertEqual(state.iloc[6], 1.0)


class CreditFilter(unittest.TestCase):
    def test_holds_spy_when_risk_on_and_bil_otherwise(self):
        spread = pd.Series(np.r_[np.full(100, 5.0), np.full(100, 9.0), np.full(200, 1.0)], index=SESSIONS)
        w = run(spread)
        self.assertEqual(w['BIL'].iloc[150], 1.0)  # wide and flat
        self.assertEqual(w['SPY'].iloc[202], 1.0)  # observation 200 (tighter) used from session 202
        self.assertEqual(w['BIL'].iloc[201], 1.0)
        self.assertTrue((w.sum(axis=1) == 1.0).all())

    def test_bil_when_not_warm_and_cash_before_a_fund_lists(self):
        spread = pd.Series(np.arange(400.0, 0.0, -1.0), index=SESSIONS)
        p = panel()
        p['close'].loc[SESSIONS[:3], 'BIL'] = np.nan
        w = run(spread, p, window=50)
        self.assertEqual(w.iloc[0].sum(), 0.0)
        self.assertEqual(w['BIL'].iloc[10], 1.0)
        self.assertEqual(w['SPY'].iloc[60], 1.0)

    def test_no_lookahead(self):
        rng = np.random.default_rng(11)
        spread = pd.Series(rng.normal(size=400).cumsum() + 50, index=SESSIONS)
        full = run(spread, window=20, fall=5, rebalance=21)
        for cut in (100, 237, 350):
            part = run(spread.iloc[:cut], window=20, fall=5, rebalance=21)
            pd.testing.assert_frame_equal(full.iloc[:cut + 1], part.iloc[:cut + 1])

    def test_monthly_check(self):
        spread = pd.Series(np.r_[np.arange(100.0, 200.0), np.arange(300.0, 0.0, -1.0)], index=SESSIONS)
        w = run(spread, rebalance=21)
        self.assertEqual(w['SPY'].iloc[102:105].tolist(), [0.0, 0.0, 0.0])  # held until row 105 = 5 x 21
        self.assertEqual(w['SPY'].iloc[105], 1.0)


class Spec(unittest.TestCase):
    def test_the_experiment_loads_with_one_frozen_trial(self):
        exp = registry.Experiment.load('credit-spread-equity-filter')
        self.assertFalse(getattr(exp, 'refused', None))
        self.assertTrue(exp.live)  # proposed 2026-10-23, capped at 10% (LiveSleeve below)
        self.assertEqual(len(exp.configs()), 1)
        self.assertEqual(exp.configs()[0]['window'], 252)
        self.assertEqual(exp.configs()[0]['fall'], 21)
        self.assertIn(exp.strategy, STRATEGIES)

    def test_the_committed_snapshot_covers_both_windows(self):
        spread = data.fred('BAA10Y')
        self.assertLessEqual(spread.index[0], pd.Timestamp('1986-01-02'))
        self.assertGreaterEqual(spread.index[-1], pd.Timestamp('2017-12-29'))
        self.assertGreater(len(spread.loc[:'1991-12-31'].dropna()), 252 + 21)


class LiveSleeve(unittest.TestCase):
    """Approved by the owner on 2026-10-23 (ADR 0019 OD1, PR #1171): 10% of equity, the -25% latched kill, today's BAA10Y
    from FRED."""
    NAME = 'credit-spread-equity-filter'
    BOOK = {'credit-spread-equity-filter': 0.671248, 'etf-sma-trend': 0.968833, 'etf-tsmom-ls': 0.418658,
            'crypto-trend': 1.0, 'crypto-trend-basket': 1.0}
    TIERS = {'crypto-trend': 'INCUBATE', 'crypto-trend-basket': 'INCUBATE'}
    # The rules of that day: etf-tsmom-ls was capped at 10% (the cap left with its retirement, live.RETIRED)
    TSMOM_CAP = {'max': 0.10, 'decided': '2026-09-26', 'by': 'user', 'reason': 'CPCV PBO 0.89',
                 'freed_to': ['etf-sma-trend', 'etf-sma-trend-volmanaged'], 'kill': registry.INCUBATION['kill_drawdown']}

    def setUp(self):
        memo = patch.dict(data._FRED_LIVE_FAILED, clear=True)  # the live-failure note is process state
        memo.start()
        self.addCleanup(memo.stop)
        for state in (live._FRED_WARNED, data._SNAPSHOT_FALLBACK):  # warning throttle and fallback note: process state
            patcher = patch.dict(state, clear=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def book(self, names):
        states = {n: {'verdict': self.TIERS.get(n, 'PASS'), 'selected': {}, 'holdout': {'stress': {'sharpe': self.BOOK[n]}}}
                  for n in names}
        exp = lambda n: registry.Experiment(name=n, hypothesis='', strategy='sma_trend', universe=['SPY'], benchmark='SPY', dev=[],
                                            holdout=[], live=True)
        with patch.object(registry, 'list_experiments', return_value=list(states)), \
                patch.object(registry, 'load_state', side_effect=states.get), \
                patch.object(registry.Experiment, 'load', side_effect=exp), patch.dict(live.RETIRED, clear=True), \
                patch.dict(live.ALLOCATION_CAPS, {'etf-tsmom-ls': self.TSMOM_CAP}):
            return {e.name: e for e in live.passing()}

    def test_it_is_capped_at_10pct_with_the_25pct_kill_and_leaves_every_other_sleeve_as_it_was(self):
        before = self.book([n for n in self.BOOK if n != self.NAME])
        after = self.book(list(self.BOOK))
        self.assertAlmostEqual(after[self.NAME].allocation, 0.10, places=12)
        for name, e in before.items():
            self.assertAlmostEqual(after[name].allocation, e.allocation, places=12, msg=name)
        self.assertEqual(after[self.NAME].tier, 'promoted')
        rule = live.kill_rule(after[self.NAME])
        self.assertEqual((rule['kill_drawdown'], rule['rule']), (-0.25, 'allocation_cap'))
        self.assertEqual(live.ALLOCATION_CAPS[self.NAME]['kill'], registry.INCUBATION['kill_drawdown'])
        self.assertAlmostEqual(live.allocation_view(list(after.values()))['cash'], 0.04, places=9)  # was 0.14

    def test_the_live_signal_reads_fred_not_the_research_snapshot(self):
        seen = []
        exp = registry.Experiment.load(self.NAME)
        p = {k: v.reindex(columns=['SPY', 'BIL']) for k, v in panel(pd.bdate_range('2025-01-02', periods=300)).items()}
        fresh = pd.Series(1.0, index=pd.bdate_range('2023-01-02', p['close'].index[-3]))
        with patch.object(live, 'live_fred', side_effect=lambda s: seen.append(s) or fresh):
            live.strategy_targets(exp, p)
        self.assertEqual(seen, ['BAA10Y'])

    def test_fred_without_the_snapshot_fetches_and_caches(self):
        body = b'observation_date,BAA10Y\n2026-10-21,1.50\n2026-10-22,.\n2026-10-23,1.52\n'
        with tempfile.TemporaryDirectory() as tmp, patch.object(data, 'CACHE', Path(tmp)), \
                patch.object(data, '_get_bytes', return_value=body) as get:
            got = data.fred('BAA10Y', snapshot=False)
            again = data.fred('BAA10Y', snapshot=False)  # within MAX_AGE_HOURS: the cache, no second fetch
        self.assertEqual(get.call_count, 1)
        self.assertEqual(list(got), [1.50, 1.52])
        self.assertEqual(list(again), [1.50, 1.52])
        self.assertLessEqual(data.fred('BAA10Y').index[-1], pd.Timestamp('2026-10-19'))  # research still reads the snapshot

    def test_a_fred_outage_falls_back_to_the_snapshot_which_goes_stale_into_bil(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(data, 'CACHE', Path(tmp)), \
                patch.object(data, '_get_bytes', side_effect=TimeoutError('fred')), self.assertLogs('lab.trading.live', 'WARNING'):
            spread = live.live_fred('BAA10Y')
        self.assertTrue(spread.equals(data.fred('BAA10Y')))
        later = pd.bdate_range(spread.index[-1] + pd.Timedelta(days=1), periods=30)
        state = credit_state(spread, spread.index.append(later), 252, 21, 2, 10)
        self.assertTrue(state.iloc[-1:].isna().all())  # stale: credit_filter holds BIL, never SPY

    def test_the_live_fetch_is_one_short_attempt_and_research_keeps_its_retries(self):
        body = b'observation_date,BAA10Y\n2026-10-23,1.52\n'
        with tempfile.TemporaryDirectory() as tmp, patch.object(data, 'CACHE', Path(tmp)), \
                patch.object(data, '_get_bytes', return_value=body) as get:
            data.fred('BAA10Y', snapshot=False)
            data.fred('BAA10Y', refresh=True)  # a research refresh: the default retries and timeout
        self.assertEqual(get.call_args_list[0].kwargs, {'retries': 1, 'timeout': data.FRED_LIVE_TIMEOUT})
        self.assertLessEqual(data.FRED_LIVE_TIMEOUT, 10)
        self.assertEqual(get.call_args_list[1].kwargs, {})

    def test_a_hanging_fred_sleeps_no_backoff_and_is_not_retried_within_the_session(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(data, 'CACHE', Path(tmp)), \
                patch('urllib.request.urlopen', side_effect=TimeoutError('fred')) as wire, \
                patch.object(data.time, 'sleep') as sleep, self.assertLogs('lab.trading.live', 'WARNING'):
            first = live.live_fred('BAA10Y')
            second = live.live_fred('BAA10Y')  # the noted failure: straight to the fallback, no network
        self.assertEqual(wire.call_count, 1)
        self.assertEqual(wire.call_args.kwargs['timeout'], data.FRED_LIVE_TIMEOUT)
        sleep.assert_not_called()
        self.assertTrue(first.equals(data.fred('BAA10Y')) and second.equals(first))

    def test_the_failure_note_falls_back_to_the_cache_and_expires(self):
        body = b'observation_date,BAA10Y\n2026-10-23,1.52\n'
        with tempfile.TemporaryDirectory() as tmp, patch.object(data, 'CACHE', Path(tmp)):
            with patch.object(data, '_get_bytes', return_value=body):
                data.fred('BAA10Y', snapshot=False)
            with patch.object(data, 'MAX_AGE_HOURS', 0), patch.object(data, '_get_bytes', side_effect=TimeoutError('fred')) as get:
                self.assertEqual(list(data.fred('BAA10Y', snapshot=False)), [1.52])  # failed: the stale cache
                self.assertEqual(list(data.fred('BAA10Y', snapshot=False)), [1.52])  # noted: the cache, no fetch
                self.assertEqual(get.call_count, 1)
                data._FRED_LIVE_FAILED['BAA10Y'] -= data.FRED_LIVE_BACKOFF_HOURS * 3600 + 1  # the note has expired
                data.fred('BAA10Y', snapshot=False)
                self.assertEqual(get.call_count, 2)

    def test_fred_requests_carry_no_custom_user_agent_other_hosts_keep_theirs(self):
        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b'x'
        with patch('urllib.request.urlopen', return_value=Resp()) as wire:
            data._get_bytes(data.FRED_CSV.format('BAA10Y'))
            data._get_bytes('https://example.com/a.zip')
        fred_req, other_req = (c.args[0] for c in wire.call_args_list)
        self.assertFalse(any(k.lower() == 'user-agent' for k in fred_req.headers))
        self.assertEqual(other_req.get_header('User-agent'), data.UA['User-Agent'])

    def test_snapshot_fallback_is_noted_and_clears_on_a_live_fetch(self):
        body = b'observation_date,BAA10Y\n2026-10-23,1.52\n'
        with tempfile.TemporaryDirectory() as tmp, patch.object(data, 'CACHE', Path(tmp)), \
                patch.dict(data._SNAPSHOT_FALLBACK, clear=True), patch.dict(live._FRED_WARNED, clear=True):
            with patch.object(data, '_get_bytes', side_effect=TimeoutError('fred')), self.assertLogs('lab.trading.live', 'WARNING'):
                live.live_fred('BAA10Y')
            last = str(data.fred('BAA10Y').index[-1].date())
            self.assertEqual(data.snapshot_fallbacks(), {'BAA10Y': last})
            data._FRED_LIVE_FAILED.clear()
            with patch.object(data, '_get_bytes', return_value=body):
                data.fred('BAA10Y', snapshot=False)
            self.assertEqual(data.snapshot_fallbacks(), {})

    def test_every_live_read_is_recorded_with_where_it_came_from(self):
        # the tail of fredgraph.csv?id=BAA10Y as the desk container fetched it on 2026-11-09 (FRED-LIVE)
        body = b'observation_date,BAA10Y\n2026-11-03,1.54\n2026-11-04,1.52\n2026-11-05,1.57\n'
        with tempfile.TemporaryDirectory() as tmp, patch.object(data, 'CACHE', Path(tmp)), \
                patch.dict(data._FRED_LIVE_READ, clear=True):
            with patch.object(data, '_get_bytes', return_value=body):
                data.fred('BAA10Y', snapshot=False)
            read = data.fred_live_reads()['BAA10Y']
            self.assertEqual((read['served'], read['last']), ('live', '2026-11-05'))
            self.assertAlmostEqual(read['fetched_at'], time.time(), delta=60)
            with patch.object(data, '_get_bytes', side_effect=AssertionError('the fresh cache serves')):
                data.fred('BAA10Y', snapshot=False)
            self.assertEqual(data.fred_live_reads()['BAA10Y']['served'], 'cache')
            with patch.object(data, '_get_bytes', side_effect=TimeoutError('fred')):
                data.fred('BAA10Y', snapshot=False, refresh=True)  # the fetch fails: the older cache serves, labelled
            self.assertEqual(data.fred_live_reads()['BAA10Y']['served'], 'stale_cache')

    def test_a_failed_live_read_without_a_cache_leaves_no_ok_record(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(data, 'CACHE', Path(tmp)), \
                patch.dict(data._FRED_LIVE_READ, {'BAA10Y': {'served': 'live', 'last': '2026-11-05', 'fetched_at': 0.0}},
                           clear=True), patch.object(data, '_get_bytes', side_effect=TimeoutError('fred')):
            with self.assertRaises(TimeoutError):
                data.fred('BAA10Y', snapshot=False)
            self.assertEqual(data.fred_live_reads(), {})

    def test_a_research_read_records_no_live_read(self):
        with patch.dict(data._FRED_LIVE_READ, clear=True):
            data.fred('BAA10Y')  # the committed snapshot
            self.assertEqual(data.fred_live_reads(), {})

    def test_the_snapshot_fallback_warning_is_logged_once_an_hour_per_series(self):
        clock = [1000.0]

        def fake(series, **kw):
            if kw:
                raise TimeoutError('x')
            return pd.Series([1.0], index=pd.to_datetime(['2026-10-19']))
        with patch.dict(live._FRED_WARNED, clear=True), patch.dict(data._SNAPSHOT_FALLBACK, clear=True), \
                patch.object(live.time, 'monotonic', side_effect=lambda: clock[0]), patch.object(data, 'fred', side_effect=fake):
            with self.assertLogs('lab.trading.live', 'WARNING') as first:
                live.live_fred('BAA10Y')
                live.live_fred('BAA10Y')  # five minutes later in production: silent
            self.assertEqual(len(first.records), 1)
            clock[0] += 3601
            with self.assertLogs('lab.trading.live', 'WARNING') as later:
                live.live_fred('BAA10Y')
            self.assertEqual(len(later.records), 1)


if __name__ == '__main__':
    unittest.main()

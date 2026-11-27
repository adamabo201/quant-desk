"""oil-shock-equity-timing (queue row 16): the oil rule, its lag, no lookahead, and the post-publication report.

Offline: oil, prices and T-bill are synthetic; nothing is downloaded (the spec test reads the committed snapshot)."""
from __future__ import annotations

import unittest
from unittest import mock

import numpy as np
import pandas as pd

from lab.research import registry
from lab.data import loaders as data
from lab.strategies.library import STRATEGIES
from lab.strategies.ls import oil_state
from lab.research.studies import oil_shock_periods as periods

SESSIONS = pd.bdate_range('2010-01-04', periods=400)


def panel(index=SESSIONS, spy=100.0) -> dict:
    close = pd.DataFrame({'SPY': spy, 'BIL': 50.0}, index=index)
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def run(oil: pd.Series, p=None, **kw) -> pd.DataFrame:
    params = {'lookback': 5, 'rebalance': 1, 'publication_lag_sessions': 2, 'max_stale_sessions': 10, **kw}
    return STRATEGIES['oil_shock'](p or panel(), oil_loader=lambda _s: oil, **params)


class OilShock(unittest.TestCase):
    def test_holds_spy_unless_oil_rose_then_bil(self):
        oil = pd.Series(np.r_[np.full(100, 50.0), np.linspace(50.1, 60, 100), np.linspace(60, 40, 200)], index=SESSIONS)
        w = run(oil)
        self.assertEqual(w['SPY'].iloc[90], 1.0)   # flat: a zero change is at the hurdle, so SPY
        self.assertEqual(w['SPY'].iloc[101], 1.0)  # observation 100 (the first rise) not usable yet
        self.assertEqual(w['BIL'].iloc[102], 1.0)  # used from the second session after its date
        self.assertEqual(w['SPY'].iloc[250], 1.0)  # falling: SPY
        self.assertTrue((w.sum(axis=1) == 1.0).all())

    def test_bil_when_not_warm_or_stale_and_cash_before_a_fund_lists(self):
        oil = pd.Series(np.linspace(80, 40, 400), index=SESSIONS).iloc[:300]  # falling, ends at row 299
        p = panel()
        p['close'].loc[SESSIONS[:3], 'BIL'] = np.nan
        w = run(oil, p)
        self.assertEqual(w.iloc[0].sum(), 0.0)      # not warm, BIL has no price: cash
        self.assertEqual(w['BIL'].iloc[5], 1.0)     # change at row 5 usable only from row 7
        self.assertEqual(w['SPY'].iloc[7], 1.0)
        self.assertEqual(w['SPY'].iloc[299 + 10], 1.0)
        self.assertEqual(w['BIL'].iloc[299 + 11], 1.0)  # more than 10 sessions old: BIL, never SPY

    def test_median_hurdle_compares_with_the_trailing_median(self):
        # Oil rises by 1 a step, then by 10: the zero hurdle says BIL throughout; the median one says SPY while the
        # (shrinking) change is below its trailing median, and BIL once the change jumps above it.
        oil = pd.Series(np.r_[50.0 + np.arange(200), 249.0 + 10 * np.arange(1, 201)], index=SESSIONS)
        zero = run(oil, hurdle='zero')
        med = run(oil, hurdle='median', median_window=100, median_min=20)
        self.assertEqual(zero['BIL'].iloc[150], 1.0)
        self.assertEqual(med['SPY'].iloc[150], 1.0)
        self.assertEqual(med['BIL'].iloc[215], 1.0)
        self.assertEqual(med['BIL'].iloc[20], 1.0)  # fewer than median_min changes: not warm, BIL

    def test_a_negative_price_keeps_the_sign_of_the_change(self):
        idx = SESSIONS[:12]
        oil = pd.Series([20.0, -37.0, 10, 12, 14, 16, 18, 20, 22, 24, 26, 28], index=idx)
        state = oil_state(oil, idx, 1, 'zero', 10, 1, 1, 10)
        self.assertTrue(np.isnan(state.iloc[1]))  # observation 0 has no change
        self.assertEqual(state.iloc[2], 1.0)  # 20 -> -37 fell: risk-on, usable the next session (lag 1)
        self.assertEqual(state.iloc[3], 0.0)  # -37 -> 10 rose: (10 + 37) / 37 > 0, BIL

    def test_unknown_hurdle_is_refused(self):
        with self.assertRaises(ValueError):
            oil_state(pd.Series([1.0, 2.0], index=SESSIONS[:2]), SESSIONS[:2], 1, 'mean', 10, 1, 1, 10)

    def test_oil_only_days_never_enter_the_panel(self):
        days = pd.bdate_range('2010-01-04', periods=420)
        oil = pd.Series(np.linspace(80, 40, 420), index=days)
        self.assertTrue(run(oil).index.equals(SESSIONS))

    def test_no_lookahead(self):
        rng = np.random.default_rng(16)
        oil = pd.Series(np.exp(rng.normal(scale=0.02, size=400).cumsum()) * 60, index=SESSIONS)
        for hurdle in ('zero', 'median'):
            kw = {'hurdle': hurdle, 'lookback': 21, 'median_window': 120, 'median_min': 40, 'rebalance': 21,
                  'publication_lag_sessions': 5, 'max_stale_sessions': 15}
            full = run(oil, **kw)
            for cut in (150, 237, 350):
                part = run(oil.iloc[:cut], **kw)
                pd.testing.assert_frame_equal(full.iloc[:cut + 1], part.iloc[:cut + 1])
                short = run(oil, panel(SESSIONS[:cut]), **kw)  # develop's truncated panel
                pd.testing.assert_frame_equal(full.iloc[:cut], short)

    def test_monthly_check(self):
        oil = pd.Series(np.r_[np.full(100, 50.0), np.full(300, 60.0)], index=SESSIONS)  # rise usable from row 102
        w = run(oil, rebalance=21)
        self.assertEqual(w['BIL'].iloc[102:105].tolist(), [0.0] * 3)  # held until row 105 = 5 x 21
        self.assertEqual(w['BIL'].iloc[105], 1.0)


class Periods(unittest.TestCase):
    def test_study_on_synthetic_inputs_reports_both_periods_both_trials_and_the_bill_rate(self):
        exp = registry.Experiment.load('oil-shock-equity-timing')
        days = pd.bdate_range('1986-01-02', '2026-12-31')
        rng = np.random.default_rng(1)
        spy = pd.Series(np.exp(rng.normal(0.0003, 0.01, len(days)).cumsum()) * 100, index=days)
        p = panel(days, spy=spy)
        oil = pd.Series(np.exp(rng.normal(0, 0.02, len(days)).cumsum()) * 30, index=days)
        with mock.patch.object(data, 'fred', lambda *_a, **_k: oil):
            out = periods.study(exp, prices=p, tbill=pd.Series(0.03, index=days))
        self.assertEqual(out['dev'], ['1986-07-01', '2026-10-22'])
        self.assertEqual(out['tbill_mean_dev'], 0.03)
        self.assertEqual(set(out['periods']), {'in_paper', 'post_publication'})
        post = out['periods']['post_publication']
        self.assertEqual(post['window'], ['2004-01-02', '2026-10-22'])
        self.assertEqual(post['zero']['end'], '2026-10-22')  # never a holdout row
        for period in out['periods'].values():
            for key in ('zero', 'median', 'benchmark'):
                self.assertGreater(period[key]['days'], 4000)
                self.assertAlmostEqual(period[key]['over_tbill'], period[key]['cagr'] - 0.03, places=3)


class Spec(unittest.TestCase):
    def test_the_experiment_loads_with_two_trials_and_a_pinned_forward_holdout(self):
        exp = registry.Experiment.load('oil-shock-equity-timing')
        self.assertFalse(getattr(exp, 'refused', None))
        self.assertFalse(exp.live)
        self.assertEqual(sorted(c['hurdle'] for c in exp.configs()), ['median', 'zero'])
        self.assertEqual({c['series'] for c in exp.configs()}, {'DCOILWTICO'})
        # VFISX is extended with VFSTX before BIL is extended with VFISX: the order matters
        self.assertEqual(list(exp.proxies.items()), [('VFISX', 'VFSTX'), ('BIL', 'VFISX'), ('SPY', 'VFINX')])
        self.assertEqual(tuple(exp.holdout), ('2026-10-26', '2027-10-29'))
        self.assertIn(exp.strategy, STRATEGIES)

    def test_chained_proxies_splice_back_to_the_first_proxy(self):
        days = pd.bdate_range('1986-01-02', periods=60)
        close = pd.DataFrame({'SPY': np.r_[np.full(30, np.nan), np.full(30, 200.0)], 'VFINX': 100.0,
                              'BIL': np.r_[np.full(40, np.nan), np.full(20, 50.0)],
                              'VFISX': np.r_[np.full(20, np.nan), np.full(40, 10.0)], 'VFSTX': 5.0}, index=days)
        p = {k: close.copy() for k in ('open', 'high', 'low', 'close', 'volume')}
        exp = registry.Experiment.load('oil-shock-equity-timing')
        out = registry.splice_proxies(p, exp.proxies)
        self.assertFalse(out['close'][['SPY', 'BIL']].isna().any().any())
        self.assertEqual(out['close']['BIL'].iloc[0], 50.0)

    def test_the_committed_snapshot_starts_in_1986_and_keeps_the_negative_print(self):
        oil = data.fred('DCOILWTICO')
        self.assertEqual(str(oil.index[0].date()), '1986-01-02')
        self.assertGreaterEqual(str(oil.index[-1].date()), '2026-10-20')
        self.assertEqual(oil.loc['2020-04-20'], -36.98)


if __name__ == '__main__':
    unittest.main()

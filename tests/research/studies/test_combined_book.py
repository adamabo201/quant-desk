"""The combined-book study (lab/research/studies/combined_book.py, #2798), on synthetic sleeves only.

Known answers: the participation ratio of independent and identical sleeves; a two-sleeve constant mix's Sharpe;
DR^2 and Meucci's ENB on an identity covariance; crypto days compounding onto sessions; a rebalance that costs nothing
when every sleeve returns the same; the bootstrap reading with a planted strong sleeve and with equal-Sharpe sleeves;
causal trailing-Sharpe and inverse-volatility weights; the end-to-end run; and the refusal when the live sleeve set has moved. Nothing under
lab/results is read or written."""
import json
import math
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pandas as pd

from lab.research.studies import combined_book as cb

SESSIONS = pd.bdate_range('2016-01-04', periods=2600)
TBILL = pd.Series(0.02, index=pd.bdate_range('2001-01-01', '2027-01-01'))
CFG = {'sleeves': [], 'start': '2019-10-01', 'end': '2025-12-31', 'seed': 7, 'reps': 300, 'mean_block': 21.0,
       'lookback': 252, 'reweight_every': 21,
       'comparisons': [['trailing_sharpe', 'equal'], ['trailing_sharpe', 'inverse_vol'], ['holdout_sharpe', 'equal'],
                       ['holdout_sharpe', 'inverse_vol'], ['live_mix', 'best_sleeve']]}


def noise(seed: int, n: int, k: int, sd: float = 0.01) -> np.ndarray:
    return np.random.default_rng(seed).normal(0, sd, (n, k))


class EffectiveN(unittest.TestCase):
    def test_participation_ratio_of_independent_and_identical_sleeves(self):
        x = noise(1, 5000, 4)
        self.assertAlmostEqual(cb.participation_ratio(np.corrcoef(x, rowvar=False)), 4, delta=0.1)
        same = np.repeat(x[:, :1], 4, axis=1)
        self.assertAlmostEqual(cb.participation_ratio(np.corrcoef(same, rowvar=False)), 1, places=9)

    def test_dr_squared_and_meucci_enb_count_equal_independent_bets(self):
        for k in (1, 3, 4):
            got = cb.book_effective_n(np.full(k, 1 / k), np.eye(k))
            self.assertAlmostEqual(got['dr_squared'], k, places=9)
            self.assertAlmostEqual(got['meucci_enb'], k, places=9)
        one = cb.book_effective_n([1, 0, 0], np.eye(3))
        self.assertAlmostEqual(one['dr_squared'], 1, places=9)
        self.assertAlmostEqual(one['meucci_enb'], 1, places=9)
        self.assertEqual(cb.book_effective_n([0, 0], np.eye(2)), {'dr_squared': None, 'meucci_enb': None})


class Sessions(unittest.TestCase):
    def test_crypto_days_compound_onto_the_next_session(self):
        days = pd.date_range('2024-01-01', '2024-01-15')  # Monday to Monday, weekends included
        r = pd.Series(np.linspace(0.001, 0.015, len(days)), index=days)
        sessions = pd.bdate_range('2024-01-01', '2024-01-15')
        got = cb.to_sessions(r, sessions)
        mon = pd.Timestamp('2024-01-08')
        want = np.prod(1 + r.loc['2024-01-06':'2024-01-08']) - 1  # Saturday, Sunday and Monday
        self.assertAlmostEqual(got[mon], want, places=12)
        self.assertAlmostEqual(np.prod(1 + got) - 1, np.prod(1 + r) - 1, places=12)  # nothing lost or doubled

    def test_a_series_on_sessions_is_unchanged_and_a_missing_session_is_zero(self):
        sessions = pd.bdate_range('2024-01-01', periods=10)
        r = pd.Series(np.arange(1, 11) / 1000, index=sessions)
        pd.testing.assert_series_equal(cb.to_sessions(r, sessions), r, check_names=False, check_freq=False)
        self.assertEqual(cb.to_sessions(r.iloc[1:], sessions).iloc[0], 0.0)


class Book(unittest.TestCase):
    def test_two_independent_equal_sharpe_sleeves_mix_to_about_root_two(self):
        n = 25200  # 100 years, so the sample Sharpes sit close to their true values
        x = noise(2, n, 2) + 0.01 / math.sqrt(252)  # each an annual Sharpe of 1
        r = pd.DataFrame(x, index=pd.bdate_range('1900-01-01', periods=n), columns=['a', 'b'])
        w = cb.constant({'a': 0.5, 'b': 0.5}, r.index, r.columns)
        book = cb.book_returns(r, w, pd.Series(0.0, index=r.index), {'a': 0, 'b': 0})
        one = float(cb.ann_sharpe(r['a'].to_numpy()))
        self.assertAlmostEqual(float(cb.ann_sharpe(book.to_numpy())) / one, math.sqrt(2), delta=0.12)

    def test_no_rebalance_cost_when_every_sleeve_returns_the_same(self):
        idx = pd.bdate_range('2024-01-01', periods=50)
        same = noise(3, 50, 1)[:, 0]
        r = pd.DataFrame({'a': same, 'b': same}, index=idx)
        w = cb.constant({'a': 0.5, 'b': 0.5}, idx, r.columns)
        book = cb.book_returns(r, w, pd.Series(0.0, index=idx), {'a': 40, 'b': 40})
        np.testing.assert_allclose(book.to_numpy(), same, atol=1e-15)

    def test_rebalance_back_to_the_weights_is_charged_at_each_sleeves_cost(self):
        idx = pd.bdate_range('2024-01-01', periods=2)
        r = pd.DataFrame({'a': [0.10, 0.0], 'b': [0.0, 0.0]}, index=idx)
        w = cb.constant({'a': 0.5, 'b': 0.5}, idx, r.columns)
        book = cb.book_returns(r, w, pd.Series(0.0, index=idx), {'a': 10, 'b': 30})
        gross = 0.05
        drift = abs(0.5 - 0.5 * 1.1 / (1 + gross))  # the same size on both sleeves
        self.assertAlmostEqual(book.iloc[0], gross - drift * (10 + 30) / 1e4, places=12)
        self.assertAlmostEqual(book.iloc[1], 0.0, places=12)

    def test_cash_earns_the_cash_rate_on_the_uninvested_share(self):
        idx = pd.bdate_range('2024-01-01', periods=3)
        r = pd.DataFrame({'a': [0.01, 0.01, 0.01]}, index=idx)
        book = cb.book_returns(r, cb.constant({'a': 0.25}, idx, r.columns), pd.Series(0.001, index=idx), {'a': 0})
        self.assertAlmostEqual(book.iloc[0], 0.25 * 0.01 + 0.75 * 0.001, places=12)

    def test_cash_share_drifts_and_its_rebalance_is_charged(self):
        idx = pd.bdate_range('2024-01-01', periods=2)
        r = pd.DataFrame({'a': [0.10, 0.0], 'b': [0.10, 0.0]}, index=idx)
        w = cb.constant({'a': 0.25, 'b': 0.25}, idx, r.columns)
        book = cb.book_returns(r, w, pd.Series(0.0, index=idx), {'a': 40, 'b': 40})
        gross = 0.05
        drift = 0.25 * 1.1 / (1 + gross) - 0.25  # each sleeve grew past its weight against the cash
        self.assertGreater(drift, 0)
        self.assertAlmostEqual(book.iloc[0], gross - 2 * drift * 40 / 1e4, places=12)

    def test_scheduled_weights_use_only_past_sessions_stay_capped_and_skip_a_flat_sleeve(self):
        idx = pd.bdate_range('2020-01-01', periods=400)
        x = noise(4, 400, 3)
        x[:, 1] *= 2
        x[:, 2] = 0.0
        r = pd.DataFrame(x, index=idx, columns=['a', 'b', 'c'])
        window = idx[300:]
        w = cb.scheduled_weights(cb.trailing_scores(r, r, 252)['inverse_vol'], window, 21)
        self.assertTrue((w['c'] == 0).all())
        np.testing.assert_allclose(w.sum(axis=1), 1.0)
        self.assertAlmostEqual(float(w['a'].mean()), 2 / 3, delta=0.03)
        self.assertEqual(len(w.drop_duplicates()), len(window[::21]))  # held between reweights
        # a shock on session t moves no weight before the first reweight after t
        shocked = r.copy()
        shocked.iloc[300 + 22, 0] = 0.5
        again = cb.scheduled_weights(cb.trailing_scores(shocked, shocked, 252)['inverse_vol'], window, 21)
        pd.testing.assert_frame_equal(w.loc[:window[41]], again.loc[:window[41]])
        self.assertFalse(np.allclose(w.loc[window[42]], again.loc[window[42]]))
        # one sleeve far less volatile than the rest is held at the live rule's 70%, not near 100%
        calm = r.copy()
        calm['a'] *= 1e-3
        capped = cb.scheduled_weights(cb.trailing_scores(calm, calm, 252)['inverse_vol'], window, 21)
        self.assertLessEqual(float(capped.max().max()), 0.70 + 1e-9)
        self.assertEqual(cb.weight_range(capped)['sessions_over_half'], len(window))

    def test_trailing_sharpe_scores_the_past_excess_only(self):
        idx = pd.bdate_range('2020-01-01', periods=300)
        x = pd.DataFrame(noise(11, 300, 2), index=idx, columns=['a', 'b'])
        x['a'] += 0.002
        sc = cb.trailing_scores(x, x, 252)['trailing_sharpe']
        past = x.loc[:idx[259]].iloc[-252:]
        self.assertAlmostEqual(sc.loc[idx[260], 'a'], past['a'].mean() / past['a'].std() * math.sqrt(252), places=9)
        self.assertEqual(sc.loc[idx[100], 'a'], 0.0)  # not warm yet


class Readings(unittest.TestCase):
    def frames(self, x: np.ndarray, sharpe_w: dict):
        idx = pd.bdate_range('2018-01-01', periods=len(x))
        cols = ['a', 'b', 'c', 'd']
        sleeves = pd.DataFrame(x, index=idx, columns=cols)
        zero = pd.Series(0.0, index=idx)
        costs = dict.fromkeys(cols, 0)
        schemes = {'sharpe': cb.book_returns(sleeves, cb.constant(sharpe_w, idx, cols), zero, costs),
                   'equal': cb.book_returns(sleeves, cb.constant(dict.fromkeys(cols, 0.25), idx, cols), zero, costs)}
        schemes['inverse_vol'] = schemes['live_mix'] = schemes['equal']
        return sleeves, pd.DataFrame(schemes)

    def test_sharpe_weights_with_a_planted_strong_sleeve_are_supported_over_equal(self):
        x = noise(5, 2000, 4)
        x[:, 0] += 0.01 * 2 / math.sqrt(252)  # sleeve a: an annual Sharpe of 2, the rest none
        from lab.trading import live
        w = dict(zip('abcd', live.promoted_weights([2.0, 0.0, 0.0, 0.0])))
        sleeves, schemes = self.frames(x, w)
        got = cb.bootstrap(sleeves, schemes, [['sharpe', 'equal']], CFG)
        self.assertEqual(got['comparisons']['sharpe - equal']['reading'], 'supported')
        self.assertLess(got['comparisons']['sharpe - equal']['share_2sided'], 0.05)
        lo, hi = got['pr_interval']
        self.assertLess(lo, 4)
        self.assertGreater(hi, 3.5)

    def test_unequal_weights_on_near_identical_equal_sharpe_sleeves_are_not_distinguishable(self):
        from lab.trading import live
        w = dict(zip('abcd', live.promoted_weights([0.7, 0.1, 0.1, 0.1])))  # visibly unequal
        readings = []
        for seed in range(5):
            common = noise(20 + seed, 2000, 1)[:, 0]
            x = common[:, None] + noise(40 + seed, 2000, 4, sd=0.001) + 0.01 * 0.6 / math.sqrt(252)
            sleeves, schemes = self.frames(x, w)
            got = cb.bootstrap(sleeves, schemes, [['sharpe', 'equal']], CFG)
            readings.append(got['comparisons']['sharpe - equal']['reading'])
        self.assertGreaterEqual(readings.count('not distinguishable'), 4, readings)

    def test_concentrating_on_independent_equal_sharpe_sleeves_is_contradicted(self):
        from lab.trading import live
        x = noise(12, 5000, 4) + 0.01 * 1.5 / math.sqrt(252)
        w = dict(zip('abcd', live.promoted_weights([0.7, 0.1, 0.1, 0.1])))  # loses the diversification
        sleeves, schemes = self.frames(x, w)
        got = cb.bootstrap(sleeves, schemes, [['sharpe', 'equal']], CFG)
        self.assertEqual(got['comparisons']['sharpe - equal']['reading'], 'contradicted')

    def test_effects_reading(self):
        self.assertEqual(cb.effects_reading([2.1, 3.0]), 'several')
        self.assertEqual(cb.effects_reading([1.0, 1.4]), 'about one')
        self.assertEqual(cb.effects_reading([1.3, 2.4]), 'between one and two')

    def test_reading_rule(self):
        self.assertEqual(cb.reading(0.3, 0.1, 0.5), 'supported')
        self.assertEqual(cb.reading(-0.3, -0.5, -0.1), 'contradicted')
        self.assertEqual(cb.reading(0.3, -0.1, 0.5), 'not distinguishable')


def synthetic_native():
    """Four sleeves: two ETF ones on sessions, two crypto ones on calendar days sharing one factor."""
    days = pd.date_range(SESSIONS[0], SESSIONS[-1])
    rng = np.random.default_rng(8)
    common = rng.normal(0, 0.02, len(days))
    native = {
        'etf-sma-trend': pd.Series(rng.normal(0.0003, 0.008, len(SESSIONS)), index=SESSIONS),
        'credit-spread-equity-filter': pd.Series(rng.normal(0.0003, 0.008, len(SESSIONS)), index=SESSIONS),
        'crypto-trend': pd.Series(common + rng.normal(0.0005, 0.01, len(days)), index=days),
        'crypto-trend-basket': pd.Series(common + rng.normal(0.0005, 0.01, len(days)), index=days),
    }
    venues = {'etf-sma-trend': 'alpaca', 'credit-spread-equity-filter': 'alpaca', 'crypto-trend': 'bybit',
              'crypto-trend-basket': 'bybit'}
    alloc = {'etf-sma-trend': 0.35, 'credit-spread-equity-filter': 0.10, 'crypto-trend': 0.10,
             'crypto-trend-basket': 0.10}
    sharpes = {'etf-sma-trend': 0.61, 'credit-spread-equity-filter': 0.62, 'crypto-trend': 0.60,
               'crypto-trend-basket': 0.97}
    costs = {'etf-sma-trend': 8, 'credit-spread-equity-filter': 8, 'crypto-trend': 40, 'crypto-trend-basket': 40}
    return native, venues, alloc, sharpes, costs


class Run(unittest.TestCase):
    def test_end_to_end_on_synthetic_sleeves(self):
        native, venues, alloc, sharpes, costs = synthetic_native()
        spy = pd.Series(np.random.default_rng(9).normal(0.0004, 0.01, len(SESSIONS)), index=SESSIONS)
        res = cb.run(native, SESSIONS, spy, TBILL, alloc, sharpes, costs, venues, CFG)
        self.assertEqual(res['label'], cb.SEEN)
        self.assertEqual(res['window'][0], '2019-10-01')
        self.assertAlmostEqual(res['cash_share'], 0.35)
        self.assertEqual(set(res['books']), {'live', 'live_tbill', 'alpaca', 'crypto_venue'})
        self.assertEqual(set(res['schemes']), {'live_mix', 'holdout_sharpe', 'trailing_sharpe', 'equal', 'inverse_vol'})
        self.assertEqual(res['best_sleeve'], 'crypto-trend-basket')  # the highest holdout Sharpe, chosen ex ante
        self.assertIn('weight_range', res['schemes']['trailing_sharpe'])
        self.assertNotIn('weight_range', res['schemes']['equal'])
        self.assertGreater(res['books']['live_tbill']['cagr'], res['books']['live']['cagr'])  # cash earns T-bills
        corr = np.array(res['correlation']['full']['matrix'])
        names = res['correlation']['sleeves']
        # the two crypto sleeves share a factor, the ETF ones do not: three effects, not four
        self.assertGreater(corr[names.index('crypto-trend'), names.index('crypto-trend-basket')], 0.5)
        self.assertLess(abs(corr[names.index('etf-sma-trend'), names.index('credit-spread-equity-filter')]), 0.1)
        self.assertGreater(res['correlation']['full']['participation_ratio'], 2.3)
        self.assertLess(res['correlation']['full']['participation_ratio'], 3.5)
        self.assertAlmostEqual(sum(res['schemes']['holdout_sharpe']['weights'].values()), 1.0)
        self.assertEqual(set(res['comparisons']), {'trailing_sharpe - equal', 'trailing_sharpe - inverse_vol',
                                                   'holdout_sharpe - equal', 'holdout_sharpe - inverse_vol',
                                                   'live_mix - best_sleeve'})
        self.assertIn(res['correlation']['effects_reading'], ('several', 'between one and two', 'about one'))
        res |= {'reproduction': {}, 'caveats': cb.CAVEATS, 'summary': ''}
        res['summary'] = {'verdict_reason': cb.headline(res)}
        self.assertIn('independent effects', res['summary']['verdict_reason'])
        self.assertTrue(res['summary']['verdict_reason'].startswith('Seen through its components'))
        # regression: the board's study_row reads summary.verdict_reason; a bare string broke the leaderboard
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / cb.FILE).write_text(json.dumps(res, default=str))
            with mock.patch.object(cb.registry, 'RESULTS', Path(tmp)):
                row = cb.registry.study_row(cb.registry.Experiment.load(cb.EXPERIMENT))
        self.assertEqual(row['reasons'][0], res['summary']['verdict_reason'])
        self.assertEqual(row['verdict'], 'NOT_RUN')  # a diagnostic, never a PASS or FAIL on the board

    def test_reproduction_flags_a_resimulation_off_the_recorded_sharpe(self):
        r = pd.Series(noise(10, 500, 1)[:, 0] + 0.001, index=pd.bdate_range('2022-01-03', periods=500))
        sh = cb.metrics.sharpe(r.loc['2022-01-01':])
        look = {'config': {'w': 1}, 'stress': {'sharpe': sh, 'end': '2030-01-01', 'days': 500}}
        states = {'ok': {'selected': {'w': 1}, 'holdout': look},
                  'off': {'selected': {'w': 2}, 'holdout': {**look, 'stress': {**look['stress'], 'sharpe': sh + 0.1}}}}
        got = cb.reproduction({'ok': r, 'off': r}, states, {'ok': '2022-01-01', 'off': '2022-01-01'}, '2025-01-01')
        self.assertTrue(got['ok']['within_tolerance'] and got['ok']['config_is_recorded_look'])
        self.assertFalse(got['off']['within_tolerance'] or got['off']['config_is_recorded_look'])
        self.assertEqual(got['ok']['window'], ['2022-01-01', '2025-01-01'])

    def test_refuses_when_the_live_sleeve_set_has_moved(self):
        from lab.trading import live
        spec = {**CFG, 'sleeves': ['crypto-trend', 'etf-sma-trend']}
        with mock.patch.object(cb, 'spec', return_value=spec), \
                mock.patch.object(live, 'passing', return_value=[SimpleNamespace(name='etf-sma-trend')]), \
                mock.patch.object(cb.registry, 'append_trials') as trials:
            with self.assertRaises(SystemExit):
                cb.main([])
        trials.assert_not_called()

    def test_crypto_sleeves_size_on_the_crypto_account_whatever_this_process_crypto_venue(self):
        # regression: live.sleeve_venue reads CRYPTO_VENUE (unset on the PC, so 'alpaca') and put every sleeve in the
        # Alpaca book, so the crypto_venue book was missing and the first run stopped before writing anything
        from lab.trading import live
        coin = SimpleNamespace(universe=['BTC/USD', 'ETH/USD'])
        etf = SimpleNamespace(universe=['SPY', 'BIL'])
        with mock.patch.object(live, 'CRYPTO_VENUE', 'alpaca'):
            self.assertEqual(cb.account(coin), 'crypto_venue')
            self.assertEqual(cb.account(etf), 'alpaca')

    def test_the_committed_spec_loads(self):
        cfg = cb.spec()
        self.assertEqual(cfg['sleeves'], ['credit-spread-equity-filter', 'crypto-trend', 'crypto-trend-basket',
                                          'etf-sma-trend'])
        self.assertEqual((cfg['start'], cfg['end'], cfg['seed'], cfg['reps']), ('2019-10-01', '2026-09-24', 20261114,
                                                                                5000))
        self.assertEqual(cfg['comparisons'][0], ['trailing_sharpe', 'equal'])
        self.assertEqual((cfg['lookback'], cfg['reweight_every']), (252, 21))


if __name__ == '__main__':
    unittest.main()

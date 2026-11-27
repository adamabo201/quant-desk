"""The prediction-market edge studies: sampling, maker P&L signs, weather favourites, cross-venue gaps, smart money."""
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from lab.research.studies import kalshi_maker as km
from lab.research.studies import kalshi_poly_gap as kg
from lab.research.studies import kalshi_weather_lag as kw
from lab.research.studies import polymarket_smart_money as sm


class MakerTests(unittest.TestCase):
    cfg = {'seed': 1, 'slices_per_day': 4, 'slice_s': 60}

    def test_slices_are_fixed_per_day_and_inside_it(self):
        a = km.slice_starts(('2025-01-01', '2025-01-02'), self.cfg)
        self.assertEqual(a, km.slice_starts(('2025-01-01', '2025-01-02'), self.cfg))
        self.assertEqual(len(a), 8)
        self.assertEqual(km.slice_starts(('2025-01-02', '2025-01-02'), self.cfg), a[4:])  # per-day seed
        self.assertTrue(all(1735689600 <= s < 1735689600 + 86400 for s in a[:4]))

    def test_maker_fee_is_stressed_100_lot(self):
        self.assertAlmostEqual(float(km.maker_fee([0.5])[0]), 0.004375)
        self.assertAlmostEqual(float(km.maker_fee([0.9])[0]), 0.001575)

    def test_weighted_cluster_t(self):
        x, w = np.array([1.0, 1.0, -1.0, 3.0]), np.ones(4)
        self.assertAlmostEqual(km.wcluster_t(x, w, [1, 2, 3, 4]), 1.0 / (np.sqrt(4 / 3 * 8) / 4))
        self.assertTrue(np.isnan(km.wcluster_t(x, w, [1, 1, 1, 1])))

    def test_rule_pnl_holds_the_side_opposite_the_taker(self):
        df = pd.DataFrame({'taker_price': [0.05, 0.05], 'maker_price': [0.95, 0.95], 'maker_wins': [1.0, 0.0],
                           'segment': 'slow', 'event_ticker': ['A', 'B'], 'date': ['d1', 'd2'], 'w': [1.0, 1.0],
                           'hold_days': [1.0, 1.0], 'count': [1.0, 1.0]})
        s = km.rule_stats(df, 0.10, 'slow', 0.01)
        fee = float(km.maker_fee([0.95])[0])
        self.assertAlmostEqual(s['mean_pnl'], 0.5 * (0.05 - 0.95) - fee - 0.01)
        self.assertEqual(km.rule_stats(df, 0.10, 'fast', 0.01)['fills'], 0)

    def test_verdict_needs_the_cash_bar(self):
        good = {'events': 60, 'mean_pnl': 0.01, 't_event': 3.0, 't_date': 3.0, 'roc_ann': 0.05}
        self.assertEqual(km.verdict(good, 0.04)[0], 'no edge')      # 5% < 4% + 2%
        self.assertEqual(km.verdict(good | {'roc_ann': 0.07}, 0.04)[0], 'edge')
        self.assertEqual(km.verdict(good | {'events': 10}, 0.04)[0], 'inconclusive')


class WeatherLagTests(unittest.TestCase):
    def test_favourite_side_entry_and_skip(self):
        obs = pd.DataFrame({'hour': [21, 21, 21, 21], 'bid': [0.96, 0.03, 0.40, 0.985], 'ask': [0.97, 0.05, 0.45, 0.99],
                            'yes_won': [True, False, True, True], 'event': list('abcd'), 'date': list('abcd'),
                            'hold_days': [0.2] * 4})
        obs['mid'] = (obs['bid'] + obs['ask']) / 2
        r = kw.trades(obs, 21, 0.95)
        self.assertEqual(list(r['side']), ['yes', 'no'])            # mid 0.40 no favourite; 0.99+1c skipped
        self.assertAlmostEqual(r['price'].iloc[0], 0.98)
        self.assertAlmostEqual(r['price'].iloc[1], 1 - 0.03 + 0.01)

    def test_quote_at_respects_age_and_two_sides(self):
        c = [{'t': 100, 'bid': 0.2, 'ask': 0.3}, {'t': 200, 'bid': 0.0, 'ask': 0.01}]
        self.assertIsNone(kw.quote_at(c, 250, 3600))                 # latest candle has no bid
        self.assertEqual(kw.quote_at(c, 150, 3600), (0.2, 0.3))
        self.assertIsNone(kw.quote_at(c, 100 + 7200, 3600))

    def test_decision_is_local_clock(self):
        self.assertEqual(kw.decision_ts(date(2025, 7, 1), 'America/New_York', 21), 1751418000)  # 01:00Z next day


class GapTests(unittest.TestCase):
    def test_gap_and_maker_side(self):
        g = {'start': 10_000_000, 'kalshi': {'event_ticker': 'E', 'date': date(2025, 5, 1),
                                             'markets': [{'ticker': 'K0', 'result': 'yes'}, {'ticker': 'K1', 'result': 'no'}]},
             'league': 'nba', 'mapping': {0: 1, 1: 0}, 'poly': {'market': {'clobTokenIds': '["t0", "t1"]'}}}
        fills = {'K0': [{'ts': 9_990_000, 'id': 'a', 'yes': 0.60, 'count': 10, 'taker': 'yes'}],
                 'K1': [{'ts': 9_990_000, 'id': 'b', 'yes': 0.45, 'count': 500, 'taker': 'no'}]}
        with mock.patch.object(kg, 'poly_minutes', return_value=[{'t': 9_989_900, 'p': 0.55}]) as pm, \
                mock.patch.object(kg, 'kalshi_fills', side_effect=lambda t, *a: fills[t]):
            rows = kg.game_fills(g, 0, 600)
        self.assertEqual(pm.call_args[0][0], 't1')                    # the token mapped to Kalshi market 0
        a, b = rows
        self.assertAlmostEqual(a['gap'], 0.05)                        # paid 0.60 for K0 vs Polymarket 0.55
        self.assertEqual(a['maker_wins'], 0.0)                        # K0 won, the maker held NO
        self.assertAlmostEqual(b['taker_price'], 0.55)                # NO on K1 = K0 wins
        self.assertAlmostEqual(b['gap'], 0.0)
        self.assertEqual(b['maker_wins'], 0.0)
        self.assertEqual(b['w'], 100.0)


if __name__ == '__main__':
    unittest.main()


class ForwardShadowTests(unittest.TestCase):
    def setUp(self):
        from lab.research.studies import kalshi_maker_forward as kf
        self.kf = kf
        self.cfg = kf.spec()

    def test_spec_is_one_rule_on_a_forward_window(self):
        self.assertEqual(self.cfg['holdout'], ['2026-10-24', '2027-01-22'])
        self.assertEqual(self.cfg['categories'], ['Mentions', 'Economics', 'Financials'])
        self.assertEqual(self.cfg['max_taker_price'], 0.20)

    def test_look_is_refused_before_its_date_and_twice(self):
        with self.assertRaises(SystemExit):
            self.kf.look({}, self.cfg, force=False, today=date(2027, 1, 31))
        with self.assertRaises(SystemExit):
            self.kf.look({'holdout': {'at': 'x'}}, self.cfg, force=False, today=date(2027, 3, 1))

    def test_early_forced_look_fails_by_rule(self):
        df = pd.DataFrame({'taker_price': [0.05] * 60, 'maker_price': [0.95] * 60, 'maker_wins': [1.0] * 60,
                           'segment': 'all', 'event_ticker': [f'E{i}' for i in range(60)],
                           'date': [f'd{i % 30}' for i in range(60)], 'w': [100.0] * 60, 'hold_days': [1.0] * 60,
                           'count': [100.0] * 60, 'category': 'Mentions'})
        df.loc[0, 'maker_wins'] = 0.0
        with mock.patch.object(self.kf, 'build', return_value=(df, {})), \
                mock.patch.object(self.kf.cash_hurdle, 'tbill', return_value=None), \
                mock.patch.object(self.kf.cash_hurdle, 'cash_rate', return_value=(0.04, None)), \
                mock.patch.object(self.kf, 'TRIALS', mock.MagicMock()):
            res = self.kf.look({}, self.cfg, force=True, today=date(2027, 1, 1))
        self.assertTrue(res['holdout']['early_look'])
        self.assertEqual(res['verdict'], 'no edge')

    def test_status_reports_counts_not_pnl(self):
        with mock.patch.object(self.kf, 'build', return_value=(pd.DataFrame(), {'fills': 3, 'rule_events': 1})):
            s = self.kf.status(self.cfg | {'holdout': ['2020-01-01', '2020-01-02']})
        self.assertNotIn('mean_pnl', json.dumps(s))
        self.assertEqual(s['fills'], 3)


class SmartMoneyTests(unittest.TestCase):
    def test_spec_and_binary_winner(self):
        cfg = sm.spec()
        self.assertEqual((cfg['quantiles'], cfg['delays'], cfg['min_markets']), ([0.01, 0.05], [5, 60], [20]))
        self.assertEqual(sm.binary_winner({'outcomePrices': '["0", "1"]'}), 1)
        self.assertIsNone(sm.binary_winner({'outcomePrices': '["0.5", "0.5"]'}))
        self.assertEqual(sm._ts('2025-01-10 18:27:54+00'), 1736533674)

    def test_tape_is_complete_only_when_rows_match_twice_the_volume(self):
        rows = pd.DataFrame([[1, 'w', 1, 0, 0.5, 60.0], [1, 'm', -1, 0, 0.5, 60.0]], columns=sm.COLS)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(sm, 'CACHE', Path(d)), \
                mock.patch.object(sm, '_window', return_value=[rows]):
            self.assertTrue(sm.tape({'conditionId': 'a', 'volumeNum': 60, 'month': '2025-01'})['complete'])
            self.assertFalse(sm.tape({'conditionId': 'b', 'volumeNum': 90, 'month': '2025-01'})['complete'])
            self.assertEqual(list(sm.frame('a')['wallet']), ['w', 'm'])

    def test_wallet_record_counts_cash_and_payout(self):
        info = pd.DataFrame([{'cid': 'a', 'winner': 0, 'resolved_ts': 100}])
        rows = pd.DataFrame([[1, 'w', 1, 0, 0.4, 100.0], [2, 'w', -1, 0, 0.6, 50.0], [3, 'v', 1, 1, 0.6, 10.0]],
                            columns=['ts', 'wallet', 'side', 'outcome', 'price', 'size']).assign(cid='a')
        r = sm.records(rows, info).set_index('wallet')['ret']
        self.assertAlmostEqual(r['w'], (-40 + 30 + 50) / 40)   # bought 100 @ .40, sold 50 @ .60, 50 won
        self.assertAlmostEqual(r['v'], -1.0)

    def test_skill_is_point_in_time(self):
        rec = pd.DataFrame({'wallet': ['w'] * 3, 'cid': ['a', 'b', 'c'], 'ret': [0.5, 0.6, 0.7],
                            'buy': [1000.0] * 3, 'resolved_ts': [10, 20, 30]})
        sets = sm.smart_sets(rec, [25, 35], 1.0, 3)
        self.assertEqual(sets[25], set())          # only two markets resolved before the month start
        self.assertEqual(sets[35], {'w'})

    def test_signal_entry_and_pnl(self):
        info = pd.DataFrame([{'cid': 'a', 'winner': 0, 'end_ts': 1_800_000_000, 'resolved_ts': 1_800_000_000}])
        t = 1_750_000_000
        rows = pd.DataFrame([[t, 'w', 1, 0, 0.40, 500.0], [t + 100, 'x', 1, 0, 0.41, 10.0],
                             [t + 400, 'y', 1, 0, 0.45, 10.0]],
                            columns=['ts', 'wallet', 'side', 'outcome', 'price', 'size']).assign(cid='a')
        sig = sm.signals(rows, info, {t - 10: {'w'}}, ('2025-01-01', '2026-12-31'))
        self.assertEqual(list(sig['wallet']), ['w'])
        e = sm.entries(sig, rows, 5).iloc[0]
        self.assertAlmostEqual(e['entry'], 0.46)     # first print at or after +5 min, plus 1c
        self.assertAlmostEqual(e['pnl'], 1 - 0.46 - 0.07 * 0.46 * 0.54)

    def test_run_grid_scores_a_skilled_wallet_in_one_pass(self):
        day, t0 = 86400, 1_735_689_600                     # 2025-01-01
        ms, tapes = [], {}
        for i in range(25):                                  # 'w' wins 25 past markets, 'x' loses them
            cid = f'p{i}'
            ms.append({'conditionId': cid, 'winner': 0, 'resolved_ts': t0 - day * (30 - i), 'end_ts': t0 - day * (30 - i)})
            tapes[cid] = pd.DataFrame([[t0 - 40 * day, 'w', 1, 0, 0.4 + 0.01 * i, 2000.0],
                                       [t0 - 40 * day, 'x', 1, 0 if i % 5 == 0 else 1, 0.5, 2000.0]], columns=sm.COLS)
        ms.append({'conditionId': 'live', 'winner': 0, 'resolved_ts': t0 + 60 * day, 'end_ts': t0 + 60 * day})
        tapes['live'] = pd.DataFrame([[t0 + 2 * day, 'w', 1, 0, 0.30, 1000.0], [t0 + 2 * day + 600, 'z', 1, 0, 0.31, 5.0]],
                                     columns=sm.COLS)
        info = pd.DataFrame(ms).rename(columns={'conditionId': 'cid'})
        cells = [{'skill_quantile': 0.5, 'delay_minutes': 5, 'min_markets': 20, 'top': True},
                 {'skill_quantile': 0.5, 'delay_minutes': 5, 'min_markets': 20, 'top': False}]
        with tempfile.TemporaryDirectory() as d, mock.patch.object(sm, 'CACHE', Path(d)), \
                mock.patch.object(sm, 'complete_markets', return_value=(ms, info)), \
                mock.patch.object(sm, 'frame', side_effect=lambda c: tapes[c].copy()):
            top, bottom = sm.run_grid({}, ('2025-01-01', '2025-12-31'), cells)
        self.assertEqual((top['trades'], bottom['trades']), (1, 0))

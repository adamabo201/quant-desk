import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

from lab.research import registry
from lab.research.studies import kalshi_long_horizon as study

DAY = 86400


def ts(s) -> pd.Timestamp:
    t = pd.Timestamp(s)
    return t.tz_localize('UTC') if t.tzinfo is None else t.tz_convert('UTC')


def market(ticker, sched, open_, close, result='yes', event=None):
    return {'ticker': ticker, 'event_ticker': event or ticker.rsplit('-', 1)[0], 'series': ticker.split('-')[0],
            'open_time': ts(open_), 'close_time': ts(close), 'sched': ts(sched), 'result': result}


def trade(ticker, when, yes_price, taker):
    return {'ticker': ticker, 'created_time': ts(when), 'yes_price': yes_price, 'taker_side': taker}


class Universe(unittest.TestCase):
    def test_candidates_use_listing_facts_and_settlement_only(self):
        m = pd.DataFrame([
            {'ticker': 'CPI-24OCT-T3', 'event_ticker': 'CPI-24OCT', 'status': 'finalized', 'result': 'yes', 'volume': 5,
             'close_time': ts('2024-11-13')},
            {'ticker': 'KXBTCD-24OCT-T1', 'event_ticker': 'KXBTCD-24OCT', 'status': 'finalized', 'result': 'no',
             'volume': 5, 'close_time': ts('2024-10-01')},  # hourly series: excluded
            {'ticker': 'KXMVEX-1-A', 'event_ticker': 'KXMVEX-1', 'status': 'finalized', 'result': 'no', 'volume': 5,
             'close_time': ts('2024-10-01')},  # combo: excluded
            {'ticker': 'CPI-24SEP-T3', 'event_ticker': 'CPI-24SEP', 'status': 'finalized', 'result': '', 'volume': 5,
             'close_time': ts('2024-10-01')},  # voided: excluded
            {'ticker': 'CPI-24AUG-T3', 'event_ticker': 'CPI-24AUG', 'status': 'finalized', 'result': 'no', 'volume': 0,
             'close_time': ts('2024-09-01')},  # never traded: excluded
        ])
        c = study.candidates(m, {'CPI': 'monthly', 'KXBTCD': 'hourly'}, '2025-02-01')
        self.assertEqual(c['ticker'].tolist(), ['CPI-24OCT-T3'])

    def test_window_splits_on_the_scheduled_expiry_not_the_close(self):
        cand = pd.DataFrame({'ticker': ['A-1', 'B-1', 'C-1'],
                             'close_time': [ts('2024-12-20'), ts('2024-12-31'), ts('2024-06-01')]})
        expiry = {'A-1': {'expected_expiration_time': '2025-01-05T15:00:00Z'},  # closed early in dev, scheduled after
                  'B-1': {'expected_expiration_time': '2024-12-31T23:00:00Z'},
                  'C-1': {'expected_expiration_time': None}}
        dev = study.with_expiry(cand, expiry, ('2021-07-01', '2024-12-31'))
        hold = study.with_expiry(cand, expiry, ('2025-01-01', '2025-11-23'))
        self.assertEqual(dev['ticker'].tolist(), ['B-1'])
        self.assertEqual(hold['ticker'].tolist(), ['A-1'])

    def test_fractional_second_expiries_parse_and_bad_ones_count_as_missing(self):
        # QA #88: format inference from the first value turned BOOSTER-22APR06-T98.1's '.57Z' expiry into NaT
        cand = pd.DataFrame({'ticker': ['A-1', 'BOOSTER-22APR06-T98.1', 'C-1', 'D-1'],
                             'close_time': [ts('2022-03-01')] * 4})
        expiry = {'A-1': {'expected_expiration_time': '2022-03-01T15:00:00Z'},
                  'BOOSTER-22APR06-T98.1': {'expected_expiration_time': '2022-03-31T14:00:00.57Z'},
                  'C-1': {'expected_expiration_time': 'not a time'}, 'D-1': {}}
        got = study.with_expiry(cand, expiry, ('2021-07-01', '2024-12-31'))
        self.assertEqual(got['ticker'].tolist(), ['A-1', 'BOOSTER-22APR06-T98.1'])
        self.assertEqual(got['sched'].iloc[1], ts('2022-03-31T14:00:00.57Z'))
        self.assertEqual(int(study.parse_expiry(cand['ticker'], expiry).isna().sum()), 2)


class Observations(unittest.TestCase):
    def setUp(self):
        self.mk = pd.DataFrame([
            market('X-1', '2024-06-30T00:00:00Z', '2024-01-01', '2024-06-30', 'yes'),
            # closed early (resolved) before t for H=30: not tradable at t, and the early close is never the anchor
            market('Y-1', '2024-06-30T00:00:00Z', '2024-01-01', '2024-05-01', 'no'),
        ])
        t30 = ts('2024-05-31T00:00:00Z')
        self.trades = pd.DataFrame([
            trade('X-1', t30 - pd.Timedelta(hours=100), 90, 'yes'),  # outside the 72h lookback
            trade('X-1', t30 - pd.Timedelta(hours=10), 70, 'yes'),   # taker bought YES at 70
            trade('X-1', t30 - pd.Timedelta(hours=2), 68, 'no'),     # last print: reference 68 -> favourite YES
            trade('X-1', t30 + pd.Timedelta(seconds=1), 99, 'yes'),  # after t: must never be read
            trade('Y-1', ts('2024-04-30'), 20, 'no'),
        ]).sort_values(['ticker', 'created_time'])

    def test_reads_only_trades_at_or_before_t_within_the_lookback(self):
        obs = study.observations(self.mk, self.trades, [30], 72 * 3600)
        self.assertEqual(obs['ticker'].tolist(), ['X-1'])
        row = obs.iloc[0]
        self.assertEqual((row['fav'], row['ref'], row['raw']), ('yes', 0.68, 0.70))
        self.assertEqual(row['t'], int(ts('2024-05-31').timestamp()))
        self.assertEqual(row['fav_wins'], 1)

    def test_a_trade_a_fraction_of_a_second_after_t_is_never_read(self):
        # QA #88: floored seconds let a trade at t + 0.35 s count as at/before t (RTWATCHERS-50, 7 days)
        t = ts('2024-06-03T14:00:00Z')
        mk = pd.DataFrame([market('RT-50', '2024-06-10T14:00:00Z', '2024-05-01', '2024-06-10T14:00:00Z')])
        after = pd.DataFrame([trade('RT-50', t + pd.Timedelta(microseconds=349739), 60, 'yes')])
        self.assertEqual(len(study.observations(mk, after, [7], 72 * 3600)), 0)
        at = pd.DataFrame([trade('RT-50', t, 60, 'yes'), trade('RT-50', t + pd.Timedelta(milliseconds=350), 90, 'yes')])
        obs = study.observations(mk, at, [7], 72 * 3600)
        self.assertEqual((len(obs), obs.iloc[0]['raw'], obs.iloc[0]['age_h']), (1, 0.60, 0.0))

    def test_the_lookback_start_is_exclusive_at_full_precision(self):
        t = ts('2024-06-03T14:00:00Z')
        mk = pd.DataFrame([market('RT-51', '2024-06-10T14:00:00Z', '2024-05-01', '2024-06-10T14:00:00Z')])
        edge = t - pd.Timedelta(hours=72)
        inside = pd.DataFrame([trade('RT-51', edge + pd.Timedelta(milliseconds=300), 70, 'yes')])
        outside = pd.DataFrame([trade('RT-51', edge, 70, 'yes')])
        self.assertEqual(len(study.observations(mk, inside, [7], 72 * 3600)), 1)
        self.assertEqual(len(study.observations(mk, outside, [7], 72 * 3600)), 0)

    def test_no_favourite_side_taker_in_the_lookback_skips(self):
        tr = self.trades[self.trades['taker_side'] == 'no']
        obs = study.observations(self.mk.iloc[:1], tr, [30], 72 * 3600)
        self.assertEqual(len(obs), 0)

    def test_market_not_yet_open_at_t_is_skipped(self):
        mk = pd.DataFrame([market('Z-1', '2024-06-30', '2024-06-25', '2024-06-30')])
        tr = pd.DataFrame([trade('Z-1', '2024-06-26', 70, 'yes')])
        self.assertEqual(len(study.observations(mk, tr, [7], 72 * 3600)), 0)

    def test_no_side_favourite_prices_the_no_contract(self):
        mk = pd.DataFrame([market('N-1', '2024-06-30', '2024-01-01', '2024-06-30', 'no')])
        tr = pd.DataFrame([trade('N-1', '2024-06-22', 15, 'no')])  # NO bought at 85c
        obs = study.observations(mk, tr, [7], 72 * 3600)
        self.assertEqual((obs.iloc[0]['fav'], obs.iloc[0]['raw'], obs.iloc[0]['fav_wins']), ('no', 0.85, 1))


class Rules(unittest.TestCase):
    def test_pnl_is_payout_minus_stressed_price_and_fee(self):
        obs = pd.DataFrame([
            {'ticker': 'A', 'event': 'E1', 'series': 'S', 'horizon': 30, 'date': '2024-01-01', 'raw': 0.80, 'fav_wins': 1,
             'age_h': 1.0},
            {'ticker': 'B', 'event': 'E2', 'series': 'S', 'horizon': 30, 'date': '2024-01-02', 'raw': 0.70, 'fav_wins': 0,
             'age_h': 1.0},
            {'ticker': 'C', 'event': 'E3', 'series': 'S', 'horizon': 30, 'date': '2024-01-03', 'raw': 0.99, 'fav_wins': 1,
             'age_h': 1.0},  # 99c + 1c = 100c: over the price cap, not traded
            {'ticker': 'D', 'event': 'E4', 'series': 'S', 'horizon': 7, 'date': '2024-01-03', 'raw': 0.80, 'fav_wins': 1,
             'age_h': 1.0},
        ])
        d = study.rule_trades(obs, 30, 0.60)
        self.assertEqual(d['ticker'].tolist(), ['A', 'B'])
        # A: 1 - 0.81 - ceil(0.07*0.81*0.19 = 0.0108 -> 2c) = 0.17; B: 0 - 0.71 - ceil(0.0144 -> 2c) = -0.73
        self.assertEqual([round(v, 4) for v in d['pnl']], [0.17, -0.73])
        self.assertEqual(study.rule_trades(obs, 30, 0.75)['ticker'].tolist(), ['A'])

    def test_selection_needs_minimum_trades_and_events(self):
        grid = [{'trades': 500, 'events': 40, 't_event': 1.0}, {'trades': 50, 'events': 40, 't_event': 3.0},
                {'trades': 500, 'events': 20, 't_event': 4.0}, {'trades': 500, 'events': 40, 't_event': 1.5}]
        self.assertEqual(study.select(grid, 100, 30), grid[3])
        self.assertIsNone(study.select(grid[1:3], 100, 30))

    def test_spec_matches_the_preregistration(self):
        cfg = study.spec()
        self.assertEqual((cfg['horizons'], cfg['thresholds'], cfg['lookback_s']), ([7, 30, 90], [0.6, 0.75, 0.9],
                                                                                    72 * 3600))
        self.assertEqual((cfg['dev'], cfg['holdout']), (['2021-07-01', '2024-12-31'], ['2025-01-01', '2025-11-23']))
        self.assertFalse(registry.Experiment.load(study.EXPERIMENT).live)


class HoldoutGuard(unittest.TestCase):
    def test_second_look_is_refused_and_a_forced_one_is_contaminated(self):
        res = {'rules': {'selected': {'horizon_days': 30, 'min_favourite_price': 0.75}}, 'sample': {},
               'summary': {}, 'holdout': {'at': '2026-09-27T00:00:00+00:00', 'selected': {}}}
        with self.assertRaises(SystemExit):
            study.holdout(json.loads(json.dumps(res)), study.spec(), force=False)
        fake = (pd.DataFrame(), {'window': []})
        with mock.patch.object(study, 'build', return_value=fake), \
                mock.patch.object(study, 'rule_stats', return_value={'events': 80, 'mean_pnl': 0.05, 't_event': 3,
                                                                     't_date': 3}):
            out = study.holdout(json.loads(json.dumps(res)), study.spec(), force=True)
        self.assertTrue(out['contaminated'])
        self.assertEqual(out['verdict'], 'no edge')
        self.assertEqual(out['holdout']['looks'], 2)

    def test_dev_run_refused_after_a_holdout_look(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / f'{study.STUDY}.json').write_text(json.dumps({'holdout': {'at': 'x'}}))
            with mock.patch.object(study, 'RESULTS', p), self.assertRaises(SystemExit):
                study.main([])


if __name__ == '__main__':
    unittest.main()

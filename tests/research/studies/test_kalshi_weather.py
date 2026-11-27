import math
import unittest
from datetime import date, datetime, timezone

import numpy as np
import pandas as pd

from lab.predmarkets import kalshi
from lab.research.studies import kalshi_weather as study


def utc(s: str) -> int:
    return int(datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp())


class BracketMath(unittest.TestCase):
    def test_integer_ranges_follow_kalshi_strikes(self):
        # KXHIGHNY-26SEP23-T72 'greater' floor 72 -> "73° or above"
        self.assertEqual(study.integer_range('greater', 72, None), (73, math.inf))
        # 'less' cap 65 -> "64° or below"
        self.assertEqual(study.integer_range('less', None, 65), (-math.inf, 64))
        # 'between' 67/68 -> "67° to 68°" inclusive
        self.assertEqual(study.integer_range('between', 67, 68), (67, 68))
        self.assertTrue(study.market_yes('between', 67, 68, 67.0))
        self.assertFalse(study.market_yes('greater', 72, None, 72.0))
        self.assertTrue(study.market_yes('greater', 72, None, 73.0))
        self.assertFalse(study.market_yes('less', None, 65, 65.0))

    def test_bracket_probabilities_use_half_degree_rounding(self):
        # Y = round(T), T ~ N(70, 2): P(Y in [69, 70]) = Phi(1/4) - Phi(-3/4)
        nd = study.NormalDist()
        p = study.bracket_prob(70, 2, 'between', 69, 70)
        self.assertAlmostEqual(p, nd.cdf(0.25) - nd.cdf(-0.75), places=10)
        self.assertAlmostEqual(study.bracket_prob(70, 2, 'greater', 72, None), 1 - nd.cdf(1.25), places=10)
        self.assertAlmostEqual(study.bracket_prob(70, 2, 'less', None, 65), nd.cdf(-2.75), places=10)

    def test_a_full_ladder_sums_to_one(self):
        ladder = [('less', None, 65), ('between', 65, 66), ('between', 67, 68), ('between', 69, 70),
                  ('between', 71, 72), ('greater', 72, None)]
        for mu, sd in ((60, 3), (68.3, 2.1), (80, 1.0)):
            self.assertAlmostEqual(sum(study.bracket_prob(mu, sd, *m) for m in ladder), 1.0, places=9)

    def test_event_date_parsing(self):
        self.assertEqual(study.event_date('KXHIGHNY-26SEP23'), date(2026, 9, 23))
        self.assertEqual(study.event_date('KXHIGHTSATX-25DEC01'), date(2025, 12, 1))


class NoLookAhead(unittest.TestCase):
    def test_climate_day_is_local_standard_time(self):
        # NYC in July: LST = UTC-5, so the climate day is 05:00Z..05:00Z even under EDT.
        start, end = study.climate_day_utc(date(2026, 7, 4), 'America/New_York')
        self.assertEqual((start, end), (datetime(2026, 7, 4, 5), datetime(2026, 7, 5, 5)))
        start, _ = study.climate_day_utc(date(2026, 1, 4), 'America/Phoenix')
        self.assertEqual(start, datetime(2026, 1, 4, 7))

    def test_decision_times_are_local_clock(self):
        self.assertEqual(study.decision_time(date(2026, 7, 4), 'America/New_York', 'd0_08'), utc('2026-07-04T12:00:00'))
        self.assertEqual(study.decision_time(date(2026, 1, 4), 'America/New_York', 'd0_08'), utc('2026-01-04T13:00:00'))
        self.assertEqual(study.decision_time(date(2026, 7, 4), 'America/Chicago', 'd1_14'), utc('2026-07-03T19:00:00'))

    def test_every_forecast_run_predates_the_decision_with_margin(self):
        # previous_dayN at valid hour h comes from a run initialised <= h - 24N.
        for tz in {v[3] for v in study.STATIONS.values()}:
            for d in (date(2025, 7, 15), date(2026, 1, 15), date(2026, 3, 8), date(2025, 11, 2)):
                for dec in study.DECISIONS:
                    margin = study.decision_time(d, tz, dec) - study.latest_init_used(d, tz, dec)
                    self.assertGreaterEqual(margin, 7 * 3600, (tz, d, dec))

    def test_forecast_high_reads_only_the_requested_lead_and_day(self):
        idx = pd.date_range('2026-07-03 00:00', '2026-07-06 00:00', freq='h')
        hourly = pd.DataFrame({'d1': 60.0, 'd2': 50.0}, index=idx)
        # a spike outside the NYC climate day (04:00Z belongs to the previous LST day) is ignored
        hourly.loc[pd.Timestamp('2026-07-04 04:00'), 'd1'] = 99.0
        hourly.loc[pd.Timestamp('2026-07-04 19:00'), 'd1'] = 75.0
        hourly.loc[pd.Timestamp('2026-07-04 19:00'), 'd2'] = 70.0
        self.assertEqual(study.forecast_high(hourly, date(2026, 7, 4), 'America/New_York', 1), 75.0)
        self.assertEqual(study.forecast_high(hourly, date(2026, 7, 4), 'America/New_York', 2), 70.0)
        hourly.loc[pd.Timestamp('2026-07-04 10:00'):pd.Timestamp('2026-07-04 13:00'), 'd1'] = np.nan
        self.assertTrue(math.isnan(study.forecast_high(hourly, date(2026, 7, 4), 'America/New_York', 1)))

    def test_quote_is_last_candle_at_or_before_decision(self):
        cs = [{'t': 100, 'bid': 0.1, 'ask': 0.2}, {'t': 200, 'bid': 0.3, 'ask': 0.4}, {'t': 300, 'bid': 0.5, 'ask': 0.6}]
        self.assertEqual(study.quote_at(cs, 250)['t'], 200)
        self.assertEqual(study.quote_at(cs, 200)['t'], 200)
        self.assertIsNone(study.quote_at(cs, 99))

    def test_error_model_uses_only_discovery_dates(self):
        rows = []
        for i, d in enumerate(pd.date_range('2025-06-01', periods=40)):
            f = 70.0
            err = (1.0 if i % 2 else -1.0) if d < pd.Timestamp('2025-06-21') else 50.0  # holdout shock
            r = {'series': 'KXHIGHNY', 'date': d.date().isoformat(), 'cli_high': f + 2 + err}
            for m in study.FORECASTS:
                r[f'{m}_1'] = r[f'{m}_2'] = f
            rows.append(r)
        chosen, params, _ = study.fit_error_model(pd.DataFrame(rows), '2025-06-21')
        for dec in study.DECISIONS:
            self.assertAlmostEqual(params[('KXHIGHNY', dec)]['bias'], 2.0)
            self.assertLess(params[('KXHIGHNY', dec)]['sd'], 1.1)
            self.assertEqual(params[('KXHIGHNY', dec)]['n'], 20)


class FeesAndTrades(unittest.TestCase):
    def frame(self):
        base = {'event': 'E1', 'series': 'KXHIGHNY', 'date': '2026-01-01', 'decision': 'd0_08', 'half': 'holdout',
                'source': 'nws_cli', 'spread': 0.02, 'vol24': 10.0}
        rows = []
        for tk, p, bid, ask, y in (('A', 0.60, 0.40, 0.42, 1), ('B', 0.05, 0.30, 0.32, 0), ('C', 0.35, 0.33, 0.35, 0)):
            no_px = 1 - bid
            rows.append(base | {'ticker': tk, 'p': p, 'bid': bid, 'ask': ask, 'y': y, 'mid': (bid + ask) / 2,
                                'edge_yes': p - ask - study.taker_fee(ask),
                                'edge_no': (1 - p) - no_px - study.taker_fee(no_px),
                                'pnl_yes': y - ask - study.taker_fee(ask),
                                'pnl_no': (1 - y) - no_px - study.taker_fee(no_px),
                                'cost_yes': ask, 'cost_no': no_px})
        return pd.DataFrame(rows)

    def test_fee_is_kalshi_taker_fee_per_contract(self):
        # delegates to the shared helper (its rounding increment is the helper's business) ...
        for px in (0.05, 0.42, 0.50, 0.93):
            self.assertAlmostEqual(study.taker_fee(px), kalshi.taker_fee(px, study.ORDER_SIZE) / study.ORDER_SIZE)
        # ... which is 0.07 * P * (1 - P) per contract, rounded up by less than a cent per order
        raw = 0.07 * 0.42 * 0.58
        self.assertGreaterEqual(study.taker_fee(0.42), raw - 1e-12)
        self.assertLess(study.taker_fee(0.42), raw + 0.01 / study.ORDER_SIZE)
        self.assertEqual(study.taker_fee(0.3), study.taker_fee(0.7))

    def test_rule_takes_the_side_with_fee_adjusted_edge(self):
        df = self.frame()
        t = study.trades(df, {'decision': 'd0_08', 'theta': 0.05, 'band': 'all', 'sides': 'both'})
        got = dict(zip(t['ticker'], t['side']))
        self.assertEqual(got, {'A': 'yes', 'B': 'no'})         # C: edge after fee < theta
        a = t[t['ticker'] == 'A'].iloc[0]
        self.assertAlmostEqual(a['pnl'], 1 - 0.42 - study.taker_fee(0.42))   # YES pays the ask
        self.assertAlmostEqual(study.taker_fee(0.42), 0.0171, delta=0.0001)
        b = t[t['ticker'] == 'B'].iloc[0]
        self.assertAlmostEqual(b['pnl'], 1 - 0.70 - study.taker_fee(0.70))   # NO pays 1 - bid
        self.assertAlmostEqual(study.taker_fee(0.70), 0.0147, delta=0.0001)
        self.assertEqual(len(study.trades(df, {'decision': 'd0_08', 'theta': 0.05, 'band': 'all', 'sides': 'yes_only'})), 1)
        self.assertEqual(len(study.trades(df, {'decision': 'd1_14', 'theta': 0.0, 'band': 'all', 'sides': 'both'})), 0)

    def test_price_band_filters_on_price_paid(self):
        df = self.frame()
        t = study.trades(df, {'decision': 'd0_08', 'theta': 0.05, 'band': 'mid_10_90', 'sides': 'both'})
        self.assertEqual(set(t['ticker']), {'A', 'B'})

    def test_cluster_t_matches_iid_when_singletons(self):
        x = np.array([1.0, 2.0, 3.0, 4.0, 6.0])
        t = study.cluster_t(x, np.arange(5))
        se = math.sqrt(5 / 4 * ((x - x.mean()) ** 2).sum()) / 5
        self.assertAlmostEqual(t, x.mean() / se)


if __name__ == '__main__':
    unittest.main()

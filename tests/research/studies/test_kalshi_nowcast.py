import math
import unittest
from datetime import date

import numpy as np

from lab.research.studies import kalshi_nowcast as study


class Fees(unittest.TestCase):
    def test_fee_rounds_up_to_the_cent_per_order(self):
        # 100 contracts at 50c: 0.07 * 100 * 0.25 = 1.75 -> $1.75 exactly
        self.assertAlmostEqual(study.fee_cents(0.50, 100), 1.75)
        # 100 at 10c: 0.07 * 100 * 0.09 = 0.63
        self.assertAlmostEqual(study.fee_cents(0.10, 100), 0.63)
        # 1 contract at 50c: 0.0175 -> 2c; at 3c: 0.002037 -> 1c
        self.assertAlmostEqual(study.fee_cents(0.50, 1), 0.02)
        self.assertAlmostEqual(study.fee_cents(0.03, 1), 0.01)
        # float noise must not add a cent: 0.07 * 100 * 0.5 * 0.5 = 1.7500000000000002
        self.assertAlmostEqual(study.fee_cents(0.5, 100), 1.75)
        self.assertAlmostEqual(study.fee_per_contract(0.37, 100), math.ceil(0.07 * 100 * 0.37 * 0.63 * 100) / 100 / 100)


class Probability(unittest.TestCase):
    def test_rounding_threshold_is_half_a_step_above_the_floor(self):
        # Tiny errors around a point of 0.34: published 0.3 -> 'above 0.3' is NO; point 0.36 -> 0.4 -> YES
        errs = np.array([-0.001, 0.0, 0.001] * 10)
        self.assertLess(study.prob_above(0.34, errs, 0.3, 0.1, clip=None), 0.01)
        self.assertGreater(study.prob_above(0.36, errs, 0.3, 0.1, clip=None), 0.99)

    def test_symmetric_errors_give_one_half_at_the_threshold(self):
        errs = np.linspace(-0.2, 0.2, 41)
        self.assertAlmostEqual(study.prob_above(0.35, errs, 0.3, 0.1, clip=None), 0.5, places=6)

    def test_matches_normal_cdf_with_explicit_bandwidth_and_no_error_spread(self):
        # All errors zero + bandwidth s -> P = Phi((point - threshold) / s)
        p = study.prob_above(2.0, np.zeros(30), 2.5, 0.1, bandwidth=0.5, clip=None)
        self.assertAlmostEqual(p, 0.5 * (1 + math.erf((2.0 - 2.55) / 0.5 / math.sqrt(2))), places=9)

    def test_monotone_in_floor_and_clipped(self):
        rng = np.random.default_rng(0)
        errs = rng.normal(0, 0.12, 100)
        ps = [study.prob_above(0.3, errs, f, 0.1) for f in (-0.1, 0.0, 0.1, 0.2, 0.3, 0.4, 0.6)]
        self.assertEqual(ps, sorted(ps, reverse=True))
        self.assertEqual(ps[0], 0.99)
        self.assertEqual(ps[-1], 0.01)

    def test_yes_thresholds(self):
        self.assertAlmostEqual(study.yes_threshold(0.3, 0.1), 0.35)
        self.assertAlmostEqual(study.yes_threshold(4.1, 0.1), 4.15)      # 4.1 is not above 4.1
        self.assertAlmostEqual(study.yes_threshold(-0.3, 0.1), -0.25)
        self.assertAlmostEqual(study.yes_threshold(215999, 1000), 215500)  # 216k is above 215,999
        self.assertAlmostEqual(study.yes_threshold(500000, 1000), 500500)  # 500k is not above 500,000

    def test_payroll_steps_are_thousands(self):
        # Kalshi 'above 215999' = 216,000 or more; point exactly 216,000 with tight errors -> ~1
        errs = np.array([-100.0, 0.0, 100.0] * 10)
        self.assertGreater(study.prob_above(216000, errs, 215999, 1000, clip=None), 0.99)


class Trades(unittest.TestCase):
    def test_buys_yes_at_the_ask_when_edge_beats_fee_and_theta(self):
        tr = study.best_trade(0.70, 0.55, 0.58, theta=0.03)
        self.assertEqual(tr['side'], 'yes')
        self.assertAlmostEqual(tr['cost'], 0.58)
        self.assertAlmostEqual(tr['fee'], study.fee_cents(0.58, 100) / 100)
        self.assertAlmostEqual(study.trade_pnl(tr, 1), 1 - 0.58 - tr['fee'])
        self.assertAlmostEqual(study.trade_pnl(tr, 0), -0.58 - tr['fee'])

    def test_buys_no_at_one_minus_bid(self):
        tr = study.best_trade(0.20, 0.40, 0.43, theta=0.03)
        self.assertEqual(tr['side'], 'no')
        self.assertAlmostEqual(tr['cost'], 0.60)
        self.assertAlmostEqual(study.trade_pnl(tr, 0), 1 - 0.60 - tr['fee'])

    def test_no_trade_inside_fees(self):
        # 3c of raw edge at 50c is eaten by ~1.75c fee + 3c theta
        self.assertIsNone(study.best_trade(0.53, 0.49, 0.50, theta=0.03))
        # per-contract fee stress is stricter than per-order
        self.assertIsNotNone(study.best_trade(0.555, 0.49, 0.50, theta=0.03))
        self.assertIsNone(study.best_trade(0.549, 0.49, 0.50, theta=0.03, per_contract_fee=True))


class Parsing(unittest.TestCase):
    def test_floor_from_metadata_or_ticker(self):
        self.assertEqual(study.parse_floor({'ticker': 'KXU3-24DEC-T4.1', 'strike_type': 'greater', 'floor_strike': 4.099999}), 4.1)
        self.assertEqual(study.parse_floor({'ticker': 'CPI-22AUG-TN0.4', 'strike_type': None}), -0.4)
        self.assertEqual(study.parse_floor({'ticker': 'KXCPI-26JUN-T-0.3', 'strike_type': None}), -0.3)
        self.assertEqual(study.parse_floor({'ticker': 'CPI-21JUN-T0.6', 'strike_type': None}), 0.6)
        self.assertIsNone(study.parse_floor({'ticker': 'KXFEDDECISION-26SEP-H25', 'strike_type': 'custom'}))

    def test_values_targets_and_quarters(self):
        self.assertEqual(study.parse_value('236,000'), 236000.0)
        self.assertEqual(study.parse_value('.9%'), 0.9)
        self.assertIsNone(study.parse_value('Hike 25bps'))
        self.assertEqual(study.target_month('KXCPI-26MAY'), (2026, 5))
        self.assertEqual(study.target_month('PROLLS-23DECB'), (2023, 12))
        self.assertEqual(study.gdp_quarter(date(2026, 1, 30)), date(2025, 12, 31))
        self.assertEqual(study.gdp_quarter(date(2026, 2, 20)), date(2025, 12, 31))
        self.assertEqual(study.gdp_quarter(date(2026, 7, 30)), date(2026, 6, 30))
        self.assertEqual(study.gdp_quarter(date(2025, 10, 30)), date(2025, 9, 30))

    def test_latest_before_is_strict(self):
        ds = [date(2026, 8, 10), date(2026, 8, 11), date(2026, 8, 12)]
        self.assertEqual(study.latest_before(ds, [1.0, 2.0, 3.0], date(2026, 8, 12)), 2.0)
        self.assertIsNone(study.latest_before(ds, [1.0, 2.0, 3.0], date(2026, 8, 10)))

    def test_alfred_point_forecasts(self):
        vint = {'2026-05': 100.0, '2026-06': 100.1, '2026-07': 100.3, '2026-08': 100.6}   # thousands
        point, last = study.alfred_point('payrolls', vint)
        self.assertEqual(last, '2026-08')
        self.assertAlmostEqual(point, 200.0)   # mean of +100k, +200k, +300k jobs
        self.assertEqual(study.alfred_point('u3', {'2026-07': 4.2, '2026-08': 4.3}), (4.3, '2026-08'))
        v = {date(2026, 9, 20): {'2026-07': 100.3, '2026-08': 100.45}}
        self.assertAlmostEqual(study.first_print('payrolls', '2026-08', v)[0], 150.0)


if __name__ == '__main__':
    unittest.main()

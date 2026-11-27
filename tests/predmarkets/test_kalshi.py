import unittest

import numpy as np
import pandas as pd

from lab.predmarkets import kalshi
from lab.research.studies import kalshi_longshot as study


class Fees(unittest.TestCase):
    def test_taker_fee_rounds_up_to_a_hundredth_of_a_cent(self):
        self.assertEqual(kalshi.taker_fee(0.46, 40), 0.6956)        # demo fill: 0.69552 -> 0.6956
        self.assertEqual(kalshi.taker_fee(0.41, 1, 0.5), 0.0085)    # demo MLB fill, multiplier 0.5
        self.assertEqual(kalshi.taker_fee(0.50, 1), 0.0175)
        self.assertEqual(kalshi.taker_fee(0.50, 100), 1.75)         # exact, no float creep to 1.7501
        self.assertEqual(kalshi.taker_fee(0.05, 1), 0.0034)         # 0.003325 -> 0.0034
        self.assertEqual(kalshi.taker_fee(0.10, 100), 0.63)

    def test_multiplier_and_symmetry(self):
        self.assertEqual(kalshi.taker_fee(0.30, 100, 0.5), kalshi.ceil_fee(0.035 * 100 * 0.3 * 0.7))
        self.assertEqual(kalshi.taker_fee(0.30, 100, 0.0), 0.0)
        self.assertEqual(kalshi.taker_fee(0.2, 37), kalshi.taker_fee(0.8, 37))

    def test_maker_fee_only_on_maker_fee_series(self):
        self.assertEqual(kalshi.maker_fee(0.5, 100, fee_type='quadratic'), 0.0)
        self.assertEqual(kalshi.maker_fee(0.5, 100, fee_type='quadratic_with_maker_fees'), 0.4375)
        self.assertEqual(kalshi.maker_fee(0.5, 1, fee_type='quadratic_with_maker_fees'), 0.0044)
        self.assertAlmostEqual(kalshi.fee_per_contract(0.05, 100), 0.003325)

    def test_candle_flattening_handles_both_key_styles(self):
        live = {'end_period_ts': 10, 'yes_bid': {'close_dollars': '0.40'}, 'yes_ask': {'close_dollars': '0.42'},
                'price': {'close_dollars': None, 'previous_dollars': '0.41'}, 'volume_fp': '3.00'}
        hist = {'end_period_ts': 10, 'yes_bid': {'close': '0.40'}, 'yes_ask': {'close': '0.42'},
                'price': {'close': None, 'previous': '0.41'}, 'volume': '3.00'}
        self.assertEqual(kalshi._slim_candle(live), kalshi._slim_candle(hist))
        self.assertEqual(kalshi._slim_candle(live)['prev'], 0.41)


class Calibration(unittest.TestCase):
    def frame(self, mids, ys, events=None):
        n = len(mids)
        mids = np.asarray(mids, float)
        return pd.DataFrame({
            'mid': mids, 'bid': mids - 0.005, 'ask': mids + 0.005, 'spread': 0.01, 'y': ys,
            'event': events if events is not None else [f'e{i}' for i in range(n)],
            'series': 's', 'vol24': 1.0,
            'yes_taker': np.asarray(ys) - (mids + 0.005), 'no_taker': (1 - np.asarray(ys)) - (1 - mids + 0.005),
            'yes_maker': 0.0, 'no_maker': 0.0,
        })

    def test_bucket_edges_are_left_closed(self):
        rows = study.bucket_table(self.frame([0.0099, 0.01, 0.049, 0.05, 0.5, 0.995], [0, 0, 0, 1, 1, 1]), boot=False)
        got = {r['bucket']: r['n'] for r in rows}
        self.assertEqual(got, {'0-1c': 1, '1-5c': 2, '5-10c': 1, '50-60c': 1, '99-100c': 1})

    def test_win_rate_and_wilson(self):
        rows = study.bucket_table(self.frame([0.03] * 100, [1] * 3 + [0] * 97), boot=False)
        self.assertEqual(rows[0]['win_rate'], 0.03)
        lo, hi = rows[0]['wilson95']
        self.assertTrue(0.0 < lo < 0.03 < hi < 0.09)
        self.assertEqual(study.wilson(0, 10)[0], 0.0)


class ClusterInference(unittest.TestCase):
    def test_bootstrap_widens_with_within_cluster_correlation(self):
        rng = np.random.default_rng(1)
        # 40 clusters of 25 identical draws: effective n is 40, not 1000.
        cluster_draw = rng.integers(0, 2, 40).astype(float)
        values = np.repeat(cluster_draw, 25)
        clustered = study.cluster_bootstrap(values, np.repeat(np.arange(40), 25), n_boot=1000)
        naive = study.cluster_bootstrap(values, np.arange(1000), n_boot=1000)
        self.assertAlmostEqual(clustered['mean'], values.mean())
        self.assertGreater(clustered['hi'] - clustered['lo'], 3 * (naive['hi'] - naive['lo']))
        self.assertLessEqual(clustered['lo'], values.mean())
        self.assertGreaterEqual(clustered['hi'], values.mean())

    def test_cluster_t_matches_iid_t_for_singletons_and_shrinks_for_duplicates(self):
        rng = np.random.default_rng(2)
        x = rng.normal(0.1, 1, 400)
        iid_t = x.mean() / (x.std(ddof=1) / np.sqrt(len(x)))
        self.assertAlmostEqual(study.cluster_t(x, np.arange(400)), iid_t, places=6)
        dup = np.repeat(x[:100], 4)
        self.assertAlmostEqual(study.cluster_t(dup, np.repeat(np.arange(100), 4)),
                               study.cluster_t(x[:100], np.arange(100)), places=6)


class Quotes(unittest.TestCase):
    def test_quote_is_latest_candle_at_or_before_t_and_needs_two_sides(self):
        anchor = 1_000_000
        m = {'ticker': 'T', 'event_ticker': 'E', 'series': 'S', 'group': 'G', 'category': 'C', 'result': 'no',
             'open_time': '1970-01-01T00:00:00Z', 'close_time': '1970-01-13T00:00:00Z',
             'expected_expiration_time': study.iso(anchor), 'fee_type': 'quadratic', 'fee_multiplier': 1.0}
        c = lambda t, b, a: {'t': t, 'bid': b, 'ask': a, 'last': None, 'prev': None, 'vol': 1.0, 'oi': 0.0}
        candles = {'T': [c(anchor - 30 * 3600, 0.04, 0.06),      # stands at the 24h horizon
                         c(anchor - 24 * 3600 + 1, 0.50, 0.52),  # one second too late for 24h
                         c(anchor - 2 * 3600, 0.0, 0.03)]}       # one-sided at 1h
        df, skipped = study.observations([m], candles, split=anchor + 1)
        self.assertEqual(df['horizon'].tolist(), [24, 6])
        row24 = df[df['horizon'] == 24].iloc[0]
        self.assertEqual((row24['bid'], row24['ask']), (0.04, 0.06))
        self.assertAlmostEqual(row24['no_taker'], 1 - 0.96 - kalshi.fee_per_contract(0.96, study.ORDER_SIZE))
        self.assertEqual(skipped, {'1h_one_sided': 1})


if __name__ == '__main__':
    unittest.main()

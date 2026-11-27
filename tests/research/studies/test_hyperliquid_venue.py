import unittest
from unittest import mock

from lab.research.studies import hyperliquid_venue as hv


class SweepTest(unittest.TestCase):
    def test_sweep_walks_levels_and_reports_thin_books(self):
        asks = [{'px': '101', 'sz': '10'}, {'px': '102', 'sz': '100'}]  # $1,010 then $10,200
        self.assertAlmostEqual(hv.sweep_bp(asks, 100.0, 1010), 100.0)
        cost = (1010 * 0.01 + 990 * 0.02) / 2000 * 1e4
        self.assertAlmostEqual(hv.sweep_bp(asks, 100.0, 2000), cost)
        self.assertIsNone(hv.sweep_bp(asks, 100.0, 50_000))

    def test_spot_pairs_picks_token_vs_usdc(self):
        meta = {'tokens': [{'index': 0, 'name': 'USDC'}, {'index': 1, 'name': 'UBTC'}, {'index': 2, 'name': 'UETH'}],
                'universe': [{'index': 0, 'name': '@1', 'tokens': [1, 0]}, {'index': 1, 'name': '@2', 'tokens': [2, 1]}]}
        ctxs = [{'dayNtlVlm': '5e6', 'midPx': '100000'}, {'dayNtlVlm': '1', 'midPx': '0.03'}]
        with mock.patch.object(hv, 'info', return_value=[meta, ctxs]):
            pairs = hv.spot_pairs('mainnet')
        self.assertEqual(pairs, {'BTC': {'pair': '@1', 'token': 'UBTC', 'vol': 5e6, 'mid': 100000.0}})

    def test_corr_needs_two_days_overlap(self):
        self.assertEqual(hv.corr({1: 0.1}, {1: 0.1}), (None, 1))
        a = {h: h * 1e-6 for h in range(60)}
        r, n = hv.corr(a, {h: 2 * v for h, v in a.items()})
        self.assertAlmostEqual(r, 1.0)
        self.assertEqual(n, 60)


if __name__ == '__main__':
    unittest.main()

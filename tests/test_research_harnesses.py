"""The research harnesses (``lab.research.studies.walk_forward``, ``implied_divergence``, ``position_sizing``) on deterministic
synthetic fixtures only: seeded random walks, invented futures and quotes. No download, no trial, no network."""
from __future__ import annotations

import unittest
from datetime import date

import numpy as np
import pandas as pd

from lab.predmarkets import kalshi
from lab.research.studies import implied_divergence as I, position_sizing as S, walk_forward as W


class WalkForward(unittest.TestCase):
    def test_folds_never_look_ahead(self):
        idx = range(100)
        rolling = W.folds(idx, train=40, test=20)
        self.assertEqual([(f[0].start, f[0].stop, f[1].start, f[1].stop) for f in rolling], [(0, 40, 40, 60), (20, 60, 60, 80), (40, 80, 80, 100)])
        anchored = W.folds(idx, train=40, test=20, anchored=True)
        self.assertTrue(all(tr.start == 0 and tr.stop == te.start for tr, te in anchored))
        with self.assertRaises(ValueError):
            W.folds(idx, 0, 10)
        self.assertEqual(W.folds(range(10), 40, 20), [])

    def test_weights_trade_from_the_next_bar(self):
        prices = pd.DataFrame({'A': [100.0, 110.0, 121.0]}, index=pd.bdate_range('2020-01-01', periods=3))
        w = pd.DataFrame({'A': [1.0, 1.0, 1.0]}, index=prices.index)
        r = W.strategy_returns(prices, w, cost_bps=10)
        self.assertEqual(r.iloc[0], 0.0)
        self.assertAlmostEqual(r.iloc[1], 0.10 - 10 / 1e4)  # bought at the first close: one side of cost
        self.assertAlmostEqual(r.iloc[2], 0.10)

    def test_trend_regimes_are_found_out_of_sample(self):
        prices = W.synthetic_prices(n=1200, assets=2, drift=0.0004, vol=0.006, seed=3, regime_every=150)
        out = W.run(prices, {'window': [10, 40, 150]}, W.sma_signal, W.folds(prices.index, 400, 100), cost_bps=5, tbill=0.02)
        self.assertEqual(len(out['folds']), 8)
        self.assertEqual(out['configs'], 3)
        self.assertGreater(out['oos']['sharpe'], 0.5)
        self.assertEqual(out['oos']['days'], 800)
        self.assertIsNotNone(out['overfit_rate'])

    def test_a_noise_walk_has_no_edge_and_a_high_overfit_rate(self):
        prices = W.synthetic_prices(n=1200, assets=2, drift=0.0, vol=0.01, seed=11)
        out = W.run(prices, {'window': [5, 10, 20, 50, 100]}, W.sma_signal, W.folds(prices.index, 300, 100), cost_bps=5)
        self.assertLess(out['oos']['sharpe'], 1.0)

    def test_signal_sees_no_future(self):
        prices = W.synthetic_prices(n=400, assets=1, seed=1)
        seen_lengths = []

        def spy(p, k=1):
            seen_lengths.append(len(p))
            return W.sma_signal(p, 5)
        W.run(prices, {'k': [1]}, spy, W.folds(prices.index, 200, 100))
        self.assertEqual(seen_lengths, [300, 400])

    def test_empty_inputs(self):
        prices = W.synthetic_prices(n=50, assets=1)
        self.assertEqual(W.run(prices, {'window': [5]}, W.sma_signal, [])['folds'], [])
        with self.assertRaises(ValueError):
            W.run(prices, {'window': []}, W.sma_signal, [])


class FedWatch(unittest.TestCase):
    def test_meeting_month_future(self):
        # December 2026 meeting on the 9th: rate 4.125 before; a full 25 bp cut implies post 3.875,
        # average = (4.125 * 9 + 3.875 * 22) / 31
        avg = (4.125 * 9 + 3.875 * 22) / 31
        out = I.fomc_from_futures(100 - avg, 4.125, date(2026, 12, 9))
        self.assertAlmostEqual(out['p_cut'], 1.0, places=6)
        self.assertEqual((out['p_hike'], out['p_hold']), (0.0, 0.0))
        half = I.fomc_from_futures(100 - (4.125 * 9 + 4.0 * 22) / 31, 4.125, date(2026, 12, 9))
        self.assertAlmostEqual(half['p_cut'], 0.5, places=6)

    def test_late_meeting_uses_next_month(self):
        out = I.fomc_from_futures(95.9, 4.125, date(2026, 10, 28), price_next=96.0)
        self.assertEqual(out['basis'], 'next month future')
        self.assertAlmostEqual(out['p_cut'], 0.5, places=6)  # 4.125 -> 4.0
        self.assertIsNone(I.implied_post_rate(4.0, 4.0, date(2026, 12, 31)))


class Divergence(unittest.TestCase):
    def test_flags_the_cheap_side_after_fees(self):
        d = I.divergence(0.80, 0.60, 0.62)
        self.assertEqual(d['side'], 'yes')
        self.assertAlmostEqual(d['edge'], round(0.80 - 0.62 - kalshi.taker_fee(0.62), 6))
        self.assertTrue(d['flag'])
        self.assertAlmostEqual(d['gap'], -0.19)
        quiet = I.divergence(0.61, 0.60, 0.62)
        self.assertFalse(quiet['flag'])
        self.assertIsNone(quiet['side'])
        self.assertEqual(I.divergence(None, 0.6, 0.62)['reason'], 'no reference probability')
        self.assertEqual(I.divergence(0.5, None, None)['reason'], 'no quote')

    def test_scan_orders_flags_first(self):
        rows = [{'event': 'a', 'venue': 'kalshi', 'bid': 0.49, 'ask': 0.51, 'p_reference': 0.5},
                {'event': 'b', 'venue': 'polymarket', 'bid': 0.20, 'ask': 0.22, 'p_reference': 0.40},
                'junk']
        out = I.scan(rows)
        self.assertEqual([r['event'] for r in out], ['b', 'a'])
        self.assertTrue(out[0]['flag'])

    def test_cross_venue_lock(self):
        locked = I.cross_venue((0.40, 0.42), (0.62, 0.64))  # YES Kalshi 0.42 + NO Polymarket 0.38 = 0.80
        self.assertEqual(locked['legs'], 'yes kalshi / no polymarket')
        self.assertAlmostEqual(locked['locked'], round(1 - 0.42 - 0.38 - kalshi.taker_fee(0.42), 6))
        self.assertIsNone(I.cross_venue((0.49, 0.51), (0.49, 0.51))['locked'])


class Sizing(unittest.TestCase):
    def rets(self, mu, sd, n=1500, seed=0):
        return list(np.random.default_rng(seed).normal(mu, sd, n))

    def test_kelly_beats_cash_or_is_zero(self):
        good = S.kelly(self.rets(0.0015, 0.01), tbill=0.04)
        self.assertGreater(good['fraction'], 0)
        self.assertAlmostEqual(good['fraction'], good['full_kelly'] * 0.25)
        cash_like = S.kelly(self.rets(0.00012, 0.001), tbill=0.04)  # about 3% a year: below the bill
        self.assertEqual(cash_like['fraction'], 0.0)
        self.assertIn('T-bills', cash_like['reason'])
        self.assertEqual(S.kelly([0.01] * 5)['fraction'], 0.0)
        self.assertEqual(S.kelly([0.01] * 30)['reason'], 'zero variance')
        thin = S.kelly(self.rets(0.0008, 0.01, n=750), tbill=0.04)  # 12% a year, but its lower bound misses the bill
        self.assertEqual(thin['fraction'], 0.0)

    def test_binary_kelly(self):
        self.assertAlmostEqual(S.binary_kelly(0.7, 0.5, 0.0, 1.0), 0.4)
        self.assertEqual(S.binary_kelly(0.5, 0.5, 0.01), 0.0)
        self.assertEqual(S.binary_kelly(1.2, 0.5), 0.0)

    def test_vol_target_and_breaker(self):
        r = self.rets(0, 0.02)  # about 32% a year
        self.assertAlmostEqual(S.vol_target(r, 0.10), 0.10 / S.realized_vol(r), places=9)
        self.assertEqual(S.vol_target(self.rets(0, 0.001), 0.10), 1.0)  # capped
        self.assertEqual(S.vol_target([], 0.1), 0.0)
        self.assertEqual((S.breaker(0.05), S.breaker(0.25), S.breaker(float('nan')), S.breaker(-0.1)), (1.0, 0.0, 0.0, 0.0))
        self.assertAlmostEqual(S.breaker(0.15), 0.5)

    def test_size_takes_the_smaller_and_breaks(self):
        r = self.rets(0.0015, 0.01)
        out = S.size(r, tbill=0.04, target_vol=0.10)
        self.assertLessEqual(out['fraction'], min(out['kelly']['fraction'], out['vol_target']) + 1e-12)
        broken = S.size(r, tbill=0.04, nav_drawdown=0.15)
        self.assertAlmostEqual(broken['fraction'], min(out['kelly']['fraction'], out['vol_target']) * 0.5, places=5)
        self.assertEqual(broken['binding'], 'breaker')
        self.assertEqual(S.size(r, tbill=0.04, nav_drawdown=0.3)['fraction'], 0.0)


if __name__ == '__main__':
    unittest.main()

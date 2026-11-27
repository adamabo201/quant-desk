"""Cross-venue studies: cost table, funding buckets, no-lookahead of signals and fills, the gate."""
import json
import math
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from lab.research import registry
from lab.research.studies import funding_carry as fc
from lab.research.studies import funding_spread as fs
from lab.research.studies import xvenue_common as xc
from lab.research.studies import xvenue_data as xd


def _days(n, start='2024-01-01'):
    return pd.date_range(start, periods=n, freq='D')


class CostsAndGate(unittest.TestCase):
    def test_taker_table_matches_venue_fee_models(self):
        xc.check_taker_table()  # raises if the study's fees drift from lab.venues.ccxt_venue

    def test_fill_cost_is_stressed_fee_plus_half_spread(self):
        self.assertAlmostEqual(xc.fill_cost('binance', 'perp', 'BTC'), 2 * (5.0 + 0.5) / 1e4)
        self.assertAlmostEqual(xc.fill_cost('bybit', 'spot', 'SOL'), 2 * (10.0 + 1.0) / 1e4)

    def test_gate_uses_the_unchanged_registry_bar(self):
        self.assertEqual(registry.DEFAULT_PROMOTION['min_dsr'], 0.90)
        self.assertEqual(registry.DEFAULT_PROMOTION['min_holdout_sharpe'], 0.40)
        good = {'sharpe': 1.0, 't_stat': 2.0, 'max_dd': -0.1, 'days': 300, 'alpha_t': 2.0, 'beta': 0.0}
        self.assertEqual(xc.gate(0.95, 10, good)[0], 'edge')
        self.assertEqual(xc.gate(0.89, 10, good)[0], 'no edge')
        self.assertEqual(xc.gate(0.95, 10, {**good, 'days': 249})[0], 'no edge')
        self.assertEqual(xc.gate(0.95, 10, {**good, 'alpha_t': 0.9})[0], 'no edge')
        self.assertEqual(xc.gate(0.95, 10, good, looks=2)[0], 'no edge')

    def test_study_passes_never_reach_the_alpaca_trader(self):
        from lab.trading import live
        names = {e.name for e in live.passing()}
        for name in ('perp-funding-carry', 'cross-venue-funding-spread', 'cross-venue-dislocation', 'kalshi-crypto-vol-fair'):
            exp = registry.Experiment.load(name)
            self.assertFalse(exp.live)
            self.assertNotEqual(exp.kind, 'backtest')
            self.assertNotIn(name, names)

    def test_one_look_guard(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'x.json'
            self.assertIsNone(xc.guard_one_look(p, 'x', False))
            p.write_text(json.dumps({'holdout': {'selected': {}}, 'run_at': 'then'}))
            with self.assertRaises(SystemExit):
                xc.guard_one_look(p, 'x', False)
            self.assertIsNotNone(xc.guard_one_look(p, 'x', True))


class FundingBuckets(unittest.TestCase):
    def test_print_at_midnight_belongs_to_previous_day(self):
        prints = pd.Series([0.001, 0.002, 0.004], index=pd.to_datetime(
            ['2024-01-02 00:00:00.005', '2024-01-02 08:00:00.048', '2024-01-03 00:00:00.000']))
        d = xd.daily_funding(prints)
        self.assertAlmostEqual(d[pd.Timestamp('2024-01-01')], 0.001)
        self.assertAlmostEqual(d[pd.Timestamp('2024-01-02')], 0.006)


class CarryNoLookahead(unittest.TestCase):
    def setUp(self):
        self.days = _days(40)
        rng = np.random.default_rng(1)
        self.f = pd.Series(rng.normal(0.0003, 0.0005, 40), index=self.days)
        px = pd.Series(100 * np.exp(np.cumsum(rng.normal(0, 0.03, 42))), index=_days(42))
        self.spot, self.perp = px, px * (1 + rng.normal(0, 0.0005, 42))
        self.rule = {'rule': 'filter', 'lookback_days': 3, 'enter_apr': 0.0, 'reverse': True}

    def test_signal_uses_only_prior_days(self):
        sig = fc.signal(self.f, 3)
        f2 = self.f.copy()
        f2.iloc[10:] = 99.0  # change day 10 onwards
        sig2 = fc.signal(f2, 3)
        pd.testing.assert_series_equal(sig.iloc[:11], sig2.iloc[:11])  # the signal at day 10 is unchanged

    def test_returns_before_a_change_are_unaffected_by_future_data(self):
        base = fc.simulate_sleeve(self.f, self.spot, self.perp, self.rule, 0.001, 0.001, 0.1, self.days[0])
        f2, s2, p2 = self.f.copy(), self.spot.copy(), self.perp.copy()
        cut = 20
        f2.iloc[cut:] = -0.05
        s2.iloc[cut + 1:] *= 3
        p2.iloc[cut + 1:] *= 0.5
        alt = fc.simulate_sleeve(f2, s2, p2, self.rule, 0.001, 0.001, 0.1, self.days[0])
        # day `cut`'s P&L uses prices at cut and cut+1 and funding over (cut, cut+1], so days < cut must match
        pd.testing.assert_frame_equal(base.iloc[:cut], alt.iloc[:cut])

    def test_always_on_hand_computed(self):
        days = _days(3)
        f = pd.Series([0.001, 0.001, 0.001], index=days)
        px = pd.Series(100.0, index=_days(4))
        out = fc.simulate_sleeve(f, px, px, {'rule': 'always'}, 0.002, 0.001, 0.1, days[0], k=1.5)
        n = 1 / 1.5
        self.assertAlmostEqual(out['ret'].iloc[0], n * 0.001 - n * 0.003)
        cap1 = 1 + out['ret'].iloc[0]
        self.assertAlmostEqual(out['ret'].iloc[1], n * 0.001 / cap1)  # q fixed; funding on the same notional
        self.assertTrue((out['pos'] == 1).all())

    def test_reverse_pays_borrow_and_negative_funding_is_earned(self):
        days = _days(10)
        f = pd.Series(-0.002, index=days)  # -73% APR: shorts pay longs
        px = pd.Series(100.0, index=_days(11))
        rule = {'rule': 'filter', 'lookback_days': 2, 'enter_apr': 0.0, 'reverse': True}
        out = fc.simulate_sleeve(f, px, px, rule, 0.0, 0.0, 0.1, days[0], k=1.5)
        self.assertEqual(out['pos'].iloc[0], 0)       # no published funding yet
        self.assertEqual(out['pos'].iloc[1], -1)      # reverse carry once half the window (1 of 2 days) is known
        n = 1 / 1.5
        self.assertAlmostEqual(out['funding'].iloc[1], n * 0.002)
        self.assertAlmostEqual(out['borrow'].iloc[1], n * 0.1 / 365)

    def test_rebalance_after_a_20pct_move_charges_fees_and_transfer(self):
        days = _days(3)
        f = pd.Series(0.0, index=days)
        spot = pd.Series([100.0, 100.0, 125.0, 125.0], index=_days(4))
        out = fc.simulate_sleeve(f, spot, spot, {'rule': 'always'}, 0.001, 0.001, 0.1, days[0], k=1.5, transfer=1e-4)
        self.assertEqual(out['rebalance'].tolist(), [0, 0, 1])
        self.assertGreater(out['cost'].iloc[2], 0)

    def test_decide(self):
        r = {'rule': 'filter', 'lookback_days': 3, 'enter_apr': 0.1, 'reverse': False}
        self.assertEqual(fc.decide(0, 0.05, r, 0.1), 0)
        self.assertEqual(fc.decide(0, 0.15, r, 0.1), 1)
        self.assertEqual(fc.decide(1, 0.01, r, 0.1), 1)      # hold above 0
        self.assertEqual(fc.decide(1, -0.01, r, 0.1), 0)
        self.assertEqual(fc.decide(0, -0.5, r, 0.1), 0)      # no reverse
        self.assertEqual(fc.decide(0, -0.5, {**r, 'reverse': True}, 0.1), -1)
        self.assertEqual(fc.decide(0, float('nan'), r, 0.1), 0)

    def test_trial_count_matches_the_spec(self):
        self.assertEqual(len(fc.configs()), 36)
        self.assertEqual(len(fs.configs()), 8)


class SpreadNoLookahead(unittest.TestCase):
    def _data(self, n=30, seed=2):
        rng = np.random.default_rng(seed)
        days = _days(n)
        f = pd.DataFrame({'a': rng.normal(0.0001, 0.0003, n), 'b': rng.normal(0.0008, 0.0003, n)}, index=days)
        base = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, n + 1)))
        px = pd.DataFrame({'a': base, 'b': base * (1 + rng.normal(0, 0.0003, n + 1))}, index=_days(n + 1))
        return days, f, px

    def test_long_low_short_high_earns_the_difference(self):
        days = _days(6)
        f = pd.DataFrame({'a': 0.0001, 'b': 0.0011}, index=days)
        px = pd.DataFrame({'a': 100.0, 'b': 100.0}, index=_days(7))
        cfg = {'lookback_days': 1, 'threshold_apr': 0.05, 'venue_set': 'cex3'}
        out = fs.simulate_coin(f, px, cfg, {'a': 0.0, 'b': 0.0}, {'a': days[0], 'b': days[0]}, margin=0.5)
        self.assertTrue(pd.isna(out['pair'].iloc[0]))  # no trailing data yet
        self.assertEqual(out['pair'].iloc[1], 'a>b')
        self.assertAlmostEqual(out['funding'].iloc[1], 0.001)  # notional = capital (2 legs x 50% margin)

    def test_returns_before_a_change_are_unaffected_by_future_data(self):
        days, f, px = self._data()
        cfg = {'lookback_days': 3, 'threshold_apr': 0.05, 'venue_set': 'cex3'}
        costs, start = {'a': 0.001, 'b': 0.001}, {'a': days[0], 'b': days[0]}
        base = fs.simulate_coin(f, px, cfg, costs, start)
        f2, px2 = f.copy(), px.copy()
        cut = 15
        f2.iloc[cut:] = [[0.01, -0.01]] * (len(f2) - cut)
        px2.iloc[cut + 1:] *= 2
        alt = fs.simulate_coin(f2, px2, cfg, costs, start)
        pd.testing.assert_frame_equal(base.iloc[:cut], alt.iloc[:cut])

    def test_venue_not_used_before_its_start(self):
        days, f, px = self._data()
        cfg = {'lookback_days': 1, 'threshold_apr': 0.0, 'venue_set': 'cex3'}
        out = fs.simulate_coin(f, px, cfg, {'a': 0.0, 'b': 0.0}, {'a': days[0], 'b': days[10]})
        self.assertTrue(out['pair'].iloc[:11].isna().all())


class Dislocation(unittest.TestCase):
    def _series(self, a_vals, b_vals):
        idx = pd.date_range('2026-06-01', periods=len(a_vals), freq='min')
        la, lb = pd.Series(np.log(a_vals), index=idx), pd.Series(np.log(b_vals), index=idx)
        return la, lb, (la - lb)  # gap already de-meaned (normal = 0)

    def test_gap_normal_uses_only_earlier_minutes(self):
        from lab.research.studies import xvenue_dislocation as xv
        idx = pd.date_range('2026-06-01', periods=3000, freq='min')
        pa = pd.Series(100.0, index=idx)
        pb = pd.Series(100.0, index=idx)
        pa.iloc[2000] = 101.0            # a spike at t=2000 must not move the normal at t=2000
        g = xv.gap_series(pa, pb)
        self.assertAlmostEqual(g.iloc[2000], math.log(1.01), places=9)

    def test_entry_fills_one_minute_later_and_pays_four_fills(self):
        from lab.research.studies import xvenue_dislocation as xv
        a = [100.0] * 5 + [100.5, 100.3, 100.0, 100.0, 100.0, 100.0]  # gap opens at t=5, is 30 bp at the t=6 fill
        b = [100.0] * 11
        la, lb, g = self._series(a, b)
        trades = xv.simulate_pair(g, la, lb, rt=0.002, k=1.0, max_hold=60)
        self.assertEqual(len(trades), 1)
        tr = trades[0]
        self.assertEqual(tr['t'], g.index[5])
        self.assertAlmostEqual(tr['entry_gap_bp'], math.log(100.3 / 100) * 1e4, places=6)  # filled at t+1, not at the signal
        self.assertAlmostEqual(tr['pnl'], math.log(100.3 / 100) - 0.002, places=9)       # sold rich a, converged to 0
        self.assertEqual(tr['side'], 1.0)

    def test_gap_that_closes_before_the_fill_loses_the_costs(self):
        from lab.research.studies import xvenue_dislocation as xv
        a = [100.0] * 5 + [101.0] + [100.0] * 6
        la, lb, g = self._series(a, [100.0] * 12)
        tr = xv.simulate_pair(g, la, lb, rt=0.002, k=1.0, max_hold=60)[0]
        self.assertAlmostEqual(tr['pnl'], -0.002, places=9)

    def test_no_entry_when_the_fill_minute_did_not_print(self):
        from lab.research.studies import xvenue_dislocation as xv
        a = [100.0] * 5 + [101.0, float('nan')] + [100.0] * 5
        la, lb, g = self._series(a, [100.0] * 12)
        self.assertEqual(xv.simulate_pair(g, la, lb, rt=0.002, k=1.0, max_hold=60), [])

    def test_trial_count(self):
        from lab.research.studies import xvenue_dislocation as xv
        self.assertEqual(len(xv.configs()), 12)


class KalshiCryptoVol(unittest.TestCase):
    def test_tape_price_and_sigma_use_only_completed_bars(self):
        from lab.research.studies import kalshi_crypto_vol as kv
        idx = pd.date_range('2026-08-01', periods=600, freq='min')
        closes = pd.Series(100 * np.exp(np.cumsum(np.random.default_rng(3).normal(0, 0.001, 600))), index=idx)
        tape = kv.Tape(closes)
        t = int(idx[300].timestamp())            # bar 300 starts at t and has not ended
        self.assertAlmostEqual(tape.price_at(t), closes.iloc[299])
        s = tape.sigma(t, 12)
        closes2 = closes.copy()
        closes2.iloc[300:] *= 1.5                # a jump after t must not change sigma at t
        self.assertAlmostEqual(kv.Tape(closes2).sigma(t, 12), s)

    def test_quote_is_latest_candle_at_or_before_t(self):
        from lab.research.studies import kalshi_crypto_vol as kv
        c = [{'t': 100, 'bid': 0.1, 'ask': 0.2, 'vol': 1}, {'t': 160, 'bid': 0.3, 'ask': 0.4, 'vol': 2},
             {'t': 220, 'bid': 0.5, 'ask': 0.6, 'vol': 3}]
        self.assertEqual(kv.quote_at(c, 200)[:2], (0.3, 0.4))

    def test_one_trade_per_market_first_horizon_with_stressed_edge(self):
        from lab.research.studies import kalshi_crypto_vol as kv
        rows = []
        for h, p in ((60, 0.50), (30, 0.80), (15, 0.90)):
            rows.append({'ticker': 'X', 'event': 'E', 'date': '2026-08-01', 'series': 'KXBTCD', 'horizon': h, 't': 0, 'coin': 'BTC',
                         'close': 0, 'y': 1.0, 'bid': 0.40, 'ask': 0.45, 'vol60': 5.0, 'half': 'discovery', 'two_sided': True,
                         'mid': 0.425, 'spread': 0.05, **{f'p_{w}': p for w in kv.ALL_WINDOWS}})
        df = kv.add_model(pd.DataFrame(rows))
        t = kv.trades(df, 0.10)
        self.assertEqual(len(t), 1)
        self.assertEqual(t['horizon'].iloc[0], 30)           # 60m edge 0.50-0.46-0.02 < 0.10
        self.assertAlmostEqual(t['price'].iloc[0], 0.46)     # ask + 1c spread stress
        self.assertAlmostEqual(t['pnl'].iloc[0], 1 - 0.46 - 0.02)

    def test_window_choice_ignores_unsettled_snapshots(self):
        from lab.research.studies import kalshi_crypto_vol as kv
        rows = []
        for i in range(40):  # 40 settled 30-minute snapshots where '1h' is perfect and others are bad
            rows.append({'coin': 'BTC', 'horizon': 30, 'two_sided': True, 'close': 1000 + i, 't': 0, 'y': 1.0,
                         **{f'p_{w}': (1.0 if w == '1h' else 0.5) for w in kv.ALL_WINDOWS}})
        rows.append({'coin': 'BTC', 'horizon': 60, 'two_sided': True, 'close': 99999, 't': 1000 + 39 + 300, 'y': 1.0,
                     **{f'p_{w}': 0.5 for w in kv.ALL_WINDOWS}})
        rows.append({'coin': 'BTC', 'horizon': 60, 'two_sided': True, 'close': 99999, 't': 1000 + 20 + 300, 'y': 1.0,
                     **{f'p_{w}': 0.5 for w in kv.ALL_WINDOWS}})
        ch = kv.choose_windows(pd.DataFrame(rows))
        self.assertEqual(ch.iloc[-2], '1h')                  # 40 settled snapshots before the decision
        self.assertEqual(ch.iloc[-1], kv.DEFAULT_WINDOW)     # only 21 settled yet: default


if __name__ == '__main__':
    unittest.main()

import itertools
import unittest

import numpy as np
import pandas as pd

from lab.research import registry
from lab.strategies.library import EXECUTION, STRATEGIES
from lab.strategies.lowvol import ex_ante_beta, low_risk, realized_vol, side_weights

WINDOW = 60


def panel(betas, n=400, noise=None, seed=3, market='SPY'):
    """Synthetic closes: asset returns are beta * market return (+ optional idiosyncratic noise per asset)."""
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range('2010-01-04', periods=n)
    m = rng.normal(0.0003, 0.01, n)
    rets = {market: m}
    for name, beta in betas.items():
        eps = rng.normal(0, (noise or {}).get(name, 0.0), n)
        rets[name] = beta * m + eps
    close = pd.DataFrame({k: 100 * np.cumprod(1 + v) for k, v in rets.items()}, index=idx)
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


BETAS = {'A': 0.5, 'B': 0.8, 'C': 1.0, 'D': 1.2, 'E': 1.5}
GRID = [dict(zip(('measure', 'weighting', 'mode'), combo))
        for combo in itertools.product(('beta', 'vol'), ('rank', 'tercile'), ('long', 'bab'))]


class ExAnteBeta(unittest.TestCase):
    def test_noise_free_beta_is_the_true_beta_shrunk_toward_one(self):
        p = panel(BETAS)
        beta = ex_ante_beta(p['close'], 'SPY', WINDOW, shrink=0.6)
        self.assertEqual(list(beta.columns), list(BETAS))  # the market is not scored
        self.assertTrue(beta.iloc[:WINDOW].isna().all().all())  # needs `window` returns (row 0 has none)
        for name, true in BETAS.items():
            np.testing.assert_allclose(beta[name].iloc[WINDOW:], 0.6 * true + 0.4, atol=1e-9)
        unshrunk = ex_ante_beta(p['close'], 'SPY', WINDOW, shrink=1.0)
        np.testing.assert_allclose(unshrunk['E'].iloc[WINDOW:], 1.5, atol=1e-9)

    def test_volatility_is_the_rolling_std_of_daily_returns(self):
        p = panel(BETAS)
        vol = realized_vol(p['close'], WINDOW)
        expected = p['close']['C'].pct_change().iloc[1:WINDOW + 1].std()
        self.assertAlmostEqual(vol['C'].iloc[WINDOW], expected)


class SideWeights(unittest.TestCase):
    def test_rank_weights_follow_frazzini_pedersen_eq16(self):
        score = pd.DataFrame([[0.5, 0.8, 1.0, 1.2, 1.5]], columns=list('ABCDE'))
        low, high = side_weights(score, 'rank')
        # ranks 1..5, mean 3: low side (2, 1, 0, 0, 0) / 3, high side (0, 0, 0, 1, 2) / 3
        np.testing.assert_allclose(low.iloc[0], [2 / 3, 1 / 3, 0, 0, 0])
        np.testing.assert_allclose(high.iloc[0], [0, 0, 0, 1 / 3, 2 / 3])

    def test_tercile_holds_floor_n_over_three_per_side_equally(self):
        score = pd.DataFrame([[6.0, 1.0, 5.0, 2.0, 4.0, 3.0, np.nan]], columns=list('ABCDEFG'))
        low, high = side_weights(score, 'tercile')
        self.assertEqual(low.iloc[0].to_dict(), {'A': 0, 'B': 0.5, 'C': 0, 'D': 0.5, 'E': 0, 'F': 0, 'G': 0})
        self.assertEqual(high.iloc[0].to_dict(), {'A': 0.5, 'B': 0, 'C': 0.5, 'D': 0, 'E': 0, 'F': 0, 'G': 0})

    def test_fewer_than_three_scored_assets_hold_nothing(self):
        score = pd.DataFrame([[1.0, 2.0, np.nan]], columns=list('ABC'))
        for weighting in ('rank', 'tercile'):
            low, high = side_weights(score, weighting)
            self.assertEqual(low.abs().sum().sum() + high.abs().sum().sum(), 0, weighting)

    def test_unknown_weighting_is_refused(self):
        with self.assertRaises(ValueError):
            side_weights(pd.DataFrame([[1.0, 2.0, 3.0]]), 'cap')


class LowRisk(unittest.TestCase):
    def test_registered_with_next_open_execution(self):
        self.assertIs(STRATEGIES['low_risk'], low_risk)
        self.assertEqual(EXECUTION['low_risk'], 'next_open')

    def test_long_mode_holds_the_low_beta_side(self):
        w = low_risk(panel(BETAS), measure='beta', weighting='rank', mode='long', window=WINDOW, rebalance=1)
        np.testing.assert_allclose(w.iloc[-1].to_numpy(), [2 / 3, 1 / 3, 0, 0, 0], atol=1e-12)
        self.assertNotIn('SPY', w.columns)  # the market is a signal, never traded

    def test_bab_is_beta_neutral_ex_ante_gross_one_and_net_long(self):
        p = panel(BETAS)
        w = low_risk(p, measure='beta', weighting='rank', mode='bab', window=WINDOW, rebalance=1)
        shrunk = {k: 0.6 * b + 0.4 for k, b in BETAS.items()}  # 0.70, 0.88, 1.00, 1.12, 1.30
        beta_low = 2 / 3 * shrunk['A'] + 1 / 3 * shrunk['B']    # 0.76
        beta_high = 1 / 3 * shrunk['D'] + 2 / 3 * shrunk['E']   # 1.24
        scale = 1 / beta_low + 1 / beta_high
        expected = [2 / 3 / beta_low / scale, 1 / 3 / beta_low / scale, 0,
                    -1 / 3 / beta_high / scale, -2 / 3 / beta_high / scale]
        last = w.iloc[-1]
        np.testing.assert_allclose(last.to_numpy(), expected, atol=1e-9)
        self.assertAlmostEqual(last.abs().sum(), 1.0)
        self.assertAlmostEqual(sum(last[k] * shrunk[k] for k in BETAS), 0.0)
        self.assertGreater(last.sum(), 0)  # beta-neutral, so net long in dollars
        live = w.iloc[WINDOW:]
        np.testing.assert_allclose(live.abs().sum(axis=1), 1.0)

    def test_vol_measure_ranks_by_volatility_not_beta(self):
        # Q has no market beta but by far the highest volatility (3% a day of its own noise; E has 1.5%).
        betas = {'Q': 0.0, 'B': 0.8, 'C': 1.0, 'D': 1.2, 'E': 1.5}
        p = panel(betas, noise={'Q': 0.03, 'B': 0.001, 'C': 0.001, 'D': 0.001, 'E': 0.001})
        kw = dict(window=250, rebalance=1)  # the estimated beta of Q has a standard error of about 0.2
        by_beta = low_risk(p, measure='beta', weighting='tercile', mode='long', **kw)
        by_vol = low_risk(p, measure='vol', weighting='tercile', mode='long', **kw)
        self.assertEqual(by_beta.iloc[-1]['Q'], 1.0)  # floor(5 / 3) = 1 per side
        self.assertEqual(by_vol.iloc[-1]['Q'], 0.0)
        self.assertEqual(by_vol.iloc[-1]['B'], 1.0)
        short = low_risk(p, measure='vol', weighting='tercile', mode='bab', **kw)
        self.assertLess(short.iloc[-1]['Q'], 0)  # the high-vol side is shorted even with a low beta

    def test_rebalances_only_every_rebalance_rows(self):
        betas = {'A': 0.5, 'B': 0.8, 'C': 1.0, 'D': 1.2}
        p = panel(betas, noise={k: 0.01 for k in betas})  # noisy: rankings move over time
        w = low_risk(p, measure='beta', weighting='rank', mode='bab', window=WINDOW, rebalance=21)
        changed = np.flatnonzero(w.diff().abs().sum(axis=1).to_numpy() > 0)
        self.assertTrue(len(changed) > 3)
        self.assertTrue(all(i % 21 == 0 for i in changed), changed)

    def test_nothing_before_warmup_and_a_late_listing_waits_for_its_window(self):
        betas = {'A': 0.5, 'B': 0.8, 'C': 1.0, 'D': 1.2, 'L': 0.2}
        p = panel(betas)
        listed = 150
        p = {k: v.copy() for k, v in p.items()}
        for frame in p.values():
            frame.iloc[:listed, frame.columns.get_loc('L')] = np.nan
        for kw in GRID:
            w = low_risk(p, window=WINDOW, rebalance=1, **kw)
            self.assertTrue((w.iloc[:WINDOW] == 0).all().all(), kw)
            self.assertTrue((w['L'].iloc[:listed + WINDOW] == 0).all(), kw)
        w = low_risk(p, measure='beta', weighting='tercile', mode='long', window=WINDOW, rebalance=1)
        self.assertEqual(w['L'].iloc[-1], 1.0)  # lowest beta once it has a full window

    def test_needs_the_market_and_valid_choices(self):
        p = panel(BETAS)
        with self.assertRaises(ValueError):
            low_risk(p, market='QQQ')
        with self.assertRaises(ValueError):
            low_risk(p, measure='idio')
        with self.assertRaises(ValueError):
            low_risk(p, mode='short')


class NoLookAhead(unittest.TestCase):
    def test_weights_at_t_use_only_data_up_to_t(self):
        betas = {'A': 0.5, 'B': 0.8, 'C': 1.0, 'D': 1.2, 'E': 1.5, 'F': 0.9}
        p = panel(betas, n=500, noise={k: 0.008 for k in betas})
        for kw in GRID:
            full = low_risk(p, window=WINDOW, rebalance=21, **kw)
            for cut in (150, 233, 400):
                part = low_risk({k: v.iloc[:cut] for k, v in p.items()}, window=WINDOW, rebalance=21, **kw)
                pd.testing.assert_frame_equal(full.iloc[:cut], part, obj=f'{kw} cut {cut}')
            # Rewriting the future (a crash in every asset after row 300) leaves earlier targets unchanged.
            shocked = {k: v.copy() for k, v in p.items()}
            for frame in shocked.values():
                frame.iloc[300:] = frame.iloc[300:] * np.linspace(1, 0.3, len(frame) - 300)[:, None]
            pd.testing.assert_frame_equal(low_risk(shocked, window=WINDOW, rebalance=21, **kw).iloc[:301],
                                          full.iloc[:301], obj=f'{kw} shocked future')


class PreRegistration(unittest.TestCase):
    def test_experiment_matches_the_pre_registered_grid_and_runs(self):
        exp = registry.Experiment.load('lowvol-sectors')
        self.assertEqual(exp.strategy, 'low_risk')
        self.assertFalse(exp.live)  # a result only makes it eligible; allocation is a separate decision
        self.assertEqual(exp.signal_symbols, ['SPY'])
        self.assertNotIn('SPY', exp.universe)
        configs = exp.configs()
        self.assertEqual(len(configs), 8)
        self.assertEqual(sorted((c['measure'], c['weighting'], c['mode']) for c in configs),
                         sorted((c['measure'], c['weighting'], c['mode']) for c in GRID))
        self.assertTrue(all(c['window'] == 252 and c['rebalance'] == 21 and c['market'] == 'SPY' for c in configs))
        self.assertEqual(float(exp.borrow_rates().max()), registry.BORROW['etf'])

        betas = dict(zip(exp.universe, np.linspace(0.5, 1.4, len(exp.universe))))
        p = panel(betas, n=700, noise={k: 0.005 for k in betas})
        for config in configs:
            daily = registry.simulate(exp, p, config, exp.stress_cost_bps).daily
            self.assertLessEqual(daily['exposure'].max(), 1 + 1e-9, config)
            if config['mode'] == 'long':
                self.assertEqual(daily['short'].max(), 0, config)
                self.assertEqual(daily['borrow'].sum(), 0, config)
            else:
                self.assertGreater(daily['short'].max(), 0, config)
                self.assertGreater(daily['borrow'].sum(), 0, config)  # shorts pay the stressed ETF borrow
            self.assertGreater(daily['cost'].sum(), 0, config)


if __name__ == '__main__':
    unittest.main()

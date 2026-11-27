"""spy-vol-regime (#2454): the component scores on toy inputs, the weight map, bounds and no look-ahead."""
import unittest

import numpy as np
import pandas as pd

from lab.quant import realized
from lab.research import registry
from lab.strategies.library import EXECUTION, STRATEGIES
from lab.strategies.volregime import scores, weight, yz_variance

SIGNALS = ('cboe:VIX', 'cboe:VIX9D', 'cboe:VIX3M', 'cboe:SKEW')


def toy(n=400, vix=30.0, vix9d=27.0, vix3m=33.0, skew=None, seed=3):
    """A random SPY with real open/high/low/close and constant (or given) CBOE series, on business days."""
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range('2012-01-02', periods=n)
    close = 100 * np.exp(np.cumsum(rng.normal(0.0003, 0.01, n)))
    opn = close * np.exp(rng.normal(0, 0.003, n))
    high = np.maximum(opn, close) * (1 + rng.uniform(0, 0.005, n))
    low = np.minimum(opn, close) * (1 - rng.uniform(0, 0.005, n))
    skew = np.full(n, 120.0) if skew is None else skew
    sig = {'cboe:VIX': np.broadcast_to(vix, n), 'cboe:VIX9D': np.broadcast_to(vix9d, n),
           'cboe:VIX3M': np.broadcast_to(vix3m, n), 'cboe:SKEW': skew}
    out = {}
    for field, spy in (('open', opn), ('high', high), ('low', low), ('close', close)):
        out[field] = pd.DataFrame({'SPY': spy, **{k: np.asarray(v, dtype=float) for k, v in sig.items()}}, index=idx)
    out['volume'] = out['close'] * 0 + 1
    return out


class Scores(unittest.TestCase):
    def test_contango_positive_premium_and_quiet_skew_is_fully_risk_on(self):
        # VIX 30 -> implied variance 0.09; SPY's Yang-Zhang variance stays between about 0.02 and 0.06.
        p = toy(skew=120 - 0.01 * np.arange(400))  # falling SKEW: always at its trailing low
        s = scores(p).iloc[260:]
        self.assertTrue((s == 1).all().all())
        for floor in (0.0, 0.5):
            w = STRATEGIES['vol_regime'](p, components='all', floor=floor)['SPY']
            self.assertTrue((w.iloc[260:] == 1).all())

    def test_inversion_negative_premium_and_extreme_skew_go_to_the_floor(self):
        # VIX 12 (variance 0.0144) under every realized value (>= 0.019); VIX9D above VIX above VIX3M; SKEW at a new high daily.
        p = toy(vix=12.0, vix9d=14.0, vix3m=11.0, skew=120 + 0.01 * np.arange(400))
        s = scores(p).iloc[260:]
        self.assertTrue((s == 0).all().all())
        self.assertTrue((STRATEGIES['vol_regime'](p, floor=0.0)['SPY'].iloc[260:] == 0).all())
        self.assertTrue((STRATEGIES['vol_regime'](p, floor=0.5)['SPY'].iloc[260:] == 0.5).all())

    def test_each_slope_counts_half_of_the_term_score(self):
        s = scores(toy(vix=20.0, vix9d=21.0, vix3m=22.0)).iloc[30:]  # short end inverted, 1-3 month in contango
        self.assertTrue((s['term'] == 0.5).all())
        s = scores(toy(vix=20.0, vix9d=19.0, vix3m=20.0)).iloc[30:]  # VIX = VIX3M counts as inverted (not < 1)
        self.assertTrue((s['term'] == 0.5).all())

    def test_vrp_uses_yang_zhang_realized_variance(self):
        p = toy()
        ohlc = pd.DataFrame({f: p[f]['SPY'] for f in ('open', 'high', 'low', 'close')})
        expected = realized.rolling_vol(ohlc, 21, 'yang_zhang') ** 2
        np.testing.assert_allclose(yz_variance(p, 'SPY', 21).dropna(), expected.dropna(), rtol=1e-12)
        self.assertEqual(yz_variance(p, 'SPY', 21).first_valid_index(), p['close'].index[21])
        # The premium flips sign where the VIX crosses the realized vol.
        rv = float(np.sqrt(expected.dropna().mean())) * 100
        self.assertTrue((scores(toy(vix=rv * 1.5))['vrp'].iloc[60:] == 1).all())
        self.assertTrue((scores(toy(vix=rv * 0.5))['vrp'].iloc[60:] == 0).all())


class Weight(unittest.TestCase):
    def test_known_weights(self):
        s = pd.DataFrame({'term': [1.0, 0.5, 0.0, np.nan], 'vrp': [1.0, 1.0, 1.0, 1.0], 'skew': [0.0, 1.0, 0.0, 1.0]})
        np.testing.assert_allclose(weight(s, 'all', 0.0), [2 / 3, 2.5 / 3, 1 / 3, 0.0])
        np.testing.assert_allclose(weight(s, 'term_vrp', 0.0), [1.0, 0.75, 0.5, 0.0])
        np.testing.assert_allclose(weight(s, 'all', 0.5), [0.5 + 0.5 * 2 / 3, 0.5 + 0.5 * 2.5 / 3, 0.5 + 0.5 / 3, 0.0])
        with self.assertRaises(ValueError):
            weight(s, 'skew_only')
        with self.assertRaises(ValueError):
            weight(s, 'all', 1.5)

    def test_skew_is_ignored_by_term_vrp(self):
        p = toy(skew=120 + 0.01 * np.arange(400))  # SKEW always extreme
        self.assertTrue((STRATEGIES['vol_regime'](p, components='term_vrp')['SPY'].iloc[260:] == 1).all())
        self.assertTrue((STRATEGIES['vol_regime'](p, components='all')['SPY'].iloc[260:] == 2 / 3).all())

    def test_missing_input_means_no_position(self):
        p = toy()
        for f in ('open', 'high', 'low', 'close'):
            p[f].loc[p[f].index[:300], 'cboe:VIX9D'] = np.nan  # VIX9D starts later than the rest
        w = STRATEGIES['vol_regime'](p, components='term_vrp', smooth=5)['SPY']
        self.assertTrue((w.iloc[:304] == 0).all())
        self.assertTrue((w.iloc[304:] == 1).all())


class Strategy(unittest.TestCase):
    EXP = registry.Experiment.load('spy-vol-regime')

    def _random(self, seed=11, n=700):
        rng = np.random.default_rng(seed)
        p = toy(n=n, seed=seed)
        vix = 18 + 6 * np.sin(np.arange(n) / 30) + rng.normal(0, 1, n)
        for f in ('open', 'high', 'low', 'close'):
            p[f]['cboe:VIX'] = vix
            p[f]['cboe:VIX9D'] = vix * (1 + rng.normal(-0.03, 0.05, n))
            p[f]['cboe:VIX3M'] = vix * (1 + rng.normal(0.05, 0.05, n))
            p[f]['cboe:SKEW'] = 125 + np.cumsum(rng.normal(0, 1, n))
        return p

    def test_toml_is_the_pre_registered_grid(self):
        self.assertEqual(len(self.EXP.configs()), 8)
        self.assertEqual(self.EXP.signal_symbols, list(SIGNALS))
        self.assertEqual(len(self.EXP.trial_family), 6)
        self.assertFalse(self.EXP.live)
        self.assertEqual(EXECUTION['vol_regime'], 'next_open')

    def test_weights_in_bounds_for_every_config(self):
        p = self._random()
        for config in self.EXP.configs():
            w = STRATEGIES['vol_regime'](p, **config)
            self.assertEqual(list(w.columns), ['SPY'], config)
            self.assertFalse(w.isna().any().any(), config)
            ready = w['SPY'].iloc[260:]
            self.assertGreaterEqual(ready.min(), config['floor'] - 1e-12, config)
            self.assertLessEqual(ready.max(), 1 + 1e-12, config)
            self.assertGreater(ready.nunique(), 1, config)  # the random inputs move the weight

    def test_no_look_ahead(self):
        """Changing every input after day k leaves every weight up to and including day k unchanged."""
        p = self._random()
        k = 450
        later = {f: v.copy() for f, v in p.items()}
        rng = np.random.default_rng(99)
        for f in ('open', 'high', 'low', 'close'):
            later[f].iloc[k + 1:] *= rng.uniform(0.5, 1.5, later[f].iloc[k + 1:].shape)
        later['high'] = np.maximum(later['high'], np.maximum(later['open'], later['close']))
        later['low'] = np.minimum(later['low'], np.minimum(later['open'], later['close']))
        for config in self.EXP.configs():
            a = STRATEGIES['vol_regime'](p, **config)['SPY']
            b = STRATEGIES['vol_regime'](later, **config)['SPY']
            pd.testing.assert_series_equal(a.iloc[:k + 1], b.iloc[:k + 1], check_names=False)
            self.assertFalse(a.iloc[k + 1:].equals(b.iloc[k + 1:]), config)


if __name__ == '__main__':
    unittest.main()

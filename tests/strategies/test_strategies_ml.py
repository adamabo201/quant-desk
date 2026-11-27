"""Walk-forward ML strategies (lab/research/ml.py, lab/strategies/ml.py): no look-ahead, long-only top bucket, de-risk only.

The look-ahead tests run each strategy on a panel cut at a date and on the full panel: every weight up to the cut
must be identical, so no row ever used a later close (feature, label or refit). scikit-learn is research-only
(requirements-research.txt); the gbrt tests skip without it, the rest use the numpy linear model."""
import importlib.util
import unittest

import numpy as np
import pandas as pd

from lab.research import ml
from lab.strategies.library import EXECUTION, STRATEGIES
from lab.strategies.ml import LogVariance, forecast_vol_managed, ml_rank, portfolio_variance, stock_features

HAS_SKLEARN = importlib.util.find_spec('sklearn') is not None


def stocks(n_names=30, n_days=1600, seed=7):
    """Closes with a planted 1-month continuation, so a model has something to learn; highs, volumes positive."""
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range('2000-01-03', periods=n_days)
    drift = rng.normal(0, 0.0008, (n_days, n_names))
    rets = rng.normal(0.0003, 0.015, (n_days, n_names))
    for t in range(21, n_days):
        rets[t] += 0.05 * rets[t - 21:t].mean(axis=0) + drift[t]
    close = pd.DataFrame(100 * np.cumprod(1 + rets, axis=0), index=idx, columns=[f'S{i:02d}' for i in range(n_names)])
    volume = pd.DataFrame(rng.uniform(1e5, 1e6, close.shape), index=idx, columns=close.columns)
    return {'open': close, 'high': close * 1.01, 'low': close * 0.99, 'close': close, 'volume': volume}


def etfs(n_days=1800, seed=11):
    """Six assets with volatility clustering (GARCH-like) and a VIX-like column."""
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range('2000-01-03', periods=n_days)
    sig = np.full(6, 0.01)
    rets = np.zeros((n_days, 6))
    for t in range(n_days):
        rets[t] = rng.normal(0.0004, sig)
        sig = np.sqrt(1e-6 + 0.9 * sig ** 2 + 0.08 * rets[t] ** 2)
    close = pd.DataFrame(100 * np.cumprod(1 + rets, axis=0), index=idx, columns=list('ABCDEF'))
    close['^VIX'] = 15 + 1000 * pd.Series(np.abs(rets).mean(axis=1), index=idx).rolling(5, min_periods=1).mean()
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def cut(p, end):
    return {k: v.loc[:end] for k, v in p.items()}


RANK = dict(model='linear', refit_months=6, train_months=36, min_train_months=12, min_history=252)
VOL = dict(base='sma_trend', window=150, band=0.02, rebalance=21, forecaster='har', target_vol=0.08, refit=126,
           min_train=300)


class XsRank(unittest.TestCase):
    def test_ranks_span_minus_half_to_half_and_keep_gaps(self):
        frame = pd.DataFrame([[3.0, 1.0, np.nan, 2.0], [np.nan, np.nan, 5.0, np.nan]])
        out = ml.xs_rank(frame)
        np.testing.assert_allclose(out.iloc[0].dropna(), [0.5, -0.5, 0.0])
        self.assertTrue(np.isnan(out.iloc[0, 2]))
        self.assertTrue(out.iloc[1].isna().all())  # one name cannot be ranked


class WalkForward(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(0)
        idx = pd.RangeIndex(300)
        self.x = {'a': pd.DataFrame(rng.normal(size=(300, 4)), index=idx)}
        self.y = 2 * self.x['a'] + pd.DataFrame(rng.normal(0, 0.1, (300, 4)), index=idx)
        self.decide = ml.every(300, 10)

    def predict(self, x=None, y=None, **kw):
        args = dict(horizon=10, refit_every=50, min_train=5, make_model=ml.LinearModel)
        return ml.walk_forward(x or self.x, self.y if y is None else y, self.decide, self.decide, **{**args, **kw})

    def test_learns_and_predicts_only_decision_rows(self):
        pred = self.predict()
        self.assertTrue(pred.iloc[~self.decide].isna().all().all())
        live = pred.dropna(how='all')
        np.testing.assert_allclose(live, 2 * self.x['a'].loc[live.index], atol=0.1)

    def test_labels_inside_the_horizon_are_purged(self):
        """A label that ends after the decision (row j > i - horizon) never reaches the model fitted at row i."""
        base = self.predict(refit_every=1)
        for i in np.flatnonzero(self.decide)[3:]:
            y = self.y.copy()
            y.iloc[i - 9:] = 1e6  # labels of rows i-9.. end after row i's close
            np.testing.assert_array_equal(self.predict(y=y, refit_every=1).iloc[:i + 1], base.iloc[:i + 1])

    def test_too_few_dates_leave_rows_unpredicted(self):
        pred = self.predict(min_train=10_000)
        self.assertTrue(pred.isna().all().all())

    def test_rolling_window_drops_old_rows(self):
        seen = []

        class Spy(ml.LinearModel):
            def fit(self, x, y):
                seen.append(len(x))
                return super().fit(x, y)
        self.predict(make_model=Spy, train_rows=60)
        self.assertLessEqual(max(seen), 6 * 4)  # at most 6 decision rows of 4 names inside 60 rows


class MlRank(unittest.TestCase):
    def test_registered_next_open(self):
        self.assertIs(STRATEGIES['ml_rank'], ml_rank)
        self.assertEqual(EXECUTION['ml_rank'], 'next_open')

    def test_features_use_only_past_closes(self):
        p = stocks(n_days=600)
        full = stock_features(p)
        part = stock_features(cut(p, p['close'].index[400]))
        for name in full:
            pd.testing.assert_frame_equal(full[name].iloc[:401], part[name])

    def test_long_only_top_quintile_equal_weight_monthly(self):
        p = stocks()
        w = ml_rank(p, **RANK)
        invested = w[w.sum(axis=1) > 0]
        self.assertGreater(len(invested), 200)
        np.testing.assert_allclose(invested.sum(axis=1), 1.0)
        self.assertTrue((w >= 0).all().all())
        self.assertTrue((invested.gt(0).sum(axis=1) == 6).all())  # floor(30 * 0.2)
        changes = w.diff().abs().sum(axis=1).to_numpy() > 1e-12
        self.assertTrue((np.flatnonzero(changes) % 21 == 0).all())  # trades only on decision rows

    def test_no_look_ahead(self):
        p = stocks()
        end = p['close'].index[1300]
        full, part = ml_rank(p, **RANK), ml_rank(cut(p, end), **RANK)
        pd.testing.assert_frame_equal(full.loc[:end], part)

    @unittest.skipUnless(HAS_SKLEARN, 'scikit-learn is a research-only dependency (requirements-research.txt)')
    def test_gbrt_is_deterministic_and_has_no_look_ahead(self):
        p = stocks(n_names=20, n_days=1300)
        cfg = {**RANK, 'model': 'gbrt', 'max_depth': 2, 'max_iter': 30, 'min_samples_leaf': 20}
        end = p['close'].index[1100]
        full = ml_rank(p, **cfg)
        pd.testing.assert_frame_equal(full, ml_rank(p, **cfg))
        pd.testing.assert_frame_equal(full.loc[:end], ml_rank(cut(p, end), **cfg))
        self.assertGreater(full.sum(axis=1).gt(0).sum(), 100)


class ForecastVolManaged(unittest.TestCase):
    def test_registered_next_open(self):
        self.assertIs(STRATEGIES['forecast_vol_managed'], forecast_vol_managed)
        self.assertEqual(EXECUTION['forecast_vol_managed'], 'next_open')

    def test_only_de_risks_and_never_holds_the_vix_column(self):
        p = etfs()
        base = STRATEGIES['sma_trend']({k: v[list('ABCDEF')] for k, v in p.items()}, window=150, band=0.02,
                                       rebalance=21)
        for forecaster in ('trailing', 'har'):
            w = forecast_vol_managed(p, **{**VOL, 'forecaster': forecaster, 'target_vol': 0.04})
            self.assertNotIn('^VIX', w.columns)
            self.assertTrue((w <= base + 1e-12).all().all())
            self.assertTrue((w >= 0).all().all())
            scaled = (w.sum(axis=1) < base.sum(axis=1) - 1e-9).sum()
            self.assertGreater(scaled, 50, forecaster)  # a 4% target binds on a ~5% vol book

    def test_no_forecast_means_no_position(self):
        p = etfs()
        w = forecast_vol_managed(p, **{**VOL, 'min_train': 10_000})
        self.assertEqual(float(w.abs().sum().sum()), 0.0)

    def test_no_look_ahead(self):
        p = etfs()
        end = p['close'].index[1500]
        for forecaster in ('trailing', 'har'):
            cfg = {**VOL, 'forecaster': forecaster}
            pd.testing.assert_frame_equal(forecast_vol_managed(p, **cfg).loc[:end],
                                          forecast_vol_managed(cut(p, end), **cfg))

    @unittest.skipUnless(HAS_SKLEARN, 'scikit-learn is a research-only dependency (requirements-research.txt)')
    def test_gbrt_forecaster_has_no_look_ahead(self):
        p = etfs(n_days=1300)
        cfg = {**VOL, 'forecaster': 'gbrt'}
        end = p['close'].index[1100]
        full = forecast_vol_managed(p, **cfg)
        pd.testing.assert_frame_equal(full.loc[:end], forecast_vol_managed(cut(p, end), **cfg))
        self.assertGreater(full.sum(axis=1).gt(0).sum(), 100)

    def test_log_variance_is_mean_unbiased(self):
        rng = np.random.default_rng(1)
        x = rng.normal(size=(20_000, 1))
        y = np.exp(-9 + 0.5 * x[:, 0] + rng.normal(0, 0.8, len(x)))
        fit = LogVariance(ml.LinearModel).fit(x, y)
        self.assertAlmostEqual(fit.predict(x).mean() / y.mean(), 1.0, delta=0.03)

    def test_portfolio_variance_matches_w_cov_w(self):
        rng = np.random.default_rng(2)
        rets = pd.DataFrame(rng.normal(0, 0.01, (200, 3)), columns=list('ABC'))
        w = pd.DataFrame([[0.5, 0.0, 0.5]] * 200, columns=list('ABC'))
        var = pd.DataFrame([[1e-4, 4e-4, 9e-4]] * 200, columns=list('ABC'))
        rows = np.zeros(200, bool)
        rows[150] = True
        out = portfolio_variance(w, var, rets, rows, corr_window=63)
        rho = rets.iloc[88:151][['A', 'C']].corr().iloc[0, 1]
        expected = 252 * (0.25 * 1e-4 + 0.25 * 9e-4 + 2 * 0.25 * rho * 1e-2 * 3e-2)
        self.assertAlmostEqual(out.iloc[150], expected, places=10)
        self.assertTrue(out.drop(index=150).isna().all())


if __name__ == '__main__':
    unittest.main()

"""Machine-learning strategies, refitted walk-forward (``lab.research.ml``): every model at row t is trained only on labels
known by t's close.

* ``ml_rank``: Gu, Kelly & Xiu (2020, 'Empirical Asset Pricing via Machine Learning', RFS) rank stocks by a model
  of next month's cross-sectional return on documented price and volume characteristics; regression trees capture
  their interactions and nonlinearity. Long-only: the top ``quantile`` equal-weight, rebalanced every
  ``rebalance`` sessions. ``model = 'linear'`` is the linear control on the same features.
* ``forecast_vol_managed``: volatility-managed exposure (Moreira & Muir 2017) where the variance that scales the
  sleeve is a forecast of the next ``horizon`` sessions, not trailing realized variance: HAR-RV (Corsi 2009) or
  gradient-boosted trees on the HAR terms plus implied volatility and the leverage effect (Christensen, Siggaard &
  Veliyev 2023, 'A Machine Learning Approach to Volatility Forecasting', J. Financial Econometrics).
  ``forecaster = 'trailing'`` is the control: the trailing 63-session variance, the incumbent overlay's estimate.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from lab.research import ml
from lab.strategies.library import STRATEGIES, strategy
from lab.strategies.ls import _eligible, quantile_long_short

STOCK_FEATURES = ('mom_12_1', 'rev_1m', 'high_52w', 'vol_3m', 'max_1m', 'dollar_volume', 'illiquidity')


def stock_features(p: dict) -> dict[str, pd.DataFrame]:
    """Characteristics at each close, from closes, highs and volumes up to that close only.

    mom_12_1: return from t-252 to t-21 (Jegadeesh & Titman 1993); rev_1m: last 21 sessions (Jegadeesh 1990);
    high_52w: close / 252-session high (George & Hwang 2004); vol_3m: 63-session daily return std (Ang, Hodrick,
    Xing & Zhang 2006); max_1m: largest daily return in 21 sessions (Bali, Cakici & Whitelaw 2011); dollar_volume:
    63-session mean log dollar volume, the size and liquidity proxy (Brennan, Chordia & Subrahmanyam 1998);
    illiquidity: log 21-session mean |return| per dollar traded (Amihud 2002). A gap-filled day (volume 0) has no
    dollar volume."""
    close, high = p['close'], p.get('high', p['close'])
    volume = p.get('volume', pd.DataFrame(np.nan, index=close.index, columns=close.columns))
    rets = close.pct_change(fill_method=None)
    dollars = (close * volume).where(volume > 0)
    return {
        'mom_12_1': close.shift(21) / close.shift(252) - 1,
        'rev_1m': close / close.shift(21) - 1,
        'high_52w': close / high.rolling(252, min_periods=200).max(),
        'vol_3m': rets.rolling(63, min_periods=50).std(),
        'max_1m': rets.rolling(21, min_periods=15).max(),
        'dollar_volume': np.log(dollars).rolling(63, min_periods=40).mean(),
        'illiquidity': np.log((rets.abs() / dollars).rolling(21, min_periods=15).mean()),
    }


@strategy('ml_rank')
def ml_rank(p, model='gbrt', max_depth=3, quantile=0.2, rebalance=21, horizon=21, refit_months=12,
            train_months=120, min_train_months=36, min_history=252, estimator=None, **gbrt):
    """Gu, Kelly & Xiu (2020): long-only top ``quantile`` of a walk-forward model's predicted cross-sectional rank
    of the next ``horizon``-session return. Features and the label are cross-sectional ranks in [-0.5, 0.5]; a
    model is refitted every ``refit_months`` decisions on the last ``train_months`` monthly cross-sections whose
    label is known (rolling, to keep the survivorship-heavy distant past out), once it has ``min_train_months``.
    ``estimator`` (a factory) replaces ``model`` in tests."""
    close = p['close']
    ok = _eligible(close, min_history)
    features = {k: ml.xs_rank(v.where(ok)) for k, v in stock_features(p).items()}
    label = ml.xs_rank((close.shift(-horizon) / close - 1).where(ok))
    decide = ml.every(len(close), rebalance)
    make = estimator or ml.model(model, **({'max_depth': max_depth, **gbrt} if model == 'gbrt' else {}))
    score = ml.walk_forward(features, label, decide, decide, horizon, refit_months * rebalance, min_train_months,
                            make, train_rows=train_months * rebalance)
    target = quantile_long_short(score.where(ok), quantile, long_only=True)
    return target.where(pd.Series(decide, index=close.index)).ffill().fillna(0.0)


# ---------------------------------------------------------------- forecast-based volatility management

EPS_VAR = 1e-6  # (0.1% a day)^2: floor on a squared daily return before its log


class LogVariance:
    """Fits a regressor to log variance and predicts the variance with the log-normal mean correction
    exp(prediction + residual variance / 2), so every forecaster is on the same (unbiased) scale."""

    def __init__(self, make):
        self.make = make

    def fit(self, x: np.ndarray, y: np.ndarray) -> 'LogVariance':
        log_y = np.log(np.maximum(y, EPS_VAR / 10))
        self.inner = self.make().fit(x, log_y)
        self.half_s2 = 0.5 * float(np.var(log_y - self.inner.predict(x)))
        return self

    def predict(self, x: np.ndarray) -> np.ndarray:
        return np.exp(self.inner.predict(x) + self.half_s2)


def vol_features(close: pd.DataFrame, vix: pd.Series | None) -> dict[str, pd.DataFrame]:
    """Per asset at each close: HAR terms (log mean squared return over 1, 5, 21 and 63 sessions; Corsi 2009),
    log implied volatility (VIX, the same for every asset), the 21-session return and the drawdown from the
    252-session high (the leverage effect, Black 1976). The HAR model uses the first three."""
    r2 = close.pct_change(fill_method=None).pow(2)
    log = lambda frame: np.log(frame.clip(lower=EPS_VAR))  # noqa: E731
    out = {'rv_d': log(r2), 'rv_w': log(r2.rolling(5).mean()), 'rv_m': log(r2.rolling(21).mean()),
           'rv_q': log(r2.rolling(63).mean())}
    vix_frame = (pd.DataFrame({c: vix for c in close.columns}) if vix is not None
                 else pd.DataFrame(np.nan, index=close.index, columns=close.columns))
    out['vix'] = np.log(vix_frame.reindex(close.index))
    out['ret_m'] = close / close.shift(21) - 1
    out['drawdown'] = close / close.rolling(252, min_periods=126).max() - 1
    return out


HAR_TERMS = ('rv_d', 'rv_w', 'rv_m')


def variance_forecast(close: pd.DataFrame, vix: pd.Series | None, forecaster: str, decide: np.ndarray,
                      horizon: int, refit: int, min_train: int, estimator=None) -> pd.DataFrame:
    """Each asset's forecast mean squared daily return over the next ``horizon`` sessions, on the ``decide`` rows.
    'trailing': the last 63 sessions' mean (no model); 'har': OLS on the log HAR terms; 'gbrt': trees on every
    ``vol_features`` term. Models are pooled across assets, expanding window, refitted every ``refit`` rows."""
    feats = vol_features(close, vix)
    if forecaster == 'trailing':
        return np.exp(feats['rv_q']).where(pd.Series(decide, index=close.index), np.nan)
    r2 = close.pct_change(fill_method=None).pow(2)
    label = r2.rolling(horizon).mean().shift(-horizon)
    if forecaster == 'har':
        use, inner = {k: feats[k] for k in HAR_TERMS}, estimator or ml.model('linear')
    elif forecaster == 'gbrt':
        use, inner = feats, estimator or ml.model('gbrt', max_depth=3)
    else:
        raise ValueError(f'unknown forecaster {forecaster!r}')
    sample = np.ones(len(close), bool)
    return ml.walk_forward(use, label, decide, sample, horizon, refit, min_train, lambda: LogVariance(inner),
                           allow_nan=forecaster == 'gbrt')


def portfolio_variance(weights: pd.DataFrame, daily_var: pd.DataFrame, rets: pd.DataFrame, rows: np.ndarray,
                       corr_window: int) -> pd.Series:
    """Annualised forecast variance w' D C D w on ``rows``: D the forecast daily vols, C the trailing
    ``corr_window`` correlation of daily returns (unit diagonal; a pair without enough history counts as 0)."""
    out = pd.Series(np.nan, index=weights.index)
    w_all, v_all, r_all = weights.to_numpy(float), daily_var.to_numpy(float), rets.to_numpy(float)
    for i in np.flatnonzero(rows):
        w = np.nan_to_num(w_all[i])
        if not w.any():
            out.iloc[i] = 0.0
            continue
        held = w != 0
        sd = np.sqrt(v_all[i, held])
        if not np.isfinite(sd).all():
            continue
        window = pd.DataFrame(r_all[max(0, i - corr_window + 1):i + 1][:, held])
        corr = window.corr(min_periods=corr_window // 2).fillna(0.0).to_numpy(copy=True)
        np.fill_diagonal(corr, 1.0)
        out.iloc[i] = 252 * float((w[held] * sd) @ corr @ (w[held] * sd))
    return out


@strategy('forecast_vol_managed')
def forecast_vol_managed(p, base='sma_trend', forecaster='har', target_vol=0.08, horizon=21, refit=252,
                         min_train=756, corr_window=63, scale_rebalance=5, power=2, vix='^VIX', estimator=None,
                         **base_config):
    """Moreira & Muir (2017) with a forecast: scale the base sleeve by min(1, (target_vol / forecast vol)^power),
    the forecast vol from ``variance_forecast`` of each asset and the trailing correlation, refreshed every
    ``scale_rebalance`` sessions and whenever the base weights change (so a scale set while in cash never carries
    into a new position); no forecast yet means no position. Capped at 1: it only de-risks. Data-only columns
    (``^`` symbols, e.g. ``vix``) never reach the base rule."""
    close = p['close']
    assets = [c for c in close.columns if not str(c).startswith('^')]
    base_p = {k: v[assets] for k, v in p.items()}
    w = STRATEGIES[base](base_p, **base_config)
    moved = w.fillna(0.0).diff().abs().sum(axis=1).to_numpy() > 0
    decide = ml.every(len(close), scale_rebalance) | moved
    daily = variance_forecast(close[assets], close[vix] if vix in close else None, forecaster, decide, horizon,
                              refit, min_train, estimator)
    rets = close[assets].pct_change(fill_method=None)
    var = portfolio_variance(w, daily, rets, decide, corr_window)
    with np.errstate(divide='ignore'):
        scale = ((target_vol ** 2 / var) ** (power / 2)).clip(upper=1.0)
    on = pd.Series(decide, index=close.index)
    scale = scale.fillna(0.0).where(on).ffill().fillna(0.0)
    return w.mul(scale, axis=0)

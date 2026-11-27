"""Low-risk anomaly across ETFs: betting against beta and low volatility.

Registered into the shared STRATEGIES table (``lab.strategies.library``). Every statistic is a rolling window of daily
closes ending at day t, so the target set at the close of t uses data up to t only; the backtester applies the
next-open execution lag.

* Frazzini & Pedersen (2014, JFE, "Betting against beta"): investors who cannot or will not use leverage tilt toward
  high-beta assets to reach their return targets, bidding them up, so low-beta assets earn higher risk-adjusted
  returns. Their BAB factor is long the low-beta assets and short the high-beta assets, each side scaled to a beta
  of one, so the book is beta-neutral ex ante. Asness, Frazzini & Pedersen (2014) find the effect across industries
  as well as within them.
* Baker, Bradley & Wurgler (2011, FAJ, "Benchmarks as limits to arbitrage"): managers judged against a cap-weighted
  benchmark cannot hold the low-volatility side without large tracking error, so the low-volatility anomaly
  persists.

``low_risk`` ranks the traded assets by an ex-ante risk measure and holds either the low-risk side (long-only,
unlevered) or the beta-neutral long-low / short-high book at a gross exposure of one (no leverage).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from lab.strategies.library import _every, strategy

MEASURES = ('beta', 'vol')
WEIGHTINGS = ('rank', 'tercile')
MODES = ('long', 'bab')


def ex_ante_beta(close: pd.DataFrame, market: str, window: int = 252, shrink: float = 0.6) -> pd.DataFrame:
    """Frazzini & Pedersen's ex-ante beta of every column but ``market``: rolling correlation with the market times
    the ratio of rolling volatilities, shrunk toward one (Vasicek), ``shrink * beta_ts + (1 - shrink) * 1``.

    F&P take volatilities over one year of daily returns and correlations over five years of three-day returns
    (for non-synchronous trading). ETF closes are synchronous, so one window of daily returns serves both. NaN until
    an asset has ``window`` returns."""
    r = close.pct_change(fill_method=None)
    m = r[market]
    assets = r.drop(columns=market)
    corr = assets.rolling(window, min_periods=window).corr(m)
    ratio = assets.rolling(window, min_periods=window).std().div(m.rolling(window, min_periods=window).std(), axis=0)
    return shrink * corr * ratio + (1 - shrink)


def realized_vol(close: pd.DataFrame, window: int = 252) -> pd.DataFrame:
    """Rolling standard deviation of daily returns (Ang, Hodrick, Xing & Zhang 2006; Baker, Bradley & Wurgler 2011)."""
    return close.pct_change(fill_method=None).rolling(window, min_periods=window).std()


def _per_side(w: pd.DataFrame, enough: pd.Series) -> pd.DataFrame:
    total = w.sum(axis=1)
    return w.div(total.where(total > 0), axis=0).mul(enough.astype(float), axis=0).fillna(0.0)


def side_weights(score: pd.DataFrame, weighting: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(low, high): weights of the low-score (low-risk) and high-score sides, each summing to one on a row with at
    least three scored assets, zero otherwise.

    * ``rank``: Frazzini & Pedersen's eq. (16): with ``z`` the cross-sectional rank and ``zbar`` its mean,
      ``w_high ∝ (z - zbar)+`` and ``w_low ∝ (zbar - z)+`` (the median asset gets nothing).
    * ``tercile``: equal weight in the ``floor(n / 3)`` lowest and highest scores."""
    ok = score.notna()
    n = ok.sum(axis=1)
    enough = n >= 3
    if weighting == 'rank':
        z = score.rank(axis=1, method='average')
        dev = z.sub(z.mean(axis=1), axis=0)
        low, high = (-dev).clip(lower=0), dev.clip(lower=0)
    elif weighting == 'tercile':
        k = n // 3
        low = (score.rank(axis=1, ascending=True, method='first').le(k, axis=0) & ok).astype(float)
        high = (score.rank(axis=1, ascending=False, method='first').le(k, axis=0) & ok).astype(float)
    else:
        raise ValueError(f'weighting must be one of {WEIGHTINGS}, not {weighting!r}')
    return _per_side(low, enough), _per_side(high, enough)


@strategy('low_risk')
def low_risk(p, measure='beta', weighting='rank', mode='bab', window=252, shrink=0.6, rebalance=21, market='SPY',
             min_beta=0.1):
    """Low-risk anomaly (Frazzini & Pedersen 2014; Baker, Bradley & Wurgler 2011) across the traded ETFs.

    Ranks every asset except ``market`` (a signal series, never traded) by ``measure``: its ex-ante beta to
    ``market`` (``ex_ante_beta``) or its trailing volatility (``realized_vol``), both over ``window`` days. Sides
    come from ``side_weights``. ``mode``:

    * ``long``: hold the low-risk side, fully invested, unlevered;
    * ``bab``: long the low side scaled by ``1 / beta_low`` and short the high side scaled by ``1 / beta_high``
      (side betas are the side-weighted ex-ante betas, floored at ``min_beta``), then the whole book divided by
      ``1 / beta_low + 1 / beta_high`` so its gross exposure is one: beta-neutral ex ante, net long in dollars.

    Rebalanced every ``rebalance`` rows; zero until at least three assets have ``window`` returns."""
    if measure not in MEASURES:
        raise ValueError(f'measure must be one of {MEASURES}, not {measure!r}')
    if mode not in MODES:
        raise ValueError(f'mode must be one of {MODES}, not {mode!r}')
    close = p['close']
    if market not in close:
        raise ValueError(f'low_risk needs the market series {market!r} (an experiment signal symbol)')
    beta = ex_ante_beta(close, market, window, shrink)
    score = beta if measure == 'beta' else realized_vol(close[beta.columns], window).where(beta.notna())
    low, high = side_weights(score, weighting)
    if mode == 'long':
        w = low
    else:
        b = beta.fillna(0.0)
        beta_low = (low * b).sum(axis=1).clip(lower=min_beta)
        beta_high = (high * b).sum(axis=1).clip(lower=min_beta)
        book = low.div(beta_low, axis=0) - high.div(beta_high, axis=0)
        w = book.div(1 / beta_low + 1 / beta_high, axis=0)
    return _every(w.replace([np.inf, -np.inf], np.nan).fillna(0.0), rebalance)

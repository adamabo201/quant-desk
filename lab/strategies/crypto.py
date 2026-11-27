"""Multi-coin crypto strategies (Alpaca trades ~30 coins 24/7 at ~25 bp/side).

Registered into the shared STRATEGIES table via the ``strategy`` decorator.

All strategies are long-only (Alpaca cannot short crypto), rebalance at most
weekly (fees killed every faster crypto idea) and see a coin only once it has
``min_history`` days of prices: pre-listing rows are NaN in the panel and get
zero weight, and fresh listings are excluded until their history is long enough
for the signal to exist. Every rolling statistic is trailing, so the target at
day t uses closes up to t only.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from lab.strategies.library import strategy, _every, _inverse_vol  # noqa: F401


# ---------------------------------------------------------------- helpers

def _eligible(close: pd.DataFrame, min_history: int) -> pd.DataFrame:
    """True where a coin has a price today and at least `min_history` past closes."""
    seen = close.notna().cumsum()
    return close.notna() & (seen >= min_history)


def _above_sma(close: pd.DataFrame, window: int, band: float = 0.0) -> pd.DataFrame:
    """1 above SMA*(1+band), 0 below SMA*(1-band), previous state inside the band."""
    sma = close.rolling(window).mean()
    up, down = close > sma * (1 + band), close < sma * (1 - band)
    state = pd.DataFrame(np.where(up, 1.0, np.where(down, 0.0, np.nan)),
                         index=close.index, columns=close.columns)
    return state.ffill().where(sma.notna(), 0.0).fillna(0.0)


def _market_on(close: pd.DataFrame, market: str, window: int) -> pd.Series:
    """Risk-on flag: the market coin closes above its own `window`-day SMA."""
    m = close[market]
    return (m > m.rolling(window).mean()).fillna(False)


# ---------------------------------------------------------------- strategies

@strategy('crypto_xsmom')
def crypto_xsmom(p, lookback=28, top=5, rebalance=7, market_filter=False, market='BTC/USD',
                 market_sma=100, min_history=90):
    """Cross-sectional crypto momentum (Liu, Tsyvinski & Wu 2022, "Common Risk Factors
    in Cryptocurrency"): each week hold the `top` eligible coins with the highest
    trailing `lookback`-day return, equal weight (1/top each, so fewer eligible coins
    means partial cash). Optional market filter: cash while BTC is below its SMA."""
    close = p['close']
    ok = _eligible(close, max(min_history, lookback + 1))
    mom = (close / close.shift(lookback) - 1).where(ok)
    rank = mom.rank(axis=1, ascending=False, method='first')
    w = (rank <= top).astype(float) / top
    if market_filter:
        w = w.mul(_market_on(close, market, market_sma).astype(float), axis=0)
    return _every(w, rebalance)


@strategy('crypto_trend_basket')
def crypto_trend_basket(p, window=100, band=0.0, rebalance=7, vol_window=30, min_history=90):
    """Per-coin trend following across the Alpaca crypto universe (time-series
    momentum, Moskowitz-Ooi-Pedersen 2012; crypto: Liu & Tsyvinski 2021). Each coin
    carries an inverse-vol share of the book computed over *all* eligible coins and is
    held only while above its own `window`-day SMA (with a hysteresis band); coins
    in a downtrend leave their share in cash, so exposure falls as trends break."""
    close = p['close']
    ok = _eligible(close, max(min_history, window, vol_window + 1))
    iv = _inverse_vol(close, vol_window).where(ok)
    share = iv.div(iv.sum(axis=1), axis=0).fillna(0.0)
    w = share * _above_sma(close, window, band)
    return _every(w, rebalance)


@strategy('crypto_risk_regime')
def crypto_risk_regime(p, window=100, breadth_min=0.5, rebalance=7, market='BTC/USD',
                       min_history=90):
    """Crypto risk-on/risk-off rotation (alt-season effect: alts are high-beta to
    BTC and co-move with market breadth). Breadth = share of eligible coins above their
    own `window`-day SMA. BTC above its SMA and breadth >= `breadth_min`: equal-weight
    basket of eligible alts. BTC above its SMA but narrow breadth: 100% BTC. BTC
    below its SMA: cash."""
    close = p['close']
    ok = _eligible(close, max(min_history, window))
    above = (close > close.rolling(window).mean()) & ok
    breadth = above.sum(axis=1) / ok.sum(axis=1).replace(0, np.nan)
    btc_up = _market_on(close, market, window)
    alts = ok.copy()
    alts[market] = False
    alts = alts.astype(float)
    alt_w = alts.div(alts.sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)
    risk_on = btc_up & (breadth >= breadth_min)
    w = alt_w.mul(risk_on.astype(float), axis=0)
    w[market] = (btc_up & ~risk_on).astype(float)
    return _every(w, rebalance)

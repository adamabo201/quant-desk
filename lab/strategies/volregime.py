"""SPY sized by the options market's volatility regime (#2454, ``lab/experiments/spy-vol-regime.toml``).

Three free CBOE end-of-day signals, read as signals and never traded, each scored 1 (risk on) or 0 (risk off):

* term structure: the short end (``VIX9D / VIX``) and the one-to-three-month slope (``VIX / VIX3M``). Contango is the
  normal state in which equity holders earn the variance risk premium; inversion marks stress (Johnson 2017, JFQA;
  Simon & Campasano 2014). Each slope scores 1 while below 1 (contango) and 0 at or above it (inverted); the term
  score is their mean (0, 0.5 or 1).
* variance risk premium: ``(VIX / 100) ** 2`` minus SPY's Yang-Zhang 21-session realized variance (annualised,
  ``lab.quant.realized``). A positive premium predicts index returns (Bollerslev, Tauchen & Zhou 2009, RFS); a
  negative one (the market realizing more than it priced) is the stress state. Score 1 while the premium is above 0.
* SKEW: the price of far out-of-the-money S&P 500 puts against at-the-money ones (Bollen & Whaley 2004). Score 0
  while its level is in the top ``1 - skew_q`` of its trailing ``skew_window`` sessions, else 1.

``components = 'all'`` averages the term, VRP and SKEW scores; ``'term_vrp'`` leaves SKEW out. The SPY weight is
``floor + (1 - floor) * score``, in [floor, 1]: continuous sizing, never short, never levered. Every raw series is a
``smooth``-session mean first. Before every input the arm reads exists the weight is 0. All inputs are closes up to
and including day t (the CBOE indices close at 16:15 ET), so the weight is decided after the close and traded at the
next open (``next_open``); the 15-minutes-early close check does not apply.
"""
from __future__ import annotations

import pandas as pd

from lab.quant import realized
from lab.strategies.library import strategy
from lab.strategies.optsent import trailing_rank

COMPONENTS = ('all', 'term_vrp')


def yz_variance(p: dict[str, pd.DataFrame], asset: str, window: int = 21) -> pd.Series:
    """Annualised Yang-Zhang realized variance of ``asset`` over its last ``window`` sessions (NaN until full)."""
    ohlc = pd.DataFrame({f: p[f][asset] for f in ('open', 'high', 'low', 'close')}).dropna()
    var = realized.rolling_variance(ohlc, window, 'yang_zhang').clip(lower=0) * realized.YEAR
    return var.reindex(p['close'].index)


def scores(p: dict[str, pd.DataFrame], asset: str = 'SPY', vix: str = 'cboe:VIX', vix9d: str = 'cboe:VIX9D',
           vix3m: str = 'cboe:VIX3M', skew: str = 'cboe:SKEW', smooth: int = 1, rv_window: int = 21,
           skew_window: int = 252, skew_q: float = 0.9) -> pd.DataFrame:
    """The three component scores per day (1 risk on, 0 risk off, NaN while an input is missing or warming up)."""
    close = p['close']

    def mean(x: pd.Series) -> pd.Series:
        return x.rolling(smooth, min_periods=smooth).mean()

    def flag(on: pd.Series, known: pd.Series) -> pd.Series:
        return on.astype(float).where(known.notna())

    short_end, slope = mean(close[vix9d] / close[vix]), mean(close[vix] / close[vix3m])
    term = (flag(short_end < 1, short_end) + flag(slope < 1, slope)) / 2
    vrp = mean((close[vix] / 100) ** 2 - yz_variance(p, asset, rv_window))
    skew_rank = trailing_rank(mean(close[skew]), skew_window)
    return pd.DataFrame({'term': term, 'vrp': flag(vrp > 0, vrp), 'skew': flag(skew_rank < skew_q, skew_rank)})


def weight(s: pd.DataFrame, components: str = 'all', floor: float = 0.0) -> pd.Series:
    """SPY weight from the component scores: ``floor + (1 - floor) * mean score``, 0 where a score is missing."""
    if components not in COMPONENTS:
        raise ValueError(f'unknown components {components!r}; one of {COMPONENTS}')
    if not 0 <= floor <= 1:
        raise ValueError('floor must be in [0, 1]')
    cols = ['term', 'vrp', 'skew'] if components == 'all' else ['term', 'vrp']
    score = s[cols].mean(axis=1, skipna=False)
    return (floor + (1 - floor) * score).where(score.notna(), 0.0)


@strategy('vol_regime')
def vol_regime(p, components='all', smooth=1, floor=0.0, asset='SPY', vix='cboe:VIX', vix9d='cboe:VIX9D',
               vix3m='cboe:VIX3M', skew='cboe:SKEW', rv_window=21, skew_window=252, skew_q=0.9):
    """Target weight of ``asset`` only, from the options-market volatility regime (module docstring)."""
    s = scores(p, asset, vix, vix9d, vix3m, skew, smooth, rv_window, skew_window, skew_q)
    w = weight(s, components, floor)
    return w.where(p['close'][asset].notna(), 0.0).to_frame(asset)

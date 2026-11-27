"""Three-pillar stock score: technical (candles), news and fundamentals.

Every feature is a published cross-sectional effect with its sign fixed in advance:

Technical (T), from daily OHLCV:
  * ``mom_12_1``    +  12-1 month momentum (Jegadeesh & Titman 1993)
  * ``rev_1m``      -  1-month reversal (Jegadeesh 1990)
  * ``high_52w``    +  closeness to the 52-week high (George & Hwang 2004)
  * ``vol_20d``     -  low volatility (Ang, Hodrick, Xing & Zhang 2006; Baker, Bradley & Wurgler 2011)
  * ``abn_volume``  +  abnormal volume, 5d vs 60d (Gervais, Kaniel & Mingelgrin 2001)
  * ``ibs_5d``      -  candle position: mean internal bar strength over 5 days, a
                       short-horizon reversal proxy (Lehmann 1990; Pagonidis 2013)
News (N), Benzinga headlines scored with VADER, company-specific only (<=3 tickers):
  * ``sent_5d``, ``sent_20d``  +  mean headline tone (Tetlock 2007; Tetlock, Saar-Tsechansky
                                  & Macskassy 2008)
  * ``coverage_60d``  -  media coverage; low-coverage stocks earn more (Fang & Peress 2009)
Fundamentals (F), SEC EDGAR, point-in-time by filing date:
  * ``earnings_yield``       +  E/P (Basu 1977)
  * ``gross_profitability``  +  gross profit / assets (Novy-Marx 2013)
  * ``asset_growth``         -  (Cooper, Gulen & Schill 2008)
  * ``accruals``             -  (net income - operating cash flow) / assets (Sloan 1996)

Each feature is ranked across eligible stocks each day and centred to [-0.5, 0.5];
a pillar is the mean of its available feature ranks (0 = neutral when a stock has no
data for that pillar); the score is the equal-weight mean of the chosen pillars. The
portfolio holds the top `quantile` of eligible stocks, equal weight, long-only.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from lab.strategies.library import _every, strategy

TECHNICAL = {'mom_12_1': 1, 'rev_1m': -1, 'high_52w': 1, 'vol_20d': -1, 'abn_volume': 1, 'ibs_5d': -1}
NEWS = {'sent_5d': 1, 'sent_20d': 1, 'coverage_60d': -1}
FUNDAMENTAL = {'earnings_yield': 1, 'gross_profitability': 1, 'asset_growth': -1, 'accruals': -1}
PILLARS = {'T': TECHNICAL, 'N': NEWS, 'F': FUNDAMENTAL}


def technical_features(p: dict) -> dict[str, pd.DataFrame]:
    close, high, low = p['close'], p['high'], p['low']
    volume = p.get('volume', close * np.nan)
    ret = close.pct_change(fill_method=None)
    ibs = (close - low) / (high - low).where(high > low)
    return {
        'mom_12_1': close.shift(21) / close.shift(252) - 1,
        'rev_1m': close / close.shift(21) - 1,
        'high_52w': close / close.rolling(252, min_periods=200).max(),
        'vol_20d': ret.rolling(20, min_periods=15).std(),
        'abn_volume': volume.rolling(5).mean() / volume.rolling(60, min_periods=40).mean(),
        'ibs_5d': ibs.rolling(5, min_periods=3).mean(),
    }


def news_features(news: dict) -> dict[str, pd.DataFrame]:
    """`news` holds daily 'count' and 'sentiment_sum' (see data_alt.news_daily)."""
    count, total = news['count'], news['sentiment_sum']

    def tone(n):
        c = count.rolling(n, min_periods=1).sum()
        return (total.rolling(n, min_periods=1).sum() / c).where(c > 0)
    return {'sent_5d': tone(5), 'sent_20d': tone(20),
            'coverage_60d': np.log1p(count.rolling(60, min_periods=60).sum())}


def fundamental_features(fund: dict) -> dict[str, pd.DataFrame]:
    """`fund` holds daily point-in-time panels (see data_alt.fundamentals_daily) and
    'close_split_adj' (split- but not dividend-adjusted close) for the market value."""
    assets = fund['assets'].where(fund['assets'] > 0)
    mcap = fund['shares'] * fund['close_split_adj']
    return {
        'earnings_yield': fund['net_income'] / mcap.where(mcap > 0),
        'gross_profitability': fund['gross_profit'] / assets,
        'asset_growth': assets / fund['assets_lag'].where(fund['assets_lag'] > 0) - 1,
        'accruals': (fund['net_income'] - fund['ocf']) / assets,
    }


def eligible(close: pd.DataFrame, min_history: int) -> pd.DataFrame:
    """A stock enters the universe once it has `min_history` daily closes."""
    return close.notna() & (close.notna().cumsum() >= min_history)


def pillar_score(features: dict[str, pd.DataFrame], signs: dict[str, int],
                 ok: pd.DataFrame) -> pd.DataFrame:
    """Mean of signed, centred cross-sectional percentile ranks; 0 where no feature exists."""
    ranks = []
    for name, sign in signs.items():
        x = features[name].reindex_like(ok).where(ok).replace([np.inf, -np.inf], np.nan)
        ranks.append(sign * (x.rank(axis=1, pct=True) - 0.5))
    stacked = np.stack([r.to_numpy() for r in ranks])
    counts = np.sum(~np.isnan(stacked), axis=0)
    sums = np.nansum(stacked, axis=0)
    mean = np.divide(sums, counts, out=np.zeros_like(sums), where=counts > 0)
    return pd.DataFrame(mean, index=ok.index, columns=ok.columns).where(ok)


def composite(pillar_scores: dict[str, pd.DataFrame], pillars: str) -> pd.DataFrame:
    return sum(pillar_scores[k] for k in pillars) / len(pillars)


def top_quantile(score: pd.DataFrame, quantile: float) -> pd.DataFrame:
    """Equal weight in the top `quantile` of each day's scored stocks."""
    n = score.notna().sum(axis=1)
    k = np.ceil(n * quantile).clip(lower=1)
    rank = score.rank(axis=1, ascending=False, method='first')
    pick = rank.le(k, axis=0) & score.notna()
    return pick.astype(float).div(pick.sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)


def scores(p: dict, alt: dict, min_history: int = 252) -> dict[str, pd.DataFrame]:
    close = p['close']
    ok = eligible(close, min_history)
    feats = {'T': technical_features(p), 'N': news_features(alt['news']),
             'F': fundamental_features(alt['fund'])}
    return {k: pillar_score(feats[k], PILLARS[k], ok) for k in PILLARS}


@strategy('factor_score')
def factor_score(p, pillars='TNF', rebalance=5, quantile=0.2, min_history=252, alt=None):
    """Long-only top quantile of the chosen pillar combination, rebalanced every
    `rebalance` trading days. `alt` (news and fundamental panels) is loaded from the
    local cache when not supplied; tests pass it explicitly."""
    close = p['close']
    if alt is None:
        from lab.data import alt as data_alt
        alt = data_alt.load(list(close.columns), close.index)
    pillar = scores(p, alt, min_history)
    return _every(top_quantile(composite(pillar, pillars), quantile), rebalance)

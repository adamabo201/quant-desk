"""Consensus: trade an asset only when independent signals agree (#612, #613).

Four canonical votes per asset and day, each -1, 0 or +1, computed from closes up to day t (the backtester
applies the next-open lag). A vote abstains (0) while its input is warming up or missing:

* V1 trend (Faber 2007): sign(close / SMA200 - 1).
* V2 momentum (12-1): close[t-21] / close[t-252] - 1, cross-sectional terciles (``tercile_vote``).
* V3 regime: the lab.desk.regime ``regime-1`` risk score over its 8 non-crypto components, +1 at >= 25, -1 at <= -25,
  times a per-asset sign (risk assets +1, Treasuries -1, neutral 0).
* V4 value (Asness, Moskowitz & Pedersen 2013): minus the 1260-day return, terciles as V2.

``consensus`` turns them into a conviction in [-1, 1]: k of n votes agreeing with none dissenting (``3of4``,
``3of4-scaled`` = conviction n(+1)/n, ``4of4``), and optionally a short side on bearish consensus. ``size`` applies
the desk's ETF sizing: inverse vol, the book vol-targeted, gross <= ``max_gross``, held between rebalances.

The regime-1 port here is the single vectorised implementation of lab.desk.regime's score for research (the sentiment
screen imports it). Its constants are copied, not imported: lab.desk.regime is the live market read, untouched by this
program, and tests/strategies/test_strategies_consensus.py pins the copies and checks parity against it.
"""
from __future__ import annotations

import math
import re

import numpy as np
import pandas as pd

from lab.strategies.library import _every, _inverse_vol, _vol_scale, strategy

# ---------------------------------------------------------------- regime-1 port (lab.desk.regime, calc_version 'regime-1')

WINDOW, YEAR, Z_CLIP, LABEL_AT = 20, 252, 2.0, 25  # lab.desk.regime's constants (pinned by the parity test)
MIN_HISTORY = 60      # lab.desk.regime.level_z needs 60 closes; trend_z needs WINDOW + 60
MIN_COMPONENTS = 3    # lab.desk.regime.score is None with fewer current components
# lab.desk.regime.RATIOS' scored rows without bitcoin: key, numerator, denominator (None: the asset alone), sign
RATIOS = (('credit', 'HYG', 'IEF', 1), ('breadth', 'RSP', 'SPY', 1), ('small_caps', 'IWM', 'SPY', 1),
          ('rates', 'SPY', 'TLT', 1), ('dollar', 'UUP', None, -1), ('gold', 'GLD', 'SPY', -1))
COMPONENTS = ('vix', 'vix_term') + tuple(key for key, *_ in RATIOS)
VIX, VIX3M = 'cboe:VIX', 'cboe:VIX3M'  # CBOE's histories through lab.data.loaders, the source lab.desk.regime reads live


def _positive_log(x: pd.Series) -> pd.Series:
    return np.log(x.where(x > 0))


def trend_z(x: pd.Series, window: int = WINDOW, year: int = YEAR) -> pd.Series:
    """lab.desk.regime.trend_z on every day: the latest ``window``-day log change over the population sd of the
    ``year + 1`` most recent such changes (not de-meaned). NaN before ``window + 60`` closes or with a zero sd."""
    logs = _positive_log(x)
    changes = logs - logs.shift(window)
    sd = changes.rolling(year + 1, min_periods=MIN_HISTORY).std(ddof=0)
    return (changes / sd.where(sd > 0)).where(changes.notna())


def level_z(x: pd.Series, year: int = YEAR, log: bool = False) -> pd.Series:
    """lab.desk.regime.level_z on every day: (latest - mean) / population sd over the last ``year`` values (logs with
    ``log``). NaN before 60 values or with a zero sd."""
    y = _positive_log(x) if log else x.astype(float)
    roll = y.rolling(year, min_periods=MIN_HISTORY)
    sd = roll.std(ddof=0)
    return ((y - roll.mean()) / sd.where(sd > 0)).where(y.notna())


def regime_components(close: pd.DataFrame, vix: str = VIX, vix3m: str = VIX3M) -> pd.DataFrame:
    """The 8 non-crypto regime-1 z-scores per day, signed so positive is risk-on (lab.desk.regime.components): VIX level
    -level_z(ln VIX), term -level_z(VIX / VIX3M), and each ratio's sign x trend_z. A missing input column or too little
    history leaves a component NaN, as lab.desk.regime leaves it out."""
    out = pd.DataFrame(np.nan, index=close.index, columns=list(COMPONENTS))
    if vix in close:
        out['vix'] = -level_z(close[vix], log=True)
        if vix3m in close:
            out['vix_term'] = -level_z(close[vix] / close[vix3m])
    for key, a, b, sign in RATIOS:
        if a in close and (b is None or b in close):
            out[key] = sign * trend_z(close[a] if b is None else close[a] / close[b])
    return out


def _round2(v) -> float:
    v = float(v)  # lab.desk.regime._r rounds a Python float; numpy's own rounding can differ near ties
    return round(v, 2) if math.isfinite(v) else math.nan


def regime_score(components: pd.DataFrame) -> pd.Series:
    """lab.desk.regime.score on every day: round(50 x fmean(the current z-scores, each rounded to 2 decimals and clipped
    to +-Z_CLIP)), NaN with fewer than MIN_COMPONENTS. The mean is fsum / n, as statistics.fmean computes it, so a
    tie at .5 rounds the same way."""
    z = components.map(_round2).clip(-Z_CLIP, Z_CLIP).to_numpy(dtype=float)
    out = np.full(len(z), np.nan)
    for i, row in enumerate(z):
        current = row[~np.isnan(row)]
        if len(current) >= MIN_COMPONENTS:
            out[i] = round(50 * (math.fsum(current) / len(current)))
    return pd.Series(out, index=components.index)


def regime_label(score: pd.Series, threshold: float = LABEL_AT) -> pd.Series:
    """+1 risk-on at score >= threshold, -1 risk-off at <= -threshold, else (and without a score) 0."""
    return pd.Series(np.where(score >= threshold, 1.0, np.where(score <= -threshold, -1.0, 0.0)), index=score.index)


# ---------------------------------------------------------------- votes (pure; -1, 0 or +1; 0 = abstain)

def tercile_vote(score: pd.DataFrame) -> pd.DataFrame:
    """Cross-sectional terciles on one total order per day (the tomls' TERCILE TIES): the n assets with a score (not
    NaN) sorted by score descending, ties broken by column order, which is the toml's universe order (an earlier
    asset ranks above a later one with an equal score). The first floor(n/3) of that order vote +1, the last
    floor(n/3) -1, the rest 0: two disjoint groups, 3/5/3 on 11 assets even when every score is equal. A NaN score
    abstains (0) and is not counted in n; below 3 scored assets every vote is 0."""
    x = score.to_numpy(dtype=float)
    missing = np.isnan(x)
    n = (~missing).sum(axis=1, keepdims=True)
    k = n // 3
    column = np.broadcast_to(np.arange(x.shape[1]), x.shape)
    # np.lexsort sorts by its last key first: scored before missing, then score descending, then column order
    order = np.lexsort((column, -np.where(missing, 0.0, x), missing), axis=-1)
    place = np.argsort(order, axis=-1)  # each asset's place in the day's order, 0 = the highest score
    top = ~missing & (place < k)
    bottom = ~missing & (place >= n - k)
    return pd.DataFrame(top.astype(float) - bottom.astype(float), index=score.index, columns=score.columns)


def vote_trend(close: pd.DataFrame, window: int = 200) -> pd.DataFrame:
    """V1, Faber (2007): sign(close / SMA - 1); 0 before ``window`` closes."""
    signal = np.sign(close / close.rolling(window).mean() - 1)
    return signal.where(signal.notna(), 0.0)


def vote_momentum(close: pd.DataFrame, lookback: int = 252, skip: int = 21) -> pd.DataFrame:
    """V2, 12-1 momentum terciles: close[t-skip] / close[t-lookback] - 1."""
    return tercile_vote((close.shift(skip) / close.shift(lookback) - 1).where(close.notna()))


def vote_value(close: pd.DataFrame, lookback: int = 1260) -> pd.DataFrame:
    """V4, 5-year reversal value: terciles of minus the ``lookback``-day return."""
    return tercile_vote((1 - close / close.shift(lookback)).where(close.notna()))


def vote_regime(close_all: pd.DataFrame, assets, signs: dict | None, threshold: float = LABEL_AT,
                vix: str = VIX, vix3m: str = VIX3M) -> pd.DataFrame:
    """V3: the regime-1 label times each asset's sign (absent from ``signs``: 0); 0 where the asset has no price."""
    label = regime_label(regime_score(regime_components(close_all, vix, vix3m)), threshold)
    signs = signs or {}
    out = pd.DataFrame({a: label * float(signs.get(a, 0)) for a in assets}, index=close_all.index)
    return out.where(close_all[list(assets)].notna(), 0.0)


def votes(close_all: pd.DataFrame, assets, sma_window: int = 200, mom_lookback: int = 252, mom_skip: int = 21,
          value_lookback: int = 1260, regime_threshold: float = LABEL_AT, regime_signs: dict | None = None,
          vix: str = VIX, vix3m: str = VIX3M) -> dict[str, pd.DataFrame]:
    """{'V1'..'V4': vote frame over ``assets``}."""
    close = close_all[list(assets)]
    return {'V1': vote_trend(close, sma_window), 'V2': vote_momentum(close, mom_lookback, mom_skip),
            'V3': vote_regime(close_all, list(assets), regime_signs, regime_threshold, vix, vix3m),
            'V4': vote_value(close, value_lookback)}


# ---------------------------------------------------------------- consensus and sizing

RULE = re.compile(r'(\d+)of(\d+)(-scaled)?')
SHORT_NONE = 'none'
REFERENCES = ('V1', 'V2', 'V3', 'V4', 'mean', 'short_leg')


def _parse(rule: str, n: int) -> tuple[int, bool]:
    m = RULE.fullmatch(str(rule))
    if not m or int(m.group(2)) != n or not 1 <= int(m.group(1)) <= n:
        raise ValueError(f'rule {rule!r} does not fit {n} votes')
    return int(m.group(1)), bool(m.group(3))


def _counts(vs: list[pd.DataFrame]) -> tuple[pd.DataFrame, pd.DataFrame]:
    return sum((v > 0).astype(int) for v in vs), sum((v < 0).astype(int) for v in vs)


def consensus(vs: list[pd.DataFrame], rule: str = '3of4', short_rule: str = SHORT_NONE) -> pd.DataFrame:
    """Conviction in [-1, 1] per asset and day. Long when at least k of the n votes are +1 and none is -1 (``kofn``),
    at 1 or, with ``-scaled``, at n(+1)/n. With ``short_rule`` (``kofn``, never scaled), short (-1) when at least k
    votes are -1 and none is +1; the two sides never coincide. ``none`` holds no short."""
    n = len(vs)
    k, scaled = _parse(rule, n)
    pos, neg = _counts(vs)
    conviction = ((pos >= k) & (neg == 0)).astype(float) * (pos / n if scaled else 1.0)
    if short_rule != SHORT_NONE:
        ks, short_scaled = _parse(short_rule, n)
        if short_scaled:
            raise ValueError('a short rule is never scaled')
        conviction = conviction - ((neg >= ks) & (pos == 0)).astype(float)
    return conviction


def reference_conviction(vs: dict[str, pd.DataFrame], reference: str, short_rule: str = SHORT_NONE) -> pd.DataFrame:
    """The counted, never selectable references: one vote alone (long while it is +1), the ``mean`` vote (conviction
    max(mean of the votes, 0); an abstaining vote counts 0), or the ``short_leg`` alone (``short_rule`` without a
    long side)."""
    if reference in vs:
        return vs[reference].clip(lower=0.0)
    frames = list(vs.values())
    if reference == 'mean':
        return (sum(frames) / len(frames)).clip(lower=0.0)
    if reference == 'short_leg':
        if short_rule == SHORT_NONE:
            raise ValueError('the short_leg reference needs a short_rule')
        return consensus(frames, f'{len(frames)}of{len(frames)}', short_rule).clip(upper=0.0)
    raise ValueError(f'unknown reference {reference!r}')


def size(close: pd.DataFrame, conviction: pd.DataFrame, target_vol: float = 0.10, vol_window: int = 63,
         max_gross: float = 1.0, rebalance: int = 21) -> pd.DataFrame:
    """Conviction x inverse vol / the sum of the inverse vols of every asset that has one, the book scaled to
    ``target_vol`` on its trailing realized vol, gross <= ``max_gross``, targets changed every ``rebalance`` rows."""
    iv = _inverse_vol(close, vol_window).replace(np.inf, np.nan)
    raw = (conviction * iv).div(iv.sum(axis=1), axis=0).fillna(0.0)
    return _every(_vol_scale(close, raw, target_vol, vol_window, max_gross), rebalance)


@strategy('consensus_vote')
def consensus_vote(p, assets=None, rule='3of4', short_rule=SHORT_NONE, reference=None, sma_window=200,
                   mom_lookback=252, mom_skip=21, value_lookback=1260, regime_threshold=LABEL_AT, regime_signs=None,
                   vix=VIX, vix3m=VIX3M, target_vol=0.10, vol_window=63, max_gross=1.0, rebalance=21):
    """Hold an asset only when several independent votes agree (forecast combination: Bates & Granger 1969;
    Timmermann 2006; value and momentum: Asness, Moskowitz & Pedersen 2013). ``reference`` swaps the consensus for a
    counted reference (one vote alone, the mean vote, or the short leg alone); experiments never put it in a grid."""
    close_all = p['close']
    assets = [a for a in (assets or close_all.columns) if a in close_all]
    vs = votes(close_all, assets, sma_window, mom_lookback, mom_skip, value_lookback, regime_threshold,
               regime_signs, vix, vix3m)
    if reference is not None:
        conviction = reference_conviction(vs, reference, short_rule)
    else:
        conviction = consensus(list(vs.values()), rule, short_rule)
    return size(close_all[assets], conviction, target_vol, vol_window, max_gross, rebalance)

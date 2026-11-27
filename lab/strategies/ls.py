"""Long/short strategies: each market is held long or short on its own evidence.

Registered into the shared STRATEGIES table. A negative weight is a short (see
``lab.research.backtest`` for borrow and funding costs). Gross exposure (sum of |weights|) never
exceeds ``max_gross`` (1.0 = the sleeve's capital, no leverage). Every signal uses closes up
to day t only; the backtester applies the execution lag.

Spot crypto cannot be shorted on Alpaca, so the crypto strategy here trades either spot
bitcoin/ether ETFs (shortable US equities) or perpetual futures, chosen by the experiment.
"""
from __future__ import annotations

import json
import re

import numpy as np
import pandas as pd

from lab.paths import DATA_SNAPSHOTS
from lab.strategies.library import _every, _inverse_vol, _vol_scale, strategy

# ---------------------------------------------------------------- helpers


def _returns(close: pd.DataFrame) -> pd.DataFrame:
    return close.pct_change(fill_method=None)


def _eligible(close: pd.DataFrame, min_history: int) -> pd.DataFrame:
    """A symbol counts once it has a price today and `min_history` past closes."""
    return close.notna() & (close.notna().cumsum() >= min_history)


def _signed_state(score: pd.DataFrame, band: float, ok: pd.DataFrame) -> pd.DataFrame:
    """+1 above `band`, -1 below `-band`, previous state inside the band; 0 where not ok."""
    state = pd.DataFrame(np.where(score > band, 1.0, np.where(score < -band, -1.0, np.nan)),
                         index=score.index, columns=score.columns)
    return state.where(ok).ffill().where(ok, 0.0).fillna(0.0)


def quantile_long_short(score: pd.DataFrame, quantile: float, long_only: bool = False) -> pd.DataFrame:
    """Long the top `quantile` of each day's scored names, short the bottom `quantile`,
    equal weight within a side, +0.5 / -0.5 of capital per side (dollar neutral, gross 1).
    `long_only` keeps the long side at full weight (the long-only counterpart)."""
    n = score.notna().sum(axis=1)
    k = np.floor(n * quantile).clip(lower=1)
    top = score.rank(axis=1, ascending=False, method='first').le(k, axis=0) & score.notna()
    bottom = score.rank(axis=1, ascending=True, method='first').le(k, axis=0) & score.notna()
    enough = n >= 2 * k  # the two sides never overlap
    top, bottom = top & enough.to_numpy()[:, None], bottom & enough.to_numpy()[:, None]
    long_w = top.astype(float).div(top.sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)
    if long_only:
        return long_w
    short_w = bottom.astype(float).div(bottom.sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)
    return 0.5 * long_w - 0.5 * short_w


def _manage(close: pd.DataFrame, w: pd.DataFrame, target_vol: float | None, window: int,
            max_gross: float) -> pd.DataFrame:
    """Volatility-managed exposure (Barroso & Santa-Clara 2015; Moreira & Muir 2017): scale
    the book by target_vol / its own trailing realized vol, never above `max_gross`."""
    if not target_vol:
        gross = w.abs().sum(axis=1)
        return w.div((gross / max_gross).clip(lower=1), axis=0)
    return _vol_scale(close.ffill(), w, target_vol, window, max_gross)


# ---------------------------------------------------------------- ETF time-series trend

@strategy('tsmom_ls')
def tsmom_ls(p, lookback=252, skip=0, target_vol=0.10, rebalance=21, vol_window=63, max_gross=1.0,
             long_only=False):
    """Time-series momentum (Moskowitz, Ooi & Pedersen 2012): long each asset whose own
    trailing return is positive and short it when negative, inverse-vol weighted, the book
    scaled to a target volatility."""
    close = p['close']
    past = close.shift(skip) / close.shift(lookback) - 1
    sign = np.sign(past).where(past.notna(), 0.0)
    if long_only:
        sign = sign.clip(lower=0)
    iv = _inverse_vol(close)
    raw = (sign * iv).div(iv.where(past.notna()).sum(axis=1), axis=0).fillna(0.0)
    return _every(_vol_scale(close, raw, target_vol, vol_window, max_gross), rebalance)


def _learned_sign(close: pd.DataFrame, state: pd.DataFrame, horizon: int, vol_window: int,
                  min_obs: int) -> pd.Series:
    """Sign of the mean vol-scaled `horizon`-day forward return after past days in `state`, pooled
    across assets and known at each close: an observation from day u counts only from day u + horizon,
    when its forward window has closed. 0 until `min_obs` pooled observations exist."""
    daily_vol = _returns(close).rolling(vol_window).std()
    fwd = (close.shift(-horizon) / close - 1) / (daily_vol * np.sqrt(horizon))
    fwd = fwd.where(state & np.isfinite(fwd))
    total = fwd.sum(axis=1).cumsum().shift(horizon)
    count = fwd.notna().sum(axis=1).cumsum().shift(horizon)
    return np.sign(total).where(count >= min_obs, 0.0).fillna(0.0)


@strategy('tsmom_turning_ls')
def tsmom_turning_ls(p, slow=252, fast=21, rule='dynamic', target_vol=0.10, rebalance=21, vol_window=63,
                     max_gross=1.0, horizon=21, min_obs=252):
    """Momentum turning points (Garg, Goulding, Harvey & Mazzoleni 2021, JFE): time-series momentum
    whose speed depends on whether an asset's slow (12-month) and fast (1-month) trends agree.
    Bull (both up) and bear (both down): long or short, as slow momentum. Correction (slow up, fast
    down) and rebound (slow down, fast up):
      - ``rule='static'``: the intermediate speed, a 50/50 blend of the two signs, i.e. flat;
      - ``rule='dynamic'``: the speed learned from past turning points, i.e. the sign of the pooled
        mean forward return after earlier days in that state (slow's side if positive, fast's if
        negative; flat until ``min_obs`` observations exist; see ``_learned_sign``).
    Inverse-vol weighted, the book scaled to ``target_vol``, gross <= ``max_gross`` (as ``tsmom_ls``)."""
    close = p['close']
    r_slow, r_fast = close / close.shift(slow) - 1, close / close.shift(fast) - 1
    ready = r_slow.notna() & r_fast.notna()
    s, f = np.sign(r_slow).where(ready, 0.0), np.sign(r_fast).where(ready, 0.0)
    correction, rebound = ready & (s > 0) & (f < 0), ready & (s < 0) & (f > 0)
    signal = s.where(s == f, 0.0)
    if rule == 'dynamic':
        for state in (correction, rebound):
            learned = _learned_sign(close, state, horizon, vol_window, min_obs)
            signal = signal.mask(state, pd.DataFrame({c: learned for c in close.columns}))
    elif rule != 'static':
        raise ValueError(f'rule must be static or dynamic, not {rule!r}')
    iv = _inverse_vol(close, vol_window)
    raw = (signal * iv).div(iv.where(ready).sum(axis=1), axis=0).fillna(0.0)
    return _every(_vol_scale(close, raw, target_vol, vol_window, max_gross), rebalance)


@strategy('sma_trend_ls')
def sma_trend_ls(p, window=150, rebalance=21, band=0.02, long_only=False):
    """Faber (2007) trend rule with a short leg: equal weight per asset, long above its
    moving average (times 1+band), short below it (times 1-band), unchanged in between."""
    close = p['close']
    sma = close.rolling(window).mean()
    dist = close / sma - 1
    state = _signed_state(dist, band, sma.notna() & close.notna())
    if long_only:
        state = state.clip(lower=0)
    live = close.notna().sum(axis=1).clip(lower=1)
    return _every(state.div(live, axis=0), rebalance)


# ---------------------------------------------------------------- cross-sectional stocks

@strategy('xs_momentum_ls')
def xs_momentum_ls(p, lookback=252, skip=21, quantile=0.2, rebalance=21, target_vol=0.08,
                   vol_window=126, max_gross=1.0, min_history=252, long_only=False):
    """Cross-sectional 12-1 momentum (Jegadeesh & Titman 1993): long past winners, short
    past losers, with volatility-managed exposure against momentum crashes (Barroso &
    Santa-Clara 2015; Daniel & Moskowitz 2016)."""
    close = p['close']
    ok = _eligible(close, max(min_history, lookback + 1))
    score = (close.shift(skip) / close.shift(lookback) - 1).where(ok)
    w = quantile_long_short(score, quantile, long_only)
    return _every(_manage(close, w, target_vol, vol_window, max_gross), rebalance)


@strategy('high52_ls')
def high52_ls(p, quantile=0.2, rebalance=21, window=252, target_vol=None, vol_window=126,
              max_gross=1.0, min_history=252, long_only=False):
    """52-week-high momentum (George & Hwang 2004): long stocks trading closest to their
    52-week high, short those furthest below it (anchoring makes traders under-react)."""
    close, high = p['close'], p.get('high', p['close'])
    ok = _eligible(close, max(min_history, window))
    score = (close / high.rolling(window, min_periods=int(window * 0.8)).max()).where(ok)
    w = quantile_long_short(score, quantile, long_only)
    return _every(_manage(close, w, target_vol, vol_window, max_gross), rebalance)


@strategy('st_reversal_ls')
def st_reversal_ls(p, lookback=5, quantile=0.2, rebalance=5, target_vol=None, vol_window=126,
                   max_gross=1.0, min_history=252, long_only=False):
    """Short-term reversal (Lehmann 1990; Jegadeesh 1990): long last week's (or month's)
    losers, short the winners; liquidity providers are paid for absorbing order flow."""
    close = p['close']
    ok = _eligible(close, max(min_history, lookback + 1))
    score = -(close / close.shift(lookback) - 1).where(ok)
    w = quantile_long_short(score, quantile, long_only)
    return _every(_manage(close, w, target_vol, vol_window, max_gross), rebalance)


@strategy('sector_rs_ls')
def sector_rs_ls(p, lookback=252, skip=21, top=3, rebalance=21, long_only=False):
    """Industry momentum (Moskowitz & Grinblatt 1999): long the `top` sectors by trailing
    return, short the `top` weakest, 0.5 of capital per side."""
    close = p['close']
    past = close.shift(skip) / close.shift(lookback) - 1
    n = past.notna().sum(axis=1)
    strong = past.rank(axis=1, ascending=False, method='first') <= top
    weak = past.rank(axis=1, ascending=True, method='first') <= top
    enough = (n >= 2 * top).to_numpy()[:, None]
    strong, weak = strong & past.notna() & enough, weak & past.notna() & enough
    if long_only:
        w = strong.astype(float) / top
    else:
        w = 0.5 * strong.astype(float) / top - 0.5 * weak.astype(float) / top
    return _every(w, rebalance)


# ---------------------------------------------------------------- cross-asset regimes and carry


def _traded(close: pd.DataFrame, assets) -> pd.DataFrame:
    """The traded columns when a strategy also receives signal-only and benchmark series."""
    return close[[a for a in assets if a in close]] if assets else close


@strategy('trend_carry_ls')
def trend_carry_ls(p, assets=None, lookback=252, rebalance=21, target_vol=0.10, vol_window=63,
                   max_gross=1.0, carry=False, carry_window=63, pairs=None):
    """Commodity trend with a term-structure (carry) tilt. Trend: long each commodity ETF whose
    own trailing return is positive, short it when negative (Moskowitz, Ooi & Pedersen 2012).
    Carry (Erb & Harvey 2006; Koijen, Moskowitz, Pedersen & Vrugt 2018): for a front-month ETF
    with a deferred-contract sibling (``pairs``, e.g. USO -> USL, UNG -> UNL) the gap between
    their trailing log returns over ``carry_window`` is the realized roll yield; a front fund
    lagging its 12-month strip means contango (negative carry). With ``carry`` the position is
    (trend sign + carry sign) / 2: full size when they agree, flat when they disagree. Inverse-vol
    weights, the book scaled to ``target_vol``, gross <= ``max_gross``."""
    close_all = p['close']
    close = _traded(close_all, assets)
    past = close / close.shift(lookback) - 1
    signal = np.sign(past).where(past.notna(), 0.0)
    if carry:
        for front, deferred in (pairs or {}).items():
            if front not in close or deferred not in close_all:
                continue
            gap = (np.log(close[front] / close[front].shift(carry_window))
                   - np.log(close_all[deferred] / close_all[deferred].shift(carry_window)))
            carry_sign = np.sign(gap)
            known = gap.notna() & past[front].notna()
            signal[front] = ((signal[front] + carry_sign) / 2).where(known, signal[front])
    iv = _inverse_vol(close, vol_window)
    raw = (signal * iv).div(iv.where(past.notna()).sum(axis=1), axis=0).fillna(0.0)
    return _every(_vol_scale(close, raw, target_vol, vol_window, max_gross), rebalance)


def lagged_rate(values: pd.Series, index: pd.DatetimeIndex, lag_months: int, max_stale_months: int) -> pd.Series:
    """A monthly rate series as it was known on each day of ``index``: the value observed in month m is used from
    the first day of month m + ``lag_months`` (its publication), and is dropped (NaN) once its observation month is
    more than ``max_stale_months`` before the day."""
    values = values.dropna().sort_index()
    if values.empty:
        return pd.Series(np.nan, index=index)
    months = values.index.to_period('M').to_timestamp()
    usable = pd.Series(values.to_numpy(), index=months + pd.DateOffset(months=lag_months))
    observed = pd.Series(months, index=usable.index)
    usable, observed = usable[~usable.index.duplicated(keep='last')], observed[~observed.index.duplicated(keep='last')]
    known = usable.reindex(index, method='ffill')
    seen = observed.reindex(index, method='ffill')
    fresh = pd.Series(index, index=index) < seen + pd.DateOffset(months=max_stale_months)
    return known.where(seen.notna() & fresh)


@strategy('fx_carry_ls')
def fx_carry_ls(p, assets=None, rates=None, usd_rate=None, k=1, publication_lag_months=2, max_stale_months=12,
                rebalance=21, max_gross=1.0, rate_loader=None):
    """G10 currency carry (Lustig, Roussanov & Verdelhan 2011; Menkhoff et al. 2012; Koijen et al. 2018) with
    currency ETFs. On each day, rank the funds' currencies and the US dollar by their short rate as published
    (``lagged_rate``: FRED monthly values, used ``publication_lag_months`` after the month); long the top ``k`` at
    +0.5/k each and short the bottom ``k`` at -0.5/k each. The dollar's slot, wherever it ranks, is cash (weight 0).
    A fund counts only once it has a price and a usable rate; fewer than 2k ranked currencies means flat. Ties go
    to the earlier currency in ``assets`` order (the dollar last). Rebalanced every ``rebalance`` rows."""
    from lab.data import loaders as data
    load = rate_loader or data.fred
    close = _traded(p['close'], assets)
    rates = rates or {}
    index = close.index
    cols = [a for a in close.columns if a in rates]
    known = pd.DataFrame({a: lagged_rate(load(rates[a]), index, publication_lag_months, max_stale_months)
                          for a in cols}, index=index)
    known = known.where(close[cols].notna())
    known['USD'] = (lagged_rate(load(usd_rate), index, publication_lag_months, max_stale_months)
                    if usd_rate else np.nan)
    n = known.notna().sum(axis=1)
    top = known.rank(axis=1, ascending=False, method='first').le(k) & known.notna()
    bottom = known.rank(axis=1, ascending=True, method='first').le(k) & known.notna()
    enough = (n >= 2 * k).to_numpy()[:, None]
    w = (0.5 / k) * (top & enough).astype(float) - (0.5 / k) * (bottom & enough).astype(float)
    w = w.drop(columns='USD').reindex(columns=close.columns, fill_value=0.0)
    gross = w.abs().sum(axis=1)
    w = w.div((gross / max_gross).clip(lower=1), axis=0)
    return _every(w, rebalance)



def _point_in_time(state: pd.Series, index: pd.DatetimeIndex, lag: int, max_stale: int) -> pd.Series:
    """``state`` (one value per observation date) on each session of ``index``: an observation dated d is usable from
    the ``lag``-th session strictly after d; it is stale (NaN) once more than ``max_stale`` sessions have passed since
    the session of d (d itself, or the next session)."""
    dates = state.index.to_numpy()
    usable_pos = index.searchsorted(dates, side='right') + (lag - 1)
    obs_pos = index.searchsorted(dates, side='left')
    keep = usable_pos < len(index)
    frame = pd.DataFrame({'state': state.to_numpy()[keep], 'obs': obs_pos[keep]}, index=usable_pos[keep])
    frame = frame[~frame.index.duplicated(keep='last')]
    at = frame.reindex(np.arange(len(index))).ffill()
    age = np.arange(len(index)) - at['obs'].to_numpy()
    return pd.Series(at['state'].where(age <= max_stale).to_numpy(), index=index)


def usable_spread(spread: pd.Series, index: pd.DatetimeIndex, window: int, lag: int,
                  max_stale: int) -> pd.Series:
    """On each session of ``index``, +1 if the latest usable observation of ``spread`` is strictly above the median
    of the trailing ``window`` valid observations (itself included), 0 if not, NaN when no such observation is usable
    or it is stale (``_point_in_time``)."""
    spread = spread.dropna().sort_index()
    median = spread.rolling(window, min_periods=window).median()
    return _point_in_time((spread > median).astype(float).where(median.notna()), index, lag, max_stale)


@strategy('curve_duration')
def curve_duration(p, series='T10Y3M', window=756, publication_lag_sessions=2, max_stale_sessions=10, rebalance=21,
                   risky='IEF', safe='BIL', spread_loader=None):
    """Duration timing by the slope of the yield curve (Fama & Bliss 1987; Campbell & Shiller 1991; Cochrane &
    Piazzesi 2005): ``risky`` (IEF) at weight 1 while the FRED ``series`` (T10Y3M, 10y minus 3m) as published is
    strictly above its trailing ``window``-observation median, else ``safe`` (BIL) at weight 1, also when the signal is
    not warm or stale (``usable_spread``). A fund without a price that day gets 0 (cash). Checked every ``rebalance``
    rows."""
    from lab.data import loaders as data
    load = spread_loader or data.fred
    close = p['close']
    on = usable_spread(load(series), close.index, window, publication_lag_sessions, max_stale_sessions) == 1.0
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[risky] = on.astype(float)
    w[safe] = (~on).astype(float)
    w = w.where(close.notna(), 0.0)
    return _every(w, rebalance)


@strategy('breakeven_rotation')
def breakeven_rotation(p, series='T10YIE', lookback=63, publication_lag_sessions=2, max_stale_sessions=10,
                       rebalance=21, rising='TIP', other='IEF', series_loader=None):
    """TIPS against nominal Treasuries by the breakeven's direction (Fleckenstein, Longstaff & Lustig 2014; D'Amico,
    Kim & Wei 2018): ``rising`` (TIP) at weight 1 while the FRED ``series`` (T10YIE) as published is strictly above its
    valid observation ``lookback`` places earlier, else ``other`` (IEF) at weight 1, also when the change is not warm
    or the observation is stale (``_point_in_time``). A fund without a price that day gets 0 (cash). Checked every
    ``rebalance`` rows."""
    from lab.data import loaders as data
    s = (series_loader or data.fred)(series).dropna().sort_index()
    before = s.shift(lookback)
    up = _point_in_time((s > before).astype(float).where(before.notna()), p['close'].index,
                        publication_lag_sessions, max_stale_sessions) == 1.0
    close = p['close']
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[rising] = up.astype(float)
    w[other] = (~up).astype(float)
    w = w.where(close.notna(), 0.0)
    return _every(w, rebalance)


@strategy('credit_trend')
def credit_trend(p, series='BAA10Y', mean=126, publication_lag_sessions=2, max_stale_sessions=10, rebalance=21,
                 risky='HYG', safe='IEF', series_loader=None):
    """High yield timed by its own spread (Gilchrist & Zakrajsek 2012; Lopez-Salido, Stein & Zakrajsek 2017): ``risky``
    (HYG) at weight 1 while the FRED ``series`` (BAA10Y) as published is at or below the mean of its trailing ``mean``
    valid observations, else ``safe`` (IEF) at weight 1, also when the mean is not warm or the observation is stale
    (``_point_in_time``). A fund without a price that day gets 0 (cash). Checked every ``rebalance`` rows."""
    from lab.data import loaders as data
    s = (series_loader or data.fred)(series).dropna().sort_index()
    avg = s.rolling(mean, min_periods=mean).mean()
    calm = _point_in_time((s <= avg).astype(float).where(avg.notna()), p['close'].index,
                          publication_lag_sessions, max_stale_sessions) == 1.0
    close = p['close']
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[risky] = calm.astype(float)
    w[safe] = (~calm).astype(float)
    w = w.where(close.notna(), 0.0)
    return _every(w, rebalance)


def credit_state(spread: pd.Series, index: pd.DatetimeIndex, window: int, fall: int, lag: int,
                 max_stale: int) -> pd.Series:
    """On each session of ``index``, 1 (risk-on) if the latest usable observation of ``spread`` is strictly below the
    median of the trailing ``window`` valid observations (itself included) or strictly below the valid observation
    ``fall`` places earlier, 0 if neither, NaN when either test is not warm, or the observation is unusable or stale.
    The publication lag and staleness are ``usable_spread``'s: an observation dated d is usable from the ``lag``-th
    session strictly after d, and stale once more than ``max_stale`` sessions have passed since the session of d."""
    spread = spread.dropna().sort_index()
    median = spread.rolling(window, min_periods=window).median()
    before = spread.shift(fall)
    state = ((spread < median) | (spread < before)).astype(float).where(median.notna() & before.notna())
    return _point_in_time(state, index, lag, max_stale)


@strategy('credit_filter')
def credit_filter(p, series='BAA10Y', window=252, fall=21, publication_lag_sessions=2, max_stale_sessions=10,
                  rebalance=21, risky='SPY', safe='BIL', spread_loader=None):
    """Equity exposure by the credit spread (Fama & French 1989; Gilchrist & Zakrajsek 2012): ``risky`` (SPY) at
    weight 1 while the FRED ``series`` (BAA10Y, Moody's Baa minus the 10-year Treasury) as published is below its
    trailing ``window``-observation median or falling over ``fall`` observations (``credit_state``), else ``safe``
    (BIL) at weight 1, also when the signal is not warm or stale. A fund without a price that day gets 0 (cash).
    Checked every ``rebalance`` rows."""
    from lab.data import loaders as data
    load = spread_loader or data.fred
    close = p['close']
    on = credit_state(load(series), close.index, window, fall, publication_lag_sessions, max_stale_sessions) == 1.0
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[risky] = on.astype(float)
    w[safe] = (~on).astype(float)
    w = w.where(close.notna(), 0.0)
    return _every(w, rebalance)


def real_rate_state(rate: pd.Series, index: pd.DatetimeIndex, window: int, lag: int, max_stale: int) -> pd.Series:
    """On each session of ``index``, 1 (risk-on) if the latest usable observation of ``rate`` is strictly below the
    arithmetic mean of the trailing ``window`` valid observations (itself included), 0 if not, NaN when the mean is not
    warm, or the observation is unusable or stale. The publication lag and staleness are ``usable_spread``'s: an
    observation dated d is usable from the ``lag``-th session strictly after d, and stale once more than ``max_stale``
    sessions have passed since the session of d."""
    rate = rate.dropna().sort_index()
    mean = rate.rolling(window, min_periods=window).mean()
    state = (rate < mean).astype(float).where(mean.notna())
    dates = rate.index.to_numpy()
    usable_pos = index.searchsorted(dates, side='right') + (lag - 1)
    obs_pos = index.searchsorted(dates, side='left')
    keep = usable_pos < len(index)
    frame = pd.DataFrame({'state': state.to_numpy()[keep], 'obs': obs_pos[keep]}, index=usable_pos[keep])
    frame = frame[~frame.index.duplicated(keep='last')]
    at = frame.reindex(np.arange(len(index))).ffill()
    age = np.arange(len(index)) - at['obs'].to_numpy()
    return pd.Series(at['state'].where(age <= max_stale).to_numpy(), index=index)


@strategy('gold_real_rate')
def gold_real_rate(p, series='DFII10', window=63, publication_lag_sessions=2, max_stale_sessions=10, rebalance=21,
                   risky='GLD', safe='BIL', rate_loader=None):
    """Gold timed by the real interest rate, its opportunity cost (Erb & Harvey 2013; Barsky, Epstein, Lafont-Rubin &
    Levy 2021): ``risky`` (GLD) at weight 1 while the FRED ``series`` (DFII10, the 10-year TIPS real yield) as
    published is below its trailing ``window``-observation mean (``real_rate_state``), else ``safe`` (BIL) at weight 1,
    also when the signal is not warm or stale. A fund without a price that day gets 0 (cash). Checked every
    ``rebalance`` rows."""
    from lab.data import loaders as data
    load = rate_loader or data.fred
    close = p['close']
    on = real_rate_state(load(series), close.index, window, publication_lag_sessions, max_stale_sessions) == 1.0
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[risky] = on.astype(float)
    w[safe] = (~on).astype(float)
    w = w.where(close.notna(), 0.0)
    return _every(w, rebalance)


@strategy('dollar_em')
def dollar_em(p, series='DX-Y.NYB', window=252, publication_lag_sessions=2, max_stale_sessions=10, rebalance=21,
              risky='EEM', safe='BIL', dollar_loader=None):
    """Emerging-market equities timed by the dollar, the price of global risk-taking (Bruno & Shin 2015; Avdjiev, Du,
    Koch & Shin 2019; Lustig, Roussanov & Verdelhan 2014): ``risky`` (EEM) at weight 1 while the Yahoo ``series``
    (DX-Y.NYB, the ICE US Dollar Index) close is strictly below its trailing ``window``-observation mean, else ``safe``
    (BIL) at weight 1, also when the mean is not warm or the latest close is stale. The rule is ``real_rate_state``'s
    (below the trailing mean, used from the ``publication_lag_sessions``-th session after its date); the index is read
    here, not from the traded panel, so its own trading days never enter the panel. A fund without a price that day
    gets 0 (cash). Checked every ``rebalance`` rows."""
    from lab.data import loaders as data
    load = dollar_loader or (lambda s: data.bars(s)['close'])
    close = p['close']
    on = real_rate_state(load(series), close.index, window, publication_lag_sessions, max_stale_sessions) == 1.0
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[risky] = on.astype(float)
    w[safe] = (~on).astype(float)
    w = w.where(close.notna(), 0.0)
    return _every(w, rebalance)


@strategy('curve_sectors')
def curve_sectors(p, series='T10Y3M', window=252, publication_lag_sessions=2, max_stale_sessions=10, rebalance=21,
                  cyclicals=('XLY', 'XLI', 'XLB', 'XLF', 'XLK'), defensives=('XLP', 'XLU', 'XLV'),
                  spread_loader=None):
    """Sector tilt by the slope of the yield curve, which leads the business cycle (Estrella & Hardouvelis 1991;
    Estrella & Mishkin 1998; Conover, Jensen, Johnson & Mercer 2008): the ``cyclicals`` equal-weight while the FRED
    ``series`` (T10Y3M, 10y minus 3m) as published is strictly above its trailing ``window``-observation median
    (``usable_spread``, as ``curve_duration``), else the ``defensives`` equal-weight, also when the signal is not warm
    or stale. Any other column gets 0; a fund without a price that day gets 0 (cash). Checked every ``rebalance``
    rows."""
    from lab.data import loaders as data
    load = spread_loader or data.fred
    close = p['close']
    on = usable_spread(load(series), close.index, window, publication_lag_sessions, max_stale_sessions) == 1.0
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    for sym in cyclicals:
        w[sym] = on.astype(float) / len(cyclicals)
    for sym in defensives:
        w[sym] = (~on).astype(float) / len(defensives)
    w = w.where(close.notna(), 0.0)
    return _every(w, rebalance)


def oil_state(oil: pd.Series, index: pd.DatetimeIndex, lookback: int, hurdle: str, median_window: int,
              median_min: int, lag: int, max_stale: int) -> pd.Series:
    """On each session of ``index``, 1 (risk-on) if the latest usable ``lookback``-observation change of ``oil``,
    ``(p - p_lookback) / |p_lookback|``, is at or below the hurdle, 0 if above it, NaN when the change or the hurdle
    is not warm, or the observation is unusable or stale. ``hurdle`` is ``'zero'`` (0) or ``'median'`` (the median of
    the trailing ``median_window`` valid changes, itself included, from ``median_min`` changes on). Blank
    observations are dropped first. The lag and staleness are ``real_rate_state``'s: an observation dated d is usable
    from the ``lag``-th session strictly after d, and stale once more than ``max_stale`` sessions have passed since the
    session of d."""
    if hurdle not in ('zero', 'median'):
        raise ValueError(f"oil_state: hurdle must be 'zero' or 'median', not {hurdle!r}")
    oil = oil.dropna().sort_index()
    before = oil.shift(lookback)
    change = (oil - before) / before.abs()
    if hurdle == 'zero':
        bar = pd.Series(0.0, index=oil.index).where(change.notna())
    else:
        bar = change.rolling(median_window, min_periods=median_min).median()
    state = (change <= bar).astype(float).where(change.notna() & bar.notna())
    dates = oil.index.to_numpy()
    usable_pos = index.searchsorted(dates, side='right') + (lag - 1)
    obs_pos = index.searchsorted(dates, side='left')
    keep = usable_pos < len(index)
    frame = pd.DataFrame({'state': state.to_numpy()[keep], 'obs': obs_pos[keep]}, index=usable_pos[keep])
    frame = frame[~frame.index.duplicated(keep='last')]
    at = frame.reindex(np.arange(len(index))).ffill()
    age = np.arange(len(index)) - at['obs'].to_numpy()
    return pd.Series(at['state'].where(age <= max_stale).to_numpy(), index=index)


@strategy('oil_shock')
def oil_shock(p, series='DCOILWTICO', hurdle='zero', lookback=21, median_window=1260, median_min=252,
              publication_lag_sessions=5, max_stale_sessions=15, rebalance=21, risky='SPY', safe='BIL',
              oil_loader=None):
    """Stocks timed by last month's oil change, which investors under-react to (Driesprong, Jacobsen & Maat 2008;
    Narayan & Gupta 2015): ``risky`` (SPY) at weight 1 unless the FRED ``series`` (DCOILWTICO, WTI spot) changed by
    more than the ``hurdle`` over its latest ``lookback`` observations (``oil_state``), else ``safe`` (BIL) at weight 1,
    also when the signal is not warm or stale. Oil is read here, not from the traded panel, so its own days never enter
    the panel. A fund without a price that day gets 0 (cash). Checked every ``rebalance`` rows."""
    from lab.data import loaders as data
    load = oil_loader or data.fred
    close = p['close']
    on = oil_state(load(series), close.index, lookback, hurdle, median_window, median_min,
                   publication_lag_sessions, max_stale_sessions) == 1.0
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[risky] = on.astype(float)
    w[safe] = (~on).astype(float)
    w = w.where(close.notna(), 0.0)
    return _every(w, rebalance)


@strategy('sector_52w_high')
def sector_52w_high(p, window=252, top=3, rebalance=21):
    """Sector rotation on the 52-week-high anchor (George & Hwang 2004; Li & Yu 2012): the ``top`` funds by nearness,
    close over the highest close of the trailing ``window`` sessions (today included), at 1/``top`` each, the rest 0.
    Ties (several funds at a new high) go to the alphabetically first. A fund without ``window`` closes or without a
    price that day is not ranked; with fewer than ``top`` ranked the unfilled slots are cash. Checked every
    ``rebalance`` rows."""
    close = p['close']
    cols = sorted(close.columns)
    near = close[cols] / close[cols].rolling(window, min_periods=window).max()
    near = near.where(_eligible(close[cols], window))
    rank = near.rank(axis=1, ascending=False, method='first')
    w = (rank <= top).astype(float) / top
    return _every(w[close.columns], rebalance)


def residual_momentum(close: pd.DataFrame, market: str = 'SPY', regression: int = 756, lookback: int = 252,
                      skip: int = 21) -> pd.DataFrame:
    """Per row t and fund: the volatility-scaled 12-1 month residual return (Blitz, Huij & Martens 2011). beta_t and
    alpha_t are the OLS slope and intercept of the fund's daily return on ``market``'s over the ``regression`` rows
    ending at t (all needed); over the returns of rows t-``lookback``+1 .. t-``skip``, e = r - alpha_t - beta_t x m and
    the score is sum(e) / std(e) (ddof 1). NaN until warm."""
    funds = [c for c in close.columns if c != market]
    r = close[funds].pct_change(fill_method=None)
    m = close[market].pct_change(fill_method=None)
    roll = lambda x: x.rolling(regression, min_periods=regression)  # noqa: E731
    beta = roll(r).cov(m).div(roll(m).var(), axis=0)
    alpha = roll(r).mean() - beta.mul(roll(m).mean(), axis=0)
    n = lookback - skip
    win = lambda x: x.rolling(n, min_periods=n).sum().shift(skip)  # noqa: E731
    s_r, s_rr = win(r), win(r * r)
    s_m, s_mm = win(m), win(m * m)
    s_rm = win(r.mul(m, axis=0))
    sum_e = s_r - n * alpha - beta.mul(s_m, axis=0)
    sum_x = s_r - beta.mul(s_m, axis=0)
    sum_x2 = s_rr - 2 * beta * s_rm + beta.pow(2).mul(s_mm, axis=0)
    var = (sum_x2 - sum_x.pow(2) / n) / (n - 1)
    return sum_e / np.sqrt(var.where(var > 0))


@strategy('sector_residual_momentum')
def sector_residual_momentum(p, top=3, market='SPY', regression=756, lookback=252, skip=21, rebalance=21):
    """Sector rotation on residual momentum (Blitz, Huij & Martens 2011): the ``top`` funds by ``residual_momentum``
    against ``market`` at 1/``top`` each, the rest 0; ``market`` is the regressor only and gets 0. Ties go to the
    alphabetically first. A fund without a score or without a price that day is not ranked; with fewer than ``top``
    ranked the unfilled slots are cash. Checked every ``rebalance`` rows."""
    close = p['close']
    score = residual_momentum(close, market, regression, lookback, skip)
    cols = sorted(score.columns)
    score = score[cols].where(close[cols].notna())
    rank = score.rank(axis=1, ascending=False, method='first')
    w = (rank <= top).astype(float) / top
    w[market] = 0.0
    return _every(w[close.columns], rebalance)


@strategy('bond_equity_xmom')
def bond_equity_xmom(p, arm='equity', lookback=252, rebalance=21, equity='SPY', bond='IEF', cash='BIL'):
    """Cross-asset time-series momentum (Pitkajarvi, Suominen & Vaittinen 2020): past bond returns predict stocks with
    a positive sign, past stock returns predict bonds with a negative sign. Excess return = trailing ``lookback``-row
    return minus ``cash``'s. Equity leg: ``equity`` when its and ``bond``'s excess returns are both > 0, else ``cash``.
    Bond leg: ``bond`` when its excess return is > 0 and ``equity``'s is not, else ``cash``. ``arm`` 'equity' holds the
    equity leg, 'both' half of each. All ``cash`` until every fund has ``lookback`` past closes and a price that day;
    a fund without a price gets 0. Checked every ``rebalance`` rows."""
    close = p['close']
    ret = close[[equity, bond, cash]] / close[[equity, bond, cash]].shift(lookback) - 1
    ready = ret.notna().all(axis=1)
    ex_eq = ret[equity] - ret[cash]
    ex_bd = ret[bond] - ret[cash]
    eq_on = ready & (ex_eq > 0) & (ex_bd > 0)
    bd_on = ready & (ex_bd > 0) & ~(ex_eq > 0)
    share = {'equity': 1.0, 'both': 0.5}[arm]
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[equity] = share * eq_on.astype(float)
    w[cash] = share * (~eq_on).astype(float)
    if arm == 'both':
        w[bond] = 0.5 * bd_on.astype(float)
        w[cash] += 0.5 * (~bd_on).astype(float)
    w = w.where(close.notna(), 0.0)
    return _every(w, rebalance)


def growth_weak(unemp: pd.Series, index: pd.DatetimeIndex, release_day: int = 12, months: int = 12,
                change: bool = False) -> pd.Series:
    """Per row of ``index``: True while the latest usable monthly ``unemp`` observation is strictly above the mean of
    the latest ``months`` usable ones (itself included) and, with ``change``, strictly above its value 12 months
    earlier (False when that month is missing). The observation dated the 1st of month M is usable from the first row
    on or after day ``release_day`` of M+1. Blank observations are dropped; False until warm."""
    s = unemp.dropna().astype(float)
    weak = s > s.rolling(months, min_periods=months).mean()
    if change:
        year_ago = s.reindex(s.index - pd.DateOffset(years=1))
        weak &= s.to_numpy() > year_ago.to_numpy()
    avail = s.index + pd.offsets.MonthBegin(1) + pd.Timedelta(days=release_day - 1)
    pos = np.searchsorted(avail, index, side='right') - 1  # latest observation already released on each row
    vals = weak.to_numpy()
    return pd.Series(np.where(pos >= 0, vals[np.clip(pos, 0, None)], False), index=index)


@strategy('growth_trend')
def growth_trend(p, growth='level', series='UNRATENSA', release_day=12, average_months=12, sma=210, rebalance=21,
                 risky='SPY', safe='BIL', unemp_loader=None):
    """Growth-trend timing (Philosophical Economics 2016; Faber 2007): ``safe`` at 1.0 while ``risky`` closes strictly
    below its trailing ``sma``-close mean AND the unemployment rate is weak (``growth_weak``; ``growth``
    'level_and_change' also requires it up on the year), else ``risky`` at 1.0. A fund without a price gets 0 (cash).
    Checked every ``rebalance`` rows."""
    from lab.data import loaders as data
    load = unemp_loader or data.fred
    close = p['close']
    mean = close[risky].rolling(sma, min_periods=sma).mean()
    trend_weak = (close[risky] < mean) & mean.notna()
    weak = growth_weak(load(series), close.index, release_day, average_months,
                       change={'level': False, 'level_and_change': True}[growth])
    off = trend_weak & weak
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[risky] = (~off).astype(float)
    w[safe] = off.astype(float)
    w = w.where(close.notna(), 0.0)
    return _every(w, rebalance)


@strategy('auction_cycle')
def auction_cycle(p, window=5, risky='IEF', safe='BIL', auctions=None):
    """The Treasury auction cycle (Lou, Yan & Zhang 2013): ``safe`` (BIL) at 1.0 over the ``window`` sessions ending at
    each auction day, else ``risky`` (IEF) at 1.0. Auction days are scheduled in advance, so the target for a session
    is set at the prior close, as ``pre_fomc`` does. ``auctions`` defaults to the committed snapshot of nominal 10-year
    note auction days; one that is not a session of the panel is skipped. A fund without a price gets 0 (cash)."""
    if auctions is None:
        import json
        snap = DATA_SNAPSHOTS / 'treasury_10y_auctions.json'
        auctions = [a['auction_date'] for a in json.loads(snap.read_text())['auctions']]
    close = p['close']
    idx = close.index
    out = np.zeros(len(idx), dtype=bool)
    for i in np.flatnonzero(idx.isin(pd.DatetimeIndex(pd.to_datetime(list(auctions))))):
        out[max(i - window + 1, 0):i + 1] = True
    held_out = pd.Series(out, index=idx).shift(-1, fill_value=False)   # decided at the prior close
    w = pd.DataFrame(0.0, index=idx, columns=close.columns)
    w[safe], w[risky] = held_out.astype(float), (~held_out).astype(float)
    return w.where(close.notna(), 0.0)


@strategy('correlation_hedge')
def correlation_hedge(p, lookback=252, equity='SPY', bond='IEF', safe='BIL', equity_weight=0.6, rebalance=21):
    """A 60/40 whose bond leg hedges only while it can (Campbell, Pflueger & Viceira 2020; Ilmanen 2003): ``equity``
    (SPY) at ``equity_weight`` always; the rest in ``bond`` (IEF) while the correlation of the two funds' daily
    close-to-close returns over the latest ``lookback`` sessions is at or below 0, in ``safe`` (BIL) while it is
    strictly above 0, and in ``bond`` before the correlation is warm. A fund without a price that day gets 0 (cash).
    Checked every ``rebalance`` rows."""
    close = p['close']
    r = close[[equity, bond]].pct_change(fill_method=None)
    corr = r[equity].rolling(lookback, min_periods=lookback).corr(r[bond])
    positive = corr > 0                       # NaN (not warm) compares False: the bond leg
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[equity] = equity_weight
    w[bond] = (1 - equity_weight) * (~positive).astype(float)
    w[safe] = (1 - equity_weight) * positive.astype(float)
    w = w.where(close.notna(), 0.0)
    return _every(w, rebalance)


FED_SPLICE = '2008-12-16'   # DFEDTAR ends 2008-12-15; DFEDTARU (the range's upper bound) starts here


def fed_target(load) -> pd.Series:
    """The FOMC federal funds target as one daily series: FRED DFEDTAR before ``FED_SPLICE``, DFEDTARU from it."""
    old, new = load('DFEDTAR').dropna(), load('DFEDTARU').dropna()
    splice = pd.Timestamp(FED_SPLICE)   # pandas 3.1 refuses a string against an empty (object) index
    old.index, new.index = pd.DatetimeIndex(old.index), pd.DatetimeIndex(new.index)
    return pd.concat([old[old.index < splice], new[new.index >= splice]]).sort_index()


def policy_state(target: pd.Series, index: pd.DatetimeIndex, lag: int) -> pd.Series:
    """On each session of ``index``, 1 (easing) if the latest usable change in ``target`` was a cut, 0 (tightening)
    if it was a hike, NaN before the first usable change. A change is an observation that differs from the previous
    one; it is usable from the ``lag``-th session strictly after its date (``_point_in_time``) and never goes stale."""
    target = target.dropna().sort_index()
    step = target.diff()
    step = step[step.notna() & (step != 0)]
    return _point_in_time((step < 0).astype(float), index, lag, len(index))


@strategy('fed_stance')
def fed_stance(p, risky='SPY', safe='IEF', lag_sessions=2, target_loader=None):
    """Equity exposure by the direction of Fed policy (Jensen, Mercer & Johnson 1996; Thorbecke 1997): ``risky`` (SPY)
    at weight 1 while the latest usable change in the federal funds target was a cut (``policy_state``), else ``safe``
    (IEF or BIL) at weight 1, also before the first usable change. A fund without a price that day gets 0 (cash).
    Checked every session: changes are rare."""
    from lab.data import loaders as data
    close = p['close']
    easing = policy_state(fed_target(target_loader or data.fred), close.index, lag_sessions) == 1.0
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[risky] = easing.astype(float)
    w[safe] = (~easing).astype(float)
    return w.where(close.notna(), 0.0)


@strategy('factor_momentum')
def factor_momentum(p, lookback=252, factors=('MTUM', 'QUAL', 'USMV', 'VLUE', 'SIZE'), market='SPY', hurdle='BIL',
                    rebalance=21):
    """Factor timing by each factor's own momentum (Ehsani & Linnainmaa 2022; Gupta & Kelly 2019): each of ``factors``
    has a slot of weight 1/len(factors) that holds the factor fund while its total return over the latest ``lookback``
    sessions (close to close) is strictly above ``hurdle``'s (BIL) over the same sessions, else ``market`` (SPY). A
    slot whose fund is not warm or has no price holds ``market``; ``hurdle`` is never held. Checked every
    ``rebalance`` rows."""
    close = p['close']
    factors = list(factors)
    past = close.pct_change(lookback, fill_method=None)
    on = past[factors].gt(past[hurdle], axis=0) & close[factors].notna()   # NaN (not warm) compares False
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    share = 1.0 / len(factors)
    w[factors] = on.astype(float) * share
    w[market] = (~on).sum(axis=1) * share
    w = w.where(close.notna(), 0.0)
    return _every(w, rebalance)


HASHRATE_SNAPSHOT = DATA_SNAPSHOTS / 'coinmetrics' / 'btc_HashRate.csv'


def btc_hashrate() -> pd.Series:
    """Coin Metrics' daily btc HashRate (TH/s) by UTC date, from the committed snapshot."""
    s = pd.read_csv(HASHRATE_SNAPSHOT, index_col='date', parse_dates=['date'])['HashRate']
    return s.dropna().sort_index()


def ribbon_up(hashrate: pd.Series, index: pd.DatetimeIndex, fast: int, slow: int, lag_days: int) -> pd.Series:
    """On each day of ``index``: 1 while the ``fast``-value average of ``hashrate`` is at or above the ``slow``-value
    average, 0 while below, NaN before both are warm. A value dated d is used from day d + ``lag_days``; a day
    without a new value carries the last one."""
    h = hashrate.dropna().sort_index()
    f, s = h.rolling(fast, min_periods=fast).mean(), h.rolling(slow, min_periods=slow).mean()
    up = (f >= s).astype(float).where(s.notna())
    up.index = up.index + pd.Timedelta(days=lag_days)
    return up.reindex(up.index.union(index)).ffill().reindex(index)


@strategy('hash_ribbons')
def hash_ribbons(p, variant='filter', fast=30, slow=60, price_fast=10, price_slow=20, lag_days=2, asset='BTC/USD',
                 hash_loader=None):
    """Bitcoin hash ribbons (Edwards 2019): ``filter`` holds ``asset`` at weight 1 except while the ``fast``-day
    average hash rate is below the ``slow``-day one (``ribbon_up`` 0, miner capitulation) and before it is warm;
    ``edwards`` enters on the first day, from a recovery cross (below, then at or above) on, on which the
    ``price_fast``-day average close is above the ``price_slow``-day one, and exits to cash on the next day the
    ribbon is below. Checked every day."""
    close = p['close']
    up = ribbon_up((hash_loader or btc_hashrate)(), close.index, fast, slow, lag_days)
    if variant == 'filter':
        hold = (up == 1.0).to_numpy()
    elif variant == 'edwards':
        px = close[asset]
        price_ok = (px.rolling(price_fast, min_periods=price_fast).mean()
                    > px.rolling(price_slow, min_periods=price_slow).mean()).to_numpy()
        hold, holding, armed, prev = np.zeros(len(up), dtype=bool), False, False, np.nan
        for i, u in enumerate(up.to_numpy()):
            if np.isnan(u) or u == 0.0:
                holding, armed = False, False
            elif not holding:
                armed = armed or prev == 0.0
                if armed and price_ok[i]:
                    holding, armed = True, False
            hold[i], prev = holding, u
    else:
        raise ValueError(f'hash_ribbons: unknown variant {variant!r}')
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[asset] = hold.astype(float)
    return w.where(close.notna(), 0.0)


def released(flags: pd.Series, index: pd.DatetimeIndex, release_day: int) -> pd.Series:
    """Per row of ``index``: the latest monthly ``flags`` value already released (the observation dated the 1st of
    month M is usable from the first row on or after day ``release_day`` of M+1); False before the first."""
    avail = flags.index + pd.offsets.MonthBegin(1) + pd.Timedelta(days=release_day - 1)
    pos = np.searchsorted(avail, index, side='right') - 1
    vals = flags.to_numpy(dtype=bool)
    return pd.Series(np.where(pos >= 0, vals[np.clip(pos, 0, None)], False), index=index)



def gloomy(sentiment: pd.Series, window: int) -> pd.Series:
    """Per monthly observation: True while ``sentiment`` is strictly below the median of its trailing ``window`` valid
    values (itself included); False before the median is warm. Blank rows are dropped first."""
    s = sentiment.dropna().sort_index()
    median = s.rolling(window, min_periods=window).median()
    return (s < median) & median.notna()


@strategy('sentiment_contrarian')
def sentiment_contrarian(p, window=60, series='UMCSENT', release_day=2, rebalance=21, equity='SPY', bond='IEF',
                         equity_weight=0.6, macro_loader=None):
    """Contrarian household sentiment (Fisher & Statman 2000; Baker & Wurgler 2006): ``equity`` (SPY) at weight 1
    while the latest released monthly ``series`` (FRED UMCSENT) is below its trailing ``window``-value median
    (``gloomy``, released from day ``release_day`` of the next month), else ``equity_weight`` in SPY and the rest in
    ``bond`` (IEF), also before the median is warm. A fund without a price that day gets 0 (cash). Checked every
    ``rebalance`` rows."""
    from lab.data import loaders as data
    close = p['close']
    on = released(gloomy((macro_loader or data.fred)(series), window), close.index, release_day)
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[equity] = np.where(on, 1.0, equity_weight)
    w[bond] = np.where(on, 0.0, 1 - equity_weight)
    w = w.where(close.notna(), 0.0)
    return _every(w, rebalance)

def growth_down(unemp: pd.Series, months: int = 12) -> pd.Series:
    """Per observation month: the mean of the latest ``months`` observations is strictly above the same mean as of 12
    months earlier (blank observations dropped; False when either mean is missing)."""
    s = unemp.dropna().astype(float)
    mean = s.rolling(months, min_periods=months).mean()
    before = mean.reindex(s.index - pd.DateOffset(years=1), method='ffill').to_numpy()
    return pd.Series(mean.to_numpy() > before, index=s.index)


def inflation_down(cpi: pd.Series) -> pd.Series:
    """Per observation month: year-on-year inflation strictly below its value 12 months earlier (False when either
    figure is missing)."""
    s = cpi.dropna().astype(float)
    year_ago = lambda x: x.reindex(x.index - pd.DateOffset(years=1)).to_numpy()  # noqa: E731
    yoy = pd.Series(s.to_numpy() / year_ago(s) - 1, index=s.index)
    return pd.Series(yoy.to_numpy() < year_ago(yoy), index=s.index)


@strategy('macro_momentum_duration')
def macro_momentum_duration(p, need='either', growth_series='UNRATENSA', inflation_series='CPIAUCNS',
                            growth_release_day=12, inflation_release_day=20, rebalance=21, risky='IEF', safe='BIL',
                            macro_loader=None):
    """Macro momentum for duration (Brooks 2017; Hurst, Ooi & Pedersen 2017): ``risky`` (IEF) at 1.0 while growth
    momentum (``growth_down`` on the unemployment rate) and/or inflation momentum (``inflation_down`` on CPI) is down,
    each print used only after its release (``released``); ``need`` 'either' or 'both'; else ``safe`` at 1.0. A fund
    without a price gets 0 (cash). Checked every ``rebalance`` rows."""
    from lab.data import loaders as data
    load = macro_loader or data.fred
    close = p['close']
    g = released(growth_down(load(growth_series)), close.index, growth_release_day)
    i = released(inflation_down(load(inflation_series)), close.index, inflation_release_day)
    on = {'either': g | i, 'both': g & i}[need]
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[risky], w[safe] = on.astype(float), (~on).astype(float)
    return _every(w.where(close.notna(), 0.0), rebalance)


def inflation_up(cpi: pd.Series) -> pd.Series:
    """Per observation month: year-on-year inflation strictly above its value 12 months earlier (False when either
    figure is missing)."""
    s = cpi.dropna().astype(float)
    year_ago = lambda x: x.reindex(x.index - pd.DateOffset(years=1)).to_numpy()  # noqa: E731
    yoy = pd.Series(s.to_numpy() / year_ago(s) - 1, index=s.index)
    return pd.Series(yoy.to_numpy() > year_ago(yoy), index=s.index)


@strategy('inflation_commodities')
def inflation_commodities(p, filter='none', series='CPIAUCNS', release_day=20, sma=210, rebalance=21, risky='DBC',
                          safe='BIL', macro_loader=None):
    """Inflation momentum for commodities (Brooks 2017; Gorton & Rouwenhorst 2006): ``risky`` (DBC) at 1.0 while CPI
    inflation momentum is up (``inflation_up``, each print used only after its release, ``released``) and, for
    ``filter`` 'trend', ``risky``'s close is strictly above the mean of its latest ``sma`` closes; else ``safe`` at
    1.0. A fund without a price gets 0 (cash). Checked every ``rebalance`` rows."""
    from lab.data import loaders as data
    close = p['close']
    on = released(inflation_up((macro_loader or data.fred)(series)), close.index, release_day)
    if filter == 'trend':
        px = close[risky].dropna()
        up = (px > px.rolling(sma, min_periods=sma).mean()).reindex(close.index, fill_value=False)
        on = on & up
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[risky], w[safe] = on.astype(float), (~on).astype(float)
    return _every(w.where(close.notna(), 0.0), rebalance)


COT_SNAPSHOTS = DATA_SNAPSHOTS / 'cftc'


def cot_positions(code: str) -> pd.DataFrame:
    """Producer/merchant futures-only positions of one CFTC contract market code, by report (as-of Tuesday) date, from
    the committed snapshot of CFTC's disaggregated archive (lab/research/studies/cftc_disagg_fetch.py)."""
    return pd.read_csv(COT_SNAPSHOTS / f'disagg_{code}.csv', index_col='date', parse_dates=['date'],
                       dtype={'market': str}).sort_index()


def hedging_on(pos: pd.DataFrame, index: pd.DatetimeIndex, window: int, release_lag_days: int) -> pd.Series:
    """Per session of ``index``: True while the latest usable producer/merchant net short share, (short - long) /
    (short + long), is strictly above the median of the latest ``window`` usable reports including itself. A report
    dated T is usable from the first session strictly after T + ``release_lag_days`` days; False before ``window``
    reports exist."""
    long, short = pos['prod_merc_long_all'], pos['prod_merc_short_all']
    total = long + short
    share = ((short - long) / total).where(total > 0).dropna()
    on = (share > share.rolling(window, min_periods=window).median()).astype(float)
    at = np.searchsorted(index.values, (share.index + pd.Timedelta(days=release_lag_days)).values, side='right')
    state = pd.Series(np.nan, index=index)
    for i, v in zip(at, on.to_numpy()):
        if i < len(index):
            state.iloc[i] = v  # a later report landing on the same session wins
    return state.ffill().fillna(0.0).astype(bool)


@strategy('cot_hedging_pressure')
def cot_hedging_pressure(p, codes=None, window=156, release_lag_days=3, rebalance=5, safe='BIL', loader=None):
    """Hedging pressure (Keynes 1930; de Roon, Nijman & Veld 2000; Bessembinder 1992): each ETF in ``codes`` (ETF ->
    CFTC contract market code) has a fixed 1/len(codes) slot, holding the ETF while ``hedging_on`` for its market and
    the ETF has a price that day, else ``safe``. A fund without a price gets 0 (cash). Checked every ``rebalance``
    rows."""
    close = p['close']
    load = loader or cot_positions
    slot = 1.0 / len(codes)
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    for etf, code in codes.items():
        on = hedging_on(load(code), close.index, window, release_lag_days) & close[etf].notna()
        w[etf] = slot * on.astype(float)
        w[safe] += slot * (~on).astype(float)
    return _every(w.where(close.notna(), 0.0), rebalance)


def net_liquidity(walcl: pd.Series, tga: pd.Series, rrp: pd.Series) -> pd.Series:
    """Fed net liquidity in billions on each WALCL Wednesday: total assets (millions, /1000) minus the Treasury General
    Account minus overnight reverse repo on that day (no RRP value counts as 0). A Wednesday without a TGA value has
    none."""
    days = walcl.index
    return (walcl / 1000 - tga.reindex(days) - rrp.reindex(days).fillna(0.0)).dropna()


def liquidity_up(net: pd.Series, index: pd.DatetimeIndex, lookback: int, release_lag_days: int) -> pd.Series:
    """Per session of ``index``: True while the latest usable net liquidity is strictly above the value on the
    Wednesday ``lookback`` weeks before it (missing -> False). The figure for Wednesday W is usable from the first
    session strictly after W + ``release_lag_days`` days."""
    prior = net.reindex(net.index - pd.Timedelta(weeks=lookback)).to_numpy()
    up = (net.to_numpy() > prior).astype(float)  # NaN prior compares False
    at = np.searchsorted(index.values, (net.index + pd.Timedelta(days=release_lag_days)).values, side='right')
    state = pd.Series(np.nan, index=index)
    for i, v in zip(at, up):
        if i < len(index):
            state.iloc[i] = v
    return state.ffill().fillna(0.0).astype(bool)


@strategy('net_liquidity')
def net_liquidity_timing(p, lookback=13, release_lag_days=1, rebalance=5, risky='SPY', safe='BIL', macro_loader=None):
    """Fed net liquidity timing (the rule shared on finance X since 2020): ``risky`` at 1.0 while ``liquidity_up``
    (WALCL - WTREGEN - RRPONTSYD over ``lookback`` weeks, each Wednesday used after its Thursday release), else
    ``safe`` at 1.0. A fund without a price gets 0 (cash). Checked every ``rebalance`` rows."""
    from lab.data import loaders as data
    load = macro_loader or data.fred
    close = p['close']
    on = liquidity_up(net_liquidity(load('WALCL'), load('WTREGEN'), load('RRPONTSYD')), close.index, lookback,
                      release_lag_days)
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[risky], w[safe] = on.astype(float), (~on).astype(float)
    return _every(w.where(close.notna(), 0.0), rebalance)


COINMETRICS_SNAPSHOTS = DATA_SNAPSHOTS / 'coinmetrics'


def coinmetrics(asset: str, metric: str) -> pd.Series:
    """One Coin Metrics community daily metric from its committed snapshot (lab/research/studies/coinmetrics_fetch.py), blanks
    dropped."""
    path = COINMETRICS_SNAPSHOTS / f'{asset}_{metric}.csv'
    return pd.read_csv(path, index_col='date', parse_dates=['date'])[metric].dropna().sort_index()


@strategy('mvrv_valuation')
def mvrv_valuation(p, exit_quantile=0.8, window=1461, lag_days=2, asset='BTC/USD', mvrv_loader=None):
    """Bitcoin MVRV valuation (Mahmudov & Puell 2018): hold ``asset`` at weight 1; move to cash on the first day the
    latest usable MVRV (the value dated d used from day d + ``lag_days``, last value carried) is strictly above the
    ``exit_quantile`` quantile of its latest ``window`` valid values, and back on the first day it is strictly below
    their median. Before the window is warm: hold. Checked every day."""
    close = p['close']
    m = mvrv_loader() if mvrv_loader else coinmetrics('btc', 'CapMVRVCur')
    hi = m.rolling(window, min_periods=window).quantile(exit_quantile)
    mid = m.rolling(window, min_periods=window).median()
    sig = pd.DataFrame({'m': m, 'hi': hi, 'mid': mid})
    sig.index = sig.index + pd.Timedelta(days=lag_days)
    sig = sig.reindex(sig.index.union(close.index)).ffill().reindex(close.index)
    hold, holding = np.ones(len(close)), True
    for i, (v, h, md) in enumerate(sig[['m', 'hi', 'mid']].to_numpy()):
        if not np.isnan(h):
            if holding and v > h:
                holding = False
            elif not holding and v < md:
                holding = True
        hold[i] = holding
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[asset] = hold
    return w.where(close.notna(), 0.0)


def _lagged(values: pd.Series, index: pd.DatetimeIndex, lag_days: int) -> pd.Series:
    """``values`` (by date) as seen on each day of ``index``: the value dated d from day d + ``lag_days``, last carried."""
    shifted = values.copy()
    shifted.index = shifted.index + pd.Timedelta(days=lag_days)
    return shifted.reindex(shifted.index.union(index)).ffill().reindex(index)


def combined_stablecoin_supply(usdt: pd.Series, usdc: pd.Series) -> pd.Series:
    """USDT plus USDC supply on each USDT day: USDC is 0 before its first value and carries its last value after."""
    usdc = usdc.reindex(usdc.index.union(usdt.index)).ffill().reindex(usdt.index).fillna(0.0)
    return usdt + usdc


@strategy('stablecoin_supply')
def stablecoin_supply(p, window=28, lag_days=2, asset='BTC/USD', supply_loader=None):
    """Stablecoin issuance (Griffin & Shams 2020): ``asset`` at weight 1 while the latest usable combined USDT + USDC
    supply (``combined_stablecoin_supply``, used ``lag_days`` late) is strictly above the supply dated ``window`` days
    before it, else cash. Checked every day."""
    close = p['close']
    usdt, usdc = supply_loader() if supply_loader else (coinmetrics('usdt', 'SplyCur'), coinmetrics('usdc', 'SplyCur'))
    supply = combined_stablecoin_supply(usdt, usdc)
    prior = supply.reindex(supply.index - pd.Timedelta(days=window)).to_numpy()
    up = pd.Series((supply.to_numpy() > prior).astype(float), index=supply.index)  # NaN prior compares False
    on = _lagged(up, close.index, lag_days).fillna(0.0)
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[asset] = on
    return w.where(close.notna(), 0.0)


@strategy('network_growth')
def network_growth(p, slow=365, fast=7, lag_days=2, asset='BTC/USD', address_loader=None):
    """Network growth (Liu & Tsyvinski 2021): ``asset`` at weight 1 while the ``fast``-day average of BTC active
    addresses (Coin Metrics AdrActCnt, used ``lag_days`` late) is strictly above its ``slow``-day average, else cash;
    cash before ``slow`` values exist. Checked every day."""
    close = p['close']
    a = address_loader() if address_loader else coinmetrics('btc', 'AdrActCnt')
    f, s = a.rolling(fast, min_periods=fast).mean(), a.rolling(slow, min_periods=slow).mean()
    up = (f > s).astype(float).where(s.notna(), 0.0)
    on = _lagged(up, close.index, lag_days).fillna(0.0)
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[asset] = on
    return w.where(close.notna(), 0.0)


@strategy('us_m2')
def us_m2(p, lookback=3, release_day=25, asset='BTC/USD', macro_loader=None):
    """'Bitcoin follows M2' (shared on X): ``asset`` at weight 1 while the latest usable US M2 (FRED M2SL, monthly;
    month m used from day ``release_day`` of month m+1) is strictly above the value dated ``lookback`` months before
    it, else cash. Checked every day."""
    from lab.data import loaders as data
    m2 = (macro_loader or data.fred)('M2SL').dropna()
    prior = m2.reindex(m2.index - pd.DateOffset(months=lookback)).to_numpy()
    up = pd.Series((m2.to_numpy() > prior).astype(float), index=m2.index)  # NaN prior compares False
    up.index = up.index + pd.DateOffset(months=1) + pd.Timedelta(days=release_day - 1)
    close = p['close']
    on = _lagged(up, close.index, 0).fillna(0.0)
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[asset] = on
    return w.where(close.notna(), 0.0)


COINBASE_SNAPSHOT = DATA_SNAPSHOTS / 'coinbase' / 'btc_usd_daily.csv'


def coinbase_close() -> pd.Series:
    """Coinbase Exchange BTC-USD daily closes by UTC day, from the committed snapshot (queue row 51)."""
    df = pd.read_csv(COINBASE_SNAPSHOT, parse_dates=['date'])
    return df.set_index('date')['close'].astype(float).sort_index()


@strategy('coinbase_premium')
def coinbase_premium(p, window=7, lag_days=0, asset='BTC/USD', coinbase_loader=None):
    """The 'Coinbase premium' (shared on X): ``asset`` at weight 1 while the mean of the last ``window`` daily
    premiums (Coinbase BTC-USD close / ``asset`` close - 1; all ``window`` must exist) is strictly above 0, used
    ``lag_days`` late, else cash. Checked every day."""
    close = p['close']
    cb = (coinbase_loader or coinbase_close)()
    prem = (cb.reindex(close.index) / close[asset] - 1.0)
    up = (prem.rolling(window, min_periods=window).mean() > 0).astype(float)
    on = _lagged(up, close.index, lag_days).fillna(0.0)
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[asset] = on
    return w.where(close.notna(), 0.0)


@strategy('eth_btc_rotation')
def eth_btc_rotation(p, window=50, risky='ETH/USD', base='BTC/USD'):
    """ETH/BTC rotation ('altseason' charts on X): ``risky`` at weight 1 while the ``risky``/``base`` close ratio is
    strictly above its ``window``-day mean (today included; all must exist), else ``base`` at weight 1. A coin without
    a price gets 0 (cash). Checked every day."""
    close = p['close']
    ratio = close[risky] / close[base]
    on = (ratio > ratio.rolling(window, min_periods=window).mean()).astype(float)
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[risky], w[base] = on, 1.0 - on
    return w.where(close.notna(), 0.0)


@strategy('crypto_signal_equity')
def crypto_signal_equity(p, window=50, signal='BTC/USD', risky='QQQ', safe='BIL'):
    """'Bitcoin leads the Nasdaq' (shared on X): ``risky`` at weight 1 while the ``signal`` close is strictly above its
    ``window``-session mean (today included; all must exist), else ``safe`` at weight 1. A fund without a price gets 0
    (cash). Checked every session. ``signal = risky`` gives the fund's own trend rule (the row's comparator)."""
    close = p['close']
    s = close[signal]
    on = (s > s.rolling(window, min_periods=window).mean()).astype(float)
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[risky], w[safe] = on, 1.0 - on
    return w.where(close.notna(), 0.0)


@strategy('crypto_signal_equity_yahoo')
def crypto_signal_equity_yahoo(p, window=50, signal='BTC-USD', risky='QQQ', safe='BIL', signal_loader=None):
    """``crypto_signal_equity`` with a signal that is not a panel symbol (Yahoo BTC-USD before Binance exists, queue
    row 55): its daily closes are loaded and aligned to the ETF sessions (the bar dated on the session's date, else
    the last earlier one), so weekends never become flat ETF days. A ``signal`` already in the panel is used as is."""
    close = p['close']
    if signal not in close.columns:
        from lab.data import loaders as data
        raw = (signal_loader or (lambda s: data.bars(s)['close']))(signal).dropna()
        close = close.copy()
        close[signal] = raw.reindex(raw.index.union(close.index)).ffill().reindex(close.index)
    w = crypto_signal_equity({**p, 'close': close}, window=window, signal=signal, risky=risky, safe=safe)
    return w[p['close'].columns]


FEAR_GREED_SNAPSHOT = DATA_SNAPSHOTS / 'alternative_me' / 'fear_greed.csv'


def fear_greed() -> pd.Series:
    """alternative.me Crypto Fear & Greed Index by UTC day, from the committed snapshot (queue row 57)."""
    df = pd.read_csv(FEAR_GREED_SNAPSHOT, parse_dates=['date'])
    return df.set_index('date')['value'].astype(float).sort_index()


def greed_state(values: pd.Series, exit_above: float, reenter_below: float) -> pd.Series:
    """1.0 (in) or 0.0 (out) per calendar day from the first value: in until a value is strictly above ``exit_above``,
    then out until one is strictly below ``reenter_below``. A missing day carries the last value."""
    v = values.reindex(pd.date_range(values.index[0], values.index[-1], freq='D')).ffill()
    state, inside = [], True
    for x in v.to_numpy():
        if inside and x > exit_above:
            inside = False
        elif not inside and x < reenter_below:
            inside = True
        state.append(1.0 if inside else 0.0)
    return pd.Series(state, index=v.index)


@strategy('fear_greed_exit')
def fear_greed_exit(p, exit_above=75, reenter_below=50, lag_days=1, asset='BTC/USD', index_loader=None):
    """'Sell extreme greed' (the Crypto Fear & Greed Index posted on X): ``asset`` at weight 1 except from the day
    after the index first exceeds ``exit_above`` until the day after it falls below ``reenter_below`` (``greed_state``,
    used ``lag_days`` late); ``asset`` before the first value. Checked every day."""
    close = p['close']
    state = greed_state((index_loader or fear_greed)(), exit_above, reenter_below)
    on = _lagged(state, close.index, lag_days).fillna(1.0)
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[asset] = on
    return w.where(close.notna(), 0.0)


FOMC_SNAPSHOT = DATA_SNAPSHOTS / 'fomc_announcements.json'


def fomc_cycle_week(index: pd.DatetimeIndex, statements) -> pd.Series:
    """Per session of ``index``: its FOMC-cycle week (Cieslak, Morse & Vissing-Jorgensen 2019). Cycle day 0 is a
    statement day; a session's cycle day is its session count from the latest statement day at or before it, except
    that the session right before a statement day is day -1 of that statement's cycle. Week k = cycle days 5k-1 to
    5k+3. NaN before the first statement's day -1. Statement days that are not sessions of ``index`` are skipped."""
    events = np.flatnonzero(index.isin(pd.DatetimeIndex(pd.to_datetime(list(statements)))))
    day = np.full(len(index), np.nan)
    if len(events):
        pos = np.arange(len(index))
        nxt = np.searchsorted(events, pos, side='right')     # first statement strictly after each session
        seen = nxt > 0
        day[seen] = pos[seen] - events[nxt[seen] - 1]
        day[(nxt < len(events)) & (events[np.minimum(nxt, len(events) - 1)] == pos + 1)] = -1
    return pd.Series(np.floor((day + 1) / 5), index=index)


@strategy('fomc_cycle')
def fomc_cycle(p, weeks=(0, 2, 4, 6), risky='SPY', safe='BIL', statements=None):
    """Stock returns over the FOMC cycle (Cieslak, Morse & Vissing-Jorgensen 2019): ``risky`` (SPY) at 1.0 on the
    sessions of the cycle ``weeks`` (``fomc_cycle_week``), else ``safe`` at 1.0. The schedule is public in advance, so
    the target for a session is set at the prior close, as ``pre_fomc`` does. ``statements`` defaults to the committed
    snapshot of scheduled statement days. A fund without a price gets 0 (cash)."""
    if statements is None:
        statements = json.loads(FOMC_SNAPSHOT.read_text())
    close = p['close']
    week = fomc_cycle_week(close.index, statements)
    held = week.isin([float(k) for k in weeks]).shift(-1, fill_value=False).astype(bool)
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[risky], w[safe] = held.astype(float), (~held).astype(float)
    return w.where(close.notna(), 0.0)


def sessions_from_end(index: pd.DatetimeIndex) -> pd.Series:
    """Per row: the number of its month's sessions after it (0 on the month's last session). For the last month in
    ``index``, which may be incomplete, the weekdays after the last row through the month's end that are not NYSE
    holidays (``lab.calendars.nyse``, where listed) count as sessions still to come."""
    from lab.calendars import nyse as nyse_calendar
    month = pd.Series(index.to_period('M'), index=index)
    left = month.groupby(month).cumcount(ascending=False)
    if len(index):
        last = index[-1]
        rest = pd.bdate_range(last + pd.Timedelta(days=1), last + pd.offsets.MonthEnd(0))
        extra = sum(1 for d in rest if d.strftime('%Y-%m-%d') not in nyse_calendar.HOLIDAYS)
        left = left + extra * (month == month.iloc[-1])
    return left


@strategy('month_end_flow')
def month_end_flow(p, threshold=0.0, window=5, mode='flow', equity='SPY', bond='IEF', cash='BIL'):
    """Month-end rebalancing flow (Harvey, Mazzoleni & Melone 2025): at the close ``window`` sessions before the
    month's last session, gap = ``equity``'s month-to-date return minus ``bond``'s (from the previous month's last
    close). Through the rows ``window`` .. 1 sessions from the end: ``bond`` at 1.0 if gap > ``threshold``, ``equity``
    if gap < -``threshold``, else ``cash``; every other row ``cash``. Executed at the next open, so held from the open
    of the ``window``-th-last session to the next month's first open. ``mode`` 'always_equity' / 'always_bond' hold
    that fund in the window whatever the gap (the calendar check's unconditional variants). A fund without a price
    gets 0 (cash)."""
    close = p['close']
    idx = close.index
    left = sessions_from_end(idx)
    month = pd.Series(idx.to_period('M'), index=idx)
    prev_close = close[[equity, bond]].where(left == 0).ffill()   # off month end: the prior month's last close
    gap = (close[equity] / prev_close[equity] - 1) - (close[bond] / prev_close[bond] - 1)
    decide = left == window
    if mode == 'always_equity':
        pick = pd.Series(np.where(decide, 1.0, np.nan), index=idx)
    elif mode == 'always_bond':
        pick = pd.Series(np.where(decide, -1.0, np.nan), index=idx)
    else:
        sig = np.where(gap > threshold, -1.0, np.where(gap < -threshold, 1.0, 0.0))
        pick = pd.Series(np.where(decide, np.where(gap.notna(), sig, 0.0), np.nan), index=idx)
    in_window = (left >= 1) & (left <= window)
    pick = pick.groupby(month).ffill().where(in_window, 0.0).fillna(0.0)   # +1 equity, -1 bond, 0 cash
    w = pd.DataFrame(0.0, index=idx, columns=close.columns)
    w[equity] = (pick == 1).astype(float)
    w[bond] = (pick == -1).astype(float)
    w[cash] = (pick == 0).astype(float)
    return w.where(close.notna(), 0.0)


@strategy('copper_gold_duration')
def copper_gold_duration(p, lookback=63, copper='HG=F', gold='GC=F', max_stale=5, rebalance=21, risky='IEF',
                         safe='BIL'):
    """Copper-to-gold duration timing (Erb & Harvey 2006; the ratio as a growth gauge): ``risky`` (IEF) at 1.0 while
    the ``copper`` / ``gold`` close ratio is strictly below its value ``lookback`` rows earlier, else ``safe`` at 1.0.
    Computed on the rows where ``risky`` has a close (the NYSE sessions); a missing futures close keeps the last ratio
    for at most ``max_stale`` rows; a missing change is ``safe``. A fund without a price gets 0 (cash). Checked every
    ``rebalance`` sessions; rows without a ``risky`` close carry the last target."""
    close = p['close']
    rows = close[risky].notna()
    c = close.loc[rows]
    ratio = (c[copper].ffill(limit=max_stale) / c[gold].ffill(limit=max_stale))
    change = ratio / ratio.shift(lookback) - 1
    on = (change < 0) & change.notna()
    w = pd.DataFrame(0.0, index=c.index, columns=[risky, safe])
    w[risky], w[safe] = on.astype(float), (~on).astype(float)
    w = _every(w.where(c[[risky, safe]].notna(), 0.0), rebalance)
    return w.reindex(close.index).ffill().fillna(0.0)


@strategy('vix_regime_ls')
def vix_regime_ls(p, assets=('SPY', 'QQQ'), vix='^VIX', vix3m='^VIX3M', threshold=1.0, smooth=1,
                  off='flat'):
    """Equity exposure by the VIX term structure (Johnson 2017; Simon & Campasano 2014): hold
    the equity ETFs (equal weight, gross 1) while VIX / VIX3M (averaged over ``smooth`` closes)
    is below ``threshold`` (contango); at or above it (backwardation, a stress regime) go flat or,
    with ``off = 'short'``, short them. A day without both VIX closes keeps the last state."""
    close = p['close']
    ratio = (close[vix] / close[vix3m]).rolling(smooth).mean()
    on_side = -1.0 if off == 'short' else 0.0
    state = pd.Series(np.where(ratio < threshold, 1.0, np.where(ratio >= threshold, on_side, np.nan)),
                      index=close.index).ffill().fillna(0.0)
    traded = [a for a in assets if a in close]
    listed = close[traded].notna()
    w = listed.astype(float).div(listed.sum(axis=1).clip(lower=1), axis=0).mul(state, axis=0)
    return w


@strategy('trend_multi_ls')
def trend_multi_ls(p, assets=None, horizons=(21, 63, 252), rebalance=21, target_vol=0.10,
                   vol_window=63, max_gross=1.0):
    """Multi-horizon trend (Hurst, Ooi & Pedersen 2017, "A Century of Evidence on Trend-Following
    Investing"): each asset's signal is the average of the signs of its 1-, 3- and 12-month
    returns (a value in [-1, 1], so mixed trends take smaller positions), each asset scaled to
    equal risk (inverse vol), the book vol-targeted, gross <= ``max_gross``."""
    close = _traded(p['close'], assets)
    signs = [np.sign(close / close.shift(h) - 1) for h in horizons]
    ready = signs[-1].notna() if horizons else close.notna()
    for s in signs:
        ready &= s.notna()
    signal = (sum(s.fillna(0.0) for s in signs) / len(horizons)).where(ready, 0.0)
    iv = _inverse_vol(close, vol_window)
    raw = (signal * iv).div(iv.where(ready).sum(axis=1), axis=0).fillna(0.0)
    return _every(_vol_scale(close, raw, target_vol, vol_window, max_gross), rebalance)


# ---------------------------------------------------------------- crypto both ways

# crypto_trend_ls's `short_filter` values (A5, #616). 'funding_nonnegative': a short is held on a row only while
# the coin's lagged funding signal (#624, registry.lagged_funding) is >= 0.
SHORT_FILTERS = ('funding_nonnegative',)


def _funding_short_filter(book: pd.DataFrame, funding_signal: pd.DataFrame) -> pd.DataFrame:
    """Keep each short (negative weight) only on rows where its symbol's funding signal is >= 0; a negative or NaN
    signal (no complete 7-day window) sets it to 0 (flat). Longs and flat weights are returned unchanged, and the
    freed weight stays in cash. Row t of the signal is known at row t's decision (registry.lagged_funding)."""
    missing = [c for c in book.columns if c not in funding_signal.columns]
    if missing:
        raise ValueError(f'short_filter: no funding signal column for {missing}')
    if not book.index.isin(funding_signal.index).all():
        raise ValueError('short_filter: the funding signal does not cover every row of the prices')
    allowed = funding_signal.reindex(index=book.index, columns=book.columns) >= 0  # NaN >= 0 is False
    return book.where(~(book < 0) | allowed, 0.0)


# crypto_trend_ls's `eligible_from` (A5 amendment, ASTRA-RISK271): {traded symbol: 'YYYY-MM-DD'}, the first row whose
# target may be nonzero in that symbol's contract (a perp cannot be held before it lists, though spot history exists).
_ISO_DAY = re.compile(r'\d{4}-\d{2}-\d{2}')


def _eligibility_dates(eligible_from, columns) -> dict[str, pd.Timestamp]:
    """{symbol: first eligible row} for every traded column. Refuses a mapping that is not a dict, that leaves a traded
    symbol out (no symbol is eligible by omission), that names a symbol the book does not trade, or whose date is not
    a valid 'YYYY-MM-DD' string (a string, so the config stays JSON in the trial rows)."""
    if not isinstance(eligible_from, dict):
        raise ValueError('eligible_from must map every traded symbol to a YYYY-MM-DD date, not '
                         f'{type(eligible_from).__name__}')
    missing = [c for c in columns if c not in eligible_from]
    if missing:
        raise ValueError(f'eligible_from has no date for {missing}: every traded symbol needs one')
    unknown = [s for s in eligible_from if s not in columns]
    if unknown:
        raise ValueError(f'eligible_from names {unknown}, which the book does not trade')
    dates = {}
    for symbol in columns:
        value = eligible_from[symbol]
        if not isinstance(value, str) or not _ISO_DAY.fullmatch(value):
            raise ValueError(f'eligible_from[{symbol!r}] = {value!r} is not a YYYY-MM-DD string')
        try:
            dates[symbol] = pd.Timestamp(value)
        except ValueError as error:
            raise ValueError(f'eligible_from[{symbol!r}] = {value!r} is not a date') from error
    return dates


def _contract_eligibility(book: pd.DataFrame, dates: dict[str, pd.Timestamp]) -> pd.DataFrame:
    """Zero each symbol's target, long or short, on every row dated before its first eligible row; every other entry
    is returned unchanged and nothing is redistributed (the freed weight stays in cash, so gross only falls)."""
    if not isinstance(book.index, pd.DatetimeIndex):
        raise ValueError('eligible_from needs a book indexed by date')
    tz = book.index.tz
    before = pd.DataFrame({symbol: book.index < (day.tz_localize(tz) if tz is not None else day)
                           for symbol, day in dates.items()}, index=book.index)
    return book.where(~before.reindex(columns=book.columns), 0.0)


@strategy('crypto_trend_ls')
def crypto_trend_ls(p, lookback=40, rebalance=5, target_vol=0.4, band=0.0, vol_window=20,
                    signals=None, long_only=False, periods=252, short_filter=None, funding_signal=None,
                    eligible_from=None):
    """Crypto time-series momentum both ways (Liu & Tsyvinski 2021; Moskowitz, Ooi &
    Pedersen 2012): long BTC/ETH in an uptrend, short in a downtrend, inverse-vol weighted,
    book vol-targeted, gross <= 1. `signals` maps each traded symbol to the coin whose
    price drives it (e.g. IBIT -> BTC/USD); without it the traded symbols are the coins
    (perpetual futures). `periods` is rows per year (252 exchange days, 365 for 24/7).

    `short_filter` (A5, crypto-perp-trend-ls-funding-filter; None, the default, is the rule above unchanged):
    'funding_nonnegative' holds a short only on rows where the symbol's `funding_signal` is >= 0 (a NaN signal
    drops it too), after the rebalance hold, so a short dropped mid-period returns at its held weight once the
    signal is >= 0 again. Longs, the vol scale and the gross cap are untouched. `funding_signal` is the registry's
    lagged funding (#624: per symbol, the mean daily funding over the complete UTC days t-7..t-1), which only a
    perps experiment receives; the filter refuses to run without it. Without a filter it is ignored.

    `eligible_from` (A5 amendment, ASTRA-RISK271; None, the default, changes nothing): {traded symbol: 'YYYY-MM-DD'},
    each contract's first eligible row. Every row dated before it gets a zero target for that symbol, long or short,
    after the rebalance hold and after the short filter, as its own step (it reads no funding). Nothing is
    redistributed. Earlier prices still drive the signal (lookback, inverse vol, vol scale), so a contract listed after
    its spot market starts warm. With next_open execution the eligible row's target is filled at the following open,
    so no position, funding or P&L exists in the contract on any day up to and including its eligible_from date.
    Every traded symbol must be named."""
    if short_filter is not None:
        if short_filter not in SHORT_FILTERS:
            raise ValueError(f'unknown short_filter {short_filter!r} (known: {", ".join(SHORT_FILTERS)})')
        if funding_signal is None:
            raise ValueError(f'short_filter {short_filter!r} needs the lagged funding signal (registry.lagged_funding),'
                             ' which the registry passes only to perps experiments')
    close = p['close']
    signals = signals or {s: s for s in close.columns}
    sig = pd.DataFrame({t: close[c] for t, c in signals.items()})
    dates = _eligibility_dates(eligible_from, list(sig.columns)) if eligible_from is not None else None
    past = sig / sig.shift(lookback) - 1
    state = _signed_state(past, band, past.notna())
    if long_only:
        state = state.clip(lower=0)
    iv = _inverse_vol(sig, vol_window)
    raw = (state * iv).div(iv.where(past.notna()).sum(axis=1), axis=0).fillna(0.0)
    rets = _returns(sig).fillna(0.0)
    realized = (raw.shift(1).fillna(0) * rets).sum(axis=1).rolling(vol_window).std() * np.sqrt(periods)
    scaled = raw.mul((target_vol / realized).clip(upper=3).fillna(0), axis=0)
    scaled = scaled.div(scaled.abs().sum(axis=1).clip(lower=1), axis=0)
    book = _every(scaled, rebalance)
    if short_filter is not None:
        book = _funding_short_filter(book, funding_signal)
    if dates is not None:
        book = _contract_eligibility(book, dates)
    return book


@strategy('crypto_weekend_reversal')
def crypto_weekend_reversal(p, z=0.0, hold=1, vol_window=30, min_history=60):
    """Weekend liquidity-provision reversal (Nagel 2012; the crypto weekend/Monday anomaly,
    Caporale & Plastun 2019), traded as perpetual futures (experiment crypto-weekend-reversal).

    At each Sunday UTC close, per coin: the weekend return W = close(Sun) / close(Fri) - 1 and
    its z-score W / (sigma * sqrt(2)), sigma = std of the trailing `vol_window` daily returns up
    to that close. Where |z| > `z` the coin's target is -sign(W) times its inverse-vol share of
    the eligible coins (gross <= 1), else 0. The target applies to the Sunday row and the next
    `hold` - 1 rows, so with next-open execution it is held for `hold` UTC days from Monday,
    then flat until the next Sunday. Rows are UTC calendar days; a missing Sunday row means no
    trade that week (never a stale signal)."""
    close = p['close']
    idx = close.index
    sigma = _returns(close).rolling(vol_window).std()
    friday = close.reindex(idx - pd.Timedelta(days=2))
    friday.index = idx
    weekend = close / friday - 1
    score = weekend / (sigma * np.sqrt(2))
    ok = _eligible(close, max(min_history, vol_window + 1)) & score.notna() & (sigma > 0)
    iv = (1 / sigma).where(ok)
    share = iv.div(iv.sum(axis=1), axis=0)
    fade = -np.sign(weekend).where(score.abs() > z, 0.0)
    signal = (fade * share).where(ok, 0.0).fillna(0.0)
    signal = signal.loc[idx.dayofweek == 6]  # decided at Sunday closes only
    offset = (idx.dayofweek + 1) % 7         # days since the week's Sunday: Sun 0, Mon 1, ... Sat 6
    week = signal.reindex(idx - pd.to_timedelta(offset, unit='D'))
    week.index = idx
    return week.where(pd.Series(offset < hold, index=idx), 0.0).fillna(0.0)

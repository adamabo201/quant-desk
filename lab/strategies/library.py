"""Strategy library. Each strategy maps prices -> target weights (or Legs).

Every function only uses data available at the close of day t to set the target
for t (the backtester applies the execution lag). Each one names the published
effect it tests, so a failure says something about that effect, not a random
indicator combination.
"""
from __future__ import annotations

from typing import Callable

import numpy as np
import pandas as pd

from lab.research.backtest import Legs, to_legs

STRATEGIES: dict[str, Callable] = {}
EXECUTION: dict[str, str] = {}


def strategy(name: str, execution: str = 'next_open'):
    def register(fn):
        STRATEGIES[name], EXECUTION[name] = fn, execution
        fn.execution = execution
        return fn
    return register


# ---------------------------------------------------------------- helpers

def _every(target: pd.DataFrame, days: int) -> pd.DataFrame:
    """Only change targets every `days` rows (hold in between)."""
    if days <= 1:
        return target
    keep = np.arange(len(target)) % days == 0
    return target.where(pd.Series(keep, index=target.index), np.nan).ffill()


def _inverse_vol(close: pd.DataFrame, window: int = 63) -> pd.DataFrame:
    return 1 / close.pct_change().rolling(window).std()


def _vol_scale(close: pd.DataFrame, weights: pd.DataFrame, target_vol: float,
               window: int = 63, max_gross: float = 1.0, ex_ante: bool = False) -> pd.DataFrame:
    """Scale the whole book to a target annual vol; never exceed max_gross.
    With ``ex_ante=True``, realized vol is floored by the trailing volatility of each day's active target weights
    so sitting flat in cash over ``window`` never collapses trailing vol to zero and spikes entry leverage."""
    rets = close.pct_change().fillna(0)
    port = (weights.shift(1).fillna(0) * rets).sum(axis=1)
    realized = port.rolling(window).std() * np.sqrt(252)
    if ex_ante:
        cov_var = (weights.fillna(0).pow(2) * rets.rolling(window).var().fillna(0)).sum(axis=1)
        realized = np.maximum(realized.fillna(0), np.sqrt(cov_var) * np.sqrt(252)).replace(0, np.nan)
    scale = (target_vol / realized).clip(upper=10).fillna(0)
    scaled = weights.mul(scale, axis=0)
    gross = scaled.abs().sum(axis=1)
    return scaled.div((gross / max_gross).clip(lower=1), axis=0)


def _rsi(close: pd.DataFrame, n: int) -> pd.DataFrame:
    delta = close.diff()
    up = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    down = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / down)


# ---------------------------------------------------------------- trend / momentum

@strategy('tsmom')
def tsmom(p, lookback=252, target_vol=0.10, rebalance=21, skip=0):
    """Time-series momentum (Moskowitz, Ooi & Pedersen 2012): hold assets whose own
    trailing return is positive, inverse-vol weighted, book scaled to target vol."""
    close = p['close']
    past = close.shift(skip) / close.shift(lookback) - 1
    signal = (past > 0).astype(float).where(past.notna(), 0.0)
    iv = _inverse_vol(close)
    raw = (signal * iv).div(iv.sum(axis=1), axis=0).fillna(0)
    return _every(_vol_scale(close, raw, target_vol), rebalance)


@strategy('sma_trend')
def sma_trend(p, window=200, rebalance=1, band=0.0):
    """Faber (2007) trend timing: equal-weight each asset while above its moving
    average; `band` adds hysteresis to cut whipsaw turnover."""
    close = p['close']
    sma = close.rolling(window).mean()
    up, down = close > sma * (1 + band), close < sma * (1 - band)
    state = pd.DataFrame(np.where(up, 1.0, np.where(down, 0.0, np.nan)), index=close.index,
                         columns=close.columns).ffill().fillna(0)
    live = close.notna().sum(axis=1).clip(lower=1)
    return _every(state.div(live, axis=0), rebalance)


@strategy('kama_trend')
def kama_trend(p, er_window=10, fast=2, slow=30, rebalance=1, band=0.0):
    """Kaufman Adaptive Moving Average (Kaufman 1995 'Smarter Trading'): dynamically adjusts
    smoothing based on the price efficiency ratio to filter market chop and track trends with minimal whipsaw."""
    close = p['close']
    change = (close - close.shift(er_window)).abs()
    volatility = close.diff().abs().rolling(er_window).sum()
    er = (change / volatility).replace([np.inf, -np.inf], 0.0).fillna(0.0)
    fast_sc = 2.0 / (fast + 1)
    slow_sc = 2.0 / (slow + 1)
    sc = ((er * (fast_sc - slow_sc) + slow_sc) ** 2).fillna(slow_sc ** 2)

    kama = pd.DataFrame(index=close.index, columns=close.columns, dtype=float)
    for col in close.columns:
        s_close = close[col].values
        s_sc = sc[col].values
        s_kama = np.empty_like(s_close, dtype=float)
        valid_indices = np.where(~np.isnan(s_close))[0]
        if len(valid_indices) == 0:
            kama[col] = np.nan
            continue
        first_valid = valid_indices[0]
        s_kama[:first_valid] = np.nan
        val = float(s_close[first_valid])
        s_kama[first_valid] = val
        for i in range(first_valid + 1, len(s_close)):
            c_val = s_close[i]
            c_sc = s_sc[i]
            if np.isnan(c_val) or np.isnan(c_sc):
                s_kama[i] = val
            else:
                val = val + c_sc * (c_val - val)
                s_kama[i] = val
        kama[col] = s_kama

    up, down = close > kama * (1 + band), close < kama * (1 - band)
    state = pd.DataFrame(np.where(up, 1.0, np.where(down, 0.0, np.nan)), index=close.index,
                         columns=close.columns).ffill().fillna(0)
    live = close.notna().sum(axis=1).clip(lower=1)
    return _every(state.div(live, axis=0), rebalance)



@strategy('sector_momentum')
def sector_momentum(p, lookback=252, skip=21, top=3, rebalance=21, trend_filter=True,
                    market='SPY'):
    """Cross-sectional sector momentum (Moskowitz & Grinblatt 1999): hold the top-k
    sectors by 12-1 month return; go to cash when the market is below its 200d SMA."""
    close = p['close']
    sectors = [c for c in close.columns if c != market]
    mom = close[sectors].shift(skip) / close[sectors].shift(lookback) - 1
    rank = mom.rank(axis=1, ascending=False)
    pick = (rank <= top).astype(float)
    weights = pick.div(pick.sum(axis=1).replace(0, np.nan), axis=0).fillna(0)
    if trend_filter and market in close:
        risk_on = close[market] > close[market].rolling(200).mean()
        weights = weights.mul(risk_on.astype(float), axis=0)
    weights[market] = 0.0
    return _every(weights[close.columns], rebalance)


@strategy('dual_momentum')
def dual_momentum(p, lookback=252, rebalance=21, risky=('SPY', 'EFA'), safe='IEF', cash='BIL'):
    """Antonacci's Global Equity Momentum: best of US/international equities if it
    beats T-bills over the lookback, otherwise bonds."""
    close = p['close']
    ret = close / close.shift(lookback) - 1
    best = ret[list(risky)].fillna(-np.inf).idxmax(axis=1)
    beats_cash = ret[list(risky)].max(axis=1) > ret[cash].fillna(0)
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    for sym in risky:
        w.loc[(best == sym) & beats_cash, sym] = 1.0
    w.loc[~beats_cash & ret[list(risky)].notna().all(axis=1), safe] = 1.0
    return _every(w, rebalance)


@strategy('crypto_trend')
def crypto_trend(p, lookback=28, target_vol=0.5, rebalance=7, band=0.0):
    """Crypto time-series momentum (Liu & Tsyvinski 2021) with vol targeting.
    Crypto fees are ~25 bp/side on Alpaca, so weekly rebalancing is the default."""
    close = p['close']
    past = close / close.shift(lookback) - 1
    signal = pd.DataFrame(np.where(past > band, 1.0, np.where(past < -band, 0.0, np.nan)),
                          index=close.index, columns=close.columns).ffill().fillna(0)
    iv = _inverse_vol(close, 30)
    raw = (signal * iv).div(iv.sum(axis=1), axis=0).fillna(0)
    rets = close.pct_change().fillna(0)
    realized = (raw.shift(1).fillna(0) * rets).sum(axis=1).rolling(30).std() * np.sqrt(365)
    scaled = raw.mul((target_vol / realized).clip(upper=3).fillna(0), axis=0)
    scaled = scaled.div(scaled.sum(axis=1).clip(lower=1), axis=0)
    return _every(scaled, rebalance)


# ---------------------------------------------------------------- short-term reversal

@strategy('ibs_reversion', execution='close')
def ibs_reversion(p, entry=0.2, exit=0.8, trend_window=0, max_hold=5):
    """Internal Bar Strength reversal (Pagonidis 2013): buy at the close when the
    close sits in the bottom of the day's range; exit on a strong close. Needs
    market-on-close execution; the signal uses the same day's range."""
    close, high, low = p['close'], p['high'], p['low']
    ibs = (close - low) / (high - low).replace(0, np.nan)
    enter, leave = ibs < entry, ibs > exit
    if trend_window:
        enter &= close > close.rolling(trend_window).mean()
    held = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    for sym in close.columns:
        e, x = enter[sym].to_numpy(), leave[sym].to_numpy()
        pos, age, out = 0.0, 0, np.zeros(len(e))
        for i in range(len(e)):
            if pos and (x[i] or age >= max_hold):
                pos, age = 0.0, 0
            elif not pos and e[i]:
                pos, age = 1.0, 0
            age += pos > 0
            out[i] = pos
        held[sym] = out
    n = held.sum(axis=1).clip(lower=1)
    return held.div(n, axis=0)


@strategy('rsi2', execution='close')
def rsi2(p, entry=10, exit_sma=5, trend_window=200):
    """Connors RSI(2) pullback: buy oversold dips inside an uptrend, exit on a
    close above the short moving average."""
    close = p['close']
    rsi = _rsi(close, 2)
    enter = (rsi < entry) & (close > close.rolling(trend_window).mean())
    leave = close > close.rolling(exit_sma).mean()
    state = pd.DataFrame(np.where(enter, 1.0, np.where(leave, 0.0, np.nan)),
                         index=close.index, columns=close.columns).ffill().fillna(0)
    return state.div(state.sum(axis=1).clip(lower=1), axis=0)


# ---------------------------------------------------------------- calendar effects

@strategy('turn_of_month', execution='close')
def turn_of_month(p, before=1, after=3):
    """Turn-of-the-month (Lakonishok & Smidt 1988; McConnell & Xu 2008): equities
    earn most of their return from the last `before` to the first `after` trading
    days of each month. Uses only the trading calendar, known in advance."""
    close = p['close']
    idx = close.index
    month = pd.Series(idx.to_period('M'), index=idx)
    pos_in_month = month.groupby(month).cumcount()          # 0 = first trading day
    from_end = month.groupby(month).cumcount(ascending=False)  # 0 = last trading day
    # Target set at close t is held over day t+1, so shift the window by one day.
    held_next = ((from_end.shift(-1) < before) | (pos_in_month.shift(-1) < after)).fillna(False)
    w = pd.DataFrame(np.outer(held_next.to_numpy(), np.ones(close.shape[1])), index=idx, columns=close.columns)
    return w.div(close.notna().sum(axis=1).clip(lower=1), axis=0).where(close.notna(), 0)


@strategy('overnight', execution='legs')
def overnight(p, trend_window=0):
    """Overnight drift (Cliff, Cooper & Gulen 2008): hold close->open only. Pays two
    crossings a day, so it lives or dies on execution cost."""
    close = p['close']
    on = pd.DataFrame(1.0, index=close.index, columns=close.columns).where(close.notna(), 0)
    if trend_window:
        on = on.mul((close > close.rolling(trend_window).mean()).shift(1).fillna(False).astype(float))
    on = on.div(on.sum(axis=1).clip(lower=1), axis=0)
    return Legs(overnight=on, intraday=on * 0)


# ---------------------------------------------------------------- volatility risk premium

@strategy('vol_carry')
def vol_carry(p, etf='SVXY', ratio_max=0.95, weight=0.3, vix='^VIX', vix3m='^VIX3M'):
    """Short-volatility carry (Simon & Campasano 2014): hold inverse-VIX ETF only while
    the VIX futures curve proxy is in contango (VIX / VIX3M below `ratio_max`)."""
    close = p['close']
    ratio = close[vix] / close[vix3m]
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[etf] = np.where(ratio < ratio_max, weight, 0.0)
    return w


def _easter(year: int) -> pd.Timestamp:
    """Gregorian Easter Sunday (anonymous Gregorian algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = divmod(b, 4)
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return pd.Timestamp(year, month, day + 1)


def nyse_third_friday_closures(year: int) -> set[pd.Timestamp]:
    """NYSE full-day closures that can fall on a third Friday (the 15th-21st). Among the
    scheduled holidays only Good Friday and Juneteenth (a holiday since 2022; a Saturday
    Juneteenth is observed on the Friday) can; every other NYSE holiday is a fixed Monday or
    Thursday, or falls outside the 15th-21st. No unscheduled NYSE closure since 2007 fell on a
    third Friday (2007-01-02, 2012-10-29/30, 2018-12-05, 2025-01-09)."""
    out = {_easter(year) - pd.Timedelta(days=2)}
    if year >= 2022:
        june19 = pd.Timestamp(year, 6, 19)
        out.add(june19 - pd.Timedelta(days=1) if june19.dayofweek == 5 else
                june19 + pd.Timedelta(days=1) if june19.dayofweek == 6 else june19)
    return out


def expiration_date(month: pd.Period) -> pd.Timestamp:
    """The standard monthly option expiration from the exchange calendar alone: the third Friday,
    or the Thursday before when that Friday is an NYSE holiday (Good Friday 2008-03-21 ->
    2008-03-20). It never depends on which price rows exist."""
    first = month.start_time
    friday = first + pd.Timedelta(days=(4 - first.dayofweek) % 7 + 14)
    closed = nyse_third_friday_closures(month.year)
    return friday - pd.Timedelta(days=1) if friday in closed else friday


def monthly_expirations(index: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """Roll days on a price index: each calendar expiration (``expiration_date``) inside the
    index's span, charged on that day, or on the next row if the data lack it. An expiration
    after the last row has not happened yet and is not charged."""
    if not len(index):
        return pd.DatetimeIndex([])
    out = []
    for m in pd.period_range(index[0], index[-1], freq='M'):
        day = expiration_date(m)
        if day < index[0] or day > index[-1]:
            continue
        out.append(index[index.searchsorted(day)])
    return pd.DatetimeIndex(out)


@strategy('putwrite_index', execution='legs')
def putwrite_index(p):
    """Put-write variance risk premium (Ungar & Moran 2009; Carr & Wu 2009): hold a
    collateralised one-month ATM put-write index (CBOE PUT) at 1.0x, decided once, so there
    is no signal to look ahead with. Held as next-open legs; each monthly expiration charges
    one unit of turnover on the held notional (the roll into the next put) at the cost rate."""
    close = p['close']
    target = pd.DataFrame(1.0, index=close.index, columns=close.columns).where(close.notna(), 0.0)
    legs = to_legs(target, 'next_open')
    rolls = close.index.isin(monthly_expirations(close.index))
    legs.roll = legs.intraday.abs().mul(rolls.astype(float), axis=0)
    return legs


@strategy('pre_fomc', execution='close')
def pre_fomc(p, days_before=1, hold_after=0):
    """Pre-FOMC announcement drift (Lucca & Moench 2015): equities rise into scheduled
    FOMC statements. Hold from the close `days_before` sessions ahead through the close
    `hold_after` sessions after the statement day. The schedule is public in advance."""
    from lab.calendars.events import fomc_announcements
    close = p['close']
    idx = close.index
    events = pd.DatetimeIndex(pd.to_datetime(fomc_announcements())).intersection(idx)
    pos = pd.Series(np.arange(len(idx)), index=idx)
    held = np.zeros(len(idx), dtype=bool)  # days whose close-to-close return we want
    for d in events:
        i = pos[d]
        held[max(i - days_before + 1, 0):min(i + hold_after + 1, len(idx))] = True
    target = pd.Series(held, index=idx).shift(-1, fill_value=False)  # decided at the prior close
    w = pd.DataFrame(np.outer(target.to_numpy(), np.ones(close.shape[1])), idx, close.columns)
    return w.div(close.notna().sum(axis=1).clip(lower=1), axis=0).where(close.notna(), 0)


@strategy('halloween')
def halloween(p, risky='SPY', safe='IEF'):
    """Halloween / Sell-in-May (Bouman & Jacobsen 2002): equities from November
    through April, the safe asset (or cash) from May through October."""
    close = p['close']
    next_month = pd.Series(close.index.month, index=close.index).shift(-1).ffill()
    winter = next_month.isin([11, 12, 1, 2, 3, 4])
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[risky] = winter.astype(float)
    if safe in w:
        w[safe] = (~winter).astype(float)
    return w

from lab.strategies import breakout  # noqa: E402,F401  (registers the Donchian channel-breakout strategy)
from lab.strategies import consensus  # noqa: E402,F401  (registers the consensus vote, #613)
from lab.strategies import crypto  # noqa: E402,F401  (registers multi-coin crypto strategies)
from lab.strategies import divergence  # noqa: E402,F401  (registers the RSI divergence reversal)
from lab.strategies import factor  # noqa: E402,F401  (registers the three-pillar stock score)
from lab.strategies import funding  # noqa: E402,F401  (registers the perp funding contrarian)
from lab.strategies import lowvol  # noqa: E402,F401  (registers the low-risk / betting-against-beta strategy)
from lab.strategies import ml  # noqa: E402,F401  (registers the walk-forward ML ranking and forecast vol overlay)
from lab.strategies import ls  # noqa: E402,F401  (registers the long/short strategies)
from lab.strategies import news  # noqa: E402,F401  (registers the news/no-news and vol-managed strategies)
from lab.strategies import optidx  # noqa: E402,F401  (registers the CBOE option-strategy index hold)
from lab.strategies import optsent  # noqa: E402,F401  (registers the options-sentiment timing rule, #632)
from lab.strategies import pairs  # noqa: E402,F401  (registers the ETF pairs-trading strategy)
from lab.strategies import signals  # noqa: E402,F401  (registers the technical-signal rules, rows 63-66)
from lab.strategies import volregime  # noqa: E402,F401  (registers the options vol-regime sizing of SPY, #2454)
from lab.strategies import vrp  # noqa: E402,F401  (registers the variance-risk-premium timing of SPY)

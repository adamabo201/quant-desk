"""Strategies that systematise what the desk brief highlights.

* ``news_drift``: big daily moves in large US names, split by whether the company had news.
  Chan (2003, "Stock price reaction to news and no-news: drift and reversal", JFE) finds that
  moves accompanied by public news continue (drift, strongest after bad news) while moves
  without news tend to reverse; Tetlock (2010, "Does public financial news resolve asymmetric
  information?", RFS) finds the same split for short horizons. The brief's "standouts" are
  exactly these: big names moving >= 2% with their latest headline.
* ``vol_managed``: a live ETF sleeve with volatility-managed exposure (Moreira & Muir 2017,
  "Volatility-managed portfolios", JF): exposure scales with the inverse of recent realized
  variance, so the sleeve de-risks when the board shows volatility rising. Capped at the
  unmanaged exposure (no leverage).

News is point-in-time: a headline counts for day t only if it was published after the close of
t-1 and strictly before the 16:00 ET close of t (``data_alt.assign_to_decision``), and only if it
is company-specific (tagged with at most three tickers) and classified as material by the desk's
own rules as they were when ``news-drift-big-names`` ran (``NEWS_DRIFT_CATEGORIES``, importance >= 2:
halts, bankruptcy, M&A, FDA, guidance, earnings, offerings, analyst actions, legal, management).
Reaction pieces ("why X is falling today") carry no category and do not count as news.
"""
from __future__ import annotations

import warnings
from functools import lru_cache

import numpy as np
import pandas as pd

from lab.strategies.library import _every, strategy, STRATEGIES


# ---------------------------------------------------------------- news classification

# ``intel.CATEGORIES`` at 298778f9, the commit that recorded the experiment's trials and results (#2028): the
# registered spec. The desk's live rules have moved on since (M&A, analyst, buyback, governance, legal).
NEWS_DRIFT_CATEGORIES = (
    ('halt', 3, r'\bhalt(ed|s)?\b|trading paused'),
    ('bankruptcy', 3, r'bankrupt|chapter 11|delist'),
    ('M&A', 3, r'\bacquir|\bmerger\b|to buy\b|takeover|buyout|deal to'),
    ('FDA', 3, r'\bfda\b|approval|clinical|phase (1|2|3|i|ii|iii)'),
    ('guidance', 3, r'guidance|outlook|forecast (raise|cut)|raises .*forecast|cuts .*forecast'),
    ('earnings', 2, r'earnings|\beps\b|revenue|quarter(ly)? results|q[1-4] (results|sales)'),
    ('offering', 2, r'offering|dilut|convertible|share sale|priced .* shares'),
    ('analyst', 2, r'upgrade|downgrade|price target|initiat(es|ed) coverage'),
    ('legal', 2, r'\bsec\b|lawsuit|probe|investigation|settle(s|ment)|antitrust|doj\b'),
    ('management', 2, r'\bceo\b|\bcfo\b|resign|steps down|appoint'),
    ('capital return', 1, r'buyback|repurchase|dividend'),
)


def classify_headlines(headlines: pd.Series, categories=None) -> pd.DataFrame:
    """Vectorised ``intel.classify``: category (first matching rule) and importance per headline,
    under `categories` (default the live ``intel.CATEGORIES``)."""
    if categories is None:
        from lab.desk.intel import CATEGORIES as categories
    text = headlines.fillna('').str.lower()
    category = pd.Series(None, index=headlines.index, dtype=object)
    importance = pd.Series(1, index=headlines.index, dtype=int)
    for name, level, pattern in categories:
        with warnings.catch_warnings():  # the desk's patterns use groups; only the match matters here
            warnings.simplefilter('ignore', UserWarning)
            hit = category.isna() & text.str.contains(pattern, regex=True)
        category[hit] = name
        importance[hit] = level
    return pd.DataFrame({'category': category, 'importance': importance})


def material_news_count(articles: dict[str, pd.DataFrame], index: pd.DatetimeIndex, max_symbols: int = 3,
                        min_importance: int = 2) -> pd.DataFrame:
    """Per decision day and symbol: company-specific (<= `max_symbols` tickers) headlines of at
    least `min_importance` (under the frozen ``NEWS_DRIFT_CATEGORIES``) published after the previous close
    and before this day's 16:00 ET close. `articles[sym]` has columns t (UTC time), n (tickers tagged) and h (headline)."""
    from lab.data.alt import assign_to_decision
    out = pd.DataFrame(0.0, index=index, columns=list(articles))
    for sym, df in articles.items():
        if df is None or df.empty:
            continue
        df = df[df['n'] <= max_symbols]
        df = df[classify_headlines(df['h'], NEWS_DRIFT_CATEGORIES)['importance'].to_numpy() >= min_importance]
        if df.empty:
            continue
        row = assign_to_decision(df['t'], index)
        ok = row < len(index)
        out[sym] = np.bincount(row[ok], minlength=len(index)).astype(float)
    return out


@lru_cache(maxsize=4)
def _cached_news(symbols: tuple[str, ...], index_key: tuple, max_symbols: int, min_importance: int) -> pd.DataFrame:
    from lab.data import alt as data_alt
    articles = {s: data_alt.load_news(s) for s in symbols}
    return material_news_count(articles, pd.DatetimeIndex(index_key), max_symbols, min_importance)


def load_news_count(symbols, index, max_symbols: int = 3, min_importance: int = 2) -> pd.DataFrame:
    """Material-news counts from the local Alpaca/Benzinga cache (no network)."""
    return _cached_news(tuple(symbols), tuple(pd.DatetimeIndex(index)), max_symbols, min_importance)


# ---------------------------------------------------------------- news vs no-news moves

def move_events(close: pd.DataFrame, market: pd.Series, z: float = 2.0, vol_window: int = 60) -> pd.DataFrame:
    """Signed market-adjusted move of each big day: +1 / -1 where the day's return minus the
    market's is at least `z` trailing standard deviations (of that abnormal return, measured
    over the previous `vol_window` days, excluding today), else 0."""
    r = close.pct_change(fill_method=None)
    ab = r.sub(market.pct_change(fill_method=None), axis=0)
    sd = ab.rolling(vol_window, min_periods=max(20, vol_window // 2)).std().shift(1)
    zscore = ab / sd
    return pd.DataFrame(np.where(zscore.abs() >= z, np.sign(ab), 0.0), index=close.index, columns=close.columns).fillna(0.0)


def event_signals(events: pd.DataFrame, news: pd.DataFrame, mode: str = 'both', long_only: bool = False) -> pd.DataFrame:
    """Direction to trade each event: continuation after a move with news, reversal after a move
    without news. `mode`: 'news', 'nonews' or 'both'."""
    has = news.reindex_like(events).fillna(0) > 0
    cont = events.where(has, 0.0) if mode in ('news', 'both') else events * 0
    rev = -events.where(~has, 0.0) if mode in ('nonews', 'both') else events * 0
    sig = cont + rev
    return sig.clip(lower=0) if long_only else sig


def hold_events(signals: pd.DataFrame, hold: int, max_positions: int) -> pd.DataFrame:
    """Each event is held for `hold` days from its decision day (the backtester trades it at the
    next open) with 1/max_positions of capital; gross exposure never exceeds 1."""
    pos = signals.rolling(hold, min_periods=1).sum()
    gross = pos.abs().sum(axis=1)
    return pos.div(np.maximum(gross, max_positions), axis=0).fillna(0.0)


@strategy('news_drift')
def news_drift(p, mode='both', hold=5, z=2.0, vol_window=60, max_positions=20, long_only=False,
               market='SPY', max_symbols=3, min_importance=2, news=None):
    """Chan (2003) news/no-news drift and reversal on big market-adjusted daily moves."""
    close = p['close']
    names = [c for c in close.columns if c != market and not str(c).startswith('^')]
    if news is None:
        news = load_news_count(names, close.index, max_symbols, min_importance)
    events = move_events(close[names], close[market], z, vol_window)
    return hold_events(event_signals(events, news[names], mode, long_only), hold, max_positions)


# ---------------------------------------------------------------- volatility-managed sleeve

@strategy('vol_managed')
def vol_managed(p, base='sma_trend', target_vol=0.10, vol_window=21, scale_rebalance=5, power=2, **base_config):
    """Moreira & Muir (2017): scale a sleeve's weights by (target_vol / realized vol)^power
    (power 2 = inverse variance, their specification), realized vol from the unmanaged sleeve's
    held-weight returns over `vol_window` days. The scale is capped at 1: the overlay only
    de-risks (no leverage). It is refreshed every `scale_rebalance` days; the base rule keeps
    its own schedule."""
    close = p['close']
    w = STRATEGIES[base](p, **base_config)
    rets = close.pct_change(fill_method=None).fillna(0)
    port = (w.shift(1).fillna(0) * rets).sum(axis=1)
    realized = port.rolling(vol_window).std() * np.sqrt(252)
    scale = ((target_vol / realized) ** power).clip(upper=1.0)
    scale = _every(scale.to_frame('s'), scale_rebalance)['s'].fillna(0.0)
    return w.mul(scale, axis=0)


# ---------------------------------------------------------------- LLM-labelled news tone

def llm_tone_daily(articles: dict[str, pd.DataFrame], labels: pd.DataFrame, index: pd.DatetimeIndex,
                   min_materiality: int = 2) -> pd.DataFrame:
    """Per decision day and symbol: net direction (sum of +1/-1) of single-ticker headlines the local model labelled
    at least `min_materiality`, published after the previous close and before this day's 16:00 ET close."""
    from lab.data.alt import assign_to_decision
    lab = labels[labels['mat'] >= min_materiality].set_index('id')['dir']
    out = pd.DataFrame(0.0, index=index, columns=list(articles))
    for sym, df in articles.items():
        df = df[(df['n'] == 1) & df['id'].isin(lab.index)] if df is not None else df
        if df is None or df.empty:
            continue
        row = assign_to_decision(df['t'], index)
        ok = row < len(index)
        out[sym] = np.bincount(row[ok], weights=lab.loc[df['id']].to_numpy(float)[ok], minlength=len(index))
    return out


@lru_cache(maxsize=4)
def _cached_tone(symbols: tuple[str, ...], index_key: tuple, label_set: str, min_materiality: int) -> pd.DataFrame:
    from lab.data import alt as data_alt, news_labels
    articles = {s: data_alt.load_news(s) for s in symbols}
    return llm_tone_daily(articles, news_labels.load_labels(label_set), pd.DatetimeIndex(index_key), min_materiality)


@strategy('llm_news_tone')
def llm_news_tone(p, label_set='', hold=5, min_materiality=2, max_positions=20, market='SPY', tone=None):
    """Long-only: hold each name for `hold` days after a day whose material LLM-labelled news is net good
    (Tetlock, Saar-Tsechansky & Macskassy 2008; Lopez-Lira & Tang 2023). Labels: ``lab.data.news_labels``."""
    close = p['close']
    names = [c for c in close.columns if c != market and not str(c).startswith('^')]
    if tone is None:
        tone = _cached_tone(tuple(names), tuple(close.index), label_set, min_materiality)
    return hold_events((tone[names] > 0).astype(float), hold, max_positions)

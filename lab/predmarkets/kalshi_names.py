"""Human-readable names for Kalshi tickers ("Bitcoin $85,500 or above at 8am ET, Sep 25"
instead of KXBTCD-26SEP2508-T85499.99), from each market's own title fields, cached in SQLite
so each ticker is fetched once. A failed lookup is cached too, for ``MISS_TTL_S``, so a down endpoint
costs one fetch per ticker per TTL instead of one on every desk build."""
from __future__ import annotations

import json
import logging
import math
import re
import sqlite3
import time
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

KALSHI = 'https://api.elections.kalshi.com/trade-api/v2'
NY = ZoneInfo('America/New_York')
MISS_TTL_S = 15 * 60  # a failed lookup is not retried for this long
log = logging.getLogger(__name__)
ASSETS = {'KXBTCD': 'Bitcoin', 'KXBTC': 'Bitcoin', 'KXETHD': 'Ethereum', 'KXETH': 'Ethereum'}
# Index, commodity and FX series: name, currency prefix, decimals shown, settlement precision, suffix.
LEVELS = {
    'KXINXU': ('S&P 500', '', 0, 0.01, ''), 'KXINX': ('S&P 500', '', 0, 0.01, ''),
    'KXNASDAQ100U': ('Nasdaq-100', '', 0, 0.01, ''), 'KXNASDAQ100': ('Nasdaq-100', '', 0, 0.01, ''),
    'KXGOLDD': ('Gold', '$', 0, 0.01, ''), 'KXGOLDW': ('Gold', '$', 0, 0.01, ' (weekly)'),
    'KXWTI': ('WTI crude', '$', 2, 0.01, ''), 'KXEURUSD': ('EUR/USD', '', 5, 0.00001, ''),
}


def _when(close_time: str) -> str:
    close = datetime.fromisoformat(close_time.replace('Z', '+00:00')).astimezone(NY)
    h12 = close.hour % 12 or 12
    ampm = 'am' if close.hour < 12 else 'pm'
    hm = f'{h12}{ampm}' if close.minute == 0 else f'{h12}:{close.minute:02d}{ampm}'
    return f"{hm} ET, {close.strftime('%b')} {close.day}"


def _num(x: float, prefix: str, decimals: int) -> str:
    if decimals == 0 and abs(x - round(x)) > 0.004:
        decimals = 2
    return f'{prefix}{x:,.{decimals}f}'


def level_phrase(market: dict, prefix: str = '', decimals: int = 0, step: float = 0.01) -> str | None:
    """'7,845 or above', 'below 7,275', 'between 7,250 and 7,275' from the strike fields. A 'greater'
    strike like 7974.9999 pays from the next settlement tick up, so it reads '7,975 or above'."""
    kind, lo, hi = market.get('strike_type'), market.get('floor_strike'), market.get('cap_strike')
    tick = lambda x: math.floor(round(x / step, 6)) * step + step  # smallest settlement value above x
    round10 = lambda x: abs(x / (10 * step) - round(x / (10 * step))) < 1e-6
    if kind == 'greater' and lo is not None:  # 7974.9999 or 99.49 sit one tick below a round level; 4481 is the level
        return f'{_num(tick(lo), prefix, decimals)} or above' if round10(tick(lo)) and not round10(lo) else f'above {_num(lo, prefix, decimals)}'
    if kind == 'greater_or_equal' and lo is not None:
        return f'{_num(lo, prefix, decimals)} or above'
    if kind == 'less' and hi is not None:
        return f'below {_num(hi, prefix, decimals)}'
    if kind == 'less_or_equal' and hi is not None:
        return f'{_num(hi, prefix, decimals)} or below'
    if kind == 'between' and lo is not None and hi is not None:
        top = tick(hi) if abs(tick(hi) - hi) < step / 50 else hi  # 7274.9999 -> 7,275
        return f'between {_num(lo, prefix, decimals)} and {_num(top, prefix, decimals)}'
    return None


def format_name(market: dict) -> str:
    """Compact name from a Kalshi market payload."""
    ticker = market.get('ticker', '')
    series = ticker.split('-')[0]
    title = re.sub(r'\*\*', '', market.get('title') or '').strip()
    yes = (market.get('yes_sub_title') or market.get('subtitle') or '').strip()
    if series in ASSETS and market.get('close_time'):
        when = _when(market['close_time'])
        level = f'between {yes.replace(" to ", " and $")}' if ' to ' in yes else yes
        return f'{ASSETS[series]} {level} at {when}'
    if series in LEVELS and market.get('close_time'):
        asset, prefix, decimals, step, suffix = LEVELS[series]
        level = level_phrase(market, prefix, decimals, step)
        if level:
            if series == 'KXWTI':  # the day's futures settlement (14:30 ET)
                close = datetime.fromisoformat(market['close_time'].replace('Z', '+00:00')).astimezone(NY)
                return f"{asset} settles {level}, {close.strftime('%b')} {close.day}"
            return f'{asset} {level} at {_when(market["close_time"])}{suffix}'
    if not title:
        return ticker
    norm = lambda x: x.lower().replace(',', '')
    words = [w for w in norm(yes).split() if w not in ('above', 'below', 'or', 'the')]
    return title if not yes or all(w in norm(title) for w in words) else f'{title.rstrip("?")}: {yes}'


def _db(con: sqlite3.Connection) -> None:
    con.execute('CREATE TABLE IF NOT EXISTS market_names(ticker TEXT PRIMARY KEY, name TEXT, title TEXT, close_time TEXT)')
    con.execute('CREATE TABLE IF NOT EXISTS market_name_misses(ticker TEXT PRIMARY KEY, retry_at REAL, error TEXT)')


def fetch_market(ticker: str) -> dict:
    """One market from Kalshi's public API (the only network call here; tests stub it)."""
    with urllib.request.urlopen(urllib.request.Request(f'{KALSHI}/markets/{ticker}', headers={'User-Agent': 'desk'}), timeout=15) as r:
        return json.load(r)['market']


def name(con: sqlite3.Connection, ticker: str, market: dict | None = None, clock=time.time) -> str:
    """Cached name; fetches the market from the public API the first time (falls back to the ticker). A failed
    fetch is remembered in ``market_name_misses`` and logged once; the ticker is not fetched again until
    ``MISS_TTL_S`` has passed."""
    _db(con)
    row = con.execute('SELECT name FROM market_names WHERE ticker=?', (ticker,)).fetchone()
    if row:
        return row[0]
    now = clock()
    if market is None:
        miss = con.execute('SELECT retry_at FROM market_name_misses WHERE ticker=?', (ticker,)).fetchone()
        if miss and now < miss[0]:
            return ticker
    try:
        if market is None:
            market = fetch_market(ticker)
        label = format_name(market)
    except Exception as e:
        error = f'{type(e).__name__}: {e}'[:200]
        log.warning('Kalshi name lookup failed for %s (%s); retry after %d s', ticker, error, MISS_TTL_S)
        con.execute('INSERT OR REPLACE INTO market_name_misses(ticker,retry_at,error) VALUES(?,?,?)',
                    (ticker, now + MISS_TTL_S, error))
        return ticker
    con.execute('INSERT OR REPLACE INTO market_names(ticker,name,title,close_time) VALUES(?,?,?,?)',
                (ticker, label, market.get('title'), market.get('close_time')))
    con.execute('DELETE FROM market_name_misses WHERE ticker=?', (ticker,))
    return label


def remember(con: sqlite3.Connection, market: dict) -> None:
    """Store a name from a market payload we already have (no extra request)."""
    if market.get('ticker'):
        _db(con)
        con.execute('INSERT OR IGNORE INTO market_names(ticker,name,title,close_time) VALUES(?,?,?,?)',
                    (market['ticker'], format_name(market), market.get('title'), market.get('close_time')))


def names(con: sqlite3.Connection, tickers) -> dict[str, str]:
    return {t: name(con, t) for t in dict.fromkeys(tickers) if t}

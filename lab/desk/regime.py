"""The market read: today's market, the risk regime, where the bot's own signals point, and what the bot will trade
today and why. One structured document (``market_read``) for the terminal, the desk brief and the cloud desk analyst.

Free data only. Every fetch is cached, has a short timeout and fails soft: a source that is down leaves its gauge
``null`` (or its last cached value) and is reported in ``sources``; it never stops the rest of the read, and the
terminal builds the read in its own thread so it never delays the trader.

* VIX, VIX9D, VIX3M: CBOE's free daily history CSVs and delayed quotes (about 15 min late) for the intraday level;
  without quotes the gauge says "as of last close". * Crypto Fear & Greed: alternative.me (daily). Stock Fear & Greed:
  CNN's *unofficial* endpoint, labelled so and dropped silently when it refuses. * Cross-asset prices: Alpaca daily bars
  (SIP, IEX fallback) and snapshots with ``lab.desk.intel``'s keys; crypto needs none. * US Treasury par yields (``rates``):
  the Treasury's official daily CSV, on the bond-market calendar (``lab.calendars.bond``). Context only, not a score
  input.

Risk-on/risk-off score (-100..100), with **no fitted weights** (nothing tuned on returns). Each scored component is a
z-score against its own past year, signed so positive = risk-on:

* VIX level: -(ln VIX - 1y mean) / 1y sd. VIX term structure: -(VIX/VIX3M - 1y mean) / 1y sd. * Ratios and single
  assets: 20-day log change / 1y sd of 20-day changes (not de-meaned): credit (HYG vs IEF, +), breadth (RSP vs SPY, +),
  small caps (IWM vs SPY, +), stocks vs long bonds (SPY vs TLT, +), dollar (UUP, -), gold vs stocks (GLD vs SPY, -),
  bitcoin (+). * Oil (USO) and the fear & greed indices are shown, not scored.

Each z is clipped to [-2, 2]; the score is 50 x the equal-weighted mean of the current ones (a stale or missing
component is left out and named, ``score_gate``). A component reads risk-on at z >= 0.5 and risk-off at z <= -0.5; the
regime is risk-on at score >= 25 and risk-off at <= -25. Counted components serve ``contribution_pts``, which sum
exactly to the unrounded score (``reconcile``); ``previous_score`` is the prior session's score by the same method.

One rounding rule: every number this module serves or prints is rounded half away from zero on its exact decimal value
(``half_up``, ``fmt_num``, ``fmt_pct``). Exceptions: an order's own ``why`` (verbatim from ``lab.trading.live``) and
``lab/desk/brief.py``'s brief.

Leanings (SPY, QQQ, IWM, TLT, GLD, USO, UUP, BTC, ETH, plus the live plan's ETFs, ``plan_etfs``) use the bot's own trend
rules with the live sleeves' parameters (``lab.trading.live.passing``) on completed daily sessions only (NYSE calendar for ETFs,
UTC day for crypto). Confidence is how clearly the rules agree, not the odds of today's close. Today's move is shown
beside the lean, labelled intraday only while its session is open.

The answer (``market_answer``): ``answer.clauses`` is the read's one line, at most four clauses of served facts, each
with its ``ref`` and ``basis``. Never AI text or P&L. The news is ranked by what the book holds (``top_news``).
"""
from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import statistics
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from zoneinfo import ZoneInfo

from lab.desk import intel as intel_mod  # imported here, never inside the fetch threads (concurrent imports can fail)
from lab.desk.alphas import SHORT as SLEEVE_SHORT, WORD as ANSWER_SLEEVE  # the one sleeve-name table (lab/desk/alphas.py LABELS)

NY = ZoneInfo('America/New_York')
CBOE_HISTORY = 'https://cdn.cboe.com/api/global/us_indices/daily_prices/{}_History.csv'
CBOE_QUOTE = 'https://cdn.cboe.com/api/global/delayed_quotes/quotes/_{}.json'
FNG_CRYPTO = 'https://api.alternative.me/fng/?limit=30'
FNG_STOCKS = 'https://production.dataviz.cnn.io/index/fearandgreed/graphdata'
ALPACA_DATA = 'https://data.alpaca.markets'
from lab.macro.regime_rates import TENORS, TREASURY_CSV, TREASURY_GRACE, parse_treasury_csv, _bp, treasury_due, rates_view
BROWSER_UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0 Safari/537.36'
TIMEOUT = 8          # seconds per request
DEADLINE = 25        # seconds for all fetches of one read
TTL = {'vix_history': 3600, 'vix_quote': 120, 'fng_crypto': 1800, 'fng_stocks': 900, 'bars': 6 * 3600, 'snapshots': 60,
       'treasury': 3600, 'bars_retry': 600}
# A session's daily bar counts as completed this long after its close. NYSE: 20 minutes (past Alpaca's 15-minute SIP
# window, where an ``end`` inside it falls back to IEX, and the auction prints). Crypto: 10 minutes after the UTC day
# ends, so a bar is never cached before it is final.
BAR_SETTLE = {'nyse': timedelta(minutes=20), 'utc': timedelta(minutes=10)}
# Heuristics, not publisher rules: a Treasury curve is overdue only when older than the bond-market business day before
# (now - TREASURY_GRACE, regime_rates'); alternative.me's daily value (stamped 00:00 UTC) is expected FNG_CRYPTO_GRACE later.
FNG_CRYPTO_GRACE = timedelta(hours=6)

STOCKS = ('SPY', 'QQQ', 'IWM', 'RSP', 'HYG', 'IEF', 'TLT', 'UUP', 'GLD', 'USO')
CRYPTO = ('BTC/USD', 'ETH/USD')
ASSETS = (('SPY', 'SPY', 'S&P 500'), ('QQQ', 'QQQ', 'Nasdaq 100'), ('IWM', 'IWM', 'Russell 2000'), ('TLT', 'TLT', 'Treasuries 20y+'),
          ('GLD', 'GLD', 'Gold'), ('USO', 'USO', 'Crude oil'), ('UUP', 'UUP', 'US dollar'), ('BTC', 'BTC/USD', 'Bitcoin'),
          ('ETH', 'ETH/USD', 'Ether'))
# The leanings universe: ASSETS plus the plan's ETFs (``plan_etfs``), derived from the plan. Display names of known
# cross-asset ETFs; others by ticker.
PLAN_LEANINGS_MAX = 24  # bounds the bar request and the read when a sleeve's universe is large
ETF_NAMES = {'EFA': 'Developed markets ex-US', 'EEM': 'Emerging markets', 'IEF': 'Treasuries 7-10y', 'LQD': 'Investment-grade credit',
             'DBC': 'Commodities', 'VNQ': 'US real estate (REITs)', 'DIA': 'Dow Jones 30', 'BIL': 'Treasury bills 1-3m',
             'HYG': 'High-yield credit', 'RSP': 'S&P 500 equal weight', 'SVXY': 'Short VIX futures', 'EWA': 'Australia',
             'EWC': 'Canada', 'EWG': 'Germany', 'EWJ': 'Japan', 'EWU': 'United Kingdom'}
TICKER = re.compile(r'[A-Z][A-Z0-9.]{0,9}')
# key, name, numerator, denominator (None: the asset alone), sign (+1: a rise is risk-on), scored
RATIOS = (('credit', 'Credit (HYG vs IEF)', 'HYG', 'IEF', 1, True),
          ('breadth', 'Breadth (equal-weight RSP vs SPY)', 'RSP', 'SPY', 1, True),
          ('small_caps', 'Small caps (IWM vs SPY)', 'IWM', 'SPY', 1, True),
          ('rates', 'Stocks vs long bonds (SPY vs TLT)', 'SPY', 'TLT', 1, True),
          ('dollar', 'US dollar (UUP)', 'UUP', None, -1, True),
          ('gold', 'Gold vs stocks (GLD vs SPY)', 'GLD', 'SPY', -1, True),
          ('oil', 'Crude oil (USO)', 'USO', None, 1, False),
          ('crypto', 'Bitcoin', 'BTC/USD', None, 1, True))
WINDOW, YEAR, Z_READ, Z_CLIP, LABEL_AT = 20, 252, 0.5, 2.0, 25
LABEL_BUFFER = 5  # hysteresis buffer (issue #1784): enter at +/-25, release to neutral at +/-20
# The 11 SPDR sector ETFs: in the same daily-bar request as STOCKS, bars only.
SECTORS = (('XLK', 'Technology Select Sector SPDR ETF'), ('XLF', 'Financial Select Sector SPDR ETF'),
           ('XLV', 'Health Care Select Sector SPDR ETF'), ('XLE', 'Energy Select Sector SPDR ETF'),
           ('XLI', 'Industrial Select Sector SPDR ETF'), ('XLY', 'Consumer Discretionary Select Sector SPDR ETF'),
           ('XLP', 'Consumer Staples Select Sector SPDR ETF'), ('XLU', 'Utilities Select Sector SPDR ETF'),
           ('XLB', 'Materials Select Sector SPDR ETF'), ('XLRE', 'Real Estate Select Sector SPDR ETF'),
           ('XLC', 'Communication Services Select Sector SPDR ETF'))
SECTOR_SMA = 200
# Metric provenance (#234). ``calc_version`` per formula: bump the formula's constant whenever its calculation changes.
CALC_VERSION = {'ratio_change': 'regime-1', 'ratio_z': 'regime-1', 'vix_level': 'regime-1', 'vix_level_z': 'regime-1',
                'vix_term': 'regime-1', 'vix_term_z': 'regime-1', 'regime_score': 'regime-1',
                'vix_gauge': 'gauge-1', 'fear_greed': 'gauge-1', 'leaning': 'leaning-2', 'leaning_today': 'leaning-3',
                'sector_ret': 'sector-2', 'sector_vs_spy': 'sector-2', 'sector_trend': 'sector-2',
                'sector_streak': 'sector-2'}
# Freshness is judged per input datum (``datum_status``): a daily bar is fresh while its session is at least the last
# NYSE trading day before today (New York), or yesterday's UTC day for crypto. Quotes and trades have their own bounded
# age.
QUOTE_MAX_AGE_MIN = 30  # a quote or trade older than this during NYSE hours (any time, for crypto) is stale
# An ETF trade stamped at most this long after its session's close is still that session's close (timestamp jitter);
# anything later is extended hours, never the close. Bounds only the leaning's close claim (``closing_trade``), never a
# regime component's latest price.
CLOSE_PRINT_GRACE_S = 2
STATUS_RANK = {'ok': 0, 'partial': 1, 'stale': 2, 'missing': 3}
# Defaults when the registry cannot be read (the live sleeves' selected parameters on 2026-09-25).
RULES = {'etf': {'sma': ('etf-sma-trend', 150, 0.02), 'momentum': ('etf-tsmom-ls', 126, 0)},
         'crypto': {'sma': ('crypto-trend-basket', 50, 0.0), 'momentum': ('crypto-trend', 112, 0)}}
MACRO = re.compile(r'\b(fed|fomc|powell|rate (cut|hike)s?|interest rates?|inflation|cpi|pce|payrolls?|jobs report|unemployment|'
                   r'gdp|recession|treasury yields?|bond yields?|10-year|tariffs?|opec|ecb|bank of japan|boj|debt ceiling|'
                   r'shutdown|sanctions?|stimulus|default)\b', re.I)
ANALYST = re.compile(r'\b(upgrades?|downgrades?|maintains|reiterates|initiates coverage|price target)\b', re.I)
FLUFF = re.compile(r"stocks? to (buy|watch)|what['’]?s (going on|happening)|here['’]?s (how|why|what)|years ago|would be worth|"
                   r"would have made|"
                   r"invested in|live on cnbc|\bbefore lunch\b|\bmovers\b|market wrap|price over the last", re.I)
TIER1 = re.compile(r'reuters|bloomberg|wall street journal|wsj|financial times|\bft\b|cnbc|associated press|\bap\b|dow jones', re.I)
CATALYST_IMPORTANCE = {'Fed decision': 3, 'CPI': 3, 'Nonfarm payrolls': 3, 'Core PCE': 2, 'GDP': 2, 'Unemployment rate': 2,
                       'Jobless claims': 1}
SCANNER_TEXT = {'ai_forecast': ('AI forecasts', 'the research routine’s and desk analyst’s probabilities vs the Kalshi mid; trades when the '
                                                'market sits outside the AI band by more than fees (unproven, demo)'),
                'cross_venue': ('Kalshi vs Polymarket', 'mapped macro questions priced differently on the two venues'),
                'event_consensus': ('Kalshi games', 'games matched to Polymarket and sportsbooks'),
                'probability_parity': ('Kalshi vs Polymarket parity', 'cross-venue probability parity arb above 2.5¢ net edge (demo)')}

_CACHE: dict[str, tuple[float, object]] = {}
_FEED: dict[str, str] = {}  # 'stocks' -> the Alpaca feed ('sip' or 'iex') of the last successful stock-bar fetch
_STATUS: dict[str, dict] = {}  # source -> {ok, as_of, error}
_LOCK = threading.Lock()


# ------------------------------------------------------------------ fetching (cached, bounded, fail-soft)

def _fetch(url: str, headers: dict | None = None, timeout: float = TIMEOUT) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'research-desk/regime', **(headers or {})}),
                                timeout=timeout) as r:
        return r.read()


def cached(key: str, ttl, fn, source: str | None = None):
    """``fn()`` at most every ``ttl`` s (or ``ttl(value)``); on failure the last good value (else None)."""
    with _LOCK:
        hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < (ttl(hit[1]) if callable(ttl) else ttl):
        return hit[1]
    try:
        value = fn()
    except Exception as e:
        _STATUS[source or key] = {'ok': False, 'error': f'{type(e).__name__}: {str(e)[:80]}', 'at': _iso(datetime.now(timezone.utc))}
        return hit[1] if hit else None
    with _LOCK:
        _CACHE[key] = (time.time(), value)
    _STATUS[source or key] = {'ok': True, 'error': None, 'at': _iso(datetime.now(timezone.utc))}
    return value


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat(timespec='seconds')


def parse_cboe_csv(text: str) -> list[tuple[str, float]]:
    """CBOE index history (DATE,OPEN,HIGH,LOW,CLOSE with MM/DD/YYYY dates) -> [(ISO date, close)], oldest first."""
    out = []
    for row in csv.DictReader(io.StringIO(text)):
        try:
            m, d, y = row['DATE'].split('/')
            out.append((f'{int(y):04d}-{int(m):02d}-{int(d):02d}', float(row['CLOSE'])))
        except (KeyError, ValueError, AttributeError):
            continue
    return sorted(out)


def parse_cboe_quote(body: dict) -> dict | None:
    """CBOE delayed quote -> {price, prev_close, at}. ``last_trade_time`` is Chicago/New York local time."""
    d = (body or {}).get('data') or {}
    price, prev = d.get('current_price'), d.get('prev_day_close')
    if not isinstance(price, (int, float)) or price <= 0:
        return None
    at = None
    if d.get('last_trade_time'):
        try:
            at = _iso(datetime.fromisoformat(d['last_trade_time']).replace(tzinfo=NY))
        except ValueError:
            at = None
    return {'price': float(price), 'prev_close': float(prev) if isinstance(prev, (int, float)) and prev > 0 else None, 'at': at}


FNG_HISTORY = 30  # points of Fear & Greed history served for a sparkline (both upstreams return about this much)


def fng_history(points) -> list[dict]:
    """``[{date, value}]`` oldest first, one per UTC day, at most FNG_HISTORY; bad points skipped, never raises."""
    by_day: dict[str, tuple[float, int]] = {}
    for t, v in points or ():
        if isinstance(t, bool) or isinstance(v, bool):
            continue
        try:
            t, v = float(t), float(v)
            if not (math.isfinite(t) and math.isfinite(v)):
                continue
            day = datetime.fromtimestamp(t, timezone.utc).date().isoformat()
        except (TypeError, ValueError, OverflowError, OSError):
            continue
        if day not in by_day or t >= by_day[day][0]:
            by_day[day] = (t, int(half_up(v)))  # the read's one rounding rule (half away from zero)
    return [{'date': d, 'value': by_day[d][1]} for d in sorted(by_day)[-FNG_HISTORY:]]


def parse_crypto_fng(body: dict) -> dict | None:
    rows = (body or {}).get('data') or []
    if not rows:
        return None
    now = rows[0]
    value = int(now['value'])
    prev = int(rows[1]['value']) if len(rows) > 1 else None
    week = int(rows[7]['value']) if len(rows) > 7 else None
    history = fng_history((r.get('timestamp'), r.get('value')) for r in rows if isinstance(r, dict))
    return {'value': value, 'label': now.get('value_classification'), 'source': 'alternative.me',
            'as_of': _iso(datetime.fromtimestamp(int(now['timestamp']), timezone.utc)),
            'previous': prev, 'week_ago': week, 'history': history}


def parse_cnn_fng(body: dict) -> dict | None:
    fg = (body or {}).get('fear_and_greed') or {}
    if not isinstance(fg.get('score'), (int, float)):
        return None
    r = lambda x: int(half_up(x)) if half_up(x) is not None else None  # the read's one rounding rule
    hist = (body or {}).get('fear_and_greed_historical')
    points = hist.get('data') if isinstance(hist, dict) and isinstance(hist.get('data'), list) else []
    history = fng_history(((p.get('x') / 1000 if isinstance(p.get('x'), (int, float)) else None), p.get('y'))
                          for p in points if isinstance(p, dict))  # x: epoch milliseconds
    return {'value': r(fg['score']), 'label': str(fg.get('rating') or '').title() or None, 'source': 'CNN (unofficial endpoint)',
            'unofficial': True, 'as_of': fg.get('timestamp'), 'previous': r(fg.get('previous_close')), 'week_ago': r(fg.get('previous_1_week')),
            'history': history}


def vix_history() -> dict[str, list[tuple[str, float]]]:
    """{name: [(ISO date, close)]} for VIX, VIX9D, VIX3M plus ``fetched_at`` {name: ISO time}."""
    out, fetched = {}, {}
    for name in ('VIX', 'VIX9D', 'VIX3M'):
        rows = cached(f'cboe:{name}', TTL['vix_history'],
                      lambda name=name: parse_cboe_csv(_fetch(CBOE_HISTORY.format(name), {'User-Agent': BROWSER_UA}).decode()),
                      source='cboe_history')
        if rows:
            out[name] = rows
            with _LOCK:
                hit = _CACHE.get(f'cboe:{name}')
            if hit:
                fetched[name] = _iso(datetime.fromtimestamp(hit[0], timezone.utc))
    if out:
        out['fetched_at'] = fetched
    return out


def vix_quotes() -> dict[str, dict]:
    out = {}
    for name in ('VIX', 'VIX9D', 'VIX3M'):
        q = cached(f'cboe-quote:{name}', TTL['vix_quote'],
                   lambda name=name: parse_cboe_quote(json.loads(_fetch(CBOE_QUOTE.format(name), {'User-Agent': BROWSER_UA}))),
                   source='cboe_quotes')
        if q:
            out[name] = q
    return out


def fear_greed() -> dict:
    crypto = cached('fng:crypto', TTL['fng_crypto'], lambda: parse_crypto_fng(json.loads(_fetch(FNG_CRYPTO))), source='fng_crypto')
    stocks = cached('fng:stocks', TTL['fng_stocks'], lambda: parse_cnn_fng(json.loads(_fetch(
        FNG_STOCKS, {'User-Agent': BROWSER_UA, 'Accept': 'application/json', 'Referer': 'https://www.cnn.com/'}))), source='fng_stocks')
    return {'stocks': stocks, 'crypto': crypto}


def _alpaca_headers() -> dict | None:
    return intel_mod._alpaca_headers()


# a fetch where a reference symbol stops short of its session is retried: SPY and every sector ETF it carries (#2219)
BAR_REFERENCE = {'stocks': ('SPY',) + tuple(s for s, _ in SECTORS), 'crypto': ('BTC/USD',)}


def _tickers(extra=()) -> tuple[str, ...]:
    """US tickers of ``extra`` (no crypto pair, nothing malformed), in order, once."""
    return tuple(dict.fromkeys(s for s in extra or () if isinstance(s, str) and TICKER.fullmatch(s)))


def extra_stocks(extra=()) -> tuple[str, ...]:
    """The plan's ETFs (``plan_etfs``) that the stock bar request does not already carry (``STOCKS``, ``SECTORS``)."""
    have = set(STOCKS) | {s for s, _ in SECTORS}
    return tuple(s for s in _tickers(extra) if s not in have)


def daily_bars(now: datetime, extra=()) -> dict[str, list[dict]]:
    """Completed daily bars (about 18 months) per stock and coin: {symbol: [{d, o, h, l, c}]}, through ``bars_through``.
    One request for stocks (SIP, IEX fallback; ``extra``: the plan ETFs) and one for crypto, bounded by RFC 3339
    timestamps (``_bars``). Cached under the session it runs through, so a pre-close fetch is never served as that
    session's; a fetch whose ``BAR_REFERENCE`` stops short is retried after ``TTL['bars_retry']``. When a new session's
    fetch fails, the last good bars are served and their dates read stale (``datum_status``), never current."""
    plus = extra_stocks(extra)

    def stocks(through):
        headers = _alpaca_headers()
        if not headers:
            raise RuntimeError('Alpaca keys not configured')
        last = None
        for feed in ('sip', 'iex'):
            try:  # the sector ETFs ride in the same request (#234), and the plan's ETFs
                out = _bars(f'{ALPACA_DATA}/v2/stocks/bars', STOCKS + tuple(s for s, _ in SECTORS) + plus, through, 'nyse', headers,
                            {'adjustment': 'all', 'feed': feed})
                _FEED['stocks'] = feed
                return out
            except Exception as e:
                last = e
        raise last

    def crypto(through):
        return _bars(f'{ALPACA_DATA}/v1beta3/crypto/us/bars', CRYPTO, through, 'utc', None, {})
    out = {}
    for key, fn, cal, more in (('stocks', stocks, 'nyse', plus), ('crypto', crypto, 'utc', ())):
        through = bars_through(now, cal)
        prefix = f'bars:{key}:'
        own = prefix + through + ('+' + ','.join(sorted(more)) if more else '')
        session = lambda k, prefix=prefix: k[len(prefix):].split('+', 1)[0]
        ttl = lambda v, key=key, through=through: TTL['bars'] if _reaches(v, BAR_REFERENCE[key], through) else TTL['bars_retry']
        got = cached(own, ttl, lambda fn=fn, through=through: fn(through), source=f'alpaca_bars:{key}')
        with _LOCK:
            others = sorted((k for k in _CACHE if k.startswith(prefix) and k != own and session(k) <= through),
                            key=lambda k: (session(k), k))
            if got is not None:
                for k in others:  # one session's bars at a time
                    del _CACHE[k]
            elif others:  # this fetch failed: the last good bars, whose own dates read stale when older
                got = _CACHE[others[-1]][1]
        out.update(got or {})
    return out


def _reaches(bars, symbols: tuple[str, ...], through: str) -> bool:
    """Whether a fetch is complete: the first symbol has bars through ``through`` and so does every other one it holds
    (a symbol without any bars is ``missing``, not late)."""
    bars = bars or {}
    return bool(bars.get(symbols[0])) and all(rows[-1]['d'] >= through for rows in (bars.get(s) for s in symbols) if rows)


def _bar_bounds(through: str, calendar: str) -> tuple[str, str]:
    """RFC 3339 ``start`` and ``end`` (UTC) of a daily-bar request through session ``through``. NYSE: ``end`` is the
    session's close (``session_close``), keeping its bar and excluding the next. Crypto: the UTC day's last second.
    ``start`` is about 18 months earlier, at a session start of the same calendar."""
    d = date.fromisoformat(through)
    first = d - timedelta(days=560)
    z = lambda t: t.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    if calendar == 'utc':
        return f'{first.isoformat()}T00:00:00Z', f'{through}T23:59:59Z'
    return (z(datetime(first.year, first.month, first.day, tzinfo=NY)),
            z(datetime(d.year, d.month, d.day, *session_close(d), tzinfo=NY)))


def _bars(url: str, symbols, through: str, calendar: str, headers: dict | None, extra: dict) -> dict[str, list[dict]]:
    """Daily bars of ``symbols`` through session ``through`` (``_bar_bounds``); later bars are dropped."""
    start, end = _bar_bounds(through, calendar)
    out: dict[str, list[dict]] = {}
    token = None
    for _ in range(6):
        q = {'symbols': ','.join(symbols), 'timeframe': '1Day', 'start': start, 'end': end, 'limit': 10000, **extra,
             **({'page_token': token} if token else {})}
        body = json.loads(_fetch(f'{url}?{urllib.parse.urlencode(q)}', headers))
        for s, rows in (body.get('bars') or {}).items():
            out.setdefault(s, []).extend({'d': r['t'][:10], 'o': r['o'], 'h': r['h'], 'l': r['l'], 'c': r['c']} for r in rows
                                         if str(r.get('t'))[:10] <= through)
        token = body.get('next_page_token')
        if not token:
            break
    if not out:
        raise RuntimeError('no bars')
    return out


def live_prices(extra=()) -> dict[str, dict]:
    """Latest trade per symbol: {symbol: {price, at, prev_close, daily_bar, seen_at, fetched_at}} (``_snap``; ``extra``:
    the plan ETFs). ``fetched_at`` is stamped inside each fetch, so a snapshot served again after a failed refresh keeps
    its own fetch time."""
    sector_syms = [s for s, _ in SECTORS]
    symbols = list(STOCKS) + [s for s in sector_syms if s not in STOCKS] + [s for s in _tickers(extra) if s not in STOCKS and s not in sector_syms]

    def stocks():
        headers = _alpaca_headers()
        if not headers:
            raise RuntimeError('Alpaca keys not configured')
        sent = _iso(datetime.now(timezone.utc))  # before the request: the snapshot is no older than this
        return {s: _snap(v, sent) for s, v in intel_mod._snapshots(headers, symbols).items()}

    def crypto():
        sent = _iso(datetime.now(timezone.utc))
        body = json.loads(_fetch(f"{ALPACA_DATA}/v1beta3/crypto/us/snapshots?symbols={','.join(CRYPTO)}"))
        return {s: _snap(v, sent) for s, v in (body.get('snapshots') or {}).items()}
    out = {}
    for key, fn in (('stocks', stocks), ('crypto', crypto)):
        out.update(cached(f'snap:{key}', TTL['snapshots'], fn, source=f'alpaca_snapshots:{key}') or {})
    return {s: v for s, v in out.items() if v}


SNAPSHOT_STAMPS = ('latestTrade', 'latestQuote', 'minuteBar', 'dailyBar')


def _snap(v: dict, fetched_at: str | None = None) -> dict | None:
    """{price, at, prev_close} of the latest trade, plus ``daily_bar`` {t, c}: the snapshot's regular-session bar (on
    IEX a proxy for the SIP close, without extended hours). ``seen_at`` is the snapshot's newest own timestamp
    (``SNAPSHOT_STAMPS``). A closed session's close is read from it only when ``seen_at`` or ``fetched_at`` is at or
    after that close (``cached`` may keep serving a pre-close snapshot)."""
    trade = (v or {}).get('latestTrade') or {}
    if not trade.get('p'):
        return None
    out = {'price': float(trade['p']), 'at': trade.get('t'), 'prev_close': ((v.get('prevDailyBar') or {}).get('c'))}
    day = v.get('dailyBar') or {}
    if day.get('t') and day.get('c'):
        out['daily_bar'] = {'t': day['t'], 'c': float(day['c'])}
    stamps = [s for s in ((v.get(k) or {}).get('t') for k in SNAPSHOT_STAMPS) if _when(s)]
    out['seen_at'] = max(stamps, key=_when) if stamps else None
    if fetched_at:
        out['fetched_at'] = fetched_at
    return out


# parse_treasury_csv is imported from .regime_rates


def treasury_curve(now: datetime) -> dict | None:
    """The par yield curve records of this New York month (plus last month's when this one has fewer than two):
    {records, url, retrieved_at, retrieval_error, comparison_error}; each month cached ``TTL['treasury']``.

    ``retrieved_at`` is the fetch time of the month supplying the latest record; ``retrieval_error`` that month's latest
    failure (its records are then the last good ones, with their own dates); ``comparison_error`` last month's failure
    when it was needed only for the previous record. When this month fails with nothing cached, last month's records are
    served with this month's error; None only when neither has records."""
    month = now.astimezone(NY).date().replace(day=1)
    prior = (month - timedelta(days=1)).replace(day=1)
    keys = {m: m.strftime('%Y%m') for m in (month, prior)}

    def one(m: date):
        key = keys[m]
        return cached(f'treasury:{key}', TTL['treasury'], lambda: parse_treasury_csv(_fetch(TREASURY_CSV.format(month=key)).decode('utf-8-sig')),
                      source=f'treasury:{key}')

    def failed(m: date) -> str | None:
        attempt = _STATUS.get(f'treasury:{keys[m]}') or {}
        return attempt.get('error') if attempt.get('ok') is False else None

    def fetched(m: date) -> str | None:
        with _LOCK:
            hit = _CACHE.get(f'treasury:{keys[m]}')
        return _iso(datetime.fromtimestamp(hit[0], timezone.utc)) if hit else None
    rows = one(month)
    served = [month]
    if rows is None:  # this month failed with nothing cached: last month's records, labelled with the failure
        older = one(prior)
        if not older:
            return None
        rows, supplier, served = older, prior, [month, prior]
        out = {'records': rows, 'url': TREASURY_CSV.format(month=keys[prior]), 'retrieved_at': fetched(prior),
               'retrieval_error': failed(month) or failed(prior), 'comparison_error': None}
    else:
        supplier, url, comparison_error = month, TREASURY_CSV.format(month=keys[month]), None
        if len(rows) < 2:
            served.append(prior)
            older = one(prior) or []
            if not rows:  # an empty month: last month supplies the records, and its failure is served (#500 QA503D-1)
                supplier, url = prior, TREASURY_CSV.format(month=keys[prior])
            elif rows:
                comparison_error = failed(prior)
            rows = sorted({r['date']: r for r in older + rows}.values(), key=lambda r: r['date'])
        out = {'records': rows, 'url': url, 'retrieved_at': fetched(supplier), 'retrieval_error': failed(supplier),
               'comparison_error': comparison_error}
    with _LOCK:  # a month this read no longer serves keeps no error in source_status (#503 QA)
        for k in [k for k in _STATUS if k.startswith('treasury:') and k.split(':', 1)[1] not in {keys[m] for m in served}]:
            del _STATUS[k]
    return out


def gather(now: datetime | None = None, deadline: float = DEADLINE, extra=()) -> dict:
    """Every free input, fetched in parallel within ``deadline`` s (late = missing); ``extra``: ``plan_etfs``."""
    now = now or datetime.now(timezone.utc)
    jobs = {'vix_history': vix_history, 'vix_quotes': vix_quotes, 'fear_greed': fear_greed,
            'bars': lambda: daily_bars(now, extra), 'live': lambda: live_prices(extra), 'rates': lambda: treasury_curve(now)}
    pool = ThreadPoolExecutor(max_workers=len(jobs), thread_name_prefix='regime')
    futures = {k: pool.submit(fn) for k, fn in jobs.items()}
    wait(futures.values(), timeout=deadline)
    pool.shutdown(wait=False, cancel_futures=True)
    out = {}
    for k, f in futures.items():
        try:
            out[k] = f.result(timeout=0) if f.done() else None
        except Exception:
            out[k] = None
    out['bar_feed'] = f"alpaca-{_FEED['stocks']}" if _FEED.get('stocks') else None
    return out


def source_status() -> dict:
    return {k: dict(v) for k, v in _STATUS.items()}


# ------------------------------------------------------------------ metric provenance (#234, pure)

def _when(stamp) -> datetime | None:
    """An ISO time (``Z``, nanoseconds and all, as Alpaca writes them) -> aware UTC datetime, else None."""
    if isinstance(stamp, datetime):
        return stamp.astimezone(timezone.utc)
    try:
        text = re.sub(r'(\.\d{6})\d+', r'\1', str(stamp).replace('Z', '+00:00'))
        t = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _trading_day(d: date) -> bool:
    try:
        from lab.calendars.nyse import HOLIDAYS  # the repo's NYSE calendar
    except Exception:
        return d.weekday() < 5
    return d.weekday() < 5 and d.isoformat() not in HOLIDAYS


def session_close(d: date) -> tuple[int, int]:
    """(hour, minute) New York of ``d``'s close: 13:00 on a listed early close, else 16:00."""
    try:
        from lab.calendars.nyse import close_time
    except Exception:
        return 16, 0
    return close_time(d)


def _covered(d: date) -> bool:
    try:
        from lab.calendars.nyse import covers
    except Exception:
        return False
    return covers(d)


def expected_session(now: datetime, calendar: str = 'nyse') -> str:
    """Newest session a next-day daily source can have: last NYSE day before today, or yesterday UTC."""
    if calendar == 'utc':
        return (now.astimezone(timezone.utc).date() - timedelta(days=1)).isoformat()
    return previous_sessions(now.astimezone(NY).date().isoformat(), 1)[0]


def bars_through(now: datetime, calendar: str = 'nyse') -> str:
    """Session the bars are requested through: last NYSE close ``BAR_SETTLE`` past, or last ended UTC day."""
    if calendar == 'utc':
        return ((now - BAR_SETTLE['utc']).astimezone(timezone.utc).date() - timedelta(days=1)).isoformat()
    return last_closed_session(now - BAR_SETTLE['nyse'])


def due_session(d: dict, now: datetime) -> str:
    """The session a daily datum must reach to read fresh: ``due`` when given; ``bars``: ``bars_through``; ``cnn``: the
    last closed NYSE session; ``fng_crypto``: the UTC day of now - ``FNG_CRYPTO_GRACE``; otherwise ``expected_session``.
    The ``cnn`` and ``fng_crypto`` rules are heuristics (no published schedule)."""
    cal = d.get('calendar', 'nyse')
    schedule = d.get('schedule')
    if d.get('due'):
        return d['due']
    if schedule == 'bars':
        return bars_through(now, cal)
    if schedule == 'cnn':
        return last_closed_session(now)
    if schedule == 'fng_crypto':
        return (now - FNG_CRYPTO_GRACE).astimezone(timezone.utc).date().isoformat()
    return expected_session(now, cal)


def previous_sessions(day: str, n: int) -> list[str]:
    """The ``n`` NYSE sessions before ``day`` (exclusive), newest first."""
    d, out = date.fromisoformat(day), []
    while len(out) < n:
        d -= timedelta(days=1)
        if _trading_day(d):
            out.append(d.isoformat())
    return out


def in_session(now: datetime) -> bool:
    """NYSE regular hours: 09:30 New York on a trading day to its ``session_close``."""
    local = now.astimezone(NY)
    return _trading_day(local.date()) and (9, 30) <= (local.hour, local.minute) < session_close(local.date())


def datum(did: str, basis: str, calendar: str = 'nyse', session: str | None = None, at=None, fetched_at=None,
          schedule: str | None = None, due: str | None = None) -> dict:
    """One source datum a metric uses. ``basis='session'``: a daily bar known only by ``observed_session``
    (``observed_at`` null). ``quote``, ``trade``, ``published``: ``at`` is the source's timestamp, the session its date
    (New York for ``nyse``, UTC for ``utc``). ``snapshot``: a snapshot's bar of ``session`` observed at ``at``
    (``_seen``), so a final bar can be told from a partial one. ``fetched_at`` (the leaning's trade only) marks the
    trade as a session's close. ``schedule`` and ``due`` (daily data) feed ``due_session``; all three are internal. No
    session or time: missing."""
    t = None
    if basis == 'snapshot':
        t = _when(at) if at else None
    elif basis != 'session':
        t = _when(at) if at else None
        session = ((t.astimezone(timezone.utc) if calendar == 'utc' else t.astimezone(NY)).date().isoformat()) if t else None
    out = {'id': did, 'observed_session': session, 'observed_at': _iso(t) if t else None, 'observed_at_basis': basis,
           'calendar': calendar}
    seen = _when(fetched_at) if fetched_at else None
    if seen:
        out['fetched_at'] = _iso(seen)
    if schedule:
        out['schedule'] = schedule
    if due:
        out['due'] = due
    return out


def datum_status(d: dict, now: datetime) -> str:
    """``missing`` without a session. ``stale`` when a daily datum is older than its ``due_session``, or a quote or
    trade is older than ``QUOTE_MAX_AGE_MIN`` during NYSE hours (always, for crypto). Outside NYSE hours a quote or
    trade is ``ok`` only as the last closed session's closing context (that session, within ``QUOTE_MAX_AGE_MIN`` of
    ``session_close``; a premarket quote is not the previous close).

    The leaning's trade (carries ``fetched_at``) is judged as ``closing_trade``: stale once its session ended if its
    snapshot was fetched before that end, and outside hours its context ends ``CLOSE_PRINT_GRACE_S`` after the close. A
    regime component's live trade (no ``fetched_at``) keeps the open end, as quotes do. During NYSE hours the leaning's
    ETF trade printed before 09:30 ET is stale. A ``snapshot`` bar is ``ok`` only as the last completed session's final
    bar (observed at or after ``_session_end``; in NYSE hours from a snapshot at most ``QUOTE_MAX_AGE_MIN`` old). Beyond
    the calendar's covered years a ``maybe_early_close`` session reads stale (conservative)."""
    if not d.get('observed_session'):
        return 'missing'
    cal = d.get('calendar', 'nyse')
    if d.get('observed_at_basis') == 'snapshot':
        t = _when(d.get('observed_at'))
        if (t is None or t < _session_end(date.fromisoformat(d['observed_session']), cal)
                or d['observed_session'] < _last_session(cal, now)):
            return 'stale'
        return 'stale' if cal == 'nyse' and in_session(now) and (now - t).total_seconds() / 60 > QUOTE_MAX_AGE_MIN else 'ok'
    if d.get('observed_at_basis') in ('quote', 'trade') and d.get('observed_at'):
        t = _when(d['observed_at'])
        seen = _when(d.get('fetched_at'))  # the leaning's trade only
        if seen is not None:
            end = _session_end(date.fromisoformat(d['observed_session']), cal)
            if now >= end and seen < end:
                return 'stale'
        if cal == 'utc' or in_session(now):
            local = now.astimezone(NY)
            if seen is not None and cal == 'nyse' and t < datetime(local.year, local.month, local.day, 9, 30, tzinfo=NY):
                return 'stale'  # #409 item 2: not a regular-hours price of the open session
            return 'stale' if (now - t).total_seconds() / 60 > QUOTE_MAX_AGE_MIN else 'ok'
        closed = last_closed_session(now)
        c = date.fromisoformat(closed)
        if d['observed_session'] != closed or (not _covered(c) and maybe_early_close(c)):
            return 'stale'
        boundary = datetime(c.year, c.month, c.day, *session_close(c), tzinfo=NY)
        if seen is not None and t > boundary + timedelta(seconds=CLOSE_PRINT_GRACE_S):
            return 'stale'
        return 'ok' if t >= boundary - timedelta(minutes=QUOTE_MAX_AGE_MIN) else 'stale'
    return 'stale' if d['observed_session'] < due_session(d, now) else 'ok'


def last_closed_session(now: datetime) -> str:
    """The latest NYSE session whose close (``session_close``) has passed."""
    local = now.astimezone(NY)
    if _trading_day(local.date()) and (local.hour, local.minute) >= session_close(local.date()):
        return local.date().isoformat()
    return previous_sessions(local.date().isoformat(), 1)[0]


def maybe_early_close(d: date) -> bool:
    """A session that closes, or may close, at 13:00 ET: in the calendar's covered years its listed early closes; beyond
    them NYSE's usual pattern (the day before Independence Day, the day after Thanksgiving, December 24). Deliberately
    broad: a flagged session only reads stale outside hours, never ok."""
    if _covered(d):
        return session_close(d) != (16, 0)
    if (d.month, d.day) in ((7, 3), (12, 24)) or ((d.month, d.day) == (7, 2) and not _trading_day(d + timedelta(days=1))):
        return True
    return d.month == 11 and d.weekday() == 4 and 23 <= d.day <= 29  # the Friday after the fourth Thursday


def _order(d: dict) -> tuple:
    """Time order of mixed inputs: by session, a timed datum at its time, a date-only bar at its session's end."""
    return d.get('observed_session') or '', d.get('observed_at') or '~'


def metric(mid: str, field: str, instruments, unit: str, horizon: str, calc: str, formula: str, inputs: list[dict],
           now: datetime, have: int, need: int, source: str | None, **extra) -> dict:
    """The provenance block of one served field (``field``: ``value``, ``change``, ``z``, ...). Each ``inputs`` datum is
    judged on its own: ``missing`` when any input (or all data) is missing, ``stale`` when any is stale (a fresh quote
    never hides an older bar), ``partial`` with fewer observations than the formula needs, else ``ok``.
    ``observed_oldest``/``observed_newest`` span the inputs; ``observed_at`` is the newest input's own time (null for a
    date-only bar), ``observed_session`` the oldest input's session; never the compute time. An input that already
    carries a ``status`` keeps it (never judged twice)."""
    ins = sorted(({**d, 'status': d.get('status') or datum_status(d, now)} for d in inputs), key=_order)
    statuses = [d['status'] for d in ins]
    status = ('missing' if not ins or 'missing' in statuses or have <= 0 else 'stale' if 'stale' in statuses else
              'partial' if have < need else 'ok')
    known = [d for d in ins if d.get('observed_session')]
    stamp = lambda d: d.get('observed_at') or d.get('observed_session')
    bases = {d['observed_at_basis'] for d in ins}
    return {'id': mid, 'field': field, 'instruments': list(instruments), 'unit': unit, 'horizon': horizon, 'calc': calc,
            'calc_version': CALC_VERSION[formula], 'observed_at': known[-1].get('observed_at') if known else None,
            'observed_session': known[0]['observed_session'] if known else None,
            'observed_at_basis': bases.pop() if len(bases) == 1 else 'mixed' if bases else None,
            'observed_oldest': stamp(known[0]) if known else None, 'observed_newest': stamp(known[-1]) if known else None,
            'computed_at': _iso(now), 'coverage': {'have': max(0, min(int(have), int(need))), 'need': int(need)},
            'source': source, 'status': status,
            'inputs': [{k: d[k] for k in ('id', 'observed_session', 'observed_at', 'observed_at_basis', 'calendar', 'status')}
                       for d in ins],
            **{k: v for k, v in extra.items() if v is not None}}


def worst(statuses) -> str:
    return max(statuses, key=lambda x: STATUS_RANK.get(x, 3), default='missing')


def _bar_source(symbol: str, feed: str | None) -> str:
    return 'alpaca-crypto' if '/' in symbol else (feed or 'alpaca-sip')


def _tip(bars: dict, live: dict, symbol: str) -> dict | None:
    """Today's live trade when ``closes`` appends it (newer than the last bar), else None."""
    rows = bars.get(symbol) or []
    tip = (live or {}).get(symbol)
    return tip if tip and rows and trade_day(tip.get('at'), symbol) > rows[-1]['d'] else None


def bar_datum(bars: dict, symbol: str, due: str | None = None) -> dict:
    """``symbol``'s last daily bar as a datum, due through ``bars_through`` (or ``due``)."""
    rows = bars.get(symbol) or []
    crypto = '/' in symbol
    return datum(f'{symbol}:bar', 'session', 'utc' if crypto else 'nyse', rows[-1]['d'] if rows else None, schedule='bars',
                 due=due)


def live_point(bars: dict, live: dict, symbol: str, now: datetime) -> tuple[dict | None, dict | None]:
    """The live point a regime component appends after ``symbol``'s daily bars, or the latest price it passes over and
    why: ``({price, session, kind, datum}, None)``, ``(None, {id, observed_at, reason})`` or ``(None, None)``. Only a
    session the bars do not hold yet counts. ETFs:

    * ``session_bar``: after the close, the snapshot's regular-session bar (snapshot provably taken after the close); *
      ``closing_trade``: without that bar, a closing-window trade, judged as the leaning's trade; * ``intraday``: during
      regular hours, a regular-hours trade of the open session.

    Crypto: a trade of today's UTC day, or yesterday's closing trade from a snapshot taken after midnight UTC. Anything
    else newer than the bars (extended-hours, weekend or holiday prints, a stale snapshot's price) or a point whose
    datum is not ``ok`` is passed over: the component then reads its completed bars alone."""
    rows = bars.get(symbol) or []
    tip = (live or {}).get(symbol)
    if not rows or not tip or not tip.get('price'):
        return None, None
    cal, last, tid = _calendar(symbol), rows[-1]['d'], f'{symbol}:trade'
    sbar = session_bar(tip, symbol, now)
    if sbar and sbar['d'] > last:
        point = {'price': sbar['c'], 'session': sbar['d'], 'kind': 'session_bar',
                 'datum': datum(f'{symbol}:daily_bar', 'snapshot', cal, sbar['d'], at=sbar['seen_at'])}
    else:
        day = trade_day(tip.get('at'), symbol)
        if not day or day <= last:
            return None, None
        if closing_trade(tip, symbol, now):
            point = {'price': float(tip['price']), 'session': day, 'kind': 'closing_trade',
                     'datum': datum(tid, 'trade', cal, at=tip['at'], fetched_at=_seen(tip))}
        elif open_session_print(tip, symbol, now) and regular_print(tip, symbol):
            point = {'price': float(tip['price']), 'session': day, 'kind': 'intraday', 'datum': datum(tid, 'trade', cal, at=tip['at'])}
        else:
            reason = ('printed outside regular hours (extended hours): never a live point' if not regular_print(tip, symbol)
                      else f"a {day} price from before that session's close, not its close")
            return None, {'id': tid, 'observed_at': _iso(_when(tip['at'])) if _when(tip.get('at')) else None, 'reason': reason}
    status = datum_status(point['datum'], now)
    if status != 'ok':
        d = point['datum']
        age = ('more than %d minutes old' % QUOTE_MAX_AGE_MIN) if point['kind'] == 'intraday' else 'not its session\'s final price'
        return None, {'id': d['id'], 'observed_at': d['observed_at'], 'reason': f'{status}: {age}'}
    return point, None


def component_series(bars: dict, live: dict, a: str, b: str | None, now: datetime) -> dict:
    """What a regime component reads: ``xs`` (a/b on common dates, a alone when ``b`` is None, plus ``live_point``; for
    a pair only when both legs have one for the same session), ``inputs`` (each leg's last bar and live datum), ``live``
    (a point was appended) and ``excluded`` (prices passed over, with reasons). Bars followed by a point of session S
    are due through the session before S; otherwise through ``bars_through``."""
    legs = [x for x in (a, b) if x]
    points, excluded = {}, []
    for x in legs:
        points[x], why = live_point(bars, live, x, now)
        if why:
            excluded.append(why)
    if b is None:
        xs = [float(r['c']) for r in bars.get(a) or []]
        used = [points[a]] if points[a] else []
    else:
        xa = {r['d']: float(r['c']) for r in bars.get(a) or []}
        xb = {r['d']: float(r['c']) for r in bars.get(b) or []}
        days = sorted(set(xa) & set(xb))
        xs = [xa[d] / xb[d] for d in days if xb[d] > 0]
        pa, pb = points[a], points[b]
        if days and pa and pb and pa['session'] == pb['session'] > days[-1] and pb['price'] > 0:
            used = [pa, pb]
        else:
            used = []
            for p, other in ((pa, b), (pb, a)):
                if p:
                    excluded.append({'id': p['datum']['id'], 'observed_at': p['datum']['observed_at'],
                                     'reason': f"{other.split('/')[0]} has no live point for {p['session']}"})
    if used:
        xs = xs + [used[0]['price'] / used[1]['price'] if len(used) == 2 else used[0]['price']]
    # never past the session the bars are requested through (in a UTC day's first BAR_SETTLE minutes the bars still end
    # the day before yesterday)
    due = min(_prior_session(used[0]['session'], _calendar(a)), bars_through(now, _calendar(a))) if used else None
    return {'xs': xs, 'inputs': [bar_datum(bars, x, due) for x in legs] + [p['datum'] for p in used], 'live': bool(used),
            'excluded': excluded}


# ------------------------------------------------------------------ series and scoring (pure)

def trade_day(at, symbol: str) -> str:
    """The session date of a trade: the UTC date for crypto (daily bars are UTC days), New York's for stocks."""
    try:
        t = datetime.fromisoformat(str(at).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return ''
    return (t.astimezone(timezone.utc) if '/' in symbol else t.astimezone(NY)).date().isoformat()


def closes(bars: dict, live: dict, symbol: str, now: datetime | None = None) -> list[float]:
    """Daily closes, oldest first, plus ``live_point``: the components' series, never the bot's signal."""
    return component_series(bars, live, symbol, None, now or datetime.now(timezone.utc))['xs']


def _calendar(symbol: str) -> str:
    return 'utc' if '/' in symbol else 'nyse'


def _last_session(calendar: str, now: datetime) -> str:
    return expected_session(now, 'utc') if calendar == 'utc' else last_closed_session(now)


def last_session(symbol: str, now: datetime) -> str:
    """Last completed session: ``last_closed_session`` for ETFs, yesterday's UTC day for crypto."""
    return _last_session(_calendar(symbol), now)


def _session_end(d: date, calendar: str = 'nyse') -> datetime:
    """When session ``d`` ends: midnight UTC after it for crypto, its ``session_close`` for ETFs."""
    if calendar == 'utc':
        return datetime(d.year, d.month, d.day, tzinfo=timezone.utc) + timedelta(days=1)
    return datetime(d.year, d.month, d.day, *session_close(d), tzinfo=NY)


def _prior_session(day: str, calendar: str) -> str:
    """The session before ``day``: the previous NYSE trading day, or the previous UTC day for crypto."""
    return (date.fromisoformat(day) - timedelta(days=1)).isoformat() if calendar == 'utc' else previous_sessions(day, 1)[0]


def closing_trade(tip: dict | None, symbol: str, now: datetime) -> bool:
    """Whether a latest trade is the close of the last completed session. ETFs: its New York date is ``last_session``
    and it printed from ``QUOTE_MAX_AGE_MIN`` before ``session_close`` to ``CLOSE_PRINT_GRACE_S`` after it (post-market
    prints never count); an unverifiable ``maybe_early_close`` session never counts. Crypto: yesterday's UTC day, within
    ``QUOTE_MAX_AGE_MIN`` of midnight UTC. Either way the snapshot must provably postdate the session's end (``_seen``
    at or after ``_session_end``). The trade is a proxy for the official close, replaced by the next daily bar."""
    t = _when((tip or {}).get('at')) if (tip or {}).get('price') else None
    if t is None:
        return False
    crypto = '/' in symbol
    d = t.date() if crypto else t.astimezone(NY).date()
    if d.isoformat() != last_session(symbol, now) or (not crypto and not _covered(d) and maybe_early_close(d)):
        return False
    end = _session_end(d, _calendar(symbol))
    seen = _seen(tip)
    if seen is None or seen < end:
        return False
    return end - timedelta(minutes=QUOTE_MAX_AGE_MIN) <= t <= end + timedelta(seconds=0 if crypto else CLOSE_PRINT_GRACE_S)


def regular_print(tip: dict | None, symbol: str) -> bool:
    """Regular-hours print: always for crypto; ETFs 09:30 NY to ``session_close`` + ``CLOSE_PRINT_GRACE_S``."""
    t = _when((tip or {}).get('at'))
    if t is None:
        return False
    if '/' in symbol:
        return True
    d = t.astimezone(NY).date()
    opens = datetime(d.year, d.month, d.day, 9, 30, tzinfo=NY)
    return _trading_day(d) and opens <= t <= _session_end(d) + timedelta(seconds=CLOSE_PRINT_GRACE_S)


def open_session_print(tip: dict | None, symbol: str, now: datetime) -> bool:
    """Whether a trade is of the open session: ETFs today's NY date ``in_session``; crypto today's UTC date."""
    day = trade_day((tip or {}).get('at'), symbol)
    if '/' in symbol:
        return bool(day) and day == now.astimezone(timezone.utc).date().isoformat()
    return bool(day) and day == now.astimezone(NY).date().isoformat() and in_session(now)


def _seen(tip: dict | None) -> datetime | None:
    """Newest time a snapshot provably postdates (``fetched_at``, ``seen_at``, trade ``at``)."""
    tip = tip or {}
    stamps = [t for t in (_when(s) for s in (tip.get('fetched_at'), tip.get('seen_at'), tip.get('at')) if s) if t]
    return max(stamps) if stamps else None


def session_bar(tip: dict | None, symbol: str, now: datetime) -> dict | None:
    """ETFs: the snapshot's regular-session daily bar as {d, c, t, seen_at} when its session is ``last_session`` and the
    snapshot provably postdates that close (``_seen``, early closes included), else None. Never the unfinished session's
    bar, an older session's, or a partial bar fetched before the close. Its close is IEX's last regular-hours trade, a
    proxy for the SIP close. Crypto: None (its snapshot bar is the unfinished UTC day)."""
    bar = (tip or {}).get('daily_bar') or {}
    if '/' in symbol or not bar.get('c') or not bar.get('t'):
        return None
    d = trade_day(bar['t'], symbol)
    seen = _seen(tip)
    if not d or d != last_session(symbol, now) or seen is None or seen < _session_end(date.fromisoformat(d)):
        return None
    return {'d': d, 'c': float(bar['c']), 't': bar['t'], 'seen_at': seen.isoformat()}


def _last_close(bars: dict, live: dict, symbol: str, now: datetime) -> dict | None:
    """The last completed session's close the daily bars lack, gap or not (``completed_tip``)."""
    rows = bars.get(symbol) or []
    tip = (live or {}).get(symbol)
    if not tip or not rows:
        return None
    bar = session_bar(tip, symbol, now)
    if bar and bar['d'] > rows[-1]['d']:
        return {'price': bar['c'], 'at': bar['t'], 'session': bar['d'], 'basis': 'daily_bar'}
    if _tip(bars, live, symbol) and closing_trade(tip, symbol, now):
        return {'price': float(tip['price']), 'at': tip['at'], 'session': trade_day(tip['at'], symbol), 'basis': 'trade'}
    return None


def missing_session(rows: list[dict], day: str, symbol: str) -> str | None:
    """The first session missing between the last bar and ``day`` (appending ``day`` would skip it), else None."""
    before = _prior_session(day, _calendar(symbol))
    return before if rows and rows[-1]['d'] < before else None


def completed_tip(bars: dict, live: dict, symbol: str, now: datetime) -> dict | None:
    """The close of ``last_session`` when the daily bars do not have it yet, as {price, at, session, basis}, else None.
    ETFs: ``session_bar`` (``basis='daily_bar'``), else the latest trade (``basis='trade'``) when newer than the last
    bar and a ``closing_trade``. Never mid-session, from an extended-hours print or a stale snapshot, or when the bars
    stop short of the session before it (``missing_session``)."""
    done = _last_close(bars, live, symbol, now)
    return None if not done or missing_session(bars.get(symbol) or [], done['session'], symbol) else done


def change(xs: list[float], n: int) -> float | None:
    return xs[-1] / xs[-1 - n] - 1 if len(xs) > n and xs[-1 - n] > 0 else None


def trend_z(xs: list[float], window: int = WINDOW, year: int = YEAR) -> float | None:
    """The latest ``window``-day log change over the sd of such changes in the past year (not de-meaned)."""
    if len(xs) < window + 60:
        return None
    logs = [math.log(x) for x in xs[-(year + window + 1):]]
    changes = [logs[i] - logs[i - window] for i in range(window, len(logs))]
    sd = statistics.pstdev(changes)
    return changes[-1] / sd if sd > 0 else None


def level_z(xs: list[float], year: int = YEAR, log: bool = False) -> float | None:
    if len(xs) < 60:
        return None
    ys = [math.log(x) for x in xs[-year:]] if log else xs[-year:]
    sd = statistics.pstdev(ys)
    return (ys[-1] - statistics.fmean(ys)) / sd if sd > 0 else None


def percentile(xs: list[float], year: int = YEAR) -> float | None:
    window = xs[-year:]
    return sum(x <= window[-1] for x in window) / len(window) if len(window) >= 60 else None


def read_of(z: float | None) -> str:
    return 'neutral' if z is None else 'risk-on' if z >= Z_READ else 'risk-off' if z <= -Z_READ else 'neutral'


# ------------------------------------------------------------------ one rounding rule (critic round 1, rank 26)

def _exact(x) -> Fraction | None:
    """A served number as an exact fraction of its shortest decimal form (``repr``), so 0.25 is exactly a quarter. None
    for anything that is not a finite number (bools and strings included). numpy and Decimal numbers are read through
    ``float``."""
    if isinstance(x, Fraction):
        return x
    if isinstance(x, (bool, str, bytes)) or x is None:
        return None
    if isinstance(x, int):
        return Fraction(x)
    try:
        f = float(x)
    except (TypeError, ValueError, OverflowError):
        return None
    return Fraction(repr(f)) if math.isfinite(f) else None


def _scaled(x, digits: int, scale: int = 1) -> tuple[int, int] | None:
    """(sign, magnitude in 10**-digits) of ``x × scale`` rounded ``ROUND_HALF_UP``; zero has sign +1 (no '-0.0')."""
    f = _exact(x)
    if f is None:
        return None
    f *= scale
    n = math.floor(abs(f) * 10 ** digits + Fraction(1, 2))
    return (-1 if f < 0 and n else 1), n


def half_up(x, digits: int = 0, scale: int = 1) -> float | None:
    """``x × scale`` rounded half away from zero at ``digits`` decimals on the exact decimal value (``_exact``): the
    module's one rounding rule. 0.25 -> 0.3, -0.25 -> -0.3, 0.35 -> 0.4 (Python's ``round`` gives half-even on the
    binary value). ``scale=100`` turns a fraction into percent exactly. None for a missing or non-finite value."""
    r = _scaled(x, digits, scale)
    return None if r is None else r[0] * r[1] / 10 ** digits


def fmt_num(x, digits: int = 1, signed: bool = False, scale: int = 1, suffix: str = '') -> str:
    """``x × scale`` at ``digits`` decimals under ``half_up`` ('-0.3', '+0.0', never '-0.0'); 'n/a' if missing."""
    r = _scaled(x, digits, scale)
    if r is None:
        return 'n/a'
    sign, n = r
    whole, frac = divmod(n, 10 ** digits)
    body = f'{whole}' + (f'.{frac:0{digits}d}' if digits else '')
    return ('-' if sign < 0 else '+' if signed else '') + body + suffix


def fmt_pct(x, digits: int = 1, signed: bool = True, scale: int = 1) -> str:
    """A percent under ``half_up`` (``scale=100`` for a fraction): -0.25 -> '-0.3%'; signed by default."""
    return fmt_num(x, digits, signed, scale, '%')


def _pct(x: float | None, digits: int = 1) -> float | None:
    """A fraction as served percent at ``digits`` decimals (``half_up``)."""
    return half_up(x, digits, 100) if x is not None else None


def components(bars: dict, live: dict, vix: dict | None, now: datetime | None = None, feed: str | None = None) -> list[dict]:
    """Every regime component with value, change, unit, read and a one-line why, and one provenance block per displayed
    number: ``metric`` (value), ``change_metric`` and ``z_metric``, each with its unit and inputs (``feed``: the stock
    bars' ``alpaca-sip`` or ``alpaca-iex``)."""
    now = now or datetime.now(timezone.utc)
    out = []
    if vix and vix.get('series'):
        xs = vix['series']
        ins = vix.get('inputs') or {}
        z = level_z(xs, log=True)
        z = -z if z is not None else None
        pct = percentile(xs)
        level = _r(xs[-1])
        why = f"VIX {fmt_num(level, 1)}" + (f", {fmt_pct(pct, 0, False, 100)} percentile of the past year" if pct is not None else '') + \
              (f"; {fmt_num(vix['change'], 1, True)} today" if vix.get('change') is not None else '')
        out.append({'key': 'vix', 'name': 'VIX level', 'value': level, 'change': vix.get('change'), 'unit': 'pts',
                    'change_unit': 'pts 1d', 'z': _r(z), 'scored': True, 'read': read_of(z), 'why': why,
                    'metric': metric('vix_level', 'value', ['VIX'], 'index', 'spot', 'VIX index level (delayed quote, else the last close)',
                                     'vix_level', ins['level'], now, 1, 1, vix.get('source')),
                    'change_metric': metric('vix_change_1d', 'change', ['VIX'], 'index', '1d', 'VIX level - previous close (index points)',
                                            'vix_level', ins['change'], now, min(len(xs), 2), 2, vix.get('source')),
                    'z_metric': metric('vix_level_z1y', 'z', ['VIX'], 'z', '1y',
                                       '-(ln VIX - 1y mean of ln VIX) / 1y sd of ln VIX, clipped ±2 in the score', 'vix_level_z',
                                       ins['series'], now, min(len(xs), YEAR), YEAR, vix.get('source'))})
    if vix and vix.get('term_series'):
        ts = vix['term_series']
        ins = vix.get('inputs') or {}
        z = level_z(ts)
        z = -z if z is not None else None
        ratio = ts[-1]
        read = 'risk-off' if ratio >= 1 else read_of(z)  # backwardation is stress whatever the past year looked like
        why = (f"VIX/VIX3M {fmt_num(_r(ratio, 3), 2)}: " + ('backwardation, near-term fear above longer-term' if ratio >= 1 else
                                                           'contango, the normal calm shape' if ratio < 0.9 else 'contango but flattening'))
        out.append({'key': 'vix_term', 'name': 'VIX term structure (VIX/VIX3M)', 'value': _r(ratio, 3),
                    'change': _r(ts[-1] - ts[-2], 3) if len(ts) > 1 else None, 'unit': 'ratio', 'change_unit': 'ratio 1d',
                    'z': _r(z), 'scored': True, 'read': read, 'why': why,
                    'metric': metric('vix_term_ratio', 'value', ['VIX', 'VIX3M'], 'ratio', 'spot', 'VIX / VIX3M', 'vix_term',
                                     ins['term'], now, 1, 1, vix.get('source')),
                    'change_metric': metric('vix_term_ratio_change_1d', 'change', ['VIX', 'VIX3M'], 'ratio', '1d',
                                            'VIX/VIX3M - the previous session\'s VIX/VIX3M', 'vix_term', ins['term_series'], now,
                                            min(len(ts), 2), 2, vix.get('source')),
                    'z_metric': metric('vix_term_ratio_z1y', 'z', ['VIX', 'VIX3M'], 'z', '1y',
                                       '-(VIX/VIX3M - 1y mean) / 1y sd, clipped ±2 in the score; backwardation reads risk-off',
                                       'vix_term_z', ins['term_series'], now, min(len(ts), YEAR), YEAR, vix.get('source'))})
    for key, name, a, b, sign, scored in RATIOS:
        cs = component_series(bars, live, a, b, now)
        xs = cs['xs']
        if len(xs) < 2:
            continue
        z = trend_z(xs)
        z = z * sign if z is not None else None
        c20, c1 = change(xs, WINDOW), change(xs, 1)
        read = read_of(z) if scored else 'neutral'
        la, lb = a.split('/')[0], (b or '').split('/')[0]
        if c20 is None:
            why = 'not enough history'
        elif b:  # the served value (``_pct``), printed under the same rule
            why = f"{la} {'outperformed' if c20 > 0 else 'lagged'} {lb} by {fmt_pct(abs(_pct(c20)), 1, False)} over 20 days"
        else:
            why = f"{la} {fmt_pct(_pct(c20))} over 20 days"
        why += {'credit': ': high yield ' + ('bid, credit calm' if c20 and c20 > 0 else 'under pressure'),
                'breadth': ': ' + ('broad participation' if c20 and c20 > 0 else 'a narrow, top-heavy market'),
                'small_caps': ': ' + ('appetite for risk beyond the megacaps' if c20 and c20 > 0 else 'defensive tilt to megacaps'),
                'rates': ': ' + ('stocks preferred to Treasuries' if c20 and c20 > 0 else 'money moving to Treasuries'),
                'dollar': ': ' + ('a stronger dollar tightens conditions' if c20 and c20 > 0 else 'a softer dollar eases conditions'),
                'gold': ': ' + ('haven demand' if c20 and c20 > 0 else 'havens lagging risk assets'),
                'oil': ' (not scored: oil rises on demand and on supply shocks)',
                'crypto': ': ' + ('speculative appetite' if c20 and c20 > 0 else 'speculative appetite fading')}[key] if c20 is not None else ''
        ins, tip = cs['inputs'], cs['live']
        legs = [x for x in (a, b) if x]
        pair = '/'.join(x.split('/')[0] for x in legs)
        mid = f"{key}_{'_'.join(x.split('/')[0].lower() for x in legs)}"
        src = _bar_source(a, feed)
        live_src = ('alpaca-crypto' if '/' in a else 'alpaca-iex') if tip else None
        calc = (f"20-day log change of {pair} ÷ 1y sd of 20-day changes" + (', negated (a rise is risk-off)' if sign < 0 else '')
                + (', clipped ±2 in the score' if scored else ' (shown, not scored)'))
        out.append({'key': key, 'name': name, 'value': _pct(c20), 'change': _pct(c1, 2), 'unit': '% 20d', 'change_unit': '% 1d',
                    'z': _r(z), 'scored': scored, 'read': read, 'why': why,
                    'metric': metric(f'{mid}_chg20', 'value', legs, 'pct', '20d', f'({pair} / {pair} 20 sessions earlier - 1) × 100',
                                     'ratio_change', ins, now, len(xs), WINDOW + 1, src, live_source=live_src),
                    'change_metric': metric(f'{mid}_chg1', 'change', legs, 'pct', '1d', f'({pair} / {pair} 1 session earlier - 1) × 100',
                                            'ratio_change', ins, now, len(xs), 2, src, live_source=live_src),
                    'z_metric': metric(f'{mid}_z20', 'z', legs, 'z', '20d', calc, 'ratio_z', ins, now, len(xs), YEAR + WINDOW + 1, src,
                                       live_source=live_src),
                    **({'excluded_inputs': cs['excluded']} if cs['excluded'] else {})})
    return out


def _r(x, n: int = 2):
    """A served number at ``n`` decimals (``half_up``; a Fraction too), None when missing or not finite."""
    return half_up(x, n)


def score_gate(c: dict) -> str | None:
    """Why a component does not count in the score, or None when it does. Shown-only components (oil) and those without
    a z-score never count; a scored one whose ``z_metric`` reads ``stale`` or ``missing`` is left out and names its
    non-current inputs. A ``partial`` one still counts (flagged by ``score_metric``). Freshness gates the score only,
    never an order input."""
    if not c.get('scored'):
        return 'shown, not scored'
    if _exact(c.get('z')) is None:
        return 'no z-score: too little history'
    m = c.get('z_metric') or {}
    if m.get('status') in ('stale', 'missing'):
        bad = [f"{d['id']} ({d.get('observed_at') or d.get('observed_session') or 'no data'}, {d.get('status')})"
               for d in m.get('inputs') or [] if d.get('status') != 'ok']
        return f"left out, {m['status']}: " + (', '.join(bad) or 'no current input')
    return None


def _clip(z) -> Fraction:
    """A served z-score clipped to ±``Z_CLIP``, exactly (``_exact``)."""
    return max(Fraction(-Z_CLIP), min(Fraction(Z_CLIP), _exact(z)))


def score_exact(comps: list[dict]) -> tuple[Fraction | None, list[dict]]:
    """(exact unrounded score, counted components): 50 × mean clipped z (``score_gate``); None under three."""
    counted = [c for c in comps if score_gate(c) is None]
    if len(counted) < 3:
        return None, counted
    return 50 * sum(_clip(c['z']) for c in counted) / len(counted), counted


def score(comps: list[dict], prev_label: str | None = None) -> tuple[int | None, str]:
    """50 × the equal-weighted mean of the clipped z-scores of the current scored components (``score_gate``),
    -100..100, rounded half away from zero (``half_up``); None with fewer than three. With ``prev_label``, hysteresis
    (``LABEL_BUFFER`` = 5, #1784): entering risk-on/off needs +/-25, returning to neutral needs crossing inside
    +/-20."""
    exact, _ = score_exact(comps)
    if exact is None:
        return None, 'neutral'
    s = int(half_up(exact))
    release = LABEL_AT - LABEL_BUFFER
    if prev_label == 'risk-on':
        label = 'risk-on' if s >= release else ('risk-off' if s <= -LABEL_AT else 'neutral')
    elif prev_label == 'risk-off':
        label = 'risk-off' if s <= -release else ('risk-on' if s >= LABEL_AT else 'neutral')
    else:
        label = 'risk-on' if s >= LABEL_AT else ('risk-off' if s <= -LABEL_AT else 'neutral')
    return s, label


TAPE = {'risk-on': 'Risk-on', 'risk-off': 'Risk-off', 'neutral': 'Mixed'}  # lab.desk.brief.TAPES words


def tape(read: dict | None) -> str:
    """The tape word (``intel.sentiment``: the brief's ``tape`` and the "now" focus) from a market read's regime label,
    the desk's one market verdict (#2030); 'Unknown' without a scored regime."""
    reg = (read or {}).get('regime') if isinstance(read, dict) else None
    label = reg.get('label') if isinstance(reg, dict) and reg.get('score') is not None else None
    return TAPE.get(label, 'Unknown')


def fresh_tape(read: dict | None, ok_at: str | None, max_age: float, now: datetime | None = None) -> str:
    """``tape(read)`` while the read's last success (``ok_at``, ISO) is at most ``max_age`` seconds old, else
    'Unknown' (#2046): a stalled market read must not keep its last label as today's tape. A missing, unparseable or
    future ``ok_at`` is 'Unknown' too."""
    try:
        at = datetime.fromisoformat(str(ok_at).replace('Z', '+00:00'))
    except ValueError:
        return 'Unknown'
    at = at if at.tzinfo else at.replace(tzinfo=timezone.utc)
    age = ((now or datetime.now(timezone.utc)) - at).total_seconds()
    return tape(read) if 0 <= age <= max_age else 'Unknown'


def apportion(parts: list[Fraction], digits: int = 2) -> list[float]:
    """``parts`` at ``digits`` decimals by largest remainder (Hamilton), summing exactly to ``half_up(sum(parts),
    digits)``: each part rounds down or up within one last-digit unit, the largest remainders (ties: larger magnitude,
    then earlier part) going up. A negative total is apportioned as its mirror, so negated parts give the negated
    result."""
    unit = 10 ** digits
    sign, n = _scaled(sum(parts, Fraction(0)), digits)
    if sign < 0:
        return [-x or 0.0 for x in apportion([-p for p in parts], digits)]
    floors = [math.floor(p * unit) for p in parts]
    rest = [p * unit - f for p, f in zip(parts, floors)]
    up = n - sum(floors)  # 0..len(parts): the total rounded once is within half a unit of the exact sum
    for i in sorted(range(len(parts)), key=lambda i: (-rest[i], -abs(parts[i]), i))[:up]:
        floors[i] += 1
    return [f / unit for f in floors]


def reconcile(comps: list[dict], s: int | None) -> dict:
    """How the served score is made, so a reader never recomputes it. Sets on every component ``z_clipped`` (±2) and
    ``contribution_pts`` (50 × z_clipped / n over the n counted components, 2 decimals, apportioned to sum exactly to
    ``score_unrounded``); both null for a component not counted. Returns the regime's additive fields:
    ``score_unrounded``, ``conviction`` (mean |z_clipped|; ``dispersion`` is its alias), ``threshold_distance``
    (``{risk_on|risk_off: {threshold, pts}}``, ``pts`` the signed move to reach it), ``distance_to_risk_on`` (25 -
    score; ≤ 0 means it is) and ``distance_to_risk_off`` (score + 25); all null without a score."""
    exact, counted = score_exact(comps) if s is not None else (None, [])
    ids = {id(c) for c in counted} if exact is not None else set()
    pts = {id(c): p for c, p in zip(counted, apportion([50 * _clip(c['z']) / len(counted) for c in counted]))} if ids else {}
    for c in comps:
        on = id(c) in ids
        c['z_clipped'] = half_up(_clip(c['z']), 2) if on else None
        c['contribution_pts'] = pts[id(c)] if on else None
    if exact is None:
        return {'score_unrounded': None, 'dispersion': None, 'conviction': None, 'distance_to_risk_on': None,
                'distance_to_risk_off': None, 'threshold_distance': None,
                'thresholds': {'risk_on': LABEL_AT, 'risk_off': -LABEL_AT}}
    conviction = half_up(sum(abs(_clip(c['z'])) for c in counted) / len(counted), 2)
    return {'score_unrounded': half_up(exact, 2),
            'conviction': conviction, 'dispersion': conviction,  # the old key is an alias until the UI moves
            'distance_to_risk_on': LABEL_AT - s, 'distance_to_risk_off': s + LABEL_AT,
            'threshold_distance': {'risk_on': {'threshold': LABEL_AT, 'pts': LABEL_AT - s},
                                   'risk_off': {'threshold': -LABEL_AT, 'pts': -LABEL_AT - s}},
            'thresholds': {'risk_on': LABEL_AT, 'risk_off': -LABEL_AT}}


def previous_score(inputs: dict, comps: list[dict], now: datetime, feed: str | None = None) -> dict:
    """``score_prev``: ``components``, ``score_gate`` and ``score`` on the NYSE session before the newest one the
    current scored components observe, from completed daily closes only (stock and crypto bars, CBOE history; no live
    point or quote), judged fresh as of 06:00 UTC the next morning. {score, label, session, reason}: ``reason`` says why
    ``score`` is null."""
    sessions = [d.get('observed_session') for c in comps if c.get('scored')
                for d in (c.get('z_metric') or {}).get('inputs') or [] if d.get('calendar') == 'nyse' and d.get('observed_session')]
    if not sessions:
        return {'score': None, 'label': None, 'session': None, 'reason': 'no scored input observes an NYSE session'}
    prev = previous_sessions(max(sessions), 1)[0]
    bars = {s: [r for r in rows if r['d'] <= prev] for s, rows in (inputs.get('bars') or {}).items()}
    hist = inputs.get('vix_history') or {}
    hist = {**{k: [r for r in v if r[0] <= prev] for k, v in hist.items() if k != 'fetched_at'},
            **({'fetched_at': hist['fetched_at']} if 'fetched_at' in hist else {})}
    at = datetime.combine(date.fromisoformat(prev) + timedelta(days=1), datetime.min.time(), timezone.utc) + timedelta(hours=6)
    vix = vix_gauge(hist, {}, at) if hist.get('VIX') else None
    s, label = score(components(bars, {}, vix, at, feed))
    if s is None:
        return {'score': None, 'label': None, 'session': prev,
                'reason': f'no score on {prev}: fewer than 3 components were current on completed closes through it'}
    return {'score': s, 'label': label, 'session': prev, 'reason': None}


VIX_CLOSE = (16, 15)  # New York: the VIX index is disseminated until 16:15 ET; a history row fetched later is the close


def recorded_close(hist: dict, name: str, now: datetime) -> bool:
    """Whether ``hist[name]``'s last row was fetched at or after ``VIX_CLOSE`` (no fetch time: past days only)."""
    rows = hist.get(name) or []
    if not rows:
        return False
    d = date.fromisoformat(rows[-1][0])
    seen = _when(((hist.get('fetched_at') or {}).get(name)))
    if seen is None:
        return rows[-1][0] < now.astimezone(NY).date().isoformat()
    return seen >= datetime(d.year, d.month, d.day, *VIX_CLOSE, tzinfo=NY)


def vix_gauge(hist: dict, quotes: dict, now: datetime) -> dict | None:
    """VIX level, change, 1-year percentile and term structure: the delayed intraday quote when CBOE answers, else the
    last close. A quote of the history's last session replaces that row only while the row is not its recorded close
    (``recorded_close``); a newer session's quote is appended, except outside NYSE hours when ``datum_status`` rejects
    it and the recorded close reads ok. When both are stale the newer one is shown (stale). With no history the quote is
    used."""
    vix = hist.get('VIX') or []
    if not vix and not (quotes or {}).get('VIX'):
        return None
    series = [c for _, c in vix]
    q = (quotes or {}).get('VIX')
    q_day = trade_day(q.get('at'), 'VIX') if q else ''
    today = now.astimezone(NY).date().isoformat()
    use_quote = bool(q_day and (not vix or q_day > vix[-1][0] or (q_day == vix[-1][0] and not recorded_close(hist, 'VIX', now))))
    if (use_quote and vix and not in_session(now) and datum_status(datum('VIX:quote', 'quote', 'nyse', at=q['at']), now) != 'ok'
            and datum_status(datum('VIX:close', 'session', 'nyse', vix[-1][0]), now) == 'ok'):
        use_quote = False  # outside NYSE hours a quote the closing context rejects (pre-open) never displaces a current close
    intraday = use_quote and q_day == today
    if use_quote:
        if vix and q_day > vix[-1][0]:
            series = series + [q['price']]
        elif series:
            series[-1] = q['price']
        level, prev = q['price'], q.get('prev_close') or (series[-2] if len(series) > 1 else None)
        as_of = q['at']
    else:
        level, prev = series[-1], series[-2] if len(series) > 1 else None
        # a row CBOE wrote during the session is that session's level so far, not its close
        as_of = f'{vix[-1][0]} close' if recorded_close(hist, 'VIX', now) else f'{vix[-1][0]} intraday (not the close)'

    def term(name):
        qq = (quotes or {}).get(name)
        if use_quote and qq:
            return qq['price']
        rows = hist.get(name) or []
        return rows[-1][1] if rows else None
    v9, v3 = term('VIX9D'), term('VIX3M')
    term_series = []
    v3map = dict(hist.get('VIX3M') or [])
    for d, c in vix:
        if v3map.get(d):
            term_series.append(c / v3map[d])
    if use_quote and v3 and term_series:
        if vix and q_day > vix[-1][0]:
            term_series.append(level / v3)
        else:
            term_series[-1] = level / v3

    # provenance (#234): the data each displayed number requires, moved into metric blocks by ``components``/``build``
    def close_of(name):
        rows = hist.get(name) or []
        seen = (hist.get('fetched_at') or {}).get(name)
        if rows and seen and not recorded_close(hist, name, now):
            # a row CBOE wrote during the session is a quote as of its fetch, judged as one
            return datum(f'{name}:quote', 'quote', 'nyse', at=seen)
        return datum(f'{name}:close', 'session', 'nyse', rows[-1][0] if rows else None)

    def used(name):  # the datum ``term(name)`` read
        qq = (quotes or {}).get(name)
        return datum(f'{name}:quote', 'quote', 'nyse', at=qq.get('at')) if use_quote and qq else close_of(name)
    quote_in = [datum('VIX:quote', 'quote', 'nyse', at=q['at'])] if use_quote else []
    level_in = quote_in or [close_of('VIX')]
    series_in = [close_of('VIX')] + quote_in
    term_in = level_in + [used('VIX3M')]
    term_series_in = [close_of('VIX'), close_of('VIX3M')] + ((quote_in + [used('VIX3M')]) if use_quote and v3 else [])
    inputs = {'level': level_in, 'change': level_in if use_quote and q.get('prev_close') else series_in, 'series': series_in,
              'term': term_in, 'term_series': term_series_in, 'curve': term_in, 'term_all': [used('VIX9D')] + term_in}
    return {'level': _r(level), 'change': _r(_exact(level) - _exact(prev)) if prev else None, 'pct_1y': _r(percentile(series)),
            'term': {'vix9d': _r(v9), 'vix': _r(level), 'vix3m': _r(v3)},
            'curve': None if not v3 else 'contango' if v3 > level else 'backwardation',
            'as_of': as_of, 'intraday': intraday, 'delayed_minutes': 15 if intraday else None,
            'series': series, 'term_series': term_series, 'inputs': inputs,
            'source': 'cboe-delayed' if use_quote else 'cboe-history'}


# ------------------------------------------------------------------ leanings (the bot's own trend rules)

def rules() -> dict:
    """Trend-rule parameters of the live sleeves, per asset class, plus which sleeve trades which symbol."""
    out = {k: dict(v) for k, v in RULES.items()}
    universe: dict[str, list[str]] = {}
    try:
        from lab.trading.live import is_crypto, passing
        for e in passing():
            kind = 'crypto' if is_crypto(e) else 'etf'
            for s in e.universe:
                universe.setdefault(s, []).append(e.name)
            if e.strategy in ('sma_trend', 'crypto_trend_basket'):
                out[kind]['sma'] = (e.name, int(e.fixed.get('window', 200)), float(e.fixed.get('band', 0.0)))
            elif e.strategy in ('tsmom_ls', 'crypto_trend'):
                out[kind]['momentum'] = (e.name, int(e.fixed.get('lookback', 28)), int(e.fixed.get('skip', 0)))
    except Exception:
        pass
    out['universe'] = universe
    return out


def atr_pct(rows: list[dict], n: int = 20) -> float | None:
    if len(rows) < n + 1:
        return None
    trs = [max(r['h'] - r['l'], abs(r['h'] - p['c']), abs(r['l'] - p['c'])) for p, r in zip(rows[-n - 1:-1], rows[-n:])]
    return statistics.fmean(trs) / rows[-1]['c'] if rows[-1]['c'] else None


def _fmt_qty(q) -> str:
    q = float(q)
    return f'{q:,.0f}' if abs(q) >= 10 or q == int(q) else f'{q:.4g}'


def leaning(asset: str, symbol: str, name: str, bars: dict, live: dict, r: dict, bot: dict, now: datetime | None = None,
            feed: str | None = None) -> dict:
    """Direction from the bot's trend rules, confidence from how clearly they agree, and the bot's side. Context only:
    the live sleeves compute their own signals (``lab.trading.live``); nothing here is an order input.

    The signal reads completed sessions only: the daily bars plus ``completed_tip`` (a proxy close until its bar
    arrives; ``why`` says so); ``signal_session`` is the last one used. A gap before the tip (``missing_session``)
    leaves it out and ``why`` names it. Today's move (``today_pct``) is shown beside the signal, never in it.
    ``today_basis``: ``'session'`` (the last completed session's close vs the previous: the daily bars' once they hold
    it, the feed the chart reads, else the IEX snapshot's; ``today_metric.source`` names which), ``'stale'`` (a trade from an
    older session, or a closed session's non-closing trade), ``'extended'`` (printed outside regular hours with no
    completed bar replacing it) or ``'intraday'`` (the open session, ``open_session_print``). ``today_against`` flags a
    move of more than one daily range against the lean. A snapshot without a previous close takes it from the prior
    session's daily bar."""
    now = now or datetime.now(timezone.utc)
    rows = bars.get(symbol) or []
    close = _last_close(bars, live, symbol, now)
    gap = missing_session(rows, close['session'], symbol) if close else None
    done = None if gap else close  # ``completed_tip``
    xs = [float(x['c']) for x in rows] + ([float(done['price'])] if done else [])
    kind = 'crypto' if '/' in symbol else 'etf'
    crypto = kind == 'crypto'
    cal = 'utc' if crypto else 'nyse'
    sma_name, window, band = r[kind]['sma']
    mom_name, lookback, skip = r[kind]['momentum']
    traded = r.get('universe', {}).get(symbol, [])
    tip = (live or {}).get(symbol) or {}
    sbar = session_bar(tip, symbol, now)
    today = today_basis = None
    prev_close, ref_in = tip.get('prev_close'), None
    if not prev_close and tip.get('price') and rows:
        # a snapshot without a previous close: the prior session's daily bar stands in, and the move keeps the leaning
        # trade's rules
        moved_from = sbar['d'] if sbar else trade_day(tip.get('at'), symbol)
        want = _prior_session(moved_from, cal) if moved_from else None
        ref = next((x for x in reversed(rows) if x['d'] == want), None)
        if ref and float(ref['c']) > 0:
            prev_close = float(ref['c'])
            ref_in = datum(f'{symbol}:bar', 'session', cal, want, schedule='bars', due=want)
    from_bar = bool(sbar and prev_close)
    if from_bar:  # a closed session: its regular close, never a later extended-hours print
        today, today_basis = sbar['c'] / float(prev_close) - 1, 'session'
    elif tip.get('price') and prev_close:
        today = tip['price'] / float(prev_close) - 1
    last = last_session(symbol, now)
    moved = sbar['d'] if today_basis else trade_day(tip.get('at'), symbol)  # the session today's move is from
    if today is not None and today_basis is None:
        today_basis = ('stale' if moved < last else 'session' if closing_trade(tip, symbol, now)
                       else 'extended' if not regular_print(tip, symbol)
                       else 'intraday' if open_session_print(tip, symbol, now) else 'stale')
    live_src = 'alpaca-crypto' if crypto else 'alpaca-iex'
    seen = _seen(tip)  # when the snapshot was provably taken: a trade it serves is judged as a close by it too
    trade_in = datum(f'{symbol}:trade', 'trade', cal, at=tip.get('at'), fetched_at=seen)
    bar_in = datum(f'{symbol}:daily_bar', 'snapshot', cal, sbar['d'], at=sbar['seen_at']) if sbar else None
    # a completed session the daily bars already hold: their close over the session before, the bar the chart reads
    # (SIP unless the fetch fell back), never the IEX snapshot's proxy for it. Only while the snapshot still shows that
    # session as the latest (its datum ``ok``): a stuck snapshot read in the next session stays a stale move.
    held = (not crypto and today_basis == 'session' and len(rows) >= 2 and rows[-1]['d'] == moved
            and rows[-2]['d'] == _prior_session(moved, cal) and float(rows[-2]['c']) > 0
            and datum_status(bar_in if from_bar else trade_in, now) == 'ok')
    if held:
        today, ref_in = float(rows[-1]['c']) / float(rows[-2]['c']) - 1, None
    # bars before an unheld completed session are due through the session before it; otherwise through ``bars_through``
    ins = ([bar_datum(bars, symbol, _prior_session(done['session'], cal) if done else None)]
           + ([bar_in if done['basis'] == 'daily_bar' else trade_in] if done else []))
    signal_session = done['session'] if done else rows[-1]['d'] if rows else None
    today_in = ([] if today is None else [bar_datum(bars, symbol)] if held
                else ([bar_in] if from_bar else [trade_in]) + ([ref_in] if ref_in else []))
    band_txt = f' (±{fmt_pct(band, 0, False, 100)} band)' if band else ''
    calc = (f"price vs its {window}-day SMA{band_txt} and {lookback}-day momentum" + (f" skipping {skip}d" if skip else '')
            + " on completed daily closes (the unfinished session never counts); a direction when both agree, confidence "
            "from the SMA distance in 20-day ATRs")
    # today_pct is served at 4 decimals: every reader rounds this one value once, under ``half_up``
    today_pct = _pct(today, 4)
    out = {'asset': asset, 'symbol': symbol, 'name': name, 'direction': 'flat', 'confidence': 'low', 'why': 'no price history',
           'signal_session': signal_session, 'today_pct': today_pct, 'today_basis': today_basis, 'today_against': False,
           # the price today_pct is measured at and the session it belongs to, so a tile prints one mark with its date
           'today_price': (float(rows[-1]['c']) if held else sbar['c'] if from_bar else _num(tip.get('price')))
           if today is not None else None,
           'today_session': (moved or None) if today is not None else None,
           'bot': bot, 'order_input': False,
           # direction and confidence (categories); today's move has its own block
           'metric': metric(f'trend_lean_{asset.lower()}', 'direction', [symbol], 'category', f'{window}d', calc, 'leaning',
                            ins, now, len(xs), max(window, lookback + skip, 21) + 1, _bar_source(symbol, feed),
                            live_source=live_src if done else None),
           'today_metric': metric(f'today_{asset.lower()}_chg1', 'today_pct', [symbol], 'pct', '1d',
                                  "(latest trade, or a completed session's close: its daily bar's (consolidated tape, the "
                                  "chart's bar) once the bars hold it, else the IEX snapshot's regular-session close, / "
                                  "previous close - 1) × 100",
                                  'leaning_today', today_in, now, 1 if today is not None else 0, 1,
                                  live_src if today_in and any(today_in[0] is d for d in (trade_in, bar_in)) else _bar_source(symbol, feed))}
    if len(xs) < max(window, lookback + skip) + 1:
        return out
    sma = statistics.fmean(xs[-window:])
    dist = xs[-1] / sma - 1
    sma_side = 'up' if dist > band else 'down' if dist < -band else None
    mom = xs[-1 - skip] / xs[-1 - lookback - skip] - 1
    mom_side = 'up' if mom > 0 else 'down' if mom < 0 else None
    a = atr_pct(rows)
    strength = abs(dist) / a if a else None
    if sma_side and sma_side == mom_side:
        direction = sma_side
        confidence = 'high' if strength and strength >= 3 else 'medium'
    elif sma_side is None and mom_side:
        direction, confidence = mom_side, 'low'
    else:
        direction, confidence = 'flat', 'low'
    against = bool(today is not None and a and direction != 'flat' and (today < -a if direction == 'up' else today > a))
    dist_pct, mom_pct = _pct(dist, 2), _pct(mom, 1)  # the served signals, printed from the served values
    where = (f"{fmt_pct(abs(dist_pct), 1, False)} {'above' if dist > 0 else 'below'} its {window}-day average"
             + (f" ({fmt_num(strength, 1)} daily ranges)" if strength is not None else '')
             + ('' if sma_side else f", inside the ±{fmt_pct(band, 0, False, 100)} band"))
    agree = (f'both trend rules point {sma_side}' if sma_side and sma_side == mom_side else
             'the trend rules disagree' if sma_side and mom_side else
             'only momentum has a side' if mom_side else 'no side')
    # the completed session the bars lack is a proxy for its official close until its daily bar arrives
    proxy = (f" ({signal_session}'s close is " + ("IEX's last regular-hours trade" if done['basis'] == 'daily_bar'
                                                  else 'a trade from its last half hour')
             + ', a proxy until its official daily bar arrives)') if done else ''
    why = f"On completed daily closes through {signal_session}{proxy}: {where}; {lookback}-day momentum {fmt_pct(mom_pct)}: {agree}."
    if gap:  # appending it would skip a session and shift every lookback
        why += f" {close['session']}'s close is left out: the daily bars stop at {rows[-1]['d']}, and {gap} is missing."
    if today is not None:
        size = (f" ({fmt_num(abs(today) / a, 1)}× its daily range{', against the trend' if against else ''})" if a else '')
        pct = fmt_pct(today_pct)
        stale_src = (f"from {moved or 'an unknown session'}, before the last session ({last})" if not moved or moved < last
                     else f"a {moved} price from a snapshot taken before that session's close, not its close"
                     if seen is None or seen < _session_end(date.fromisoformat(moved), cal)
                     else f"a {moved} price from before its closing half hour, not its close")
        why += (f" Intraday, not part of the signal: {pct} since the previous close{size}." if today_basis == 'intraday'
                else f" Outside regular hours, not part of the signal: {pct} since the previous close{size}."
                if today_basis == 'extended' else
                f" Stale, not part of the signal: the latest price is {stale_src}; {pct} since its previous close{size}."
                if today_basis == 'stale' else
                f" Last session {pct} on the daily bars' closes ({_bar_source(symbol, feed)}){size}." if held
                else f" Last session {pct} on IEX's regular-session closes{size}." if from_bar
                else f" Last session {pct} to a trade from its last half hour{size}.")
    why += (f" Rules of {', '.join(sorted(set(traded)))}." if traded else f" Not traded; the {sma_name}/{mom_name} rules applied for context.")
    return {**out, 'direction': direction, 'confidence': confidence, 'why': why, 'today_against': against,
            'signals': {'sma_window': window, 'sma_distance_pct': dist_pct, 'band_pct': _pct(band, 1), 'momentum_days': lookback,
                        'momentum_pct': mom_pct, 'atr_pct': _pct(a, 2), 'traded_by': sorted(set(traded))}}


# ------------------------------------------------------------------ sector snapshot (#234: the SPDR sector ETFs)

def sector_closes(bars: dict, live: dict | None, symbol: str, now: datetime) -> tuple[dict[str, float], dict | None, list[dict]]:
    """``symbol``'s closes by session, oldest first, through the quote's session: the daily bars plus ``live_point``
    (after the close the snapshot's regular-session close, during the session the latest regular-hours trade as a
    provisional close). Returns (closes, point or None, inputs: the last bar, due through the session before the point,
    and the point's datum)."""
    point, _ = live_point(bars, live or {}, symbol, now)
    closes = {r['d']: float(r['c']) for r in bars.get(symbol) or []}
    if point:
        closes[point['session']] = float(point['price'])
    due = min(_prior_session(point['session'], 'nyse'), bars_through(now)) if point else None
    return closes, point, [bar_datum(bars, symbol, due)] + ([point['datum']] if point else [])


def sectors(bars: dict, now: datetime, feed: str | None = None, live: dict | None = None) -> list[dict]:
    """One row per SPDR sector ETF on one session, the quote's (``sector_closes``): 1-, 5- and 21-session returns, the
    21-session return minus SPY's on the same dates (fractions), the streak and the close vs its 200-day SMA
    ('above'/'below'), all ending at the row's ``session`` (#2219). While that session is open its close is the latest
    trade: ``intraday: true`` on the row and in each metric. ETF returns, not constituent-weighted; bars are
    ``adjustment=all``, so ``basis: 'total'``. A symbol without bars reads ``status: 'missing'`` with null values. Each
    field has its own block in ``metrics``."""
    spy, _, spy_in = sector_closes(bars, live, 'SPY', now)
    source = _bar_source('SPY', feed)
    out = []
    for sym, name in SECTORS:
        rows = bars.get(sym) or []
        own_c, point, own = sector_closes(bars, live, sym, now)
        xs = list(own_c.values())
        d1 = next(reversed(own_c), None)
        intraday = bool(point and point['kind'] == 'intraday')

        def m(field, unit, horizon, calc, formula, have, need, instruments=(sym,), ins=own, **extra):
            return metric(f'sector_{sym.lower()}_{field}', field, instruments, unit, horizon, calc, formula, ins, now, have, need, source,
                          intraday=intraday or None, **extra)
        metrics, values = {}, {}
        for field, n in (('ret_1d', 1), ('ret_5d', 5), ('ret_21d', 21)):
            value, gaps, have = session_return({sym: own_c}, d1, n)
            values[field] = _r(value, 5)
            metrics[field] = m(field, 'fraction', f'{n}d', f'{sym} close / its close {n} NYSE sessions earlier - 1 (split and '
                               'dividend adjusted bars; the latest trade while the session is open); null when an endpoint '
                               'session is missing', 'sector_ret', have, n + 1, gaps=gaps or None)
        value, gaps, have = session_return({sym: own_c, 'SPY': spy}, d1, 21)
        values['vs_spy_21d'] = _r(value, 5)
        metrics['vs_spy_21d'] = m('vs_spy_21d', 'fraction', '21d', f"{sym}'s 21-session return minus SPY's over the same NYSE "
                                  "sessions; null when an endpoint session is missing for either", 'sector_vs_spy', have, 22,
                                  (sym, 'SPY'), own + spy_in, gaps=gaps or None)
        values['streak'] = streak(xs)
        metrics['streak'] = m('streak', 'sessions', 'streak', f"consecutive completed sessions {sym} closed up (positive) or "
                              "down (negative), counted back from the last close; 0 for an unchanged close",
                              'sector_streak', min(len(xs), abs(values['streak'] or 0) + 1), abs(values['streak'] or 0) + 1)
        values['trend'] = None if len(xs) < SECTOR_SMA else 'above' if xs[-1] > statistics.fmean(xs[-SECTOR_SMA:]) else 'below'
        metrics['trend'] = m('trend', 'category', f'{SECTOR_SMA}d', f"'above' when {sym}'s close exceeds its {SECTOR_SMA}-day simple "
                             "moving average, else 'below'", 'sector_trend', min(len(xs), SECTOR_SMA), SECTOR_SMA)
        out.append({'symbol': sym, 'name': name, 'kind': 'etf', 'basis': 'total', 'adjustment': 'all',
                    'session': d1, 'intraday': intraday, **values,
                    'status': 'missing' if not rows else worst(x['status'] for x in metrics.values()), 'metrics': metrics})
    return out


def streak(xs: list[float]) -> int | None:
    """Consecutive same-direction closes back from the last (+3 up, -7 down); 0 if unchanged; None under two."""
    if len(xs) < 2:
        return None
    sign = (xs[-1] > xs[-2]) - (xs[-1] < xs[-2])
    n = 0
    for a, b in zip(reversed(xs[:-1]), reversed(xs[1:])):
        if sign == 0 or (b > a) - (b < a) != sign:
            break
        n += 1
    return sign * n


def sector_brief(rows: list[dict] | None) -> dict | None:
    """The sector table for the brief: leaders/laggards vs SPY, sectors under the 200-day, runs of 4+ sessions."""
    ok = [r for r in rows or [] if r.get('status') != 'missing' and r.get('vs_spy_21d') is not None]
    if not ok:
        return None
    pct = lambda x: f'{x * 100:+.1f}%'
    ranked = sorted(ok, key=lambda r: -r['vs_spy_21d'])
    line = lambda r: f"{r['symbol']} {pct(r['vs_spy_21d'])} vs SPY over 21 sessions"
    return {'session': ok[0].get('session'),
            'leaders': [line(r) for r in ranked[:3]], 'laggards': [line(r) for r in ranked[::-1][:3]],
            'below_200d': [r['symbol'] for r in ok if r.get('trend') == 'below'],
            'runs': [f"{r['symbol']} {'up' if r['streak'] > 0 else 'down'} {abs(r['streak'])} sessions in a row"
                     for r in sorted(ok, key=lambda r: -abs(r.get('streak') or 0)) if abs(r.get('streak') or 0) >= 4]}


def session_return(closes: dict[str, dict[str, float]], d1: str | None, n: int) -> tuple[float | None, list[str], int]:
    """The return over exactly ``n`` NYSE sessions ending at ``d1`` for one instrument, or the first minus the second:
    (value, missing sessions per instrument as ``'SYM:YYYY-MM-DD'``, sessions every instrument has). Endpoints are
    calendar sessions, never row positions; null when an endpoint is missing."""
    if not d1:
        return None, [], 0
    window = [d1] + previous_sessions(d1, n)
    d0 = window[-1]
    gaps = [f'{sym}:{d}' for sym, c in closes.items() for d in reversed(window) if d not in c]
    have = sum(1 for d in window if all(d in c for c in closes.values()))
    rets = []
    for c in closes.values():
        if d0 not in c or d1 not in c or not c[d0] > 0:
            return None, gaps, have
        rets.append(c[d1] / c[d0] - 1)
    return rets[0] - sum(rets[1:]), gaps, have


def sectors_meta(rows: list[dict], now: datetime, feed: str | None = None, spy_session: str | None = None) -> dict:
    """The snapshot as a whole: coverage of all 11 expected ETFs (``have`` = rows with bars); ``status`` ``missing``
    with none, else the worst row status, at best ``partial`` while any is missing. ``expected_session``: the session
    the bars are due to reach (``bars_through``); ``behind``: the rows whose session is before SPY's (``spy_session``,
    its ``sector_closes``)."""
    have = sum(1 for r in rows if r.get('session'))
    need = len(SECTORS)
    row_status = worst(r['status'] for r in rows if r.get('session')) if have else 'missing'
    status = 'missing' if not have else row_status if STATUS_RANK[row_status] >= STATUS_RANK['partial'] or have == need else 'partial'
    sessions = sorted(r['session'] for r in rows if r.get('session'))
    return {'coverage': {'have': have, 'need': need}, 'status': status, 'missing': [r['symbol'] for r in rows if not r.get('session')],
            'observed_session': sessions[0] if sessions else None,
            'behind': [r['symbol'] for r in rows if spy_session and r.get('session') and r['session'] < spy_session], 'kind': 'etf', 'basis': 'total', 'adjustment': 'all',
            'source': _bar_source('SPY', feed), 'computed_at': _iso(now), 'expected_session': bars_through(now),
            'note': 'SPDR sector ETF prices (split and dividend adjusted), not constituent-weighted S&P sector returns'}


# ------------------------------------------------------------------ the bot's plan and positions

def _et(stamp, now: datetime) -> str | None:
    try:
        t = datetime.fromisoformat(str(stamp).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None
    local, today = t.astimezone(NY), now.astimezone(NY).date()
    day = '' if local.date() == today else 'tomorrow ' if local.date() == today + timedelta(days=1) else f"{local:%a %b} {local.day} "
    return f"{day}{local:%H:%M} ET"


def _units(intel: dict) -> float:
    """Multiplier to percent: ``lab.desk.intel`` reports percent; the terminal's light views hold fractions."""
    return 100.0 if (intel or {}).get('units') == 'fraction' else 1.0


def positions_by_symbol(account: dict) -> dict[str, dict]:
    out = {}
    for p in (account or {}).get('positions') or []:
        if isinstance(p, dict) and p.get('symbol'):
            out[p['symbol'].replace('/', '')] = p
    return out


def plan_sleeves(plan: dict | None) -> dict[str, list[str]]:
    """{symbol: sorted live sleeves whose next plan covers it}; empty without a plan."""
    out: dict[str, set[str]] = {}
    plan = plan if isinstance(plan, dict) else {}
    crypto = plan.get('crypto') if isinstance(plan.get('crypto'), dict) else {}
    for sleeves in (plan.get('sleeves'), crypto.get('sleeves')):
        for name, sl in (sleeves if isinstance(sleeves, dict) else {}).items():
            if not isinstance(sl, dict):
                continue
            for field in ('weights', 'shares', 'notional'):
                for sym in sl.get(field) if isinstance(sl.get(field), dict) else ():
                    if isinstance(sym, str) and sym:
                        out.setdefault(sym, set()).add(str(name))
    return {s: sorted(v) for s, v in out.items()}


def plan_etfs(plan: dict | None) -> list[str]:
    """Plan ETFs not in ``ASSETS``, sorted, at most ``PLAN_LEANINGS_MAX``: the added leaning rows."""
    plan = plan if isinstance(plan, dict) else {}
    tracked = {s for _, s, _ in ASSETS}
    found = set()
    for sl in (plan.get('sleeves') if isinstance(plan.get('sleeves'), dict) else {}).values():
        for field in ('weights', 'shares'):
            if isinstance(sl, dict) and isinstance(sl.get(field), dict):
                found.update(s for s in sl[field] if isinstance(s, str) and TICKER.fullmatch(s) and s not in tracked)
    return sorted(found)[:PLAN_LEANINGS_MAX]


def leaning_universe(plan: dict | None) -> list[tuple[str, str, str, str]]:
    """(asset, symbol, name, universe) per leaning row: ``ASSETS`` ('tracked'), then ``plan_etfs`` ('sleeve')."""
    names = {**dict(SECTORS), **ETF_NAMES}
    return [(a, s, n, 'tracked') for a, s, n in ASSETS] + [(s, s, names.get(s, s), 'sleeve') for s in plan_etfs(plan)]


UNUSABLE_STATUSES = ('waiting_baseline', 'not_configured')  # lab.trading.live_view: a crypto block with no plan (#3044)
UNAVAILABLE = 'crypto plan unavailable'


def usable_session(block) -> bool:
    """Whether a preview session block (the plan, or ``plan.crypto``) holds a plan: no ``error``, no status of
    ``UNUSABLE_STATUSES`` and an order list. The twin of terminal/static/desk-model.js ``usableSession``; a block that
    fails it is shown as unavailable, never read as a session with zero orders (#3049)."""
    return (isinstance(block, dict) and not block.get('error') and block.get('status') not in UNUSABLE_STATUSES
            and isinstance(block.get('orders'), list))


def crypto_unavailable(plan) -> str | None:
    """Why the plan's crypto block holds no plan (``usable_session``): its ``error``, else its status, else 'no order
    list'. None when the block is usable or the plan has no crypto block."""
    block = plan.get('crypto') if isinstance(plan, dict) else None
    if not isinstance(block, dict) or usable_session(block):
        return None
    return str(block.get('error') or block.get('status') or 'no order list')


def planned_orders(plan: dict) -> dict[str, tuple[dict, str, str]]:
    """{symbol without '/': (order, session, session_at)} from the hourly preview (open and crypto sessions). An
    unusable crypto block (``usable_session``) adds no order."""
    out = {}
    plan = plan or {}
    for o in plan.get('orders') or []:
        out[o['symbol'].replace('/', '')] = (o, 'open', plan.get('session_at'))
    crypto = plan.get('crypto') if usable_session(plan.get('crypto')) else {}
    for o in crypto.get('orders') or []:
        out[o['symbol'].replace('/', '')] = (o, 'crypto', crypto.get('session_at'))
    return out


def _order_words(o: dict) -> str:
    side = o.get('side')
    effect = o.get('position_effect')
    verb = 'short' if effect == 'sell_short' else 'cover' if effect == 'buy_to_cover' else side
    size = _fmt_qty(o['qty']) if o.get('qty') else f"${float(o.get('notional') or 0):,.0f}"
    return f"{verb} {size}"


def bot_side(symbol: str, positions: dict, orders: dict, now: datetime, crypto_down: bool = False) -> dict:
    """A leaning's ``bot``: our position and planned action (US open in NY time, crypto session in UTC). A coin
    ('BTC/USD') without a planned order reads ``UNAVAILABLE`` when ``crypto_down`` (``crypto_unavailable``)."""
    key = symbol.replace('/', '')
    p = positions.get(key)
    if p:
        qty = float(p.get('qty') or 0)
        side = p.get('side') or ('short' if qty < 0 else 'long')
        size = f"${abs(float(p['market_value'])):,.0f}" if p.get('asset_class') == 'crypto' and p.get('market_value') is not None else f"{_fmt_qty(abs(qty))} sh"
        position = f"{side} {size}"
    else:
        position = 'flat'
    planned = orders.get(key)
    if planned:
        o, session, at = planned
        when = _et(at, now) if session == 'open' else session_when(at, now, True)
        action = f"{_order_words(o)} at the {'open' if session == 'open' else 'crypto session'}" + (f", {when}" if when else '')
    elif crypto_down and '/' in symbol:
        action = UNAVAILABLE
    else:
        action = 'hold' if p else 'none'
    return {'position': position, 'action': action}


def _own_why(o: dict) -> str | None:
    """The order's own ``why`` (``lab.trading.live.annotate_orders``), verbatim, or None."""
    why = o.get('why') if isinstance(o, dict) else None
    return why.strip() if isinstance(why, str) and why.strip() else None


AI_SLEEVE = 'ai-ideas'  # lab.trading.live.AI_SLEEVE: annotate_orders names the AI-ideas sleeve's part of a why '<AI_SLEEVE>: ...'
ORPHAN_WHY = 'no sleeve wants it'  # lab.trading.live.annotate_orders' why for an order no sleeve targets (an AI exit included)
THESIS_CHARS = 160  # an AI idea's thesis in a plan row's why


def clip_words(text, n: int = THESIS_CHARS) -> str:
    """``text`` (whitespace collapsed) in at most ``n`` characters, cut at a word boundary with '…'."""
    s = ' '.join(str(text or '').split())
    if len(s) <= n:
        return s
    cut = s[:n - 1]
    if s[n - 1] != ' ' and ' ' in cut:
        cut = cut[:cut.rfind(' ')]
    return cut.rstrip(' ,;:-–—') + '…'


def _ai_label(idea: dict) -> str:
    """'AI idea (unproven, 5% paper sleeve, <status>)': the label every order an AI idea is part of carries."""
    return f"AI idea (unproven, 5% paper sleeve, {idea.get('status', 'new')})"


def _ai_why(idea: dict, own: str | None) -> str:
    """The reason of an order behind an AI idea (booked, or posted and not yet booked). It always carries the idea's
    label (AGENTS.md: a labelled 5% ``ai-ideas`` paper sleeve). When the order's own why already gives the idea's part,
    the label leads it; otherwise the label and the thesis lead, then any other sleeve's part. ``status``: the book's
    ('pending', 'open', 'exiting'), or 'new' for a posted idea not yet booked."""
    label = _ai_label(idea)
    if own and f'{AI_SLEEVE}:' in own:
        return f'{label}; {own}'
    rest = own if own and not own.startswith(ORPHAN_WHY) else None
    return f"{label}: {clip_words(idea.get('thesis'))}" + (f'; {rest}' if rest else '')


def _sleeve_reason(plan: dict, symbol: str) -> str:
    """Per-sleeve target and signal from the explain, only for an order without its own ``why``."""
    parts = []
    plan = plan if isinstance(plan, dict) else {}
    for session in (plan, plan.get('crypto')):
        # a sleeves map that is not a dict is ``plan_gaps``' 'unreadable', never a crash here
        sleeves = session.get('sleeves') if isinstance(session, dict) else None
        for name, sl in (sleeves if isinstance(sleeves, dict) else {}).items():
            if not isinstance(sl, dict):
                continue
            target = (sl.get('shares') or sl.get('notional') or {}).get(symbol)
            ex = (sl.get('explain') or {}).get(symbol) or {}
            if target is None and not ex:
                continue
            bits = []
            if 'distance_pct' in ex:
                bits.append(f"{fmt_pct(ex['distance_pct'], scale=100)} vs its average")
            if 'momentum' in ex:
                bits.append(f"momentum {fmt_pct(ex['momentum'], scale=100)}")
            if sl.get('skipped'):
                bits.append(f"skipped: {sl['skipped']}")
            want = ('target ' + (f"${target:,.0f}" if 'notional' in sl else f"{_fmt_qty(target)} sh")) if target else 'target 0'
            parts.append(f"{name} {want}" + (f" ({', '.join(bits)})" if bits else ''))
    return '; '.join(parts)


# Stops in signed words, unfinished-bar rows marked provisional, and the awaited rebalance named.

def _gap_text(d: float) -> str:
    """Absolute ``d`` (a fraction) as a percent under ``half_up``: one decimal, or two when one would print 0.0."""
    a = abs(d)
    return fmt_pct(a, 1 if half_up(a, 1, 100) else 2, False, 100)


def _position_side(positions: dict, symbol: str) -> str:
    """'short' for a short position (its ``side``, or a negative ``qty``), else 'long' (also without a position)."""
    p = positions.get(symbol.replace('/', '')) or {}
    try:
        qty = float(p.get('qty') or 0)
    except (TypeError, ValueError):
        qty = 0.0
    return 'short' if p.get('side') == 'short' or qty < 0 else 'long'


def stop_gap(price, stop, side: str = 'long') -> float | None:
    """Safe-side distance to the stop (long price/stop − 1, short 1 − price/stop); ≤ 0 is a breach; else None."""
    try:
        px, st = float(price), float(stop)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(px) and math.isfinite(st) and px > 0 and st > 0):
        return None
    r = px / st - 1
    return -r if side == 'short' else r


BREACHES_SHOWN = 4  # breached stops named in one stops row; the rest are counted


def _breach_text(rows: list[tuple[float, str, str]], daily: bool) -> str:
    """Breached stops, deepest first (``rows``: (gap ≤ 0, symbol, side)), as '<coin> 1.3% through its stop', then when
    and on what condition the exit happens (the 00:10 UTC daily-close check, or the next minute's check). A mark through
    a stop is not a fill: the rule decides at its own check."""
    shown = rows[:BREACHES_SHOWN]
    parts = [f"{s} " + ('at' if not half_up(abs(g), 2, 100) else f'{_gap_text(g)} through') + ' its stop' for g, s, _ in shown]
    more = len(rows) - len(shown)
    if more:
        parts.append(f'{more} more through their stops')
    sides = {side for _, _, side in rows}
    verb, way = (('sells', 'below') if sides == {'long'} else ('buys back', 'above') if sides == {'short'}
                 else ('exits', 'beyond its stop'))
    check, seen = ('the 00:10 UTC check', 'close') if daily else ("the next minute's check", 'price')
    cond = (f"({verb} at {check} if the {seen} stays {way})" if len(rows) == 1 else
            f"(each {verb} at {check} if its {seen} stays {way})")
    return ', '.join(parts) + ' ' + cond


def unfinished_bar(plan: dict | None, now: datetime) -> str | None:
    """The newest crypto ``data_through`` of a preview priced on a UTC day not yet closed (on the UTC date of
    ``computed_at``, else ``now``): its stops and targets are provisional until 00:00 UTC. None when every sleeve priced
    a finished day; a ``sleeves`` that is not a dict reads as none (``summarize`` calls it unguarded)."""
    crypto = (plan or {}).get('crypto') if isinstance(plan, dict) else None
    if not isinstance(crypto, dict):
        return None
    at = _when(plan.get('computed_at')) or now
    day = at.astimezone(timezone.utc).date().isoformat()
    sleeves = crypto.get('sleeves') if isinstance(crypto.get('sleeves'), dict) else {}
    late = [sl['data_through'] for sl in sleeves.values()
            if isinstance(sl, dict) and isinstance(sl.get('data_through'), str) and sl['data_through'][:10] >= day]
    return max(late)[:10] if late else None


def _preview_sleeves(plan: dict | None):
    """(path, crypto, name, sleeve) per rule sleeve of a preview, ETFs first; nothing without a preview."""
    if not (isinstance(plan, dict) and plan.get('status') == 'preview'):
        return
    crypto = plan.get('crypto') if isinstance(plan.get('crypto'), dict) else {}
    for path, sleeves in (('plan.sleeves', plan.get('sleeves')), ('plan.crypto.sleeves', crypto.get('sleeves'))):
        for name, sl in sorted((sleeves if isinstance(sleeves, dict) else {}).items()):
            if name != AI_SLEEVE:
                yield path, path == 'plan.crypto.sleeves', name, sl


def plan_pending(plan: dict | None, bar: str | None = None) -> list[dict]:
    """The rebalances the next-session preview waits for (``explain``'s ``pending``): 'exit' (daily target zero, target
    held until the next rebalance row) or 'entry' (the reverse). Stopped coins are left out. Rows: symbol, sleeve,
    pending, ``cause``, next_rebalance (estimated date or None), ``crypto``, ``ref`` (``/api/detail?kind=plan``); sorted
    by date, then symbol; empty without a preview.

    ``cause``: 'signal' when the row's band state agrees (exit with ``signal`` 'out', entry with 'in'); 'sizing'
    otherwise (``unsized``, or a basket coin without 30-day vol); None when the row serves no signal. With ``bar``
    (``unfinished_bar``) crypto rows carry ``provisional: True``."""
    out = []
    for path, crypto, name, sl in _preview_sleeves(plan):
        if not isinstance(sl, dict) or sl.get('skipped') or not isinstance(sl.get('explain'), dict):
            continue  # ``plan_gaps`` names it
        stopped = set(sl.get('stopped') or [])
        for sym, ex in sorted(sl['explain'].items()):
            if not (isinstance(ex, dict) and ex.get('pending') in ('exit', 'entry')) or sym in stopped:
                continue
            want = 'out' if ex['pending'] == 'exit' else 'in'
            signal = ex.get('signal') if ex.get('signal') in ('in', 'out') else None
            cause = ('sizing' if ex.get('unsized') or (signal and signal != want) else 'signal' if signal else None)
            nxt = ex.get('next_rebalance') if isinstance(ex.get('next_rebalance'), str) else None
            out.append({'symbol': sym, 'sleeve': name, 'pending': ex['pending'], 'cause': cause, 'next_rebalance': nxt,
                        'crypto': crypto, 'ref': f'{path}.{name}.explain.{sym}.pending',
                        **({'unsized': str(ex['unsized'])} if ex.get('unsized') else {}),
                        **({'provisional': True} if crypto and bar else {})})
    return sorted(out, key=lambda r: (r['next_rebalance'] or '9999', r['symbol'], r['sleeve']))


def plan_gaps(plan: dict | None) -> list[dict]:
    """The live sleeves a next-session preview did not plan or cannot explain: ``skipped`` ('stale_data': last target
    kept; 'killed': latched flat) or ``explain_error`` (orders unaffected, pending rebalances unknown). A sleeves map
    that is not a dict is one gap ('ETF/crypto sleeves unreadable'). 'On target' is said only without any. Rows: sleeve,
    crypto, ``reason`` (printed after the name), ``ref``. Empty without a preview."""
    out = []
    if isinstance(plan, dict) and plan.get('status') == 'preview':
        # a non-dict sleeves map is a gap ('crypto sleeves unreadable'), never an empty map that reads as on target
        crypto = plan.get('crypto') if isinstance(plan.get('crypto'), dict) else {}
        for path, holder, label in (('plan.sleeves', plan, 'ETF'), ('plan.crypto.sleeves', crypto, 'crypto')):
            if 'sleeves' in holder and not isinstance(holder['sleeves'], dict):
                out.append({'sleeve': f'{label} sleeves', 'crypto': label == 'crypto', 'reason': 'unreadable', 'ref': path})
    for path, crypto, name, sl in _preview_sleeves(plan):
        sl = sl if isinstance(sl, dict) else {}
        if sl.get('skipped'):
            reason, field = f"not planned ({str(sl['skipped']).replace('_', ' ')})", 'skipped'
        elif not isinstance(sl.get('explain'), dict):
            reason = f"pending rebalances unknown ({'explain failed' if sl.get('explain_error') else 'no explain served'})"
            field = 'explain_error' if sl.get('explain_error') else 'explain'
        else:
            continue
        out.append({'sleeve': name, 'crypto': crypto, 'reason': reason, 'ref': f'{path}.{name}.{field}'})
    return out


def gap_phrase(gaps: list[dict]) -> str | None:
    """``plan_gaps`` rows as one clause, past three counted by reason; None when none."""
    if not gaps:
        return None
    parts = [f"{g['sleeve']} {g['reason']}" for g in gaps[:3]]
    rest: dict[str, int] = {}
    for g in gaps[3:]:
        head = g['reason'].split(' (')[0]  # 'not planned' or 'pending rebalances unknown'
        rest[head] = rest.get(head, 0) + 1
    return ', '.join(parts) + ''.join(f" and {n} more {'sleeve' if n == 1 else 'sleeves'} {head}" for head, n in rest.items())


def _short_name(symbol: str) -> str:
    return symbol[:-4] if symbol.endswith('/USD') else symbol


def _day(d: str | None) -> str | None:
    """'2026-10-30' -> 'Oct 30'."""
    try:
        x = date.fromisoformat(str(d)[:10])
    except (TypeError, ValueError):
        return None
    return f'{x:%b} {x.day}'


PROVISIONAL = 'provisional until the 00:00 UTC close'


def pending_phrase(rows: list[dict], kind: str) -> str | None:
    """One clause for ``plan_pending`` rows of one kind ('from ~' the earliest date when they differ), None when none.
    'exit'/'entry' take rows their signal explains (``cause`` 'signal'); 'sizing' the rest, never called a signal. All
    rows ``provisional``: it ends ', provisional until the 00:00 UTC close'."""
    rows = [r for r in rows if (r.get('cause') != 'signal' if kind == 'sizing' else
                                r['pending'] == kind and r.get('cause') == 'signal')]
    names = list(dict.fromkeys(_short_name(r['symbol']) for r in rows))
    if not names:
        return None
    dates = sorted({r['next_rebalance'] for r in rows if r['next_rebalance']})
    when = (f" ({'from ' if len(dates) > 1 else ''}~{_day(dates[0])})" if dates and _day(dates[0]) else '')
    who = ', '.join(names[:3]) + (f' and {len(names) - 3} more' if len(names) > 3 else '')
    one = len(names) == 1
    mark = f', {PROVISIONAL}' if all(r.get('provisional') for r in rows) else ''
    if kind == 'exit':
        return f"{who} held against {'its trend signal' if one else 'their trend signals'} until the rebalance{when}{mark}"
    if kind == 'entry':
        return f"{who} {'waits' if one else 'wait'} for the rebalance to enter{when}{mark}"
    exits = {r['pending'] for r in rows} == {'exit'}
    verb = ('exits' if one else 'exit') if exits else ('changes' if one else 'change')
    if all(r.get('cause') == 'sizing' for r in rows):
        why = (f" on {'its' if one else 'their'} sizing"
               + (f", {'its signal' if one else 'their signals'} still in" if exits else ', not a signal change'))
    else:  # the row serves no signal: say when, never why
        why = ''
    return f"{who} {verb} at the rebalance{why}{when}{mark}"


def pending_waits(rows: list[dict]) -> str:
    """Every ``pending_phrase`` of ``rows`` joined with '; ' ('' when nothing waits for a rebalance)."""
    return '; '.join(x for x in (pending_phrase(rows, k) for k in ('exit', 'entry', 'sizing')) if x)


# What the next sessions will do and when: drivers, provisional marks, each session's own time, and the
# analyst-superseded flag.

ORDER_VERBS = ('sell', 'buy', 'short', 'cover')
OWN_PART = re.compile(r'([a-z0-9][a-z0-9_-]*): (.+)')


def _num(x) -> float | None:
    """A finite float, else None (a bool, a string that is not a number, NaN)."""
    if isinstance(x, bool):
        return None
    try:
        v = float(x)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def us_unfinished_bar(plan: dict | None, now: datetime) -> str | None:
    """The NYSE session an ETF preview priced while still open: an ETF sleeve's ``data_through`` equals the New York
    date of ``computed_at`` (else ``now``), a trading day whose ``session_close`` had not come; else None. Its orders
    are provisional until that close."""
    if not (isinstance(plan, dict) and plan.get('status') == 'preview'):
        return None
    local = (_when(plan.get('computed_at')) or now).astimezone(NY)
    day = local.date()
    sleeves = plan.get('sleeves') if isinstance(plan.get('sleeves'), dict) else {}
    days = {sl['data_through'][:10] for sl in sleeves.values()
            if isinstance(sl, dict) and isinstance(sl.get('data_through'), str)}
    if day.isoformat() not in days or not _trading_day(day) or (local.hour, local.minute) >= session_close(day):
        return None
    return day.isoformat()


def us_provisional(day: str) -> str:
    """'provisional until the 16:00 ET close (<day>'s bar is unfinished)' (13:00 on an early close)."""
    h, m = session_close(date.fromisoformat(day))
    return f"provisional until the {h:02d}:{m:02d} ET close ({day}'s bar is unfinished)"


def _own_parts(why: str | None) -> dict[str, str]:
    """{sleeve: reason} from an order's own ``why``; a part cut at ``WHY_MAX`` is left out."""
    out: dict[str, str] = {}
    for part in (why or '').split('; '):
        m = OWN_PART.fullmatch(part.strip())
        if m and not part.rstrip().endswith('…'):
            out.setdefault(m[1], m[2])
    return out


DRIFT = 'drift'  # the drivers row for what the broker holds against the sleeves' targets (#840)


def _broker_held(account: dict | None, sym: str, crypto: bool) -> float | None:
    """Broker holding of ``sym``: crypto dollars, US signed shares; 0 without a row, None without a positions list."""
    if not (isinstance(account, dict) and isinstance(account.get('positions'), list)):
        return None
    p = positions_by_symbol(account).get(str(sym).replace('/', ''))
    if not p:
        return 0.0
    q = _num(p.get('qty'))
    if crypto:
        v = _num(p.get('market_value'))
        px = _num(p.get('current_price'))
        return v if v is not None else q * px if q is not None and px is not None else None
    return None if q is None else -abs(q) if p.get('side') == 'short' else q


def order_drivers(o: dict, account: dict | None, crypto: bool = False) -> list[dict]:
    """Which sleeves make a planned order: one ``{sleeve, held, planned, delta, unit}`` per sleeve holding or planning
    the symbol. ``held``: the sleeve's target now (``account.sleeves[<sleeve>].shares``, or ``.notional`` for crypto; or
    a served ``targets`` map), ``planned``: its target in ``order.sleeves`` (0 when absent), ``delta`` = planned − held
    in ``unit`` ('shares' or 'usd'). Sorted by |delta|, largest first: the first row makes the order. Empty when the
    account serves no sleeves or the order no ``sleeves`` list: nothing is guessed.

    A ``DRIFT`` row (#840) when the broker (``_broker_held``) holds the symbol away from the sleeves' summed targets:
    ``held`` the broker's, ``planned`` the summed targets, so the deltas sum to the order as sized. No drift row without
    a sleeve row, when it rounds to 0, or without positions."""
    sleeves = account.get('sleeves') if isinstance(account, dict) else None
    if not (isinstance(o, dict) and isinstance(sleeves, dict) and isinstance(o.get('sleeves'), list)):
        return []
    sym, key, unit = str(o.get('symbol')), ('notional' if crypto else 'shares'), ('usd' if crypto else 'shares')
    planned = {}
    for s in o['sleeves']:
        v = _num(s.get('target')) if isinstance(s, dict) else None
        if isinstance(s, dict) and s.get('name') and v is not None:
            planned[str(s['name'])] = v
    held = {}
    for name, sl in sleeves.items():
        if not isinstance(sl, dict):
            continue
        targets = sl.get(key) if isinstance(sl.get(key), dict) else sl.get('targets') if isinstance(sl.get('targets'), dict) else {}
        v = next((_num(t) for k, t in targets.items() if str(k).replace('/', '') == sym.replace('/', '')), None)
        if v:
            held[str(name)] = v
    digits = 2 if crypto else 6
    rows = [{'sleeve': n, 'held': held.get(n, 0.0), 'planned': planned.get(n, 0.0),
             'delta': round(planned.get(n, 0.0) - held.get(n, 0.0), digits), 'unit': unit}
            for n in sorted(set(planned) | set(held)) if held.get(n) or planned.get(n)]
    broker = _broker_held(account, sym, crypto) if rows else None
    if broker is not None and round(sum(held.values()) - broker, digits):
        rows.append({'sleeve': DRIFT, 'held': broker, 'planned': sum(held.values()),
                     'delta': round(sum(held.values()) - broker, digits), 'unit': unit})
    for r in rows:
        for k in ('held', 'planned'):
            r[k] = int(r[k]) if unit == 'shares' and float(r[k]).is_integer() else round(r[k], digits)
        if unit == 'shares' and float(r['delta']).is_integer():
            r['delta'] = int(r['delta'])
    return sorted(rows, key=lambda r: (-abs(r['delta']), r['sleeve']))


def _amount(v: float, unit: str, signed: bool) -> str:
    """A driver's target: whole shares ('102', signed '+9') or dollars ('$4,860'), rounded half away from zero."""
    if not v:
        return '0'
    a = half_up(abs(v), 0)
    sign = ('+' if v > 0 else '−') if signed else ('−' if v < 0 else '')
    return sign + (f'${a:,.0f}' if unit == 'usd' else f'{a:,.0f}')


def driver_verb(d: dict) -> str:
    """What a driver row does: 'holds', 'flips', 'exits' (to 0), 'enters' (from 0), 'adds' or 'trims'."""
    h, p = d['held'], d['planned']
    if not d['delta']:
        return 'holds'
    if h and p and (h > 0) != (p > 0):
        return 'flips'
    return 'exits' if not p else 'enters' if not h else 'adds' if abs(p) > abs(h) else 'trims'


def drift_text(d: dict, side: str | None = None) -> str:
    """The drift row in words, by the order's side and the drift's sign ('trims $116 of drift: the broker holds $5,168
    against the sleeves’ $5,052', 'tops up …', 'sells $103 less for drift: …'), never a buy word on a sell. Without a
    side the sign alone says trims or tops up. Shares read '3 shares of drift'."""
    h, p, unit, below = d['held'], d['planned'], d['unit'], d['delta'] > 0
    amount = _amount(abs(d['delta']), unit, False) + (' shares' if unit == 'shares' else '')
    head = (f'sells {amount} less for drift' if side == 'sell' and below else f'buys {amount} less for drift'
            if side == 'buy' and not below else f"{'tops up' if below else 'trims'} {amount} of drift")
    return f"{head}: the broker holds {_amount(h, unit, h < 0)} against the sleeves’ {_amount(p, unit, p < 0)}"


def driver_text(d: dict, until: str | None = None, side: str | None = None) -> str:
    """One driver in words ('ETF momentum L/S flips +9 → −9', 'ETF trend holds 102 until ~Oct 14'; ``until``: the
    rebalance a held target waits for). Signed amounts when either side is short. With ``side``, a target moving against
    the order says 'raises/lowers its target', never 'adds' on a sell; a ``DRIFT`` row is ``drift_text``."""
    if d['sleeve'] == DRIFT:
        return drift_text(d, side)
    h, p, unit = d['held'], d['planned'], d['unit']
    a = lambda v: _amount(v, unit, h < 0 or p < 0 or driver_verb(d) == 'flips')
    verb = driver_verb(d)
    if side in ('buy', 'sell') and d['delta'] and (d['delta'] > 0) != (side == 'buy'):
        verb = 'raises its target' if d['delta'] > 0 else 'lowers its target'
    what = (f'holds {a(h)}' + (f' until ~{until}' if until else '')) if verb == 'holds' else f'{verb} {a(h)} → {a(p)}'
    return f"{SLEEVE_SHORT.get(d['sleeve'], d['sleeve'])} {what}"


def drivers_lead(drivers: list[dict], own: str | None, waits: dict[str, str], side: str | None = None) -> str | None:
    """The order's ``why`` lead: up to three drivers in order, a changing one followed by its sleeve's own reason when
    the order's ``why`` serves it whole, a held one by the rebalance it waits for (``waits``: {sleeve: date}), drift and
    counter-moves worded by ``side`` (``driver_text``). None when no driver changes (the order keeps its own
    ``why``)."""
    if not any(d['delta'] for d in drivers):
        return None
    parts, reasons = [], _own_parts(own)
    for d in drivers[:3]:
        text = driver_text(d, _day(waits.get(d['sleeve'])) if not d['delta'] else None, side)
        reason = reasons.get(d['sleeve']) if d['delta'] else None
        parts.append(f'{text}: {reason}' if reason else text)
    if len(drivers) > 3:
        parts.append(f'{len(drivers) - 3} more sleeves')
    return '; '.join(parts)


def decided_by_bar(o: dict) -> bool:
    """Whether a US order depends on the sleeves' bars (a rule sleeve owns it or its ``why`` names one)."""
    names = [s.get('name') for s in (o.get('sleeves') or []) if isinstance(s, dict)]
    if any(n and n != AI_SLEEVE for n in names):
        return True
    return any(k != AI_SLEEVE for k in _own_parts(_own_why(o)))


def rule_decides(o: dict, drivers: list[dict] | None) -> bool:
    """Whether a US order waits on the rule sleeves' unfinished bar (provisional until the close): with ``drivers``
    (``order_drivers``) only when a non-AI sleeve's ``delta`` is non-zero (drift is no sleeve's change); without them
    ``decided_by_bar``. Shared by ``bot_plan``, ``next_orders`` and ``trade_clause``."""
    if drivers:
        return any(d.get('delta') and d.get('sleeve') not in (AI_SLEEVE, DRIFT) for d in drivers if isinstance(d, dict))
    return decided_by_bar(o)


def session_when(at, now: datetime, crypto: bool = False) -> str | None:
    """A session's time in its venue's zone: New York for the US open ('10:00 ET' today, 'Fri 10:00 ET' this week, 'Mon
    Oct 19 10:00 ET' beyond), UTC for crypto ('00:10 UTC' within 24 hours, else 'Fri 00:10 UTC'). None for an unreadable
    time."""
    t = _when(at)
    if t is None:
        return None
    if crypto:
        return f'{t:%H:%M} UTC' if timedelta(0) <= t - now < timedelta(days=1) else f'{t:%a %H:%M} UTC'
    local, today = t.astimezone(NY), now.astimezone(NY).date()
    if local.date() == today:
        return f'{local:%H:%M} ET'
    if 0 < (local.date() - today).days < 7:
        return f'{local:%a %H:%M} ET'
    return f'{local:%a %b} {local.day} {local:%H:%M} ET'


def _counted(orders: list[dict]) -> str:
    """'8 sells, 2 buys': the orders counted by verb, most first."""
    n: dict[str, int] = {}
    for o in orders:
        v = _order_words(o).split(' ')[0]
        n[v] = n.get(v, 0) + 1
    order = sorted(n, key=lambda v: (-n[v], ORDER_VERBS.index(v) if v in ORDER_VERBS else 9, v))
    return ', '.join(f"{n[v]} {v}{'s' if n[v] > 1 else ''}" for v in order)


def next_orders(plan: dict | None, now: datetime, account: dict | None = None) -> list[dict]:
    """The preview's orders by session, in time order. Each group: ``session`` ('us_open' or 'crypto'), ``at`` (ISO),
    ``when`` (``session_when``), ``count``, ``orders`` (at most 3 'sell 18 VNQ' texts), ``provisional``
    (``us_unfinished_bar`` with ``rule_decides`` for US, ``unfinished_bar`` for crypto) and ``text`` ('Fri 10:00 ET:
    sell 18 VNQ (provisional)'; past three, counted by side). Sessions without orders are left out, one without a
    readable time goes last; empty without a preview."""
    if not (isinstance(plan, dict) and plan.get('status') == 'preview'):
        return []
    crypto = plan.get('crypto') if isinstance(plan.get('crypto'), dict) else {}
    ubar, cbar = us_unfinished_bar(plan, now), unfinished_bar(plan, now)
    out = []
    for session, orders, at in (('us_open', plan.get('orders'), plan.get('session_at')),
                                ('crypto', crypto.get('orders'), crypto.get('session_at'))):
        orders = [o for o in (orders if isinstance(orders, list) else []) if isinstance(o, dict) and o.get('symbol')]
        if not orders:
            continue
        is_crypto = session == 'crypto'
        when = session_when(at, now, is_crypto) or ('next crypto session' if is_crypto else 'next open')
        words = [f"{_order_words(o)} {o['symbol']}" for o in orders]
        provisional = (bool(cbar) if is_crypto else
                       bool(ubar) and any(rule_decides(o, order_drivers(o, account)) for o in orders))
        body = ', '.join(words) if len(words) <= 3 else _counted(orders)
        t = _when(at)
        out.append({'session': session, 'at': _iso(t) if t else None, 'when': when, 'count': len(orders),
                    'orders': words[:3], 'provisional': provisional,
                    'text': f'{when}: {body}' + (' (provisional)' if provisional else '')})
    return sorted(out, key=lambda g: (g['at'] is None, g['at'] or ''))


def plan_clause(rows: list[dict], preview: dict | None, now: datetime, account: dict | None = None) -> str:
    """The plan clause of ``summarize`` and the data brief, lower-case first: 'next orders <session>: … · <session>: …'
    (``next_orders``); with a preview and no orders 'no Alpaca orders planned', plus '(the sleeves are on target)' only
    when nothing waits and every sleeve was planned and explained, else what waits or is missing; without a preview
    'next-session preview unavailable' (unknown, not none). ``rows``: the ``bot_plan`` rows, read only without preview
    orders."""
    groups = next_orders(preview, now, account)
    if groups:
        return 'next orders ' + ' · '.join(g['text'] for g in groups)
    trades = [p for p in rows if p.get('venue') == 'alpaca' and str(p.get('action')).split(' ')[0] in ORDER_VERBS]
    if trades:  # rows without a preview's orders (not built by ``bot_plan`` today): their own session text
        return (f"next orders {', '.join(p['action'] + ' ' + p['symbol'] for p in trades[:4])}" + (' …' if len(trades) > 4 else '')
                + (f" ({str(trades[0]['when']).split(' (')[0]})" if trades[0].get('when') else ''))
    if isinstance(preview, dict) and preview.get('status') == 'preview':
        # "on target" only when no sleeve waits for a rebalance and none was skipped or unexplained
        pending = plan_pending(preview, unfinished_bar(preview, now))
        left = '; '.join(x for x in (pending_waits([r for r in pending if not r['crypto']]),
                                     pending_waits([r for r in pending if r['crypto']]), gap_phrase(plan_gaps(preview))) if x)
        return 'no Alpaca orders planned' + (f'; {left}' if left else ' (the sleeves are on target)')
    # without the preview the orders are unknown, never none
    status = preview.get('status') if isinstance(preview, dict) else None
    return 'next-session preview unavailable' + (f" ({str(status).replace('_', ' ')})" if status else '')


def _sleeve_targets(sl) -> dict:
    """A journal sleeve's ETF targets ({symbol: shares}): ``shares``, else ``targets``, as ``order_drivers`` reads
    them."""
    if not isinstance(sl, dict):
        return {}
    return sl['shares'] if isinstance(sl.get('shares'), dict) else sl['targets'] if isinstance(sl.get('targets'), dict) else {}


def rule_held_symbols(account: dict | None) -> set[str] | None:
    """ETFs a rule sleeve holds now (non-zero, AI-ideas aside); None when the account serves no sleeves (unknown)."""
    sleeves = account.get('sleeves') if isinstance(account, dict) else None
    if not isinstance(sleeves, dict):
        return None
    return {str(k) for name, sl in sleeves.items() if name != AI_SLEEVE for k, v in _sleeve_targets(sl).items() if _num(v)}


def ai_held_symbols(account: dict | None, ideas: dict | None) -> set[str]:
    """Names the AI-ideas sleeve holds or trades; empty when the account serves no sleeves."""
    if rule_held_symbols(account) is None:
        return set()
    sleeves = account['sleeves']
    book = account.get('ai_ideas') if isinstance(account.get('ai_ideas'), dict) else {}
    out = {str(k) for k, v in _sleeve_targets(sleeves.get(AI_SLEEVE)).items() if _num(v)}
    out |= {i['symbol'] for i in (book.get('ideas') or {}).values() if isinstance(i, dict) and isinstance(i.get('symbol'), str)}
    out |= {i['symbol'] for i in ((ideas or {}).get('items') or []) if isinstance(i, dict) and i.get('venue') == 'alpaca'
            and isinstance(i.get('symbol'), str)}
    return out


def bot_plan(plan: dict, account: dict, kalshi: dict, hedge: dict, scorecards: dict, ideas: dict | None, now: datetime) -> list[dict]:
    """What the bot will do today: planned orders per session (and holds), stops in force, the AI-ideas sleeve, the
    Kalshi scanners allowed on demo and the perps hedge, each with why and when (US in ET, crypto in UTC).

    Every row serves ``at``, the ISO time it happens (null for what runs continuously). An order's ``why`` leads with
    its drivers (``order_drivers``, also served as ``drivers``; the own ``why`` stays in ``plan_why``); an AI idea's
    label follows a rule sleeve's lead or leads when the idea makes the order. An ETF order ``rule_decides`` on a
    ``us_unfinished_bar`` preview is ``provisional`` until 16:00 ET, crypto until 00:00 UTC. Theses are cut by
    ``clip_words``. Hold rows list only symbols without an order, say 'on target' only when nothing waits for a
    rebalance, and an AI-only name sits in its idea's row."""
    out = []
    plan = plan if isinstance(plan, dict) else {}
    account = account if isinstance(account, dict) else {}
    positions = positions_by_symbol(account)
    ai_symbols = {i.get('symbol'): i for i in ((ideas or {}).get('items') or []) if isinstance(i, dict) and i.get('venue') == 'alpaca'}
    book = account.get('ai_ideas') if isinstance(account.get('ai_ideas'), dict) else {}
    crypto = plan.get('crypto') if isinstance(plan.get('crypto'), dict) else {}
    iso = lambda stamp: _iso(_when(stamp)) if _when(stamp) else None
    if plan.get('status') == 'preview':
        when = _et(plan.get('session_at'), now)
        when = f"{when} (market day orders)" if when else 'next open'
        us_at = iso(plan.get('session_at'))
        # a band crossed between rebalance rows waits for the next one: name it. 'On target' only when every sleeve was
        # planned and explained (``plan_gaps``).
        pending, gaps = plan_pending(plan), plan_gaps(plan)
        # an ETF preview priced on today's unfinished US bar decides nothing yet either
        ubar = us_unfinished_bar(plan, now)

        def us_mark(row: dict, what: str | None = None) -> dict:
            return {**row, 'why': f"{row['why']}; {what or us_provisional(ubar)}", 'provisional': True}

        def waits_for(sym: str) -> dict[str, str]:
            return {r['sleeve']: r['next_rebalance'] for r in pending if r['symbol'] == sym and r['next_rebalance']}

        def lead_row(o: dict, crypto_row: bool) -> tuple[str | None, list[dict], str | None]:
            """(why, drivers, the order's own why when the drivers' lead replaced it)."""
            own = _own_why(o)
            drivers = order_drivers(o, account, crypto_row)
            lead = drivers_lead(drivers, own, waits_for(o['symbol']), o.get('side'))
            return (lead or own or _sleeve_reason(plan, o['symbol'])), drivers, (own if lead and own else None)

        us_orders = [o for o in (plan.get('orders') or []) if isinstance(o, dict) and o.get('symbol')]
        for o in us_orders:
            booked_idea = next((i for i in (book.get('ideas') or {}).values() if isinstance(i, dict) and i.get('symbol') == o['symbol']), None)
            idea = booked_idea or ai_symbols.get(o['symbol'])
            # orders lead with their drivers, else keep their own why verbatim; an AI idea's order keeps its label
            # (``_ai_why``): first when the idea makes the order, else after the rule sleeve's lead
            why, drivers, own = lead_row(o, False)
            if idea and any(d['delta'] for d in drivers) and drivers[0]['sleeve'] != AI_SLEEVE:
                part = _own_parts(_own_why(o)).get(AI_SLEEVE)
                # when the lead already gives the idea's target with its reason, only the label follows
                led = part and any(d['sleeve'] == AI_SLEEVE and d['delta'] for d in drivers[:3])
                why = f"{why}; {_ai_label(idea) if led else _ai_why(idea, f'{AI_SLEEVE}: {part}' if part else None)}"
            elif idea:
                why, own = _ai_why(idea, _own_why(o) or _sleeve_reason(plan, o['symbol'])), None
            if not why and o['symbol'] in positions:
                why = 'no live strategy or open AI idea targets it any more (orphan or a closed idea): sold at the open'
            if o.get('note'):
                why = (why + '; ' if why else '') + o['note']
            row = {'venue': 'alpaca', 'action': _order_words(o), 'symbol': o['symbol'], 'why': why or 'the sleeves’ net target changed',
                   'when': when, 'at': us_at, **({'drivers': drivers} if drivers else {}), **({'plan_why': own} if own else {})}
            # provisional when a rule sleeve's change makes it (``rule_decides``), not when only the AI idea changes
            out.append(us_mark(row) if ubar and rule_decides(o, drivers) else row)
        ordered = {o['symbol'] for o in us_orders}
        equity_held = sorted(s for s, p in positions.items() if p.get('asset_class') != 'crypto' and s not in ordered)
        # a name only the AI-ideas sleeve holds is no rule sleeve's hold: never in the provisional ETF hold row (known
        # only when the account serves sleeves)
        rule_held, ai_held = rule_held_symbols(account), ai_held_symbols(account, ideas)
        ai_only = [s for s in equity_held if rule_held is not None and s in ai_held and s not in rule_held]
        equity_held = [s for s in equity_held if s not in ai_only]

        def held_why(is_crypto: bool, settled: str, rows: list[dict]) -> str:
            # 'on target' only when nothing held waits for a rebalance; a name with an order is the order row's
            waits = pending_waits(rows)
            gap = gap_phrase([g for g in gaps if g['crypto'] == is_crypto])
            if gap or waits:
                return '; '.join(x for x in (waits, gap) if x)
            return settled if is_crypto else f'{settled}: the sleeves’ signals have not changed'

        if equity_held:
            row = {'venue': 'alpaca', 'action': 'hold', 'symbol': ', '.join(equity_held[:12]) + (' …' if len(equity_held) > 12 else ''),
                   'why': held_why(False, 'on target', [r for r in pending if not r['crypto'] and r['symbol'] not in ordered]),
                   'when': when, 'at': us_at}
            # a hold on the unfinished US bar can still become an order; after a skipped or unexplained sleeve the mark
            # names the planned targets
            out.append(us_mark(row, (f'the planned ETF targets are {us_provisional(ubar)}' if any(not g['crypto'] for g in gaps)
                                     else None)) if ubar else row)
        booked_symbols = {i.get('symbol') for i in (book.get('ideas') or {}).values() if isinstance(i, dict)}
        ai_rows = [s for s in ai_only if s not in booked_symbols]
        if ai_rows:
            out.append({'venue': 'alpaca', 'action': 'hold', 'symbol': ', '.join(ai_rows),
                        'why': 'held by the AI ideas sleeve (unproven, 5% paper sleeve), no rule sleeve: its stop, target '
                               'and horizon decide its exit, not the close',
                        'when': 'stop/target checked about every 5 min in market hours'})
        if crypto:
            # the crypto session in its own zone ('00:10 UTC')
            cwhen = session_when(crypto.get('session_at'), now, True) or 'next'
            c_at = iso(crypto.get('session_at'))
            corders = [o for o in (crypto.get('orders') or []) if isinstance(o, dict) and o.get('symbol')]
            # a preview on today's unfinished UTC bar decides nothing until the 00:00 UTC close confirms it
            bar = unfinished_bar(plan, now)

            def mark(row: dict, what: str = PROVISIONAL) -> dict:
                return ({**row, 'why': f"{row['why']}; {what} ({bar}'s bar is unfinished)", 'provisional': True}
                        if bar else row)
            for o in corders[:8]:
                why, drivers, own = lead_row(o, True)
                out.append(mark({'venue': 'alpaca', 'action': _order_words(o), 'symbol': o['symbol'],
                                 'why': why or 'rebalance to the sleeves’ dollar targets',
                                 'when': f'{cwhen} crypto session', 'at': c_at, **({'drivers': drivers} if drivers else {}),
                                 **({'plan_why': own} if own else {})}))
            if len(corders) > 8:
                out.append(mark({'venue': 'alpaca', 'action': f'{len(corders) - 8} more orders', 'symbol': 'crypto basket',
                                 'why': 'small rebalances of the crypto trend basket', 'when': f'{cwhen} crypto session', 'at': c_at}))
            # a buy the guard holds (stale Alpaca mark, no fresh Coinbase mid, or a disagreement) is its own 'held
            # unless fresh' row, never a planned order and never dropped
            for sym, h in list((crypto.get('held_buys') or {}).items())[:8]:
                if isinstance(h, dict):
                    usd = h.get('buy_usd')
                    size = f' of ${float(usd):,.0f}' if isinstance(usd, (int, float)) else ''
                    out.append(mark({'venue': 'alpaca', 'action': 'held unless fresh', 'symbol': sym,
                                     'why': f"buy{size} {h.get('status') or 'held unless fresh'}: "
                                            f"{h.get('detail') or h.get('reason') or 'price check'}",
                                     'when': f'{cwhen} crypto session', 'at': c_at}))
            if not corders:
                held = sorted(s for s, p in positions.items() if p.get('asset_class') == 'crypto')
                # after a skipped or unexplained sleeve the mark names the planned targets (a kill or a skip is not
                # provisional)
                out.append(mark({'venue': 'alpaca', 'action': 'hold', 'symbol': ', '.join(held[:6]) + (' …' if len(held) > 6 else '') or 'crypto sleeves',
                                 'why': held_why(True, 'the crypto sleeves are on target', [r for r in pending if r['crypto']]),
                                 'when': f'{cwhen} crypto session', 'at': c_at},
                                f'the planned crypto targets are {PROVISIONAL}' if any(g['crypto'] for g in gaps) else PROVISIONAL))
    elif plan.get('status'):
        out.append({'venue': 'alpaca', 'action': 'no plan', 'symbol': '—', 'why': f"next-session preview: {plan.get('status')}", 'when': '—'})
    for sleeve, coins in (account.get('stops') or {}).items():
        live_coins = {s: v for s, v in (coins or {}).items() if isinstance(v, dict) and not v.get('blocked') and v.get('stop')}
        if not live_coins:
            continue
        rule = next(iter(live_coins.values())).get('rule') or 'ATR stop'
        daily = 'every minute' not in rule
        swhen = 'at the 00:10 UTC daily close check' if daily else 'any time (checked every minute)'
        s_at = _iso(next_daily_check(now)) if daily else None  # a minute stop has no one time
        # the gap is signed (``stop_gap``), so a breached stop reads 'through', and the nearest unbreached stop is named
        # on its own
        gaps = {}
        for s, v in live_coins.items():
            side = _position_side(positions, s)
            g = stop_gap((positions.get(s.replace('/', '')) or {}).get('current_price'), v['stop'], side)
            gaps[s] = (g, side)
        order = sorted(live_coins, key=lambda s: (gaps[s][0] is None, gaps[s][0] if gaps[s][0] is not None else 0, s))
        if len(live_coins) <= 3:
            for s in order:
                g, side = gaps[s]
                stop = live_coins[s]['stop']
                level = (f"buys back its share at or above {stop:,.6g}" if side == 'short' else
                         f"sells its share at or below {stop:,.6g}")
                state = ('' if g is None else f"; {_breach_text([(g, s, side)], daily)}" if g <= 0 else
                         f" (last price {_gap_text(g)} {'below' if side == 'short' else 'above'} it)")
                out.append({'venue': 'alpaca', 'action': 'stop', 'symbol': s, 'why': f"{sleeve}: {level}{state}; {rule}",
                            'when': swhen, 'at': s_at})
        else:
            breached = [(gaps[s][0], s, gaps[s][1]) for s in order if gaps[s][0] is not None and gaps[s][0] <= 0]
            safe = [s for s in order if gaps[s][0] is not None and gaps[s][0] > 0]
            parts = [f"{sleeve}: {rule}"] + ([_breach_text(breached, daily)] if breached else [])
            if safe:
                g, side = gaps[safe[0]]
                parts.append(f"nearest unbreached {safe[0]} {_gap_text(g)} {'below' if side == 'short' else 'above'} its stop")
            out.append({'venue': 'alpaca', 'action': 'stops', 'symbol': f'{len(live_coins)} coins', 'why': '; '.join(parts),
                        'when': swhen, 'at': s_at})
    if book.get('killed'):
        out.append({'venue': 'alpaca', 'action': 'stopped', 'symbol': 'AI ideas sleeve', 'why': 'the −15% kill rule fired; no new AI ideas open',
                    'when': '—'})
    for i in (book.get('ideas') or {}).values():
        if not isinstance(i, dict):
            continue
        status = i.get('status', 'open')
        if status in ('pending', 'exiting') and any(r['symbol'] == i.get('symbol') and r['venue'] == 'alpaca' for r in out):
            continue  # its order is already listed, labelled with the idea (``_ai_why``)
        action ={'pending': f"enter {i.get('side')}", 'open': f"hold {i.get('side')}", 'exiting': 'exit'}.get(status, status)
        levels = f"stop {i.get('stop_pct')}%" + (f", target {i['target_pct']}%" if i.get('target_pct') else '') + f", {i.get('horizon_days')}d horizon"
        out.append({'venue': 'alpaca', 'action': action, 'symbol': i.get('symbol'),
                    'why': f"AI idea (unproven, 5% paper sleeve; {levels}): {clip_words(i.get('thesis'))}",
                    'when': 'stop/target checked about every 5 min in market hours' if status == 'open' else 'next session or reconcile'})
    booked = {i.get('symbol') for i in (book.get('ideas') or {}).values() if isinstance(i, dict)}
    for s, i in ai_symbols.items():
        if s not in booked and not book.get('killed') and not any(r['symbol'] == s for r in out):
            out.append({'venue': 'alpaca', 'action': f"enter {i.get('side')}", 'symbol': s,
                        'why': f"new AI idea (unproven, 5% paper sleeve; stop {i.get('stop_pct')}%): {clip_words(i.get('thesis'))}",
                        'when': 'booked at the next open session'})
    if os.environ.get('KALSHI_DEMO_TRADING', '1') == '1':
        try:
            from lab.predmarkets import paper_book
            from lab.scanners.engine import gates, latched_stops
            statuses = gates(scorecards or {}, latched_stops())  # a latched early stop reads as failing here too
            for s in paper_book.SCANNERS:
                if not paper_book.allowed({'scanner': s, 'market': ''}, statuses):
                    continue
                label, what = SCANNER_TEXT.get(s, (s, ''))
                card = (scorecards or {}).get(s) or {}
                record = f"; record {card.get('events', 0)} settled events, {card.get('status', 'no record')}" if card else ''
                out.append({'venue': 'kalshi_demo', 'action': 'trade signals', 'symbol': label, 'why': f"{what}{record}",
                            'when': 'every 5 min'})
        except Exception:
            pass
    resting = len((kalshi or {}).get('resting_orders') or []) if isinstance(kalshi, dict) else 0
    if resting:
        out.append({'venue': 'kalshi_demo', 'action': 'resting', 'symbol': f'{resting} orders',
                    'why': 'limit orders at the signal price; cancelled after 10 min unfilled', 'when': 'next few minutes'})
    hedge = hedge if isinstance(hedge, dict) else {}
    if os.environ.get('KALSHI_HEDGE', '1') == '1' and hedge.get('status') not in (None, 'off', 'not_configured'):
        exposure = {k: v for k, v in (hedge.get('exposure') or {}).items() if isinstance(v, (int, float)) and abs(v) > 1e-9}
        mirror = {k: v for k, v in (hedge.get('mirror') or {}).items() if isinstance(v, (int, float)) and abs(v) > 1e-9}
        # the mirror's per-coin sizes are targets, not holdings: count the targets, name what the demo account holds
        parts = ([f"offsets the Kalshi crypto bets' {', '.join(f'{v:+.4g} {k}' for k, v in exposure.items())}"] if exposure else []) + \
                ([f"mirrors the crypto trend sleeves: targets {len(mirror)} {'coin' if len(mirror) == 1 else 'coins'}; "
                  f"{perps_holdings(hedge)}"] if mirror else [])
        from lab.trading import perps
        tag = hedge.get('venue') or perps.label()
        kalshi = tag == 'kalshi_demo_perps'
        switch = next((v['switch'] for v in perps.VENUES.values() if v['venue'] == tag), 'the perps kill switch')
        plan_only = f' (plan only: {switch} is off)' if not kalshi and hedge.get('mode') == 'dry-run' else ''
        if hedge.get('state') == 'unknown':  # the latest hedge run failed: no exposure or mirror from its last good run
            failed = _et(hedge.get('failed_at'), now) if hedge.get('failed_at') else None
            why = 'hedge state unknown: the hedge job failed' + (f' at {failed}' if failed else '')
        else:
            why = '; '.join(parts) or f"status {hedge.get('status')}: nothing to hedge"
        out.append({'venue': 'kalshi_perps' if kalshi else tag, 'action': 'hedge',
                    'symbol': 'Kalshi demo perps' if kalshi else f'{perps.display(tag)} perps',
                    'why': why + ' (a risk overlay, not a strategy)' + plan_only, 'when': 'every minute',
                    **({'state': 'unknown', 'failed_at': hedge.get('failed_at')} if hedge.get('state') == 'unknown' else {})})
    for row in out:  # critic round 3, rank 31: every row serves its ISO time, null for what runs continuously
        row.setdefault('at', None)
    return out


def next_daily_check(now: datetime) -> datetime:
    """The next 00:10 UTC daily-close check after ``now``."""
    t = now.astimezone(timezone.utc).replace(hour=0, minute=10, second=0, microsecond=0)
    return t if t > now else t + timedelta(days=1)


def perps_holdings(hedge: dict) -> str:
    """What the demo perps account holds (``hedge.account.positions``), never the mirror's targets."""
    acct = hedge.get('account') if isinstance(hedge, dict) else None
    rows = acct.get('positions') if isinstance(acct, dict) and not acct.get('error') else None
    if not isinstance(rows, list):
        return 'holdings not served (demo)'
    coins = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        coin = r.get('coin') or re.split(r'[-/]', str(r.get('symbol') or ''))[0]
        if coin and coin not in coins:
            coins.append(str(coin))
    if not coins:
        return 'holds nothing yet (demo)'
    return f"holds {', '.join(coins[:6])}" + (' …' if len(coins) > 6 else '') + ' (demo)'


# ------------------------------------------------------------------ news, catalysts, prose

# The news is ranked by what the book holds: a static theme map (oil, crude, Iran, OPEC -> DBC, USO; Treasuries and
# yields -> TLT, IEF, LQD; crypto words -> every crypto position), weighted by the |usd| held. Without the account (the
# scheduler's ``alert_worthy``) none of this applies.
CRYPTO_BOOK = 'the crypto sleeves'  # a theme that moves every crypto position
# A theme word must be the market's, not a homonym: no olive, palm, cooking or motor oil, no oil painting; rates words
# need bond context (Treasuries, an auction of one, a note's yield, bonds that lead the headline), never a bare
# 'auction', 'N-year' or 'yield', a crop's or stablecoin's yields, or 'Yields Higher' without bond context.
_NOT_OIL = ''.join(rf'(?<!{w}[ -])' for w in ('olive', 'palm', 'snake', 'essential', 'cooking', 'vegetable', 'coconut',
                                                'soybean', 'soy', 'canola', 'fish', 'motor'))
# Diesel, jet and fuel oil, fuel prices/costs/demand/supply and refiners are the oil market's too; a fuel cell or 'fuels
# a rally' is not.
_FUEL = r'(jet|fuel|bunker|heating) fuel|fuel oil|fuel (prices?|costs?|demand|suppl(y|ies)|shortages?|stocks?|inventor(y|ies)|' \
        r'exports?|imports?|markets?|crisis)'
OIL_WORDS = re.compile(rf'\b({_NOT_OIL}oil(?![ -]paint)|crude|brent|wti|opec\+?|iran|iranian|hormuz|gasoline|petroleum|diesel'
                       rf'|{_FUEL}|refin(ery|eries|ers?|ing))\b', re.I)
# An evergreen or listicle headline ('If You Invested $1000 In ...') is not news: it scores 0 and enters ``top_news``
# only when nothing else is available.
EVERGREEN = re.compile(r"if you (had )?invested|\$[\d,]+ invested in|years? ago|would have (made|been worth|turned|grown)|"
                       r"would be worth|here['’]?s how much|how much .{0,40}would be worth|what \$[\d,]+ .{0,30}(is|would be) worth",
                       re.I)
DUST_USD = 1.0  # a holding below this |usd| (SHIB at $0) is dust: no exposure, never an ``exposure_symbols`` entry
_YIELD_MOVES = ('rise|rises|rose|climb|climbs|climbed|jump|jumps|jumped|surge|surges|surged|spike|spikes|spiked|fall|falls|'
                'fell|drop|drops|dropped|slide|slides|slid|tumble|tumbles|tumbled|hit|hits|soar|soars|soared|sink|sinks|sank')
_BOND_MOVES = _YIELD_MOVES + '|rally|rallies|rallied|gain|gains|gained|rebound|rebounds|rebounded|sell-?off|rout'
_NOT_YIELD = ''.join(rf'(?<!{w}[ -])' for w in ('dividend', 'crop', 'corn', 'soy', 'soybean', 'wheat', 'grain', 'stablecoin',
                                                  'staking'))
_BONDS_LEAD = r'(?:^|(?<=[,;:] )|(?<=\band )|(?<=\bas )|(?<=\bwhile ))'  # 'Bonds' leads the headline or a clause
RATES_WORDS = re.compile(
    r'\b(treasuries|t-?bills?|t-?notes?'
    r'|treasury (yields?|notes?|bonds?|bills?|auctions?|market|markets|curve|prices?|rally|sell-?off|futures|refunding'
    r'|supply)'
    r'|(government|sovereign) bonds?|bond (yields?|market|markets|auctions?|sell-?off|rout|rally|spreads?)'
    r'|(corporate|investment[ -]grade|junk|high[ -]yield) bonds?'
    rf'|{_BONDS_LEAD}bonds ({_BOND_MOVES})'
    r'|(\d{1,2}-(year|yr)|10y|30y) (treasur(y|ies)|notes?|bonds?|yields?|auctions?|bills?|tips)'
    rf'|{_NOT_YIELD}yields? ({_YIELD_MOVES}))\b', re.I)
NEWS_THEMES = (
    ('oil', OIL_WORDS, ('DBC', 'USO')),
    ('rates', RATES_WORDS, ('TLT', 'IEF', 'LQD')),
    ('crypto', re.compile(r'\b(bitcoin|btc|crypto(currenc(y|ies)|s)?|xrp|dogecoin|ether|ethereum|solana|altcoins?|memecoins?)\b',
                          re.I), CRYPTO_BOOK))
# A market-wide or macro story shows the held index ETFs as its exposure, though it scores as before.
US_STOCKS = re.compile(r"\b(wall street|stock market|u\.?s\.? stocks|stocks? (rise|rises|rose|fall|falls|fell|slip|slips|slid|"
                       r"drop|drops|dropped|rally|rallies|rallied|tumble|tumbles|tumbled|surge|surges|surged|sink|sinks|sank|"
                       r"climb|climbs|climbed|gain|gains|gained|retreat|retreats)|s&p( 500)?|nasdaq|dow( jones)?|equities)\b", re.I)
WORLD_STOCKS = re.compile(r"\b(europe(an)?|eurozone|euro area|ecb|lagarde|stoxx|dax|ftse|cac|japan(ese)?|nikkei|boj|"
                          r"bank of japan|yen|china|chinese|beijing|hang seng|emerging markets?|global stocks|world stocks|"
                          r"germany|german|france|french|britain|british|u\.?k\.?)\b", re.I)
BROAD_THEMES = (
    ('US stocks', US_STOCKS, ('SPY', 'VTI', 'VOO', 'QQQ', 'IWM', 'DIA', 'RSP')),
    ('world stocks', WORLD_STOCKS, ('EFA', 'VEA', 'IEFA', 'EEM', 'VWO', 'IEMG', 'VGK', 'EWJ', 'FXI', 'ACWX')),
)
BROAD_HITS = ('SPY', 'VTI', 'VOO', 'QQQ', 'IWM', 'DIA', 'RSP', 'EFA', 'VEA', 'IEFA', 'EEM', 'VWO', 'IEMG')  # what a macro story moves
THEME_POINTS = 4  # a theme that moves what we hold scores as a macro story does
HELD_POINTS = 3  # we hold what the story moves
EXPOSURE_TIERS = ((0.20, 3), (0.10, 2), (0.05, 1))  # its share of the book's gross |usd| adds these points
CLUSTER_JACCARD = 0.6  # headlines whose word sets overlap this much are one story


def _position_usd(p: dict) -> float:
    """A position's |usd|: its market value, else |qty| × its price; 0.0 when neither is served."""
    mv = _num(p.get('market_value'))
    if mv is not None:
        return abs(mv)
    q, px = _num(p.get('qty')), _num(p.get('current_price'))
    return abs(q * px) if q and px else 0.0


def account_read(account) -> dict | None:
    """The account when it serves a non-failed ``positions`` read; None: exposure unknown, never 0."""
    if not isinstance(account, dict) or account.get('error') or not isinstance(account.get('positions'), list):
        return None
    block = account.get('account')
    return None if isinstance(block, dict) and (block.get('status') == 'failed' or block.get('error')) else account


def news_exposure(headline: str, hit: list[str], account: dict | None, broad: bool = False) -> dict:
    """What a story moves in the book: ``{themes, symbols, coins, names, usd, share}``: the ``NEWS_THEMES`` its headline
    names that move a held position; those positions plus ``hit`` (held names it is about), sorted, without '/'; crypto
    and other counts; their summed |usd|; ``share`` of the book's gross |usd| (0.0 without positions). With ``broad`` a
    market-wide (``BROAD_THEMES``) or macro (``MACRO``) story also moves the held index ETFs (``BROAD_HITS``)."""
    # dust (|usd| below ``DUST_USD``) is not exposure: not a symbol a story moves, not in the gross
    positions = {k: p for k, p in positions_by_symbol(account or {}).items() if _position_usd(p) >= DUST_USD}
    gross = sum(_position_usd(p) for p in positions.values())
    crypto = {k for k, p in positions.items() if p.get('asset_class') == 'crypto'}
    themes, exposed = [], {h for h in hit if h in positions}
    for name, rx, targets in NEWS_THEMES:
        if not rx.search(headline or ''):
            continue
        syms = crypto if targets == CRYPTO_BOOK else {s for s in targets if s in positions}
        if syms:
            themes.append(name)
            exposed |= syms
    if broad:
        for name, rx, targets in BROAD_THEMES:
            if rx.search(headline or ''):
                exposed |= {s for s in targets if s in positions}
        if MACRO.search(headline or ''):
            exposed |= {s for s in BROAD_HITS if s in positions}
    usd = sum(_position_usd(positions[s]) for s in exposed)
    return {'themes': themes, 'symbols': sorted(exposed), 'coins': len(exposed & crypto), 'names': sorted(exposed - crypto),
            'usd': usd, 'share': usd / gross if gross else 0.0}


def _exposure_text(exp: dict, hit: list[str]) -> str:
    """'oil: moves DBC $9.9k', 'crypto: moves the crypto sleeves (22 coins) $11.5k', 'we hold BMY $2.0k'."""
    money = f" {_usd_text(exp['usd'])}" if exp['usd'] else ''
    if not exp['themes']:
        return f"we hold {', '.join(hit)}{money}"
    coins = exp['coins'] and (f"{CRYPTO_BOOK} ({exp['coins']} {'coin' if exp['coins'] == 1 else 'coins'})" if 'crypto' in exp['themes']
                              else ', '.join(s for s in exp['symbols'] if s not in exp['names']))
    return f"{'/'.join(exp['themes'])}: moves {', '.join(([coins] if coins else []) + exp['names'])}{money}"


def _story_names(n: dict) -> list[str]:
    """Tagged symbols a single-company story is about (``lab.desk.intel.about_names``), without '/'."""
    headline = n.get('headline') or ''
    symbols = [s.replace('/', '') for s in n.get('symbols') or [] if isinstance(s, str)]
    if not intel_mod.about_names(headline, symbols, set(symbols)):
        return []
    # a big name the headline does not name is not what it is about, once it names one
    return [s.replace('/', '') for s in intel_mod.story_tags(headline, symbols)]


def story_fresh(n: dict, now: datetime | None) -> bool:
    """Whether a story may carry a 'today' move (since ``last_closed_session``; 24 h if crypto-only)."""
    published = _when(n.get('published_at') if 'published_at' in n else n.get('at'))
    if published is None or now is None:
        return True
    symbols = [s for s in n.get('symbols') or [] if isinstance(s, str)]
    if symbols and all(_calendar(s) == 'utc' or s.upper().endswith('USD') and len(s) > 4 for s in symbols):
        return now - published < timedelta(days=1)
    day = date.fromisoformat(last_closed_session(now))
    return published >= datetime(day.year, day.month, day.day, tzinfo=NY)


def move_when(symbol: str, now: datetime | None) -> str:
    """When a served move happened: 'today', 'pre-market', or its session ('on Fri Oct 23'); crypto: last 24 hours."""
    if now is None:
        return 'today'
    if _calendar(symbol) == 'utc' or symbol.upper().endswith('USD') and len(symbol) > 4:
        return 'over 24h'
    phase, day = intel_mod.session_phase(now)
    if day == now.astimezone(NY).date():
        return 'pre-market' if phase == 'pre' else 'today'
    return f"on {day:%a %b} {day.day}"


def news_score(n: dict, held: set[str], moves: dict[str, float], account: dict | None = None,
               now: datetime | None = None) -> tuple[int, list[str]]:
    """Deterministic importance: story type (``lab.desk.intel.classify``; routine notes 0), held names (+3), big names (+1),
    macro keywords (+4), tier-1 source (+1), the tagged symbol's move today (+1 at 2%, +2 at 4%, +3 at 8%; +1 for a big
    name moving 3%+); listicles and explainers -4. ``top_news`` keeps >= 4. An ``EVERGREEN`` headline scores 0; move
    points apply only to a ``story_fresh`` story.

    With the ``account`` the held-name points become exposure points (``news_exposure``): ``HELD_POINTS`` plus
    ``EXPOSURE_TIERS`` by share of gross |usd|, and ``THEME_POINTS`` for a theme moving a holding."""
    headline = n.get('headline') or ''
    if EVERGREEN.search(headline):  # #853: a listicle's theme word moves nothing; it is not news
        return 0, ['evergreen']
    category, level = intel_mod.classify(headline)
    if ANALYST.search(headline):  # "Upgrades X to Buy" is not M&A; "Maintains Buy, raises target" is routine
        category, level = ('analyst', 2) if re.search(r'upgrade|downgrade', headline, re.I) else ('analyst note', 0)
    score, why = 0, []
    if category and level:
        score += level
        why.append(category)
    # a story about a company, not a macro wire tagged SPY: ETF tags on macro wires and roundups are dropped
    symbols = _story_names(n)
    hit = sorted(set(symbols) & held)
    if account is not None:
        exp = news_exposure(headline, hit, account)
        if exp['symbols']:
            score += HELD_POINTS + next((pts for floor, pts in EXPOSURE_TIERS if exp['share'] >= floor), 0)
            score += THEME_POINTS if exp['themes'] else 0
            why.append(_exposure_text(exp, hit))
    elif hit:
        score += 3
        why.append(f"we hold {', '.join(hit)}")
    big = [s for s in symbols if s in intel_mod.BIG_NAMES or any(s in g for g in intel_mod.OVERVIEW.values())]
    if big:
        score += 1
        why.append('big name')
    m = MACRO.search(headline)
    if m:
        score += 4
        why.append(f"macro: {m.group(0).lower()}")
    if FLUFF.search(headline):
        score -= 4
    if TIER1.search(n.get('source') or ''):
        score += 1
        why.append(f"source: {n.get('source')}")
    move = max((moves[s] for s in symbols if s in moves), key=abs, default=None) if story_fresh(n, now) else None
    if move is not None and abs(move) >= 2:
        sym = next(s for s in symbols if moves.get(s) == move)
        score += (3 if abs(move) >= 8 else 2 if abs(move) >= 4 else 1) + (1 if sym in big and abs(move) >= 3 else 0)
        why.append(f"{sym} {fmt_pct(move)} {move_when(sym, now)}")
    return score, why


def _words(headline: str) -> set[str]:
    """A headline's word set for clustering: lower-case letters and digits, apostrophes dropped."""
    return set(re.findall(r'[a-z0-9]+', re.sub(r"['’]", '', (headline or '').lower())))


def jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def headline_companies(headline: str) -> frozenset:
    """The big names a headline's own words name (``lab.desk.intel.names_symbol``), whatever the tags."""
    return frozenset(s for s in intel_mod.BIG_NAME_WORDS if intel_mod.names_symbol(headline, s))


def same_story(words: set, names: set, other_words: set, other_names: set, named: frozenset = frozenset(),
               other_named: frozenset = frozenset()) -> bool:
    """Two headlines are one story when their word sets overlap ``CLUSTER_JACCARD`` or more and they are about the same
    company. When both sides' companies are known (``named``: ``headline_companies``: each names big names and its tags
    are among them) those decide; otherwise the tags (``names``: ``_story_names``) decide, and two macro wires tagged
    with none match. An empty tag set is unknown, not 'about none'."""
    if jaccard(words, other_words) < CLUSTER_JACCARD:
        return False
    if names & other_names:  # the same tagged company
        return True
    if named and other_named and set(names) <= set(named) and set(other_names) <= set(other_named):
        return set(named) == set(other_named)  # both headlines' companies are known
    return not (names or other_names)  # both macro wires, tagged with no company


def news_moves(intel: dict) -> dict[str, float]:
    """Today's move (percent) per symbol that ``news_score`` reads: the overview's fresh pairs (a stale pair is no move,
    #500), then the screeners' and standouts' ``change_pct``."""
    k = _units(intel)
    moves = {}
    for g in (intel.get('overview') or {}).get('groups') or []:
        for r in g.get('rows') or []:
            move = intel_mod.fresh_change(r)
            if isinstance(move, (int, float)):
                moves[str(r['symbol']).replace('/', '')] = move * k
    for key in ('gainers', 'losers', 'actives', 'standouts'):
        for r in intel.get(key) or []:
            if isinstance(r, dict) and isinstance(r.get('change_pct'), (int, float)):
                moves[r['symbol']] = r['change_pct'] * k
    return moves


def rank_news(intel: dict | None, held: set[str]) -> list[dict]:
    """``intel.news`` (/api/desk and the ``intel_news`` list) ordered by ``news_score``, the desk's one news rule
    (#2030): best score first, newest first within a score. Each row is a copy serving its ``score`` and ``why``."""
    intel = intel if isinstance(intel, dict) else {}
    now, moves = _when(intel.get('at')), news_moves(intel)
    rows = []
    for n in intel.get('news') or []:
        if isinstance(n, dict) and n.get('headline'):
            s, why = news_score(n, held, moves, None, now)
            rows.append({**n, 'score': s, 'why': ', '.join(why)})
    rows.sort(key=lambda n: str(n.get('at') or ''), reverse=True)
    return sorted(rows, key=lambda n: -n['score'])


def top_news(intel: dict, held: set[str], cap: int = 6, floor: int = 4, account: dict | None = None,
             now: datetime | None = None) -> list[dict]:
    """``today.top_news``: the intel stories and standouts' headlines scored by ``news_score``, at ``floor`` or more,
    best first (score, exposure, newest), at most ``cap``.

    With the ``account`` stories are scored by the holdings they move and serve ``exposure_usd`` (rounded; null without
    the account) and ``exposure_symbols``. Near-duplicates (``same_story``) are one story, served with ``cluster_n``.
    ``published_at`` is the story's own time (null when unknown), apart from ``snapshot_at``; ``at`` is unchanged. A
    standout whose headline does not name its symbol (``lab.desk.intel.names_symbol``) is dropped, and ``symbols`` follow
    ``lab.desk.intel.story_tags``. An ``EVERGREEN`` headline scores 0 and is served only when nothing else is; a stale story
    (``story_fresh`` against ``now``, default the snapshot time) carries no 'today' move; ``DUST_USD`` holdings are
    never exposure."""
    intel = intel or {}
    now = now or _when(intel.get('at'))
    moves = news_moves(intel)
    seen, rows = set(), []
    standouts = [{'headline': r.get('headline'), 'url': r.get('headline_url'), 'symbols': [r.get('symbol')],
                  'source': (r.get('story') or {}).get('source') if isinstance(r.get('story'), dict) else None,
                  'at': intel.get('at'), 'published_at': (r.get('story') or {}).get('at') if isinstance(r.get('story'), dict) else None}
                 for r in intel.get('standouts') or [] if isinstance(r, dict) and r.get('headline')
                 and intel_mod.names_symbol(r['headline'], str(r.get('symbol') or ''))]
    for n in (intel.get('news') or []) + standouts:  # big names moving unusually, with their latest story
        if not isinstance(n, dict) or not n.get('headline'):
            continue
        key = re.sub(r'\W+', ' ', n['headline'].lower()).strip()[:80]
        if key in seen:
            continue
        seen.add(key)
        s, why = news_score(n, held, moves, account, now)
        published = n['published_at'] if 'published_at' in n else n.get('at')
        names = _story_names(n)
        exp = news_exposure(n['headline'], sorted(set(names) & held), account, broad=True) if account is not None else None
        tags = n.get('symbols') or []
        named = intel_mod.story_tags(n['headline'], tags)  # the Micron story is served as MU's, from intel.news too
        rows.append((s, exp['usd'] if exp else 0.0, str(_when(published) or ''), {
            'headline': n['headline'], 'url': n.get('url'), 'source': n.get('source'), 'importance': s,
            'why': ', '.join(why), 'symbols': named if len(named) < len(tags) else tags, 'at': n.get('at'),
            'published_at': _iso(_when(published)) if _when(published) else None, 'snapshot_at': intel.get('at'),
            'exposure_usd': int(half_up(exp['usd'], 0)) if exp else None,
            'exposure_symbols': exp['symbols'] if exp else [], 'cluster_n': 1}, set(names)))
    rows.sort(key=lambda x: x[:3], reverse=True)
    stories: list[tuple[int, set, dict, set, frozenset]] = []
    for s, _, _, row, names in rows:  # best first: a near-duplicate joins the better-ranked story it repeats
        words, named = _words(row['headline']), headline_companies(row['headline'])
        twin = next((x for x in stories if same_story(words, names, x[1], x[3], named, x[4])), None)
        if twin:
            twin[2]['cluster_n'] += 1
        else:
            stories.append((s, words, row, names, named))
    kept = [row for s, _, row, _, _ in stories if s >= floor]
    if any(row['why'] != 'evergreen' for row in kept):  # #853: a listicle is served only when nothing else is
        kept = [row for row in kept if row['why'] != 'evergreen']
    return kept[:cap]


IMPORTANCE_WORDS = {'high': 3, 'medium': 2, 'low': 1}


def calendar_importance(c: dict) -> int | None:
    """A calendar row's own ``importance`` on the 1-3 scale (1-3 or 'high'/'medium'/'low'), else None."""
    imp = c.get('importance')
    if isinstance(imp, str):
        imp = IMPORTANCE_WORDS.get(imp.strip().lower())
    return imp if isinstance(imp, int) and not isinstance(imp, bool) and 1 <= imp <= 3 else None


# Which holdings a release moves, a static class map: inflation -> duration and rate-sensitive equity, labour data ->
# small caps and the index, the Fed -> every held ETF, oil -> the commodity basket.
INFLATION_HITS = ('TLT', 'IEF', 'LQD', 'VNQ', 'SPY')
LABOR_HITS = ('IWM', 'SPY')
SLEEVE_ETFS = 'sleeve ETFs'  # every ETF a rule sleeve holds
OIL_HITS = ('DBC',)
CATALYST_HITS = {'CPI': INFLATION_HITS, 'PPI': INFLATION_HITS, 'Core PCE': INFLATION_HITS,
                 'Jobless claims': LABOR_HITS, 'Nonfarm payrolls': LABOR_HITS, 'Unemployment rate': LABOR_HITS,
                 'Fed decision': SLEEVE_ETFS, 'FOMC minutes': SLEEVE_ETFS}
OIL_EVENT = re.compile(r'\b(oil|crude|WTI|EIA)\b', re.I)
NEAR_SESSION_HOURS = 4  # a bot session this soon after a release trades on what the release moved


def catalyst_symbols(label: str | None, account: dict | None) -> tuple[str, ...]:
    """Symbols a release class moves (``CATALYST_HITS``, oil: ``OIL_HITS``); the Fed: ETFs the rule sleeves hold now."""
    hits = CATALYST_HITS.get(label or '') or (OIL_HITS if OIL_EVENT.search(label or '') else ())
    if hits != SLEEVE_ETFS:
        return tuple(hits)
    sleeves = (account or {}).get('sleeves') if isinstance(account, dict) else None
    out = set()
    for name, sl in (sleeves if isinstance(sleeves, dict) else {}).items():
        if name != AI_SLEEVE and isinstance(sl, dict) and isinstance(sl.get('shares'), dict):
            out.update(k for k, v in sl['shares'].items() if isinstance(k, str) and '/' not in k and _num(v))
    return tuple(sorted(out))


def catalyst_hits(label: str | None, account: dict | None) -> list[dict]:
    """``catalysts[*].hits``: ``{symbol, sleeve, usd}`` per held symbol the release moves (``catalyst_symbols``), one
    row per holding sleeve (its shares × price, a short negative), or one with ``sleeve`` null and the position's value
    when no sleeve covers it. Largest first; empty when none is held."""
    positions = positions_by_symbol(account or {})
    sleeves = (account or {}).get('sleeves') if isinstance(account, dict) else None
    sleeves = sleeves if isinstance(sleeves, dict) else {}
    out = []
    for sym in catalyst_symbols(label, account):
        p = positions.get(sym)
        if not p or p.get('asset_class') == 'crypto':
            continue
        qty, value = _num(p.get('qty')), _num(p.get('market_value'))
        price = _num(p.get('current_price')) or (abs(value / qty) if value is not None and qty else None)
        owners = [(name, _num((sl.get('shares') or {}).get(sym))) for name, sl in sorted(sleeves.items())
                  if isinstance(sl, dict) and isinstance(sl.get('shares'), dict) and _num(sl['shares'].get(sym))]
        if owners and price:
            out += [{'symbol': sym, 'sleeve': name, 'usd': half_up(shares * price, 0)} for name, shares in owners]
        else:
            side = -1 if p.get('side') == 'short' or (qty or 0) < 0 else 1
            usd = half_up(side * abs(value), 0) if value is not None else (half_up(qty * price, 0) if qty and price else None)
            out.append({'symbol': sym, 'sleeve': None, 'usd': usd})
    for h in out:
        h['usd'] = int(h['usd']) if isinstance(h['usd'], float) else h['usd']
    return sorted(out, key=lambda h: (-abs(h['usd'] or 0), h['symbol'], h['sleeve'] or ''))


def _usd_text(v: float) -> str:
    """'$9.0k' from 1,000, else '$795'."""
    a = abs(v)
    return f"${half_up(a / 1000, 1):,.1f}k" if a >= 1000 else f'${half_up(a, 0):,.0f}'


def _explain_close(plan: dict, sym: str, crypto: bool) -> float | None:
    """A sleeve's explain close of ``sym`` in the preview, only when positive."""
    holder = plan.get('crypto') if crypto else plan
    sleeves = holder.get('sleeves') if isinstance(holder, dict) else None
    for sl in (sleeves.values() if isinstance(sleeves, dict) else ()):
        ex = (sl.get('explain') or {}).get(sym) if isinstance(sl, dict) and isinstance(sl.get('explain'), dict) else None
        v = _num(ex.get('close')) if isinstance(ex, dict) else None
        if v is not None and v > 0:
            return v
    return None


def _price(plan: dict, account: dict, sym: str, crypto: bool) -> float | None:
    """A price for a dollar estimate: a sleeve's explain close, else the position's price; only when positive."""
    return _explain_close(plan, sym, crypto) or _mark(account, sym)


def pending_usd(plan: dict, account: dict | None, r: dict) -> float:
    """A ``plan_pending`` row's unsigned dollars (shares × preview price, or ``notional``); 0.0 if unserved."""
    crypto = plan.get('crypto') if isinstance(plan.get('crypto'), dict) else {}
    holder = crypto if r['crypto'] else plan
    sleeves = holder.get('sleeves') if isinstance(holder.get('sleeves'), dict) else {}
    sl = sleeves.get(r['sleeve']) if isinstance(sleeves.get(r['sleeve']), dict) else {}
    targets = sl.get('notional' if r['crypto'] else 'shares')
    size = _num(targets.get(r['symbol'])) if isinstance(targets, dict) else None
    px = 1.0 if r['crypto'] else _price(plan, account if isinstance(account, dict) else {}, r['symbol'], False)
    return abs(size * px) if size and px else 0.0


def bot_sessions(plan: dict | None, account: dict | None, now: datetime) -> list[dict]:
    """The bot sessions that will trade, with their dollars: the next US open and crypto session with their planned
    orders ('planned': qty × preview price, or notional), and each ``plan_pending`` rebalance at its session's time with
    the target it releases ('estimated': held target × price; an entry's is unknown and left out). Each: session,
    sleeve, at (aware), when, usd, basis, what."""
    if not (isinstance(plan, dict) and plan.get('status') == 'preview'):
        return []
    account = account if isinstance(account, dict) else {}
    crypto = plan.get('crypto') if isinstance(plan.get('crypto'), dict) else {}
    out = []
    for name, orders, at, is_crypto in (('US session', plan.get('orders'), plan.get('session_at'), False),
                                        ('crypto session', crypto.get('orders'), crypto.get('session_at'), True)):
        t = _when(at)
        orders = [o for o in (orders if isinstance(orders, list) else []) if isinstance(o, dict) and o.get('symbol')]
        if not (t and orders):
            continue
        usd = 0.0
        for o in orders:
            q, n = _num(o.get('qty')), _num(o.get('notional'))
            px = _price(plan, account, o['symbol'], is_crypto) if q else None
            usd += abs(n) if n else abs(q * px) if q and px else 0.0
        words = [f"{_order_words(o)} {o['symbol']}" for o in orders]
        out.append({'session': name, 'sleeve': None, 'at': t, 'when': session_when(t, now, is_crypto), 'usd': half_up(usd, 0),
                    'basis': 'planned', 'what': ', '.join(words) if len(words) <= 3 else _counted(orders)})
    times = {False: _when(plan.get('session_at')), True: _when(crypto.get('session_at'))}
    groups: dict[tuple, dict] = {}
    for r in plan_pending(plan):
        tod = times[r['crypto']]
        try:
            d = date.fromisoformat(str(r['next_rebalance'])[:10])
        except ValueError:
            continue
        if tod is None or r['pending'] != 'exit':
            continue
        zone = timezone.utc if r['crypto'] else NY
        local = tod.astimezone(zone)
        t = datetime(d.year, d.month, d.day, local.hour, local.minute, tzinfo=zone).astimezone(timezone.utc)
        # the rebalance date is an estimate: '~Oct 14 10:00 ET' names it, never a weekday that reads as decided
        when = f"~{_day(d.isoformat())} {t.astimezone(zone):%H:%M} {'UTC' if r['crypto'] else 'ET'}"
        g = groups.setdefault((r['sleeve'], t), {'session': f"{r['sleeve']} rebalance", 'sleeve': r['sleeve'], 'at': t,
                                                 'when': when, 'usd': 0.0, 'basis': 'estimated', 'names': []})
        g['names'].append(_short_name(r['symbol']))
        g['usd'] += pending_usd(plan, account, r)
    for g in groups.values():
        names = g.pop('names')
        g['what'] = f"{', '.join(names[:3])}{' +' + str(len(names) - 3) if len(names) > 3 else ''} {'exit' if len(names) == 1 else 'exits'}"
        g['usd'] = half_up(g['usd'], 0)
        out.append(g)
    for x in out:
        x['usd'] = int(x['usd']) if isinstance(x['usd'], float) else x['usd']
    return sorted(out, key=lambda x: (x['at'], x['session']))


def near_sessions(t: datetime, sessions: list[dict]) -> list[dict]:
    """``catalysts[*].near_sessions``: bot sessions within ``NEAR_SESSION_HOURS`` after a release at ``t``, each
    ``{session, sleeve, at, when, after_min, usd, basis, what, text}`` ('etf-sma-trend rebalance ~Wed Oct 14 10:00 ET
    (VNQ exit ≈$9.0k)'; '≈' for an estimate)."""
    out = []
    for s in sessions:
        gap = (s['at'] - t).total_seconds()
        if 0 <= gap <= NEAR_SESSION_HOURS * 3600 and s['usd']:
            money = ('≈' if s['basis'] == 'estimated' else '') + _usd_text(s['usd'])
            out.append({**s, 'at': _iso(s['at']), 'after_min': int(gap // 60),
                        'text': f"{s['session']} {s['when']} ({s['what']} {money}{' planned' if s['basis'] == 'planned' else ''})"})
    return out


def catalysts(intel: dict, now: datetime, cap: int = 6, account: dict | None = None, plan: dict | None = None) -> list[dict]:
    """The next week's macro calendar (``intel.calendar``). ``importance``: the row's own (``calendar_importance``) else
    ``CATALYST_IMPORTANCE`` by label (1 if unknown); ``importance_source`` 'calendar' or 'default'. ``time_basis``,
    ``source`` and ``source_url`` are the row's own ('official schedule' with the agency, or 'market close' with
    'Kalshi'), null when absent. ``hits`` (``catalyst_hits``, from ``account``) and ``near_sessions`` (sessions within 4
    h after, from the preview ``plan``); empty lists without them."""
    out = []
    today = now.astimezone(NY).date()
    sessions = bot_sessions(plan, account, now)
    for c in (intel or {}).get('calendar') or []:
        if not isinstance(c, dict) or not c.get('at'):
            continue
        try:
            t = datetime.fromisoformat(str(c['at']).replace('Z', '+00:00'))
        except ValueError:
            continue
        if t < now or t.astimezone(NY).date() > today + timedelta(days=7):
            continue
        label = c.get('label') or c.get('series')
        served = calendar_importance(c)
        out.append({'time': _iso(t), 'when': _et(c['at'], now), 'event': label,
                    'importance': served if served is not None else CATALYST_IMPORTANCE.get(label, 1),
                    'importance_source': 'calendar' if served is not None else 'default',
                    'today': t.astimezone(NY).date() == today,
                    'detail': intel_mod.central_detail(c),
                    **{k: c.get(k) if isinstance(c.get(k), str) and c.get(k) else None
                       for k in ('time_basis', 'source', 'source_url')},
                    'hits': catalyst_hits(label, account), 'near_sessions': near_sessions(t, sessions)})
    return sorted(out, key=lambda c: c['time'])[:cap]


def _names(rows: list[dict], direction: str) -> list[str]:
    return [r['asset'] for r in rows if r['direction'] == direction]


def summarize(regime: dict, gauges: dict, leanings: list[dict], plan: list[dict], cats: list[dict], news: list[dict],
              intel: dict, preview: dict | None = None, now: datetime | None = None,
              account: dict | None = None) -> tuple[str, str]:
    """Deterministic headline and 3-5 sentences from the facts above (no model). The regime sentence names the counted
    components and those left out; the gauge sentence says what each gauge measures, which observation it is, whether it
    is stale and how it relates to the regime (``agreement``; a non-current one never agrees or conflicts). The plan
    sentence is ``plan_clause`` at ``now`` (default the clock) over ``plan`` (``bot_plan`` rows) and ``preview``."""
    label, s = regime.get('label'), regime.get('score')
    comps = regime.get('components') or []
    counts = lambda c: c.get('scored') and c.get('in_score', True)  # a component left out of the score has no current read
    on = [c['name'].split(' (')[0] for c in comps if counts(c) and c['read'] == 'risk-on']
    off = [c['name'].split(' (')[0] for c in comps if counts(c) and c['read'] == 'risk-off']
    left_out = [c['name'].split(' (')[0] for c in comps if c.get('scored') and c.get('in_score') is False and s is not None]
    vix = gauges.get('vix') or {}
    fg = gauges.get('fear_greed') or {}
    current = lambda g: ((g or {}).get('freshness') or {}).get('status', 'ok') == 'ok'  # no freshness block: not judged here
    # a stale move is never presented as today's; a print outside regular hours is labelled so
    move = lambda a: next(((r.get('today_pct'), r.get('today_basis')) for r in leanings if r['asset'] == a
                           and move_shown(r)), (None, None))
    (spy, spy_basis), (btc, _) = move('SPY'), move('BTC')
    tone = {'risk-on': 'Risk-on', 'risk-off': 'Risk-off', 'neutral': 'Neutral tape'}.get(label, 'Regime unknown')
    lead = (off[:2] if label == 'risk-off' else on[:2] if label == 'risk-on' else [])
    # every number below is a served value printed under the one rounding rule (``fmt_num``/``fmt_pct``)
    bits = [f"{tone}" + (f" ({s:+d})" if isinstance(s, int) else '')]
    if vix.get('level') is not None:
        bits.append(f"VIX {fmt_num(vix['level'], 1)}" + ((f" ({fmt_num(vix['change'], 1, True)})" if vix.get('change') is not None else '')
                                                          if current(vix) else ' (stale)'))
    if spy is not None:
        # an 'extended' move never reads ok, so ``move_shown`` hides it; the label stays so a rule change can never show
        # one unlabelled
        bits.append(f"S&P 500 {fmt_pct(spy)}" + (' outside regular hours' if spy_basis == 'extended' else ''))
    if btc is not None:
        bits.append(f"bitcoin {fmt_pct(btc)}")
    low = lambda x: x if x[:2].isupper() else x[0].lower() + x[1:]  # "VIX level" stays, "Credit" -> "credit"
    headline = ', '.join(bits) + (f"; led by {' and '.join(low(x) for x in lead)}" if lead else '')
    sentences = []
    cov = (regime.get('metric') or {}).get('score_coverage') or {}
    basis = (f" from {cov['have']} of {cov['need']} current components" if cov.get('need') and cov.get('have') != cov.get('need')
             else '') + (f" ({', '.join(low(x) for x in left_out)} left out as not current)" if left_out else '')
    if s is not None:
        sentences.append(f"The risk gauge reads {label} at {s:+d} on a −100 to +100 scale{basis}: " +
                         (f"risk-on from {', '.join(low(x) for x in on)}" if on else 'nothing clearly risk-on') + '; ' +
                         (f"risk-off from {', '.join(low(x) for x in off)}" if off else 'nothing clearly risk-off') + '.')
    elif (regime.get('metric') or {}).get('excluded_components'):
        sentences.append('The risk gauge has no reading: fewer than 3 of its components are current, and it is never '
                         'scored on stale data.')
    mood = []
    fresh_note = lambda g: (g.get('freshness') or {}).get('note')
    if vix.get('level') is not None:
        seen = fresh_note(vix) or ('' if vix.get('intraday') else 'as of last close')
        mood.append(f"VIX {fmt_num(vix['level'], 1)} (expected 30-day S&P 500 volatility" + (f"; {seen}" if seen else '') + ')' +
                    (f", {fmt_pct(vix['pct_1y'], 0, False, 100)} percentile of the year" if vix.get('pct_1y') is not None else '') +
                    (f", curve in {vix['curve']}" if vix.get('curve') else ''))
    if fg.get('stocks'):
        seen = fresh_note(fg['stocks'])
        mood.append(f"stock fear & greed {fg['stocks']['value']} ({str(fg['stocks']['label']).lower()}, CNN unofficial"
                    + (f", {seen}" if seen else '') + ')')
    if fg.get('crypto'):
        seen = fresh_note(fg['crypto'])
        mood.append(f"crypto fear & greed {fg['crypto']['value']} ({str(fg['crypto']['label']).lower()}"
                    + (f", {seen}" if seen else '') + ')')
    agree = regime.get('agreement') or {}
    names = {r['key']: r['name'] for r in agree.get('inputs') or []}
    sided = [k for k in ('fear_greed_stocks', 'fear_greed_crypto') if k in agree.get('agree', []) + agree.get('conflict', [])]
    if label in ('risk-on', 'risk-off') and sided:
        con = [names[k] for k in sided if k in agree.get('conflict', [])]
        pro = [names[k] for k in sided if k in agree.get('agree', [])]
        mood.append(f"against the {label} gauge, {' and '.join(con)} conflict{'s' if len(con) == 1 else ''}"
                    + (f" while {' and '.join(pro)} agree{'s' if len(pro) == 1 else ''}" if pro else '') if con else
                    f"{' and '.join(pro)} agree{'s' if len(pro) == 1 else ''} with the {label} gauge")
    if mood:
        text = '; '.join(mood)
        sentences.append(text[0].upper() + text[1:] + '.')
    if news:
        sentences.append(f"Most market-moving: {news[0]['headline'].rstrip('.')}" + (f" ({news[0]['why']})" if news[0].get('why') else '') + '.')
    up, down, flat = _names(leanings, 'up'), _names(leanings, 'down'), _names(leanings, 'flat')
    if leanings and not (up or down):
        sentences.append("On completed daily closes, the bot's trend rules have no clear side on any tracked asset.")
    elif leanings:
        sentences.append("On completed daily closes, the bot's trend rules lean " + '; '.join(x for x in (
            f"up on {', '.join(up)}" if up else '', f"down on {', '.join(down)}" if down else '', f"no clear side on {', '.join(flat)}" if flat else '') if x) + '.')
    # the next orders grouped by session, each with its own time (``plan_clause``)
    nxt = [plan_clause(plan, preview, now or datetime.now(timezone.utc), account)]
    if cats:
        c = cats[0]
        nxt.append(f"next catalyst {c['event']} {c['when']}" + (f" ({c['detail']})" if c.get('detail') else ''))
    if nxt:
        text = '; '.join(nxt)
        sentences.append(text[0].upper() + text[1:] + '.')
    return headline, ' '.join(sentences[:5])


# ------------------------------------------------------------------ the answer line (critic round 2, rank 8)

ANSWER_CLAUSES = 4
ANSWER_CHARS = 125  # "about 120": the joined line, ' · ' separators included
ANSWER_SEP = ' · '
REGIME_WORDS = {'risk-on': 'Risk-on', 'risk-off': 'Risk-off', 'neutral': 'Neutral'}


def _typeset(text: str) -> str:
    """A number's ASCII minus as the typographic one (U+2212) for the answer line: '-0.3%' -> '−0.3%'."""
    return re.sub(r'(?<![\w.])-(?=\d)', '−', text)


def _signed_int(n: int) -> str:
    return f'{n:+d}' if n else '0'


def last_session_move(leanings: list[dict], bars: dict, now: datetime, symbol: str = 'SPY') -> dict | None:
    """``symbol``'s last completed session move with its date: the leaning's ``today_pct`` when ``today_basis`` is
    'session' and ``move_shown``; else the completed bars' last two closes, only when current (``bars_through``). None
    otherwise: an old move is never shown as the latest. ``ref``: ``today_pct``, or the bars' datum in the leaning's
    metric."""
    row = next((x for x in leanings if x.get('symbol') == symbol), None)
    if row and row.get('today_basis') == 'session' and move_shown(row):
        ins = (row.get('today_metric') or {}).get('inputs') or []
        session = next((d.get('observed_session') for d in ins if d.get('id') in (f'{symbol}:daily_bar', f'{symbol}:trade')), None)
        if session:
            return {'pct': row['today_pct'], 'session': session, 'ref': f'today.leanings[symbol={symbol}].today_pct',
                    'basis': f'session close {session}'}
    rows = bars.get(symbol) or []
    if len(rows) >= 2 and float(rows[-2]['c'] or 0) > 0 and datum_status(bar_datum(bars, symbol), now) == 'ok':
        d = rows[-1]['d']
        return {'pct': _pct(float(rows[-1]['c']) / float(rows[-2]['c']) - 1, 4), 'session': d,
                'ref': f'today.leanings[symbol={symbol}].metric.inputs[id={symbol}:bar]',
                'basis': f"completed daily bars through {d}: computed here from their last two closes (the ref is their datum)"}
    return None


def spy_move(leanings: list[dict], bars: dict, now: datetime, symbol: str = 'SPY') -> dict | None:
    """SPY clause: intraday move with its time in regular hours (``move_shown``), else ``last_session_move``."""
    if in_session(now):
        row = next((x for x in leanings if x.get('symbol') == symbol), None)
        metric = (row or {}).get('today_metric') or {}
        t = _when(metric.get('observed_at')) if metric.get('observed_at') else None
        if row and row.get('today_basis') == 'intraday' and move_shown(row) and t:
            return {'text': _typeset(f"{symbol} {fmt_pct(row['today_pct'])} ({t.astimezone(NY):%H:%M} ET)"),
                    'ref': f'today.leanings[symbol={symbol}].today_pct', 'basis': 'intraday snapshot'}
    move = last_session_move(leanings, bars, now, symbol)
    if move and move['pct'] is not None and _day(move['session']):
        return {'text': _typeset(f"{symbol} {fmt_pct(move['pct'])} ({_day(move['session'])})"), 'ref': move['ref'],
                'basis': move['basis']}
    return None


CATALYST_WEEKDAY_DAYS = 2  # a release at most this many days out may drop its date for its weekday on a full line


def _catalyst_clause(cats: list[dict], now: datetime | None = None) -> dict | None:
    """The next catalyst with its time and source: the earliest release on an official schedule ('Jobless claims 08:30
    ET (DOL)'; ties to the more important), else the earliest market close ('~', 'Kalshi close'), never an unlabelled
    close. ``forms``: shorter forms drop the date for the weekday only within ``CATALYST_WEEKDAY_DAYS``; further out the
    date is kept."""
    if not cats:
        return None
    official = [x for x in enumerate(cats) if x[1].get('time_basis') == 'official schedule']
    i, c = min(official or list(enumerate(cats)), key=lambda x: (x[1].get('time') or '', -(x[1].get('importance') or 0), x[0]))
    basis, source = c.get('time_basis'), c.get('source')
    whens = [c['when']]
    t = _when(c.get('time'))
    if now is not None and t is not None and 1 < (t.astimezone(NY).date() - now.astimezone(NY).date()).days <= CATALYST_WEEKDAY_DAYS:
        short = re.sub(r'^([A-Z][a-z]{2}) [A-Z][a-z]{2} \d{1,2} ', r'\1 ', str(c['when']))
        whens += [short] if short != c['when'] else []

    def form(when: str) -> str:
        if basis == 'official schedule':
            return f"{c['event']} {when}" + (f' ({source})' if source else '')
        if basis == 'market close':
            return f"{c['event']} ~{when} (Kalshi close)"
        return f"{c['event']} {when} (time unverified)"
    forms = [form(w) for w in whens]
    return {'text': forms[0], 'forms': forms, 'ref': f'today.catalysts[{i}]', 'at': t,
            'basis': f"{basis} ({source})" if basis and source else basis or 'calendar time, basis not served'}


TRADE_VERBS = ('flips', 'exits', 'enters')  # a crypto order whose leading driver does this changes what a sleeve holds


def trade_clause(preview: dict | None, account: dict | None, now: datetime) -> dict | None:
    """The answer's held clause when the preview trades a held position: the largest such order by dollars (ETF on a
    tie) whose ``order_drivers`` change a sleeve, named by that sleeve and its session time ('VNQ: momentum flips Fri
    10:00 ET'), then another sleeve's pending rebalance on the name ('; trend exits ~Oct 14'). A crypto order counts
    only when its lead driver flips, exits or enters (``TRADE_VERBS``). An order on an unfinished bar says '
    (provisional)' in every form and its ``basis``. ``symbol``, ``usd``, ``crypto`` and ``at`` are internal, for
    ``market_answer``. None without such an order."""
    positions = positions_by_symbol(account or {})
    if not (isinstance(preview, dict) and preview.get('status') == 'preview' and positions):
        return None
    crypto = preview.get('crypto') if isinstance(preview.get('crypto'), dict) else {}
    ubar, cbar = us_unfinished_bar(preview, now), unfinished_bar(preview, now)
    found = []
    for is_crypto, orders, at in ((False, preview.get('orders'), preview.get('session_at')),
                                  (True, crypto.get('orders'), crypto.get('session_at'))):
        for i, o in enumerate(orders if isinstance(orders, list) else []):
            if not (isinstance(o, dict) and o.get('symbol')) or o['symbol'].replace('/', '') not in positions:
                continue
            drivers = [d for d in order_drivers(o, account, is_crypto) if d['delta'] and d['sleeve'] != DRIFT]  # #840: no sleeve
            if not drivers or (is_crypto and driver_verb(drivers[0]) not in TRADE_VERBS):
                continue
            q, n = _num(o.get('qty')), _num(o.get('notional'))
            px = _price(preview, account or {}, o['symbol'], is_crypto) if q else None
            found.append((abs(n) if n else abs(q * px) if q and px else 0.0, not is_crypto, -i, is_crypto, o, drivers[0], at))
    if not found:
        return None
    usd, *_, is_crypto, o, d, at = max(found, key=lambda x: x[:3])
    when = session_when(at, now, is_crypto) or ('next crypto session' if is_crypto else 'next open')
    head = f"{_short_name(o['symbol'])}: {ANSWER_SLEEVE.get(d['sleeve'], d['sleeve'])} {driver_verb(d)} {when}"
    waits = [r for r in plan_pending(preview, cbar) if r['symbol'] == o['symbol'] and r['sleeve'] != d['sleeve']]
    tail = '; '.join(f"{ANSWER_SLEEVE.get(r['sleeve'], r['sleeve'])} {'exits' if r['pending'] == 'exit' else 'enters'} "
                     + (f"~{_day(r['next_rebalance'])}" if _day(r['next_rebalance']) else 'at the rebalance') for r in waits[:1])
    full = f'{head}; {tail}' if tail else head
    forms = [full] + ([head] if tail else [])
    # a US order is provisional only when a rule sleeve's target changes on it
    provisional = bool(cbar) if is_crypto else bool(ubar) and rule_decides(o, order_drivers(o, account))
    basis = (f"next-session preview: {o['symbol']}'s order and the sleeve whose target changes (the account's sleeve targets "
             "against the plan's)")
    if provisional:  # an undecided order is never stated as fact to make room for an estimate (review of #725)
        forms = [f'{f} (provisional)' for f in forms]
        basis += '; ' + (f"{PROVISIONAL} ({cbar}'s bar is unfinished)" if is_crypto else us_provisional(ubar))
    if tail:
        basis += '; the rebalance date is an estimate'
    return {'key': 'held', 'text': forms[0], 'forms': forms,
            'ref': f"plan.{'crypto.' if is_crypto else ''}orders[symbol={o['symbol']}]", 'basis': basis,
            'symbol': o['symbol'], 'usd': usd, 'crypto': is_crypto, 'at': _when(at)}


# Outside NYSE regular hours the crypto market is the one still moving and its 00:10 UTC session often the next the bot
# trades: the answer names both, priced at the broker's marks.
CRYPTO_MOVE = 'BTC/USD'  # the coin whose UTC-day move stands for the crypto market in the answer


def _mark(account: dict | None, sym: str) -> float | None:
    """The broker's mark for ``sym`` (the account position's ``current_price``), only when it is a positive number."""
    v = _num((positions_by_symbol(account or {}).get(sym.replace('/', '')) or {}).get('current_price'))
    return v if v is not None and v > 0 else None


def broker_usd(o: dict, plan: dict, account: dict | None, crypto: bool) -> float | None:
    """An order's dollars: ``notional``, else |qty| × broker mark, else × a positive explain close."""
    n = _num(o.get('notional'))
    if n:
        return abs(n)
    q = _num(o.get('qty'))
    px = (_mark(account, o['symbol']) or _explain_close(plan, o['symbol'], crypto)) if q else None
    return abs(q * px) if q and px else None


def next_is_crypto(preview: dict | None, now: datetime) -> bool:
    """Whether the preview's next bot session is crypto: still ahead and before the US session."""
    if not (isinstance(preview, dict) and preview.get('status') == 'preview' and isinstance(preview.get('crypto'), dict)):
        return False
    t, us = _when(preview['crypto'].get('session_at')), _when(preview.get('session_at'))
    return t is not None and t >= now and not (us is not None and now <= us < t)


def crypto_session_text(preview: dict | None, account: dict | None, now: datetime) -> tuple[str, str, datetime] | None:
    """(text, basis, time) of the next crypto session's orders when it is the next bot session (``next_is_crypto``):
    '00:10 UTC: 13 sells ≈$4.4k, 1 buy (provisional)'. Counted by side (``_counted``); the leading side's dollars at
    broker marks (``broker_usd``), omitted when one cannot be priced; provisional on ``unfinished_bar``. None without
    orders. A block without a plan (``usable_session``) reads '00:10 UTC: crypto plan unavailable', with why."""
    if not next_is_crypto(preview, now):
        return None
    crypto = preview['crypto']
    why = crypto_unavailable(preview)
    if why:
        t = _when(crypto['session_at'])
        return (f'{session_when(t, now, True)}: {UNAVAILABLE}',
                f'next-session preview: the crypto session has no plan (plan.crypto): {why}', t)
    orders = [o for o in (crypto.get('orders') if isinstance(crypto.get('orders'), list) else [])
              if isinstance(o, dict) and isinstance(o.get('symbol'), str) and o['symbol']]
    if not orders:
        return None
    sides: dict[str, list[dict]] = {}
    for o in orders:
        sides.setdefault(_order_words(o).split(' ')[0], []).append(o)
    order = sorted(sides, key=lambda v: (-len(sides[v]), ORDER_VERBS.index(v) if v in ORDER_VERBS else 9, v))
    usd = {v: [broker_usd(o, preview, account, True) for o in sides[v]] for v in order}
    total = {v: sum(xs) for v, xs in usd.items() if all(x is not None for x in xs)}
    t = _when(crypto['session_at'])
    parts = [f"{len(sides[v])} {v}{'s' if len(sides[v]) > 1 else ''}" + (f' ≈{_usd_text(total[v])}' if i == 0 and total.get(v) else '')
             for i, v in enumerate(order)]
    bar = unfinished_bar(preview, now)
    text = f"{session_when(t, now, True)}: {', '.join(parts)}" + (' (provisional)' if bar else '')
    money = '; '.join(f"{len(sides[v])} {v}{'s' if len(sides[v]) > 1 else ''} ≈${half_up(total[v], 0):,.0f}" if v in total
                      else f"{len(sides[v])} {v}{'s' if len(sides[v]) > 1 else ''} not all priced" for v in order)
    basis = (f"next-session preview: the crypto session's orders (plan.crypto.orders), {money}, at the broker's marks (the "
             "account's current_price × qty; an order's own notional)" + (f"; {PROVISIONAL} ({bar}'s bar is unfinished)" if bar else ''))
    return text, basis, t


def crypto_clause(leanings: list[dict], preview: dict | None, account: dict | None, now: datetime) -> dict | None:
    """The answer's crypto clause, outside NYSE regular hours only: BTC's UTC-day move when ``move_shown`` ('BTC −1.9%
    (UTC day)'), then the crypto session's orders when it is the next bot session (``crypto_session_text``), joined with
    '; '. ``forms``: whole, move without parentheses, session alone. ``at`` and ``start`` (internal) place it in the
    answer's time order. None in regular hours or without either part."""
    if in_session(now):
        return None
    texts, bases, ref, at, terse = [], [], None, None, None
    row = next((x for x in leanings if isinstance(x, dict) and x.get('symbol') == CRYPTO_MOVE), None)
    if row and row.get('today_basis') == 'intraday' and move_shown(row):
        seen = _when((row.get('today_metric') or {}).get('observed_at'))
        move = _typeset(f"{_short_name(CRYPTO_MOVE)} {fmt_pct(row['today_pct'])}")
        texts.append(f'{move} (UTC day)')
        terse = f'{move} UTC day'
        bases.append(f"{CRYPTO_MOVE}'s move on the UTC day since the 00:00 UTC close"
                     + (f", trade at {seen:%H:%M} UTC" if seen else '') + ' (intraday, not part of the signal)')
        ref = f'today.leanings[symbol={CRYPTO_MOVE}].today_pct'
    session = crypto_session_text(preview, account, now)
    if session:
        texts.append(session[0])
        bases.append(session[1])
        ref = 'plan.crypto' if crypto_unavailable(preview) else 'today.next_orders[session=crypto]'
        at = session[2]
    if not texts:
        return None
    forms = ['; '.join(texts)] + ([f'{terse}; {texts[-1]}', texts[-1]] if session and len(texts) > 1 else [])
    return {'key': 'crypto', 'text': forms[0], 'forms': forms, 'ref': ref, 'basis': '; '.join(bases), 'at': at,
            'start': now if terse else at}


def _clause_time(c: dict, now: datetime) -> tuple:
    """A clause's place in the answer's time order (outside regular hours): SPY's completed session first, then the
    crypto clause from its ``start``, the held clause at its order's session (``at``), the catalyst at its release time
    (last without a time). Ties keep the built order."""
    if c['key'] == 'spy':
        return 0, now
    t = c.get('start', c.get('at'))
    if isinstance(t, datetime):
        return 1, t
    return (2, now) if c['key'] == 'catalyst' else (1, now)


def market_answer(reg: dict, leanings: list[dict], preview: dict | None, cats: list[dict], bars: dict,
                  now: datetime, account: dict | None = None) -> dict:
    """``market_read.answer``: the read's one line from served facts only (no AI text, no P&L, no trade instruction), at
    most ``ANSWER_CLAUSES`` clauses and about ``ANSWER_CHARS`` characters. Clauses, each ``{text, ref, basis}``
    (``ref``: a path in the read, or in the preview of ``/api/detail?kind=plan``): the regime label, score and change
    ('Neutral +2 (−4 d/d)'); the held clause (``trade_clause``, else names held against their trend signal from
    ``plan_pending``); SPY's move (``spy_move``); the next catalyst (``_catalyst_clause``). A clause whose input is
    missing is left out, never guessed. ``text`` joins them with ' · '.

    On a long line the catalyst's date goes first, then the held clause shortens, then SPY's move and the held clause
    go. Outside NYSE regular hours the crypto clause (``crypto_clause``) joins and the clauses after the regime run in
    time order (``_clause_time``); with five clauses SPY goes first; trimming then drops SPY, a catalyst after every
    named session, the crypto clause's shorter forms, then the held clause, catalyst and crypto clause; kept clauses are
    re-sorted. Order dollars are sizes, never P&L."""
    clauses = []
    s = reg.get('score')
    if isinstance(s, int):
        change, prev = reg.get('score_change'), reg.get('score_prev_session')
        word = REGIME_WORDS.get(reg.get('label'), str(reg.get('label') or 'Regime').capitalize())
        clauses.append({'key': 'regime', 'text': _typeset(f'{word} {_signed_int(s)}' + (f' ({_signed_int(change)} d/d)' if isinstance(change, int) else '')),
                        'ref': 'regime.score_change' if isinstance(change, int) else 'regime.score',
                        'basis': f'score vs the {prev} session (score_prev)' if isinstance(change, int) and prev else 'score; no prior-session score'})
    else:
        clauses.append({'key': 'regime', 'text': 'Regime unknown', 'ref': 'regime.label',
                        'basis': 'no score: fewer than 3 components are current'})
    held = trade_clause(preview, account, now)
    bar = unfinished_bar(preview, now)
    exits = [r for r in plan_pending(preview, bar) if r['pending'] == 'exit' and r['cause'] == 'signal']
    if held:
        # a crypto trade gives way to a larger exit held against its signal on another name; a US order names the clause
        others = [r for r in exits if r['symbol'] != held['symbol']]
        if not (held['crypto'] and others and max(pending_usd(preview, account, r) for r in others) > held['usd']):
            exits = []
        else:
            held = None
    names = list(dict.fromkeys(_short_name(r['symbol']) for r in exits))
    if names:
        dates = sorted({r['next_rebalance'] for r in exits if r['next_rebalance']})
        when = (f"; exits {'from ' if len(dates) > 1 else ''}~{_day(dates[0])}" if dates and _day(dates[0]) else '; exits at the rebalance')
        who = ', '.join(names[:2]) + (f' +{len(names) - 2}' if len(names) > 2 else '')
        full = f"{who} held against {'its trend signal' if len(names) == 1 else 'their trend signals'}{when}"
        short = (f"{names[0]}" + (f' +{len(names) - 1}' if len(names) > 1 else '') + ' held against '
                 + ('its trend signal' if len(names) == 1 else 'their trend signals'))
        basis = 'next-session preview; the rebalance date is an estimate'
        forms = [full, short]
        if any(r.get('provisional') for r in exits):  # a crypto exit on today's unfinished UTC bar is not decided yet
            tag = 'provisional' if all(r.get('provisional') for r in exits) else 'crypto provisional'
            forms = [f'{full}; {tag} until the 00:00 UTC close', f'{full} ({tag})', f'{short} ({tag})']
            basis += f"; the crypto preview prices {bar}'s unfinished UTC bar, {PROVISIONAL}"
        held = {'key': 'held', 'text': forms[0], 'forms': forms, 'ref': exits[0]['ref'], 'basis': basis}
    crypto = crypto_clause(leanings, preview, account, now)
    if crypto:  # critic round 4: outside regular hours the market still moving, and its session, come next in time
        clauses.append(crypto)
    if held:
        clauses.append(held)
    move = spy_move(leanings, bars, now)
    if move:
        clauses.append({'key': 'spy', **move})
    cat = _catalyst_clause(cats, now)
    if cat:
        clauses.append({'key': 'catalyst', **cat})
    if crypto:  # review of the round-4 slice: with the crypto clause the line after the regime runs in time order
        clauses = clauses[:1] + sorted(clauses[1:], key=lambda c: _clause_time(c, now))
    if len(clauses) > ANSWER_CLAUSES:  # only with the crypto clause: SPY's closed-session move is the oldest
        clauses = [c for c in clauses if c['key'] != 'spy']
    clauses = clauses[:ANSWER_CLAUSES]
    line = lambda cs: ANSWER_SEP.join(c['text'] for c in cs)
    has = lambda key: any(c['key'] == key for c in clauses)

    def shorten(key: str) -> bool:
        c = next((c for c in clauses if c['key'] == key and len(c.get('forms') or ()) > 1), None)
        if c:
            c['forms'] = c['forms'][1:]
            c['text'] = c['forms'][0]
            if key == 'crypto' and len(c['forms']) == 1 and isinstance(c.get('at'), datetime):
                # the crypto clause's last form is its session alone, so it is placed at the session's time
                c['start'] = c['at']
        return c is not None

    def late_catalyst() -> bool:
        """The catalyst comes after every session the line names: the least time-relevant clause."""
        t = next((c.get('at') for c in clauses if c['key'] == 'catalyst'), None)
        sessions = [c['at'] for c in clauses if c['key'] in ('crypto', 'held') and isinstance(c.get('at'), datetime)]
        return t is not None and bool(sessions) and t > max(sessions)
    # deterministic trimming, least decision-relevant first: the catalyst's date, the held clause's shorter forms, SPY,
    # then held; with the crypto clause, the late catalyst and its shorter forms come before held goes
    while len(line(clauses)) > ANSWER_CHARS:
        if shorten('catalyst') or shorten('held'):
            continue
        if has('spy'):
            drop = 'spy'
        elif crypto and has('catalyst') and late_catalyst():
            drop = 'catalyst'
        elif crypto and shorten('crypto'):
            continue
        else:
            drop = next((k for k in (('held', 'catalyst', 'crypto') if crypto else ('held',)) if has(k)), None)
        if drop is None:
            break
        clauses = [c for c in clauses if c['key'] != drop]
    if crypto:  # #760: re-sorted after trimming, which can leave the crypto clause its session alone
        clauses = clauses[:1] + sorted(clauses[1:], key=lambda c: _clause_time(c, now))
    clauses = [{k: c[k] for k in ('text', 'ref', 'basis')} for c in clauses]
    return {'clauses': clauses, 'text': line(clauses)}


# ------------------------------------------------------------------ the market read

def declared_components() -> list[tuple[str, str]]:
    """(key, instruments) of every scored component the score expects, whether or not its data arrived."""
    return [('vix', 'VIX'), ('vix_term', 'VIX/VIX3M')] + [(k, a if b is None else f'{a}/{b}') for k, _, a, b, _, sc in RATIOS if sc]


def score_metric(comps: list[dict], s: int | None, now: datetime) -> dict:
    """The regime score's provenance: ``coverage.need`` counts every declared scored component
    (``declared_components``), ``have`` those with a z-score; ``history_coverage`` sums their history coverage;
    ``component_status`` keeps each status and ``affected`` lists those not ``ok``. The status is the worst of the
    scored components' and their ``inputs``, and ``partial`` while any declared component is left out.

    Freshness gates the score (``score_gate``): excluded components go to ``excluded_components`` ({key, id, status,
    reason}); ``scored_components`` and ``score_coverage`` {have, need} describe the counted ones, as do ``inputs`` and
    ``instruments``. Without a score nothing is counted and the status is ``stale`` when z-scores exist but fewer than
    three were current, else ``missing``."""
    declared = declared_components()
    got = {c['key']: c for c in comps if c.get('scored') and isinstance(c.get('z'), (int, float))}
    used = [got[k] for k, _ in declared if k in got]
    counted = [c for c in used if score_gate(c) is None]
    ins = {}
    for c in counted:
        for d in (c.get('z_metric') or {}).get('inputs') or []:
            ins.setdefault(d['id'], dict(d))
    if s is None:  # no score: nothing counted in it (#503 QA), whatever was current
        counted = []
    block = metric('regime_score', 'score', sorted({i for c in counted for i in (c.get('z_metric') or {}).get('instruments') or []}),
                   'index', 'spot', "50 × equal-weighted mean of the current scored components' z-scores clipped to ±2 (no "
                   'fitted weights; a stale or missing component is left out); risk-on at ≥ 25, risk-off at ≤ -25; needs 3 '
                   'components', 'regime_score', list(ins.values()) if s is not None else [], now, len(used), len(declared), 'derived')
    zs = [c.get('z_metric') or {} for c in used]
    block['components'] = [z.get('id') for z in zs]
    block['missing_components'] = [k for k, _ in declared if k not in got]
    # each component keeps its own status and history coverage; the count above is only how many returned a z-score
    block['component_status'] = [{'key': c['key'], 'id': z.get('id'), 'status': z.get('status'), 'coverage': z.get('coverage')}
                                 for c, z in zip(used, zs)] + \
        [{'key': k, 'id': None, 'status': 'missing', 'coverage': None} for k in block['missing_components']]
    block['history_coverage'] = {'have': sum((z.get('coverage') or {}).get('have', 0) for z in zs),
                                 'need': sum((z.get('coverage') or {}).get('need', 0) for z in zs)}
    block['affected'] = [x['key'] for x in block['component_status'] if x['status'] != 'ok']
    block['scored_components'] = [c['key'] for c in counted]
    block['excluded_components'] = [{'key': c['key'], 'id': (c.get('z_metric') or {}).get('id'),
                                     'status': (c.get('z_metric') or {}).get('status'), 'reason': score_gate(c)}
                                    for c in used if score_gate(c) is not None]
    block['score_coverage'] = {'have': len(counted), 'need': len(declared)}
    if s is None:
        block['status'] = 'stale' if block['excluded_components'] else 'missing'
    else:  # the worst of its counted components, and partial while any declared one is left out or absent
        block['status'] = worst([block['status']] + [(c.get('z_metric') or {}).get('status') or 'missing' for c in counted]
                                + (['partial'] if len(counted) < len(declared) else []))
    return block


# _bp, treasury_due, rates_view are imported from .regime_rates


def gauge_provenance(vix: dict | None, fg: dict, now: datetime) -> dict:
    """Metric blocks of the gauges (VIX fields, fear & greed values); a gauge that did not arrive is missing."""
    vix = vix or {}
    ins = vix.get('inputs') or {}
    series = vix.get('series') or []
    src = vix.get('source') or 'cboe-history'
    stocks, crypto = fg.get('stocks') or {}, fg.get('crypto') or {}
    has = 1 if vix else 0
    fields = {
        'level': metric('vix_level', 'level', ['VIX'], 'index', 'spot', 'VIX index level (delayed quote, else the last close)', 'vix_gauge',
                        ins.get('level') or [], now, has, 1, src),
        'change': metric('vix_change_1d', 'change', ['VIX'], 'index', '1d', 'VIX level - previous close (index points)', 'vix_gauge',
                         ins.get('change') or [], now, min(len(series), 2), 2, src),
        'pct_1y': metric('vix_pct_1y', 'pct_1y', ['VIX'], 'fraction', '1y', 'share of the past 252 daily closes at or below the latest level',
                         'vix_gauge', ins.get('series') or [], now, min(len(series), YEAR), YEAR, src),
        'term': metric('vix_term_levels', 'term', ['VIX9D', 'VIX', 'VIX3M'], 'index', 'spot', 'VIX9D, VIX and VIX3M levels', 'vix_gauge',
                       ins.get('term_all') or [], now, has, 1, src),
        'curve': metric('vix_curve', 'curve', ['VIX', 'VIX3M'], 'category', 'spot', "'contango' when VIX3M > VIX, else 'backwardation'",
                        'vix_gauge', ins.get('curve') or [], now, has, 1, src),
    }
    return {
        'vix': fields['level'], 'vix_fields': fields,
        # heuristics (no published schedule): CNN's index is current when stamped on or after the last closed NYSE
        # session; alternative.me's UTC-day value is expected FNG_CRYPTO_GRACE after 00:00 UTC
        'fear_greed_stocks': metric('fear_greed_stocks', 'value', ['CNN Fear & Greed'], 'index', 'spot',
                                    "CNN's published score (unofficial endpoint); current when updated on or after the last "
                                    'closed NYSE session (heuristic)', 'fear_greed',
                                    [datum('cnn_fear_greed', 'published', 'nyse', at=stocks.get('as_of'), schedule='cnn')] if stocks else [],
                                    now, 1 if stocks else 0, 1, 'cnn-unofficial'),
        'fear_greed_crypto': metric('fear_greed_crypto', 'value', ['Crypto Fear & Greed'], 'index', 'spot',
                                    "alternative.me's published daily index; today's UTC value is expected "
                                    f'{FNG_CRYPTO_GRACE.total_seconds() / 3600:.0f} h after 00:00 UTC (heuristic)', 'fear_greed',
                                    [datum('crypto_fear_greed', 'published', 'utc', at=crypto.get('as_of'), schedule='fng_crypto')]
                                    if crypto else [], now, 1 if crypto else 0, 1, 'alternative.me'),
    }


# What each gauge measures, served beside it and used by ``summarize``.
MEANING = {
    'vix': "the S&P 500's expected volatility over the next 30 days, implied by index options; higher means more fear",
    'fear_greed_stocks': "CNN's 0-100 composite of seven stock-market gauges (momentum, 52-week highs vs lows, breadth, "
                         'put/call options, junk-bond demand, volatility, safe-haven demand); low is fear, high is greed',
    'fear_greed_crypto': "alternative.me's 0-100 daily composite of crypto volatility, momentum and volume, social media, "
                         'dominance and search trends; low is fear, high is greed',
}
SENTIMENT = (('fear_greed_stocks', 'stocks', 'stock fear & greed'), ('fear_greed_crypto', 'crypto', 'crypto fear & greed'))


def sentiment_read(label) -> str:
    """A fear & greed classification as a side, in the source's words: fear risk-off, greed risk-on, else neutral."""
    text = str(label or '').lower()
    return 'risk-off' if 'fear' in text else 'risk-on' if 'greed' in text else 'neutral'


def _ny_time(stamp) -> str | None:
    t = _when(stamp) if stamp else None
    return t.astimezone(NY).strftime('%Y-%m-%d %H:%M ET') if t else None


def freshness(m: dict | None, period: str, note: str) -> dict:
    """A uniform freshness block for one served input: status and observation (from its metric), ``period`` ('intraday',
    'daily', or 'close' for the score, ``score_period``), compute time and a plain note. Observation and compute time
    are never the same field."""
    m = m or {}
    return {'status': m.get('status') or 'missing', 'observed_at': m.get('observed_at'), 'observed_session': m.get('observed_session'),
            'period': period, 'computed_at': m.get('computed_at'), 'note': note}


def score_period(score_block: dict | None, now: datetime) -> str:
    """The score's ``freshness.period``: ``'intraday'`` only while ``in_session`` and a scored input is a quote or trade
    of the open session; otherwise ``'close'``. The score is a US risk read on the NYSE session: a crypto leg's
    overnight print keeps its own ``observed_at_basis`` and never makes it 'intraday'."""
    if not in_session(now):
        return 'close'
    today = now.astimezone(NY).date().isoformat()
    for d in (score_block or {}).get('inputs') or []:
        if d.get('observed_at_basis') in ('quote', 'trade') and d.get('calendar', 'nyse') == 'nyse' and d.get('observed_session') == today:
            return 'intraday'
    return 'close'


def gauge_freshness(vix: dict | None, fg: dict, metrics: dict) -> dict:
    """{vix, fear_greed_stocks, fear_greed_crypto}: each gauge's ``freshness`` block and note."""
    out = {}
    m = metrics.get('vix') or {}
    if vix:
        quote = vix.get('source') == 'cboe-delayed'
        seen = (f"delayed CBOE quote of {_ny_time(m.get('observed_at'))}" if quote and m.get('observed_at')
                else f"recorded close of {m.get('observed_session')} (CBOE daily history)")
        out['vix'] = freshness(m, 'intraday' if vix.get('intraday') else 'daily', seen if m.get('status') == 'ok' else f'stale: {seen}')
    for key, side, _ in SENTIMENT:
        g, gm = (fg or {}).get(side) or {}, metrics.get(key) or {}
        if not g:
            continue
        seen = (f"updated {_ny_time(gm.get('observed_at'))}" if side == 'stocks' else f"daily value for {gm.get('observed_session')} (UTC)")
        out[key] = freshness(gm, 'intraday' if side == 'stocks' else 'daily', seen if gm.get('status') == 'ok' else f'stale: {seen}')
    return out


def agreement(label: str | None, comps: list[dict], gauges: dict) -> dict:
    """Which current inputs agree or conflict with the regime label: each scored component (``read``) and fear & greed
    gauge (``sentiment_read``), ``relation`` 'agrees', 'conflicts', 'neutral' or 'not current'. Sentiment is context: it
    never enters the score or any order."""
    rows = []
    for c in comps:
        if c.get('scored'):
            rows.append({'key': c['key'], 'name': c['name'].split(' (')[0], 'kind': 'component', 'read': c.get('read'),
                         'current': bool(c.get('in_score'))})
    for key, side, name in SENTIMENT:
        g = ((gauges or {}).get('fear_greed') or {}).get(side)
        if isinstance(g, dict):
            rows.append({'key': key, 'name': name, 'kind': 'sentiment', 'read': sentiment_read(g.get('label')),
                         'current': ((g.get('freshness') or {}).get('status') or (g.get('metric') or {}).get('status')) == 'ok'})
    sided = label in ('risk-on', 'risk-off')
    for r in rows:
        r['relation'] = ('not current' if not r['current'] else 'neutral' if not sided or r['read'] not in ('risk-on', 'risk-off')
                         else 'agrees' if r['read'] == label else 'conflicts')
    return {'label': label, 'inputs': rows, 'agree': [r['key'] for r in rows if r['relation'] == 'agrees'],
            'conflict': [r['key'] for r in rows if r['relation'] == 'conflicts'],
            'not_current': [r['key'] for r in rows if r['relation'] == 'not current']}


def regime_note(block: dict, s) -> str:
    """One line on what the score counted and which declared components were left out and why."""
    cov = block.get('score_coverage') or {}
    out = [x['key'] for x in block.get('excluded_components') or []]
    gone = list(block.get('missing_components') or [])
    parts = ([f"left out: {', '.join(out)} (not current)"] if out else []) + ([f"no data: {', '.join(gone)}"] if gone else [])
    head = (f"computed from {cov.get('have')} of {cov.get('need')} components" if s is not None
            else 'no score: fewer than 3 components are current')
    return head + ('; ' + '; '.join(parts) if parts else '')


# The analyst's read is flagged when the plan or the regime moved after it.
PLAN_EVENT = re.compile(r'New plan\. US session (?P<session>\S+): (?P<us>.*?)'
                        r'(?:; crypto session: (?:(?P<crypto>\d+) orders|plan unavailable))?')  # #3049: no plan
SUPERSEDE_POINTS = 3                    # a regime move this large since the analyst's read supersedes it
SCORE_GAP = timedelta(minutes=30)       # the newest recorded score at most this long before the read stands for it
def score_series(history, now: datetime, score, limit: int = 96) -> list[dict]:
    """``regime.score_history``: ``_SCORE_LOG`` plus the current score, oldest first, at most ``limit`` rows."""
    rows = []
    for row in history or ():
        try:
            at, sc = row
        except (TypeError, ValueError):
            continue
        at = _when(at)
        if at is not None and isinstance(sc, int) and not isinstance(sc, bool) and at < now:
            rows.append((at, sc))
    rows.sort(key=lambda r: r[0])
    if len(rows) > limit - 1:
        step = (len(rows) - 1) / (limit - 2)
        rows = [rows[round(i * step)] for i in range(limit - 1)]
    if isinstance(score, int) and not isinstance(score, bool):
        rows.append((now, score))
    return [{'at': _iso(at), 'score': sc} for at, sc in rows]


_SCORE_LOG: deque = deque(maxlen=8640)  # (time, score) of the live reads: about 30 days at 5 minutes, kept across restarts
_SCORE_LOG_READ = False


def _score_file():
    return os.path.join(os.environ.get('LAB_LIVE_DIR') or '', 'regime_scores.jsonl') if os.environ.get('LAB_LIVE_DIR') else None


def _score_log() -> deque:
    """``_SCORE_LOG``, read once from ``<LAB_LIVE_DIR>/regime_scores.jsonl``: a restart keeps the Markets score
    chart."""
    global _SCORE_LOG_READ
    path = _score_file()
    if not _SCORE_LOG_READ and path:
        _SCORE_LOG_READ = True
        try:
            with open(path, encoding='utf-8') as f:
                for line in f:
                    at, score = json.loads(line)
                    _SCORE_LOG.append((_when(at), score))
        except (OSError, ValueError, TypeError):
            pass
    return _SCORE_LOG


def _record_score(now: datetime, score: int) -> None:
    log = _score_log()
    log.append((now, score))
    path = _score_file()
    if not path:
        return
    try:
        with open(path, 'a', encoding='utf-8') as f:
            f.write(json.dumps([_iso(now), score]) + '\n')
        if os.path.getsize(path) > 2_000_000:   # about 60 days: rewrite the kept window
            with open(path + '.tmp', 'w', encoding='utf-8') as f:
                f.writelines(json.dumps([_iso(at), sc]) + '\n' for at, sc in log)
            os.replace(path + '.tmp', path)
    except OSError:
        pass   # the chart then starts at this process's first read


def plan_event(message) -> tuple[str, list[str]] | None:
    """(US session, its orders) of a 'New plan' event: ('2026-10-09T10:00', ['sell 18 VNQ']); [] for none; else None."""
    m = PLAN_EVENT.fullmatch(str(message or '').strip())
    if not m:
        return None
    us = m['us'].strip()
    return m['session'], ([] if us in ('', 'no orders') else [x.strip() for x in us.split(', ') if x.strip()])


def plan_changes(events: list[dict] | None, since: datetime) -> list[str]:
    """The US orders the planner's events after ``since`` added ('+ sell 18 VNQ') or removed ('− ...') against the plan
    in force at ``since``, net of changes undone. Empty without an event on both sides: never inferred from one plan.

    Orders are compared within one session: when the newest event plans a later session, the earlier session's orders
    traded or lapsed and are never reported removed; the later session's orders are all new ('+')."""
    rows = []
    for e in events or []:
        if not isinstance(e, dict) or e.get('kind', 'plan') != 'plan':
            continue
        t, parsed = _when(e.get('at')), plan_event(e.get('message'))
        if t is not None and parsed is not None:
            rows.append((t, *parsed))
    rows.sort(key=lambda r: r[0])
    before, after = [r for r in rows if r[0] <= since], [r for r in rows if r[0] > since]
    if not (before and after):
        return []
    (_, session, old), (_, latest, new) = before[-1], after[-1]

    def diff(a: list[str], b: list[str]) -> list[str]:
        return [f'+ {x}' for x in b if x not in a] + [f'− {x}' for x in a if x not in b]
    if latest == session:
        return diff(old, new)
    same = [o for _, s, o in after if s == session]
    return list(dict.fromkeys((diff(old, same[-1]) if same else []) + [f'+ {x}' for x in new]))


# The analyst's read is also flagged when the crypto plan moved. 'New plan' is logged only when US orders change, so its
# crypto count stands only until the planner's next run (``PLAN_COUNT_AGE``). The planner also logs every crypto
# order-set change ('Crypto plan changed for 2026-10-09T00:10Z: + buy DOT; − sell ADA (14 orders)', ``CRYPTO_EVENT``),
# whose count stands until the next such event of the same process (a ``BOT_STARTED`` in between voids it). Read
# liberally: sizes, pairs ('ADA/USD' is ADA), '15 → 14 orders', 'added: ...; removed: ...' and 'sells: +ADA −DOT'.
CRYPTO_EVENT = re.compile(r'\s*Crypto plan changed\b', re.I)
CRYPTO_KINDS = ('plan', 'crypto_plan')  # the activity kinds a crypto plan event may be logged under
# A process start as terminal/scheduler.py logs it ('Bot started (source 1e25c60)', kind 'system';
# lab.core.notifications.BOT_STARTED reads it too)
BOT_STARTED = re.compile(r'Bot started \(source ')
START_KIND = 'system'
PLAN_COUNT_AGE = timedelta(hours=1)  # terminal/scheduler.py CADENCE['preview']: a 'New plan' count stands this long
_SYM = r'([A-Z][A-Z0-9]{0,11}(?:/[A-Z]{3,4})?)\b'
_SIZE = r'(?:[$≈~]*\d[\d.,]*[kKmM]?\s+)?'  # an optional size between side and symbol: '0.25', '1,377', '$71', '≈$4.4k'
CRYPTO_SIGNED = re.compile(r'(?<![\w>])([+−-])\s*(sell|buy|short|cover)\s+' + _SIZE + _SYM)
CRYPTO_SECTION = re.compile(r'\b(added|new|removed|dropped)\b\s*:?\s*([^;]*)', re.I)
CRYPTO_ITEM = re.compile(r'\b(sell|buy|short|cover)\s+' + _SIZE + _SYM)
CRYPTO_SIDE_SECTION = re.compile(r'\b(sell|buy|short|cover)s?\s*:\s*([^;]*)', re.I)
CRYPTO_SIDE_ITEM = re.compile(r'([+−-])\s*' + _SYM)
CRYPTO_COUNT = re.compile(r'(\d+)\s*(?:→|->)\s*(\d+)\s*orders?\b')  # 'a → b orders'
CRYPTO_NOW = re.compile(r'\((\d+) orders?\)')  # '(14 orders)': the new plan's count
ISO_IN_TEXT = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?')


def crypto_event(message) -> dict | None:
    """A 'Crypto plan changed' event (``CRYPTO_EVENT``) as ``{session, changes, counts}``: the crypto session it names
    (ISO, UTC unless stated; None if none), ``[(sign, side, coin)]`` (+1 added, −1 removed, coin without '/USD'), and
    (before or None, after) order counts or None. None for another message."""
    text = str(message or '')
    if not CRYPTO_EVENT.match(text):
        return None
    iso = ISO_IN_TEXT.search(text)
    changes = [(1 if m[1] == '+' else -1, m[2].lower(), m[3]) for m in CRYPTO_SIGNED.finditer(text)]
    if not changes:
        for sec in CRYPTO_SIDE_SECTION.finditer(text):
            changes += [(1 if m[1] == '+' else -1, sec[1].lower(), m[2]) for m in CRYPTO_SIDE_ITEM.finditer(sec[2])]
    if not changes:
        for sec in CRYPTO_SECTION.finditer(text):
            sign = 1 if sec[1].lower() in ('added', 'new') else -1
            changes += [(sign, m[1].lower(), m[2]) for m in CRYPTO_ITEM.finditer(sec[2])]
    n, now_n = CRYPTO_COUNT.search(text), CRYPTO_NOW.search(text)
    counts = (int(n[1]), int(n[2])) if n else (None, int(now_n[1])) if now_n else None
    return {'session': _when(iso[0]) if iso else None, 'changes': [(g, side, sym.split('/')[0]) for g, side, sym in changes],
            'counts': counts}


def crypto_plan_changes(events: list[dict] | None, since: datetime) -> list[str]:
    """What the crypto plan changed after ``since`` for the next 00:10 UTC session (``next_daily_check``): the count
    change ('00:10 UTC: 15 → 14 orders') and each side and coin added or removed ('00:10 UTC: + buy DOT'), net of
    changes undone. The count in force at ``since`` is the newest at or before it only while it still stood (a 'Crypto
    plan changed' count, or a 'New plan' count at most ``PLAN_COUNT_AGE`` older), else the first later change's 'from'
    count, else none. A count stands only within the process that logged it: a ``START_KIND`` event in between makes it
    unknown. Other sessions' events are not compared. Empty without a change; a count is never inferred from one
    event."""
    session = next_daily_check(since)
    obs: list[tuple[datetime, int, bool]] = []  # (t, the session's order count from t on, logged on every change)
    firsts: list[tuple[datetime, int]] = []  # (t, the count a crypto event changed: in force until t)
    starts: list[datetime] = []  # when a process started (its first plan logs no crypto event)
    net: dict[tuple[str, str], int] = {}
    for e in events or []:
        if not isinstance(e, dict):
            continue
        t = _when(e.get('at'))
        if t is None:
            continue
        msg = str(e.get('message') or '').strip()
        if e.get('kind') == START_KIND:
            if BOT_STARTED.match(msg):
                starts.append(t)
            continue
        m = PLAN_EVENT.fullmatch(msg) if e.get('kind', 'plan') == 'plan' else None
        if m and m['crypto'] is not None:
            if next_daily_check(t) == session:
                obs.append((t, int(m['crypto']), False))
            continue
        ev = crypto_event(msg) if e.get('kind', 'plan') in CRYPTO_KINDS else None
        if ev is None or (ev['session'] or next_daily_check(t)) != session:
            continue
        if ev['counts']:
            obs.append((t, ev['counts'][1], True))
            if ev['counts'][0] is not None:
                firsts.append((t, ev['counts'][0]))
        if t > since:
            for sign, side, sym in ev['changes']:
                net[(side, sym)] = net.get((side, sym), 0) + sign
    obs.sort(key=lambda x: x[0])
    after = [n for t, n, _ in obs if t > since]
    last = next(((t, n, every) for t, n, every in reversed(obs) if t <= since), None)
    restarted = lambda a, b: any(a < s <= b for s in starts)  # a process started in (a, b]
    # the newest count at or before the read stands only while nothing unlogged could change it: within the hour for
    # 'New plan', and with no process start since
    before = ([last[1]] if last and (last[2] or since - last[0] <= PLAN_COUNT_AGE) and not restarted(last[0], since)
              else [])
    first = min(((t, n) for t, n in firsts if t > since), key=lambda x: x[0], default=None)
    if not before and first and not restarted(since, first[0]):  # else the first change after the read says what it
        before = [first[1]]  # changed from, when the process that logged it ran since the read
    when = f'{session:%H:%M} UTC'
    out = [f'{when}: {before[-1]} → {after[-1]} orders'] if before and after and before[-1] != after[-1] else []
    return out + [f"{when}: {'+' if v > 0 else '−'} {side} {sym}" for (side, sym), v in net.items() if v]


def score_at(history, t: datetime) -> tuple[datetime, int] | None:
    """The score served at ``t``: newest of ``history`` at or before ``t`` within ``SCORE_GAP``, else None."""
    best = None
    for row in history or ():
        try:
            at, sc = row
        except (TypeError, ValueError):
            continue
        at = _when(at)
        if at is None or isinstance(sc, bool) or not isinstance(sc, int) or at > t:
            continue
        if best is None or at > best[0]:
            best = (at, sc)
    return best if best and t - best[0] <= SCORE_GAP else None


def analyst_regime(analyst_at, score_now: int | None, history, now: datetime) -> dict | None:
    """``today.analyst_regime``: the regime score when the analyst's brief was written and now, so a page that shows the
    frozen brief beside the live tiles states both with their times (#2360). ``{then, then_at, now, now_at, moved}``:
    ``then`` is None when no score was recorded within ``SCORE_GAP`` before the brief (the log is persisted in
    ``regime_scores.jsonl``, so a restart keeps it: #2840);
    ``moved`` is ``now - then`` or None. None without a readable ``analyst_at``."""
    t0 = _when(analyst_at)
    if t0 is None:
        return None
    then = score_at(history, t0)
    now_ok = isinstance(score_now, int) and not isinstance(score_now, bool)
    return {'then': then[1] if then else None, 'then_at': _iso(then[0]) if then else None,
            'now': score_now if now_ok else None, 'now_at': _iso(now) if now_ok else None,
            'moved': score_now - then[1] if then and now_ok else None}


def analyst_superseded(analyst_at, plan: dict | None, events: list[dict] | None, score_now: int | None,
                       history) -> dict | None:
    """``today.analyst_superseded``: the analyst's read no longer matches the bot's (content, beside the age-based
    ``analyst_freshness``). Set when the preview was computed after ``analyst_at`` and the planner's events since add or
    remove US orders (``plan_changes``) or change the crypto plan (``crypto_plan_changes``), or when the score moved
    ``SUPERSEDE_POINTS`` or more (``score_at``). ``{plan_at, changes, crypto_changes, regime_now, regime_then,
    regime_then_at, reasons}`` (``reasons``: 'plan', 'regime'); None otherwise or without a readable ``analyst_at``."""
    t0 = _when(analyst_at)
    if t0 is None:
        return None
    plan_at = _when(plan.get('computed_at')) if isinstance(plan, dict) and plan.get('status') == 'preview' else None
    newer = plan_at is not None and plan_at > t0
    changes = plan_changes(events, t0) if newer else []
    crypto = crypto_plan_changes(events, t0) if newer else []
    then = score_at(history, t0)
    moved = then is not None and isinstance(score_now, int) and abs(score_now - then[1]) >= SUPERSEDE_POINTS
    if not (changes or crypto or moved):
        return None
    return {'plan_at': _iso(plan_at) if plan_at else None, 'changes': changes + crypto, 'crypto_changes': crypto,
            'regime_now': score_now, 'regime_then': then[1] if then else None,
            'regime_then_at': _iso(then[0]) if then else None,
            'reasons': [k for k, on in (('plan', bool(changes or crypto)), ('regime', moved)) if on]}


def _recent_plan_events(limit: int = 50) -> list[dict]:
    """The planner's newest activity events and process starts (``START_KIND``); live reads only."""
    from lab.core import activity
    return activity.recent(limit, set(CRYPTO_KINDS) | {START_KIND})


def build(intel: dict | None = None, account: dict | None = None, plan: dict | None = None, kalshi: dict | None = None,
          hedge: dict | None = None, scorecards: dict | None = None, brief: dict | None = None, ideas: dict | None = None,
          inputs: dict | None = None, now: datetime | None = None, offline: bool = False,
          plan_events: list[dict] | None = None, score_history=None) -> dict:
    """The market read (contract in docs/product/analyst-playbook.md and ``/api/market_read``). ``inputs``: the fetched free
    data (``gather()``); ``offline`` skips every fetch. ``brief``: the analyst's brief when fresh (< 6 h); its prose
    replaces the data summary, never the numbers, while ``session_summary.freshness`` reads ``fresh``.
    ``today.analyst_at``, ``analyst_freshness`` and ``analyst_applies_to_session`` describe it either way. ``answer`` is
    computed from the data alone. ``today.analyst_superseded`` reads ``plan_events`` (a live read: ``lab.core.activity``) and
    ``score_history`` (a live read records its scores in ``_SCORE_LOG``); a read from given inputs or offline uses
    neither unless passed."""
    now = now or datetime.now(timezone.utc)
    # a live read gathers its own inputs (``live`` below is the quotes dict)
    live_read = inputs is None and not offline
    inputs = inputs if inputs is not None else ({} if offline else gather(now, extra=plan_etfs(plan)))
    errors = []
    bars, live = inputs.get('bars') or {}, inputs.get('live') or {}
    try:
        vix = vix_gauge(inputs.get('vix_history') or {}, inputs.get('vix_quotes') or {}, now)
    except Exception as e:
        vix = None
        errors.append(f'vix: {type(e).__name__}')
    feed = inputs.get('bar_feed')
    try:
        comps = components(bars, live, vix, now, feed)
    except Exception as e:
        comps = []
        errors.append(f'components: {type(e).__name__}')
    try:
        prev = previous_score(inputs, comps, now, feed)
    except Exception as e:
        prev = {'score': None, 'label': None, 'session': None, 'reason': f'not computed: {type(e).__name__}'}
        errors.append(f'score_prev: {type(e).__name__}')
    s, label = score(comps, prev_label=prev.get('label'))
    for c in comps:  # #122 item 4: whether each component counts in the score, and why not
        note = score_gate(c)
        c['in_score'] = s is not None and note is None
        c['score_note'] = note or (None if s is not None else 'no score: fewer than 3 components are current')
    recon = reconcile(comps, s)  # critic round 1: each counted component's points, so nobody recomputes the score
    fg = inputs.get('fear_greed') or {}
    internal = ('series', 'term_series', 'inputs', 'source')
    gauges = {'vix': {k: v for k, v in vix.items() if k not in internal} if vix else None,
              'fear_greed': {'stocks': fg.get('stocks'), 'crypto': fg.get('crypto')}}
    gauge_metrics = gauge_provenance(vix, fg, now)
    vix_fields = gauge_metrics.pop('vix_fields')
    fresh = gauge_freshness(vix, fg, gauge_metrics)
    if gauges['vix']:
        gauges['vix']['metric'] = gauge_metrics['vix']  # the level; every field's own block in ``metrics``
        gauges['vix']['metrics'] = vix_fields
        gauges['vix'].update(meaning=MEANING['vix'], freshness=fresh.get('vix'))
    for k in ('stocks', 'crypto'):
        if isinstance(gauges['fear_greed'][k], dict):
            # sentiment is context only: shown with its meaning and freshness, never scored, never an order input
            gauges['fear_greed'][k] = {**gauges['fear_greed'][k], 'metric': gauge_metrics[f'fear_greed_{k}'],
                                       'meaning': MEANING[f'fear_greed_{k}'], 'freshness': fresh.get(f'fear_greed_{k}'),
                                       'reads': sentiment_read(gauges['fear_greed'][k].get('label')), 'scored': False,
                                       'order_input': False}
    gauges['metrics'] = gauge_metrics  # every gauge's block, also when the gauge itself is null (status 'missing')
    gauges.update(computed_at=_iso(now), descriptive=True, order_input=False)
    try:  # the sentiment analyst (lab.desk.sentiment): moods in words with their readings; context only, never an order input
        from lab.desk import sentiment
        senti = sentiment.read(comps, vix, fg, sentiment.history() if live_read else inputs.get('sentiment_history'), now)
        mood_view = sentiment.mood(senti, account if isinstance(account, dict) else None)
    except Exception as e:
        senti = mood_view = None
        errors.append(f'sentiment: {type(e).__name__}')
    try:  # each held stock or ETF's move split into market factors and its own (lab.desk.attribution)
        from lab.desk import attribution
        held_moves = attribution.moves(account if isinstance(account, dict) else None, bars, live)
    except Exception as e:
        held_moves = []
        errors.append(f'attribution: {type(e).__name__}')
    score_block = score_metric(comps, s, now)
    agree = agreement(label if s is not None else None, comps, gauges)
    positions = positions_by_symbol(account or {})
    preview = plan if isinstance(plan, dict) and plan.get('status') == 'preview' else {}
    orders, crypto_down = planned_orders(preview), crypto_unavailable(preview) is not None
    r = rules()
    # the rows are ASSETS plus the plan's ETFs; a sleeve whose plan covers a symbol trades it (``signals.traded_by``)
    # even when the registry is unreadable
    covered = plan_sleeves(plan)
    known = r.get('universe') or {}
    r = {**r, 'universe': {s: sorted(set(known.get(s, [])) | set(covered.get(s, []))) for s in set(known) | set(covered)}}
    leanings = []
    for asset, symbol, name, universe in leaning_universe(plan):
        try:
            row = leaning(asset, symbol, name, bars, live, r, bot_side(symbol, positions, orders, now, crypto_down), now, feed)
            leanings.append({**row, 'universe': universe, 'plan_sleeves': covered.get(symbol, [])})
        except Exception as e:
            errors.append(f'leaning {asset}: {type(e).__name__}')
    try:
        plan_rows = bot_plan(plan, account, kalshi, hedge, scorecards, ideas, now)
    except Exception as e:
        plan_rows = []
        errors.append(f'bot_plan: {type(e).__name__}')
    held = set(positions)
    # stories ranked by what the book holds, near-duplicates clustered
    news = top_news(intel or {}, held, account=account_read(account), now=now)
    preview = plan if isinstance(plan, dict) else None
    try:  # critic round 3, rank 20: hits on our holdings and the bot sessions near each release
        cats = catalysts(intel or {}, now, account=account if isinstance(account, dict) else None, plan=preview)
    except Exception as e:
        cats = catalysts(intel or {}, now)
        errors.append(f'catalyst hits: {type(e).__name__}')
    headline, summary = summarize({'label': label if s is not None else None, 'score': s, 'components': comps,
                                   'metric': score_block, 'agreement': agree}, gauges, leanings, plan_rows, cats, news, intel or {},
                                  preview=plan if isinstance(plan, dict) else None, now=now,
                                  account=account if isinstance(account, dict) else None)
    score_change = s - prev['score'] if s is not None and prev['score'] is not None else None
    try:  # critic round 2, rank 8: the deterministic answer line, from the served facts above (never the analyst's prose)
        answer = market_answer({'label': label if s is not None else 'unknown', 'score': s, 'score_change': score_change,
                                'score_prev_session': prev['session']}, leanings, plan if isinstance(plan, dict) else None,
                               cats, bars, now, account=account if isinstance(account, dict) else None)
    except Exception as e:
        answer = {'clauses': [], 'text': ''}
        errors.append(f'answer: {type(e).__name__}')
    try:  # critic round 3, ranks 27 and 31: the next orders by session with each one's time, and the summary's plan clause
        acct = account if isinstance(account, dict) else None
        groups, clause = next_orders(preview, now, acct), plan_clause(plan_rows, preview, now, acct)
    except Exception as e:
        groups, clause = [], None
        errors.append(f'next_orders: {type(e).__name__}')
    today = {'headline': headline, 'summary': summary, 'source': 'data', 'leanings': leanings, 'bot_plan': plan_rows,
             'catalysts': cats, 'top_news': news, 'next_orders': groups, 'plan_clause': clause,
             'leanings_note': "Direction = the bot's own trend rules (price vs its moving average with the live sleeves' band, and "
                              "time-series momentum) on completed daily closes through each row's signal_session; the unfinished "
                              "session never counts. Confidence = how clearly they agree, not the odds of today's close; trend "
                              "rules are right on only about half of single days. today_pct is the latest move: intraday "
                              "(today_basis 'intraday', not part of the signal) while its session is open, then the last "
                              "completed session's move ('session': for ETFs on the daily bars' consolidated-tape closes, "
                              "the bars the chart reads, once they hold the session; until then on IEX's regular-session "
                              "closes, IEX's last regular-hours trades and a few basis points off the official closes, or "
                              "to a trade from its last half hour; today_metric.source names the feed); a trade printed outside regular hours (post-market, pre-market, a "
                              "weekend or holiday stamp) is 'extended', and a price from before the last completed "
                              "session's close (an older session, or a price a snapshot fetched before the close still "
                              "serves after it) is 'stale', never the signal or today's move. today_metric.status judges "
                              "the move's own input whatever its basis (e.g. a close a snapshot stuck since yesterday still "
                              "serves reads stale); the headline and the brief show a move only when it is ok and the "
                              "basis is not 'stale'. today_against flags a move of more than one daily range against the "
                              "lean, beside the signal, never in it. The signal's newest session uses the same proxy close "
                              "until its official daily bar arrives (why says so). ETFs follow the NYSE calendar and crypto "
                              "the UTC day, so their signal_session can differ (crypto trades at weekends). The rows are the "
                              "tracked cross-asset set (universe 'tracked') and every ETF the live sleeves' next-session "
                              "plan covers (universe 'sleeve'); plan_sleeves names the plan's sleeves that cover a row and "
                              "signals.traded_by the live sleeves that trade it. today_pct is served at 4 decimals: round it "
                              "once, half away from zero, as the read's own prose does."}
    if isinstance(brief, dict) and brief.get('source') == 'analyst' and brief.get('headline'):
        # The brief's session-aware freshness, as ``session_summary`` judges it: a brief written in regular hours reads
        # 'pre_close' once the session closed, and then (or when stale or untrusted) its prose no longer replaces the
        # data headline.
        from lab.desk import session_summary  # it imports this module
        accepted = session_summary.when(brief.get('at'))
        brief_fresh = session_summary.freshness(accepted, now)
        today.update(analyst_at=brief.get('at'), analyst_freshness=brief_fresh,
                     analyst_applies_to_session=session_summary.brief_session(accepted) if brief_fresh != 'unknown' else None)
        try:  # critic round 3, rank 14: a plan or regime change after the brief supersedes it (its freshness is unchanged)
            events = plan_events if plan_events is not None else (_recent_plan_events() if live_read else [])
            history = score_history if score_history is not None else (list(_score_log()) if live_read else [])
            today['analyst_superseded'] = analyst_superseded(brief.get('at'), preview, events, s, history)
            today['analyst_regime'] = analyst_regime(brief.get('at'), s, history, now)
        except Exception as e:
            today['analyst_superseded'] = today['analyst_regime'] = None
            errors.append(f'analyst_superseded: {type(e).__name__}')
        if brief_fresh == 'fresh':  # not 'pre_close' or 'stale', nor 'unknown' (an acceptance time that is missing or ahead)
            prose = brief.get('summary') or ' '.join(f"{p.get('title')}: {p.get('detail')}".strip(': ')
                                                     for p in (brief.get('points') or [])[:3] if isinstance(p, dict))
            today.update(headline=brief['headline'], summary=prose or summary, source='analyst', data_headline=headline,
                         data_summary=summary)
    status = source_status()
    st = lambda key: {'error': '; '.join(f"{k.split(':')[-1] if ':' in k else k}: {v['error']}" for k, v in status.items()
                                         if (k == key or k.startswith(key + ':')) and v.get('error')) or None}
    as_of_bars = max((rows[-1]['d'] for rows in bars.values() if rows), default=None)
    try:
        # the error of the months this read serves (treasury_curve), never one it no longer reads
        tsy = inputs.get('rates')
        rates = rates_view(tsy, now, (tsy.get('retrieval_error') if isinstance(tsy, dict) else
                                      st(f"treasury:{now.astimezone(NY).strftime('%Y%m')}").get('error')))
    except Exception as e:
        rates = rates_view(None, now, f'{type(e).__name__}')
        errors.append(f'rates: {type(e).__name__}')
    sources = [
        {'name': 'CBOE VIX, VIX9D, VIX3M daily history', 'url': CBOE_HISTORY.format('VIX'),
         'as_of': (inputs.get('vix_history') or {}).get('VIX', [[None]])[-1][0], 'ok': bool(inputs.get('vix_history')), 'error': st('cboe_history').get('error')},
        {'name': 'CBOE delayed quotes (about 15 min)', 'url': CBOE_QUOTE.format('VIX'),
         'as_of': ((inputs.get('vix_quotes') or {}).get('VIX') or {}).get('at'), 'ok': bool(inputs.get('vix_quotes')), 'error': st('cboe_quotes').get('error')},
        {'name': 'Crypto Fear & Greed (alternative.me)', 'url': FNG_CRYPTO, 'as_of': (fg.get('crypto') or {}).get('as_of'),
         'ok': bool(fg.get('crypto')), 'error': st('fng_crypto').get('error')},
        {'name': 'CNN Fear & Greed (unofficial endpoint)', 'url': FNG_STOCKS, 'as_of': (fg.get('stocks') or {}).get('as_of'),
         'ok': bool(fg.get('stocks')), 'error': st('fng_stocks').get('error')},
        {'name': 'Alpaca daily bars (SIP history)', 'url': f'{ALPACA_DATA}/v2/stocks/bars', 'as_of': as_of_bars, 'ok': bool(bars),
         'error': st('alpaca_bars').get('error')},
        {'name': 'Alpaca snapshots (IEX, crypto)', 'url': f'{ALPACA_DATA}/v2/stocks/snapshots',
         'as_of': max((v.get('at') or '' for v in live.values()), default=None) or None, 'ok': bool(live), 'error': st('alpaca_snapshots').get('error')},
        {'name': 'Alpaca news (Benzinga) and Kalshi macro calendar, via the intel job', 'url': None, 'as_of': (intel or {}).get('at'),
         'ok': bool(intel and not (intel or {}).get('error')), 'error': (intel or {}).get('error')},
        {'name': 'U.S. Treasury Daily Treasury Par Yield Curve Rates (official, end of day)', 'url': rates['source_url'],
         'as_of': rates['as_of'], 'ok': rates['status'] in ('ok', 'stale'), 'error': rates['error']},
        {'name': "The bot's next-session preview", 'url': None, 'as_of': (plan or {}).get('computed_at') if isinstance(plan, dict) else None,
         'ok': isinstance(plan, dict) and plan.get('status') == 'preview', 'error': None},
    ]
    sector_rows = sectors(bars, now, feed, live=live)
    # each source's own freshness where judged (additive; ``ok`` stays whether the fetch answered)
    judged = {'CBOE VIX, VIX9D, VIX3M daily history': datum_status(datum('VIX:close', 'session', 'nyse', (inputs.get('vix_history') or {}).get('VIX', [[None]])[-1][0]), now)
              if (inputs.get('vix_history') or {}).get('VIX') else None,
              'CBOE delayed quotes (about 15 min)': (fresh.get('vix') or {}).get('status') if vix and vix.get('source') == 'cboe-delayed' else None,
              'Crypto Fear & Greed (alternative.me)': gauge_metrics['fear_greed_crypto']['status'] if fg.get('crypto') else None,
              'CNN Fear & Greed (unofficial endpoint)': gauge_metrics['fear_greed_stocks']['status'] if fg.get('stocks') else None,
              'Alpaca daily bars (SIP history)': worst(datum_status(bar_datum(bars, x), now) for x in STOCKS + CRYPTO) if bars else None}
    for src in sources:
        if src['name'].startswith('U.S. Treasury'):
            src['freshness'] = rates['status'] if rates['status'] in ('ok', 'stale') else None
        else:
            src['freshness'] = judged.get(src['name'])
    series = score_series(score_history if score_history is not None else (list(_score_log()) if live_read else []), now, s)
    if live_read and s is not None:
        _record_score(now, s)
    return {'at': _iso(now),
            # without a score the label is 'unknown', never 'neutral'
            'regime': {'label': label if s is not None else 'unknown', 'score': s, 'components': comps,
                       'method': 'equal-weighted mean of clipped z-scores of the current components (no fitted weights; a '
                                 'stale or missing component is left out); see lab/desk/regime.py',
                       # context, never an order input: the live sleeves trade on their own rules (lab.trading.live)
                       'descriptive': True, 'order_input': False, 'metric': score_block,
                       # additive: compute time apart from observation times, coverage, agreement
                       'computed_at': _iso(now), 'observed_newest': score_block.get('observed_newest'),
                       'observed_oldest': score_block.get('observed_oldest'),
                       'freshness': freshness(score_block, score_period(score_block, now), regime_note(score_block, s)),
                       'agreement': agree,
                       # additive: how the score is made (``reconcile``) and the prior session's score
                       # (``previous_score``)
                       **recon, 'score_prev': prev['score'], 'score_prev_label': prev['label'],
                       'score_prev_session': prev['session'], 'score_prev_reason': prev['reason'],
                       'score_change': score_change, 'score_history': series},
            'answer': answer, 'gauges': gauges, 'today': today, 'sectors': sector_rows,
            'sectors_meta': sectors_meta(sector_rows, now, feed, next(reversed(sector_closes(bars, live, 'SPY', now)[0]), None)),
            'rates': rates, 'sources': sources, 'sentiment': senti, 'mood': mood_view, 'held_moves': held_moves,
            **({'errors': errors} if errors else {})}


LEAN_MOVE_NOTES = {'intraday': 'unfinished session; not part of the signal',
                   'extended': 'printed outside regular hours; not part of the signal'}


def move_shown(x: dict) -> bool:
    """Whether ``today_pct`` may show as latest: ``today_basis`` not ``'stale'`` and ``today_metric`` ``ok``."""
    return (x.get('today_pct') is not None and x.get('today_basis') != 'stale'
            and (x.get('today_metric') or {}).get('status') == 'ok')


def _lean_fact(x: dict) -> dict:
    """One leaning for the brief: the signal on completed closes (``signal_session``; 'etf' on the NYSE calendar,
    'crypto' on the UTC day), and today's move only as a separate labelled value (``intraday`` or ``extended``), never
    when it is a completed close, a stale price or not ``move_shown``."""
    sym = x.get('symbol')
    out = {'asset': x['asset'], 'asset_class': ('crypto' if '/' in sym else 'etf') if sym else None,
           'direction': x['direction'], 'confidence': x['confidence'], 'bot': x.get('bot'),
           'signal_session': x.get('signal_session')}
    basis = x.get('today_basis')
    if basis in LEAN_MOVE_NOTES and move_shown(x):
        out[basis] = {'today_pct': x['today_pct'], 'against_lean': bool(x.get('today_against')), 'note': LEAN_MOVE_NOTES[basis]}
    return out


def _sentiment_brief(s):
    from lab.desk import sentiment
    return sentiment.brief(s)


def brief_facts(read: dict | None) -> dict | None:
    """Compact market-read facts for the desk brief (both writers)."""
    if not isinstance(read, dict):
        return None
    reg, today, g = read.get('regime') or {}, read.get('today') or {}, read.get('gauges') or {}
    fg = g.get('fear_greed') or {}
    status = lambda x: ((x or {}).get('freshness') or {}).get('status')  # #122: a stale gauge is never quoted as current
    return {'regime': {'label': reg.get('label'), 'score': reg.get('score'),
                       'components': [{'name': c['name'], 'read': c['read'], 'why': c['why'],
                                       **({'in_score': c['in_score']} if 'in_score' in c else {})} for c in reg.get('components') or []]},
            'vix': ({**{k: (g.get('vix') or {}).get(k) for k in ('level', 'change', 'pct_1y', 'curve', 'as_of')}, 'status': status(g.get('vix'))}
                    if g.get('vix') else None),
            'fear_greed': {k: {'value': v.get('value'), 'label': v.get('label'), 'status': status(v)} for k, v in fg.items() if isinstance(v, dict)},
            # the sentiment analyst's moods and readings (lab.desk.sentiment); the fear & greed values above are its cross-check
            'sentiment': _sentiment_brief(read.get('sentiment')),
            'held_moves': [m['text'] for m in read.get('held_moves') or []],
            'sectors': sector_brief(read.get('sectors')),
            'leanings': [_lean_fact(x) for x in today.get('leanings') or []],
            # a preview row on an unfinished UTC bar stays marked (no writer reports its stop as fired); each row keeps
            # its ISO time
            'bot_plan': [{**{k: p.get(k) for k in ('venue', 'action', 'symbol', 'when', 'at')},
                          **({'provisional': True} if p.get('provisional') else {})} for p in (today.get('bot_plan') or [])[:12]],
            'answer': [c.get('text') for c in ((read.get('answer') or {}).get('clauses') or []) if isinstance(c, dict)],
            # the next orders by session and the summary's plan clause, the one rule both briefs state the plan by
            'next_orders': [{k: g.get(k) for k in ('session', 'at', 'when', 'count', 'provisional', 'text')}
                            for g in (today.get('next_orders') or []) if isinstance(g, dict)],
            'plan_clause': today.get('plan_clause')}

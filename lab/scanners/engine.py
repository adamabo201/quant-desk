"""24/7 opportunity scanners with shadow trades and self-scoring.

Every scanner records *signals* (what it would trade, at what price, and why) in
SQLite. Signals are resolved when the market settles or the horizon passes, and
per-scanner scorecards decide a status mechanically:

    incubating  fewer than MIN_RESOLVED resolved independent events
    promising   net P&L after fees > 0 and t >= 2 (eligible for demo execution)
    failing     net P&L after fees < 0 and t <= -1
    inconclusive otherwise

Scanners
Stopped on 2026-11-22 (owner, simplify step 13, ``docs/decisions/LEDGER.md``): ``crypto_fair``, ``asset_fair``,
``weather_fair`` and ``news_drift`` no longer scan. Their stored signals still settle (``resolve``), their scorecards
still read, and their studies and results stay; the entries below describe what they did.
* ``crypto_fair``: Kalshi hourly BTC/ETH above/below and range markets priced from
  Coinbase spot and realized volatility. It also records calibration snapshots so the
  volatility window (1h/6h/24h) is chosen by past Brier score on settled markets
  (self-improvement with no look-ahead). Shadow-only since 2026-09-26 (``paper_book.EARN_FIRST``): on
  production Kalshi data its theta = 0.03 rule lost 4.1c/contract on the holdout (event t = -6.3) and
  Kalshi's mid beat the model on Brier (``lab/results/kalshi_crypto_vol.md``, research/cross-venue-edges).
* ``asset_fair``: the same model on Kalshi's S&P 500 and Nasdaq-100 (hourly and daily), gold (daily and
  weekly) and WTI crude (daily) markets: the settlement value is estimated as an Alpaca proxy (SPY, QQQ,
  PAXG, USO) times the ratio at the series' last settlement, volatility from the proxy's 5-minute
  returns or the implied-volatility index, window chosen by Brier per underlying. Hourly index series
  run in the fast cycle during US hours; everything in the full cycle. Shadow-only since 2026-09-26
  (``paper_book.EARN_FIRST``, user decision): WTI and weekly gold, the series whose study
  (``lab/research/studies/kalshi_assets.py``) was not negative (then ``paper_book.ASSET_TRADE_SERIES``), lost 7.6c/contract
  forward (t = -2.57, 10 events). They trade again only once asset_fair's own scorecard is promising.
* ``range_arb``: buying every outcome of a mutually exclusive range event for less
  than $1 after fees (or selling all for more than $1).
* ``news_drift``: does headline sentiment predict the next hour's move after costs?
* ``cross_venue``: Kalshi vs the same question on Polymarket (mapped in forecasts.json);
  shadow-trades Kalshi toward the other venue's price when they differ by more than fees + 3c.
* ``weather_fair``: Kalshi daily-high brackets (KXHIGH*) priced from the NWS point forecast for the
  settlement station (``lab.predmarkets.weather``) and a per-station error model, 22:00-24:00 local on the eve
  of the climate day. Shadow-only (``paper_book.EARN_FIRST``); study: ``lab/research/studies/kalshi_weather_nws.py``.
* ``event_consensus``: Kalshi games (NFL, college football, MLB, NBA, NHL, WNBA, college
  basketball, ATP, WTA) matched automatically to the same game on Polymarket (league, date and
  both participants, see ``lab.predmarkets.event_match``); shadow-trades Kalshi toward Polymarket's mid (and
  de-vigged sharp sportsbooks when ODDS_API_KEY is set) before the start, when the gap exceeds
  the stressed fee + 3c. Study: ``lab/research/studies/kalshi_polymarket.py``.
* ``ai_forecast``: probabilities set by an AI analyst in ``lab/forecasts/forecasts.json``
  (thesis + sources, maintained by a scheduled research session). Marked against the
  market every scan, shadow-traded only when the price is outside the forecast's own
  band by more than fees, and scored against the market (Brier) at settlement. Every
  mark freezes its ``version``, ``method`` and market ``benchmark`` at mark time
  (SYNC-20260926-C21, #122). ``version`` is forecast-local (either the forecast's own
  tag or derived from its own ``updated_at``/probability, see ``_version``), not a cohort
  id shared across producers: two methods can independently stamp the same tag (e.g. both
  a curated and an analyst forecast tagged ``v1``), so ``scorecards()['ai_vs_market']['by_version']``
  (``version_scorecard``) groups by the exact ``(version, method)`` pair, reports both, and
  scores each group with event-grouped N. Marks from before this shipped have no ``method``
  and score together as ``legacy/unversioned`` (never rewritten or backfilled), whatever
  their ``version`` tag says. The top-level ``ai_vs_market`` and ``by_author`` Briers, by
  contrast, are row-weighted (averaged per settled forecast row/mark, not per Kalshi event);
  they report ``n_events`` alongside ``n`` rather than implying event-balance from ``n`` alone.

Market data is Kalshi *production* public data (read-only) plus Coinbase and Alpaca;
nothing here places orders itself. Each cycle's Kalshi signals go to the real demo account
(``lab.predmarkets.kalshi_trader``) and to a simulation against production depth (``lab.predmarkets.paper_book``).
"""
from __future__ import annotations

import contextlib
import gzip
import json
import math
import os
import re
import sqlite3
import statistics
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, time as dtime, timedelta, timezone
from pathlib import Path
from statistics import NormalDist
from zoneinfo import ZoneInfo

from lab.trading import safety
from lab.core import activity, sessions
from lab.core.clock import now as _now
from lab.data.loaders import ROOT
from lab.predmarkets.kalshi_account import fee
from lab.calendars.nyse import HOLIDAYS
from lab.paths import FORECASTS as FORECASTS_DIR

DB = Path(os.environ.get('LAB_LIVE_DIR', ROOT / 'data' / 'live')) / 'scanners.sqlite'
KALSHI = 'https://api.elections.kalshi.com/trade-api/v2'
COINBASE = 'https://api.exchange.coinbase.com'
N = NormalDist()
MIN_RESOLVED = 50
# The scanners that no longer scan, with the decision that stopped them (module doc; ``lab.desk.sleeves`` reads it).
STOPPED = dict.fromkeys(('crypto_fair', 'asset_fair', 'weather_fair', 'news_drift'), {
    'decided': '2026-11-22', 'by': 'user',
    'reason': 'stopped scanning (simplify step 13); its stored signals still settle and its scorecard still reads'})
ASSET_EARLY_STOP = 20  # settled events after which a losing asset_fair demo series stops (see gates)
EDGE = 0.03                     # required model edge after fees, per contract
PARITY_MIN_NET_EDGE = 0.025      # minimum net edge after stressed fees for cross-venue parity arb (Kalshi vs Polymarket)
VOL_WINDOWS = {'1h': 12, '6h': 72, '24h': 288}  # 5-minute bars
RANGE_SERIES = ['KXBTC', 'KXETH', 'KXINX', 'KXNASDAQ100', 'KXHIGHNY', 'KXHIGHCHI', 'KXHIGHMIA', 'KXHIGHAUS', 'KXHIGHLAX', 'KXHIGHDEN']
NEWS_SYMBOLS = {'BTCUSD': 'BTC-USD', 'ETHUSD': 'ETH-USD', 'SOLUSD': 'SOL-USD', 'SPY': None, 'QQQ': None, 'NVDA': None,
                'AAPL': None, 'MSFT': None, 'TSLA': None, 'AMZN': None, 'META': None, 'GOOGL': None}
# Re-entrant: run_all holds it and calls _db(), which takes it again to create the schema on a fresh volume (#2123)
_lock = threading.RLock()


# ------------------------------------------------------------------ storage

def _init_schema(con: sqlite3.Connection) -> None:
    con.executescript('''
        CREATE TABLE IF NOT EXISTS signals(id TEXT PRIMARY KEY, scanner TEXT, created_at TEXT, market TEXT,
            close_at TEXT, side TEXT, price REAL, fee REAL, model_p REAL, market_p REAL, edge REAL, meta TEXT,
            resolved_at TEXT, outcome REAL, pnl REAL);
        CREATE INDEX IF NOT EXISTS signals_open ON signals(scanner, resolved_at);
        CREATE TABLE IF NOT EXISTS calibration(ticker TEXT, window TEXT, created_at TEXT, close_at TEXT,
            model_p REAL, market_p REAL, outcome REAL, PRIMARY KEY(ticker, window));
        CREATE TABLE IF NOT EXISTS seen(key TEXT PRIMARY KEY, at TEXT);
        CREATE TABLE IF NOT EXISTS forecast_marks(forecast_id TEXT, version TEXT, market TEXT, at TEXT,
            ai_p REAL, low REAL, high REAL, bid REAL, ask REAL, last REAL);
        CREATE INDEX IF NOT EXISTS marks_forecast ON forecast_marks(forecast_id, at);
        -- /api/desk's events board (lab.marketdata.board.events) reads the last hours by time: without this it scanned
        -- the whole table on every request, holding a read lock the scanners' writes wait on (#67)
        CREATE INDEX IF NOT EXISTS marks_at ON forecast_marks(at);
        CREATE TABLE IF NOT EXISTS forecast_outcomes(forecast_id TEXT PRIMARY KEY, market TEXT, resolved_at TEXT,
            outcome REAL, ai_p REAL, market_p REAL);
        CREATE TABLE IF NOT EXISTS headlines(id TEXT PRIMARY KEY, at TEXT, headline TEXT, source TEXT, url TEXT,
            symbols TEXT, sentiment REAL);
        CREATE TABLE IF NOT EXISTS asset_calibration(ticker TEXT, window TEXT, underlying TEXT, created_at TEXT,
            close_at TEXT, model_p REAL, market_p REAL, spread REAL, outcome REAL, PRIMARY KEY(ticker, window));
        CREATE TABLE IF NOT EXISTS stops(gate TEXT PRIMARY KEY, at TEXT, reason TEXT);
    ''')
    cols = {r[1] for r in con.execute('PRAGMA table_info(calibration)')}
    if 'spread' not in cols:  # v2: keep the quoted spread so model-vs-market comparisons are fair
        con.execute('ALTER TABLE calibration ADD COLUMN spread REAL')
    if 'ext_p' not in {r[1] for r in con.execute('PRAGMA table_info(forecast_marks)')}:  # v3: external benchmark
        con.execute('ALTER TABLE forecast_marks ADD COLUMN ext_p REAL')
    if 'ext_p' not in {r[1] for r in con.execute('PRAGMA table_info(forecast_outcomes)')}:
        con.execute('ALTER TABLE forecast_outcomes ADD COLUMN ext_p REAL')
    if 'method' not in {r[1] for r in con.execute('PRAGMA table_info(forecast_marks)')}:
        # v4: frozen provenance (SYNC-20260926-C21, #122). ``method`` names how the probability was produced
        # (see AI_AUTHORS); ``benchmark_p``/``benchmark_as_of`` freeze the market price used as the Brier
        # baseline at mark time. A mark written before this shipped has method IS NULL and scores as
        # legacy/unversioned (version_scorecard): never rewritten or backfilled.
        con.execute('ALTER TABLE forecast_marks ADD COLUMN method TEXT')
        con.execute('ALTER TABLE forecast_marks ADD COLUMN benchmark_p REAL')
        con.execute('ALTER TABLE forecast_marks ADD COLUMN benchmark_as_of TEXT')
    if 'market_metadata_updated_at' not in {r[1] for r in con.execute('PRAGMA table_info(forecast_marks)')}:
        # v5 (#198 follow-up): Kalshi's market ``updated_time``, kept as its own field. Kalshi documents it as a
        # metadata/non-trading change time, so it is never a quote time; ``benchmark_as_of`` stays the scan time.
        con.execute('ALTER TABLE forecast_marks ADD COLUMN market_metadata_updated_at TEXT')
    if 'method' not in {r[1] for r in con.execute('PRAGMA table_info(forecast_outcomes)')}:
        # The version/method that produced the last mark scored at settlement, copied from forecast_marks.
        con.execute('ALTER TABLE forecast_outcomes ADD COLUMN version TEXT')
        con.execute('ALTER TABLE forecast_outcomes ADD COLUMN method TEXT')


def _db() -> sqlite3.Connection:
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        con.execute('PRAGMA journal_mode=WAL')
        con.execute('PRAGMA busy_timeout=10000')
    except Exception:
        pass
    has_signals = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='signals' LIMIT 1").fetchone()
    if not has_signals:
        with _lock:
            if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='signals' LIMIT 1").fetchone():
                _init_schema(con)
    # Until 2026-10-21 ``resolve`` could write the string DEAD as a forecast's outcome (a voided market scored as
    # settled); such a row is not a result and would break the Brier sums, so it leaves at open.
    has_outcomes = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='forecast_outcomes' LIMIT 1").fetchone()
    if has_outcomes and con.execute("SELECT 1 FROM forecast_outcomes WHERE typeof(outcome) = 'text' LIMIT 1").fetchone():  # a read: no lock
        con.execute("DELETE FROM forecast_outcomes WHERE typeof(outcome) = 'text'")
        con.commit()
    return con


_cycle_cache: dict | None = None


def _get(url: str, headers: dict | None = None, timeout: int = 20):
    req = urllib.request.Request(url, headers={'User-Agent': 'research-desk/scanner', **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


@contextlib.contextmanager
def _cycle_scope():
    global _cycle_cache
    _cycle_cache = {}
    try:
        yield
    finally:
        _cycle_cache = None


def _cycle_get(url: str, headers: dict | None = None):
    if _cycle_cache is not None:
        key = (url, tuple(sorted(headers.items())) if headers else None)
        if key in _cycle_cache:
            return _cycle_cache[key]
        res = _get(url, headers) if headers is not None else _get(url)
        _cycle_cache[key] = res
        return res
    return _get(url, headers) if headers is not None else _get(url)


def _iso(t: datetime) -> str:
    return t.isoformat(timespec='seconds')


def _parse(s: str) -> datetime:
    return datetime.fromisoformat(s.replace('Z', '+00:00'))


def _record(con, scanner, market, close_at, side, price, fee_, model_p, market_p, edge, meta) -> dict:
    meta = {**meta, 'session': sessions.label()}  # scorecards break results down by trading session
    row = dict(id=str(uuid.uuid4()), scanner=scanner, created_at=_iso(_now()), market=market, close_at=close_at,
               side=side, price=price, fee=fee_, model_p=model_p, market_p=market_p, edge=edge, meta=json.dumps(meta))
    con.execute('INSERT INTO signals(id,scanner,created_at,market,close_at,side,price,fee,model_p,market_p,edge,meta) '
                'VALUES(:id,:scanner,:created_at,:market,:close_at,:side,:price,:fee,:model_p,:market_p,:edge,:meta)', row)
    return row


def _once(con, key: str) -> bool:
    """True the first time a key is seen (one signal per market per scanner)."""
    try:
        con.execute('INSERT INTO seen VALUES(?,?)', (key, _iso(_now())))
        return True
    except sqlite3.IntegrityError:
        return False


def _seen(con, key: str) -> bool:
    """True when ``_once`` has already taken ``key``."""
    return con.execute('SELECT 1 FROM seen WHERE key=?', (key,)).fetchone() is not None


# ------------------------------------------------------------------ crypto fair value (the perps hedge; crypto_fair stopped 2026-11-22)

SPOT_EXCHANGES = ('coinbase', 'kraken', 'bitstamp', 'gemini')  # BRTI constituent venues


# Public last-trade tickers of the CF Benchmarks constituent venues (BRTI/ERTI settle Kalshi's
# crypto markets). Plain HTTP instead of ccxt: ccxt loaded every market on four exchanges
# (~130 MB of RAM) to read two prices.
TICKERS = {
    'coinbase': ('https://api.exchange.coinbase.com/products/{p}/ticker', lambda b, p: b['price']),
    'kraken': ('https://api.kraken.com/0/public/Ticker?pair={k}', lambda b, p: next(iter(b['result'].values()))['c'][0]),
    'bitstamp': ('https://www.bitstamp.net/api/v2/ticker/{s}/', lambda b, p: b['last']),
    'gemini': ('https://api.gemini.com/v1/pubticker/{s}', lambda b, p: b['last']),
}


def _spot(product: str) -> float:
    """Median last price across CF Benchmarks constituent exchanges, a closer proxy for the
    BRTI/ERTI settlement index than any single venue. Falls back to Coinbase alone."""
    from concurrent.futures import ThreadPoolExecutor
    base = product.split('-')[0]
    names = {'p': product, 'k': ('XBT' if base == 'BTC' else base) + 'USD', 's': base.lower() + 'usd'}

    def last(venue):
        url, pick = TICKERS[venue]
        try:
            return float(pick(_get(url.format(**names), timeout=8), product))
        except Exception:
            return None
    with ThreadPoolExecutor(len(TICKERS)) as pool:
        prices = [x for x in pool.map(last, TICKERS) if x]
    return statistics.median(prices) if len(prices) >= 2 else float(_get(f'{COINBASE}/products/{product}/ticker')['price'])


def _garch_sigma_per_minute(rets: list[float], horizon_steps: int = 12) -> float | None:
    """GARCH(1,1) forecast of average 5-minute volatility over the next hour, per minute.
    The challenger to rolling windows: it reacts to volatility clustering, and is adopted
    only if it wins the calibration competition on settled markets.

    Fitted by Gaussian maximum likelihood over a grid of (alpha, beta) with variance
    targeting (omega = var * (1 - alpha - beta)), all grid points at once in numpy. This
    replaces the ``arch`` package, which cost ~115 MB of RAM for one small fit."""
    if len(rets) < 200:
        return None
    import numpy as np
    r = np.asarray(rets[-600:], dtype=float) * 1e4  # basis points keep the numbers well scaled
    var = float(r.var())
    if not var > 0:
        return None
    a, b = np.meshgrid(np.linspace(0.01, 0.30, 30), np.linspace(0.50, 0.98, 49))
    a, b = a[a + b < 0.999], b[a + b < 0.999]
    omega = var * (1 - a - b)
    h = np.full(a.shape, var)
    loglik = np.zeros(a.shape)
    for x in r:
        loglik -= np.log(h) + x * x / h
        h = omega + a * x * x + b * h
    i = int(np.argmax(loglik))
    persistence, forecast, total = a[i] + b[i], h[i], 0.0
    for _ in range(horizon_steps):  # mean of the next steps' variance forecasts
        total += forecast
        forecast = omega[i] + persistence * forecast
    variance = total / horizon_steps
    return math.sqrt(variance) / 1e4 / math.sqrt(5) if variance > 0 else None


SCANNER_CACHE_MAX = 128


def _prune_cache(cache: dict, ttl: float, max_size: int = SCANNER_CACHE_MAX, now: float | None = None) -> None:
    """Drop entries older than ttl; if still at or above max_size, drop oldest (FIFO) until < max_size."""
    if now is None:
        now = time.time()
    for k in [k for k, v in cache.items() if (isinstance(v, tuple) and len(v) >= 1 and now - v[0] >= ttl)]:
        cache.pop(k, None)
    while len(cache) >= max_size:
        cache.pop(next(iter(cache)), None)


_VOL_CACHE: dict[str, tuple[float, dict]] = {}
VOL_TTL = 240  # seconds; the inputs are 5-minute candles, so refitting every minute adds nothing


def _vol_per_minute(product: str) -> dict[str, float]:
    hit = _VOL_CACHE.get(product)
    if hit and time.time() - hit[0] < VOL_TTL:
        return hit[1]
    out = _fit_vols(product)
    _prune_cache(_VOL_CACHE, VOL_TTL)
    _VOL_CACHE[product] = (time.time(), out)
    return out


def _fit_vols(product: str) -> dict[str, float]:
    candles = sorted(_get(f'{COINBASE}/products/{product}/candles?granularity=300'), key=lambda c: c[0])
    try:  # a second page of history for the GARCH fit (Coinbase serves 300 candles per request)
        start = datetime.fromtimestamp(candles[0][0] - 300 * 300, timezone.utc).isoformat()
        end = datetime.fromtimestamp(candles[0][0] - 300, timezone.utc).isoformat()
        older = _get(f'{COINBASE}/products/{product}/candles?granularity=300&start={start}&end={end}')
        candles = sorted({c[0]: c for c in older + candles}.values(), key=lambda c: c[0])
    except Exception:
        pass
    closes = [c[4] for c in candles]
    rets = [math.log(b / a) for a, b in zip(closes, closes[1:]) if a > 0 and b > 0]
    out = {}
    for name, n in VOL_WINDOWS.items():
        window = rets[-n:]
        if len(window) >= 6:
            out[name] = statistics.pstdev(window) / math.sqrt(5)
    garch = _garch_sigma_per_minute(rets)
    if garch:
        out['garch'] = garch
    return out


def _prob(market: dict, spot: float, sigma_min: float, minutes: float) -> float | None:
    if sigma_min <= 0 or minutes <= 0:
        return None
    s = sigma_min * math.sqrt(minutes)
    above = lambda k: 1 - N.cdf(math.log(k / spot) / s)
    lo, hi, kind = market.get('floor_strike'), market.get('cap_strike'), market.get('strike_type')
    if kind == 'greater' and lo:
        return above(lo)
    if kind == 'less' and hi:
        return 1 - above(hi)
    if kind == 'between' and lo and hi:
        return above(lo) - above(hi)
    return None


def best_window(con) -> str:
    """Volatility window with the lowest Brier score on settled markets (default 6h)."""
    rows = con.execute('SELECT window, AVG((model_p-outcome)*(model_p-outcome)) b, COUNT(*) n '
                       'FROM calibration WHERE outcome IS NOT NULL GROUP BY window').fetchall()
    scored = [(r['b'], r['window']) for r in rows if r['n'] >= 30]
    return min(scored)[1] if scored else '6h'


# ------------------------------------------------------------------ asset fair value (stock indices, gold, oil)
#
# asset_fair stopped scanning on 2026-11-22 (owner, simplify step 13); its model stays for the study and its
# calibration readout. The crypto model, applied to Kalshi's index, gold and oil markets: the settlement value is
# estimated from a liquid proxy (SPY, QQQ, PAXG, USO on Alpaca) times a ratio taken from the
# series' own last settlement (settled value / proxy price at that minute), so the ratio absorbs
# the ETF's dividends, fees and futures basis. Volatility comes from the proxy's recent 5-minute
# returns (or the matching implied-volatility index), accumulated on a variance clock: regular
# hours plus an overnight jump for exchange-traded proxies, the CME week for gold.
# Study: lab/research/studies/kalshi_assets.py (results/kalshi_assets.md).

NY = ZoneInfo('America/New_York')
ASSET_WINDOWS = {'1h': 12, '1d': 78, '5d': 390}   # 5-minute returns inside sessions (one regular-hours day = 78)
ASSET_MIN_FRACTION = 0.5                           # a window needs at least half its returns
# Overnight jump of each exchange-traded proxy in regular-hours-minute equivalents:
# 390 * var(ln open/prev close) / var(ln close/open), SPY/QQQ/USO daily bars Oct 2024 - Sep 2025
# (before the study window, fixed before any Kalshi price was looked at). Gold's proxy is PAXG, not GLD:
# its next-settlement tracking error was 7 bp median vs 15 bp (GLD closes an hour before the 17:00 fix).
ASSET_UNDERLYINGS = {
    'SPX': {'name': 'S&P 500', 'proxy': 'SPY', 'anchors': ('KXINXU', 'KXINX'), 'clock': 'equity', 'gap': 191.1,
            'implied': '^VIX', 'fresh': 10},
    'NDX': {'name': 'Nasdaq-100', 'proxy': 'QQQ', 'anchors': ('KXNASDAQ100U',), 'clock': 'equity', 'gap': 207.8,
            'implied': '^VXN', 'fresh': 10},
    'GOLD': {'name': 'Gold', 'proxy': 'PAXG/USD', 'anchors': ('KXGOLDD', 'KXGOLDW'), 'clock': 'cme', 'gap': 0.0,
             'implied': '^GVZ', 'fresh': 15},
    'WTI': {'name': 'WTI crude', 'proxy': 'USO', 'anchors': ('KXWTI',), 'clock': 'equity', 'gap': 494.2,
            'implied': '^OVX', 'fresh': 10},
}
ASSET_SERIES = {  # Kalshi series -> underlying; intraday series trade in the last hour before an hourly close
    'KXINXU': {'underlying': 'SPX', 'intraday': True},
    'KXNASDAQ100U': {'underlying': 'NDX', 'intraday': True},
    'KXINX': {'underlying': 'SPX', 'intraday': False},
    'KXWTI': {'underlying': 'WTI', 'intraday': False},
    'KXGOLDD': {'underlying': 'GOLD', 'intraday': False},
    'KXGOLDW': {'underlying': 'GOLD', 'intraday': False},
}
ASSET_DEFAULT_WINDOW = '1d'
US_HOLIDAYS = HOLIDAYS  # NYSE full-day closures (lab/calendars/nyse.py; early closes are treated as full days here)
STRIKE_KINDS = {'greater': 'greater', 'greater_or_equal': 'greater', 'less': 'less', 'less_or_equal': 'less',
                'between': 'between'}


def trading_day(d) -> bool:
    return d.weekday() < 5 and d.isoformat() not in US_HOLIDAYS


def clock_open(clock: str, t: datetime) -> bool:
    """Is the underlying trading at t? Equity: NYSE regular hours. 'cme': Sunday 18:00 to Friday
    17:00 New York time with a daily 17:00-18:00 break (gold and oil futures)."""
    local = t.astimezone(NY)
    hm, wd = local.time(), local.weekday()
    if clock == 'equity':
        return trading_day(local.date()) and dtime(9, 30) <= hm < dtime(16)
    if wd == 5 or (wd == 6 and hm < dtime(18)) or (wd == 4 and hm >= dtime(17)):
        return False
    return not dtime(17) <= hm < dtime(18)


def clock_minutes(clock: str, start: datetime, end: datetime, gap: float = 0.0) -> float:
    """Trading minutes from start to end on the variance clock. Equity: regular-hours minutes on NYSE
    trading days plus ``gap`` minute-equivalents for every opening bell crossed (the overnight jump).
    'cme': every minute of the futures week except the daily 17:00-18:00 break."""
    if end <= start:
        return 0.0
    total, day, last = 0.0, start.astimezone(NY).date() - timedelta(days=1), end.astimezone(NY).date()
    while day <= last:
        if clock == 'equity':
            if trading_day(day):
                o, c = datetime.combine(day, dtime(9, 30), NY), datetime.combine(day, dtime(16), NY)
                total += max(0.0, (min(end, c) - max(start, o)).total_seconds() / 60)
                if start < o <= end:
                    total += gap
        elif day.weekday() in (6, 0, 1, 2, 3):  # sessions open 18:00 Sunday-Thursday, close 17:00 the next day
            o, c = datetime.combine(day, dtime(18), NY), datetime.combine(day + timedelta(days=1), dtime(17), NY)
            total += max(0.0, (min(end, c) - max(start, o)).total_seconds() / 60)
        day += timedelta(days=1)
    return total


def session_returns(bars: list[tuple[datetime, float]], clock: str) -> list[tuple[datetime, float, float]]:
    """(end time, log return, minutes) between the last closes of consecutive 5-minute buckets of
    1-minute proxy bars (bar start times), only where both ends sit in one trading session and are at
    most 30 minutes apart: overnight and weekend jumps are left to the variance clock."""
    buckets: dict[datetime, float] = {}
    for t, c in sorted(bars):
        if c and c > 0 and clock_open(clock, t):
            buckets[t.replace(minute=t.minute - t.minute % 5, second=0, microsecond=0)] = c
    keys, out = sorted(buckets), []
    for a, b in zip(keys, keys[1:]):
        minutes = (b - a).total_seconds() / 60
        if minutes <= 30 and abs(clock_minutes(clock, a, b) - minutes) < 1e-6:
            out.append((b, math.log(buckets[b] / buckets[a]), minutes))
    return out


def window_sigmas(returns: list[tuple[datetime, float, float]]) -> dict[str, float]:
    """Per-minute volatility over the last N session returns per window (realized variance / minutes)."""
    out = {}
    for name, n in ASSET_WINDOWS.items():
        last = returns[-n:]
        minutes = sum(r[2] for r in last)
        if len(last) >= n * ASSET_MIN_FRACTION and minutes > 0:
            out[name] = math.sqrt(sum(r[1] * r[1] for r in last) / minutes)
    return out


def implied_sigma(level: float | None, clock: str, gap: float = 0.0) -> float | None:
    """Per-clock-minute volatility from an annualized implied-volatility index (VIX-style, in %)."""
    if not level or level <= 0:
        return None
    per_day = 390 + gap if clock == 'equity' else 1380
    return level / 100 / math.sqrt(252 * per_day)


def asset_ratio(anchor_value: float, proxy_price: float) -> float | None:
    """Settlement value per unit of proxy at the anchor's settlement minute."""
    return anchor_value / proxy_price if anchor_value and proxy_price and anchor_value > 0 and proxy_price > 0 else None


def asset_prob(market: dict, level: float, sigma_min: float, minutes: float) -> float | None:
    """P(YES) for Kalshi's strike types: 'greater'/'greater_or_equal' pay above the floor, 'less'/
    'less_or_equal' below the cap, 'between' in between (continuous model, so >= and > coincide)."""
    kind = STRIKE_KINDS.get(market.get('strike_type'))
    if kind is None:
        return None
    return _prob({**market, 'strike_type': kind}, level, sigma_min, minutes)


def asset_trade(p: float, bid: float, ask: float) -> tuple[str, float, float, float] | None:
    """Best taker trade toward model probability p with the stressed fee: (side, price, fee, edge),
    or None when no side clears EDGE inside 2c-98c."""
    from lab.predmarkets.event_match import best_trade
    if not (0 < bid < ask < 1):
        return None
    tr = best_trade(p, bid, ask)
    return tr if tr and tr[3] >= EDGE and 0.02 <= tr[1] <= 0.98 else None


def _proxy_bars(symbol: str, start: datetime, end: datetime | None = None) -> list[tuple[datetime, float]]:
    """1-minute Alpaca bars (IEX feed for ETFs, Alpaca's crypto feed for PAXG), bar start times, UTC."""
    crypto = '/' in symbol
    headers = None if crypto else _alpaca_headers()
    if not crypto and not headers:
        raise RuntimeError('no Alpaca keys')
    out, token = [], None
    for _ in range(10):
        q = {'symbols': symbol, 'timeframe': '1Min', 'start': _iso(start), 'limit': 10000,
             **({'end': _iso(end)} if end else {}), **({} if crypto else {'feed': 'iex'}),
             **({'page_token': token} if token else {})}
        url = ('https://data.alpaca.markets/v1beta3/crypto/us/bars?' if crypto else 'https://data.alpaca.markets/v2/stocks/bars?')
        body = _get(url + urllib.parse.urlencode(q), headers)
        out += [(_parse(b['t']), float(b['c'])) for b in (body.get('bars') or {}).get(symbol, [])]
        token = body.get('next_page_token')
        if not token:
            break
    return out


def best_asset_window(con, underlying: str) -> str:
    """Volatility window with the lowest Brier score on this underlying's settled snapshots."""
    rows = con.execute('SELECT window, AVG((model_p-outcome)*(model_p-outcome)) b, COUNT(*) n FROM asset_calibration '
                       'WHERE underlying=? AND outcome IS NOT NULL GROUP BY window', (underlying,)).fetchall()
    scored = [(r['b'], r['window']) for r in rows if r['n'] >= 30]
    return min(scored)[1] if scored else ASSET_DEFAULT_WINDOW


# ------------------------------------------------------------------ range arbitrage

def scan_ranges(con) -> dict:
    events = signals = 0
    for series in RANGE_SERIES:
        try:
            page = _get(f'{KALSHI}/events?series_ticker={series}&status=open&with_nested_markets=true&limit=50')
        except Exception:
            continue
        for ev in page.get('events', []):
            ms = [m for m in ev.get('markets', []) if m.get('status') in ('active', 'open')]
            if not ev.get('mutually_exclusive') or len(ms) < 3:
                continue
            events += 1
            asks = [float(m.get('yes_ask_dollars') or 0) for m in ms]
            bids = [float(m.get('yes_bid_dollars') or 0) for m in ms]
            close_at = max(m['close_time'] for m in ms)
            if all(0 < a < 1 for a in asks):
                cost = sum(asks) + sum(fee(a) for a in asks)
                if cost < 1 - 0.005 and _once(con, f'range_arb:yes:{ev["event_ticker"]}:{round(cost, 3)}'):
                    _record(con, 'range_arb', ev['event_ticker'], close_at, 'buy_all_yes', cost, 0, 1.0, sum(asks), 1 - cost,
                            {'legs': len(ms), 'min_ask_size': min(float(m.get('yes_ask_size_fp') or 0) for m in ms)})
                    signals += 1
            if all(0 < b < 1 for b in bids):
                proceeds = sum(bids) - sum(fee(b) for b in bids)
                if proceeds > 1 + 0.005 and _once(con, f'range_arb:no:{ev["event_ticker"]}:{round(proceeds, 3)}'):
                    _record(con, 'range_arb', ev['event_ticker'], close_at, 'sell_all_yes', proceeds, 0, 1.0, sum(bids), proceeds - 1,
                            {'legs': len(ms), 'min_bid_size': min(float(m.get('yes_bid_size_fp') or 0) for m in ms)})
                    signals += 1
    return {'events': events, 'signals': signals}


# ------------------------------------------------------------------ headline sentiment (social, intel; news_drift settles)

POSITIVE = set('beat beats surge surges soar soars jump jumps rally rallies record upgrade upgraded raises raised strong '
               'growth approve approved approval bullish gain gains rise rises rebound partnership wins profit'.split())
NEGATIVE = set('miss misses plunge plunges drop drops fall falls slump crash downgrade downgraded cut cuts weak probe '
               'lawsuit sues sued ban bearish loss losses decline declines halt hack hacked fraud recall warns warning'.split())


try:
    from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer
    _VADER = SentimentIntensityAnalyzer()
except ImportError:  # pragma: no cover - lexicon fallback
    _VADER = None
def sentiment(text: str) -> float:
    """VADER compound score in [-1, 1] (open-source, tuned for short social/news text)."""
    if _VADER is not None:
        return _VADER.polarity_scores(text)['compound']
    words = re.findall(r"[a-z']+", text.lower())
    pos, neg = sum(w in POSITIVE for w in words), sum(w in NEGATIVE for w in words)
    return 0.0 if pos == neg else (pos - neg) / (pos + neg)


BLUESKY = 'https://bsky.social/xrpc'
_BSKY = {'jwt': None, 'at': 0.0}


def _bluesky_token() -> str | None:
    """Session token from a Bluesky app password (anonymous search is blocked by Bluesky's firewall)."""
    handle, password = os.environ.get('BLUESKY_HANDLE'), os.environ.get('BLUESKY_APP_PASSWORD')
    if not (handle and password):
        return None
    if _BSKY['jwt'] and time.time() - _BSKY['at'] < 3600:
        return _BSKY['jwt']
    req = urllib.request.Request(f'{BLUESKY}/com.atproto.server.createSession', method='POST',
                                 data=json.dumps({'identifier': handle, 'password': password}).encode(),
                                 headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=20) as r:
        _BSKY.update(jwt=json.load(r)['accessJwt'], at=time.time())
    return _BSKY['jwt']
SOCIAL_TOPICS = {'bitcoin': ['BTCUSD'], 'ethereum': ['ETHUSD'], 'stock market': ['SPY'], 'federal reserve': ['SPY'],
                 'inflation CPI': ['SPY']}


def scan_social(con) -> dict:
    """Latest Bluesky posts per topic (free public search), VADER-scored and stored with the
    headlines so they attach to matching forecasts. Social posts inform; they don't trade."""
    token = _bluesky_token()
    if not token:
        return {'status': 'set BLUESKY_HANDLE and BLUESKY_APP_PASSWORD to enable'}
    stored, index = 0, {}
    for topic, symbols in SOCIAL_TOPICS.items():
        try:
            posts = _get(f'{BLUESKY}/app.bsky.feed.searchPosts?' + urllib.parse.urlencode({'q': topic, 'limit': 25, 'sort': 'latest'}),
                         {'Authorization': f'Bearer {token}'}).get('posts', [])
        except Exception:
            continue
        scores = []
        for post in posts:
            text = (post.get('record') or {}).get('text', '').strip()
            if len(text) < 20:
                continue
            score = sentiment(text)
            scores.append(score)
            handle = (post.get('author') or {}).get('handle', '')
            rkey = post['uri'].rsplit('/', 1)[-1]
            cur = con.execute('INSERT OR IGNORE INTO headlines VALUES(?,?,?,?,?,?,?)', (
                post['uri'], post.get('indexedAt') or (post.get('record') or {}).get('createdAt'), text[:200], 'bluesky',
                f'https://bsky.app/profile/{handle}/post/{rkey}', json.dumps(symbols), score))
            stored += cur.rowcount
        if scores:
            index[topic] = round(sum(scores) / len(scores), 3)
    return {'new': stored, 'sentiment': index}


REDDIT_SUBS = {'wallstreetbets': ['SPY'], 'stocks': ['SPY'], 'CryptoCurrency': ['BTCUSD', 'ETHUSD'], 'Bitcoin': ['BTCUSD']}
_REDDIT = {'token': None, 'at': 0.0}
REDDIT_UA = 'python:research-desk:v1 (paper-trading research bot)'


def _reddit_token() -> str | None:
    """Application-only OAuth token for a Reddit 'script' app (REDDIT_CLIENT_ID/SECRET)."""
    cid, secret = os.environ.get('REDDIT_CLIENT_ID'), os.environ.get('REDDIT_CLIENT_SECRET')
    if not (cid and secret):
        return None
    if _REDDIT['token'] and time.time() - _REDDIT['at'] < 3000:
        return _REDDIT['token']
    import base64
    req = urllib.request.Request('https://www.reddit.com/api/v1/access_token', method='POST',
                                 data=b'grant_type=client_credentials',
                                 headers={'Authorization': 'Basic ' + base64.b64encode(f'{cid}:{secret}'.encode()).decode(),
                                          'User-Agent': REDDIT_UA, 'Content-Type': 'application/x-www-form-urlencoded'})
    with urllib.request.urlopen(req, timeout=20) as r:
        _REDDIT.update(token=json.load(r)['access_token'], at=time.time())
    return _REDDIT['token']


def scan_reddit(con) -> dict:
    token = _reddit_token()
    if not token:
        return {'status': 'set REDDIT_CLIENT_ID and REDDIT_CLIENT_SECRET to enable'}
    stored, index = 0, {}
    for sub, symbols in REDDIT_SUBS.items():
        try:
            children = _get(f'https://oauth.reddit.com/r/{sub}/new?limit=25',
                            {'Authorization': f'Bearer {token}', 'User-Agent': REDDIT_UA})['data']['children']
        except Exception:
            continue
        scores = []
        for c in children:
            d = c['data']
            text = (d.get('title') or '').strip()
            if len(text) < 15:
                continue
            score = sentiment(text + ' ' + (d.get('selftext') or '')[:300])
            scores.append(score)
            at = datetime.fromtimestamp(d['created_utc'], timezone.utc).isoformat(timespec='seconds')
            cur = con.execute('INSERT OR IGNORE INTO headlines VALUES(?,?,?,?,?,?,?)', (
                'reddit:' + d['id'], at, text[:200], f'reddit r/{sub}', 'https://www.reddit.com' + d.get('permalink', ''),
                json.dumps(symbols), score))
            stored += cur.rowcount
        if scores:
            index[f'r/{sub}'] = round(sum(scores) / len(scores), 3)
    return {'new': stored, 'sentiment': index}


def _alpaca_headers() -> dict | None:
    """Market-data headers: ALPACA_DATA_KEY/SECRET, else the strategy keys (lab.trading.safety.market_data_keys)."""
    return safety.market_data_headers()


def _price(symbol: str) -> float | None:
    product = NEWS_SYMBOLS.get(symbol)
    if product:
        return float(_get(f'{COINBASE}/products/{product}/ticker')['price'])
    headers = _alpaca_headers()
    if not headers:
        return None
    return float(_get(f'https://data.alpaca.markets/v2/stocks/{symbol}/trades/latest?feed=iex', headers)['trade']['p'])


# ------------------------------------------------------------------ AI forecasts

# The copy baked into the image at the last release. The bot reads the routine's newer commits at runtime
# (lab/predmarkets/forecast_feed.py, #44); this file is that feed's fallback, and the routine's own checkout (forecast_review).
FORECASTS = FORECASTS_DIR / 'forecasts.json'


def load_forecasts() -> list[dict]:
    """Active curated forecasts from the copy serving now (``forecast_feed.rows``: the `data` branch's latest valid pair, else the
    image's; none when neither is valid), then the desk analyst's for markets the routine does not cover."""
    from lab.predmarkets import forecast_feed  # the desk analyst's scenario probabilities (validated) join the curated ones
    from lab.analyst import documents as analyst
    rows = [f for f in forecast_feed.rows()
            if f.get('status', 'active') == 'active' and f.get('market') and 0 < f.get('probability', -1) < 1]
    curated = {f['market'] for f in rows}
    return rows + [f for f in analyst.kalshi_forecasts() if f['market'] not in curated]


def _version(f: dict) -> str:
    return f.get('version') or f"{f.get('updated_at', '')}:{f['probability']}"


POLYMARKET = 'https://gamma-api.polymarket.com'


def external_probability(f: dict) -> float | None:
    """Implied probability of the same question on another venue. For Polymarket, ``markets``
    lists the Yes markets whose union is the Kalshi question (e.g. CPI buckets 0.6%, 0.7%, >=0.8%)."""
    for ext in f.get('external', []):
        if ext.get('source') != 'polymarket':
            continue
        total = 0.0
        for slug in ext['markets']:
            m = _cycle_get(f'{POLYMARKET}/markets?slug={slug}', {'User-Agent': 'Mozilla/5.0'})
            if not m or m[0].get('closed'):
                return None
            m = m[0]
            bid, ask = m.get('bestBid'), m.get('bestAsk')
            total += (float(bid) + float(ask)) / 2 if bid and ask else float(json.loads(m.get('outcomePrices') or '[0]')[0])
        return min(max(total, 0.0), 1.0)
    return None


def scan_forecasts(con) -> dict:
    """Mark each AI forecast against its Kalshi market; shadow-trade only when the market is
    outside the forecast's own uncertainty band by more than fees."""
    from lab.predmarkets import forecast_feed
    now, marked, signals, withheld = _iso(_now()), 0, 0, 0
    # A stale curated copy (its next scheduled review overdue, forecast_feed.stale_deadline, or no valid copy) is still marked and scored,
    # but opens no new signal: the routine may have moved those forecasts since (#44). Analyst forecasts expire on
    # their own (36 h, lab/analyst/documents.py).
    curated_ok = forecast_feed.curated_signals_ok(_now())
    for f in load_forecasts():
        try:
            m = _cycle_get(f"{KALSHI}/markets/{f['market']}")['market']
        except Exception:
            continue
        bid, ask = float(m.get('yes_bid_dollars') or 0), float(m.get('yes_ask_dollars') or 0)
        last = float(m.get('last_price_dollars') or 0) or None
        p, lo, hi = f['probability'], f.get('low', f['probability']), f.get('high', f['probability'])
        try:
            ext = external_probability(f)
        except Exception:
            ext = None
        # Frozen provenance (SYNC-20260926-C21, #122): ``method`` names who/what produced this probability
        # (AI_AUTHORS), and the benchmark (the market mid used as the Brier baseline) is captured at the same
        # instant as the mark, not re-derived later. The benchmark is the two-sided mid or None: a one-sided or
        # empty book has no mid, and a last trade can be hours old, so such a mark is left out of market scoring.
        # ``benchmark_as_of`` is when this scan observed the quote (the market payload carries no quote time;
        # its ``updated_time`` tracks metadata changes and is stored separately as market_metadata_updated_at).
        benchmark_p = (bid + ask) / 2 if bid and ask else None
        benchmark_as_of = now if benchmark_p is not None else None
        method = AI_AUTHORS[ai_author(f['id'])]
        con.execute('INSERT INTO forecast_marks(forecast_id,version,market,at,ai_p,low,high,bid,ask,last,ext_p,method,benchmark_p,'
                    'benchmark_as_of,market_metadata_updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (f['id'], _version(f), f['market'], now, p, lo, hi, bid, ask, last, ext, method, benchmark_p,
                     benchmark_as_of, m.get('updated_time')))
        from lab.predmarkets import kalshi_names, paper_book
        kalshi_names.remember(con, m)
        paper_book.set_fair(con, f['market'], 'ai_forecast', p)
        if ext is not None:
            paper_book.set_fair(con, f['market'], 'cross_venue', ext)
        marked += 1
        # Cross-venue: when another real-money venue prices the same question differently by more than
        # fees + EDGE, shadow-trade Kalshi toward that consensus (one signal per question per day).
        if ext is not None and 0 < bid and 0 < ask < 1 and m.get('status') in ('active', 'open'):
            for side, price, edge in (('yes', ask, ext - ask - fee(ask)), ('no', 1 - bid, (1 - ext) - (1 - bid) - fee(1 - bid))):
                if edge >= EDGE and _once(con, f"cross_venue:{f['market']}:{now[:10]}"):
                    _record(con, 'cross_venue', f['market'], m['close_time'], side, price, fee(price), ext, (bid + ask) / 2, edge,
                            {'forecast_id': f['id'], 'question': f.get('question'), 'external': 'polymarket'})
                    signals += 1
        if m.get('status') not in ('active', 'open') or not (0 < bid and 0 < ask < 1):
            continue
        meta = {'forecast_id': f['id'], 'version': _version(f), 'question': f.get('question'), 'band': [lo, hi]}
        hold = review_hold(f, _now())  # still a shadow signal; kalshi_trader.place opens no demo entry on it (#2850)
        if hold:
            meta['review_flags'] = hold
        # One signal per version, but a held one takes its own key: a keep clears the hold by stamping review_by,
        # not updated_at, so the same version may still open its entry once (#2854). A version already signalled
        # clean is not signalled again held; the scorecard counts one signal per version (``_one_per_version``).
        clean_key = f"ai_forecast:{f['id']}:{_version(f)}"
        once_key = f'{clean_key}:held' if hold else clean_key
        for side, price, edge, confident in (('yes', ask, p - ask - fee(ask), ask + fee(ask) < lo),
                                             ('no', 1 - bid, (1 - p) - (1 - bid) - fee(1 - bid), bid - fee(1 - bid) > hi)):
            if edge >= EDGE and confident and not curated_ok and ai_author(f['id']) == 'curated':
                withheld += 1
            elif edge >= EDGE and confident and not (hold and _seen(con, clean_key)) and _once(con, once_key):
                _record(con, 'ai_forecast', f['market'], m['close_time'], side, price, fee(price), p, (bid + ask) / 2, edge, meta)
                signals += 1
    return {'forecasts': marked, 'signals': signals, **({'withheld_stale': withheld} if withheld else {})}


FORECAST_MARK_STALE_S = 900  # 3 full scan cycles (run_all, 5 min each): the same "3 * cadence" rule as evidence.py


def _mark_status(method: str | None, benchmark_p: float | None, at: str) -> str:
    """Honest served-state for one mark, in the same vocabulary as the evidence contract (docs/product/ui-spec.md)
    plus ``legacy`` for provenance that predates SYNC-20260926-C21: a mark with no frozen ``method`` is unknown
    provenance and must never be served as ``ok`` (certified), whatever its age or benchmark. ``missing`` is a
    modern mark (method known) with no benchmark: no two-sided bid/ask at mark time (a last trade is never one,
    including a #198-era last-trade fallback, which ``_mark_view`` drops before calling this). ``stale``
    is a modern, benchmarked mark whose own ``at`` is older than three scan cycles."""
    if method is None:
        return 'legacy'
    if benchmark_p is None:
        return 'missing'
    try:
        age = (_now() - _parse(at)).total_seconds()
    except (ValueError, TypeError):
        return 'stale'
    return 'stale' if age > FORECAST_MARK_STALE_S else 'ok'



def _mark_status_reason(status: str, fallback: bool = False) -> str | None:
    """Why a mark is not ``ok``, served beside ``meta.status``; None for ``ok``."""
    if status == 'missing':
        return ('no two-sided quote at mark time; the stored last-trade fallback (#198) is not a benchmark' if fallback
                else 'no two-sided quote at mark time; a last trade is not a benchmark')
    return {'legacy': 'provenance predates SYNC-20260926-C21 (no frozen method)',
            'stale': 'mark is older than three scan cycles'}.get(status)


def _mark_view(r) -> dict:
    """One forecast_marks row for the API/terminal: the raw fields plus its frozen provenance, in the same
    meta contract as the evidence API (docs/product/ui-spec.md "Evidence contract"): ``as_of``, ``source``, ``status``,
    ``env``, ``basis``. ``observed_at`` is when the scanner marked the forecast against the market
    (``forecast_marks.at``), never original forecast authorship or revision time, which this row does not
    carry. A mark from before provenance shipped (SYNC-20260926-C21) has no ``method`` and is labelled
    ``legacy/unversioned`` here (and ``meta.status: 'legacy'`), never rewritten in the database."""
    d = dict(r)
    method = d.pop('method', None)
    benchmark_p, benchmark_as_of = d.pop('benchmark_p', None), d.pop('benchmark_as_of', None)
    fallback = benchmark_p is not None and not (d.get('bid') and d.get('ask'))
    if fallback:
        benchmark_p = None  # a #198-era last-trade fallback on a one-sided book is not a mid; shown as no benchmark
    status = _mark_status(method, benchmark_p, d['at'])
    return {**d, 'observed_at': d['at'], 'method': method or 'legacy/unversioned',
            'benchmark': {'p': benchmark_p, 'as_of': benchmark_as_of, 'as_of_basis': 'scan'} if benchmark_p is not None else None,
            'meta': {'as_of': d['at'], 'source': 'scanners.scan_forecasts', 'status': status,
                     'status_reason': _mark_status_reason(status, fallback), 'env': 'production-data', 'basis': 'modelled'}}


def forecast_view(*, rows: list[dict] | None = None) -> list[dict]:
    """Each forecast with its market-price history, for the terminal. Explicit rows keep the desk's forecasts
    and review on one selected copy; None selects the current copy, while [] means no valid forecasts."""
    con = _db()
    out = []
    from lab.predmarkets import forecast_feed
    for f in forecast_feed.rows() if rows is None else rows:
        marks = con.execute('SELECT at, ai_p, low, high, bid, ask, last, ext_p, version, method, benchmark_p, benchmark_as_of, '
                            'market_metadata_updated_at FROM forecast_marks WHERE forecast_id=? ORDER BY at', (f['id'],)).fetchall()
        step = max(1, len(marks) // 200)
        series = [_mark_view(r) for r in marks[::step]] + ([_mark_view(marks[-1])] if marks and (len(marks) - 1) % step else [])
        outcome = con.execute('SELECT * FROM forecast_outcomes WHERE forecast_id=?', (f['id'],)).fetchone()
        words = [k for k in f.get('keywords', []) if len(k) >= 3]
        news = []
        if words:
            clause = ' OR '.join('headline LIKE ?' for _ in words)
            news = [dict(r) for r in con.execute(f'SELECT at, headline, source, url, sentiment FROM headlines WHERE {clause} '
                                                 'ORDER BY at DESC LIMIT 5', [f'%{w}%' for w in words])]
        out.append({**f, 'marks': series, 'outcome': dict(outcome) if outcome else None, 'news': news})
    con.close()
    return out


# ------------------------------------------------------------------ event consensus (games on Kalshi vs Polymarket)

CONSENSUS_HOURS = (5 / 60, 48.0)   # trade only before the scheduled start, and at most 48h ahead
CONSENSUS_POLY_SPREAD = 0.03       # Polymarket's mid is the reference only when its book is this tight
POLY_LIST_TTL = 1800               # Polymarket game lists are re-read every 30 minutes; prices every cycle
POLY_EVENTS_PAGE = 50              # gamma serves /events pages above 50 gzip-only (HTTP 406 to urllib, #2948)
ODDS_TTL = 1800
_POLY_LISTS: dict[str, tuple[float, list]] = {}
_POLY_STATIC: dict[str, tuple[float, object]] = {}
_ODDS: dict[str, tuple[float, list]] = {}


def _poly_static(key: str, fetch, ttl: float = 86400):
    hit = _POLY_STATIC.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    value = fetch()
    _POLY_STATIC[key] = (time.time(), value)
    return value


def _poly_games(league: str) -> list[dict]:
    """Open Polymarket moneyline games of one league (cached POLY_LIST_TTL)."""
    from lab.predmarkets import event_match as em
    hit = _POLY_LISTS.get(league)
    if hit and time.time() - hit[0] < POLY_LIST_TTL:
        return hit[1]
    ua = {'User-Agent': 'Mozilla/5.0'}
    sports = _poly_static('sports', lambda: {s['sport']: s.get('series') for s in _get(f'{em.GAMMA}/sports', ua)})
    info = next(v for v in em.LEAGUES.values() if v['poly'] == league)
    teams = {}
    if info['kind'] == 'team':
        teams = _poly_static(f'teams:{league}', lambda: em.team_names(
            _get(f'{em.GAMMA}/teams?league={league}&limit=1000', ua) or [], em.STATIC_TEAMS.get(league)))
    games, sid = [], sports.get(league)
    for off in range(0, 500, POLY_EVENTS_PAGE) if sid else ():
        page = _get(f'{em.GAMMA}/events?series_id={sid}&closed=false&limit={POLY_EVENTS_PAGE}&offset={off}', ua) or []
        for e in page:
            for m in e.get('markets') or []:
                g = em.poly_game(m, teams) if m.get('sportsMarketType') == 'moneyline' else None
                if g:
                    games.append(g)
        if len(page) < POLY_EVENTS_PAGE:
            break
    _POLY_LISTS[league] = (time.time(), games)
    return games


def _poly_books(tokens: list[str]) -> dict[str, tuple[float | None, float | None]]:
    """Best bid/ask per Polymarket token, from the CLOB batch book endpoint (one request per 100)."""
    from lab.predmarkets import event_match as em
    out = {}
    for i in range(0, len(tokens), 100):
        body = json.dumps([{'token_id': t} for t in tokens[i:i + 100]]).encode()
        req = urllib.request.Request(f'{em.CLOB}/books', data=body, method='POST',
                                     headers={'Content-Type': 'application/json', 'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=20) as r:
            for b in json.load(r):
                bid = max((float(x['price']) for x in b.get('bids') or []), default=None)
                ask = min((float(x['price']) for x in b.get('asks') or []), default=None)
                out[b.get('asset_id')] = (bid, ask)
    return out


def _odds_events(sport: str) -> list[dict]:
    """The Odds API h2h odds for one sport from sharp books, only when ODDS_API_KEY is set
    (cached ODDS_TTL; each call costs one request credit)."""
    key = os.environ.get('ODDS_API_KEY')
    if not key or not sport:
        return []
    hit = _ODDS.get(sport)
    if hit and time.time() - hit[0] < ODDS_TTL:
        return hit[1]
    from lab.predmarkets import event_match as em
    q = urllib.parse.urlencode({'apiKey': key, 'markets': 'h2h', 'oddsFormat': 'decimal',
                                'bookmakers': 'pinnacle,betfair_ex_eu,lowvig,betonlineag'})
    try:
        events = _get(f'{em.ODDS_API}/sports/{sport}/odds?{q}')
    except Exception:
        events = []
    _ODDS[sport] = (time.time(), events)
    return events


def scan_event_consensus(con) -> dict:
    """Kalshi games vs the same game on Polymarket (and de-vigged sharp sportsbooks when
    ODDS_API_KEY is set). Shadow-trades Kalshi toward the consensus when the gap exceeds the
    stressed fee + EDGE, before the scheduled start; one signal per game per day."""
    from lab.predmarkets import event_match as em, kalshi_names, paper_book
    paper_book.schema(con)
    now = _now()
    matched, candidates, signals, reasons = 0, [], 0, {}
    for series, info in em.LEAGUES.items():
        events, cursor = [], None
        try:
            for _ in range(3):
                page = _get(f'{KALSHI}/events?series_ticker={series}&status=open&with_nested_markets=true&limit=200'
                            + (f'&cursor={cursor}' if cursor else ''))
                events += page.get('events') or []
                cursor = page.get('cursor')
                if not cursor:
                    break
        except Exception as e:
            reasons[f'{series}: kalshi unavailable'] = type(e).__name__
            continue
        if not events:
            continue
        try:
            polys = _poly_games(info['poly'])
        except Exception as e:
            reasons[f'{series}: polymarket unavailable'] = f'{type(e).__name__}'
            continue
        for ev in events:
            g = em.kalshi_game(ev, info['poly'], info['kind'])
            if not g:
                continue
            match, why = em.match_game(g, polys)
            reasons[why] = reasons.get(why, 0) + 1
            if not match or match['poly']['start'] is None:
                continue
            hours = (match['poly']['start'] - now).total_seconds() / 3600
            if not CONSENSUS_HOURS[0] <= hours <= CONSENSUS_HOURS[1]:
                continue
            matched += 1
            candidates.append((series, info, g, match, hours))
    books = _poly_books([c[3]['poly']['tokens'][0] for c in candidates]) if candidates else {}
    for series, info, g, match, hours in candidates:
        poly = match['poly']
        bid0, ask0 = books.get(poly['tokens'][0], (None, None))
        if bid0 is None or ask0 is None or not 0 < bid0 < ask0 < 1 or ask0 - bid0 > CONSENSUS_POLY_SPREAD + 1e-9:
            continue
        p0 = (bid0 + ask0) / 2
        sources = {'polymarket': p0}
        book = em.odds_for_game(_odds_events(info['odds']), g) if info.get('odds') else None
        if book:
            k0 = next(i for i in range(2) if match['mapping'][i] == 0)
            sources['sportsbooks'] = book[k0]
        fair0 = sum(sources.values()) / len(sources)
        best = None
        for i, m in enumerate(g['markets']):
            p = fair0 if match['mapping'][i] == 0 else 1 - fair0
            paper_book.set_fair(con, m['ticker'], 'event_consensus', p)  # exits re-value held positions with it
            bid, ask = float(m.get('yes_bid_dollars') or 0), float(m.get('yes_ask_dollars') or 0)
            if not (0 < bid < ask < 1):
                continue
            tr = em.best_trade(p, bid, ask)
            if tr and 0.02 <= tr[1] <= 0.98 and (best is None or tr[3] > best[1][3]):
                best = (m, tr, p, (bid + ask) / 2)
        if not best or best[1][3] < EDGE:
            continue
        m, (side, price, fee_, edge), p, mid = best
        if not _once(con, f"event_consensus:{g['event_ticker']}:{_iso(now)[:10]}"):
            continue
        kalshi_names.remember(con, m)
        _record(con, 'event_consensus', m['ticker'], m['close_time'], side, price, fee_, p, mid, edge,
                {'league': info['poly'], 'polymarket': poly['slug'], 'poly_bid': bid0, 'poly_ask': ask0,
                 'sources': sources, 'start': poly['start'].isoformat(), 'hours_to_start': round(hours, 2),
                 'fee_basis': 'ceil(0.07 P (1-P)) to the cent'})
        signals += 1
    return {'games_in_window': matched, 'signals': signals, 'match': reasons,
            'sportsbooks': 'on' if os.environ.get('ODDS_API_KEY') else 'off (set ODDS_API_KEY)'}


def scan_probability_parity(con) -> dict:
    """Scan cross-venue probability parity arbitrage between Kalshi and Polymarket.

    A pure parity arbitrage exists when the cost of buying Kalshi YES and Polymarket NO
    (or Polymarket YES and Kalshi NO) is strictly less than the $1.00 guaranteed payout
    less taker fees:
        Gross Spread = 1.00 - (Price_Kalshi_YES + Price_Poly_NO)
        Net Edge = Gross Spread - Kalshi_Taker_Fee - Poly_Taker_Fee
    When Net Edge >= PARITY_MIN_NET_EDGE, records arbitrage signal to `signals` table
    and sizes paired paper book fills. The Polymarket leg is recorded in the shadow book
    (``lab.predmarkets.poly_shadow``, ADR 0026): no Polymarket order is sent.
    """
    from lab.predmarkets import event_match as em, kalshi_names, paper_book, poly_shadow
    paper_book.schema(con)
    now = _now()
    fee = lambda p: em.stressed_fee(p)
    scanned, signals = 0, 0

    # 1. Check mapped macro/financial/political forecasts that have external polymarket mappings
    for f in load_forecasts():
        m_ticker = f.get('market')
        if not m_ticker:
            continue
        try:
            m = _cycle_get(f"{KALSHI}/markets/{m_ticker}")['market']
        except Exception:
            continue
        if m.get('status') not in ('active', 'open'):
            continue
        k_bid = float(m.get('yes_bid_dollars') or 0)
        k_ask = float(m.get('yes_ask_dollars') or 0)
        if not (0 < k_bid < k_ask < 1):
            continue

        for ext in f.get('external', []):
            if ext.get('source') != 'polymarket':
                continue
            for slug in ext.get('markets', []):
                try:
                    poly_res = _cycle_get(f'{POLYMARKET}/markets?slug={slug}', {'User-Agent': 'Mozilla/5.0'})
                    if not poly_res or poly_res[0].get('closed'):
                        continue
                    pm = poly_res[0]
                except Exception:
                    continue
                p_bid = float(pm.get('bestBid') or 0)
                p_ask = float(pm.get('bestAsk') or 0)
                if not (0 < p_bid < p_ask < 1):
                    continue
                scanned += 1

                # Parity Path A: Buy Kalshi YES at k_ask, Buy Poly NO at (1.0 - p_bid)
                p_no_ask = round(1.0 - p_bid, 4)
                cost_a = k_ask + p_no_ask
                fee_a = fee(k_ask) + fee(p_no_ask)
                net_edge_a = 1.0 - cost_a - fee_a

                if net_edge_a >= PARITY_MIN_NET_EDGE:
                    key = f"probability_parity:{m_ticker}:kalshi_yes:{_iso(now)[:10]}"
                    if _once(con, key):
                        kalshi_names.remember(con, m)
                        paper_book.set_fair(con, m_ticker, 'probability_parity', 1.0 - p_no_ask)
                        signal = _record(con, 'probability_parity', m_ticker, m['close_time'], 'yes', k_ask, fee(k_ask),
                                1.0 - p_no_ask, (k_bid + k_ask) / 2, net_edge_a,
                                {'venue_pair': 'kalshi-polymarket', 'direction': 'kalshi_yes_poly_no',
                                 'kalshi_ask': k_ask, 'poly_no_ask': p_no_ask, 'cost': round(cost_a, 4),
                                 'gross_edge': round(1.0 - cost_a, 4), 'net_edge': round(net_edge_a, 4),
                                 'poly_slug': slug, 'forecast_id': f.get('id')})
                        poly_shadow.record(con, signal, pm, _cycle_get)  # the Polymarket leg, recorded: no order is sent
                        signals += 1

                # Parity Path B: Buy Poly YES at p_ask, Buy Kalshi NO at (1.0 - k_bid)
                k_no_ask = round(1.0 - k_bid, 4)
                cost_b = p_ask + k_no_ask
                fee_b = fee(p_ask) + fee(k_no_ask)
                net_edge_b = 1.0 - cost_b - fee_b

                if net_edge_b >= PARITY_MIN_NET_EDGE:
                    key = f"probability_parity:{m_ticker}:kalshi_no:{_iso(now)[:10]}"
                    if _once(con, key):
                        kalshi_names.remember(con, m)
                        paper_book.set_fair(con, m_ticker, 'probability_parity', 1.0 - p_ask)
                        signal = _record(con, 'probability_parity', m_ticker, m['close_time'], 'no', k_no_ask, fee(k_no_ask),
                                1.0 - p_ask, (k_bid + k_ask) / 2, net_edge_b,
                                {'venue_pair': 'kalshi-polymarket', 'direction': 'poly_yes_kalshi_no',
                                 'poly_ask': p_ask, 'kalshi_no_ask': k_no_ask, 'cost': round(cost_b, 4),
                                 'gross_edge': round(1.0 - cost_b, 4), 'net_edge': round(net_edge_b, 4),
                                 'poly_slug': slug, 'forecast_id': f.get('id')})
                        poly_shadow.record(con, signal, pm, _cycle_get)  # the Polymarket leg, recorded: no order is sent
                        signals += 1

    return {'scanned_pairs': scanned, 'signals': signals, 'min_edge': PARITY_MIN_NET_EDGE}


# ------------------------------------------------------------------ resolution & scoring

DEAD = 'dead'  # a market that will never settle yes or no: finalized without a result (void), or gone from Kalshi


def _market_result(ticker: str) -> float | str | None:
    """1.0 or 0.0 once the market settled, None while it is open or pending, ``DEAD`` when it never will settle:
    Kalshi no longer serves it (HTTP 404) or it is finalized or settled with a result other than yes or no (voided).
    The resolvers drop the calibration rows of a dead ticker, or it would head their oldest-first queue for good."""
    try:
        m = _get(f'{KALSHI}/markets/{ticker}')['market']
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return DEAD
        raise
    if m.get('result') in ('yes', 'no'):
        return 1.0 if m['result'] == 'yes' else 0.0
    if m.get('status') in ('finalized', 'settled'):
        return DEAD
    return None


DEAD_CYCLE_GUARD = 5  # more dead markets than this in one cycle, and no live answer at all, reads as a Kalshi-wide 404
_DEAD_FORECASTS: set[str] = set()  # forecasts whose market answered DEAD: one Kalshi call each per process, not per cycle
UNSETTLED_DAYS = 3  # a calibration row still without an outcome this long after its close never gets one
SETTLED_DAYS = 7    # settled calibration rows kept in the database for the window competition (about 70,000 a day; 14 MB)
ARCHIVE_DIR = 'archive'  # under the live directory: settled rows leave the database into <table>-<time>.jsonl.gz, kept and backed up
VACUUM_FREE_MB = 32  # free pages past which the file is compacted once (a VACUUM of 100 MB takes seconds)


def archive_settled(con, table: str, before: str, folder: Path, now: datetime) -> dict:
    """Write ``table``'s settled rows that closed before ``before`` to ``folder/<table>-<now>.jsonl.gz`` (one JSON object
    a line, the table's columns as keys), streamed row by row so a first run of half a million rows never sits in
    memory, written to a ``.part`` file and renamed into place. Returns ``{'rows': n, 'file': name}`` (``rows`` 0 and
    no file when there was nothing to archive). Raises when the file cannot be written: the caller then keeps the
    rows. The folder sits on the volume, so the nightly backup (lab/core/backup.py) carries the archives."""
    rows = con.execute(f'SELECT * FROM {table} WHERE outcome IS NOT NULL AND close_at < ?', (before,))
    first = rows.fetchone()
    if first is None:
        return {'rows': 0}
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{table}-{now.strftime('%Y-%m-%dT%H%M%SZ')}.jsonl.gz"
    part = folder / (name + '.part')
    n = 0
    with gzip.open(part, 'wt', encoding='utf-8') as fh:
        for r in _chain(first, rows):
            fh.write(json.dumps(dict(r), separators=(',', ':')) + '\n')
            n += 1
    os.replace(part, folder / name)
    return {'rows': n, 'file': name}


def _chain(first, cursor):
    yield first
    yield from cursor


def retain(con, now: datetime | None = None, archive: Path | None = None) -> dict:
    """Retention for scanners.sqlite, once per full cycle: the calibration snapshot tables (``calibration``,
    ``asset_calibration``) drop the rows that closed more than ``UNSETTLED_DAYS`` ago without an outcome and, once
    archived, the settled rows that closed more than ``SETTLED_DAYS`` ago. The resolver retries 100 tickers a cycle,
    oldest first, and drops the tickers Kalshi will never settle; what is left after ``UNSETTLED_DAYS`` is a market it
    never reached. The settled rows are the window competition's evidence (``best_window``: the lowest Brier score over
    at least 30 rows a window), which a week of about 70,000 rows a day gives many times over; kept for good they grew
    the file 14 MB a day (on 2026-10-15 the table held 489,880 rows, 552 of them pending, in 104 MB). Settled rows are
    written to ``archive`` (``ARCHIVE_DIR`` next to the database) before they are deleted (``archive_settled``; deploy
    review 2026-10-15); when the archive cannot be written the settled rows stay and the error is returned. When the
    file's free pages pass ``VACUUM_FREE_MB`` it is compacted once. Returns the rows deleted per table, what was
    archived and whether it vacuumed."""
    now = now or _now()
    unsettled, settled = _iso(now - timedelta(days=UNSETTLED_DAYS)), _iso(now - timedelta(days=SETTLED_DAYS))
    folder = DB.parent / ARCHIVE_DIR if archive is None else archive
    out, archived = {}, {}
    for table in ('calibration', 'asset_calibration'):
        out[table] = con.execute(f'DELETE FROM {table} WHERE outcome IS NULL AND close_at < ?', (unsettled,)).rowcount
        try:
            archived[table] = archive_settled(con, table, settled, folder, now)
        except Exception as e:  # noqa: BLE001 - the evidence stays in the database until it can be archived
            archived[table] = {'error': f'{type(e).__name__}: {e}'[:200]}
            continue
        if archived[table]['rows']:
            out[table] += con.execute(f'DELETE FROM {table} WHERE outcome IS NOT NULL AND close_at < ?', (settled,)).rowcount
    con.commit()
    out['archived'] = archived
    free = con.execute('PRAGMA page_size').fetchone()[0] * con.execute('PRAGMA freelist_count').fetchone()[0]
    out['vacuumed'] = free > VACUUM_FREE_MB * 2**20
    if out['vacuumed']:
        con.execute('VACUUM')
    return out


def _mark_mid(mark) -> float | None:
    """The market benchmark a forecast mark froze: its ``benchmark_p``, else (a mark from before provenance shipped) the
    bid/ask mid. Only a two-sided book is a mid: a mark written between #198 and its fix may carry a last-trade
    ``benchmark_p`` on a one-sided book, and it is read here as no benchmark (the row itself is not rewritten)."""
    if not (mark['bid'] and mark['ask']):
        return None
    return mark['benchmark_p'] if mark['benchmark_p'] is not None else (mark['bid'] + mark['ask']) / 2


def _scoring_mark(con, forecast_id: str):
    """The mark a settled forecast is scored from: its last mark with a two-sided book, else its last mark. Kalshi
    closes a release market a minute before the print and then shows a 0/1 book until it settles, hours later, so
    the very last mark has no mid and the forecast would never be scored against the market. The last two-sided mark
    is the latest instant both the forecast and the market priced the question before the answer was known, and
    the AI probability, version and method are read from that same mark."""
    cols = 'ai_p, bid, ask, ext_p, version, method, benchmark_p'
    return (con.execute(f'SELECT {cols} FROM forecast_marks WHERE forecast_id=? AND bid > 0 AND ask > 0 '
                        'ORDER BY at DESC LIMIT 1', (forecast_id,)).fetchone()
            or con.execute(f'SELECT {cols} FROM forecast_marks WHERE forecast_id=? ORDER BY at DESC LIMIT 1',
                           (forecast_id,)).fetchone())


def resolve(con) -> int:
    """Settle the signals whose market closed (oldest close first, 200 a cycle) and score every forecast and
    calibration ticker that settled. A signal on a market Kalshi will never settle (``DEAD``: voided, or gone)
    is voided: ``resolved_at`` set, ``outcome`` and ``pnl`` left NULL, so it leaves the pending queue and the
    scorecards (which read settled rows by ``pnl``) and the paper book refunds its order (``paper_book.settle``).
    Before 2026-10-21 a dead market's signal stayed pending for good: 147 of them, closed since 2026-10-10, cost a
    Kalshi call each cycle and held 99 paper orders open against the book's exposure caps."""
    now, done = _now(), 0
    _cycle_results: dict[str, float | str | None] = {}

    def _cached_market_result(ticker: str) -> float | str | None:
        if ticker not in _cycle_results:
            _cycle_results[ticker] = _market_result(ticker)
        return _cycle_results[ticker]

    rows = con.execute('SELECT * FROM signals WHERE resolved_at IS NULL AND close_at < ? ORDER BY close_at',
                       (_iso(now - timedelta(minutes=5)),)).fetchall()
    dead, alive = [], 0                          # dead-market signals this cycle, and answers that were not DEAD
    for r in rows[:200]:
        try:
            if r['scanner'] in ('crypto_fair', 'ai_forecast', 'cross_venue', 'event_consensus', 'probability_parity', 'asset_fair', 'weather_fair'):
                y = _cached_market_result(r['market'])
                if y == DEAD:                   # never settles: voided below, nothing to score
                    dead.append(r['id'])
                    continue
                alive += 1
                if y is None:                   # closed, not yet settled: next cycle
                    continue
                won = y if r['side'] == 'yes' else 1 - y
                pnl = won - r['price'] - r['fee']
                outcome = y
            elif r['scanner'] == 'range_arb':
                # Exhaustive and mutually exclusive: exactly one leg pays $1 if the event settles.
                pnl, outcome = r['edge'], 1.0
            else:
                price = _price(r['market'])
                if price is None:
                    continue
                move = (price / r['price'] - 1) * 1e4 * (1 if r['side'] == 'long' else -1)
                pnl, outcome = (move - r['fee']) / 1e4, price  # per $1 notional, after round-trip cost
            con.execute('UPDATE signals SET resolved_at=?, outcome=?, pnl=? WHERE id=?', (_iso(now), outcome, pnl, r['id']))
            done += 1
        except Exception:
            continue
    # A Kalshi-wide 404 (an API path change, an outage) answers DEAD for every market, open ones included. Voiding
    # on that would refund paper orders and lose evidence for markets that will settle, so a cycle where every answer
    # was DEAD and there were more than DEAD_CYCLE_GUARD of them voids nothing and tries again next cycle.
    if dead and not alive and len(dead) > DEAD_CYCLE_GUARD:
        # Every answer in the 200-row slice was DEAD. When more than 200 dead signals head the queue, no live answer
        # could ever reach the slice and they would stay pending for good (risk review of #1143), so Kalshi's health
        # is read off the newest pending markets of the same scanners instead: one answer that is not DEAD will do.
        for p in con.execute("SELECT market FROM signals WHERE resolved_at IS NULL AND scanner IN ('crypto_fair', "
                             "'ai_forecast', 'cross_venue', 'event_consensus', 'probability_parity', 'asset_fair', 'weather_fair') AND id NOT IN "
                             f"({','.join('?' * len(dead))}) ORDER BY close_at DESC LIMIT 3", dead).fetchall():
            try:
                if _cached_market_result(p['market']) != DEAD:
                    alive += 1
                    break
            except Exception:
                continue
    if dead and (alive or len(dead) <= DEAD_CYCLE_GUARD):
        con.executemany('UPDATE signals SET resolved_at=? WHERE id=?', [(_iso(now), sid) for sid in dead])
        done += len(dead)
    forecasts = load_forecasts()
    # Analyst forecasts leave load_forecasts() 36 h after their post, usually before their market settles;
    # they are still scored from their marks, or the analyst's forecast record would lose most of its calls.
    listed = {f['id'] for f in forecasts}
    forecasts += [{'id': r[0], 'market': r[1]} for r in con.execute(
        "SELECT DISTINCT forecast_id, market FROM forecast_marks WHERE forecast_id LIKE 'analyst-%' "
        'AND forecast_id NOT IN (SELECT forecast_id FROM forecast_outcomes)').fetchall() if r[0] not in listed]
    for f in forecasts:  # score every forecast (traded or not) against the market at settlement
        if f['id'] in _DEAD_FORECASTS:   # its market will never settle: not asked again this process (#1143 review)
            continue
        if con.execute('SELECT 1 FROM forecast_outcomes WHERE forecast_id=?', (f['id'],)).fetchone():
            continue
        last = _scoring_mark(con, f['id'])
        try:
            y = _cached_market_result(f['market']) if last else None
        except Exception:
            y = None
        if y == DEAD:
            _DEAD_FORECASTS.add(f['id'])
        if y is not None and y != DEAD:         # a dead market never scores (DEAD once reached here as the outcome)
            mid = _mark_mid(last)  # the benchmark frozen on the scoring mark (SYNC-20260926-C21)
            con.execute('INSERT INTO forecast_outcomes(forecast_id,market,resolved_at,outcome,ai_p,market_p,ext_p,version,method) '
                       'VALUES(?,?,?,?,?,?,?,?,?)',
                       (f['id'], f['market'], _iso(now), y, last['ai_p'], mid, last['ext_p'], last['version'], last['method']))
            activity.log('learning', f"Forecast {f['id']} settled {'YES' if y else 'NO'}: AI said {last['ai_p']:.0%}, market {mid:.0%}"
                         if mid is not None else f"Forecast {f['id']} settled {'YES' if y else 'NO'}", forecast=f['id'])
    # Rows scored before the scoring mark skipped one-sided books carry no market benchmark (all four settled
    # forecasts on 2026-10-25, so ai_vs_market read n = 0): re-score them from their last two-sided mark.
    for r in con.execute('SELECT forecast_id FROM forecast_outcomes WHERE market_p IS NULL').fetchall():
        m = _scoring_mark(con, r[0])
        if m is not None and m['bid'] and m['ask']:
            con.execute('UPDATE forecast_outcomes SET ai_p=?, market_p=?, ext_p=?, version=?, method=? WHERE forecast_id=?',
                        (m['ai_p'], _mark_mid(m), m['ext_p'], m['version'], m['method'], r[0]))
    # The calibration queues, oldest close first (without the order SQLite served the same 100 tickers every cycle,
    # and 100 that never settle starved the rest: 486k rows against 7k settled per window on 2026-10-14). A ticker
    # that will never settle (``DEAD``) loses its rows now rather than at retention.
    for table in ('calibration', 'asset_calibration'):
        for c in con.execute(f'SELECT ticker, MIN(close_at) AS close_at FROM {table} WHERE outcome IS NULL AND close_at < ? '
                             'GROUP BY ticker ORDER BY close_at LIMIT 100', (_iso(now - timedelta(minutes=5)),)).fetchall():
            try:
                y = _cached_market_result(c['ticker'])
            except Exception:
                continue
            if y == DEAD:
                con.execute(f'DELETE FROM {table} WHERE ticker=?', (c['ticker'],))
            elif y is not None:
                con.execute(f'UPDATE {table} SET outcome=? WHERE ticker=?', (y, c['ticker']))
    return done


def _cluster(scanner: str, market: str, created_at: str) -> str:
    """Signals on the same underlying outcome are one bet: strikes of one Kalshi event,
    or headlines on one symbol within the same hour."""
    if scanner in ('crypto_fair', 'ai_forecast', 'cross_venue', 'event_consensus', 'probability_parity', 'asset_fair', 'weather_fair'):
        return market.rsplit('-', 1)[0]  # one game / one event
    if scanner == 'news_drift':
        return f'{market}:{created_at[:13]}'
    return market


def _status(events: int, mean: float | None, t: float | None) -> str:
    return ('incubating' if events < MIN_RESOLVED else 'promising' if mean > 0 and (t or 0) >= 2
            else 'failing' if mean < 0 and (t or 0) <= -1 else 'inconclusive')


def _by_series(name: str, rows) -> dict:
    """Scorecard per Kalshi series (same event clustering and status rule as the scanner's)."""
    groups: dict[str, list] = {}
    for r in rows:
        groups.setdefault(r['market'].split('-')[0], []).append(r)
    out = {}
    for series, rs in sorted(groups.items()):
        clusters: dict[str, float] = {}
        for r in rs:
            key = _cluster(name, r['market'], r['created_at'])
            clusters[key] = clusters.get(key, 0.0) + r['pnl']
        k, per = len(clusters), list(clusters.values())
        mean = sum(r['pnl'] for r in rs) / len(rs)
        sd = statistics.stdev(per) if k > 2 else None
        t = (sum(per) / k) / (sd / math.sqrt(k)) if k > 2 and sd else None
        out[series] = {'resolved': len(rs), 'events': k, 'total_pnl': sum(r['pnl'] for r in rs), 'mean_pnl': mean, 't_stat': t,
                       'status': _status(k, mean, t)}
    return out


def early_stops(cards: dict) -> dict[str, str]:
    """asset_fair series that trip the early stop now: {gate: reason}. The demo-traded series' study was
    inconclusive at t < 1, so losing after ASSET_EARLY_STOP settled events is enough to stop, well before
    the usual MIN_RESOLVED."""
    out = {}
    for series, v in (cards.get('asset_fair') or {}).get('by_series', {}).items():
        if v.get('events', 0) >= ASSET_EARLY_STOP and (v.get('mean_pnl') or 0) < 0:
            out[f'asset_fair:{series}'] = f"early stop: mean {v['mean_pnl']:+.4f} per contract after {v['events']} settled events"
    return out


def gates(cards: dict, latched=()) -> dict:
    """Statuses the trading gate reads: each scanner's, plus asset_fair's per series ('asset_fair:KXWTI').
    A series that trips the early stop now, or whose stop is latched (``latched``: gates recorded by
    ``latch_stops``), is 'failing' whatever its record says."""
    out = {k: v['status'] for k, v in cards.items() if isinstance(v, dict) and 'status' in v}
    for series, v in (cards.get('asset_fair') or {}).get('by_series', {}).items():
        out[f'asset_fair:{series}'] = v['status']
    for gate in set(early_stops(cards)) | set(latched):
        out[gate] = 'failing'
    return out


def latch_stops(con, cards: dict, now: datetime | None = None) -> set[str]:
    """Record each early stop the first time it fires (``stops`` table) and return every latched gate. A stop
    rule must not reverse: a series stopped at 20 events stays stopped when a later win lifts its mean above 0.
    Cleared only by the owner, one gate at a time, with ``python -m lab.scanners.engine clear-stop <gate> --reason TEXT``
    (``clear_stop``, audited); nothing in the service clears one."""
    at = _iso(now or _now())
    for gate, reason in early_stops(cards).items():
        if con.execute('INSERT OR IGNORE INTO stops(gate, at, reason) VALUES(?,?,?)', (gate, at, reason)).rowcount:
            activity.log('learning', f'{gate} stopped ({reason}); latched until cleared by hand', scanner='asset_fair')
    return latched_stops(con)


def latched_stops(con=None) -> set[str]:
    """Gates whose stop is latched in the ``stops`` table (none before the scanners' database exists)."""
    own = con is None
    if own and not DB.exists():
        return set()
    con = con or _db()
    try:
        return {r[0] for r in con.execute('SELECT gate FROM stops')}
    finally:
        if own:
            con.close()


STOP_CLEARED = 'stop_cleared'  # the activity-log kind of an owner's clear (``clear_stop``)
# The authoritative record of every owner clear, inserted in the same transaction that deletes the latch (#34; RISK BLOCK
# at 02dd160): a clear commits together with its audit row or not at all. The activity event only mirrors a committed row.
STOP_CLEARS_DDL = ('CREATE TABLE IF NOT EXISTS stop_clears(id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, gate TEXT, '
                   'reason TEXT, who TEXT, latched_at TEXT, latched_reason TEXT)')


def _stop_rows(con) -> list[dict]:
    try:
        return [{'gate': g, 'at': at, 'reason': r} for g, at, r in con.execute('SELECT gate, at, reason FROM stops ORDER BY gate')]
    except sqlite3.OperationalError as e:
        if 'no such table' in str(e):
            return []
        raise


def clear_stop(gate: str, reason: str | None, who: str = 'owner-cli') -> dict:
    """The owner's clear of one latched stop (``python -m lab.scanners.engine clear-stop``, README). ``gate`` must name a latched
    stop exactly and ``reason`` must be non-empty; refused under ``STAGING=1`` and when ``DB`` does not exist (a wrong
    LAB_LIVE_DIR must not read as "no stop"). Every refusal raises ValueError having changed nothing.

    One write transaction, taken (``BEGIN IMMEDIATE``) before the stops are read, so no other writer can replace the
    latch between the read and the delete: it deletes exactly the row it read (gate, latched time and reason; a mismatch
    is refused) and inserts the authoritative audit row into ``stop_clears``. A failed commit leaves the stop latched with
    no audit row and no event. Only after the commit is a ``stop_cleared`` activity event appended as a mirror of that row
    (``audit_id``); if that append fails the clear stands, audited in the database, and the result says so (``activity``
    None, ``activity_error``; the CLI exits 1). Returns the stops before and after.

    Nothing in the service calls it: no route, no scheduler job, no automatic unkill. If the early-stop rule still fires,
    the next cycle latches the gate again (``latch_stops``). Sleeve kills (``state.json`` ``killed``, lab/trading/live.py) are a
    different latch and are not touched here."""
    if safety.staging():
        raise ValueError('STAGING=1: the staging preview never clears a stop; nothing was changed')
    reason = (reason or '').strip()
    if not reason:
        raise ValueError('a non-empty --reason is required; nothing was changed')
    if not DB.exists():
        raise ValueError(f'no scanners database at {DB}: set LAB_LIVE_DIR to the live directory (in the production '
                         'container /app/outputs/trading-desk/data/lab-live); nothing was changed')
    con = sqlite3.connect(DB, timeout=10, isolation_level=None)  # no implicit BEGIN: the transaction below is explicit
    try:
        con.execute('BEGIN IMMEDIATE')  # the write lock first: the snapshot and the delete see the same row
        try:
            before = _stop_rows(con)
            row = next((r for r in before if r['gate'] == gate), None)
            if row is None:
                raise ValueError(f"unknown gate {gate!r}: latched are {', '.join(r['gate'] for r in before) or 'none'}; "
                                 'nothing was changed')
            if con.execute('DELETE FROM stops WHERE gate=? AND at IS ? AND reason IS ?',
                           (gate, row['at'], row['reason'])).rowcount != 1:
                raise ValueError(f"{gate!r} is not the latch that was read (latched {row['at']}); nothing was changed")
            con.execute(STOP_CLEARS_DDL)
            audit = {'at': _iso(_now()), 'gate': gate, 'reason': reason, 'who': who, 'latched_at': row['at'],
                     'latched_reason': row['reason']}
            audit = {'id': con.execute('INSERT INTO stop_clears(at, gate, reason, who, latched_at, latched_reason) '
                                       'VALUES(:at, :gate, :reason, :who, :latched_at, :latched_reason)', audit).lastrowid,
                     **audit}
            after = _stop_rows(con)
            con.commit()
        except BaseException:
            con.rollback()
            raise
    finally:
        con.close()
    out = {'db': str(DB), 'gate': gate, 'cleared': row, 'before': before, 'after': after, 'audit': audit}
    try:  # the mirror of a committed audit row, never a claim the database does not hold
        out['activity'] = activity.log(STOP_CLEARED, f'{gate} stop cleared by {who}: {reason}', audit_id=audit['id'],
                                       gate=gate, reason=reason, who=who, latched_at=row['at'],
                                       latched_reason=row['reason'], db=str(DB))
    except Exception as e:
        out.update(activity=None, activity_error=f'{type(e).__name__}: {e}')
    return out


AI_AUTHORS = {'curated': 'research routine (lab/forecasts/forecasts.json)', 'analyst': 'desk analyst (lab/analyst.py)'}


def ai_author(forecast_id) -> str:
    """Who wrote an AI forecast: 'analyst' for the desk analyst's (ids ``analyst-*``, merged in
    ``load_forecasts``), else 'curated' (the research routine's forecasts.json)."""
    return 'analyst' if str(forecast_id or '').startswith('analyst-') else 'curated'


def review_hold(f: dict, now: datetime) -> list[str]:
    """Why an AI forecast may open no new Kalshi demo entry (#2850): the ``review_flags`` the forecaster stored on it
    (``ops/jobs/forecaster.py`` ``review_flags``), and for a curated forecast a ``review_by`` on or before today (UTC),
    the forecaster's own rule. An analyst forecast's ``review_by`` is its post date; it expires after 36 h instead
    (``lab/analyst/documents.py``). Empty means the forecast may trade. Never raises."""
    flags = f.get('review_flags')
    held = [str(x) for x in (flags if isinstance(flags, list) else [flags]) if x]
    rb = str(f.get('review_by') or '')[:10]
    if ai_author(f.get('id')) == 'curated' and rb <= now.date().isoformat() and not any('review_by' in h for h in held):
        held.append(f'review_by {rb or "missing"} has passed')
    return held


def _card(name: str, rows: list, pending: int) -> dict:
    by_session: dict[str, dict] = {}
    for r in rows:  # where does the edge live? (signals before Sept 25 have no session tag)
        b = by_session.setdefault(json.loads(r['meta'] or '{}').get('session', 'untagged'), {'n': 0, 'pnl': 0.0})
        b['n'] += 1
        b['pnl'] += r['pnl']
    pnl = [r['pnl'] for r in rows]
    clusters: dict[str, float] = {}
    for r in rows:
        key = _cluster(name, r['market'], r['created_at'])
        clusters[key] = clusters.get(key, 0.0) + r['pnl']
    n, k = len(pnl), len(clusters)
    mean = sum(pnl) / n if n else None
    per_event = list(clusters.values())
    sd = statistics.stdev(per_event) if k > 2 else None
    t = (sum(per_event) / k) / (sd / math.sqrt(k)) if k > 2 and sd else None  # t across independent events
    status = _status(k, mean, t)
    return {'by_session': by_session, 'resolved': n, 'events': k, 'pending': pending, 'total_pnl': sum(pnl) if n else 0.0, 'mean_pnl': mean, 't_stat': t,
            'hit_rate': sum(p > 0 for p in pnl) / n if n else None, 'status': status,
            'priced_at': 'the signal price at the decision, not a demo fill',  # #2981: the demo fill is not the record
            'unit': 'USD per contract' if name in ('crypto_fair', 'ai_forecast', 'cross_venue', 'event_consensus', 'probability_parity', 'asset_fair', 'weather_fair') else 'USD per $1 set' if name == 'range_arb' else 'return per $1 notional'}


def _row_weighted_brier(rows) -> dict:
    """Brier average over settled ``forecast_outcomes`` rows: **row-weighted** (one row per settled forecast
    mark), never Kalshi-event-weighted -- a release with several strikes (several forecast rows, one event)
    counts each strike once, same as any plain mean over rows. ``n`` is that row count; ``n_events`` (Kalshi-
    event-clustered via ``_cluster``, the same grouping ``version_scorecard`` uses) is reported alongside it as
    the independent sample size, so a caller cannot read event-balance into ``n`` that was never claimed. Only
    ``version_scorecard``'s per-(version, method) groups are themselves computed over one event once; this
    helper is not."""
    n = len(rows)
    ext_rows = [r for r in rows if r['ext_p'] is not None]
    return {'n': n, 'n_events': len({_cluster('ai_forecast', r['market'], '') for r in rows}),
            'ai_brier': sum((r['ai_p'] - r['outcome']) ** 2 for r in rows) / n if n else None,
            'market_brier': sum((r['market_p'] - r['outcome']) ** 2 for r in rows) / n if n else None,
            'ext_brier': sum((r['ext_p'] - r['outcome']) ** 2 for r in ext_rows) / len(ext_rows) if ext_rows else None,
            'ext_n': len(ext_rows),
            'weighting': 'row-weighted: averaged per settled forecast row/mark, not per Kalshi event'}


_CARDS_CACHE: dict = {}  # 'cards' -> (key, built at (monotonic), cards): see ``scorecards``
CARDS_TTL = 120.0


def _cards_key(con) -> tuple:
    """What a scorecard build depends on, cheaply: the database file's identity, mtime, size and SQLite header change
    counter (every commit, from any connection, rewrites the file or its WAL and increments bytes 24..28), any WAL
    file change, and this connection's own change count. A fresh connection on an unchanged file keys the same as the
    one that built the cards, which is right."""
    try:
        st = os.stat(DB)
        with open(DB, 'rb') as f:
            stamp = (st.st_mtime_ns, st.st_size, f.read(28)[24:28])
    except OSError:
        stamp = None
    wal_path = str(DB) + '-wal'
    try:
        w_st = os.stat(wal_path)
        wal_stamp = (w_st.st_mtime_ns, w_st.st_size)
    except OSError:
        wal_stamp = None
    return (str(DB), stamp, wal_stamp, con.total_changes)


def scorecards(con=None) -> dict:
    """Per-scanner scorecards. ``ai_forecast`` stays one card over every AI forecast (its status is what
    gates trading, unchanged); ``ai_forecast_curated`` and ``ai_forecast_analyst`` split the same signals
    by who wrote the forecast, so each author is judged on its own record.

    Cached in-process for ``CARDS_TTL`` seconds while nothing changed (``_cards_key``): the build reads every settled
    signal, calibration row and forecast outcome and parses each signal's ``meta``, and it was run twice per scan
    cycle, once per market read and once per /api/desk request against a 100 MB database (2026-10-14). The cards
    are shared, never mutated by callers (the gate and the service read them)."""
    own = con is None
    con = con or _db()
    try:
        key = _cards_key(con)
        hit = _CARDS_CACHE.get('cards')
        if hit and hit[0] == key and time.monotonic() - hit[1] < CARDS_TTL:
            return hit[2]
        out = _build_scorecards(con)
        _CARDS_CACHE['cards'] = (key, time.monotonic(), out)
        return out
    finally:
        if own:
            con.close()


def _one_per_version(con, rows: list, pending: list) -> tuple[list, list]:
    """The ``ai_forecast`` rows and pending metas less each held signal (``review_flags`` in its meta) whose forecast
    version also has a clean signal: a hold that cleared on a keep signals that version twice (#2854), and the
    scorecard counts it once, as the clean signal that could trade."""
    def pair(meta):
        try:
            m = json.loads(meta or '{}')
        except (TypeError, ValueError):
            m = {}
        m = m if isinstance(m, dict) else {}
        return (m.get('forecast_id'), m.get('version')), bool(m.get('review_flags'))

    clean = {k for k, held in (pair(r['meta']) for r in con.execute("SELECT meta FROM signals WHERE scanner='ai_forecast'"))
             if not held and k[1] is not None}

    def twin(meta) -> bool:
        k, held = pair(meta)
        return held and k in clean

    return [r for r in rows if not twin(r['meta'])], [m for m in pending if not twin(m)]


def _build_scorecards(con) -> dict:
    out = {}
    for name in ('ai_forecast', 'cross_venue', 'event_consensus', 'probability_parity', 'crypto_fair', 'asset_fair', 'weather_fair', 'range_arb', 'news_drift'):
        rows = con.execute('SELECT market, created_at, pnl, meta FROM signals WHERE scanner=? AND resolved_at IS NOT NULL '
                           'AND pnl IS NOT NULL ORDER BY resolved_at', (name,)).fetchall()  # a voided signal has no pnl
        pending = [r['meta'] for r in con.execute('SELECT meta FROM signals WHERE scanner=? AND resolved_at IS NULL', (name,))]
        if name == 'ai_forecast':
            rows, pending = _one_per_version(con, rows, pending)
        out[name] = _card(name, rows, len(pending))
        if name == 'ai_forecast':
            author = lambda meta: ai_author(json.loads(meta or '{}').get('forecast_id'))
            for who, label in AI_AUTHORS.items():
                out[f'ai_forecast_{who}'] = {**_card(name, [r for r in rows if author(r['meta']) == who], sum(author(m) == who for m in pending)),
                                             'author': label, 'gate': 'ai_forecast'}
        if name == 'asset_fair':  # each series has its own study and its own gate (paper_book.allowed)
            out[name]['by_series'] = _by_series(name, rows)
    # Fair comparison only where the market mid is a real price: tight spread (<= 3c) and not
    # already decided (5c-95c). Wide tail quotes make the mid a poor probability and flatter any model.
    rows = con.execute('SELECT window, ticker, model_p, market_p, outcome FROM calibration WHERE outcome IS NOT NULL '
                       'AND spread IS NOT NULL AND spread <= 0.03 AND market_p BETWEEN 0.05 AND 0.95').fetchall()
    windows = {}
    for r in rows:
        w = windows.setdefault(r['window'], {'window': r['window'], 'n': 0, 'events': set(), 'model': 0.0, 'market': 0.0})
        w['n'] += 1
        w['events'].add(r['ticker'].rsplit('-', 1)[0])
        w['model'] += (r['model_p'] - r['outcome']) ** 2
        w['market'] += (r['market_p'] - r['outcome']) ** 2
    out['calibration'] = {
        'chosen_window': best_window(con),
        'windows': [{'window': w['window'], 'n': w['n'], 'events': len(w['events']), 'model_brier': w['model'] / w['n'],
                     'market_brier': w['market'] / w['n']} for w in sorted(windows.values(), key=lambda w: w['window'])],
        'basis': 'settled contracts quoted with spread <= 3c and mid between 5c and 95c; a better Brier is not a '
                 'tradable edge until signal P&L after fees confirms it'}
    outcome_rows = con.execute('SELECT forecast_id, market, ai_p, market_p, ext_p, outcome FROM forecast_outcomes '
                               'WHERE market_p IS NOT NULL AND ai_p IS NOT NULL').fetchall()
    out['ai_vs_market'] = _row_weighted_brier(outcome_rows)
    out['ai_vs_market']['by_author'] = {}
    by_author: dict[str, list] = {}
    for r in outcome_rows:
        by_author.setdefault(ai_author(r['forecast_id']), []).append(r)
    for who, rows in by_author.items():
        out['ai_vs_market']['by_author'][who] = _row_weighted_brier(rows)
    out['ai_vs_market']['by_version'] = version_scorecard(con)
    out['asset_calibration'] = asset_calibration(con)
    return out


def version_scorecard(con) -> dict:
    """Brier delta by exact forecast identity (SYNC-20260926-C21, #122; method+version keying, #200): the
    frozen ``version``/``method`` on ``forecast_outcomes`` (copied from the mark scored at settlement), never
    the forecast's current, mutable fields. Only the settling version is scored: ``forecast_outcomes`` holds one
    row per forecast, scored from its last mark before settlement, so a version revised before its market settled
    never gets a score of its own here (its marks stay in ``forecast_marks``). Rows without a two-sided mid
    (``market_p IS NULL``) are left out. ``version`` is forecast-local (the forecast's own tag, or one
    derived from its own ``updated_at``/probability, see ``_version``) -- it is not a cohort id shared across
    producers, so the same tag (e.g. ``v1``) can be stamped independently by two different methods (a curated
    forecast and an analyst forecast). Groups are therefore keyed by the exact ``(version, method)`` pair, and
    each group reports both fields, so equal version tags from different methods are never combined under one
    row. Grouped-within-key by Kalshi event too (one release's strikes count once, the same clustering
    ``_cluster`` uses for the P&L scanners), so ``n_events`` is the sample size to read, not ``n_marks``
    (settled forecast rows): a multi-strike release must not inflate one version's apparent N. A settled
    forecast whose scoring mark predates provenance has ``method IS NULL`` and is grouped under
    ``legacy/unversioned`` regardless of its (carried-over, not authoritative) ``version`` tag: reported, never
    rewritten or backfilled."""
    rows = con.execute('SELECT market, version, method, ai_p, market_p, outcome FROM forecast_outcomes '
                       'WHERE market_p IS NOT NULL AND ai_p IS NOT NULL').fetchall()
    groups: dict[str, dict] = {}
    for r in rows:
        version, method = (r['version'], r['method']) if r['method'] else ('legacy/unversioned', 'legacy/unversioned')
        key = 'legacy/unversioned' if method == 'legacy/unversioned' else f'{version}::{method}'
        g = groups.setdefault(key, {'version': version, 'method': method, 'n_marks': 0, 'events': set(),
                                    'ai_sq': 0.0, 'market_sq': 0.0})
        g['n_marks'] += 1
        g['events'].add(_cluster('ai_forecast', r['market'], ''))
        g['ai_sq'] += (r['ai_p'] - r['outcome']) ** 2
        g['market_sq'] += (r['market_p'] - r['outcome']) ** 2
    out = {}
    for key, g in groups.items():
        ai_brier, market_brier = g['ai_sq'] / g['n_marks'], g['market_sq'] / g['n_marks']
        out[key] = {'version': g['version'], 'method': g['method'], 'n_marks': g['n_marks'], 'n_events': len(g['events']),
                    'ai_brier': ai_brier, 'market_brier': market_brier, 'brier_delta': market_brier - ai_brier}
    return out


def asset_calibration(con) -> dict:
    """asset_fair's window competition per underlying, on the same fair basis as crypto's."""
    rows = con.execute('SELECT underlying, window, ticker, model_p, market_p, outcome FROM asset_calibration WHERE outcome IS NOT NULL '
                       'AND spread IS NOT NULL AND spread <= 0.03 AND market_p BETWEEN 0.05 AND 0.95').fetchall()
    cells: dict[tuple, dict] = {}
    for r in rows:
        w = cells.setdefault((r['underlying'], r['window']), {'window': r['window'], 'n': 0, 'events': set(), 'model': 0.0, 'market': 0.0})
        w['n'] += 1
        w['events'].add(r['ticker'].rsplit('-', 1)[0])
        w['model'] += (r['model_p'] - r['outcome']) ** 2
        w['market'] += (r['market_p'] - r['outcome']) ** 2
    return {u: {'chosen_window': best_asset_window(con, u),
                'windows': [{'window': w['window'], 'n': w['n'], 'events': len(w['events']), 'model_brier': w['model'] / w['n'],
                             'market_brier': w['market'] / w['n']} for (uu, _), w in sorted(cells.items()) if uu == u]}
            for u in ASSET_UNDERLYINGS}


def recent_signals(limit: int = 40) -> list[dict]:
    from lab.predmarkets import kalshi_names
    con = _db()
    rows = con.execute('SELECT * FROM signals ORDER BY created_at DESC LIMIT ?', (limit,)).fetchall()
    out = [{**dict(r), 'meta': json.loads(r['meta'] or '{}'),
            'name': kalshi_names.name(con, r['market']) if r['market'].startswith('KX') else r['market']} for r in rows]
    con.commit()
    con.close()
    return out


def headlines(limit: int = 40) -> list[dict]:
    con = _db()
    rows = con.execute('SELECT * FROM headlines ORDER BY at DESC LIMIT ?', (limit,)).fetchall()
    return [{**dict(r), 'symbols': json.loads(r['symbols'] or '[]')} for r in rows]


# ------------------------------------------------------------------ orchestration

def _demo_client():
    """The Kalshi demo account, when configured and trading is on (KALSHI_DEMO_TRADING=0 turns it off; STAGING=1 always)."""
    from lab.trading import safety
    if safety.staging():
        safety.skipped('scanners.demo (kalshi_trader)')
        return None
    if os.environ.get('KALSHI_DEMO_TRADING', '1') != '1':
        return None
    from lab.predmarkets.kalshi_account import Kalshi
    k = Kalshi('demo')
    return k if k.configured else None


def run_all() -> dict:
    """One scan cycle (every 5 minutes): every scanner, then the Kalshi book's entries, exits and marks. The ``STOPPED``
    scanners stopped scanning on 2026-11-22 (owner, simplify step 13): their stored signals still settle here and their
    scorecards still read; the one-minute fast cycle that served them went too."""
    from lab.predmarkets import forecast_feed, paper_book
    with _lock, _cycle_scope():
        try:  # new forecasts apply only here, at a cycle boundary, before any scanner reads one (#44)
            feed = forecast_feed.refresh(_now())
        except Exception as e:  # scrubbed of FORECAST_FEED_TOKEN like the feed's own errors: this goes to the log
            feed = {'error': forecast_feed.scrub(f'{type(e).__name__}: {e}')[:200]}
        con = _db()
        started = _iso(_now())
        cards0 = scorecards(con)
        before = {k: v['status'] for k, v in cards0.items() if isinstance(v, dict) and 'status' in v}
        gate = gates(cards0, latch_stops(con, cards0))  # asset_fair's per-series statuses, early stops latched
        con.commit()
        result = {'forecast_feed': feed}
        jobs = (('ai_forecast', scan_forecasts), ('event_consensus', scan_event_consensus),
                ('probability_parity', scan_probability_parity), ('range_arb', scan_ranges), ('social', scan_social),
                ('reddit', scan_reddit))
        for name, fn in jobs:
            try:
                result[name] = fn(con)
                con.commit()
            except Exception as e:
                result[name] = {'error': f'{type(e).__name__}: {e}'[:200]}
        placed, exited, demo_rows, demo_fills, demo_exits = [], [], [], [], []
        book = lambda t: _get(f'{KALSHI}/markets/{t}/orderbook')['orderbook_fp']
        fresh = []
        try:  # the simulation: size and fill new (and not yet booked, still open) signals against production depth
            paper_book.schema(con)
            fresh = [dict(r) for r in con.execute(
                'SELECT s.* FROM signals s LEFT JOIN paper_orders p ON p.signal_id = s.id WHERE p.id IS NULL '
                'AND (s.created_at >= ? OR (s.created_at >= ? AND s.close_at > ?)) ORDER BY s.created_at',
                (started, _iso(_now() - timedelta(hours=24)), _iso(_now() + timedelta(minutes=10))))]
            placed = paper_book.trade(con, fresh, book, gate)
            con.commit()
            exited = paper_book.exits(con, book)
            con.commit()
        except Exception as e:
            result['paper'] = {'error': f'{type(e).__name__}: {e}'[:200]}
        demo = _demo_client()
        if demo:  # the real demo account: same signals, real orders
            from lab.predmarkets import kalshi_trader
            from lab.predmarkets.kalshi_account import public
            try:
                withdrawn = kalshi_trader.withdraw(con, demo, gate)  # resting entries of scanners that may no longer trade
                con.commit()
                demo_rows = kalshi_trader.place(con, demo, [s for s in fresh if s['created_at'] >= started], gate, public)
                demo_fills = kalshi_trader.manage(con, demo)
                demo_exits = kalshi_trader.exits(con, demo, public, statuses=gate)  # shadow-only scanners' bets settle
                con.commit()
                kalshi_trader.log(demo_rows, demo_fills, demo_exits, con, withdrawn=withdrawn)
            except Exception as e:
                result['demo'] = {'error': f'{type(e).__name__}: {e}'[:200]}
        result['resolved'] = resolve(con)
        try:
            result['retained'] = retain(con)
        except Exception as e:
            result['retained'] = {'error': f'{type(e).__name__}: {e}'[:200]}
        settled = paper_book.settle(con)
        marked = paper_book.mark(con, lambda t: _cycle_get(f'{KALSHI}/markets/{t}')['market'])
        con.commit()
        from lab.predmarkets import poly_shadow  # the Polymarket shadow legs of parity signals (no order is ever sent)
        try:
            result['poly_shadow'] = poly_shadow.settle(con, lambda url: _cycle_get(url, {'User-Agent': 'Mozilla/5.0'}))
            con.commit()
        except Exception as e:
            result['poly_shadow'] = {'error': f'{type(e).__name__}: {e}'[:200]}
        paper_book.log_cycle(placed, settled, exited)
        result['paper'] = result.get('paper') or {'orders': len(placed), 'filled': sum(1 for r in placed if r['contracts']),
                                                  'exited': len(exited), 'settled': len(settled), 'marked': marked}
        result['demo'] = result.get('demo') or {'sent': sum(1 for r in demo_rows if r['order_id']), 'fills': len(demo_fills),
                                                'exits': len(demo_exits)}
        cards = scorecards(con)
        for name, status in before.items():
            if cards[name]['status'] != status:
                activity.log('learning', f'{name} moved from {status} to {cards[name]["status"]} '
                                         f'after {cards[name]["resolved"]} settled signals', scanner=name)
        a, r, e = (result.get(k, {}) for k in ('ai_forecast', 'range_arb', 'event_consensus'))
        new = sum(y.get('signals', 0) for y in (a, r, e))  # ai_forecast also counts cross_venue
        social = {**(result.get('social', {}).get('sentiment') or {}), **(result.get('reddit', {}).get('sentiment') or {})}
        mood = ', '.join(f'{k} {v:+.2f}' for k, v in social.items())
        activity.log('scan', f"Marked {a.get('forecasts', '?')} AI forecasts, "
                             f"{e.get('games_in_window', '?')} games vs Polymarket, {r.get('events', '?')} range events "
                             f"→ {new} new signals, {result['resolved']} settled"
                             + (f"; social mood: {mood}" if mood else ''), **{k: v for k, v in result.items()})
        con.close()
        return result


def main(argv=None) -> int:
    """``python -m lab.scanners.engine clear-stop <gate> --reason TEXT``: the owner's audited clear of one latched scanner stop
    (``clear_stop``). Prints the stops before and after and exits 0; a refusal changes nothing and exits 2; a clear whose
    activity-log mirror failed (audited in the database only) exits 1."""
    import argparse
    import sys
    ap = argparse.ArgumentParser(prog='python -m lab.scanners.engine')
    sub = ap.add_subparsers(dest='cmd', required=True)
    c = sub.add_parser('clear-stop', help="the owner's audited clear of one latched scanner stop")
    c.add_argument('gate', help='the exact latched gate, e.g. asset_fair:KXWTI')
    c.add_argument('--reason', help='why it is cleared (required; recorded in the activity log)')
    args = ap.parse_args(argv)
    try:
        out = clear_stop(args.gate, args.reason)
    except ValueError as e:
        print(f'clear-stop: refused: {e}', file=sys.stderr)
        return 2
    print(json.dumps(out, indent=1, default=str))
    print(f"clear-stop: {out['gate']} cleared and audited in {out['db']} (stop_clears id {out['audit']['id']}); if its "
          'early-stop rule still fires, the next scanner cycle latches it again', file=sys.stderr)
    if out['activity'] is None:
        print(f"clear-stop: the activity-log mirror failed ({out['activity_error']}): the clear stands and is audited only "
              'in the database; the Desk activity feed does not show it', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

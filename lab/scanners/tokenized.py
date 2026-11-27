"""Tokenized stock and ETF 24/7 overnight price discovery engine.

Surveys 24/7 equity perpetuals (Hyperliquid trade.xyz, the deepest overnight market) and tokenized spot
(OKX, Bybit xStocks) for the overnight-perp-lead universe (``DEFAULT_SYMBOLS``) while regular US cash equity
sessions (Alpaca) are closed.

Computes overnight price discovery signals:
- ``overnight_gap_bp``: tokenized mark relative to official NYSE regular session close;
- ``gap_direction``: directional tilt ('bullish', 'bearish', 'neutral');
- ``gap_dispersion``: cross-sectional dispersion across the basket (idiosyncratic vs macro beta);
- ``gap_signals()``: structured output for morning brief and pre-market preview.

Zero-cost, free public keyless endpoints only.
"""
from __future__ import annotations

import json
import math
import statistics
import threading
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from lab import paths
from lab.calendars import nyse as nyse_calendar
from lab.desk.sentiment import loads as enabled

NY = ZoneInfo('America/New_York')

# The overnight-perp-lead study's universe (lab/experiments/overnight-perp-lead.toml): the names whose overnight
# accuracy is measured. Every name has a Hyperliquid trade.xyz perp; Bybit and OKX tokens cover some of them.
DEFAULT_SYMBOLS = ('SPY', 'QQQ', 'NVDA', 'TSLA', 'AAPL', 'MSFT', 'META', 'GOOGL', 'AMZN', 'AMD', 'MU', 'ORCL', 'PLTR',
                   'COIN', 'HOOD', 'MSTR', 'INTC', 'CRCL', 'TSM', 'NFLX', 'LLY', 'SNDK', 'CRWV', 'BABA')

# Venue tickers for a US symbol. Only tokenized or equity-perp forms: a bare ``NVDAUSDT`` or ``SPY-USDT`` guess can
# be a crypto coin that shares the ticker, whose price would read as a huge "gap".
HL_INDEX_PERPS = {'SPY': 'XYZ:SP500', 'QQQ': 'XYZ:XYZ100'}
VENUES = ('hyperliquid', 'okx', 'bybit')   # 'all': each venue's mark; the price is the first in this order


def venue_tickers(venue: str, symbol: str) -> tuple[str, ...]:
    """The tickers ``symbol`` trades under on ``venue`` (normalized: upper case, no ``-`` or ``/``)."""
    if venue == 'hyperliquid':
        return (HL_INDEX_PERPS.get(symbol, f'XYZ:{symbol}'),)
    if venue == 'okx':
        return (f'X{symbol}USDT', f'X{symbol}USDC')
    if venue == 'bybit':
        return (f'{symbol}XUSDT',)
    return ()


HL_INFO_URL = 'https://api.hyperliquid.xyz/info'
HL_DEX = 'xyz'   # trade.xyz, the HIP-3 equity perps dex
# Two venues further apart than this on one name: the mark is disputed and the name is no order candidate.
MAX_VENUE_SPREAD_BP = 150.0
# A name is an order candidate only when this many venues have a gap and agree (risk review of #2502): one venue's
# bad mark (a stale reference, a glitch) would otherwise set the side and, through the implied price, the size.
MIN_AGREEING_VENUES = 2
BYBIT_SPOT_URL = 'https://api.bybit.com/v5/market/tickers?category=spot'
OKX_SPOT_URL = 'https://www.okx.com/api/v5/market/tickers?instType=SPOT'

DEFAULT_THRESHOLD_BP = 15.0        # minimum basis points to classify as bullish/bearish
DEFAULT_NOISE_FLOOR_BP = 15.0      # the size tiers the measured accuracy is reported in (ACCURACY_TIERS)
DEFAULT_CONVICTION_FLOOR_BP = 40.0
# The study whose dev window measures how often the overnight move called the open gap's sign, by size tier.
ACCURACY_RESULTS = paths.RESULTS / 'overnight_perp_lead.json'
ACCURACY_SOURCE = 'overnight-perp-lead dev window (Hyperliquid trade.xyz perps, 20:00 to 12:00 UTC)'
ACCURACY_TIERS = ((DEFAULT_NOISE_FLOOR_BP, 'under_15bp'), (DEFAULT_CONVICTION_FLOOR_BP, '15_to_40bp'),
                  (math.inf, 'over_40bp'))
CACHE_TTL = 60.0                   # cache public API hits for 60 seconds
# A daily bar read sooner than this after its session's close may still move (closing auction, vendor settle).
REFERENCE_SETTLE = timedelta(minutes=15)
# A candidate's protection (#2400): the sleeve sends market orders only; nothing places or checks a stop.
NO_STOP = 'not sent: no stop order exists'
REGULAR_HOURS = 'regular_hours: the NYSE session is open, so the gap is no longer an overnight signal'
# #2353 (owner approved 2026-11-13): the open session (10:00 ET) trades the gap read the minute before the 09:30 bell.
# A pre-open reading older than this, or from another New York day, gives no candidate.
PRE_OPEN_MAX_AGE = timedelta(minutes=60)
STALE_PRE_OPEN = "stale_signal: the pre-open reading is not from the minute before this morning's bell"
OKX_CANDLES_URL = 'https://www.okx.com/api/v5/market/history-candles'
BYBIT_KLINE_URL = 'https://api.bybit.com/v5/market/kline'
_CACHE: dict[str, tuple[float, dict]] = {}
_LOCK = threading.Lock()


def _get_json(url: str, body: dict | None = None, timeout: int = 15):
    """GET ``url``, or POST ``body`` as JSON to it (Hyperliquid's info endpoint)."""
    import sys
    ng = sys.modules.get('tests.netguard')
    if ng is not None and getattr(ng, '_installed', False):
        raise OSError(f'tests.netguard: network access to {url!r} is disabled in tests')
    headers = {'User-Agent': 'polymarket-research-desk/tokenized-discovery', 'Accept': 'application/json'}
    if body is not None:
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(), headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def session_state(t: datetime) -> tuple[str, str | None]:
    """(New York date YYYY-MM-DD, NYSE state) at ``t``:
    ``pre`` (04:00-09:30), ``open`` (09:30 to regular/early close),
    ``after`` (close to 20:00), ``closed`` (overnight/weekend) or ``holiday``.
    """
    local = t.astimezone(NY)
    day, minutes = local.date(), local.hour * 60 + local.minute
    if not nyse_calendar.covers(day):
        return day.isoformat(), None
    if day.weekday() >= 5:
        return day.isoformat(), 'closed'
    if day.isoformat() in nyse_calendar.HOLIDAYS:
        return day.isoformat(), 'holiday'
    h, m = nyse_calendar.close_time(day)
    close_min = h * 60 + m
    if 240 <= minutes < 570:
        state = 'pre'
    elif 570 <= minutes < close_min:
        state = 'open'
    elif close_min <= minutes < 1200:
        state = 'after'
    else:
        state = 'closed'
    return day.isoformat(), state


def is_overnight(t: datetime) -> bool:
    """Whether cash equity market is outside regular US trading hours."""
    _, state = session_state(t)
    return state != 'open'


def reference_session_date(t: datetime) -> date:
    """The calendar date of the latest completed NYSE regular trading session."""
    local = t.astimezone(NY)
    day = local.date()
    h, m = nyse_calendar.close_time(day) if nyse_calendar.covers(day) else (16, 0)
    has_closed_today = (
        day.weekday() < 5
        and day.isoformat() not in nyse_calendar.HOLIDAYS
        and (local.hour * 60 + local.minute) >= (h * 60 + m)
    )
    cur = day if has_closed_today else day - timedelta(days=1)
    while cur.weekday() >= 5 or (nyse_calendar.covers(cur) and cur.isoformat() in nyse_calendar.HOLIDAYS):
        cur -= timedelta(days=1)
    return cur


def session_close_utc(day: date) -> datetime:
    """The UTC time ``day``'s regular NYSE session closed (16:00 New York, or the early close)."""
    h, m = nyse_calendar.close_time(day) if nyse_calendar.covers(day) else (16, 0)
    return datetime(day.year, day.month, day.day, h, m, tzinfo=NY).astimezone(timezone.utc)


def _netguarded() -> bool:
    import sys
    ng = sys.modules.get('tests.netguard')
    return ng is not None and bool(getattr(ng, '_installed', False))


def cached_bars(symbol: str, refresh: bool = False):
    """``(daily bars, when their cache file was written, UTC)`` from ``lab.data.loaders``."""
    from lab.data import loaders as data
    frame = data.bars(symbol, refresh=refresh)
    path = data.cache_path(symbol)
    return frame, (datetime.fromtimestamp(path.stat().st_mtime, timezone.utc) if path.exists() else None)


def reference_close(symbol: str, ref_date: date, load=cached_bars) -> tuple[float | None, str | None]:
    """``(close, None)``: ``symbol``'s close of the ``ref_date`` regular session, from a bar dated exactly ``ref_date``
    that was fetched at least ``REFERENCE_SETTLE`` after that session closed; else ``(None, reason)``.

    Never the last row by position (#2400): on 2026-11-12 that row was the 11-10 close before the open (one session
    stale) and the in-progress 11-12 bar during the session. A cache that fails a check is re-fetched once.
    ``load(symbol, refresh)`` returns ``(frame, fetched_at)``."""
    reason = 'no_bars'
    settled = session_close_utc(ref_date) + REFERENCE_SETTLE
    for refresh in (False, True):
        try:
            frame, fetched = load(symbol, refresh)
        except Exception as e:
            reason = f'load_failed: {type(e).__name__}'
            continue
        if frame is None or frame.empty or 'close' not in frame:
            reason = 'no_bars'
            continue
        dates = [ts.date() for ts in frame.index]
        if ref_date not in dates:
            last = max(dates)
            reason = (f'stale_reference: the last bar is {last}, the reference session is {ref_date}' if last < ref_date
                      else f'missing_reference: no bar dated {ref_date}')
            continue
        if fetched is None or fetched < settled:
            when = fetched.strftime('%Y-%m-%dT%H:%MZ') if fetched else 'at an unknown time'
            reason = f'reference_not_final: the {ref_date} bar was fetched {when}, before its close settled'
            continue
        close = float(frame['close'].iloc[dates.index(ref_date)])
        if not close > 0:
            reason = f'bad_reference: close {close} on {ref_date}'
            continue
        return close, None
    return None, reason


def parse_bybit_tickers(data: dict) -> dict[str, dict]:
    """Parse Bybit spot tickers into a symbol-keyed map."""
    out = {}
    items = (data.get('result') or {}).get('list') or []
    for item in items:
        sym = item.get('symbol')
        if not sym:
            continue
        try:
            bid = float(item['bid1Price']) if item.get('bid1Price') else None
            ask = float(item['ask1Price']) if item.get('ask1Price') else None
            last = float(item['lastPrice']) if item.get('lastPrice') else None
        except (ValueError, TypeError):
            continue
        mid = round((bid + ask) / 2.0, 4) if (bid is not None and ask is not None and bid > 0 and ask > 0) else last
        price = mid if mid is not None else last
        if price is not None:
            out[sym.upper()] = {
                'symbol': sym.upper(),
                'bid': bid,
                'ask': ask,
                'last': last,
                'price': price,
                'volume24h': float(item.get('volume24h') or 0.0),
            }
    return out


def parse_okx_tickers(data: dict) -> dict[str, dict]:
    """Parse OKX public spot tickers into a symbol-keyed map."""
    out = {}
    items = data.get('data') or []
    for item in items:
        inst = item.get('instId')
        if not inst:
            continue
        try:
            bid = float(item['bidPx']) if item.get('bidPx') else None
            ask = float(item['askPx']) if item.get('askPx') else None
            last = float(item['last']) if item.get('last') else None
        except (ValueError, TypeError):
            continue
        mid = round((bid + ask) / 2.0, 4) if (bid is not None and ask is not None and bid > 0 and ask > 0) else last
        price = mid if mid is not None else last
        if price is not None:
            out[inst.upper()] = {
                'symbol': inst.upper(),
                'bid': bid,
                'ask': ask,
                'last': last,
                'price': price,
            }
    return out


def parse_hyperliquid_ctxs(data) -> dict[str, dict]:
    """Parse Hyperliquid ``metaAndAssetCtxs`` (``[meta, ctxs]``) into a map keyed by upper-case coin name."""
    out: dict[str, dict] = {}
    if not isinstance(data, list) or len(data) < 2:
        return out
    for asset, ctx in zip((data[0] or {}).get('universe') or [], data[1] or []):
        coin = asset.get('name')
        try:
            mid = float(ctx['midPx']) if ctx.get('midPx') else None
            mark = float(ctx['markPx']) if ctx.get('markPx') else None
            bid, ask = (float(x) for x in ctx['impactPxs']) if ctx.get('impactPxs') else (None, None)
        except (ValueError, TypeError, KeyError):
            continue
        price = mid or mark
        if coin and price and price > 0:
            out[coin.upper()] = {'symbol': coin.upper(), 'coin': coin, 'bid': bid, 'ask': ask, 'last': mark,
                                 'price': price, 'volume24h': float(ctx.get('dayNtlVlm') or 0.0)}
    return out


def fetch_venue_tickers(venue: str = 'bybit', get=None) -> dict[str, dict]:
    """Every ticker one venue quotes, keyed by its upper-case symbol; ``{}`` when the venue does not answer."""
    getter = get or _get_json
    if venue == 'hyperliquid':
        def fetch():
            return parse_hyperliquid_ctxs(getter(HL_INFO_URL, {'type': 'metaAndAssetCtxs', 'dex': HL_DEX}))
    elif venue == 'okx':
        def fetch():
            return parse_okx_tickers(getter(OKX_SPOT_URL))
    elif venue == 'bybit':
        def fetch():
            return parse_bybit_tickers(getter(BYBIT_SPOT_URL))
    else:
        raise ValueError(f"Unsupported tokenized venue: {venue}")

    if get is None:
        with _LOCK:
            hit = _CACHE.get(venue)
            if hit and (time.time() - hit[0] < CACHE_TTL):
                return hit[1]
    try:
        parsed = fetch()
    except Exception:
        parsed = {}
    if get is None:
        with _LOCK:
            _CACHE[venue] = (time.time(), parsed)
    return parsed


_REFERENCE_MARKS: dict[tuple[str, int], float | None] = {}


def hyperliquid_reference_mark(coin: str, close_utc: datetime, get=None) -> float | None:
    """The perp's price at ``close_utc`` (the open of its hourly candle starting then), or None.

    A Hyperliquid gap is the perp against itself at the reference close, as the study measured it: the index perps
    (``xyz:SP500``, ``xyz:XYZ100``) quote index levels, not SPY or QQQ prices, and a perp carries a basis."""
    ts = int(close_utc.timestamp() * 1000)
    key = (coin, ts)
    if get is None and key in _REFERENCE_MARKS:
        return _REFERENCE_MARKS[key]
    getter = get or _get_json
    try:
        rows = getter(HL_INFO_URL, {'type': 'candleSnapshot',
                                    'req': {'coin': coin, 'interval': '1h', 'startTime': ts, 'endTime': ts + 3_600_000}})
        mark = next((float(r['o']) for r in rows or [] if int(r['t']) == ts), None)
    except Exception:
        return None   # not cached: the next call asks again
    mark = mark if mark and mark > 0 else None
    if get is None and mark is not None:
        _REFERENCE_MARKS[key] = mark
    return mark


def pre_open_minute(t: datetime) -> datetime:
    """The UTC start of the last minute before the 09:30 New York bell on ``t``'s New York day."""
    local = t.astimezone(NY)
    return datetime(local.year, local.month, local.day, 9, 29, tzinfo=NY).astimezone(timezone.utc)


def venue_mark_at(venue: str, ticker: str, minute: datetime, get=None) -> float | None:
    """The close of ``ticker``'s one-minute candle starting at ``minute`` on ``venue``, or None (no trade, no
    answer). ``ticker`` is the venue's own name (``xyz:NVDA``, ``XNVDA-USDT``, ``NVDAXUSDT``)."""
    getter = get or _get_json
    ms = int(minute.timestamp() * 1000)
    try:
        if venue == 'hyperliquid':
            rows = getter(HL_INFO_URL, {'type': 'candleSnapshot',
                                        'req': {'coin': ticker, 'interval': '1m', 'startTime': ms, 'endTime': ms + 60_000}})
            close = next((float(r['c']) for r in rows or [] if int(r['t']) == ms), None)
        elif venue == 'okx':
            rows = getter(f'{OKX_CANDLES_URL}?instId={ticker}&bar=1m&after={ms + 60_000}&limit=1').get('data') or []
            close = next((float(r[4]) for r in rows if int(r[0]) == ms), None)
        elif venue == 'bybit':
            rows = (getter(f'{BYBIT_KLINE_URL}?category=spot&symbol={ticker}&interval=1&start={ms}&end={ms}&limit=1')
                    .get('result') or {}).get('list') or []
            close = next((float(r[4]) for r in rows if int(r[0]) == ms), None)
        else:
            return None
    except Exception:
        return None
    return close if close and close > 0 else None


def _match(tickers: dict[str, dict], wanted: tuple[str, ...]) -> dict | None:
    norm = {k.replace('/', '').replace('-', '').upper(): v for k, v in tickers.items()}
    return next((norm[w] for w in wanted if w in norm), None)


def fetch_tokenized_prices(
    symbols: tuple[str, ...] | list[str] = DEFAULT_SYMBOLS,
    venue: str = 'all',
    get=None,
    reference_utc: datetime | None = None,
    at_minute: datetime | None = None,
) -> dict[str, dict]:
    """Each symbol's quote on every venue asked (``quotes``), and the first venue's in ``VENUES`` order at the top.

    A Hyperliquid quote carries ``reference_mark``, the perp at ``reference_utc`` (None if that cannot be read). With
    ``at_minute`` each price is that minute's candle close (``venue_mark_at``) instead of the live quote, with no bid
    or ask; a venue with no candle for it gives no quote."""
    venues = VENUES if venue in ('all', 'auto') else (venue,)
    out: dict[str, dict] = {}
    for v in venues:
        tickers = fetch_venue_tickers(venue=v, get=get)
        if not tickers:
            continue
        for sym in symbols:
            hit = _match(tickers, venue_tickers(v, sym))
            if not hit or not hit.get('price'):
                continue
            quote = {'venue': v, 'token_symbol': hit.get('symbol'), 'price': float(hit['price']),
                     'bid': hit.get('bid'), 'ask': hit.get('ask')}
            if at_minute is not None:
                price = venue_mark_at(v, hit.get('coin') or hit['symbol'], at_minute, get)
                if price is None:
                    continue
                quote.update(price=price, bid=None, ask=None)
            if v == 'hyperliquid':
                quote['reference_mark'] = (hyperliquid_reference_mark(hit['coin'], reference_utc, get)
                                           if reference_utc is not None else None)
            row = out.setdefault(sym, {'symbol': sym, **quote, 'quotes': {}})
            row['quotes'][v] = quote
    return out


def measured_accuracy(path: Path | None = None) -> dict:
    """How often the overnight move called the cash open gap's sign, by size tier, from the overnight-perp-lead dev
    run (``gap_accuracy``). ``{'measured': False, 'reason': ...}`` when no such measurement is committed.

    It is the share of sessions the overnight move had the open gap's sign, not a trading result: that study found
    trading at the open on it loses after costs (``lab/results/overnight_perp_lead.md``)."""
    path = path or ACCURACY_RESULTS
    try:
        acc = json.loads(path.read_text(encoding='utf-8'))['gap_accuracy']
    except (OSError, ValueError, KeyError, TypeError) as e:
        return {'measured': False, 'reason': f'no measurement: {type(e).__name__} reading {path.name}'}
    if not acc.get('samples'):
        return {'measured': False, 'reason': f'no measurement: {path.name} has no samples'}
    return {
        'measured': True,
        'source': ACCURACY_SOURCE,
        'window': acc.get('window'),
        'samples': acc['samples'],
        'names': acc.get('names'),
        'overall_hit_rate_pct': acc.get('hit_rate_pct'),
        'correlation': acc.get('correlation'),
        'mae_bp': acc.get('mae_bp'),
        'tiers': acc.get('tiers') or {},
    }


def tier_hit_rate(gap_bp: float, accuracy: dict) -> float | None:
    """The measured sign hit rate of the size tier ``gap_bp`` falls in, or None when unmeasured."""
    if not accuracy.get('measured'):
        return None
    name = next(n for hi, n in ACCURACY_TIERS if abs(gap_bp) < hi)
    return (accuracy['tiers'].get(name) or {}).get('hit_rate_pct')


def _quote_gap_bp(quote: dict, close: float) -> float | None:
    """A quote's overnight gap: a perp against itself at the reference close; a 1:1 token against the close."""
    if quote.get('venue') == 'hyperliquid':
        ref = quote.get('reference_mark')
        return round((quote['price'] / ref - 1) * 10000.0, 1) if ref else None
    return round((quote['price'] / close - 1) * 10000.0, 1)


def compute_overnight_gaps(
    tokenized: dict[str, dict],
    prev_closes: dict[str, float],
    threshold_bp: float = DEFAULT_THRESHOLD_BP,
    accuracy: dict | None = None,
) -> dict:
    """Each symbol's gap in basis points, its direction and the measured hit rate of its size tier.

    The gap is the first venue's in ``VENUES`` order that has one; ``tokenized_price`` is the stock price it implies
    (the close moved by the gap), which is what an order is sized on. Two venues further apart than
    ``MAX_VENUE_SPREAD_BP`` mark the symbol ``disputed``; fewer than ``MIN_AGREEING_VENUES`` with a gap leave it
    uncorroborated. Either way it is shown, never an order candidate."""
    accuracy = accuracy if accuracy is not None else {'measured': False, 'reason': 'not supplied'}
    sym_results = {}
    gaps: list[float] = []

    for sym, tok in tokenized.items():
        close = prev_closes.get(sym)
        if close is None or close <= 0:
            continue
        quotes = tok.get('quotes') or {tok.get('venue') or 'unknown': tok}
        venue_gaps = {v: g for v, q in quotes.items() if (g := _quote_gap_bp(q, close)) is not None}
        if not venue_gaps:
            continue
        primary = next(v for v in (*VENUES, *venue_gaps) if v in venue_gaps)
        gap_bp = venue_gaps[primary]
        spread = round(max(venue_gaps.values()) - min(venue_gaps.values()), 1)
        gaps.append(gap_bp)

        if gap_bp >= threshold_bp:
            direction = 'bullish'
        elif gap_bp <= -threshold_bp:
            direction = 'bearish'
        else:
            direction = 'neutral'
        abs_gap = abs(gap_bp)
        if abs_gap < DEFAULT_NOISE_FLOOR_BP:
            conf, conviction = 'low', 'noise'
        elif abs_gap < DEFAULT_CONVICTION_FLOOR_BP:
            conf, conviction = 'moderate', 'moderate'
        else:
            conf, conviction = 'high', 'high'

        q = quotes[primary]
        sym_results[sym] = {
            'symbol': sym,
            'token_symbol': q.get('token_symbol'),
            'tokenized_price': round(close * (1 + gap_bp / 10000.0), 4),
            'venue_mark': q.get('price'),
            'prev_close': close,
            'overnight_gap_bp': gap_bp,
            'direction': direction,
            'confidence': conf,
            'conviction': conviction,
            'expected_hit_rate_pct': tier_hit_rate(gap_bp, accuracy),
            'bid': q.get('bid'),
            'ask': q.get('ask'),
            'venue': primary,
            'venue_gaps_bp': venue_gaps,
            'venue_spread_bp': spread,
            'disputed': spread > MAX_VENUE_SPREAD_BP,
            'corroborated': len(venue_gaps) >= MIN_AGREEING_VENUES and spread <= MAX_VENUE_SPREAD_BP,
        }

    if not gaps:
        return {
            'symbols': {},
            'mean_gap_bp': 0.0,
            'median_gap_bp': 0.0,
            'gap_dispersion': 0.0,
            'composite_direction': 'neutral',
            'composite_confidence': 'low',
        }

    mean_gap = round(sum(gaps) / len(gaps), 1)
    median_gap = round(float(statistics.median(gaps)), 1)
    if len(gaps) > 1:
        dispersion = round(math.sqrt(sum((g - mean_gap) ** 2 for g in gaps) / (len(gaps) - 1)), 1)
    else:
        dispersion = 0.0

    if mean_gap >= threshold_bp:
        comp_direction = 'bullish'
    elif mean_gap <= -threshold_bp:
        comp_direction = 'bearish'
    else:
        comp_direction = 'neutral'

    # Composite confidence: high when mean gap exceeds conviction floor and dispersion is controlled
    abs_mean = abs(mean_gap)
    if abs_mean >= DEFAULT_CONVICTION_FLOOR_BP and dispersion < 50.0:
        comp_confidence = 'high'
    elif abs_mean >= threshold_bp:
        comp_confidence = 'moderate'
    else:
        comp_confidence = 'low'

    return {
        'symbols': sym_results,
        'mean_gap_bp': mean_gap,
        'median_gap_bp': median_gap,
        'gap_dispersion': dispersion,
        'composite_direction': comp_direction,
        'composite_confidence': comp_confidence,
    }


def gap_signals(
    symbols: tuple[str, ...] | list[str] = DEFAULT_SYMBOLS,
    venue: str = 'all',
    now: datetime | None = None,
    get=None,
    prev_closes: dict[str, float] | None = None,
    threshold_bp: float = DEFAULT_THRESHOLD_BP,
    bars=None,
    pre_open: bool = False,
) -> dict:
    """High-level overnight tokenized gap discovery signal generator.

    Provides a clean structured payload for the morning desk brief and pre-market preview. Each gap is against the
    close of ``ref_session_date`` (``reference_close``; ``bars`` overrides its loader); a symbol whose close cannot be
    established has no gap and is listed in ``reference_skipped`` with its reason. While the NYSE session is open
    (``is_overnight`` false) ``execution_candidates`` is empty and ``candidates_withheld`` says why.

    ``pre_open`` (#2353, the open session at 10:00 ET): every mark is the close of the minute before this morning's
    09:30 bell (``pre_open_minute``), read from each venue's candles, so the gap is the overnight one even though the
    session is open; ``signal_at`` says when. A reading older than ``PRE_OPEN_MAX_AGE`` gives no candidate.
    """
    now_t = now or datetime.now(timezone.utc)
    minute = pre_open_minute(now_t) if pre_open else None
    t = minute + timedelta(minutes=1) if minute else now_t   # the bell: the moment the signal describes
    day_str, state = session_state(t)
    ref_date = reference_session_date(minute or t)
    overnight = is_overnight(minute or t)
    if pre_open and not timedelta(0) <= now_t - t <= PRE_OPEN_MAX_AGE:
        overnight = False

    tokenized = fetch_tokenized_prices(symbols=symbols, venue=venue, get=get,
                                       reference_utc=session_close_utc(ref_date), at_minute=minute)

    # The reference is the close of ref_date, date-checked (reference_close); supplied closes are the caller's.
    skipped: dict[str, str] = {}
    if prev_closes is not None:
        closes = prev_closes
    else:
        closes = {}
        load = bars or (None if _netguarded() else cached_bars)
        for s in symbols:
            if load is None:
                skipped[s] = 'no_reference: bar loading is off'
                continue
            close, reason = reference_close(s, ref_date, load)
            if close is None:
                skipped[s] = reason or 'no_reference'
            else:
                closes[s] = close

    accuracy_summary = measured_accuracy()
    gap_data = compute_overnight_gaps(tokenized, closes, threshold_bp=threshold_bp, accuracy=accuracy_summary)
    for s in tokenized:   # quoted, with a close, but no venue gap: a perp whose reference-close mark is unreadable
        if s in closes and s not in gap_data['symbols']:
            skipped[s] = 'no_reference_mark: the perp price at the reference close could not be read'

    venue_display = 'Hyperliquid/OKX/Bybit' if venue in ('all', 'auto') else venue.title()
    summary_line = (
        f"Overnight tokenized equities ({venue_display}) indicate {gap_data['composite_direction'].upper()} "
        f"bias [{gap_data['composite_confidence'].upper()} conviction, {_hit_phrase(accuracy_summary)}] "
        f"({gap_data['mean_gap_bp']:+.1f} bp avg, dispersion {gap_data['gap_dispersion']:.1f} bp) "
        f"vs {ref_date.isoformat()} regular close"
    )

    out = {
        'as_of': now_t.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'venue': venue,
        'session_state': state,
        'is_overnight': overnight,
        'ref_session_date': ref_date.isoformat(),
        'composite_direction': gap_data['composite_direction'],
        'composite_confidence': gap_data['composite_confidence'],
        'mean_gap_bp': gap_data['mean_gap_bp'],
        'median_gap_bp': gap_data['median_gap_bp'],
        'gap_dispersion': gap_data['gap_dispersion'],
        'threshold_bp': threshold_bp,
        'accuracy_summary': accuracy_summary,
        'symbols': gap_data['symbols'],
        'reference_skipped': skipped,
        'summary_line': summary_line,
    }
    if prev_closes is None:
        for row in gap_data['symbols'].values():
            row['prev_close_date'] = ref_date.isoformat()
    if minute:
        out['signal_at'] = minute.strftime('%Y-%m-%dT%H:%M:%SZ')
    out['execution_candidates'] = plan_overnight_orders(out) if overnight else []
    if not overnight:
        out['candidates_withheld'] = STALE_PRE_OPEN if pre_open else REGULAR_HOURS
    out['formatted_preview'] = format_morning_preview(out)
    return out


def _hit_phrase(acc: dict) -> str:
    """The measured open-gap sign hit rate in words, or that it is unmeasured."""
    if not acc.get('measured') or acc.get('overall_hit_rate_pct') is None:
        return 'open-gap hit rate unmeasured'
    return f"open-gap sign right {acc['overall_hit_rate_pct']:.1f}% (measured)"


def format_morning_preview(sig: dict) -> str:
    """Format signals as a readable string for morning briefing."""
    syms = sig.get('symbols') or {}
    if not syms:
        return f"Overnight tokenized ({sig.get('venue', 'venue')}): no quotes or closes matched."
    parts = []
    for k in sorted(syms.keys()):
        s = syms[k]
        conf = s.get('confidence', 'low').upper()
        hit = s.get('expected_hit_rate_pct')
        parts.append(f"{k} {s['overnight_gap_bp']:+.1f} bp ({conf}" + (f", {hit:.0f}% hit)" if hit is not None else ")"))
    acc = sig.get('accuracy_summary') or {}
    return (
        f"Overnight Tokenized ({sig.get('venue', '').title()} vs {sig.get('ref_session_date')} close): "
        f"{sig.get('composite_direction', '').upper()} [{sig.get('composite_confidence', 'low').upper()} conviction, {_hit_phrase(acc)}] "
        f"({sig.get('mean_gap_bp', 0.0):+.1f} bp avg, "
        f"dispersion {sig.get('gap_dispersion', 0.0):.1f} bp) | " + ", ".join(parts)
    )


def format_brief_bullet(sig: dict) -> str:
    """Format signals as a concise bullet point for the AI analyst brief."""
    acc = sig.get('accuracy_summary') or {}
    conf = sig.get('composite_confidence', 'low').upper()
    return (
        f"- Overnight Tokenized Gap: {sig.get('composite_direction', 'neutral').upper()} tilt "
        f"[{conf} conviction, {_hit_phrase(acc)}] "
        f"({sig.get('mean_gap_bp', 0.0):+.1f} bp avg across {len(sig.get('symbols', {}))} symbols, "
        f"dispersion {sig.get('gap_dispersion', 0.0):.1f} bp) vs {sig.get('ref_session_date')} close."
    )


def plan_overnight_orders(signals: dict, max_order_usd: float = 5000.0,
                          min_gap_bp: float = DEFAULT_CONVICTION_FLOOR_BP) -> list[dict]:
    """Generate demo/paper orders from significant overnight gap signals.

    Bounds sizing to `max_order_usd` per instrument with client_order_id prefixed with 'tokenized-'. A candidate is a
    market order and nothing else: no stop or take-profit is placed or checked (``protection`` says so, #2400).
    Candidates come largest gap first (the sleeve fills its budget in this order). Only a ``corroborated`` gap is
    one: at least ``MIN_AGREEING_VENUES`` venues within ``MAX_VENUE_SPREAD_BP`` of each other.
    """
    orders = []
    symbols = signals.get('symbols') or {}
    now_str = datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')

    ranked = sorted(symbols.items(), key=lambda kv: -abs(kv[1].get('overnight_gap_bp') or 0.0))
    for sym, data in ranked:
        if not data.get('corroborated'):
            continue
        gap_bp = data.get('overnight_gap_bp', 0.0)
        mark = data.get('tokenized_price') or data.get('tokenized_mark')
        if not mark or mark <= 0:
            continue
        if abs(gap_bp) < min_gap_bp:
            continue

        conviction = data.get('conviction', 'moderate')
        hit_rate = data.get('expected_hit_rate_pct')

        side = 'buy' if gap_bp > 0 else 'sell'
        qty = math.floor(max_order_usd / mark)
        if qty <= 0:
            continue

        orders.append({
            'symbol': sym,
            'ticker': data.get('ticker') or sym,
            'venue': data.get('venue') or 'bybit',
            'side': side,
            'qty': qty,
            'mark_price': mark,
            'gap_bp': gap_bp,
            'conviction': conviction,
            'hit_rate_pct': hit_rate,
            'client_order_id': f'tokenized-{sym.lower()}-{side}-{now_str}',
            'estimated_notional': round(qty * mark, 2),
            'order_type': 'market',
            'protection': NO_STOP,
            'rationale': f"{conviction.upper()} conviction overnight lead ({gap_bp:+.1f} bp"
                         + (f", open-gap sign right {hit_rate:.0f}% at this size)" if hit_rate is not None else ")"),
        })
    return orders

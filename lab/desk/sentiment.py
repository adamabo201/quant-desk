"""The sentiment analyst: how traders are positioned in stocks and in crypto, in words, with the readings behind it.

It replaces reading a bare 0-100 fear & greed number. Each market gets a ``mood`` (Fearful, Cautious, Balanced,
Confident, Complacent (Euphoric in crypto), or Split when its readings point opposite ways), a one-line ``headline`` naming the readings
that drive it, every reading with where it sits in its own past year and what that means, the ``tension`` between
readings that disagree, ``history``: what the market did next the last times the lead reading sat this far out (a
base rate computed from the cached daily histories, never a forecast), ``path``: the mood on each of the last 20
observations and how long it has held (from the readings with a daily history), and ``watch``: what would change the
read.

Readings, all from primary or exchange sources (``SOURCES`` gives each one's tier):

* stocks: the VIX level and its term structure (VIX/VIX3M), the CBOE equity put/call ratio (10-session average),
  credit (HYG vs IEF) and breadth (RSP vs SPY), the last two as the regime read already computes them;
* crypto: BTC and ETH perpetual funding (7-day average, annualised; Binance, OKX where Binance refuses the host),
  bitcoin's 20-day trend from the regime read and, once the chosen positioning feed's key is set
  (``lab.data.paid_feeds.positioning``: CoinGlass, ``COINGLASS_API_KEY``, by default; Coinalyze, ``COINALYZE_API_KEY``,
  with ``CRYPTO_POSITIONING_SOURCE=coinalyze``), BTC's open interest across the major exchanges (7-day change) and the
  longs' share of its liquidations (7 days); each reading names the feed that served it.

The fear & greed indices (CNN's unofficial endpoint, alternative.me) are composites of the same kind of inputs from
aggregators: they are served beside the read as a ``cross_check`` and never count in the mood.

Each reading is oriented so its ``greed`` (0-1) is the share of the past year it was *less* greedy than now: a VIX
lower than on 90% of past-year days is greed 0.9. A reading leans ``greed`` at 0.8 or more, ``fear`` at 0.2 or less.
The mood is the median greed of the current readings; there is no fitted weight and nothing here was tuned on returns.
Context only: no sleeve reads it and it is never an order input.

The slow inputs (put/call and funding histories, the long VIX, SPY and BTC histories for the base rates) are read
through ``lab.data.loaders``'s disk caches by ``history()``, refreshed in a background thread at most every ``HISTORY_TTL``
seconds, so a market read never waits on them; until the first load the readings that need them read ``missing``.
"""
from __future__ import annotations

import math
import os
import statistics
import threading
import time
from datetime import datetime, timezone

from lab.data import readings

YEAR = 252                # sessions in the past-year window (crypto: 365 days)
MIN_POINTS = 60           # fewer points than this and a percentile is not served
GREED, FEAR = 0.8, 0.2    # a reading at or beyond these leans greed / fear
EXTREME = 0.05            # within this of 0 or 1 a reading is 'extreme'
PUTCALL_AVG = 10          # sessions in the put/call average (one day is noisy: index hedging, expiry days)
FUNDING_AVG = 7           # days in the funding average
HISTORY_TTL = 6 * 3600    # seconds between background refreshes of the slow histories
BASE_YEARS = 10           # years of history the base rates look back over
HORIZON = {'stocks': 21, 'crypto': 30}  # forward window of the base rates: about a month of sessions / days
MOODS = ((0.8, 'Complacent'), (0.6, 'Confident'), (0.4, 'Balanced'), (0.2, 'Cautious'), (-1.0, 'Fearful'))

# tier 1: official or exchange-of-record data; tier 2: an exchange's own public market data; tier 3: an aggregator's
# composite or an unofficial endpoint (cross-check only, never counted)
SOURCES = {
    'cboe_vix': {'name': 'CBOE VIX, VIX3M (daily history and delayed quotes)', 'tier': 1},
    'cboe_putcall': {'name': 'CBOE equity put/call volume (daily market statistics)', 'tier': 1},
    'alpaca_bars': {'name': 'Alpaca daily bars (SIP), via the regime read', 'tier': 1},
    'binance_funding': {'name': 'Binance USDT perpetual funding', 'tier': 2},
    'okx_funding': {'name': 'OKX USDT perpetual funding (stands in where Binance refuses the host)', 'tier': 2},
    'cnn_fng': {'name': 'CNN Fear & Greed (unofficial endpoint)', 'tier': 3},
    'altme_fng': {'name': 'alternative.me Crypto Fear & Greed', 'tier': 3},
    'coinglass': {'name': 'CoinGlass aggregated open interest and liquidations (major exchanges)', 'tier': 2},
    'coinalyze': {'name': "Coinalyze open interest and liquidations, summed over the major exchanges' perpetuals (free)",
                  'tier': 2},
    # the Markets boards (lab.desk.markets: curve, drivers, crypto table, movers); free and keyless
    'fred_h15': {'name': 'Federal Reserve H.15 Treasury yields, TIPS and breakevens (FRED, daily)', 'tier': 1},
    'fred_hy_oas': {'name': 'ICE BofA US High Yield OAS (FRED BAMLH0A0HYM2, daily)', 'tier': 1},
    'fred_dollar': {'name': "Federal Reserve broad trade-weighted dollar (FRED DTWEXBGS, daily; DXY proxy)", 'tier': 1},
    'okx_oi': {'name': 'OKX perpetual open interest, daily (rubik contract statistics; one venue)', 'tier': 2},
    'coingecko': {'name': 'CoinGecko coin markets and global market cap (free, keyless)', 'tier': 2},
}

_LOCK = threading.Lock()
_HISTORY: dict = {'value': None, 'at': 0.0, 'busy': False}


# ------------------------------------------------------------------ pure helpers

def rank(xs: list[float], window: int = YEAR) -> float | None:
    """Share of the last ``window`` points at or below the newest one (the newest included), None under MIN_POINTS."""
    w = [x for x in xs[-window:] if x is not None and math.isfinite(x)]
    if len(w) < MIN_POINTS or xs[-1] is None:
        return None
    return sum(x <= w[-1] for x in w) / len(w)


def _flip(pct: float | None) -> float | None:
    return None if pct is None else 1 - pct


def norm_cdf(z: float) -> float:
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def lean(greed: float | None) -> str:
    return 'unknown' if greed is None else 'greed' if greed >= GREED else 'fear' if greed <= FEAR else 'neutral'


def share(g: float) -> str:
    """'88%' for 0.876: a share printed for a reader."""
    return f'{round(g * 100)}%'


def where(greed: float, low_word: str, high_word: str) -> str:
    """Where a reading sits in its past year, in words: 'lower than on 88% of past-year days'."""
    if greed >= 0.995:
        return f'the {low_word[:-2]}est of the past year' if low_word.endswith('er') else f'{low_word} than on any past-year day'
    if greed <= 0.005:
        return f'the {high_word[:-2]}est of the past year' if high_word.endswith('er') else f'{high_word} than on any past-year day'
    if greed >= 0.5:
        return f'{low_word} than on {share(greed)} of past-year days'
    return f'{high_word} than on {share(1 - greed)} of past-year days'


def reading(key: str, market: str, name: str, value, display: str, greed: float | None, why: str, source: str,
            as_of=None, counted: bool = True, prev=None, greed_prev: float | None = None,
            fallback_for: str | None = None, served_from: str = 'cache') -> dict:
    """One reading. ``prev`` is its value one observation earlier and ``greed_prev`` its greed then (both optional):
    they give ``change_1d`` and the stance a day earlier."""
    greed = None if greed is None else float(greed)  # numpy scalars never reach the JSON
    value = float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else value
    change = round(float(value) - float(prev), 4) if isinstance(value, float) and isinstance(prev, (int, float)) else None
    return {'change_1d': change, 'greed_prev': None if greed_prev is None else round(float(greed_prev), 3),'key': key, 'market': market, 'name': name, 'value': value, 'display': display,
            'greed': None if greed is None else round(greed, 3), 'lean': lean(greed),
            'extreme': greed is not None and (greed >= 1 - EXTREME or greed <= EXTREME),
            'why': why, 'source': source, 'tier': SOURCES[source]['tier'], 'as_of': as_of, 'counted': counted,
            'status': 'ok' if greed is not None else 'missing',
            **readings.provenance(readings.SENTIMENT_IDS.get(key, key), source, as_of, market, greed is not None,
                                  fallback_for, served_from)}


def missing(key: str, market: str, name: str, source: str, why: str = 'no data yet', **kw) -> dict:
    return reading(key, market, name, None, '—', None, why, source, **kw)


# ------------------------------------------------------------------ readings

def vix_readings(vix: dict | None) -> list[dict]:
    if not vix or not vix.get('series'):
        return [missing('vix', 'stocks', 'VIX', 'cboe_vix'), missing('vix_term', 'stocks', 'VIX term structure', 'cboe_vix')]
    xs = vix['series']
    pct = rank(xs)
    g = None if pct is None else 1 - pct
    level = xs[-1]
    why = (f'VIX {level:.1f} is {where(g, "lower", "higher")}: '
           + ('protection is cheap, traders expect calm' if g >= GREED else 'traders are paying up for protection' if g <= FEAR
              else 'option prices are near their usual level')) if g is not None else f'VIX {level:.1f}; under a year of history'
    out = [reading('vix', 'stocks', 'VIX', round(level, 2), f'{level:.1f}', g, why, 'cboe_vix', vix.get('as_of'),
                   prev=xs[-2] if len(xs) > 1 else None, greed_prev=_flip(rank(xs[:-1])))]
    ts = vix.get('term_series') or []
    if ts:
        ratio, pct = ts[-1], rank(ts)
        g = None if pct is None else 1 - pct
        if ratio >= 1:  # backwardation is stress whatever the past year looked like
            g = min(g if g is not None else FEAR, FEAR)
            why = (f'VIX/VIX3M {ratio:.2f}: near-term fear is priced above the next three months (backwardation), '
                   'which happens in sell-offs')
        elif g is not None:
            why = (f'VIX/VIX3M {ratio:.2f} is {where(g, "lower", "higher")}: '
                   + ('a steep, calm curve, nobody is hedging the next weeks' if g >= GREED
                      else 'the curve is flattening, near-term hedging is in demand' if g <= FEAR else 'a normal curve'))
        else:
            why = f'VIX/VIX3M {ratio:.2f}'
        out.append(reading('vix_term', 'stocks', 'VIX term structure', round(ratio, 3), f'{ratio:.2f}', g, why, 'cboe_vix',
                           vix.get('as_of'), prev=ts[-2] if len(ts) > 1 else None, greed_prev=_flip(rank(ts[:-1]))))
    else:
        out.append(missing('vix_term', 'stocks', 'VIX term structure', 'cboe_vix'))
    return out


def putcall_reading(series) -> dict:
    """The CBOE equity put/call ratio's ``PUTCALL_AVG``-session average (``series``: a pandas Series of daily ratios)."""
    name = 'Equity put/call (10-day)'
    try:
        s = series.dropna()
        avg = s.rolling(PUTCALL_AVG).mean().dropna()
    except Exception:
        return missing('putcall', 'stocks', name, 'cboe_putcall')
    if len(avg) < MIN_POINTS:
        return missing('putcall', 'stocks', name, 'cboe_putcall')
    xs = [float(x) for x in avg.tolist()]
    pct = rank(xs)
    g = 1 - pct
    why = (f'{xs[-1]:.2f} puts per call is {where(g, "fewer", "more")}: '
           + ('traders are buying calls, reaching for upside' if g >= GREED else 'traders are buying puts, hedging hard'
              if g <= FEAR else 'a normal mix of hedging and upside bets'))
    return reading('putcall', 'stocks', name, round(xs[-1], 3), f'{xs[-1]:.2f}', g, why, 'cboe_putcall',
                   str(avg.index[-1])[:10], prev=xs[-2], greed_prev=_flip(rank(xs[:-1])))


def component_reading(comps: list[dict], key: str, name: str, up: str, down: str) -> dict:
    """A regime component (credit, breadth, crypto) as a reading: its z-score's normal share, so z 1.0 is greed 0.84."""
    c = next((c for c in comps or [] if c.get('key') == key), None)
    market = 'crypto' if key == 'crypto' else 'stocks'
    if not c or c.get('z') is None or c.get('value') is None:
        return missing(key, market, name, 'alpaca_bars')
    g = norm_cdf(float(c['z']))
    side = up if c['value'] > 0 else down
    why = f'{c.get("why", "").split(":")[0]}: {side}'
    return reading(key, market, name, c['value'], f'{c["value"]:+.1f}% 20d', g, why, 'alpaca_bars',
                   ((c.get('metric') or {}).get('observed_session')))


def funding_reading(series, coin: str) -> dict:
    """``coin``'s perpetual funding (``series``: daily sums of funding prints, a pandas Series) as a 7-day average,
    annualised; greed is its rank in the past 365 days."""
    key, name = f'{coin.lower()}_funding', f'{coin} perp funding (7-day)'
    src, fb = readings.funding_source(series)  # the venue that really served it (OKX when Binance refused the host)
    try:
        avg = (series.dropna().rolling(FUNDING_AVG).mean() * 365 * 100).dropna()
    except Exception:
        return missing(key, 'crypto', name, src, fallback_for=fb)
    if len(avg) < MIN_POINTS:
        return missing(key, 'crypto', name, src, fallback_for=fb)
    xs = [float(x) for x in avg.tolist()]
    g = rank(xs, 365)
    rate = xs[-1]
    who = 'longs pay shorts' if rate > 0 else 'shorts pay longs'
    why = (f'{coin} funding {rate:+.1f}% a year ({who}) is {where(g, "higher", "lower")}: '
           + ('leveraged longs are crowded and paying to stay in' if g >= GREED
              else 'leverage has been flushed or traders lean short' if g <= FEAR else 'leverage near its usual level'))
    return reading(key, 'crypto', name, round(rate, 2), f'{rate:+.1f}%/yr', g, why, src,
                   str(avg.index[-1])[:10], prev=xs[-2], greed_prev=rank(xs[:-1], 365), fallback_for=fb)


OI_CHANGE = 7  # days in the open-interest change


def open_interest_reading(rows, coin: str, source: str = 'coinglass') -> dict | None:
    """``coin``'s open interest summed across the major exchanges (``source``, a positioning feed; ``rows``:
    [(date, usd)]) as its 7-day change, ranked in the past year: leverage piling in is greed, leverage leaving is fear.
    None without the feed."""
    if not rows:
        return None
    key, name = f'{coin.lower()}_oi', f'{coin} open interest, all exchanges (7-day)'
    vals = [v for _, v in rows]
    xs = [(b / a - 1) * 100 for a, b in zip(vals, vals[OI_CHANGE:]) if a]
    g = rank(xs, 365) if len(xs) >= MIN_POINTS else None
    if g is None:
        return missing(key, 'crypto', name, source, 'under 60 days of open-interest history')
    usd = vals[-1] / 1e9
    why = (f'{coin} open interest ${usd:.1f}B, {xs[-1]:+.1f}% in 7 days, a rise {where(g, "faster", "slower")}: '
           + ('leverage is piling in' if g >= GREED else 'leverage is leaving the market' if g <= FEAR
              else 'leverage is steady'))
    return reading(key, 'crypto', name, round(xs[-1], 2), f'{xs[-1]:+.1f}% 7d', g, why, source, rows[-1][0],
                   prev=xs[-2] if len(xs) > 1 else None, greed_prev=rank(xs[:-1], 365))


def liquidation_reading(rows, coin: str, source: str = 'coinglass') -> dict | None:
    """``coin``'s liquidations across the major exchanges (``source``; ``rows``: [(date, long_usd, short_usd)]): the
    longs' share of the last 7 days' liquidations, ranked in the past year. Longs forced out is fear (a flush); shorts
    forced out is greed (a squeeze). None without the feed."""
    if not rows:
        return None
    key, name = f'{coin.lower()}_liquidations', f'{coin} liquidations, longs share (7-day)'
    shares, totals = [], []
    for i in range(OI_CHANGE, len(rows) + 1):
        lo = sum(r[1] for r in rows[i - OI_CHANGE:i])
        sh = sum(r[2] for r in rows[i - OI_CHANGE:i])
        if lo + sh > 0:
            shares.append(lo / (lo + sh) * 100)
            totals.append(lo + sh)
    pct = rank(shares, 365) if len(shares) >= MIN_POINTS else None
    if pct is None:
        return missing(key, 'crypto', name, source, 'under 60 days of liquidation history')
    g = 1 - pct
    why = (f'{shares[-1]:.0f}% of ${totals[-1] / 1e6:,.0f}M liquidated in 7 days were longs, '
           f'{where(1 - g, "more", "fewer")}: '
           + ('longs are being forced out, a flush' if g <= FEAR else 'shorts are being squeezed' if g >= GREED
              else 'forced selling is balanced'))
    return reading(key, 'crypto', name, round(shares[-1], 1), f'{shares[-1]:.0f}% longs', g, why, source, rows[-1][0],
                   prev=shares[-2] if len(shares) > 1 else None, greed_prev=_flip(rank(shares[:-1], 365)))


def fng_cross_check(fg: dict | None) -> dict:
    """The aggregators' fear & greed, served as a check on the read, never counted."""
    out = {}
    for side, src in (('stocks', 'cnn_fng'), ('crypto', 'altme_fng')):
        g = (fg or {}).get(side) or {}
        if g.get('value') is not None:
            out[side] = {'value': g.get('value'), 'label': g.get('label'), 'as_of': g.get('as_of'),
                         'source': SOURCES[src]['name'], 'tier': SOURCES[src]['tier'], 'counted': False}
    return out


# ------------------------------------------------------------------ the read

def mood_of(rows: list[dict]) -> tuple[str, float | None]:
    current = [r['greed'] for r in rows if r['counted'] and r['greed'] is not None]
    if len(current) < 2:
        return 'Unknown', None
    m = statistics.median(current)
    leans = {r['lean'] for r in rows if r['counted'] and r['greed'] is not None}
    if 'greed' in leans and 'fear' in leans and FEAR < m < GREED:
        return 'Split', m
    return next(word for cut, word in MOODS if m >= cut), m


def tension(rows: list[dict]) -> list[str]:
    """Readings that point the other way from the rest, one plain line each."""
    greedy = [r for r in rows if r['counted'] and r['lean'] == 'greed']
    fearful = [r for r in rows if r['counted'] and r['lean'] == 'fear']
    if not (greedy and fearful):
        return []
    few, many = (greedy, fearful) if len(greedy) < len(fearful) else (fearful, greedy)
    side = 'greed' if few is greedy else 'fear'
    return [f'{r["name"]} shows {side} while {", ".join(x["name"] for x in many)} '
            f'{"shows" if len(many) == 1 else "show"} the opposite: {r["why"]}' for r in few]


HEADLINES = {
    'Complacent': 'calm and crowded: positioning is one-sided, so a surprise would hit harder',
    'Euphoric': 'euphoric: leverage is crowded on the long side, so a drop would hit harder',
    'Confident': 'confident, not yet stretched',
    'Balanced': 'balanced, no crowded side',
    'Cautious': 'cautious: traders are hedging more than usual',
    'Fearful': 'fearful: hedging and selling are near their extremes for the year',
    'Split': 'split: the readings disagree, so neither side is crowded',
    'Unknown': 'not enough current readings for a read',
}

WATCH = {
    'stocks': {'greed': 'A VIX close above its 3-month (VIX/VIX3M over 1) or a jump in put buying would end the calm.',
               'fear': 'VIX back under VIX3M and put buying fading would say the hedging wave has passed.',
               'neutral': 'A move to either extreme in VIX or the put/call ratio would give the read a side.'},
    'crypto': {'greed': 'Funding falling back toward zero, or a sharp drop that flushes the leveraged longs, resets it.',
               'fear': 'Funding turning back up with price would say buyers are returning.',
               'neutral': 'Funding moving to a past-year extreme would show which side is crowding in.'},
}


PATH_DAYS = 20  # observations in a market's mood path


def _avg(series, n: int) -> list[float] | None:
    """A daily pandas Series' ``n``-observation rolling mean as a list (None when it cannot be read)."""
    try:
        return [float(x) for x in series.dropna().rolling(n).mean().dropna().tolist()]
    except Exception:
        return None


def path(inputs: list[tuple], market: str, days: int = PATH_DAYS) -> dict | None:
    """The mood on each of the last ``days`` observations, oldest first, from the readings with a daily history
    (``inputs``: [(name, values, window, invert, backwardation)], each its own series, newest last): every past day is
    read the way today is (rank in its trailing window, median, ``MOODS``). Credit, breadth and the trend are left out:
    their history is not kept. None with fewer than two such readings."""
    usable = [i for i in inputs if i[1] and len(i[1]) >= MIN_POINTS + days]
    if len(usable) < 2:
        return None
    moods = []
    for k in range(days - 1, -1, -1):
        rows = []
        for _, xs, window, invert, backwardation in usable:
            cut = xs[:len(xs) - k]
            g = rank(cut, window)
            if g is None:
                continue
            g = 1 - g if invert else g
            if backwardation and cut[-1] >= 1:
                g = min(g, FEAR)  # as vix_readings: backwardation is stress
            rows.append({'counted': True, 'greed': g, 'lean': lean(g)})
        word = mood_of(rows)[0]
        moods.append('Euphoric' if market == 'crypto' and word == 'Complacent' else word)
    run = next((n for n in range(1, len(moods)) if moods[-1 - n] != moods[-1]), len(moods))
    unit = 'sessions' if market == 'stocks' else 'days'
    basis = ', '.join(i[0] for i in usable)
    if run == 1:
        text = f'{moods[-1]} today, {moods[-2].lower()} before (on {basis})'
    elif run == len(moods):
        text = f'{moods[-1]} for all of the last {run} {unit} (on {basis})'
    else:
        text = f'{moods[-1]} for {run} {unit}, {moods[-1 - run].lower()} before that (on {basis})'
    return {'moods': moods, 'run': run, 'text': text, 'basis': [i[0] for i in usable]}


def market_read(market: str, rows: list[dict], base: dict | None, trail: dict | None = None) -> dict:
    mood, m = mood_of(rows)
    if market == 'crypto' and mood == 'Complacent':
        mood = 'Euphoric'  # crypto's crowded side is leveraged longs, not cheap protection
    drivers = sorted((r for r in rows if r['counted'] and r['greed'] is not None), key=lambda r: -abs(r['greed'] - 0.5))
    lead = [r for r in drivers if r['lean'] != 'neutral'][:2] or drivers[:1]
    title = 'Stocks' if market == 'stocks' else 'Crypto'
    headline = f"{title} {'are' if market == 'stocks' else 'is'} {HEADLINES[mood]}."
    if lead and mood != 'Unknown':
        headline += ' ' + ' '.join(r['why'].split(':')[0] + '.' for r in lead)
    side = 'greed' if m is not None and m >= 0.6 else 'fear' if m is not None and m <= 0.4 else 'neutral'
    current = [r for r in rows if r['counted'] and r['greed'] is not None]
    if trail and mood != 'Unknown' and trail['moods'][-1] != mood:  # the path's readings alone read another mood today
        trail = {**trail, 'text': f"{trail['text']}; with every reading, today is {mood.lower()}"}
    return {'market': market, 'mood': mood, 'side': side, 'headline': headline, 'readings': rows,
            'drivers': [r['key'] for r in lead], 'tension': tension(rows),
            'history': base, 'watch': WATCH[market][side], 'path': trail,
            'coverage': {'have': len(current), 'need': sum(1 for r in rows if r['counted'])}}


def read(comps: list[dict] | None, vix: dict | None, fg: dict | None, hist: dict | None,
         now: datetime | None = None) -> dict:
    """The sentiment read (``/api/market_read`` ``sentiment``): ``comps`` and ``vix`` are the regime read's components
    and VIX gauge (with ``series`` and ``term_series``), ``fg`` its fear & greed payloads, ``hist`` the slow histories
    (``history()``; None reads those readings missing)."""
    now = now or datetime.now(timezone.utc)
    hist = hist or {}
    stocks = vix_readings(vix) + [
        putcall_reading(hist.get('putcall')),
        component_reading(comps, 'credit', 'Credit (HYG vs IEF)', 'high-yield bonds bid, lenders relaxed',
                          'high-yield bonds lagging, lenders getting careful'),
        component_reading(comps, 'breadth', 'Breadth (RSP vs SPY)', 'the average stock joining in',
                          'a narrow market carried by the largest names')]
    pos = hist.get('positioning_btc') or {}
    src = pos.get('source', 'coinglass')
    crypto = [funding_reading(hist.get('funding_btc'), 'BTC'), funding_reading(hist.get('funding_eth'), 'ETH'),
              component_reading(comps, 'crypto', 'Bitcoin 20-day trend', 'speculative appetite', 'appetite fading')]
    crypto += [r for r in (open_interest_reading(pos.get('open_interest'), 'BTC', src),
                           liquidation_reading(pos.get('liquidations'), 'BTC', src)) if r]  # only with a keyed feed
    base = hist.get('base_rates') or {}
    v = vix or {}
    stocks_path = path([('VIX', v.get('series'), YEAR, True, False), ('VIX/VIX3M', v.get('term_series'), YEAR, True, True),
                        ('put/call', _avg(hist.get('putcall'), PUTCALL_AVG), YEAR, True, False)], 'stocks')
    crypto_path = path([('BTC funding', _avg(hist.get('funding_btc'), FUNDING_AVG), 365, False, False),
                        ('ETH funding', _avg(hist.get('funding_eth'), FUNDING_AVG), 365, False, False)], 'crypto')
    out = {'computed_at': now.isoformat(timespec='seconds'),
           'stocks': market_read('stocks', stocks, base.get('stocks'), stocks_path),
           'crypto': market_read('crypto', crypto, base.get('crypto'), crypto_path),
           'cross_check': fng_cross_check(fg),
           'method': 'each reading ranked in its own past year (greed = share of the year it was less greedy than now); '
                     'mood = median of the current readings; base rates from cached daily history; see lab/desk/sentiment.py',
           'history_loaded_at': hist.get('loaded_at'), 'history_errors': hist.get('errors') or {},
           'descriptive': True, 'order_input': False}
    out['duplicate_ids'] = readings.duplicates(stocks + crypto)
    return out


UNITS = {'vix': 'pts', 'vix_term': 'ratio', 'putcall': 'ratio', 'credit': '% 20d', 'breadth': '% 20d', 'crypto': '% 20d',
         'btc_funding': '%/yr', 'eth_funding': '%/yr', 'btc_oi': '% 7d', 'btc_liquidations': '% longs 7d'}


def clip(text: str, n: int) -> str:
    text = ' '.join(str(text or '').split())
    return text if len(text) <= n else text[:n - 1].rsplit(' ', 1)[0].rstrip(',;:') + '…'


def mood(s: dict | None, account: dict | None = None) -> dict | None:
    """``market_read.mood``, the terminal's compact projection of the read (the redesign's contract): ``headline`` (80
    characters), ``stance`` (risk_on / neutral / risk_off: the median greed of every current reading in both markets at
    0.6 / 0.4), ``drivers`` (up to 5 readings furthest from their year's middle, each with ``direction`` and a 90-character
    ``why``), ``for_us`` (up to 3 held names, largest first, with the mood of their market), ``since`` (per market, how long the
    mood has held: ``path``) and ``sources``. No score."""
    if not isinstance(s, dict):
        return None
    rows = [r for k in ('stocks', 'crypto') for r in (s.get(k) or {}).get('readings') or []
            if r.get('counted') and r.get('greed') is not None]
    if not rows:
        return {'headline': None, 'stance': None, 'change': None, 'since': {}, 'drivers': [], 'for_us': [], 'at': s.get('computed_at'),
                'sources': []}
    side = lambda m: 'risk_on' if m >= 0.6 else 'risk_off' if m <= 0.4 else 'neutral'
    stance = side(statistics.median(r['greed'] for r in rows))
    before = [r['greed_prev'] for r in rows if r.get('greed_prev') is not None]
    change = side(statistics.median(before)) if len(before) >= 2 else None  # the readings that served a prior value
    words = [f"{k} {s[k]['mood'].lower()}" for k in ('stocks', 'crypto') if (s.get(k) or {}).get('mood') not in (None, 'Unknown')]
    words[:1] = [w[0].upper() + w[1:] for w in words[:1]]
    lead = sorted(rows, key=lambda r: -abs(r['greed'] - 0.5))[:5]
    drivers = [{'id': r['key'], 'label': r['name'], 'value': r['value'], 'unit': UNITS.get(r['key']), 'change_1d': r.get('change_1d'),
                'direction': {'greed': 'supports_risk_on', 'fear': 'supports_risk_off'}.get(r['lean'], 'neutral'),
                'why': clip(r['why'].split(': ', 1)[-1], 90), 'source': SOURCES[r['source']]['name'], 'tier': r['tier'],
                'at': r.get('as_of'), 'canonical_id': r['id'], 'source_info': r['source_info'], 'state': r['state'],
                'fallback_for': r['fallback_for'], 'served_from': r['served_from']} for r in lead]
    first = lead[0]
    headline = clip(f"{', '.join(words)}; {first['name']} {first['display']}" if words else first['why'], 80)
    held = []
    for p in (account or {}).get('positions') or []:
        if not isinstance(p, dict) or not p.get('symbol'):
            continue
        try:
            size = abs(float(p.get('market_value') or float(p.get('qty') or 0) * float(p.get('current_price') or 0)))
        except (TypeError, ValueError):
            size = 0.0
        held.append((size, p))
    for_us = []
    for _, p in sorted(held, key=lambda x: -x[0])[:3]:
        market = 'crypto' if p.get('asset_class') == 'crypto' or '/' in p['symbol'] else 'stocks'
        mk = s.get(market) or {}
        if mk.get('mood') in (None, 'Unknown'):
            continue
        side = 'short' if str(p.get('side')).lower() == 'short' else 'long'
        for_us.append({'symbol': p['symbol'], 'text': clip(f"{side.capitalize()} into a {mk['mood'].lower()} {market} market: "
                                                          f"{HEADLINES[mk['mood']].split(':')[-1].strip()}", 120)})
    used = sorted({r['source'] for r in rows})
    since = {k: clip(s[k]['path']['text'].split(' (on ')[0], 60) for k in ('stocks', 'crypto') if (s.get(k) or {}).get('path')}
    return {'headline': headline, 'stance': stance, 'change': change, 'since': since, 'drivers': drivers, 'for_us': for_us,
            'at': s.get('computed_at'), 'sources': [readings.source_ref(k) for k in used]}


def brief(s: dict | None) -> dict | None:
    """The sentiment read compacted for the desk brief and the analyst packet."""
    if not isinstance(s, dict):
        return None
    out = {}
    for k in ('stocks', 'crypto'):
        m = s.get(k) or {}
        out[k] = {'mood': m.get('mood'), 'headline': m.get('headline'), 'tension': m.get('tension'),
                  'history': (m.get('history') or {}).get('text'), 'watch': m.get('watch'),
                  'since': (m.get('path') or {}).get('text'),
                  'readings': [{x: r.get(x) for x in ('name', 'display', 'lean', 'why')}
                               for r in m.get('readings') or [] if r.get('status') == 'ok']}
    return out


# ------------------------------------------------------------------ base rates (pure)

def base_rate(signal, price, horizon: int, greed_now: float | None, invert: bool, years: int = BASE_YEARS,
              window: int = YEAR) -> dict | None:
    """What ``price`` did over the next ``horizon`` points on past days whose ``signal`` ranked in the same fifth of its
    trailing ``window`` as now. ``signal`` and ``price`` are pandas Series on a daily index; ``invert``: a low signal is
    greed (VIX). Returns n, median and 10th/90th percentile returns and the share of rises, beside the same over every
    day, or None without enough history. Windows overlap, so n overstates the independent cases."""
    import pandas as pd
    if greed_now is None or signal is None or price is None:
        return None
    df = pd.concat({'s': signal, 'p': price}, axis=1, join='inner').dropna()
    if len(df) < window + horizon + 100:
        return None
    df = df.iloc[-(years * (365 if window == 365 else YEAR) + window + horizon):]
    pct = df['s'].rolling(window).apply(lambda w: (w <= w[-1]).mean(), raw=True)
    greed = 1 - pct if invert else pct
    fwd = df['p'].shift(-horizon) / df['p'] - 1
    frame = pd.DataFrame({'g': greed, 'f': fwd}).dropna()
    lo = min(math.floor(greed_now * 5), 4) / 5
    same = frame[(frame['g'] >= lo) & (frame['g'] < lo + 0.2 + (1e-9 if lo == 0.8 else 0))]['f']
    if len(same) < 30:
        return None
    q = lambda s, p: round(float(s.quantile(p)) * 100, 1)
    return {'n': int(len(same)), 'horizon': horizon, 'since': str(frame.index[0])[:10], 'bucket': [lo, round(lo + 0.2, 1)],
            'median_pct': q(same, 0.5), 'p10_pct': q(same, 0.1), 'p90_pct': q(same, 0.9),
            'up_share': round(float((same > 0).mean()), 2),
            'all': {'n': int(len(frame)), 'median_pct': q(frame['f'], 0.5), 'p10_pct': q(frame['f'], 0.1),
                    'up_share': round(float((frame['f'] > 0).mean()), 2)}}


def base_text(b: dict | None, asset: str, signal: str, unit: str) -> str | None:
    if not b:
        return None
    a = b['all']
    return (f'Since {b["since"][:4]}, on the {b["n"]} {unit} when {signal} sat in this fifth of its past year, {asset} '
            f'over the next {b["horizon"]} {unit}: median {b["median_pct"]:+.1f}%, worst tenth {b["p10_pct"]:+.1f}% or '
            f'lower, up {share(b["up_share"])} of the time (every {unit[:-1]}: median {a["median_pct"]:+.1f}%, worst tenth '
            f'{a["p10_pct"]:+.1f}%, up {share(a["up_share"])}). Overlapping windows; context, not a forecast.')


# ------------------------------------------------------------------ slow histories (cached, background)

def load_history() -> dict:
    """Read the slow histories through ``lab.data.loaders``'s caches (network on a cold cache) and compute the base rates.
    Each part fails on its own and is named in ``errors``."""
    from lab.data import loaders as data
    out, errors = {'loaded_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}, {}

    def get(name, fn):
        try:
            return fn()
        except Exception as e:
            errors[name] = f'{type(e).__name__}: {str(e)[:120]}'
            return None
    pc = get('putcall', lambda: data.bars('cboe:EQUITYPC')['close'])
    out['putcall'] = pc
    for coin in ('BTC', 'ETH'):
        out[f'funding_{coin.lower()}'] = get(f'funding_{coin.lower()}', lambda c=coin: data.funding(f'{c}/USD'))
    from lab.data import paid_feeds
    pos = paid_feeds.positioning('BTC')  # CoinGlass (paid, the owner 2026-10-14) or Coinalyze (free, #2473): idle without a key
    if pos['status'] != 'no_key':
        out['positioning_btc'] = pos
        if pos.get('error'):
            errors[pos['source']] = pos['error']
    vix = get('vix', lambda: data.bars('cboe:VIX')['close'])
    spy = get('spy', lambda: data.bars('SPY')['close'])
    btc = get('btc', lambda: data.bars('BTC/USD')['close'])
    rates = {}
    if vix is not None and spy is not None:
        g = rank([float(x) for x in vix.tolist()])
        b = get('base_stocks', lambda: base_rate(vix, spy, HORIZON['stocks'], None if g is None else 1 - g, True))
        if b:
            rates['stocks'] = {**b, 'signal': 'VIX', 'reading': 'vix.level', 'asset': 'SPY',
                               'text': base_text(b, 'SPY', 'the VIX', 'sessions')}
    fb = out.get('funding_btc')
    if fb is not None and btc is not None:
        f7 = fb.dropna().rolling(FUNDING_AVG).mean().dropna()
        f7.index = f7.index.normalize() if hasattr(f7.index, 'normalize') else f7.index
        b = get('base_crypto', lambda: base_rate(f7, btc, HORIZON['crypto'], rank([float(x) for x in f7.tolist()], 365),
                                                False, window=365))
        if b:
            rates['crypto'] = {**b, 'signal': 'BTC funding', 'reading': 'funding.btc', 'asset': 'BTC',
                               'text': base_text(b, 'BTC', "BTC's funding", 'days')}
    out['base_rates'] = rates
    out['errors'] = errors
    return out


def loads() -> bool:
    """Whether reads fetch the slow histories: in a deployed image (``DESK_COMMIT_SHA``, lab/core/build_info.py, production
    and staging) or with ``DESK_SENTIMENT_LOAD=1`` (a local terminal). Tests and tools never touch the network through
    a read."""
    from lab.core.build_info import commit
    return bool(commit() or os.environ.get('DESK_SENTIMENT_LOAD') == '1')


def history(load=load_history, ttl: float = HISTORY_TTL, enabled: bool | None = None) -> dict | None:
    """The newest loaded histories (None before the first load ends); starts a background refresh when they are older
    than ``ttl`` and loading is ``enabled`` (default ``loads()``). Never blocks the caller on the network."""
    with _LOCK:
        stale = time.time() - _HISTORY['at'] >= ttl
        if stale and not _HISTORY['busy'] and (loads() if enabled is None else enabled):
            _HISTORY['busy'] = True

            def run():
                try:
                    value = load()
                except Exception as e:
                    value = {**(_HISTORY['value'] or {}), 'errors': {'load': type(e).__name__}}
                with _LOCK:
                    _HISTORY.update(value=value, at=time.time(), busy=False)
            threading.Thread(target=run, name='sentiment-history', daemon=True).start()
        return _HISTORY['value']

"""What Polymarket prices for the same macro releases Kalshi does, so a calendar row or a Fed meeting can show both
venues side by side (free, keyless: Polymarket's gamma API).

Each Kalshi macro series maps to one Polymarket series (``SERIES``): a release's event there is a set of bucket markets
("0.3%", "25k to 50k", "≥4.6%", "No change"). A Polymarket event is matched to a Kalshi event of its series when the two
close within ``MATCH`` of each other (one event per release on both venues). ``odds`` reads an event as:

* ``buckets``: each outcome's probability (the bid/ask mid, else the last price), scaled to sum to one;
* ``outcome`` and ``p``: the most likely bucket and its probability;
* ``central``: the median read off the buckets (interpolated inside the bucket where the probabilities cross one half),
  in the Kalshi event's units (persons for payrolls), so it sits beside Kalshi's ``central_value``;
* for the Fed, ``hold``, ``cut`` and ``hike``;
* ``url``, ``source`` and ``as_of``.

``attach`` adds ``polymarket`` to lab.desk.intel.calendar's rows and estimates, ``attach_fed`` to lab.macro.fed's meetings. Read
only in the served process (tests inject ``get``); each series is cached an hour, a failed read five minutes.
Descriptive only.
"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timedelta, timezone

from lab.desk.sentiment import loads as enabled  # read only in the served process (tests never touch the network)

GAMMA = 'https://gamma-api.polymarket.com'
EVENT_PAGE = 'https://polymarket.com/event/{}'
SERIES = {  # Kalshi series: (Polymarket series slug, Kalshi units per Polymarket unit)
    'KXCPI': ('us-monthly-inflation', 1),
    'KXPAYROLLS': ('jobs-added', 1000),
    'KXU3': ('unemployment', 1),
    'KXGDP': ('gdp-quarterly', 1),
    'KXFEDDECISION': ('fomc', 1),
}
MATCH = timedelta(days=3)
TTL, FAIL_TTL = 3600, 300
SOURCE = 'Polymarket (mids, scaled to sum to one)'
_CACHE: dict = {}
_LOCK = threading.Lock()
_NUM = r'-?\d+(?:\.\d+)?'


def _stamp(v) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(v).replace('Z', '+00:00'))
    except ValueError:
        return None
    return t if t.tzinfo else None


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def bounds(label: str) -> tuple[str, float | None, float | None] | None:
    """A bucket label as (kind, low, high): 'point' ('0.3%'), 'range' ('25k to 50k', '0.5–1.0%'), 'at_most' ('≤3.8%'),
    'below' ('<-25k', '<0.5%'), 'at_least' ('≥4.6%', '100k+') or 'above' ('>3%'). None when it is not a number."""
    s = (label or '').replace('%', '').replace('k', '').replace(',', '').replace('−', '-').strip()
    if m := re.fullmatch(rf'(≤|<=)\s*({_NUM})', s):
        return 'at_most', None, float(m[2])
    if m := re.fullmatch(rf'<\s*({_NUM})', s):
        return 'below', None, float(m[1])
    if m := re.fullmatch(rf'(?:≥|>=)\s*({_NUM})|({_NUM})\s*\+', s):
        return 'at_least', float(m[1] or m[2]), None
    if m := re.fullmatch(rf'>\s*({_NUM})', s):
        return 'above', float(m[1]), None
    if m := re.fullmatch(rf'({_NUM})\s*(?:to|–|—)\s*({_NUM})', s):
        return 'range', float(m[1]), float(m[2])
    if m := re.fullmatch(_NUM, s):
        return 'point', float(m[0]), float(m[0])
    return None


def median(buckets: list[tuple[str, float]]) -> float | None:
    """The median of [(label, probability)] buckets. A point bucket ('0.3%') covers half a step either side (the step
    is the gap between point buckets), and so do '≤' / '≥' ends next to them; the median is interpolated inside the
    bucket where the cumulative probability crosses one half, or is that bucket's bound when it is open."""
    parsed = [(bounds(label), p) for label, p in buckets]
    if not parsed or any(b is None for b, _ in parsed):
        return None
    points = sorted({b[1] for b, _ in parsed if b[0] == 'point'})
    half = min((b - a for a, b in zip(points, points[1:])), default=0) / 2
    spans = []
    for (kind, lo, hi), p in parsed:
        if kind == 'point':
            lo, hi = lo - half, hi + half
        elif kind == 'at_most':
            hi += half
        elif kind == 'at_least':
            lo -= half
        spans.append((lo, hi, p))
    spans.sort(key=lambda x: (x[0] is not None, x[0] if x[0] is not None else x[1]))
    total = sum(p for *_, p in spans)
    if total <= 0:
        return None
    cum = 0.0
    for lo, hi, p in spans:
        if cum + p / total >= 0.5:
            if lo is None or hi is None:
                return round(hi if lo is None else lo, 3)
            return round(lo + (0.5 - cum) / (p / total) * (hi - lo), 3)
        cum += p / total
    return None


def price(m: dict) -> float | None:
    """A market's probability: its bid/ask mid, else its last price (None for a closed or unpriced market)."""
    if m.get('closed'):
        return None
    bid, ask = m.get('bestBid'), m.get('bestAsk')
    if ask:
        return round((float(bid or 0) + float(ask)) / 2, 4)
    try:
        return float(json.loads(m.get('outcomePrices') or '[]')[0])
    except (ValueError, IndexError, TypeError):
        return None


def _side(label: str) -> str | None:
    s = (label or '').lower()
    return 'hold' if 'no change' in s else 'cut' if 'decrease' in s or 'cut' in s else 'hike' if 'increase' in s or 'hike' in s else None


def odds(event: dict, scale: float, as_of: str, fed: bool = False) -> dict | None:
    """One Polymarket event read as ``buckets``, its most likely ``outcome`` and ``p``, ``central`` (Kalshi units) and,
    for the Fed, ``hold`` / ``cut`` / ``hike``."""
    priced = [(m.get('groupItemTitle'), price(m)) for m in event.get('markets') or []]
    priced = [(label, p) for label, p in priced if label and p is not None]
    total = sum(p for _, p in priced)
    if not total:
        return None
    buckets = [{'outcome': label, 'p': round(p / total, 3)} for label, p in priced]
    top = max(buckets, key=lambda b: b['p'])
    out = {'event': event.get('slug'), 'title': event.get('title'), 'url': EVENT_PAGE.format(event.get('slug')),
           'close_at': event.get('endDate'), 'outcome': top['outcome'], 'p': top['p'], 'central': None,
           'buckets': buckets, 'source': SOURCE, 'as_of': as_of}
    if fed:
        sides = [(_side(label), p / total) for label, p in priced]
        out.update({s: round(sum(p for side, p in sides if side == s), 3) for s in ('hold', 'cut', 'hike')})
    else:
        central = median([(label, p) for label, p in priced])
        out['central'] = None if central is None else round(central * scale, 3)
    return out


def _gamma_get(url):
    from lab.scanners.engine import _get
    return _get(url)


def _series(slug: str, parse, get=None) -> list[dict]:
    """The open events of Polymarket series ``slug``, each read by ``parse`` (dropped when it returns None); cached an
    hour unless ``get`` is given, a failed read ([]) five minutes."""
    cached, get = get is None, get or _gamma_get
    if cached:
        with _LOCK:
            hit = _CACHE.get(slug)
            if hit and time.time() - hit[0] < TTL:
                return hit[1]
    try:
        value, age = [o for o in (parse(e) for e in get(f'{GAMMA}/events?series_slug={slug}&closed=false&limit=20') or []) if o], 0
    except Exception:  # Polymarket unreachable: no odds, tried again in five minutes
        value, age = [], TTL - FAIL_TTL
    if cached:
        with _LOCK:
            _CACHE[slug] = (time.time() - age, value)
    return value


def events(series: str, now: datetime, get=None) -> list[dict]:
    """The open Polymarket events of Kalshi ``series`` read with ``odds`` (cached unless ``get``; [] when unmapped or the
    read failed)."""
    if series not in SERIES:
        return []
    slug, scale = SERIES[series]
    return _series(slug, lambda e: odds(e, scale, _iso(now), fed=series == 'KXFEDDECISION'), get)


RECESSION_SERIES = 'us-recession-by'


def recession(now: datetime, get=None) -> list[dict]:
    """Polymarket's "US recession by end of <year>?" markets, nearest first: {question, p (the mid), close_at, volume,
    url, source, as_of}. Each settles on two consecutive quarters of negative real GDP or an NBER call (the market's
    rules), so it is a market price, not the Chauvet-Piger probability beside it."""
    def parse(e):
        m = next(iter(e.get('markets') or []), None)
        p = price(m) if m else None
        if p is None:
            return None
        return {'question': e.get('title'), 'p': round(p, 3), 'close_at': e.get('endDate'),
                'volume': round(float(m.get('volume') or 0)), 'url': EVENT_PAGE.format(e.get('slug')),
                'source': 'Polymarket (mid)', 'as_of': _iso(now)}
    return sorted(_series(RECESSION_SERIES, parse, get), key=lambda o: o['close_at'] or '')


def match(series: str, close_at, now: datetime, get=None) -> dict | None:
    """The Polymarket event of ``series`` that closes within ``MATCH`` of a Kalshi event's ``close_at``, nearest first."""
    close = _stamp(close_at)
    if close is None:
        return None
    near = [(abs(c - close), o) for o in events(series, now, get) if (c := _stamp(o['close_at']))]
    near = [x for x in near if x[0] <= MATCH]
    return min(near, key=lambda x: x[0])[1] if near else None


def attach(rows: list[dict], now: datetime, get=None) -> list[dict]:
    """lab.desk.intel.calendar's rows with ``polymarket`` on each estimate and on the row (its first estimate's)."""
    for r in rows:
        for e in r.get('estimates') or []:
            e['polymarket'] = match(e.get('series'), e.get('close_at'), now, get) if e.get('series') else None
        first = (r.get('estimates') or [None])[0]
        r['polymarket'] = (first or {}).get('polymarket')
    return rows


def attach_fed(meetings: list[dict], now: datetime, get=None) -> list[dict]:
    """lab.macro.fed's meetings (``implied_path``) with ``polymarket`` (hold / cut / hike, url, as_of) on each."""
    for m in meetings:
        m['polymarket'] = match('KXFEDDECISION', m.get('close_at'), now, get)
    return meetings

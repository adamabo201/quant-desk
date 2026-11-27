"""What was released this week, against what the market expected: every official release of the past ``DAYS`` days from
the committed release table (``lab.calendars.events.release_schedule``), with the actual figure Kalshi settled on and Kalshi's
central estimate before it, so "what changed today" reads as a surprise score instead of a bare number.

* ``actual``: the figure the release's Kalshi event settled on (``expiration_value``: the agency's published, rounded
  figure, e.g. CPI m/m 0.6, payrolls 29,000), in the event's units (thousands for payrolls and claims);
* ``consensus``: the market's median, read off its "above X" ladder where the probability crosses one half. The best
  source is the last hourly read of the open ladder before the release (``remember``, called with each calendar build,
  stored under ``LAB_LIVE_DIR``): ``consensus_source`` 'Kalshi central before the release'. Without one (a release
  before the store existed, a restart) it is read from the settled markets' last trades: 'Kalshi last trades at close',
  smoothed so the ladder never rises with the strike;
* ``surprise``: actual less consensus, in ``surprise_unit`` (percentage points or thousands).

A release with no Kalshi event (FOMC minutes) or no strike ladder (the Fed decision) is listed with null numbers.
``recent()`` serves the rows, newest first, cached for an hour (not when a Kalshi read failed); ``/api/releases`` serves it. Descriptive only.
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from lab.core import fsio
from lab.paths import DATA_LIVE
from lab.desk.sentiment import loads as enabled  # read only in the served process (tests never touch the network)

DAYS = 7
MATCH = timedelta(days=3)       # a Kalshi event settles on the release of its series nearest its close, within this
KEEP = timedelta(days=60)       # stored pre-release reads older than this are dropped
THOUSANDS = ('KXPAYROLLS', 'KXJOBLESSCLAIMS')
FILE = 'release_consensus.json'
FIELDS = ('at', 'label', 'release_key', 'period', 'source', 'source_url', 'actual', 'actual_text', 'consensus',
          'consensus_text', 'consensus_source', 'surprise', 'surprise_unit', 'event', 'as_of')
TTL = 3600
_CACHE: dict = {}
_LOCK = threading.Lock()


def _stamp(v) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(v).replace('Z', '+00:00'))
    except ValueError:
        return None
    return t if t.tzinfo else None


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def number(text) -> float | None:
    """A settled figure as a float: '0.6', '4.2%', '29,000' (None when it is not a number)."""
    try:
        return float(str(text).replace(',', '').replace('%', '').strip())
    except (TypeError, ValueError):
        return None


def median(ladder: list[tuple[float, float]]) -> float | None:
    """The strike where P(above strike) crosses one half, interpolated between the two strikes around it. ``ladder`` is
    [(strike, probability above)]; out-of-order probabilities (a stale trade on one strike) are pooled first, so the
    curve never rises with the strike. None when the ladder never crosses one half."""
    pts = sorted((s, p) for s, p in ladder if s is not None and p is not None)
    blocks: list[list[float]] = []  # pooled runs: [sum of p, count]
    for _, p in pts:
        blocks.append([p, 1])
        while len(blocks) > 1 and blocks[-2][0] / blocks[-2][1] < blocks[-1][0] / blocks[-1][1]:
            total, n = blocks.pop()
            blocks[-1][0] += total
            blocks[-1][1] += n
    probs = [total / n for total, n in blocks for _ in range(n)]
    strikes = [s for s, _ in pts]
    for i in range(len(strikes) - 1):
        p1, p2 = probs[i], probs[i + 1]
        if p1 >= 0.5 >= p2 and p1 > p2:
            return round(strikes[i] + (p1 - 0.5) / (p1 - p2) * (strikes[i + 1] - strikes[i]), 3)
    return None


def ladder(markets: list[dict], price) -> list[tuple[float, float]]:
    """[(strike, probability)] from an event's "above X" markets ('greater', or 'greater_or_equal' for claims), each
    priced by ``price(market)``."""
    return [(float(m['floor_strike']), price(m)) for m in markets
            if m.get('strike_type') in ('greater', 'greater_or_equal') and m.get('floor_strike') is not None
            and price(m) is not None]


def mid(m: dict) -> float | None:
    """A live market's mid (bid and ask in dollars), else None for an empty book."""
    bid, ask = float(m.get('yes_bid_dollars') or 0), float(m.get('yes_ask_dollars') or 0)
    return round((bid + ask) / 2, 4) if ask > 0 else None


def _last(m: dict) -> float | None:
    p = m.get('last_price_dollars')
    return float(p) if p not in (None, '') else None


def _scale(series: str, v: float | None) -> float | None:
    return None if v is None else round(v / 1000, 1) if series in THOUSANDS else v


def store_path(live_dir=None) -> Path:
    return Path(live_dir or os.environ.get('LAB_LIVE_DIR', DATA_LIVE)) / FILE


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def remember(rows: list[dict], now: datetime, live_dir=None) -> None:
    """Keep, for each event still open in ``rows`` (lab.desk.intel.calendar's rows), its latest central estimate with the
    time it was read; the read just before the release is what ``recent`` serves as the consensus. Best effort: a
    failed write keeps the old store."""
    path = store_path(live_dir)
    store = _load(path)
    for r in rows:
        for e in r.get('estimates') or []:
            if e.get('event') and e.get('central_value') is not None:
                store[e['event']] = {'series': e.get('series'), 'central_value': e['central_value'],
                                     'central': e.get('central'), 'as_of': _iso(now)}
    cut = _iso(now - KEEP)
    store = {k: v for k, v in store.items() if isinstance(v, dict) and (v.get('as_of') or '') >= cut}
    try:
        fsio.write_json_atomic(path, store, fsync=False, sort_keys=True)
    except OSError:
        pass


def _event(series: str, at: datetime, get) -> tuple[dict, list[dict]] | None:
    """The settled event of ``series`` whose markets closed within ``MATCH`` of the release at ``at``: the newest such
    (events come newest first, and one series' releases are at least a week apart)."""
    from lab.scanners.engine import KALSHI
    for ev in get(f'{KALSHI}/events?series_ticker={series}&status=settled&limit=3').get('events', []):
        markets = get(f"{KALSHI}/markets?event_ticker={ev['event_ticker']}&limit=100").get('markets', [])
        close = min((c for c in (_stamp(m.get('close_time')) for m in markets) if c), default=None)
        if close and abs(close - at) <= MATCH:
            return ev, markets
    return None


def row(release: dict, found: tuple[dict, list[dict]] | None, stored: dict) -> dict:
    """One release with its actual, consensus and surprise (``FIELDS``)."""
    series = (release.get('kalshi_series') or [None])[0]
    out = {'at': release['at'], 'label': release['label'], 'release_key': release['key'],
           'period': release.get('reference'), 'source': release['agency'], 'source_url': release['source_url'],
           'actual': None, 'actual_text': None, 'consensus': None, 'consensus_text': None, 'consensus_source': None,
           'surprise': None, 'surprise_unit': None, 'event': None, 'as_of': None}
    if not found:
        return out
    ev, markets = found
    settled = next((m.get('expiration_value') for m in markets if m.get('expiration_value')), None)
    actual = _scale(series, number(settled))
    snap = stored.get(ev['event_ticker']) or {}
    if snap.get('central_value') is not None:
        consensus, text, source, as_of = snap['central_value'], snap.get('central'), 'Kalshi central before the release', snap.get('as_of')
    else:
        consensus = median(ladder(markets, _last))
        closes = [m.get('close_time') for m in markets if m.get('close_time')]
        text, source, as_of = None, 'Kalshi last trades at close' if consensus is not None else None, min(closes, default=None)
    consensus = _scale(series, consensus)
    unit = 'k' if series in THOUSANDS else 'pp'
    out.update(actual=actual, actual_text=settled, consensus=consensus,
               consensus_text=text or (f"{consensus:,.1f}{'k' if unit == 'k' else ''}" if consensus is not None else None),
               consensus_source=source, event=ev['event_ticker'], as_of=as_of,
               surprise=round(actual - consensus, 3) if actual is not None and consensus is not None else None,
               surprise_unit=unit if actual is not None and consensus is not None else None)
    return out


def recent(now: datetime | None = None, get=None, releases: list[dict] | None = None, live_dir=None) -> list[dict]:
    """GET /api/releases: the past ``DAYS`` days' official releases, newest first (cached for an hour unless ``get``)."""
    now = now or datetime.now(timezone.utc)
    cached = get is None
    if cached:
        with _LOCK:
            hit = _CACHE.get('rows')
            if hit and time.time() - hit[0] < TTL:
                return hit[1]
        from lab.scanners.engine import _get

        def get(url):
            time.sleep(0.2)  # stay well inside Kalshi's public rate limit
            return _get(url)
    if releases is None:
        from lab.calendars.events import release_schedule
        try:
            releases = release_schedule()
        except Exception:
            releases = []
    start, stop = _iso(now - timedelta(days=DAYS)), _iso(now)
    stored, out, failed = _load(store_path(live_dir)), [], False
    for r in sorted((r for r in releases if start <= r['at'] <= stop), key=lambda r: r['at'], reverse=True):
        series = (r.get('kalshi_series') or [None])[0]
        try:
            found = _event(series, _stamp(r['at']), get) if series else None
        except Exception:  # Kalshi unreachable or rate-limited: the row keeps null numbers and the read is not cached
            found, failed = None, True
        out.append(row(r, found, stored))
    if cached and not failed:
        with _LOCK:
            _CACHE['rows'] = (time.time(), out)
    return out


if __name__ == '__main__':
    print(json.dumps(recent(), indent=1))

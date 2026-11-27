"""The whole open Kalshi market, screened into a shortlist the forecaster picks new events from (owner, 2026-11-14).

Free and deterministic: Kalshi's public ``GET /events?status=open&with_nested_markets=true`` (no key, the shared
rate limit of ``lab.predmarkets.kalshi``, ``KALSHI_RPS`` 6/s), paged to the end: on 2026-11-14 21,686 open events
with 205,165 markets in 17 categories, 109 pages in about 60 s. Each page is slimmed as it arrives (the rule text is
most of the 490 MB), and nothing is cached: one scan per forecaster run that seeds new events, at most the three
weekday slots.

Screen, per event: its most traded market that is open, two-sided, with a spread of at most ``MAX_SPREAD``, a mid
inside ``MID_RANGE`` (room for a band), at least ``MIN_VOLUME_24H`` contracts traded in the last 24 h and a close
between ``MIN_HOURS`` and ``MAX_DAYS`` ahead; never a player prop (a ``Name: 250+`` line, ``PROP``). Shortlist: the
passing events ranked by 24 h volume, taken round-robin across categories with at most ``PER_CATEGORY`` per category
and ``PER_SERIES`` per series, up to ``SHORTLIST`` rows, skipping events the desk already forecasts.

A failed page is an error (``scan`` raises), never an empty market; a scan cut at ``MAX_PAGES`` says so
(``complete`` false). Every count carries the scan's ``as_of``.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Callable

SOURCE = 'https://api.elections.kalshi.com/trade-api/v2/events?status=open&with_nested_markets=true'
PAGE = 200                 # the endpoint's largest page
MAX_PAGES = 150            # about 30,000 events; a longer market is reported as cut, not silently truncated
MAX_SPREAD = 0.04          # ops.jobs.forecaster.MAX_SPREAD: the new-event guard re-checks the live book
MID_RANGE = (0.05, 0.95)
MIN_VOLUME_24H = 500.0     # contracts
MIN_HOURS, MAX_DAYS = 36, 70
SHORTLIST, PER_CATEGORY, PER_SERIES = 40, 6, 2
PROP = re.compile(r':\s*\d+(\.\d+)?\+\s*$')   # "Patrick Mahomes: 250+": a player prop


def _num(x) -> float | None:
    try:
        return None if x in (None, '') else float(x)
    except (TypeError, ValueError):
        return None


def _when(x) -> datetime | None:
    try:
        return datetime.fromisoformat(str(x).replace('Z', '+00:00')) if x else None
    except ValueError:
        return None


def _slim(e: dict) -> dict:
    keep = ('ticker', 'status', 'yes_bid_dollars', 'yes_ask_dollars', 'volume_24h_fp', 'close_time', 'yes_sub_title')
    return {'event': e.get('event_ticker'), 'series': e.get('series_ticker'), 'category': e.get('category') or 'Other',
            'title': e.get('title') or '', 'markets': [{k: m.get(k) for k in keep} for m in e.get('markets') or []]}


def fetch(get: Callable[[str, dict], dict] | None = None, max_pages: int = MAX_PAGES) -> dict:
    """``{events: [slim event], pages, complete}``: every open event, paged to the end or to ``max_pages``."""
    if get is None:
        from lab.predmarkets import kalshi
        get = kalshi.get
    events, cursor, pages = [], None, 0
    while pages < max_pages:
        q = {'status': 'open', 'with_nested_markets': 'true', 'limit': PAGE}
        if cursor:
            q['cursor'] = cursor
        d = get('/events', q)
        pages += 1
        batch = d.get('events') or []
        events += [_slim(e) for e in batch]
        cursor = d.get('cursor')
        if not cursor or not batch:
            return {'events': events, 'pages': pages, 'complete': True}
    return {'events': events, 'pages': pages, 'complete': False}


def candidate(event: dict, now: datetime) -> dict | None:
    """The event's most traded market that passes the screen, as a shortlist row, or None."""
    best = None
    for m in event['markets']:
        bid, ask, vol = _num(m.get('yes_bid_dollars')), _num(m.get('yes_ask_dollars')), _num(m.get('volume_24h_fp')) or 0.0
        close = _when(m.get('close_time'))
        if m.get('status') not in ('open', 'active') or not bid or not ask or ask >= 1 or close is None:
            continue
        mid, spread = (bid + ask) / 2, ask - bid
        if spread > MAX_SPREAD + 1e-9 or not MID_RANGE[0] <= mid <= MID_RANGE[1] or vol < MIN_VOLUME_24H \
                or not now + timedelta(hours=MIN_HOURS) <= close <= now + timedelta(days=MAX_DAYS) \
                or PROP.search(str(m.get('yes_sub_title') or '')):
            continue
        if best is None or vol > best['volume_24h']:
            best = {'market': m['ticker'], 'event': event['event'], 'series': event['series'],
                    'category': event['category'], 'title': event['title'][:90],
                    'outcome': str(m.get('yes_sub_title') or '')[:50], 'mid': round(mid, 3), 'spread': round(spread, 3),
                    'close': close.date().isoformat(), 'volume_24h': round(vol)}
    return best


def shortlist(rows: list[dict], exclude_events=(), n: int = SHORTLIST) -> list[dict]:
    """Round-robin across categories (largest 24 h volume first in each), capped per category and per series."""
    skip = set(exclude_events)
    by_cat: dict[str, list[dict]] = defaultdict(list)
    for r in sorted(rows, key=lambda r: (-r['volume_24h'], r['market'])):
        if r['event'] not in skip:
            by_cat[r['category']].append(r)
    order = sorted(by_cat, key=lambda c: (-by_cat[c][0]['volume_24h'], c))
    out, per_series, taken = [], Counter(), Counter()
    while len(out) < n:
        moved = False
        for c in order:
            while by_cat[c] and taken[c] < PER_CATEGORY:
                r = by_cat[c].pop(0)
                if per_series[r['series']] < PER_SERIES:
                    out.append(r)
                    per_series[r['series']] += 1
                    taken[c] += 1
                    moved = True
                    break
            if len(out) >= n:
                break
        if not moved:
            break
    return out


def scan(now: datetime | None = None, get=None, exclude_events=(), max_pages: int = MAX_PAGES) -> dict:
    """The scan's summary and shortlist; raises when Kalshi cannot be read (the caller shows the error)."""
    now = now or datetime.now(timezone.utc)
    raw = fetch(get, max_pages)
    rows = [r for r in (candidate(e, now) for e in raw['events']) if r]
    cats = Counter(e['category'] for e in raw['events'])
    passed = Counter(r['category'] for r in rows)
    picked = shortlist(rows, exclude_events)
    return {'as_of': now.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z'),
            'source': SOURCE, 'pages': raw['pages'], 'complete': raw['complete'],
            'events': len(raw['events']), 'markets': sum(len(e['markets']) for e in raw['events']),
            'passed': len(rows), 'shortlisted': len(picked),
            'screen': (f'spread <= {MAX_SPREAD * 100:.0f}c, mid {MID_RANGE[0]}-{MID_RANGE[1]}, 24h volume >= '
                       f'{MIN_VOLUME_24H:.0f}, closes {MIN_HOURS}h-{MAX_DAYS}d, no player props'),
            'categories': {c: {'events': cats[c], 'passed': passed[c], 'shortlisted': sum(r['category'] == c for r in picked)}
                           for c in sorted(cats, key=lambda c: (-cats[c], c))},
            'shortlist': picked}


def summary_line(u: dict) -> str:
    """One line for the forecaster's report: what was scanned, what passed, what was offered, and when."""
    if u.get('error') or u.get('off'):
        return f"Universe: no scan this run ({u.get('error') or u.get('off')})."
    cut = '' if u.get('complete') else f" (cut at {u['pages']} pages: more events than the scan reads)"
    return (f"Universe {u['as_of']}: {u['events']:,} open Kalshi events in {len(u['categories'])} categories{cut}; "
            f"{u['passed']:,} passed the screen; {u['shortlisted']} shortlisted over "
            f"{sum(1 for c in u['categories'].values() if c['shortlisted'])} categories.")

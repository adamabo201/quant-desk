"""World market sessions and when the bot should be most attentive.

Liquidity and volatility cluster in a few windows: the New York open (first 30 minutes of
US equities), and the London–New York overlap, when both centres trade and FX and crypto
volume peak. Tokyo sets the Asian session. Times follow each city's local clock, so
daylight-saving changes are handled; exchange holidays are not (the equity trader uses
Alpaca's calendar for that).

The scanner cadence follows this: fast markets (Kalshi hourly crypto contracts and the
Kalshi book's exits) are checked every minute during peak windows and every five minutes
otherwise. Every signal is tagged with the session it was found in, so the scorecards can
show where an edge actually lives.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

CENTRES = (('Tokyo', 'Asia/Tokyo', time(9, 0), time(15, 0)),
           ('London', 'Europe/London', time(8, 0), time(16, 30)),
           ('New York', 'America/New_York', time(9, 30), time(16, 0)))
NY_OPEN_MINUTES = 30
PEAK_INTERVAL, NORMAL_INTERVAL = 60, 300  # seconds between fast scans


def _window(name: str, tz: str, start: time, end: time, now: datetime) -> dict:
    local = now.astimezone(ZoneInfo(tz))
    opens = datetime.combine(local.date(), start, ZoneInfo(tz))
    closes = datetime.combine(local.date(), end, ZoneInfo(tz))
    weekday = local.weekday() < 5
    is_open = weekday and opens <= local < closes
    nxt = opens if local < opens and weekday else None
    day = local.date()
    while nxt is None:  # next weekday opening
        day += timedelta(days=1)
        if day.weekday() < 5:
            nxt = datetime.combine(day, start, ZoneInfo(tz))
    return {'name': name, 'open': is_open, 'opens_at': (opens if is_open else nxt).astimezone(timezone.utc).isoformat(),
            'closes_at': closes.astimezone(timezone.utc).isoformat() if is_open else None}


def status(now: datetime | None = None) -> dict:
    """Which centres are open, whether we are in a peak window, and when the next one starts."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    centres = [_window(*c, now) for c in CENTRES]
    by = {c['name']: c for c in centres}
    ny, london = by['New York'], by['London']
    ny_open = ny['open'] and now < datetime.fromisoformat(ny['opens_at']) + timedelta(minutes=NY_OPEN_MINUTES)
    overlap = ny['open'] and london['open']
    label = ('ny_open' if ny_open else 'london_ny_overlap' if overlap else 'new_york' if ny['open'] else 'london' if london['open']
             else 'tokyo' if by['Tokyo']['open'] else 'off_hours')
    peak = ny_open or overlap
    return {'at': now.isoformat(timespec='seconds'), 'label': label, 'peak': peak, 'centres': centres,
            'scan_interval': PEAK_INTERVAL if peak else NORMAL_INTERVAL, 'next_peak': None if peak else _next_peak(now)}


def _next_peak(now: datetime) -> str | None:
    """Start of the next London–New York overlap: the later of the two opens on the next weekday both trade.

    Built from each city's local clock like `_window`, so it is exact to the minute, follows daylight saving and
    does not drift as `now` advances. `status` asks only outside a peak; inside an overlap this is the next one."""
    now = now.astimezone(timezone.utc)
    centres = [c for c in CENTRES if c[0] in ('London', 'New York')]
    for offset in range(8):  # a week covers any weekend
        day = now.date() + timedelta(days=offset)
        if day.weekday() >= 5:
            continue
        spans = [(datetime.combine(day, start, ZoneInfo(tz)), datetime.combine(day, end, ZoneInfo(tz)))
                 for _, tz, start, end in centres]
        opens, closes = max(s for s, _ in spans), min(e for _, e in spans)
        if now <= opens < closes:
            return opens.astimezone(timezone.utc).isoformat()
    return None


def label(now: datetime | None = None) -> str:
    return status(now)['label']


def scan_interval(now: datetime | None = None) -> int:
    return status(now)['scan_interval']

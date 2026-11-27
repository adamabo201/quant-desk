"""Fed speak and the FOMC clock (free, official, tier 1), so a Fed forecast or a rates read cites who spoke, when and on
what, and knows whether the Committee is in its blackout:

* ``speakers``: the Board's own calendar (federalreserve.gov/json/calendar.json, the feed behind its events page): every
  speech, discussion and testimony by the Chair, Vice Chairs and Governors in the last ``RECENT_DAYS`` and the next
  ``AHEAD_DAYS``, with the time (ET on the calendar, served in UTC), the topic and where. Regional Fed presidents (New
  York's Williams, for one) are not on it: their banks publish their own;
* ``fomc``: the next scheduled statement (``lab/calendars/release_calendar.json``, copied from the Fed's calendar), the meeting's
  days and its blackout (from the second Saturday before the meeting until midnight ET the day after it; no policy
  remarks in between);
* ``implied``: what Kalshi's Fed decision markets (``KXFEDDECISION``, one event per meeting) price for the next
  meeting: {meeting, event, close_at, hold, cut, hike, outcomes, source, as_of}, the probabilities from each outcome's
  mid, scaled to sum to one, and ``polymarket``: the same meeting on Polymarket (``lab.predmarkets.polymacro``: hold, cut, hike,
  url, as_of; null when unmatched); ``implied_path`` is the same for every open meeting, nearest first.

``read()`` serves them (a failed calendar read reads ``status: 'error'``; the FOMC clock needs no network); ``/api/fed``
serves it and ``python -m lab.macro.fed`` prints it. Descriptive only: no order input. ``_LOCK`` guards the cache dict only
and is never held across a read: on 2026-10-23 the warm-cache return called ``path`` while holding it, ``path`` took it
again, and every ``/api/fed`` and brief after the first within three hours hung for good (502 at the hosting edge).
"""
from __future__ import annotations

import html
import json
import re
import threading
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from lab.data.loaders import UA
from lab.paths import RELEASE_CALENDAR
from lab.desk.sentiment import loads as enabled  # read only in the served process (tests never touch the network)

CALENDAR = 'https://www.federalreserve.gov/json/calendar.json'
CALENDAR_PAGE = 'https://www.federalreserve.gov/newsevents/calendar.htm'
RELEASES = RELEASE_CALENDAR
ET = ZoneInfo('America/New_York')
KINDS = ('Speeches', 'Testimony')
POLICY_WORDS = ('outlook', 'monetary', 'economy', 'economic', 'inflation', 'policy', 'labor', 'rates')
RECENT_DAYS, AHEAD_DAYS = 7, 14
TIMEOUT = 30
TTL, FAIL_TTL = 3 * 3600, 900
_CACHE: dict = {}
_LOCK = threading.Lock()


def _get(url: str) -> str:
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=TIMEOUT) as r:  # the Fed refuses urllib's own
        return r.read().decode('utf-8-sig')


def _when(month: str, days: str, clock: str) -> datetime | None:
    """A calendar row's start in UTC: ``month`` 'YYYY-MM', ``days`` '15' (or '14-15': the first), ``clock`` '11:30 p.m.'
    in ET (a row without a clock time starts at midnight ET)."""
    day = re.match(r'\s*(\d{1,2})', days or '')
    try:
        y, m = map(int, (month or '').split('-'))
        d = date(y, m, int(day.group(1)))
    except (AttributeError, ValueError):
        return None
    hm = re.match(r'\s*(\d{1,2}):(\d{2})\s*([ap])\.?m', (clock or '').lower())
    h, mi = (int(hm.group(1)) % 12 + (12 if hm.group(3) == 'p' else 0), int(hm.group(2))) if hm else (0, 0)
    return datetime(d.year, d.month, d.day, h, mi, tzinfo=ET).astimezone(timezone.utc)


def speakers(events: list[dict], now: datetime) -> dict:
    """The Board's speeches and testimony from ``RECENT_DAYS`` ago to ``AHEAD_DAYS`` ahead, recent first then upcoming."""
    recent, upcoming = [], []
    for e in events or []:
        if e.get('type') not in KINDS:
            continue
        at = _when(e.get('month'), e.get('days'), e.get('time'))
        if at is None or not now - timedelta(days=RECENT_DAYS) <= at <= now + timedelta(days=AHEAD_DAYS):
            continue
        kind, _, who = (e.get('title') or '').partition(' - ')
        topic, who = html.unescape(e.get('description') or '').strip(), html.unescape(who or '').strip()
        row = {'at': at.isoformat(timespec='minutes'), 'who': who or kind.strip(),
               'kind': kind.strip() if who else e['type'], 'topic': topic,
               'where': html.unescape(e.get('location') or '').removeprefix('At ').strip(),
               # the Chair on any topic, testimony, or a topic that names the economy or policy
               'policy': (any(w in topic.lower() for w in POLICY_WORDS) or e['type'] == 'Testimony'
                          or who.startswith(('Chair ', 'Chairman ', 'Chairwoman '))),
               **({'live': e['live']} if e.get('live') else {})}
        (recent if at <= now else upcoming).append(row)
    return {'recent': sorted(recent, key=lambda r: r['at'], reverse=True), 'upcoming': sorted(upcoming, key=lambda r: r['at'])}


def fomc(now: datetime, releases: Path = RELEASES) -> dict | None:
    """The next scheduled FOMC statement, its meeting's days and blackout, and whether ``now`` is inside it."""
    table = json.loads(releases.read_text())
    row = next((r for r in table.get('releases') or [] if r.get('key') == 'fomc_decision'), None)
    today = now.astimezone(ET).date()
    for d in (row or {}).get('dates') or []:
        day = date.fromisoformat(d['date'])
        if day + timedelta(days=1) < today:  # the blackout runs through the day after the statement
            continue
        nums = [int(n) for n in re.findall(r'\d+', d.get('reference') or '')]
        first = day - timedelta(days=max(0, nums[-1] - nums[0])) if len(nums) >= 2 and nums[0] < nums[-1] else day - timedelta(days=1)
        sat = first - timedelta(days=(first.weekday() - 5) % 7 or 7)  # the Saturday before the meeting
        start, end = sat - timedelta(days=7), day + timedelta(days=1)
        hh, mm = map(int, (row.get('time') or '14:00').split(':'))
        return {'statement_at': datetime(day.year, day.month, day.day, hh, mm, tzinfo=ET).astimezone(timezone.utc)
                .isoformat(timespec='minutes'), 'meeting': d.get('reference'), 'meeting_starts': first.isoformat(),
                'blackout_from': start.isoformat(), 'blackout_through': end.isoformat(),
                'in_blackout': start <= today <= end, 'days_to_statement': (day - today).days,
                'source_url': row.get('source_url')}
    return None


DECISION_SERIES = 'KXFEDDECISION'
SIDE = {'H0': 'hold', 'C25': 'cut', 'C26': 'cut', 'H25': 'hike', 'H26': 'hike'}  # market ticker suffix -> side


def meeting_odds(event: dict, markets: list[dict], as_of: str) -> dict | None:
    """One meeting's hold, cut and hike odds from its decision markets' mids (each market's ticker ends in its
    outcome: H0 hold, C25 / C26 cut 25bp / more, H25 / H26 hike 25bp / more), scaled to sum to one."""
    from lab.macro.releases import mid
    outcomes = []
    for m in markets:
        side, p = SIDE.get(str(m.get('ticker') or '').rsplit('-', 1)[-1]), mid(m)
        if side and p is not None:
            outcomes.append({'outcome': m.get('yes_sub_title') or m.get('subtitle'), 'side': side, 'p': p,
                             'bid': float(m.get('yes_bid_dollars') or 0), 'ask': float(m.get('yes_ask_dollars') or 0)})
    total = sum(o['p'] for o in outcomes)
    if not total:
        return None
    side = {s: round(sum(o['p'] for o in outcomes if o['side'] == s) / total, 3) for s in ('hold', 'cut', 'hike')}
    closes = sorted(m['close_time'] for m in markets if m.get('close_time'))
    return {'meeting': event.get('title'), 'event': event.get('event_ticker'), 'close_at': closes[0] if closes else None,
            **side, 'outcomes': outcomes, 'source': f'Kalshi {DECISION_SERIES} (mids, scaled to sum to one)',
            'as_of': as_of}


def implied(get, now: datetime) -> list[dict]:
    """Every open Fed decision event's odds (``meeting_odds``), nearest meeting first."""
    from lab.scanners.engine import KALSHI
    as_of = now.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    out = []
    for ev in get(f'{KALSHI}/events?series_ticker={DECISION_SERIES}&status=open&limit=6').get('events', []):
        odds = meeting_odds(ev, get(f"{KALSHI}/markets?event_ticker={ev['event_ticker']}&limit=100").get('markets', []), as_of)
        if odds:
            out.append(odds)
    return sorted(out, key=lambda o: o['close_at'] or '')


def _kalshi_get(url):
    from lab.scanners.engine import _get as kget
    time.sleep(0.2)  # stay well inside Kalshi's public rate limit
    return kget(url)


IMPLIED_TTL, IMPLIED_FAIL_TTL = 3600, 300


def read(fetch=None, now: datetime | None = None, kalshi=None, polymarket=None) -> dict:
    """GET /api/fed: the Board's speakers around now, the FOMC clock and the market-implied path (cached unless ``fetch``
    is given; ``kalshi`` and ``polymarket`` inject the venue readers, else the path is read only in the served process,
    each meeting with Polymarket's odds beside Kalshi's as ``polymarket``)."""
    cached, fetch = fetch is None, fetch or (lambda url: _get(url))
    now = now or datetime.now(timezone.utc)

    def path():
        get = kalshi or (_kalshi_get if cached and enabled() else None)
        if get is None:
            return None
        if kalshi is None:
            with _LOCK:
                hit = _CACHE.get('implied')
                if hit and time.time() - hit[0] < IMPLIED_TTL:
                    return hit[1]
        try:
            value, age = implied(get, now), 0
            from lab.predmarkets import polymacro
            if polymarket or kalshi is None:
                polymacro.attach_fed(value, now, polymarket)
            else:  # a test's Kalshi reader alone: no Polymarket read
                value = [{**m, 'polymarket': None} for m in value]
        except Exception:  # Kalshi unreachable or rate-limited: no path, tried again in five minutes
            value, age = None, IMPLIED_TTL - IMPLIED_FAIL_TTL
        if kalshi is None:
            with _LOCK:
                _CACHE['implied'] = (time.time() - age, value)
        return value

    def with_path(out):
        p = path()
        return {**out, 'implied': (p or [None])[0], 'implied_path': p or []}

    def load():
        out = {'at': now.isoformat(timespec='seconds'), 'fomc': fomc(now)}
        try:
            out['speakers'] = {'status': 'ok', **speakers(json.loads(fetch(CALENDAR)).get('events') or [], now),
                               'source': 'Federal Reserve Board calendar', 'tier': 1, 'url': CALENDAR_PAGE,
                               'note': 'Board members only: regional Fed presidents publish their own calendars.'}
        except Exception as e:
            out['speakers'] = {'status': 'error', 'error': type(e).__name__, 'url': CALENDAR_PAGE}
        return out
    if not cached:
        return with_path(load())
    with _LOCK:
        hit = _CACHE.get('fed')
    if hit and time.time() - hit[0] < TTL:  # outside the lock: ``path`` takes it again, and ``_LOCK`` is not reentrant
        return with_path({**hit[1], 'fomc': fomc(now)})  # the clock moves; the calendar read is what is cached
    value = load()
    with _LOCK:
        _CACHE['fed'] = (time.time() - (0 if value['speakers']['status'] == 'ok' else TTL - FAIL_TTL), value)
    return with_path(value)


def brief_text(r: dict | None) -> list[str]:
    """The FOMC clock and the policy remarks around now, in words, for the brief's calendar."""
    r, out = r or {}, []
    f = r.get('fomc')
    if f:
        out.append(f"FOMC {f['meeting']}: statement {f['statement_at'][:10]} 14:00 ET, "
                   + ('in the blackout now (no policy remarks)' if f['in_blackout'] else f"blackout from {f['blackout_from']}"))
    pct = lambda p: '<1%' if 0 < p < 0.01 else f'{p:.0%}'  # noqa: E731
    for m in (r.get('implied_path') or [])[:2]:
        poly = m.get('polymarket')
        out.append(f"Kalshi prices the {m['meeting'].removeprefix('Fed decision in ').rstrip('?')} meeting: hold "
                   f"{pct(m['hold'])}, cut {pct(m['cut'])}, hike {pct(m['hike'])}"
                   + (f"; Polymarket hold {pct(poly['hold'])}, cut {pct(poly['cut'])}, hike {pct(poly['hike'])}" if poly else '')
                   + f" (as of {m['as_of'][:16].replace('T', ' ')} UTC)")
    sp = r.get('speakers') or {}
    for row in [x for x in sp.get('upcoming') or [] if x['policy']][:3]:
        out.append(f"{row['who']}: {row['kind'].lower()} on {row['topic']} at {row['at'][:16].replace('T', ' ')} UTC")
    return out


if __name__ == '__main__':
    print(json.dumps(read(), indent=1, ensure_ascii=False))

"""The macro and prediction-market events of the next ``DAYS`` days, each with its UTC time, its Kalshi series, the
forecaster run that first sees the print, and a deterministic resolution rule (ADR 0026, the forecaster's playbook).

Sources: the committed release table (``lab/calendars/release_calendar.json``, the one ``lab.calendars.events`` reads: dates and
New York times copied from each agency, never derived) for CPI, PPI, the jobs report (payrolls and unemployment),
claims, PCE, GDP and the FOMC; plus Kalshi's monthly AAA gas markets (``KXAAAGASM``), which settle on AAA's national
average for the month's last day and so need no agency table. ``upcoming`` is pure given ``now`` and the table; the
forecaster job (``ops/jobs/forecaster.py``) can turn an event with no active forecast into a trigger. Nothing here
writes a forecast: forecasts are data the routine maintains (AGENTS.md).

Times: a release's New York time becomes UTC with the tz database, so a print at 08:30 ET is 12:30 UTC on daylight
time and 13:30 UTC on standard time (from 2026-11-01). ``first_run`` is ``lab.predmarkets.forecast_feed.next_run`` after the print.
"""
from __future__ import annotations

import calendar
import json
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from lab.predmarkets import forecast_feed
from lab.paths import RELEASE_CALENDAR

TABLE = RELEASE_CALENDAR
NY = ZoneInfo('America/New_York')
DAYS = 60
# How each release resolves, in words the forecaster can check against the source; the Kalshi market's own rules
# govern settlement, these say which number to read.
RULES = {
    'cpi': 'BLS CPI-U, the first published headline month-over-month change, seasonally adjusted (Kalshi KXCPI)',
    'ppi': 'BLS PPI final demand, the first published month-over-month change, seasonally adjusted',
    'empsit': 'BLS Employment Situation: the first published change in total nonfarm payrolls (KXPAYROLLS) and the '
              'headline U-3 unemployment rate (KXU3); later revisions do not resettle',
    'claims': 'DOL initial jobless claims, seasonally adjusted, as first published for the week (KXJOBLESSCLAIMS)',
    'pce': 'BEA core PCE price index, the first published month-over-month change (KXPCECORE)',
    'gdp': 'BEA real GDP, the published quarter-over-quarter annualised rate of that estimate (KXGDP)',
    'fomc_decision': 'the FOMC statement\'s target range for the federal funds rate (KXFEDDECISION): hike, hold or cut, '
                     'and by how much, at the statement time',
    'fomc_minutes': 'the minutes of the previous FOMC meeting, published at the listed time (no Kalshi market)',
    'gas': 'AAA national average price of regular gasoline for the month\'s last day, as AAA publishes it (KXAAAGASM)',
}


def _load(path: Path = TABLE) -> dict:
    return json.loads(Path(path).read_text())


def _utc(day: date, hhmm: str) -> datetime:
    h, m = (int(x) for x in hhmm.split(':'))
    return datetime.combine(day, time(h, m), NY).astimezone(timezone.utc)


def _month_ends(start: date, end: date) -> list[date]:
    out, y, m = [], start.year, start.month
    while True:
        last = date(y, m, calendar.monthrange(y, m)[1])
        if last > end:
            return out
        if last >= start:
            out.append(last)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def upcoming(now: datetime, days: int = DAYS, table: dict | None = None) -> dict:
    """Every listed release from ``now`` through ``now + days``, oldest first, plus the gas month-ends. Each event:
    ``key``, ``label``, ``reference`` (the period it reports), ``at_et`` and ``at_utc``, ``kalshi_series``,
    ``importance``, ``rule``, ``source``, ``first_run`` (the forecaster run after it). ``uncovered``: the dates past the
    table's ``covered_through`` inside the horizon, for which no agency release is listed (refresh the table)."""
    table = table or _load()
    start, end = now.astimezone(NY).date(), (now + timedelta(days=days)).astimezone(NY).date()
    events = []
    for r in table.get('releases') or []:
        for d in r.get('dates') or []:
            day = date.fromisoformat(d['date'])
            hhmm = d.get('time') or r.get('time')
            if not (start <= day <= end) or not hhmm:
                continue
            at = _utc(day, hhmm)
            if at < now:
                continue
            events.append({'key': r['key'], 'label': r.get('label'), 'reference': d.get('reference'),
                           'at_et': f'{day.isoformat()} {hhmm} ET', 'at_utc': at.isoformat().replace('+00:00', 'Z'),
                           'kalshi_series': list(r.get('kalshi_series') or []), 'importance': r.get('importance'),
                           'rule': RULES.get(r['key'], 'the agency\'s first published value'), 'source': r.get('source_url'),
                           'first_run': forecast_feed.next_run(at).isoformat().replace('+00:00', 'Z')})
    for day in _month_ends(start, end):
        at = datetime.combine(day, time(23, 59), NY).astimezone(timezone.utc)  # AAA's day closes at its midnight
        if at < now:
            continue
        events.append({'key': 'gas', 'label': 'AAA gas', 'reference': day.strftime('%B %Y'),
                       'at_et': f'{day.isoformat()} end of day ET', 'at_utc': at.isoformat().replace('+00:00', 'Z'),
                       'kalshi_series': ['KXAAAGASM'], 'importance': 2, 'rule': RULES['gas'],
                       'source': 'https://gasprices.aaa.com/', 'first_run': forecast_feed.next_run(at).isoformat().replace('+00:00', 'Z')})
    events.sort(key=lambda e: (e['at_utc'], e['key']))
    covered = date.fromisoformat(table.get('covered_through') or '1970-01-01')
    return {'from': start.isoformat(), 'through': end.isoformat(), 'events': events,
            'covered_through': covered.isoformat(),
            'uncovered': None if end <= covered else [max(start, covered + timedelta(days=1)).isoformat(), end.isoformat()]}


def uncovered_events(schedule: dict, forecasts: list[dict], within_days: int = 21, now: datetime | None = None) -> list[dict]:
    """Events with a Kalshi series inside ``within_days`` that no active forecast's market belongs to: what the
    forecaster should add next. A forecast covers an event when its market ticker starts with one of the event's
    series (``KXCPI-26NOV-T0.3`` covers ``KXCPI``); the month-of-reference match is the routine's judgement."""
    now = now or datetime.now(timezone.utc)
    horizon = now + timedelta(days=within_days)
    live = [str(f.get('market') or '') for f in forecasts or [] if f.get('status', 'active') == 'active']
    out = []
    for e in schedule.get('events') or []:
        at = datetime.fromisoformat(e['at_utc'].replace('Z', '+00:00'))
        if not e['kalshi_series'] or at > horizon:
            continue
        if not any(m.startswith(s + '-') for s in e['kalshi_series'] for m in live):
            out.append(e)
    return out


def main(argv=None) -> None:
    import argparse
    ap = argparse.ArgumentParser(prog='python -m lab.calendars.schedule')
    ap.add_argument('--days', type=int, default=DAYS)
    args = ap.parse_args(argv)
    print(json.dumps(upcoming(datetime.now(timezone.utc), args.days), indent=1))


if __name__ == '__main__':
    main()

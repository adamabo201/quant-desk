"""When a cloud routine's next scheduled run is, so the rows that judge a routine by what it posts go stale by its
schedule rather than a flat window (docs/routines/README.md lists the schedules).

The desk analyst and the forecaster run at fixed UTC minutes past fixed hours on weekdays only since 2026-10-23, so
a flat "stale N hours after the newest post" rule either alerts every night and weekend or misses a whole missed
run. ``next_run`` gives the first scheduled run strictly after a time; ``stale_deadline`` adds a grace for the run
to start and post. The rows: ``terminal/service.py`` ``routine_sources``; the forecast feed's own rule:
``lab.predmarkets.forecast_feed.stale_deadline``."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

WEEKDAYS = (0, 1, 2, 3, 4)
GRACE = timedelta(hours=1, minutes=30)  # a run this late past its slot is a missed run


def next_run(after: datetime, hours, minute: int, weekdays=WEEKDAYS) -> datetime:
    """The first scheduled run strictly after ``after`` (UTC): minute ``minute`` of each hour in ``hours`` (a tuple,
    or a callable of the date giving that day's tuple) on each weekday in ``weekdays`` (Monday is 0). A Friday
    evening's next run is Monday's."""
    t = after.astimezone(timezone.utc)
    for days in range(8):
        day = (t + timedelta(days=days)).date()
        if day.weekday() not in weekdays:
            continue
        for hour in (hours(day) if callable(hours) else hours):
            slot = datetime(day.year, day.month, day.day, hour, minute, tzinfo=timezone.utc)
            if slot > t:
                return slot
    raise ValueError('no scheduled run within a week')


def stale_deadline(posted_at: datetime, hours, minute: int, grace: timedelta = GRACE, weekdays=WEEKDAYS) -> datetime:
    """When a post made at ``posted_at`` turns stale: ``grace`` after the next scheduled run."""
    return next_run(posted_at, hours, minute, weekdays) + grace

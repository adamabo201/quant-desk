"""When the routine jobs run (docs/routines/*.md), as UTC weekday slots, and the scheduler's one entry point.

``terminal/scheduler.py`` calls ``run_due`` every minute (job ``routines``). A slot is due from its minute for
``WINDOW``; it runs once, because a ``job_runs`` row at or after the slot marks it taken, across restarts too.
The forecaster follows US daylight time: ``45 6,12,18`` while the US is on EDT, ``45 7,13,19`` on EST (from the
first Sunday of November, 2026-11-01, to the second Sunday of March), so its middle run stays 15 minutes after the
08:30 ET releases. ``LAB_ROUTINE_JOBS=0`` turns every routine job off; ``LAB_ROUTINE_APPLY=0`` keeps them as dry runs
(checks and ``job_runs`` only: no forecasts post, brief, anomaly row or #1220 edit).
"""
from __future__ import annotations

import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from ops.jobs import common

WINDOW = timedelta(minutes=30)
FIXED = {'desk_analyst': ((7, 30), (14, 30), (20, 30)),
         'desk_brief': ((7, 30), (14, 30), (20, 30)),     # the brief and market read (ops/jobs/desk_brief.py)
         'desk_ideas': ((14, 45),),                       # AI ideas: shadow record, and the paper sleeve with AI_IDEAS_TRADE=1 (ops/jobs/desk_ideas.py)
         'coordination': ((7, 17), (11, 17), (17, 17), (21, 17)),
         # ops/jobs/ratings_fallback.py: with RATINGS_BATCH=1 each slot collects the open Message Batch and submits
         # the next (#3163); otherwise one stale name a slot when the owner PC missed it (#2478)
         'ratings_fallback': ((5, 40), (9, 40), (13, 40), (17, 40))}


def _nth_sunday(year: int, month: int, n: int) -> date:
    d = date(year, month, 1)
    d += timedelta(days=(6 - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def us_dst(d: date) -> bool:
    """US daylight time on day ``d``: from the second Sunday of March to the first Sunday of November."""
    return _nth_sunday(d.year, 3, 2) <= d < _nth_sunday(d.year, 11, 1)


def slots(job: str, d: date) -> tuple[tuple[int, int], ...]:
    if job == 'forecaster':
        return tuple((h, 45) for h in ((6, 12, 18) if us_dst(d) else (7, 13, 19)))
    return FIXED[job]


JOBS = ('forecaster', 'desk_analyst', 'desk_brief', 'desk_ideas', 'coordination', 'ratings_fallback')


def due_slot(job: str, now: datetime) -> datetime | None:
    """The slot of ``job`` that ``now`` falls in (weekdays only), or None."""
    now = now.astimezone(timezone.utc)
    if now.weekday() >= 5:
        return None
    for h, m in slots(job, now.date()):
        at = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if at <= now < at + WINDOW:
            return at
    return None


def next_slot(job: str, now: datetime) -> datetime | None:
    """The first weekday slot of ``job`` strictly after ``now`` (UTC), or None when ``job`` has no slots."""
    now = now.astimezone(timezone.utc)
    for ahead in range(8):
        d = now.date() + timedelta(days=ahead)
        if d.weekday() >= 5:
            continue
        for h, m in sorted(slots(job, d)):
            at = datetime(d.year, d.month, d.day, h, m, tzinfo=timezone.utc)
            if at > now:
                return at
    return None


def run_due(now: datetime | None = None, db: Path | None = None, runners: dict | None = None) -> dict:
    """Run each job whose slot is due and not yet taken: ``{job: status}`` for the jobs that ran."""
    if os.environ.get('LAB_ROUTINE_JOBS') == '0':
        return {'off': True}
    now = now or datetime.now(timezone.utc)
    if runners is None:
        from ops.jobs import coordination, desk_analyst, desk_brief, desk_ideas, forecaster, ratings_fallback
        runners = {'forecaster': forecaster.run, 'desk_analyst': desk_analyst.run, 'desk_brief': desk_brief.run, 'desk_ideas': desk_ideas.run,
                   'coordination': coordination.run, 'ratings_fallback': ratings_fallback.run}
    out = {}
    for job in JOBS:
        at = due_slot(job, now)
        if at is None:
            continue
        con = common.connect(db)
        try:
            taken = common.ran_since(con, job, at)
        finally:
            con.close()
        if not taken:
            try:
                out[job] = runners[job](now=now, db=db, apply=os.environ.get('LAB_ROUTINE_APPLY') != '0').status
            except Exception as e:  # logged as the slot's run, so a job that crashes is not retried every minute
                out[job] = common.log_event(job, 'crash', e, db, now).status
    return out

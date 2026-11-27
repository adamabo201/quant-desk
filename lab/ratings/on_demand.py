"""On-demand ratings (#2941 step D): "Rate this now" on the stock lookup, display only.

The owner may ask for a rating of one stock outside the ratings book (``universe.csv`` and ``lab.ratings.crypto``),
at most ``per_day()`` a UTC day (``RATINGS_ON_DEMAND_PER_DAY``, 5 by default, 0 turns it off). The call is the
production rater's (``ops.jobs.ratings_fallback.rate_now``: the same prompt, fact sheet and ``rater.finish`` check),
logged in ``job_runs`` as job ``JOB`` so the desk-wide breaker (``LAB_DAILY_LLM_BUDGET_USD``) sees its cost.

Never traded: a rating made here is kept in its own table, ``on_demand_ratings``, which nothing but this module reads.
``lab.ratings.store`` (``ratings``), and through it ``refresh_ratings_sleeve``, the scorecard, ``GET /api/ratings`` and
the batch rater's due list, never see it. The table is created here (no migration), so a revert leaves only an
unread table behind.
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone

JOB = 'ratings_on_demand'
DEFAULT_PER_DAY = 5
CALLED = ('llm', 'llm_error')  # a job_runs row that reached the model: what the daily cap counts
LABEL = 'On-demand rating: display only, outside the ratings book; the sleeve never trades it.'
SOURCE = 'desk.sqlite on_demand_ratings (lab.ratings.on_demand), rated by ops.jobs.ratings_fallback.rate_now'
TABLE = """CREATE TABLE IF NOT EXISTS on_demand_ratings (
    id          INTEGER PRIMARY KEY,
    symbol      TEXT NOT NULL,
    at          TEXT NOT NULL,
    model       TEXT NOT NULL,
    run_id      TEXT,
    doc         TEXT NOT NULL CHECK (json_valid(doc))
) STRICT"""


def per_day(env: dict | None = None) -> int:
    """The daily cap: ``RATINGS_ON_DEMAND_PER_DAY`` (default 5; 0 turns it off, a negative value counts as 0)."""
    env = os.environ if env is None else env
    try:
        return max(0, int(env.get('RATINGS_ON_DEMAND_PER_DAY', DEFAULT_PER_DAY)))
    except ValueError:
        return DEFAULT_PER_DAY


def _has(con: sqlite3.Connection, table: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone() is not None


def calls_today(con: sqlite3.Connection, day: str) -> int:
    """Calls made today (UTC ``day``): ``job_runs`` rows of ``JOB`` that reached the model, answered or failed."""
    if not _has(con, 'job_runs'):
        return 0
    marks = ','.join('?' * len(CALLED))
    return int(con.execute(f'SELECT COUNT(*) FROM job_runs WHERE job = ? AND day = ? AND status IN ({marks})',
                           (JOB, day, *CALLED)).fetchone()[0])


def allowance(con: sqlite3.Connection, now: datetime | None = None, env: dict | None = None) -> dict:
    """``{cap, used, left, day}`` of today's on-demand calls."""
    now = now or datetime.now(timezone.utc)
    day = now.astimezone(timezone.utc).date().isoformat()
    cap, used = per_day(env), calls_today(con, day)
    return {'cap': cap, 'used': used, 'left': max(0, cap - used), 'day': day}


def add(con: sqlite3.Connection, rating: dict, run_id: str | None) -> None:
    """Keep one checked rating (``rater.finish``'s document) made on demand."""
    with con:
        con.execute(TABLE)
        con.execute('INSERT INTO on_demand_ratings (symbol, at, model, run_id, doc) VALUES (?,?,?,?,?)',
                    (rating['symbol'], rating['at'], rating['model'], run_id, json.dumps(rating, sort_keys=True)))


def newest(con: sqlite3.Connection, symbol: str) -> dict | None:
    """The newest on-demand rating of ``symbol`` (its whole checked document), or None."""
    if not _has(con, 'on_demand_ratings'):  # a read never creates the table: no on-demand rating made yet
        return None
    row = con.execute('SELECT doc FROM on_demand_ratings WHERE symbol = ? ORDER BY at DESC, id DESC LIMIT 1',
                      (symbol,)).fetchone()
    return json.loads(row[0]) if row else None

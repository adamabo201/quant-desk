"""The repo's NYSE calendar (#259): full-day closures and 13:00 ET early closes, 2025 through 2027.

Sources, retrieved 2026-09-27:
- NYSE, "Holidays & Trading Hours": https://www.nyse.com/markets/hours-calendars (the 2026-2028 table and its
  early-close footnotes: 13:00 ET on 2026-11-27, 2026-12-24 and 2027-11-26);
- ICE, "NYSE Group Announces 2025, 2026 and 2027 Holiday and Early Closings Calendar":
  https://ir.theice.com/press/news-details/2024/NYSE-Group-Announces-2025-2026-and-2027-Holiday-and-Early-Closings-Calendar/default.aspx
  (2025 and a cross-check of 2026-2027; 2025 early closes 2025-07-03, 2025-11-28 and 2025-12-24);
- ICE, "The New York Stock Exchange Will Close Markets on January 9 ...":
  https://ir.theice.com/press/news-details/2024/The-New-York-Stock-Exchange-Will-Close-Markets-on-January-9-to-Honor-the-Passing-of-Former-President-Jimmy-Carter-on-National-Day-of-Mourning/default.aspx
  (the unscheduled 2025-01-09 closure).

2027 observances, as NYSE lists them: Juneteenth (Sat Jun 19) on Fri Jun 18, Independence Day (Sun Jul 4) on Mon Jul 5,
Christmas (Sat Dec 25) on Fri Dec 24. 2027's only early close is the day after Thanksgiving; neither Jul 2 nor Dec 23
closes early.

Every year from ``FIRST_YEAR`` through ``covered_through()`` is listed in full. A date outside them has no known
closures or early closes: callers degrade conservatively (``lab.desk.regime``) or report unavailable (``lab.analyst.vetoes``).
Before ``covered_through()`` lapses, add the next year from the same NYSE page and bump ``LAST_YEAR``;
``covered_through`` is served on ``/healthz`` (``calendar``) so a lapse is visible.
"""
from __future__ import annotations

from datetime import date, datetime

FIRST_YEAR = 2025
LAST_YEAR = 2027
HOLIDAYS = frozenset({  # NYSE full-day closures
    '2025-01-01', '2025-01-09', '2025-01-20', '2025-02-17', '2025-04-18', '2025-05-26', '2025-06-19', '2025-07-04',
    '2025-09-01', '2025-11-27', '2025-12-25',
    '2026-01-01', '2026-01-19', '2026-02-16', '2026-04-03', '2026-05-25', '2026-06-19', '2026-07-03', '2026-09-07',
    '2026-11-26', '2026-12-25',
    '2027-01-01', '2027-01-18', '2027-02-15', '2027-03-26', '2027-05-31', '2027-06-18', '2027-07-05', '2027-09-06',
    '2027-11-25', '2027-12-24'})
EARLY_CLOSES = {  # NYSE sessions that close at 13:00 ET (options 13:15)
    '2025-07-03': '13:00', '2025-11-28': '13:00', '2025-12-24': '13:00',
    '2026-11-27': '13:00', '2026-12-24': '13:00',
    '2027-11-26': '13:00'}
REGULAR_CLOSE = '16:00'


def covered_through() -> int:
    """The last year whose closures and early closes are listed in full."""
    return LAST_YEAR


def covers(d) -> bool:
    """Whether ``d``'s year is listed in full (FIRST_YEAR through covered_through())."""
    return FIRST_YEAR <= d.year <= covered_through()


def require_plain_date(d, what: str = 'this') -> date:
    """``d`` itself when it is a plain ``datetime.date``, else TypeError. A ``datetime`` (and so a pandas ``Timestamp``)
    is a ``date`` subclass, but its ``isoformat()`` carries the time: it matches none of the ``HOLIDAYS`` or
    ``EARLY_CLOSES`` keys, so a lookup by it silently reads Thanksgiving as a 16:00 session and a 13:00 early close as
    16:00 (#541). Callers hand in the session's date (``.date()`` of a New York time), never the time itself."""
    if not isinstance(d, date) or isinstance(d, datetime):
        raise TypeError(f'{what} needs a plain datetime.date (a New York session date), not {type(d).__name__}: '
                        'call .date() on a datetime or Timestamp first')
    return d


def close_time(d: date) -> tuple[int, int]:
    """(hour, minute) New York of a session's regular close: 13:00 on a listed early close, else 16:00. Outside the
    covered years an early close is unknown, so this says 16:00; check ``covers`` before trusting it there. ``d`` must
    be a plain ``datetime.date`` (``require_plain_date``): TypeError for a ``datetime``, a ``Timestamp`` or a string."""
    h, m = (EARLY_CLOSES.get(require_plain_date(d, 'close_time').isoformat()) or REGULAR_CLOSE).split(':')
    return int(h), int(m)

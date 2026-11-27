"""The U.S. bond-market calendar (#482): SIFMA's recommended full-day closes, 2025 through 2027, for data that follows the
bond market rather than NYSE: the U.S. Treasury's Daily Par Yield Curve (``lab.desk.regime.rates_view``) has one record per
bond-market business day and none on a full close.

SIFMA recommends a full close on New Year's Day, Martin Luther King Jr. Day, Presidents' Day, Good Friday (an early close
instead when the monthly jobs report falls on it, as on 2026-04-03), Memorial Day, Juneteenth, Independence Day, Labor
Day, Columbus Day, Veterans Day, Thanksgiving and Christmas, each on its observed day. Columbus Day and Veterans Day are
the two on which NYSE trades and the bond market does not (2026-10-12, 2026-11-11); 2025-01-09, NYSE's day of mourning,
was a bond-market early close. Early closes (14:00 ET, 12:00 on a jobs-report Good Friday) are business days on which
Treasury still publishes a curve, so they are not listed: nothing here depends on their hour.

Sources: SIFMA's US holiday recommendations, https://www.sifma.org/resources/guides-playbooks/holiday-schedule/ (the
2026 and 2027 tabs), https://www.sifma.org/resources/guides-playbooks/us-holiday-archive/ (2025) and SIFMA's
2025-01-09 day-of-mourning release. QA checked all 35 full closes against them on 2026-09-28 (#503; none missing, none
extra) and against 9 months of Treasury par-yield CSVs (0 mismatches with ``business_day``). Beyond ``covered_through()``
a date has no known closures: every weekday counts as a business day, so an unlisted holiday can make a record look
overdue (conservative: stale, never falsely ok; ``rates.calendar_covered`` says so). Add each year with
``lab.calendars.nyse``'s: a test keeps the two in step, so one lapse check covers both.
"""
from __future__ import annotations

from datetime import date, timedelta

FIRST_YEAR = 2025
LAST_YEAR = 2027
HOLIDAYS = frozenset({  # SIFMA-recommended full closes of the U.S. bond market
    '2025-01-01', '2025-01-20', '2025-02-17', '2025-04-18', '2025-05-26', '2025-06-19', '2025-07-04', '2025-09-01',
    '2025-10-13', '2025-11-11', '2025-11-27', '2025-12-25',
    '2026-01-01', '2026-01-19', '2026-02-16', '2026-05-25', '2026-06-19', '2026-07-03', '2026-09-07', '2026-10-12',
    '2026-11-11', '2026-11-26', '2026-12-25',
    '2027-01-01', '2027-01-18', '2027-02-15', '2027-03-26', '2027-05-31', '2027-06-18', '2027-07-05', '2027-09-06',
    '2027-10-11', '2027-11-11', '2027-11-25', '2027-12-24'})


def covered_through() -> int:
    """The last year whose full closes are listed."""
    return LAST_YEAR


def covers(d: date) -> bool:
    """Whether ``d``'s year is listed in full (FIRST_YEAR through covered_through())."""
    return FIRST_YEAR <= d.year <= covered_through()


def business_day(d: date) -> bool:
    """A bond-market business day: a weekday that is not a listed full close."""
    return d.weekday() < 5 and d.isoformat() not in HOLIDAYS


def previous_business_day(d: date) -> date:
    """The bond-market business day before ``d`` (exclusive)."""
    d -= timedelta(days=1)
    while not business_day(d):
        d -= timedelta(days=1)
    return d


def business_days_between(after: date, through: date) -> int:
    """How many business days fall in (``after``, ``through``]: the records a daily series is missing when its latest is
    ``after`` and ``through`` is due. 0 when ``after`` is not older."""
    n, d = 0, after + timedelta(days=1)
    while d <= through:
        n += business_day(d)
        d += timedelta(days=1)
    return n

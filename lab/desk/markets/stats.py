"""Small, pure helpers the boards share: series as ``[(iso date, value)]`` lists, percentiles against a series' own
past, changes over a number of observations, and sparkline down-sampling. No pandas, no I/O."""
from __future__ import annotations

import math
from datetime import date, timedelta

Series = list[tuple[str, float]]


def from_pandas(s) -> Series:
    """A pandas Series indexed by date as ``[(YYYY-MM-DD, float)]``, oldest first, NaNs dropped."""
    if s is None:
        return []
    out = []
    for k, v in s.items():
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(f):
            out.append((str(k)[:10], f))
    out.sort()
    return out


def percentile(values: list[float], window: int) -> float | None:
    """Where the last value sits in the last ``window`` values (itself included), 0-100: the share strictly below
    plus half the ties (a mid-rank, so a flat series reads 50). None with fewer than 20 values."""
    xs = values[-window:]
    if len(xs) < 20:
        return None
    v = xs[-1]
    below = sum(1 for x in xs if x < v)
    ties = sum(1 for x in xs if x == v) - 1
    return round(100.0 * (below + ties / 2) / (len(xs) - 1), 1)


def quantile(values: list[float], q: float) -> float | None:
    """The ``q`` (0-1) quantile with linear interpolation; None when empty."""
    xs = sorted(values)
    if not xs:
        return None
    pos = q * (len(xs) - 1)
    lo, hi = math.floor(pos), math.ceil(pos)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def change(values: list[float], n: int) -> float | None:
    """Last value minus the value ``n`` observations earlier."""
    return None if len(values) <= n else values[-1] - values[-1 - n]


def at_or_before(series: Series, day: str) -> tuple[str, float] | None:
    """The last observation on or before ``day``."""
    hit = None
    for d, v in series:
        if d > day:
            break
        hit = (d, v)
    return hit


def days_before(day: str, n: int) -> str:
    return (date.fromisoformat(day) - timedelta(days=n)).isoformat()


def age_days(day: str | None, today: date) -> int | None:
    return None if not day else (today - date.fromisoformat(day[:10])).days


def spark(series: Series, points: int = 60) -> list[list]:
    """The last ``points`` observations as ``[[date, value], ...]`` (values rounded to 4 significant decimals)."""
    return [[d, round(v, 4)] for d, v in series[-points:]]


def thin(values: list[float], points: int) -> list[float]:
    """Down-sample to at most ``points`` evenly spaced values, keeping the last one."""
    if len(values) <= points or points < 2:
        return list(values)
    step = (len(values) - 1) / (points - 1)
    return [values[round(i * step)] for i in range(points)]


def stdev(xs: list[float]) -> float | None:
    if len(xs) < 2:
        return None
    m = sum(xs) / len(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


def align(a: Series, b: Series) -> list[tuple[str, float, float]]:
    """The dates both series have, as ``(date, a, b)``."""
    bd = dict(b)
    return [(d, v, bd[d]) for d, v in a if d in bd]

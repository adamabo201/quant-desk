"""The desk's one wall clock (#2186): the time now in UTC, as a datetime or an ISO 8601 string.

Modules bind these under their own names (``from lab.core.clock import now as _now``), so a test still freezes a
module's clock with ``patch.object(module, '_now', ...)``.
"""
from __future__ import annotations

from datetime import datetime, timezone


def now() -> datetime:
    """The current time, timezone-aware UTC."""
    return datetime.now(timezone.utc)


def now_iso(timespec: str = 'seconds') -> str:
    """The current UTC time as ISO 8601 with its offset, ``2026-11-14T15:04:05+00:00`` (``timespec`` as
    ``datetime.isoformat``: ``'seconds'`` by default, ``'auto'`` keeps the microseconds)."""
    return now().isoformat(timespec=timespec)

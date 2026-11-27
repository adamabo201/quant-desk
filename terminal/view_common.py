"""Small helpers every view part shares (stamps as times, a number or None, a symbol's key, the open order statuses,
the screener names): moved out of terminal/service.py (the split plan, #2491).
terminal/service.py binds every name here back. A leaf: it never imports service."""

from datetime import datetime
from datetime import timezone


def _when(stamp):
    try:
        return datetime.fromisoformat(str(stamp).replace('Z', '+00:00'))
    except ValueError:
        return None


SCREENERS = ('gainers', 'losers', 'actives', 'unusual')


OPEN_STATUSES = {'new', 'accepted', 'partially_filled', 'held', 'pending_new', 'accepted_for_bidding', 'pending_replace'}


def symbol_key(symbol):
    """A symbol as the list filter compares it: upper case without ``/`` (``BTC/USD`` and ``btcusd`` agree)."""
    return str(symbol or '').replace('/', '').upper()


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _utc_at(stamp):
    """An ISO stamp as an aware UTC time (a naive one is UTC), None when unreadable."""
    at = _when(stamp) if stamp else None
    return None if at is None else (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)

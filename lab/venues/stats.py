"""Per-venue read outcomes for /api/system ``venues`` (#2261): how many reads, failures and timeouts, and how long they
took, the way ``lab.marketdata._host_stats`` counts market-data hosts.

One in-process recorder per venue keeps ``(time, seconds, error_class, timed_out)`` samples for ``WINDOW`` seconds.
``basis`` says what one sample is: ``job`` (one scheduled venue job run, fed by terminal/scheduler.py's job runner)
or ``request`` (one call on the venue's wire). In split mode the trader's samples reach the web process through
``terminal/split.py`` ``extras`` as a computed ``snapshot`` (``export``, ``load``, ``view``). ``note`` never raises: a recorder fault never changes the
call it measures.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import math
import re
import threading
import time

WINDOW = 24 * 3600  # seconds of samples kept: the page's 24 h counts; the 1 h counts and latency read the last hour
HOUR = 3600
MAX_SAMPLES = 20_000  # per venue: a burst of requests can never grow memory without bound
TIMEOUT_CLASSES = frozenset({'TimeoutError', 'timeout', 'ReadTimeout', 'ConnectTimeout', 'RequestTimeout', 'Timeout'})
_TIMED_OUT = re.compile(r'timed? ?out|timeout', re.I)
_LOCK = threading.Lock()
SAMPLES: dict[str, deque] = {}
BASIS: dict[str, str] = {}
_PUBLISHED: dict[str, dict] = {}  # the web process: the trader's last ``export`` (``load``)


def is_timeout(error_class: str | None, text: str = '') -> bool:
    """A failure is a timeout when its class is one of ``TIMEOUT_CLASSES`` or its text says it timed out."""
    if not error_class:
        return False
    return error_class.rsplit('.', 1)[-1] in TIMEOUT_CLASSES or bool(_TIMED_OUT.search(text or ''))


def error_class_of(text: str | None) -> str | None:
    """The exception class a job's failure text starts with (``TimeoutError: ...`` -> ``TimeoutError``), ``error``
    when it names none, None for no failure."""
    if not text:
        return None
    head = str(text).split(':', 1)[0].strip()
    return head if head and head.replace('.', '').replace('_', '').isalnum() and head[0].isupper() else 'error'


def note(venue: str, seconds: float, error_class: str | None = None, error_text: str = '', basis: str = 'request',
         at: float | None = None) -> None:
    """Record one read of ``venue`` that took ``seconds``; ``error_class`` None for a success. Never raises. Once a
    venue's wire records its own requests (``basis: request``), its job-run samples are dropped, so one venue's counts
    never mix the two."""
    try:
        if basis == 'job' and BASIS.get(venue) == 'request':
            return
        t = time.time() if at is None else float(at)
        sample = (t, float(seconds), error_class, is_timeout(error_class, error_text) if error_class else False)
        with _LOCK:
            samples = SAMPLES.setdefault(venue, deque(maxlen=MAX_SAMPLES))
            samples.append(sample)
            while samples and samples[0][0] < t - WINDOW:
                samples.popleft()
            BASIS[venue] = basis
    except Exception:  # noqa: BLE001, S110 - the recorder never changes the outcome of the call it measures
        pass


def _iso(t: float | None) -> str | None:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec='seconds') if t else None


def _pct(values: list[float], q: float) -> int | None:
    """Nearest-rank percentile ``q`` (0-1) of ``values``, rounded to a whole number, None when empty."""
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[max(0, math.ceil(q * len(ordered)) - 1)])


def snapshot(now: float | None = None) -> dict:
    """Per venue: ``requests``, ``errors`` and ``timeouts`` in the last hour and 24 h, the last hour's ``p50_ms`` and
    ``p95_ms`` (every sample, failed ones included), ``last_ok_at``, ``last_error_class``, ``basis`` and ``as_of``."""
    now = time.time() if now is None else now
    with _LOCK:
        copies = {v: [s for s in samples if s[0] >= now - WINDOW] for v, samples in SAMPLES.items()}
        basis = dict(BASIS)
    out = {}
    for venue, samples in sorted(copies.items()):
        hour = [s for s in samples if s[0] >= now - HOUR]
        failed = [s for s in samples if s[2]]
        oks = [s[0] for s in samples if not s[2]]
        ms = [s[1] * 1000 for s in hour]
        out[venue] = {
            'requests_1h': len(hour), 'errors_1h': sum(1 for s in hour if s[2]), 'timeouts_1h': sum(1 for s in hour if s[3]),
            'requests_24h': len(samples), 'errors_24h': len(failed), 'timeouts_24h': sum(1 for s in samples if s[3]),
            'p50_ms': _pct(ms, 0.5), 'p95_ms': _pct(ms, 0.95),
            'last_ok_at': _iso(max(oks)) if oks else None, 'last_error_class': failed[-1][2] if failed else None,
            'basis': basis.get(venue), 'as_of': _iso(now)}
    return out


def export() -> dict:
    """``snapshot`` now, for ``terminal/split.py`` ``extras``: a few hundred bytes per venue, never the raw samples."""
    return snapshot()


def load(published: dict) -> None:
    """Keep the trader's last published ``snapshot`` for ``view`` (the web process records no sample itself)."""
    with _LOCK:
        _PUBLISHED.clear()
        _PUBLISHED.update(published)


def view(now: float | None = None) -> dict:
    """What /api/system serves: the trader's last published snapshot in the web process, else this process's own."""
    with _LOCK:
        published = dict(_PUBLISHED)
    return published or snapshot(now)

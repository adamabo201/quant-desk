"""``whats_next`` in /api/research: the dated research calendar, read from the experiment files themselves.

Each pre-registered experiment whose forward window or one look is still ahead: its ``holdout`` window (the toml's
top-level ``holdout = [start, end]``), its ``[fixed] look_after`` and ``must_look_by`` when it declares them, and the
next of those dates. Nothing is kept by hand and nothing is copied from a toml but dates: no verdict, bar or threshold.
An experiment with a result (``lab/results/<name>.json`` with a ``verdict``) is decided and left out, counted in
``decided``. Read-only; the tomls change only with a deploy, so the list is cached for ``TTL`` seconds.
"""
from __future__ import annotations

import json
import time
import tomllib
from datetime import date, datetime, timezone
from pathlib import Path

from lab.paths import LAB

EXPERIMENTS = LAB / 'experiments'
RESULTS = LAB / 'results'
TTL = 600  # seconds a built list is reused (the dates move only with a deploy; ``phase`` with the UTC day, in the key)
SOURCE = 'lab/experiments/<name>.toml: holdout, [fixed] look_after and must_look_by'
EVENTS = ('window opens', 'window closes', 'one look')
_CACHE: dict = {}


def _day(v) -> str | None:
    try:
        return date.fromisoformat(v).isoformat() if isinstance(v, str) else None
    except ValueError:
        return None


def _decided(results: Path, name: str) -> bool:
    try:
        doc = json.loads((results / f'{name}.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    return isinstance(doc, dict) and doc.get('verdict') is not None


def row(name: str, spec: dict, today: str) -> dict | None:
    """One experiment's dates, or None when none of them is today or later (or it declares no dated window)."""
    window = spec.get('holdout')
    start, end = (_day(window[0]), _day(window[1])) if isinstance(window, list) and len(window) == 2 else (None, None)
    fixed = spec.get('fixed') if isinstance(spec.get('fixed'), dict) else {}
    look, must = _day(fixed.get('look_after')), _day(fixed.get('must_look_by'))
    if not (start and end) and not look:
        return None
    if start and today < start:
        nxt, event, phase = start, EVENTS[0], 'before window'
    elif end and today <= end:
        nxt, event, phase = end, EVENTS[1], 'in window'
    elif look and today <= look:
        nxt, event, phase = look, EVENTS[2], 'awaiting look'
    else:
        return None
    return {'experiment': name, 'window': {'start': start, 'end': end} if start and end else None, 'look_after': look,
            'must_look_by': must, 'next': {'date': nxt, 'event': event}, 'phase': phase}


def build(experiments: Path = EXPERIMENTS, results: Path = RESULTS, today: str | None = None) -> dict:
    """``{as_of, rows, count, decided, unreadable, source}``: ``rows`` soonest ``next.date`` first (then by name);
    ``unreadable`` names a toml that does not parse, never dropped silently."""
    today = today or datetime.now(timezone.utc).date().isoformat()
    rows, decided, unreadable = [], 0, []
    for path in sorted(Path(experiments).glob('*.toml')):
        try:
            spec = tomllib.loads(path.read_text(encoding='utf-8'))
        except (OSError, UnicodeError, ValueError):
            unreadable.append(path.stem)
            continue
        r = row(path.stem, spec, today)
        if r is None:
            continue
        if _decided(Path(results), path.stem):
            decided += 1
            continue
        rows.append(r)
    rows.sort(key=lambda r: (r['next']['date'], r['experiment']))
    return {'as_of': today, 'rows': rows, 'count': len(rows), 'decided': decided, 'unreadable': unreadable, 'source': SOURCE}


def cached(experiments: Path = EXPERIMENTS, results: Path = RESULTS, now: float | None = None) -> dict:
    """``build`` once per ``TTL`` and UTC day for these folders."""
    now = time.time() if now is None else now
    today = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    key = (str(experiments), str(results), today)
    hit = _CACHE.get(key)
    if hit and now - hit[0] < TTL:
        return hit[1]
    value = build(experiments, results, today)
    _CACHE.clear()
    _CACHE[key] = (now, value)
    return value

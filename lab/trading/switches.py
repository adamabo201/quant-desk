"""The kill switches' history: when each execution switch was last seen on, off and changed, and what the desk did
in that state (docs/strategy/live-roadmap.md §4, precondition 4: "the kill switches have been exercised once on paper in the
last month").

The switches themselves are service variables (the VM's desk-env, ADR 0031) the jobs read where they use them (``terminal.scheduler.switch_settings``
lists them with their defaults). Nothing here reads a variable: the scheduler hands ``observe`` the values it has
already read, once a cycle, and this module keeps the record on the volume, ``<LAB_LIVE_DIR>/switches.json``
(``{name: {value, since, last_on_at, last_off_at, last_changed_at, changes}}``), and appends every change to the activity
log (kind ``switch``), so a drill (flip ``LAB_LIVE_EXECUTE`` to ``0`` in the service's variables for one trader cycle, watch the trader
plan and withhold, flip it back; docs/operations/ops.md "Kill switch drill") leaves evidence the Settings page shows:
``exercised`` is the last time the switch was seen off and on again, ``exercised_within_days`` the roadmap's window.

Values only: a switch's state, never a key, token or secret. ``observe`` never raises (the trader job must not fail on
its record); a file that cannot be read starts the record afresh and says so (``reset``)."""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from lab.data.loaders import ROOT

log = logging.getLogger(__name__)

FILE = Path(os.environ.get('LAB_LIVE_DIR', ROOT / 'data' / 'live')) / 'switches.json'
WINDOW_DAYS = 30  # LIVE_ROADMAP §4.4: exercised "in the last month"
# The switches whose off state is a kill (orders stop); the others are settings and are recorded but not drills.
KILLS = ('LAB_LIVE_EXECUTE', 'KALSHI_DEMO_TRADING', 'OKX_PERPS_TRADE', 'BYBIT_PERPS_TRADE', 'BYBIT_SPOT_TRADE', 'KALSHI_PERPS_TRADE')


def _iso(t: datetime) -> str:
    return t.isoformat(timespec='seconds').replace('+00:00', 'Z')


def _parse(s) -> datetime | None:
    try:
        return datetime.fromisoformat(str(s).replace('Z', '+00:00')).astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def _load(path: Path) -> tuple[dict, bool]:
    try:
        d = json.loads(path.read_text())
        return (d, False) if isinstance(d, dict) else ({}, True)
    except FileNotFoundError:
        return {}, False
    except (OSError, ValueError):
        return {}, True


def _text(v) -> str:
    return {True: 'on', False: 'off'}.get(v, str(v))


def observe(values: dict, now: datetime | None = None, path: Path | None = None, log_event=None) -> list[dict]:
    """Record the switch values read this cycle (``{name: {'value': ...}}`` or ``{name: value}``); the changes seen,
    ``[{name, from, to, at}]``, each also logged to the activity log as kind ``switch``. First sight of a switch is not a
    change. Never raises."""
    try:
        now = now or datetime.now(timezone.utc)
        path = path or FILE
        state, reset = _load(path)
        at = _iso(now)
        changes = []
        for name, v in values.items():
            value = v.get('value') if isinstance(v, dict) else v
            rec = state.get(name) if isinstance(state.get(name), dict) else None
            if rec is None:
                state[name] = {'value': value, 'since': at, 'last_on_at': at if value is True else None,
                               'last_off_at': at if value is False else None, 'last_changed_at': None, 'changes': 0}
                continue
            if rec.get('value') != value:
                changes.append({'name': name, 'from': rec.get('value'), 'to': value, 'at': at})
                rec.update(value=value, since=at, last_changed_at=at, changes=int(rec.get('changes') or 0) + 1)
            if value is True:
                rec['last_on_at'] = at
            elif value is False:
                rec['last_off_at'] = at
        if reset:
            state['_reset_at'] = at
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(state, separators=(',', ':')))
        os.replace(tmp, path)
        if changes:
            if log_event is None:
                from lab.core import activity
                log_event = activity.log
            for c in changes:
                kill = c['name'] in KILLS
                log_event('switch', f"{'Kill switch' if kill else 'Switch'} {c['name']}: {_text(c['from'])} → {_text(c['to'])}"
                          + (' (orders stop; the jobs plan and withhold)' if kill and c['to'] is False else ''),
                          switch=c['name'], **{'from': c['from'], 'to': c['to']})
        return changes
    except Exception as e:  # noqa: BLE001 - the trader job must not fail on the switch record
        log.warning('switches: record not written: %s: %s', type(e).__name__, str(e)[:120])
        return []


def exercised(rec: dict, now: datetime) -> dict:
    """Whether a kill switch was seen off and then on again (a drill): ``{at, within_days}``; ``at`` is the last time
    it was seen on after its last off, None when it has not been off since the record began."""
    off, on = _parse(rec.get('last_off_at')), _parse(rec.get('last_on_at'))
    if off is None or on is None or on <= off:
        return {'at': None, 'within_days': False}
    return {'at': _iso(on), 'within_days': now - on <= timedelta(days=WINDOW_DAYS)}


def history(path: Path | None = None, now: datetime | None = None) -> dict:
    """``settings.switches`` in /api/desk: each recorded switch with its value, ``since``, last on, off and change
    times, change count, and for a kill switch ``exercised`` (see above). ``window_days`` is the roadmap's window;
    ``reset_at`` when the record had to start afresh. ``{}`` with no record."""
    now = now or datetime.now(timezone.utc)
    state, _ = _load(path or FILE)
    out = {}
    for name, rec in state.items():
        if not isinstance(rec, dict):
            continue
        row = {k: rec.get(k) for k in ('value', 'since', 'last_on_at', 'last_off_at', 'last_changed_at', 'changes')}
        if name in KILLS:
            row['kill'] = True
            row['exercised'] = exercised(rec, now)
        out[name] = row
    if not out:
        return {}
    return {'switches': out, 'window_days': WINDOW_DAYS, 'reset_at': state.get('_reset_at'),
            'drill': 'docs/operations/ops.md#kill-switch-drill'}

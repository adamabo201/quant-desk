#!/usr/bin/env python3
"""Do the terminal's numbers add up? A read-only check of the served `/api/*` JSON (#3010).

Deterministic, no model call, no write. It reads the routes `terminal/figures.json` names and fails when:

- a figure served at more than one route (`served_at` and `also_at`) disagrees between them at the same `as_of`: each
  such figure names where every route serves its stamp (`as_of`), and two copies read at different stamps are not
  compared. /api/desk serves a body built up to a minute before /api/pulse reads the account job, so they straddle an
  account refresh often (#3329): the audit waits `SNAPSHOT_WAIT_S` and reads again, up to `SNAPSHOT_READS` times, and a
  figure still on two snapshots is "not judged" (exit 2, as an unread route);
- a figure that is a total names a `window` or `count` and the route serves the figure without it;
- the Alpaca account's equity is not cash plus long plus short market value (`EQUITY_TOL_USD`);
- the sleeves' Alpaca exposure (`alphas[].exposure_usd`) is not the Alpaca positions' market value within
  `FIGURES_AUDIT_EXPOSURE_TOL` of equity (default 1%: a position no sleeve claims shows up here, by design).

Where it reads (environment, never printed):
- `FIGURES_AUDIT_FIXTURES=<dir>`: recorded bodies, one file per route (`desk.json` for `/api/desk`, `pulse.json`,
  `equity.json`, ...); the unit tests use this.
- else `FIGURES_AUDIT_URL` (default `http://localhost:8080`, the local dev service) with `DESK_ANALYST_TOKEN` as the
  Bearer token when set.

    python3 ops/figures_audit.py           # exit 0 clean, 1 a figure disagrees, 2 a route unread or a copy not judged
    python3 ops/figures_audit.py --json    # the findings as JSON

Glossary of the words: docs/wiki/Glossary.md "Books"."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIGURES = ROOT / 'terminal' / 'figures.json'
QUERIES = {'/api/equity': 'venue=alpaca&period=ALL'}  # a route that needs a query to answer
EQUAL_TOL = 0.005          # two copies of one figure agree to half a cent (or half a unit)
EQUITY_TOL_USD = 1.0       # equity against cash + positions: a broker rounds each line to the cent
DEFAULT_EXPOSURE_TOL = 0.01
SNAPSHOT_READS, SNAPSHOT_WAIT_S = 3, 20  # /api/desk rebuilds its body every 15 s while read; the account job runs every 60 s
USER_AGENT = 'desk-figures-audit'


class Unreadable(Exception):
    """A route that could not be read: the audit cannot judge it, which is not a pass."""


def reader(env=os.environ):
    """A function route -> body: from recorded fixtures, else from the service over HTTP."""
    fixtures = env.get('FIGURES_AUDIT_FIXTURES')
    if fixtures:
        def from_file(route):
            path = Path(fixtures) / f"{route.removeprefix('/api/').replace('/', '_')}.json"
            if not path.is_file():
                raise Unreadable(f'{route}: no fixture {path.name}')
            return json.loads(path.read_text(encoding='utf-8'))
        return from_file
    base, token = env.get('FIGURES_AUDIT_URL', 'http://localhost:8080').rstrip('/'), env.get('DESK_ANALYST_TOKEN', '')

    def from_http(route):
        query = QUERIES.get(route)
        # A named agent: the edge in front of production answers urllib's default `Python-urllib` with 403 (#3025).
        headers = {'User-Agent': USER_AGENT, **({'Authorization': f'Bearer {token}'} if token else {})}
        req = urllib.request.Request(f'{base}{route}{"?" + query if query else ""}', headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310 - an operator-set base URL
                return json.loads(r.read())
        except Exception as e:  # noqa: BLE001 - the class only: a message could echo a header
            raise Unreadable(f'{route}: {type(e).__name__}') from None
    return from_http


_STEP = re.compile(r'([A-Za-z_][\w]*)(?:\[(?:(\w+)=([^\]]+))?\])?')


def pluck(body, path: str):
    """The value at ``path`` in ``body``: dotted keys, ``a[]`` the list's items, ``a[id=x]`` the item whose ``id`` is
    ``x``. A list step returns a list of values; a missing step is None."""
    values, many = [body], False
    for step in path.split('.'):
        m = _STEP.fullmatch(step)
        if not m:
            return None
        key, field, want = m.groups()
        nxt = []
        for v in values:
            v = v.get(key) if isinstance(v, dict) else None
            if '[' not in step:
                nxt.append(v)
            elif isinstance(v, list):
                items = [i for i in v if isinstance(i, dict)]
                if field:
                    nxt += [i for i in items if str(i.get(field)) == want]
                else:
                    nxt += items
                    many = True
        values = nxt
    return values if many else (values[0] if values else None)


def split(served: str) -> tuple[str, str]:
    route, _, path = served.partition(' ')
    return route, path


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _same(a, b) -> bool:
    x, y = _num(a), _num(b)
    return abs(x - y) <= EQUAL_TOL if x is not None and y is not None else a == b


def audit(read, figures=None, exposure_tol: float = DEFAULT_EXPOSURE_TOL, sleep=time.sleep) -> dict:
    """``{findings: [...], unreadable: [...], unmatched: [...], checked: n, reads: n}``; each finding is ``{check,
    figure, detail}``. Two copies of a figure are compared only at the same ``as_of`` (#3329: /api/desk's cached body
    and /api/pulse's live read straddled an account refresh, day_pnl $0.40 to $7.60 apart). While a figure's routes
    are on different snapshots (``unmatched``) every route is read again after ``SNAPSHOT_WAIT_S``, up to
    ``SNAPSHOT_READS`` reads; ``unmatched`` is what was still not judged."""
    figures = figures if figures is not None else json.loads(FIGURES.read_text(encoding='utf-8'))
    for n in range(1, SNAPSHOT_READS + 1):
        result = _audit_once(read, figures, exposure_tol)
        if not result['unmatched'] or n == SNAPSHOT_READS:
            return {**result, 'reads': n}
        sleep(SNAPSHOT_WAIT_S)


def _stamps(f) -> dict:
    """``{route: path}`` of the figure's ``as_of`` stamps."""
    return dict(split(s) for s in f.get('as_of', []))


def _audit_once(read, figures, exposure_tol: float) -> dict:
    """One read of every route and the checks on what it read."""
    bodies, unreadable, findings, unmatched, checked = {}, [], [], [], 0

    def body(route):
        if route not in bodies:
            try:
                bodies[route] = read(route)
            except Unreadable as e:
                bodies[route] = None
                unreadable.append(str(e))
        return bodies[route]

    for f in figures:
        route, path = split(f['served_at'])
        b = body(route)
        if b is None:
            continue
        value = pluck(b, path)
        checked += 1
        stamps = _stamps(f)
        for other in f.get('also_at', []):
            o_route, o_path = split(other)
            ob = body(o_route)
            if ob is None:
                continue
            copy = pluck(ob, o_path)
            if value is None or copy is None:
                continue
            at, o_at = (pluck(b, stamps[route]) if route in stamps else None,
                        pluck(ob, stamps[o_route]) if o_route in stamps else None)
            if at is None or o_at is None:
                findings.append({'check': 'no_as_of', 'figure': f['id'],
                                 'detail': f"{f['served_at']} at {at} and {other} at {o_at}: a copy without its as_of"})
            elif at != o_at:
                unmatched.append(f"{f['id']}: {f['served_at']} = {value} at {at}, {other} = {copy} at {o_at}")
            elif not _same(value, copy):
                findings.append({'check': 'disagree', 'figure': f['id'],
                                 'detail': f"{f['served_at']} = {value} but {other} = {copy} (both at {at})"})
        if value is None or value == []:
            continue
        for key in ('window', 'count'):
            if f.get(key) and pluck(b, split(f[key])[1]) in (None, []):
                findings.append({'check': f'no_{key}', 'figure': f['id'],
                                 'detail': f"{f['served_at']} is served without its {key} ({f[key]})"})
    desk = body('/api/desk')
    if desk is not None:
        findings += books_checks(desk, exposure_tol)
    return {'findings': findings, 'unreadable': unreadable, 'unmatched': unmatched, 'checked': checked}


def books_checks(desk: dict, exposure_tol: float = DEFAULT_EXPOSURE_TOL) -> list[dict]:
    """Equity is cash plus positions; the sleeves' Alpaca exposure is the Alpaca positions' value."""
    out = []
    acct = (desk.get('accounts') or {}).get('alpaca_strategy') or {}
    eq, cash = _num(acct.get('equity')), _num(acct.get('cash'))
    long_, short = _num(acct.get('positionMarketValue')), _num(acct.get('shortMarketValue'))
    if None not in (eq, cash, long_):
        held = cash + long_ + (short or 0.0)  # Alpaca serves short market value as a negative number
        if abs(eq - held) > EQUITY_TOL_USD:
            out.append({'check': 'equity', 'figure': 'account_equity',
                        'detail': f'equity {eq:.2f} but cash + positions = {held:.2f} (gap {eq - held:+.2f})'})
    positions = [p for p in (desk.get('accounts') or {}).get('alpaca_positions') or [] if isinstance(p, dict)]
    alphas = [a for a in desk.get('alphas') or [] if isinstance(a, dict)]
    exposures = [_num(a.get('exposure_usd')) for a in alphas if a.get('exposure_usd') is not None]
    values = [_num(p.get('market_value')) for p in positions]
    if eq and exposures and positions and None not in values and None not in exposures:
        gap = sum(exposures) - sum(values)
        if abs(gap) > exposure_tol * eq:
            out.append({'check': 'exposure', 'figure': 'sleeve_exposure',
                        'detail': f'sleeves hold {sum(exposures):.2f} but Alpaca positions are worth {sum(values):.2f} '
                                  f'(gap {gap:+.2f}, tolerance {exposure_tol:.1%} of equity {eq:.2f})'})
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--json', action='store_true', help='print the findings as JSON')
    args = ap.parse_args(argv)
    tol = float(os.environ.get('FIGURES_AUDIT_EXPOSURE_TOL', DEFAULT_EXPOSURE_TOL))
    result = audit(reader(), exposure_tol=tol)
    if args.json:
        print(json.dumps(result, indent=1))
    else:
        for f in result['findings']:
            print(f"FAIL {f['check']:<9} {f['figure']}: {f['detail']}")
        for u in result['unreadable']:
            print(f'UNREAD  {u}')
        for u in result['unmatched']:
            print(f'NOT JUDGED {u} (two snapshots after {result["reads"]} reads)')
        print(f"{result['checked']} figures read in {result['reads']} reads, {len(result['findings'])} findings, "
              f"{len(result['unreadable'])} routes unread, {len(result['unmatched'])} copies not judged")
    return 1 if result['findings'] else 2 if result['unreadable'] or result['unmatched'] else 0


if __name__ == '__main__':
    sys.exit(main())

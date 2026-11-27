"""The options sleeve's positions as the desk shows them (``/api/desk`` ``accounts.options``; ADR 0037, plan
``.claude/plans/2026-11-13-options-sleeve-order-path.md`` A2). Display only: nothing here sizes, limits or orders.

Input: the account job's option rows (``lab.trading.live.options_view``: the broker's position fields plus the OCC
fields, ``qty`` in contracts, prices per share). Output, labelled ``options_fence.LABEL``:

- ``structures``: the legs of one underlying and expiry taken together (a vertical, a condor), with the broker's mark
  value and unrealized P&L summed, and ``max_loss``: the worst P&L at expiry over every spot, against the legs' entry
  prices (``avg_entry_price``). The payoff is piecewise linear, so its minimum is at a spot of 0 or at a strike; a
  structure whose payoff falls without bound as the spot rises (net short calls) has ``max_loss`` None and
  ``defined_risk`` False.
- ``positions``: each leg with its Greeks in position units (delta in shares, gamma in shares per $1, vega in $ per vol
  point, theta in $ per calendar day), from ``lab.quant.bsm`` at the newest recorded chain of its underlying
  (``option_quotes``, ``lab.data.options_chain``): that session's spot, the leg's implied vol from its recorded mid, the
  expiry's parity dividend yield, rate ``RATE``. ``greeks_basis`` names the session, the spot and its time; a leg the
  recording does not hold (or whose quote was too wide) has ``greeks`` None with ``greeks_reason``.
- ``totals``: the structures' max loss and the legs' Greeks summed; a part that is unknown makes its total None.

A Greek is as of the recorded session, never the time of the request (docs/product/ui-spec.md: every number with its
source and ``as_of``)."""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from pathlib import Path

from lab.quant import bsm, shadow
from lab.trading import options_fence

RATE = 0.0  # the rate the Greeks use: a 1% rate moves a 30-day option's IV by about 0.1 vol point (lab.quant.surface)
GREEKS = ('delta', 'gamma', 'vega', 'theta')
SOURCE = 'lab.quant.bsm at the newest recorded chain (option_quotes)'
LABEL = options_fence.LABEL  # served with the block, a failed one included (terminal/service.py ``options_view``)


def _num(v) -> float | None:
    try:
        return float(v) if v not in (None, '') else None
    except (TypeError, ValueError):
        return None


def sessions(con: sqlite3.Connection, legs: list[dict]) -> dict[str, shadow.Session]:
    """The newest recorded session of each underlying of ``legs``, as the shadow book reads it (``shadow.Session``),
    holding only the legs' expiries (a session solves an implied vol for every contract it holds)."""
    cols = ('day', 'recorded_at', 'symbol', 'expiry', 'kind', 'strike', 'bid', 'ask', 'spot', 'spot_at')
    expiries: dict[str, set] = defaultdict(set)
    for leg in legs:
        expiries[leg['underlying']].add(leg['expiry'])
    out = {}
    for u, wanted in sorted(expiries.items()):
        day = con.execute('SELECT MAX(day) FROM option_quotes WHERE underlying = ?', (u,)).fetchone()[0]
        if day is None:
            continue
        marks = ', '.join('?' * len(wanted))
        rows = [dict(zip(cols, r)) for r in con.execute(
            f'SELECT {", ".join(cols)} FROM option_quotes WHERE underlying = ? AND day = ? AND expiry IN ({marks})',
            (u, day, *sorted(wanted)))]
        if rows:
            out[u] = shadow.Session(day, rows, RATE)
    return out


def leg_greeks(row: dict, s: shadow.Session | None) -> tuple[dict | None, dict | None, str | None]:
    """``(greeks, basis, reason)`` of one leg in position units at session ``s``; Greeks None with the reason when the
    session or the leg's recorded quote is missing."""
    if s is None:
        return None, None, 'no_recorded_chain'
    qty, expiry = _num(row.get('qty')), row.get('expiry')
    if qty is None or not expiry:
        return None, None, 'leg_fields_missing'
    t = s.t(expiry)
    if t <= 0:
        return None, None, 'expired_at_recorded_session'
    iv = s.iv_of(row['symbol'])
    if iv is None:
        return None, None, 'leg_not_in_recorded_chain'
    g = bsm.greeks(row['right'], s.spot, row['strike'], t, iv, RATE, s.q(expiry))
    n = qty * options_fence.MULTIPLIER
    basis = {'day': s.day, 'spot': s.spot, 'spot_at': s.rows[row['symbol']].get('spot_at'), 'iv': iv, 'rate': RATE}
    return {'delta': g.delta * n, 'gamma': g.gamma * n, 'vega': g.vega / 100 * n, 'theta': g.theta / 365 * n}, basis, None


def max_loss(legs: list[dict]) -> float | None:
    """The worst P&L at expiry of ``legs`` (one underlying and expiry) against their entry prices, as a positive
    number (0 when no spot loses); None when it is unbounded (net short calls) or a leg lacks its qty, strike, right or
    entry price."""
    parts = []
    for leg in legs:
        qty, k, entry = _num(leg.get('qty')), _num(leg.get('strike')), _num(leg.get('avg_entry_price'))
        if qty is None or k is None or entry is None or leg.get('right') not in ('call', 'put'):
            return None
        parts.append((qty * options_fence.MULTIPLIER, k, leg['right'], entry))
    if sum(n for n, _, right, _ in parts if right == 'call') < 0:
        return None  # the payoff falls without bound as the spot rises
    paid = sum(n * entry for n, _, _, entry in parts)
    payoff = lambda spot: sum(n * max(spot - k if right == 'call' else k - spot, 0.0) for n, k, right, _ in parts)  # noqa: E731
    worst = min(payoff(spot) - paid for spot in [0.0, *(k for _, k, _, _ in parts)])
    return max(-worst, 0.0)


def _sum(values) -> float | None:
    values = list(values)
    return None if any(v is None for v in values) else sum(values)


def book(options: dict | None, con: sqlite3.Connection | None) -> dict:
    """The served block (module docstring) of the account job's ``options`` value; ``con`` the desk database (None:
    no Greeks, ``greeks_reason: 'no_recorded_chain'``)."""
    rows = [r for r in ((options or {}).get('positions') or []) if isinstance(r, dict) and options_fence.occ(r.get('symbol'))]
    out = {'label': LABEL, 'greeks_source': SOURCE, 'positions': [], 'structures': [], 'totals': None}
    if not rows:
        return out
    chain = sessions(con, rows) if con is not None else {}
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for r in rows:
        greeks, basis, reason = leg_greeks(r, chain.get(r['underlying']))
        leg = {k: r.get(k) for k in ('symbol', 'underlying', 'expiry', 'right', 'strike', 'qty', 'side', 'avg_entry_price',
                                     'current_price', 'market_value', 'unrealized_pl', 'multiplier')}
        leg.update(greeks=greeks, greeks_basis=basis, greeks_reason=reason)
        out['positions'].append(leg)
        groups[(r['underlying'], r['expiry'])].append(leg)
    for (u, expiry), legs in sorted(groups.items()):
        loss = max_loss(legs)
        out['structures'].append({
            'underlying': u, 'expiry': expiry, 'legs': [leg['symbol'] for leg in legs], 'max_loss': loss,
            'defined_risk': loss is not None,
            'market_value': _sum(_num(leg['market_value']) for leg in legs),
            'unrealized_pl': _sum(_num(leg['unrealized_pl']) for leg in legs)})
    legs = out['positions']
    out['totals'] = {'max_loss': _sum(s['max_loss'] for s in out['structures']),
                     **{g: _sum((leg['greeks'] or {}).get(g) for leg in legs) for g in GREEKS}}
    return out


def read(options: dict | None, path: Path) -> dict:
    """``book`` over the desk database opened read-only (``mode=ro``; the web process never creates it or migrates);
    no database or no ``option_quotes`` table yet: every leg's ``greeks_reason`` is ``no_recorded_chain``."""
    if not (options or {}).get('positions') or not path.exists():
        return book(options, None)
    con = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
    try:
        return book(options, con)
    except sqlite3.OperationalError as e:
        if 'no such table' not in str(e):
            raise
        return book(options, None)
    finally:
        con.close()

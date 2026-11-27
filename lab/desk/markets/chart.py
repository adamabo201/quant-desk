"""The chart drawer's context around ``/api/bars`` (docs/product/ui-spec.md, Overhaul 2026-10-30, New payload fields 4).

* ``range_params``: the ``range`` parameter (``1D`` ... ``5Y``) as the bar interval and count the drawer draws.
* ``markers``: the desk's own fills of the symbol inside the drawn window, each an ``entry`` (it grew the position)
  or an ``exit`` (it shrank it), walked over every fill of the symbol oldest first so a window's first fill is
  classed against the position before it.
* ``levels``: ``stop`` and ``target`` from the open AI idea on the symbol (``stop_pct``/``target_pct``) priced off
  the last entry fill, else the first bar at or after the idea; ``fair_value`` is ``None`` (no free source).
* ``catalysts``: official macro releases (lab/calendars/release_calendar.json, importance 2-3) and the next earnings date
  (FMP, only when ``FMP_API_KEY`` is set) inside the window and the next ``AHEAD_DAYS``.
* ``benchmark_symbol``: SPY for a stock or ETF (QQQ for SPY), BTC/USD for crypto (ETH/USD for BTC).

Pure functions: terminal/marketdata.py reads the ledger, the ideas, the release table and the bars and passes them in.
Every block says its own ``status`` (``ok``, ``failed``, ``not_served``), ``as_of`` and ``source``; a failed read is
never an empty list presented as "no fills". Display only: no sleeve or order reads this.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

from lab.desk.markets import base

RANGES = ('1D', '5D', '1M', '3M', '6M', 'YTD', '1Y', '5Y')
# range -> (Alpaca timeframe, bars) per asset class; crypto trades 24/7, stocks about 6.5 h on 5 days a week
_FIXED = {'1D': (('5Min', 288), ('5Min', 78)), '5D': (('15Min', 480), ('15Min', 130)),
          '1M': (('1Hour', 720), ('1Hour', 160)), '3M': (('4Hour', 540), ('1Day', 63)),
          '6M': (('1Day', 182), ('1Day', 126)), '1Y': (('1Day', 365), ('1Day', 252)), '5Y': (('1Week', 261), ('1Week', 261))}
AHEAD_DAYS = 14  # catalysts shown past the last bar
MIN_IMPORTANCE = 2  # release table importance (1-3) a macro catalyst needs


def range_params(rng: str, crypto: bool, today: date | None = None) -> tuple[str, int]:
    """(timeframe, limit) for ``rng``; ValueError for a range outside ``RANGES``. ``YTD`` counts days since 1 January
    (sessions for stocks, at least 10 bars)."""
    if rng == 'YTD':
        today = today or datetime.now(timezone.utc).date()
        days = (today - date(today.year, 1, 1)).days + 1
        return '1Day', max(10, days if crypto else round(days * 252 / 365))
    if rng not in _FIXED:
        raise ValueError('range is one of ' + ', '.join(RANGES))
    return _FIXED[rng][0 if crypto else 1]


def _block(status: str, source: str, as_of=None, **extra) -> dict:
    return {'status': status, 'source': source, 'as_of': as_of, **extra}


def _epoch(at) -> int | None:
    if isinstance(at, (int, float)):
        return int(at)
    try:
        dt = datetime.fromisoformat(str(at).replace('Z', '+00:00'))
    except ValueError:
        return None
    return int((dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp())


def _same(a, b) -> bool:
    return base(str(a or '')) == base(str(b or ''))


def markers(fills: list[dict], symbol: str, t0: int | None, t1: int | None) -> list[dict]:
    """The fills of ``symbol`` with ``t0`` <= t <= ``t1`` as chart markers, oldest first."""
    pos, out = 0.0, []
    rows = [(_epoch(f.get('at')), f) for f in fills or [] if isinstance(f, dict) and _same(f.get('symbol'), symbol)]
    for t, f in sorted((r for r in rows if r[0] is not None), key=lambda r: r[0]):
        side = str(f.get('side') or '').lower()
        try:
            qty, price = float(f.get('qty')), float(f.get('price'))
        except (TypeError, ValueError):
            continue
        signed = qty if side == 'buy' else -qty
        kind = 'entry' if abs(pos + signed) > abs(pos) + 1e-12 else 'exit'
        pos += signed
        if (t0 is None or t >= t0) and (t1 is None or t <= t1):
            out.append({'t': t, 'kind': kind, 'side': side, 'qty': qty, 'price': price,
                        'order_ref': f.get('order_id') or f.get('id')})
    return out


def levels(ideas_doc: dict | None, symbol: str, bars: list[dict], marks: list[dict]) -> dict:
    """``{stop, target, fair_value, status, source, as_of, idea_id}`` from the newest Alpaca idea on ``symbol``."""
    src = 'AI-ideas sleeve (lab/analyst.py ideas: stop_pct, target_pct)'
    empty = {'stop': None, 'target': None, 'fair_value': None}
    ideas = (ideas_doc or {}).get('ideas') if isinstance(ideas_doc, dict) else None
    if ideas is None:
        return {**empty, **_block('not_served', src, why='no current ideas file')}
    idea = next((i for i in reversed(ideas) if isinstance(i, dict) and i.get('venue') == 'alpaca' and _same(i.get('symbol'), symbol)), None)
    if idea is None:
        return {**empty, **_block('ok', src, ideas_doc.get('at'), why='no idea on this symbol')}
    entries = [m for m in marks if m['kind'] == 'entry']
    t_idea = _epoch(ideas_doc.get('at'))
    ref = entries[-1]['price'] if entries else next((b['c'] for b in bars if t_idea is not None and b['t'] >= t_idea), None)
    if ref is None:
        return {**empty, **_block('not_served', src, ideas_doc.get('at'), idea_id=idea.get('id'), why='no reference price')}
    sign = -1 if idea.get('side') == 'short' else 1
    stop, target = idea.get('stop_pct'), idea.get('target_pct')
    return {'stop': round(ref * (1 - sign * stop / 100), 4) if stop else None,
            'target': round(ref * (1 + sign * target / 100), 4) if target else None, 'fair_value': None,
            **_block('ok', src, ideas_doc.get('at'), idea_id=idea.get('id'), reference=ref,
                     reference_basis='last entry fill' if entries else 'first bar after the idea')}


def catalysts(schedule: list[dict] | None, earnings: dict | None, symbol: str, t0: int | None, t1: int | None,
              crypto: bool) -> tuple[list[dict], dict]:
    """(rows, meta) of the macro releases and the next earnings date between ``t0`` and ``AHEAD_DAYS`` past ``t1``."""
    end = (t1 or 0) + AHEAD_DAYS * 86400
    rows, parts = [], []
    if schedule is None:
        parts.append('macro: failed')
    else:
        for r in schedule:
            t = _epoch(r.get('at'))
            if t is not None and int(r.get('importance') or 0) >= MIN_IMPORTANCE and (t0 is None or t >= t0) and t <= end:
                rows.append({'t': t, 'kind': 'macro', 'label': r.get('label') or r.get('key'), 'source_url': r.get('source_url')})
    if not crypto:
        e = earnings or {}
        rep = (e.get('reports') or {}).get(base(symbol)) if e.get('status') == 'ok' else None
        if rep and rep.get('date'):
            t = _epoch(rep['date'] + 'T00:00:00+00:00')
            if t is not None and t <= end:
                rows.append({'t': t, 'kind': 'earnings', 'label': 'Earnings' + (f" ({rep['timing']})" if rep.get('timing') else ''),
                             'confirmed': rep.get('confirmed')})
        elif e.get('status') != 'ok':
            parts.append('earnings: ' + str(e.get('status') or 'not_served'))
    rows.sort(key=lambda r: r['t'])
    status = 'failed' if schedule is None else 'ok'
    meta = _block(status, 'Official release calendars (lab/calendars/release_calendar.json); earnings: Nasdaq earnings calendar',
                  datetime.now(timezone.utc).isoformat(timespec='seconds'), gaps=parts,
                  kalshi='not_served: no symbol-to-market map')
    return rows, meta


def benchmark_symbol(symbol: str) -> str:
    if '/' in symbol:
        return 'ETH/USD' if base(symbol) == 'BTC' else 'BTC/USD'
    return 'QQQ' if symbol.upper() == 'SPY' else 'SPY'

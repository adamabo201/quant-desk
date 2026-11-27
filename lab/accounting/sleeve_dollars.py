"""Each sleeve's dollar line: allocation + realized + unrealized - fees = NAV in dollars (#3009 item 3).
Read-only and display only: nothing that orders, sizes, stops or
kills reads it.

The fill book keeps no history (``lab.accounting.fill_nav.value`` clears its trades at every valuation), so the line is
built from the ledger. A sleeve's fills are its ``fill_alloc`` rows (``split``, ``inferred`` and ``direct``): the
signed quantity it owns of each fill, at the fill's price, and its share of the fill's fee. Cost basis is the average
cost per symbol in fill order. A fill that reduces a position realizes ``qty x (price - average cost)``, signed for a
short. A fill that crosses zero closes the old side and opens the new one at the fill price. Unrealized is
``held x (mark - average cost)`` on the marks given, and a held symbol without a mark makes the line ``partial`` (its
unrealized part is left out and named, never zero). Fees are the fills' fees, reported where the ledger has them
(``fill_fees.fee_reported``), else estimated, and the line counts each basis.

``nav_usd = allocation + realized + unrealized - fees``. ``identity_gap`` is the difference from
``capital x fill_nav`` when both are given: served, never smoothed.
"""
from __future__ import annotations

import math
import sqlite3
from typing import Any

ATTRIBUTED = ('split', 'inferred', 'direct')  # fill_alloc statuses that name an owner (``ledger`` module doc)
QTY_EPS = 1e-9


def view(con: sqlite3.Connection | None, account_where: tuple[str, list] | None, fill_book: dict | None,
         equity=None, as_of: str | None = None) -> dict[str, Any]:
    """``/api/desk`` ``sleeve_dollars`` for one account: ``{as_of, sleeves: {name: dollar_line}, nav_usd_sum, equity,
    not_in_sleeves}``. Each sleeve with a fill book (``journal['fill_book']['sleeves']``) gets its line from its ledger
    fills since the book's inception, the book's marks, ``capital`` as its allocation and ``capital x nav`` for the
    identity gap. ``not_in_sleeves`` is equity less the sleeves' dollar NAV: the cash and positions no sleeve holds,
    plus any residual, named and never spread. An unreadable ledger is ``{error}``, never an empty line."""
    books = {n: b for n, b in ((fill_book or {}).get('sleeves') or {}).items() if isinstance(b, dict)}
    try:
        fills = sleeve_fills(con, account_where, {n: str(b.get('inception') or '') for n, b in books.items()}) \
            if con is not None and account_where is not None else {}
    except sqlite3.Error as e:
        return {'as_of': as_of, 'error': f'ledger unreadable ({type(e).__name__})'}
    lines = {n: dollar_line(fills.get(n, []), b.get('marks'), _num(b.get('capital')), _num(b.get('capital')), _num(b.get('nav')))
             for n, b in sorted(books.items()) if b.get('kind', 'shares') == 'shares'}
    navs = [x['nav_usd'] for x in lines.values()]
    total = None if not navs or any(v is None for v in navs) else round(sum(navs), 2)
    eq = _num(equity)
    return {'as_of': as_of, 'sleeves': lines, 'nav_usd_sum': total, 'equity': eq,
            'not_in_sleeves': None if total is None or eq is None else round(eq - total, 2),
            'basis': 'ledger fills (fill_alloc shares) since each fill book inception, average cost, the book marks'}


def _num(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def dollar_line(fills: list[dict], marks: dict | None = None, allocation: float | None = None,
                capital: float | None = None, fill_nav: float | None = None) -> dict[str, Any]:
    """The line for one sleeve from its ``fills`` (oldest first; each ``{symbol, qty, price, fee}``, ``qty`` signed: +
    bought, - sold) and ``marks`` ({symbol: price}). ``allocation``: the capital the sleeve was given (None: the line has
    no NAV, only its P&L parts). ``capital`` and ``fill_nav``: the fill book's, for ``identity_gap``. Pure; never raises."""
    pos: dict[str, float] = {}
    cost: dict[str, float] = {}  # average cost per unit of the open position
    realized = fees = 0.0
    used = 0
    for f in fills or []:
        sym, q, px = f.get('symbol'), _num(f.get('qty')), _num(f.get('price'))
        if not sym or q is None or px is None or abs(q) < QTY_EPS:
            continue
        used += 1
        fees += _num(f.get('fee')) or 0.0
        held = pos.get(sym, 0.0)
        if held == 0 or (held > 0) == (q > 0):  # opens or adds: a new average cost
            new = held + q
            cost[sym] = (cost.get(sym, 0.0) * abs(held) + px * abs(q)) / abs(new)
            pos[sym] = new
            continue
        closed = min(abs(q), abs(held))  # reduces: realize on the closed part at the average cost
        realized += closed * (px - cost[sym]) * (1 if held > 0 else -1)
        left = q + (closed if q < 0 else -closed)  # what is left of the fill after closing (crosses zero)
        pos[sym] = held + (q - left)
        if abs(pos[sym]) < QTY_EPS:
            pos.pop(sym)
            cost.pop(sym, None)
        if abs(left) >= QTY_EPS:
            pos[sym], cost[sym] = left, px
    marks = marks or {}
    unrealized, unmarked = 0.0, []
    for sym, q in sorted(pos.items()):
        m = _num(marks.get(sym))
        if m is None:
            unmarked.append(sym)
            continue
        unrealized += q * (m - cost[sym])
    out: dict[str, Any] = {
        'allocation': None if allocation is None else round(allocation, 2), 'realized': round(realized, 2),
        'unrealized': round(unrealized, 2), 'fees': round(fees, 2), 'fills': used,
        'held': {s: round(q, 9) for s, q in sorted(pos.items())},
        'status': 'partial' if unmarked else 'ok', 'unmarked': unmarked}
    nav = None if allocation is None else allocation + realized + unrealized - fees
    out['nav_usd'] = None if nav is None or unmarked else round(nav, 2)
    cap, idx = _num(capital), _num(fill_nav)
    book = None if cap is None or idx is None else cap * idx
    out['identity_gap'] = None if book is None or out['nav_usd'] is None else round(out['nav_usd'] - book, 2)
    return out


def sleeve_fills(con: sqlite3.Connection, account_where: tuple[str, list],
                 since: dict[str, str] | None = None) -> dict[str, list[dict]]:
    """``{sleeve: [{symbol, qty, price, fee, at}]}`` from the ledger's ``fill_alloc`` (``ATTRIBUTED`` rows), oldest first,
    for the fills ``account_where`` selects (``ledger._where``). The fee is the fill's reported fee where ``fill_fees``
    has one, else its estimate, times the sleeve's share of the fill. ``since`` ({sleeve: ISO time}) keeps each
    sleeve's fills at or after its fill book's inception, so an archived epoch's trades never enter today's line."""
    where, params = account_where
    try:
        con.execute('SELECT 1 FROM fill_fees LIMIT 1')
        fee = 'COALESCE(ff.fee_reported, f.fee)'
        join = 'LEFT JOIN fill_fees ff ON ff.fill_id = f.id'
    except sqlite3.Error:  # a ledger from before the fee join
        fee, join = 'f.fee', ''
    rows = con.execute(
        f'SELECT a.strategy, f.symbol, a.qty, f.price, {fee} * ABS(a.frac) AS fee, f.at FROM fill_alloc a '
        f'JOIN fills f ON f.id = a.fill_id {join} '
        f"WHERE a.status IN ({','.join('?' * len(ATTRIBUTED))}) AND {where} ORDER BY f.at, f.id",
        [*ATTRIBUTED, *params]).fetchall()
    out: dict[str, list[dict]] = {}
    for strategy, symbol, qty, price, f_fee, at in rows:
        if since and since.get(strategy) and str(at) < str(since[strategy]):
            continue
        out.setdefault(strategy, []).append({'symbol': symbol, 'qty': qty, 'price': price, 'fee': f_fee, 'at': at})
    return out

"""Polymarket shadow book: the Polymarket leg each Kalshi-Polymarket parity signal would send. NO ORDER IS SENT.

Polymarket is data only (ADR 0026: no demo venue, so order code waits for a study PASS, a forward shadow, the
real-money preconditions and the owner's go). This module is the forward shadow of the parity scanner
(``lab.scanners.engine.scan_probability_parity``): for every parity signal it records the Polymarket order the desk
would have sent beside the Kalshi leg, then settles it when the Polymarket market resolves, so the pair's locked edge
can be checked against what the two venues actually paid.

One row per parity signal (``poly_shadow_orders``):

* the leg: the outcome token (``clobTokenIds`` from gamma), side (``yes`` or ``no``), a limit at the live ask the
  scanner priced (YES at gamma ``bestAsk``, NO at 1 - ``bestBid``), size one share, the same as the signal's one Kalshi
  contract;
* ``depth_at_limit``: shares offered at or below the limit on the CLOB book of that token when the signal was
  recorded; NULL with ``book_error`` when the book could not be read (never a silent zero);
* ``fee``: the market's own taker fee, ``feeSchedule.rate x p x (1 - p)`` per share when ``feesEnabled``, else 0;
* settlement: the gamma market's ``outcomePrices`` once it is closed (1, 0 or a 0.5 split); ``pnl`` is the leg's,
  ``pair_pnl`` adds the Kalshi leg's own settled P&L from ``signals`` (NULL until both venues have paid, and for a
  voided Kalshi market). A failed settle read is kept on the row as ``settle_error``.

Network calls take an injectable ``get(url) -> json``; tests use fixtures and never touch the network.
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request

from lab.predmarkets.event_match import CLOB, GAMMA
from lab.core.clock import now_iso as _now

SIZE = 1.0  # shares: the parity signal is one Kalshi contract, so the Polymarket leg is one share


def _http_get(url: str):
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})  # gamma refuses urllib's default agent
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


def schema(con) -> None:
    con.execute('''CREATE TABLE IF NOT EXISTS poly_shadow_orders(key TEXT PRIMARY KEY, signal_id TEXT, kalshi_ticker TEXT,
        direction TEXT, poly_slug TEXT, poly_token_id TEXT, side TEXT, limit_price REAL, size REAL, depth_at_limit REAL,
        book_error TEXT, fee REAL, fee_rate REAL, recorded_at TEXT, settles_at TEXT, outcome REAL, pnl REAL, pair_pnl REAL,
        settled_at TEXT, checked_at TEXT, settle_error TEXT)''')


def _list(value) -> list:
    """gamma serves ``outcomes``, ``outcomePrices`` and ``clobTokenIds`` as JSON strings."""
    if isinstance(value, list):
        return value
    try:
        out = json.loads(value or '[]')
    except (TypeError, ValueError):
        return []
    return out if isinstance(out, list) else []


def _index(market: dict, side: str) -> int:
    """Index of the YES or NO outcome in the market's outcome list (``['Yes', 'No']`` unless named otherwise)."""
    names = [str(o).strip().lower() for o in _list(market.get('outcomes'))]
    return names.index(side) if side in names else (0 if side == 'yes' else 1)


def taker_fee(market: dict, price: float, size: float = SIZE) -> tuple[float, float]:
    """(fee in dollars, rate): the market's own schedule, ``rate x p x (1 - p)`` per share, 0 when fees are off."""
    if not market.get('feesEnabled'):
        return 0.0, 0.0
    rate = float((market.get('feeSchedule') or {}).get('rate') or 0.0)
    return round(rate * price * (1 - price) * size, 6), rate


def depth(book: dict, limit: float) -> float:
    """Shares offered at or below ``limit`` on a CLOB book (``asks`` of ``{price, size}`` strings)."""
    return round(sum(float(a['size']) for a in book.get('asks') or [] if float(a['price']) <= limit + 1e-9), 4)


def record(con, signal: dict, market: dict, get=None, now: str | None = None) -> dict | None:
    """Record the Polymarket leg of one parity signal (the row ``engine._record`` returned) against the gamma
    ``market`` the scanner priced. Returns the row, or None for a signal that is not a parity pair."""
    schema(con)
    meta = signal['meta'] if isinstance(signal['meta'], dict) else json.loads(signal['meta'] or '{}')
    direction = meta.get('direction')
    if direction == 'kalshi_yes_poly_no':
        side, limit = 'no', float(meta['poly_no_ask'])
    elif direction == 'poly_yes_kalshi_no':
        side, limit = 'yes', float(meta['poly_ask'])
    else:
        return None
    tokens = _list(market.get('clobTokenIds'))
    i = _index(market, side)
    token = str(tokens[i]) if i < len(tokens) else None
    shares, book_error = None, None
    if token is None:
        book_error = 'no clobTokenIds on the gamma market'
    else:
        try:
            shares = depth((get or _http_get)(f'{CLOB}/book?token_id={urllib.parse.quote(token)}'), limit)
        except Exception as e:  # noqa: BLE001 - shown on the row, never a silent zero
            book_error = f'book unavailable: {type(e).__name__}'
    fee, rate = taker_fee(market, limit)
    row = {'key': signal['id'], 'signal_id': signal['id'], 'kalshi_ticker': signal['market'], 'direction': direction,
           'poly_slug': meta.get('poly_slug'), 'poly_token_id': token, 'side': side, 'limit_price': round(limit, 4),
           'size': SIZE, 'depth_at_limit': shares, 'book_error': book_error, 'fee': fee, 'fee_rate': rate,
           'recorded_at': now or _now(), 'settles_at': market.get('endDate') or signal.get('close_at')}
    con.execute('INSERT OR IGNORE INTO poly_shadow_orders(key,signal_id,kalshi_ticker,direction,poly_slug,poly_token_id,side,'
                'limit_price,size,depth_at_limit,book_error,fee,fee_rate,recorded_at,settles_at) VALUES(:key,:signal_id,'
                ':kalshi_ticker,:direction,:poly_slug,:poly_token_id,:side,:limit_price,:size,:depth_at_limit,:book_error,'
                ':fee,:fee_rate,:recorded_at,:settles_at)', row)
    return row


def resolution(market: dict) -> list[float] | None:
    """The payout per outcome of a closed gamma market (``[1, 0]``, ``[0, 1]`` or ``[0.5, 0.5]``), else None."""
    if not market.get('closed'):
        return None
    try:
        prices = [float(p) for p in _list(market.get('outcomePrices'))]
    except (TypeError, ValueError):
        return None
    if len(prices) != 2 or any(p not in (0.0, 0.5, 1.0) for p in prices) or sum(prices) != 1.0:
        return None  # closed but not yet resolved: the prices are still a quote
    return prices


def settle(con, get=None, now: str | None = None) -> dict:
    """Settle legs whose Polymarket market has resolved, then pair each with its Kalshi leg once that has settled.
    Reads gamma only for legs past ``settles_at``; a failed read is kept on the row (``settle_error``)."""
    schema(con)
    now, get = now or _now(), get or _http_get
    settled, failed = 0, 0
    for r in con.execute('SELECT * FROM poly_shadow_orders WHERE settled_at IS NULL AND settles_at <= ?', (now,)).fetchall():
        try:
            found = get(f'{GAMMA}/markets?slug={urllib.parse.quote(r["poly_slug"] or "")}')
            if not found:
                raise LookupError('market not served')
            market = found[0]
            pays = resolution(market)
            error = None
        except Exception as e:  # noqa: BLE001 - kept on the row and counted, never a silent skip
            pays, error = None, f'{type(e).__name__}: {e}'[:160]
            failed += 1
        if pays is None:
            con.execute('UPDATE poly_shadow_orders SET checked_at=?, settle_error=? WHERE key=?', (now, error, r['key']))
            continue
        outcome = pays[_index(market, r['side'])]
        pnl = round(r['size'] * (outcome - r['limit_price']) - r['fee'], 6)
        con.execute('UPDATE poly_shadow_orders SET outcome=?, pnl=?, settled_at=?, checked_at=?, settle_error=NULL WHERE key=?',
                    (outcome, pnl, now, now, r['key']))
        settled += 1
    paired = 0
    for r in con.execute('SELECT p.key, p.pnl, p.size, s.pnl AS k_pnl FROM poly_shadow_orders p JOIN signals s ON s.id=p.signal_id '
                         'WHERE p.settled_at IS NOT NULL AND p.pair_pnl IS NULL AND s.resolved_at IS NOT NULL '
                         'AND s.pnl IS NOT NULL').fetchall():
        con.execute('UPDATE poly_shadow_orders SET pair_pnl=? WHERE key=?', (round(r['pnl'] + r['size'] * r['k_pnl'], 6), r['key']))
        paired += 1
    return {'settled': settled, 'paired': paired, 'failed': failed}


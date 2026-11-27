"""The trading journal: realized P&L on a calendar, one cell per day, and each day's trades and fills
(GET /api/journal, the terminal's Journal page; docs/product/ui-spec.md "Journal").

Built only from records the desk already keeps; nothing here calls a venue:

* Alpaca paper (strategy and explore accounts), Kalshi demo and Bybit demo spot (where the crypto sleeves trade, ADR 0010):
  the ledger's FIFO round trips (``lab.accounting.ledger.match``, one account at a time, so two accounts never net). A
  trip's P&L is booked on the day it closed, fees included. Bybit spot and Bybit perps are one Bybit demo account, so
  they share its label (and its equity bridge); the spot rows are the ledger's, the perps rows the perps fill log's.
* OKX and Bybit demo perps: their fill logs (``lab.trading.perps.fills_log``), FIFO-matched here per (venue, contract) the same
  way. With ``PERPS_FUNDING_READ=1`` the funding each venue reports (``lab.trading.perps.record_funding``) is added to the
  round trips open at each payment (``add_funding``); a venue whose funding was not read is a named source and its
  trips are price P&L minus trading fees.

A day's ``pnl`` is realized P&L only: an open position's mark-to-market is not in it (the Desk's day P&L is). Closes
with no entry in the records (positions opened before the ledger started) have no P&L and are counted apart
(``unmatched``). Every part that cannot be read is named in ``sources`` with its reason, never dropped silently.
"""
from __future__ import annotations

import os
import re
import threading
import time
from collections import defaultdict, deque
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

DUST = 1e-9
TZ = 'UTC'
TZS = ('UTC', 'Asia/Jerusalem', 'America/New_York')  # the days a calendar may be cut in (``tz``)
NOTE = ('Realized P&L of closed positions (FIFO, fees included, perps funding where it was read), booked on the day each '
        'position closed. Open positions are not included.')
ACCOUNT_LABELS = {'alpaca:strategy': 'Alpaca paper', 'alpaca:explore': 'Alpaca explore', 'kalshi:demo': 'Kalshi demo',
                  'bybit:demo': 'Bybit demo', 'okx': 'OKX demo', 'bybit': 'Bybit demo'}
PERPS_SCAN = 20000           # perps fill-log rows read per venue (the logs grow by a few rows a day)
FEE_CURRENCIES = {None, '', 'USDT', 'USD', 'USDC'}  # a perps fee in another currency is not subtracted (and is named)
_MONTH = re.compile(r'^\d{4}-(0[1-9]|1[0-2])$')
_DAY = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_CACHE: dict = {'key': None, 'value': None}
_LOCK = threading.Lock()


def _when(stamp) -> datetime | None:
    """An ISO time as an aware UTC instant (a naive time is UTC); None when it does not parse."""
    if not isinstance(stamp, str) or not stamp:
        return None
    try:
        t = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
    except ValueError:
        return None
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def day_of(stamp, tz: str = TZ) -> str | None:
    t = _when(stamp)
    return (t if tz == 'UTC' else t.astimezone(ZoneInfo(tz))).date().isoformat() if t else None


def parse_tz(value: str | None) -> str:
    if value is None:
        return TZ
    if value not in TZS:
        raise ValueError(f"tz is one of {', '.join(TZS)}")
    return value


def _num(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and abs(x) != float('inf') else None


# ------------------------------------------------------------------ sources

def _ledger_records() -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    """(trades, unmatched closes, fills, sources) from the ledger's four accounts."""
    from lab.accounting import ledger
    trades, unmatched, fills, sources = [], [], [], []
    try:
        con = ledger._db()
    except Exception as e:  # noqa: BLE001 - a missing or unreadable ledger is a named source, not a failed page
        return [], [], [], [{'name': 'ledger', 'status': 'unavailable', 'reason': f'{type(e).__name__}: {str(e)[:120]}'}]
    try:
        for account in (ledger.STRATEGY, ledger.EXPLORE, ledger.KALSHI_DEMO, ledger.BYBIT_DEMO):
            label = ACCOUNT_LABELS[account]
            try:
                m = ledger.match(con, account)
                where, params = ledger._where(con, ledger._books(account))
                rows = [dict(r) for r in con.execute(f'SELECT {ledger.FILL_COLS} FROM fills f WHERE {where}', params)]
            except Exception as e:  # noqa: BLE001 - one account failing keeps the others
                sources.append({'name': label, 'status': 'failed', 'reason': f'{type(e).__name__}: {str(e)[:120]}'})
                continue
            ids = [i for t in m['closed'] for i in (t.get('entry_fill'), t.get('exit_fill')) if i]
            why = _fill_why(con, ids)
            for t in m['closed']:
                trades.append(_trade(account, label, t, why))
            for u in m['unmatched']:
                unmatched.append({'account': account, 'account_label': label, 'venue': u['venue'], 'symbol': u['symbol'],
                                  'qty': u['qty'], 'closed_at': u['closed_at'], 'reason': u.get('reason')})
            for f in rows:
                fills.append({'account': account, 'account_label': label, 'venue': f['venue'], 'symbol': f['symbol'],
                              'side': f['side'], 'qty': f['qty'], 'price': f['price'], 'fee': f['fee'], 'at': f['at'],
                              'tag': f['tag'], 'id': f['id']})
            sources.append({'name': label, 'status': 'ok', 'trades': len(m['closed']), 'fills': len(rows)})
    finally:
        con.close()
    return trades, unmatched, fills, sources


def _fill_why(con, ids: list[str]) -> dict:
    """``{fill_id: lab.accounting.ledger.fill_sleeves row}``: each fill's sleeve by the one rule (``ledger.fill_sleeve``,
    #3007), its order id, the path that sent its order (``fill_meta.split_path``: ``intraday_stop``, ``crypto_session``,
    ``equity_session`` or ``reconcile``) and its client order id (the key of its line in ``fill_splits.jsonl``, which
    ``lab.desk.journal_positions`` reads for the exit evidence). A ledger that cannot be read gives nothing: the trade
    then keeps only its book."""
    from lab.accounting import ledger
    try:
        return ledger.fill_sleeves(con, ids)
    except Exception:  # noqa: BLE001 - an unreadable attribution keeps the trades as they are
        return {}


def _named(entry: dict, exit_: dict) -> tuple[str | None, str]:
    """(sleeve, attribution) of a round trip: the sleeve whose fill opened it, else the one whose fill closed it, else
    the opening fill's label (``ledger.UNOWNED``)."""
    for leg in (entry, exit_):
        if leg.get('sleeve'):
            return leg['sleeve'], leg['attribution']
    return None, entry.get('attribution') or exit_.get('attribution') or 'unattributed'


def _trade(account: str, label: str, t: dict, why: dict | None = None) -> dict:
    """One closed trade for the Journal; ``sleeve`` and ``attribution`` by ``_named``, ``entry_order``/``exit_order`` the
    order ids of its fills and ``exit_path``/``exit_cid`` the path and client order id of the closing order
    (``_fill_why``), None when not recorded."""
    why = why or {}
    entry, exit_ = why.get(t.get('entry_fill')) or {}, why.get(t.get('exit_fill')) or {}
    sleeve, attribution = _named(entry, exit_)
    return {'account': account, 'account_label': label, 'venue': t['venue'], 'symbol': t['symbol'], 'tag': t.get('tag'),
            'direction': t['direction'], 'qty': t['qty'], 'entry_price': t.get('entry_price'), 'exit_price': t.get('exit_price'),
            'opened_at': t.get('opened_at'), 'closed_at': t.get('closed_at'), 'gross': t.get('gross'), 'fees': t.get('fees'),
            'pnl': t.get('pnl'), 'exit': t.get('exit'), 'sleeve': sleeve, 'attribution': attribution,
            'entry_order': entry.get('order_id'), 'exit_order': exit_.get('order_id'), 'exit_path': exit_.get('path'),
            'exit_cid': exit_.get('client_order_id'),
            'legs': [{'id': t[k], 'qty': t['qty'], 'role': role} for k, role in (('entry_fill', 'entry'), ('exit_fill', 'exit')) if t.get(k)]}


def match_perps(rows: list[dict], venue: str) -> tuple[list[dict], list[dict], list[str]]:
    """FIFO round trips of one perps venue's fill-log rows, per contract: (trades, unmatched closes, notes). A fill
    whose size in coins is unknown cannot be priced as P&L: it is skipped and named in ``notes``. Perps carry no
    "close" flag, so a fill that outlasts the opposite lots opens a lot on its own side (a flip)."""
    from lab.accounting import ledger
    label = ACCOUNT_LABELS.get(venue, venue)
    lots: dict[str, deque] = defaultdict(deque)
    trades, notes, seq = [], [], 0
    other_fee = 0
    rows = sorted((r for r in rows if r.get('fill_id')), key=lambda r: (str(r.get('ts') or r.get('at') or ''), str(r['fill_id'])))
    for r in rows:
        qty, price = _num(r.get('coins')), _num(r.get('price'))
        symbol = r.get('ticker') or r.get('symbol')
        if not qty or price is None or r.get('side') not in ('buy', 'sell'):
            notes.append(f"fill {r['fill_id']} has no size in coins or no price; left out of P&L")
            continue
        at = r.get('ts') or r.get('at')
        fee = _num(r.get('fee')) or 0.0
        if r.get('fee_currency') not in FEE_CURRENCIES:
            other_fee += 1
            fee = 0.0
        fee_per, sign = fee / qty, (1 if r['side'] == 'buy' else -1)
        book = lots[symbol]
        while qty > DUST and book and book[0]['sign'] != sign:
            lot = book[0]
            q = min(qty, lot['qty'])
            gross = (price - lot['price']) * q * lot['sign']
            fees = (lot['fee_per'] + fee_per) * q
            named = ledger.fill_sleeve([(lot['alpha'], 1.0, 'direct')] if lot['alpha'] else None)
            trades.append({'account': venue, 'account_label': label, 'venue': venue, 'symbol': symbol, 'tag': lot['alpha'],
                           'direction': 'long' if lot['sign'] > 0 else 'short', 'qty': q, 'entry_price': lot['price'],
                           'exit_price': price, 'opened_at': lot['at'], 'closed_at': at, 'gross': gross, 'fees': fees,
                           'pnl': gross - fees, 'exit': 'fill', 'perps_reason': r.get('reason'), 'sleeve': named['sleeve'],
                           'attribution': named['attribution'], 'entry_order': lot['order'], 'exit_order': r.get('order_id')})
            lot['qty'] -= q
            qty -= q
            if lot['qty'] <= DUST:
                book.popleft()
        if qty > DUST:
            seq += 1
            book.append({'sign': sign, 'qty': qty, 'price': price, 'fee_per': fee_per, 'at': at, 'seq': seq,
                         'alpha': r.get('alpha'), 'order': r.get('order_id')})
    if other_fee:
        notes.append(f'{other_fee} fee(s) not in USD terms were not subtracted')
    return trades, [], notes


def add_funding(trades: list[dict], payments: list[dict], covered_from: str | None, why: str | None) -> None:
    """Add each funding payment (``lab.trading.perps.record_funding`` rows, positive = received) to the perps round
    trips of its contract open at its time (``opened_at`` < ts <= ``closed_at``), split by their size; the trip's
    ``pnl`` includes it. A trip opened before ``covered_from`` (or with no funding read, ``why``) gets ``funding`` None
    and ``funding_basis`` naming why; one inside the coverage gets its sum (0.0 when none fell in its window)."""
    start = _when(covered_from) if covered_from else None
    for t in trades:
        opened = _when(t.get('opened_at'))
        ok = why is None and start is not None and opened is not None and opened >= start
        t['funding'], t['funding_basis'] = (0.0, 'read') if ok else (None, why or f'funding read only from {covered_from}')
    by_symbol: dict = defaultdict(list)
    for t in trades:
        by_symbol[t.get('symbol')].append(t)
    for p in payments:
        at, amount = _when(p.get('ts')), _num(p.get('amount'))
        if at is None or amount is None:
            continue
        open_ = [t for t in by_symbol.get(p.get('ticker'), [])
                 if _when(t.get('opened_at')) and _when(t.get('closed_at')) and _when(t['opened_at']) < at <= _when(t['closed_at'])]
        size = sum(_num(t.get('qty')) or 0.0 for t in open_)
        for t in open_:
            if t['funding'] is None or not size:
                continue
            share = amount * (_num(t.get('qty')) or 0.0) / size
            t['funding'] += share
            t['pnl'] = (t.get('pnl') or 0.0) + share


def _funding_source(perps, vid: str, label: str) -> tuple[list[dict], str | None, str | None, dict]:
    """(payments, covered_from, why not read, source row) for one perps venue's funding."""
    name = f'{label} funding'
    status = perps.funding_status(vid)
    if status is None:
        why = 'funding not read (PERPS_FUNDING_READ is off)' if not perps.funding_read_enabled() else 'funding not read yet'
        return [], None, why, {'name': name, 'status': 'unavailable', 'reason': why}
    try:
        rows = perps._read(perps.funding_log(vid), last=perps.FUNDING_SCAN)
    except Exception as e:  # noqa: BLE001
        why = f'funding log not read: {type(e).__name__}'
        return [], None, why, {'name': name, 'status': 'failed', 'reason': why}
    if not status.get('ok'):
        why = f"funding not read since {status.get('last_ok') or 'it started'}: {status.get('error')}"
        return rows, None, why, {'name': name, 'status': 'failed', 'reason': why, 'as_of': status.get('at')}
    return rows, status.get('covered_from'), None, {'name': name, 'status': 'ok', 'payments': len(rows),
                                                     'covered_from': status.get('covered_from'), 'as_of': status.get('at')}


def _perps_records() -> tuple[list[dict], list[dict], list[dict]]:
    """(trades, fills, sources) from every perps venue's fill log, funding added (``add_funding``)."""
    from lab.trading import perps
    trades, fills, sources = [], [], []
    for vid in perps.VENUES:
        label = ACCOUNT_LABELS.get(vid, vid)
        try:
            rows = perps._read(perps.fills_log(vid), last=PERPS_SCAN)
        except Exception as e:  # noqa: BLE001
            sources.append({'name': label, 'status': 'failed', 'reason': f'{type(e).__name__}: {str(e)[:120]}'})
            continue
        if not rows:
            continue
        t, _, notes = match_perps(rows, vid)
        payments, covered, why, funding_src = _funding_source(perps, vid, label)
        add_funding(t, payments, covered, why)
        sources.append(funding_src)
        trades += t
        for r in rows:
            if not r.get('fill_id'):
                continue
            coins = _num(r.get('coins'))
            fills.append({'account': vid, 'account_label': label, 'venue': vid, 'symbol': r.get('ticker') or r.get('symbol'),
                          'side': r.get('side'), 'qty': coins if coins else r.get('contracts'), 'price': r.get('price'),
                          'fee': r.get('fee'), 'at': r.get('ts') or r.get('at'), 'tag': r.get('alpha'), 'id': r['fill_id'],
                          'alpha': r.get('alpha'), 'owners': r.get('owners'), 'order_id': r.get('order_id')})
        sources.append({'name': label, 'status': 'ok', 'trades': len(t), 'fills': len(rows),
                        **({'note': '; '.join(notes[:3])} if notes else {})})
    return trades, fills, sources


def _stamp() -> tuple:
    """Changes whenever any file the journal reads changes (size and mtime): the ledger, the split records and the perps
    fill logs."""
    from lab.trading import perps
    from lab.accounting import fill_nav, ledger
    paths = [ledger.DB, ledger.DB.parent / fill_nav.SPLITS, *(perps.fills_log(v) for v in perps.VENUES),
             *(perps.funding_status_path(v) for v in perps.VENUES)]
    out = []
    for p in paths:
        try:
            s = os.stat(p)
            out.append((str(p), s.st_size, s.st_mtime_ns))
        except OSError:
            out.append((str(p), None, None))
    return tuple(out)


def by_closing_order(trades: list[dict]) -> list[dict]:
    """One row per position closed: the FIFO lots one order closed in the same minute join (shares, fees and profit
    summed, prices weighted by quantity), as on Trades (terminal/static/desk-model.js ``closedPositions``). Counted per
    lot, an 18-share sale was 18 trades in the day's count, the win rate and the expectancy."""
    groups: dict[tuple, dict] = {}
    for t in trades:
        key = (t.get('account'), t.get('venue'), t.get('symbol'), t.get('direction'), t.get('tag'), t.get('sleeve'),
               t.get('exit'), t.get('exit_path'), t.get('exit_cid'), str(t.get('closed_at') or '')[:16])
        g = groups.get(key)
        if g is None:
            groups[key] = dict(t, legs=[dict(leg) for leg in t.get('legs') or []])
            continue
        q0, q1 = g.get('qty') or 0, t.get('qty') or 0
        for price in ('entry_price', 'exit_price'):
            a, b = g.get(price), t.get(price)
            g[price] = (a * q0 + b * q1) / (q0 + q1) if a is not None and b is not None and q0 + q1 else a if b is None else b
        for field in ('qty', 'gross', 'fees', 'pnl'):
            g[field] = (g.get(field) or 0) + (t.get(field) or 0)
        for leg in t.get('legs') or []:
            mine = next((x for x in g.setdefault('legs', []) if x['id'] == leg['id'] and x['role'] == leg['role']), None)
            if mine is None:
                g['legs'].append(dict(leg))
            else:
                mine['qty'] += leg['qty']
        g['opened_at'] = min((x for x in (g.get('opened_at'), t.get('opened_at')) if x), default=None, key=str)
        g['closed_at'] = max((x for x in (g.get('closed_at'), t.get('closed_at')) if x), default=None, key=str)
    return list(groups.values())


def records() -> dict:
    """``{trades, unmatched, fills, sources}``: every closed trade, unmatched close and fill the desk records. The FIFO
    replay reads the whole history, so the answer is kept until a source file changes."""
    key = _stamp()
    with _LOCK:
        if _CACHE['key'] == key:
            return _CACHE['value']
    from lab.accounting import ledger
    trades, unmatched, fills, sources = _ledger_records()
    p_trades, p_fills, p_sources = _perps_records()
    # each fill's sleeve by the one rule (#3007), as the Trades column names it; the perps owners only feed the rule
    fills = [{k: v for k, v in f.items() if k not in ('alpha', 'owners')} for f in ledger.sleeve_fields(fills + p_fills)]
    value = {'trades': by_closing_order(trades + p_trades), 'unmatched': unmatched, 'fills': fills, 'sources': sources + p_sources}
    with _LOCK:
        _CACHE.update(key=key, value=value)
    return value


# ------------------------------------------------------------------ views

def _blank() -> dict:
    return {'pnl': 0.0, 'fees': 0.0, 'trades': 0, 'wins': 0, 'losses': 0, 'fills': 0, 'unmatched': 0, 'by_account': {}}


def _add(cell: dict, t: dict) -> None:
    pnl = t.get('pnl') or 0.0
    cell['pnl'] += pnl
    cell['fees'] += t.get('fees') or 0.0
    cell['trades'] += 1
    cell['wins'] += pnl > 0
    cell['losses'] += pnl < 0
    cell['by_account'][t['account_label']] = cell['by_account'].get(t['account_label'], 0.0) + pnl


def _rounded(cell: dict) -> dict:
    return {**cell, 'pnl': round(cell['pnl'], 2), 'fees': round(cell['fees'], 2),
            'by_account': {k: round(v, 2) for k, v in sorted(cell['by_account'].items())}}


def _days(rec: dict, tz: str = TZ) -> dict[str, dict]:
    days: dict[str, dict] = defaultdict(_blank)
    for t in rec['trades']:
        d = day_of(t.get('closed_at'), tz)
        if d:
            _add(days[d], t)
    for f in rec['fills']:
        d = day_of(f.get('at'), tz)
        if d:
            days[d]['fills'] += 1
    for u in rec['unmatched']:
        d = day_of(u.get('closed_at'), tz)
        if d:
            days[d]['unmatched'] += 1
    return days


def parse_month(value: str | None, now: datetime) -> str:
    if value is None:
        return now.strftime('%Y-%m')
    if not _MONTH.match(value):
        raise ValueError('month is YYYY-MM')
    return value


def parse_day(value: str) -> str:
    if not _DAY.match(value or ''):
        raise ValueError('day is YYYY-MM-DD')
    date.fromisoformat(value)  # a calendar date, not just its shape
    return value


# ------------------------------------------------------------------ trade quality

def bar_symbol(t: dict) -> str | None:
    """The ``lab.data.loaders`` cache name of a trade's daily bars: the coin's ``X/USD`` for perps and Alpaca crypto, the
    listing for Alpaca shares; None for Kalshi (an event contract has no bars here) or an unknown coin."""
    from lab.data import loaders as data
    venue, sym = t.get('venue'), str(t.get('symbol') or '').upper()
    if venue == 'kalshi' or not sym:
        return None
    if venue != 'alpaca' or '/' in sym or sym.endswith('USD'):
        m = re.match(r'[A-Z0-9]+?(?=[-/:]|USDT?$|$)', sym)
        coin = f'{m.group(0)}/USD' if m else None
        return coin if coin in data.CRYPTO else None
    return sym


def _bars(symbol: str, cache: dict):
    """The cached daily bars of ``symbol`` (``lab.data.loaders``'s parquet, read as it is: never fetched here), or None."""
    if symbol not in cache:
        try:
            import pandas as pd
            from lab.data import loaders as data
            path = data.CACHE / (symbol.replace('/', '-').replace(':', '-') + '.parquet')
            cache[symbol] = pd.read_parquet(path) if path.exists() else None
        except Exception:  # noqa: BLE001 - no bars is no excursion, never a failed page
            cache[symbol] = None
    return cache[symbol]


def excursion(t: dict, cache: dict) -> tuple[float, float] | None:
    """(MAE, MFE) of one trade as fractions of its entry price: the worst and best move against and for it over the
    daily bars from the day it opened to the day it closed. A daily bar spans the whole day, so for a trade held part
    of a day this is an outer bound. None without an entry price, an open time or bars covering those days."""
    sym, entry = bar_symbol(t), _num(t.get('entry_price'))
    opened, closed = _when(t.get('opened_at')), _when(t.get('closed_at'))
    if not sym or not entry or not opened or not closed:
        return None
    df = _bars(sym, cache)
    if df is None or not len(df) or 'high' not in df or 'low' not in df:
        return None
    try:
        idx = df.index.tz_convert(None) if getattr(df.index, 'tz', None) is not None else df.index
        span = df[(idx.normalize() >= opened.date().isoformat()) & (idx.normalize() <= closed.date().isoformat())]
    except Exception:  # noqa: BLE001
        return None
    if not len(span):
        return None
    hi, lo = float(span['high'].max()), float(span['low'].min())
    if t.get('direction') == 'short':
        return min(0.0, (entry - hi) / entry), max(0.0, (entry - lo) / entry)
    return min(0.0, (lo - entry) / entry), max(0.0, (hi - entry) / entry)


def _median(xs: list[float]) -> float | None:
    xs = sorted(xs)
    if not xs:
        return None
    mid = len(xs) // 2
    return xs[mid] if len(xs) % 2 else (xs[mid - 1] + xs[mid]) / 2


def quality(trades: list[dict], cache: dict | None = None) -> dict:
    """The trade-quality strip over closed trades: profit factor (gross wins over gross losses), average win and
    average loss, expectancy (mean P&L per trade) and the median MAE and MFE of the trades that have bars
    (``excursions`` of ``trades`` counted)."""
    cache = {} if cache is None else cache
    pnls = [t['pnl'] for t in trades if isinstance(t.get('pnl'), (int, float))]
    wins, losses = [p for p in pnls if p > 0], [p for p in pnls if p < 0]
    ex = [e for e in (excursion(t, cache) for t in trades) if e]
    r = lambda v, n=2: round(v, n) if v is not None else None  # noqa: E731
    return {'trades': len(pnls), 'win_rate': r(len(wins) / len(pnls), 4) if pnls else None,
            'profit_factor': r(sum(wins) / -sum(losses)) if losses else None,
            'avg_win': r(sum(wins) / len(wins)) if wins else None, 'avg_loss': r(sum(losses) / len(losses)) if losses else None,
            'expectancy': r(sum(pnls) / len(pnls)) if pnls else None,
            'mae': r(_median([e[0] for e in ex]), 4), 'mfe': r(_median([e[1] for e in ex]), 4), 'excursions': len(ex)}


_POSITIONS: dict = {}
POSITIONS_TTL = 120  # seconds a month's positions and costs are kept (the cost ledger read is the slow part)


def _positions(closed: list[dict], fills: list[dict], month: str, tz: str, keep: bool = True) -> dict:
    """The month's closed positions, closed trades and costs (``lab.desk.journal_positions``), kept for ``POSITIONS_TTL``
    seconds while no source file changes (``keep`` False: not at all, for a caller that passes its own records). A failure is named, never raised: the calendar still answers."""
    from lab.desk import journal_positions
    key, now = (_stamp(), month, tz), time.monotonic()
    with _LOCK:
        hit = _POSITIONS.get('hit')
        if keep and hit and hit[0] == key and now - hit[1] < POSITIONS_TTL:
            return hit[2]
    try:
        value = journal_positions.build(closed, fills)
    except Exception as e:  # noqa: BLE001
        return {'positions': [], 'positions_total': 0, 'trades': [], 'trades_total': 0, 'costs': None,
                'sources': [{'name': 'positions and costs', 'status': 'failed', 'reason': f'{type(e).__name__}: {str(e)[:120]}'}]}
    if keep:
        with _LOCK:
            _POSITIONS['hit'] = (key, now, value)
    return value


def month_view(month: str | None = None, now: datetime | None = None, rec: dict | None = None, tz: str | None = None) -> dict:
    """``GET /api/journal?month=YYYY-MM[&tz=…]``: one cell per day (in ``tz``, UTC by default) of the month that had a
    fill or a close, the month's totals, the months with any activity (``first``, ``last``) and every source's status."""
    tz = parse_tz(tz)
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(ZoneInfo(tz))
    month = parse_month(month, local)
    live = rec is None
    rec = records() if rec is None else rec
    days = _days(rec, tz)
    mine = {d: _rounded(c) for d, c in sorted(days.items()) if d.startswith(month)}
    total = _blank()  # the sum of the rounded day cells, so the totals equal the sum of the rows the page shows
    for c in mine.values():
        for k in ('pnl', 'fees', 'trades', 'wins', 'losses', 'fills', 'unmatched'):
            total[k] += c[k]
        for k, v in c['by_account'].items():
            total['by_account'][k] = total['by_account'].get(k, 0.0) + v
    traded = [(d, c['pnl']) for d, c in mine.items() if c['trades']]
    best = max(traded, key=lambda x: x[1]) if traded else None
    worst = min(traded, key=lambda x: x[1]) if traded else None
    active = sorted(days)
    closed = [t for t in rec['trades'] if (day_of(t.get('closed_at'), tz) or '').startswith(month)]
    month_fills = [f for f in rec['fills'] if (day_of(f.get('at'), tz) or '').startswith(month)]
    return {'at': now.isoformat(timespec='seconds').replace('+00:00', 'Z'), 'tz': tz, 'basis': 'realized', 'note': NOTE,
            'month': month, 'today': local.date().isoformat(),
            'first': active[0][:7] if active else None, 'last': active[-1][:7] if active else None,
            'days': mine,
            'totals': {**_rounded(total), 'green_days': sum(p > 0 for _, p in traded), 'red_days': sum(p < 0 for _, p in traded),
                       'best': {'day': best[0], 'pnl': round(best[1], 2)} if best and best[1] > 0 else None,
                       'worst': {'day': worst[0], 'pnl': round(worst[1], 2)} if worst and worst[1] < 0 else None},
            'quality': quality(closed), 'journal': _positions(closed, month_fills, month, tz, keep=live), 'sources': rec['sources']}


def _decisions(day: str, tz: str = TZ) -> list[dict]:
    """The decision journal's entries dated ``day`` (lab.desk.journal: decisions, kills, releases)."""
    try:
        from lab.desk import journal
        out = []
        for e in journal.build().get('entries') or []:
            as_of = str((e.get('meta') or {}).get('as_of') or '')
            if (len(as_of) == 10 and as_of == day) or day_of(as_of, tz) == day:
                out.append({'kind': e.get('kind'), 'text': e.get('text'), 'link': (e.get('meta') or {}).get('link')})
        return out
    except Exception:  # noqa: BLE001 - the decision journal failing never costs the day's trades
        return []


# ------------------------------------------------------------------ the daily pack

PACK_BRIEF_SCAN = 4000   # analyst history rows read (newest last) to find the day's brief
EQUITY_VENUES = {'okx': 'OKX demo', 'bybit': 'Bybit demo', 'kalshi': 'Kalshi demo'}  # lab.desk.book's recorded account values
EDGE_GAP = 3600          # seconds: a recorded value this far from the day's edge is not the edge's value


def _bounds(day: str, tz: str) -> tuple[int, int]:
    start = datetime.fromisoformat(day).replace(tzinfo=ZoneInfo(tz))
    end = datetime.fromordinal(start.toordinal() + 1).replace(tzinfo=ZoneInfo(tz))
    return int(start.timestamp()), int(end.timestamp())


def _brief(day: str, tz: str) -> dict | None:
    """The desk analyst's last brief of the day (``lab.analyst.documents`` keeps every post in its history), compacted."""
    try:
        from lab.analyst import documents as analyst
        lines = (analyst.STATE / 'history.jsonl').read_text().splitlines()[-PACK_BRIEF_SCAN:]
    except Exception:  # noqa: BLE001 - no history is no brief
        return None
    import json
    for line in reversed(lines):
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        if isinstance(doc, dict) and doc.get('kind') == 'brief' and day_of(doc.get('at'), tz) == day:
            text = lambda v, n: (str(v)[:n - 1] + '…') if v and len(str(v)) > n else (str(v) if v else None)  # noqa: E731
            return {'at': doc.get('at'), 'headline': text(doc.get('headline'), 300), 'sentiment': doc.get('sentiment'),
                    'summary': text(doc.get('summary') or doc.get('our_book'), 450)}
    return None


def _equity(day: str, tz: str, realized: dict) -> list[dict]:
    """Per recorded account (``lab.desk.book`` history, kept about a week): its value at the day's start and end, the
    change, and what the change leaves after the day's realized P&L (the open positions' move, funding, transfers).
    ``partial``: the last value is more than an hour before the day's end (today, or a gap in the record)."""
    try:
        from lab.desk import book
    except Exception:  # noqa: BLE001
        return []
    start, end = _bounds(day, tz)
    out = []
    for venue, label in EQUITY_VENUES.items():
        try:
            pts = book.history(venue)
        except Exception:  # noqa: BLE001
            continue
        a = [p for p in pts if p[0] <= start]
        b = [p for p in pts if p[0] <= end]
        if not a or start - a[-1][0] > EDGE_GAP:
            continue  # no value recorded at the day's start
        change = b[-1][1] - a[-1][1]
        real = realized.get(label, 0.0)
        out.append({'account': label, 'start': round(a[-1][1], 2), 'end': round(b[-1][1], 2), 'change': round(change, 2),
                    'realized': round(real, 2), 'other': round(change - real, 2), 'partial': b[-1][0] < end - EDGE_GAP})
    return out


def _reconciliation(day: str) -> dict | None:
    """The settled-day reconciliation verdict the account job recorded for this (UTC) day, compacted."""
    try:
        import json
        from lab.accounting import reconcile
        rec = json.loads((reconcile.record_directory() / f'{day}.json').read_text())
    except Exception:  # noqa: BLE001 - no record is said as none
        return None
    if not isinstance(rec, dict):
        return None
    cash, pos = rec.get('cash') or {}, rec.get('positions') or {}
    return {'day': rec.get('day'), 'status': rec.get('status'), 'clean': bool(rec.get('clean')), 'cash_residual': cash.get('residual'),
            'cash_balanced': cash.get('balanced'), 'unbalanced': pos.get('unbalanced') or [], 'symbols': pos.get('symbols')}


def pack(day: str, trades: list[dict], tz: str = TZ) -> dict:
    """The day's pack: the analyst's brief, the P&L bridge (gross, fees, net realized, and each recorded account's
    value change against it) and the settled-day reconciliation."""
    by: dict[str, float] = {}
    for t in trades:
        by[t['account_label']] = by.get(t['account_label'], 0.0) + (t.get('pnl') or 0.0)
    gross = sum(t.get('gross') or 0.0 for t in trades)
    fees = sum(t.get('fees') or 0.0 for t in trades)
    return {'brief': _brief(day, tz),
            'bridge': {'gross': round(gross, 2), 'fees': round(fees, 2), 'realized': round(gross - fees, 2), 'equity': _equity(day, tz, by)},
            'reconciliation': _reconciliation(day)}


def day_view(day: str, now: datetime | None = None, rec: dict | None = None, tz: str | None = None) -> dict:
    """``GET /api/journal?day=YYYY-MM-DD[&tz=…]``: the day's totals and trade quality, its closed trades (each with its
    MAE and MFE where bars exist) and fills, newest first, its unmatched closes and the decision journal's entries."""
    day, tz = parse_day(day), parse_tz(tz)
    now = now or datetime.now(timezone.utc)
    rec = records() if rec is None else rec
    cell = _days(rec, tz).get(day) or _blank()
    trades = [t for t in rec['trades'] if day_of(t.get('closed_at'), tz) == day]
    trades.sort(key=lambda t: str(t.get('closed_at') or ''), reverse=True)
    fills = [f for f in rec['fills'] if day_of(f.get('at'), tz) == day]
    fills.sort(key=lambda f: str(f.get('at') or ''), reverse=True)
    rnd = lambda v, n=2: round(v, n) if isinstance(v, (int, float)) else v  # noqa: E731
    bars: dict = {}
    for i, t in enumerate(trades):
        e = excursion(t, bars)
        trades[i] = {**t, 'mae': rnd(e[0], 4) if e else None, 'mfe': rnd(e[1], 4) if e else None}
    return {'at': now.isoformat(timespec='seconds').replace('+00:00', 'Z'), 'tz': tz, 'basis': 'realized', 'note': NOTE,
            'day': day, 'totals': _rounded(cell), 'quality': quality(trades, bars),
            'trades': [{**t, 'pnl': rnd(t['pnl']), 'gross': rnd(t['gross']), 'fees': rnd(t['fees'], 4)} for t in trades],
            'fills': fills, 'unmatched': [u for u in rec['unmatched'] if day_of(u.get('closed_at'), tz) == day],
            'decisions': _decisions(day, tz), 'pack': pack(day, trades, tz), 'sources': rec['sources']}


# ------------------------------------------------------------------ one strategy's orders and fills

SLEEVE_ROWS = 100     # newest positions and fills a strategy's list sends; the totals cover all of them
SLEEVE_POSITION_FIELDS = ('symbol', 'venue', 'account_label', 'direction', 'qty', 'entry_price', 'exit_price', 'opened_at',
                          'closed_at', 'hold_hours', 'fees', 'pnl', 'reason', 'reason_label', 'entry_order', 'exit_order',
                          'attribution')
SLEEVE_FILL_FIELDS = ('id', 'order_id', 'venue', 'account_label', 'symbol', 'side', 'qty', 'price', 'fee', 'at', 'role',
                      'attribution')


def parse_sleeve(value: str) -> str:
    """``sleeve=``: a sleeve id (``lab.accounting.ledger.is_sleeve``); a label such as ``unattributed`` or
    ``reconcile`` is not a sleeve and is refused."""
    from lab.accounting import ledger
    if not re.fullmatch(r'[a-z0-9][a-z0-9_.-]{0,63}', value or '') or not ledger.is_sleeve(value):
        raise ValueError('sleeve is a strategy id')
    return value


def sleeve_view(sleeve: str, month: str | None = None, now: datetime | None = None, rec: dict | None = None,
                tz: str | None = None) -> dict:
    """``GET /api/journal?sleeve=<id>[&month=YYYY-MM][&tz=…]``: one strategy's closed positions and fills, the Journal's
    own rows (``records`` named by ``ledger.fill_sleeve``, costed and reasoned by ``journal_positions.build``) filtered
    to the positions the strategy opened and the fills it owns (#3007); all history, or one month with ``month``.
    ``totals``: positions, realized P&L and their fees over every row, the sum of the rows as served (cents);
    ``fills`` and ``fill_fees`` over every fill. The newest ``SLEEVE_ROWS`` of each are sent (``positions_total``,
    ``fills_total``). A fill the rule could not name (``unattributed``, ``reconcile``) is in no strategy's list. The
    answer is kept ``POSITIONS_TTL`` seconds while no source file changes (``_SLEEVES``), as the month's positions are;
    a caller passing its own ``rec`` is never cached."""
    sleeve, tz = parse_sleeve(sleeve), parse_tz(tz)
    now = now or datetime.now(timezone.utc)
    if month is not None:
        month = parse_month(month, now)
    if rec is not None:
        return _sleeve_rows(sleeve, month, tz, now, rec)
    key, at = (_stamp(), sleeve, month, tz), time.monotonic()
    with _LOCK:
        hit = _SLEEVES.get(key)
    if hit and at - hit[0] < POSITIONS_TTL:
        return hit[1]
    value = _sleeve_rows(sleeve, month, tz, now, records())
    with _LOCK:
        if len(_SLEEVES) >= SLEEVES_KEPT:
            _SLEEVES.clear()
        _SLEEVES[key] = (at, value)
    return value


SLEEVES_KEPT = 32     # strategy answers kept at once (one per sleeve, month and time zone opened)
_SLEEVES: dict = {}   # sleeve_view's answers by (source stamp, sleeve, month, tz)


def _sleeve_rows(sleeve: str, month: str | None, tz: str, now: datetime, rec: dict) -> dict:
    from lab.desk import journal_positions
    in_month = lambda stamp: month is None or (day_of(stamp, tz) or '').startswith(month)  # noqa: E731
    closed = [t for t in rec['trades'] if t.get('sleeve') == sleeve and in_month(t.get('closed_at'))]
    fills = [f for f in rec['fills'] if f.get('sleeve') == sleeve and in_month(f.get('at'))]
    built = journal_positions.build(closed, fills)
    cents = lambda v: round(v, 2) if isinstance(v, (int, float)) else None  # noqa: E731
    pnls = [cents(t.get('pnl')) for t in closed]  # each row's figure as served: ``position`` keeps the trade's pnl
    fees = [cents(_num(t.get('fees')) or 0.0) for t in closed]  # and its fees, 0 when none
    positions = [{**{k: p.get(k) for k in SLEEVE_POSITION_FIELDS}, 'pnl': cents(p.get('pnl')), 'fees': cents(p.get('fees'))}
                 for p in built['positions'][:SLEEVE_ROWS]]
    rows = [{**{k: f.get(k) for k in SLEEVE_FILL_FIELDS}, 'fee': cents(f.get('fee'))} for f in built['trades'][:SLEEVE_ROWS]]
    return {'at': now.isoformat(timespec='seconds').replace('+00:00', 'Z'), 'tz': tz, 'basis': 'realized', 'note': NOTE,
            'sleeve': sleeve, 'month': month,
            'totals': {'positions': len(closed), 'realized': round(sum(p or 0.0 for p in pnls), 2),
                       'fees': round(sum(fees), 2), 'wins': sum((p or 0) > 0 for p in pnls),
                       'losses': sum((p or 0) < 0 for p in pnls), 'fills': len(fills),
                       'fill_fees': round(sum(cents(_num(f.get('fee')) or 0.0) for f in fills), 2)},
            'positions': positions, 'positions_total': len(closed), 'fills': rows, 'fills_total': len(fills),
            'sources': rec['sources'] + [s for s in built['sources'] if s.get('status') != 'ok']}

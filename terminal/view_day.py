"""The day's P&L and the cash, as the pages explain them: the New York zone, the session closes a day is measured
from, each row's anchor, the parts the day's change splits into and the parts of cash, with the notes that say how
each is counted: moved out of terminal/service.py (the split plan, #2491).
terminal/service.py binds every name here back. A leaf: it never imports service."""

from collections import Counter
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from view_common import _num
from view_common import _utc_at
from view_common import symbol_key
from view_marks import AI_SLEEVE
from view_marks import CLOSE_FEEDS
from zoneinfo import ZoneInfo
import marketdata


NY = ZoneInfo('America/New_York')  # made at import, never rebound: a function that needs it can live in a view part (#2491)


def _ny():
    return NY


# ``accounts.alpaca_strategy.day_parts``: the day change split into what the open positions report and the rest, no
# cause asserted.
DAY_BASIS = ("since the last 16:00 ET NYSE close Alpaca's day figures measure from (Alpaca last_equity, which rolls to a "
             "day's close in Alpaca's evening, not at 16:00; day_parts.anchor says whether it has)")


# the anchor's ``check``: whether the positions' day P&L already measures from the last 16:00 ET close
ANCHOR_NOTES = {
    'rolled': "Alpaca's day figures measure from the last 16:00 ET close: every US position's day P&L is its move since "
              "that session's close, so last_equity has rolled to it and `since` is that close.",
    'not_rolled': "Alpaca's day figures do not yet measure from the last 16:00 ET close (no US position's day P&L is its "
                  "move since that session's close), so last_equity is still the earlier close: `since` is that earlier "
                  "close, and session_close_at the one Alpaca will roll to in its evening.",
    'session_open': 'The session is open: Alpaca measures from the previous close, the only candidate.',
    'unverified': "Not checked: no US position carries a served session close to compare with its day P&L, so `since` is "
                  "the last 16:00 ET close by the NYSE calendar; until Alpaca's evening roll the figures may still "
                  "measure from the earlier close.",
    'mixed': "Inconclusive: some US positions' day P&L is their move since the last close and some is not, so which "
             "close Alpaca measures from cannot be told; `since` is the last 16:00 ET close by the NYSE calendar."}


ANCHOR_TOLERANCE = 1  # cents a row's day P&L may differ from its move since the close and still count as measured from it


CRYPTO_DAY_BASIS = ("Alpaca's own day P&L of each coin held (unrealized_intraday_pl), on Alpaca's crypto day, which does "
                    'not start at the 16:00 ET close')


UNATTRIBUTED_NOTE = ('dayChangeUSD less the open positions\' day P&L (etf_open + crypto_open) and closed_realized; not '
                     'attributed to any cause. The crypto part is measured from a different start than the 16:00 ET basis; '
                     'a closed fill whose realized is null (no close of the session `since` ends for a lot held through it, '
                     'or a crypto lot held through it) and the entry fees of lots opened since are in it.')


REALIZED_NOTE = ('closed_realized: the sum of closed_since[].realized, each fill\'s P&L since `since` net of its fee: (fill '
                 'price - basis) x qty, long or short, per lot it closed; basis the lot\'s entry price when it opened '
                 'since `since`, else the close of the session `since` ends (the account marks\' session close). A '
                 'fill with a lot whose basis is unknown has realized null and is in unattributed.')


FEES_NOTE = ("the ledger's 25 bp/side fee estimate on the strategy account's crypto fills since `since` (stocks pay none); "
             'already inside dayChangeUSD, never added to the parts')


# etf_open split at the regular-session close, and the fills since `since` that closed or cut a position, no P&L cause
# claimed
ETF_SPLIT_NOTE = ("etf_open split at each US position's regular-session close (positions_index[].session_close): "
                  'etf_after_hours is the move of the marks since that close (the sum of positions_index[].ext_change_usd), '
                  'etf_session the rest; during regular hours all of etf_open is etf_session. etf_session + etf_after_hours '
                  '= etf_open to the cent. Both null while a US position with a day P&L figure has no session close: '
                  'not read yet, or its read failed (accounts.marks_status); a sentence after this one then says which.')


CLOSED_NOTE = ('closed_since lists the fills since `since` that closed or cut a position (the ledger\'s FIFO match); '
               'these have no realized figure: ')


CLOSED_NAMED = 3  # fills ``unattributed_note`` names, the largest first


SPLIT_NAMED = 5  # US symbols ``split_why`` names


def closed_realized(row, since, closes):
    """``row`` (a ``closed_since`` fill with its ``lots``) with ``realized``: its P&L since ``since`` net of its fee,
    the sum over its lots of (fill price - basis) × qty × sign, and ``realized_basis`` (``'entry'``, ``'close'`` or
    ``'mixed'``). A lot opened at or after ``since`` is measured from its entry price, one held through ``since``
    from the close of the session ``since`` ends (``closes[SYMBOL]`` whose ``session`` is that New York date; crypto
    has none). ``realized`` is None when any lot's basis is unknown, or the fill closed no lot."""
    floor = since.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')
    c = (closes or {}).get(str(row.get('symbol') or '').upper())
    close = _num(c.get('price')) if isinstance(c, dict) and c.get('session') == since.astimezone(_ny()).date().isoformat() else None
    price, total, bases = _num(row.get('price')), 0.0, set()
    for lot in row.get('lots') or []:
        held = not lot.get('opened_at') or str(lot['opened_at'])[:19] < floor
        basis = close if held else _num(lot.get('entry_price'))
        if basis is None or price is None or _num(lot.get('qty')) is None:
            return {**row, 'realized': None, 'realized_basis': None}
        total += (price - basis) * lot['qty'] * lot['sign']
        bases.add('close' if held else 'entry')
    if not bases:
        return {**row, 'realized': None, 'realized_basis': None}
    return {**row, 'realized': round(total - (_num(row.get('fees')) or 0.0), 2),
            'realized_basis': bases.pop() if len(bases) == 1 else 'mixed'}


def closed_text(rows):
    """The fills ``unattributed_note`` names: the ``CLOSED_NAMED`` largest of ``closed_since``, e.g. "ETH/USD sell
    1.88782 at 15:21 UTC ($4,693.25, fee $11.73)", and how many more."""
    named = sorted(rows, key=lambda r: -abs(_num(r.get('usd')) or 0))[:CLOSED_NAMED]
    text = '; '.join(f"{r.get('symbol')} {r.get('side')} {_num(r.get('qty')) or 0:g} at {str(r.get('at') or '')[11:16]} UTC "
                     f"(${abs(_num(r.get('usd')) or 0):,.2f}, fee ${_num(r.get('fees')) or 0:,.2f})" for r in named)
    more = len(rows) - len(named)
    return text + (f'; and {more} more' if more > 0 else '') + '.'


def session_closes(as_of, n=2):
    """The 16:00 New York closes of the last ``n`` NYSE sessions at or before ``as_of``, newest first, as aware UTC
    (early closes not special-cased: Alpaca documents ``last_equity`` at 16:00). [] when ``as_of`` is unreadable;
    shorter when the calendar runs out."""
    from lab.calendars import nyse as nyse_calendar
    at = _utc_at(as_of)
    if at is None:
        return []
    ny = at.astimezone(_ny())
    d, out = ny.date(), []
    for _ in range(5 * n + 10):  # a weekend plus a holiday is at most four days back
        if not nyse_calendar.covers(d) or len(out) == n:
            break
        if d.weekday() < 5 and d.isoformat() not in nyse_calendar.HOLIDAYS:
            close = datetime(d.year, d.month, d.day, 16, 0, tzinfo=_ny())
            if close <= ny:
                out.append(close.astimezone(timezone.utc))
        d -= timedelta(days=1)
    return out


def prior_close(as_of):
    """The last 16:00 ET NYSE close at or before ``as_of`` (Alpaca's ``last_equity`` basis); None off the calendar."""
    closes = session_closes(as_of, 1)
    return closes[0] if closes else None


def day_anchor(account, rows, marks):
    """``day_parts.anchor`` and the basis: ``(anchor, since)``. Alpaca rolls ``last_equity`` to a day's close hours
    after 16:00 ET, so the rows tell which close it measures from: outside regular hours a US row with a session
    close (``row_marks``) measures from it when its day P&L equals ``ext_change_usd`` within ``ANCHOR_TOLERANCE``
    cents. ``check``: ``'rolled'`` (``since`` the last close), ``'not_rolled'`` (the earlier close),
    ``'session_open'``, ``'unverified'`` or ``'mixed'`` (these three take the calendar's last close); ``note``
    (``ANCHOR_NOTES``), ``rows_checked``/``rows_at_close``; ``last_equity``, ``equity``, ``at`` the account's;
    ``last_equity_at`` is ``since`` (never a stamp Alpaca served). ``since`` None beyond the calendar."""
    closes = session_closes(account.get('asOf'))
    last, earlier = (closes + [None, None])[:2]
    session = marketdata.nyse_session(_utc_at(account.get('asOf'))) if last else None
    checked = at_close = 0
    if session and session['state'] != 'regular' and marks is not None:
        for p in rows:
            facts = marks.get(symbol_key(p.get('symbol'))) or {}
            pl, ext = _num(p.get('unrealized_intraday_pl')), _num(facts.get('ext_change_usd'))
            if p.get('asset_class') == 'crypto' or pl is None or ext is None or not (facts.get('session_close') or {}).get('price'):
                continue
            checked += 1
            at_close += abs(round(pl * 100) - round(ext * 100)) <= ANCHOR_TOLERANCE
    if last is None:
        check = 'unverified'
    elif session and session['state'] == 'regular':
        check = 'session_open'
    elif not checked:
        check = 'unverified'
    elif at_close == checked:
        check = 'rolled'
    elif at_close == 0:
        check = 'not_rolled'
    else:
        check = 'mixed'
    since = earlier if check == 'not_rolled' else last
    stamp = lambda t: t.strftime('%Y-%m-%dT%H:%M:%SZ') if t else None
    anchor = {'last_equity': _num(account.get('lastEquity')), 'equity': _num(account.get('equity')), 'at': account.get('asOf'),
              'last_equity_at': stamp(since), 'session_close_at': stamp(last), 'prior_session_close_at': stamp(earlier),
              'check': check, 'rows_checked': checked, 'rows_at_close': at_close, 'note': ANCHOR_NOTES[check]}
    return anchor, since


def split_why(missing, status):
    """``etf_split_note``'s ending while the split is null: ``missing`` US symbols without ``ext_change_usd``;
    ``status``."""
    if missing is None:
        return 'Null now: this payload carries no session closes.'
    names = ', '.join(missing[:SPLIT_NAMED]) + (f' and {len(missing) - SPLIT_NAMED} more' if len(missing) > SPLIT_NAMED else '')
    errors = {k: v for k, v in ((status or {}).get('errors') or {}).items() if k in CLOSE_FEEDS}
    if errors:
        failed = '; '.join(f"{k} {v.get('error')} at {v.get('at')}" for k, v in sorted(errors.items()))
        return f'Null now: the session-close read failed ({failed}), so no close is known for {names}.'
    if (status or {}).get('state') == 'not_read':
        return f'Null now: no session close has been read yet since the service started, so none is known for {names}.'
    return f"Null now: the last session's close has not been read yet for {names}."


def day_parts(account, positions, fees=None, closed=None, marks=None, status=None):
    """``accounts.alpaca_strategy.day_parts`` of a current read: ``dayChangeUSD`` (equity less ``last_equity``) split
    into ``etf_open`` (US positions' ``unrealized_intraday_pl``), ``crypto_open`` (``crypto_basis``) and
    ``unattributed`` (``unattributed_note``), in USD to the cent, summing exactly to ``total``.
    ``since``/``anchor`` from ``day_anchor``; ``fees_today`` the ledger's fees since then (``fees`` callable;
    informational, never a part; null without it). A position without a day P&L counts in ``unattributed``. None
    without a current read.

    ``etf_open`` splits into ``etf_session`` and ``etf_after_hours`` (``ETF_SPLIT_NOTE``) by ``marks``'
    ``ext_change_usd``, to the cent; both null without ``marks`` or while a US row's is unknown (``split_why``).
    ``closed_since`` is ``closed(since)`` (``ledger_closed_since``), named in ``unattributed_note``
    (``closed_text``) without claiming a share."""
    a = account if isinstance(account, dict) else {}
    day = _num(a.get('dayChangeUSD'))
    if a.get('status') != 'current' or a.get('error') or day is None:
        return None
    rows = [p for p in positions or [] if isinstance(p, dict)]
    cents = lambda crypto: round(sum(_num(p.get('unrealized_intraday_pl')) or 0.0 for p in rows
                                     if (p.get('asset_class') == 'crypto') == crypto) * 100)
    total, etf, coin = round(day * 100), cents(False), cents(True)
    missing = sum(_num(p.get('unrealized_intraday_pl')) is None for p in rows)
    ext = None if marks is None else [((marks.get(symbol_key(p.get('symbol'))) or {}).get('ext_change_usd')) for p in rows
                                      if p.get('asset_class') != 'crypto' and _num(p.get('unrealized_intraday_pl')) is not None]
    after = sum(round(x * 100) for x in ext) if ext is not None and all(_num(x) is not None for x in ext) else None
    unknown = None if marks is None else sorted(str(p.get('symbol')) for p in rows if p.get('asset_class') != 'crypto'
                                                and _num(p.get('unrealized_intraday_pl')) is not None
                                                and _num((marks.get(symbol_key(p.get('symbol'))) or {}).get('ext_change_usd')) is None)
    anchor, since = day_anchor(a, rows, marks)
    fee = fees(since) if fees is not None and since is not None else None
    shut = closed(since) if closed is not None and since is not None else None
    realized = round(sum(_num(r.get('realized')) or 0.0 for r in shut or []) * 100)
    unpriced = [r for r in shut or [] if _num(r.get('realized')) is None]
    return {'basis': DAY_BASIS, 'since': anchor['last_equity_at'], 'anchor': anchor,
            'total': total / 100, 'etf_open': etf / 100, 'crypto_open': coin / 100, 'crypto_basis': CRYPTO_DAY_BASIS,
            'etf_session': None if after is None else (etf - after) / 100, 'etf_after_hours': None if after is None else after / 100,
            'etf_split_note': ETF_SPLIT_NOTE + ('' if after is not None else ' ' + split_why(unknown, status)),
            'closed_realized': realized / 100 if shut is not None else None, 'closed_realized_note': REALIZED_NOTE,
            'unattributed': (total - etf - coin - realized) / 100,
            'unattributed_note': UNATTRIBUTED_NOTE + (f' {missing} position{"s" if missing != 1 else ""} without a day P&L '
                                                      f'figure count{"s" if missing == 1 else ""} here.' if missing else '')
                                 + (' ' + CLOSED_NOTE + closed_text(unpriced) if unpriced else ''),
            'closed_since': shut,
            'fees_today': round(fee, 2) if _num(fee) is not None else None, 'fees_note': FEES_NOTE}


# ``accounts.alpaca_strategy.cash_parts``: the cash split into what the payload computes and the rest, no cause
# asserted.
CASH_NOTE = ("Parts of `cash`, in USD to the cent: short_proceeds + sum(sleeves_out[].usd) + caps_usd + ai_cash_usd + "
             "unbudgeted_usd + residual = cash. Only the sleeves that trade on this account count (sleeves_account; the "
             "crypto sleeves trade on the preview's crypto.venue). short_proceeds: the short positions' market value (Alpaca "
             "shortMarketValue, sign flipped), which a short sale books to cash and buying the shares back spends. "
             "sleeves_out: a long-only sleeve whose universe (the preview's explain) has names it holds no target in; usd "
             "is its capital less its targets (shares at the account's marks, dollar targets as set at its last session); "
             "symbols are those names. caps_usd: the preview's cash_share (equity the allocation caps leave uninvested) "
             "times the account's equity: planned, not measured. ai_cash_usd: the AI sleeve's capital less its long "
             "targets at the account's marks (its shorts are in short_proceeds). unbudgeted_usd: the account's equity "
             "less every one of its sleeves' capital and caps_usd: the share of the one allocation budget that sleeves "
             "on other accounts take, less what sits outside it. residual: cash less those parts, not attributed to any "
             "cause; a non-AI sleeve with a short target, unfilled targets, holdings no sleeve targets and marks since a "
             "session are not split out, so their cash is in it. A part that cannot be computed is null (or left out of "
             "sleeves_out) and is in residual.")


def _rows_by_symbol(positions):
    return {symbol_key(p.get('symbol')): p for p in positions or [] if isinstance(p, dict) and p.get('symbol')}


def sleeves_out(sleeves, positions, plan_value):
    """``cash_parts.sleeves_out``: ``[{sleeve, usd, symbols}]`` per long-only sleeve holding no target in some of its
    universe (the preview's ``explain`` keys), ``usd`` = capital less its targets' value > 0 (``shares`` at
    ``current_price``). A sleeve with an unknown capital, universe or mark is left out."""
    plan = plan_value if isinstance(plan_value, dict) else {}
    universes = {**((plan.get('crypto') or {}).get('sleeves') or {}), **(plan.get('sleeves') or {})}
    marks, out = _rows_by_symbol(positions), []
    for name, s in (sleeves or {}).items():
        if name == AI_SLEEVE:  # its cash is cash_parts.ai_cash_usd
            continue
        explain = (universes.get(name) or {}).get('explain') if isinstance(universes.get(name), dict) else None
        if not isinstance(s, dict) or not isinstance(explain, dict) or _num(s.get('capital')) is None:
            continue
        targets = {symbol_key(c): _num(t) for c, t in (s.get('targets') or {}).items()}
        if any(t is None or t < 0 for t in targets.values()):
            continue
        symbols = sorted(sym for sym in explain if not targets.get(symbol_key(sym)))
        if s.get('unit') == 'usd':
            value = sum(targets.values())
        else:
            prices = [(t, _num((marks.get(k) or {}).get('current_price'))) for k, t in targets.items() if t]
            if any(p is None for _, p in prices):
                continue
            value = sum(t * p for t, p in prices)
        usd = round(s['capital'] - value, 2)
        if symbols and usd > 0:
            out.append({'sleeve': name, 'usd': usd, 'symbols': symbols})
    return out


def cash_parts(account, positions, sleeves, plan_value):
    """``accounts.alpaca_strategy.cash_parts`` of a current read: ``{short_proceeds, sleeves_out, caps_usd, ai_cash_usd,
    unbudgeted_usd, residual, sleeves_account, note}`` in USD to the cent, summing exactly to ``cash``
    (``CASH_NOTE``): ``-shortMarketValue``, ``sleeves_out``, the preview's ``limits.cash_share.share`` × ``equity``,
    the AI sleeve's capital less its long targets, ``equity`` less the account's sleeves' capitals and the caps, and
    the rest. Only the sleeves that trade on this account count: a crypto sleeve (``kind`` crypto or in the
    preview's ``crypto.sleeves``) trades here unless the preview's ``crypto.venue`` names another venue (#3009). None
    without a current read or ``cash``."""
    a = account if isinstance(account, dict) else {}
    cash = _num(a.get('cash'))
    if a.get('status') != 'current' or a.get('error') or cash is None:
        return None
    plan = plan_value if isinstance(plan_value, dict) else {}
    venue = str((plan.get('crypto') or {}).get('venue') or 'alpaca').lower()  # the preview names a venue other than Alpaca
    crypto = set((plan.get('crypto') or {}).get('sleeves') or {})
    sleeves = {n: s for n, s in (sleeves or {}).items() if isinstance(s, dict)
               and not (venue != 'alpaca' and (s.get('kind') == 'crypto' or n in crypto))} if isinstance(sleeves, dict) else {}
    short = _num(a.get('shortMarketValue'))
    short = None if short is None else round(-short * 100)
    out_rows = sleeves_out(sleeves, positions, plan_value)
    share = _num(((plan.get('limits') or {}).get('cash_share') or {}).get('share'))
    equity = _num(a.get('equity'))
    caps = round(share * equity * 100) if share is not None and equity is not None else None
    marks = _rows_by_symbol(positions)
    ai, ai_cents = sleeves.get(AI_SLEEVE), None
    if ai and _num(ai.get('capital')) is not None:
        longs = [(t, 1.0 if ai.get('unit') == 'usd' else _num((marks.get(symbol_key(c)) or {}).get('current_price')))
                 for c, t in ((c, _num(t)) for c, t in (ai.get('targets') or {}).items()) if t and t > 0]
        if all(p is not None for _, p in longs):
            ai_cents = round((ai['capital'] - sum(t * p for t, p in longs)) * 100)
    capitals = [_num(s.get('capital')) for n, s in sleeves.items() if n != 'treasury']  # the BIL it holds counts as cash
    unbudgeted = (round(equity * 100) - sum(round(c * 100) for c in capitals) - caps
                  if equity is not None and caps is not None and None not in capitals else None)
    tsy_sl = sleeves.get('treasury')
    tsy_qty = _num(((tsy_sl or {}).get('targets') or {}).get('BIL')) if isinstance(tsy_sl, dict) else None
    tsy_px = _num((marks.get('BIL') or {}).get('current_price')) if tsy_qty else None
    tsy_cents = round(tsy_qty * tsy_px * 100) if tsy_qty and tsy_px and tsy_qty > 0 and tsy_px > 0 else 0
    residual = (round(cash * 100) + tsy_cents - (short or 0) - sum(round(r['usd'] * 100) for r in out_rows) - (caps or 0)
                - (ai_cents or 0) - (unbudgeted or 0))
    res = {'short_proceeds': None if short is None else short / 100, 'sleeves_out': out_rows,
           'caps_usd': None if caps is None else caps / 100, 'ai_cash_usd': None if ai_cents is None else ai_cents / 100,
           'unbudgeted_usd': None if unbudgeted is None else unbudgeted / 100, 'residual': residual / 100,
           'sleeves_account': sorted(sleeves), 'note': CASH_NOTE}
    if tsy_cents > 0:
        res['treasury_usd'] = tsy_cents / 100
    return res


def sleeves_unfilled(sleeves, positions):
    """``accounts.sleeves`` with ``unfilled: [{symbol, target}]``: non-zero targets in symbols the broker holds no
    position in. A symbol whose sleeves net to zero is not unfilled; a short-sized holding is the row's
    ``review``, not this."""
    held = {k for k, p in _rows_by_symbol(positions).items() if _num(p.get('qty')) != 0}
    net = Counter()
    for s in (sleeves or {}).values():
        for c, t in ((s.get('targets') or {}).items() if isinstance(s, dict) else ()):
            net[symbol_key(c)] += _num(t) or 0
    return {name: {**s, 'unfilled': sorted(({'symbol': c, 'target': t} for c, t in (s.get('targets') or {}).items()
                                            if _num(t) and symbol_key(c) not in held and abs(net[symbol_key(c)]) > 1e-9),
                                           key=lambda r: r['symbol'])}
            if isinstance(s, dict) else s for name, s in (sleeves or {}).items()}

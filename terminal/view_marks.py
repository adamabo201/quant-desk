"""Positions as the pages show them: the top and named rows, each position's stops and how near its mark is, and the
marks themselves (a session close for a stock, a quote for a coin, and what a stale one is called): moved out of
terminal/service.py (the split plan, #2491). terminal/service.py binds every name here back.
A leaf: it never imports service, and reads no clock (row_marks, which does, stays)."""

from view_common import _num
from view_common import _utc_at
from view_common import symbol_key
import marketdata
import math


INDEX_FIELDS = ('symbol', 'name', 'asset_class', 'side', 'qty', 'market_value', 'cost_basis', 'unrealized_pl', 'unrealized_intraday_pl', 'owners', 'sl',
                'exit_rule', 'target', 'review', 'current_price', 'stale_quote')


def top_positions(positions, n=None):
    """Positions by the size of their open P&L (either sign, so big losers and shorts rank too), largest first."""
    ranked = sorted(positions or [], key=lambda p: (-abs(_num(p.get('unrealized_pl')) or 0), str(p.get('symbol'))))
    return ranked if n is None else ranked[:n]


def named_positions(positions):
    """Alpaca position rows (copies) with ``name``: a coin's from ``lab.desk.intel.COIN_NAMES``, a US one's from the intel
    job's cached asset list (``lab.desk.intel.asset_names``, never a broker call). Null when unknown, never the ticker;
    an existing name is kept."""
    from lab.desk import intel
    names = intel.asset_names()
    return [p | {'name': p.get('name') or intel.asset_name(p.get('symbol'), p.get('asset_class'), names)} if isinstance(p, dict) else p
            for p in positions or []]


# Position risk facts, served from what the account job holds (``stops``, ``sleeves``, rows' ``stale_quote``), never by
# changing what the trader does. The stale check fails open, so a row without ``stale_quote`` is "not flagged", not
# fresh.
STOP_NEAR = 0.01  # a mark within 1% of a stop checked during the session (``NEAR_TRIGGERS``) is 'near' it


# Stops a mark can reach before the next daily close: the minute check (``lab.trading.live.check_intraday_stops``) and the AI
# idea stop checked every trader pass (``lab.trading.live.refresh_ai_sleeve``).
NEAR_TRIGGERS = ('intraday', 'trader_pass')


STOP_ORDER = {'intraday': 0, 'trader_pass': 1, 'daily_close': 2}  # ``positions_index[].stops`` order, then by sleeve


AI_SLEEVE = 'ai-ideas'  # lab.trading.live.AI_SLEEVE (not imported: lab/trading/live.py loads the venue clients)


# A sleeve stop is long only (lab/trading/exits.py's ATR overlay sells the sleeve's share): a sell stop below the mark. An AI
# idea stop has its idea's side.
SLEEVE_STOP_SIDE = 'long'


def stop_trigger(rule):
    """How a stop is checked, from its ``lab.trading.live.stop_levels`` rule text: ``'intraday'`` or ``'daily_close'``."""
    return 'intraday' if 'every minute' in str(rule or '') else 'daily_close'


def idea_stops(symbol, ideas, row=None):
    """The open AI ideas' stops on ``symbol``: ``{sleeve: 'ai-ideas', level, rule, trigger: 'trader_pass', share_usd,
    blocked: false, side}`` per open Alpaca idea in ``ideas``. The level is where ``lab.trading.live.refresh_ai_sleeve``
    exits it: long ``entry × (1 − stop_pct/100)``, short ``entry × (1 + stop_pct/100)``. ``side`` is the idea's
    own (not the net row's). ``share_usd``: the idea's shares at ``current_price``, else ``|market_value|``; null
    without either. Only ``status: 'open'`` has a live stop."""
    key, out = symbol_key(symbol), []
    for idea in (ideas.values() if isinstance(ideas, dict) else ()):
        if not isinstance(idea, dict) or symbol_key(idea.get('symbol')) != key or idea.get('status') != 'open':
            continue
        entry, pct, side = _num(idea.get('entry_price')), _num(idea.get('stop_pct')), idea.get('side')
        if idea.get('venue', 'alpaca') != 'alpaca' or side not in ('long', 'short') or not entry or not pct or pct <= 0:
            continue
        mark, shares = _num((row or {}).get('current_price')), _num(idea.get('shares'))
        value = abs(shares * mark) if shares is not None and mark is not None else abs(_num((row or {}).get('market_value')) or 0) or None
        out.append({'sleeve': AI_SLEEVE, 'level': round(entry * (1 + pct / 100 if side == 'short' else 1 - pct / 100), 6),
                    'rule': f'AI idea stop {pct:g}%, checked every 5 minutes from the 09:30 bell to 15 minutes before the close',
                    'trigger': 'trader_pass',
                    'share_usd': round(value, 2) if value is not None else None, 'blocked': False, 'side': side})
    return out


def position_stops(symbol, stops, sleeves, ideas=None, row=None):
    """``positions_index[].stops``: every live sleeve's stop on ``symbol`` and every open AI idea's (``idea_stops``):
    minute-checked first, then trader-pass, then daily-close, each by sleeve, as ``{sleeve, level, rule, trigger,
    share_usd, blocked, side}`` (``side``: ``'long'`` for a sleeve stop, ``SLEEVE_STOP_SIDE``; the idea's own for
    an AI stop). ``stops`` is ``lab.trading.live.stop_levels``' ``{sleeve: {coin: {stop, rule, blocked, …}}}``. Only
    sleeves in ``sleeves`` (the journal's live sleeves) count, since a killed or retired sleeve's leftover exit is
    checked by nothing; without ``sleeves`` none is claimed ([]). ``share_usd``: the sleeve's dollar target
    (``slim_sleeves``), null for a ``shares`` sleeve. AI stops count only while ``ai-ideas`` is in ``sleeves``. A
    fired (``blocked``) stop is left out: the trader never checks it again and its target is dropped, so every
    served stop is ``blocked: false``."""
    key, out = symbol_key(symbol), []
    if not isinstance(sleeves, dict):
        return out
    for sleeve, coins in (stops or {}).items():
        if sleeve not in sleeves:  # a killed or retired sleeve's leftover exit record
            continue
        for coin, v in (coins.items() if isinstance(coins, dict) else ()):
            if symbol_key(coin) != key or not isinstance(v, dict) or _num(v.get('stop')) is None:
                continue
            if v.get('blocked'):  # fired: never checked again, and its sleeve's target is gone (docstring)
                continue
            s = sleeves.get(sleeve)
            usd = isinstance(s, dict) and s.get('unit') == 'usd'
            targets = (s.get('targets') if usd else None) or {}
            share = next((_num(t) for c, t in targets.items() if symbol_key(c) == key), None)
            out.append({'sleeve': sleeve, 'level': v['stop'], 'rule': v.get('rule'), 'trigger': stop_trigger(v.get('rule')),
                        'share_usd': share, 'blocked': bool(v.get('blocked')), 'side': SLEEVE_STOP_SIDE})
    if AI_SLEEVE in sleeves:  # as for the other sleeves: the journal's live AI sleeve (every trader pass writes it)
        out += idea_stops(symbol, ideas, row)
    return sorted(out, key=lambda s: (STOP_ORDER.get(s['trigger'], len(STOP_ORDER)), s['sleeve']))


def stop_state(row, stops, price=None):
    """``positions_index[].stop_state`` from the row's mark (``price``, else ``current_price``) and its non-blocked
    ``stops``: ``'through'`` at or beyond a stop on that stop's own ``side`` (the row's when it has none; a
    daily-close stop then sells only if the close is through too); ``'near'`` within ``STOP_NEAR`` of a
    session-checked stop (``NEAR_TRIGGERS``); else None. A mark, not a decision."""
    price = _num(price) if price is not None else _num(row.get('current_price')) if isinstance(row, dict) else None
    live = [s for s in stops or [] if not s.get('blocked') and _num(s.get('level')) is not None]
    if not price or not live:
        return None
    row_side = str(row.get('side')).lower()
    if any((price >= s['level']) if str(s.get('side') or row_side).lower() == 'short' else (price <= s['level']) for s in live):
        return 'through'
    if any(s['trigger'] in NEAR_TRIGGERS and abs(price - s['level']) / price <= STOP_NEAR for s in live):
        return 'near'
    return None


def stop_distance(stop, price, row=None):
    """``distance_pct`` (on ``current_price``) and ``distance_pct_ref`` (on ``stop_ref.price``): the signed fraction
    of ``price`` to the stop on its own ``side`` (the row's without one): ``(price − level) / price`` long,
    ``(level − price) / price`` short; positive is room left. 6 places, small values kept at ±0.000001 so it is ≤
    0 exactly when ``stop_state`` says through. None without price or level."""
    level, price = _num((stop or {}).get('level')), _num(price)
    if not level or not price or price <= 0:
        return None
    short = str((stop or {}).get('side') or (row or {}).get('side')).lower() == 'short'
    d = ((level - price) if short else (price - level)) / price
    return round(d, 6) or (math.copysign(1e-6, d) if d else 0.0)  # never rounded across zero: its sign is ``stop_state``'s


# ``positions_index`` marks: whether a US mark is the regular close or an extended-hours print, and a stale coin's stops
# judged on its live quote (``stop_ref``). From terminal/marketdata.py's cache (``marketdata.marks``), never a fetch per
# request; ``accounts.marks_status`` says when it was read and which feed failed.
MARK_REF_SOURCE = 'alpaca quote mid'


MARK_QUOTE_MAX_AGE = 300  # seconds: a cached coin quote read longer ago than this (at the response) is not served


STALE_MARK = 'stale mark'  # ``stop_basis_label`` of a stale coin: ``stop_state`` is judged on its last trade


# ``stop_basis_label`` of a stale coin without ``stop_ref``: the quote read failed, or the cache was not read since
# start.
STALE_FAILED, STALE_UNREAD = 'stale mark (quote read failed)', 'stale mark (quote not read yet)'


CLOSE_FEEDS = ('sip', 'iex', 'refresh')  # ``marks_status.errors`` keys that leave a session close unread


QUOTE_FEEDS = ('quotes', 'refresh')  # and those that leave a stale coin's quote unread


REGULAR_TICK = 0.005  # USD: a mark within half a cent of the session close is that close (``mark_hours: 'regular'``)


def _coin_pair(symbol):
    """An Alpaca crypto position symbol as its data pair: ``YFIUSD`` -> ``YFI/USD`` (a pair is kept as it is)."""
    s = str(symbol or '').upper()
    return s if '/' in s else f'{s[:-3]}/USD' if s.endswith('USD') and len(s) > 3 else s


def marks_status(snapshot):
    """``accounts.marks_status``: what ``marketdata.marks()`` last did, so a failed read is never served as not made
    yet. ``{at, state, errors}``: ``at`` the last refresh (null before the first), ``errors`` ``{feed: {error,
    at}}`` per feed whose latest read failed (``sip``, ``iex``, ``quotes``, ``refresh``), ``state``
    ``'not_read'``, ``'failed'`` or ``'ok'``."""
    snap = snapshot if isinstance(snapshot, dict) else {}
    errors = {str(k): {'error': v.get('error'), 'at': v.get('at')} for k, v in (snap.get('errors') or {}).items() if isinstance(v, dict)}
    return {'at': snap.get('at'), 'state': 'not_read' if not snap.get('at') else 'failed' if errors else 'ok', 'errors': errors}


def stale_label(status):
    """``stop_basis_label`` of a stale coin without ``stop_ref``: ``STALE_FAILED``, ``STALE_UNREAD`` or
    ``STALE_MARK``."""
    if not isinstance(status, dict):
        return STALE_MARK
    if any(k in QUOTE_FEEDS for k in status.get('errors') or {}):
        return STALE_FAILED
    return STALE_UNREAD if status.get('state') == 'not_read' else STALE_MARK


def us_mark(row, as_of, session, closes):
    """A US row's mark facts ``{session_close, mark_hours, ext_change_usd, mark_at}``; ``mark_at`` is the account
    read's ``asOf``. In regular hours (``marketdata.nyse_session``): ``mark_hours 'regular'``, ``ext_change_usd``
    0, no ``session_close``. Outside: ``session_close`` ``{price, session, basis, source}`` from ``closes``
    (``basis`` ``'sip'`` or ``'iex'``); ``mark_hours`` ``'regular'`` when the mark is that close (within
    ``REGULAR_TICK``), else ``'extended'``; ``ext_change_usd`` the move since the close times ``qty``. Each null
    when unknowable."""
    out = {'session_close': None, 'mark_hours': None, 'ext_change_usd': None,
           'mark_at': as_of.strftime('%Y-%m-%dT%H:%M:%SZ') if as_of else None}
    if as_of is None or session is None:
        return out
    if session['state'] == 'regular':
        return out | {'mark_hours': 'regular', 'ext_change_usd': 0.0}
    c = (closes or {}).get(str(row.get('symbol') or '').upper())
    close = _num(c.get('price')) if isinstance(c, dict) and c.get('session') == session['session'] else None
    if not close or c.get('basis') not in marketdata.CLOSE_SOURCES:
        return out
    out['session_close'] = {'price': close, 'session': c['session'], 'basis': c['basis'], 'source': marketdata.CLOSE_SOURCES[c['basis']]}
    price, qty = _num(row.get('current_price')), _num(row.get('qty'))
    if price is not None and qty is not None:
        extended = abs(price - close) >= REGULAR_TICK
        out['mark_hours'] = 'extended' if extended else 'regular'
        out['ext_change_usd'] = round(qty * (price - close) * 100) / 100 + 0.0 if extended else 0.0
    return out


def coin_mark(row, quotes, at):
    """A stale coin's ``mark_ref``: ``{price, source: 'alpaca quote mid', at}`` from its latest Alpaca quote, only
    when read at most ``MARK_QUOTE_MAX_AGE`` before ``at`` and newer than the row's last trade. None otherwise or
    for an unflagged row."""
    stale = row.get('stale_quote')
    q = (quotes or {}).get(_coin_pair(row.get('symbol'))) if isinstance(stale, dict) else None
    if not isinstance(q, dict) or not _num(q.get('price')) or q['price'] <= 0:
        return None
    read, quoted, last = _utc_at(q.get('read_at')), _utc_at(q.get('at')), _utc_at(stale.get('last_trade_at'))
    if at is None or read is None or quoted is None or (at - read).total_seconds() > MARK_QUOTE_MAX_AGE or (last and quoted <= last):
        return None
    return {'price': q['price'], 'source': MARK_REF_SOURCE, 'at': q.get('at')}


def position_index(positions, stops=None, sleeves=None, ideas=None, marks=None, status=None):
    """Every position, compact. With the account job's ``stops`` and live ``sleeves`` (``ideas``:
    ``accounts.ai_ideas.ideas``) each row carries ``stops`` (``position_stops``) and ``stop_state``, and its
    ``exit_rule`` is rebuilt from the non-blocked stops' rules. ``marks`` (``row_marks``) adds mark facts. A row
    with ``stops`` also serves each stop's ``distance_pct`` on ``current_price``, ``stop_basis_label``
    (``'mark'``, ``'stale mark'``, ``STALE_FAILED`` or ``STALE_UNREAD``; ``status``: ``marks_status``) and
    ``stop_ref``: null, or for a row with a ``mark_ref`` ``{price, basis: 'quote_mid', label: 'alpaca quote mid',
    at, state}`` with ``distance_pct_ref``. ``stop_state`` stays on ``current_price``, which the Desk's stop cells
    use."""
    out = []
    for p in positions or []:
        row = {k: p[k] for k in INDEX_FIELDS if p.get(k) is not None} | {'name': p.get('name')}  # null when unknown
        if marks is not None:
            row.update(marks.get(symbol_key(p.get('symbol'))) or {})
        if stops is not None and isinstance(sleeves, dict):
            ref = row.get('mark_ref') if isinstance(row.get('mark_ref'), dict) else None
            mark = _num(p.get('current_price'))
            row['stops'] = [s | {'distance_pct': stop_distance(s, mark, p)}
                            | ({'distance_pct_ref': stop_distance(s, ref['price'], p)} if ref else {})
                            for s in position_stops(p.get('symbol'), stops, sleeves, ideas, p)]
            row['stop_state'] = stop_state(p, row['stops'])
            row['stop_basis_label'] = 'mark' if not p.get('stale_quote') else STALE_MARK if ref else stale_label(status)
            row['stop_ref'] = {'price': ref['price'], 'basis': 'quote_mid', 'label': MARK_REF_SOURCE, 'at': ref.get('at'),
                               'state': stop_state(p, row['stops'], ref['price'])} if ref else None
            row.pop('exit_rule', None)
            rule = '; '.join(sorted({s['rule'] for s in row['stops'] if not s['blocked'] and s['rule']}))
            if rule:
                row['exit_rule'] = rule
        out.append(row)
    return out

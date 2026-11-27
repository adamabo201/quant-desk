"""The stock lookup (#2941): the desk's view on one ticker, held or not, and what the ``ai-ratings`` sleeve does about it.

``GET /api/lookup?symbol=`` (``terminal/service.py``) serves ``view``. It joins what is stored, with no model call and no
fetch: the newest rating (``lab.ratings.store``), the committed universe (``lab.ratings.universe``), the trader's state
file and its decision trace. The action is the trader's own decision worded for one name: ``action`` calls the pure
``ratings_selection`` and ``ratings_exits`` that ``refresh_ratings_sleeve`` sizes from (``lab.trading.live_sleeves``),
so the reason shown cannot drift from the reason traded. Nothing here sends, sizes or plans an order.

Earnings and headlines are not repeated here: ``/api/earnings?symbols=`` serves any ticker and the desk payload's
``news`` carries the headlines; the page reads both (one home per figure).
"""
from __future__ import annotations

import functools
from datetime import datetime, timezone
from pathlib import Path

from lab.desk import evidence
from lab.ratings import schema, store, universe

DECISIONS_MAX = 10
SOURCES = {
    'rating': 'desk.sqlite ratings, newest per name (lab.ratings.store)',
    'universe': 'lab/ratings/universe.csv (lab.ratings.universe)',
    'action': 'state.json ai-ratings sleeve and its stops, worded by lab.trading.live_sleeves.ratings_selection',
    'position': 'state.json sleeves (lab.trading.live_view.position_owners)',
    'decisions': 'decision_trace.jsonl (lab.trading.decision_trace)',
}


def symbol(raw) -> str | None:
    """``raw`` upper-cased when it is a ticker the ratings contract takes (``lab.ratings.schema.SYMBOL``), else None."""
    s = str(raw or '').strip().upper()
    return s if schema.SYMBOL.match(s) else None


def _sentence(code: str, **kw) -> str:
    top = kw.get('top')
    return {
        'no_rating': 'No rating stored: the sleeve cannot buy it.',
        'out_of_universe': 'Outside the ratings universe: shown for reading only, the sleeve never trades it.',
        'underweight': 'Underweight: scored only, no short.',
        'neutral': 'Neutral: the sleeve buys only Overweights.',
        'stale_rating': f"Not bought: {kw.get('why')}.",
        'stopped': f"Not bought: {kw.get('why')}.",
        'beyond_top': (f"Held, but ranked {kw.get('rank')} of {kw.get('of')}: sold at the next weekly rebalance, the "
                       f"sleeve holds the top {top}." if kw.get('held') else
                       f"Not bought: Overweight, ranked {kw.get('rank')} of {kw.get('of')}, the sleeve holds the top "
                       f"{top}."),
        'buys_next_rebalance': (f"Picked at the next weekly rebalance: Overweight, ranked {kw.get('rank')} of "
                                f"{kw.get('of')}, inside the top {top}; sized there at equal risk."),
        'held': (f"Held: Overweight, ranked {kw.get('rank')} of {kw.get('of')}, inside the top {top}; kept at the next "
                 "weekly rebalance."),
        'sells_next_session': f"Sells at the next open session: {kw.get('why')}.",
        'switch_off': 'Parked: the sleeve is switched off (AI_RATINGS_TRADE is not 1), so it buys nothing.',
        'killed_or_paused': f"The sleeve plans nothing: {kw.get('why')}.",
    }[code]


def action(symbol: str, newest: dict[str, dict], names: set[str], journal: dict, now: datetime,
           trade_on: bool) -> dict:
    """What the ``ai-ratings`` sleeve does about ``symbol`` at the next session it can act in: ``{code, text, rank,
    of}``, and ``would`` (the same shape) when the sleeve is switched off, paused or killed, so the reason stays
    readable while it is parked. ``newest`` is the newest rating per symbol (any asset: the sleeve reads the stocks
    only, as ``refresh_ratings_sleeve`` does), ``names`` the universe."""
    from lab.trading import live
    from lab.trading.live_sleeves import _book_held, ratings_exits, ratings_selection
    sleeve = (journal.get('sleeves') or {}).get(live.RATINGS_SLEEVE) or {}
    old = {s: int(q) for s, q in (sleeve.get('shares') or {}).items() if q}
    state = journal.get(live.RATINGS_BOOK.state) or {}
    rated = newest.get(symbol)
    newest = {s: r for s, r in newest.items() if r.get('asset') == 'stock'}
    exits = ratings_exits(old, newest, names, now)
    keep = {s: q for s, q in old.items() if s not in exits}
    r = newest.get(symbol)
    out = {'code': None, 'text': None, 'rank': None, 'of': None}
    if symbol in exits:
        out['code'], out['text'] = 'sells_next_session', _sentence('sells_next_session', why=exits[symbol])
    elif r is None and rated is None:
        out['code'] = 'no_rating'
    elif r is None or symbol not in names:
        out['code'] = 'out_of_universe'
    elif r['rating'] == 'UW':
        out['code'] = 'underweight'
    elif r['rating'] != 'OW':
        out['code'] = 'neutral'
    else:
        pick = ratings_selection(newest, names, state.get('stopped') or {}, keep, now)
        if symbol in pick['held_back']:
            why = pick['held_back'][symbol]
            out['code'] = 'stopped' if symbol in pick['stopped'] else 'stale_rating'
            out['text'] = _sentence(out['code'], why=why)
        else:
            rank, of = pick['ranked'].index(symbol) + 1, len(pick['ranked'])
            inside = symbol in pick['chosen']
            out.update(rank=rank, of=of, code=('held' if symbol in keep else 'buys_next_rebalance') if inside
                       else 'beyond_top')
            out['text'] = _sentence(out['code'], rank=rank, of=of, top=live.RATINGS_TOP_N, held=symbol in keep)
    out['text'] = out['text'] or _sentence(out['code'])
    held = _book_held(journal, live.RATINGS_BOOK)
    if held or not trade_on:
        code = 'killed_or_paused' if held else 'switch_off'
        why = (held or {}).get('reason') or (held or {}).get('skipped')
        return {'code': code, 'text': _sentence(code, why=why), 'rank': out['rank'], 'of': out['of'], 'would': out}
    return out


@functools.lru_cache(maxsize=4)
def _universe(path: str, stamp: tuple) -> dict[str, dict]:
    return {r['symbol']: r for r in universe.load(Path(path))}


def universe_rows(path: Path = universe.CSV_PATH) -> dict[str, dict]:
    """The committed universe by symbol, re-read only when the file changes."""
    st = path.stat()
    return _universe(str(path), (st.st_mtime_ns, st.st_size))


def state(path: Path) -> tuple[dict, dict]:
    """(journal, source) of the trader's state file: the sleeves, the latched kills and the ratings sleeve's own
    state (``week``, ``stopped``). A missing or unreadable file is a source with its reason, never an empty book."""
    from lab.trading import live

    def parse(doc):
        return {'sleeves': doc.get('sleeves') or {}, 'killed': doc.get('killed') or {},
                live.RATINGS_BOOK.state: doc.get(live.RATINGS_BOOK.state) or {}}
    value, error = evidence._load(Path(path), parse)
    if error:
        return {}, evidence.source('missing' if error == 'source_missing' else 'failed', None,
                                   'not_read_yet' if error == 'source_missing' else 'source_failed')
    return value, evidence.source('ok', evidence.iso(Path(path).stat().st_mtime))


def decisions(symbol: str, state_dir: Path) -> dict:
    """The decision trace records of ``symbol`` on the newest day it has any (at most ``DECISIONS_MAX``), or
    ``status`` ``not recorded`` with the trace's own reason: the trace writes records only for a sleeve that holds,
    targets or was stopped out of a name."""
    traces, src = evidence.traces(Path(state_dir))
    if src['status'] in ('failed', 'missing'):
        return {'status': 'unavailable' if src['status'] == 'failed' else 'not recorded', 'records': [],
                'reason': 'the decision trace could not be read' if src['status'] == 'failed'
                else 'no decision trace written yet', 'source': SOURCES['decisions'], 'as_of': None}
    mine = [t for t in traces['by_id'].values() if ((t.get('decision') or {}).get('symbol') or '').replace('/', '')
            == symbol.replace('/', '')]
    if not mine:
        return {'status': 'not recorded', 'records': [], 'reason': 'no sleeve holds or targets it',
                'source': SOURCES['decisions'], 'as_of': src['as_of']}
    day = max(str(t.get('decided_at') or '')[:10] for t in mine)
    rows = [t for t in mine if str(t.get('decided_at') or '')[:10] == day][-DECISIONS_MAX:]
    return {'status': 'recorded', 'day': day, 'source': SOURCES['decisions'], 'as_of': max(t.get('decided_at') or '' for t in rows),
            'records': [{'trace_id': t.get('trace_id'), 'decided_at': t.get('decided_at'), 'session': t.get('session'),
                         'sleeve': t.get('sleeve'), 'status': t.get('status'),
                         **{k: (t.get('decision') or {}).get(k) for k in ('reason_code', 'unit', 'target_qty', 'prior_qty', 'delta')}}
                        for t in rows]}


def view(symbol: str, con, journal: dict, journal_src: dict, state_dir: Path, now: datetime | None = None,
         names: dict[str, dict] | None = None, trade_on: bool | None = None) -> dict:
    """``GET /api/lookup?symbol=``: the desk's view on one ticker, the answer first. ``label`` (``store.LABEL``),
    ``symbol``, ``in_universe``, ``name`` and ``sector``; ``rating``: the newest stored rating (the whole validated
    document with ``age_days`` and ``stale`` past ``store.STALE_DAYS``) or null; ``action`` (``action``); ``position``:
    each sleeve's shares of the name and its ``owners``; ``decisions`` (``decisions``). Every part has its ``source``
    and ``as_of``; an unreadable state file makes ``action`` and ``position`` ``unavailable`` with the reason.
    ``on_demand`` (``on_demand_part``) is the "Rate this now" part: never the ``rating`` above, never the action's."""
    from lab.trading import live, live_view
    from lab.trading.live_sleeves import ratings_trade_on
    now = now or datetime.now(timezone.utc)
    names = universe_rows() if names is None else names
    row = names.get(symbol) or {}
    newest = {r['symbol']: r for r in store.newest(con)}
    rating = newest.get(symbol)
    if rating:
        age = round((now - datetime.fromisoformat(rating['at'].replace('Z', '+00:00'))).total_seconds() / 86400, 1)
        rating = {**rating, 'age_days': age, 'stale': age > store.STALE_DAYS}
    out = {'label': store.LABEL, 'symbol': symbol, 'in_universe': symbol in names, 'name': row.get('name'),
           'sector': row.get('sector'), 'as_of': now.isoformat(timespec='seconds'),
           'universe': {'source': SOURCES['universe'], 'as_of': row.get('as_of') or None},
           'rating': rating, 'rating_source': {'source': SOURCES['rating'], 'as_of': (rating or {}).get('at')}}
    if journal_src['status'] != 'ok':
        gone = {'status': 'unavailable', 'reason': f"the trader's state file: {journal_src['reason']}",
                'source': SOURCES['action'], 'as_of': None}
        out.update(action=gone, position={**gone, 'source': SOURCES['position']})
    else:
        on = ratings_trade_on() if trade_on is None else trade_on
        out['action'] = {**action(symbol, newest, set(names), journal, now, on), 'status': 'ok',
                         'source': SOURCES['action'], 'as_of': journal_src['as_of']}
        owners = live_view.position_owners(journal).get(symbol, [])
        shares = {name: (sl.get('shares') or {}).get(symbol) for name, sl in (journal.get('sleeves') or {}).items()
                  if isinstance(sl, dict) and (sl.get('shares') or {}).get(symbol)}
        out['position'] = {'status': 'ok', 'owners': owners, 'shares': shares, 'held': bool(shares),
                           'ratings_sleeve': live.RATINGS_SLEEVE in owners,
                           'source': SOURCES['position'], 'as_of': journal_src['as_of']}
    out['decisions'] = decisions(symbol, state_dir)
    out['on_demand'] = on_demand_part(symbol, con, now, rated=rating is not None, in_book=symbol in names)
    return out


def on_demand_part(symbol: str, con, now: datetime, rated: bool, in_book: bool) -> dict:
    """The lookup's "Rate this now" part (#2941 step D): ``rating``, the newest on-demand rating of the name
    (``lab.ratings.on_demand``, display only, with ``age_days``) or null; ``eligible`` and its ``reason`` (only a US
    stock outside the book, with no book rating); today's ``cap``, ``used`` and ``left``. Who may click is not
    decided here: ``POST /api/lookup/rate`` takes the owner's session only."""
    from lab.ratings import crypto, on_demand
    doc = on_demand.newest(con, symbol)
    if doc:
        age = round((now - datetime.fromisoformat(doc['at'].replace('Z', '+00:00'))).total_seconds() / 86400, 1)
        doc = {**doc, 'age_days': age, 'stale': age > store.STALE_DAYS}
    left = on_demand.allowance(con, now)
    stock = '/' not in symbol and symbol not in crypto.SYMBOLS
    reason = ('in the ratings book: the daily batch rates it' if in_book or rated else
              'on-demand ratings take a US stock or ETF' if not stock else
              'on-demand ratings are off' if not left['cap'] else
              f"all {left['cap']} of today's on-demand ratings are used" if not left['left'] else None)
    return {'label': on_demand.LABEL, 'rating': doc, 'eligible': reason is None, 'reason': reason,
            'cap': left['cap'], 'used': left['used'], 'left': left['left'], 'day': left['day'],
            'source': on_demand.SOURCE, 'as_of': (doc or {}).get('at')}

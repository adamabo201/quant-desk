"""Query parsing, field projection, the list routes' filters and paging, and the activity collapse: moved out of
terminal/service.py (the split plan, #2491). terminal/service.py binds every name here back.
A leaf: it never imports service, and reads nothing a test patches there."""

from datetime import datetime
from datetime import timezone
from scheduler import now_iso
from urllib.parse import parse_qsl
from view_common import SCREENERS
from view_common import _when
from view_common import symbol_key
import re


LIST_KINDS = ('positions', 'orders', 'kalshi_orders', 'signals', 'news', 'activity', 'fills', 'kalshi_fills', 'trades',
              'forecasts', 'intel_news', 'analyst_posts') + SCREENERS


LIST_LIMIT, LIST_MAX_LIMIT, LIST_MAX_OFFSET = 50, 200, 5000


DETAIL_KINDS = ('plan', 'experiment', 'forward_benchmark')


class BadQuery(ValueError):
    """A rejected query string; ``code`` is the JSON error the client sees."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def parse_query(query, allowed, max_len=200):
    """Each allowed key at most once, nothing else; short queries only (``max_len`` characters)."""
    if len(query) > max_len:
        raise BadQuery('bad_query')
    try:
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=bool(query), max_num_fields=len(allowed))
    except ValueError:
        raise BadQuery('bad_query') from None
    out = {}
    for key, value in pairs:
        if key not in allowed or key in out:
            raise BadQuery('bad_query')
        out[key] = value
    return out


# ``?fields=`` on the whole-body reads (Handler.API): dotted paths, a list applying the rest of the path to each object
# (``alphas.state``); unmatched paths are named in ``_missing``, never an error.
FIELDS_MAX, FIELDS_QUERY_MAX = 40, 1000


FIELD_PATH = re.compile(r'[A-Za-z0-9_]{1,64}(\.[A-Za-z0-9_]{1,64}){0,5}')


def take_fields(query):
    """``(query without fields, [path, ...] or None)``; ``bad_fields`` for a repeated, blank or malformed ``fields``."""
    if 'fields' not in (query or ''):
        return query, None
    if len(query) > FIELDS_QUERY_MAX:
        raise BadQuery('bad_query')
    try:
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True, max_num_fields=8)
    except ValueError:
        raise BadQuery('bad_query') from None
    picked = [v for k, v in pairs if k == 'fields']
    if not picked:
        return query, None
    paths = list(dict.fromkeys(p.strip() for p in picked[0].split(',')))
    if len(picked) > 1 or not 0 < len(paths) <= FIELDS_MAX or not all(FIELD_PATH.fullmatch(p) for p in paths):
        raise BadQuery('bad_fields')
    rest = '&'.join(part for part in query.split('&') if part.split('=', 1)[0] != 'fields')
    return rest, paths


def project(body, paths):
    """A copy of ``body`` with only ``paths`` (``take_fields``), plus ``_missing`` for unmatched ones; ``body`` is
    unchanged."""
    if not isinstance(body, dict):
        return body
    out, missing, taken = {}, [], []
    for path in sorted(paths, key=lambda p: p.count('.')):
        if any(path.startswith(t + '.') for t in taken):
            continue
        taken.append(path)
        if not _pick(body, path.split('.'), out):
            missing.append(path)
    if missing:
        out['_missing'] = sorted(missing)
    return out


def _pick(src, keys, dst):
    key, rest = keys[0], keys[1:]
    if not isinstance(src, dict) or key not in src:
        return False
    value = src[key]
    if not rest:
        dst[key] = value
        return True
    if isinstance(value, dict):
        sub = dst.get(key) if isinstance(dst.get(key), dict) else {}
        if _pick(value, rest, sub):
            dst[key] = sub
            return True
        return False
    if isinstance(value, list):
        held = dst.get(key)
        sub = held if isinstance(held, list) and len(held) == len(value) else [{} if isinstance(x, dict) else x for x in value]
        hits = [_pick(item, rest, sub[i]) for i, item in enumerate(value) if isinstance(item, dict) and isinstance(sub[i], dict)]
        if any(hits):
            dst[key] = sub
            return True
    return False


def projected(result, fields):
    """A route's ``(code, body)`` with ``project`` applied to a 200 when ``fields`` were asked for."""
    code, body = result
    return (code, project(body, fields)) if fields and code == 200 else (code, body)


def _bounded_int(value, default, lo, hi, code):
    if value is None:
        return default
    if not re.fullmatch(r'[0-9]{1,6}', value) or not lo <= int(value) <= hi:
        raise BadQuery(code)
    return int(value)


def list_query(query):
    """``kind`` (required), ``offset`` 0–5000 (default 0), ``limit`` 1–200 (default 50)."""
    return list_request(query)[:3]


# The filters a list takes besides its page, each additive: without one, a list is served as before. Any other list
# given one is ``bad_query``.
LIST_FILTERS = {'activity': ('exclude',), 'fills': ('symbol', 'since'), 'orders': ('since',), 'kalshi_orders': ('since',)}


# The time each list's ``since=`` compares (``order_since``): an Alpaca order's submission, a Kalshi demo order's send.
ORDER_TIME = {'orders': 'submitted_at', 'kalshi_orders': 'at'}


EXCLUDE_MAX = 12


SINCE = re.compile(r'\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2}(\.\d{1,6})?)?(Z|[+-]\d{2}:\d{2})?)?')


def since_param(value):
    """``since=``: an ISO date or time (an offset is converted, none is UTC; an unescaped ``+`` arriving as a space
    reads as ``+``) as the UTC second ``YYYY-MM-DDTHH:MM:SS``. ``bad_since`` otherwise."""
    value = value.replace(' ', '+')
    if not SINCE.fullmatch(value):
        raise BadQuery('bad_since')
    try:
        at = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        raise BadQuery('bad_since') from None
    at = at if at.tzinfo else at.replace(tzinfo=timezone.utc)
    return at.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')


def list_request(query):
    """``list_query``'s ``(kind, offset, limit)`` and the list's own filters (``LIST_FILTERS``), as a dict:

    * ``kind=activity``: ``exclude=<kind>[,<kind>…]`` (at most ``EXCLUDE_MAX``, ``[a-z_]``) drops those kinds;
      ``bad_exclude`` otherwise. * ``kind=fills``: ``symbol=`` (``symbol_key``: ``BTCUSD`` matches ``BTC/USD``;
      ``bad_symbol`` otherwise) and ``since=`` (``since_param``). * ``kind=orders`` and ``kind=kalshi_orders``:
      ``since=`` (``order_since``)."""
    q = parse_query(query, {'kind', 'offset', 'limit', 'exclude', 'symbol', 'since'})
    kind = q.get('kind')
    if kind not in LIST_KINDS:
        raise BadQuery('bad_kind')
    if set(q) - {'kind', 'offset', 'limit'} - set(LIST_FILTERS.get(kind, ())):
        raise BadQuery('bad_query')
    filters = {}
    if 'exclude' in q:
        kinds = q['exclude'].split(',')
        if len(kinds) > EXCLUDE_MAX or not all(re.fullmatch(r'[a-z_]{1,24}', k) for k in kinds):
            raise BadQuery('bad_exclude')
        filters['exclude'] = tuple(dict.fromkeys(kinds))
    if 'symbol' in q:
        if not re.fullmatch(r'[A-Za-z0-9./_:-]{1,40}', q['symbol']):
            raise BadQuery('bad_symbol')
        filters['symbol'] = symbol_key(q['symbol'])
    if 'since' in q:
        filters['since'] = since_param(q['since'])
    return (kind, _bounded_int(q.get('offset'), 0, 0, LIST_MAX_OFFSET, 'bad_offset'),
            _bounded_int(q.get('limit'), LIST_LIMIT, 1, LIST_MAX_LIMIT, 'bad_limit'), filters)


def fill_match(filters):
    """The ``symbol``/``since`` filters as a predicate on one fill row (ledger fills use ``fill_where``); None if
    unfiltered."""
    sym, since = filters.get('symbol'), filters.get('since')
    if not sym and not since:
        return None
    floor = datetime.fromisoformat(since).replace(tzinfo=timezone.utc) if since else None

    def keep(row):
        if not isinstance(row, dict) or (sym and symbol_key(row.get('symbol')) != sym):
            return False
        if floor is None:
            return True
        at = _when(row.get('at'))
        return at is not None and (at if at.tzinfo else at.replace(tzinfo=timezone.utc)) >= floor
    return keep


def fill_where(filters):
    """``(' WHERE …', args)`` for the ledger's ``fills`` table from ``filters``: ``symbol`` compared as ``symbol_key``,
    ``since`` against the stamp's UTC second, which every ledger stamp starts with ('' and [] without a filter)."""
    clauses, args = [], []
    if filters.get('symbol'):
        clauses.append("replace(upper(symbol), '/', '') = ?"); args.append(filters['symbol'])
    if filters.get('since'):
        clauses.append('substr(at, 1, 19) >= ?'); args.append(filters['since'])
    return (' WHERE ' + ' AND '.join(clauses) if clauses else ''), args


def order_since(kind, rows, since):
    """The ``orders`` / ``kalshi_orders`` rows sent at or after ``since``, in their order (Alpaca ``submitted_at``,
    Kalshi ``at``; ``ORDER_TIME``). Rows without a readable time are left out; ``rows`` unchanged without
    ``since``. Older working orders stay in ``accounts.alpaca_orders`` and ``kalshi_demo.resting_orders``."""
    if not since:
        return rows
    floor = datetime.fromisoformat(since).replace(tzinfo=timezone.utc)
    field = ORDER_TIME[kind]

    def keep(row):
        at = _when(row.get(field)) if isinstance(row, dict) and row.get(field) else None
        return at is not None and (at if at.tzinfo else at.replace(tzinfo=timezone.utc)) >= floor
    return [r for r in rows or [] if keep(r)]


def kalshi_orders_since(window, since):
    """``(rows, total)`` of ``/api/list?kind=kalshi_orders&since=``: the newest ``window`` demo orders
    ``order_since`` keeps and how many were sent at or after ``since`` (stored ``at`` is UTC ``isoformat``: its
    first 19 characters compare)."""
    from lab.predmarkets import kalshi_trader
    from lab.scanners import engine as scanners
    con = scanners._db()
    try:
        rows = order_since('kalshi_orders', kalshi_trader.orders_view(con, window)['orders'], since)
        total = con.execute('SELECT COUNT(*) FROM demo_orders WHERE substr(at, 1, 19) >= ?', (since,)).fetchone()[0]
        con.commit()
        return rows, total
    finally:
        con.close()


# The trader's in-line reconcile (every sleeve at target, nothing sent): not logged (``scheduler.QUIET_STATUSES``) and
# old rows never served.
IN_LINE = ('trader', 'Trader: in_line')


def quiet_activity(row):
    """An activity row the terminal does not serve (``IN_LINE``)."""
    return isinstance(row, dict) and (row.get('kind'), row.get('message')) == IN_LINE


def collapse_scans(rows):
    """Consecutive ``scan`` heartbeats fold into one row: the newest, which gains ``runs`` and ``since`` (the oldest
    folded ``at``) and keeps its ``id``, ``at``, ``message`` and ``data``. Any other row ends the run. The log
    itself stays complete; a scan's failure is an ``error`` row, never folded. ``rows`` are newest first."""
    out = []
    for r in rows:
        if r.get('kind') == 'scan' and out and out[-1].get('kind') == 'scan':
            out[-1]['runs'] += 1
            out[-1]['since'] = r.get('at')
        else:
            out.append({**r, 'runs': 1, 'since': r.get('at')} if r.get('kind') == 'scan' else r)
    return out


def detail_query(query):
    """``kind=plan``, or ``kind=experiment&name=<experiment>``."""
    q = parse_query(query, {'kind', 'name'})
    if q.get('kind') not in DETAIL_KINDS:
        raise BadQuery('bad_kind')
    if q['kind'] == 'plan' and 'name' in q:
        raise BadQuery('bad_query')
    if q['kind'] == 'experiment' and not re.fullmatch(r'[A-Za-z0-9_.-]{1,80}', q.get('name', '')):
        raise BadQuery('bad_name')
    if q['kind'] == 'forward_benchmark':
        from lab.desk.evidence import IDS
        if not IDS['sleeve'].fullmatch(q.get('name', '')):
            raise BadQuery('bad_name')
    return q['kind'], q.get('name')


def page(kind, items, offset, limit, total=None):
    """One page of a list from its newest row; with an unknown ``total`` the source returns one extra row, so
    ``more`` is exact."""
    items = items or []
    rows = items[offset:offset + limit]
    more = offset + len(rows) < total if total is not None else len(items) > offset + limit
    return {'kind': kind, 'offset': offset, 'limit': limit, 'total': total, 'more': more, 'items': rows, 'at': now_iso()}

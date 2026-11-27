"""The desk payload's parts, each cut down to what a page shows: the owners' theses, the sleeves and their history,
the intel and news rows, what drove an order, and the slim forms of forecasts, the ledger, research, runs,
reconciles and vetoes: moved out of terminal/service.py (the split plan, #2491).
terminal/service.py binds every name here back. A leaf: it never imports service, and reads no clock
(overnight_move and slim_plan, which do, stay)."""

from datetime import datetime
from datetime import timedelta
from datetime import timezone
from view_common import OPEN_STATUSES
from view_common import SCREENERS
from view_common import _num
from view_common import _utc_at
from view_common import _when
from view_common import symbol_key
from view_day import _ny
import traceback


def _f(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


# How many rows of each list the desk payload carries; the rest load on demand from /api/list.
DESK_ROWS = {'positions': 8, 'orders': 12, 'kalshi_orders': 10, 'news': 10, 'activity': 15, 'fills': 8,
             'kalshi_fills': 8, 'trades': 10, 'screener': 8, 'intel_news': 10}


CURVES = ('equity', 'benchmark_equity')


def owner_theses(positions):
    """Each owner's thesis once (positions carry "owner: hypothesis" per owner; the index rows do not)."""
    out = {}
    for p in positions or []:
        if not isinstance(p, dict):
            continue
        for text in p.get('thesis') or []:
            if not isinstance(text, str):
                continue
            for owner in p.get('owners') or []:
                if owner != 'ai-ideas' and text.startswith(f'{owner}: '):
                    out.setdefault(owner, text[len(owner) + 2:])
    return out


def slim_sleeves(sleeves):
    """The journal's sleeves without marks: tier, capital, forward model NAV (``nav``/``peak``, ``nav_basis:
    'model'``: targets on closes, before fees; fill NAV is ``alphas[].forward_fill``), last update and targets
    (``unit``)."""
    out = {}
    for name, s in (sleeves or {}).items():
        if isinstance(s, dict):
            crypto = bool(s.get('notional')) or s.get('kind') == 'crypto'
            out[name] = {k: s.get(k) for k in ('tier', 'kind', 'capital', 'nav', 'peak', 'updated') if s.get(k) is not None} | {
                'targets': (s.get('notional') if crypto else s.get('shares')) or {}, 'unit': 'usd' if crypto else 'shares'}
            if 'nav' in out[name]:
                out[name]['nav_basis'] = 'model'
    return out


def sleeve_history(runs, killed=None):
    """Per sleeve from executed sessions: first trade, latest session, model NAV per session, latest session's order
    count."""
    out = {}
    for r in runs or []:
        if not isinstance(r, dict) or not r.get('executed') or not r.get('at'):
            continue
        symbols = {o.get('symbol') for o in r.get('orders') or [] if isinstance(o, dict)}
        for name, s in (r.get('sleeves') or {}).items():
            if not isinstance(s, dict):
                continue
            h = out.setdefault(name, {'first': r['at'], 'nav': []})
            mine = set(s.get('shares') or {}) | set(s.get('notional') or {}) | set(s.get('weights') or {})
            h.update(last=r['at'], session=r.get('session'), tier=s.get('tier') or h.get('tier'), skipped=s.get('skipped'),
                     orders=len(symbols & mine))
            if _f(s.get('nav')) is not None:
                h['nav'].append([r['at'], s['nav']])
    for name, k in (killed or {}).items():
        if isinstance(k, dict):
            out.setdefault(name, {'nav': []})['killed'] = k
    for h in out.values():
        h['nav'] = h['nav'][-400:]
    return out


def scorecard_curves(rows, limit=200):
    """Cumulative settled P&L per scanner in the scorecard's own unit (1 contract per signal), oldest first,
    at most ``limit`` points each (the last point is always kept). ``rows``: (scanner, resolved_at, pnl)."""
    out = {}
    for scanner, at, pnl in rows or []:
        if _f(pnl) is None or not at:
            continue
        c = out.setdefault(scanner, [])
        c.append([at, round((c[-1][1] if c else 0.0) + pnl, 6)])
    for k, c in out.items():
        step = max(1, -(-len(c) // limit))
        out[k] = c[::step] + ([c[-1]] if (len(c) - 1) % step else [])
    return out


def desk_orders(orders, n):
    """The newest ``n`` orders plus every order still working."""
    orders = orders or []
    return orders[:n] + [o for o in orders[n:] if o.get('status') in OPEN_STATUSES]


def illiquid(row):
    """Too thin to show, unless we hold it: held names are never filtered out."""
    liquidity = row.get('liquidity') if isinstance(row.get('liquidity'), dict) else {}
    return bool(row.get('illiquid') or liquidity.get('illiquid')) and not row.get('held')


INTEL_ROWS = SCREENERS + ('standouts',)


# The intel job's major-stocks table feeds ``standouts`` only; no desk body serves it.
INTEL_UNSERVED = ('big_names', 'big_names_error')


def fraction_rows(rows):
    """``lab.desk.intel``'s percent changes (7.5 = +7.5%) as the terminal's fractions (read as fractions they showed
    +750%)."""
    return [r | {k: r[k] / 100 for k in ('change_pct', 'premarket_change') if _num(r.get(k)) is not None}
            for r in rows or [] if isinstance(r, dict)]


def intel_units(intel):
    """Every intel change as a fraction, once (``units`` marks a converted snapshot)."""
    if not isinstance(intel, dict) or intel.get('units') == 'fraction':
        return intel
    out = dict(intel) | {k: fraction_rows(intel.get(k)) for k in INTEL_ROWS if k in intel}
    if isinstance(intel.get('overview'), dict):
        out['overview'] = {**intel['overview'], 'groups': [{**g, 'rows': fraction_rows(g.get('rows'))}
                                                           for g in intel['overview'].get('groups') or [] if isinstance(g, dict)]}
    return out | {'units': 'fraction'}


def held_symbols(positions):
    """The Alpaca symbols a positions list holds, as ``lab.desk.regime.news_score`` reads them."""
    return {str(p['symbol']).replace('/', '') for p in positions or [] if isinstance(p, dict) and p.get('symbol')}


def rank_news(intel, positions=None):
    """``intel.news`` ordered by the served ``score`` (``lab.desk.regime.rank_news``: ``news_score`` on the held names)."""
    from lab.desk import regime
    return regime.rank_news(intel, held_symbols(positions))


def slim_intel(intel, n, news_n, positions=None):
    """Screeners without names the backend marks illiquid, the first ``n`` rows of each, and counts; news ranked by
    ``rank_news`` on ``positions``."""
    if not isinstance(intel, dict):
        return intel
    intel = intel_units(intel)
    out = {k: v for k, v in intel.items() if k not in SCREENERS + ('news',) + INTEL_UNSERVED}
    counts = {}
    for kind in SCREENERS:
        rows = [r for r in intel.get(kind) or [] if isinstance(r, dict) and not illiquid(r)]
        out[kind], counts[kind] = rows[:n], len(rows)
    news = rank_news(intel, positions)
    out['news'], counts['news'] = news[:news_n], len(news)
    return out | {'counts': counts}


# The signal inputs ``plan.value[.crypto].sleeves.<sleeve>.explain.<symbol>`` keeps in /api/desk: the close and the rule
# levels a chart draws (SMA and window, band edges, momentum and lookback). The rest is /api/detail?kind=plan.
EXPLAIN_KEPT = ('close', 'sma', 'sma_window', 'exit_below', 'enter_above', 'momentum', 'lookback')


def _slim_sleeves(sleeves):
    return {name: {**s, 'explain': {sym: {'close': x.get('close'), **{k: x[k] for k in EXPLAIN_KEPT[1:] if k in x}}
                                    for sym, x in s['explain'].items() if isinstance(x, dict)}}
            if isinstance(s, dict) and isinstance(s.get('explain'), dict) else s for name, s in (sleeves or {}).items()}


def _newest_bar(sleeves):
    """The newest ``data_through`` date of a preview's sleeves, None without a readable one."""
    days = []
    for s in (sleeves or {}).values() if isinstance(sleeves, dict) else ():
        try:
            days.append(datetime.strptime(str(s.get('data_through'))[:10], '%Y-%m-%d').date())
        except (AttributeError, ValueError):
            continue
    return max(days) if days else None


def crypto_bar(crypto, as_of):
    """``plan.value.crypto.bar``: ``{data_through, closes_at, complete}`` of the bar the crypto preview read (the
    newest sleeve ``data_through``, closing the next 00:00 UTC). ``complete``: closed at ``as_of`` (the earlier of
    now and the plan's computation), else its stops and exits are provisional. None without a readable
    ``data_through``."""
    through = _newest_bar((crypto or {}).get('sleeves'))
    if through is None:
        return None
    closes = datetime(through.year, through.month, through.day, tzinfo=timezone.utc) + timedelta(days=1)
    return {'data_through': through.isoformat(), 'closes_at': closes.strftime('%Y-%m-%dT%H:%M:%SZ'),
            'complete': as_of is not None and as_of >= closes}


def us_bar(sleeves, as_of):
    """``plan.value.bar``: ``{data_through, closes_at, complete}`` of the bar the US preview read (newest US sleeve
    ``data_through``; ``closes_at`` the NYSE close in UTC per ``lab.calendars.nyse``; ``complete`` as
    ``crypto_bar``). An in-session preview's orders are provisional until that close. ``closes_at``/``complete``
    null off the calendar; None without a readable ``data_through``."""
    from lab.calendars import nyse as nyse_calendar
    through = _newest_bar(sleeves)
    if through is None:
        return None
    out = {'data_through': through.isoformat(), 'closes_at': None, 'complete': None}
    if not nyse_calendar.covers(through) or through.weekday() >= 5 or through.isoformat() in nyse_calendar.HOLIDAYS:
        return out
    h, m = nyse_calendar.close_time(through)
    closes = datetime(through.year, through.month, through.day, h, m, tzinfo=_ny()).astimezone(timezone.utc)
    return out | {'closes_at': closes.strftime('%Y-%m-%dT%H:%M:%SZ'), 'complete': as_of is not None and as_of >= closes}


def order_drivers(order, sleeves, positions=None, crypto=False):
    """``plan.value[.crypto].orders[].drivers``: ``[{sleeve, held, planned, delta, unit}]``, largest ``|delta|``
    first, plus a ``drift`` row (#840) so the deltas sum to the order. One implementation,
    ``lab.desk.regime.order_drivers`` (``sleeves``: ``accounts.sleeves``; ``positions``: the account rows; ``crypto``:
    dollar unit). None without ``sleeves``."""
    from lab.desk import regime
    if not isinstance(sleeves, dict):
        return None
    return regime.order_drivers(order, {'sleeves': sleeves, **({'positions': positions} if isinstance(positions, list) else {})}, crypto)


def _with_drivers(orders, sleeves, stale=None, positions=None, crypto=False):
    """A plan's orders, each copied with its ``drivers`` (when ``sleeves`` is known; the drift row with ``positions``)
    and, for a stale book, the position row's ``stale_quote`` (``stale``: ``{symbol_key: stale_quote}``)."""
    out = []
    for o in orders or []:
        if isinstance(o, dict):
            o = {**o, **({'stale_quote': stale[symbol_key(o.get('symbol'))]} if symbol_key(o.get('symbol')) in (stale or {}) else {})}
            drivers = order_drivers(o, sleeves, positions, crypto)
            if drivers is not None:
                o['drivers'] = drivers
        out.append(o)
    return out


def slim_forecast(f):
    """A forecast with its latest market mark only; history and headlines come with /api/list?kind=forecasts."""
    marks = f.get('marks') or []
    return {k: v for k, v in f.items() if k not in ('marks', 'news', 'sources')} | {
        'marks': marks[-1:], 'marks_n': len(marks), 'news_n': len(f.get('news') or []), 'slim': True}


def slim_kalshi(view, n):
    if not isinstance(view, dict) or view.get('error'):  # a failed read stays {error, failed_at, last_ok_at}: no counts
        return view
    fills = view.get('recent_fills') or []
    return view | {'recent_fills': fills[:n], 'recent_fills_total': len(fills)}


def slim_ledger(summary, n):
    if not isinstance(summary, dict):
        return summary
    closed = summary.get('closed') or []
    total = sum(b.get('trades', 0) for b in (summary.get('by') or {}).values() if isinstance(b, dict))
    return {k: v for k, v in summary.items() if k != 'recent_fills'} | {'closed': closed[:n], 'closed_total': max(total, len(closed)),
                                                                          'recent_fills': (summary.get('recent_fills') or [])[:DESK_ROWS['fills']]}


# Top-level keys /api/research never serves (#538): unread study summaries. ``forecast_feed`` stays (both forecast
# playbooks read it). Saved fixtures carry them, so ``slim_research`` drops them there too.
RESEARCH_UNSERVED = frozenset({'studies', 'kalshi', 'kalshiWeather'})


def slim_research(r):
    """Experiments without their curves (/api/detail?kind=experiment), and without ``RESEARCH_UNSERVED``."""
    r = r if isinstance(r, dict) else {}
    board = dict(r.get('leaderboard') or {'experiments': []})
    board['experiments'] = [{k: v for k, v in e.items() if k not in CURVES} | {'curves': any(e.get(k) for k in CURVES)}
                            for e in board.get('experiments') or [] if isinstance(e, dict)]
    return {k: v for k, v in r.items() if k not in RESEARCH_UNSERVED} | {'leaderboard': board}


def _filled(status):
    return str(status or '').lower().startswith('filled')


def slim_run(run):
    """The latest session report without signal inputs, with its ``daily_loss`` block (#1196) when present.
    ``orders`` counts its orders; ``attempted``, ``accepted``, ``rejected``, ``unknown`` say what submissions came
    to (``lab.trading.live.run_summary``: a refused order never reaches the broker's list). Fills stay in the order list."""
    if not isinstance(run, dict):
        return run
    from lab.trading import live
    return {k: run.get(k) for k in ('id', 'at', 'session', 'executed', 'status', 'daily_loss') if run.get(k) is not None} | {
        'orders': len(run.get('orders') or []), 'ai_ideas': run.get('ai_ideas')} | live.run_summary(run)


RECENT_RUNS = 8  # accounts.recent_runs: about two days of sessions (crypto, open, close)


def recent_runs(runs, n=RECENT_RUNS):
    """The newest ``n`` session reports that sent an order, newest first, as ``slim_run`` without ``ai_ideas``; [] if
    none."""
    out = []
    for run in reversed(runs if isinstance(runs, list) else []):
        row = slim_run(run)
        if isinstance(row, dict) and row.get('attempted'):
            out.append({k: v for k, v in row.items() if k != 'ai_ideas'})
            if len(out) >= n:
                break
    return out


RECENT_RECONCILES = 8  # accounts.recent_reconciles: only reconciles that sent an order (at most 2 tries a symbol a day)


def recent_reconciles(reports, n=RECENT_RECONCILES):
    """The newest ``n`` reconcile reports that sent an order (``lab.trading.live.reconcile_history``), as ``recent_runs``
    rows."""
    return recent_runs(reports, n)


FRESH_AHEAD_S = 60  # a stamp further ahead of the read than this is a data fault, never "live"


def row_freshness(at, now, limit_s, running=False):
    """One served row's ``freshness`` (#3350; the public record's four states, ``service._public_freshness``):
    ``{state, as_of, age_min, limit_min}`` from the row's own stamp ``at`` and the read time ``now``. ``live`` within
    ``limit_s`` seconds; past it ``updating`` while the job that writes the row is ``running``, else ``delayed``;
    ``unavailable`` (``as_of`` and ``age_min`` null) when the stamp is missing, unreadable or ahead of ``now``."""
    when = _utc_at(at)
    limit = round(limit_s / 60, 1)
    if when is None or (when - now).total_seconds() > FRESH_AHEAD_S:
        return {'state': 'unavailable', 'as_of': None, 'age_min': None, 'limit_min': limit}
    age = max(0.0, (now - when).total_seconds())
    state = 'live' if age <= limit_s else 'updating' if running else 'delayed'
    return {'state': state, 'as_of': at, 'age_min': round(age / 60, 1), 'limit_min': limit}


def with_venue(row):
    """An activity row with its venue at the top level (#538 B4): ``venue`` is the row's ``data.venue``, or null when
    the event names none. ``data`` is left as written (``data.venue`` stays), and so is every other field; the row is
    copied."""
    if not isinstance(row, dict):
        return row
    data = row.get('data')
    return {**row, 'venue': data.get('venue') if isinstance(data, dict) else None}


def method_agreement(desk_body):
    """``agreement`` (``lab.desk.agreement.build``): where the rule sleeves, the AI analyst and the forecasts agree or
    disagree per instrument, from this body alone. A failure is served as ``{error}``, never as "no disagreement"."""
    try:
        from lab.desk import agreement
        return agreement.build(desk_body)
    except Exception as e:  # noqa: BLE001 - one view never blanks the desk
        traceback.print_exc()
        return {'error': f'{type(e).__name__}: {e}'[:160]}


VETO_SOURCE = 'lab/vetoes.py vetoes.jsonl: the records analyst.learning.vetoes serves and the ideas receipt cites'


def veto_record(store, book):
    """The AI sleeve's veto record (``store``: ``lab.desk.evidence.veto_state``'s ``(index, source)``) over Alpaca ideas
    posted since ``recorded_since``: ``analyst_vetoes``, ``rule_skips`` (passed over and never ``taken_later``),
    ``booked`` and ``ideas`` (their sum); ``rate`` = vetoes / ideas (null without one). Every count null when the
    store is ``missing`` or ``failed``."""
    state, src = store if isinstance(store, tuple) and len(store) == 2 else ({}, {'status': 'failed'})
    status = (src or {}).get('status') or 'failed'
    out = {'status': status, 'reason': (src or {}).get('reason'), 'source': VETO_SOURCE}
    counts = dict.fromkeys(('recorded_since', 'analyst_vetoes', 'rule_skips', 'booked', 'ideas', 'rate'))
    if status != 'ok':
        return out | counts
    vetoes, scores = state.get('vetoes') or {}, state.get('scores') or {}
    started = _when(state.get('started')) if state.get('started') else None
    analyst = [r for r in vetoes.values() if r.get('reason_code') == 'analyst_veto']
    rules = [r for vid, r in vetoes.items()
             if r.get('reason_code') != 'analyst_veto' and (scores.get(vid) or {}).get('status') != 'taken_later']
    skipped = {(str(r.get('post_at')), str(r.get('idea_id'))) for r in rules}
    book = book if isinstance(book, dict) else {}
    ideas = [i for i in [*(book.get('ideas') or {}).values(), *(book.get('closed') or [])] if isinstance(i, dict)]

    def booked_since(i):
        at = _when(i.get('doc_at')) if i.get('doc_at') else None
        return (started is not None and at is not None and at.tzinfo is not None and started.tzinfo is not None
                and at >= started and i.get('venue', 'alpaca') == 'alpaca' and (str(i.get('doc_at')), str(i.get('id'))) not in skipped)
    booked = sum(booked_since(i) for i in ideas)
    total = len(analyst) + len(rules) + booked
    return out | {'recorded_since': state.get('started'), 'analyst_vetoes': len(analyst), 'rule_skips': len(rules),
                  'booked': booked, 'ideas': total, 'rate': round(len(analyst) / total, 3) if total else None}


# The closed-idea fields the strategy detail lists (#3008); the thesis and sources stay in the journal and the CSV export.
CLOSED_IDEA_FIELDS = ('id', 'symbol', 'side', 'shares', 'entry_price', 'entered_at', 'exit_price', 'exited_at', 'exit_reason',
                      'gross_pnl', 'costs', 'pnl', 'return_pct', 'stop_pct', 'target_pct', 'conviction', 'vetoed')


def _veto_fields(record):
    """``slim_ai_ideas``' veto keys from a ``veto_record``."""
    return {'veto_n': record['analyst_vetoes'], 'veto_rate': record['rate'], 'veto_record': record}

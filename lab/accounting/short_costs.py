"""Short dividends and stressed borrow, recorded beside the model NAV (ADR 0019 OD6, owner decision 2026-10-14).

The kill rules read each sleeve's *model* NAV (``live.track_sleeve``): its target holdings marked from one session's
closes to the next, before fees. A short in that NAV pays no borrow and, because a mark is the close as loaded at the
time, gains the ex-dividend drop instead of paying the dividend. OD6: record both costs beside the model NAV for four
weeks, then the owner decides whether the kill basis includes them (a risk-reviewed migration, thresholds unchanged).

This module only records. Nothing in the trader reads what it writes, so targets, orders, the model NAV and the kills
are the same with or without it, and a failure here is logged and costs the session nothing (``live._short_costs``).

Per sleeve and per executed session, for the short holdings the model NAV just marked (the previous session's
``shares`` below zero, at its ``marks``), over the closes from the previous record's ``through`` to this one's:

* **borrow**: ``|shares| x mark x registry.BORROW[class] x days / 365``, the stressed annual rate the backtests charge
  (``lab.research.backtest``), ``days`` the calendar days between the two closes;
* **dividends**: ``|shares| x amount`` for every cash dividend whose ex-date falls after the previous close and on or
  before this one (Yahoo chart events, the source ``lab.data.loaders`` already prices from). A failed read records that
  short's dividends as ``unavailable`` for the step, never as zero, and skips the session's remaining reads.

``journal['short_costs'][sleeve]`` keeps the running totals and ``nav``: the model NAV's own step less the costs over
the previous capital, compounded from 1.0 at the first record (``nav *= model_nav / prev_model_nav - cost / capital``),
with its peak and drawdown, beside the model NAV and drawdown of the same session. The first session a sleeve is seen
only sets the baseline. ``review_at`` is four weeks after it.
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

from lab.research import registry

REVIEW_DAYS = 28
RECORDS = 40  # per sleeve: about eight weeks of daily records
BASIS = ('recorded beside the model NAV, never in it (ADR 0019 OD6): stressed borrow on the shorts the model NAV '
         'marked, and cash dividends with an ex-date between the two closes')
TIMEOUT = 5  # seconds per read; the first failed read skips the rest of the session's reads (the trader is waiting)
UA = {'User-Agent': 'Mozilla/5.0 (research-desk short-costs)'}


def _day(x) -> date:
    return x if isinstance(x, date) and not isinstance(x, datetime) else datetime.fromisoformat(str(x)[:10]).date()


def yahoo_dividends(symbol: str, after: date, through: date) -> list[tuple[str, float]]:
    """Cash dividends of ``symbol`` with an ex-date in ``(after, through]``, as ``[(ex_date, amount)]``."""
    start = datetime.combine(after, datetime.min.time(), timezone.utc)
    end = datetime.combine(through + timedelta(days=1), datetime.min.time(), timezone.utc)
    q = urllib.parse.urlencode({'period1': int(start.timestamp()), 'period2': int(end.timestamp()), 'interval': '1d',
                                'events': 'div'})
    req = urllib.request.Request(f'https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?{q}', headers=UA)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        res = json.loads(r.read())['chart']['result'][0]
    out = []
    for v in ((res.get('events') or {}).get('dividends') or {}).values():
        # Yahoo stamps an event at the session's open, 09:30 New York; the UTC date is the ex-date
        ex = datetime.fromtimestamp(int(v['date']), timezone.utc).date()
        if after < ex <= through and float(v.get('amount') or 0) > 0:
            out.append((ex.isoformat(), float(v['amount'])))
    return sorted(out)


def _class(symbol: str) -> str:
    return 'etf' if symbol in registry.ETFS else 'stock'


def record(journal: dict, name: str, prev: dict | None, nav: float, through, at: str, dividends=yahoo_dividends) -> dict:
    """Book one session of sleeve ``name`` into ``journal['short_costs']`` and return its summary. ``prev`` is the
    sleeve's journal entry before this session (the holdings ``nav``, its new model NAV, was marked from) and
    ``through`` the date of the closes that marked it."""
    book = journal.setdefault('short_costs', {})
    through = _day(through)
    state = book.get(name)
    if state is None or not state.get('through'):
        state = book[name] = {'since': at, 'review_at': (_day(at) + timedelta(days=REVIEW_DAYS)).isoformat(),
                              'basis': BASIS, 'through': through.isoformat(), 'borrow_usd': 0.0, 'dividends_usd': 0.0,
                              'dividends_unavailable': 0, 'model_nav': nav, 'nav': 1.0, 'peak': 1.0,
                              'records': []}
        return summary(state)
    after = _day(state['through'])
    if through <= after:  # a rerun on the same closes books nothing twice
        return summary(state)
    if not prev:  # the sleeve is new or came back (a revived kill): its model NAV restarted, so the baseline does too
        state.update(model_nav=nav, through=through.isoformat())
        return summary(state)
    marks, capital = prev.get('marks') or {}, prev.get('capital')
    days = (through - after).days
    items, borrow, divs, missing, down = [], 0.0, 0.0, [], None
    for s, q in sorted((prev.get('shares') or {}).items()):
        if q >= 0 or not marks.get(s):
            continue
        qty, mark = -float(q), float(marks[s])
        b = qty * mark * registry.BORROW[_class(s)] * days / 365
        item = {'symbol': s, 'shares': -qty, 'mark': mark, 'borrow_usd': round(b, 4)}
        try:
            if down:
                raise RuntimeError(down)
            paid = dividends(s, after, through)
            item['dividends'] = [[d, a] for d, a in paid]
            item['dividends_usd'] = round(sum(qty * a for _, a in paid), 4)
            divs += item['dividends_usd']
        except Exception as e:
            item['dividends'], item['dividends_usd'] = 'unavailable', None
            item['dividends_error'] = down or type(e).__name__
            down = down or f'skipped after a failed read ({type(e).__name__})'
            missing.append(s)
        borrow += b
        items.append(item)
    cost = borrow + divs
    prev_model = state.get('model_nav') or nav
    step = (nav / prev_model if prev_model else 1.0) - (cost / capital if capital else 0.0)
    state['nav'] = state['nav'] * step
    state['peak'] = max(state['peak'], state['nav'])
    state['model_nav'] = nav
    state['through'] = through.isoformat()
    state['borrow_usd'] = round(state['borrow_usd'] + borrow, 4)
    state['dividends_usd'] = round(state['dividends_usd'] + divs, 4)
    state['dividends_unavailable'] += len(missing)
    state['records'] = (state['records'] + [{'at': at, 'from': after.isoformat(), 'through': through.isoformat(),
                                             'days': days, 'capital': capital, 'borrow_usd': round(borrow, 4),
                                             'dividends_usd': round(divs, 4), 'dividends_unavailable': missing,
                                             'model_nav': nav, 'nav': state['nav'], 'shorts': items}])[-RECORDS:]
    return summary(state)


def summary(state: dict | None) -> dict | None:
    """One sleeve's totals without its records (what a session report and the desk serve)."""
    if not state:
        return None
    out = {k: state.get(k) for k in ('since', 'review_at', 'through', 'borrow_usd', 'dividends_usd',
                                     'dividends_unavailable', 'model_nav', 'nav', 'peak')}
    out['drawdown'] = state['nav'] / state['peak'] - 1 if state.get('peak') else None
    out['sessions'] = len(state.get('records') or [])
    return out


def view(book: dict | None) -> dict:
    """``/api/desk``'s ``short_costs``: every recorded sleeve's summary, with the basis line."""
    return {'basis': BASIS, 'sleeves': {k: summary(v) for k, v in sorted((book or {}).items())}}

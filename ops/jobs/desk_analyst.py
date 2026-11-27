"""Desk analyst job (docs/routines/desk-analyst.md), deterministic gate first.

Triggers, over a snapshot ``{"symbols": {SYM: {price, bid, ask, quote_at, bar: {date, low, high}, shortable,
easy_to_borrow}}, "ideas": [{symbol, side, size}]}``:
- ``price_mismatch:<SYM>``: the price is outside the bid/ask or outside the daily bar's low-high, beyond ``TOL``
  (the NOW 130.00 bug);
- ``bar_lag:<SYM>``: after the US open, the daily bar is dated before the quote's session (bars lag quotes);
- ``short_restricted:<SYM>``: a short idea, at any size tier (quarter-size passes included), on a name that is not
  shortable or not easy to borrow.
Nothing fired -> a 0-token row and exit 0. A fired check is acted on without a model: with ``--apply`` (or in the
scheduler) each is an ``anomalies`` row (its data as JSON), an ``activity`` row (kind ``system``, source ``desk
analyst job``: the Desk's activity panel, and ``records`` through the desk database) and the Live Control Tower
(#1220) is rewritten. Only a check not already recorded in the last 24 hours makes the one capped LLM call, whose
JSON ``{"notes": [{check, note}]}`` goes into those rows; a breach that persists costs nothing more. The job places
no order and posts no idea; a fired check is the signal not to size an idea on that name.

Live inputs (``load_desk``): the service's own ``/api/desk`` over loopback (``http://127.0.0.1:$PORT``, with
``DESK_ANALYST_TOKEN``) for held positions (price as the desk shows it) and open AI ideas, then Alpaca's IEX
snapshots and assets for bid/ask, the daily bar and shortability (``ALPACA_STRATEGY_KEY``/``_SECRET``; values never
printed).

CLI: ``python -m ops.jobs.desk_analyst [--input snapshot.json | --symbols NOW,GOOGL [--short NOW]] [--apply]``;
with neither input it reads the live desk.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from ops.jobs import common, control_tower

JOB = 'desk_analyst'
TOL = 0.005                  # 0.5% outside the quote or bar before a price counts as mismatched
US_OPEN_UTC = '14:30'        # the later of the EDT/EST opens: before it a quote may lead the bar legitimately
SYSTEM = ('You are the desk analyst of a paper/demo trading desk. Data checks fired; explain each in one line, say '
          'whether any idea on that name must wait. Never recommend a short a check flagged. Answer one JSON object.')


def _outside(x: float, lo: float, hi: float) -> bool:
    return x < lo * (1 - TOL) or x > hi * (1 + TOL)


def price_mismatch(s: dict) -> bool:
    p, bid, ask, bar = s.get('price'), s.get('bid'), s.get('ask'), s.get('bar') or {}
    if not isinstance(p, (int, float)):
        return False
    if isinstance(bid, (int, float)) and isinstance(ask, (int, float)) and 0 < bid <= ask and _outside(p, bid, ask):
        return True
    lo, hi = bar.get('low'), bar.get('high')
    return isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and 0 < lo <= hi and _outside(p, lo, hi)


def bar_lag(s: dict) -> bool:
    q, b = str(s.get('quote_at') or ''), str((s.get('bar') or {}).get('date') or '')
    return len(q) >= 16 and len(b) >= 10 and b[:10] < q[:10] and q[11:16] >= US_OPEN_UTC


def triggers(inputs: dict) -> list[str]:
    syms = inputs.get('symbols', {})
    fired = []
    for sym, s in sorted(syms.items()):
        if price_mismatch(s):
            fired.append(f'price_mismatch:{sym}')
        if bar_lag(s):
            fired.append(f'bar_lag:{sym}')
    for idea in inputs.get('ideas', []):
        s = syms.get(idea.get('symbol'), {})
        if str(idea.get('side', '')).lower() in ('short', 'sell_short') and \
                not (s.get('shortable') and s.get('easy_to_borrow')):
            tag = f"short_restricted:{idea['symbol']}"
            if tag not in fired:
                fired.append(tag)
    return fired


def prompt(inputs: dict, fired: list[str]) -> str:
    names = {t.split(':', 1)[1] for t in fired}
    data = {k: v for k, v in inputs.get('symbols', {}).items() if k in names}
    ideas = [i for i in inputs.get('ideas', []) if i.get('symbol') in names]
    return (f'Checks fired: {", ".join(fired)}\nData (JSON):\n{json.dumps(data, indent=1)}\nIdeas on these names: '
            f'{json.dumps(ideas)}\nAnswer {{"notes": [{{"check": "<the check as named above>", "note": "<=200 '
            f'chars: what is wrong, the likely cause, the hold"}}]}}, one note per check.')


def _alpaca(url: str) -> dict:
    req = urllib.request.Request(url, headers={'APCA-API-KEY-ID': os.environ.get('ALPACA_STRATEGY_KEY', ''),
                                               'APCA-API-SECRET-KEY': os.environ.get('ALPACA_STRATEGY_SECRET', '')})
    with urllib.request.urlopen(req, timeout=common.TIMEOUT_S) as r:
        return json.load(r)


def load_alpaca(symbols: list[str], shorts: list[str], prices: dict | None = None) -> dict:
    """Alpaca's view of ``symbols``; ``prices`` (the desk's own, a position's ``current_price``) win over the latest
    IEX trade, since a desk price that disagrees with the quote is what the check is for."""
    snaps = _alpaca('https://data.alpaca.markets/v2/stocks/snapshots?feed=iex&symbols=' + ','.join(symbols)) \
        if symbols else {}
    out = {}
    for sym in symbols:
        sn = snaps.get(sym) or {}
        q, t, bar = sn.get('latestQuote') or {}, sn.get('latestTrade') or {}, sn.get('dailyBar') or {}
        asset = _alpaca(f'https://paper-api.alpaca.markets/v2/assets/{sym}')
        out[sym] = {'price': (prices or {}).get(sym, t.get('p')), 'bid': q.get('bp'), 'ask': q.get('ap'),
                    'quote_at': q.get('t'), 'bar': {'date': bar.get('t'), 'low': bar.get('l'), 'high': bar.get('h')},
                    'shortable': asset.get('shortable'), 'easy_to_borrow': asset.get('easy_to_borrow')}
    return {'symbols': out, 'ideas': [{'symbol': s, 'side': 'short'} for s in shorts]}


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def from_desk(desk: dict) -> tuple[dict, list[dict]]:
    """``({symbol: desk price}, open ideas)`` from an ``/api/desk`` body: held Alpaca positions and open AI ideas."""
    acc = desk.get('accounts') or {}
    prices = {}
    for p in acc.get('alpaca_positions') or []:
        if isinstance(p, dict) and p.get('symbol') and _num(p.get('current_price')) is not None:
            prices[str(p['symbol']).upper()] = _num(p['current_price'])
    book = desk.get('ai_ideas') or acc.get('ai_ideas') or {}
    rows = book.get('open') if isinstance(book, dict) else book
    rows = list(rows.values()) if isinstance(rows, dict) else rows or []
    ideas = [{'symbol': str(r['symbol']).upper(), 'side': str(r.get('side') or r.get('direction') or '').lower(),
              'size': r.get('size')} for r in rows if isinstance(r, dict) and r.get('symbol')]
    return prices, ideas


def load_desk(base: str | None = None) -> dict:
    base = base or f"http://127.0.0.1:{os.environ.get('PORT', '8080')}"
    token = os.environ.get('DESK_ANALYST_TOKEN', '')
    req = urllib.request.Request(base + '/api/desk', headers={'Authorization': f'Bearer {token}'} if token else {})
    with urllib.request.urlopen(req, timeout=common.TIMEOUT_S) as r:
        desk = json.load(r)
    prices, ideas = from_desk(desk)
    out = load_alpaca(sorted(set(prices) | {i['symbol'] for i in ideas}), [], prices)
    out['ideas'] = ideas
    return out


def notes_from(res: common.Result) -> dict:
    notes = {}
    for n in (common.extract_json(res.output) or {}).get('notes') or []:
        if isinstance(n, dict) and n.get('check'):
            notes[str(n['check'])] = str(n.get('note') or '')[:200]
    return notes


def act(inputs: dict, res: common.Result, new: list[str], now: datetime, db: Path | None) -> tuple[str, str]:
    """Anomaly and activity rows for the checks not already recorded, then #1220; returns ``(status, what happened)``:
    ``act_error`` when #1220 could not be rewritten, with the rows that were written all the same and the reason."""
    from lab.core import activity
    notes = notes_from(res)
    syms = inputs.get('symbols', {})
    details = {c: {**syms.get(c.partition(':')[2], {}), 'note': notes.get(c)} for c in new}
    common.record_anomalies(JOB, new, details, now, db)
    for check in new:
        kind, _, sym = check.partition(':')
        activity.log('system', f"Data check {kind.replace('_', ' ')} on {sym}: {notes.get(check) or 'see anomalies'}",
                     source='desk analyst job', check=check)
    try:
        tower, status = (control_tower.update(db, apply=True, now=now) if new else 'not needed'), 'acted'
    except Exception as e:  # GitHub refused (#2272): the rows above stand, the reason is logged
        tower, status = f'not updated ({type(e).__name__}: {e})', 'act_error'
    return status, f'{len(new)} new anomaly row(s); #1220 {tower}'


def run(now: datetime | None = None, db: Path | None = None, inputs: dict | None = None, apply: bool = True,
        cfg: common.LLMConfig | None = None, llm: common.OneCall | None = None) -> common.Result:
    now = now or datetime.now(timezone.utc)
    try:
        inputs = inputs if inputs is not None else load_desk()
    except Exception as e:
        return common.log_event(JOB, 'load_error', e, db, now)
    new = [f for f in triggers(inputs) if f not in common.seen_recently(JOB, triggers(inputs), now, db)]
    res = common.run_job(JOB, inputs, triggers, prompt, SYSTEM, db=db, cfg=cfg, llm=llm, now=now,
                         needs_llm=lambda fired: bool(new))
    if res.fired and apply:
        try:
            common.log_event(JOB, *act(inputs, res, new, now, db), db, now)
        except Exception as e:
            common.log_event(JOB, 'act_error', e, db, now)
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--input', help='a saved snapshot instead of the live desk')
    ap.add_argument('--symbols', default='', help='comma-separated names to check at Alpaca')
    ap.add_argument('--short', default='', help='comma-separated names with a short idea')
    ap.add_argument('--apply', action='store_true', help='write anomaly and activity rows and #1220')
    a = ap.parse_args(argv)
    split = (lambda v: [x.strip().upper() for x in v.split(',') if x.strip()])
    if a.input:
        inputs = json.load(open(a.input, encoding='utf-8'))
    elif a.symbols:
        inputs = load_alpaca(split(a.symbols), split(a.short))
    else:
        inputs = None
    return common.report(JOB, run(inputs=inputs, apply=a.apply))


if __name__ == '__main__':
    sys.exit(main())

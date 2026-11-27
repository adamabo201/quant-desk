"""One-off, append-only evidence for the fill NAV (#2826): a seed attestation and the regulatory-fee catch-up line.

Neither edits a valuation record, the fill book or ``state.json``; each appends one line to its own file in the live
state dir, which ``lab.accounting.fill_nav`` reads (module doc, **Inception** and **Regulatory fees**). Both are dry runs
unless ``--apply`` is given, and both only read the broker (GETs through ``lab.trading.live.Alpaca``)::

    python -m lab.accounting.fill_attest seed --sleeve etf-sma-trend [--marks SPY=663.70,EFA=94.12] [--apply]
    python -m lab.accounting.fill_attest fee-catchup [--from 2026-09-28] [--apply]

* ``seed``: the sleeve's seeded inception record (the latest epoch's), the account's FILL activities before that
  inception for the seeded symbols, and the inception marks (``--marks``, else Alpaca IEX raw daily closes of the
  record's data date, labelled as such: they may differ by cents from the trader's own marks). Writes
  ``fill_nav.ATTESTATIONS``; ``fill_nav.check_attestation`` decides at serving time whether it proves the seed. A line
  equal to the last one for the same sleeve and inception (but for ``at``) is not written again.
* ``fee-catchup``: the account's regulatory FEE rows (REG/TAF/CAT) from ``--from`` (default: the first valuation's
  trade date) through the day before the fill book's first fee read (``fill_book.reg_fee_from`` in ``state.json``),
  split per trade date among the sleeves by ``fill_nav.allocate_fees`` with each day's parts rebuilt from the split
  records (``fill_splits.jsonl``) and the account's filled orders. The share no sleeve explains goes in the line's
  ``account`` rows. Writes ``fill_nav.FEE_CATCHUP``, at most one line ever (idempotent: a second run reports the line
  already recorded and writes nothing); the trader books it once at its next sync.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from lab.accounting import fill_nav

SCHEMA = 1
FILL_PAGE = 100
FILL_PAGES = 50
ORDER_PAGE = 500
ORDER_PAGES = 50


class AttestError(RuntimeError):
    """The evidence an attestation or catch-up needs could not be read in full: nothing is written."""


def _num(v) -> float | None:
    return fill_nav._num(v)


def seed_record(records: list[dict], sleeve: str) -> dict | None:
    """The sleeve's latest seeded inception record, or None."""
    rows = [r for r in records if r.get('sleeve') == sleeve and r.get('status') == 'inception'
            and str(r.get('reason') or '').startswith('seeded')]
    return rows[-1] if rows else None


def other_holders(records: list[dict], record: dict) -> dict[str, list[str]]:
    """{symbol: [sleeve]} of the other sleeves whose latest record at or before ``record`` holds a seeded symbol."""
    syms = {s for s, q in (record.get('holdings') or {}).items() if q}
    latest: dict[str, dict] = {}
    for r in records:
        if r.get('sleeve') and r.get('sleeve') != record.get('sleeve') and str(r.get('at')) <= str(record.get('at')):
            latest[r['sleeve']] = r
    out: dict[str, list[str]] = {}
    for name, r in sorted(latest.items()):
        for s, q in (r.get('holdings') or {}).items():
            if s in syms and abs(float(q or 0.0)) > 1e-12:
                out.setdefault(s, []).append(name)
    return out


def attest_seed(record: dict, fills: list[dict], marks: dict[str, float], mark_source: str,
                others: dict[str, list[str]], at: str) -> dict:
    """The attestation line for one seeded inception record: per seeded symbol the account's FILL ids before the
    inception, the net filled quantity (buys less sells), the buys' VWAP and the inception mark."""
    syms = sorted(s for s, q in (record.get('holdings') or {}).items() if q)
    start = fill_nav._now(record.get('inception'))
    out = {}
    for s in syms:
        rows = [f for f in fills if f.get('activity_type', 'FILL') == 'FILL' and f.get('symbol') == s
                and f.get('transaction_time') and fill_nav._now(f['transaction_time']) < start]
        signed = [(1 if str(f.get('side')).startswith('buy') else -1) * (_num(f.get('qty')) or 0.0) for f in rows]
        buys = [(q, _num(f.get('price')) or 0.0) for q, f in zip(signed, rows) if q > 0]
        bought = sum(q for q, _ in buys)
        out[s] = {'seeded': float(record['holdings'][s]), 'filled': round(sum(signed), 9),
                  'fill_ids': [f.get('id') for f in rows], 'order_ids': sorted({f.get('order_id') for f in rows if f.get('order_id')}),
                  'vwap': round(sum(q * p for q, p in buys) / bought, 6) if bought else None, 'mark': marks.get(s)}
    return {'schema': SCHEMA, 'id': f"seed:{record.get('sleeve')}:{record.get('inception')}", 'sleeve': record.get('sleeve'),
            'inception': record.get('inception'), 'record': record.get('id'), 'at': at,
            'source': 'Alpaca FILL activities before the inception', 'mark_source': mark_source,
            'symbols': out, 'others': others}


def day_parts(orders: list[dict], splits: dict[str, dict]) -> dict[str, dict[str, dict]]:
    """{trade date: {sleeve: {sold_usd, sold_qty, gross_usd}}} of the filled equity orders whose split is recorded:
    each sleeve's part is the filled quantity times its fraction (``fill_nav._settle``'s attribution)."""
    out: dict[str, dict[str, dict]] = {}
    for o in orders:
        rec = splits.get(o.get('client_order_id'))
        filled, price = _num(o.get('filled_qty')) or 0.0, _num(o.get('filled_avg_price'))
        if not rec or rec.get('kind') != 'shares' or not filled or not price or not o.get('filled_at'):
            continue
        sign = 1 if rec.get('side') == 'buy' else -1
        day = out.setdefault(fill_nav.trade_date(o['filled_at']), {})
        for name, f in (rec.get('split') or {}).items():
            q = sign * filled * float(f)
            part = day.setdefault(name, {'sold_usd': 0.0, 'sold_qty': 0.0, 'gross_usd': 0.0})
            part['gross_usd'] += abs(q) * price
            if q < 0:
                part['sold_usd'] += -q * price
                part['sold_qty'] += -q
    return out


def fee_catchup(rows: list[dict], parts: dict[str, dict[str, dict]], start: str, through: str, at: str) -> dict:
    """The one catch-up line: each trade date's regulatory FEE rows in ``[start, through]`` split by
    ``fill_nav.allocate_fees`` over that day's ``parts``; the rest is in ``account``, each row with its reason."""
    sleeves: dict[str, float] = {}
    account: list[dict] = []
    by_day: dict[str, list] = {}
    for r in rows:
        d = str(r.get('date') or '')[:10]
        if fill_nav.fee_kind(r) and start <= d <= through:
            by_day.setdefault(d, []).append(r)
    for d in sorted(by_day):
        shares, rest = fill_nav.allocate_fees(by_day[d], parts.get(d, {}))
        for name, usd in shares.items():
            sleeves[name] = sleeves.get(name, 0.0) + usd
        account += rest
    total = sum(abs(_num(r.get('net_amount')) or 0.0) for rs in by_day.values() for r in rs)
    return {'schema': SCHEMA, 'id': f'fee-catchup:{start}..{through}', 'from': start, 'through': through, 'at': at,
            'label': (f'catch-up: Alpaca regulatory fees (REG/TAF/CAT) of {start}..{through}, booked as 0 before the '
                      'fill book read them (#2826)'),
            'sleeves': {n: round(v, 6) for n, v in sorted(sleeves.items())}, 'account': account,
            'total': round(total, 6), 'rows': sum(len(v) for v in by_day.values()),
            'row_ids': [r.get('id') for d in sorted(by_day) for r in by_day[d]]}


# ------------------------------------------------------------------ broker reads (GET only)


def _fills(api, symbols: list[str], until: str) -> list[dict]:
    out, token = [], None
    for _ in range(FILL_PAGES):
        q = urllib.parse.urlencode({'until': until, 'direction': 'asc', 'page_size': FILL_PAGE,
                                    **({'page_token': token} if token else {})})
        rows = api.get(f'/v2/account/activities/FILL?{q}')
        if not isinstance(rows, list):
            raise AttestError('FILL activities: a page that is not a list')
        out += [r for r in rows if isinstance(r, dict) and r.get('symbol') in symbols]
        if len(rows) < FILL_PAGE:
            return out
        token = rows[-1].get('id') if isinstance(rows[-1], dict) else None
        if not token:
            raise AttestError('FILL activities: a full page without an id to page from')
    raise AttestError(f'FILL activities: more than {FILL_PAGES} pages')


def _orders(api, after: str, until: str) -> list[dict]:
    """Closed orders by a time walk (``census.order_time_walk``'s lesson: the id cursors do not advance)."""
    out, seen, cursor = [], set(), after
    for _ in range(ORDER_PAGES):
        q = urllib.parse.urlencode({'status': 'closed', 'after': cursor, 'until': until, 'direction': 'asc',
                                    'limit': ORDER_PAGE, 'nested': 'false'})
        rows = api.get(f'/v2/orders?{q}')
        if not isinstance(rows, list):
            raise AttestError('orders: a page that is not a list')
        fresh = [o for o in rows if isinstance(o, dict) and o.get('id') not in seen]
        seen |= {o.get('id') for o in fresh}
        out += fresh
        if len(rows) < ORDER_PAGE:
            return out
        cursor = max(str(o.get('submitted_at')) for o in rows if isinstance(o, dict))
        if not fresh:
            raise AttestError('orders: the time walk did not advance')
    raise AttestError(f'orders: more than {ORDER_PAGES} pages')


def _iex_closes(api, symbols: list[str], day: str) -> dict[str, float]:
    from lab.trading import live
    q = urllib.parse.urlencode({'symbols': ','.join(symbols), 'timeframe': '1Day', 'start': day, 'end': day,
                                'adjustment': 'raw', 'feed': 'iex'})
    body = api._call(f'{live.DATA_API}/v2/stocks/bars?{q}') or {}
    return {s: float(bars[-1]['c']) for s, bars in (body.get('bars') or {}).items() if bars}


def _splits(state_dir: Path) -> dict[str, dict]:
    path = Path(state_dir) / fill_nav.SPLITS
    out = {}
    if path.exists():
        for line in path.read_text().splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict) and r.get('cid') and r.get('split'):
                out[r['cid']] = r
    return out


def _append(path: Path, row: dict) -> None:
    with open(path, 'a') as f:
        f.write(json.dumps(row, default=str) + '\n')


# ------------------------------------------------------------------ commands


def run_seed(api, state_dir: Path, sleeve: str, marks: dict[str, float] | None = None, apply: bool = False,
             now: datetime | None = None) -> dict:
    records = fill_nav.read(state_dir)
    record = seed_record(records, sleeve)
    if record is None:
        return {'status': 'nothing to attest', 'reason': f'{sleeve} has no seeded inception record'}
    syms = sorted(s for s, q in (record.get('holdings') or {}).items() if q)
    if marks:
        source = 'given on the command line (--marks)'
    else:
        day = record.get('date')
        if not day:
            raise AttestError('the inception record has no data date: give --marks')
        marks, source = _iex_closes(api, syms, str(day)[:10]), f'Alpaca IEX raw daily close of {str(day)[:10]}'
    at = (now or datetime.now(timezone.utc)).isoformat()
    att = attest_seed(record, _fills(api, syms, record['inception']), marks, source, other_holders(records, record), at)
    check = fill_nav.check_attestation(record, att)
    same = [a for a in fill_nav.read_attestations(state_dir) if a.get('id') == att['id']]
    if same and {k: v for k, v in same[-1].items() if k != 'at'} == {k: v for k, v in att.items() if k != 'at'}:
        return {'status': 'already recorded', 'attestation': same[-1], 'check': check}
    if apply:
        _append(Path(state_dir) / fill_nav.ATTESTATIONS, att)
    return {'status': 'appended' if apply else 'dry run', 'attestation': att, 'check': check}


def run_catchup(api, state_dir: Path, start: str | None = None, apply: bool = False, now: datetime | None = None) -> dict:
    existing = fill_nav.read_catchups(state_dir)
    if existing:
        return {'status': 'already recorded', 'line': existing[0]}
    state = json.loads((Path(state_dir) / 'state.json').read_text())
    first = (state.get('fill_book') or {}).get('reg_fee_from')
    if not first:
        raise AttestError('the fill book has not read regulatory fees yet (no reg_fee_from): run after the first session')
    through = (date.fromisoformat(first) - timedelta(days=1)).isoformat()
    records = fill_nav.read(state_dir)
    start = start or min((fill_nav.trade_date(r['at']) for r in records if r.get('at')), default=through)
    rows = fill_nav._reg_fee_rows(api, start)
    if rows is None:
        raise AttestError(f'regulatory FEE activities unreadable from {start}')
    until = (date.fromisoformat(through) + timedelta(days=2)).isoformat() + 'T00:00:00Z'
    orders = _orders(api, (date.fromisoformat(start) - timedelta(days=1)).isoformat() + 'T00:00:00Z', until)
    at = (now or datetime.now(timezone.utc)).isoformat()
    line = fee_catchup(rows, day_parts(orders, _splits(state_dir)), start, through, at)
    if apply:
        _append(Path(state_dir) / fill_nav.FEE_CATCHUP, line)
    return {'status': 'appended' if apply else 'dry run', 'line': line}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog='python -m lab.accounting.fill_attest', description=__doc__.split('\n')[0])
    sub = p.add_subparsers(dest='cmd', required=True)
    s = sub.add_parser('seed')
    s.add_argument('--sleeve', required=True)
    s.add_argument('--marks', help='SYM=PX,... inception marks (default: Alpaca IEX raw closes of the data date)')
    s.add_argument('--apply', action='store_true', help='append the line (default: dry run)')
    c = sub.add_parser('fee-catchup')
    c.add_argument('--from', dest='start')
    c.add_argument('--apply', action='store_true', help='append the line (default: dry run)')
    a = p.parse_args(argv)
    from lab.trading import live
    api = live.Alpaca()
    if not api.configured:
        print('Alpaca is not configured', file=sys.stderr)
        return 2
    try:
        if a.cmd == 'seed':
            marks = {k: float(v) for k, v in (x.split('=') for x in a.marks.split(','))} if a.marks else None
            out = run_seed(api, live.STATE_DIR, a.sleeve, marks, a.apply)
        else:
            out = run_catchup(api, live.STATE_DIR, a.start, a.apply)
    except AttestError as e:
        print(f'not written: {e}', file=sys.stderr)
        return 1
    print(json.dumps(out, indent=1, default=str))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

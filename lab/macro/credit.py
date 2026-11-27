"""Money and bank credit (free, official, tier 1: the Fed's M2, its H.8 weekly bank balance sheet and its Senior Loan
Officer Opinion Survey, all through FRED's keyless CSV), so a growth or recession read can say whether credit is still
flowing and whether banks are shutting the tap, instead of inferring it from spreads alone:

* ``money``: M2 against a year ago;
* ``lending``: bank credit, business (C&I) loans and consumer loans, each against a year ago;
* ``standards``: the quarterly loan officer survey: the net share of banks tightening standards on business loans (large
  and middle-market firms) and on credit cards, and the net share reporting stronger business loan demand. Net
  tightening above 20% has come before or with every recent credit crunch (2001, 2008, 2020, 2023).

``read()`` serves them with the read in words (each series read on its own; a failed one reads ``status: 'error'``);
``/api/credit`` serves it and ``python -m lab.macro.credit`` prints it. Descriptive only: no order input.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone

from lab.macro.consumer import level
from lab.macro.fuel import _get as fred_csv, history, parse
from lab.desk.sentiment import loads as enabled  # read only in the served process (tests never touch the network)

FRED_PAGE = 'https://fred.stlouisfed.org/series/{}'
SERIES = {  # key: (FRED id, name, source)
    'm2': ('M2SL', 'M2 money stock', 'Federal Reserve'),
    'bank_credit': ('TOTBKCR', 'Bank credit (all commercial banks)', 'Federal Reserve H.8'),
    'ci_loans': ('TOTCI', 'Business (C&I) loans', 'Federal Reserve H.8'),
    'consumer_loans': ('CONSUMER', 'Consumer loans', 'Federal Reserve H.8'),
    'tightening_ci': ('DRTSCILM', 'Banks tightening business loan standards (net %)', 'Federal Reserve SLOOS'),
    'tightening_cards': ('DRTSCLCC', 'Banks tightening credit card standards (net %)', 'Federal Reserve SLOOS'),
    'demand_ci': ('DRSDCILM', 'Banks seeing stronger business loan demand (net %)', 'Federal Reserve SLOOS'),
}
WEEKLY = ('bank_credit', 'ci_loans')
TIGHT = 20.0             # net % of banks tightening business loan standards that has marked credit crunches
LOANS_DOWN = -3.0        # % y/y in business loans at or below which business credit is contracting
TTL, FAIL_TTL = 3 * 3600, 900
_CACHE: dict = {}
_LOCK = threading.Lock()


def growth(x: dict | None) -> dict | None:
    """A level's % change on a year ago (None without a year-ago value)."""
    if not x or not x.get('year_ago'):
        return None
    return {'period': x['period'], 'value': x['value'], 'change_y_y_pct': round(100 * (x['value'] / x['year_ago'] - 1), 1) + 0.0}


def _survey(d: str) -> str:
    return datetime.strptime(d[:7], '%Y-%m').strftime('the %b %Y survey')


def judge(money: dict | None, lending: dict, standards: dict) -> list[str]:
    """Money and bank credit in words, by rule."""
    out, parts, net = [], [], lambda v: f'{v:+.1f}' if v else '0.0'
    if money:
        m = money['change_y_y_pct']
        parts.append(f"M2 {m:+.1f}% on a year ago ({money['period']})" + (': shrinking' if m < 0 else ''))
    loans = [(name, lending.get(k)) for name, k in (('bank credit', 'bank_credit'), ('business loans', 'ci_loans'),
                                                   ('consumer loans', 'consumer_loans')) if lending.get(k)]
    if loans:
        when = next((x['period'] for name, x in loans if name != 'consumer loans'), loans[0][1]['period'])
        parts.append(f"bank lending (to {when}): " + ', '.join(f"{name} {x['change_y_y_pct']:+.1f}%" for name, x in loans)
                     + ' on a year ago')
    if parts:
        out.append('Money and credit: ' + '; '.join(parts))
    ci, cards, demand = standards.get('tightening_ci'), standards.get('tightening_cards'), standards.get('demand_ci')
    if ci:
        v = ci['value']
        word = ('tightening sharply (credit-crunch territory)' if v >= TIGHT else 'tightening' if v > 0 else
                'easing' if v < 0 else 'unchanged')
        line = f"Bank lending standards ({ci['period']}): net {net(v)}% of banks tightening business loans: {word}"
        if ci.get('year_ago') is not None:
            line += f" ({net(ci['year_ago'])}% a year earlier)"
        if cards:
            line += f"; credit cards net {net(cards['value'])}%"
        if demand:
            line += f"; business loan demand net {net(demand['value'])}% {'stronger' if demand['value'] >= 0 else 'weaker'}"
        out.append(line)
    return out


def read(fetch=None) -> dict:
    """GET /api/credit: M2, bank lending and the loan officer survey with the read in words (cached unless ``fetch``)."""
    cached, fetch = fetch is None, fetch or (lambda sid: fred_csv(sid))

    def load():
        rows, status = {}, {}
        for key, (sid, name, source) in SERIES.items():
            base = {'name': name, 'series': sid, 'source': f'{source} via FRED', 'tier': 1, 'url': FRED_PAGE.format(sid)}
            try:
                rows[key] = parse(fetch(sid))
                status[key] = {**base, 'status': 'ok' if rows[key] else 'missing',
                               **({'date': rows[key][-1][0], 'value': rows[key][-1][1], 'history': history(rows[key])}
                                  if rows[key] else {})}
            except Exception as e:
                rows[key] = []
                status[key] = {**base, 'status': 'error', 'error': type(e).__name__}
        money = growth(level(rows['m2']))
        lending = {k: growth(level(rows[k], weekly=k in WEEKLY)) for k in ('bank_credit', 'ci_loans', 'consumer_loans')}
        standards = {k: level(rows[k], label=_survey) for k in ('tightening_ci', 'tightening_cards', 'demand_ci')}
        return {'at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'series': status,
                'money': money, 'lending': lending, 'standards': standards,
                'read': judge(money, lending, standards),
                'note': 'M2 and consumer loans are monthly, bank credit and business loans weekly (dated by the week), the '
                        'loan officer survey quarterly (net % = banks tightening minus banks easing).'}
    if not cached:
        return load()
    with _LOCK:
        hit = _CACHE.get('credit')
        if hit and time.time() - hit[0] < TTL:
            return hit[1]
    value = load()
    ok = any(s['status'] == 'ok' for s in value['series'].values())
    with _LOCK:
        _CACHE['credit'] = (time.time() - (0 if ok else TTL - FAIL_TTL), value)
    return value


def brief_text(r: dict | None) -> list[str]:
    """Money and bank credit in words, for the brief."""
    return list((r or {}).get('read') or [])


if __name__ == '__main__':
    print(json.dumps(read(), indent=1))

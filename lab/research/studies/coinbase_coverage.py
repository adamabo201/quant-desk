"""Step 0 for research queue row 51 (coinbase-premium-bitcoin): does Coinbase Exchange's public candles API serve
daily BTC-USD with no gaps from 2017-08-17 (Binance BTCUSDT's first day) to 2026-10-23? The cloud session's reach is
unknown; the research runner runs it.

    python -m lab.research.studies.coinbase_coverage   # writes lab/results/coinbase_coverage.json

It pages the daily candles 300 days at a time and records the HTTP outcome, the first and last candle dates and how
many calendar days in between have no candle. It writes no prices and books no returns of any rule; a gap or a failed
request stops the row as blocked (data) before its pre-registration.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

from lab.research import registry
from lab.data import loaders as data

OUT = registry.RESULTS / 'coinbase_coverage.json'
API = 'https://api.exchange.coinbase.com/products/{}/candles?granularity=86400&start={}&end={}'
START, END, PAGE = date(2017, 8, 17), date(2026, 10, 23), 300


def pages(start: date = START, end: date = END):
    while start <= end:
        stop = min(start + timedelta(days=PAGE - 1), end)
        yield start, stop
        start = stop + timedelta(days=1)


def url(product: str, start: date, stop: date) -> str:
    return API.format(product, f'{start.isoformat()}T00:00:00Z', f'{stop.isoformat()}T00:00:00Z')


def coverage(product: str = 'BTC-USD', get=None, start: date = START, end: date = END) -> dict:
    get, days = get or data._get_bytes, set()
    try:
        for a, b in pages(start, end):
            for row in json.loads(get(url(product, a, b))):
                d = datetime.fromtimestamp(row[0], tz=timezone.utc).date()
                if start <= d <= end:
                    days.add(d)
    except Exception as e:   # the outcome is the result: any failure is recorded, never raised
        return {'ok': False, 'error': f'{type(e).__name__}: {e}'[:200]}
    if not days:
        return {'ok': True, 'days': 0, 'span': None, 'missing_days': None}
    first, last = min(days), max(days)
    return {'ok': True, 'days': len(days), 'span': [first.isoformat(), last.isoformat()],
            'missing_days': (last - first).days + 1 - len(days),
            'starts_on_time': first == start, 'ends_on_time': last == end}


def main() -> None:
    out = {'BTC-USD': coverage()}
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True))


if __name__ == '__main__':
    main()

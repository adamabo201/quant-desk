"""Fetch for research queue row 51 (coinbase-premium-bitcoin): Coinbase Exchange's daily BTC-USD candles from
2017-08-17 to 2026-10-23, written as fetched (one row per UTC day) for a data-only snapshot commit.

    python -m lab.research.studies.coinbase_fetch   # writes lab/results/coinbase_btc_usd_daily.csv

The file is copied, unchanged, into lab/data/snapshots/coinbase/btc_usd_daily.csv before any code reads it.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from lab.research import registry
from lab.data import loaders as data
from lab.research.studies import coinbase_coverage as cov

OUT = registry.RESULTS / 'coinbase_btc_usd_daily.csv'


def candles(product: str = 'BTC-USD', get=None, start=cov.START, end=cov.END) -> list[tuple]:
    """(date, open, high, low, close, volume) per UTC day in [start, end], sorted, one row per day."""
    get, rows = get or data._get_bytes, {}
    for a, b in cov.pages(start, end):
        for t, low, high, open_, close, vol in json.loads(get(cov.url(product, a, b))):
            d = datetime.fromtimestamp(t, tz=timezone.utc).date()
            if start <= d <= end:
                rows[d] = (d.isoformat(), open_, high, low, close, vol)
    return [rows[d] for d in sorted(rows)]


def to_csv(rows: list[tuple]) -> str:
    return 'date,open,high,low,close,volume\n' + ''.join(','.join(map(str, r)) + '\n' for r in rows)


def main() -> None:
    rows = candles()
    OUT.write_text(to_csv(rows))
    print(f'{len(rows)} days, {rows[0][0]} to {rows[-1][0]}' if rows else 'no rows')


if __name__ == '__main__':
    main()

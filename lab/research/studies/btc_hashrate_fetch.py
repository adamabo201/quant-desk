"""Data fetch for bitcoin-hash-ribbons (queue row 42), pre-registered in its toml: the runner downloads Coin Metrics'
community daily HashRate for btc (this container cannot reach it) and writes the series, unchanged, to
lab/results/btc_hashrate.json. It computes nothing and reads no prices.

    python -m lab.research.studies.btc_hashrate_fetch

The file is then copied into lab/data/snapshots/coinmetrics/btc_HashRate.csv in a data-only commit before develop.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from lab.research import registry
from lab.data import loaders as data

OUT = registry.RESULTS / 'btc_hashrate.json'
URL = ('https://community-api.coinmetrics.io/v4/timeseries/asset-metrics?assets=btc&metrics=HashRate'
       '&frequency=1d&page_size=10000&start_time=2009-01-01')


def rows(get=None, url: str = URL) -> list[list]:
    """[[date, value], ...] over every page, in order; a missing or blank value is kept as None."""
    out, get = [], get or data._get_bytes
    while url:
        body = json.loads(get(url))
        out += [[r['time'][:10], None if r.get('HashRate') in (None, '') else float(r['HashRate'])]
                for r in body.get('data', [])]
        url = body.get('next_page_url')
    return out


def main() -> None:
    values = rows()
    out = {'source': URL, 'metric': 'HashRate (TH/s, daily mean)', 'fetched_at': datetime.now(timezone.utc).isoformat(
        timespec='seconds'), 'count': len(values), 'values': values}
    OUT.write_text(json.dumps(out) + '\n')
    print(f"btc HashRate: {len(values)} rows, {values[0][0] if values else None}..{values[-1][0] if values else None}")


if __name__ == '__main__':
    main()

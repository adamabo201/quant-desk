"""Data fetch for the on-chain queue rows (45-47), each pre-registered in its own toml first: the runner downloads one
Coin Metrics community daily metric (this container cannot reach the API) and writes the series, unchanged, to
lab/results/coinmetrics_<asset>_<metric>.json. It computes nothing and reads no prices.

    python -m lab.research.studies.coinmetrics_fetch btc CapMVRVCur [usdt SplyCur ...]

Each file is then copied into lab/data/snapshots/coinmetrics/<asset>_<metric>.csv in a data-only commit before develop.
Only metrics whose row is already pre-registered are fetched, so pass them explicitly.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone

from lab.research import registry
from lab.data import loaders as data

API = 'https://community-api.coinmetrics.io/v4/timeseries/asset-metrics'


def url(asset: str, metric: str) -> str:
    return f'{API}?assets={asset}&metrics={metric}&frequency=1d&page_size=10000&start_time=2009-01-01'


def out_path(asset: str, metric: str):
    return registry.RESULTS / f'coinmetrics_{asset}_{metric}.json'


def rows(asset: str, metric: str, get=None) -> list[list]:
    """[[date, value], ...] over every page, in order; a missing or blank value is kept as None."""
    out, get, nxt = [], get or data._get_bytes, url(asset, metric)
    while nxt:
        body = json.loads(get(nxt))
        out += [[r['time'][:10], None if r.get(metric) in (None, '') else float(r[metric])]
                for r in body.get('data', [])]
        nxt = body.get('next_page_url')
    return out


def main(argv: list[str]) -> None:
    if not argv or len(argv) % 2:
        raise SystemExit('usage: python -m lab.research.studies.coinmetrics_fetch <asset> <metric> [<asset> <metric> ...]')
    for asset, metric in zip(argv[::2], argv[1::2]):
        values = rows(asset, metric)
        out = {'source': url(asset, metric), 'asset': asset, 'metric': metric, 'fetched_at': datetime.now(
            timezone.utc).isoformat(timespec='seconds'), 'count': len(values), 'values': values}
        out_path(asset, metric).write_text(json.dumps(out) + '\n')
        print(f"{asset} {metric}: {len(values)} rows, {values[0][0] if values else None}.."
              f"{values[-1][0] if values else None}")


if __name__ == '__main__':
    main(sys.argv[1:])

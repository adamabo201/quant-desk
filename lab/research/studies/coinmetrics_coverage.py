"""Step 0 for research queue rows 45 (bitcoin-mvrv-valuation), 46 (stablecoin-supply-bitcoin) and 47
(bitcoin-network-growth): does Coin Metrics' free community API serve each signal's daily history? The cloud session
cannot reach it; the research runner can (#1316).

    python -m lab.research.studies.coinmetrics_coverage   # writes lab/results/coinmetrics_coverage.json

For each asset and metric it records the HTTP outcome, the first and last dates with a value, and how many calendar
days in between have none. It writes no values, reads no prices and books no returns of any rule; a row whose metric
is missing or has gaps stops as blocked (data) before its pre-registration.
"""
from __future__ import annotations

import json
from datetime import date

from lab.research import registry
from lab.data import loaders as data

OUT = registry.RESULTS / 'coinmetrics_coverage.json'
API = 'https://community-api.coinmetrics.io/v4/timeseries/asset-metrics'
METRICS = {'btc': ['CapMVRVCur', 'AdrActCnt'], 'usdt': ['SplyCur'], 'usdc': ['SplyCur']}


def url(asset: str, metric: str) -> str:
    return f'{API}?assets={asset}&metrics={metric}&frequency=1d&page_size=10000&start_time=2009-01-01'


def coverage(asset: str, metric: str, get=None) -> dict:
    get, nxt, days = get or data._get_bytes, url(asset, metric), []
    try:
        while nxt:
            body = json.loads(get(nxt))
            days += [r['time'][:10] for r in body.get('data', []) if r.get(metric) not in (None, '')]
            nxt = body.get('next_page_url')
    except Exception as e:   # the outcome is the result: any failure is recorded, never raised
        return {'ok': False, 'error': f'{type(e).__name__}: {e}'[:200]}
    if not days:
        return {'ok': True, 'days': 0, 'span': None, 'missing_days': None}
    first, last = date.fromisoformat(min(days)), date.fromisoformat(max(days))
    have = len(set(days))
    return {'ok': True, 'days': have, 'span': [first.isoformat(), last.isoformat()],
            'missing_days': (last - first).days + 1 - have}


def study(get=None) -> dict:
    return {asset: {m: coverage(asset, m, get) for m in metrics} for asset, metrics in METRICS.items()}


def main() -> None:
    out = study()
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True))


if __name__ == '__main__':
    main()

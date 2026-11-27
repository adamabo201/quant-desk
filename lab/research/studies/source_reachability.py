"""Step 0 for research queue rows 41 (cot-hedging-pressure-commodities) and 42 (bitcoin-hash-ribbons): can the research
runner reach a free history for each signal? The cloud session cannot (cftc.gov and blockchain.com time out there).

    python -m lab.research.studies.source_reachability   # writes lab/results/source_reachability.json

For each source it records the HTTP outcome, the body size and the first and last observation dates it can parse.
It reads no prices and books no returns of any rule; a row whose every source fails stops as blocked (data).
"""
from __future__ import annotations

import io
import json
import re
import zipfile

from lab.research import registry
from lab.data import loaders as data

OUT = registry.RESULTS / 'source_reachability.json'
SOURCES = {
    'cot': {
        'cftc-disaggregated-2010': 'https://www.cftc.gov/files/dea/history/fut_disagg_txt_2010.zip',
        'cftc-disaggregated-2006-2016': 'https://www.cftc.gov/files/dea/history/fut_disagg_txt_hist_2006_2016.zip',
    },
    'hashrate': {
        'blockchain-com': 'https://api.blockchain.info/charts/hash-rate?timespan=all&format=json&sampled=false',
        'coinmetrics-community': 'https://community-api.coinmetrics.io/v4/timeseries/asset-metrics?assets=btc'
                                 '&metrics=HashRate&frequency=1d&page_size=10000&start_time=2009-01-01',
        'mempool-space': 'https://mempool.space/api/v1/mining/hashrate/all',
    },
}
DATE = re.compile(rb'(?<!\d)((?:19|20)\d\d)-?(\d\d)-?(\d\d)(?!\d)')


def span(body: bytes) -> list[str] | None:
    """First and last ISO-like date in ``body`` (a zip's first member, else the body), or None."""
    if body[:2] == b'PK':
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            body = z.read(z.namelist()[0])
    dates = sorted({f'{y.decode()}-{m.decode()}-{d.decode()}' for y, m, d in DATE.findall(body)
                    if 1 <= int(m) <= 12 and 1 <= int(d) <= 31})
    return [dates[0], dates[-1]] if dates else None


def probe(url: str, get=None) -> dict:
    try:
        body = (get or data._get_bytes)(url)
    except Exception as e:   # the outcome is the result: any failure is recorded, never raised
        return {'ok': False, 'error': f'{type(e).__name__}: {e}'[:200]}
    try:
        dates = span(body)
    except Exception as e:
        return {'ok': True, 'bytes': len(body), 'span': None, 'parse_error': f'{type(e).__name__}: {e}'[:200]}
    return {'ok': True, 'bytes': len(body), 'span': dates}


def study(get=None) -> dict:
    out = {group: {name: probe(url, get) for name, url in urls.items()} for group, urls in SOURCES.items()}
    out['reachable'] = {group: sorted(n for n, r in out[group].items() if r['ok']) for group in SOURCES}
    return out


def main() -> None:
    out = study()
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True))


if __name__ == '__main__':
    main()

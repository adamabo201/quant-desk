"""Data probe for crypto-trend-basket-voltarget (queue row 6): which source does the research runner get coin prices from?

    python -m lab.research.studies.crypto_basket_data      # coverage only: first/last dates and counts, never a price or a return

No crypto backtest has run on the research runner before; every earlier one ran on the Mac against Binance. GitHub's
US-hosted runners may be refused by api.binance.com (HTTP 451), and ``lab.data.loaders.bars`` then falls back to Alpaca's
keyless crypto bars, which start in 2021: a different source and a shorter dev window than the base was developed on.
This probe records, per coin, the first and last bar and the count (``data.bars``), whether api.binance.com refused the
host, and whether Binance's public market-data mirror (data-api.binance.vision, the same /api/v3/klines endpoint)
answers, in ``lab/results/crypto_basket_data.json``.
"""
from __future__ import annotations

import json
import urllib.parse

from lab.research import registry
from lab.data import loaders as data

OUT = registry.RESULTS / 'crypto_basket_data.json'
MIRROR = 'https://data-api.binance.vision/api/v3/klines?'


def probe() -> dict:
    exp = registry.Experiment.load('crypto-trend-basket-voltarget')
    out: dict = {'bars': {}}
    for symbol in [*exp.universe, exp.benchmark]:
        if symbol in out['bars']:
            continue
        try:
            df = data.bars(symbol, refresh=True)
            out['bars'][symbol] = {'first': str(df.index[0].date()), 'last': str(df.index[-1].date()), 'n': len(df)}
        except Exception as exc:  # noqa: BLE001 - the probe reports, it does not stop
            out['bars'][symbol] = {'error': f'{type(exc).__name__}: {exc}'[:300]}
    out['binance_blocked'] = 'api.binance.com' in data._BLOCKED
    try:
        batch = data._get_json(MIRROR + urllib.parse.urlencode(
            {'symbol': 'BTCUSDT', 'interval': '1d', 'limit': 5, 'startTime': 1569888000000}), retries=2)
        out['mirror'] = {'rows': len(batch), 'first_open_ms': batch[0][0] if batch else None}
    except Exception as exc:  # noqa: BLE001
        out['mirror'] = {'error': f'{type(exc).__name__}: {exc}'[:300]}
    return out


def main() -> None:
    out = probe()
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True))


if __name__ == '__main__':
    main()

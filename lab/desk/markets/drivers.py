"""Sentiment by its drivers (``/api/markets/sentiment``), replacing a bare fear & greed number.

Each driver is a measured daily series: its value and ``as_of``, its percentile in its own past year (``pct_1y``,
0-100), its ``greed`` (the percentile turned so that 100 is the greediest reading of the year), its 1-day and 1-week
change, the values at its own 20th and 80th percentiles (``bands``: where it would turn fearful or greedy, i.e. what
would flip it), a sparkline and its source with tier (``lab.desk.sentiment.SOURCES``). Drivers:

stocks: VIX level, VIX/VIX3M term structure (above 1 is backwardation, stress), CBOE equity put/call (10-session
average), breadth (share of the 11 SPDR sector ETFs above their 50- and 200-day averages, from the desk's own daily
bars), the ICE BofA high-yield OAS (FRED BAMLH0A0HYM2) and the Fed's broad trade-weighted dollar (FRED DTWEXBGS, the
free stand-in for DXY);
crypto: BTC and ETH perpetual funding (7-day average, annualised; Binance, OKX where Binance refuses the host), BTC
perpetual open interest in USD (OKX's own daily contract statistics: one venue, not
the whole market) and BTC dominance
(CoinGecko's global market-cap share; its history is the desk's own daily record, ``DOMINANCE_FILE``, so its
percentile is served only once ``MIN_POINTS`` days are recorded).

``composite`` is the plain average of the ``greed`` of the drivers that are ``ok`` (stale and missing ones are listed
as excluded), per market and over both, and is always served beside its components. Nothing is fitted or weighted.
Every driver also carries the registry fields of `lab/data/readings.py` (canonical `id`, `state`, `fallback_for`, `served_from`;
`source` is `{key, name, tier, url}` and names the venue that really served funding). Context only: never an order input.
"""
from __future__ import annotations

import json
import os
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path

from lab.data import readings
from lab.desk.markets import stats

YEAR = {'stocks': 252, 'crypto': 365}
MIN_POINTS = 60
SPARK = 90
STALE_DAYS = {'stocks': 5, 'crypto': 3}
SECTORS = ('XLB', 'XLC', 'XLE', 'XLF', 'XLI', 'XLK', 'XLP', 'XLRE', 'XLU', 'XLV', 'XLY')
OKX_OI = 'https://www.okx.com/api/v5/rubik/stat/contracts/open-interest-volume?ccy={}&period=1D'
CG_GLOBAL = 'https://api.coingecko.com/api/v3/global'
UA = {'User-Agent': 'Mozilla/5.0 (research-desk)', 'Accept': 'application/json'}
DOMINANCE_KEEP = 800

# key: (market, name, unit, greed when the value rises?, source key, why)
SPEC = {
    'vix': ('stocks', 'VIX', 'pts', False, 'cboe_vix', 'Implied 30-day S&P volatility: high is fear.'),
    'vix_term': ('stocks', 'VIX / VIX3M', 'ratio', False, 'cboe_vix',
                 'Above 1 the near month is dearer than three months: stress now.'),
    'putcall': ('stocks', 'Equity put/call (10d)', 'ratio', False, 'cboe_putcall',
                'More puts than usual is hedging: fear.'),
    'breadth_50d': ('stocks', 'Sectors above 50-day', '%', True, 'alpaca_bars',
                    'Share of the 11 sector ETFs above their 50-day average.'),
    'breadth_200d': ('stocks', 'Sectors above 200-day', '%', True, 'alpaca_bars',
                     'Share of the 11 sector ETFs above their 200-day average.'),
    'hy_oas': ('stocks', 'High-yield spread', '%', False, 'fred_hy_oas', 'Wider junk spreads price more defaults: fear.'),
    'usd': ('stocks', 'Broad dollar (DXY proxy)', 'index', False, 'fred_dollar',
            'A rising dollar tightens global conditions: risk-off.'),
    'funding_btc': ('crypto', 'BTC funding (7d, ann.)', '%', True, 'binance_funding',
                    'Longs paying more to hold is leverage chasing: greed.'),
    'funding_eth': ('crypto', 'ETH funding (7d, ann.)', '%', True, 'binance_funding',
                    'Longs paying more to hold is leverage chasing: greed.'),
    'oi_btc': ('crypto', 'BTC perp open interest', 'USD bn', True, 'okx_oi',
               'More open leverage on the long-dated high: greed.'),
    'btc_dominance': ('crypto', 'BTC dominance', '%', False, 'coingecko',
                      'Money hiding in BTC rather than alts: risk-off inside crypto.'),
}


# where each driver's series comes from: fetched in the request path, else through the desk's parquet cache
LIVE = ('oi_btc', 'btc_dominance')


class Loaded(dict):
    """``load``'s series by key, with ``meta`` (key -> {source, fallback_for}) for the sources that can change: the
    funding venue (``lab.data.loaders.funding`` serves OKX where Binance refuses the host)."""
    meta: dict

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.meta = {}


def _source(key: str) -> dict:
    return readings.source_ref(key)


def component(key: str, series: stats.Series, today: date, error: str | None = None, meta: dict | None = None) -> dict:
    """One driver from its daily series (oldest first). ``meta`` is the real source (``Loaded.meta[key]``): the
    reading is labelled with it, and ``fallback_for`` says why a stand-in served. ``id``, ``state``, ``fallback_for``
    and ``served_from`` are additive (``lab.data.readings``); ``status`` keeps its legacy values."""
    market, name, unit, up, src, why = SPEC[key]
    meta = meta or {}
    src, fb = meta.get('source', src), meta.get('fallback_for')
    row = {'key': key, 'id': readings.DRIVER_IDS[key], 'market': market, 'name': name, 'unit': unit, 'why': why,
           'source': _source(src), 'fallback_for': fb, 'served_from': 'live' if key in LIVE else 'cache',
           'greed_when': 'rising' if up else 'falling'}
    if not series:
        return {**row, 'status': 'error' if error else 'missing', 'state': 'missing', 'error': error, 'value': None,
                'as_of': None, 'pct_1y': None, 'greed': None, 'lean': None, 'spark': []}
    vals = [v for _, v in series]
    window = vals[-YEAR[market]:]
    pct = stats.percentile(window, len(window)) if len(window) >= MIN_POINTS else None
    greed = None if pct is None else (pct if up else round(100 - pct, 1))
    p20, p80 = stats.quantile(window, 0.2), stats.quantile(window, 0.8)
    as_of = series[-1][0]
    age = stats.age_days(as_of, today)
    return {**row, 'status': 'stale' if age > STALE_DAYS[market] else 'ok', 'error': error,
            'state': 'stale' if age > STALE_DAYS[market] else 'fallback' if fb else 'ok',
            'value': round(vals[-1], 4), 'as_of': as_of, 'age_days': age, 'pct_1y': pct, 'greed': greed,
            'lean': None if greed is None else ('greed' if greed >= 80 else 'fear' if greed <= 20 else 'neutral'),
            'chg_1d': _r(stats.change(vals, 1)), 'chg_1w': _r(stats.change(vals, 5 if market == 'stocks' else 7)),
            'bands': {'p20': _r(p20), 'p80': _r(p80),
                      'fear_at': _r(p80 if not up else p20), 'greed_at': _r(p20 if not up else p80)},
            'points': len(window), 'spark': stats.spark(series, SPARK),
            'greed_series': greed_series(vals, [d for d, _ in series], YEAR[market], up)}


def greed_series(vals: list[float], dates: list[str], window: int, up: bool, days: int = SPARK + 10) -> list[list]:
    """``[[date, greed 0-100]]`` for the last ``days`` observations, each ranked in its own trailing ``window``."""
    out = []
    for i in range(max(0, len(vals) - days), len(vals)):
        xs = vals[max(0, i - window + 1):i + 1]
        if len(xs) < MIN_POINTS:
            continue
        pct = stats.percentile(xs, len(xs))
        out.append([dates[i], pct if up else round(100 - pct, 1)])
    return out


def _r(x):
    return None if x is None else round(x, 4)


def composite(rows: list[dict]) -> dict:
    """Average ``greed`` of the ``ok`` drivers with a percentile, per market and over all; the rest are listed."""
    out = {}
    for market in ('stocks', 'crypto', 'all'):
        mine = [r for r in rows if market in ('all', r['market'])]
        used = [r for r in mine if r['status'] == 'ok' and r.get('greed') is not None]
        value = round(sum(r['greed'] for r in used) / len(used), 1) if used else None
        out[market] = {'value': value, 'n': len(used), 'used': [r['key'] for r in used],
                       'excluded': [{'key': r['key'], 'why': r['status'] if r['status'] != 'ok' else 'no 1y percentile'}
                                    for r in mine if r not in used],
                       'method': 'mean of component greed percentiles (0 = most fearful of its year, 100 = greediest)'}
    return out


def breadth(closes: dict[str, stats.Series], n: int) -> stats.Series:
    """Daily share (%) of the symbols whose close is above their ``n``-day simple average, over dates where at least
    two thirds of them have an average; none is a failure, never an empty series."""
    above: dict[str, list[int]] = {}
    for _, series in closes.items():
        vals = [v for _, v in series]
        run = 0.0
        for i, (d, v) in enumerate(series):
            run += v
            if i >= n:
                run -= vals[i - n]
            if i >= n - 1:
                above.setdefault(d, []).append(1 if v > run / n else 0)
    need = max(1, (2 * len(closes) + 2) // 3)
    out = [(d, round(100.0 * sum(xs) / len(xs), 1)) for d, xs in sorted(above.items()) if len(xs) >= need]
    if not out:
        raise ValueError(f'breadth: no day with {need} of {len(closes)} symbols holding {n} days of bars')
    return out


def ratio(a: stats.Series, b: stats.Series) -> stats.Series:
    return [(d, x / y) for d, x, y in stats.align(a, b) if y]


def rolling_mean(series: stats.Series, n: int) -> stats.Series:
    vals = [v for _, v in series]
    return [(d, sum(vals[i - n + 1:i + 1]) / n) for i, (d, _) in enumerate(series) if i >= n - 1]


def parse_okx_oi(body: dict) -> stats.Series:
    """OKX rubik open-interest-volume rows ``[ts_ms, oi_usd, volume_usd]`` (newest first) as daily OI in USD bn."""
    if str(body.get('code')) != '0':
        raise ValueError(f"OKX: {body.get('msg') or body.get('code')}")
    rows = []
    for r in body.get('data') or []:
        d = datetime.fromtimestamp(int(r[0]) / 1000, timezone.utc).date().isoformat()
        rows.append((d, float(r[1]) / 1e9))
    return sorted(rows)


def parse_cg_global(body: dict) -> dict:
    """CoinGecko /global: BTC dominance %, total market cap and volume (USD), 24h market-cap change, and its time."""
    d = body.get('data') or {}
    dom = (d.get('market_cap_percentage') or {}).get('btc')
    if dom is None:
        raise ValueError('CoinGecko global: no btc dominance')
    ts = d.get('updated_at')
    return {'btc_dominance': float(dom), 'eth_dominance': (d.get('market_cap_percentage') or {}).get('eth'),
            'total_mcap_usd': (d.get('total_market_cap') or {}).get('usd'),
            'total_volume_usd': (d.get('total_volume') or {}).get('usd'),
            'mcap_chg_24h_pct': d.get('market_cap_change_percentage_24h_usd'),
            'as_of': datetime.fromtimestamp(int(ts), timezone.utc).isoformat(timespec='seconds') if ts else None}


def _get_json(url: str, timeout: float = 15) -> dict:
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return json.loads(r.read())


def dominance_file() -> Path:
    from lab.data import loaders as data
    return Path(os.environ.get('MARKETS_DIR') or data.CACHE / 'markets') / 'btc_dominance.json'


def record_dominance(g: dict, path: Path) -> stats.Series:
    """Append today's BTC dominance (one value per UTC day, the latest wins) to the desk's own record; the record."""
    try:
        rows = dict(json.loads(path.read_text()))
    except (OSError, ValueError):
        rows = {}
    if g.get('as_of'):
        rows[g['as_of'][:10]] = round(g['btc_dominance'], 4)
    rows = dict(sorted(rows.items())[-DOMINANCE_KEEP:])
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix('.tmp')
        tmp.write_text(json.dumps(sorted(rows.items())))
        tmp.replace(path)
    except OSError:
        pass
    return sorted(rows.items())


def load(get=_get_json) -> tuple[dict[str, stats.Series], dict[str, str], dict | None]:
    """Every driver's series through the desk's caches and the free endpoints, each failing on its own."""
    from lab.data import loaders as data
    series, errors, glob = Loaded(), {}, None

    def take(key, fn):
        try:
            series[key] = fn()
        except Exception as e:  # noqa: BLE001
            errors[key] = f'{type(e).__name__}: {str(e)[:120]}'

    def close(sym):
        return stats.from_pandas(data.bars(sym)['close'])
    take('vix', lambda: close('cboe:VIX'))
    take('vix_term', lambda: ratio(series.get('vix') or close('cboe:VIX'), close('cboe:VIX3M')))
    take('putcall', lambda: rolling_mean(close('cboe:EQUITYPC'), 10))
    sectors = {}
    for s in SECTORS:
        try:
            sectors[s] = close(s)
        except Exception as e:  # noqa: BLE001
            errors[f'bars_{s}'] = f'{type(e).__name__}'
    take('breadth_50d', lambda: breadth(sectors, 50))
    take('breadth_200d', lambda: breadth(sectors, 200))
    take('hy_oas', lambda: stats.from_pandas(data.fred('BAMLH0A0HYM2', snapshot=False)))
    take('usd', lambda: stats.from_pandas(data.fred('DTWEXBGS', snapshot=False)))
    for coin in ('BTC', 'ETH'):
        def funding(c=coin):
            raw = data.funding(f'{c}/USD')
            src, fb = readings.funding_source(raw)  # the venue that really served it
            series.meta[f'funding_{c.lower()}'] = {'source': src, 'fallback_for': fb}
            return [(d, v * 365 * 100) for d, v in rolling_mean(stats.from_pandas(raw), 7)]
        take(f'funding_{coin.lower()}', funding)
    take('oi_btc', lambda: parse_okx_oi(get(OKX_OI.format('BTC'))))
    try:
        glob = parse_cg_global(get(CG_GLOBAL))
        series['btc_dominance'] = record_dominance(glob, dominance_file())
    except Exception as e:  # noqa: BLE001
        errors['btc_dominance'] = f'{type(e).__name__}: {str(e)[:120]}'
    return series, errors, glob


def compute(series: dict, errors: dict, glob: dict | None = None, today: date | None = None) -> dict:
    today = today or datetime.now(timezone.utc).date()
    meta = getattr(series, 'meta', {})
    rows = [component(k, series.get(k) or [], today, errors.get(k), meta.get(k)) for k in SPEC]
    dated = [r['as_of'] for r in rows if r['as_of']]
    return {'as_of': max(dated) if dated else None, 'components': rows, 'composite': composite(rows),
            'crypto_global': glob, 'errors': errors, 'duplicate_ids': readings.duplicates(rows),
            'note': 'No single score is the read: each driver is shown with its own year; the composite is their '
                    'plain average and is never served without them.'}


def build(get=_get_json) -> dict:
    series, errors, glob = load(get)
    return compute(series, errors, glob)

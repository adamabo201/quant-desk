"""Mainnet public crypto market data for the cross-venue studies (no keys), cached under data/.

Venues: Binance (spot + USD-M perps), OKX (spot + USDT swaps), Bybit (spot + linear), Hyperliquid
(perps), Coinbase Exchange (spot), Deribit (DVOL). Everything here is read-only public market data:

* ``funding(venue, coin)``: every funding print (time, rate per interval; positive = longs pay shorts).
* ``daily_close(venue, coin, market)``: the price at each 00:00 UTC instant (the close of the UTC day
  that just ended), indexed by that instant's date.
* ``minute_bars(venue, coin, market, day)``: one UTC day of 1-minute bars (start time, close, volume).
* ``dvol(coin)``: Deribit's implied-volatility index, hourly closes.
* ``snapshot(coins)``: current open interest and 24h volumes for capacity statements.

Requests are throttled per host (``MIN_INTERVAL``) and retried with backoff; history is cached
once and only extended, because the studies use fixed windows.
"""
from __future__ import annotations

import io
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from lab.core import fsio
from lab.paths import REPO as ROOT

CACHE = Path(os.environ.get('LAB_CACHE', ROOT / 'data' / 'cache')) / 'xvenue'
UA = {'User-Agent': 'Mozilla/5.0 (research-desk)', 'Content-Type': 'application/json'}

VENUES = ('binance', 'okx', 'bybit', 'hyperliquid')
COINS = ('BTC', 'ETH', 'SOL')
# seconds between requests per host (public limits: Binance 1200-2400 weight/min, OKX 20 req/2 s on
# history candles, Bybit 600/5 s, Hyperliquid 1200 weight/min at weight 20, Coinbase 10/s, Deribit 20/s)
MIN_INTERVAL = {'api.binance.com': 0.12, 'fapi.binance.com': 0.15, 'www.okx.com': 0.25, 'static.okx.com': 0.1,
                'api.bybit.com': 0.1, 'api.hyperliquid.xyz': 1.1, 'api.exchange.coinbase.com': 0.2,
                'www.deribit.com': 0.1, 'data.binance.vision': 0.05}
STATS = {'requests': 0, 'retries': 0}
_host_lock: dict[str, threading.Lock] = {}
_host_last: dict[str, float] = {}
_meta_lock = threading.Lock()


def _throttle(host: str) -> None:
    with _meta_lock:
        lock = _host_lock.setdefault(host, threading.Lock())
    with lock:
        wait = _host_last.get(host, 0) + MIN_INTERVAL.get(host, 0.2) - time.time()
        if wait > 0:
            time.sleep(wait)
        _host_last[host] = time.time()


def get(url: str, body: dict | None = None, raw: bool = False, retries: int = 6, headers: dict | None = None):
    host = urllib.parse.urlsplit(url).netloc
    for attempt in range(retries + 6):   # 429s get extra, short retries (a rate window is ~2 s)
        _throttle(host)
        STATS['requests'] += 1
        try:
            req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None,
                                         headers={**UA, **(headers or {})})
            with urllib.request.urlopen(req, timeout=40) as r:
                b = r.read()
            return b if raw else json.loads(b)
        except urllib.error.HTTPError as e:
            if e.code in (400, 404, 451) or attempt >= retries + 5:
                raise
            STATS['retries'] += 1
            if e.code == 429:
                STATS['throttled'] = STATS.get('throttled', 0) + 1
                with _meta_lock:  # hold the whole host back, not just this thread
                    _host_last[host] = time.time() + 2.0
                continue
            if attempt >= retries - 1:
                raise
            time.sleep(1.5 * 2 ** attempt)
        except Exception:
            if attempt >= retries - 1:
                raise
            STATS['retries'] += 1
            time.sleep(1.5 * 2 ** attempt)


def _ms(d: str | date | datetime) -> int:
    if isinstance(d, str):
        d = datetime.fromisoformat(d)
    if isinstance(d, date) and not isinstance(d, datetime):
        d = datetime(d.year, d.month, d.day)
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return int(d.timestamp() * 1000)


def _save(path: Path, df: pd.DataFrame) -> None:
    with fsio.atomic_path(path, fsync=False) as tmp:
        df.to_parquet(tmp)


# ---------------------------------------------------------------- symbols

def symbol(venue: str, coin: str, market: str) -> str:
    if venue == 'binance':
        return f'{coin}USDT'
    if venue == 'okx':
        return f'{coin}-USDT' + ('-SWAP' if market == 'perp' else '')
    if venue == 'bybit':
        return f'{coin}USDT'
    if venue == 'hyperliquid':
        return coin
    if venue == 'coinbase':
        return f'{coin}-USD'
    raise ValueError(venue)


# ---------------------------------------------------------------- funding

def _funding_binance(coin: str, start: int, end: int) -> list[tuple[int, float]]:
    rows, s = [], start
    while s < end:
        batch = get('https://fapi.binance.com/fapi/v1/fundingRate?' + urllib.parse.urlencode(
            {'symbol': symbol('binance', coin, 'perp'), 'startTime': s, 'endTime': end, 'limit': 1000}))
        rows += [(int(r['fundingTime']), float(r['fundingRate'])) for r in batch]
        if len(batch) < 1000:
            break
        s = int(batch[-1]['fundingTime']) + 1
    return rows


def _funding_bybit(coin: str, start: int, end: int) -> list[tuple[int, float]]:
    rows, e = [], end
    while e > start:
        d = get('https://api.bybit.com/v5/market/funding/history?' + urllib.parse.urlencode(
            {'category': 'linear', 'symbol': symbol('bybit', coin, 'perp'), 'startTime': start, 'endTime': e, 'limit': 200}))
        lst = d['result']['list']
        rows += [(int(r['fundingRateTimestamp']), float(r['fundingRate'])) for r in lst]
        if len(lst) < 200:
            break
        e = min(int(r['fundingRateTimestamp']) for r in lst) - 1
    return rows


def _okx_month_files(coin: str, start: int, end: int) -> list[str]:
    urls, d = [], datetime.fromtimestamp(start / 1000, timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    while _ms(d) < end:
        nxt = (d + timedelta(days=32)).replace(day=1)
        r = get('https://www.okx.com/api/v5/public/market-data-history?' + urllib.parse.urlencode(
            {'module': 3, 'instType': 'SWAP', 'instFamilyList': f'{coin}-USDT', 'dateAggrType': 'monthly',
             'begin': _ms(d), 'end': _ms(d) + 86400000}))
        for block in r.get('data') or []:
            for det in block.get('details') or []:
                urls += [g['url'] for g in det.get('groupDetails') or []]
        d = nxt
    return sorted(set(urls))


def _funding_okx(coin: str, start: int, end: int) -> list[tuple[int, float]]:
    rows = []
    for url in _okx_month_files(coin, start, end):
        try:
            z = zipfile.ZipFile(io.BytesIO(get(url, raw=True)))
        except urllib.error.HTTPError:
            continue
        for name in z.namelist():
            df = pd.read_csv(io.BytesIO(z.read(name)))
            df = df[df['instrument_name'] == symbol('okx', coin, 'perp')]
            rows += [(int(t), float(r)) for t, r in zip(df['funding_time'], df['funding_rate'])]
    # the API serves roughly the last three months (realized rates), paged backwards
    after = end
    while True:
        d = get('https://www.okx.com/api/v5/public/funding-rate-history?' + urllib.parse.urlencode(
            {'instId': symbol('okx', coin, 'perp'), 'limit': 100, 'after': after}))
        data = d.get('data') or []
        rows += [(int(r['fundingTime']), float(r.get('realizedRate') or r['fundingRate'])) for r in data]
        if len(data) < 100:
            break
        after = min(int(r['fundingTime']) for r in data)
        if after < start:
            break
    return rows


def _funding_hyperliquid(coin: str, start: int, end: int) -> list[tuple[int, float]]:
    rows, s = [], max(start, _ms('2023-05-01'))
    while s < end:
        batch = get('https://api.hyperliquid.xyz/info', {'type': 'fundingHistory', 'coin': coin, 'startTime': s, 'endTime': end})
        if not batch:
            break
        rows += [(int(r['time']), float(r['fundingRate'])) for r in batch]
        last = max(int(r['time']) for r in batch)
        if len(batch) < 500 or last <= s:
            break
        s = last + 1
    return rows


FUNDING = {'binance': _funding_binance, 'okx': _funding_okx, 'bybit': _funding_bybit, 'hyperliquid': _funding_hyperliquid}


FUNDING_END = '2026-09-25T06:00:00'  # past the 00:00 print that closes the last study day (2026-09-24)


def funding(venue: str, coin: str, start: str = '2021-12-01', end: str = FUNDING_END) -> pd.Series:
    """Funding prints (UTC timestamps -> rate per interval), cached per venue and coin."""
    path = CACHE / 'funding' / f"{venue}-{coin}-{start}-{end.replace(':', '')}.parquet"
    if path.exists():
        return pd.read_parquet(path)['rate']
    rows = FUNDING[venue](coin, _ms(start), _ms(end))
    s = pd.Series({pd.Timestamp(t, unit='ms'): r for t, r in rows}, name='rate', dtype=float).sort_index()
    s = s[~s.index.duplicated(keep='last')]
    s = s[(s.index >= pd.Timestamp(start)) & (s.index < pd.Timestamp(end))]
    s.index.name = 'time'
    _save(path, s.to_frame())
    return s


def daily_funding(prints: pd.Series) -> pd.Series:
    """Sum of prints in (D 00:00, D+1 00:00], indexed by D: what a position opened at D 00:00 and held
    one day earns (a print stamped exactly at D 00:00 belongs to the previous day)."""
    if prints.empty:
        return prints
    # venues stamp a print a few ms after the boundary (Binance 16:00:00.005, Hyperliquid 00:00:00.048)
    t = prints.index.round('min')
    day = (t - pd.Timedelta(milliseconds=1)).floor('D')
    return prints.groupby(day).sum()


# ---------------------------------------------------------------- klines

def _klines_binance(host_path: str, sym: str, interval: str, start: int, end: int, limit: int = 1000) -> list[tuple]:
    rows, s = [], start
    while s < end:
        batch = get(host_path + '?' + urllib.parse.urlencode(
            {'symbol': sym, 'interval': interval, 'startTime': s, 'endTime': end - 1, 'limit': limit}))
        rows += [(int(r[0]), float(r[4]), float(r[5])) for r in batch]
        if len(batch) < limit:
            break
        s = int(batch[-1][0]) + 1
    return rows


def _klines_okx(sym: str, bar: str, start: int, end: int, headers: dict | None = None) -> list[tuple]:
    """OKX history candles (start ms, close, volume) in [start, end); ``headers`` adds e.g. the demo header."""
    rows, after = [], end
    while True:
        d = get('https://www.okx.com/api/v5/market/history-candles?' + urllib.parse.urlencode(
            {'instId': sym, 'bar': bar, 'limit': 100, 'after': after}), **({'headers': headers} if headers else {}))
        data = d.get('data') or []
        rows += [(int(r[0]), float(r[4]), float(r[5])) for r in data if int(r[0]) >= start]
        if len(data) < 100:
            break
        after = min(int(r[0]) for r in data)
        if after <= start:
            break
    return rows


BYBIT_RETRIES = 5


def _klines_bybit(category: str, sym: str, interval: str, start: int, end: int) -> list[tuple]:
    """Bybit klines (start ms, close, volume) in [start, end). An answer with no ``result.list`` (a nonzero retCode,
    e.g. a rate limit, comes back as HTTP 200 with an empty result) is retried with backoff, then raised."""
    rows, e = [], end - 1
    while e >= start:
        url = 'https://api.bybit.com/v5/market/kline?' + urllib.parse.urlencode(
            {'category': category, 'symbol': sym, 'interval': interval, 'start': start, 'end': e, 'limit': 1000})
        for attempt in range(BYBIT_RETRIES):
            d = get(url)
            lst = (d.get('result') or {}).get('list')
            if lst is not None:
                break
            STATS['retries'] += 1
            time.sleep(1.5 * 2 ** attempt)
        else:
            raise RuntimeError(f"bybit kline {sym}: retCode {d.get('retCode')} {d.get('retMsg')!r}")
        rows += [(int(r[0]), float(r[4]), float(r[5])) for r in lst]
        if len(lst) < 1000:
            break
        e = min(int(r[0]) for r in lst) - 1
    return rows


def _klines_hyperliquid(coin: str, interval: str, start: int, end: int) -> list[tuple]:
    rows, s = [], start
    while s < end:
        batch = get('https://api.hyperliquid.xyz/info', {'type': 'candleSnapshot', 'req': {
            'coin': coin, 'interval': interval, 'startTime': s, 'endTime': end - 1}})
        if not batch:
            break
        rows += [(int(r['t']), float(r['c']), float(r['v'])) for r in batch]
        last = max(int(r['t']) for r in batch)
        if len(batch) < 5000 or last <= s:
            break
        s = last + 1
    return rows


def _klines_coinbase(product: str, gran: int, start: int, end: int) -> list[tuple]:
    rows, s, step = [], start, 300 * gran * 1000
    while s < end:
        e = min(end, s + step)
        q = {'granularity': gran, 'start': datetime.fromtimestamp(s / 1000, timezone.utc).isoformat(),
             'end': datetime.fromtimestamp((e - 1) / 1000, timezone.utc).isoformat()}
        batch = get(f'https://api.exchange.coinbase.com/products/{product}/candles?' + urllib.parse.urlencode(q))
        rows += [(int(r[0]) * 1000, float(r[4]), float(r[5])) for r in batch if s <= int(r[0]) * 1000 < e]
        s = e
    return rows


def klines(venue: str, coin: str, market: str, interval: str, start: int, end: int) -> list[tuple]:
    """(bar start ms, close, volume) for [start, end); interval '1m' or '1d' (UTC days)."""
    sym = symbol(venue, coin, market)
    if venue == 'binance':
        path = 'https://fapi.binance.com/fapi/v1/klines' if market == 'perp' else 'https://api.binance.com/api/v3/klines'
        return _klines_binance(path, sym, interval, start, end)
    if venue == 'okx':
        return _klines_okx(sym, {'1m': '1m', '1d': '1Dutc', '5m': '5m'}[interval], start, end)
    if venue == 'bybit':
        return _klines_bybit('linear' if market == 'perp' else 'spot', sym, {'1m': '1', '1d': 'D', '5m': '5'}[interval], start, end)
    if venue == 'hyperliquid':
        if market != 'perp':
            raise ValueError('hyperliquid: perps only')
        return _klines_hyperliquid(sym, interval, start, end)
    if venue == 'coinbase':
        return _klines_coinbase(sym if coin != 'USDT' else 'USDT-USD', {'1m': 60, '5m': 300, '1d': 86400}[interval], start, end)
    raise ValueError(venue)


def daily_close(venue: str, coin: str, market: str, start: str = '2021-11-01', end: str = '2026-09-25') -> pd.Series:
    """Price at 00:00 UTC of each date = close of the UTC day before, cached."""
    path = CACHE / 'daily' / f'{venue}-{coin}-{market}-{start}-{end}.parquet'
    if path.exists():
        return pd.read_parquet(path)['close']
    rows = klines(venue, coin, market, '1d', _ms(start), _ms(end))
    s = pd.Series({pd.Timestamp(t, unit='ms') + pd.Timedelta(days=1): c for t, c, _ in rows}, name='close', dtype=float)
    s = s.sort_index()
    s = s[~s.index.duplicated(keep='last')]
    s.index.name = 'date'
    _save(path, s.to_frame())
    return s


def minute_bars(venue: str, coin: str, market: str, day: str) -> pd.DataFrame:
    """One UTC day of 1-minute bars: index = bar start (UTC), columns close, volume. Cached per day."""
    path = CACHE / 'minute' / f'{venue}-{coin}-{market}' / f'{day}.parquet'
    if path.exists():
        return pd.read_parquet(path)
    start = _ms(day)
    rows = klines(venue, coin, market, '1m', start, start + 86400000)
    df = pd.DataFrame(rows, columns=['t', 'close', 'volume']).drop_duplicates('t').sort_values('t')
    df.index = pd.to_datetime(df.pop('t'), unit='ms')
    df.index.name = 'time'
    if day < datetime.now(timezone.utc).date().isoformat():  # never cache an unfinished day
        _save(path, df)
    return df


def minutes(venue: str, coin: str, market: str, start: str, end: str) -> pd.DataFrame:
    days = pd.date_range(start, end, freq='D', inclusive='left')
    frames = [minute_bars(venue, coin, market, d.date().isoformat()) for d in days]
    return pd.concat([f for f in frames if len(f)]).sort_index() if frames else pd.DataFrame(columns=['close', 'volume'])


# ---------------------------------------------------------------- Deribit DVOL

def dvol(coin: str, start: str, end: str) -> pd.Series:
    """Deribit DVOL (annualized implied vol, %) hourly closes, indexed by the hour's start (UTC)."""
    path = CACHE / 'dvol' / f'{coin}-{start}-{end}.parquet'
    if path.exists():
        return pd.read_parquet(path)['dvol']
    rows, s, e = {}, _ms(start), _ms(end)
    while s < e:
        chunk = min(e, s + 900 * 3600 * 1000)
        d = get('https://www.deribit.com/api/v2/public/get_volatility_index_data?' + urllib.parse.urlencode(
            {'currency': coin, 'start_timestamp': s, 'end_timestamp': chunk, 'resolution': 3600}))
        for t, _o, _h, _l, c in d['result']['data']:
            rows[pd.Timestamp(int(t), unit='ms')] = float(c)
        s = chunk
    out = pd.Series(rows, name='dvol', dtype=float).sort_index()
    out.index.name = 'time'
    _save(path, out.to_frame())
    return out


# ---------------------------------------------------------------- capacity snapshot

def snapshot(coins=COINS) -> dict:
    """Current perp open interest (USD) and 24h perp/spot volume (USD) per venue and coin (public)."""
    out: dict = {'at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
    hl = None
    for coin in coins:
        row = {}
        try:
            oi = get(f'https://fapi.binance.com/fapi/v1/openInterest?symbol={coin}USDT')
            t = get(f'https://fapi.binance.com/fapi/v1/ticker/24hr?symbol={coin}USDT')
            ts = get(f'https://api.binance.com/api/v3/ticker/24hr?symbol={coin}USDT')
            row['binance'] = {'oi_usd': float(oi['openInterest']) * float(t['lastPrice']), 'perp_vol_usd': float(t['quoteVolume']),
                              'spot_vol_usd': float(ts['quoteVolume'])}
        except Exception as e:  # noqa: BLE001 - a missing venue is reported, not fatal
            row['binance'] = {'error': str(e)[:120]}
        try:
            oi = get(f'https://www.okx.com/api/v5/public/open-interest?instType=SWAP&instId={coin}-USDT-SWAP')['data'][0]
            t = get(f'https://www.okx.com/api/v5/market/ticker?instId={coin}-USDT-SWAP')['data'][0]
            ts = get(f'https://www.okx.com/api/v5/market/ticker?instId={coin}-USDT')['data'][0]
            row['okx'] = {'oi_usd': float(oi['oiUsd']), 'perp_vol_usd': float(t['volCcy24h']) * float(t['last']),
                          'spot_vol_usd': float(ts['volCcy24h'])}  # spot: quote currency
        except Exception as e:  # noqa: BLE001
            row['okx'] = {'error': str(e)[:120]}
        try:
            t = get(f'https://api.bybit.com/v5/market/tickers?category=linear&symbol={coin}USDT')['result']['list'][0]
            ts = get(f'https://api.bybit.com/v5/market/tickers?category=spot&symbol={coin}USDT')['result']['list'][0]
            row['bybit'] = {'oi_usd': float(t['openInterestValue']), 'perp_vol_usd': float(t['turnover24h']),
                            'spot_vol_usd': float(ts['turnover24h'])}
        except Exception as e:  # noqa: BLE001
            row['bybit'] = {'error': str(e)[:120]}
        try:
            if hl is None:
                meta, ctxs = get('https://api.hyperliquid.xyz/info', {'type': 'metaAndAssetCtxs'})
                hl = {u['name']: c for u, c in zip(meta['universe'], ctxs)}
            c = hl[coin]
            row['hyperliquid'] = {'oi_usd': float(c['openInterest']) * float(c['markPx']), 'perp_vol_usd': float(c['dayNtlVlm'])}
        except Exception as e:  # noqa: BLE001
            row['hyperliquid'] = {'error': str(e)[:120]}
        out[coin] = row
    return out

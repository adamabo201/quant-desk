"""Deribit implied volatility, free and read-only (#2468): the DVOL index's daily candles for BTC and ETH, and a
snapshot of every listed option's mark price and mark IV. Deribit is the exchange that computes DVOL and lists the
options, so both are tier 1. Public JSON-RPC over HTTPS GET, no key, no account: only the two methods in
``METHODS`` can be called (``_call`` refuses any other), so this module can place no order and read no account.

DVOL (``public/get_volatility_index_data``, ``resolution=1D``): the 30-day annualised implied volatility index, in
percent. Rows are ``[start_ms, open, high, low, close]``, one per UTC day stamped 00:00 UTC; at most ``MAX_POINTS``
(1000) per call, newest first, and ``continuation`` is the ``end_timestamp`` of the next, older page. Daily history
starts 2021-03-24 for both coins (measured 2026-11-13: 2,061 days, no gap, no duplicate, no OHLC violation). About
4% of days open away from the previous close (82 BTC, 81 ETH days, up to 7.1 points, the same dates for both coins):
use close to close for changes, never open against the prior close. The API
also returns today's candle while the day is still open and its close moves with every call, so a candle is
final, and is stored or returned, only from ``available_at`` = its day's start + 1 day (``final``). Each row carries
``available_at``; the frame is indexed by ``day`` (the UTC date). A refresh refetches the last ``OVERLAP_DAYS``
cached days and reports how many final candles changed (``revised``: a quality measure, expected 0), the missing
days (``gaps``) and the lag of the newest candle (``lag_days``, 0 when yesterday's candle is in).

Options (``public/get_book_summary_by_currency``, ``kind=option``): one row per listed option (about 980 BTC and
790 ETH; ~530 KB of JSON, ~60 KB of parquet per coin per snapshot). Prices (``mark_price``, ``bid_price``,
``ask_price``, ``mid_price``) are in the base coin (BTC or ETH per contract), ``mark_iv`` is annualised percent,
``underlying_price`` is USD, ``open_interest`` and ``volume`` are base-coin contracts, ``open_interest`` and the
Block RFQ part of ``volume`` are published 8 hours late (Deribit's docs). ``as_of`` is the row's
``creation_timestamp``; ``expiry`` is 08:00 UTC on the expiry date (Deribit's settlement time). A snapshot is a point
in time: one parquet per coin per refresh, named by its ``as_of``; history builds up only as snapshots are taken.

Limits: Deribit rate-limits public calls per IP and publishes no number (docs.deribit.com "Rate limits"); this module
sends at most ``RATE`` requests a second through one ``lab.data.alt`` limiter and at most ``budget`` requests per
refresh (default ``MAX_REQUESTS``). A full DVOL backfill is 3 requests per coin; a daily refresh 1. Cost: $0.

Cache, under ``<lab.data.loaders.CACHE>/deribit`` (``data/`` is not committed): ``dvol/<COIN>.parquet``,
``options/<COIN>/<as_of>.parquet`` and ``state.json`` (each dataset's last refresh). Writes go to a temporary file
renamed over the target; a failed request, an error body, an exhausted budget or a page that does not parse writes
nothing, so a good file is never replaced: the coin is reported ``failed`` and the old file stays. Reads never touch
the network: no cache raises LookupError; ``attrs['stale']`` is set when no clean refresh ran within ``STALE_HOURS``
or the newest candle lags more than a day (DVOL), or when the snapshot is older than ``OPTIONS_STALE_HOURS``.
Each refresh appends one receipt (kind ``RECEIPT_KIND``) through ``lab.data.receipts.append``.

``lab.research.studies.xvenue_data.dvol`` is a study's own hourly DVOL download and stays as it is.

CLI (the only entry point; no scheduler job): ``python -m lab.data.deribit refresh dvol [--currency BTC] [--full]``,
``refresh options``, ``show dvol --currency BTC``, ``show options --currency ETH``.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import secrets
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from lab.core import fsio
from lab.core.clock import now as _now
from lab.data import alt, receipts
from lab.data import loaders as data

BASE = 'https://www.deribit.com/api/v2/public/'
METHODS = frozenset({'get_volatility_index_data', 'get_book_summary_by_currency'})
CURRENCIES = ('BTC', 'ETH')
DAY = pd.Timedelta(days=1)
MAX_POINTS = 1000
OVERLAP_DAYS = 7
RATE = 5.0
MAX_REQUESTS = 20
TIMEOUT = 60
STALE_HOURS = 36
OPTIONS_STALE_HOURS = 1
EXPIRY_HOUR = 8
RECEIPT_KIND = 'deribit'
RECEIPT_SCHEMA = 'lab.data.deribit.receipt/1'
_LICENCE = 'Deribit public market data API, free, no key; Deribit terms of use'
SOURCES = {
    'dvol': {'provider': 'Deribit', 'tier': 1, 'endpoint': BASE + 'get_volatility_index_data', 'licence': _LICENCE,
             'cost_usd_month': 0, 'page': 'https://docs.deribit.com/api-reference/market-data/'
                                          'public-get_volatility_index_data'},
    'options': {'provider': 'Deribit', 'tier': 1, 'endpoint': BASE + 'get_book_summary_by_currency',
                'licence': _LICENCE, 'cost_usd_month': 0,
                'page': 'https://docs.deribit.com/api-reference/market-data/public-get_book_summary_by_currency'}}
DVOL_COLUMNS = ('open', 'high', 'low', 'close')
OPTION_COLUMNS = ('instrument_name', 'expiry', 'strike', 'option_type', 'mark_price', 'mark_iv', 'bid_price',
                  'ask_price', 'mid_price', 'underlying_price', 'underlying_index', 'interest_rate', 'open_interest',
                  'volume', 'volume_usd', 'estimated_delivery_price', 'as_of')
_INSTRUMENT = re.compile(r'^(?P<coin>[A-Z]+)-(?P<expiry>\d{1,2}[A-Z]{3}\d{2})-(?P<strike>[\d.d]+)-(?P<kind>[CP])$')
_LIMIT = alt._RateLimit(RATE)


# ------------------------------------------------------------------ transport

def _root(root: Path | None = None) -> Path:
    return Path(root) if root else data.CACHE / 'deribit'


def _get(url: str) -> bytes:
    """One GET; the body. Raises on any failure (an HTTP error, a timeout)."""
    with urllib.request.urlopen(urllib.request.Request(url, headers=data.UA), timeout=TIMEOUT) as r:
        return r.read()


def _call(method: str, **params) -> tuple[dict | list, bytes]:
    """One public JSON-RPC call; (``result``, raw body). Only ``METHODS`` are allowed. An error body, a testnet
    answer or a body without ``result`` raises."""
    if method not in METHODS:
        raise ValueError(f'deribit: {method!r} is not an allowed public read')
    _LIMIT.wait()
    raw = _get(BASE + method + '?' + urllib.parse.urlencode(params))
    body = json.loads(raw)
    if body.get('error'):
        raise RuntimeError(f"deribit error {body['error'].get('code')}: {body['error'].get('message')}")
    if body.get('testnet'):
        raise RuntimeError('deribit answered from testnet')
    if 'result' not in body:
        raise RuntimeError('deribit body has no result')
    return body['result'], raw


def _store(path: Path, df: pd.DataFrame, **attrs) -> str:
    df = df.copy()
    df.attrs = {**attrs, 'fetched_at': _now().isoformat(timespec='seconds')}
    buf = io.BytesIO()
    df.to_parquet(buf)
    blob = buf.getvalue()
    fsio.write_atomic(path, blob, fsync=False)
    return hashlib.sha256(blob).hexdigest()


def _state(root: Path) -> dict:
    try:
        return json.loads((root / 'state.json').read_text())
    except (FileNotFoundError, ValueError):
        return {}


def _ms(ts: pd.Timestamp | datetime) -> int:
    return int(pd.Timestamp(ts).timestamp() * 1000)


# ------------------------------------------------------------------ parsing

def parse_dvol(rows: list) -> pd.DataFrame:
    """``[[start_ms, open, high, low, close], ...]`` -> a frame indexed by ``day`` (UTC date) with ``available_at``.
    Every candle is kept, the open one included; ``final`` decides what may be stored or read."""
    if not rows:
        raise ValueError('no DVOL candles')
    if any(len(r) != 5 for r in rows):
        raise ValueError('DVOL candle rows are not [ms, open, high, low, close]')
    frame = pd.DataFrame(rows, columns=('start_ms', *DVOL_COLUMNS))
    if frame.isna().any().any():
        raise ValueError('DVOL candle rows are not [ms, open, high, low, close]')
    start = pd.to_datetime(frame.pop('start_ms').astype('int64'), unit='ms', utc=True)
    if (start != start.dt.normalize()).any():
        raise ValueError('a DVOL daily candle does not start at 00:00 UTC')
    frame = frame.astype(float)
    frame['available_at'] = (start + DAY).dt.as_unit('ns')
    frame.index = pd.DatetimeIndex(start.dt.tz_localize(None), name='day').as_unit('ns')
    return frame[~frame.index.duplicated(keep='last')].sort_index()


def final(df: pd.DataFrame, now: datetime) -> pd.DataFrame:
    """Only candles whose UTC day has closed: ``available_at`` (the day's start + 1 day) at or before ``now``."""
    return df[df['available_at'] <= pd.Timestamp(now)]


def _strike(text: str) -> float:
    return float(text.replace('d', '.'))


def parse_book(result: list) -> pd.DataFrame:
    """Book summaries (``kind=option``) -> one row per option, ``OPTION_COLUMNS``. A name that does not parse raises."""
    if not result:
        raise ValueError('no option book summaries')
    rows = []
    for r in result:
        m = _INSTRUMENT.match(r['instrument_name'])
        if not m:
            raise ValueError(f"unparsed instrument {r['instrument_name']!r}")
        rows.append({
            'instrument_name': r['instrument_name'],
            'expiry': pd.Timestamp(datetime.strptime(m['expiry'], '%d%b%y').replace(hour=EXPIRY_HOUR, tzinfo=timezone.utc)),
            'strike': _strike(m['strike']), 'option_type': 'call' if m['kind'] == 'C' else 'put',
            **{k: r.get(k) for k in OPTION_COLUMNS[4:-1]},
            'as_of': pd.Timestamp(r['creation_timestamp'], unit='ms', tz='UTC')})
    df = pd.DataFrame(rows, columns=OPTION_COLUMNS)
    num = [c for c in OPTION_COLUMNS[4:-1] if c != 'underlying_index']
    df[num] = df[num].astype(float)
    df['expiry'] = df['expiry'].dt.as_unit('ns')
    df['as_of'] = df['as_of'].dt.as_unit('ns')
    if (df['mark_iv'] < 0).any() or df['mark_iv'].isna().any():
        raise ValueError('an option has no or a negative mark_iv')
    return df.sort_values(['expiry', 'strike', 'option_type'], kind='stable').reset_index(drop=True)


# ------------------------------------------------------------------ refresh

class _Run:
    """One refresh: the per-coin outcomes, the request budget, ``state.json`` and the receipt."""

    def __init__(self, dataset: str, root: Path, budget: int):
        self.dataset, self.root, self.budget = dataset, root, budget
        self.coins: dict[str, dict] = {}
        self.started = _now()

    def call(self, method: str, **params) -> tuple[dict | list, bytes]:
        if self.budget < 1:
            raise RuntimeError(f'request budget spent before {params.get("currency")} was complete')
        self.budget -= 1
        return _call(method, **params)

    def finish(self) -> dict:
        counts = {k: sum(c['outcome'] == k for c in self.coins.values()) for k in ('ok', 'failed')}
        outcome = 'failed' if not counts['ok'] else 'partial' if counts['failed'] else 'ok'
        out = {'dataset': self.dataset, 'outcome': outcome, **counts, 'coins': self.coins}
        state = _state(self.root)
        entry = state.setdefault(self.dataset, {})
        entry.update(last_refresh=self.started.isoformat(timespec='seconds'), last_outcome=outcome)
        if outcome == 'ok':
            entry['last_clean_refresh'] = self.started.isoformat(timespec='seconds')
        fsio.write_atomic(self.root / 'state.json', json.dumps(state, indent=1).encode(), fsync=False)
        self._receipt(out)
        return out

    def _receipt(self, out: dict) -> None:
        """Append one receipt; a receipt problem is printed and never stops a refresh."""
        if not receipts.enabled():
            return
        try:
            receipts.append(data.CACHE / 'receipts', {
                'schema': RECEIPT_SCHEMA, 'kind': RECEIPT_KIND, 'symbol': self.dataset,
                'id': f'deribit-{self.started:%Y%m%dT%H%M%S}Z-{secrets.token_hex(5)}',
                'recorded_at': _now().isoformat(timespec='milliseconds'), 'source': SOURCES[self.dataset],
                'started_at': self.started.isoformat(timespec='seconds'), **out})
        except Exception as e:  # noqa: BLE001 - a receipt must never fail the refresh
            print(f'deribit: receipt not written: {e!r}', file=sys.stderr)


def _dvol_path(root: Path, coin: str) -> Path:
    return root / 'dvol' / f'{coin}.parquet'


def _dvol_pages(run: _Run, coin: str, start_ms: int, end_ms: int) -> tuple[list, list[str]]:
    """Every candle from ``start_ms`` to ``end_ms``, following ``continuation`` back; (rows, raw sha256 per page)."""
    rows, shas = [], []
    while True:
        result, raw = run.call('get_volatility_index_data', currency=coin, start_timestamp=start_ms,
                               end_timestamp=end_ms, resolution='1D')
        rows += result['data']
        shas.append(hashlib.sha256(raw).hexdigest())
        nxt = result.get('continuation')
        if not nxt or nxt < start_ms or nxt >= end_ms:
            return rows, shas
        end_ms = nxt


def _dvol_one(run: _Run, coin: str, full: bool) -> dict:
    path, now = _dvol_path(run.root, coin), _now()
    old = None if full or not path.exists() else pd.read_parquet(path)
    start = 0 if old is None or old.empty else _ms(old.index.max() - OVERLAP_DAYS * DAY)
    rows, shas = _dvol_pages(run, coin, start, _ms(now))
    every = parse_dvol(rows)
    fresh = final(every, now)
    if fresh.empty:
        raise ValueError('no final DVOL candle in the response')
    still_open = every.drop(fresh.index)
    revised, added = 0, len(fresh)
    if old is not None and not old.empty:
        both = fresh.index.intersection(old.index)
        revised = int((fresh.loc[both, list(DVOL_COLUMNS)] - old.loc[both, list(DVOL_COLUMNS)]).abs()
                      .gt(1e-9).any(axis=1).sum())
        added = len(fresh.index.difference(old.index))
        fresh = pd.concat([old.drop(both), fresh]).sort_index()
    span = pd.date_range(fresh.index.min(), fresh.index.max(), freq='D')
    yesterday = pd.Timestamp(now).tz_convert('UTC').tz_localize(None).normalize() - DAY
    sha = _store(path, fresh, source_url=SOURCES['dvol']['endpoint'], currency=coin, raw_sha256=shas)
    out = {'outcome': 'ok', 'rows': len(fresh), 'added': added, 'revised': revised,
           'gaps': len(span) - len(fresh), 'first': str(fresh.index.min().date()), 'last': str(fresh.index.max().date()),
           'lag_days': (yesterday - fresh.index.max()).days, 'requests': len(shas), 'raw_sha256': shas,
           'output_sha256': sha}
    if not still_open.empty:
        last = still_open.iloc[-1]
        out['open_candle'] = {'day': str(still_open.index[-1].date()), 'close': float(last['close']),
                              'final_at': last['available_at'].isoformat()}
    return out


def refresh_dvol(currencies=CURRENCIES, root: Path | None = None, budget: int = MAX_REQUESTS,
                 full: bool = False) -> dict:
    """Fetch DVOL daily candles: the whole history for a coin with no cache (or ``full``), else the last
    ``OVERLAP_DAYS`` cached days onward. Stores final candles only; a failure leaves the cached file as it was."""
    run = _Run('dvol', _root(root), budget)
    for coin in currencies:
        try:
            run.coins[coin] = _dvol_one(run, coin, full)
        except Exception as e:  # noqa: BLE001 - reported; the old file stays
            path = _dvol_path(run.root, coin)
            run.coins[coin] = {'outcome': 'failed', 'error': f'{type(e).__name__}: {e}'[:300],
                               'cache_rows': len(pd.read_parquet(path)) if path.exists() else None}
    return run.finish()


def _options_dir(root: Path, coin: str) -> Path:
    return root / 'options' / coin


def refresh_options(currencies=CURRENCIES, root: Path | None = None, budget: int = MAX_REQUESTS) -> dict:
    """Take one snapshot of every listed option per coin; a failure writes nothing."""
    run = _Run('options', _root(root), budget)
    for coin in currencies:
        try:
            result, raw = run.call('get_book_summary_by_currency', currency=coin, kind='option')
            df = parse_book(result)
            as_of = df['as_of'].max()
            path = _options_dir(run.root, coin) / f'{as_of:%Y%m%dT%H%M%S}Z.parquet'
            raw_sha = hashlib.sha256(raw).hexdigest()
            sha = _store(path, df, source_url=SOURCES['options']['endpoint'], currency=coin, raw_sha256=raw_sha)
            run.coins[coin] = {'outcome': 'ok', 'rows': len(df), 'as_of': as_of.isoformat(),
                               'expiries': int(df['expiry'].nunique()), 'no_bid': int(df['bid_price'].isna().sum()),
                               'raw_bytes': len(raw), 'raw_sha256': raw_sha, 'output_sha256': sha,
                               'file_bytes': path.stat().st_size}
        except Exception as e:  # noqa: BLE001 - reported; nothing is written
            run.coins[coin] = {'outcome': 'failed', 'error': f'{type(e).__name__}: {e}'[:300]}
    return run.finish()


# ------------------------------------------------------------------ reads

def _refresh_age(root: Path, dataset: str) -> tuple[str | None, float | None, str | None]:
    entry = _state(root).get(dataset, {})
    clean = entry.get('last_clean_refresh')
    age = (_now() - datetime.fromisoformat(clean)).total_seconds() / 3600 if clean else None
    return clean, None if age is None else round(age, 2), entry.get('last_outcome')


def dvol(currency: str = 'BTC', start=None, end=None, root: Path | None = None) -> pd.DataFrame:
    """Final DVOL daily candles (percent) for ``currency``, indexed by UTC ``day``; never touches the network."""
    base = _root(root)
    path = _dvol_path(base, currency)
    if not path.exists():
        raise LookupError(f'no DVOL cache for {currency} in {path.parent} '
                          f'(python -m lab.data.deribit refresh dvol --currency {currency})')
    df = final(pd.read_parquet(path), _now())
    if start is not None:
        df = df[df.index >= pd.Timestamp(start)]
    if end is not None:
        df = df[df.index <= pd.Timestamp(end)]
    clean, age, outcome = _refresh_age(base, 'dvol')
    yesterday = pd.Timestamp(_now()).tz_convert('UTC').tz_localize(None).normalize() - DAY
    lag = None if df.empty else (yesterday - df.index.max()).days
    df.attrs = {'dataset': 'dvol', 'currency': currency, 'source': SOURCES['dvol'], 'units': 'annualised IV, percent',
                'last_clean_refresh': clean, 'refresh_age_hours': age, 'last_outcome': outcome,
                'last_day': None if df.empty else str(df.index.max().date()), 'lag_days': lag,
                'stale': age is None or age > STALE_HOURS or lag is None or lag > 1}
    return df


def options(currency: str = 'BTC', at=None, root: Path | None = None) -> pd.DataFrame:
    """The newest option snapshot for ``currency`` (at or before ``at`` when given); never touches the network."""
    directory = _options_dir(_root(root), currency)
    files = sorted(directory.glob('*.parquet'))
    if at is not None:
        ts = pd.Timestamp(at)
        ts = ts.tz_localize('UTC') if ts.tzinfo is None else ts.tz_convert('UTC')
        files = [f for f in files if f.stem <= f'{ts:%Y%m%dT%H%M%S}Z']
    if not files:
        raise LookupError(f'no option snapshot for {currency} in {directory} '
                          f'(python -m lab.data.deribit refresh options --currency {currency})')
    df = pd.read_parquet(files[-1])
    as_of = df['as_of'].max()
    age = (pd.Timestamp(_now()) - as_of) / timedelta(hours=1)
    df.attrs = {'dataset': 'options', 'currency': currency, 'source': SOURCES['options'], 'snapshots': len(files),
                'as_of': as_of.isoformat(), 'age_hours': round(age, 2), 'stale': age > OPTIONS_STALE_HOURS,
                'units': 'prices in base coin; mark_iv annualised percent; underlying_price USD'}
    return df


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog='python -m lab.data.deribit', description=__doc__.split('\n')[0])
    sub = p.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('refresh')
    r.add_argument('dataset', choices=tuple(SOURCES))
    r.add_argument('--currency', choices=CURRENCIES, action='append')
    r.add_argument('--budget', type=int, default=MAX_REQUESTS)
    r.add_argument('--full', action='store_true', help='refetch the whole DVOL history')
    s = sub.add_parser('show')
    s.add_argument('dataset', choices=tuple(SOURCES))
    s.add_argument('--currency', choices=CURRENCIES, default='BTC')
    args = p.parse_args(argv)
    if args.cmd == 'refresh':
        coins = tuple(args.currency or CURRENCIES)
        res = (refresh_dvol(coins, budget=args.budget, full=args.full) if args.dataset == 'dvol'
               else refresh_options(coins, budget=args.budget))
        print(json.dumps(res, indent=1, default=str))
        return int(res['outcome'] != 'ok')
    df = dvol(args.currency) if args.dataset == 'dvol' else options(args.currency)
    print(df.tail(20).to_string())
    print(json.dumps(df.attrs, default=str))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

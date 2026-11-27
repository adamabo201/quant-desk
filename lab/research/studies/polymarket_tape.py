"""Shared Polymarket reads for the ADR 0026 studies (polymarket_maker, polymarket_favourite). Data only, no keys.

* ``candidates()``: every closed market with volume >= $10k and an end date 2024-12..2027-12 (gamma keyset pages of
  100), with the fields the studies need: outcome prices, end and close times, the gamma event id, and the market's
  own fee record (``feesEnabled``, ``feeType``, ``feeSchedule``).
* ``taker_trades(cid, lo, hi)``: the market's taker fills in [lo, hi]. A window cached before data-api v1 was retired
  reads as it was; any other is cut from the market's whole taker tape (``/v2/trades``, cached per market), and is
  unreadable when it starts before the three years v2 serves (less a day's margin).
* ``draw(...)``: the per-month (and optional per-stratum) seeded draw both studies pre-registered.

HTTP, caching and the resolved-winner rule are polymarket_smart_money's.
"""
from __future__ import annotations

import time

import numpy as np
import pandas as pd

from lab.research.studies.polymarket_smart_money import CACHE as SM_CACHE, GAMMA, SERVED, _read, _ts, _write, binary_winner, get, \
    market_trades

CACHE = SM_CACHE.parent / 'polymarket_adr0026'
END_MIN, END_MAX = '2024-12-01T00:00:00Z', '2027-12-31T00:00:00Z'
KEEP = ('id', 'conditionId', 'endDate', 'startDate', 'closedTime', 'volumeNum', 'outcomePrices', 'feesEnabled',
        'feeType', 'feeSchedule')
TCOLS = ['ts', 'side', 'outcome', 'price', 'size']
EDGE = 86400                # v2's three years end to the day: a window starting within a day of that edge is unread


def candidates(refresh: bool = False) -> list[dict]:
    path = CACHE / 'candidates.json.gz'
    cached = None if refresh else _read(path)
    if cached is not None:
        return cached
    part = CACHE / 'candidates.partial.json.gz'
    state = _read(part) or {'out': [], 'cursor': None}
    out, cursor = state['out'], state['cursor']
    while True:
        params = {'closed': 'true', 'limit': 100, 'volume_num_min': 10000, 'end_date_min': END_MIN,
                  'end_date_max': END_MAX}
        page = get(GAMMA + '/keyset', params | ({'after_cursor': cursor} if cursor else {}))
        for m in page.get('markets') or []:
            row = {k: m.get(k) for k in KEEP}
            row['event_id'] = str((m.get('events') or [{}])[0].get('id') or m.get('id'))
            out.append(row)
        cursor = page.get('next_cursor')
        if not cursor or not page.get('markets'):
            break
        if len(out) % 5000 < 100:
            _write(part, {'out': out, 'cursor': cursor})
            print(f'candidates: {len(out)} so far', flush=True)
    _write(path, out)
    part.unlink(missing_ok=True)
    return out


def resolved(refresh: bool = False) -> pd.DataFrame:
    """Candidates that resolved as binary markets, with epoch times and the winning outcome index."""
    rows = []
    for m in candidates(refresh):
        w = binary_winner(m)
        if w is None or not m.get('conditionId') or not m.get('endDate') or not m.get('closedTime'):
            continue
        fs = m.get('feeSchedule') or {}
        rows.append({'id': int(m['id']), 'cid': m['conditionId'], 'event_id': m['event_id'], 'winner': w,
                     'end_ts': _ts(m['endDate']), 'start_ts': _ts(m.get('startDate')),
                     'closed_ts': _ts(m['closedTime']), 'volume': float(m.get('volumeNum') or 0),
                     'fees_enabled': bool(m.get('feesEnabled')), 'fee_type': m.get('feeType') or '',
                     'fee_rate': float(fs.get('rate') or 0.0), 'rebate_rate': float(fs.get('rebateRate') or 0.0),
                     'taker_only': fs.get('takerOnly', True) is not False})
    df = pd.DataFrame(rows)
    df['month'] = pd.to_datetime(df['closed_ts'], unit='s', utc=True).dt.strftime('%Y-%m')
    return df


def draw(df: pd.DataFrame, months: list[str], per: int, seed: int, strata: str | None = None) -> pd.DataFrame:
    """``per`` markets per month (and per value of column ``strata``), sorted by gamma id, rng seed + month index."""
    out = []
    for i, mo in enumerate(months):
        rng = np.random.default_rng(seed + i)
        x = df[df['month'] == mo]
        groups = sorted(x[strata].unique()) if strata else [None]
        for g in groups:
            y = (x if g is None else x[x[strata] == g]).sort_values('id')
            k = min(per, len(y))
            if k:
                out.append(y.iloc[sorted(rng.choice(len(y), size=k, replace=False))])
    return pd.concat(out, ignore_index=True) if out else df.iloc[:0]


def _window(cid: str, lo: int, hi: int) -> list[list] | None:
    path = CACHE / 'taker' / cid / f'{lo}_{hi}.json.gz'
    cached = _read(path)
    if cached is not None:
        return cached
    if lo < time.time() - SERVED + EDGE:                # v2 no longer serves the start of this window
        return None
    whole = CACHE / 'taker' / cid / 'all.json.gz'
    rows = _read(whole)
    if rows is None:
        rows = market_trades(cid, taker_only=True)
        if rows is None:
            return None
        rows = [[ts, side, outcome, price, size] for ts, _, side, outcome, price, size in rows]
        _write(whole, rows)
    return [r for r in rows if lo <= r[0] <= hi]


def taker_trades(cid: str, lo: int, hi: int) -> pd.DataFrame | None:
    """Taker fills of one market in [lo, hi] (epoch seconds), oldest first; None if the tape could not be read."""
    if hi < lo:
        return pd.DataFrame(columns=TCOLS)
    rows = _window(cid, int(lo), int(hi))
    if rows is None:
        return None
    df = pd.DataFrame(rows, columns=TCOLS)
    return df.sort_values('ts', kind='stable').reset_index(drop=True)

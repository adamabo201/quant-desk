"""Hyperliquid carry shadow: a keyless, read-only recorder of mainnet public data, and the shadow P&L it feeds.

The data behind ``lab/experiments/perp-funding-carry-hl1.toml`` (#982): a forward-only paper shadow of perp funding
carry with both legs on Hyperliquid (Unit spot long, USDC perp short), BTC/ETH/SOL. Public ``POST /info`` calls on
mainnet only: no key, no account, no order, no allocation, no venue adapter (this file is not on ops/review_gates.py
MONEY_PATHS and must never place, size or cancel anything).

``refresh`` (terminal/scheduler.py's hourly ``hl_carry`` job) appends, under ``<LAB_LIVE_DIR>/hl_carry/``:

* ``funding.jsonl``: every hourly funding print per coin (``fundingHistory``), from WARMUP_DAYS before the forward
  window opens (the signal's look-back), each print once: ``{coin, time, rate, premium}``;
* ``daily.jsonl``: each UTC day's 00:00 opens of the coin's spot pair and its perp (``candleSnapshot`` 1d), once a day
  has both: ``{coin, day, spot_pair, spot_open, perp_open}``;
* ``books.jsonl``: one top-of-book snapshot per coin per run (``l2Book`` of the spot pair and of the perp): best bid
  and ask, quoted spread and the cost of sweeping $5k, in bp: ``{at, coin, spot_pair, spot: {...}, perp: {...}}``.

A missed hour loses only that hour's book snapshot: funding prints and daily opens are public history, re-read from
the last recorded one on the next run. ``shadow`` replays the pre-registered rule on what is recorded (through
``lab.research.studies.funding_carry.simulate_sleeve``, the code that selected it) and returns each arm's running record. It is
display only: the experiment's one look is ``python -m lab.research.studies.hl_carry_shadow --look`` at the pinned end date.
"""
from __future__ import annotations

import json
import math
import os
import statistics
import tomllib
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from lab.paths import LAB as ROOT

EXPERIMENT = 'perp-funding-carry-hl1'
SPEC = ROOT / 'experiments' / f'{EXPERIMENT}.toml'
INFO = 'https://api.hyperliquid.xyz/info'  # mainnet; the testnet's funding is synthetic (docs/architecture/venues/hyperliquid-carry.md)
DIR = 'hl_carry'
FUNDING_FILE, DAILY_FILE, BOOKS_FILE = 'funding.jsonl', 'daily.jsonl', 'books.jsonl'
WARMUP_DAYS = 15  # the L14 signal of the window's first day reads days D-14..D-1
SWEEP_USD = 5_000
TIMEOUT = 15
HOUR, DAY = 3_600_000, 86_400_000
PAGE = 500  # fundingHistory returns at most 500 prints a call
SCHEMA = 1


def spec() -> dict:
    return tomllib.loads(SPEC.read_text())


def coins() -> dict[str, str]:
    """coin -> spot token (BTC -> UBTC), from the pre-registration."""
    return dict(spec()['fixed']['spot_tokens'])


def window() -> tuple[str, str]:
    start, end = spec()['holdout']
    return start, end


def live_dir(path=None) -> Path:
    return Path(path or os.environ.get('LAB_LIVE_DIR') or 'lab-live') / DIR


def _ms(day: str) -> int:
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp() * 1000)


def _day(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).date().isoformat()


def post(body: dict):
    """One public mainnet /info call. The URL is fixed: nothing here can reach another host."""
    req = urllib.request.Request(INFO, data=json.dumps(body).encode(), headers={'Content-Type': 'application/json',
                                                                              'User-Agent': 'research-desk/hl-carry'})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.loads(r.read())


# ---------------------------------------------------------------- reads (pure but for ``call``)

def spot_pairs(call, tokens: dict[str, str]) -> dict[str, str]:
    """coin -> spot pair id ('@142') of TOKEN/USDC with the largest 24h volume (the venue study's rule)."""
    meta, ctxs = call({'type': 'spotMetaAndAssetCtxs'})
    names = {t['index']: t['name'] for t in meta['tokens']}
    best: dict[str, tuple[float, str]] = {}
    for u in meta['universe']:
        base, quote = (names.get(i) for i in u['tokens'])
        ctx = ctxs[u['index']] if u['index'] < len(ctxs) else {}
        vol = float(ctx.get('dayNtlVlm') or 0)
        for coin, tok in tokens.items():
            if base == tok and quote == 'USDC' and (coin not in best or vol > best[coin][0]):
                best[coin] = (vol, u['name'])
    return {c: v[1] for c, v in best.items()}


def funding_prints(call, coin: str, start_ms: int, end_ms: int) -> list[dict]:
    """Every print with start_ms <= time <= end_ms, oldest first, paged."""
    rows, s = {}, start_ms
    while s <= end_ms:
        batch = call({'type': 'fundingHistory', 'coin': coin, 'startTime': s, 'endTime': end_ms}) or []
        for r in batch:
            t = int(r['time'])
            rows[t] = {'coin': coin, 'time': t, 'rate': float(r['fundingRate']),
                       'premium': None if r.get('premium') is None else float(r['premium'])}
        if len(batch) < PAGE:
            break
        last = max(int(r['time']) for r in batch)
        if last < s:
            break
        s = last + 1
    return [rows[t] for t in sorted(rows)]


def day_opens(call, pair: str, start_ms: int, end_ms: int) -> dict[str, float]:
    """UTC day -> the 1d candle's open (the 00:00 price)."""
    batch = call({'type': 'candleSnapshot', 'req': {'coin': pair, 'interval': '1d', 'startTime': start_ms,
                                                     'endTime': end_ms}}) or []
    return {_day(int(c['t'])): float(c['o']) for c in batch if int(c['t']) % DAY == 0}


def sweep_bp(levels: list[dict], mid: float, notional: float) -> float | None:
    """Average fill vs mid, in bp, of a taker order of ``notional`` USD; None if the shown book is too thin."""
    left, cost = notional, 0.0
    for lv in levels:
        px, sz = float(lv['px']), float(lv['sz'])
        take = min(left, px * sz)
        cost += take * abs(px / mid - 1)
        left -= take
        if left <= 1e-9:
            return cost / notional * 1e4
    return None


def top(call, coin_id: str) -> dict:
    """Best bid/ask of one book, its quoted spread and the worse of buying and selling $5k, in bp."""
    book = call({'type': 'l2Book', 'coin': coin_id})
    bids, asks = book['levels']
    if not bids or not asks:
        return {'bid': None, 'ask': None, 'spread_bp': None, 'sweep_bp': None}
    bid, ask = float(bids[0]['px']), float(asks[0]['px'])
    mid = (bid + ask) / 2
    sweeps = [sweep_bp(asks, mid, SWEEP_USD), sweep_bp(bids, mid, SWEEP_USD)]
    return {'bid': bid, 'ask': ask, 'spread_bp': round((ask - bid) / mid * 1e4, 4),
            'sweep_bp': None if None in sweeps else round(max(sweeps), 4)}


# ---------------------------------------------------------------- files

def read(path: Path) -> list[dict]:
    """A jsonl file's records; a line a crash cut short is skipped (the next run re-reads public history)."""
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def append(path: Path, rows: list[dict]) -> int:
    if not rows:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a') as f:
        for r in rows:
            f.write(json.dumps(r, sort_keys=True) + '\n')
        f.flush()
        os.fsync(f.fileno())
    return len(rows)


# ---------------------------------------------------------------- the recorder

def refresh(path=None, call=None, now: datetime | None = None) -> dict:
    """One recorder run: append new funding prints, new daily opens and one book snapshot per coin, then replay the
    shadow. Raises if no coin could be read at all; a coin that failed is named in ``errors``."""
    call = call or post
    now = now or datetime.now(timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    base = live_dir(path)
    tokens = coins()
    start, _ = window()
    from_ms = _ms(start) - WARMUP_DAYS * DAY
    funding_seen = read(base / FUNDING_FILE)
    last_print = {}
    for r in funding_seen:
        last_print[r['coin']] = max(last_print.get(r['coin'], 0), int(r['time']))
    have_days = {(r['coin'], r['day']) for r in read(base / DAILY_FILE)}
    errors, added, reads = {}, {'funding': 0, 'daily': 0, 'books': 0}, 0
    try:
        pairs = spot_pairs(call, tokens)
    except Exception as e:  # noqa: BLE001 - the perp side still records
        pairs, errors['spot_meta'] = {}, _err(e)
    books = []
    for coin in tokens:
        try:
            new = funding_prints(call, coin, max(from_ms, last_print.get(coin, 0) + 1), now_ms)
            added['funding'] += append(base / FUNDING_FILE, [r for r in new if r['time'] > last_print.get(coin, 0)])
            reads += 1
        except Exception as e:  # noqa: BLE001
            errors[f'{coin} funding'] = _err(e)
        pair = pairs.get(coin)
        if pair is None:
            errors.setdefault(f'{coin} spot', f'no {tokens[coin]}/USDC pair')
            continue
        try:
            days = sorted(d for c, d in have_days if c == coin)
            lo = _ms(days[-1]) + DAY if days else from_ms
            perp = day_opens(call, coin, lo, now_ms)
            spot = day_opens(call, pair, lo, now_ms)
            rows = [{'coin': coin, 'day': d, 'spot_pair': pair, 'spot_open': spot[d], 'perp_open': perp[d]}
                    for d in sorted(set(perp) & set(spot)) if (coin, d) not in have_days]
            added['daily'] += append(base / DAILY_FILE, rows)
            reads += 1
        except Exception as e:  # noqa: BLE001
            errors[f'{coin} daily'] = _err(e)
        try:
            books.append({'at': now_ms, 'coin': coin, 'spot_pair': pair, 'spot': top(call, pair), 'perp': top(call, coin)})
            reads += 1
        except Exception as e:  # noqa: BLE001
            errors[f'{coin} book'] = _err(e)
    added['books'] = append(base / BOOKS_FILE, books)
    if not reads:
        raise RuntimeError('hyperliquid: nothing recorded: ' + '; '.join(f'{k}: {v}' for k, v in errors.items())[:300])
    out = {'schema': SCHEMA, 'experiment': EXPERIMENT, 'at': now.isoformat(timespec='seconds'), 'added': added,
           'errors': errors, 'dir': str(base), 'label': 'paper shadow from public data, display only, not evidence '
                                                         'until the one look'}
    try:
        out['shadow'] = shadow(path)
    except Exception as e:  # noqa: BLE001 - the recording stands; the replay's failure is reported beside it
        out['shadow_error'] = _err(e)
    return out


def _err(e: Exception) -> str:
    return f'{type(e).__name__}: {e}'[:160]


# ---------------------------------------------------------------- the shadow P&L

def daily_funding(prints: list[dict]) -> dict[str, float]:
    """UTC day D -> sum of the prints stamped in (D 00:00, D+1 00:00] (a print a few ms after the hour belongs to
    that hour, as lab.research.studies.xvenue_data.daily_funding counts it)."""
    out: dict[str, float] = {}
    for r in prints:
        t = (int(r['time']) + 30_000) // 60_000 * 60_000  # to the minute
        d = _day(t - 1)
        out[d] = out.get(d, 0.0) + float(r['rate'])
    return out


def half_spreads(books: list[dict], coin: str, leg: str, days: list[str], fallback_bp: float) -> list[float]:
    """Per decision day, half the quoted spread (bp) in the last snapshot at or before D 00:00 and at most 24 h old;
    else ``fallback_bp`` (the pre-registration)."""
    snaps = sorted((int(b['at']), b[leg]['spread_bp']) for b in books
                   if b.get('coin') == coin and isinstance(b.get(leg), dict) and b[leg].get('spread_bp') is not None)
    out, j, last = [], 0, None
    for d in days:
        t = _ms(d)
        while j < len(snaps) and snaps[j][0] <= t:
            last = snaps[j]
            j += 1
        out.append(last[1] / 2 if last is not None and t - last[0] <= DAY else fallback_bp)
    return out


def replay(funding: list[dict], daily: list[dict], books: list[dict], start: str, end: str | None = None,
           arms: list[str] | None = None) -> dict:
    """Each arm's daily net returns over [start, end] (pandas Series), from recorded or re-read rows: the rule,
    costs and capital of the pre-registration, through lab.research.studies.funding_carry.simulate_sleeve."""
    import pandas as pd

    from lab.research.studies import funding_carry as fc
    fx = spec()['fixed']
    rule = dict(fx['rule'])
    stress, fee = fx['cost_stress'], fx['taker_fee_bp']
    fallback = fx['half_spread_fallback_bp']
    out = {}
    for arm in arms or spec()['grid']['arm']:
        cfg = fx['arms'][arm]
        sleeves = {}
        for coin in cfg['coins']:
            f = daily_funding([r for r in funding if r['coin'] == coin])
            opens = {r['day']: r for r in daily if r['coin'] == coin}
            if not f or not opens:
                continue
            last = max(f)  # the newest day whose prints may be incomplete is never scored: s1 needs D+1's open
            days = pd.date_range(min(min(f), min(opens)), max(max(opens), last), freq='D')
            labels = [str(d.date()) for d in days]
            fs = pd.Series([f.get(d, math.nan) for d in labels], index=days)
            spot = pd.Series({pd.Timestamp(d): r['spot_open'] for d, r in opens.items()}).sort_index()
            perp = pd.Series({pd.Timestamp(d): r['perp_open'] for d, r in opens.items()}).sort_index()
            complete = [d for d in labels if d < last]  # day `last` may still be collecting prints
            fs = fs.loc[:complete[-1]] if complete else fs.iloc[:0]
            labels = labels[:len(fs)]
            cs = [stress * (fee['hyperliquid_spot'] + h) / 1e4
                  for h in half_spreads(books, coin, 'spot', labels, fallback[coin])]
            cp = [stress * (fee['hyperliquid_perp'] + h) / 1e4
                  for h in half_spreads(books, coin, 'perp', labels, fallback[coin])]
            sim = fc.simulate_sleeve(fs, spot, perp, rule, cs, cp, 0.0, pd.Timestamp(start),
                                     k=cfg['capital_per_notional'], move=fx['rebalance_move'],
                                     transfer=fx['transfer_cost_bp'] / 1e4)
            sleeves[coin] = sim.loc[start:end]
        if len(sleeves) != len(cfg['coins']):
            out[arm] = {'returns': pd.Series(dtype=float), 'sleeves': sleeves, 'missing': sorted(set(cfg['coins']) - set(sleeves))}
            continue
        frame = pd.concat({c: s['ret'] for c, s in sleeves.items()}, axis=1).dropna()
        out[arm] = {'returns': frame.mean(axis=1), 'sleeves': sleeves, 'missing': []}
    return out


def record(r) -> dict:
    """A running record's plain numbers (display only)."""
    r = r.dropna()
    if not len(r):
        return {'days': 0}
    eq, peak, dd = 1.0, 1.0, 0.0
    for x in r:
        eq *= 1 + x
        peak = max(peak, eq)
        dd = min(dd, eq / peak - 1)
    sd = statistics.pstdev(r) if len(r) > 1 else 0.0
    return {'days': int(len(r)), 'from': str(r.index[0].date()), 'through': str(r.index[-1].date()),
            'net_return': round(eq - 1, 6), 'ann_return': round(float(r.mean()) * 365, 6),
            'sharpe': round(float(r.mean()) / sd * math.sqrt(365), 3) if sd > 0 else None, 'max_dd': round(dd, 6)}


def shadow(path=None) -> dict:
    """The running shadow record of each arm on the recorded files, inside the forward window (display only)."""
    base = live_dir(path)
    start, end = window()
    arms = replay(read(base / FUNDING_FILE), read(base / DAILY_FILE), read(base / BOOKS_FILE), start, end)
    out = {}
    for arm, res in arms.items():
        held = [c for c, s in res['sleeves'].items() if len(s) and s['pos'].iloc[-1] != 0]
        out[arm] = {**record(res['returns']), 'in_market': held, 'missing': res['missing']}
    return {'window': [start, end], 'look_on_or_after': (date.fromisoformat(end) + timedelta(days=1)).isoformat(),
            'arms': out}

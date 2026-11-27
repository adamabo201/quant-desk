"""Following Polymarket wallets with a significant past record (Rothschild & Sethi 2016 on trader heterogeneity).

    python -m lab.research.studies.polymarket_smart_money --feasibility   # step 0: is the full tape retrievable? (no P&L)
    python -m lab.research.studies.polymarket_smart_money                 # development window (appends the 4 trials)
    python -m lab.research.studies.polymarket_smart_money --holdout       # the one holdout look of the dev-selected rule
                                                                 # (refused once done; --force records a contaminated re-run)

Experiment ``lab/experiments/polymarket-smart-money-follow.toml`` (pre-registered 2026-10-23). Data only: Polymarket is
never a venue for this desk, and a study never trades.

* Draw: gamma-api closed binary markets (outcome prices exactly 1 and 0) with volume >= $10k, resolution month by
  ``closedTime`` 2024-07..2026-09, ``fixed.markets_per_month`` per month by ``numpy.random.default_rng(seed)`` over the
  month's markets sorted by gamma id. Drawn before any trade is read.
* Tape: one row per wallet per fill (the taker's and each maker's). Until 2026-11-15 from data-api v1 ``/trades``
  ``takerOnly=false`` in ``start``/``end`` windows; v1 was retired, so a market not cached by then is read from
  ``/v2/trades`` ``taker_only=false`` by cursor (``market_trades``, #2949), which serves a market's last three years.
  Complete when the summed row size is within 1% of twice gamma's ``volumeNum``
  (``volumeNum`` is the taker shares; checked on two markets before the draw: 352,039 = 2 x 176,019.5).
* Step 0, feasibility (run first): >= 80% of drawn markets and >= 50% of their volume complete, else NOT FEASIBLE and
  nothing is scored. Rules, signal, entry, fee, P&L and bar as the toml.
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from lab.research import cash_hurdle, registry
from lab.predmarkets import kalshi
from lab.research.studies.kalshi_maker import verdict, wcluster_t

EXPERIMENT = 'polymarket-smart-money-follow'
STUDY = 'polymarket_smart_money'
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
CACHE = kalshi.CACHE.parent / 'polymarket_smart_money'
GAMMA = 'https://gamma-api.polymarket.com/markets'
TRADES = 'https://data-api.polymarket.com/v2/trades'   # v1 /trades was retired on 2026-11-15 (#2949)
TRADE_PAGE = 1000                                      # the v2 maximum
SERVED = 3 * 365 * 86400                               # v2 serves a market's last three years, whatever the bounds
UNLABELED = 999                                        # v2's outcome_index for an outcome it could not label
UA = {'User-Agent': 'research-desk/lab (market-data only)', 'Accept': 'application/json'}
FIRST_MONTH, LAST_MONTH = '2024-07', '2026-09'
COMPLETE_TOL = 0.01
MIN_SIGNAL_LEAD = 24 * 3600
MAX_ENTRY_WAIT = 6 * 3600
SLIPPAGE = 0.01
FEE_RATE = 0.07
MAX_PRICE = 0.97
MIN_SIGNAL_NOTIONAL = 100.0
MIN_BOUGHT = 1000.0
SMART_T = 2.0
YEAR = 365 * 86400
LIMITER = kalshi.RateLimiter(float(os.environ.get('POLY_RPS', '8')))
STATS = {'requests': 0, 'retries': 0}
_lock = threading.Lock()


def spec() -> dict:
    exp = registry.Experiment.load(EXPERIMENT)
    f, g = exp.fixed, exp.grid
    return {'dev': list(exp.dev), 'holdout': list(exp.holdout), 'per_month': int(f['markets_per_month']),
            'seed': int(f['seed']), 'quantiles': list(g['skill_quantile']), 'delays': list(g['delay_minutes']),
            'min_markets': list(g['min_markets']), 'min_trades': int(f['min_trades']),
            'min_events': int(f['min_events'])}


# ---------------------------------------------------------------- HTTP and cache

def get(url: str, params: dict, retries: int = 10):
    full = url + '?' + urllib.parse.urlencode(params)
    for attempt in range(retries):
        LIMITER.wait()
        with _lock:
            STATS['requests'] += 1
        try:
            with urllib.request.urlopen(urllib.request.Request(full, headers=UA), timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 400:
                return {'error': e.read()[:300].decode('utf-8', 'replace')}
            if e.code not in (403, 429, 500, 502, 503, 504) or attempt == retries - 1:
                raise RuntimeError(f'Polymarket {e.code} for {full}') from e
            if e.code == 429:
                LIMITER.pause(min(60.0, 2 ** attempt))
        except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError, OSError):
            if attempt == retries - 1:
                raise
        with _lock:
            STATS['retries'] += 1
        time.sleep(min(60.0, 0.5 * 2 ** attempt))
    raise RuntimeError('unreachable')


def _read(path: Path):
    if path.exists():
        with gzip.open(path, 'rt') as f:
            return json.load(f)
    return None


def _write(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    with gzip.open(tmp, 'wt') as f:
        json.dump(obj, f, separators=(',', ':'))
    tmp.replace(path)


# ---------------------------------------------------------------- draw

def _month(ts: str | None) -> str | None:
    return ts[:7] if ts else None


def candidates(refresh: bool = False) -> list[dict]:
    """Every closed market with volume >= $10k ending 2024-05..2027-12 (gamma keyset pages; offsets stop at 2,000)."""
    path = CACHE / 'candidates.json.gz'
    cached = None if refresh else _read(path)
    if cached is not None:
        return cached
    out, cursor = [], None
    while True:
        params = {'closed': 'true', 'limit': 500, 'volume_num_min': 10000, 'end_date_min': '2024-05-01T00:00:00Z',
                  'end_date_max': '2027-12-31T00:00:00Z'}
        page = get(GAMMA + '/keyset', params | ({'after_cursor': cursor} if cursor else {}))
        out += [{k: m.get(k) for k in ('id', 'conditionId', 'question', 'endDate', 'closedTime', 'volumeNum',
                                       'outcomes', 'outcomePrices', 'category')} for m in page['markets']]
        cursor = page.get('next_cursor')
        if not cursor or not page['markets']:
            break
        if len(out) % 20_000 < 100:
            print(f'candidates: {len(out)} so far (gamma id {out[-1]["id"]})', flush=True)
    _write(path, out)
    return out


def binary_winner(m: dict) -> int | None:
    """Index of the outcome that resolved to 1, if the market is a resolved two-outcome market."""
    try:
        prices = [float(p) for p in json.loads(m.get('outcomePrices') or '[]')]
    except (TypeError, ValueError):
        return None
    if sorted(prices) != [0.0, 1.0]:
        return None
    return prices.index(1.0)


def _ts(s: str | None) -> int | None:
    if not s:
        return None
    s = s.replace(' ', 'T').replace('Z', '+00:00')
    if s.endswith('+00'):
        s += ':00'
    return int(datetime.fromisoformat(s).timestamp())


def draw(cfg: dict) -> list[dict]:
    path = CACHE / f"draw_{cfg['seed']}_{cfg['per_month']}.json.gz"
    cached = _read(path)
    if cached is not None:
        return cached
    by_month: dict[str, list[dict]] = {}
    for m in candidates():
        w, mo = binary_winner(m), _month(m.get('closedTime'))
        if w is None or not m.get('conditionId') or not mo or not FIRST_MONTH <= mo <= LAST_MONTH:
            continue
        if (m.get('volumeNum') or 0) < 10000:
            continue
        by_month.setdefault(mo, []).append(m | {'winner': w, 'resolved_ts': _ts(m['closedTime']),
                                                 'end_ts': _ts(m.get('endDate'))})
    rng = np.random.default_rng(cfg['seed'])
    out = []
    for mo in sorted(by_month):
        ms = sorted(by_month[mo], key=lambda m: int(m['id']))
        k = min(cfg['per_month'], len(ms))
        out += [ms[i] | {'month': mo} for i in sorted(rng.choice(len(ms), size=k, replace=False))]
    _write(path, out)
    return out


# ---------------------------------------------------------------- tape

COLS = ['ts', 'wallet', 'side', 'outcome', 'price', 'size']


def market_trades(cid: str, taker_only: bool) -> list[list] | None:
    """Every fill ``/v2/trades`` serves for one market, as ``COLS`` rows newest first: a cursor walk of the
    ``condition`` shape, which ignores ``start``/``end`` and reaches back ``SERVED``. ``taker_only`` False adds each
    maker's row (checked on four markets on 2026-11-23: summed size exactly 1 x and 2 x gamma's ``volumeNum``). Prices
    are rounded to 1e-6 (v2 serves float32 noise, 0.1299999905; rows cached from v1 keep their raw floats, the same
    at tick resolution). None when the tape cannot be read: an error page, a cursor that expires twice, or an outcome
    the venue could not label."""
    rows, cursor, restarted = [], None, False
    while True:
        params = {'condition': cid, 'limit': TRADE_PAGE, 'taker_only': 'true' if taker_only else 'false'}
        page = get(TRADES, params | ({'cursor': cursor} if cursor else {}))
        if not isinstance(page, dict) or 'data' not in page:
            if cursor is None or restarted:
                return None
            rows, cursor, restarted = [], None, True    # an expired cursor: walk once more from the start
            continue
        for r in page['data']:
            if int(r['outcome_index']) == UNLABELED:
                return None
            rows.append([int(r['timestamp']), r['proxy_wallet'], 1 if r['side'] == 'BUY' else -1, int(r['outcome_index']),
                         round(float(r['price']), 6), float(r['size'])])
        cursor = (page.get('pagination') or {}).get('next_cursor')
        if not cursor:
            return rows


def _window(cid: str) -> list[pd.DataFrame] | None:
    """The market's wallet rows, maker and taker sides both; None if the tape could not be read."""
    rows = market_trades(cid, taker_only=False)
    if rows is None:
        return None
    return [pd.DataFrame(rows, columns=COLS)] if rows else []


def _tape_paths(cid: str) -> tuple[Path, Path]:
    d = CACHE / 'tapes'
    return d / f'{cid}.json', d / f'{cid}.parquet'


def tape(m: dict) -> dict:
    """Fetch one market's wallet rows once (parquet) and return its completeness summary."""
    meta, data = _tape_paths(m['conditionId'])
    if meta.exists():
        return json.loads(meta.read_text())
    parts = _window(m['conditionId'])
    df = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=COLS)
    size, want = float(df['size'].sum()), 2 * float(m['volumeNum'])
    out = {'conditionId': m['conditionId'], 'month': m['month'], 'volume': float(m['volumeNum']), 'rows': len(df),
           'size_ratio': size / want if want else None,
           'complete': parts is not None and want > 0 and abs(size - want) <= COMPLETE_TOL * want}
    data.parent.mkdir(parents=True, exist_ok=True)
    if len(df):
        df.astype({'ts': 'int64', 'side': 'int8', 'outcome': 'int8', 'wallet': 'category'}).to_parquet(data.with_suffix('.tmp'))
        data.with_suffix('.tmp').replace(data)
    meta.write_text(json.dumps(out))
    return out


def frame(cid: str) -> pd.DataFrame:
    return pd.read_parquet(_tape_paths(cid)[1]).astype({'wallet': str})


def feasibility(cfg: dict, workers: int = 8) -> dict:
    ms = draw(cfg)
    with ThreadPoolExecutor(workers) as ex:
        rows = list(ex.map(tape, ms))
    df = pd.DataFrame(rows)
    share_n = float(df['complete'].mean()) if len(df) else 0.0
    share_v = float(df.loc[df['complete'], 'volume'].sum() / df['volume'].sum()) if len(df) else 0.0
    by_month = {mo: {'drawn': int(len(x)), 'complete': int(x['complete'].sum())} for mo, x in df.groupby('month')}
    return {'at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'drawn': len(df),
            'complete': int(df['complete'].sum()), 'share_markets': share_n, 'share_volume': share_v,
            'rows': int(df['rows'].sum()), 'feasible': share_n >= 0.80 and share_v >= 0.50, 'by_month': by_month,
            'requests': STATS['requests']}


# ---------------------------------------------------------------- wallet records and signals

def records(rows: pd.DataFrame, info: pd.DataFrame) -> pd.DataFrame:
    """Per wallet and market: (sell cash - buy cash + payout of shares still held) / buy notional."""
    r = rows.merge(info[['cid', 'winner']], on='cid')
    notional = r['price'] * r['size']
    r['buy'] = np.where(r['side'] > 0, notional, 0.0)
    r['cash'] = -r['side'] * notional
    r['held_win'] = np.where(r['outcome'] == r['winner'], r['side'] * r['size'], 0.0)
    g = r.groupby(['wallet', 'cid'], sort=False)[['buy', 'cash', 'held_win']].sum().reset_index()
    g = g[g['buy'] > 0]
    g['ret'] = (g['cash'] + g['held_win']) / g['buy']
    return g.merge(info[['cid', 'resolved_ts']], on='cid')


def month_starts(lo: str, hi: str) -> list[int]:
    out, d = [], pd.Timestamp(lo[:7] + '-01', tz='UTC')
    while d <= pd.Timestamp(hi, tz='UTC'):
        out.append(int(d.timestamp()))
        d += pd.offsets.MonthBegin(1)
    return out


def smart_sets(rec: pd.DataFrame, starts: list[int], quantile: float, min_markets: int, top: bool = True) -> dict:
    """Wallets whose skill t-stat at each month start is in the top (or bottom) quantile of eligible wallets."""
    out = {}
    for s in starts:
        past = rec[rec['resolved_ts'] < s]
        g = past.groupby('wallet').agg(n=('ret', 'size'), mu=('ret', 'mean'), sd=('ret', 'std'), bought=('buy', 'sum'))
        g = g[(g['n'] >= min_markets) & (g['bought'] >= MIN_BOUGHT) & (g['sd'] > 0)]
        if g.empty:
            out[s] = set()
            continue
        t = g['mu'] / (g['sd'] / np.sqrt(g['n']))
        if top:
            out[s] = set(t[(t >= t.quantile(1 - quantile)) & (t >= SMART_T)].index)
        else:
            out[s] = set(t[(t <= t.quantile(quantile)) & (t <= -SMART_T)].index)
    return out


def signals(rows: pd.DataFrame, info: pd.DataFrame, sets: dict, window: tuple[str, str]) -> pd.DataFrame:
    """A listed wallet's first BUY of >= $100 of an outcome, >= 24h before the end date; one per market and wallet."""
    lo = int(pd.Timestamp(window[0], tz='UTC').timestamp())
    hi = int((pd.Timestamp(window[1], tz='UTC') + pd.Timedelta(days=1)).timestamp())
    starts = sorted(sets)
    listed = set().union(*sets.values()) if sets else set()
    b = rows[(rows['side'] > 0) & (rows['price'] * rows['size'] >= MIN_SIGNAL_NOTIONAL)
             & rows['wallet'].isin(listed) & (rows['ts'] >= lo) & (rows['ts'] < hi)]
    b = b.merge(info[['cid', 'end_ts', 'resolved_ts', 'winner']], on='cid')
    b = b[(b['end_ts'] - b['ts'] >= MIN_SIGNAL_LEAD) & (b['ts'] < b['resolved_ts'])]
    if b.empty:
        return b
    idx = np.searchsorted(np.array(starts), b['ts'].to_numpy(), side='right') - 1
    b = b[idx >= 0].copy()
    b['month_start'] = np.array(starts)[idx[idx >= 0]]
    b = b[[w in sets[s] for w, s in zip(b['wallet'], b['month_start'])]]
    return b.sort_values('ts').drop_duplicates(['wallet', 'cid'], keep='first')


def entries(sig: pd.DataFrame, rows: pd.DataFrame, delay_minutes: int) -> pd.DataFrame:
    """The first print of the same outcome at or after signal + delay, within 6 hours."""
    if sig.empty:
        return pd.DataFrame()
    out = []
    prints = {k: (g['ts'].to_numpy(), g['price'].to_numpy())
              for k, g in rows[rows['cid'].isin(set(sig['cid']))].sort_values('ts').groupby(['cid', 'outcome'], sort=False)}
    for s in sig.itertuples(index=False):
        ts, px = prints[(s.cid, s.outcome)]
        at = s.ts + 60 * delay_minutes
        i = int(np.searchsorted(ts, at, side='left'))
        if i >= len(ts) or ts[i] - at > MAX_ENTRY_WAIT or px[i] > MAX_PRICE:
            continue
        p = float(px[i]) + SLIPPAGE
        win = 1.0 if s.outcome == s.winner else 0.0
        out.append({'cid': s.cid, 'wallet': s.wallet, 'signal_ts': int(s.ts), 'entry_ts': int(ts[i]),
                    'entry': p, 'win': win, 'pnl': win - p - FEE_RATE * p * (1 - p),
                    'hold_years': max(3600, int(s.resolved_ts) - int(ts[i])) / YEAR,
                    'date': datetime.fromtimestamp(int(s.ts), timezone.utc).date().isoformat()})
    return pd.DataFrame(out)


def stats(tr: pd.DataFrame, cfg_row: dict) -> dict:
    out = dict(cfg_row) | {'trades': len(tr), 'events': int(tr['cid'].nunique()) if len(tr) else 0}
    if len(tr) < 2:
        return out
    x, w = tr['pnl'].to_numpy(), np.ones(len(tr))
    cap = float((tr['entry'] * tr['hold_years']).sum())
    out.update({'mean_pnl': float(x.mean()), 't_event': wcluster_t(x, w, tr['cid']), 't_date': wcluster_t(x, w, tr['date']),
                'win_rate': float(tr['win'].mean()), 'mean_entry': float(tr['entry'].mean()),
                'mean_hold_days': float(tr['hold_years'].mean() * 365), 'wallets': int(tr['wallet'].nunique()),
                'roc_ann': float(x.sum() / cap) if cap > 0 else None})
    return out


def complete_markets(cfg: dict) -> tuple[list[dict], pd.DataFrame]:
    ms = [m for m in draw(cfg) if tape(m)['complete'] and _tape_paths(m['conditionId'])[1].exists()]
    return ms, pd.DataFrame(ms).rename(columns={'conditionId': 'cid'})


def all_records(ms: list[dict], info: pd.DataFrame) -> pd.DataFrame:
    """Wallet records of every complete market, one tape in memory at a time."""
    path = CACHE / f'records_{len(ms)}.parquet'
    if path.exists():
        return pd.read_parquet(path)
    parts = [records(frame(m['conditionId']).assign(cid=m['conditionId']), info) for m in ms]
    rec = pd.concat(parts, ignore_index=True)
    rec.to_parquet(path)
    return rec


def loaded(cfg: dict, window: tuple[str, str]) -> dict:
    """What ``run_grid`` read for ``window``, for the trial fingerprint (#2099): the complete markets resolved by its
    last entry and every tape's trades up to that entry, the cut ``run_grid`` uses, so later data never moves it."""
    ms, _ = complete_markets(cfg)
    cut = int((pd.Timestamp(window[1], tz='UTC') + pd.Timedelta(days=2)).timestamp()) + MAX_ENTRY_WAIT + 3600
    tapes = {m['conditionId']: frame(m['conditionId']) for m in ms}
    return {'markets': [m for m in ms if m['resolved_ts'] < cut],
            'tapes': {cid: t[t['ts'] < cut].reset_index(drop=True) for cid, t in tapes.items()}}


def run_grid(cfg: dict, window: tuple[str, str], cells: list[dict]) -> list[dict]:
    """Every cell (skill_quantile, delay_minutes, min_markets, top) in one pass over the tapes."""
    ms, info = complete_markets(cfg)
    rec = all_records(ms, info)
    starts = month_starts(*window)
    sets = {(c['skill_quantile'], c['min_markets'], c['top']):
            smart_sets(rec, starts, c['skill_quantile'], c['min_markets'], c['top']) for c in cells}
    listed = set().union(*(w for v in sets.values() for w in v.values()))
    lo = int(pd.Timestamp(window[0], tz='UTC').timestamp())
    hi = int((pd.Timestamp(window[1], tz='UTC') + pd.Timedelta(days=2)).timestamp())
    trades = {i: [] for i in range(len(cells))}
    for m in ms:
        if m['resolved_ts'] < lo or (m.get('end_ts') or 0) - MIN_SIGNAL_LEAD < lo:
            continue
        rows = frame(m['conditionId']).assign(cid=m['conditionId'])
        rows = rows[(rows['ts'] >= lo) & (rows['ts'] < hi + MAX_ENTRY_WAIT + 3600)]
        if not rows['wallet'].isin(listed).any():
            continue
        for i, c in enumerate(cells):
            sig = signals(rows, info, sets[(c['skill_quantile'], c['min_markets'], c['top'])], window)
            tr = entries(sig, rows, c['delay_minutes'])
            if len(tr):
                trades[i].append(tr)
    out = []
    for i, c in enumerate(cells):
        tr = pd.concat(trades[i], ignore_index=True) if trades[i] else pd.DataFrame()
        sz = [len(v) for v in sets[(c['skill_quantile'], c['min_markets'], c['top'])].values()]
        out.append(stats(tr, {k: c[k] for k in ('skill_quantile', 'delay_minutes', 'min_markets')}
                         | {'top': c['top'], 'smart_wallets_mean': float(np.mean(sz)) if sz else 0.0}))
    return out


def grid_cells(cfg: dict) -> list[dict]:
    return [{'skill_quantile': q, 'delay_minutes': d, 'min_markets': mm, 'top': True}
            for q in cfg['quantiles'] for d in cfg['delays'] for mm in cfg['min_markets']]


def select(grid: list[dict], cfg: dict) -> dict | None:
    ok = [g for g in grid if g['trades'] >= cfg['min_trades'] and g['events'] >= cfg['min_events']
          and isinstance(g.get('t_event'), float) and math.isfinite(g['t_event'])]
    return max(ok, key=lambda g: g['t_event']) if ok else None


def append_trials(grid: list[dict], window: list[str], at: str, inputs: dict,
                  provenance: tuple[str | None, str]) -> None:
    """Every rule is a trial, stamped with the fingerprint of the loaded ``inputs`` (#2099)."""
    registry.append_trials([{'experiment': EXPERIMENT, 'at': at, 'kind': 'kalshi_study',
                             'config': {k: g[k] for k in ('skill_quantile', 'delay_minutes', 'min_markets')},
                             'start': window[0], 'end': window[1], 'trades': g['trades'], 'events': g['events'],
                             'mean_pnl': g.get('mean_pnl'), 't_stat': g.get('t_event'), 't_date': g.get('t_date'),
                             'roc_ann': g.get('roc_ann')} for g in grid],
                           registry.input_fingerprint(inputs), provenance, path=TRIALS)


def develop(res: dict, cfg: dict) -> dict:
    if not (res.get('feasibility') or {}).get('feasible'):
        raise SystemExit(f'{EXPERIMENT}: step 0 has not found the tape feasible; run --feasibility first')
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    provenance = registry.provenance_start()
    cells = grid_cells(cfg)
    diag = [c | {'top': False} for c in cells] + [c | {'delay_minutes': 0} for c in cells if c['delay_minutes'] == cfg['delays'][0]]
    out = run_grid(cfg, tuple(cfg['dev']), cells + diag)
    grid = out[:len(cells)]
    append_trials(grid, cfg['dev'], at, loaded(cfg, tuple(cfg['dev'])), provenance)
    sel = select(grid, cfg)
    res |= {'developed_at': at, 'dev_grid': grid, 'selected': sel,
            'diagnostics_dev': {'dumb_money': out[len(cells):2 * len(cells)], 'no_delay': out[2 * len(cells):]}}
    if sel is None:
        res['verdict'] = 'no edge'
        res['summary'] = {'verdict_reason': 'FAIL on dev: no rule reached the minimum trades and markets.'}
    return res


def holdout(res: dict, cfg: dict, force: bool) -> dict:
    if res.get('holdout') and not force:
        raise SystemExit(f"{EXPERIMENT}: the holdout was already read on {res['holdout']['at']}; --force re-runs it "
                         'and marks the result contaminated')
    sel = res.get('selected')
    if not sel:
        raise SystemExit(f'{EXPERIMENT}: no dev-selected rule')
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    provenance = registry.provenance_start()
    cell = {k: sel[k] for k in ('skill_quantile', 'delay_minutes', 'min_markets')} | {'top': True}
    h, dumb = run_grid(cfg, tuple(cfg['holdout']), [cell, cell | {'top': False}])
    append_trials([h], cfg['holdout'], at, loaded(cfg, tuple(cfg['holdout'])), provenance)
    cash, cash_err = cash_hurdle.cash_rate(cash_hurdle.tbill(), *cfg['holdout'])
    v, why = verdict(h, cash)
    if res.get('holdout'):
        res.setdefault('previous_holdouts', []).append(res['holdout'])
    res['holdout'] = {'at': at, 'selected': h, 'cash_rate': cash, 'cash_reason': cash_err,
                      'cash_bar': None if cash is None else cash + 0.02,
                      'diagnostics': {'dumb_money': [dumb]}}
    res['contaminated'] = bool(res.get('previous_holdouts'))
    res['verdict'] = 'no edge' if res['contaminated'] else v
    res['summary'] = {'verdict_reason': why}
    return res


# ---------------------------------------------------------------- report

HEAD = ['| skill quantile | delay | trades | markets | wallets | P&L per $1 contract | t (market) | t (date) | win | entry | ann. RoC |',
        '|---|---|---|---|---|---|---|---|---|---|---|']


def _row(g: dict) -> str:
    if g.get('mean_pnl') is None:
        return f"| {g['skill_quantile']} | {g['delay_minutes']}m | {g['trades']} | {g['events']} | | | | | | | |"
    return (f"| {g['skill_quantile']} | {g['delay_minutes']}m | {g['trades']} | {g['events']} | {g['wallets']} | "
            f"{100 * g['mean_pnl']:+.2f}c | {g['t_event']:.2f} | {g['t_date']:.2f} | {g['win_rate']:.3f} | "
            f"{g['mean_entry']:.3f} | {g['roc_ann'] if g['roc_ann'] is None else round(g['roc_ann'], 3)} |")


def write_markdown(res: dict, path: Path) -> None:
    lines = ['# Following Polymarket smart money', '',
             f"**{(res.get('summary') or {}).get('verdict_reason', 'Not scored yet.')}**", '']
    f = res.get('feasibility')
    if f:
        lines += ['## Step 0: feasibility', '',
                  f"{f['complete']} of {f['drawn']} drawn markets have a complete tape ({100 * f['share_markets']:.1f}%), "
                  f"holding {100 * f['share_volume']:.1f}% of drawn volume; {f['rows']:,} wallet rows. Bar: 80% and 50%. "
                  f"{'Feasible.' if f['feasible'] else 'NOT FEASIBLE: nothing scored.'}", '']
    if res.get('dev_grid'):
        lines += ['## Development window (every row is a trial)', '', *HEAD, *[_row(g) for g in res['dev_grid']], '']
        d = res.get('diagnostics_dev') or {}
        for k, title in (('dumb_money', "Bottom quantile ('dumb money' mirror), not trials"),
                         ('no_delay', 'No delay, not trials')):
            if d.get(k):
                lines += [f'### {title}', '', *HEAD, *[_row(g) for g in d[k]], '']
    if res.get('holdout'):
        h = res['holdout']
        lines += ['## Holdout (one look)', '', *HEAD, _row(h['selected']), '',
                  f"Mean 13-week T-bill {h['cash_rate']}, cash bar {h['cash_bar']}.", '']
    path.write_text('\n'.join(lines) + '\n')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog='python -m lab.research.studies.polymarket_smart_money')
    ap.add_argument('--feasibility', action='store_true')
    ap.add_argument('--holdout', action='store_true')
    ap.add_argument('--force', action='store_true')
    args = ap.parse_args(argv)
    if args.holdout:  # the one look needs its research-review first (#2184)
        registry.holdout_review(EXPERIMENT)
    cfg = spec()
    path = RESULTS / f'{STUDY}.json'
    res = json.loads(path.read_text()) if path.exists() else {'experiment': EXPERIMENT, 'study': STUDY, 'holdout': None}
    if args.feasibility:
        res['feasibility'] = feasibility(cfg)
        if not res['feasibility']['feasible']:
            res['verdict'] = 'not feasible'
            res['summary'] = {'verdict_reason': 'NOT FEASIBLE: the full wallet tape is not retrievable for enough of '
                                                'the drawn markets; nothing was scored.'}
    elif args.holdout:
        res = holdout(res, cfg, args.force)
    else:
        res = develop(res, cfg)
    path.write_text(json.dumps(res, indent=1, default=str) + '\n')
    write_markdown(res, RESULTS / f'{STUDY}.md')
    print(json.dumps(res.get('summary') or res.get('feasibility', {}) | {'by_month': None}, default=str))


if __name__ == '__main__':
    main()

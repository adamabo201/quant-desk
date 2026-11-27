"""Cash-and-carry on Binance coin-margined BTC/ETH quarterly futures, held to expiry (QUEUE row 14).

    python -m lab.research.studies.binance_basis_carry              # development window only (appends the trials)
    python -m lab.research.studies.binance_basis_carry --holdout    # the one forward look, on or after 2027-10-01

Experiment ``lab/experiments/binance-quarterly-basis-carry.toml`` (pre-registered; every rule, cost and bar is
fixed there). Row 12's study (``lab/research/studies/okx_basis_carry.py``) with only the data source changed: futures are
the daily klines of every COIN-M quarterly (``BTCUSD_YYMMDD``) from data.binance.vision's monthly archive, spot is
the archive's ``BTCUSDT``/``ETHUSDT`` 1d klines and the 08:00 UTC expiry spot its 1h klines. The position, rule,
costs and grid are row 12's: this module calls its ``simulate`` and ``book`` and checks at import that the shared
fixed values are equal.

Development mode reads no contract expiring after the development window and no month after its last, so it cannot
see the holdout. If a development cycle's contract fails the feasibility rule (marks on >= 90% of the entry window,
an expiry-day bar, an 08:00 spot mark), it writes a diagnostic result, appends no trial and stops.
"""
from __future__ import annotations

import argparse
import io
import json
import math
import time
import urllib.error
import zipfile
from datetime import date, timedelta

import numpy as np
import pandas as pd

from lab.research import metrics, registry
from lab.research.studies import okx_basis_carry as bc
from lab.research.studies import okx_basis_data as ob
from lab.research.studies import xvenue_common as xc
from lab.research.studies import xvenue_data as xd

EXPERIMENT = 'binance-quarterly-basis-carry'
STUDY = 'binance_basis_carry'
EXP = registry.Experiment.load(EXPERIMENT)
FIX = EXP.fixed
DEV, HOLD = EXP.dev, EXP.holdout
FAMILY = FIX['family']
BUFFER = FIX['entry_buffer_days']
MIN_COVER = FIX['min_mark_cover']
EXCESS_BAR = FIX['min_excess_over_cash']
LOOK_FROM = date.fromisoformat(FIX['holdout_look_from'])
OUT = xc.RESULTS / f'{STUDY}.json'
ARCHIVE = 'https://data.binance.vision/data'
SHARED = ('family', 'entry_buffer_days', 'capital_per_notional', 'cost_stress', 'taker_fee_bp', 'half_spread_bp',
          'min_excess_over_cash')
if any(FIX[k] != bc.FIX[k] for k in SHARED):   # simulate() reads row 12's values: they must be this toml's too
    raise RuntimeError(f'{EXPERIMENT}: [fixed] differs from okx-futures-basis-carry on {SHARED}')


# ---------------------------------------------------------------- pure rules

def cycles(start: str, end: str) -> list[tuple[date, date]]:
    """(previous expiry, expiry) for every quarterly cycle whose entry window and expiry lie inside [start, end]."""
    xs = ob.quarterly_expiries('2020-01-01', '2027-12-31')
    s, e = date.fromisoformat(start), date.fromisoformat(end)
    return [(a, b) for a, b in zip(xs, xs[1:]) if a >= s - timedelta(days=1) and b <= e]


def symbol(coin: str, expiry: date) -> str:
    return f'{coin}{FAMILY}_{expiry:%y%m%d}'


def months(start: date, end: date) -> list[str]:
    return [str(p) for p in pd.period_range(f'{start:%Y-%m}', f'{end:%Y-%m}', freq='M')]


def _ts(x) -> pd.Timestamp:
    x = int(x)
    return pd.Timestamp(x // 1000 if x > 10 ** 14 else x, unit='ms')   # spot archives switched to microseconds in 2025


def kline_rows(raw: bytes) -> pd.DataFrame:
    """(open_time, close) of one archive zip; header rows (newer files) and bars with no trade (a delivered
    contract's file runs on past its expiry with zero-volume bars) dropped."""
    z = zipfile.ZipFile(io.BytesIO(raw))
    df = pd.read_csv(io.BytesIO(z.read(z.namelist()[0])), header=None, usecols=[0, 4, 8])
    df = df[pd.to_numeric(df[0], errors='coerce').notna()]
    df = df[pd.to_numeric(df[8], errors='coerce') > 0]
    return pd.DataFrame({'t': [_ts(t) for t in df[0]], 'close': df[4].astype(float).values})


def marks(rows: pd.DataFrame, before: date | None = None) -> pd.Series:
    """00:00 UTC marks by day: the close of the 1d bar opened the day before (bars opened before ``before``)."""
    r = rows if before is None else rows[rows['t'] < pd.Timestamp(before)]
    s = pd.Series(r['close'].values, index=pd.DatetimeIndex(r['t']).normalize() + pd.Timedelta(days=1)).sort_index()
    return s[~s.index.duplicated(keep='last')]


# ---------------------------------------------------------------- data

def _zip(url: str) -> pd.DataFrame | None:
    try:
        return kline_rows(xd.get(url, raw=True))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def _series(key: str, urls: list[str]) -> pd.DataFrame:
    path = xd.CACHE / 'binance-basis' / f'{key}.parquet'
    if path.exists():
        return pd.read_parquet(path)
    parts = [d for d in (_zip(u) for u in urls) if d is not None]
    df = (pd.concat(parts, ignore_index=True) if parts else pd.DataFrame({'t': pd.Series(dtype='datetime64[ns]'),
                                                                          'close': pd.Series(dtype=float)}))
    df = df.drop_duplicates('t').sort_values('t').reset_index(drop=True)
    xd._save(path, df)
    return df


def contract(coin: str, expiry: date) -> pd.DataFrame:
    sym = symbol(coin, expiry)
    ms = [m for m in months(max(date.fromisoformat(FIX['first_month'] + '-01'), expiry - timedelta(days=200)), expiry)]
    return _series(f'{sym}-1d', [f'{ARCHIVE}/futures/cm/monthly/klines/{sym}/1d/{sym}-1d-{m}.zip' for m in ms])


def spot_daily(coin: str, start: date, end: date) -> pd.DataFrame:
    sym = f'{coin}USDT'
    return _series(f'{sym}-1d-{start:%Y-%m}-{end:%Y-%m}',
                   [f'{ARCHIVE}/spot/monthly/klines/{sym}/1d/{sym}-1d-{m}.zip' for m in months(start, end)])


def spot_at_8(coin: str, expiries: list[date]) -> dict:
    """expiry -> close of the 07:00 UTC 1h spot bar (the spot price at the 08:00 delivery)."""
    sym, out = f'{coin}USDT', {}
    for x in expiries:
        h = _series(f'{sym}-1h-{x:%Y-%m}', [f'{ARCHIVE}/spot/monthly/klines/{sym}/1h/{sym}-1h-{x:%Y-%m}.zip'])
        row = h[h['t'] == pd.Timestamp(x) + pd.Timedelta(hours=7)]
        if len(row):
            out[x] = float(row['close'].iloc[0])
    return out


def coverage(fut: dict, settle: dict, spot8: dict, coin: str, cyc: list[tuple[date, date]]) -> dict:
    """Per cycle: share of entry-window days with a 00:00 mark, an expiry-day bar, an 08:00 spot mark."""
    out = {}
    for prev, exp in cyc:
        inst = ob.inst_id(coin, FAMILY, exp)
        f = fut.get(inst, pd.Series(dtype=float))
        win = pd.date_range(prev + timedelta(days=1), exp - timedelta(days=BUFFER), freq='D')
        out[symbol(coin, exp)] = {'cover': round(float(f.reindex(win).notna().mean()), 3) if len(win) else 0.0,
                                  'settles': inst in settle, 'spot8': exp in spot8,
                                  'first_mark': str(f.index[0].date()) if len(f) else None}
    return out


def load(cyc: list[tuple[date, date]], coins: list[str]) -> dict:
    first, end = cyc[0][0] - timedelta(days=5), cyc[-1][1]
    data = {'coins': {}, 'cycles': cyc}
    for coin in coins:
        fut, settle = {}, {}
        for _, exp in cyc:
            rows = contract(coin, exp)
            inst = ob.inst_id(coin, FAMILY, exp)
            fut[inst] = marks(rows, before=exp)
            last = rows[pd.DatetimeIndex(rows['t']).normalize() == pd.Timestamp(exp)]
            if len(last):
                settle[inst] = float(last['close'].iloc[-1])
        sd = spot_daily(coin, first, end)
        spot = marks(sd)
        spot = spot[spot.index <= pd.Timestamp(end)]
        spot8 = spot_at_8(coin, [b for _, b in cyc])
        days = pd.date_range(cyc[0][0] + timedelta(days=1), end, freq='D')
        data['coins'][coin] = {'fut': fut, 'settle': settle, 'spot': spot, 'spot8': spot8,
                               'spot_cover': round(float(spot.reindex(days).notna().mean()), 4),
                               'coverage': coverage(fut, settle, spot8, coin, cyc)}
    return data


def data_ok(data: dict) -> tuple[bool, list[str]]:
    bad = []
    for coin, x in data['coins'].items():
        for sym, c in x['coverage'].items():
            if c['cover'] < MIN_COVER or not c['settles'] or not c['spot8']:
                bad.append(f"{sym}: cover {c['cover']}, expiry bar {c['settles']}, spot8 {c['spot8']}")
    return not bad, bad


# ---------------------------------------------------------------- run

def run(data: dict, cfg: dict, window: tuple[str, str], irx: pd.Series) -> dict:
    days = pd.date_range(window[0], window[1], freq='D')
    sl = {coin: bc.simulate(coin, x['fut'], x['settle'], x['spot'], x['spot8'], irx, cfg['entry_hurdle'],
                            data['cycles'], days)
          for coin, x in data['coins'].items() if coin in cfg['coins']}
    return {'ret': bc.book(list(sl.values())), 'sleeves': sl}


def _irx() -> pd.Series:
    from lab.data import loaders as data
    return data.bars('^IRX')['close']


def _bench(data: dict) -> pd.Series:
    btc = data['coins']['BTC']['spot']
    return btc / btc.shift(1) - 1


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--holdout', action='store_true')
    ap.add_argument('--force', action='store_true')
    args = ap.parse_args(argv)
    if args.holdout:  # the one look needs its research-review first (#2184)
        registry.holdout_review(EXPERIMENT)
    previous = xc.guard_one_look(OUT, EXPERIMENT, args.force)
    if args.holdout:
        return holdout(previous, args.force)
    t0 = time.time()
    provenance = registry.provenance_start()
    cyc = cycles(*DEV)
    try:
        data = load(cyc, list(EXP.universe))
    except Exception as e:  # noqa: BLE001 - a data failure is a recorded result, not a lost run
        OUT.write_text(json.dumps({'experiment': EXPERIMENT, 'run_at': xc.now(), 'verdict': 'blocked (data)',
                                   'dev_bar_passed': False, 'error': f'{type(e).__name__}: {str(e)[:400]}',
                                   'requests': dict(xd.STATS)}, indent=1) + '\n')
        print(f'{EXPERIMENT}: blocked (data), no trial appended: {type(e).__name__}: {str(e)[:300]}')
        return
    ok, bad = data_ok(data)
    cover = {c: {'contracts': x['coverage'], 'spot_cover': x['spot_cover']} for c, x in data['coins'].items()}
    if not ok:
        res = {'experiment': EXPERIMENT, 'run_at': xc.now(), 'verdict': 'not feasible', 'dev_bar_passed': False,
               'verdict_line': f'not feasible: {len(bad)} dev contract(s) fail the feasibility rule; no trial appended',
               'missing': bad, 'coverage': cover, 'requests': dict(xd.STATS)}
        OUT.write_text(json.dumps(xc.jsonable(res), indent=1, default=str) + '\n')
        print(f'{EXPERIMENT}: not feasible, no trial appended; {len(bad)} contract(s):')
        print('\n'.join('  ' + b for b in bad[:24]))
        return
    irx = _irx()
    bench = _bench(data)
    cash = xc.cash_rate(*DEV)
    commit = bc.code_commit()
    sims, dev_stats, rows = {}, {}, []
    for c in bc.configs():
        sims[bc.label(c)] = run(data, c, DEV, irx)
        s = bc.describe(sims[bc.label(c)]['ret'], DEV[0], DEV[1], bench, cash)
        tr = [t for sl in sims[bc.label(c)]['sleeves'].values() for t in sl['trades']]
        s['entries'] = sum(t['entered'] for t in tr)
        s['cycles'] = len(tr)
        s['gap_days'] = sum(sl['gaps'] for sl in sims[bc.label(c)]['sleeves'].values())
        dev_stats[bc.label(c)] = s
        rows.append({'config': c, 'days': s.get('days'), 'cagr': s.get('cagr'), 'sharpe': s.get('sharpe'),
                     'max_dd': s.get('max_dd'), 't_stat': s.get('t_stat'), 'sr_per_period': s.get('sr_per_period'),
                     'ann_return': s.get('ann_return'), 'excess_over_cash': s.get('excess_over_cash')})
    xc.append_trials(EXPERIMENT, rows, DEV[0], DEV[1], inputs={'data': data, 'irx': irx, 'cash': cash},
                     provenance=provenance)
    own = metrics.finite_srs(registry.trial_srs(EXPERIMENT, family=[]))  # the variance floor's input
    srs = registry.trial_srs(EXPERIMENT, family=FIX['deflation_family'])  # every trial counts in N (#2113)
    best = max(bc.configs(), key=lambda c: dev_stats[bc.label(c)].get('sharpe') or -99)
    d = dev_stats[bc.label(best)]
    dsr = metrics.dsr(sims[bc.label(best)]['ret'].loc[DEV[0]:DEV[1]], srs,
                      var_floor=float(np.var(own, ddof=1)) if len(own) >= 2 else None)
    bar_ok = dsr >= registry.DEFAULT_PROMOTION['min_dsr'] and (d.get('excess_over_cash') or -1) >= EXCESS_BAR
    reasons = [f"dev DSR {dsr:.2f} vs {registry.DEFAULT_PROMOTION['min_dsr']} ({len(srs)} trials incl. the carry family)",
               f"dev excess over T-bill {bc.pct(d.get('excess_over_cash'))} vs >= {EXCESS_BAR:.0%}"]
    line = (f'{bc.label(best)} clears the develop bar; the forward holdout is looked at once on or after {LOOK_FROM}'
            if bar_ok else f'FAIL at the develop bar: {bc.label(best)}; holdout not evaluated')
    years = {}
    r = sims[bc.label(best)]['ret'].loc[DEV[0]:DEV[1]]
    for y, g in r.groupby(r.index.year):
        years[int(y)] = round(float((1 + g).prod() - 1), 4)
    res = {'experiment': EXPERIMENT, 'run_at': xc.now(), 'verdict': 'developed' if bar_ok else 'no edge',
           'verdict_line': line + ' (' + '; '.join(reasons) + ')', 'reasons': reasons, 'contaminated': False,
           'summary': {'verdict_reason': line + ': ' + '; '.join(reasons),
                       'bar': 'registry DEFAULT_PROMOTION unchanged, plus excess over the 13-week T-bill >= 2%/yr'},
           'selected': best, 'dev_dsr': xc.r(dsr), 'dev_bar_passed': bar_ok,
           'trials': {'this_run': len(rows), 'own': len(own), 'deflation': len(srs)},
           'dev': {'selected': d, 'all': dev_stats, 'selected_by_year': years}, 'cash_rate_dev': cash,
           'trades_dev': {bc.label(c): {coin: sl['trades'] for coin, sl in sims[bc.label(c)]['sleeves'].items()}
                          for c in bc.configs()},
           'costs': {coin: {'round_trip': xc.r(bc.round_trip(coin), 6)} for coin in EXP.universe},
           'coverage': cover, 'code_commit': commit, 'holdout_look_from': str(LOOK_FROM),
           'runtime_seconds': round(time.time() - t0), 'requests': dict(xd.STATS)}
    OUT.write_text(json.dumps(xc.jsonable(res), indent=1, default=str) + '\n')
    print(f"{EXPERIMENT}: {res['verdict']} - {res['summary']['verdict_reason']}")
    for name, s in sorted(dev_stats.items(), key=lambda kv: -(kv[1].get('sharpe') or -99)):
        print(f"  {name}: {bc.pct(s.get('ann_return'))}/yr, excess {bc.pct(s.get('excess_over_cash'))}, "
              f"Sharpe {s.get('sharpe') or 0:.2f}, t {s.get('t_stat') or 0:.2f}, maxDD {bc.pct(s.get('max_dd'))}, "
              f"entries {s['entries']}/{s['cycles']}, gaps {s['gap_days']}")
    print(f'  T-bill over dev {bc.pct(cash)}; round trip BTC {bc.round_trip("BTC"):.2%}; selected by year {years}')


def holdout(previous: dict | None, force: bool = False, today: date | None = None) -> None:
    """The one forward look: the dev-selected trial through the 4 holdout cycles. Refused unless the dev bar
    passed; before ``holdout_look_from`` only with --force, recorded as an early look that fails the verdict."""
    if not previous or not previous.get('dev_bar_passed'):
        raise SystemExit(f'{EXPERIMENT}: no dev result that passed the develop bar; the holdout is not evaluated')
    early = (today or date.today()) < LOOK_FROM
    if early and not force:
        raise SystemExit(f'{EXPERIMENT}: the forward holdout is looked at on or after {LOOK_FROM}')
    best = previous['selected']
    cyc = cycles(*HOLD)
    data = load(cyc, sorted(set(best['coins']) | {'BTC'}))
    ok, bad = data_ok(data)
    irx = _irx()
    cash = xc.cash_rate(*HOLD)
    sim = run(data, best, HOLD, irx)
    h = bc.describe(sim['ret'], HOLD[0], HOLD[1], _bench(data), cash)
    v, reasons = xc.gate(previous['dev_dsr'], previous['trials']['deflation'], h)
    reasons.append(f"holdout excess over T-bill {bc.pct(h.get('excess_over_cash'))} vs >= {EXCESS_BAR:.0%}")
    if v == 'edge' and (h.get('excess_over_cash') or -1) < EXCESS_BAR:
        v = 'no edge'
    if early:
        v = 'no edge'
        reasons.append(f'early look before {LOOK_FROM} (forced): the verdict fails')
    if not ok:
        reasons.append(f'{len(bad)} holdout contract(s) not fully covered: ' + '; '.join(bad[:4]))
    res = {**previous, 'run_at': xc.now(), 'verdict': v, 'reasons': reasons, 'verdict_line': f'{v}: ' + '; '.join(reasons),
           'holdout': {'selected': {**h, 'config': bc.label(best)}, 'early_look': early},
           'previous_holdouts': xc.previous_holdouts(previous), 'contaminated': bool(previous.get('holdout')) or early,
           'cash_rate_holdout': cash, 'trades_holdout': {coin: sl['trades'] for coin, sl in sim['sleeves'].items()}}
    OUT.write_text(json.dumps(xc.jsonable(res), indent=1, default=str) + '\n')
    print(f'{EXPERIMENT}: {v} - ' + '; '.join(reasons))


if __name__ == '__main__':
    main()

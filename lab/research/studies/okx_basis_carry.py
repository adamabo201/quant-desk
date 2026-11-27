"""Cash-and-carry on OKX coin-margined BTC/ETH quarterly futures, held to expiry (QUEUE row 12).

    python -m lab.research.studies.okx_basis_carry              # development window only (appends the trials)
    python -m lab.research.studies.okx_basis_carry --holdout    # the one holdout look, after a research-review

Experiment ``lab/experiments/okx-futures-basis-carry.toml`` (pre-registered; every rule, cost and bar is fixed
there). Futures prices come from OKX's public historical-data downloads (``market-data-history`` module 2,
"futureschain-candlesticks": 1-minute bars of every dated contract of a family, one zip per month); OKX's
``history-candles`` refuses expired contracts (probe ``lab/research/studies/okx_basis_data.py``). Spot is OKX
``history-candles``. Only the 00:00 UTC bar of each contract and its last bar are kept from each file.

Development mode reads no file after the development window's last month and no spot bar after its last day, so
it cannot see the holdout. If a development cycle's contract cannot be found (unresolved names, missing months),
it writes a diagnostic result, appends no trial and stops.
"""
from __future__ import annotations

import argparse
import io
import itertools
import json
import math
import re
import subprocess
import time
import urllib.parse
import zipfile
from datetime import date, timedelta

import numpy as np
import pandas as pd

from lab.research import metrics, registry
from lab.research.studies import okx_basis_data as ob
from lab.research.studies import xvenue_common as xc
from lab.research.studies import xvenue_data as xd

EXPERIMENT = 'okx-futures-basis-carry'
STUDY = 'okx_basis_carry'
EXP = registry.Experiment.load(EXPERIMENT)
FIX = EXP.fixed
DEV, HOLD = EXP.dev, EXP.holdout
FAMILY = FIX['family']
BUFFER = FIX['entry_buffer_days']
MIN_COVER = FIX['min_mark_cover']
STRESS = FIX['cost_stress']
EXCESS_BAR = FIX['min_excess_over_cash']
OUT = xc.RESULTS / f'{STUDY}.json'
DAY_MS = 86_400_000
NAME_RE = re.compile(r'^\s*(BTC|ETH)[-_]?(USDT|USD)[-_]?(\d{8}|\d{6})\s*$', re.I)


# ---------------------------------------------------------------- pure rules

def resolve(name: str) -> tuple[str, str, date] | None:
    """(coin, family, expiry) of a dated contract name such as BTC-USD-211231, or None."""
    m = NAME_RE.match(str(name))
    if not m:
        return None
    d = m.group(3)
    try:
        exp = date(int(d[:4]), int(d[4:6]), int(d[6:])) if len(d) == 8 else date(2000 + int(d[:2]), int(d[2:4]), int(d[4:]))
    except ValueError:
        return None
    return m.group(1).upper(), m.group(2).upper(), exp


def fill(coin: str, market: str) -> float:
    """Stressed cost of one fill, as a fraction of notional."""
    return STRESS * (FIX['taker_fee_bp'][market] + FIX['half_spread_bp'][coin]) / 1e4


def round_trip(coin: str) -> float:
    return 2 * (fill(coin, 'spot') + fill(coin, 'future'))


def cycles(start: str, end: str) -> list[tuple[date, date]]:
    """(previous expiry, expiry) for every quarterly cycle whose entry window and expiry lie inside [start, end]."""
    xs = ob.quarterly_expiries('2021-01-01', '2027-12-31')
    s, e = date.fromisoformat(start), date.fromisoformat(end)
    return [(a, b) for a, b in zip(xs, xs[1:]) if a >= s - timedelta(days=1) and b <= e]


def tau_days(d: date, expiry: date) -> float:
    """Days from D 00:00 UTC to expiry 08:00 UTC."""
    return (expiry - d).days + 8 / 24


def cash_on(irx: pd.Series, d: date) -> float:
    """13-week T-bill yield (decimal) of the last close before D 00:00 UTC."""
    s = irx.loc[:pd.Timestamp(d) - pd.Timedelta(days=1)]
    return float(s.iloc[-1]) / 100 if len(s) else float('nan')


def simulate(coin: str, fut: dict, settle: dict, spot: pd.Series, spot8: dict, irx: pd.Series, hurdle: float,
             cyc: list[tuple[date, date]], days: pd.DatetimeIndex) -> dict:
    """One coin's sleeve: equity by day (1.0 at the start), trades and held-day gaps.

    ``fut``: inst -> Series of 00:00 UTC marks indexed by date; ``settle``: inst -> last 1-minute close;
    ``spot``: 00:00 UTC spot marks by date; ``spot8``: expiry -> spot close at 08:00 UTC."""
    eq = pd.Series(np.nan, index=days)
    e, trades, gaps = 1.0, [], 0
    rt, c_in, c_out = round_trip(coin), fill(coin, 'spot') + fill(coin, 'future'), fill(coin, 'spot') + fill(coin, 'future')
    for prev, exp in cyc:
        inst = ob.inst_id(coin, FAMILY, exp)
        f = fut.get(inst, pd.Series(dtype=float))
        entry = None
        d = prev + timedelta(days=1)
        while d <= exp - timedelta(days=BUFFER):
            d1 = d + timedelta(days=1)
            F, S = f.get(pd.Timestamp(d)), spot.get(pd.Timestamp(d))
            F1, S1 = f.get(pd.Timestamp(d1)), spot.get(pd.Timestamp(d1))
            if None not in (F, S, F1, S1) and all(map(math.isfinite, (F, S, F1, S1))):
                t = tau_days(d, exp)
                b = (F / S - 1) * 365 / t
                c = rt * 365 / t
                r = cash_on(irx, d)
                if math.isfinite(r) and b - c - r >= hurdle:
                    entry = {'decided': d, 'filled': d1, 'basis_ann': b, 'cost_ann': c, 'cash': r, 'F0': F1, 'S0': S1}
                    break
            d += timedelta(days=1)
        if entry is None:
            trades.append({'expiry': str(exp), 'entered': False})
            continue
        v0 = e * (1 - c_in)
        k = v0 * entry['F0'] / entry['S0']       # value = k * S_t / F_t
        last = v0
        for day in pd.date_range(entry['filled'], exp, freq='D'):
            if day.date() == exp:
                break
            F, S = f.get(day), spot.get(day)
            if day.date() == entry['filled']:
                last = v0
            elif F is not None and S is not None and math.isfinite(F) and math.isfinite(S):
                last = k * S / F
            else:
                gaps += 1
            if day in eq.index:
                eq[day] = last
        FT, ST = settle.get(inst), spot8.get(exp)
        if FT is None or ST is None:
            raise ValueError(f'{inst}: no settlement mark ({FT}) or 08:00 spot ({ST})')
        e = k * ST / FT * (1 - c_out)
        if pd.Timestamp(exp) in eq.index:
            eq[pd.Timestamp(exp)] = e
        trades.append({'expiry': str(exp), 'entered': True, 'decided': str(entry['decided']), 'filled': str(entry['filled']),
                       'days_held': (exp - entry['filled']).days, 'basis_ann': entry['basis_ann'], 'cost_ann': entry['cost_ann'],
                       'cash': entry['cash'], 'cycle_return': e / (v0 / (1 - c_in)) - 1})
    eq.iloc[0] = 1.0 if math.isnan(eq.iloc[0]) else eq.iloc[0]
    return {'equity': eq.ffill(), 'trades': trades, 'gaps': gaps}


def book(sleeves: list[dict]) -> pd.Series:
    """Daily return of an equal-capital book of independently compounding sleeves."""
    eq = sum(s['equity'] for s in sleeves) / len(sleeves)
    return eq.pct_change().fillna(0.0)


def configs() -> list[dict]:
    g = EXP.grid
    return [{'entry_hurdle': h, 'coins': list(c)} for h, c in itertools.product(g['entry_hurdle'], g['coins'])]


def label(c: dict) -> str:
    return f"{'+'.join(c['coins'])}/h{c['entry_hurdle']:.2f}"


# ---------------------------------------------------------------- data

def _times(col: pd.Series) -> pd.Series:
    """open_time as epoch ms (numbers in s or ms, or date strings)."""
    num = pd.to_numeric(col, errors='coerce')
    if num.notna().mean() > 0.99:
        return (num * (1000 if num.median() < 1e11 else 1)).astype('int64')
    return (pd.to_datetime(col, utc=True).astype('int64') // 1_000_000).astype('int64')


def _reduce_file(raw: bytes, coin: str) -> tuple[pd.DataFrame, dict]:
    """From one monthly zip: the 00:00-boundary bars and each contract's last bar of the quarterly contracts.
    Returns rows (inst, ts, close, last) and a name report."""
    z = zipfile.ZipFile(io.BytesIO(raw))
    quarterly = set(ob.quarterly_expiries('2021-01-01', '2027-12-31'))
    out, names, unresolved = [], set(), set()
    for n in z.namelist():
        df = pd.read_csv(io.BytesIO(z.read(n)), usecols=lambda c: c in ('instrument_name', 'close', 'open_time'))
        names |= set(df['instrument_name'].astype(str).unique())
        df['ts'] = _times(df['open_time'])
        for name, g in df.groupby('instrument_name'):
            res = resolve(name)
            if res is None:
                unresolved.add(str(name))
                continue
            c, fam, exp = res
            if c != coin or fam != FAMILY or exp not in quarterly:
                continue
            inst = ob.inst_id(c, fam, exp)
            g = g.sort_values('ts')
            marks = g[(g['ts'] % DAY_MS) == DAY_MS - 60_000]
            out.append(pd.DataFrame({'inst': inst, 'ts': marks['ts'].values + 60_000, 'close': marks['close'].values,
                                     'last': False}))
            out.append(pd.DataFrame({'inst': [inst], 'ts': [int(g['ts'].iloc[-1])], 'close': [float(g['close'].iloc[-1])],
                                     'last': [True]}))
    rows = pd.concat(out, ignore_index=True) if out else pd.DataFrame(columns=['inst', 'ts', 'close', 'last'])
    return rows, {'names': sorted(names)[:12], 'n_names': len(names), 'unresolved': sorted(unresolved)[:12]}


def futures(coin: str, last_month: str) -> tuple[dict, dict, dict]:
    """inst -> 00:00 marks, inst -> (last bar time, close), and a per-month report, from FIX['first_month']
    through ``last_month`` (YYYY-MM)."""
    months = pd.period_range(FIX['first_month'], last_month, freq='M')
    parts, report = [], {}
    for m in months:
        path = xd.CACHE / 'okx-basis' / f'{coin}-{FAMILY}-{m}.parquet'
        if path.exists():
            rows = pd.read_parquet(path)
            report[str(m)] = {'cached': True}
        else:
            urls = ob._month_files(f'{coin}-{FAMILY}', m.to_timestamp().date())
            frames, rep = [], {'files': len(urls), 'unresolved': [], 'names': []}
            for u in urls:
                r, info = _reduce_file(xd.get(u, raw=True), coin)
                frames.append(r)
                rep['unresolved'] += info['unresolved']
                rep['names'] += info['names']
            rows = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=['inst', 'ts', 'close', 'last'])
            rows['last'] = rows['last'].astype(bool)
            rows['close'] = rows['close'].astype(float)
            rows['ts'] = rows['ts'].astype('int64')
            xd._save(path, rows)
            report[str(m)] = rep
        parts.append(rows)
    allr = pd.concat(parts, ignore_index=True)
    fut, settle, last_ts = {}, {}, {}
    for inst, g in allr.groupby('inst'):
        mk = g[~g['last']]
        s = pd.Series(mk['close'].values, index=pd.to_datetime(mk['ts'], unit='ms').dt.normalize()).sort_index()
        fut[inst] = s[~s.index.duplicated(keep='last')]
        lb = g[g['last']].sort_values('ts').iloc[-1]
        settle[inst] = float(lb['close'])
        last_ts[inst] = str(pd.Timestamp(int(lb['ts']), unit='ms'))
    return fut, settle, {'months': report, 'last_bar': last_ts}


def spot_marks(coin: str, start: str, end: str) -> pd.Series:
    s = xd.daily_close('okx', coin, 'spot', start, end)
    s.index = pd.DatetimeIndex(s.index).normalize()
    return s


def spot_at_8(coin: str, expiries: list[date]) -> dict:
    out = {}
    for x in expiries:
        t = xd._ms(x) + 7 * 3_600_000
        d = xd.get('https://www.okx.com/api/v5/market/history-candles?' + urllib.parse.urlencode(
            {'instId': f'{coin}-USDT', 'bar': '1H', 'limit': 1, 'after': t + 1}))
        rows = [r for r in d.get('data') or [] if int(r[0]) == t]
        if rows:
            out[x] = float(rows[0][4])
    return out


def coverage(fut: dict, settle_ts: dict, spot8: dict, coin: str, cyc: list[tuple[date, date]]) -> dict:
    """Per cycle: share of entry-window days with a 00:00 mark, and whether the contract settles on its expiry."""
    out = {}
    for prev, exp in cyc:
        inst = ob.inst_id(coin, FAMILY, exp)
        f = fut.get(inst, pd.Series(dtype=float))
        win = pd.date_range(prev + timedelta(days=1), exp - timedelta(days=BUFFER), freq='D')
        lt = settle_ts.get(inst)
        out[inst] = {'cover': round(float(f.reindex(win).notna().mean()), 3) if len(win) else 0.0,
                     'last_bar': lt, 'settles': bool(lt) and pd.Timestamp(lt).date() == exp and pd.Timestamp(lt).hour < 8,
                     'spot8': exp in spot8}
    return out


def load(window: tuple[str, str], coins: list[str]) -> dict:
    end_day = date.fromisoformat(window[1])
    cyc = cycles(DEV[0], window[1])
    data = {'coins': {}, 'cycles': cyc}
    for coin in coins:
        fut, settle, rep = futures(coin, f'{end_day:%Y-%m}')
        spot = spot_marks(coin, '2021-09-20', str(end_day + timedelta(days=1)))
        spot8 = spot_at_8(coin, [b for _, b in cyc])
        data['coins'][coin] = {'fut': fut, 'settle': settle, 'spot': spot, 'spot8': spot8, 'report': rep,
                               'coverage': coverage(fut, rep['last_bar'], spot8, coin, cyc)}
    return data


def data_ok(data: dict, cyc: list[tuple[date, date]]) -> tuple[bool, list[str]]:
    bad = []
    for coin, x in data['coins'].items():
        for prev, exp in cyc:
            inst = ob.inst_id(coin, FAMILY, exp)
            c = x['coverage'].get(inst) or {}
            if c.get('cover', 0) < MIN_COVER or not c.get('settles') or not c.get('spot8'):
                bad.append(f"{inst}: cover {c.get('cover')}, settles {c.get('settles')} ({c.get('last_bar')}), spot8 {c.get('spot8')}")
    return not bad, bad


# ---------------------------------------------------------------- run

def code_commit() -> str | None:
    try:
        return subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True, cwd=str(registry.RESULTS.parents[1])).strip()
    except Exception:  # noqa: BLE001
        return None


def pct(x) -> str:
    return 'n/a' if x is None or not math.isfinite(x) else f'{x:+.1%}'


def describe(r: pd.Series, start: str, end: str, bench: pd.Series, cash: float | None) -> dict:
    r = r.loc[start:end]
    s = xc.stats(r, bench.loc[start:end])
    if cash is not None and s.get('ann_return') is not None:
        s['excess_over_cash'] = round(s['ann_return'] - cash, 6)
    return s


def run(data: dict, cfg: dict, window: tuple[str, str], irx: pd.Series) -> dict:
    cyc = [c for c in data['cycles'] if c[1] <= date.fromisoformat(window[1])]
    days = pd.date_range(DEV[0], window[1], freq='D')
    sl = {coin: simulate(coin, x['fut'], x['settle'], x['spot'], x['spot8'], irx, cfg['entry_hurdle'], cyc, days)
          for coin, x in data['coins'].items() if coin in cfg['coins']}
    return {'ret': book(list(sl.values())), 'sleeves': sl}


def _irx() -> pd.Series:
    from lab.data import loaders as data
    return data.bars('^IRX')['close']


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--holdout', action='store_true')
    ap.add_argument('--force', action='store_true')
    args = ap.parse_args(argv)
    if args.holdout:  # the one look needs its research-review first (#2184)
        registry.holdout_review(EXPERIMENT)
    previous = xc.guard_one_look(OUT, EXPERIMENT, args.force)
    if args.holdout:
        return holdout(previous)
    t0 = time.time()
    provenance = registry.provenance_start()
    try:
        data = load(DEV, list(EXP.universe))
    except Exception as e:  # noqa: BLE001 - a data failure is a recorded result, not a lost run
        OUT.write_text(json.dumps({'experiment': EXPERIMENT, 'run_at': xc.now(), 'verdict': 'blocked (data)',
                                   'dev_bar_passed': False, 'error': f'{type(e).__name__}: {str(e)[:400]}',
                                   'requests': dict(xd.STATS)}, indent=1) + '\n')
        print(f'{EXPERIMENT}: blocked (data), no trial appended: {type(e).__name__}: {str(e)[:300]}')
        return
    cyc = data['cycles']
    ok, bad = data_ok(data, cyc)
    reports = {c: x['report']['months'] for c, x in data['coins'].items()}
    if not ok:
        res = {'experiment': EXPERIMENT, 'run_at': xc.now(), 'verdict': 'blocked (data)', 'dev_bar_passed': False,
               'verdict_line': f'blocked: {len(bad)} dev contract(s) not covered; no trial appended',
               'missing': bad, 'file_reports': reports, 'requests': dict(xd.STATS),
               'coverage': {c: x['coverage'] for c, x in data['coins'].items()}}
        OUT.write_text(json.dumps(xc.jsonable(res), indent=1, default=str) + '\n')
        print(f'{EXPERIMENT}: blocked (data), no trial appended; {len(bad)} contract(s):')
        print('\n'.join('  ' + b for b in bad[:12]))
        for c, rep in reports.items():
            un = sorted({u for v in rep.values() for u in v.get('unresolved', [])})[:8]
            nm = sorted({u for v in rep.values() for u in v.get('names', [])})[:8]
            print(f'  {c} names seen: {nm}; unresolved: {un}')
        return
    irx = _irx()
    btc = data['coins']['BTC']['spot']
    bench = btc / btc.shift(1) - 1
    cash = xc.cash_rate(*DEV)
    commit = code_commit()
    sims, dev_stats, rows = {}, {}, []
    for c in configs():
        sims[label(c)] = run(data, c, DEV, irx)
        s = describe(sims[label(c)]['ret'], DEV[0], DEV[1], bench, cash)
        tr = [t for sl in sims[label(c)]['sleeves'].values() for t in sl['trades']]
        s['entries'] = sum(t['entered'] for t in tr)
        s['cycles'] = len(tr)
        s['gap_days'] = sum(sl['gaps'] for sl in sims[label(c)]['sleeves'].values())
        dev_stats[label(c)] = s
        rows.append({'config': c, 'days': s.get('days'), 'cagr': s.get('cagr'), 'sharpe': s.get('sharpe'),
                     'max_dd': s.get('max_dd'), 't_stat': s.get('t_stat'), 'sr_per_period': s.get('sr_per_period'),
                     'ann_return': s.get('ann_return'), 'excess_over_cash': s.get('excess_over_cash')})
    xc.append_trials(EXPERIMENT, rows, DEV[0], DEV[1], inputs={'data': data, 'irx': irx, 'cash': cash},
                     provenance=provenance)
    own = metrics.finite_srs(registry.trial_srs(EXPERIMENT, family=[]))  # the variance floor's input
    srs = registry.trial_srs(EXPERIMENT, family=FIX['deflation_family'])  # every trial counts in N (#2113)
    best = max(configs(), key=lambda c: dev_stats[label(c)].get('sharpe') or -99)
    d = dev_stats[label(best)]
    dsr = metrics.dsr(sims[label(best)]['ret'].loc[DEV[0]:DEV[1]], srs,
                      var_floor=float(np.var(own, ddof=1)) if len(own) >= 2 else None)
    bar_ok = dsr >= registry.DEFAULT_PROMOTION['min_dsr'] and (d.get('excess_over_cash') or -1) >= EXCESS_BAR
    reasons = [f"dev DSR {dsr:.2f} vs {registry.DEFAULT_PROMOTION['min_dsr']} ({len(srs)} trials incl. the carry family)",
               f"dev excess over T-bill {pct(d.get('excess_over_cash'))} vs >= {EXCESS_BAR:.0%}"]
    line = (f'{label(best)} clears the develop bar; the one holdout look waits for a research-review' if bar_ok
            else f'FAIL at the develop bar: {label(best)}; holdout not evaluated')
    res = {'experiment': EXPERIMENT, 'run_at': xc.now(), 'verdict': 'developed' if bar_ok else 'no edge',
           'verdict_line': line + ' (' + '; '.join(reasons) + ')', 'reasons': reasons, 'contaminated': False,
           'summary': {'verdict_reason': line + ': ' + '; '.join(reasons),
                       'bar': 'registry DEFAULT_PROMOTION unchanged, plus excess over the 13-week T-bill >= 2%/yr'},
           'selected': best, 'dev_dsr': xc.r(dsr), 'dev_bar_passed': bar_ok,
           'trials': {'this_run': len(rows), 'own': len(own), 'deflation': len(srs)},
           'dev': {'selected': d, 'all': dev_stats}, 'cash_rate_dev': cash,
           'trades_dev': {label(c): {coin: sl['trades'] for coin, sl in sims[label(c)]['sleeves'].items()} for c in configs()},
           'costs': {coin: {'round_trip': xc.r(round_trip(coin), 6)} for coin in EXP.universe},
           'coverage': {c: x['coverage'] for c, x in data['coins'].items()}, 'code_commit': commit,
           'runtime_seconds': round(time.time() - t0), 'requests': dict(xd.STATS)}
    OUT.write_text(json.dumps(xc.jsonable(res), indent=1, default=str) + '\n')
    print(f"{EXPERIMENT}: {res['verdict']} - {res['summary']['verdict_reason']}")
    for name, s in sorted(dev_stats.items(), key=lambda kv: -(kv[1].get('sharpe') or -99)):
        print(f"  {name}: {pct(s.get('ann_return'))}/yr, excess {pct(s.get('excess_over_cash'))}, Sharpe {s.get('sharpe') or 0:.2f}, "
              f"t {s.get('t_stat') or 0:.2f}, maxDD {pct(s.get('max_dd'))}, entries {s['entries']}/{s['cycles']}, gaps {s['gap_days']}")
    print(f'  T-bill over dev {pct(cash)}; round trip BTC {round_trip("BTC"):.2%}')


def holdout(previous: dict | None) -> None:
    """The one look: the dev-selected trial through the holdout. Refused unless the dev bar passed."""
    if not previous or not previous.get('dev_bar_passed'):
        raise SystemExit(f'{EXPERIMENT}: no dev result that passed the develop bar; the holdout is not evaluated')
    best = previous['selected']
    data = load(HOLD, best['coins'])
    ok, bad = data_ok(data, [c for c in data['cycles'] if c[0] >= date.fromisoformat(HOLD[0]) - timedelta(days=1)])
    irx = _irx()
    btc = data['coins']['BTC']['spot']
    bench = btc / btc.shift(1) - 1
    cash = xc.cash_rate(*HOLD)
    sim = run(data, best, HOLD, irx)
    h = describe(sim['ret'], HOLD[0], HOLD[1], bench, cash)
    v, reasons = xc.gate(previous['dev_dsr'], previous['trials']['deflation'], h)
    reasons.append(f"holdout excess over T-bill {pct(h.get('excess_over_cash'))} vs >= {EXCESS_BAR:.0%}")
    if v == 'edge' and (h.get('excess_over_cash') or -1) < EXCESS_BAR:
        v = 'no edge'
    if not ok:
        reasons.append(f'{len(bad)} holdout contract(s) not fully covered: ' + '; '.join(bad[:4]))
    res = {**previous, 'run_at': xc.now(), 'verdict': v, 'reasons': reasons, 'verdict_line': f'{v}: ' + '; '.join(reasons),
           'holdout': {'selected': {**h, 'config': label(best)}}, 'cash_rate_holdout': cash,
           'trades_holdout': {coin: sl['trades'] for coin, sl in sim['sleeves'].items()}}
    OUT.write_text(json.dumps(xc.jsonable(res), indent=1, default=str) + '\n')
    print(f'{EXPERIMENT}: {v} - ' + '; '.join(reasons))


if __name__ == '__main__':
    main()

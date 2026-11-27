"""Bitcoin intraday momentum: the last half-hour of the UTC day in the sign of the day so far (QUEUE row 27).

    python -m lab.research.studies.crypto_intraday_momentum              # development window only (appends the trials)
    python -m lab.research.studies.crypto_intraday_momentum --holdout    # the one forward look, on or after 2027-11-01

Experiment ``lab/experiments/crypto-intraday-momentum.toml`` (pre-registered; every rule, cost, stop and bar is fixed
there). Data: data.binance.vision spot BTCUSDT 30-minute klines (monthly files, daily files for a month the monthly
archive does not hold yet) and the USDT-M BTCUSDT funding prints. Per trade day D the position is sign(signal) x 1.0
from the 23:30 open to the 00:00 close; trial ``first`` signals on the 00:00-00:30 return, ``day`` on 00:00-23:30.

Development mode reads no bar after the development window's last trade, so it cannot see the holdout. Every trial
is appended before the stops are read: (1) costs first, (2) not a calendar effect, (3) the develop bar.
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
from lab.research.studies import xvenue_common as xc
from lab.research.studies import xvenue_data as xd

EXPERIMENT = 'crypto-intraday-momentum'
STUDY = 'crypto_intraday_momentum'
EXP = registry.Experiment.load(EXPERIMENT)
FIX = EXP.fixed
DEV, HOLD = EXP.dev, EXP.holdout
LOOK_FROM = date.fromisoformat(FIX['holdout_look_from'])
SIDE = (FIX['taker_fee_bp'] + FIX['slippage_bp']) / 1e4
ROUND_TRIP = 2 * SIDE
OUT = xc.RESULTS / f'{STUDY}.json'
ARCHIVE = 'https://data.binance.vision/data'
SYM = 'BTCUSDT'
HALF = pd.Timedelta(minutes=30)


# ---------------------------------------------------------------- pure rules

def _ts(x) -> pd.Timestamp:
    x = int(x)
    return pd.Timestamp(x // 1000 if x > 10 ** 14 else x, unit='ms')   # spot archives switched to microseconds in 2025


def kline_rows(raw: bytes) -> pd.DataFrame:
    """(t, open, close) of one archive zip, t the bar's open time; header rows dropped."""
    z = zipfile.ZipFile(io.BytesIO(raw))
    df = pd.read_csv(io.BytesIO(z.read(z.namelist()[0])), header=None, usecols=[0, 1, 4])
    df = df[pd.to_numeric(df[0], errors='coerce').notna()]
    return pd.DataFrame({'t': [_ts(t) for t in df[0]], 'open': df[1].astype(float).values,
                         'close': df[4].astype(float).values})


def day_table(bars: pd.DataFrame, start: str, end: str) -> pd.DataFrame:
    """Per trade day D in [start, end]: the two signals, the 23:30-00:00 trade return and BTC's 00:00-00:00 return.
    A needed bar missing leaves NaN (flat that day)."""
    b = bars.drop_duplicates('t').set_index('t').sort_index()
    days = pd.date_range(start, end, freq='D')

    def at(col: str, offset: pd.Timedelta) -> np.ndarray:
        return b[col].reindex(days + offset).to_numpy()

    o00, c00 = at('open', pd.Timedelta(0)), at('close', pd.Timedelta(0))
    c23 = at('close', pd.Timedelta(hours=23))
    o2330, c2330 = at('open', pd.Timedelta(hours=23, minutes=30)), at('close', pd.Timedelta(hours=23, minutes=30))
    prev = b['close'].reindex(days - HALF).to_numpy()   # the 23:30 bar of D-1 closes at D 00:00
    return pd.DataFrame({'first': c00 / o00 - 1, 'day': c23 / o00 - 1, 'trade': c2330 / o2330 - 1,
                         'bench': c2330 / prev - 1}, index=days)


def funding_charge(prints: pd.Series, days: pd.DatetimeIndex) -> pd.Series:
    """|the 00:00 print of D+1| per trade day D, else the base rate (no print, before the perp listed)."""
    p = prints.copy()
    p.index = pd.DatetimeIndex(p.index).floor('h')
    p = p[~p.index.duplicated(keep='last')]
    return p.abs().reindex(days + pd.Timedelta(days=1)).fillna(FIX['no_print_funding']).set_axis(days)


def simulate(tab: pd.DataFrame, fund: pd.Series, signal: str) -> pd.DataFrame:
    """Daily gross, cost and net of one trial; flat (0) on a zero signal or a missing bar."""
    pos = np.sign(tab[signal]).where(tab[signal].notna() & tab['trade'].notna(), 0.0).fillna(0.0)
    gross = (pos * tab['trade']).fillna(0.0)
    cost = (pos != 0) * (ROUND_TRIP + fund.reindex(tab.index).fillna(FIX['no_print_funding']))
    return pd.DataFrame({'pos': pos, 'gross': gross, 'cost': cost, 'net': gross - cost})


def costs_stop(sims: dict[str, pd.DataFrame]) -> tuple[bool, dict]:
    """Stop (1): every trial's mean gross per trade below cost_multiple_stop x its mean stressed cost per trade."""
    out = {}
    for k, s in sims.items():
        on = s['pos'] != 0
        g = float(s.loc[on, 'gross'].mean()) if on.any() else 0.0
        c = float(s.loc[on, 'cost'].mean()) if on.any() else ROUND_TRIP
        out[k] = {'trades': int(on.sum()), 'gross_per_trade': xc.r(g, 6), 'cost_per_trade': xc.r(c, 6),
                  'ok': g >= FIX['cost_multiple_stop'] * c}
    return not any(v['ok'] for v in out.values()), out


def calendar_stop(sim: pd.DataFrame, tab: pd.DataFrame) -> tuple[bool, dict]:
    """Stop (2): always-long gross over the window above calendar_share_stop x the rule's gross, or the rule's
    gross not positive."""
    rule = float(sim['gross'].sum())
    long = float(tab['trade'].reindex(sim.index).fillna(0.0).sum())
    stop = rule <= 0 or long > FIX['calendar_share_stop'] * rule
    return stop, {'rule_gross_total': xc.r(rule, 6), 'always_long_gross_total': xc.r(long, 6),
                  'rule_gross_per_year': xc.r(rule / len(sim) * 365, 6) if len(sim) else None,
                  'always_long_gross_per_year': xc.r(long / len(sim) * 365, 6) if len(sim) else None}


def describe(net: pd.Series, bench: pd.Series, cash: float | None) -> dict:
    s = xc.stats(net, bench)
    if cash is not None and s.get('ann_return') is not None:
        s['excess_over_cash'] = round(s['ann_return'] - cash, 6)
    return s


# ---------------------------------------------------------------- data

def _get(url: str) -> bytes | None:
    try:
        return xd.get(url, raw=True)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def bars(start: date, end: date) -> pd.DataFrame:
    """30-minute bars opened in [start, end + 1 day): monthly files, else that month's daily files."""
    path = xd.CACHE / 'intraday' / f'{SYM}-30m-{start}-{end}.parquet'
    if path.exists():
        return pd.read_parquet(path)
    parts = []
    for m in pd.period_range(f'{start:%Y-%m}', f'{end:%Y-%m}', freq='M'):
        raw = _get(f'{ARCHIVE}/spot/monthly/klines/{SYM}/30m/{SYM}-30m-{m}.zip')
        if raw is not None:
            parts.append(kline_rows(raw))
            continue
        for d in pd.date_range(max(m.start_time.date(), start), min(m.end_time.date(), end), freq='D'):
            raw = _get(f'{ARCHIVE}/spot/daily/klines/{SYM}/30m/{SYM}-30m-{d:%Y-%m-%d}.zip')
            if raw is not None:
                parts.append(kline_rows(raw))
    df = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame({'t': [], 'open': [], 'close': []})
    df = df[(df['t'] >= pd.Timestamp(start)) & (df['t'] < pd.Timestamp(end) + pd.Timedelta(days=1))]
    df = df.drop_duplicates('t').sort_values('t').reset_index(drop=True)
    xd._save(path, df)
    return df


def funding(start: date, end: date) -> pd.Series:
    """BTCUSDT USDT-M funding prints in [start, end + 1 day] (monthly files; none before the perp listed)."""
    rows = []
    for m in pd.period_range(f'{start:%Y-%m}', f'{end + timedelta(days=1):%Y-%m}', freq='M'):
        raw = _get(f'{ARCHIVE}/futures/um/monthly/fundingRate/{SYM}/{SYM}-fundingRate-{m}.zip')
        if raw is None:
            continue
        z = zipfile.ZipFile(io.BytesIO(raw))
        df = pd.read_csv(io.BytesIO(z.read(z.namelist()[0])), header=None)
        df = df[pd.to_numeric(df[0], errors='coerce').notna()]
        rows += [(_ts(t), float(r)) for t, r in zip(df[0], df[2])]
    s = pd.Series(dict(rows), dtype=float).sort_index()
    return s[(s.index >= pd.Timestamp(start)) & (s.index <= pd.Timestamp(end) + pd.Timedelta(days=1))]


def load(window: tuple[str, str]) -> dict:
    s, e = date.fromisoformat(window[0]), date.fromisoformat(window[1])
    b = bars(s - timedelta(days=1), e)
    tab = day_table(b, *window)
    prints = funding(s, e)
    days = tab.index
    has = pd.DatetimeIndex(prints.index).floor('h').isin(days + pd.Timedelta(days=1)) if len(prints) else []
    return {'tab': tab, 'fund': funding_charge(prints, days),
            'cover': {'days': len(days), 'trade_bars': int(tab['trade'].notna().sum()),
                      'first_bars': int(tab['first'].notna().sum()), 'day_bars': int(tab['day'].notna().sum()),
                      'funding_prints': int(np.sum(has))}}


# ---------------------------------------------------------------- run

def configs() -> list[dict]:
    return [{'signal': s} for s in EXP.grid['signal']]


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
    try:
        data = load(DEV)
    except Exception as e:  # noqa: BLE001 - a data failure is a recorded result, not a lost run
        OUT.write_text(json.dumps({'experiment': EXPERIMENT, 'run_at': xc.now(), 'verdict': 'blocked (data)',
                                   'dev_bar_passed': False, 'error': f'{type(e).__name__}: {str(e)[:400]}',
                                   'requests': dict(xd.STATS)}, indent=1) + '\n')
        print(f'{EXPERIMENT}: blocked (data), no trial appended: {type(e).__name__}: {str(e)[:300]}')
        return
    tab, fund = data['tab'], data['fund']
    if data['cover']['trade_bars'] < 0.9 * data['cover']['days']:
        OUT.write_text(json.dumps({'experiment': EXPERIMENT, 'run_at': xc.now(), 'verdict': 'blocked (data)',
                                   'dev_bar_passed': False, 'cover': data['cover']}, indent=1) + '\n')
        print(f'{EXPERIMENT}: blocked (data), no trial appended: cover {data["cover"]}')
        return
    cash = xc.cash_rate(*DEV)
    commit = bc.code_commit()
    sims, dev_stats, rows = {}, {}, []
    for c in configs():
        k = c['signal']
        sims[k] = simulate(tab, fund, k)
        s = describe(sims[k]['net'], tab['bench'], cash)
        s['trades'] = int((sims[k]['pos'] != 0).sum())
        s['gross_per_year'] = xc.r(float(sims[k]['gross'].mean()) * 365, 6)
        s['cost_per_year'] = xc.r(float(sims[k]['cost'].mean()) * 365, 6)
        dev_stats[k] = s
        rows.append({'config': c, 'days': s.get('days'), 'cagr': s.get('cagr'), 'sharpe': s.get('sharpe'),
                     'max_dd': s.get('max_dd'), 't_stat': s.get('t_stat'), 'sr_per_period': s.get('sr_per_period'),
                     'ann_return': s.get('ann_return'), 'excess_over_cash': s.get('excess_over_cash')})
    xc.append_trials(EXPERIMENT, rows, DEV[0], DEV[1], inputs={'data': data, 'cash': cash}, provenance=provenance)
    best = max(dev_stats, key=lambda k: dev_stats[k].get('sharpe') or -99)
    d = dev_stats[best]
    cost_stopped, cost_detail = costs_stop(sims)
    cal_stopped, cal_detail = calendar_stop(sims[best], tab)
    own = metrics.finite_srs(registry.trial_srs(EXPERIMENT, family=[]))  # the variance floor's input
    srs = registry.trial_srs(EXPERIMENT, family=FIX['deflation_family'])  # every trial counts in N (#2113)
    dsr = metrics.dsr(sims[best]['net'], srs, var_floor=float(np.var(own, ddof=1)) if len(own) >= 2 else None)
    reasons = [f"gross per trade {'below' if cost_stopped else 'clears'} {FIX['cost_multiple_stop']:.0f}x the stressed "
               f"cost (" + ', '.join(f"{k} {v['gross_per_trade'] * 1e4:+.1f} bp vs {v['cost_per_trade'] * 1e4:.1f} bp"
                                     for k, v in cost_detail.items()) + ')',
               f"always-long gross {bc.pct(cal_detail['always_long_gross_per_year'])}/yr vs the rule's "
               f"{bc.pct(cal_detail['rule_gross_per_year'])}/yr ({best})",
               f"dev DSR {dsr:.2f} vs {registry.DEFAULT_PROMOTION['min_dsr']} ({len(srs)} trials incl. crypto-trend, crypto-xsmom)",
               f"dev excess over T-bill {bc.pct(d.get('excess_over_cash'))} vs >= {FIX['min_excess_over_cash']:.0%}",
               f"dev Sharpe {d.get('sharpe') or 0:.2f} vs >= {FIX['min_sharpe']}"]
    bar_ok = (dsr >= registry.DEFAULT_PROMOTION['min_dsr'] and (d.get('excess_over_cash') or -1) >= FIX['min_excess_over_cash']
              and (d.get('sharpe') or -99) >= FIX['min_sharpe'])
    verdict = 'FAIL-costs' if cost_stopped else 'FAIL-calendar' if cal_stopped else 'developed' if bar_ok else 'no edge'
    line = {'FAIL-costs': 'FAIL-costs: untradable, stop (1); holdout not evaluated',
            'FAIL-calendar': f'FAIL-calendar: {best} is a time-of-day drift, stop (2); holdout not evaluated',
            'developed': f'{best} clears the develop bar; the forward holdout is looked at once on or after {LOOK_FROM}',
            'no edge': f'FAIL at the develop bar: {best}; holdout not evaluated'}[verdict]
    years = {int(y): round(float(g.sum()), 4) for y, g in sims[best]['net'].groupby(sims[best]['net'].index.year)}
    res = {'experiment': EXPERIMENT, 'run_at': xc.now(), 'verdict': verdict,
           'verdict_line': line + ' (' + '; '.join(reasons) + ')', 'reasons': reasons, 'contaminated': False,
           'summary': {'verdict_reason': line + ': ' + '; '.join(reasons),
                       'bar': 'costs and calendar stops, then dev DSR >= 0.90, excess over the 13-week T-bill '
                              '>= 3%/yr and Sharpe >= 1.0'},
           'selected': {'signal': best}, 'dev_dsr': xc.r(dsr), 'dev_bar_passed': verdict == 'developed',
           'trials': {'this_run': len(rows), 'own': len(own), 'deflation': len(srs)},
           'stops': {'costs': {'stopped': cost_stopped, **cost_detail}, 'calendar': {'stopped': cal_stopped, **cal_detail}},
           'dev': {'selected': d, 'all': dev_stats, 'selected_net_by_year': years}, 'cash_rate_dev': cash,
           'costs': {'round_trip': ROUND_TRIP, 'mean_funding_charge': xc.r(float(fund.mean()), 6)},
           'coverage': data['cover'], 'code_commit': commit, 'holdout_look_from': str(LOOK_FROM),
           'runtime_seconds': round(time.time() - t0), 'requests': dict(xd.STATS)}
    OUT.write_text(json.dumps(xc.jsonable(res), indent=1, default=str) + '\n')
    print(f"{EXPERIMENT}: {verdict} - {res['summary']['verdict_reason']}")
    for k, s in dev_stats.items():
        print(f"  {k}: {bc.pct(s.get('ann_return'))}/yr net, gross {bc.pct(s['gross_per_year'])}/yr, costs "
              f"{bc.pct(s['cost_per_year'])}/yr, Sharpe {s.get('sharpe') or 0:.2f}, t {s.get('t_stat') or 0:.2f}, "
              f"maxDD {bc.pct(s.get('max_dd'))}, trades {s['trades']}")
    print(f"  T-bill over dev {bc.pct(cash)}; coverage {data['cover']}; by year {years}")


def holdout(previous: dict | None, force: bool = False, today: date | None = None) -> None:
    """The one forward look at the dev-selected trial. Refused unless the dev bar passed; before
    ``holdout_look_from`` only with --force, recorded as an early look that fails the verdict."""
    if not previous or not previous.get('dev_bar_passed'):
        raise SystemExit(f'{EXPERIMENT}: no dev result that passed the develop bar; the holdout is not evaluated')
    early = (today or date.today()) < LOOK_FROM
    if early and not force:
        raise SystemExit(f'{EXPERIMENT}: the forward holdout is looked at on or after {LOOK_FROM}')
    k = previous['selected']['signal']
    data = load(HOLD)
    cash = xc.cash_rate(*HOLD)
    sim = simulate(data['tab'], data['fund'], k)
    h = describe(sim['net'], data['tab']['bench'], cash)
    v, reasons = xc.gate(previous['dev_dsr'], previous['trials']['deflation'], h)
    reasons += [f"holdout excess over T-bill {bc.pct(h.get('excess_over_cash'))} vs >= {FIX['min_excess_over_cash']:.0%}",
                f"holdout Sharpe {h.get('sharpe') or 0:.2f} vs >= {FIX['min_sharpe']}"]
    if v == 'edge' and ((h.get('excess_over_cash') or -1) < FIX['min_excess_over_cash']
                        or (h.get('sharpe') or -99) < FIX['min_sharpe']):
        v = 'no edge'
    if early:
        v = 'no edge'
        reasons.append(f'early look before {LOOK_FROM} (forced): the verdict fails')
    res = {**previous, 'run_at': xc.now(), 'verdict': v, 'reasons': reasons, 'verdict_line': f'{v}: ' + '; '.join(reasons),
           'holdout': {'selected': {**h, 'config': k}, 'early_look': early, 'coverage': data['cover']},
           'previous_holdouts': xc.previous_holdouts(previous), 'contaminated': bool(previous.get('holdout')) or early,
           'cash_rate_holdout': cash}
    OUT.write_text(json.dumps(xc.jsonable(res), indent=1, default=str) + '\n')
    print(f'{EXPERIMENT}: {v} - ' + '; '.join(reasons))


if __name__ == '__main__':
    main()

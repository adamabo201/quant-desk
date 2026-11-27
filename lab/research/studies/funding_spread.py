"""Cross-exchange funding spread: long the perp where funding is lowest, short it where it is highest.

    python -m lab.research.studies.funding_spread [--holdout] [--force]   # without --holdout: development only

Experiment ``lab/experiments/cross-venue-funding-spread.toml`` (pre-registered). Mainnet public data only.

* Per coin (BTC, ETH, SOL), each day at 00:00 UTC: trailing L-day mean funding per venue (prints in
  (D-L, D], public at the decision); the pair (lowest, highest) with the widest annualized spread.
* Enter when the spread exceeds the threshold; hold while the held pair's own trailing spread stays
  above half the threshold; switch when another pair beats it by more than the threshold.
* Both legs have notional N and post 50% margin (capital = N). The pair earns the funding prints in
  (D, D+1] of both legs and both perps' price moves (00:00 closes), so a cross-venue perp price gap
  counts. When the price moves 20% from the reference, margin is moved between venues (1 bp) and
  both legs are re-sized to equity. Stressed cost per fill = 2 x (taker + half-spread).
* Portfolio: equal capital per coin; a coin needs >= 2 venues with data.
* Trials: lookback x threshold x venue set = 8 (appended to ``results/trials.jsonl``); the highest
  dev Sharpe is looked at once on the holdout; the gate is the registry backtest bar.
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
import time
from collections import Counter

import numpy as np
import pandas as pd

from lab.research import metrics, registry
from lab.research.studies import xvenue_common as xc
from lab.research.studies import xvenue_data as xd

EXPERIMENT = 'cross-venue-funding-spread'
STUDY = 'funding_spread'
EXP = registry.Experiment.load(EXPERIMENT)
FIX = EXP.fixed
DEV, HOLD = EXP.dev, EXP.holdout
COINS = tuple(FIX['coins'])
CEX = tuple(FIX['venues_cex'])
MARGIN = FIX['margin_fraction_per_leg']
MOVE = FIX['rebalance_move']
TRANSFER = FIX['transfer_cost_bp'] / 1e4
HOLD_FRACTION = FIX['hold_fraction']
VENUE_SETS = {'cex3': CEX, 'cex3+hyperliquid': CEX + ('hyperliquid',)}


def configs() -> list[dict]:
    g = EXP.grid
    return [{'lookback_days': lb, 'threshold_apr': th, 'venue_set': vs}
            for lb, th, vs in itertools.product(g['lookback_days'], g['threshold_apr'], g['venue_set'])]


def label(c: dict) -> str:
    return f"L{c['lookback_days']}/th{c['threshold_apr']:.2f}/{c['venue_set']}"


# ---------------------------------------------------------------- simulation (pure)

def trailing(f: pd.DataFrame, lookback: int) -> pd.DataFrame:
    """Annualized trailing mean of daily funding over D-L..D-1 per venue (known at D 00:00)."""
    return f.shift(1).rolling(lookback, min_periods=lookback).mean() * 365


def best_pair(row: pd.Series) -> tuple[str, str, float] | None:
    x = row.dropna()
    if len(x) < 2:
        return None
    lo, hi = x.idxmin(), x.idxmax()
    return lo, hi, float(x[hi] - x[lo])


def simulate_coin(f: pd.DataFrame, px: pd.DataFrame, cfg: dict, costs: dict, start: dict,
                  margin: float = MARGIN, move: float = MOVE, transfer: float = TRANSFER,
                  hold_fraction: float = HOLD_FRACTION) -> pd.DataFrame:
    """f[D, venue] = funding paid by longs over (D, D+1]; px[D, venue] = perp price at D 00:00.
    start[venue] = first full day of data. Returns daily returns on capital and the held pair."""
    days = f.index
    th = cfg['threshold_apr']
    avail = pd.DataFrame({v: days >= start[v] for v in f.columns}, index=days)
    nxt = days + pd.Timedelta(days=1)
    p0, p1 = px.reindex(days), px.reindex(nxt).set_axis(days)
    ok = avail & p0.notna() & p1.notna()
    trail = trailing(f.where(avail), cfg['lookback_days']).where(ok)
    cap, pair, q, ref = 1.0, None, {}, None
    rows = []
    for i, d in enumerate(days):
        cost, rebal, switched = 0.0, 0, 0
        bp = best_pair(trail.iloc[i])
        cur = None
        if pair is not None:
            lo, hi = pair
            if not (ok.at[d, lo] and ok.at[d, hi]) or not (math.isfinite(trail.at[d, lo]) and math.isfinite(trail.at[d, hi])):
                cur = None
            else:
                cur = float(trail.at[d, hi] - trail.at[d, lo])
        target = pair
        if pair is None:
            if bp and bp[2] > th:
                target = (bp[0], bp[1])
        elif cur is None:
            target = None
        elif bp and (bp[0], bp[1]) != pair and bp[2] - cur > th:
            target = (bp[0], bp[1])
        elif cur < th * hold_fraction:
            target = None
        if target != pair:
            keep = set()
            if pair is not None and target is not None:  # a leg on the same venue and side is kept
                keep = {s for s, a, b in (('lo', pair[0], target[0]), ('hi', pair[1], target[1])) if a == b}
            if pair is not None:
                for side, v in (('lo', pair[0]), ('hi', pair[1])):
                    if side not in keep:
                        price = p0.at[d, v] if math.isfinite(p0.at[d, v]) else ref[side]
                        cost += q[side] * price * costs[v]
            if target is not None:
                n = (cap - cost) / (2 * margin)
                newq = {'lo': n / p0.at[d, target[0]], 'hi': n / p0.at[d, target[1]]}
                for side, v in (('lo', target[0]), ('hi', target[1])):
                    if side in keep:
                        cost += abs(newq[side] - q[side]) * p0.at[d, v] * costs[v]
                    else:
                        cost += newq[side] * p0.at[d, v] * costs[v]
                q, ref = newq, {'lo': p0.at[d, target[0]], 'hi': p0.at[d, target[1]]}
                switched = 1
            else:
                q, ref = {}, None
            pair = target
        elif pair is not None and abs(p0.at[d, pair[0]] / ref['lo'] - 1) >= move:
            n = cap / (2 * margin)
            moved = abs(q['lo'] * (p0.at[d, pair[0]] - ref['lo']))
            newq = {'lo': n / p0.at[d, pair[0]], 'hi': n / p0.at[d, pair[1]]}
            for side, v in (('lo', pair[0]), ('hi', pair[1])):
                cost += abs(newq[side] - q[side]) * p0.at[d, v] * costs[v]
            cost += transfer * moved
            q, ref, rebal = newq, {'lo': p0.at[d, pair[0]], 'hi': p0.at[d, pair[1]]}, 1
        fund = price = 0.0
        if pair is not None:
            lo, hi = pair
            price = q['lo'] * (p1.at[d, lo] - p0.at[d, lo]) - q['hi'] * (p1.at[d, hi] - p0.at[d, hi])
            flo, fhi = f.at[d, lo], f.at[d, hi]
            fund = -q['lo'] * p0.at[d, lo] * (flo if math.isfinite(flo) else 0.0) + q['hi'] * p0.at[d, hi] * (fhi if math.isfinite(fhi) else 0.0)
        ret = (fund + price - cost) / cap
        rows.append((d, ret, fund / cap, price / cap, cost / cap, rebal, switched, None if pair is None else f'{pair[0]}>{pair[1]}'))
        cap *= 1 + ret
    out = pd.DataFrame(rows, columns=['date', 'ret', 'funding', 'price', 'cost', 'rebalance', 'switch', 'pair']).set_index('date')
    return out


# ---------------------------------------------------------------- data

def load() -> dict:
    out = {}
    for c in COINS:
        f, px, start = {}, {}, {}
        for v in VENUE_SETS['cex3+hyperliquid']:
            daily = xd.daily_funding(xd.funding(v, c))
            f[v] = daily
            px[v] = xd.daily_close(v, c, 'perp')
            start[v] = daily.index.min() + pd.Timedelta(days=1)
        out[c] = {'f': pd.DataFrame(f), 'px': pd.DataFrame(px), 'start': start}
    return out


def run_config(data: dict, cfg: dict, days: pd.DatetimeIndex) -> dict:
    venues = list(VENUE_SETS[cfg['venue_set']])
    sleeves = {}
    for c in COINS:
        x = data[c]
        costs = {v: xc.fill_cost(v, 'perp', c) for v in venues}
        sleeves[c] = simulate_coin(x['f'][venues].reindex(days), x['px'][venues], cfg, costs, {v: x['start'][v] for v in venues})
    # the portfolio starts when every coin has >= 2 venues (the second-earliest venue start, latest over coins)
    start = max(sorted(data[c]['start'][v] for v in venues)[1] for c in COINS)
    ret = pd.concat({c: s['ret'] for c, s in sleeves.items()}, axis=1)
    port = ret.mean(axis=1)
    return {'returns': port[port.index >= start], 'sleeves': sleeves, 'start': start}


def describe(res: dict, lo: str, hi: str | None, bench: pd.Series) -> dict:
    r = res['returns'].loc[lo:hi]
    out = xc.stats(r, bench)
    comp = pd.concat({c: s.loc[lo:hi] for c, s in res['sleeves'].items()})
    n = max(len(r), 1)
    for k in ('funding', 'price', 'cost'):
        out[f'{k}_per_year'] = xc.r(float(comp[k].groupby(level=1).mean().sum() / n * 365), 5)
    out['time_in_market'] = xc.r(float(comp['pair'].notna().mean()), 3)
    out['switches_per_year'] = xc.r(float(comp['switch'].sum() / n * 365 / len(res['sleeves'])), 2)
    pairs = Counter(comp['pair'].dropna())
    tot = sum(pairs.values()) or 1
    out['pairs'] = {k: round(v / tot, 3) for k, v in pairs.most_common(6)}
    if len(r) > 20:
        out['worst_day'] = xc.r(float(r.min()), 5)
        out['worst_day_date'] = str(r.idxmin().date())
        out['drawdowns'] = xc.drawdown_episodes(r)
    return out


def spread_table(data: dict) -> dict:
    """Descriptive: mean |funding difference| APR between venue pairs per coin and year (no costs)."""
    out = {}
    for c, x in data.items():
        f = x['f'].loc['2022-01-01':HOLD[1]]
        for a, b in itertools.combinations(f.columns, 2):
            d = (f[b] - f[a]).dropna()
            if len(d):
                out[f'{c}:{b}-{a}'] = {str(y): {'mean_apr': xc.r(float(s.mean() * 365), 4), 'mean_abs_apr': xc.r(float(s.abs().mean() * 365), 4)}
                                       for y, s in d.groupby(d.index.year)}
    return out


def capacity(snap: dict, venue_set: str) -> dict:
    """1% of the smaller leg venue's open interest per coin, summed (legs vary; the smallest venue in the set binds)."""
    total, per = 0.0, {}
    for c in COINS:
        ois = [(snap.get(c, {}).get(v) or {}).get('oi_usd') for v in VENUE_SETS[venue_set]]
        ois = [o for o in ois if o]
        per[c] = round(0.01 * min(ois)) if ois else None
        total += per[c] or 0
    return {'per_coin_usd': per, 'capacity_usd': round(total)}


def pct(x, nd=1):
    return '—' if x is None else f'{x * 100:.{nd}f}%'


def write_markdown(res: dict) -> None:
    h = res['holdout']['selected']
    lines = [f'# Cross-exchange funding spread (long low-funding perp, short high-funding perp): {res["verdict"]}', '',
             f"**Verdict: {res['verdict']}** ({'PASS' if res['verdict'] == 'edge' else 'FAIL'} on the registry bar). "
             + '; '.join(res['reasons']) + '.', '',
             f"Experiment `{EXPERIMENT}`, run {res['run_at']}. Dev {DEV[0]}..{DEV[1]}, holdout {HOLD[0]}..{HOLD[1]}. "
             f"{res['trials']['this_run']} configurations, {res['trials']['total']} trials in total (DSR uses all). Selected on dev "
             f"Sharpe: **{res['rules']['selected']}**. Capital = notional (each leg posts 50%). Cash averaged "
             f"{pct(res['cash_rate_holdout'])} over the holdout.", '',
             '| window | ann. return | Sharpe | HAC t | max DD | funding/yr | price/yr | costs/yr | in market | switches/yr | pairs held |',
             '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|']
    for name, x in (('dev', res['dev']['selected']), ('holdout', h)):
        lines.append(f"| {name} | {pct(x.get('ann_return'))} | {x.get('sharpe', 0):.2f} | {x.get('t_stat', 0):.2f} | {pct(x.get('max_dd'))} | "
                     f"{pct(x.get('funding_per_year'))} | {pct(x.get('price_per_year'))} | {pct(x.get('cost_per_year'))} | "
                     f"{pct(x.get('time_in_market'), 0)} | {x.get('switches_per_year')} | {x.get('pairs')} |")
    lines += ['', '## Every configuration (dev; holdout as a diagnostic, NOT used for selection)', '',
              '| config | dev ann. return | dev Sharpe | holdout ann. return | holdout Sharpe | holdout t | holdout max DD |',
              '|---|---:|---:|---:|---:|---:|---:|']
    for k, x in res['dev']['all'].items():
        hh = res['holdout']['grid_diagnostic']['rules'][k]
        lines.append(f"| {k} | {pct(x.get('ann_return'))} | {x.get('sharpe') or 0:.2f} | {pct(hh.get('ann_return'))} | {hh.get('sharpe') or 0:.2f} | "
                     f"{hh.get('t_stat') or 0:.2f} | {pct(hh.get('max_dd'))} |")
    lines += ['', f"Capacity (selected venue set, one public snapshot): {res['capacity']}.", '',
              '## Caveats', ''] + [f'- {c}' for c in res['caveats']]
    (xc.RESULTS / f'{STUDY}.md').write_text('\n'.join(lines) + '\n')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--holdout', action='store_true', help='the one holdout look of the dev-selected rule (needs HOLDOUT_REVIEW)')
    ap.add_argument('--force', action='store_true', help='re-run after a holdout look (recorded as contaminated)')
    args = ap.parse_args(argv)
    if args.holdout:  # the one look needs its research-review first (#2184)
        registry.holdout_review(EXPERIMENT)
    out_json = xc.RESULTS / f'{STUDY}.json'
    previous = xc.guard_one_look(out_json, EXPERIMENT, args.force)
    xc.check_taker_table()
    t0 = time.time()
    provenance = registry.provenance_start()
    data = load()
    days = pd.date_range('2021-12-01', HOLD[1], freq='D')
    btc = xd.daily_close('binance', 'BTC', 'spot')
    bench = (btc.shift(-1) / btc - 1).reindex(days)
    cfgs = configs()
    runs = {label(c): run_config(data, c, days) for c in cfgs}
    dev_stats, rows = {}, []
    for c in cfgs:
        s = xc.stats(runs[label(c)]['returns'].loc[DEV[0]:DEV[1]])
        dev_stats[label(c)] = s
        rows.append({'config': c, 'days': s.get('days'), 'cagr': s.get('cagr'), 'sharpe': s.get('sharpe'),
                     'max_dd': s.get('max_dd'), 't_stat': s.get('t_stat'), 'sr_per_period': s.get('sr_per_period')})
    xc.append_trials(EXPERIMENT, rows, DEV[0], DEV[1], inputs={'data': data, 'btc': btc}, provenance=provenance)
    srs = xc.trial_srs(EXPERIMENT)
    best = max(cfgs, key=lambda c: dev_stats[label(c)].get('sharpe', -99))
    dev_dsr = metrics.dsr(runs[label(best)]['returns'].loc[DEV[0]:DEV[1]].dropna(), srs)
    if not args.holdout:  # #2184: a run without --holdout develops only; the look is its own reviewed run
        print(f'{EXPERIMENT}: dev selected {label(best)} (dev DSR {dev_dsr:.2f}); holdout not looked at (--holdout with HOLDOUT_REVIEW)')
        return
    hold_sel = describe(runs[label(best)], HOLD[0], HOLD[1], bench)   # the one holdout look
    v, reasons = xc.gate(dev_dsr, len(srs), hold_sel)
    snap = xd.snapshot(COINS)
    caveats = [
        'Daily 00:00 UTC closes cannot see intraday wicks: each leg is posted at 2x, so a ~50% move within a day before margin '
        'is moved between venues would liquidate the losing leg (the other leg would then be naked).',
        'Moving margin between venues takes minutes to an hour (withdrawal, chain, deposit); it is charged 1 bp and assumed to '
        'complete before the next close.',
        'Decisions use published prints only (trailing mean). The funding interval differs by venue (Hyperliquid hourly, the '
        'CEXs 8h or 4h); daily sums put them on one clock.',
        'Hyperliquid margin is USDC, the CEX legs USDT: the USDC/USDT rate is treated as 1.',
        'Venue default/withdrawal-freeze risk is the dominant unmodelled risk of any two-venue book (FTX, Nov 2022).',
        f"Capacity uses one public snapshot at {snap.get('at')}.",
    ]
    res = {
        'experiment': EXPERIMENT, 'run_at': xc.now(), 'verdict': v, 'reasons': reasons,
        'contaminated': bool(previous and previous.get('holdout')), 'previous_holdouts': xc.previous_holdouts(previous),
        'summary': {'verdict_reason': f"{label(best)} (dev-selected of {len(cfgs)}): " + '; '.join(reasons),
                    'bar': 'registry DEFAULT_PROMOTION (dev DSR >= 0.90, holdout Sharpe >= 0.4, t >= 1, alpha t >= 1, max DD >= -35%, >= 250 days)'},
        'selected': best, 'rules': {'selected': label(best)}, 'trials': {'this_run': len(cfgs), 'total': len(srs)},
        'dev_dsr': xc.r(dev_dsr),
        'dev': {'selected': describe(runs[label(best)], DEV[0], DEV[1], bench),
                'all': {k: {kk: s.get(kk) for kk in ('ann_return', 'sharpe', 't_stat', 'max_dd', 'days')} for k, s in dev_stats.items()}},
        'holdout': {'selected': {**hold_sel, 'config': label(best),
                                 'summary_line': f"holdout {label(best)}: {pct(hold_sel.get('ann_return'))}/yr net, Sharpe "
                                                 f"{hold_sel.get('sharpe', 0):.2f}, t {hold_sel.get('t_stat', 0):.2f}, max DD {pct(hold_sel.get('max_dd'))}"},
                    'per_coin': {c: xc.stats(runs[label(best)]['sleeves'][c]['ret'].loc[HOLD[0]:HOLD[1]]) for c in COINS},
                    'grid_diagnostic': {'note': 'every trial on the holdout, NOT used for selection',
                                        'rules': {label(c): {kk: xc.stats(runs[label(c)]['returns'].loc[HOLD[0]:HOLD[1]]).get(kk)
                                                             for kk in ('ann_return', 'sharpe', 't_stat', 'max_dd')} for c in cfgs}}},
        'spread_table': spread_table(data), 'capacity': capacity(snap, best['venue_set']),
        'cash_rate_dev': xc.cash_rate(*DEV), 'cash_rate_holdout': xc.cash_rate(*HOLD),
        'costs': {'fill_cost_stressed': {f'{v_}:{c}': xc.r(xc.fill_cost(v_, 'perp', c), 6) for v_ in VENUE_SETS['cex3+hyperliquid'] for c in COINS},
                  'fees_as_of': xc.FEES_AS_OF},
        'snapshot': snap, 'caveats': caveats, 'runtime_seconds': round(time.time() - t0),
    }
    out_json.write_text(json.dumps(xc.jsonable(res), indent=1) + '\n')
    write_markdown(xc.jsonable(res))
    print(f'{EXPERIMENT}: {v} — {res["summary"]["verdict_reason"]}')


if __name__ == '__main__':
    main()

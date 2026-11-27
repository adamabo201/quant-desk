"""Perp funding carry: long spot / short perp (or the reverse) per venue, net of stressed costs.

    python -m lab.research.studies.funding_carry [--holdout] [--force]   # without --holdout: development only

Experiment ``lab/experiments/perp-funding-carry.toml`` (pre-registered; every design choice below is
fixed there). Mainnet public data only (``lab.research.studies.xvenue_data``).

* Venues: Binance, OKX, Bybit (spot and USDT perp on the same venue) and Hyperliquid (perp, with the
  spot leg on Binance: capital split across two venues, margin moved by transfer).
* Decision at 00:00 UTC of day D from the trailing mean of daily funding over days D-L..D-1 (each
  day's prints are in (D-1, D], all public by the decision). The position earns the prints in
  (D, D+1] and the day's price moves of both legs, from the 00:00 closes of D and D+1.
* Capital = 1.5 x notional (perp margin 50%, no cross-margin credit for the spot leg; the reverse
  carry posts 50% for the borrowed coin). Stressed cost per fill = 2 x (taker fee + half-spread).
  Reverse carry pays a stressed borrow rate. When the price moves 20% from the last reference, both
  legs are re-sized to the sleeve's equity and the perp P&L is moved as margin (1 bp transfer).
* Portfolio per venue: equal capital per coin; a venue's window starts on its first full day with
  funding for all three coins.
* Trials: 4 venues x (always + 8 filter rules) = 36, all appended to ``results/trials.jsonl``. The
  highest dev Sharpe is looked at once on the holdout; the gate is the registry's backtest bar
  (``xvenue_common.gate``). Other trials' holdouts are reported as diagnostics only.
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
import time

import numpy as np
import pandas as pd

from lab.research import registry
from lab.research.studies import xvenue_common as xc
from lab.research.studies import xvenue_data as xd

EXPERIMENT = 'perp-funding-carry'
STUDY = 'funding_carry'
EXP = registry.Experiment.load(EXPERIMENT)
FIX = EXP.fixed
DEV, HOLD = EXP.dev, EXP.holdout
VENUES = tuple(FIX['venues'])
COINS = tuple(FIX['coins'])
K = FIX['capital_per_notional']
MOVE = FIX['rebalance_move']
TRANSFER = FIX['transfer_cost_bp'] / 1e4
BORROW = FIX['borrow_apr_stressed']
SPOT_VENUE = {'binance': 'binance', 'okx': 'okx', 'bybit': 'bybit', 'hyperliquid': 'binance'}


def rules() -> list[dict]:
    g = EXP.grid
    out = [{'rule': 'always'}]
    for lb, e, rev in itertools.product(g['lookback_days'], g['enter_apr'], g['reverse']):
        out.append({'rule': 'filter', 'lookback_days': lb, 'enter_apr': e, 'reverse': rev})
    return out


def configs() -> list[dict]:
    return [{'venue': v, **r} for v in EXP.grid['venue'] for r in rules()]


def label(cfg: dict) -> str:
    if cfg['rule'] == 'always':
        return f"{cfg['venue']}:always"
    return f"{cfg['venue']}:L{cfg['lookback_days']}/in{cfg['enter_apr']:.2f}/{'rev' if cfg['reverse'] else 'long-only'}"


# ---------------------------------------------------------------- simulation (pure)

def signal(f: pd.Series, lookback: int) -> pd.Series:
    """Trailing mean daily funding over D-L..D-1, annualized (known at D 00:00). A day without prints
    (a gap in the venue's public history) is skipped; at least half the window must be present."""
    return f.shift(1).rolling(lookback, min_periods=max(1, (lookback + 1) // 2)).mean() * 365


def decide(pos: int, apr: float, rule: dict, borrow: float) -> int:
    """+1 = long spot / short perp, -1 = short (borrowed) spot / long perp, 0 = flat."""
    if rule['rule'] == 'always':
        return 1
    if apr is None or not math.isfinite(apr):
        return 0
    e, rev = rule['enter_apr'], rule['reverse']
    if pos == 1:
        if apr >= 0:
            return 1
        return -1 if rev and apr < -(borrow + e) else 0
    if pos == -1:
        if apr <= -borrow:
            return -1
        return 1 if apr > e else 0
    if apr > e:
        return 1
    return -1 if rev and apr < -(borrow + e) else 0


def simulate_sleeve(f: pd.Series, spot: pd.Series, perp: pd.Series, rule: dict, cost_spot: float, cost_perp: float,
                    borrow: float, start: pd.Timestamp, k: float = K, move: float = MOVE, transfer: float = TRANSFER) -> pd.DataFrame:
    """Daily returns of one coin's carry sleeve on capital. f[D] = funding per unit perp notional
    paid over (D, D+1] (positive: longs pay); spot/perp[D] = price at D 00:00. ``cost_spot`` and
    ``cost_perp`` are a fraction of notional per fill: one number, or one per day of ``f`` (the fill on
    day D pays day D's cost; perp-funding-carry-hl1 measures its half-spread daily). A number gives the
    same result as before the per-day form existed."""
    days = f.index
    sig = signal(f, rule['lookback_days']) if rule['rule'] == 'filter' else pd.Series(np.nan, index=days)
    nxt = days + pd.Timedelta(days=1)
    s0, s1 = spot.reindex(days).to_numpy(), spot.reindex(nxt).to_numpy()
    p0, p1 = perp.reindex(days).to_numpy(), perp.reindex(nxt).to_numpy()
    fv, sv = f.to_numpy(), sig.to_numpy()
    fill = np.broadcast_to(np.asarray(cost_spot, dtype=float) + np.asarray(cost_perp, dtype=float), (len(days),))
    cap, pos, q, ref = 1.0, 0, 0.0, None
    out = np.zeros((len(days), 7))
    for i, d in enumerate(days):
        ok = d >= start and all(math.isfinite(x) for x in (s0[i], s1[i], p0[i], p1[i]))
        if not ok:
            if pos != 0 and math.isfinite(s0[i]) and d >= start:  # data gap inside the window: close out
                cost = q * s0[i] * fill[i]
                out[i] = [-cost / cap, 0, 0, 0, cost / cap, 0, 1]
                cap -= cost
                pos, q, ref = 0, 0.0, None
            continue
        cost, rebal = 0.0, 0
        target = decide(pos, sv[i], rule, borrow)
        if target != pos:
            if pos != 0:
                cost += q * s0[i] * fill[i]
                pos, q, ref = 0, 0.0, None
            if target != 0:
                notional = (cap - cost) / k
                q = notional / s0[i]
                cost += notional * fill[i]
                pos, ref = target, s0[i]
        elif pos != 0 and abs(s0[i] / ref - 1) >= move:
            q_new = cap / k / s0[i]
            cost += abs(q_new - q) * s0[i] * fill[i] + transfer * abs(q * (s0[i] - ref))
            q, ref, rebal = q_new, s0[i], 1
        basis = fund = bor = 0.0
        if pos != 0:
            basis = pos * (q * (s1[i] - s0[i]) - q * (p1[i] - p0[i]))
            fund = pos * q * p0[i] * (fv[i] if math.isfinite(fv[i]) else 0.0)
            bor = borrow / 365 * q * s0[i] if pos == -1 else 0.0
        ret = (basis + fund - bor - cost) / cap
        out[i] = [ret, pos, fund / cap, basis / cap, cost / cap, bor / cap, rebal]
        cap *= 1 + ret
    return pd.DataFrame(out, index=days, columns=['ret', 'pos', 'funding', 'basis', 'cost', 'borrow', 'rebalance'])


# ---------------------------------------------------------------- data

def load() -> dict:
    """Per venue and coin: daily funding, spot and perp 00:00 closes; the venue's window start."""
    out = {}
    for v in VENUES:
        per = {}
        for c in COINS:
            prints = xd.funding(v, c)
            f = xd.daily_funding(prints)
            per[c] = {'f': f, 'spot': xd.daily_close(SPOT_VENUE[v], c, 'spot'), 'perp': xd.daily_close(v, c, 'perp'),
                      'first_full_day': f.index.min() + pd.Timedelta(days=1), 'prints': len(prints)}
        start = max(x['first_full_day'] for x in per.values())
        out[v] = {'coins': per, 'start': start}
    return out


def run_config(data: dict, cfg: dict, days: pd.DatetimeIndex) -> dict:
    v = data[cfg['venue']]
    sleeves = {}
    for c in COINS:
        x = v['coins'][c]
        f = x['f'].reindex(days)
        sleeves[c] = simulate_sleeve(f, x['spot'], x['perp'], cfg, xc.fill_cost(SPOT_VENUE[cfg['venue']], 'spot', c),
                                     xc.fill_cost(cfg['venue'], 'perp', c), BORROW[c], v['start'])
    port = pd.concat({c: s['ret'] for c, s in sleeves.items()}, axis=1).mean(axis=1)  # all coins share the venue start
    return {'returns': port[port.index >= v['start']], 'sleeves': sleeves}


def describe(res: dict, lo: str, hi: str | None, bench: pd.Series) -> dict:
    r = res['returns'].loc[lo:hi]
    out = xc.stats(r, bench)
    comp = pd.concat({c: s.loc[lo:hi] for c, s in res['sleeves'].items()})
    n_days = max(len(r), 1)
    for k_ in ('funding', 'basis', 'cost', 'borrow'):
        out[f'{k_}_per_year'] = xc.r(float(comp[k_].groupby(level=1).mean().sum() / n_days * 365), 5)
    out['time_in_market'] = xc.r(float((comp['pos'] != 0).mean()), 3)
    out['time_reverse'] = xc.r(float((comp['pos'] < 0).mean()), 3)
    out['rebalances'] = int(comp['rebalance'].sum())
    if len(r) > 20:
        out['worst_day'] = xc.r(float(r.min()), 5)
        out['worst_day_date'] = str(r.idxmin().date())
        out['drawdowns'] = xc.drawdown_episodes(r)
    return out


def funding_table(data: dict) -> dict:
    """Mean funding APR and share of negative-funding days per venue, coin and year (descriptive)."""
    out = {}
    for v, x in data.items():
        for c, y in x['coins'].items():
            f = y['f'].loc[str(x['start'].date()):HOLD[1]]
            g = f.groupby(f.index.year)
            out[f'{v}:{c}'] = {str(yr): {'apr': xc.r(float(s.mean() * 365), 4), 'neg_days': xc.r(float((s < 0).mean()), 3)}
                               for yr, s in g}
    return out


def capacity(snap: dict, venue: str) -> dict:
    oi = sum((snap.get(c, {}).get(venue) or {}).get('oi_usd', 0) or 0 for c in COINS)
    vol = sum((snap.get(c, {}).get(venue) or {}).get('perp_vol_usd', 0) or 0 for c in COINS)
    spot_v = SPOT_VENUE[venue]
    spot_vol = sum((snap.get(c, {}).get(spot_v) or {}).get('spot_vol_usd', 0) or 0 for c in COINS)
    return {'perp_oi_usd': round(oi), 'perp_vol_24h_usd': round(vol), 'spot_vol_24h_usd': round(spot_vol),
            'capacity_usd': round(min(0.01 * oi, 0.02 * vol)) if oi and vol else None}


# ---------------------------------------------------------------- report

def pct(x, nd=1):
    return '—' if x is None else f'{x * 100:.{nd}f}%'


def write_markdown(res: dict) -> None:
    sel, h = res['selected'], res['holdout']['selected']
    lines = [f'# Perp funding carry (spot long / perp short, or reverse): {res["verdict"]}', '',
             f"**Verdict: {res['verdict']}** ({'PASS' if res['verdict'] == 'edge' else 'FAIL'} on the registry bar). "
             + '; '.join(res['reasons']) + '.', '',
             f"Experiment `{EXPERIMENT}`, run {res['run_at']}. Dev {DEV[0]}..{DEV[1]}, holdout {HOLD[0]}..{HOLD[1]}. "
             f"{res['trials']['this_run']} configurations this run, {res['trials']['total']} trials in total for this experiment "
             f"(DSR uses all). Selected on dev Sharpe: **{label(sel)}**. Stressed cost per fill = 2 × (taker + half-spread); "
             f"capital = {K} × notional; borrow {BORROW}. Cash (13-week T-bill) averaged {pct(res['cash_rate_holdout'])} over the holdout.", '',
             '## Selected configuration', '',
             '| window | ann. return | excess over cash | Sharpe | HAC t | max DD | funding/yr | basis/yr | costs/yr | borrow/yr | in market |',
             '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for name, x, cash in (('dev', res['dev']['selected'], res['cash_rate_dev']), ('holdout', h, res['cash_rate_holdout'])):
        ex = None if cash is None or x.get('ann_return') is None else x['ann_return'] - cash
        lines.append(f"| {name} | {pct(x.get('ann_return'))} | {pct(ex)} | {x.get('sharpe', 0):.2f} | {x.get('t_stat', 0):.2f} | "
                     f"{pct(x.get('max_dd'))} | {pct(x.get('funding_per_year'))} | {pct(x.get('basis_per_year'))} | "
                     f"{pct(x.get('cost_per_year'))} | {pct(x.get('borrow_per_year'))} | {pct(x.get('time_in_market'), 0)} |")
    lines += ['', f"Deepest holdout drawdowns: {h.get('drawdowns')}; worst day {pct(h.get('worst_day'), 2)} on {h.get('worst_day_date')}.", '',
              '## Every venue (diagnostic: holdout of each venue\'s dev-best rule and of always-on; NOT used for selection)', '',
              '| venue | dev-best rule | dev Sharpe | holdout ann. return | holdout Sharpe | holdout t | holdout max DD | always-on holdout return | always-on Sharpe | capacity (USD) |',
              '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for v, x in res['per_venue'].items():
        cap = x['capacity'].get('capacity_usd')
        lines.append(f"| {v} | {x['dev_best']} | {x['dev_sharpe']:.2f} | {pct(x['holdout'].get('ann_return'))} | "
                     f"{x['holdout'].get('sharpe', 0):.2f} | {x['holdout'].get('t_stat', 0):.2f} | {pct(x['holdout'].get('max_dd'))} | "
                     f"{pct(x['always_holdout'].get('ann_return'))} | {x['always_holdout'].get('sharpe', 0):.2f} | "
                     f"{'—' if cap is None else f'{cap:,.0f}'} |")
    lines += ['', '## Funding by venue and year (mean APR, share of negative days)', '',
              '| venue:coin | ' + ' | '.join(str(y) for y in range(2022, 2027)) + ' |', '|---|' + '---:|' * 5]
    for key, yrs in res['funding_table'].items():
        lines.append(f'| {key} | ' + ' | '.join(
            f"{pct(yrs[str(y)]['apr'])} ({pct(yrs[str(y)]['neg_days'], 0)})" if str(y) in yrs else '—' for y in range(2022, 2027)) + ' |')
    lines += ['', '## Caveats', ''] + [f'- {c}' for c in res['caveats']]
    (xc.RESULTS / f'{STUDY}.md').write_text('\n'.join(lines) + '\n')


# ---------------------------------------------------------------- main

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
    days = pd.date_range(min(x['start'] for x in data.values()) - pd.Timedelta(days=30), HOLD[1], freq='D')
    btc = xd.daily_close('binance', 'BTC', 'spot')
    bench = (btc.shift(-1) / btc - 1).reindex(days)

    cfgs = configs()
    runs = {label(c): run_config(data, c, days) for c in cfgs}
    trial_rows, dev_stats = [], {}
    for c in cfgs:
        s = xc.stats(runs[label(c)]['returns'].loc[DEV[0]:DEV[1]])
        dev_stats[label(c)] = s
        trial_rows.append({'config': c, 'days': s.get('days'), 'cagr': s.get('cagr'), 'sharpe': s.get('sharpe'),
                           'max_dd': s.get('max_dd'), 't_stat': s.get('t_stat'), 'sr_per_period': s.get('sr_per_period')})
    xc.append_trials(EXPERIMENT, trial_rows, DEV[0], DEV[1], inputs={'data': data, 'btc': btc},
                     provenance=provenance)
    srs = xc.trial_srs(EXPERIMENT)
    best = max(cfgs, key=lambda c: dev_stats[label(c)].get('sharpe', -99))
    dev_r = runs[label(best)]['returns'].loc[DEV[0]:DEV[1]]
    from lab.research import metrics
    dev_dsr = metrics.dsr(dev_r.dropna(), srs)

    if not args.holdout:  # #2184: a run without --holdout develops only; the look is its own reviewed run
        print(f'{EXPERIMENT}: dev selected {label(best)} (dev DSR {dev_dsr:.2f}); holdout not looked at (--holdout with HOLDOUT_REVIEW)')
        return
    # the one holdout look
    hold_sel = describe(runs[label(best)], HOLD[0], HOLD[1], bench)
    v, reasons = xc.gate(dev_dsr, len(srs), hold_sel)
    snap = xd.snapshot(COINS)
    per_venue = {}
    for ven in VENUES:
        vc = [c for c in cfgs if c['venue'] == ven]
        vb = max(vc, key=lambda c: dev_stats[label(c)].get('sharpe', -99))
        per_venue[ven] = {'dev_best': label(vb), 'dev_sharpe': dev_stats[label(vb)].get('sharpe', 0),
                          'dev': describe(runs[label(vb)], DEV[0], DEV[1], bench),
                          'holdout': describe(runs[label(vb)], HOLD[0], HOLD[1], bench),
                          'always_holdout': describe(runs[f'{ven}:always'], HOLD[0], HOLD[1], bench),
                          'window_start': str(data[ven]['start'].date()), 'capacity': capacity(snap, ven)}
    per_coin = {c: xc.stats(runs[label(best)]['sleeves'][c]['ret'].loc[HOLD[0]:HOLD[1]]) for c in COINS}
    moves = {c: xc.r(float((data['binance']['coins'][c]['perp'].pct_change().abs()).loc[DEV[0]:HOLD[1]].max()), 3) for c in COINS}
    caveats = [
        'Daily 00:00 UTC closes cannot see intraday wicks: the perp leg is posted at 2x, so an adverse move above ~50% within a day '
        f'before re-margining would liquidate it. Largest daily perp move in the window: {moves}.',
        'Funding is the realized print; the position is decided on prints already published (trailing mean), never on the '
        'rate that will be paid. Funding is paid on the perp notional at the D 00:00 price (approximation).',
        'Spot and perp sit in separate margin pools (no unified/portfolio margin), which is stressed: unified accounts on '
        'OKX, Bybit and Binance let the spot leg collateralize the perp and would lower capital per notional from 1.5 toward ~1.1.',
        'Hyperliquid pays hourly funding in USDC and its spot leg is on Binance: moving margin crosses chains '
        '(Arbitrum USDC <-> USDT), charged at 1 bp per transfer plus the stressed fills.',
        'Coin borrow for the reverse carry is charged at a flat stressed rate; real margin borrow rates spike when funding is '
        'deeply negative (everyone wants to short spot), so reverse-carry results are optimistic in those episodes.',
        'The USDT stablecoin is treated as $1 (the carry is USDT-margined); a USDT depeg is an unmodelled tail risk.',
        f"Capacity uses one public snapshot at {snap.get('at')} (1% of open interest, capped at 2% of 24h perp volume), not history.",
        'OKX funding history before 2022-01-16 is not public (monthly CDN files start there), so OKX starts two weeks later.',
    ]
    res = {
        'experiment': EXPERIMENT, 'run_at': xc.now(), 'verdict': v, 'reasons': reasons,
        'contaminated': bool(previous and previous.get('holdout')), 'previous_holdouts': xc.previous_holdouts(previous),
        'summary': {'verdict_reason': f"{label(best)} (dev-selected of {len(cfgs)}): " + '; '.join(reasons),
                    'bar': 'registry DEFAULT_PROMOTION (dev DSR >= 0.90, holdout Sharpe >= 0.4, t >= 1, alpha t >= 1, max DD >= -35%, >= 250 days)'},
        'selected': best, 'rules': {'selected': label(best)},
        'trials': {'this_run': len(cfgs), 'total': len(srs)}, 'dev_dsr': xc.r(dev_dsr),
        'dev': {'selected': describe(runs[label(best)], DEV[0], DEV[1], bench),
                'all': {k_: {kk: s.get(kk) for kk in ('ann_return', 'sharpe', 't_stat', 'max_dd', 'days')} for k_, s in dev_stats.items()}},
        'holdout': {'selected': {**hold_sel, 'config': label(best),
                                 'summary_line': f"holdout {label(best)}: {pct(hold_sel.get('ann_return'))}/yr net, Sharpe "
                                                 f"{hold_sel.get('sharpe', 0):.2f}, t {hold_sel.get('t_stat', 0):.2f}, max DD {pct(hold_sel.get('max_dd'))}"},
                    'per_coin': per_coin,
                    'grid_diagnostic': {'note': 'every trial on the holdout, NOT used for selection',
                                        'rules': {label(c): {kk: xc.stats(runs[label(c)]['returns'].loc[HOLD[0]:HOLD[1]]).get(kk)
                                                             for kk in ('ann_return', 'sharpe', 't_stat', 'max_dd')} for c in cfgs}}},
        'per_venue': per_venue, 'funding_table': funding_table(data),
        'cash_rate_dev': xc.cash_rate(*DEV), 'cash_rate_holdout': xc.cash_rate(*HOLD),
        'costs': {'fill_cost_stressed': {f'{v_}:{m}:{c}': xc.r(xc.fill_cost(v_, m, c), 6) for v_ in VENUES for m in ('spot', 'perp') for c in COINS
                                         if (v_, m) in xc.TAKER_BP}, 'fees_as_of': xc.FEES_AS_OF, 'borrow_apr': BORROW,
                  'capital_per_notional': K},
        'snapshot': snap, 'caveats': caveats, 'runtime_seconds': round(time.time() - t0),
        'data': {v_: {'window_start': str(data[v_]['start'].date()), 'prints': {c: data[v_]['coins'][c]['prints'] for c in COINS}} for v_ in VENUES},
    }
    out_json.write_text(json.dumps(xc.jsonable(res), indent=1) + '\n')
    write_markdown(xc.jsonable(res))
    print(f'{EXPERIMENT}: {v} — {res["summary"]["verdict_reason"]}')


if __name__ == '__main__':
    main()

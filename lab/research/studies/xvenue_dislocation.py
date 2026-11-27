"""Cross-exchange price dislocations on 1-minute bars, net of four stressed taker fills.

    python -m lab.research.studies.xvenue_dislocation [--holdout] [--force]   # without --holdout: development only

Experiment ``lab/experiments/cross-venue-dislocation.toml`` (pre-registered). Mainnet public 1-minute bars.

* Markets: spot BTC/ETH/SOL on Binance, OKX, Bybit (USDT) and Coinbase (USD, converted with Coinbase
  USDT-USD); USDT perps on Binance, OKX, Bybit. Every venue pair within a market and coin.
* A minute counts only when both venues printed a trade in it (volume > 0); otherwise the close is stale.
* Gap g_t = ln(Pa/Pb) minus its median over the previous 1440 minutes (bars strictly before t), which
  absorbs structural offsets (USDT premium, perp basis differences, fee-tier pricing).
* Latency (we are not HFT): a gap seen on the close of minute t is filled at the close of minute t+1
  (both venues must print in t+1). Exit signal when |g| <= 0.25 x round-trip cost or after max_hold
  minutes; exit filled at the close of the following minute (last known close if it did not print).
* Cost: round trip = entry and exit on both venues = 2 x (fill_a + fill_b), stressed fills
  (``xvenue_common.fill_cost``). P&L per unit notional = -(change in the log gap) - cost.
* Inventory: coin and USDT pre-positioned on every venue; no transfer per trade. The largest net
  coin drift per venue (in trade notionals) is reported as the transfer need.
* Split: entries on 2026-05-27..2026-08-06 are dev, 2026-08-07..2026-09-23 holdout. Grid market x k x
  max_hold = 12 rules (appended to ``results/trials.jsonl``); the rule with the highest dev
  date-clustered t (>= 30 dev trades, else the highest dev mean) is looked at once on the holdout.
* Bar: holdout net > 0 after stressed costs, >= 50 independent trade days, date-clustered t >= 2.
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
import time
from collections import defaultdict

import numpy as np
import pandas as pd

from lab.research import registry
from lab.research.studies import xvenue_common as xc
from lab.research.studies import xvenue_data as xd
from lab.research.studies.kalshi_weather import cluster_t

EXPERIMENT = 'cross-venue-dislocation'
STUDY = 'xvenue_dislocation'
EXP = registry.Experiment.load(EXPERIMENT)
FIX = EXP.fixed
DEV, HOLD = EXP.dev, EXP.holdout
WINDOW = tuple(FIX['window'])
COINS = tuple(EXP.universe)
VENUES = {'spot': tuple(FIX['spot_venues']), 'perp': tuple(FIX['perp_venues'])}
NORMAL_MIN = 1440
EXIT_FRACTION = 0.25
MIN_TRADES = FIX['min_trades']
MIN_DAYS = 50


def configs() -> list[dict]:
    g = EXP.grid
    return [{'market': m, 'k_cost': k, 'max_hold_min': h} for m, k, h in itertools.product(g['market'], g['k_cost'], g['max_hold_min'])]


def label(c: dict) -> str:
    return f"{c['market']}/k{c['k_cost']}/h{c['max_hold_min']}"


def round_trip(a: str, b: str, market: str, coin: str) -> float:
    return 2 * (xc.fill_cost(a, market, coin) + xc.fill_cost(b, market, coin))


# ---------------------------------------------------------------- data

def load_market(coin: str, market: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(closes, volumes in USD) on a full minute grid; NaN close where the venue printed nothing."""
    start = (pd.Timestamp(WINDOW[0]) - pd.Timedelta(days=1)).date().isoformat()
    grid = pd.date_range(start, WINDOW[1], freq='min', inclusive='left')
    closes, vols = {}, {}
    usdt = None
    for v in VENUES[market]:
        m = xd.minutes(v, coin, market, start, WINDOW[1])
        m = m[~m.index.duplicated(keep='last')].reindex(grid)
        c = m['close'].where(m['volume'] > 0)
        if v == 'coinbase':
            if usdt is None:
                u = xd.minutes('coinbase', 'USDT', 'spot', start, WINDOW[1])
                u = u[~u.index.duplicated(keep='last')].reindex(grid)
                usdt = u['close'].ffill(limit=5)  # USDT-USD is sticky; a close up to 5 minutes old converts
            c = c / usdt
        closes[v] = c
        vols[v] = m['volume'].fillna(0) * m['close'].ffill()
    return pd.DataFrame(closes), pd.DataFrame(vols)


def gap_series(pa: pd.Series, pb: pd.Series) -> pd.Series:
    """Log gap minus its trailing median over the previous NORMAL_MIN minutes (strictly before t)."""
    g = np.log(pa / pb)
    normal = g.rolling(NORMAL_MIN, min_periods=NORMAL_MIN // 2).median().shift(1)
    return g - normal


# ---------------------------------------------------------------- simulation (pure)

def simulate_pair(g: pd.Series, la: pd.Series, lb: pd.Series, rt: float, k: float, max_hold: int,
                  exit_fraction: float = EXIT_FRACTION) -> list[dict]:
    """Trades on one venue pair. g = de-meaned log gap (NaN where either venue did not print);
    la/lb = log closes (NaN where no print). Entry: |g_t| > k*rt, filled at t+1 (both must print).
    Exit: first s >= t+1 with |g_s| <= exit_fraction*rt, or s = t+1+max_hold; filled at s+1 at the
    last known closes. P&L per unit notional = -sign(g_t) * (gap_exit - gap_entry) - rt."""
    gv = g.to_numpy()
    a, b = la.to_numpy(), lb.to_numpy()
    raw = a - b                                     # raw log gap (fills use raw prices; the normal is a signal)
    a_ff, b_ff = la.ffill().to_numpy(), lb.ffill().to_numpy()
    n = len(gv)
    idx = g.index
    cand = np.flatnonzero(np.nan_to_num(np.abs(gv), nan=0.0) > k * rt)
    trades, free_from = [], 0
    for t in cand:
        if t < free_from or t + 2 >= n:
            continue
        e = t + 1
        if not (math.isfinite(a[e]) and math.isfinite(b[e])):
            continue
        side = 1.0 if gv[t] > 0 else -1.0          # +1: a rich -> sell a, buy b
        last = min(n - 2, e + max_hold)
        window = np.abs(gv[e:last + 1])
        hit = np.flatnonzero(np.nan_to_num(window, nan=np.inf) <= exit_fraction * rt)
        s = e + int(hit[0]) if len(hit) else last
        x = s + 1
        gap_exit = a_ff[x] - b_ff[x]
        pnl = -side * (gap_exit - raw[e]) - rt
        trades.append({'t': idx[t], 'date': idx[t].date().isoformat(), 'signal_bp': float(gv[t] * 1e4),
                       'entry_gap_bp': float(raw[e] * 1e4), 'exit_gap_bp': float(gap_exit * 1e4), 'hold_min': int(x - e),
                       'side': side, 'pnl': float(pnl), 'gross': float(pnl + rt), 'rt': rt, 'entry_i': int(e)})
        free_from = x + 1
    return trades


def rule_stats(trades: list[dict]) -> dict:
    if not trades:
        return {'trades': 0, 'days': 0}
    df = pd.DataFrame(trades)
    return {'trades': int(len(df)), 'days': int(df['date'].nunique()), 'pairs': int(df['pair'].nunique()),
            'mean_pnl_bp': xc.r(float(df['pnl'].mean() * 1e4), 2), 'mean_gross_bp': xc.r(float(df['gross'].mean() * 1e4), 2),
            'mean_cost_bp': xc.r(float(df['rt'].mean() * 1e4), 2), 'hit_rate': xc.r(float((df['pnl'] > 0).mean()), 3),
            't_date': xc.r(cluster_t(df['pnl'], df['date']), 2), 't_trade': xc.r(cluster_t(df['pnl'], np.arange(len(df))), 2),
            'median_hold_min': float(df['hold_min'].median()),
            'mean_pnl_per_day_bp': xc.r(float(df.groupby('date')['pnl'].sum().mean() * 1e4), 2)}


def verdict(h: dict) -> tuple[str, str]:
    if h.get('days', 0) < MIN_DAYS or h.get('mean_pnl_bp') is None:
        if (h.get('mean_pnl_bp') or 0) < 0:
            return 'no edge', f"The selected rule loses {h.get('mean_pnl_bp')} bp per trade on the holdout ({h.get('days', 0)} trade days)."
        return 'inconclusive', f"The selected rule traded on only {h.get('days', 0)} holdout days (needs {MIN_DAYS})."
    if h['mean_pnl_bp'] > 0 and (h.get('t_date') or 0) >= 2:
        return 'edge', 'Holdout net > 0 after four stressed fills with date-clustered t >= 2.'
    if h['mean_pnl_bp'] <= 0:
        return 'no edge', f"The selected rule loses {h['mean_pnl_bp']} bp per trade on the holdout after stressed costs."
    return 'inconclusive', 'Holdout net > 0 but date-clustered t < 2.'


def census(g: pd.Series) -> dict:
    """Share of printed minutes with |gap| above 5/10/25/50 bp, and above it again one minute later."""
    x = g.abs().dropna()
    nxt = g.abs().shift(-1).reindex(x.index)
    out = {'minutes': int(len(x)), 'p50_bp': xc.r(float(x.median() * 1e4), 2), 'p99_bp': xc.r(float(x.quantile(0.99) * 1e4), 2)}
    for bp in (5, 10, 25, 50):
        out[f'gt{bp}'] = xc.r(float((x > bp / 1e4).mean()), 6)
        out[f'gt{bp}_persist'] = xc.r(float(((x > bp / 1e4) & (nxt > bp / 1e4)).mean()), 6)
    return out


def drift(trades: list[dict]) -> dict:
    """Largest absolute cumulative coin flow per venue (in trade notionals) if inventory is never moved."""
    flows = defaultdict(list)
    for tr in sorted(trades, key=lambda x: x['t']):
        a, b = tr['pair'].split('/')[2].split('-')
        venue_key = tr['pair'].split('/')[0] + '/' + tr['pair'].split('/')[1]
        flows[(venue_key, a)].append(-tr['side'])   # a rich: sell a -> coin leaves a
        flows[(venue_key, b)].append(tr['side'])
    return {f'{k[0]}:{k[1]}': int(np.max(np.abs(np.cumsum(v)))) for k, v in flows.items()}


# ---------------------------------------------------------------- report

def write_markdown(res: dict) -> None:
    s, h = res['selected_stats'], res['holdout']['selected']
    lines = [f'# Cross-exchange price dislocations (1-minute bars, one-minute latency): {res["verdict"]}', '',
             f"**Verdict: {res['verdict']}.** {res['summary']['verdict_reason']}", '',
             f"Experiment `{EXPERIMENT}`, run {res['run_at']}. Window {WINDOW[0]}..{WINDOW[1]} (dev entries {DEV[0]}..{DEV[1]}, holdout "
             f"{HOLD[0]}..{HOLD[1]}). {res['trials']['this_run']} rules, {res['trials']['total']} trials in total. Selected: "
             f"**{res['rules']['selected']}**. Round trip = four stressed taker fills (2 × (taker + half-spread) each).", '',
             '| half | trades | trade days | pairs | gross bp/trade | cost bp/trade | net bp/trade | hit | t (date) | median hold (min) |',
             '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for name, x in (('dev', s), ('holdout', h)):
        lines.append(f"| {name} | {x.get('trades', 0)} | {x.get('days', 0)} | {x.get('pairs', 0)} | {x.get('mean_gross_bp')} | "
                     f"{x.get('mean_cost_bp')} | {x.get('mean_pnl_bp')} | {x.get('hit_rate')} | {x.get('t_date')} | {x.get('median_hold_min')} |")
    lines += ['', '## Every rule on dev (holdout as a diagnostic, NOT used for selection)', '',
              '| rule | dev trades | dev net bp | dev t | holdout trades | holdout net bp | holdout t |', '|---|---:|---:|---:|---:|---:|---:|']
    for k, x in res['dev_grid'].items():
        hh = res['holdout']['grid_diagnostic']['rules'].get(k, {})
        lines.append(f"| {k} | {x.get('trades', 0)} | {x.get('mean_pnl_bp')} | {x.get('t_date')} | {hh.get('trades', 0)} | "
                     f"{hh.get('mean_pnl_bp')} | {hh.get('t_date')} |")
    lines += ['', '## Gap census (share of minutes both venues printed; independent of any rule)', '',
              '| pair | minutes | median |gap| bp | p99 bp | >10 bp | >25 bp | >25 bp two minutes running | >50 bp | stressed round trip bp |',
              '|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for k, x in res['census'].items():
        lines.append(f"| {k} | {x['minutes']:,} | {x['p50_bp']} | {x['p99_bp']} | {x['gt10']:.4%} | {x['gt25']:.4%} | "
                     f"{x['gt25_persist']:.4%} | {x['gt50']:.4%} | {x['round_trip_bp']} |")
    lines += ['', '## Caveats', ''] + [f'- {c}' for c in res['caveats']]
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
    pairs = {}   # (market, coin, a, b) -> (gap, la, lb, rt, usd volume min)
    cens = {}
    for market in ('spot', 'perp'):
        for coin in COINS:
            closes, vols = load_market(coin, market)
            logc = np.log(closes)
            for a, b in itertools.combinations(VENUES[market], 2):
                g = gap_series(closes[a], closes[b])
                g = g.where(closes[a].notna() & closes[b].notna())
                g = g[g.index >= pd.Timestamp(WINDOW[0])]
                rt = round_trip(a, b, market, coin)
                pairs[(market, coin, a, b)] = (g, logc[a].reindex(g.index), logc[b].reindex(g.index), rt,
                                              np.minimum(vols[a], vols[b]).reindex(g.index))
                cens[f'{market}/{coin}/{a}-{b}'] = {**census(g), 'round_trip_bp': xc.r(rt * 1e4, 1)}
            print(f'  loaded {market} {coin} ({time.time() - t0:.0f}s)', flush=True)

    def trades_for(cfg):
        out = []
        for (market, coin, a, b), (g, la, lb, rt, vol) in pairs.items():
            if market != cfg['market']:
                continue
            for tr in simulate_pair(g, la, lb, rt, cfg['k_cost'], cfg['max_hold_min']):
                tr['pair'] = f'{market}/{coin}/{a}-{b}'
                tr['usd_vol_min'] = float(vol.iloc[tr['entry_i']])
                out.append(tr)
        return out

    split = pd.Timestamp(HOLD[0]).date().isoformat()
    cfgs = configs()
    all_trades = {label(c): trades_for(c) for c in cfgs}
    dev_grid, hold_grid = {}, {}
    for c in cfgs:
        tr = all_trades[label(c)]
        dev_grid[label(c)] = rule_stats([x for x in tr if x['date'] < split])
        hold_grid[label(c)] = rule_stats([x for x in tr if x['date'] >= split])
    xc.append_trials(EXPERIMENT, [{'config': c, **{k: dev_grid[label(c)].get(k) for k in ('trades', 'days', 'mean_pnl_bp', 't_date', 'hit_rate')},
                                   'sr_per_period': None} for c in cfgs], DEV[0], DEV[1],
                     inputs={'pairs': pairs}, provenance=provenance)
    eligible = [c for c in cfgs if dev_grid[label(c)].get('trades', 0) >= MIN_TRADES and dev_grid[label(c)].get('t_date') is not None]
    if eligible:
        best = max(eligible, key=lambda c: dev_grid[label(c)]['t_date'])
    else:
        best = max(cfgs, key=lambda c: dev_grid[label(c)].get('mean_pnl_bp') if dev_grid[label(c)].get('mean_pnl_bp') is not None else -1e9)
    if not args.holdout:  # #2184: a run without --holdout develops only; the look is its own reviewed run
        print(f'{EXPERIMENT}: dev selected {label(best)}; holdout not looked at (--holdout with HOLDOUT_REVIEW)')
        return
    sel_trades = all_trades[label(best)]
    hold_trades = [x for x in sel_trades if x['date'] >= split]
    h = hold_grid[label(best)]                                             # the one holdout look
    v, reason = verdict(h)
    # daily return on capital for the map: each pair holds 2 venues x (1 notional of coin + 1 of USDT) = 4 notionals
    n_pairs = sum(1 for k in pairs if k[0] == best['market'])
    hdays = pd.date_range(HOLD[0], HOLD[1], freq='D').strftime('%Y-%m-%d')
    daily = pd.Series(0.0, index=hdays)
    for x in hold_trades:
        daily[x['date']] += x['pnl'] / (4 * n_pairs)
    daily.index = pd.to_datetime(daily.index)
    hs = xc.stats(daily)
    cap = [0.01 * x['usd_vol_min'] for x in hold_trades if x['usd_vol_min'] > 0]
    h_full = {**h, 'daily_on_capital': {k: hs.get(k) for k in ('ann_return', 'sharpe', 't_stat', 'max_dd')},
              'capacity_per_trade_usd_median': round(float(np.median(cap))) if cap else None,
              'transfer_need_max_drift_notionals': drift(sel_trades),
              'summary_line': f"holdout {label(best)}: {h.get('trades', 0)} trades on {h.get('days', 0)} days, net {h.get('mean_pnl_bp')} "
                              f"bp/trade after four stressed fills, t {h.get('t_date')} (date-clustered)"}
    caveats = [
        'Minute closes are last trades, not synchronized quotes: two venues\' closes can be up to a minute apart, which inflates '
        'apparent gaps (so the census overstates what is tradable) while the one-minute fill delay removes most real ones.',
        'Fills are at the next minute\'s close with no book depth; the capacity column is 1% of the smaller venue\'s USD volume '
        'in the signal minute, a rough ceiling, not a measured fill.',
        'Coinbase is quoted in USD and converted with its USDT-USD close; holding USD there and USDT elsewhere adds a stablecoin '
        'leg that is not charged. Coinbase Advanced taker is taken at the $10k-50k tier (40 bp), which alone rules its pairs out.',
        'Hyperliquid is excluded: its public API serves only the latest ~5000 one-minute candles, not 120 days.',
        'VIP tiers or maker rebates (market makers pay ~0-2 bp) would change the cost side; this study assumes a taker with base-tier '
        'fees, which is what a new desk account gets.',
        '1-5 s snapshots were not collected (no historical public source); a snapshot recorder would be needed to test sub-minute latency.',
    ]
    res = {
        'experiment': EXPERIMENT, 'run_at': xc.now(), 'verdict': v,
        'contaminated': bool(previous and previous.get('holdout')), 'previous_holdouts': xc.previous_holdouts(previous),
        'summary': {'verdict_reason': reason, 'bar': f'holdout net > 0 after stressed costs, >= {MIN_DAYS} trade days, date-clustered t >= 2'},
        'rules': {'selected': label(best), 'configs_evaluated': len(cfgs), 'min_trades': MIN_TRADES},
        'trials': {'this_run': len(cfgs), 'total': registry.trial_count(EXPERIMENT)},
        'selected_stats': dev_grid[label(best)], 'dev_grid': dev_grid,
        'holdout': {'selected': h_full, 'grid_diagnostic': {'note': 'every rule on the holdout, NOT used for selection', 'rules': hold_grid}},
        'census': cens, 'caveats': caveats, 'runtime_seconds': round(time.time() - t0),
        'costs': {k: v_['round_trip_bp'] for k, v_ in cens.items()},
    }
    out_json.write_text(json.dumps(xc.jsonable(res), indent=1) + '\n')
    write_markdown(xc.jsonable(res))
    print(f'{EXPERIMENT}: {v} — {reason}')


if __name__ == '__main__':
    main()

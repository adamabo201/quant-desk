"""Sleeve allocators on the development window: HRP vs the live Sharpe-proportional rule (plus inverse-vol and 1/N).

    python -m lab.research.studies.allocators         # needs skfolio (requirements-research.txt); dev window only

Experiment ``lab/experiments/hrp-allocator.toml`` (pre-registered, issue #82).

* Sleeves: each PASS/INCUBATE experiment's dev-selected configuration, backtested at its stressed cost with prices cut
  at its dev end. Two sets, each on a window inside every member's dev window (ETF 2006-06..2017-12, crypto
  2019-10..2021-12).
* Walk-forward: every ``rebalance_rows`` rows the allocator sees only the trailing ``lookback_rows`` in-window rows
  before the rebalance row and sets long-only, fully invested weights; weights drift with sleeve returns in between.
  Every allocator starts on the same row (after one full lookback).
* Costs (stressed): at each rebalance, sum |target - drifted weight| x the sleeve's ``stress_cost_bps``, on top of the
  sleeves' own stressed trading costs.
* Allocators: ``sharpe_rule`` = ``lab.trading.live.promoted_weights`` on trailing annualized Sharpe (the live rule),
  ``hrp`` = skfolio ``HierarchicalRiskParity`` defaults, ``inverse_vol``, ``equal``.

Every (set, allocator, lookback) is appended to ``results/trials.jsonl``. There is no holdout mode in this module yet:
the one holdout look is a later PR, only if the pre-registered dev decision rule sends HRP there.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from lab.research import metrics, registry
from lab.data import loaders as data

EXPERIMENT = 'hrp-allocator'
STUDY = 'allocators'
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
MIN_DIFF_T = 1.0


def sleeve_returns(name: str, window: tuple[str, str]) -> pd.Series:
    """Stressed net daily returns of the experiment's dev-selected configuration inside ``window``."""
    exp = registry.Experiment.load(name)
    state = registry.load_state(name)
    if not state.get('selected'):
        raise SystemExit(f'{name}: no selected configuration (run develop first)')
    if window[0] < exp.dev[0] or window[1] > exp.dev[1]:
        raise SystemExit(f'{name}: window {window} is not inside its dev window {exp.dev}')
    prices = {k: v.loc[:exp.dev[1]] for k, v in exp.prices().items()}
    r = registry.simulate(exp, prices, state['selected'], exp.stress_cost_bps).net
    return r.loc[window[0]:window[1]]


# ---------------------------------------------------------------- allocators (trailing returns -> weights)

def w_equal(hist: pd.DataFrame) -> np.ndarray:
    return np.full(hist.shape[1], 1 / hist.shape[1])


def w_inverse_vol(hist: pd.DataFrame) -> np.ndarray:
    vol = hist.std().to_numpy()
    if not np.all(vol > 0):
        return w_equal(hist)
    inv = 1 / vol
    return inv / inv.sum()


def w_sharpe_rule(hist: pd.DataFrame) -> np.ndarray:
    """The live rule: Sharpe-proportional (floored at 0), capped at 70%, equal split if none is positive."""
    from lab.trading.live import promoted_weights

    ppy = metrics.periods_per_year(hist.index)
    return np.asarray(promoted_weights([metrics.sharpe(hist[c], ppy) for c in hist.columns]), dtype=float)


def w_hrp(hist: pd.DataFrame) -> np.ndarray:
    from skfolio.optimization import HierarchicalRiskParity  # research-only dependency, imported lazily

    if (hist.std() <= 0).any():
        return w_inverse_vol(hist)
    if hist.shape[1] < 3:  # HRP's one bisection of two assets is inverse variance (skfolio's cluster count needs 3)
        inv = 1 / hist.var().to_numpy()
        return inv / inv.sum()
    model = HierarchicalRiskParity()
    model.fit(hist.to_numpy())
    return np.asarray(model.weights_, dtype=float)


ALLOCATORS = {'sharpe_rule': w_sharpe_rule, 'hrp': w_hrp, 'inverse_vol': w_inverse_vol, 'equal': w_equal}


def run_allocator(R: pd.DataFrame, weigh, lookback: int, rebalance: int, cost_bps: pd.Series) -> dict:
    """Walk-forward portfolio of sleeves: net daily returns, weights at each rebalance and turnover."""
    x = R.to_numpy(dtype=float)
    bps = cost_bps.reindex(R.columns).to_numpy(dtype=float) / 1e4
    w = np.zeros(x.shape[1])
    out, costs, book = [], [], []
    for t in range(lookback, len(R)):
        cost = 0.0
        if (t - lookback) % rebalance == 0:
            target = np.clip(weigh(R.iloc[t - lookback:t]), 0, None)
            target = target / target.sum() if target.sum() > 0 else np.full(len(target), 1 / len(target))
            cost = float(np.abs(target - w) @ bps)
            w = target
            book.append({'date': str(R.index[t].date()), 'weights': [round(float(v), 4) for v in w]})
        gross = float(w @ x[t])
        out.append(gross - cost)
        costs.append(cost)
        grown = w * (1 + x[t])
        w = grown / grown.sum() if grown.sum() > 0 else w
    idx = R.index[lookback:]
    return {'net': pd.Series(out, index=idx), 'cost': pd.Series(costs, index=idx), 'book': book}


def stats(net: pd.Series, cost: pd.Series) -> dict:
    s = metrics.summary(net)
    ppy = metrics.periods_per_year(net.index)
    return {k: s[k] for k in ('start', 'end', 'days', 'cagr', 'vol', 'sharpe', 'max_dd', 't_stat', 'sr_per_period')} | {
        'rebalance_cost_per_year': round(float(cost.mean() * ppy), 6)}


def evaluate(R: pd.DataFrame, cost_bps: pd.Series, lookbacks: list[int], rebalance: int) -> dict:
    """Every allocator at every lookback on one sleeve set, plus the selected lookback and the HRP-vs-rule test."""
    runs = {}
    for lb in lookbacks:
        for name, fn in ALLOCATORS.items():
            runs[(name, lb)] = run_allocator(R, fn, lb, rebalance, cost_bps)
    # every allocator is scored on the same rows: from the longest lookback on
    start = R.index[max(lookbacks)]
    table = {f'{name}@{lb}': stats(run['net'].loc[start:], run['cost'].loc[start:]) for (name, lb), run in runs.items()}
    best_lb = max(lookbacks, key=lambda lb: table[f'hrp@{lb}']['sharpe'])
    diff = runs[('hrp', best_lb)]['net'].loc[start:] - runs[('sharpe_rule', best_lb)]['net'].loc[start:]
    hrp, rule = table[f'hrp@{best_lb}'], table[f'sharpe_rule@{best_lb}']
    return {'table': table, 'selected_lookback': best_lb, 'hrp_minus_rule_sharpe': round(hrp['sharpe'] - rule['sharpe'], 4),
            'diff_mean_ann': round(float(diff.mean() * metrics.periods_per_year(diff.index)), 6),
            'diff_t': round(metrics.newey_west_t(diff), 4),
            'hrp_better': bool(hrp['sharpe'] > rule['sharpe'] and metrics.newey_west_t(diff) >= MIN_DIFF_T),
            'last_weights': {name: runs[(name, best_lb)]['book'][-1] for name in ALLOCATORS},
            'correlation': R.corr().round(3).to_dict()}


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog='python -m lab.research.studies.allocators')
    ap.parse_args(argv)
    import skfolio

    exp = registry.Experiment.load(EXPERIMENT)
    f = exp.fixed
    lookbacks, rebalance = list(exp.grid['lookback_rows']), int(f['rebalance_rows'])
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    provenance = registry.provenance_start()
    sets, trial_rows, loaded = {}, [], {}
    for key, members in f['sets'].items():
        window = tuple(f['windows'][key])
        R = pd.DataFrame({m: sleeve_returns(m, window) for m in members}).dropna(how='all').fillna(0.0)
        cost_bps = pd.Series({m: registry.Experiment.load(m).stress_cost_bps for m in members})
        loaded[key] = {'returns': R, 'cost_bps': cost_bps}
        res = evaluate(R, cost_bps, lookbacks, rebalance)
        res.update({'members': members, 'window': list(window), 'rows': len(R), 'cost_bps': cost_bps.to_dict()})
        sets[key] = res
        for name, row in res['table'].items():
            alloc, lb = name.split('@')
            trial_rows.append({'experiment': EXPERIMENT, 'at': at, 'kind': 'allocator_study',
                               'config': {'set': key, 'allocator': alloc, 'lookback_rows': int(lb),
                                          'rebalance_rows': rebalance}, **row})
        print(f"{key}: selected lookback {res['selected_lookback']}; " + '; '.join(
            f"{n} {r['sharpe']:.2f}" for n, r in res['table'].items()) + f"; diff t {res['diff_t']:.2f}")
    registry.append_trials(trial_rows, registry.input_fingerprint(loaded), provenance, path=TRIALS)
    advance = all(s['hrp_better'] for s in sets.values())
    reason = ('HRP beats the live Sharpe rule on the dev window in both sleeve sets (Sharpe and paired HAC t >= 1): it '
              'goes to its one holdout look in a later PR.' if advance else
              'HRP does not beat the live Sharpe rule on the dev window in both sleeve sets with paired HAC t >= 1: '
              'FAIL on dev; no holdout look, and the live allocation rule is unchanged.')
    res = {'experiment': EXPERIMENT, 'run_at': at, 'kind': 'allocator_study',
           'verdict': 'developed' if advance else 'no edge', 'dev_only': True,
           'skfolio': skfolio.__version__, 'data_version': data.DATA_VERSION, 'rebalance_rows': rebalance,
           'lookbacks': lookbacks, 'summary': {'verdict_reason': reason, 'advance_to_holdout': advance},
           'sets': sets, 'trials_appended': len(trial_rows),
           'caveats': [
               'Sleeve returns use each experiment\'s dev-selected configuration, so they are in-sample for that '
               'selection; the bias is shared by every allocator.',
               'The live rule weights by the stressed holdout Sharpe; on the dev window its stand-in is the trailing '
               'Sharpe, the only estimate available without looking ahead.',
               'The crypto set has 2.25 years of common dev data; after a 252-row lookback it scores about 1.6 years.',
               'Rebalance costs charge the full change in sleeve weight at the sleeve\'s stressed cost; netting between '
               'sleeves that hold the same symbols would lower it.',
           ]}
    (RESULTS / f'{STUDY}.json').write_text(json.dumps(res, indent=1, default=str) + '\n')
    write_markdown(res, RESULTS / f'{STUDY}.md')
    print(reason)


def write_markdown(res: dict, path) -> None:
    lines = ['# HRP vs the live Sharpe rule across strategy sleeves (development window)', '',
             f"**{res['summary']['verdict_reason']}**", '',
             f"skfolio {res['skfolio']}; rebalance every {res['rebalance_rows']} rows; lookbacks {res['lookbacks']}; "
             'stressed rebalance costs. Every allocator is scored on the same rows (from the longest lookback on).', '']
    for key, s in res['sets'].items():
        lines += [f"## {key}: {', '.join(s['members'])}", '',
                  f"Window {s['window'][0]}..{s['window'][1]} ({s['rows']} rows). Selected lookback (best HRP dev "
                  f"Sharpe): {s['selected_lookback']}. HRP − rule Sharpe {s['hrp_minus_rule_sharpe']:+.2f}, paired "
                  f"daily difference {s['diff_mean_ann']:+.2%}/yr, HAC t {s['diff_t']:.2f}.", '',
                  '| allocator@lookback | Sharpe | CAGR | vol | max DD | t | rebalance cost/yr |',
                  '|---|---:|---:|---:|---:|---:|---:|']
        for name, r in s['table'].items():
            lines.append(f"| {name} | {r['sharpe']:.2f} | {r['cagr']:.1%} | {r['vol']:.1%} | {r['max_dd']:.1%} | "
                         f"{r['t_stat']:.2f} | {r['rebalance_cost_per_year']:.2%} |")
        lines += ['', 'Last weights at the selected lookback (members in the order above):', '']
        for name, b in s['last_weights'].items():
            lines.append(f"- {name} ({b['date']}): {b['weights']}")
        lines.append('')
    lines += ['## Caveats', ''] + [f'- {c}' for c in res['caveats']]
    path.write_text('\n'.join(lines) + '\n')


if __name__ == '__main__':
    main()

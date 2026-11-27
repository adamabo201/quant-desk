"""options-strategy-indices helpers: the pre-registered data-feasibility check and the risk report.

    python -m lab.research.studies.option_indices check    # before develop: are the CBOE histories usable?
    python -m lab.research.studies.option_indices report   # after the registry runs: Sortino, max DD, CVaR, break-even cost

Neither adds a trial. ``check`` reads the holdout only for coverage and gaps, never its returns. ``report``
recomputes each pre-registered trial's development series exactly as ``develop`` did (same configurations,
inputs and stressed cost, nothing appended to trials.jsonl) to add the daily CVaR the trial rows do not carry;
for the holdout it reads the stress net returns the registry published at its one look (``baselines/``) and SPY's
own closes, and runs no strategy on holdout data.
"""
from __future__ import annotations

import json
import math
import sys

import pandas as pd

from lab.research import baselines, metrics, registry
from lab.data import loaders as data
from lab.research.studies.putwrite_vrp import _missing_run

NAME = 'options-strategy-indices'
RULES = {'start_by': '1993-02-01', 'min_coverage': 0.98, 'max_missing_run': 5,
         'big_move': 0.08, 'min_spy_move': 0.03}
CVAR_LEVEL = 0.95


def check_one(index: pd.Series, spy: pd.Series, dev: tuple[str, str], holdout: tuple[str, str | None],
              rules: dict = RULES) -> dict:
    """The pre-registered feasibility rules for one index on raw (unfilled) closes: its continuous record starts
    by ``start_by``; in each window it prints on >= ``min_coverage`` of SPY's days with no run of more than
    ``max_missing_run`` SPY days without a print; and (development window only) every day the index moves more
    than ``big_move`` is a day SPY moved at least ``min_spy_move`` either way (a large index move on a quiet
    market day is a bad print). The holdout gets the coverage checks only."""
    index, spy = index.dropna().sort_index(), spy.dropna().sort_index()
    start = index.index[0]
    out = {'start': str(start.date()), 'end': str(index.index[-1].date()), 'windows': {}}
    ok = start <= pd.Timestamp(rules['start_by'])
    for label, (a, b) in (('dev', dev), ('holdout', holdout)):
        days = spy.loc[a:b].index if b else spy.loc[a:].index
        have = pd.Series(days.isin(index.index), index=days)
        w = {'spy_days': len(days), 'coverage': round(float(have.mean()), 5) if len(days) else 0.0,
             'longest_missing_run': _missing_run(have)}
        w_ok = w['coverage'] >= rules['min_coverage'] and w['longest_missing_run'] <= rules['max_missing_run']
        if label == 'dev':  # returns are looked at in the development window only
            r_idx = index.loc[a:b].pct_change().dropna()
            r_spy = spy.pct_change().reindex(r_idx.index)
            big = r_idx[r_idx.abs() > rules['big_move']]
            lone = [str(d.date()) for d in big.index
                    if pd.isna(r_spy.get(d)) or abs(r_spy[d]) < rules['min_spy_move']]
            w.update({'big_move_days': [str(d.date()) for d in big.index], 'lone_big_move_days': lone})
            w_ok = w_ok and not lone
        w['usable'] = bool(w_ok)
        out['windows'][label] = w
        ok = ok and w_ok
    out['usable'] = bool(ok)
    return out


def check(exp: registry.Experiment) -> dict:
    spy = data.bars(exp.benchmark)['close']
    per = {sym: check_one(data.bars(sym, refresh=True)['close'], spy, exp.dev, exp.holdout)
           for sym in exp.universe}
    return {'rules': RULES, 'indices': per, 'usable': all(v['usable'] for v in per.values())}


def cvar(r: pd.Series, level: float = CVAR_LEVEL) -> float | None:
    """Expected shortfall: the mean of the worst ``floor(n * (1 - level))`` daily returns (at least one)."""
    r = r.dropna()
    if not len(r):
        return None
    k = max(1, int(math.floor(len(r) * (1 - level))))
    return float(r.sort_values().iloc[:k].mean())


def breakeven(stats: dict, bench_sharpe: float, stress_bps: float) -> float | None:
    """First-order cost per unit (bp of notional per unit = percent of premium per transaction) at which the
    stressed Sharpe falls to the benchmark's: the cost drag is linear in the rate, so a rate c instead of c_s moves
    the annual mean by (c_s - c) * T / 1e4, T = turnover units per year, volatility held fixed.
    c* = c_s + (mu - S_b * sigma) * 1e4 / T. None without turnover."""
    turnover = stats.get('turnover_per_year') or 0.0
    if turnover <= 0:
        return None
    mu = stats['sharpe'] * stats['vol']
    return float(stress_bps + (mu - bench_sharpe * stats['vol']) * 1e4 / turnover)


def _risk(r: pd.Series, daily: pd.DataFrame | None = None, bench: pd.Series | None = None) -> dict:
    s = metrics.summary(r, daily, bench)
    keep = ('start', 'end', 'days', 'cagr', 'vol', 'sharpe', 'sortino', 'max_dd', 't_stat', 'calmar',
            'turnover_per_year', 'cost_drag_per_year', 'alpha_ann', 'beta', 'alpha_t', 'corr')
    out = {k: s[k] for k in keep if k in s}
    out['cvar_95_daily'] = round(cvar(r), 6)
    return out


def report(exp: registry.Experiment) -> dict:
    state = registry.load_state(NAME)
    if 'selected' not in state:
        raise SystemExit(f'{NAME}: run develop first')
    prices = {f: frame.loc[:exp.dev[1]].copy() for f, frame in exp.prices().items()}
    bench = exp.benchmark_returns(prices).dropna()
    spy_dev = registry._window(bench, *exp.dev)
    spy = _risk(spy_dev)
    out = {'stress_cost_bps': exp.stress_cost_bps, 'cvar_level': CVAR_LEVEL,
           'dev': {'SPY': spy, 'trials': {}}, 'selected': state['selected']}
    for config in exp.configs():
        result = registry.simulate(exp, prices, config, exp.stress_cost_bps)
        r = registry._window(result.net, *exp.dev)
        row = _risk(r, result.daily, spy_dev)
        row['breakeven_pct_of_premium'] = breakeven(row, spy['sharpe'], exp.stress_cost_bps)
        out['dev']['trials'][config['index']] = row
    hold = state.get('holdout')
    if hold:
        published = baselines.read(hold.get('baseline'), registry.RESULTS / 'baselines')
        payload = published.get('payload') if published['status'] == 'available' else None
        full = exp.benchmark_returns(exp.prices()).dropna()
        spy_h = registry._window(full, *exp.holdout)
        h = {'SPY': _risk(spy_h)}
        if payload:
            rows = payload.get('rows') or []
            r = pd.Series([v for _, v in rows], index=pd.to_datetime([d for d, _ in rows]))
            sel = {**_risk(r, None, spy_h), 'turnover_per_year': hold['stress'].get('turnover_per_year'),
                   'cost_drag_per_year': hold['stress'].get('cost_drag_per_year')}
            sel['breakeven_pct_of_premium'] = breakeven(sel, h['SPY']['sharpe'], exp.stress_cost_bps)
            alpha = hold['stress'].get('alpha_ann')
            turnover = sel['turnover_per_year'] or 0
            sel['breakeven_pct_of_premium_alpha_zero'] = (
                float(exp.stress_cost_bps + alpha * 1e4 / turnover) if alpha is not None and turnover > 0 else None)
            h['selected'] = sel
        out['holdout'] = h
    return out


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else 'check'
    exp = registry.Experiment.load(NAME)
    if cmd == 'check':
        out = check(exp)
        path = registry.RESULTS / f'{NAME}-data.json'
    elif cmd == 'report':
        out = report(exp)
        path = registry.RESULTS / f'{NAME}-report.json'
    else:
        raise SystemExit(f'unknown command {cmd!r}')
    path.write_text(json.dumps(out, indent=1, default=str) + '\n')
    print(json.dumps(out, indent=1, default=str))
    return 0 if cmd != 'check' or out['usable'] else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

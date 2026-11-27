"""spy-putwrite-vrp helpers: the pre-registered data-feasibility check and the break-even cost.

    python -m lab.research.studies.putwrite_vrp check       # before develop: is the CBOE PUT history usable?
    python -m lab.research.studies.putwrite_vrp breakeven   # after the registry runs: per-roll break-even cost

Neither runs a strategy configuration, so neither adds a trial. The check looks at holdout
data only for coverage and gaps, never at its returns. The break-even is arithmetic on the
statistics the registry already recorded (lab/results/spy-putwrite-vrp.json).
"""
from __future__ import annotations

import json
import sys

import pandas as pd

from lab.research import registry
from lab.data import loaders as data

NAME = 'spy-putwrite-vrp'
RULES = {'start_by': '2007-01-31', 'min_coverage': 0.98, 'max_missing_run': 5, 'big_move': 0.10}


def _missing_run(have: pd.Series) -> int:
    """Longest run of False in a boolean series."""
    run = best = 0
    for ok in have.to_numpy():
        run = 0 if ok else run + 1
        best = max(best, run)
    return best


def check(put: pd.Series, spy: pd.Series, dev: tuple[str, str], holdout: tuple[str, str | None],
          rules: dict = RULES) -> dict:
    """The pre-registered feasibility rules on raw (unfilled) closes. ``put`` holds only the
    index's own prints; ``spy`` defines the trading days."""
    put, spy = put.dropna().sort_index(), spy.dropna().sort_index()
    start = put.index[0]
    out = {'put_start': str(start.date()), 'put_end': str(put.index[-1].date()),
           'rules': rules, 'windows': {}}
    ok = start <= pd.Timestamp(rules['start_by'])
    for label, (a, b) in (('dev', dev), ('holdout', holdout)):
        days = spy.loc[max(pd.Timestamp(a), start):b].index if b else spy.loc[max(pd.Timestamp(a), start):].index
        have = pd.Series(days.isin(put.index), index=days)
        w = {'spy_days': len(days), 'coverage': round(float(have.mean()), 5) if len(days) else 0.0,
             'longest_missing_run': _missing_run(have)}
        w_ok = w['coverage'] >= rules['min_coverage'] and w['longest_missing_run'] <= rules['max_missing_run']
        if label == 'dev':  # returns are looked at in the development window only
            p = put.loc[a:b]
            r_put = p.pct_change().dropna()
            r_spy = spy.pct_change().reindex(r_put.index)
            big = r_put[r_put.abs() > rules['big_move']]
            bad = [str(d.date()) for d, x in big.items()
                   if pd.isna(r_spy.get(d)) or (x > 0) != (r_spy[d] > 0)]
            w.update({'big_move_days': [str(d.date()) for d in big.index], 'sign_mismatch_days': bad})
            w_ok = w_ok and not bad
        w['usable'] = bool(w_ok)
        out['windows'][label] = w
        ok = ok and w_ok
    out['usable'] = bool(ok)
    return out


def break_even(state: dict) -> dict:
    """First-order approximation of the per-roll cost (bp of notional) at which the stressed
    result loses its edge.

    Costs are linear in turnover, so a per-unit cost c instead of c_s moves the annual mean by
    (c_s - c) * k, k = turnover per year (~12 rolls). The recorded volatility and beta are held
    fixed, although a monthly cost also changes the variance and the covariance with SPY, so
    these are approximations, not exact thresholds, and they say nothing about achievable
    option execution costs.
    Sharpe = SPY's:  c* = c_s + (mu - S_spy * sigma) / k.   Alpha = 0:  c* = c_s + alpha / k."""
    c_s = float(state['stress_cost_bps'])

    def one(stats: dict, bench_sharpe: float, alpha: float | None) -> dict:
        mu, sigma, k = stats['sharpe'] * stats['vol'], stats['vol'], stats['turnover_per_year']
        row = {'rolls_per_year': round(k, 2), 'mean_ann': round(mu, 5), 'vol_ann': round(sigma, 5),
               'sharpe': stats['sharpe'], 'spy_sharpe': bench_sharpe,
               'breakeven_bp_sharpe_equals_spy': round(c_s + (mu - bench_sharpe * sigma) / k * 1e4, 1)}
        if alpha is not None:
            row['alpha_ann'] = alpha
            row['breakeven_bp_alpha_zero'] = round(c_s + alpha / k * 1e4, 1)
        return row

    out = {'stress_cost_bp_per_roll': c_s,
           'dev': one(state['dev_stats'], state['dev_benchmark']['sharpe'], None)}
    h = state.get('holdout')
    if h:
        out['holdout'] = one(h['stress'], h['benchmark']['sharpe'], h['stress'].get('alpha_ann'))
    return out


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else 'check'
    exp = registry.Experiment.load(NAME)
    if cmd == 'check':
        put = data.bars(exp.universe[0], refresh=True)['close']
        spy = data.bars(exp.benchmark)['close']
        out = check(put, spy, exp.dev, exp.holdout)
        path = registry.RESULTS / f'{NAME}-data.json'
    elif cmd == 'breakeven':
        out = break_even(registry.load_state(NAME))
        path = registry.RESULTS / f'{NAME}-breakeven.json'
    else:
        raise SystemExit(f'unknown command {cmd!r}')
    path.write_text(json.dumps(out, indent=1) + '\n')
    print(json.dumps(out, indent=1))
    return 0 if cmd != 'check' or out['usable'] else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

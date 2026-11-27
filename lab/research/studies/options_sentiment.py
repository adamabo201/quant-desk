"""options-sentiment-timing (#632) helpers. Neither adds a trial.

    python -m lab.research.studies.options_sentiment report          # after develop: per-config dev diagnostics
    python -m lab.research.studies.options_sentiment holdout-checks  # only if the dev bar passes, before the look

``report`` re-runs the four pre-registered configs on the development window exactly as ``develop`` does:
prices are cut at the dev end, and the configs run at stressed costs. It records what the pre-registration lists
as reporting only: time in market, entries, turnover, cost drag and alpha t vs SPY. Its rows are not appended to
``trials.jsonl``. ``holdout-checks`` runs the pre-registered data checks on the signal series' holdout dates and
values: coverage, the longest missing run, and the CSV/JSON splice median. It computes no signal and no return.
"""
from __future__ import annotations

import json
import sys

import pandas as pd

from lab.research import metrics, registry
from lab.data import loaders as data
from lab.data.putcall import DAILY_FROM

NAME = 'options-sentiment-timing'
REPORT = registry.RESULTS / f'{NAME}.dev_report.json'
CHECKS = registry.RESULTS / f'{NAME}.holdout_checks.json'
RULES = {'min_coverage': 0.98, 'max_missing_run': 5, 'splice_sessions': 63, 'max_splice_gap': 0.10}


def _missing_run(have: pd.Series) -> int:
    run = best = 0
    for ok in have.to_numpy():
        run = 0 if ok else run + 1
        best = max(best, run)
    return best


def report() -> dict:
    exp = registry.Experiment.load(NAME)
    prices = {f: panel.loc[:exp.dev[1]].copy() for f, panel in exp.prices().items()}  # as registry.develop
    bench = exp.benchmark_returns(prices)
    rows = []
    for config in exp.configs():
        result = registry.simulate(exp, prices, config, exp.stress_cost_bps)
        r = result.net.loc[exp.dev[0]:exp.dev[1]]
        held = result.weights['SPY'].reindex(r.index).fillna(0.0)
        stats = metrics.summary(r, result.daily)
        ab = metrics.alpha_beta(r, bench.reindex(r.index))
        rows.append({'rule': config['rule'], 'hold': config['hold'],
                     'sharpe': round(stats['sharpe'], 4), 'cagr': round(stats['cagr'], 4),
                     'max_dd': round(stats['max_dd'], 4), 't_stat': round(stats['t_stat'], 3),
                     'time_in_market': round(float((held > 0).mean()), 4),
                     'entries': int(((held > 0) & (held.shift(1, fill_value=0.0) == 0)).sum()),
                     'turnover_per_year': round(stats['turnover_per_year'], 2),
                     'cost_drag_per_year': round(stats['cost_drag_per_year'], 5),
                     'alpha_ann': None if ab['alpha_ann'] is None else round(ab['alpha_ann'], 4),
                     'beta': None if ab['beta'] is None else round(ab['beta'], 3),
                     'alpha_t': None if ab['alpha_t'] is None else round(ab['alpha_t'], 3)})
    spy = metrics.summary(bench.loc[exp.dev[0]:exp.dev[1]].dropna())
    out = {'experiment': NAME, 'window': list(exp.dev), 'stress_cost_bps': exp.stress_cost_bps,
           'note': 'reporting only: the same configs develop ran, not new trials',
           'spy': {k: round(spy[k], 4) for k in ('sharpe', 'cagr', 'max_dd')}, 'configs': rows}
    REPORT.write_text(json.dumps(out, indent=1) + '\n')
    return out


def holdout_checks() -> dict:
    """The pre-registered holdout data checks; no signal or return is computed."""
    exp = registry.Experiment.load(NAME)
    start = pd.Timestamp(exp.holdout[0])
    spy_days = data.bars('SPY')['close'].dropna().loc[start:].index
    out = {'rules': RULES, 'series': {}}
    for sym in exp.signal_symbols:
        s = data.bars(sym)['close'].dropna()
        have = pd.Series(spy_days.isin(s.index), index=spy_days)
        cov, run = float(have.mean()), _missing_run(have)
        out['series'][sym] = {'coverage': round(cov, 5), 'longest_missing_run': run, 'last': str(s.index[-1].date()),
                              'usable': cov >= RULES['min_coverage'] and run <= RULES['max_missing_run']}
    pc = data.bars('cboe:EQUITYPC')['close'].dropna()
    n = RULES['splice_sessions']
    before = pc.loc[:pd.Timestamp(DAILY_FROM) - pd.Timedelta(days=1)].tail(n)
    after = pc.loc[pd.Timestamp(DAILY_FROM):].head(n)
    gap = abs(float(before.median()) - float(after.median()))
    splice = {'csv_median': round(float(before.median()), 4), 'json_median': round(float(after.median()), 4),
              'gap': round(gap, 4), 'sessions': [len(before), len(after)]}
    splice['usable'] = len(before) == n and len(after) == n and gap <= RULES['max_splice_gap']
    out['splice'] = splice
    out['series']['cboe:EQUITYPC']['usable'] = out['series']['cboe:EQUITYPC']['usable'] and splice['usable']
    CHECKS.write_text(json.dumps(out, indent=1) + '\n')
    return out


if __name__ == '__main__':
    cmd = sys.argv[1] if len(sys.argv) > 1 else ''
    if cmd == 'report':
        print(json.dumps(report(), indent=1))
    elif cmd == 'holdout-checks':
        print(json.dumps(holdout_checks(), indent=1))
    else:
        raise SystemExit(__doc__)

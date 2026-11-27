"""spy-vrp-timing: the pre-registered data-feasibility check, run once before ``develop``.

    python -m lab.research.studies.vrp_timing check

It runs no strategy configuration, so it adds no trial. The signal's VIX comes from Yahoo (``^VIX``, so the panel's
calendar rule treats it as an index and never as a trading day); the check compares it with CBOE's own
``VIX_History.csv`` (the ``cboe:`` loader in ``lab.data.loaders``) over the development window. The holdout is checked for
coverage and gaps only: no holdout VIX level or return is compared or printed.
"""
from __future__ import annotations

import json
import sys

import pandas as pd

from lab.research import registry
from lab.data import loaders as data

NAME = 'spy-vrp-timing'
RULES = {'min_coverage': 0.99, 'max_missing_run': 3, 'vix_tolerance': 0.05, 'min_agreement': 0.99}


def _missing_run(have: pd.Series) -> int:
    """Longest run of False in a boolean series."""
    run = best = 0
    for ok in have.to_numpy():
        run = 0 if ok else run + 1
        best = max(best, run)
    return best


def warmup_rows(fixed: dict) -> int:
    """Rows of SPY and VIX the signal needs before its first percentile: the realised-variance window (plus the
    first return), the smoothing window and the rank's minimum history."""
    return fixed['rv_window'] + 1 + fixed['smooth'] - 1 + fixed['min_history'] - 1


def check(vix: pd.Series, spy: pd.Series, official: pd.Series, dev: tuple[str, str],
          holdout: tuple[str, str | None], warmup: int, rules: dict = RULES) -> dict:
    """The pre-registered rules on raw (unfilled) closes. ``spy`` defines the trading days; ``vix`` is Yahoo's
    ``^VIX``; ``official`` is CBOE's VIX history, compared in the development window only."""
    vix, spy, official = (s.dropna().sort_index() for s in (vix, spy, official))
    both = spy.index[spy.index.isin(vix.index)]
    ready = both[warmup - 1] if len(both) >= warmup else None
    out = {'spy_start': str(spy.index[0].date()), 'vix_start': str(vix.index[0].date()),
           'signal_ready': str(ready.date()) if ready is not None else None, 'rules': rules, 'windows': {}}
    ok = ready is not None and ready < pd.Timestamp(dev[0])
    for label, (a, b) in (('dev', dev), ('holdout', holdout)):
        days = spy.loc[a:b].index
        have = pd.Series(days.isin(vix.index), index=days)
        w = {'spy_days': len(days), 'coverage': round(float(have.mean()), 5) if len(days) else 0.0,
             'longest_missing_run': _missing_run(have)}
        w_ok = bool(len(days)) and w['coverage'] >= rules['min_coverage'] \
            and w['longest_missing_run'] <= rules['max_missing_run']
        if label == 'dev':  # VIX levels are compared in the development window only
            common = vix.loc[a:b].index.intersection(official.loc[a:b].index)
            gap = (vix.reindex(common) - official.reindex(common)).abs()
            agree = float((gap <= rules['vix_tolerance']).mean()) if len(common) else 0.0
            w.update({'common_days_with_cboe': len(common), 'agreement': round(agree, 5),
                      'max_abs_gap': round(float(gap.max()), 4) if len(common) else None})
            w_ok = w_ok and agree >= rules['min_agreement']
        w['usable'] = bool(w_ok)
        out['windows'][label] = w
        ok = ok and w_ok
    out['usable'] = bool(ok)
    return out


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else 'check'
    if cmd != 'check':
        raise SystemExit(f'unknown command {cmd!r}')
    exp = registry.Experiment.load(NAME)
    spy = data.bars(exp.fixed['asset'], refresh=True)['close']
    vix = data.bars(exp.fixed['vix'], refresh=True)['close']
    official = data.bars('cboe:VIX', refresh=True)['close']
    out = check(vix, spy, official, exp.dev, exp.holdout, warmup_rows(exp.fixed))
    path = registry.RESULTS / f'{NAME}-data.json'
    path.write_text(json.dumps(out, indent=1) + '\n')
    print(json.dumps(out, indent=1))
    return 0 if out['usable'] else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
